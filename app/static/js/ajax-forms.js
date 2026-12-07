/* Formulaires AJAX (connexion, inscription, mot de passe…) — copie du socle commun : Cons/socle/static/ajax-forms.js.
 *
 * Tout formulaire POST marqué data-ajax est envoyé sans recharger la page :
 * - succès → le serveur répond {redirect} et le navigateur s'y rend ;
 * - erreur → les messages ({messages}) s'affichent au-dessus du formulaire, la saisie est conservée ;
 * - page rendue (HTML) → ses messages d'erreur s'affichent sur place, sinon elle remplace la page.
 * - succès avec messages ({messages, redirect}) → le message s'affiche, puis la page se recharge ou change ;
 * - fichier en pièce jointe → téléchargé sans quitter la page.
 * Avec data-ajax-all sur la balise <script>, TOUS les formulaires POST de même origine sont concernés
 * (sauf data-no-ajax). Sans JavaScript, le formulaire est envoyé normalement (amélioration progressive).
 * Les messages sont insérés en texte (textContent), jamais en HTML.
 */
(function () {
  "use strict";
  var script = document.currentScript;
  var ALERT = (script && script.getAttribute("data-alert")) || "alert"; // classe des messages du projet
  var NETWORK = "Connexion au serveur impossible. Vérifiez votre réseau et réessayez.";
  var ALL = !!(script && script.hasAttribute("data-ajax-all"));
  var DONE = "Opération effectuée.";

  function go(url) {
    var target = new URL(url, window.location.href);
    var here = new URL(window.location.href);
    if (target.origin === here.origin && target.pathname === here.pathname && target.search === here.search) {
      if (target.hash && target.hash !== here.hash) { window.location.hash = target.hash; }
      window.location.reload();
    } else {
      window.location.assign(target.href);
    }
  }

  function download(res) {
    var name = ((res.headers.get("Content-Disposition") || "").match(/filename\*?=(?:UTF-8'')?"?([^";]+)"?/i) || [])[1] || "fichier";
    return res.blob().then(function (blob) {
      var a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = decodeURIComponent(name);
      document.body.appendChild(a);
      a.click();
      setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
      return false;
    });
  }

  function box(form) {
    var b = form.previousElementSibling;
    if (!b || !b.classList.contains("ajax-feedback")) {
      b = document.createElement("div");
      b.className = "ajax-feedback";
      b.setAttribute("role", "alert");
      b.setAttribute("aria-live", "assertive");
      form.parentNode.insertBefore(b, form);
    }
    return b;
  }

  function show(form, messages) {
    var b = box(form);
    b.textContent = "";
    messages.forEach(function (m) {
      var cat = ["success", "error", "info", "warning"].indexOf(m.category) >= 0 ? m.category : "info";
      var el = document.createElement("div");
      el.className = ALERT + " " + cat;
      var text = document.createElement("div");
      text.textContent = m.text;
      var close = document.createElement("button");
      close.type = "button";
      close.className = "close";
      close.setAttribute("aria-label", "Fermer");
      close.textContent = "×";
      close.addEventListener("click", function () { el.remove(); });
      el.appendChild(text);
      el.appendChild(close);
      b.appendChild(el);
    });
    b.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  /* Formats d'erreur JSON déjà en usage : {error: {message}}, {error: "…"}, {message}. */
  function errorText(data) {
    if (!data) return "";
    var e = data.error;
    if (e && typeof e === "object" && e.message) return String(e.message);
    if (typeof e === "string") return e;
    return data.message ? String(data.message) : "";
  }

  /* Messages d'une page HTML renvoyée par le serveur (gabarit rendu avec ses messages). */
  function messagesOf(doc) {
    var nodes = doc.querySelectorAll(".flashes ." + ALERT + ", ." + ALERT + ".error, .flash");
    var out = [];
    Array.prototype.forEach.call(nodes, function (n) {
      var cat = ["success", "error", "info", "warning"].filter(function (c) { return n.classList.contains(c); })[0] || "info";
      var t = (n.textContent || "").replace(/[×✕]/g, "").replace(/\s+/g, " ").trim();
      if (t) out.push({ category: cat, text: t });
    });
    return out;
  }

  function busy(form, on) {
    Array.prototype.forEach.call(form.querySelectorAll("button[type=submit], button:not([type]), input[type=submit]"), function (btn) {
      if (on) {
        btn.dataset.label = btn.innerHTML;
        btn.disabled = true;
        btn.setAttribute("aria-busy", "true");
      } else {
        btn.disabled = false;
        btn.removeAttribute("aria-busy");
        if (btn.dataset.label !== undefined) { btn.innerHTML = btn.dataset.label; delete btn.dataset.label; }
      }
    });
    form.classList.toggle("is-sending", on);
  }

  function submit(form, e) {
    if (form.dataset.sending === "1") { e.preventDefault(); return; }
    if (typeof form.checkValidity === "function" && !form.checkValidity()) return; // le navigateur signale les champs
    e.preventDefault();
    form.dataset.sending = "1";
    busy(form, true);
    var body = new FormData(form);
    if (e.submitter && e.submitter.name) body.append(e.submitter.name, e.submitter.value);
    fetch(form.getAttribute("action") || window.location.href, {
      method: "POST",
      body: body,
      credentials: "same-origin",
      headers: { "X-Requested-With": "XMLHttpRequest", "Accept": "application/json, text/html;q=0.9" }
    }).then(function (res) {
      var type = res.headers.get("Content-Type") || "";
      if (/attachment/i.test(res.headers.get("Content-Disposition") || "")) { return download(res); }
      if (type.indexOf("application/json") >= 0) {
        return res.json().then(function (data) {
          if (data && data.redirect) {
            var ok = (data.messages || []).filter(function (m) { return m.category !== "error"; });
            if (data.notify || ok.length) {  // signaler que tout est ok, puis recharger
              show(form, ok.length ? ok : [{ category: "success", text: DONE }]);
              setTimeout(function () { go(data.redirect); }, 900);
            } else {
              go(data.redirect);
            }
            return true;
          }
          show(form, (data && data.messages && data.messages.length) ? data.messages
            : [{ category: "error", text: errorText(data) || NETWORK }]);
          return false;
        });
      }
      return res.text().then(function (html) {
        var doc = new DOMParser().parseFromString(html, "text/html");
        var msgs = messagesOf(doc);
        var errors = msgs.filter(function (m) { return m.category === "error" || m.category === "warning"; });
        if (errors.length || !res.ok) {
          show(form, msgs.length ? msgs : [{ category: "error", text: NETWORK }]);
          return false;
        }
        // Page suivante rendue directement (ex. « vérifiez votre email ») : elle remplace la page actuelle.
        document.open();
        document.write(html);
        document.close();
        return true;
      });
    }).catch(function () {
      show(form, [{ category: "error", text: NETWORK }]);
      return false;
    }).then(function (left) {
      if (!left) { form.dataset.sending = ""; busy(form, false); }
    });
  }

  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (!(form instanceof HTMLFormElement) || form.hasAttribute("data-no-ajax")) return;
    if (!form.hasAttribute("data-ajax")) {
      if (!ALL) return;
      var action = new URL(form.getAttribute("action") || window.location.href, window.location.href);
      if (action.origin !== window.location.origin || form.target === "_blank") return;
    }
    if ((form.getAttribute("method") || "get").toLowerCase() !== "post") return;
    if (e.defaultPrevented) return; // une confirmation (data-confirm) a été refusée
    submit(form, e);
  });
})();
