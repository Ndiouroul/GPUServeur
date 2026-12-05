"""Application HTTP du service comptable (conteneur indépendant, réseau interne uniquement).

Authentification : jeton de service (ACCOUNTING_API_TOKEN) comparé en temps constant.
"""
import hmac
import logging
import os

from flask import Flask, jsonify, request

from ..config import _dsn
from ..utils import DomainError
from . import db, ledger
from .api import dispatch
from .db import AccSession

log = logging.getLogger("gpuserv.accounting")


def configure_from_env():
    url = _dsn(os.getenv("ACCOUNTING_DATABASE_URL")) or "sqlite:////tmp/gpuserv-accounting.sqlite3"
    ledger.settings["signing_key"] = os.getenv("ACCOUNTING_SIGNING_KEY") or os.getenv("SECRET_KEY") or ""
    ledger.settings["timezone"] = os.getenv("APP_TIMEZONE", "Africa/Dakar")
    if os.getenv("APP_ENV") == "production":
        if len(ledger.settings["signing_key"]) < 32:
            raise RuntimeError("ACCOUNTING_SIGNING_KEY (ou SECRET_KEY) doit contenir au moins 32 caractères.")
        if len(os.getenv("ACCOUNTING_API_TOKEN") or "") < 32:
            raise RuntimeError("ACCOUNTING_API_TOKEN doit contenir au moins 32 caractères.")
    return db.init(url)


def create_app():
    configure_from_env()
    db.create_all()
    app = Flask("gpuserv-accounting")
    app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024
    token = os.getenv("ACCOUNTING_API_TOKEN") or ""

    @app.teardown_appcontext
    def _cleanup(_exc):
        AccSession.remove()

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.post("/api/<op>")
    def call(op):
        given = (request.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
        if not token or not hmac.compare_digest(given, token):
            return jsonify(error="Non autorisé."), 401
        body = request.get_json(silent=True) or {}
        try:
            return jsonify(dispatch(op, body.get("params") or {}, str(body.get("actor") or "system")[:64]))
        except DomainError as exc:
            return jsonify(error=str(exc)), exc.status
        except Exception:  # pragma: no cover - journalisé, jamais exposé
            log.exception("Erreur du service comptable (%s)", op)
            return jsonify(error="Erreur interne du service comptable."), 500

    @app.after_request
    def _headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    return app
