"""Y-GPU Server — centre de calcul et de gestion de l'IA de l'écosystème OpenCore (README).

Application Flask : tableau de bord de l'administrateur unique et API centrale /api/v1 des applications.
Les calculs lourds sont faits ailleurs : conteneur Processing (entraînement), superviseur d'inférence
(RustingStrata), worker (files, alertes, sauvegardes).
"""
import logging
import os
import time

from flask import Flask, g, redirect, render_template, request, session, url_for
from flask_wtf.csrf import CSRFError, CSRFProtect
from werkzeug.middleware.proxy_fix import ProxyFix

from .config import Config, check_production
from .db import Session, advisory_lock, create_all, get_engine, init_engine
from .utils import DomainError

csrf = CSRFProtect()
STARTUP_LOCK = 7340099
CSP = "; ".join(["default-src 'self'", "script-src 'self'", "style-src 'self'", "img-src 'self' data:",
                 "font-src 'self'", "connect-src 'self'", "object-src 'none'", "base-uri 'self'",
                 "frame-ancestors 'none'", "form-action 'self'"])


def create_app(**overrides):
    cfg = Config(**overrides)
    base = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    app = Flask(__name__, template_folder=os.path.join(base, "templates"), static_folder=os.path.join(base, "static"))
    app.config.update(cfg.as_dict())
    if app.config.get("TRUSTED_PROXY_COUNT", 0) > 0:
        n = app.config["TRUSTED_PROXY_COUNT"]
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=n, x_proto=n, x_host=n)
    os.makedirs(app.config["STORAGE_PATH"], exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    check_production(app.config)
    init_engine(app.config["DATABASE_URL"], app.config.get("DB_ECHO", False))
    csrf.init_app(app)

    from .web import filters
    filters.register(app)
    from .web import api, auth, dashboard
    for module in (auth, dashboard, api):
        app.register_blueprint(module.bp)
    csrf.exempt(api.bp)  # API : jetons Bearer (applications, machines, administration), jamais de cookie

    from .models import Admin

    @app.before_request
    def load_admin():
        g.admin, g.started = None, time.monotonic()
        aid = session.get("aid")
        if aid:
            a = Session.get(Admin, aid)
            issued = session.get("iat", 0)
            if (a and session.get("sv") == a.session_version
                    and time.time() - issued < app.config["SESSION_HOURS"] * 3600):
                g.admin = a
            else:
                session.clear()

    @app.after_request
    def commit_and_secure(response):
        if response.status_code < 400:
            Session.commit()
        else:
            Session.rollback()
        if request.path.startswith("/api/"):
            from .web.api import log_access
            log_access(response)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        response.headers.setdefault("Content-Security-Policy", CSP)
        response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        if not request.path.startswith("/static/"):
            response.headers.setdefault("Cache-Control", "no-store")
        if request.is_secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return response

    @app.teardown_appcontext
    def remove_session(exc=None):
        if exc:
            Session.rollback()
        Session.remove()

    def wants_json():
        return request.path.startswith("/api/") or request.is_json

    @app.errorhandler(DomainError)
    def domain_error(exc):
        Session.rollback()
        if wants_json():
            from .web.api import error_response
            return error_response(exc.status, type(exc).__name__.lower(), str(exc))
        if request.method == "POST" and request.headers.get("X-Requested-With") == "XMLHttpRequest":
            # formulaire envoyé en AJAX (socle/ajaxforms) : message affiché sur place, sans recharger la page
            from flask import jsonify
            return jsonify(messages=[{"category": "error", "text": str(exc)}]), exc.status
        if request.method == "GET" or not g.get("admin"):
            return render_template("errors/error.html", code=exc.status, message=str(exc)), exc.status
        from flask import flash
        flash(str(exc), "error")
        ref = request.referrer
        return redirect(ref if ref and ref.startswith(request.host_url) else url_for("dashboard.home"))

    @app.errorhandler(CSRFError)
    def csrf_error(exc):
        Session.rollback()
        from flask import flash
        flash("Session expirée, merci de recommencer.", "error")
        return redirect(url_for("auth.login"))

    for code, message in ((404, "Introuvable."), (403, "Accès refusé."), (401, "Authentification requise."),
                          (405, "Méthode non autorisée."), (413, "Contenu trop volumineux."),
                          (429, "Trop de requêtes."), (500, "Erreur interne.")):
        def handler(exc, code=code, message=message):
            Session.rollback()
            if wants_json():
                from .web.api import error_response
                return error_response(code, f"http_{code}", message)
            return render_template("errors/error.html", code=code, message=message), code
        app.register_error_handler(code, handler)

    from .cli import register_cli
    register_cli(app)
    if app.config.get("AUTO_MIGRATE"):
        with app.app_context(), advisory_lock(get_engine(), STARTUP_LOCK):
            initialize(app)
    # Formulaires AJAX (connexion, inscription…) : réponses JSON sans rechargement ; enregistré en dernier pour
    # passer avant les en-têtes de sécurité, qui s'appliquent donc aussi aux réponses JSON.
    from .socle import ajaxforms
    ajaxforms.init_app(app)
    return app


def initialize(app):
    """Schéma, paramètres, compte administrateur, applications et modèles initiaux. Idempotent."""
    from .services import admin_auth, apps, library, settings
    create_all()
    from .services import schema
    schema.upgrade()
    settings.ensure_default()
    admin_auth.ensure_admin(app.config)
    apps.ensure_defaults()
    library.ensure_defaults()
    Session.commit()
    Session.remove()
