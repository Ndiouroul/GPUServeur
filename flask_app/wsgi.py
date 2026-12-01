"""Point d'entrée WSGI GPUServeur (placeholder de reconstruction)."""
from __future__ import annotations

import logging
import os

from flask import Flask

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

    app = Flask(__name__)

    @app.get("/health")
    def health() -> tuple[dict, int]:
        return {"status": "ok", "project": settings.project, "placeholder": True}, 200

    @app.get("/")
    def index() -> tuple[str, int]:
        return (
            f"<html><body><h1>GPUServeur —placeholder</h1>"
            f"<p>API health: <code>/health</code></p>"
            f"</body></html>",
            200,
        )

    return app


app = create_app()
