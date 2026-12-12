"""Pruebas de extremo a extremo con medios REALES (generados con FFmpeg y servidos por HTTP local):
yt-dlp real -> cola de trabajos -> FFmpeg (fusión, MP3, quitar audio) -> streaming del archivo."""
import json
import subprocess
import time

import pytest

from conftest import wait_job


def analyze(client, url):
    r = client.post("/api/analyze", json={"url": url})
    return r


def ffprobe_streams(data: bytes, tmp_path):
    p = tmp_path / "out.bin"
    p.write_bytes(data)
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", str(p)],
                         capture_output=True, check=True).stdout
    return {s["codec_type"]: s for s in json.loads(out)["streams"]}


@pytest.fixture(scope="module")
def analysis(client, media_server):
    r = analyze(client, f"{media_server}/master.m3u8")
    assert r.status_code == 200, r.text
    return r.json()


def test_analyze_returns_real_options(analysis):
    ids = {o["id"] for o in analysis["options"]}
    assert ids == {"v720", "n720", "v360", "n360", "mp3"}
    assert analysis["duration"] == 4
    assert analysis["platform"]["key"] == "testsource"
    v720 = next(o for o in analysis["options"] if o["id"] == "v720")
    assert v720["original"] and v720["width"] == 1280


def _download(client, analysis, option_id, tmp_path):
    r = client.post("/api/downloads", json={"token": analysis["token"], "option_id": option_id})
    assert r.status_code == 201, r.text
    job = wait_job(client, r.json()["job"]["id"])
    assert job["status"] == "completed", job
    f = client.get(job["download_url"])
    assert f.status_code == 200
    assert "attachment" in f.headers["content-disposition"]
    return job, f, ffprobe_streams(f.content, tmp_path)


def test_download_720_merges_video_and_audio(client, analysis, tmp_path):
    job, f, streams = _download(client, analysis, "v720", tmp_path)
    assert f.headers["content-type"] == "video/mp4"
    assert streams["video"]["height"] == 720 and "audio" in streams
    assert job["file_size"] == len(f.content)


def test_download_720_without_audio(client, analysis, tmp_path):
    _, _, streams = _download(client, analysis, "n720", tmp_path)
    assert streams["video"]["height"] == 720 and "audio" not in streams


def test_download_360_progressive_with_audio(client, analysis, tmp_path):
    _, _, streams = _download(client, analysis, "v360", tmp_path)
    assert streams["video"]["height"] == 360 and "audio" in streams


def test_download_360_strip_audio_with_ffmpeg(client, analysis, tmp_path):
    _, _, streams = _download(client, analysis, "n360", tmp_path)
    assert streams["video"]["height"] == 360 and "audio" not in streams


def test_download_mp3(client, analysis, tmp_path):
    _, f, streams = _download(client, analysis, "mp3", tmp_path)
    assert f.headers["content-type"] == "audio/mpeg"
    assert streams["audio"]["codec_name"] == "mp3" and "video" not in streams


def test_range_requests_supported(client, analysis):
    r = client.post("/api/downloads", json={"token": analysis["token"], "option_id": "v360"})
    job = wait_job(client, r.json()["job"]["id"])
    part = client.get(job["download_url"], headers={"Range": "bytes=0-99"})
    assert part.status_code == 206 and len(part.content) == 100
    assert part.headers["accept-ranges"] == "bytes"


def test_duplicate_request_is_deduplicated(client, analysis):
    a = client.post("/api/downloads", json={"token": analysis["token"], "option_id": "v360"}).json()
    b = client.post("/api/downloads", json={"token": analysis["token"], "option_id": "v360"}).json()
    assert b["deduplicated"] and a["job"]["id"] == b["job"]["id"]


def test_other_user_reuses_processed_file(client, analysis, media_server):
    from fastapi.testclient import TestClient
    from app.main import app
    other = TestClient(app)  # otro visitante (otra cookie), mismo proceso
    other.cookies.clear()
    res = other.post("/api/analyze", json={"url": f"{media_server}/master.m3u8"}).json()
    r = other.post("/api/downloads", json={"token": res["token"], "option_id": "v360"}).json()
    assert r["deduplicated"] and r["job"]["status"] == "completed"
    # y no puede ver trabajos del primer usuario
    first = client.get("/api/history").json()["items"][0]["id"]
    assert other.get(f"/api/downloads/{first}").status_code == 404


def test_invalid_option_and_expired_token(client, analysis):
    assert client.post("/api/downloads", json={"token": analysis["token"], "option_id": "v9999"}).status_code == 404
    assert client.post("/api/downloads", json={"token": "a" * 32, "option_id": "v360"}).status_code == 410


def test_forbidden_content_gives_clear_error(client, media_server):
    r = analyze(client, f"{media_server}/private/video.m3u8")
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "restricted"


def test_not_a_video_gives_clear_error(client, media_server):
    r = analyze(client, f"{media_server}/v360/")
    assert r.status_code == 422


def test_invalid_and_unsupported_links(client):
    r = analyze(client, "esto no es un enlace")
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_url"
    r = analyze(client, "https://example.com/video.mp4")
    assert r.json()["error"]["code"] == "unsupported_platform"
    r = analyze(client, "http://169.254.169.254/latest/meta-data")
    assert r.status_code == 400


def test_cancel_running_download(client, media_server):
    res = analyze(client, f"{media_server}/slow/master.m3u8").json()
    job = client.post("/api/downloads", json={"token": res["token"], "option_id": "v720"}).json()["job"]
    wait_job(client, job["id"], until=("running", "processing", "completed"))
    r = client.post(f"/api/downloads/{job['id']}/cancel")
    assert r.status_code == 200
    final = wait_job(client, job["id"])
    assert final["status"] == "canceled"
    # reintentar una descarga cancelada
    r = client.post(f"/api/downloads/{job['id']}/retry")
    assert r.status_code == 200
    assert wait_job(client, job["id"], timeout=90)["status"] == "completed"


def test_progress_is_reported(client, media_server):
    res = analyze(client, f"{media_server}/slow/master.m3u8").json()
    job = client.post("/api/downloads", json={"token": res["token"], "option_id": "n720"}).json()["job"]
    seen = []
    deadline = time.time() + 60
    while time.time() < deadline:
        j = client.get(f"/api/downloads/{job['id']}").json()["job"]
        seen.append((j["status"], j["progress"], j["downloaded_bytes"]))
        if j["status"] in ("completed", "failed"):
            break
        time.sleep(0.2)
    assert j["status"] == "completed"
    assert any(s == "running" and 0 < p < 100 and b > 0 for s, p, b in seen), seen


def test_history_and_delete(client):
    items = client.get("/api/history").json()["items"]
    assert items and {"title", "platform", "file_name", "file_size", "status", "created_at"} <= set(items[0])
    jid = items[0]["id"]
    assert client.delete(f"/api/history/{jid}").json()["ok"]
    assert jid not in [i["id"] for i in client.get("/api/history").json()["items"]]


def test_rate_limit(client):
    codes = [client.post("/api/analyze", json={"url": "https://example.com/x"}).status_code for _ in range(25)]
    assert 429 in codes


def test_security_headers(client):
    r = client.get("/")
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"
