"""Plan des modèles Cons (réglages « cons ») : ce que Y-GPU prépare seul, de façon idempotente, à chaque tick.

- **Validation, pour toutes les applications** (`validation_apps`) : une instance multimodale partagée
  (Qwen3.5-4B GGUF + MMProj) qui vérifie images et documents.
- **Conversation, pour les seules applications conversationnelles** (`conversation_apps` : Y-Food, Y-Shops,
  Y-Motors, Y-Thioune) : chacune a **son propre** modèle Qwen3.5-0.8B (« <app> Conversation Model », servi en
  GGUF par son instance dédiée), spécialisable par entraînement complet sans mélanger les connaissances.
- **Base d'entraînement** : Qwen3.5-0.8B en poids Transformers (safetensors), point de départ du premier Full FT ;
  les suivants repartent de la dernière version spécialisée de l'application.
- **Droits** : le service « chat » n'est ouvert qu'aux applications conversationnelles ; « training » aussi.

Les décisions de l'administrateur priment : un service, une instance arrêtée à la main ou un modèle supprimé ne
sont pas réimposés (seuls les éléments absents sont créés ; une instance n'est démarrée automatiquement que si elle
n'a jamais démarré). Sans GPU, l'admission refuse le démarrage et le motif reste affiché sur l'instance.
"""
import logging

from sqlalchemy import select

from ..db import Session
from ..models import ClientApp, Instance, ModelEntry, ModelVersion, Task
from ..utils import Conflict, DomainError
from . import apps as apps_svc, instances, library, settings
from .common import event

log = logging.getLogger("gpuserv.provision")
VALIDATION_SLUG = "cons-validation-qwen35-4b"
TRAINING_BASE_SLUG = "cons-base-qwen35-0-8b"
VALIDATION_INSTANCE = "validation-qwen35-4b"
READY = ("ready", "evaluated", "published")


def _codes(raw):
    return [c for c in (raw or "").replace(",", " ").split() if c]


def plan():
    cfg = settings.section("cons")
    return {"enabled": cfg["enabled"], "conversation_apps": _codes(cfg["conversation_apps"]),
            "validation_apps": _codes(cfg["validation_apps"]), "cfg": cfg}


def _model(slug, **fields):
    m = Session.scalar(select(ModelEntry).where(ModelEntry.slug == slug))
    if m is None:
        m = ModelEntry(slug=slug, status="registered", **fields)
        Session.add(m)
        Session.flush()
        event("library", f"Plan Cons : modèle {fields.get('name', slug)} enregistré", ref_type="model", ref_id=m.id)
    return m


def _ready_version(m, role):
    rows = Session.scalars(select(ModelVersion).where(ModelVersion.model_id == m.id, ModelVersion.status.in_(READY))
                           .order_by(ModelVersion.number.desc())).all()
    return next((v for v in rows if library.file_of(v, role)), None)


def _download_once(m, patterns, report, key):
    """Lance le téléchargement si le modèle n'a encore aucune version (ni en cours) ; un échec reste visible."""
    if Session.scalar(select(ModelVersion.id).where(ModelVersion.model_id == m.id).limit(1)):
        return
    if Session.scalar(select(Task.id).where(Task.kind == "download_model", Task.ref_id == m.id,
                                            Task.status.in_(("queued", "running")))):
        return
    try:
        library.request_download(m, patterns)
        report.setdefault("downloads", []).append(key)
    except (Conflict, DomainError) as exc:
        report.setdefault("errors", []).append(f"{key} : {exc}")


def _instance(name, kind, version, app_codes, ctx, report):
    inst = Session.scalar(select(Instance).where(Instance.name == name))
    if inst is None:
        if version is None:
            return None
        inst = instances.create({"name": name, "kind": kind, "engine": "rustingstrata",
                                 "model_version_id": version.id, "app_codes": list(app_codes), "ctx": str(ctx)})
        report.setdefault("instances", []).append(name)
    return inst


def _autostart(inst, report):
    if inst is None or inst.started_at is not None or inst.desired_state == "running":
        return
    try:
        instances.start(inst)
        report.setdefault("started", []).append(inst.name)
    except DomainError as exc:  # sans GPU ou VRAM insuffisante : motif affiché, nouvel essai au prochain tick
        if inst.last_error != str(exc)[:1000]:
            inst.last_error = str(exc)[:1000]


def _services(p):
    """Ouvre la conversation aux seules applications conversationnelles (si leurs services n'ont pas été modifiés)."""
    default = sorted(apps_svc.DEFAULT_SERVICES)
    for a in Session.scalars(select(ClientApp)).all():
        if sorted(a.services or []) != default:
            continue  # réglé par l'administrateur, ou plan déjà appliqué
        if a.code in p["conversation_apps"]:
            a.services = sorted(set(apps_svc.DEFAULT_SERVICES) | {"training"})
        elif a.code in p["validation_apps"]:
            a.services = sorted(s for s in apps_svc.DEFAULT_SERVICES if s != "chat")
        else:
            continue
        event("apps", f"Plan Cons : services de {a.code} = {', '.join(a.services)}", ref_type="app", ref_id=a.id)


def ensure():
    """Applique le plan (idempotent). Renvoie un compte rendu des actions du tick."""
    p = plan()
    if not p["enabled"]:
        return {}
    cfg, report = p["cfg"], {}
    _services(p)
    # Validation multimodale partagée.
    vm = _model(VALIDATION_SLUG, name="Qwen3.5-4B multimodal — validation Cons", family="validation", kind="base",
                hf_repo=cfg["validation_repo"], architecture="Qwen3_5ForConditionalGeneration", params_b=4.0,
                license="apache-2.0", multimodal=True, context_length=262144,
                notes="Plan Cons : validation des images et documents de toutes les applications.")
    _download_once(vm, cfg["validation_files"], report, "validation")
    vv = _ready_version(vm, "gguf")
    if vv is not None and not library.file_of(vv, "mmproj"):
        vv = None
    _autostart(_instance(VALIDATION_INSTANCE, "validation", vv, [], cfg["validation_ctx"], report), report)
    # Base d'entraînement (poids Transformers).
    base = _model(TRAINING_BASE_SLUG, name="Qwen3.5-0.8B — base d'entraînement Cons", family="conversation",
                  kind="base", hf_repo=cfg["training_repo"], architecture="Qwen3_5ForConditionalGeneration",
                  params_b=0.8, license="apache-2.0", context_length=262144,
                  notes="Plan Cons : point de départ du Full FT des modèles de conversation des applications.")
    _download_once(base, "*.safetensors *.json merges.txt vocab.json chat_template.jinja", report, "base")
    # Un modèle de conversation propre à chaque application conversationnelle.
    for code in p["conversation_apps"]:
        if not apps_svc.by_code(code):
            continue
        m = library.specialized_model(code)
        if not m.hf_repo:
            m.hf_repo, m.architecture, m.params_b, m.license = cfg["conversation_repo"], \
                "Qwen3_5ForConditionalGeneration", 0.8, "apache-2.0"
            m.notes = (f"Plan Cons : modèle de conversation propre à {code} (Qwen3.5-0.8B), spécialisé par "
                       "entraînement complet sur les données de l'application.")
        _download_once(m, cfg["conversation_files"], report, f"conversation:{code}")
        _autostart(_instance(f"conversation-{code}", "conversation", _ready_version(m, "gguf"), [code],
                             cfg["conversation_ctx"], report), report)
    if report:
        log.info("Plan Cons : %s", report)
    return report


def status():
    """Vue du tableau de bord : état de chaque élément du plan."""
    p = plan()
    rows = []

    def add(label, slug=None, model=None, instance=None):
        m = model or (Session.scalar(select(ModelEntry).where(ModelEntry.slug == slug)) if slug else None)
        inst = Session.scalar(select(Instance).where(Instance.name == instance)) if instance else None
        rows.append({"label": label, "model": m, "instance": inst,
                     "version": _ready_version(m, "gguf") or _ready_version(m, "weights") if m else None})

    add("Validation (toutes les applications)", VALIDATION_SLUG, instance=VALIDATION_INSTANCE)
    add("Base d'entraînement Qwen3.5-0.8B", TRAINING_BASE_SLUG)
    for code in p["conversation_apps"]:
        m = Session.scalar(select(ModelEntry).where(ModelEntry.app_code == code, ModelEntry.kind == "finetuned",
                                                    ModelEntry.family == "conversation"))
        add(f"Conversation {code}", model=m, instance=f"conversation-{code}")
    return {"plan": p, "rows": rows}
