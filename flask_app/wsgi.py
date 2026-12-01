"""Point d'entrée WSGI GPUServeur (reconstruction avec données réelles)."""
from __future__ import annotations

import logging
import os

from flask import Flask, jsonify, render_template

from bootstrap.config.settings import Settings
from bootstrap.init_bootstrap.init import initialize

logger = logging.getLogger(__name__)


def create_app() -> Flask:
    settings = Settings.from_env()
    try:
        initialize(settings)
    except Exception as exc:  # noqa: BLE001 - démarrage tolérant
        logger.warning("Bootstrap incomplet : %s", exc)
        if os.getenv("BOOTSTRAP_STRICT", "false").lower() == "true":
            raise

    app = Flask(__name__,
                template_folder="../../templates",
                static_folder="../../static")

    @app.get("/health")
    def health() -> tuple[dict, int]:
        return {"status": "ok", "project": settings.project, "placeholder": False}, 200

    @app.get("/")
    def index() -> tuple[str, int]:
        return render_template("index.html", project=settings.project)

    @app.get("/api/v1/models")
    def list_models() -> tuple[dict, int]:
        """Liste des modèles depuis ArangoDB."""
        try:
            from arango import ArangoClient
            client = ArangoClient(hosts=settings.arango.url)
            db = client.db(
                settings.arango.database,
                username=settings.arango.username,
                password=settings.arango.password
            )
            collection = db.collection("models")
            documents = list(collection)
            return {"models": documents, "count": len(documents)}, 200
        except Exception as e:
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
                password=settings.arango.password
            )
            collection = db.collection("datasets")
            documents = list(collection)
            return {"datasets": documents, "count": len(documents)}, 200
        except Exception as e:
            logger.warning("Impossible de récupérer les datasets: %s", e)
            return {"datasets": [], "count": 0, "error": str(e)}, 200

    return app


app = create_app()