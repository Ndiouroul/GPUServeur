"""Serveur d'inférence GPU (placeholder de reconstruction).

Ne charge aucun modèle : expose seulement /health et /v1/models.
À remplacer par le vrai moteur (vLLM, transformers, etc.).
"""
from __future__ import annotations

import logging

from fastapi import FastAPI

from bootstrap.config.settings import Settings
from bootstrap.init_bootstrap.init import initialize

logger = logging.getLogger(__name__)

settings = Settings.from_env()
try:
    initialize(settings)
except Exception as exc:  # noqa: BLE001 - démarrage tolérant
    logger.warning("Bootstrap incomplet : %s", exc)

app = FastAPI(title="GPUServeur inference", version="0.0.0-reconstruction")


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "project": settings.project, "gpu": True, "placeholder": True}


@app.get("/v1/models")
async def models() -> dict:
    return {"data": [], "note": "placeholder de reconstruction"}
