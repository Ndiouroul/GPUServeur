/* Fenêtres modales « Nouveau … » : un bouton ouvre un formulaire dans une fenêtre centrée (marges sur mobile).
 *
 * Balisage (macros Jinja `drawer` et `drawer_button`) :
 *   <a href="#d-produit" data-drawer-open="d-produit">Nouveau produit</a>
 *   <dialog class="drawer" id="d-produit"> … <a href="#" data-drawer-close>×</a> … <form data-ajax …> </dialog>
 *
 * - <dialog> natif ouvert en modal : focus piégé dans le panneau, Échap pour fermer, fond inerte, focus rendu au bouton ;
 * - clic sur le fond assombri : fermeture ; animation d'entrée et de sortie (désactivée si « réduire les animations ») ;
 * - lien direct : /page#d-produit ouvre le panneau au chargement ;
 * - sans JavaScript : le bouton est un lien vers le panneau, affiché dans la page (CSS :target).
 * Aucun gestionnaire en ligne (CSP script-src 'self').
 */
(function () {
  "use strict";
  document.documentElement.classList.add("drawer-js");
  var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  function drawerOf(id) {
    var el = id && document.getElementById(id);
    return el && el.tagName === "DIALOG" && el.classList.contains("drawer") ? el : null;
  }

  function open(d) {
    if (!d || d.open) return;
    if (typeof d.showModal !== "function") { d.setAttribute("open", ""); return; } // très vieux navigateurs
    d.classList.remove("closing");
    d.showModal();
    var first = d.querySelector(".drawer-body input:not([type=hidden]):not([disabled]), .drawer-body select, .drawer-body textarea");
    if (first) first.focus();
  }

  function close(d) {
    if (!d || !d.open || d.classList.contains("closing")) return;
    if (reduce) { d.close(); return; }
    d.classList.add("closing");
    var done = function () {
      d.removeEventListener("animationend", done);
      d.classList.remove("closing");
      if (d.open) d.close();
    };
    d.addEventListener("animationend", done);
    setTimeout(done, 400); // filet de sécurité si l'animation ne se déclenche pas
  }

  document.addEventListener("click", function (e) {
    var opener = e.target.closest && e.target.closest("[data-drawer-open]");
    if (opener) {
      var d = drawerOf(opener.getAttribute("data-drawer-open"));
      if (d) { e.preventDefault(); open(d); }
      return;
    }
    var closer = e.target.closest && e.target.closest("[data-drawer-close]");
    if (closer) {
      var host = closer.closest("dialog.drawer");
      if (host) { e.preventDefault(); close(host); }
      return;
    }
    // Clic sur le fond assombri : la cible est le <dialog> lui-même (son contenu le remplit entièrement).
    if (e.target.tagName === "DIALOG" && e.target.classList.contains("drawer")) close(e.target);
  });

  // Échap : fermeture animée plutôt qu'immédiate.
  document.addEventListener("cancel", function (e) {
    if (e.target.tagName === "DIALOG" && e.target.classList.contains("drawer")) { e.preventDefault(); close(e.target); }
  }, true);

  function fromHash() {
    var d = drawerOf(decodeURIComponent((location.hash || "").slice(1)));
    if (d) open(d);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", fromHash);
  else fromHash();
  window.addEventListener("hashchange", fromHash);
})();
