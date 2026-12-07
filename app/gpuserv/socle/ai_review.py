"""Revue par l'IA de Y-GPU (readme_cons §11, §19.12–19.19), commune à tous les projets.

Un projet confie à Y-GPU une **proposition d'analyse** (cohérence d'une fiche, lecture d'un document) ; la décision
reste humaine ou métier, dans le projet. Ce module ne fait que :

- préparer des liens temporaires signés vers les fichiers (§11.5 : un lien par fichier, jamais d'accès au stockage) ;
- soumettre la demande, suivre une analyse asynchrone (PENDING / RUNNING) et normaliser la réponse ;
- garder l'état dans un dictionnaire JSON que le projet stocke sur son entité (`ai_review`).

États : ``pending`` (analyse en cours chez Y-GPU), ``done`` (résultat disponible), ``unavailable`` (Y-GPU
injoignable ou sans instance : nouvel essai plus tard, au plus MAX_ATTEMPTS), ``refused`` (requête refusée : erreur
technique définitive, jamais un rejet métier), ``disabled`` (client Y-GPU non configuré).
"""
from flask import current_app

from . import medialink, ygpu_client

MAX_ATTEMPTS = 6


def utc_iso():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


DONE = ("COMPLETED",)


def media(keys, ttl=900, limit=6):
    """Liens signés (15 min) vers les fichiers du stockage du projet, servis par la route /media/t du projet."""
    cfg = current_app.config
    base = cfg.get("YGPU_MEDIA_BASE_URL") or cfg.get("PUBLIC_BASE_URL") or ""
    return [{"reference": k, "url": medialink.url(base, "/media/t", cfg["SECRET_KEY"], k, ttl)}
            for k in [k for k in keys if k and k != "demo"][:limit]]


def _state(data):
    status = str(data.get("analysis_status") or data.get("status") or "").upper()
    return "done" if status in DONE or "coherence" in data or "fields" in data else "pending"


def advance(review, build, request_id):
    """Fait avancer la revue d'un cran : soumission, ou relecture d'une analyse en cours. `build()` renvoie
    (entity, context). Renvoie le nouvel état (dictionnaire JSON) ; ne lève jamais d'exception réseau."""
    review = dict(review or {})
    if review.get("state") in ("done", "refused", "disabled"):
        return review
    if not ygpu_client.enabled():
        return {**review, "state": "disabled", "at": utc_iso()}
    try:
        if review.get("state") == "pending" and review.get("request_id"):
            data = ygpu_client.validation_status(review["request_id"])
        else:
            entity, context = build()
            data = ygpu_client.validate({"request_id": request_id, "entity": entity, "context": context})
            review["request_id"] = request_id
        state = _state(data)
        review.update(state=state, at=utc_iso(), error="")
        if state == "done":
            review["result"] = {k: data.get(k) for k in (
                "coherence", "status", "confidence", "summary", "detected_issues", "findings", "fields",
                "missing_required", "document_type", "image_description_match", "category_match", "images_analyzed", "model",
                "model_version", "engine") if k in data}
    except ygpu_client.YGPUUnavailable as exc:
        attempts = int(review.get("attempts", 0)) + 1
        review.update(state="unavailable" if attempts < MAX_ATTEMPTS else "refused", attempts=attempts,
                      error=f"Y-GPU indisponible ({exc})", at=utc_iso())
    except ygpu_client.YGPURefused as exc:
        review.update(state="refused", error=f"Requête refusée par Y-GPU ({exc})", at=utc_iso())
    return review


def summary(review):
    """Texte court pour les écrans de revue humaine."""
    r = (review or {})
    state = r.get("state")
    if state == "done":
        res = r.get("result") or {}
        verdict = res.get("coherence") or res.get("status") or "analysé"
        issues = len(res.get("findings") or res.get("detected_issues") or [])
        return f"Analyse IA : {verdict}" + (f", {issues} point(s) à vérifier" if issues else "")
    return {"pending": "Analyse IA en cours", "unavailable": "Analyse IA en attente (Y-GPU indisponible)",
            "refused": "Analyse IA impossible", "disabled": "Analyse IA non configurée"}.get(state, "Analyse IA à venir")
