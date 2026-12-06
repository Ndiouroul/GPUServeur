"""Client commun du serveur GPU Y-GPU (readme_cons §11.4) — seul point de contact d'un projet avec les modèles.

Le backend du projet prépare les éléments strictement nécessaires, les transmet authentifiés (clé Bearer propre au
projet), puis interprète lui-même le résultat selon ses règles métier. Le frontend ne parle jamais au serveur GPU.

Configuration (Flask) : YGPU_ENABLED, YGPU_BASE_URL (ex. http://ygpu:8000/api/v1), YGPU_API_KEY,
YGPU_VALIDATION_TIMEOUT, YGPU_CONVERSATION_TIMEOUT, YGPU_USER_AGENT.

Erreurs :
- YGPUUnavailable : réseau, délai, 5xx, 429, 503 (aucune instance) → le projet utilise son moteur local de repli ;
- YGPURefused : 4xx → requête invalide ou non autorisée, jamais un rejet métier.
"""
import logging
import time

from flask import current_app, g, has_request_context

log = logging.getLogger("cons.ygpu")


class YGPUUnavailable(Exception):
    pass


class YGPURefused(Exception):
    pass


def enabled():
    cfg = current_app.config
    return bool(cfg.get("YGPU_ENABLED") and cfg.get("YGPU_BASE_URL") and cfg.get("YGPU_API_KEY"))


def _request(method, path, payload=None, timeout=30, request_id="", idempotency=""):
    import requests
    cfg = current_app.config
    headers = {"Accept": "application/json", "Authorization": f"Bearer {cfg['YGPU_API_KEY']}",
               "User-Agent": cfg.get("YGPU_USER_AGENT") or "Cons-Project/1", "X-Request-ID": (request_id or "")[:64]}
    if idempotency:
        headers["Idempotency-Key"] = idempotency[:80]
    if has_request_context() and getattr(g, "correlation_id", ""):
        headers["X-Correlation-ID"] = g.correlation_id
    started = time.monotonic()
    try:
        resp = requests.request(method, cfg["YGPU_BASE_URL"].rstrip("/") + path, json=payload, headers=headers,
                                timeout=timeout, allow_redirects=False)
    except requests.RequestException as exc:
        log.warning("Y-GPU %s %s injoignable (%s)", method, path, type(exc).__name__)
        raise YGPUUnavailable(type(exc).__name__)
    log.info("Y-GPU %s %s → %s en %d ms", method, path, resp.status_code, (time.monotonic() - started) * 1000)
    if resp.status_code >= 500 or resp.status_code == 429:
        raise YGPUUnavailable(f"HTTP {resp.status_code}")
    if resp.status_code >= 400:
        raise YGPURefused(f"HTTP {resp.status_code}")
    try:
        data = resp.json()
    except ValueError:
        raise YGPUUnavailable("Réponse non JSON")
    if not isinstance(data, dict):
        raise YGPUUnavailable("Réponse inattendue")
    return data


def validate(payload):
    """Demande de validation (cohérence ou document). Réponse : résultat (COMPLETED) ou tâche (PENDING/RUNNING)."""
    return _request("POST", "/validation/requests", payload,
                    float(current_app.config.get("YGPU_VALIDATION_TIMEOUT", 30)), payload.get("request_id", ""))


def validation_status(request_id):
    return _request("GET", f"/validation/requests/{request_id}", None,
                    float(current_app.config.get("YGPU_VALIDATION_TIMEOUT", 30)), request_id)


def converse(conversation_id, message, history=None, context=None, capabilities=None, user="", idempotency=""):
    payload = {"message": message, "history": history or [], "context": context or {},
               "capabilities": capabilities or {}, "user": user}
    return _request("POST", f"/conversations/{conversation_id}/messages", payload,
                    float(current_app.config.get("YGPU_CONVERSATION_TIMEOUT", 60)), idempotency or conversation_id,
                    idempotency)


def verify_callback(secret, raw, timestamp, signature, tolerance=300):
    """Rappel signé de Y-GPU : HMAC-SHA256 de « horodatage.corps », fenêtre de 5 minutes."""
    import hashlib
    import hmac
    if not secret:
        return False
    try:
        if abs(time.time() - int(timestamp)) > tolerance:
            return False
    except (TypeError, ValueError):
        return False
    expected = hmac.new(secret.encode(), str(timestamp).encode() + b"." + raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, (signature or "").strip())
