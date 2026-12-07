/* Afficher / masquer le mot de passe (commun à tous les projets Cons, copié par socle/sync.sh).
 *
 * Chaque <input type="password"> reçoit un bouton « Afficher » / « Masquer » (type="button" : n'envoie jamais le
 * formulaire). Fonctionne aussi pour les champs ajoutés après le chargement. Le champ repasse en mode masqué à
 * l'envoi du formulaire. Aucun gestionnaire en ligne (compatible avec la CSP script-src 'self').
 */
(function () {
  "use strict";
  var SHOW = "Afficher", HIDE = "Masquer";

  function eye(open) {
    var ns = "http://www.w3.org/2000/svg";
    var svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    var p = document.createElementNS(ns, "path");
    p.setAttribute("d", "M1 12s4-7 11-7 11 7 11 7-4 7-11 7S1 12 1 12z");
    var c = document.createElementNS(ns, "circle");
    c.setAttribute("cx", "12"); c.setAttribute("cy", "12"); c.setAttribute("r", "3");
    svg.appendChild(p); svg.appendChild(c);
    if (!open) {
      var l = document.createElementNS(ns, "line");
      l.setAttribute("x1", "3"); l.setAttribute("y1", "3"); l.setAttribute("x2", "21"); l.setAttribute("y2", "21");
      svg.appendChild(l);
    }
    return svg;
  }

  function render(btn, shown) {
    btn.textContent = "";
    btn.appendChild(eye(!shown));
    var label = document.createElement("span");
    label.className = "pw-toggle-label";
    label.textContent = shown ? HIDE : SHOW;
    btn.appendChild(label);
    btn.setAttribute("aria-pressed", shown ? "true" : "false");
    btn.setAttribute("aria-label", shown ? "Masquer le mot de passe" : "Afficher le mot de passe");
  }

  function enhance(input) {
    if (input.dataset.pwToggle || input.type !== "password") return;
    input.dataset.pwToggle = "1";
    var wrap = document.createElement("span");
    wrap.className = "pw-wrap";
    input.parentNode.insertBefore(wrap, input);
    wrap.appendChild(input);
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "pw-toggle";
    if (input.id) btn.setAttribute("aria-controls", input.id);
    render(btn, false);
    btn.addEventListener("click", function () {
      var shown = input.type === "password";
      input.type = shown ? "text" : "password";
      render(btn, shown);
      input.focus();
    });
    wrap.appendChild(btn);
    if (input.form && !input.form.dataset.pwToggleReset) {
      input.form.dataset.pwToggleReset = "1";
      input.form.addEventListener("submit", function () {
        var form = this;
        Array.prototype.forEach.call(form.querySelectorAll("input[data-pw-toggle]"), function (el) {
          if (el.type === "text") {
            el.type = "password";
            var b = el.parentNode.querySelector(".pw-toggle");
            if (b) render(b, false);
          }
        });
      });
    }
  }

  function scan(root) {
    if (root.matches && root.matches('input[type="password"]')) enhance(root);
    if (root.querySelectorAll) Array.prototype.forEach.call(root.querySelectorAll('input[type="password"]'), enhance);
  }

  function start() {
    scan(document);
    if (window.MutationObserver) {
      new MutationObserver(function (records) {
        records.forEach(function (r) { Array.prototype.forEach.call(r.addedNodes, function (n) {
          if (n.nodeType === 1) scan(n);
        }); });
      }).observe(document.body, { childList: true, subtree: true });
    }
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
