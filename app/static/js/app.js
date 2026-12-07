/* Y-GPU Server — comportements de la console (aucun script en ligne : CSP stricte). */
(function () {
  "use strict";
  // Menu unique (mobile) : le bouton à droite ouvre la navigation et la déconnexion.
  var toggle = document.getElementById("nav-toggle");
  var side = document.querySelector(".side");
  function setMenu(open) {
    if (!toggle || !side) { return; }
    side.classList.toggle("open", open);
    document.body.classList.toggle("menu-open", open);
    toggle.setAttribute("aria-expanded", String(open));
    toggle.setAttribute("aria-label", open ? "Fermer le menu" : "Ouvrir le menu");
  }
  if (toggle && side) {
    toggle.addEventListener("click", function () { setMenu(!side.classList.contains("open")); });
    document.getElementById("side-menu").addEventListener("click", function (e) { if (e.target.closest("a")) { setMenu(false); } });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape") { setMenu(false); } });
    window.addEventListener("resize", function () { if (window.innerWidth > 820) { setMenu(false); } });
  }
  // Confirmation des actions sensibles : <form data-confirm="…">
  document.addEventListener("submit", function (e) {
    var msg = e.target.getAttribute("data-confirm");
    if (msg && !window.confirm(msg)) { e.preventDefault(); }
  }, true);
  // Copie d'un secret affiché une seule fois : <button data-copy="#id">
  document.addEventListener("click", function (e) {
    var b = e.target.closest("[data-copy]");
    if (!b) { return; }
    var el = document.querySelector(b.getAttribute("data-copy"));
    if (el && navigator.clipboard) {
      navigator.clipboard.writeText(el.textContent.trim()).then(function () { b.textContent = "Copié"; });
    }
  });
  // Préremplissage d'un champ depuis un résultat de recherche : <button data-fill="#champ" data-value="…">
  document.addEventListener("click", function (e) {
    var b = e.target.closest("[data-fill]");
    if (!b) { return; }
    var el = document.querySelector(b.getAttribute("data-fill"));
    if (el) { el.value = b.getAttribute("data-value"); el.focus(); e.preventDefault(); }
  });
  // Rafraîchissement en direct : <body data-live="/etat.json">, éléments [data-k="clé"]
  var live = document.body.getAttribute("data-live");
  if (!live) { return; }
  function fmtMb(v) { if (v === null || v === undefined) { return "—"; } return v >= 1024 ? (v / 1024).toFixed(1) + " Go" : Math.round(v) + " Mo"; }
  function setBar(el, pct) {
    var i = el.querySelector("i"); if (!i) { return; }
    var p = Math.max(0, Math.min(100, Math.round((pct || 0) / 5) * 5));
    i.className = "w-" + p;
    el.classList.remove("ok", "warn", "bad");
    el.classList.add(p >= 95 ? "bad" : p >= 85 ? "warn" : "ok");
  }
  function tick() {
    fetch(live, { credentials: "same-origin", headers: { "Accept": "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d) { return; }
        var vals = {
          vram_used: fmtMb(d.vram_used_mb), vram_total: fmtMb(d.vram_total_mb), vram_available: fmtMb(d.vram_available_mb),
          vram_reserved: fmtMb(d.vram_reserved_mb), queue: d.queue_depth, training: d.training_running, alerts: d.alerts,
          cpu: d.cpu_pct === null ? "—" : Math.round(d.cpu_pct) + " %", ram: fmtMb(d.ram_used_mb) + " / " + fmtMb(d.ram_total_mb),
          tasks_running: d.tasks.running, tasks_queued: d.tasks.queued + d.tasks.deferred, sampled: d.sampled_at || "—"
        };
        Object.keys(vals).forEach(function (k) {
          document.querySelectorAll('[data-k="' + k + '"]').forEach(function (el) { el.textContent = vals[k]; });
        });
        (d.gpus || []).forEach(function (g) {
          var idx = g.index || 0;
          var set = function (k, v) { document.querySelectorAll('[data-g="' + idx + '-' + k + '"]').forEach(function (el) { el.textContent = v; }); };
          set("util", g.util === null || g.util === undefined ? "—" : Math.round(g.util) + " %");
          set("temp", g.temp === null || g.temp === undefined ? "—" : Math.round(g.temp) + " °C");
          set("power", g.power_w === null || g.power_w === undefined ? "—" : Math.round(g.power_w) + " W");
          set("mem", fmtMb(g.mem_used_mb) + " / " + fmtMb(g.mem_total_mb));
          document.querySelectorAll('[data-gbar="' + idx + '-util"]').forEach(function (el) { setBar(el, g.util); });
          document.querySelectorAll('[data-gbar="' + idx + '-mem"]').forEach(function (el) {
            setBar(el, g.mem_total_mb ? 100 * g.mem_used_mb / g.mem_total_mb : 0);
          });
        });
        if (d.vram_total_mb) {
          document.querySelectorAll('[data-bar="vram"]').forEach(function (el) { setBar(el, 100 * d.vram_used_mb / d.vram_total_mb); });
        }
      }).catch(function () { /* réseau momentanément indisponible : prochaine tentative */ });
  }
  setInterval(tick, 5000);
})();
