/* Listes en cascade région → département → commune (référentiel socle/senegal.py).
 * <div data-territory-group>
 *   <select data-territory="region">…</select>
 *   <select data-territory="department"><option data-region="Dakar">…</select>
 *   <select data-territory="commune"><option data-department="Pikine">…</select>
 * </div>
 * Sans JavaScript, toutes les options restent visibles ; le serveur vérifie la cohérence. */
(function () {
  "use strict";
  function filter(select, attr, value) {
    if (!select) return;
    var keep = false;
    Array.prototype.forEach.call(select.options, function (o) {
      if (!o.value) return;
      var ok = !value || o.getAttribute(attr) === value;
      o.hidden = !ok; o.disabled = !ok;
      if (ok && o.selected) keep = true;
    });
    Array.prototype.forEach.call(select.querySelectorAll("optgroup"), function (g) {
      g.hidden = !Array.prototype.some.call(g.children, function (o) { return !o.hidden; });
    });
    if (!keep) select.value = "";
  }
  function bind(group) {
    var r = group.querySelector('[data-territory="region"]');
    var d = group.querySelector('[data-territory="department"]');
    var c = group.querySelector('[data-territory="commune"]');
    function onRegion() { filter(d, "data-region", r && r.value); onDepartment(); }
    function onDepartment() { filter(c, "data-department", d && d.value); }
    if (r) r.addEventListener("change", onRegion);
    if (d) d.addEventListener("change", onDepartment);
    if (c) c.addEventListener("change", function () {
      var o = c.options[c.selectedIndex];
      if (o && o.value && d && !d.value) { d.value = o.getAttribute("data-department"); }
      var od = d && d.options[d.selectedIndex];
      if (od && od.value && r && !r.value) { r.value = od.getAttribute("data-region"); }
    });
    if (r && r.value) { filter(d, "data-region", r.value); }
    if (d && d.value) { filter(c, "data-department", d.value); }
  }
  function init() { Array.prototype.forEach.call(document.querySelectorAll("[data-territory-group]"), bind); }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
