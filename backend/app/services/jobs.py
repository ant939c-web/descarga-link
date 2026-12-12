"""Administrador de trabajos: cola con prioridad, concurrencia configurable, progreso en vivo,
cancelación, reintentos, deduplicación y limpieza de archivos temporales."""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sqlalchemy import func, select

from ..core.config import get_settings
from ..core.db import Job, session_scope, utcnow
from ..platforms.registry import get_adapter
from .downloader import DownloadRequest, JobCanceled, JobTimedOut, LiveProgress, run_download
from .errors import FriendlyError, log_error, logger
from .settings_service import runtime_settings

ACTIVE = ("queued", "running", "processing")


def job_key(canonical_url: str, option_id: str) -> str:
    return hashlib.sha256(f"{canonical_url}|{option_id}".encode()).hexdigest()


class JobManager:
    def __init__(self):
        self.live: dict[str, LiveProgress] = {}
        self.cancel_events: dict[str, threading.Event] = {}
        self._queue: asyncio.PriorityQueue | None = None
        self._running = 0
        self._cond: asyncio.Condition | None = None
        self._tasks: list[asyncio.Task] = []
        self._executor = ThreadPoolExecutor(max_workers=32, thread_name_prefix="vdp-dl")
        self._seq = 0

    # ------------------------------------------------------------ ciclo de vida
    async def start(self):
        self._queue = asyncio.PriorityQueue()
        self._cond = asyncio.Condition()
        with session_scope() as db:  # trabajos interrumpidos por un reinicio quedan como fallidos (reintentables)
            for job in db.scalars(select(Job).where(Job.status.in_(ACTIVE))):
                job.status, job.error = "failed", "Interrumpido por reinicio del servidor. Puedes reintentar."
        self._tasks = [asyncio.create_task(self._dispatcher()), asyncio.create_task(self._cleanup_loop())]

    async def stop(self):
        for ev in self.cancel_events.values():
            ev.set()
        for t in self._tasks:
            t.cancel()
        self._executor.shutdown(wait=False, cancel_futures=True)

    # ------------------------------------------------------------ cola
    def queue_size(self) -> int:
        return self._queue.qsize() if self._queue else 0

    def running_count(self) -> int:
        return self._running

    async def enqueue(self, job_id: str, priority: int = 5):
        self.live[job_id] = LiveProgress(status="queued")
        self.cancel_events[job_id] = threading.Event()
        self._seq += 1
        await self._queue.put((priority, self._seq, job_id))

    async def _dispatcher(self):
        while True:
            _, _, job_id = await self._queue.get()
            async with self._cond:
                await self._cond.wait_for(
                    lambda: self._running < runtime_settings.get("limits")["max_concurrent_jobs"])
                self._running += 1
            asyncio.create_task(self._run(job_id))

    async def _release(self):
        async with self._cond:
            self._running -= 1
            self._cond.notify_all()

    async def _run(self, job_id: str):
        try:
            await self._execute(job_id)
        except Exception as e:  # salvaguarda
            logger.exception("Fallo inesperado en el trabajo %s", job_id)
            self._finish(job_id, "failed", error="Error interno al procesar la descarga.")
            log_error("job", "Fallo inesperado", exc=e)
        finally:
            await self._release()

    async def _execute(self, job_id: str):
        cancel = self.cancel_events.get(job_id) or threading.Event()
        live = self.live.setdefault(job_id, LiveProgress())
        if cancel.is_set():
            return
        limits = runtime_settings.get("limits")
        s = get_settings()
        with session_scope() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "queued":
                return
            from ..core.db import User
            user = db.get(User, job.user_id)
            from .billing import is_premium
            plan_name = "premium" if user and is_premium(db, user) else "free"
            plan = runtime_settings.get("plans").get(plan_name, {})
            adapter = get_adapter(job.platform)
            job.status, job.started_at, job.attempts = "running", utcnow(), job.attempts + 1
            req = DownloadRequest(
                job_id=job.id, url=job.url, adapter=adapter, format_spec=job.format_spec, kind=job.kind,
                ext=job.ext, strip_audio=job.strip_audio,
                extract_mp3=job.option_id == "mp3", requires_merge="+" in job.format_spec,
                estimated_bytes=job.estimated_bytes,
                max_filesize=min(limits["max_filesize_mb"], plan.get("max_filesize_mb", 10 ** 6)) * 1024 * 1024,
                timeout=limits["job_timeout_seconds"], workdir=s.downloads_dir / job.id,
                allow_private=s.enable_test_adapter and job.platform == "testsource")
            meta = {"platform": job.platform, "url": job.url, "user_id": job.user_id, "ip": job.client_ip}
        live.status = "running"
        loop = asyncio.get_running_loop()
        fut = loop.run_in_executor(self._executor, run_download, req, live, cancel)
        flusher = asyncio.create_task(self._flush_progress(job_id, live))
        try:
            path: Path = await fut
        except JobCanceled:
            self._finish(job_id, "canceled", error="Cancelada por el usuario.")
            shutil.rmtree(req.workdir, ignore_errors=True)
            return
        except JobTimedOut:
            self._finish(job_id, "failed", error="Se superó el tiempo máximo de procesamiento.")
            shutil.rmtree(req.workdir, ignore_errors=True)
            log_error("download", "Tiempo máximo superado", **meta)
            return
        except FriendlyError as e:
            self._finish(job_id, "failed", error=e.message)
            shutil.rmtree(req.workdir, ignore_errors=True)
            log_error("download", f"{e.code}: {e.message}", detail=str(e.__cause__ or ""), **meta)
            return
        except Exception as e:
            self._finish(job_id, "failed", error="La descarga falló. Puedes reintentar.")
            shutil.rmtree(req.workdir, ignore_errors=True)
            log_error("download", str(e)[:500], exc=e, **meta)
            return
        finally:
            flusher.cancel()
        size = path.stat().st_size
        self._finish(job_id, "completed", file_path=str(path), file_name=path.name, file_size=size)

    async def _flush_progress(self, job_id: str, live: LiveProgress):
        """Escribe el progreso en BD cada pocos segundos (el valor en vivo se sirve desde memoria)."""
        while True:
            await asyncio.sleep(3)
            with session_scope() as db:
                job = db.get(Job, job_id)
                if job and job.status in ACTIVE:
                    job.status = live.status if live.status in ACTIVE else job.status
                    job.progress, job.downloaded_bytes = live.progress, live.downloaded
                    job.total_bytes, job.speed = live.total, live.speed

    def _finish(self, job_id: str, status: str, *, error: str | None = None, file_path: str | None = None,
                file_name: str | None = None, file_size: int | None = None):
        live = self.live.pop(job_id, None)
        self.cancel_events.pop(job_id, None)
        with session_scope() as db:
            job = db.get(Job, job_id)
            if not job:
                return
            job.status, job.error, job.finished_at = status, error, utcnow()
            job.speed, job.eta = None, None
            if live:
                job.downloaded_bytes, job.total_bytes = live.downloaded, live.total
            if status == "completed":
                job.progress = 100.0
                job.file_path, job.file_name, job.file_size = file_path, file_name, file_size
                job.downloaded_bytes = file_size or job.downloaded_bytes

    # ------------------------------------------------------------ acciones
    def cancel(self, job_id: str) -> bool:
        ev = self.cancel_events.get(job_id)
        with session_scope() as db:
            job = db.get(Job, job_id)
            if not job or job.status not in ACTIVE:
                return False
            if job.status == "queued":
                job.status, job.error, job.finished_at = "canceled", "Cancelada por el usuario.", utcnow()
                self.live.pop(job_id, None)
        if ev:
            ev.set()
        return True

    def live_view(self, job: Job) -> dict:
        data = {"status": job.status, "progress": job.progress, "downloaded_bytes": job.downloaded_bytes,
                "total_bytes": job.total_bytes, "speed": job.speed, "eta": job.eta}
        live = self.live.get(job.id)
        if live and job.status in ACTIVE:
            data.update(live.snapshot())
            if job.status == "queued" and live.status == "queued":
                data["queue_position"] = self._position(job.id)
        return data

    def _position(self, job_id: str) -> int | None:
        if not self._queue:
            return None
        items = sorted(self._queue._queue)  # noqa: SLF001 (solo lectura)
        for i, (_, _, jid) in enumerate(items):
            if jid == job_id:
                return i + 1
        return None

    # ------------------------------------------------------------ limpieza
    async def _cleanup_loop(self):
        while True:
            try:
                await asyncio.to_thread(cleanup_expired)
            except Exception as e:
                log_error("cleanup", "Error en la limpieza automática", exc=e)
            await asyncio.sleep(60)


def cleanup_expired(now: dt.datetime | None = None) -> dict:
    """Expira archivos con más antigüedad que el TTL y borra directorios huérfanos."""
    s = get_settings()
    ttl = runtime_settings.get("limits")["file_ttl_minutes"]
    now = now or utcnow()
    cutoff = now - dt.timedelta(minutes=ttl)
    removed_files = 0
    with session_scope() as db:
        old = db.scalars(select(Job).where(Job.status == "completed", Job.finished_at < cutoff)).all()
        for job in old:
            still_used = db.scalar(select(func.count()).select_from(Job).where(
                Job.file_path == job.file_path, Job.status == "completed", Job.finished_at >= cutoff))
            if not still_used and job.file_path:
                p = Path(job.file_path)
                if p.exists():
                    p.unlink(missing_ok=True)
                    removed_files += 1
                if p.parent.parent == s.downloads_dir:
                    shutil.rmtree(p.parent, ignore_errors=True)
            job.status = "expired"
        referenced = {Path(p).parent.name for (p,) in db.execute(
            select(Job.file_path).where(Job.status == "completed", Job.file_path.is_not(None)))}
        active = {j for (j,) in db.execute(select(Job.id).where(Job.status.in_(ACTIVE)))}
    orphans = 0
    if s.downloads_dir.exists():
        for d in s.downloads_dir.iterdir():
            if d.is_dir() and d.name not in referenced and d.name not in active:
                if time.time() - d.stat().st_mtime > 300:
                    shutil.rmtree(d, ignore_errors=True)
                    orphans += 1
    return {"expired_files": removed_files, "orphan_dirs": orphans}


def storage_usage_bytes() -> int:
    d = get_settings().downloads_dir
    if not d.exists():
        return 0
    return sum(f.stat().st_size for f in d.rglob("*") if f.is_file())


manager = JobManager()
