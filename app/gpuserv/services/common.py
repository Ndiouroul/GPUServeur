"""Briques transverses : audit, journal d'événements, outbox, numérotation, tâches uniques, corrélation."""
import logging
import uuid

from flask import g, has_request_context, request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..db import Session, lock_row
from ..models import AuditLog, Counter, EventLog, JobRun, OutboxEvent
from ..utils import utcnow

log = logging.getLogger("gpuserv")
SECRET_FIELDS = {"password", "password_hash", "token", "token_hash", "key", "key_hash", "secret", "callback_secret",
                 "outbound_token", "api_key"}


def correlation_id():
    if has_request_context():
        if not getattr(g, "correlation_id", None):
            raw = request.headers.get("X-Request-ID") or request.headers.get("X-Correlation-ID") or ""
            g.correlation_id = "".join(c for c in raw if c.isalnum() or c in "-_.:")[:64] or uuid.uuid4().hex
        return g.correlation_id
    return ""


def _clean(data):
    return {k: (v if isinstance(v, (int, float, bool, list)) or v is None else str(v)[:300])
            for k, v in (data or {}).items() if k not in SECRET_FIELDS}


def audit(action, resource_type, resource_id="", actor="admin", **details):
    """Trace une action administrative (§15.4). Les champs secrets sont toujours exclus."""
    origin = f"{request.remote_addr or ''} {request.method} {request.path}"[:80] if has_request_context() else ""
    Session.add(AuditLog(actor=str(actor)[:48], action=action, resource_type=resource_type,
                         resource_id=str(resource_id or "")[:32], details=_clean(details), origin=origin))


def event(source, message, level="info", ref_type="", ref_id="", **details):
    """Journal structuré (Logs & History) ; les erreurs y sont toujours enregistrées (§15.1)."""
    getattr(log, "error" if level == "error" else "warning" if level == "warning" else "info")(
        "[%s] %s %s", source, message, ref_id)
    Session.add(EventLog(level=level, source=source[:24], message=str(message)[:255], details=_clean(details),
                         ref_type=ref_type[:20], ref_id=str(ref_id or "")[:32]))


def _jsonable(value):
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if value is None or isinstance(value, (bool, int, str)):
        return value
    return str(value)


def emit(event_type, entity_id="", /, **payload):
    """Événement métier dans l'outbox, dans la même transaction que l'opération (lu par la comptabilité)."""
    ev = OutboxEvent(id=str(uuid.uuid4()), event_type=event_type, entity_id=str(entity_id or ""),
                     correlation_id=correlation_id(), payload={k: _jsonable(v) for k, v in payload.items()})
    Session.add(ev)
    return ev


def next_number(prefix):
    name = f"{prefix}-{utcnow().year}"
    counter = Session.scalar(lock_row(select(Counter).where(Counter.name == name)))
    if counter is None:
        try:
            with Session.begin_nested():
                counter = Counter(name=name, value=0)
                Session.add(counter)
                Session.flush()
        except IntegrityError:
            counter = Session.scalar(lock_row(select(Counter).where(Counter.name == name)))
    counter.value += 1
    Session.flush()
    return f"{name}-{counter.value:05d}"


def claim_job(job, key):
    """Exécution unique d'une tâche planifiée (clé unique), même avec plusieurs workers."""
    try:
        with Session.begin_nested():
            run = JobRun(job=job, key=key)
            Session.add(run)
            Session.flush()
        return run
    except IntegrityError:
        return None


def finish_job(run, **details):
    if run:
        run.status, run.finished_at, run.details = "done", utcnow(), _jsonable(details)
