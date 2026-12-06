"""File des tâches lourdes (conteneur Processing, README §8) : création, réservation, progression, annulation.

Les tâches survivent à la fermeture du navigateur ; leur état est en base, Redis ne sert qu'à réveiller les
workers. Une tâche dont le worker a disparu (plus de battement) est remise en file pour reprise.
"""
from datetime import timedelta

from sqlalchemy import or_, select

from ..db import Session, lock_row
from ..models import Task
from ..utils import DomainError, NotFound, utcnow
from . import ratelimit
from .common import event

TORCH_KINDS = {"train", "evaluate", "export"}
LABELS = {"download_model": "Téléchargement de modèle", "import_hf_dataset": "Import de dataset Hugging Face",
          "prepare_dataset": "Préparation de dataset", "train": "Entraînement", "evaluate": "Évaluation",
          "export": "Export de modèle"}


def create(kind, ref_type, ref_id, params, priority=3, requires=None, not_before=None):
    t = Task(kind=kind, ref_type=ref_type, ref_id=ref_id, params=params, priority=priority,
             requires=requires or ("torch" if kind in TORCH_KINDS else "light"), not_before=not_before)
    Session.add(t)
    Session.flush()
    ratelimit.wake(f"tasks:{t.requires}")
    return t


def get(task_id):
    t = Session.get(Task, task_id or "")
    if not t:
        raise NotFound("Tâche introuvable.")
    return t


def claim(worker_id, capabilities):
    """Réserve la tâche la plus prioritaire exécutable par ce worker (SKIP LOCKED)."""
    now = utcnow()
    t = Session.scalar(lock_row(
        select(Task).where(Task.status == "queued", Task.requires.in_(list(capabilities)),
                           or_(Task.not_before.is_(None), Task.not_before <= now))
        .order_by(Task.priority, Task.created_at).limit(1), skip_locked=True))
    if t is None:
        return None
    t.status, t.worker_id, t.started_at, t.heartbeat_at = "running", worker_id[:64], now, now
    t.attempts += 1
    Session.commit()
    return t


def progress(t, value=None, message=None):
    """Battement + progression ; renvoie True si l'annulation a été demandée."""
    Session.refresh(t, ["cancel_requested"])
    if value is not None:
        t.progress = max(0.0, min(1.0, float(value)))
    if message is not None:
        t.message = str(message)[:255]
    t.heartbeat_at = utcnow()
    Session.commit()
    return bool(t.cancel_requested)


def finish(t, result=None):
    t.status, t.progress, t.finished_at, t.result = "completed", 1.0, utcnow(), result or {}
    t.message = t.message or "Terminé"


def fail(t, error):
    t.status, t.finished_at, t.error = "failed", utcnow(), str(error)[:4000]
    event("processing", f"{LABELS.get(t.kind, t.kind)} en échec", "error", t.ref_type, t.ref_id,
          task=t.id, error=str(error)[:300])


def cancel(t):
    if t.status in ("completed", "failed", "cancelled"):
        raise DomainError("Tâche déjà terminée.")
    if t.status in ("queued", "deferred", "pending"):
        t.status, t.finished_at = "cancelled", utcnow()
    else:
        t.cancel_requested = True


def requeue_stale(minutes=5, max_attempts=3):
    """Worker disparu : la tâche repart (reprise depuis le dernier checkpoint pour un entraînement)."""
    limit = utcnow() - timedelta(minutes=minutes)
    n = 0
    for t in Session.scalars(lock_row(select(Task).where(Task.status == "running", Task.heartbeat_at < limit),
                                      skip_locked=True)).all():
        if t.cancel_requested:
            t.status, t.finished_at = "cancelled", utcnow()
        elif t.attempts >= max_attempts:
            fail(t, "Worker disparu à plusieurs reprises.")
        else:
            t.status, t.worker_id = "queued", ""
            event("processing", "Tâche interrompue remise en file", "warning", t.ref_type, t.ref_id, task=t.id)
        n += 1
    return n


def recent(limit=100, ref_id=None):
    q = select(Task)
    if ref_id:
        q = q.where(Task.ref_id == ref_id)
    return Session.scalars(q.order_by(Task.created_at.desc()).limit(limit)).all()
