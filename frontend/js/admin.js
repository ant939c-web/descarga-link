import { api, esc, fmt } from "./api.js";
import { icon } from "./ui-icons.js";
import { BRAND_PATHS } from "./brand-icons.js";

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const content = () => $("#content");
const STATUS = { queued: "En cola", running: "Descargando", processing: "Procesando", completed: "Completada", failed: "Fallida", canceled: "Cancelada", expired: "Expirada" };

function hydrate(root = document) {
  $$("[data-icon]", root).forEach((el) => { if (!el.dataset.h) { el.insertAdjacentHTML("afterbegin", icon(el.dataset.icon)); el.dataset.h = 1; } });
}
function toast(msg, type = "ok") {
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.innerHTML = `${icon(type === "ok" ? "check" : "alert")}<div>${esc(msg)}</div>`;
  $("#toasts").append(el);
  setTimeout(() => el.remove(), 4000);
}
const brand = (k) => BRAND_PATHS[k] ? `<svg class="brand-icon" viewBox="0 0 24 24"><path d="${BRAND_PATHS[k]}"/></svg>` : icon("film");

async function guarded(fn) {
  try { return await fn(); } catch (e) {
    if (e.status === 401) { showLogin(); return; }
    toast(e.message, "err");
  }
}

// ------------------------------------------------------------ secciones
const sections = {
  async stats() {
    const s = await api("/api/admin/stats");
    const st = s.jobs_by_status || {};
    const maxP = Math.max(1, ...s.platforms.map((p) => p.downloads));
    const byDay = Object.fromEntries(s.daily.map((d) => [d.date, d.downloads]));
    const days = [...Array(14)].map((_, i) => { const d = new Date(Date.now() - (13 - i) * 864e5).toISOString().slice(0, 10); return { date: d, downloads: byDay[d] || 0 }; });
    const maxD = Math.max(1, ...days.map((d) => d.downloads));
    const an = Object.fromEntries(s.analyses.map((a) => [a.platform, a]));
    const pct = s.storage.quota_bytes ? Math.round((s.storage.used_bytes / s.storage.quota_bytes) * 100) : 0;
    content().innerHTML = `
      <div class="kpis">
        <div class="kpi"><small>Usuarios</small><div>${s.users_total}</div><span>${s.users_active} activos · ${s.users_premium} premium</span></div>
        <div class="kpi"><small>Descargas</small><div>${s.jobs_total}</div><span>${st.completed || 0} completadas · ${st.failed || 0} fallidas</span></div>
        <div class="kpi"><small>En proceso</small><div>${s.queue.running}</div><span>${s.queue.queued} en cola</span></div>
        <div class="kpi"><small>Almacenamiento</small><div>${fmt.bytes(s.storage.used_bytes)}</div><span>${pct}% de ${fmt.bytes(s.storage.quota_bytes)} · disco libre ${fmt.bytes(s.storage.disk_free_bytes)}</span></div>
        <div class="kpi"><small>Procesado (14 días)</small><div>${fmt.bytes(s.bytes_processed)}</div><span>archivos entregados</span></div>
        <div class="kpi"><small>Ingresos mensuales</small><div>$${(s.monetization.mrr_cents / 100).toFixed(2)}</div><span>${s.monetization.subscriptions_active} suscripciones activas${s.monetization.billing_enabled ? "" : " · pagos sin configurar"}</span></div>
        <div class="kpi"><small>Anuncios vistos (14 días)</small><div>${s.monetization.ad_views}</div><span>${s.monetization.ad_gates_completed} descargas con anuncios</span></div>
        <div class="kpi"><small>Errores 24 h</small><div>${s.errors_24h}</div><span><a href="#" data-goto="errors">ver registro</a></span></div>
      </div>
      <div class="panel"><h3>${icon("chart")}Descargas por día</h3>
        ${s.daily.length ? `<div class="cols">${days.map((d) => `<div style="height:${(d.downloads / maxD) * 100}%" data-tip="${esc(d.date)}: ${d.downloads}"></div>`).join("")}</div>` : `<p style="color:var(--faint)">Sin datos todavía.</p>`}</div>
      <div class="panel"><h3>${icon("layers")}Plataformas más utilizadas (14 días)</h3>
        <div class="bars">${s.platforms.map((p) => `<div class="bar-row"><span style="display:flex;gap:8px;align-items:center">${brand(p.platform)}${esc(p.platform)}</span>
          <div class="track"><div class="fill" style="width:${(p.downloads / maxP) * 100}%"></div></div>
          <span style="text-align:right">${p.downloads} <small style="color:var(--faint)">(${p.completed} ok)</small></span></div>`).join("") || `<p style="color:var(--faint)">Sin datos todavía.</p>`}</div>
        ${s.analyses.length ? `<p style="color:var(--faint);font-size:.84rem;margin:14px 0 0">Análisis: ${s.analyses.map((a) => `${esc(a.platform)} ${a.ok}/${a.total} correctos`).join(" · ")}</p>` : ""}</div>
      <div class="panel"><h3>${icon("database")}Mantenimiento</h3><button class="btn btn-sm" id="run-cleanup">${icon("trash")}Limpiar archivos expirados ahora</button></div>`;
    $("#run-cleanup").onclick = () => guarded(async () => { const r = await api("/api/admin/cleanup", { method: "POST" }); toast(`Archivos eliminados: ${r.expired_files}, carpetas huérfanas: ${r.orphan_dirs}`); });
    $("[data-goto]")?.addEventListener("click", (e) => { e.preventDefault(); show("errors"); });
  },

  async downloads(page = 1) {
    const status = $("#f-status")?.value || "", platform = $("#f-platform")?.value || "";
    const d = await api(`/api/admin/downloads?page=${page}&status=${encodeURIComponent(status)}&platform=${encodeURIComponent(platform)}`);
    content().innerHTML = `<div class="panel"><h3>${icon("download")}Descargas realizadas</h3>
      <div class="toolbar"><select id="f-status"><option value="">Todos los estados</option>${Object.entries(STATUS).map(([k, v]) => `<option value="${k}" ${k === status ? "selected" : ""}>${v}</option>`).join("")}</select>
        <input id="f-platform" placeholder="Plataforma (p. ej. tiktok)" value="${esc(platform)}"><button class="btn btn-sm" id="f-apply">Filtrar</button></div>
      <div class="table-wrap"><table class="table"><thead><tr><th>Fecha</th><th>Plataforma</th><th>Título / URL</th><th>Opción</th><th>Estado</th><th>Tamaño</th><th>Usuario / IP</th><th></th></tr></thead><tbody>
      ${d.items.map((j) => `<tr><td>${fmt.date(j.created_at)}</td><td>${esc(j.platform)}</td><td class="trunc" title="${esc(j.url)}">${esc(j.title || j.url)}<br><small style="color:var(--faint)">${esc(j.url)}</small></td>
        <td>${esc(j.option)}</td><td><span class="chip ${j.status}">${STATUS[j.status] || j.status}</span>${j.error ? `<br><small style="color:#fca5a5">${esc(j.error)}</small>` : ""}</td><td>${fmt.bytes(j.file_size)}</td>
        <td><small>${esc(j.user_id.slice(0, 8))}<br>${esc(j.ip || "")}</small></td>
        <td>${["queued", "running", "processing"].includes(j.status) ? `<button class="btn btn-ghost btn-sm" data-cancel="${j.id}">Cancelar</button>` : ""}</td></tr>`).join("")}
      </tbody></table></div>${pager(page, d.has_more)}</div>`;
    $("#f-apply").onclick = () => guarded(() => sections.downloads(1));
    bindPager((p) => sections.downloads(p));
    $$("[data-cancel]").forEach((b) => (b.onclick = () => guarded(async () => { await api(`/api/admin/downloads/${b.dataset.cancel}/cancel`, { method: "POST" }); sections.downloads(page); })));
  },

  async users(page = 1) {
    const q = $("#u-q")?.value || "";
    const d = await api(`/api/admin/users?page=${page}&q=${encodeURIComponent(q)}`);
    content().innerHTML = `<div class="panel"><h3>${icon("user")}Usuarios (visitantes anónimos identificados por cookie)</h3>
      <div class="toolbar"><input id="u-q" placeholder="Buscar ID, IP o nota" value="${esc(q)}"><button class="btn btn-sm" id="u-search">Buscar</button></div>
      <div class="table-wrap"><table class="table"><thead><tr><th>ID</th><th>Plan</th><th>Descargas</th><th>Última IP</th><th>Último acceso</th><th>Nota</th><th>Estado</th></tr></thead><tbody>
      ${d.items.map((u) => `<tr data-user="${u.id}"><td><code>${esc(u.id.slice(0, 12))}</code></td>
        <td><select data-plan><option value="free" ${u.plan === "free" ? "selected" : ""}>Gratuito</option><option value="premium" ${u.plan === "premium" ? "selected" : ""}>Premium</option></select></td>
        <td>${u.downloads}</td><td>${esc(u.last_ip || "")}</td><td>${fmt.date(u.last_seen_at)}</td>
        <td><input data-note value="${esc(u.note || "")}" maxlength="255" style="height:32px;border-radius:8px;border:1px solid var(--border);background:var(--bg-2);color:var(--text);padding:0 8px"></td>
        <td><button class="btn btn-sm ${u.blocked ? "btn-danger" : "btn-ghost"}" data-block>${u.blocked ? "Bloqueado" : "Activo"}</button></td></tr>`).join("")}
      </tbody></table></div>${pager(page, d.has_more)}</div>`;
    $("#u-search").onclick = () => guarded(() => sections.users(1));
    bindPager((p) => sections.users(p));
    $$("tr[data-user]").forEach((tr) => {
      const id = tr.dataset.user;
      const patch = (body) => guarded(async () => { await api(`/api/admin/users/${id}`, { method: "PATCH", body }); toast("Usuario actualizado"); });
      $("[data-plan]", tr).onchange = (e) => patch({ plan: e.target.value });
      $("[data-note]", tr).onchange = (e) => patch({ note: e.target.value });
      $("[data-block]", tr).onclick = async (e) => { const blocked = e.target.textContent === "Activo"; await patch({ blocked }); sections.users(page); };
    });
  },

  async errors(page = 1) {
    const d = await api(`/api/admin/errors?page=${page}`);
    content().innerHTML = `<div class="panel"><h3>${icon("alert")}Registro de errores</h3>
      <div class="toolbar"><button class="btn btn-danger btn-sm" id="e-clear">${icon("trash")}Vaciar registro</button></div>
      <div class="table-wrap"><table class="table"><thead><tr><th>Fecha</th><th>Origen</th><th>Plataforma</th><th>Mensaje</th></tr></thead><tbody>
      ${d.items.map((e) => `<tr><td style="white-space:nowrap">${fmt.date(e.created_at)}</td><td>${esc(e.source)}</td><td>${esc(e.platform || "")}</td>
        <td><details class="err"><summary>${esc(e.message)}</summary>${e.url ? `<p><small>${esc(e.url)}</small></p>` : ""}${e.detail ? `<pre>${esc(e.detail)}</pre>` : ""}<small style="color:var(--faint)">IP ${esc(e.ip || "—")} · usuario ${esc((e.user_id || "—").slice(0, 8))}</small></details></td></tr>`).join("")
        || `<tr><td colspan="4" style="color:var(--faint)">Sin errores registrados.</td></tr>`}
      </tbody></table></div>${pager(page, d.has_more)}</div>`;
    bindPager((p) => sections.errors(p));
    $("#e-clear").onclick = () => confirm("¿Vaciar el registro de errores?") && guarded(async () => { await api("/api/admin/errors", { method: "DELETE" }); sections.errors(1); });
  },

  async adapters() {
    const d = await api("/api/admin/adapters");
    content().innerHTML = `<div class="panel"><h3>${icon("plug")}Adaptadores de plataforma</h3>
      <p style="color:var(--muted);margin-top:0;font-size:.9rem">Una plataforma solo se marca como <b>verificada</b> tras una prueba real: analizar un enlace público y descargar la opción más pequeña desde este servidor.</p>
      <div class="table-wrap"><table class="table"><thead><tr><th>Plataforma</th><th>Estado</th><th>Verificación</th><th>Probar con un enlace público</th></tr></thead><tbody>
      ${d.items.map((a) => {
        const lv = a.last_verification;
        const lvText = lv ? `${lv.verified ? "✅" : "❌"} ${fmt.date(lv.at)}${lv.verified ? "" : ` — ${esc(lv.steps?.at(-1)?.message || "")}`}` : "Nunca probada";
        return `<tr data-key="${a.key}"><td><span style="display:flex;gap:8px;align-items:center;color:${esc(a.color)}">${brand(a.key)}<b style="color:var(--text)">${esc(a.name)}</b></span><small style="color:var(--faint)">${esc(a.extractors.join(", "))}</small></td>
          <td><label class="switch"><input type="checkbox" data-enable ${a.enabled ? "checked" : ""}><span></span></label></td>
          <td><span class="status ${a.verified ? "ok" : "pending"}">${a.verified ? "VERIFICADA" : "SIN VERIFICAR"}</span><br><small style="color:var(--faint)">${lvText}</small></td>
          <td><div style="display:flex;gap:6px"><input data-url placeholder="https://…" style="flex:1;min-width:160px;height:36px;border-radius:9px;border:1px solid var(--border-strong);background:var(--bg-2);color:var(--text);padding:0 10px"><button class="btn btn-sm" data-verify>Verificar</button></div></td></tr>`;
      }).join("")}</tbody></table></div></div>`;
    $$("tr[data-key]").forEach((tr) => {
      const key = tr.dataset.key;
      $("[data-enable]", tr).onchange = (e) => guarded(async () => { await api(`/api/admin/adapters/${key}`, { method: "PATCH", body: { enabled: e.target.checked } }); toast(`${key}: ${e.target.checked ? "activado" : "desactivado"}`); });
      $("[data-verify]", tr).onclick = (e) => guarded(async () => {
        const url = $("[data-url]", tr).value.trim();
        if (!url) return toast("Escribe un enlace público de prueba.", "err");
        e.target.disabled = true; e.target.textContent = "Probando…";
        const r = await api(`/api/admin/adapters/${key}/verify`, { method: "POST", body: { url } });
        toast(r.verified ? `${key} verificado correctamente` : `Falló: ${r.steps.at(-1)?.message || ""}`, r.verified ? "ok" : "err");
        sections.adapters();
      });
    });
  },

  async limits() {
    const s = await api("/api/admin/settings");
    const L = s.limits, P = s.plans, A = s.abuse;
    const num = (id, label, val, hint = "") => `<label class="field">${label}<input type="number" min="0" id="${id}" value="${val}">${hint ? `<small style="color:var(--faint)">${hint}</small>` : ""}</label>`;
    content().innerHTML = `<div class="panel"><h3>${icon("settings")}Límites del servidor</h3><div class="form-grid">
      ${num("l-conc", "Descargas simultáneas (global)", L.max_concurrent_jobs)}${num("l-queue", "Tamaño máximo de la cola", L.max_queue_size)}
      ${num("l-size", "Tamaño máximo por archivo (MB)", L.max_filesize_mb)}${num("l-dur", "Duración máxima (segundos)", L.max_duration_seconds)}
      ${num("l-timeout", "Tiempo máximo de procesamiento (s)", L.job_timeout_seconds)}${num("l-ttl", "Conservar archivos (minutos)", L.file_ttl_minutes)}
      ${num("l-quota", "Cuota de almacenamiento (MB)", L.storage_quota_mb)}${num("l-apm", "Análisis por minuto por IP", L.analyze_per_minute)}
      ${num("l-dpm", "Descargas por minuto por IP", L.downloads_per_minute)}${num("l-act", "Descargas activas por usuario", L.max_active_jobs_per_user)}
      </div><button class="btn btn-primary btn-sm" style="margin-top:16px" id="save-limits">Guardar límites</button></div>
      <div class="panel"><h3>${icon("user")}Planes</h3><div class="form-grid">
      ${["free", "premium"].map((p) => `<div class="card" style="padding:16px"><b>${p === "free" ? "Gratuito" : "Premium"}</b>
        ${num(`p-${p}-daily`, "Descargas por día", P[p].daily_downloads)}${num(`p-${p}-size`, "Tamaño máx. (MB)", P[p].max_filesize_mb)}
        ${num(`p-${p}-h`, "Resolución máx. (lado corto, px)", P[p].max_height)}
        <label class="field check" style="margin-top:8px"><input type="checkbox" id="p-${p}-ads" ${P[p].ads ? "checked" : ""}>Mostrar publicidad</label></div>`).join("")}
      </div><button class="btn btn-primary btn-sm" style="margin-top:16px" id="save-plans">Guardar planes</button></div>
      <div class="panel"><h3>${icon("ban")}Protección contra abuso</h3><div class="form-grid">
      ${num("a-th", "Rechazos por hora antes de bloquear IP", A.auto_block_threshold)}${num("a-min", "Duración del bloqueo automático (min)", A.auto_block_minutes)}
      </div><button class="btn btn-primary btn-sm" style="margin-top:16px" id="save-abuse">Guardar</button></div>`;
    const v = (id) => Number($(`#${id}`).value);
    $("#save-limits").onclick = () => guarded(async () => {
      await api("/api/admin/settings/limits", { method: "PUT", body: { max_concurrent_jobs: v("l-conc"), max_queue_size: v("l-queue"), max_filesize_mb: v("l-size"), max_duration_seconds: v("l-dur"),
        job_timeout_seconds: v("l-timeout"), file_ttl_minutes: v("l-ttl"), storage_quota_mb: v("l-quota"), analyze_per_minute: v("l-apm"), downloads_per_minute: v("l-dpm"), max_active_jobs_per_user: v("l-act") } });
      toast("Límites guardados");
    });
    $("#save-plans").onclick = () => guarded(async () => {
      const plan = (p) => ({ daily_downloads: v(`p-${p}-daily`), max_filesize_mb: v(`p-${p}-size`), max_height: v(`p-${p}-h`), ads: $(`#p-${p}-ads`).checked });
      await api("/api/admin/settings/plans", { method: "PUT", body: { free: plan("free"), premium: plan("premium") } });
      toast("Planes guardados");
    });
    $("#save-abuse").onclick = () => guarded(async () => { await api("/api/admin/settings/abuse", { method: "PUT", body: { auto_block_threshold: v("a-th"), auto_block_minutes: v("a-min") } }); toast("Guardado"); });
  },

  async ads() {
    const all = await api("/api/admin/settings");
    const s = all.ads, mon = all.monetization;
    const names = { top_banner: "Banner superior (debajo del buscador)", results: "Debajo de los resultados", footer: "Antes del pie de página",
      download_1: "Anuncio 1 antes de cada descarga (vacío = anuncio propio de Premium)", download_2: "Anuncio 2 antes de cada descarga (vacío = anuncio propio de Premium)" };
    content().innerHTML = `<div class="panel"><h3>${icon("megaphone")}Espacios publicitarios</h3>
      <p style="color:var(--muted);font-size:.9rem;margin-top:0">Cada anuncio se muestra en un iframe aislado (sandbox sin acceso a la página), en espacios fijos que nunca tapan los botones de descarga. El plan Premium puede ocultar la publicidad.</p>
      <div class="card" style="padding:16px;margin-bottom:14px"><b>Anuncios por descarga (plan gratuito)</b>
        <div class="form-grid" style="margin-top:10px">
          <label class="field check"><input type="checkbox" id="m-on" ${mon.ad_gate_enabled ? "checked" : ""}>Exigir anuncios antes de descargar</label>
          <label class="field">Anuncios por descarga<input type="number" min="0" max="5" id="m-n" value="${mon.ads_per_download}"></label>
          <label class="field">Segundos mínimos por anuncio<input type="number" min="0" max="120" id="m-s" value="${mon.ad_seconds}"></label>
        </div><button class="btn btn-primary btn-sm" style="margin-top:12px" id="save-mon">Guardar</button></div>
      <label class="field check"><input type="checkbox" id="ads-on" ${s.enabled ? "checked" : ""}>Publicidad externa activada globalmente</label>
      ${Object.entries(s.slots).map(([k, cfg]) => `<div class="card" style="padding:16px;margin-top:14px"><label class="field check"><input type="checkbox" data-slot-on="${k}" ${cfg.enabled ? "checked" : ""}><b style="color:var(--text)">${names[k] || k}</b></label>
        <label class="field" style="margin-top:8px">Código HTML del anuncio<textarea data-slot-html="${k}" placeholder="<script async src=&quot;https://…&quot;></script>">${esc(cfg.html)}</textarea></label></div>`).join("")}
      <button class="btn btn-primary btn-sm" style="margin-top:16px" id="save-ads">Guardar publicidad</button></div>`;
    $("#save-mon").onclick = () => guarded(async () => {
      await api("/api/admin/settings/monetization", { method: "PUT", body: { ad_gate_enabled: $("#m-on").checked, ads_per_download: Number($("#m-n").value), ad_seconds: Number($("#m-s").value) } });
      toast("Anuncios por descarga guardados");
    });
    $("#save-ads").onclick = () => guarded(async () => {
      const slots = {};
      $$("[data-slot-on]").forEach((c) => (slots[c.dataset.slotOn] = { enabled: c.checked, html: $(`[data-slot-html="${c.dataset.slotOn}"]`).value }));
      await api("/api/admin/settings/ads", { method: "PUT", body: { enabled: $("#ads-on").checked, slots } });
      toast("Publicidad guardada");
    });
  },

  async subscriptions(page = 1) {
    const d = await api(`/api/admin/subscriptions?page=${page}`);
    const ST = { active: "Activa", trialing: "Prueba", past_due: "Pago pendiente", canceled: "Cancelada", unpaid: "Impaga", incomplete: "Incompleta", incomplete_expired: "Expirada" };
    content().innerHTML = `<div class="panel"><h3>${icon("card")}Suscripciones Premium</h3>
      <p style="color:var(--muted);font-size:.88rem;margin-top:0">Los reembolsos se gestionan en el panel de PayPal (o de Stripe, según el método de pago).</p>
      <div class="table-wrap"><table class="table"><thead><tr><th>Alta</th><th>Pago</th><th>Correo</th><th>Estado</th><th>Renovación</th><th>Navegadores</th><th>ID</th></tr></thead><tbody>
      ${d.items.map((x) => `<tr><td>${fmt.date(x.created_at)}</td><td>${x.provider === "paypal" ? "PayPal" : "Stripe"}</td><td>${esc(x.email || "—")}</td>
        <td><span class="chip ${x.active ? "completed" : "failed"}">${ST[x.status] || esc(x.status)}</span>${x.cancel_at_period_end ? '<br><small style="color:var(--faint)">cancela al final del periodo</small>' : ""}</td>
        <td>${fmt.date(x.current_period_end)}</td><td>${x.devices} / 3</td><td><small>${esc(x.stripe_customer_id || "")}<br>${esc(x.provider_subscription_id || "")}</small></td></tr>`).join("")
        || `<tr><td colspan="7" style="color:var(--faint)">Aún no hay suscripciones.</td></tr>`}</tbody></table></div>${pager(page, d.has_more)}</div>`;
    bindPager((p) => sections.subscriptions(p));
  },

  async blocks() {
    const d = await api("/api/admin/blocks");
    content().innerHTML = `<div class="panel"><h3>${icon("ban")}Bloqueos por abuso</h3>
      <div class="toolbar"><input id="b-ip" placeholder="IP (o prefijo IPv6/64)"><input id="b-reason" placeholder="Motivo"><input id="b-min" type="number" min="1" placeholder="Minutos (vacío = permanente)"><button class="btn btn-sm btn-danger" id="b-add">Bloquear</button></div>
      <div class="table-wrap"><table class="table"><thead><tr><th>IP</th><th>Motivo</th><th>Desde</th><th>Hasta</th><th>Estado</th><th></th></tr></thead><tbody>
      ${d.items.map((b) => `<tr><td><code>${esc(b.ip)}</code></td><td>${esc(b.reason || "")}</td><td>${fmt.date(b.created_at)}</td><td>${b.expires_at ? fmt.date(b.expires_at) : "Permanente"}</td>
        <td>${b.active ? '<span class="chip failed">Activo</span>' : '<span class="chip expired">Vencido</span>'}</td><td><button class="btn btn-ghost btn-sm" data-unblock="${esc(b.ip)}">Desbloquear</button></td></tr>`).join("")
        || `<tr><td colspan="6" style="color:var(--faint)">No hay bloqueos.</td></tr>`}</tbody></table></div></div>`;
    $("#b-add").onclick = () => guarded(async () => {
      const ip = $("#b-ip").value.trim(); if (!ip) return;
      const minutes = Number($("#b-min").value) || null;
      await api("/api/admin/blocks", { method: "POST", body: { ip, reason: $("#b-reason").value || null, minutes } });
      sections.blocks();
    });
    $$("[data-unblock]").forEach((b) => (b.onclick = () => guarded(async () => { await api(`/api/admin/blocks/${encodeURIComponent(b.dataset.unblock)}`, { method: "DELETE" }); sections.blocks(); })));
  },
};

function pager(page, more) {
  return `<div style="display:flex;gap:8px;justify-content:flex-end;margin-top:12px">
    ${page > 1 ? `<button class="btn btn-sm" data-page="${page - 1}">Anterior</button>` : ""}${more ? `<button class="btn btn-sm" data-page="${page + 1}">Siguiente</button>` : ""}</div>`;
}
function bindPager(fn) { $$("[data-page]").forEach((b) => (b.onclick = () => guarded(() => fn(Number(b.dataset.page))))); }

let current = "stats";
function show(sec) {
  current = sec;
  $$("#side button").forEach((b) => b.classList.toggle("active", b.dataset.sec === sec));
  content().innerHTML = `<div class="empty"><span class="spinner" style="display:inline-block"></span></div>`;
  guarded(() => sections[sec]());
}

function showLogin() { $("#admin").hidden = true; $("#logout").hidden = true; $("#login").hidden = false; $("#password").focus(); }
function showAdmin() { $("#login").hidden = true; $("#admin").hidden = false; $("#logout").hidden = false; show(current); }

async function init() {
  hydrate();
  $("#side").addEventListener("click", (e) => { const b = e.target.closest("button[data-sec]"); if (b) show(b.dataset.sec); });
  $("#login").addEventListener("submit", async (e) => {
    e.preventDefault();
    const err = $("#login-err");
    try { await api("/api/admin/login", { method: "POST", body: { password: $("#password").value } }); err.hidden = true; $("#password").value = ""; showAdmin(); }
    catch (ex) { err.textContent = ex.message; err.hidden = false; }
  });
  $("#logout").addEventListener("click", async () => { await api("/api/admin/logout", { method: "POST" }); showLogin(); });
  try { await api("/api/admin/me"); showAdmin(); }
  catch (e) {
    showLogin();
    if (e.code === "admin_disabled") { $("#login-err").textContent = e.message; $("#login-err").hidden = false; }
  }
}
init();
