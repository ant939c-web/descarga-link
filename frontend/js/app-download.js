// Página /descargar-app: muestra el enlace al instalador publicado (configurado en el servidor).
const btn = document.getElementById("dl-btn");
fetch("/api/desktop/latest", { headers: { Accept: "application/json" } })
  .then((r) => r.json())
  .then((d) => {
    if (d.url && /^https:\/\//.test(d.url)) {
      btn.href = d.url; btn.hidden = false;
      document.getElementById("dl-none").hidden = true;
      if (d.version) document.getElementById("dl-ver").textContent = `Versión ${d.version}`;
    }
  })
  .catch(() => {});
