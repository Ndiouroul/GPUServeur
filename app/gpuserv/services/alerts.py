"""Alertes (README §15.5, §19.2, §19.3) : seuils configurables, regroupement par situation, notification par
e-mail à l'ouverture, rappel limité pour une situation critique persistante, notification de résolution.

Règles : GPU saturé, VRAM, température, GPU indisponible, instance arrêtée, file d'attente, entraînement
bloqué ou interrompu, stockage, worker Processing absent, perte de communication avec une application.
"""
from datetime import timedelta

from flask import current_app
from sqlalchemy import select

from ..db import Session
from ..models import Alert, ClientApp, Instance, Task, TrainingJob
from ..utils import utcnow
from . import mailer, resources, settings, training
from .common import event

LABELS = {"gpu_util": "Saturation du GPU", "vram": "VRAM presque entièrement utilisée",
          "gpu_temp": "Température GPU excessive", "gpu_missing": "GPU indisponible",
          "instance_down": "Instance d'inférence arrêtée", "queue": "Augmentation anormale de la file d'attente",
          "training_stalled": "Entraînement bloqué", "training_failed": "Entraînement interrompu",
          "disk": "Problème de stockage", "processing_down": "Conteneur Processing indisponible",
          "inference_down": "Conteneur d'inférence indisponible", "app_unreachable": "Perte de communication",
          "worker_down": "Worker indisponible"}


def _level(value, warn, crit):
    if value is None:
        return None
    return "critical" if value >= crit else "warning" if value >= warn else None


def conditions():
    """Situations actives : liste de (règle, ressource, niveau, valeur, seuil, message)."""
    a = settings.section("alerts")
    out = []
    for g in resources.latest_gpus():
        res = f"GPU {g.get('index', 0)} ({g.get('name', '')})"
        lvl = _level(g.get("util"), a["gpu_util_warning"], a["gpu_util_critical"])
        if lvl:
            out.append(("gpu_util", res, lvl, f"{g['util']:.0f} %",
                        f"{a['gpu_util_critical' if lvl == 'critical' else 'gpu_util_warning']} %", "Utilisation GPU"))
        total = g.get("mem_total_mb") or 0
        if total:
            pct = 100 * (g.get("mem_used_mb") or 0) / total
            lvl = _level(pct, a["vram_warning"], a["vram_critical"])
            if lvl:
                out.append(("vram", res, lvl, f"{pct:.0f} % ({g.get('mem_used_mb')} / {total} Mo)",
                            f"{a['vram_critical' if lvl == 'critical' else 'vram_warning']} %", "Utilisation VRAM"))
        lvl = _level(g.get("temp"), a["temp_warning"], a["temp_critical"])
        if lvl:
            out.append(("gpu_temp", res, lvl, f"{g['temp']:.0f} °C",
                        f"{a['temp_critical' if lvl == 'critical' else 'temp_warning']} °C", "Température GPU"))
    workers = resources.workers()
    inference_alive = any(w["alive"] for w in workers if w["role"] == "inference")
    wants_gpu = Session.scalar(select(Instance.id).where(Instance.desired_state == "running",
                                                         Instance.engine == "rustingstrata").limit(1))
    if wants_gpu and not inference_alive:
        out.append(("inference_down", "ygpu-inference", "critical", "aucun battement", "2 min",
                    "Le superviseur d'inférence ne répond plus"))
    elif wants_gpu and not resources.latest_gpus(10):
        out.append(("gpu_missing", "GPU", "critical", "aucune mesure", "10 min", "Aucun GPU mesuré"))
    if not any(w["alive"] for w in workers if w["role"] == "worker"):
        out.append(("worker_down", "ygpu-worker", "critical", "aucun battement", "2 min",
                    "Le worker (files, rappels, alertes) ne répond plus"))
    for inst in Session.scalars(select(Instance).where(Instance.status == "failed")).all():
        out.append(("instance_down", inst.name, "critical", "failed", "running", inst.last_error[:120]))
    depth = resources.queue_depth()
    lvl = _level(depth, a["queue_warning"], a["queue_critical"])
    if lvl:
        out.append(("queue", "file d'inférence", lvl, str(depth),
                    str(a["queue_critical" if lvl == "critical" else "queue_warning"]), "Requêtes en attente"))
    for j in training.stalled():
        out.append(("training_stalled", j.number, "critical", "sans progression",
                    f"{settings.section('training')['stalled_minutes']} min", f"Pas {j.step}/{j.total_steps}"))
    since = utcnow() - timedelta(hours=1)
    for j in Session.scalars(select(TrainingJob).where(TrainingJob.status == "failed",
                                                       TrainingJob.finished_at >= since)).all():
        out.append(("training_failed", j.number, "warning", "failed", "—", j.error[:120]))
    host = resources.latest_host()
    if host and host.disk_free_mb is not None and host.disk_free_mb < int(a["disk_free_warning_mb"]):
        out.append(("disk", "volume de stockage", "critical" if host.disk_free_mb < a["disk_free_warning_mb"] / 4
                    else "warning", f"{host.disk_free_mb} Mo libres", f"{a['disk_free_warning_mb']} Mo",
                    "Espace disque faible"))
    queued_torch = Session.scalar(select(Task.id).where(Task.status == "queued", Task.requires == "torch",
                                                        Task.created_at < utcnow() - timedelta(minutes=10)).limit(1))
    if queued_torch and not any(w["alive"] and "torch" in (w["capabilities"] or []) for w in workers):
        out.append(("processing_down", "ygpu-processing", "warning", "aucun worker PyTorch", "10 min",
                    "Des entraînements attendent un conteneur Processing"))
    stale = utcnow() - timedelta(minutes=int(a["app_unreachable_minutes"]))
    for app in Session.scalars(select(ClientApp).where(ClientApp.status == "active",
                                                       ClientApp.last_contact_error != "")).all():
        if not app.last_contact_ok_at or app.last_contact_ok_at < stale:
            out.append(("app_unreachable", app.code, "warning", app.last_contact_error[:60],
                        f"{a['app_unreachable_minutes']} min", "Rappels ou crédits non délivrés"))
    return out


def _send(alert, resolved=False):
    if current_app.config.get("ALERT_EMAIL_CHANNEL") != "app":
        return False
    title = LABELS.get(alert.rule, alert.rule)
    state = "RÉSOLUE" if resolved else alert.level.upper()
    when = (alert.resolved_at if resolved else alert.started_at).strftime("%Y-%m-%d %H:%M:%S UTC")
    text = (f"Type d'alerte : {title}\nGravité : {state}\nRessource : {alert.resource}\nValeur mesurée : "
            f"{alert.value}\nSeuil : {alert.threshold}\nDate et heure : {when}\nService : Y-GPU Server\n"
            f"Détail : {alert.message}\n")
    return mailer.send(f"[Y-GPU] {state} — {title} ({alert.resource})", text)


def evaluate():
    a = settings.section("alerts")
    now = utcnow()
    active = {(r.rule, r.resource): r for r in Session.scalars(select(Alert).where(Alert.status == "firing")).all()}
    seen = set()
    for rule, res, level, value, threshold, message in conditions():
        key = (rule, res[:80])
        seen.add(key)
        alert = active.get(key)
        if alert is None:
            alert = Alert(rule=rule, resource=res[:80], level=level, value=value[:40], threshold=threshold[:40],
                          message=message[:255])
            Session.add(alert)
            Session.flush()
            event("alerts", f"Alerte {level} : {LABELS.get(rule, rule)} ({res})",
                  "error" if level == "critical" else "warning", "alert", alert.id)
            if _send(alert):
                alert.notified_at = now
            continue
        escalated = level == "critical" and alert.level == "warning"
        alert.level, alert.value, alert.last_seen_at, alert.message = level, value[:40], now, message[:255]
        repeat = alert.level == "critical" and alert.notified_at and \
            alert.notified_at < now - timedelta(hours=int(a["repeat_hours"]))
        if escalated or repeat:
            if _send(alert):
                alert.notified_at = now
    for key, alert in active.items():
        if key not in seen:
            alert.status, alert.resolved_at = "resolved", now
            if alert.notified_at and _send(alert, resolved=True):
                alert.resolution_notified = True
    return len(seen)


def firing():
    return Session.scalars(select(Alert).where(Alert.status == "firing").order_by(Alert.started_at.desc())).all()


def history(limit=200):
    return Session.scalars(select(Alert).order_by(Alert.started_at.desc()).limit(limit)).all()
