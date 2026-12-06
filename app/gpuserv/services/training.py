"""Training Manager (README §7.3–7.6, §9) : configuration, admission selon les ressources, file, suivi,
reprise depuis checkpoint, évaluation comparée au modèle de base et export vers l'application destinataire.

Chaque application a ses propres entraînements et datasets (§7.4) : un job n'accepte qu'un dataset de la même
application (ou commun) et produit une version du modèle spécialisé de cette application.
"""
import re
from datetime import timedelta

from sqlalchemy import func, select

from ..db import Session, lock_row
from ..models import (Checkpoint, ClientApp, Dataset, DatasetVersion, Evaluation, Export, InferenceRequest,
                      ModelEntry, ModelVersion, Task, TrainingJob, TrainingMetric)
from ..utils import Conflict, DomainError, NotFound, utcnow
from . import library, resources, settings, tasks
from .common import audit, emit, event, next_number

METHODS = {"full": "Full Fine-Tuning", "lora": "LoRA", "qlora": "QLoRA"}
PRECISIONS = ("bf16", "fp16", "fp32")
OPTIMIZERS = ("adamw_torch", "adamw_8bit", "adafactor", "sgd")
DEFAULTS = {"learning_rate": 1e-5, "batch_size": 4, "epochs": 3, "gradient_accumulation": 4, "context_length": 2048,
            "precision": "bf16", "optimizer": "adamw_torch", "checkpoint_steps": 200, "eval_steps": 200,
            "warmup_ratio": 0.03, "weight_decay": 0.0, "gradient_checkpointing": True, "lora_r": 16,
            "lora_alpha": 32, "lora_dropout": 0.05, "device": "auto", "seed": 42}
BOUNDS = {"learning_rate": (1e-8, 1e-2), "batch_size": (1, 512), "epochs": (0.01, 100), "gradient_accumulation": (1, 512),
          "context_length": (64, 131072), "checkpoint_steps": (1, 1000000), "eval_steps": (1, 1000000),
          "warmup_ratio": (0, 0.5), "weight_decay": (0, 1), "lora_r": (1, 512), "lora_alpha": (1, 1024),
          "lora_dropout": (0, 0.9), "seed": (0, 2 ** 31)}


def get(job_id):
    j = Session.get(TrainingJob, job_id or "")
    if not j:
        raise NotFound("Entraînement introuvable.")
    return j


def jobs(app_code=None, limit=200):
    q = select(TrainingJob)
    if app_code:
        q = q.where(TrainingJob.app_code == app_code)
    return Session.scalars(q.order_by(TrainingJob.created_at.desc()).limit(limit)).all()


def parse_params(form, method):
    p = dict(DEFAULTS)
    for key, (lo, hi) in BOUNDS.items():
        raw = form.get(key)
        if raw in (None, ""):
            continue
        try:
            val = float(raw)
        except (TypeError, ValueError):
            raise DomainError(f"Paramètre {key} invalide.")
        if not lo <= val <= hi:
            raise DomainError(f"{key} doit être compris entre {lo} et {hi}.")
        p[key] = val if isinstance(DEFAULTS[key], float) else int(val)
    for key, allowed in (("precision", PRECISIONS), ("optimizer", OPTIMIZERS), ("device", ("auto", "cuda", "cpu"))):
        if form.get(key):
            if form[key] not in allowed:
                raise DomainError(f"{key} invalide.")
            p[key] = form[key]
    if "gradient_checkpointing" in form:
        p["gradient_checkpointing"] = str(form.get("gradient_checkpointing")).lower() in ("1", "true", "on")
    if method == "qlora":
        p["precision"] = "bf16" if p["precision"] == "fp32" else p["precision"]
    return p


def create(form, requested_by="admin"):
    """Crée un job : vérifie modèle, dataset et ressources estimées ; il part en file (ou différé)."""
    app_code = form.get("app_code") or ""
    app = Session.scalar(select(ClientApp).where(ClientApp.code == app_code))
    if not app:
        raise DomainError("Application destinataire inconnue.")
    method = form.get("method") or "full"
    if method not in METHODS:
        raise DomainError("Méthode invalide.")
    key = (form.get("idempotency_key") or "").strip()[:80] or None
    if key:
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{8,80}", key):
            raise DomainError("Clé d'idempotence invalide.")
        prev = Session.scalar(select(TrainingJob).where(TrainingJob.idempotency_key == key))
        if prev:
            return prev
    base = library.get_version(form.get("base_version_id"))
    model = library.get(base.model_id)
    if base.status not in ("ready", "evaluated", "published"):
        raise DomainError("La version de base doit être prête (téléchargée).")
    if not library.file_of(base, "weights"):
        raise DomainError("La version de base ne contient pas de poids Transformers (safetensors) entraînables.")
    if model.app_code and model.app_code != app_code:
        raise DomainError("Ce modèle appartient à une autre application.")
    dv = Session.get(DatasetVersion, form.get("dataset_version_id") or "")
    if not dv or dv.status != "ready":
        raise DomainError("Version de dataset prête requise.")
    ds = Session.get(Dataset, dv.dataset_id)
    if ds.app_code and ds.app_code != app_code:
        raise DomainError("Le dataset appartient à une autre application : les connaissances ne sont pas mélangées.")
    params = parse_params(form, method)
    resume = form.get("resume_checkpoint_id") or None
    estimate = resources.estimate_training(model.info or {}, model.params_b, method, params)
    j = TrainingJob(number=next_number("TRN"), app_code=app_code, base_version_id=base.id, dataset_version_id=dv.id,
                    method=method, params=params, estimate=estimate, status="pending", idempotency_key=key,
                    requested_by=requested_by[:40], resume_checkpoint_id=resume)
    Session.add(j)
    Session.flush()
    audit("training.created", "training", j.id, app=app_code, method=method, actor=requested_by)
    admit(j)
    return j


def _device_for(j):
    """cuda si un GPU est détecté et que l'estimation y tient ; cpu sur demande ou à défaut (petits modèles)."""
    want = (j.params or {}).get("device", "auto")
    avail = resources.vram_available(exclude_job=j.id)
    need = int((j.estimate or {}).get("vram_mb", 0))
    if want in ("auto", "cuda") and avail is not None:
        if need <= avail:
            return "cuda", ""
        return None, f"VRAM insuffisante : {need} Mo estimés, {avail} Mo disponibles."
    if want == "cuda":
        return None, "Aucun GPU détecté."
    ram = resources.ram_available()
    if ram is not None and need > ram:
        return None, f"Mémoire insuffisante pour un entraînement sur CPU ({need} Mo estimés, {ram} Mo libres)."
    return "cpu", ""


def admit(j):
    """Admission (§9) : priorité à l'inférence, un nombre limité d'entraînements simultanés, ressources suffisantes."""
    if j.status not in ("pending", "deferred"):
        return j.status
    res = settings.section("resources")
    running = Session.scalar(select(func.count()).select_from(TrainingJob).where(
        TrainingJob.status.in_(("queued", "running")))) or 0
    backlog = Session.scalar(select(func.count()).select_from(InferenceRequest).where(
        InferenceRequest.kind == "validate", InferenceRequest.status == "queued")) or 0
    reason = ""
    if running >= int(res["max_concurrent_training"]):
        reason = "Un autre entraînement occupe les ressources."
    elif backlog >= int(res["defer_training_if_validation_queue"]):
        reason = f"File de validation chargée ({backlog} demandes) : l'inférence est prioritaire."
    device = None
    if not reason:
        device, reason = _device_for(j)
    if reason:
        if j.status != "deferred" or j.defer_reason != reason:
            event("training", f"Entraînement {j.number} différé : {reason}", "info", "training", j.id)
        j.status, j.defer_reason = "deferred", reason
        return "deferred"
    j.estimate = {**(j.estimate or {}), "device": device}
    j.status, j.defer_reason = "queued", ""
    t = tasks.create("train", "training", j.id, {"device": device}, priority=3)
    j.task_id = t.id
    return "queued"


def schedule():
    """Worker : réexamine les entraînements différés et détecte les entraînements bloqués."""
    n = 0
    for j in Session.scalars(lock_row(select(TrainingJob).where(TrainingJob.status.in_(("pending", "deferred")))
                                      .order_by(TrainingJob.created_at), skip_locked=True)).all():
        if admit(j) == "queued":
            n += 1
    return n


def cancel(j):
    if j.status in ("completed", "failed", "cancelled"):
        raise DomainError("Entraînement déjà terminé.")
    if j.status in ("pending", "deferred", "queued"):
        j.status, j.finished_at = "cancelled", utcnow()
        if j.task_id:
            t = Session.get(Task, j.task_id)
            if t and t.status in ("queued", "deferred"):
                t.status, t.finished_at = "cancelled", utcnow()
    else:
        j.cancel_requested = True
        if j.task_id:
            t = Session.get(Task, j.task_id)
            if t:
                t.cancel_requested = True
    audit("training.cancel", "training", j.id)
    return j


def resume(j):
    """Reprise depuis le dernier checkpoint (§8) : nouveau job lié, mêmes données et paramètres."""
    if j.status not in ("failed", "cancelled"):
        raise DomainError("Seul un entraînement interrompu peut être repris.")
    ckp = last_checkpoint(j)
    if not ckp:
        raise DomainError("Aucun checkpoint enregistré : relancez un nouvel entraînement.")
    nj = TrainingJob(number=next_number("TRN"), app_code=j.app_code, base_version_id=j.base_version_id,
                     dataset_version_id=j.dataset_version_id, method=j.method, params=j.params, estimate=j.estimate,
                     status="pending", requested_by=j.requested_by, resume_checkpoint_id=ckp.id)
    Session.add(nj)
    Session.flush()
    audit("training.resumed", "training", nj.id, source=j.id, checkpoint=ckp.step)
    admit(nj)
    return nj


def last_checkpoint(j):
    return Session.scalar(select(Checkpoint).where(Checkpoint.job_id == j.id).order_by(Checkpoint.step.desc()).limit(1))


def metrics(j, limit=2000):
    return Session.scalars(select(TrainingMetric).where(TrainingMetric.job_id == j.id)
                           .order_by(TrainingMetric.step).limit(limit)).all()


def checkpoints(j):
    return Session.scalars(select(Checkpoint).where(Checkpoint.job_id == j.id).order_by(Checkpoint.step)).all()


def stalled(minutes=None):
    minutes = minutes or int(settings.section("training")["stalled_minutes"])
    limit = utcnow() - timedelta(minutes=minutes)
    out = []
    for j in Session.scalars(select(TrainingJob).where(TrainingJob.status == "running")).all():
        t = Session.get(Task, j.task_id) if j.task_id else None
        if t is None or (t.heartbeat_at or t.started_at or j.started_at) < limit:
            out.append(j)
    return out


# ------------------------------------------------------------------ appelé par le trainer (Processing)
def on_start(j, total_steps):
    j.status, j.started_at, j.total_steps = "running", j.started_at or utcnow(), int(total_steps)


def on_log(j, step, epoch, logs, gpu_mem_mb=None):
    loss, eval_loss = logs.get("loss"), logs.get("eval_loss")
    Session.add(TrainingMetric(job_id=j.id, step=int(step), epoch=float(epoch or 0),
                               loss=float(loss) if loss is not None else None,
                               eval_loss=float(eval_loss) if eval_loss is not None else None,
                               learning_rate=logs.get("learning_rate"), gpu_mem_mb=gpu_mem_mb))
    j.step, j.epoch = int(step), float(epoch or 0)
    j.progress = round(j.step / j.total_steps, 4) if j.total_steps else 0
    j.last_metrics = {**(j.last_metrics or {}), **{k: v for k, v in logs.items() if isinstance(v, (int, float))}}


def on_checkpoint(j, step, prefix, files):
    c = Checkpoint(job_id=j.id, step=int(step), prefix=prefix, files=files,
                   size_bytes=sum(int(f.get("size", 0)) for f in files))
    Session.add(c)
    return c


def on_complete(j, prefix, files):
    """Produit la version du modèle spécialisé de l'application, puis met l'évaluation en file (§7.5)."""
    m = library.specialized_model(j.app_code)
    base = Session.get(ModelVersion, j.base_version_id)
    base_model = Session.get(ModelEntry, base.model_id)
    m.parent_id = m.parent_id or base_model.id
    m.info = {**(base_model.info or {}), **{k: v for k, v in (m.info or {}).items() if k == "history"}}
    m.architecture, m.params_b, m.context_length = base_model.architecture, base_model.params_b, \
        base_model.context_length
    v = library.new_version(m, "training", status="ready", training_job_id=j.id, dataset_version_id=j.dataset_version_id,
                            config={"method": j.method, "params": j.params, "base_version_id": j.base_version_id,
                                    "dataset_version_id": j.dataset_version_id},
                            files=files, size_bytes=sum(int(f.get("size", 0)) for f in files),
                            storage_prefix=prefix, label=j.number)
    j.status, j.finished_at, j.progress, j.result_version_id = "completed", utcnow(), 1.0, v.id
    event("training", f"Entraînement {j.number} terminé : version v{v.number} produite", "info", "training", j.id)
    request_evaluation(v, j.dataset_version_id, base.id)
    return v


def on_failed(j, error, cancelled=False):
    j.status = "cancelled" if cancelled else "failed"
    j.error, j.finished_at = str(error)[:4000], utcnow()


# ------------------------------------------------------------------ évaluation (§7.5)
def request_evaluation(v, dataset_version_id, baseline_version_id=None):
    if Session.scalar(select(Evaluation.id).where(Evaluation.version_id == v.id,
                                                  Evaluation.dataset_version_id == dataset_version_id,
                                                  Evaluation.status.in_(("queued", "running")))):
        raise Conflict("Évaluation déjà en cours.")
    e = Evaluation(version_id=v.id, baseline_version_id=baseline_version_id, dataset_version_id=dataset_version_id)
    Session.add(e)
    Session.flush()
    t = tasks.create("evaluate", "evaluation", e.id, {}, priority=4)
    e.task_id = t.id
    return e


def verdict(metrics):
    """La baisse de la loss seule ne prouve pas une amélioration (§7.5) : les tests fonctionnels tranchent."""
    tl, bl = metrics.get("eval_loss"), metrics.get("baseline_eval_loss")
    ft, fb = metrics.get("functional_pass_rate"), metrics.get("baseline_functional_pass_rate")
    if ft is None or fb is None:
        return "inconclusive"
    if ft < fb:
        return "regressed"
    if ft > fb or (ft == fb and tl is not None and bl is not None and tl < bl):
        return "improved"
    return "inconclusive"


def on_evaluated(e, metrics):
    e.metrics, e.verdict, e.status, e.finished_at = metrics, verdict(metrics), "completed", utcnow()
    v = Session.get(ModelVersion, e.version_id)
    v.metrics = {**(v.metrics or {}), **metrics, "verdict": e.verdict, "evaluation_id": e.id}
    if v.status == "ready":
        v.status = "evaluated"


def evaluations(version_id=None, limit=100):
    q = select(Evaluation)
    if version_id:
        q = q.where(Evaluation.version_id == version_id)
    return Session.scalars(q.order_by(Evaluation.created_at.desc()).limit(limit)).all()


# ------------------------------------------------------------------ export (§7.6)
def request_export(v, app_code, fmt="safetensors", quantization=""):
    m = Session.get(ModelEntry, v.model_id)
    if v.status not in ("evaluated", "published"):
        raise DomainError("Seule une version évaluée (ou publiée) peut être exportée.")
    if m.app_code and m.app_code != app_code:
        raise DomainError("Ce modèle est spécialisé pour une autre application.")
    if fmt not in ("safetensors", "gguf"):
        raise DomainError("Format d'export invalide.")
    if quantization and quantization not in ("f16", "bf16", "q8_0", "f32"):
        raise DomainError("Quantification invalide.")
    if not Session.scalar(select(ClientApp.id).where(ClientApp.code == app_code)):
        raise DomainError("Application inconnue.")
    x = Export(version_id=v.id, app_code=app_code, format=fmt, quantization=quantization or "")
    Session.add(x)
    Session.flush()
    x.package_prefix = f"exports/{app_code}/{m.slug}/v{v.number}/{x.id}"
    t = tasks.create("export", "export", x.id, {}, priority=4, requires="light" if fmt == "safetensors" else "torch")
    x.task_id = t.id
    audit("export.requested", "export", x.id, app=app_code, format=fmt)
    return x


def acknowledge_export(x, app, checksums):
    """L'application confirme avoir reçu le paquet : chaque empreinte doit correspondre (transfert vérifié)."""
    if x.app_code != app.code:
        raise NotFound("Export introuvable.")
    if x.status not in ("ready", "delivered", "verified"):
        raise DomainError("Export non prêt.")
    expected = {f["name"]: f["sha256"] for f in (x.manifest or {}).get("files", [])}
    got = {str(k): str(v) for k, v in (checksums or {}).items()} if isinstance(checksums, dict) else {}
    missing = [n for n in expected if got.get(n) != expected[n]]
    if missing:
        event("exports", "Vérification d'export en échec", "warning", "export", x.id, files=missing[:10])
        raise DomainError(f"Empreintes différentes ou manquantes : {', '.join(missing[:5])}")
    x.status, x.verified_at = "verified", utcnow()
    emit("model.export.verified", x.id, app=app.code, version_id=x.version_id)
    return x


def exports(app_code=None, limit=200):
    q = select(Export)
    if app_code:
        q = q.where(Export.app_code == app_code)
    return Session.scalars(q.order_by(Export.created_at.desc()).limit(limit)).all()
