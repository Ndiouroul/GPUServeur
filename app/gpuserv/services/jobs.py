"""Tâches planifiées du worker (README §9, §15, §19 ; readme_cons §12.2)."""
import logging
from datetime import timedelta

from flask import current_app
from sqlalchemy import select

from ..db import Session
from ..models import AccessLog, EventLog
from ..utils import utcnow
from . import (alerts, backups, billing, inference, provision, resources, settings, tasks, training, workshop)
from .common import claim_job, finish_job

log = logging.getLogger("gpuserv.jobs")
_last = {}


def _every(name, seconds):
    import time
    now = time.time()
    if now - _last.get(name, 0) >= seconds:
        _last[name] = now
        return True
    return False


def _step(report, name, fn):
    try:
        report[name] = fn()
        Session.commit()
    except Exception:
        Session.rollback()
        log.exception("Tâche %s en échec", name)
        report[name] = "error"


def tick():
    report = {}
    a = settings.section("alerts")
    if _every("sample", int(a["sample_seconds"])):
        _step(report, "sample", lambda: resources.sample("worker") and 1)
    _step(report, "callbacks", inference.send_callbacks)
    _step(report, "offloaded", workshop.offload_validations)  # file du serveur trop longue → machines internes
    _step(report, "workshop_expired", workshop.expire_claims)
    _step(report, "training_admitted", training.schedule)
    if _every("cons_plan", 60):
        _step(report, "cons_plan", provision.ensure)
        _step(report, "cons_arbitrate", provision.arbitrate)
    _step(report, "tasks_requeued", tasks.requeue_stale)
    if _every("alerts", 30):
        _step(report, "alerts", alerts.evaluate)
    if _every("hourly", 3600):
        _step(report, "invoiced", billing.invoice_pending)
        _step(report, "purged", inference.purge)
        _step(report, "samples_purged", resources.purge_samples)
        _step(report, "logs_purged", purge_logs)
        _step(report, "accounting_sync", _accounting_sync)
    now = utcnow()
    b = settings.section("backups")
    if now.hour >= int(b["hour"]):
        run = claim_job("backup", f"backup:{now.date().isoformat()}")
        if run:
            Session.commit()
            done = backups.run()
            pruned = backups.prune()
            finish_job(run, completed=sum(1 for x in done if x.status == "completed"), pruned=pruned)
            Session.commit()
            report["backups"] = len(done)
    return report


def _accounting_sync():
    if current_app.config.get("ACCOUNTING_URL"):
        return 0
    from . import accounting_client
    return accounting_client.sync()


def purge_logs(days=90):
    limit = utcnow() - timedelta(days=days)
    n = 0
    for model, col in ((AccessLog, AccessLog.at), (EventLog, EventLog.at)):
        for row in Session.scalars(select(model).where(col < limit).limit(5000)).all():
            Session.delete(row)
            n += 1
    return n
