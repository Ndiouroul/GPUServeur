"""Model Library (README §7.1, §11) : modèles de base, spécialisés, checkpoints, adaptateurs, prêts pour
l'inférence ; versions, fichiers (clé, taille, empreinte) et contrôles de compatibilité."""
import re

from flask import current_app
from sqlalchemy import func, select

from ..db import Session
from ..models import ClientApp, Instance, ModelEntry, ModelVersion, Task
from ..utils import Conflict, DomainError, NotFound, slugify, utcnow
from . import hf, tasks
from .common import audit, event

FAMILIES = {"conversation": "Conversationnel", "validation": "Validation multimodale", "other": "Autre"}
KINDS = {"base": "Modèle de base", "finetuned": "Modèle entraîné", "checkpoint": "Checkpoint",
         "adapter": "Adaptateur (LoRA)", "inference": "Prêt pour l'inférence"}
ROLES = ("gguf", "mmproj", "weights", "tokenizer", "config", "other")


def role_of(name):
    n = name.lower().rsplit("/", 1)[-1]
    if n.endswith(".gguf"):
        return "mmproj" if "mmproj" in n else "gguf"
    if n.endswith((".safetensors", ".bin", ".pt")) and not n.startswith(("training_args", "optimizer", "scheduler",
                                                                          "rng_state")):
        return "weights"
    if n.startswith(("tokenizer", "vocab", "merges", "special_tokens")) or n.endswith(".model") or \
            n == "chat_template.jinja":
        return "tokenizer"
    if n.endswith(".json"):
        return "config"
    return "other"


def get(model_id):
    m = Session.get(ModelEntry, model_id or "")
    if not m:
        raise NotFound("Modèle introuvable.")
    return m


def get_version(version_id):
    v = Session.get(ModelVersion, version_id or "")
    if not v:
        raise NotFound("Version introuvable.")
    return v


def models(family=None, kind=None, app_code=None, include_archived=False):
    q = select(ModelEntry)
    if family:
        q = q.where(ModelEntry.family == family)
    if kind:
        q = q.where(ModelEntry.kind == kind)
    if app_code:
        q = q.where(ModelEntry.app_code == app_code)
    if not include_archived:
        q = q.where(ModelEntry.status != "archived")
    return Session.scalars(q.order_by(ModelEntry.family, ModelEntry.name)).all()


def versions(m):
    return Session.scalars(select(ModelVersion).where(ModelVersion.model_id == m.id)
                           .order_by(ModelVersion.number.desc())).all()


def latest_ready(m):
    return Session.scalar(select(ModelVersion).where(ModelVersion.model_id == m.id, ModelVersion.status.in_(
        ("ready", "evaluated", "published"))).order_by(ModelVersion.number.desc()).limit(1))


def next_number(m):
    return (Session.scalar(select(func.max(ModelVersion.number)).where(ModelVersion.model_id == m.id)) or 0) + 1


def file_of(v, role):
    return next((f for f in (v.files or []) if f.get("role") == role), None)


def new_version(m, source, **kw):
    v = ModelVersion(model_id=m.id, number=next_number(m), source=source, **kw)
    Session.add(v)
    Session.flush()
    if not v.storage_prefix:
        root = f"trained_models/{m.app_code}" if m.app_code else "base_models"
        v.storage_prefix = f"{root}/{m.slug}/v{v.number}"
    return v


def _unique_slug(base):
    slug, n = slugify(base)[:70], 2
    while Session.scalar(select(ModelEntry.id).where(ModelEntry.slug == slug)):
        slug, n = f"{slugify(base)[:66]}-{n}", n + 1
    return slug


def register(form):
    """Enregistre un modèle Hugging Face (fiche, licence, configuration, formats) sans le télécharger."""
    repo = hf.check_repo(form.get("hf_repo"))
    family = form.get("family") if form.get("family") in FAMILIES else "conversation"
    kind = form.get("kind") if form.get("kind") in KINDS else "base"
    app_code = form.get("app_code") or None
    if app_code and not Session.scalar(select(ClientApp.id).where(ClientApp.code == app_code)):
        raise DomainError("Application inconnue.")
    revision = (form.get("revision") or "main").strip()
    if not hf.REV_RE.match(revision):
        raise DomainError("Révision invalide.")
    if Session.scalar(select(ModelEntry.id).where(ModelEntry.hf_repo == repo, ModelEntry.revision == revision,
                                                  ModelEntry.app_code.is_(app_code) if app_code is None
                                                  else ModelEntry.app_code == app_code)):
        raise Conflict("Ce dépôt est déjà dans la bibliothèque.")
    info = {}
    if not form.get("offline"):
        info = hf.model_info(repo, revision)
    m = ModelEntry(slug=_unique_slug(form.get("name") or repo.split("/")[-1]), name=(form.get("name") or repo)[:120],
                   family=family, kind=kind, app_code=app_code, hf_repo=repo, revision=revision,
                   architecture=info.get("architecture", ""), params_b=float(info.get("params_b") or 0),
                   license=info.get("license", ""), multimodal=bool(info.get("multimodal")),
                   context_length=int(info.get("context_length") or 0), info=info)
    Session.add(m)
    Session.flush()
    audit("model.registered", "model", m.id, repo=repo)
    return m


def refresh_info(m):
    if not m.hf_repo:
        raise DomainError("Modèle sans dépôt Hugging Face.")
    info = hf.model_info(m.hf_repo, m.revision)
    m.info = {**(m.info or {}), **info}
    m.architecture, m.params_b, m.license = info.get("architecture", ""), float(info.get("params_b") or 0), \
        info.get("license", "")
    m.multimodal, m.context_length = bool(info.get("multimodal")), int(info.get("context_length") or 0)
    return m


def request_download(m, patterns):
    """Télécharge les fichiers choisis (motifs) dans une nouvelle version — exécuté par Processing."""
    if not m.hf_repo:
        raise DomainError("Modèle sans dépôt Hugging Face.")
    pats = [p.strip() for p in re.split(r"[\s,]+", patterns or "") if p.strip()][:20]
    for p in pats:
        if not re.fullmatch(r"[A-Za-z0-9_.*?/@+=\[\]-]{1,120}", p):
            raise DomainError(f"Motif invalide : {p[:40]}")
    if Session.scalar(select(Task.id).where(Task.kind == "download_model", Task.ref_id == m.id,
                                            Task.status.in_(("queued", "running")))):
        raise Conflict("Un téléchargement de ce modèle est déjà en cours.")
    v = new_version(m, "download", status="pending", label=", ".join(pats)[:80] or "complet")
    m.status = "downloading"
    t = tasks.create("download_model", "model", m.id, {"version_id": v.id, "patterns": pats}, priority=4)
    audit("model.download_requested", "model", m.id, version=v.number, patterns=pats)
    return v, t


def set_version_status(v, status):
    if status not in ("published", "archived", "ready"):
        raise DomainError("Statut invalide.")
    if status == "archived" and Session.scalar(select(Instance.id).where(Instance.model_version_id == v.id,
                                                                         Instance.status != "stopped")):
        raise Conflict("Version utilisée par une instance active.")
    if status == "published" and v.status not in ("ready", "evaluated", "published"):
        raise DomainError("Seule une version prête ou évaluée peut être publiée.")
    v.status = status
    if status == "published":
        v.published_at = utcnow()
    audit(f"model_version.{status}", "model_version", v.id)
    return v


def archive(m):
    if Session.scalar(select(Instance.id).join(ModelVersion, Instance.model_version_id == ModelVersion.id)
                      .where(ModelVersion.model_id == m.id, Instance.status != "stopped")):
        raise Conflict("Modèle utilisé par une instance active.")
    m.status = "archived"
    audit("model.archived", "model", m.id)


def accessible_to(app):
    """Modèles qu'une application peut consulter (§2.1) : liste explicite, sinon ses modèles et les modèles de base."""
    rows = models()
    if app.model_ids:
        return [m for m in rows if m.id in app.model_ids]
    return [m for m in rows if m.app_code in (None, app.code)]


def ensure_defaults():
    """Modèles initiaux enregistrés sans téléchargement (à lancer/planifiés par provision).

    Désactivable via BASE_CHAT_REPO/BASE_VALIDATION_REPO vides : permet de garantir qu'UN SEUL modèle
    (Qwen 3.5 4B GGUF + mmproj) est prévu/téléchargé.
    """
    cfg = current_app.config
    for repo, name, family in ((cfg.get("BASE_CHAT_REPO"), "Qwen 3.5 0.8B — conversation", "conversation"),
                               (cfg.get("BASE_VALIDATION_REPO"), "Qwen 3.5 4B multimodal — validation", "validation")):
        if repo and hf.REPO_RE.match(repo) and not Session.scalar(select(ModelEntry.id).where(
                ModelEntry.hf_repo == repo, ModelEntry.app_code.is_(None))):
            Session.add(ModelEntry(slug=_unique_slug(repo.split("/")[-1]), name=name, family=family, kind="base",
                                   hf_repo=repo, multimodal=family == "validation",
                                   notes="Modèle initial : fiche et fichiers à récupérer depuis la bibliothèque "
                                         "(compatibilité GGUF / MMProj à confirmer)."))
            event("library", f"Modèle initial enregistré : {repo}")


def specialized_model(app_code):
    """Modèle conversationnel spécialisé d'une application (« eTune Conversation Model », §6.1)."""
    m = Session.scalar(select(ModelEntry).where(ModelEntry.app_code == app_code, ModelEntry.kind == "finetuned",
                                                ModelEntry.family == "conversation"))
    if m is None:
        app = Session.scalar(select(ClientApp).where(ClientApp.code == app_code))
        label = (app.name.split(" (")[0] if app else app_code)
        m = ModelEntry(slug=_unique_slug(f"{app_code}-conversation"), name=f"{label} Conversation Model",
                       family="conversation", kind="finetuned", app_code=app_code, status="ready")
        Session.add(m)
        Session.flush()
    return m
