"""Plan des modèles Cons (réglages « cons ») : ce que Y-GPU prépare seul, de façon idempotente, à chaque tick.

- **Validation, pour toutes les applications** (`validation_apps`) : une instance multimodale partagée
  Qwen3.5-4B **Q4_K_M** (GGUF) + **mmproj** (images/documents).
- **Conversation** (`conversation_apps` : Y-Thioune, Y-Food, Y-Motors, Y-Shops, Daaradji) : chacune a **son propre**
  modèle Qwen3.5-0.8B **Q4_K_M** (« <app> Conversation Model », GGUF, instance dédiée), spécialisable par full
  fine-tuning sur le domaine de l'application (sans mélanger les connaissances).
- **Base d'entraînement** : Qwen3.5-0.8B en poids Transformers (safetensors), point de départ du Full FT ;
  les suivants repartent de la dernière version spécialisée de l'application.
- **Droits** : le service « chat » n'est ouvert qu'aux applications conversationnelles ; « training » aussi.

Les décisions de l'administrateur priment : un service, une instance arrêtée à la main ou un modèle supprimé ne
sont pas réimposés (seuls les éléments absents sont créés ; une instance n'est démarrée automatiquement que si elle
n'a jamais démarré). Sans GPU, l'admission refuse le démarrage et le motif reste affiché sur l'instance.
"""
import logging
from datetime import timedelta

from sqlalchemy import func, select

from ..db import Session
from ..models import ClientApp, Instance, ModelEntry, ModelVersion, Task
from ..utils import Conflict, DomainError, utcnow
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


def _conv_instance_name(code):
    return f"conversation-{code}"


def _all_conv_names(p):
    return [_conv_instance_name(c) for c in p["conversation_apps"] if apps_svc.by_code(c)]


def _estimated_vram_mb(inst):
    """Estimation VRAM (Mo) pour une instance, 0 si inconnue/local."""
    try:
        if inst is None or inst.engine == "local":
            return 0
        return int(instances.estimate(inst).get("vram_mb", 0)) + int((inst.params or {}).get("vram_margin", 512))
    except Exception:
        return 0


def _can_run_parallel(p):
    """Calcul prealable: les 5 conversations 0.8B tiennent-elles avec la validation 4B ?"""
    from . import resources, settings as _settings
    conv_names = set(_all_conv_names(p))
    insts = Session.scalars(select(Instance).where(Instance.name.in_(conv_names | {VALIDATION_INSTANCE}))).all()
    by = {i.name: i for i in insts}
    val = by.get(VALIDATION_INSTANCE)
    convs = [by[n] for n in conv_names if by.get(n)]
    if not val or not convs:
        return False
    need = sum(_estimated_vram_mb(i) for i in convs) + _estimated_vram_mb(val)
    avail = resources.vram_available()
    if avail is None:
        return False
    # vram_available() déduit déjà vram_reserve_mb : ne pas le compter une seconde fois.
    return need <= avail


def ensure():
    """Applique le plan (idempotent). Renvoie un compte rendu des actions du tick."""
    p = plan()
    if not p["enabled"]:
        return {}
    cfg, report = p["cfg"], {}
    _services(p)

    # 1) Validation multimodale partagee : Qwen 3.5 4B Q4 + mmproj (images/documents).
    vm = _model(VALIDATION_SLUG, name="Qwen3.5-4B Q4 multimodal — validation", family="validation", kind="base",
                hf_repo=cfg["validation_repo"], architecture="Qwen3_5ForConditionalGeneration", params_b=4.0,
                license="apache-2.0", multimodal=True, context_length=262144,
                notes="Validation multimodale (images + documents) : GGUF Q4 + mmproj.")
    _download_once(vm, cfg["validation_files"], report, "validation")
    vv = _ready_version(vm, "gguf")
    if vv is not None and not library.file_of(vv, "mmproj"):
        vv = None
    val_inst = _instance(VALIDATION_INSTANCE, "validation", vv, [], cfg["validation_ctx"], report)

    # 2) Base d'entrainement (poids Transformers) pour full-finetuner les 0.8B par domaine.
    if cfg.get("training_enabled"):
        base = _model(TRAINING_BASE_SLUG, name="Qwen3.5-0.8B — base d'entraînement", family="conversation",
                      kind="base", hf_repo=cfg["training_repo"], architecture="Qwen3_5ForConditionalGeneration",
                      params_b=0.8, license="apache-2.0", context_length=262144,
                      notes="Point de départ du full fine-tuning des modèles de conversation par application.")
        _download_once(base, "*.safetensors *.json merges.txt vocab.json chat_template.jinja", report, "base")

    # 3) 5 modeles de conversation Qwen 3.5 0.8B Q4, un par application (personnalisables par FT).
    conv_insts = []
    if cfg.get("conversation_models_enabled"):
        for code in p["conversation_apps"]:
            if not apps_svc.by_code(code):
                continue
            m = library.specialized_model(code)
            if not m.hf_repo:
                m.hf_repo, m.architecture, m.params_b, m.license = cfg["conversation_repo"], \
                    "Qwen3_5ForConditionalGeneration", 0.8, "apache-2.0"
            m.notes = (f"Modèle de conversation propre à {code} (Qwen3.5-0.8B Q4), à spécialiser par full fine-tuning "
                       "sur le domaine de l'application.")
            _download_once(m, cfg["conversation_files"], report, f"conversation:{code}")
            inst = _instance(_conv_instance_name(code), "conversation", _ready_version(m, "gguf"), [code],
                             cfg["conversation_ctx"], report)
            if inst:
                conv_insts.append(inst)

    # Demarrage : conversations prioritaires. La validation ne demarre auto que si elle tient en parallele.
    for inst in conv_insts:
        _autostart(inst, report)
    if val_inst and not cfg.get("arbitration_enabled"):
        _autostart(val_inst, report)
    elif val_inst and _can_run_parallel(p):
        _autostart(val_inst, report)
    # sinon: validation arretee, lancee a la demande par arbitrate().

    if report:
        log.info("Plan Cons : %s", report)
    return report


def arbitrate():
    """Arbitrage memoire (toutes les ~60s).

    - Les 5 modeles de conversation 0.8B sont prioritaires.
    - Si tout (5x0.8B + 1x4B+mmproj) tient en memoire: tout tourne en parallele.
    - Sinon: la validation 4B ne tourne que sur demande. Quand une demande de validation arrive,
      on arrete les conversations les moins utilisees pour faire de la place, on demarre la validation,
      on traite, puis quand la file est vide depuis validation_idle_seconds on redemarre les conversations.
    """
    from datetime import timedelta
    from . import inference as _inf, resources as _res
    p = plan()
    cfg = p["cfg"]
    if not p["enabled"] or not cfg.get("arbitration_enabled"):
        return {}

    val = Session.scalar(select(Instance).where(Instance.name == VALIDATION_INSTANCE))
    conv_names = _all_conv_names(p)
    convs = [i for i in Session.scalars(select(Instance).where(Instance.name.in_(conv_names))).all()]
    if not val or not convs:
        return {}

    pending = Session.scalar(select(func.count()).select_from(_inf.InferenceRequest).where(
        _inf.InferenceRequest.kind == "validate", _inf.InferenceRequest.status.in_(("queued", "running")))) or 0

    # Cas 1 : tout tient en parallele -> tout doit tourner.
    if _can_run_parallel(p):
        changed = []
        for inst in convs + [val]:
            if inst.desired_state != "running" and inst.status in ("stopped", "failed"):
                try:
                    instances.start(inst); changed.append(f"start:{inst.name}")
                except DomainError:
                    pass
        return {"mode": "parallel", "pending": pending, "changed": changed}

    # Cas 2 : pas assez de memoire pour tout -> bascule a la demande.
    report = {"mode": "swap", "pending": pending}

    def _can_fit_validation(stopped_ids):
        # estimation: validation + convs encore actives (non stoppees)
        active = [c for c in convs if c.id not in stopped_ids and c.desired_state == "running" and c.status in ("running", "starting")]
        need = _estimated_vram_mb(val) + sum(_estimated_vram_mb(c) for c in active)
        avail = _res.vram_available()
        if avail is None:
            # sans mesure GPU, on ne peut pas calculer -> on arrete tout sauf si deja arrete
            return len(active) == 0
        # vram_available() déduit déjà vram_reserve_mb : ne pas le compter une seconde fois.
        return need <= avail

    if pending > 0:
        # Demandes en attente : liberer de la place puis demarrer la validation.
        if val.status not in ("running", "starting"):
            running_convs = [c for c in convs if c.status in ("running", "starting") and c.desired_state != "stopped"]
            # moins utilise = dernier usage le plus ancien (jamais utilise d'abord)
            def last_use(i):
                return (i.stats or {}).get("last_at") or ""
            stopped_ids = set()
            for inst in sorted(running_convs, key=last_use):
                if _can_fit_validation(stopped_ids):
                    break
                instances.stop(inst)
                stopped_ids.add(inst.id)
                report.setdefault("stopped", []).append(inst.name)
            if _can_fit_validation(stopped_ids):
                try:
                    instances.start(val)
                    report["validation"] = "starting"
                except DomainError as exc:
                    report["validation_blocked"] = str(exc)[:200]
            else:
                report["validation"] = "waiting_capacity"
        return report

    # Pas de demande en attente : si validation inactive depuis assez longtemps, la couper et relancer les convs.
    idle_s = int(cfg.get("validation_idle_seconds", 120))
    last = (val.stats or {}).get("last_at")
    idle = True
    if last:
        try:
            from datetime import datetime
            t = datetime.fromisoformat(str(last).replace("Z", "+00:00"))
            if t.tzinfo is None:
                t = t.replace(tzinfo=utcnow().tzinfo)
            idle = (utcnow() - t) >= timedelta(seconds=idle_s)
        except Exception:
            idle = val.status in ("stopped", "failed")
    else:
        idle = val.status != "running" or not val.started_at

    if idle and val.desired_state != "stopped" and val.status in ("running", "starting"):
        instances.stop(val)
        report["validation"] = "stopping_idle"
    # relancer les conversations arretees (si validation pas en cours / en arret)
    if val.status in ("stopped", "failed", "stopping") or val.desired_state == "stopped":
        for inst in convs:
            if inst.desired_state != "running" and inst.status in ("stopped", "failed"):
                try:
                    instances.start(inst); report.setdefault("restarted", []).append(inst.name)
                except DomainError:
                    pass
    return report


def status():
    """Vue du tableau de bord : etat de chaque element du plan."""
    p = plan()
    cfg = p["cfg"]
    rows = []

    def add(label, slug=None, model=None, instance=None):
        m = model or (Session.scalar(select(ModelEntry).where(ModelEntry.slug == slug)) if slug else None)
        inst = Session.scalar(select(Instance).where(Instance.name == instance)) if instance else None
        rows.append({"label": label, "model": m, "instance": inst,
                     "version": _ready_version(m, "gguf") or _ready_version(m, "weights") if m else None})

    add("Validation multimodale Qwen3.5-4B Q4 (+mmproj)", VALIDATION_SLUG, instance=VALIDATION_INSTANCE)
    if cfg.get("training_enabled"):
        add("Base d'entraînement Qwen3.5-0.8B (full FT)", TRAINING_BASE_SLUG)
    if cfg.get("conversation_models_enabled"):
        for code in p["conversation_apps"]:
            m = Session.scalar(select(ModelEntry).where(ModelEntry.app_code == code, ModelEntry.kind == "finetuned",
                                                        ModelEntry.family == "conversation"))
            add(f"Conversation {code} — Qwen3.5-0.8B Q4", model=m, instance=f"conversation-{code}")
    return {"plan": p, "rows": rows}
