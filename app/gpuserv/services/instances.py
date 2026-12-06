"""Inference Manager côté instances (README §6) : création, paramètres, ressources, association aux
applications, démarrage / arrêt / redémarrage, supervision et statistiques.

L'état souhaité (desired_state) est écrit ici ; le superviseur du conteneur ygpu-inference le réalise
(lancement des processus RustingStrata, contrôles de santé, redémarrage d'une instance défaillante).
"""
import re

from sqlalchemy import func, select

from ..db import Session
from ..models import ClientApp, Instance, InferenceRequest, ModelEntry, ModelVersion
from ..utils import Conflict, DomainError, NotFound, utcnow
from . import library, resources
from .common import audit

KINDS = {"conversation": "Conversationnelle", "validation": "Validation multimodale"}
ENGINES = {"rustingstrata": "RustingStrata (GGUF)", "local": "Moteur local de repli (tests, sans GPU)"}
PARAMS = {"ctx": (256, 262144, 4096), "gpu_layers": (0, 999, 999), "parallel": (1, 32, 2), "threads": (1, 128, 4),
          "max_tokens": (16, 32768, 1024)}


def get(instance_id):
    i = Session.get(Instance, instance_id or "")
    if not i:
        raise NotFound("Instance introuvable.")
    return i


def all_instances():
    return Session.scalars(select(Instance).order_by(Instance.kind, Instance.name)).all()


def _params(form, base=None):
    p = dict(base or {k: d for k, (_, _, d) in PARAMS.items()})
    for key, (lo, hi, _default) in PARAMS.items():
        raw = form.get(key)
        if raw in (None, ""):
            continue
        try:
            val = int(raw)
        except ValueError:
            raise DomainError(f"{key} invalide.")
        if not lo <= val <= hi:
            raise DomainError(f"{key} doit être compris entre {lo} et {hi}.")
        p[key] = val
    if form.get("temperature") not in (None, ""):
        try:
            t = float(form["temperature"])
        except ValueError:
            raise DomainError("Température invalide.")
        if not 0 <= t <= 2:
            raise DomainError("Température entre 0 et 2.")
        p["temperature"] = t
    return p


def _apps(codes):
    known = {c for c in Session.scalars(select(ClientApp.code)).all()}
    bad = [c for c in codes if c not in known]
    if bad:
        raise DomainError(f"Application inconnue : {bad[0]}")
    return sorted(set(codes))


def _check_model(kind, engine, v):
    if engine == "local":
        return None
    if v is None:
        raise DomainError("Une version de modèle est requise pour RustingStrata.")
    if v.status not in ("ready", "evaluated", "published"):
        raise DomainError("La version choisie n'est pas prête.")
    m = Session.get(ModelEntry, v.model_id)
    if not library.file_of(v, "gguf"):
        raise DomainError("Cette version ne contient pas de fichier GGUF : exportez-la en GGUF d'abord.")
    if kind == "validation" and m.multimodal and not library.file_of(v, "mmproj"):
        raise DomainError("Modèle multimodal sans MMProj : les images ne pourraient pas être analysées.")
    if kind == "validation" and not m.multimodal:
        raise DomainError("Une instance de validation exige un modèle multimodal.")
    return m


def estimate(inst):
    if inst.engine == "local":
        return {"vram_mb": 0, "ram_mb": 64}
    v = Session.get(ModelVersion, inst.model_version_id)
    m = Session.get(ModelEntry, v.model_id)
    weights = sum(int(f.get("size", 0)) for f in v.files or [] if f.get("role") in ("gguf", "mmproj"))
    return resources.estimate_instance(m.info or {}, weights, inst.params or {})


def create(form):
    name = (form.get("name") or "").strip()[:80]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _.-]{2,79}", name):
        raise DomainError("Nom : 3 à 80 caractères (lettres, chiffres, espace, - _ .).")
    if Session.scalar(select(Instance.id).where(Instance.name == name)):
        raise Conflict("Une instance porte déjà ce nom.")
    kind = form.get("kind")
    engine = form.get("engine") or "rustingstrata"
    if kind not in KINDS or engine not in ENGINES:
        raise DomainError("Type ou moteur invalide.")
    v = Session.get(ModelVersion, form.get("model_version_id") or "") if form.get("model_version_id") else None
    _check_model(kind, engine, v)
    codes = form.getlist("app_codes") if hasattr(form, "getlist") else (form.get("app_codes") or [])
    inst = Instance(name=name, kind=kind, engine=engine, model_version_id=v.id if v else None,
                    app_codes=_apps(codes), params=_params(form))
    Session.add(inst)
    Session.flush()
    inst.vram_mb = int(estimate(inst).get("vram_mb", 0))
    audit("instance.created", "instance", inst.id, kind=kind, engine=engine)
    return inst


def update(inst, form):
    if inst.status not in ("stopped", "failed"):
        raise DomainError("Arrêtez l'instance avant de modifier ses paramètres.")
    inst.params = _params(form, inst.params)
    if form.get("apps_present"):
        codes = form.getlist("app_codes") if hasattr(form, "getlist") else (form.get("app_codes") or [])
        inst.app_codes = _apps(codes)
    if form.get("model_version_id"):
        v = Session.get(ModelVersion, form["model_version_id"])
        _check_model(inst.kind, inst.engine, v)
        inst.model_version_id = v.id
    inst.vram_mb = int(estimate(inst).get("vram_mb", 0))
    audit("instance.updated", "instance", inst.id, params=inst.params, apps=inst.app_codes)
    return inst


def assign(inst, codes):
    """Associe l'instance à des applications (vide = partagée entre toutes)."""
    inst.app_codes = _apps(codes)
    audit("instance.assigned", "instance", inst.id, apps=inst.app_codes)
    return inst


def admission(inst):
    """Refuse un démarrage qui dépasserait les ressources réellement disponibles (§9)."""
    est = estimate(inst)
    if inst.engine == "local":
        return est
    if int((inst.params or {}).get("gpu_layers", 999)) == 0:
        est = {**est, "vram_mb": 0}  # mode CPU : aucune VRAM réservée, seule la mémoire vive est contrôlée
    need = int(est["vram_mb"])
    avail = resources.vram_available(exclude_instance=inst.id)
    if need and avail is None:
        raise DomainError("Aucun GPU détecté par le superviseur : démarrez en mode CPU (gpu_layers = 0) ou "
                          "vérifiez l'accès au GPU du conteneur d'inférence.")
    elif need and need > avail:
        raise DomainError(f"VRAM insuffisante : {need} Mo estimés (poids {est['weights_mb']} Mo + cache "
                          f"{est['kv_cache_mb']} Mo + tampons), {avail} Mo disponibles. Réduisez le contexte ou le "
                          "parallélisme, ou arrêtez une autre instance.")
    ram = resources.ram_available()
    if ram is not None and est.get("ram_mb", 0) > ram:
        raise DomainError(f"Mémoire vive insuffisante ({est['ram_mb']} Mo requis, {ram} Mo libres).")
    return est


def start(inst):
    if inst.status in ("running", "starting"):
        return inst
    est = admission(inst)
    inst.vram_mb = int(est.get("vram_mb", 0))
    inst.desired_state, inst.last_error, inst.restarts = "running", "", 0
    if inst.engine == "local":
        inst.status, inst.started_at, inst.last_health_at = "running", utcnow(), utcnow()
    else:
        inst.status = "starting"
    audit("instance.start", "instance", inst.id, vram_mb=inst.vram_mb)
    return inst


def stop(inst):
    inst.desired_state = "stopped"
    if inst.engine == "local" or inst.status in ("failed", "stopped"):
        inst.status, inst.pid, inst.endpoint = "stopped", 0, ""
    else:
        inst.status = "stopping"
    audit("instance.stop", "instance", inst.id)
    return inst


def restart(inst):
    if inst.engine == "local":
        return start(stop(inst))
    admission(inst)
    inst.desired_state, inst.status = "running", "stopping"  # le superviseur arrête puis relance
    inst.params = {**(inst.params or {}), "restart_requested": utcnow().isoformat()}
    audit("instance.restart", "instance", inst.id)
    return inst


def delete(inst):
    if inst.status not in ("stopped", "failed"):
        raise DomainError("Arrêtez l'instance avant de la supprimer.")
    if Session.scalar(select(InferenceRequest.id).where(InferenceRequest.instance_id == inst.id,
                                                        InferenceRequest.status.in_(("queued", "running")))):
        raise Conflict("Des requêtes sont en cours sur cette instance.")
    audit("instance.deleted", "instance", inst.id, name=inst.name)
    Session.delete(inst)


def usage_stats(inst, hours=24):
    from datetime import timedelta
    since = utcnow() - timedelta(hours=hours)
    row = Session.execute(select(func.count(), func.avg(InferenceRequest.latency_ms),
                                 func.sum(InferenceRequest.tokens_in + InferenceRequest.tokens_out))
                          .where(InferenceRequest.instance_id == inst.id, InferenceRequest.created_at >= since,
                                 InferenceRequest.status == "completed")).one()
    failed = Session.scalar(select(func.count()).select_from(InferenceRequest).where(
        InferenceRequest.instance_id == inst.id, InferenceRequest.created_at >= since,
        InferenceRequest.status == "failed")) or 0
    return {"completed": row[0] or 0, "avg_ms": int(row[1] or 0), "tokens": int(row[2] or 0), "failed": failed}
