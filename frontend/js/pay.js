// Página /pagar: abre el checkout de Paddle (overlay) para la transacción creada por el servidor.
const msg = document.getElementById("pay-msg");
const openBtn = document.getElementById("pay-open");
const txn = new URLSearchParams(location.search).get("_ptxn") || "";

function fail(text) {
  msg.textContent = text;
  openBtn.hidden = true;
}

async function main() {
  if (!/^txn_[a-z0-9]{20,40}$/.test(txn)) return fail("Enlace de pago no válido. Vuelve a la página Premium e inténtalo de nuevo.");
  if (!window.Paddle) return fail("No se pudo cargar el formulario de pago. Revisa tu conexión o desactiva el bloqueador de anuncios para esta página.");
  let cfg;
  try {
    const r = await fetch("/api/billing/paddle/config", { headers: { Accept: "application/json" } });
    cfg = await r.json();
  } catch { return fail("No se pudo conectar con el servidor."); }
  if (!cfg.enabled || !cfg.client_token) return fail("El pago con tarjeta no está disponible en este momento.");
  let completed = false;
  if (cfg.environment === "sandbox") window.Paddle.Environment.set("sandbox");
  window.Paddle.Initialize({
    token: cfg.client_token,
    checkout: { settings: { displayMode: "overlay", locale: "es", theme: "dark", allowLogout: false } },
    eventCallback(ev) {
      if (ev.name === "checkout.completed") {
        completed = true;
        msg.textContent = "¡Pago completado! Activando Premium…";
        setTimeout(() => { location.href = `/#/premium?checkout=success&txn=${encodeURIComponent(txn)}`; }, 1500);
      } else if (ev.name === "checkout.closed" && !completed) {
        location.href = "/#/premium?checkout=cancel";
      } else if (ev.name === "checkout.error") {
        fail("El formulario de pago devolvió un error. Inténtalo de nuevo más tarde.");
      }
    },
  });
  // Con ?_ptxn= Paddle.js abre el checkout automáticamente; el botón es por si el navegador lo bloquea.
  openBtn.hidden = false;
  openBtn.addEventListener("click", () => window.Paddle.Checkout.open({ transactionId: txn }));
}
main();
