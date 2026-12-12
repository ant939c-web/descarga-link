// Cliente HTTP mínimo con errores normalizados.
export class ApiError extends Error {
  constructor(status, code, message) { super(message); this.status = status; this.code = code; }
}

export async function api(path, { method = "GET", body, signal } = {}) {
  let res;
  try {
    res = await fetch(path, {
      method, signal, credentials: "same-origin",
      headers: { ...(body ? { "Content-Type": "application/json" } : {}), "X-Requested-With": "vdp" },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch (e) {
    if (e.name === "AbortError") throw e;
    throw new ApiError(0, "offline", "No hay conexión con el servidor. Revisa tu internet.");
  }
  let data = null;
  try { data = await res.json(); } catch { /* respuesta vacía */ }
  if (!res.ok) {
    const err = data && data.error ? data.error : {};
    throw new ApiError(res.status, err.code || "error", err.message || `Error ${res.status}`);
  }
  return data;
}

export const fmt = {
  bytes(n) {
    if (n == null || isNaN(n)) return "—";
    const u = ["B", "KB", "MB", "GB", "TB"]; let i = 0; n = Number(n);
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return `${n >= 100 || i === 0 ? Math.round(n) : n.toFixed(1)} ${u[i]}`;
  },
  speed(n) { return n ? `${fmt.bytes(n)}/s` : "—"; },
  duration(s) {
    if (s == null) return null;
    s = Math.round(s); const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
    return (h ? `${h}:${String(m).padStart(2, "0")}` : `${m}`) + `:${String(sec).padStart(2, "0")}`;
  },
  eta(s) { if (s == null) return ""; if (s < 60) return `${Math.max(1, Math.round(s))} s`; return `${Math.round(s / 60)} min`; },
  date(iso) {
    if (!iso) return "—";
    return new Date(iso).toLocaleString("es", { dateStyle: "medium", timeStyle: "short" });
  },
};

export function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
