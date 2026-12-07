/* Factures d'achat structurées (socle) :
   - <select data-unit-target="id"> : l'option choisie (data-unit) fixe l'unité de vente du champ ciblé ;
   - [data-line-preview] : « 10 × 25 = 250 kg en stock · 150 000 F d'achat · 600 F / kg », calculé à partir des
     champs du formulaire marqués data-preview="count|per|price|unit". */
(function () {
  "use strict";
  function num(v) { var n = parseFloat(String(v || "").replace(/\s/g, "").replace(",", ".")); return isNaN(n) ? 0 : n; }
  function fmt(n) { return n.toLocaleString("fr-FR", { maximumFractionDigits: 3 }); }
  function init() {
    document.querySelectorAll("select[data-unit-target]").forEach(function (sel) {
      var target = document.getElementById(sel.getAttribute("data-unit-target"));
      if (!target) return;
      function sync() {
        var opt = sel.options[sel.selectedIndex];
        if (opt && opt.dataset.unit) target.value = opt.dataset.unit;
        target.dispatchEvent(new Event("input", { bubbles: true }));
      }
      sel.addEventListener("change", sync);
      sync();
    });
    document.querySelectorAll("[data-line-preview]").forEach(function (out) {
      var form = out.closest("form");
      if (!form) return;
      function field(kind) { return form.querySelector('[data-preview="' + kind + '"]'); }
      function update() {
        var count = num(field("count") && field("count").value), per = num(field("per") && field("per").value);
        var price = num(field("price") && field("price").value), unitEl = field("unit");
        var unit = unitEl ? unitEl.value : "";
        if (!count || !per) { out.textContent = ""; return; }
        var total = count * per;
        out.textContent = fmt(total) + " " + unit + " en stock" + (price ? " · " + fmt(count * price) +
          " F d'achat · " + fmt(Math.round(count * price / total)) + " F / " + unit : "");
      }
      form.addEventListener("input", update);
      form.addEventListener("change", update);
      update();
    });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
