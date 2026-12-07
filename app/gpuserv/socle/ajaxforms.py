"""Formulaires envoyés en AJAX (connexion, inscription, mot de passe…) : réponses JSON, sans rechargement.

Amélioration progressive : sans JavaScript, les formulaires fonctionnent comme avant. Le script client
(static/js/ajax-forms.js) envoie la requête avec l'en-tête ``X-Requested-With: XMLHttpRequest`` ; ce module adapte
alors la réponse :

- redirection vers une autre page (succès) → ``{"redirect": url}`` : le navigateur s'y rend et les messages flash
  restent en session pour cette page (« Bienvenue… ») ;
- redirection vers la page du formulaire elle-même → les messages flash sont retirés de la session et renvoyés :
  erreur → ``{"ok": false, "messages": [...]}`` affichés sur place (saisie conservée) ; succès →
  ``{"ok": true, "messages": [...], "redirect": url, "notify": true}`` : le succès est signalé puis la page rechargée ;
- erreur HTTP rendue en HTML (429, 400, 403, 500…) → ``{"messages": [...]}`` avec un message clair ;
- toute autre réponse (page rendue normalement) est laissée telle quelle : le script l'affiche.

Seules les cibles internes sont renvoyées (une redirection vers un autre hôte n'est jamais transmise).
"""
from urllib.parse import urlsplit

from flask import jsonify, request, session

HTTP_MESSAGES = {
    400: "La requête n'a pas pu être traitée. Rechargez la page et réessayez.",
    401: "Authentification requise.",
    403: "Action non autorisée.",
    404: "Page introuvable.",
    405: "Action non autorisée.",
    413: "Envoi trop volumineux.",
    429: "Trop de tentatives. Patientez quelques minutes avant de réessayer.",
}
DEFAULT_ERROR = "Le service est momentanément indisponible. Réessayez dans un instant."
DEFAULT_SUCCESS = "Opération effectuée."


def is_ajax():
    return request.headers.get("X-Requested-With") == "XMLHttpRequest"


def _same_place(a, b):
    """Même page (chemin + paramètres) ; l'hôte doit être celui de l'application ou absent."""
    ua, ub = urlsplit(a or ""), urlsplit(b or "")
    host = urlsplit(request.host_url).netloc
    if ua.netloc and ua.netloc != host:
        return False
    return (ua.path or "/", ua.query) == (ub.path or "/", ub.query)


def _internal(url):
    u = urlsplit(url or "")
    return not u.scheme and not u.netloc or u.netloc == urlsplit(request.host_url).netloc


def _pop_flashes():
    flashes = session.pop("_flashes", []) or []
    return [{"category": c if c in ("success", "error", "info", "warning") else "info", "text": str(m)}
            for c, m in flashes]


def _adapt(response):
    if not is_ajax() or request.method != "POST" or request.path.startswith("/api/"):
        return response
    if response.status_code in (301, 302, 303, 307, 308):
        location = response.headers.get("Location", "")
        if not _internal(location):
            return response
        form_page = request.referrer or request.url
        if _same_place(location, form_page) or _same_place(location, request.url):
            messages = _pop_flashes()
            if any(m["category"] == "error" for m in messages):
                out = jsonify(ok=False, messages=messages)
            else:
                out = jsonify(ok=True, messages=messages or [{"category": "success", "text": DEFAULT_SUCCESS}],
                              redirect=location, notify=True)
        else:
            out = jsonify(ok=True, redirect=location)
        out.headers["Cache-Control"] = "no-store"
        return out
    if response.status_code >= 400 and (response.mimetype or "").startswith("text/html"):
        messages = _pop_flashes() or [{"category": "error",
                                       "text": HTTP_MESSAGES.get(response.status_code, DEFAULT_ERROR)}]
        out = jsonify(ok=False, messages=messages)
        out.status_code = response.status_code
        out.headers["Cache-Control"] = "no-store"
        return out
    return response


def init_app(app):
    """À appeler en dernier dans create_app : s'exécute avant les en-têtes de sécurité, qui s'appliquent au JSON."""
    app.after_request(_adapt)
