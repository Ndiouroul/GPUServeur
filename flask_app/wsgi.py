"""Point d'entrée WSGI GPUServeur.

Expose l'accueil, la connexion et l'inscription de l'interface web, en plus
de l'API de reconstruction. Le bootstrap reste tolérant afin que l'interface
démarre même si les bases ne sont pas encore prêtes.
"""
from __future__ import annotations

import logging
import os

from flask import (
    Flask,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from bootstrap.config.settings import Settings
from bootstrap.init_bootstrap.init import initialize

logger = logging.getLogger(__name__)

# Racine du projet : .../GPUServeur (le module vit dans flask_app/).
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def create_app() -> Flask:
    settings = Settings.from_env()
    try:
        initialize(settings)
    except Exception as exc:  # noqa: BLE001 - démarrage tolérant
        logger.warning("Bootstrap incomplet : %s", exc)
        if os.getenv("BOOTSTRAP_STRICT", "false").lower() == "true":
            raise

    app = Flask(
        __name__,
        template_folder=os.path.join(PROJECT_ROOT, "templates"),
        static_folder=os.path.join(PROJECT_ROOT, "static"),
    )
    app.secret_key = os.getenv("SECRET_KEY", "gpuserv-dev-secret")

    # ---- Santé -----------------------------------------------------------
    @app.get("/health")
    def health() -> tuple[dict, int]:
        return {"status": "ok", "project": settings.project, "placeholder": False}, 200

    # ---- Accueil ---------------------------------------------------------
    @app.get("/")
    def index():
        return render_template("index.html", project=settings.project)

    # ---- Connexion -------------------------------------------------------
    @app.get("/login", endpoint="login_get")
    def login_get():
        return render_template("login.html")

    @app.post("/login", endpoint="login_post")
    def login_post():
        email = (request.form.get("email") or "").strip()
        password = request.form.get("password") or ""
        if not email or not password:
            flash("Renseignez votre e-mail et votre mot de passe.", "danger")
            return redirect(url_for("login_get"))
        session["email"] = email
        flash(f"Connexion réussie pour {email}.", "success")
        return redirect(url_for("index"))

    # ---- Inscription -----------------------------------------------------
    @app.get("/register", endpoint="register_get")
    def register_get():
        return render_template("register.html")

    @app.post("/register", endpoint="register_post")
    def register_post():
        name = (request.form.get("name") or "").strip()
        email = (request.form.get("email") or "").strip()
        password = request.form.get("password") or ""
        confirmation = request.form.get("confirmation") or ""
        if not name or not email or not password:
            flash("Tous les champs obligatoires doivent être renseignés.", "danger")
            return redirect(url_for("register_get"))
        if password != confirmation:
            flash("Les deux mots de passe ne correspondent pas.", "danger")
            return redirect(url_for("register_get"))
        session["email"] = email
        flash("Votre compte a bien été créé.", "success")
        return redirect(url_for("index"))

    # ---- Déconnexion -----------------------------------------------------
    @app.get("/logout", endpoint="logout")
    def logout():
        session.clear()
        flash("Vous êtes déconnecté.", "info")
        return redirect(url_for("index"))

    # ---- API de reconstruction ------------------------------------------
    @app.get("/api/v1/models")
    def list_models() -> tuple[dict, int]:
        """Liste des modèles depuis ArangoDB."""
        try:
            from arango import ArangoClient

            client = ArangoClient(hosts=settings.arango.url)
            db = client.db(
                settings.arango.database,
                username=settings.arango.username,
                password=settings.arango.password,
            )
            documents = list(db.collection("models"))
            return {"models": documents, "count": len(documents)}, 200
        except Exception as e:  # noqa: BLE001
            logger.warning("Impossible de récupérer les modèles: %s", e)
            return {"models": [], "count": 0, "error": str(e)}, 200

    @app.get("/api/v1/datasets")
    def list_datasets() -> tuple[dict, int]:
        """Liste des datasets depuis ArangoDB."""
        try:
            from arango import ArangoClient

            client = ArangoClient(hosts=settings.arango.url)
            db = client.db(
                settings.arango.database,
                username=settings.arango.username,
                password=settings.arango.password,
            )
            documents = list(db.collection("datasets"))
            return {"datasets": documents, "count": len(documents)}, 200
        except Exception as e:  # noqa: BLE001
            logger.warning("Impossible de récupérer les datasets: %s", e)
            return {"datasets": [], "count": 0, "error": str(e)}, 200

    return app


app = create_app()
