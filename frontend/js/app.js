import { api, ApiError, esc, fmt } from "./api.js";
import { BRAND_PATHS } from "./brand-icons.js";
import { icon } from "./ui-icons.js";

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];

const STATUS = { queued: "En cola", running: "Descargando", processing: "Procesando", completed: "Completada",
  failed: "Fallida", canceled: "Cancelada", expired: "Expirada" };
const ACTIVE = new Set(["queued", "running", "processing"]);
const KIND_TABS = [
  { key: "video", label: "Video con audio", icon: "film" },
  { key: "video_noaudio", label: "Sin audio", icon: "mute" },
  { key: "audio", label: "Audio", icon: "music" },
];

const state = {
  platforms: [],
  me: null,
  jobs: new Map(),          // id -> job
  pollTimer: null,
  historyPage: 1,
  desktop: false,           // app de escritorio (Windows)
  saved: new Map(),         // id de descarga -> nombre del archivo guardado en Descargas
  prefs: Object.assign({ autosave: false, notify: false, quality: "best", dock: true },
    JSON.parse(localStorage.getItem("vdp:prefs") || "{}")),
};
const savePrefs = () => localStorage.setItem("vdp:prefs", JSON.stringify(state.prefs));

// ------------------------------------------------------------ utilidades UI
function hydrateIcons(root = document) {
  $$("[data-icon]", root).forEach((el) => {
    if (el.dataset.hydrated) return;
    el.insertAdjacentHTML("afterbegin", icon(el.dataset.icon));
    el.dataset.hydrated = "1";
  });
}

function brand(key, cls = "brand-icon") {
  const d = BRAND_PATHS[key];
  return d ? `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true"><path d="${d}"/></svg>` : icon("film", cls);
}

function toast(message, type = "info", ms = 4200) {
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.innerHTML = `${icon(type === "ok" ? "check" : type === "err" ? "alert" : "info")}<div>${esc(message)}</div>`;
  $("#toasts").append(el);
  setTimeout(() => { el.classList.add("out"); setTimeout(() => el.remove(), 300); }, ms);
}

function platformOf(key) { return state.platforms.find((p) => p.key === key) || { key, name: key, color: "#94a3b8" }; }

// ------------------------------------------------------------ router
const ROUTES = { "": "home", "/": "home", "/plataformas": "platforms", "/descargas": "downloads", "/historial": "history",
  "/premium": "premium" };
function hashQuery() { return new URLSearchParams((location.hash.split("?")[1]) || ""); }
function route() {
  const path = (location.hash.replace(/^#/, "") || "/").split("?")[0];
  const view = ROUTES[path] || "home";
  $$("[data-view]").forEach((v) => (v.hidden = v.dataset.view !== view));
  $$(".nav a").forEach((a) => a.classList.toggle("active", a.dataset.route === view));
  $("#nav").classList.remove("open");
  $("#menu-btn").setAttribute("aria-expanded", "false");
  if (view === "history") loadHistory(true);
  if (view === "downloads") renderDownloads();
  if (view === "premium") renderPremium();
  renderDock();
  if (view !== "home") window.scrollTo({ top: 0 });
}

// ------------------------------------------------------------ plataformas
async function loadPlatforms() {
  try {
    const { platforms } = await api("/api/platforms");
    state.platforms = platforms;
  } catch { state.platforms = []; }
  $("#platform-strip").innerHTML = state.platforms.map((p) =>
    `<span class="platform-pill" style="--c:${esc(p.color)}" title="${esc(p.name)}">${brand(p.key)}${esc(p.name)}</span>`).join("");
  $("#platform-grid").innerHTML = state.platforms.map((p) => `
    <article class="platform-card" style="--c:${esc(p.color)}">
      <header>${brand(p.key)}<span>${esc(p.name)}</span>
        <span class="status ${p.verified ? "ok" : "pending"}">${p.verified ? "VERIFICADA" : "EN VERIFICACIÓN"}</span></header>
      <p>${esc(p.notes || "Videos públicos.")}</p>
      <p style="margin-top:8px">${p.domains.slice(0, 3).map(esc).join(" · ")}</p>
    </article>`).join("") || `<div class="empty">No se pudieron cargar las plataformas.</div>`;
}

function detectPlatform(text) {
  const m = String(text).match(/https?:\/\/[^\s]+/i) || String(text).match(/^[\w.-]+\.[a-z]{2,}\/\S*/i);
  if (!m) return null;
  let host;
  try { host = new URL(m[0].startsWith("http") ? m[0] : `https://${m[0]}`).hostname.toLowerCase(); } catch { return null; }
  return state.platforms.find((p) => p.domains.some((d) => host === d || host.endsWith(`.${d}`))) || { unknown: true, host };
}

function updateDetectChip() {
  const multi = !$("#url-multi").hidden;
  const value = multi ? $("#url-multi").value : $("#url-input").value;
  const chip = $("#detect-chip");
  const iconSlot = $("#input-icon");
  if (multi) {
    const n = value.split(/\s+/).filter((s) => /^https?:\/\//i.test(s) || /\.[a-z]{2,}\//i.test(s)).length;
    chip.innerHTML = n ? `<b>${n}</b> enlace${n > 1 ? "s" : ""} detectado${n > 1 ? "s" : ""}` : "";
    return;
  }
  const p = value.trim() ? detectPlatform(value) : null;
  if (!p) { chip.textContent = value.trim() ? "Escribe o pega un enlace completo" : ""; iconSlot.innerHTML = icon("link"); return; }
  if (p.unknown) { chip.innerHTML = `${icon("alert")} <span>Plataforma no compatible: ${esc(p.host)}</span>`; iconSlot.innerHTML = icon("link"); return; }
  chip.innerHTML = `<span style="color:${esc(p.color)}">${brand(p.key)}</span> <span><b>${esc(p.name)}</b> detectado</span>`;
  iconSlot.innerHTML = `<span style="color:${esc(p.color)};display:flex">${brand(p.key)}</span>`;
}

// ------------------------------------------------------------ análisis
function setError(msg) {
  const box = $("#form-error");
  if (!msg) { box.hidden = true; return; }
  box.innerHTML = `${icon("alert")}<div>${esc(msg)}</div>`;
  box.hidden = false;
}

function setBusy(busy) {
  const btn = $("#analyze-btn");
  btn.disabled = busy;
  btn.querySelector(".lbl").textContent = busy ? "ANALIZANDO…" : "ANALIZAR VIDEO";
  const ic = btn.querySelector("svg, .spinner");
  if (ic) ic.outerHTML = busy ? `<span class="spinner"></span>` : icon("search");
}

async function onAnalyze(e) {
  e.preventDefault();
  setError(null);
  const multi = !$("#url-multi").hidden;
  const raw = multi ? $("#url-multi").value : $("#url-input").value;
  const urls = raw.split(/\s+/).map((s) => s.trim()).filter(Boolean);
  if (!urls.length) { setError("Pega primero el enlace de un video."); $("#url-input").focus(); return; }
  setBusy(true);
  $("#results").innerHTML = "";
  try {
    if (multi && urls.length > 1) {
      if (urls.length > 10) throw new ApiError(400, "too_many", "Máximo 10 enlaces a la vez.");
      const { items } = await api("/api/analyze/batch", { method: "POST", body: { urls } });
      items.forEach((it) => $("#results").append(it.ok ? resultCard(it.result) : batchError(it)));
    } else {
      const result = await api("/api/analyze", { method: "POST", body: { url: multi ? urls[0] : raw } });
      $("#results").append(resultCard(result));
    }
    hydrateIcons($("#results"));
    $("#results").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (err) {
    setError(err.message || "No se pudo analizar el enlace.");
  } finally {
    setBusy(false);
  }
}

function batchError(it) {
  const el = document.createElement("div");
  el.className = "batch-error";
  el.innerHTML = `<div style="display:flex;gap:10px;color:#fecaca">${icon("alert")}<b>${esc(it.error?.message || "Error")}</b></div><code>${esc(it.input)}</code>`;
  return el;
}

function preferredOptionId(options) {
  const q = state.prefs.quality;
  if (q === "mp3") return options.find((o) => o.id === "mp3")?.id;
  const vids = options.filter((o) => o.kind === "video" && !o.restricted);
  if (!vids.length) return null;
  if (q === "best") return vids[0].id;
  const target = Number(q);
  const side = (o) => Math.min(o.width || o.height || 0, o.height || o.width || 0);
  return (vids.find((o) => side(o) <= target) || vids[vids.length - 1]).id;
}

function optionRow(o, token, highlight) {
  const sub = [o.width && o.height ? `${o.width}×${o.height}` : null, o.fps ? `${Math.round(o.fps)} fps` : null,
    o.vcodec && o.vcodec !== "none" ? o.vcodec.split(".")[0] : null,
    o.kind === "video" ? "con audio" : o.kind === "video_noaudio" ? "sin audio" : (o.acodec || "").split(".")[0]]
    .filter(Boolean).join(" · ");
  const size = o.size_bytes ? `${o.size_approx ? "≈ " : ""}${fmt.bytes(o.size_bytes)}` : "Tamaño desconocido";
  const sizeNote = o.size_bytes ? (o.size_approx ? "estimado" : "exacto") : "la plataforma no lo informa";
  let btn;
  if (o.restricted === "premium") btn = `<button class="btn btn-sm" disabled>${icon("lock")}Premium</button>`;
  else if (o.restricted === "too_large") btn = `<button class="btn btn-sm" disabled>${icon("lock")}Excede el límite</button>`;
  else btn = `<button class="btn ${highlight ? "btn-primary" : ""} btn-sm" data-download="${esc(o.id)}" data-token="${esc(token)}">${icon("download")}Descargar</button>`;
  return `<div class="option" ${highlight ? 'style="border-color:var(--border-strong)"' : ""}>
    <div class="option-main"><div class="option-label">${esc(o.kind === "audio" ? o.label : `${o.ext.toUpperCase()} ${o.label}`)}
      ${o.original ? '<span class="pill orig">Original</span>' : ""}<span class="pill">${esc(o.ext)}</span>
      ${o.restricted === "premium" ? '<span class="pill lock">Premium</span>' : ""}</div>
      <div class="option-sub">${esc(sub)}</div></div>
    <div class="option-size">${esc(size)}<small>${esc(sizeNote)}</small></div>${btn}</div>`;
}

function resultCard(r) {
  const el = document.createElement("article");
  el.className = "result-card";
  const p = r.platform || {};
  const dur = fmt.duration(r.duration);
  const best = r.options.find((o) => o.original && o.kind === "video") || r.options.find((o) => o.kind !== "audio");
  const groups = KIND_TABS.map((t) => ({ ...t, items: r.options.filter((o) => o.kind === t.key) })).filter((g) => g.items.length);
  const prefId = preferredOptionId(r.options);
  const firstTab = groups.find((g) => g.items.some((o) => o.id === prefId))?.key || groups[0]?.key;
  el.innerHTML = `
    <div class="result-media">
      ${r.thumbnail ? `<img src="${esc(r.thumbnail)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : ""}
      <div class="ph" ${r.thumbnail ? "hidden" : ""}>${icon("play")}</div>
      <div class="media-badges"><span class="tag" style="color:${esc(p.color || "#fff")}">${brand(p.key)}<span style="color:var(--text)">${esc(p.name || "")}</span></span>
        <span class="tag">${esc(r.content_type?.label || "Video")}</span></div>
      ${dur ? `<span class="tag duration">${icon("clock")}${dur}</span>` : ""}
    </div>
    <div class="result-body">
      <h2 class="result-title">${esc(r.title || "Sin título")}</h2>
      <div class="result-meta">
        ${r.uploader ? `<span>${icon("user")}${esc(r.uploader)}</span>` : ""}
        <span>${brand(p.key)}${esc(p.name || "")}</span>
        ${dur ? `<span>${icon("clock")}${dur}</span>` : ""}
        ${best?.width && best?.height ? `<span>${icon("film")}Hasta ${best.width}×${best.height}</span>` : ""}
        ${best?.size_bytes ? `<span>${icon("download")}${best.size_approx ? "≈ " : ""}${fmt.bytes(best.size_bytes)} (máx.)</span>` : ""}
        <span>${icon("layers")}${[...new Set(r.options.map((o) => o.ext.toUpperCase()))].join(", ")}</span>
      </div>
      ${groups.length > 1 ? `<div class="tabs" role="tablist">${groups.map((g) =>
        `<button class="tab" role="tab" data-tab="${g.key}" aria-selected="${g.key === firstTab}">${icon(g.icon)}${g.label} <span class="count">${g.items.length}</span></button>`).join("")}</div>` : ""}
      ${groups.map((g) => `<div class="options" data-panel="${g.key}" ${g.key === firstTab ? "" : "hidden"}>${g.items.map((o) => optionRow(o, r.token, o.id === prefId)).join("")}</div>`).join("")}
      ${r.too_long ? `<div class="notice">${icon("alert")}<div>Este video supera la duración máxima permitida por el servidor.</div></div>` : ""}
      ${p.notes ? `<div class="notice info">${icon("info")}<div>${esc(p.notes)}</div></div>` : ""}
      <div style="display:flex;gap:8px;margin-top:14px;flex-wrap:wrap">
        ${navigator.share ? `<button class="btn btn-ghost btn-sm" data-share-url="${esc(r.url)}">${icon("share")}Compartir enlace</button>` : ""}
        <a class="btn btn-ghost btn-sm" href="${esc(r.url)}" target="_blank" rel="noopener noreferrer">${icon("external")}Ver original</a>
      </div>
    </div>`;
  const img = el.querySelector("img");
  if (img) img.addEventListener("error", () => { img.remove(); el.querySelector(".ph").hidden = false; });
  return el;
}

function onResultsClick(e) {
  const tab = e.target.closest("[data-tab]");
  if (tab) {
    const card = tab.closest(".result-card");
    $$("[data-tab]", card).forEach((t) => t.setAttribute("aria-selected", String(t === tab)));
    $$("[data-panel]", card).forEach((p) => (p.hidden = p.dataset.panel !== tab.dataset.tab));
    return;
  }
  const dl = e.target.closest("[data-download]");
  if (dl) { startDownload(dl.dataset.token, dl.dataset.download, dl); return; }
  const sh = e.target.closest("[data-share-url]");
  if (sh) navigator.share({ url: sh.dataset.shareUrl }).catch(() => {});
}

// ------------------------------------------------------------ descargas
function persistJobIds() {
  const ids = [...state.jobs.values()].sort((a, b) => b.created_at.localeCompare(a.created_at)).slice(0, 30).map((j) => j.id);
  localStorage.setItem("vdp:jobs", JSON.stringify(ids));
}

async function startDownload(token, optionId, btn) {
  btn.disabled = true;
  const original = btn.innerHTML;
  btn.innerHTML = `<span class="spinner"></span>Preparando…`;
  try {
    if (!state.me) state.me = await api("/api/me");
    let gateId = null;
    if (state.me.ads_per_download > 0) {
      const gate = await api("/api/ads/gate", { method: "POST", body: { token, option_id: optionId } });
      if (gate.required > 0) {
        gateId = await runAdGate(gate);
        if (!gateId) return; // el usuario cerró los anuncios
      }
    }
    const { job, deduplicated } = await api("/api/downloads", { method: "POST", body: { token, option_id: optionId, gate_id: gateId } });
    upsertJob(job);
    if (deduplicated) toast(job.status === "completed" ? "Este archivo ya estaba listo: no se descargó de nuevo." : "Esta descarga ya está en curso.", "info");
    else toast("Descarga agregada a la cola.", "ok", 2500);
    if (state.prefs.dock) { sessionStorage.removeItem("vdp:dock-hidden"); }
    if (job.status === "completed") onCompleted(job, true);
    ensurePolling();
    renderDock();
  } catch (err) {
    if (err.code === "analysis_expired") toast("El análisis expiró. Vuelve a analizar el enlace.", "err");
    else if (err.code === "ads_required") { state.me = null; toast(err.message, "err"); }
    else toast(err.message, "err", 6000);
  } finally {
    btn.disabled = false;
    btn.innerHTML = original;
  }
}

function upsertJob(job) {
  const prev = state.jobs.get(job.id);
  state.jobs.set(job.id, job);
  persistJobIds();
  if (prev && ACTIVE.has(prev.status) && job.status === "completed") onCompleted(job, false);
  if (prev && ACTIVE.has(prev.status) && job.status === "failed") toast(`Falló: ${job.title || "descarga"} — ${job.error || ""}`, "err", 6000);
}

function onCompleted(job, immediate) {
  if (state.desktop) { desktopSave(job, true); }
  else { toast(`Listo: ${job.title || job.file_name}`, "ok"); if (state.prefs.autosave) saveFile(job); }
  if (!immediate && state.prefs.notify && "Notification" in window && Notification.permission === "granted" && document.hidden) {
    new Notification("Descarga lista", { body: job.title || job.file_name, icon: "/img/logo.svg" });
  }
}

async function desktopSave(job, auto = false) {
  try {
    const r = await api(`/api/desktop/save/${job.id}`, { method: "POST" });
    state.saved.set(job.id, r.name);
    if (!r.already) toast(`${auto ? "Listo y guardado" : "Guardado"} en Descargas: ${r.name}`, "ok", 5000);
  } catch (err) { toast(err.message, "err"); }
  renderJobs();
}

async function desktopReveal(id) {
  try { await api(`/api/desktop/reveal/${id}`, { method: "POST" }); } catch (err) { toast(err.message, "err"); }
}

function saveFile(job) {
  const a = document.createElement("a");
  a.href = job.download_url;
  a.download = job.file_name || "";
  a.rel = "noopener";
  document.body.append(a);
  a.click();
  a.remove();
}

async function shareFile(job, btn) {
  // Útil en iPhone: abre la hoja de compartir con "Guardar video" en Fotos.
  btn.disabled = true;
  try {
    const res = await fetch(job.download_url, { credentials: "same-origin" });
    const blob = await res.blob();
    const file = new File([blob], job.file_name, { type: blob.type });
    if (navigator.canShare && navigator.canShare({ files: [file] })) await navigator.share({ files: [file], title: job.title || "" });
    else saveFile(job);
  } catch (e) { if (e.name !== "AbortError") toast("No se pudo compartir el archivo; usa Guardar.", "err"); }
  finally { btn.disabled = false; }
}

function ensurePolling() {
  if (state.pollTimer) return;
  const tick = async () => {
    const active = [...state.jobs.values()].filter((j) => ACTIVE.has(j.status));
    if (!active.length) { state.pollTimer = null; return; }
    try {
      const { items } = await api(`/api/downloads?ids=${active.map((j) => j.id).join(",")}`);
      items.forEach(upsertJob);
      const returned = new Set(items.map((j) => j.id));
      active.filter((j) => !returned.has(j.id)).forEach((j) => state.jobs.delete(j.id));
    } catch { /* reintenta en el siguiente ciclo */ }
    renderJobs();
    state.pollTimer = setTimeout(tick, document.hidden ? 4000 : 1000);
  };
  state.pollTimer = setTimeout(tick, 400);
}

async function restoreJobs() {
  const ids = JSON.parse(localStorage.getItem("vdp:jobs") || "[]").filter((i) => /^[a-f0-9]{32}$/.test(i));
  try {
    const [{ items: active }, { items: known }] = await Promise.all([
      api("/api/downloads"), ids.length ? api(`/api/downloads?ids=${ids.join(",")}`) : Promise.resolve({ items: [] })]);
    [...known, ...active].forEach((j) => state.jobs.set(j.id, j));
  } catch { /* sin conexión */ }
  renderJobs();
  ensurePolling();
}

function jobStats(j) {
  const parts = [];
  if (ACTIVE.has(j.status)) {
    if (j.status === "queued") parts.push(j.queue_position ? `Posición ${j.queue_position} en la cola` : "Esperando turno…");
    else if (j.status === "processing") parts.push("Uniendo / convirtiendo con FFmpeg…");
    else {
      parts.push(`${Math.round(j.progress || 0)} %`);
      parts.push(`${fmt.bytes(j.downloaded_bytes)}${j.total_bytes ? ` de ${fmt.bytes(j.total_bytes)}` : ""}`);
      if (j.speed) parts.push(fmt.speed(j.speed));
      if (j.eta) parts.push(`quedan ${fmt.eta(j.eta)}`);
    }
  } else if (j.status === "completed") {
    parts.push(fmt.bytes(j.file_size));
  }
  return parts;
}

function jobActions(j, compact = false) {
  const out = [];
  if (ACTIVE.has(j.status)) out.push(`<button class="btn btn-ghost btn-sm" data-cancel="${j.id}">${icon("x")}Cancelar</button>`);
  if (j.status === "completed" && state.desktop) {
    out.push(state.saved.has(j.id)
      ? `<button class="btn btn-primary btn-sm" data-dreveal="${j.id}">${icon("folder")}Mostrar en carpeta</button>`
      : `<button class="btn btn-primary btn-sm" data-dsave="${j.id}">${icon("download")}Guardar en Descargas</button>`);
  } else if (j.status === "completed") {
    out.push(`<a class="btn btn-primary btn-sm" href="${esc(j.download_url)}" download="${esc(j.file_name || "")}">${icon("download")}Guardar</a>`);
    if (!compact && navigator.canShare && (j.file_size || 0) < 150 * 1024 * 1024) out.push(`<button class="btn btn-sm" data-sharefile="${j.id}">${icon("share")}Compartir</button>`);
  }
  if (["failed", "canceled", "expired"].includes(j.status)) out.push(`<button class="btn btn-sm" data-retry="${j.id}">${icon("retry")}Reintentar</button>`);
  return out.join("");
}

function progressBar(j) {
  if (!ACTIVE.has(j.status)) return "";
  const indet = j.status === "queued" || j.status === "processing" || !j.total_bytes;
  return `<div class="progress ${indet && !j.progress ? "indet" : ""}"><div style="width:${Math.min(100, j.progress || 0)}%"></div></div>`;
}

function renderDownloads() {
  const list = $("#dl-list");
  const jobs = [...state.jobs.values()].sort((a, b) => b.created_at.localeCompare(a.created_at));
  if (!jobs.length) {
    list.innerHTML = `<div class="empty">${icon("download")}<p>Aún no tienes descargas en esta sesión.</p><a class="btn btn-primary" href="#/">Analizar un video</a></div>`;
    return;
  }
  list.innerHTML = jobs.map((j) => {
    const p = platformOf(j.platform);
    return `<div class="dl-item" data-job="${j.id}">
      <div class="dl-icon" style="--c:${esc(p.color)}">${brand(p.key)}</div>
      <div class="dl-main"><div class="dl-title" title="${esc(j.title)}">${esc(j.title || j.url)}</div>
        <div class="dl-sub"><span class="st-${j.status}">${STATUS[j.status] || j.status}</span><span>${esc(j.option_label)}</span><span>${esc(p.name)}</span>${j.file_name ? `<span>${esc(j.file_name)}</span>` : ""}</div>
        ${progressBar(j)}
        <div class="dl-stats">${jobStats(j).map((s) => `<span>${esc(s)}</span>`).join("")}</div>
        ${j.error && j.status !== "completed" ? `<div class="dl-error">${esc(j.error)}</div>` : ""}
      </div>
      <div class="dl-actions">${jobActions(j)}</div></div>`;
  }).join("");
}

function renderDock() {
  const jobs = [...state.jobs.values()].sort((a, b) => b.created_at.localeCompare(a.created_at));
  const recent = jobs.filter((j) => ACTIVE.has(j.status) || (j.status === "completed" && Date.now() - new Date(j.finished_at || 0) < 10 * 60e3)).slice(0, 5);
  const activeCount = jobs.filter((j) => ACTIVE.has(j.status)).length;
  const badge = $("#dl-count");
  badge.hidden = !activeCount;
  badge.textContent = activeCount;
  const onDownloads = (location.hash || "#/").startsWith("#/descargas");
  const dock = $("#dock");
  dock.hidden = !state.prefs.dock || onDownloads || !recent.length || sessionStorage.getItem("vdp:dock-hidden") === "1";
  if (dock.hidden) return;
  $("#dock-title").textContent = activeCount ? `${activeCount} descarga${activeCount > 1 ? "s" : ""} en curso` : "Descargas listas";
  $("#dock-body").innerHTML = recent.map((j) => `<div class="mini" data-job="${j.id}">
      <div class="row"><b title="${esc(j.title)}">${esc(j.title || j.option_label)}</b><span>${ACTIVE.has(j.status) && j.status === "running" ? `${Math.round(j.progress)} %` : STATUS[j.status]}</span></div>
      ${progressBar(j)}
      <div class="row" style="margin-top:6px;color:var(--faint)"><span>${esc(j.option_label)} · ${esc(jobStats(j).slice(1, 3).join(" · ") || fmt.bytes(j.file_size))}</span></div>
      <div class="dl-actions" style="margin-top:8px;justify-content:flex-start">${jobActions(j, true)}</div></div>`).join("");
}

function renderJobs() {
  renderDock();
  if (!$('[data-view="downloads"]').hidden) renderDownloads();
}

async function onJobAction(e) {
  const c = e.target.closest("[data-cancel]");
  const r = e.target.closest("[data-retry]");
  const s = e.target.closest("[data-sharefile]");
  const ds = e.target.closest("[data-dsave]");
  const dr = e.target.closest("[data-dreveal]");
  if (ds) { ds.disabled = true; const job = state.jobs.get(ds.dataset.dsave) || { id: ds.dataset.dsave }; await desktopSave(job); return; }
  if (dr) { await desktopReveal(dr.dataset.dreveal); return; }
  try {
    if (c) { c.disabled = true; const { job } = await api(`/api/downloads/${c.dataset.cancel}/cancel`, { method: "POST" }); upsertJob(job); }
    if (r) { r.disabled = true; const { job } = await api(`/api/downloads/${r.dataset.retry}/retry`, { method: "POST" }); upsertJob(job); ensurePolling(); toast("Reintentando la descarga…", "info", 2500); }
    if (s) shareFile(state.jobs.get(s.dataset.sharefile), s);
  } catch (err) { toast(err.message, "err"); }
  renderJobs();
}

// ------------------------------------------------------------ anuncios por descarga
function priceLabel(b) {
  if (!b) return "$5";
  const n = b.price_cents / 100;
  return `$${Number.isInteger(n) ? n : n.toFixed(2)}${b.currency && b.currency !== "usd" ? ` ${b.currency.toUpperCase()}` : ""}`;
}

function runAdGate(gate) {
  // Muestra los anuncios uno tras otro. El servidor mide el tiempo de cada uno: no se pueden saltar.
  return new Promise((resolve) => {
    const node = $("#adgate-tpl").content.cloneNode(true);
    document.body.append(node);
    const root = document.body.lastElementChild;
    hydrateIcons(root);
    const frame = $("iframe", root), btn = $("[data-continue]", root), label = $("[data-label]", root);
    $("[data-total]", root).textContent = gate.required;
    $("[data-price]", root).textContent = priceLabel(state.me?.billing);
    $("[data-steps]", root).innerHTML = gate.ads.map(() => "<span><i></i></span>").join("");
    let timer = null, index = gate.completed || 0, closed = false;
    const finish = (value) => { if (closed) return; closed = true; clearInterval(timer); root.remove(); document.removeEventListener("keydown", onKey); resolve(value); };
    const onKey = (e) => { if (e.key === "Escape") finish(null); };
    document.addEventListener("keydown", onKey);
    $("[data-close]", root).addEventListener("click", () => finish(null));
    $("[data-close-link]", root).addEventListener("click", () => finish(null));

    const bars = () => $$("[data-steps] i", root);
    async function show(i) {
      $("[data-n]", root).textContent = i + 1;
      frame.src = gate.ads[i].url;
      btn.disabled = true;
      btn.querySelector(".spinner")?.removeAttribute("hidden");
      let info;
      try { info = await api(`/api/ads/gate/${gate.gate_id}/start/${i}`, { method: "POST" }); }
      catch (err) { toast(err.message, "err"); finish(null); return; }
      let left = Math.ceil(info.remaining);
      const total = gate.seconds;
      const tick = () => {
        label.textContent = left > 0 ? `Espera ${left} s` : (i + 1 < gate.required ? "Siguiente anuncio" : "Descargar ahora");
        bars()[i].style.width = `${Math.min(100, ((total - Math.max(left, 0)) / total) * 100)}%`;
        if (left <= 0) { clearInterval(timer); btn.disabled = false; btn.querySelector(".spinner")?.setAttribute("hidden", ""); btn.focus(); }
        left--;
      };
      clearInterval(timer);
      tick();
      timer = setInterval(tick, 1000);
    }
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        await api(`/api/ads/gate/${gate.gate_id}/complete/${index}`, { method: "POST" });
      } catch (err) {
        if (err.code === "too_early") { toast(err.message, "info", 2000); setTimeout(() => (btn.disabled = false), 1000); return; }
        toast(err.message, "err"); finish(null); return;
      }
      bars()[index].style.width = "100%";
      index++;
      if (index >= gate.required) finish(gate.gate_id);
      else show(index);
    });
    bars().slice(0, index).forEach((b) => (b.style.width = "100%"));
    if (index >= gate.required) finish(gate.gate_id); else show(index);
  });
}

// ------------------------------------------------------------ Premium
async function renderDesktopPremium(view) {
  let info, me;
  try { [info, me] = await Promise.all([api("/api/desktop/info"), api("/api/me")]); state.me = me; updatePremiumBtn(me); }
  catch (err) { view.innerHTML = `<div class="empty">${esc(err.message)}</div>`; return; }
  const lic = info.license, price = priceLabel(me.billing);
  const box = lic.active
    ? `<div class="restore card"><h3 style="margin-top:0">${icon("check")} Premium activo en este equipo</h3>
        <p style="color:var(--muted)">Código ${esc(lic.code_hint || "")}${lic.period_end ? ` · se renueva o termina el ${fmt.date(lic.period_end)}` : ""}.</p>
        <button class="btn btn-ghost" id="lic-refresh">${icon("retry")}Comprobar ahora</button>
        <button class="btn btn-ghost" id="lic-off">${icon("x")}Quitar de este equipo</button>
        <p class="pay-note" style="text-align:left">Quitarlo libera el puesto para usar tu código en otro equipo (máximo 3).</p></div>`
    : `<div class="restore card"><h3 style="margin-top:0;display:flex;gap:8px;align-items:center">${icon("key")}Activa Premium con tu código</h3>
        <p style="color:var(--muted);margin-top:0">Compra Premium en la web (PayPal o tarjeta, ${price}/mes). Al pagar recibes un código <b>VDP-XXXX-XXXX-XXXX</b>; escríbelo aquí.</p>
        <form id="lic-form"><input id="lic-code" placeholder="VDP-XXXX-XXXX-XXXX" autocomplete="off" maxlength="32" required><button class="btn btn-primary">Activar</button></form>
        <p style="margin-top:14px"><button class="btn btn-lg btn-primary" id="buy-web" style="width:100%">${icon("gem")}Comprar Premium en la web · ${price}/mes</button></p></div>`;
  view.innerHTML = `<div class="premium-hero"><span class="eyebrow">${icon("gem")} Premium</span><h1>Descarga sin anuncios</h1>
      <p>La versión gratuita muestra 2 anuncios antes de cada descarga. Con Premium descargas al instante, en la máxima calidad y con prioridad.</p></div>
    ${box}
    <p style="text-align:center;color:var(--faint);font-size:.82rem;margin-top:22px">Versión ${esc(info.version)} · <a href="#" data-open="terms">Términos</a> · <a href="#" data-open="privacy">Privacidad</a></p>`;
  $("#buy-web", view)?.addEventListener("click", () => api("/api/desktop/open/premium", { method: "POST" }).catch((e) => toast(e.message, "err")));
  $$("[data-open]", view).forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); api(`/api/desktop/open/${a.dataset.open}`, { method: "POST" }).catch(() => {}); }));
  $("#lic-form", view)?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const b = e.target.querySelector("button"); b.disabled = true;
    try { await api("/api/desktop/license/activate", { method: "POST", body: { code: $("#lic-code").value } }); toast("¡Premium activado en este equipo!", "ok"); renderPremium(); }
    catch (err) { toast(err.message, "err"); b.disabled = false; }
  });
  $("#lic-refresh", view)?.addEventListener("click", async () => {
    try { const r = await api("/api/desktop/license/refresh", { method: "POST" }); toast(r.active ? "Tu Premium sigue activo." : "Tu suscripción ya no está activa.", r.active ? "ok" : "err"); renderPremium(); }
    catch (err) { toast(err.message, "err"); }
  });
  $("#lic-off", view)?.addEventListener("click", async () => {
    if (!confirm("¿Quitar Premium de este equipo? Podrás activarlo de nuevo con tu código.")) return;
    await api("/api/desktop/license/deactivate", { method: "POST" }).catch(() => {}); renderPremium();
  });
}

async function renderPremium() {
  const view = $("#premium-view");
  if (state.desktop) return renderDesktopPremium(view);
  const q = hashQuery();
  let banner = "";
  if (q.get("checkout") === "success" && q.get("txn")) {
    // Paddle: la suscripción puede tardar unos segundos en crearse tras el pago
    view.innerHTML = `<div class="empty">Confirmando tu pago…</div>`;
    banner = `<div class="notice banner">${icon("info")}<div>Estamos confirmando tu pago; Premium se activará en unos minutos. Recarga esta página más tarde.</div></div>`;
    for (let i = 0; i < 8; i++) {
      try {
        await api(`/api/billing/paddle/confirm/${encodeURIComponent(q.get("txn"))}`, { method: "POST" });
        banner = `<div class="notice info banner">${icon("check")}<div><b>¡Pago completado!</b> Premium está activo en este navegador. Guarda tu código de acceso para usarlo en otros dispositivos.</div></div>`;
        break;
      } catch (err) {
        if (err.code !== "payment_pending") { banner = `<div class="notice banner">${icon("alert")}<div>${esc(err.message)}</div></div>`; break; }
        await new Promise((r) => setTimeout(r, 2500));
      }
    }
    history.replaceState(null, "", "#/premium");
  } else if (q.get("checkout") === "success" && !q.get("session_id")) {
    banner = `<div class="notice info banner">${icon("check")}<div><b>¡Pago completado!</b> Premium está activo en este navegador. Guarda tu código de acceso para usarlo en otros dispositivos.</div></div>`;
    history.replaceState(null, "", "#/premium");
  } else if (q.get("checkout") === "error") {
    banner = `<div class="notice banner">${icon("alert")}<div>No pudimos confirmar el pago${q.get("code") === "forbidden" ? " para este navegador" : ""}. Si se realizó el cobro, Premium se activará en unos minutos; si no, inténtalo de nuevo.</div></div>`;
    history.replaceState(null, "", "#/premium");
  } else if (q.get("checkout") === "success" && q.get("session_id")) {
    try {
      await api(`/api/billing/confirm/${encodeURIComponent(q.get("session_id"))}`, { method: "POST" });
      banner = `<div class="notice info banner">${icon("check")}<div><b>¡Pago completado!</b> Premium está activo en este navegador. Guarda tu código de acceso para usarlo en otros dispositivos.</div></div>`;
    } catch (err) {
      banner = `<div class="notice banner">${icon("info")}<div>${esc(err.code === "payment_pending" ? "Estamos confirmando tu pago; recarga en unos segundos." : err.message)}</div></div>`;
    }
    history.replaceState(null, "", "#/premium");
  } else if (q.get("checkout") === "cancel") {
    banner = `<div class="notice banner">${icon("info")}<div>El pago se canceló. No se realizó ningún cargo.</div></div>`;
    history.replaceState(null, "", "#/premium");
  }
  let st;
  try {
    const [status, me] = await Promise.all([api("/api/billing/status"), api("/api/me")]);
    st = status; state.me = me; renderAds(me.ads || []); updatePremiumBtn(me);
  } catch (err) { view.innerHTML = `<div class="empty">${esc(err.message)}</div>`; return; }
  const b = st.billing, price = priceLabel(b), sub = st.subscription;
  const ads = state.me?.ad_seconds ? ` de ${state.me.ad_seconds} s` : "";
  let premiumAction;
  if (st.premium) {
    premiumAction = `<button class="btn btn-lg" disabled>${icon("check")}Tu plan actual</button>`;
  } else if (b.enabled) {
    const providers = b.providers || [];
    premiumAction = providers.map((p, i) => p === "paypal"
      ? `<button class="btn btn-lg btn-paypal" data-subscribe="paypal"><b>Pay</b><b class="pp2">Pal</b>&nbsp;· Suscribirme por ${price}/mes</button>
         <p class="pay-note">Paga con tu cuenta PayPal${providers.includes("paddle") ? "" : " o, en la mayoría de países, con tarjeta de débito/crédito sin crear cuenta"}.</p>`
      : p === "paddle"
      ? `<button class="btn btn-primary btn-lg" data-subscribe="paddle" style="margin-top:8px">${icon("card")}Pagar con tarjeta · ${price}/mes</button>
         <p class="pay-note">Visa, Mastercard, Amex y otras. Pago seguro procesado por Paddle.</p>`
      : `<button class="btn ${i === 0 ? "btn-primary" : ""} btn-lg" data-subscribe="stripe" style="margin-top:8px">${icon("card")}Pagar con tarjeta (Stripe)</button>`).join("");
  } else {
    premiumAction = `<button class="btn btn-lg" disabled>Pagos no disponibles en este momento</button>`;
  }
  view.innerHTML = `${banner}
    <div class="premium-hero"><span class="eyebrow">${icon("gem")} Premium</span><h1>Descarga sin anuncios</h1>
      <p>El plan gratuito muestra 2 anuncios antes de cada descarga. Con Premium descargas al instante por ${price} al mes. Cancela cuando quieras.</p></div>
    <div class="premium-grid">
      <div class="plan-card">
        <h3>Gratuito</h3><div class="price">$0</div><div class="muted">Con anuncios</div>
        <ul class="feat">
          <li>${icon("check")}<span>Video, sin audio y MP3</span></li>
          <li>${icon("check")}<span>Hasta ${esc(String(state.me?.plan?.name === "free" ? state.me.plan.max_height : 1080))}p</span></li>
          <li class="no">${icon("x")}<span>2 anuncios${ads} antes de cada descarga</span></li>
          <li class="no">${icon("x")}<span>Límite de descargas diarias</span></li>
        </ul>
        <button class="btn btn-lg" ${st.premium ? "" : "disabled"}>${st.premium ? "Incluido" : "Tu plan actual"}</button>
      </div>
      <div class="plan-card featured">
        <span class="ribbon">RECOMENDADO</span>
        <h3>${icon("gem")}Premium</h3><div class="price">${price}<small> /mes</small></div><div class="muted">Cobro mensual automático · cancela cuando quieras</div>
        <ul class="feat">
          <li>${icon("check")}<span><b>Sin anuncios</b>: la descarga empieza al instante</span></li>
          <li>${icon("check")}<span>Resoluciones altas (2K, 4K, 8K cuando existan)</span></li>
          <li>${icon("check")}<span>Prioridad en la cola de procesamiento</span></li>
          <li>${icon("check")}<span>Más descargas diarias y archivos más grandes</span></li>
          <li>${icon("check")}<span>Úsalo hasta en 3 navegadores con tu código</span></li>
        </ul>
        ${premiumAction}
      </div>
    </div>
    ${sub ? `<div class="panel-like restore card" style="margin-top:22px">
      <h3 style="margin-top:0">Tu suscripción</h3>
      <p style="color:var(--muted);margin:0">Estado: <b>${esc({ active: "Activa", trialing: "En prueba", past_due: "Pago pendiente", canceled: "Cancelada", unpaid: "Impaga", incomplete: "Incompleta" }[sub.status] || sub.status)}</b>
        ${sub.current_period_end ? ` · ${sub.cancel_at_period_end ? "termina" : "se renueva"} el ${fmt.date(sub.current_period_end)}` : ""}</p>
      <p style="margin:14px 0 4px;color:var(--muted)">Código de acceso (úsalo para activar Premium en otro navegador o si borras las cookies):</p>
      <div class="code-box"><code id="access-code">${esc(sub.access_code)}</code><button class="btn btn-sm" id="copy-code">${icon("copy")}Copiar</button></div>
      ${sub.can_manage ? `<button class="btn btn-ghost" id="manage">${icon("settings")}${sub.provider === "paddle" ? "Cambiar tarjeta o ver facturas" : "Administrar o cancelar suscripción"}</button>` : ""}
      ${sub.can_cancel ? `<button class="btn btn-ghost" id="cancel-sub">${icon("x")}Cancelar suscripción</button>
        ${sub.provider === "paypal" ? `<p class="pay-note" style="text-align:left">También puedes cancelarla en PayPal → Configuración → Pagos → Pagos automáticos.</p>` : ""}` : ""}
      ${sub.provider !== "stripe" && sub.cancel_at_period_end ? `<p class="pay-note" style="text-align:left">Cancelada: no se te volverá a cobrar y conservas Premium hasta la fecha indicada.</p>` : ""}
    </div>` : ""}
    ${!st.premium ? `<div class="restore card"><h3 style="margin-top:0;display:flex;gap:8px;align-items:center">${icon("key")}¿Ya pagaste en otro dispositivo?</h3>
      <form id="restore-form"><input id="restore-code" placeholder="VDP-XXXX-XXXX-XXXX" autocomplete="off" maxlength="32"><button class="btn">Activar con código</button></form></div>` : ""}
    <p style="text-align:center;color:var(--faint);font-size:.82rem;margin-top:22px">Pagos procesados por ${(b.providers || []).map((p) => ({ paypal: "PayPal", paddle: "Paddle", stripe: "Stripe" })[p]).join(" y ") || "terceros"}; no almacenamos datos de tarjeta. Al suscribirte aceptas los <a href="/terminos">Términos</a>.</p>`;

  $$("[data-subscribe]", view).forEach((b) => b.addEventListener("click", async () => {
    b.disabled = true;
    try { const { url } = await api("/api/billing/checkout", { method: "POST", body: { provider: b.dataset.subscribe } }); location.href = url; }
    catch (err) { toast(err.message, "err"); b.disabled = false; }
  }));
  $("#cancel-sub")?.addEventListener("click", async (e) => {
    if (!confirm("¿Cancelar Premium? No se te volverá a cobrar y lo conservas hasta el final del mes pagado.")) return;
    e.target.disabled = true;
    try { await api("/api/billing/cancel", { method: "POST" }); toast("Suscripción cancelada.", "ok"); renderPremium(); }
    catch (err) { toast(err.message, "err"); e.target.disabled = false; }
  });
  $("#manage")?.addEventListener("click", async () => {
    try { const { url } = await api("/api/billing/portal", { method: "POST" }); location.href = url; }
    catch (err) { toast(err.message, "err"); }
  });
  $("#copy-code")?.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText($("#access-code").textContent); toast("Código copiado.", "ok", 2000); }
    catch { toast("Selecciona el código y cópialo manualmente.", "info"); }
  });
  $("#restore-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try { await api("/api/billing/restore", { method: "POST", body: { code: $("#restore-code").value } }); toast("¡Premium activado en este navegador!", "ok"); renderPremium(); }
    catch (err) { toast(err.message, "err"); }
  });
}

function updatePremiumBtn(me) {
  const btn = $("#premium-btn");
  const premium = me?.plan?.name === "premium";
  btn.classList.toggle("is-premium", premium);
  btn.querySelector(".lbl").textContent = premium ? "Premium activo" : "Premium";
  btn.title = premium ? "Premium activo" : `Quitar anuncios por ${priceLabel(me?.billing)}/mes`;
}

// ------------------------------------------------------------ historial
async function loadHistory(reset) {
  if (reset) state.historyPage = 1;
  const wrap = $("#history-wrap");
  if (reset) wrap.innerHTML = `<div class="empty"><span class="spinner" style="display:inline-block"></span></div>`;
  try {
    const data = await api(`/api/history?page=${state.historyPage}&size=20`);
    const rows = data.items.map((j) => {
      const p = platformOf(j.platform);
      return `<tr data-row="${j.id}">
        <td class="title-cell"><div title="${esc(j.title)}">${esc(j.title || j.url)}</div><small>${esc(j.option_label)}</small></td>
        <td data-label="Plataforma"><span style="color:${esc(p.color)};display:inline-flex;gap:6px;align-items:center">${brand(p.key)}<span style="color:var(--text)">${esc(p.name)}</span></span></td>
        <td data-label="Fecha">${fmt.date(j.created_at)}</td>
        <td data-label="Archivo" style="max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(j.file_name || "—")}</td>
        <td data-label="Tamaño">${fmt.bytes(j.file_size ?? j.estimated_bytes)}</td>
        <td data-label="Estado"><span class="chip ${j.status}">${STATUS[j.status] || j.status}</span></td>
        <td style="text-align:right;white-space:nowrap">
          ${j.status === "completed" ? (state.desktop
            ? `<button class="btn btn-sm" data-dsave="${j.id}" title="Guardar en Descargas">${icon("download")}</button>`
            : `<a class="btn btn-sm" href="${esc(j.download_url)}" download title="Guardar">${icon("download")}</a>`) : ""}
          ${["failed", "canceled", "expired"].includes(j.status) ? `<button class="btn btn-sm" data-retry="${j.id}" title="Reintentar">${icon("retry")}</button>` : ""}
          <button class="btn btn-ghost btn-sm" data-delete="${j.id}" title="Borrar del historial" aria-label="Borrar">${icon("trash")}</button></td></tr>`;
    }).join("");
    if (reset) {
      wrap.innerHTML = data.items.length ? `<table class="hist-table"><thead><tr><th>Video</th><th>Plataforma</th><th>Fecha</th><th>Archivo</th><th>Tamaño</th><th>Estado</th><th></th></tr></thead><tbody>${rows}</tbody></table>`
        : `<div class="empty">${icon("history")}<p>El historial está vacío.</p></div>`;
    } else {
      $("tbody", wrap)?.insertAdjacentHTML("beforeend", rows);
    }
    $("#history-more").hidden = !data.has_more;
    $("#clear-history").hidden = !data.items.length && reset;
  } catch (err) {
    wrap.innerHTML = `<div class="empty">${icon("alert")}<p>${esc(err.message)}</p></div>`;
  }
}

async function onHistoryClick(e) {
  const del = e.target.closest("[data-delete]");
  if (del) {
    try {
      await api(`/api/history/${del.dataset.delete}`, { method: "DELETE" });
      del.closest("tr").remove();
      state.jobs.delete(del.dataset.delete); persistJobIds(); renderJobs();
      if (!$("#history-wrap tbody tr")) loadHistory(true);
    } catch (err) { toast(err.message, "err"); }
    return;
  }
  if (e.target.closest("[data-dsave]")) { await onJobAction(e); return; }
  if (e.target.closest("[data-retry]")) { await onJobAction(e); loadHistory(true); }
}

// ------------------------------------------------------------ configuración
async function openSettings() {
  const node = $("#settings-tpl").content.cloneNode(true);
  document.body.append(node);
  const root = document.body.lastElementChild;
  hydrateIcons(root);
  const close = () => { root.remove(); document.removeEventListener("keydown", onKey); $("#settings-btn").focus(); };
  const onKey = (e) => { if (e.key === "Escape") close(); };
  document.addEventListener("keydown", onKey);
  root.addEventListener("click", (e) => { if (e.target === root || e.target.closest("button[data-close], [data-close-link]")) close(); });
  const p = state.prefs;
  $("#s-autosave", root).checked = p.autosave;
  $("#s-notify", root).checked = p.notify;
  $("#s-quality", root).value = p.quality;
  $("#s-dock", root).checked = p.dock;
  $("#s-autosave", root).onchange = (e) => { p.autosave = e.target.checked; savePrefs(); };
  $("#s-quality", root).onchange = (e) => { p.quality = e.target.value; savePrefs(); };
  $("#s-dock", root).onchange = (e) => { p.dock = e.target.checked; savePrefs(); renderDock(); };
  $("#s-notify", root).onchange = async (e) => {
    if (e.target.checked && "Notification" in window) {
      const perm = await Notification.requestPermission();
      if (perm !== "granted") { e.target.checked = false; toast("El navegador no permitió las notificaciones.", "err"); }
    } else if (e.target.checked) { e.target.checked = false; toast("Tu navegador no admite notificaciones.", "err"); }
    p.notify = e.target.checked; savePrefs();
  };
  $(".modal [data-close]", root).focus();
  try {
    state.me = await api("/api/me");
    const m = state.me;
    $("#s-plan", root).textContent = m.plan.name === "premium" ? "Premium" : "Gratuito (2 anuncios por descarga)";
    $("#s-upgrade", root).textContent = m.plan.name === "premium" ? "Administrar suscripción" : `Quitar anuncios por ${priceLabel(m.billing)}/mes`;
    $("#s-usage", root).textContent = `${m.downloads_today} / ${m.plan.daily_downloads}`;
    $("#s-meter", root).style.width = `${Math.min(100, (m.downloads_today / m.plan.daily_downloads) * 100)}%`;
  } catch { /* opcional */ }
}

// ------------------------------------------------------------ anuncios
function renderAds(slots) {
  $$("[data-ad]").forEach((el) => {
    const slot = el.dataset.ad;
    if (!slots.includes(slot)) { el.hidden = true; el.innerHTML = ""; return; }
    el.hidden = false;
    el.innerHTML = `<div class="ad-wrap"><iframe title="Publicidad" src="/api/ad/${encodeURIComponent(slot)}" loading="lazy"
      sandbox="allow-scripts allow-popups allow-popups-to-escape-sandbox" referrerpolicy="no-referrer"></iframe></div>`;
  });
}

// ------------------------------------------------------------ pegar / multi
async function onPaste() {
  const target = $("#url-multi").hidden ? $("#url-input") : $("#url-multi");
  try {
    if (!navigator.clipboard?.readText) throw new Error("no-clipboard");
    const text = (await navigator.clipboard.readText()).trim();
    if (!text) { toast("El portapapeles está vacío.", "info"); return; }
    target.value = target === $("#url-multi") && target.value ? `${target.value.trim()}\n${text}` : text;
    updateDetectChip();
    setError(null);
    const p = detectPlatform(text);
    if (target === $("#url-input") && p && !p.unknown) $("#analyze-form").requestSubmit();
  } catch {
    target.focus();
    toast("Tu navegador no permite leer el portapapeles: mantén presionado el campo y elige “Pegar”.", "info", 5000);
  }
}

function toggleMulti() {
  const single = $("#url-input"), multi = $("#url-multi");
  const toMulti = multi.hidden;
  if (toMulti) { multi.value = single.value; } else { single.value = multi.value.split(/\s+/).filter(Boolean)[0] || ""; }
  multi.hidden = !toMulti; single.hidden = toMulti;
  $("#multi-toggle span:last-child").textContent = toMulti ? "Un solo enlace" : "Varios enlaces";
  (toMulti ? multi : single).focus();
  updateDetectChip();
}

// ------------------------------------------------------------ app de escritorio
async function setupDesktop() {
  state.desktop = true;
  document.body.classList.add("is-desktop");
  renderJobs();
  const head = $('[data-view="downloads"] .page-head');
  if (head && !$("#open-folder")) {
    head.insertAdjacentHTML("beforeend", `<button class="btn btn-sm" id="open-folder">${icon("folder")}Abrir carpeta de descargas</button>`);
    $("#open-folder").addEventListener("click", () => api("/api/desktop/open-folder", { method: "POST" }).catch((e) => toast(e.message, "err")));
    head.querySelector("p").textContent = "Progreso en tiempo real. Al terminar, cada archivo se guarda en tu carpeta Descargas › Video Downloader Pro.";
  }
  if ($('[data-view="premium"]:not([hidden])')) renderPremium();
  try {
    const info = await api("/api/desktop/info");
    if (info.update) {
      const bar = document.createElement("div");
      bar.className = "notice info banner update-bar";
      bar.innerHTML = `${icon("download")}<div>Hay una nueva versión (${esc(info.update.version)}). <a href="#" id="get-update">Descargar actualización</a></div>`;
      $("main").prepend(bar);
      $("#get-update").addEventListener("click", (e) => { e.preventDefault(); api("/api/desktop/open/update", { method: "POST" }).catch(() => {}); });
    }
  } catch { /* sin información de actualización */ }
}

// ------------------------------------------------------------ arranque
async function init() {
  $("#year").textContent = new Date().getFullYear();
  hydrateIcons();
  $("#analyze-form").addEventListener("submit", onAnalyze);
  $("#paste-btn").addEventListener("click", onPaste);
  $("#multi-toggle").addEventListener("click", toggleMulti);
  $("#url-input").addEventListener("input", () => { updateDetectChip(); setError(null); });
  $("#url-multi").addEventListener("input", updateDetectChip);
  $("#results").addEventListener("click", onResultsClick);
  $("#dl-list").addEventListener("click", onJobAction);
  $("#dock-body").addEventListener("click", onJobAction);
  $("#history-wrap").addEventListener("click", onHistoryClick);
  $("#history-more").addEventListener("click", () => { state.historyPage++; loadHistory(false); });
  $("#clear-history").addEventListener("click", async () => {
    if (!confirm("¿Borrar todo el historial? Las descargas en curso se cancelarán.")) return;
    try { await api("/api/history", { method: "DELETE" }); state.jobs.clear(); persistJobIds(); renderJobs(); loadHistory(true); toast("Historial borrado.", "ok"); }
    catch (err) { toast(err.message, "err"); }
  });
  $("#settings-btn").addEventListener("click", openSettings);
  $("#dock-close").addEventListener("click", () => { sessionStorage.setItem("vdp:dock-hidden", "1"); renderDock(); });
  $("#menu-btn").addEventListener("click", () => {
    const open = $("#nav").classList.toggle("open");
    $("#menu-btn").setAttribute("aria-expanded", String(open));
  });
  window.addEventListener("hashchange", route);
  document.addEventListener("visibilitychange", () => { if (!document.hidden && state.pollTimer) { clearTimeout(state.pollTimer); state.pollTimer = null; ensurePolling(); } });

  // Enlace compartido hacia la app (?url=...) — p. ej. desde la hoja de compartir del móvil
  const shared = new URLSearchParams(location.search).get("url") || new URLSearchParams(location.search).get("text");
  await loadPlatforms();
  route();
  restoreJobs();
  api("/api/me").then((me) => {
    state.me = me;
    if (me.desktop) setupDesktop();
    $("#ttl-label").textContent = me.limits.file_ttl_minutes;
    renderAds(me.ads || []);
    updatePremiumBtn(me);
  }).catch(() => {});
  if (shared) {
    $("#url-input").value = shared;
    history.replaceState(null, "", location.pathname + location.hash);
    updateDetectChip();
    $("#analyze-form").requestSubmit();
  }
}

init();
