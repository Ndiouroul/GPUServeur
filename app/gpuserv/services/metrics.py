"""Exposition Prometheus (README §19.1) : GPU (si DCGM n'est pas scrappé directement), files, instances,
entraînements, requêtes, alertes, sauvegardes, Workshop Cloud."""
from datetime import timedelta

from sqlalchemy import func, select

from ..db import Session
from ..models import Alert, Backup, Instance, InferenceRequest, TrainingJob, WorkerHeartbeat
from ..utils import utcnow
from . import resources


def _esc(v):
    return str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def render():
    groups = {}  # chaque métrique regroupée (format d'exposition Prometheus)

    def g(name, value, help_=None, **labels):
        block = groups.setdefault(name, [f"# HELP {name} {help_ or name}", f"# TYPE {name} gauge"])
        lab = ",".join(f'{k}="{_esc(v)}"' for k, v in labels.items())
        block.append(f"{name}{{{lab}}} {value if value is not None else 'NaN'}")

    for gpu in resources.latest_gpus():
        lab = {"gpu": gpu.get("index", 0), "name": gpu.get("name", "")}
        g("ygpu_gpu_utilization_percent", gpu.get("util"), "Utilisation GPU", **lab)
        g("ygpu_gpu_memory_used_mb", gpu.get("mem_used_mb"), "VRAM utilisée", **lab)
        g("ygpu_gpu_memory_total_mb", gpu.get("mem_total_mb"), "VRAM totale", **lab)
        g("ygpu_gpu_temperature_celsius", gpu.get("temp"), "Température GPU", **lab)
        g("ygpu_gpu_power_watts", gpu.get("power_w"), "Consommation électrique", **lab)
    host = resources.latest_host()
    if host:
        g("ygpu_cpu_percent", host.cpu_pct, "Utilisation CPU")
        g("ygpu_ram_used_mb", host.ram_used_mb, "RAM utilisée")
        g("ygpu_ram_total_mb", host.ram_total_mb, "RAM totale")
        g("ygpu_disk_free_mb", host.disk_free_mb, "Espace disque libre")
    g("ygpu_vram_reserved_mb", resources.reserved_mb(), "VRAM réservée (instances et entraînements)")
    for kind, status, n in Session.execute(select(InferenceRequest.kind, InferenceRequest.status, func.count())
                                           .where(InferenceRequest.status.in_(("queued", "running")))
                                           .group_by(InferenceRequest.kind, InferenceRequest.status)).all():
        g("ygpu_requests_in_flight", n, "Requêtes en file ou en cours", kind=kind, status=status)
    since = utcnow() - timedelta(hours=1)
    for status, n in Session.execute(select(InferenceRequest.status, func.count()).where(
            InferenceRequest.created_at >= since).group_by(InferenceRequest.status)).all():
        g("ygpu_requests_last_hour", n, "Requêtes de la dernière heure", status=status)
    for inst in Session.scalars(select(Instance)).all():
        g("ygpu_instance_up", 1 if inst.status == "running" else 0, "Instance en service", instance=inst.name,
          kind=inst.kind, engine=inst.engine, desired=inst.desired_state)
        g("ygpu_instance_vram_mb", inst.vram_mb, "VRAM réservée par instance", instance=inst.name)
    for status, n in Session.execute(select(TrainingJob.status, func.count()).group_by(TrainingJob.status)).all():
        g("ygpu_training_jobs", n, "Entraînements par statut", status=status)
    from . import training
    g("ygpu_training_stalled", len(training.stalled()), "Entraînements sans progression")
    g("ygpu_alerts_firing", Session.scalar(select(func.count()).select_from(Alert).where(Alert.status == "firing")),
      "Alertes actives")
    last = Session.scalar(select(Backup).where(Backup.status == "completed").order_by(Backup.created_at.desc()).limit(1))
    g("ygpu_backup_last_success_timestamp", int(last.created_at.timestamp()) if last else 0,
      "Dernière sauvegarde réussie")
    from . import workshop
    g("ygpu_internal_nodes_online", len(workshop.online()), "Ordinateurs internes en ligne (application desktop)")
    g("ygpu_internal_nodes_waiting", workshop.overview()["waiting"], "Tâches confiées aux ordinateurs internes, en attente")
    limit = utcnow() - timedelta(minutes=2)
    for w in Session.scalars(select(WorkerHeartbeat)).all():
        g("ygpu_worker_up", 1 if w.seen_at and w.seen_at >= limit else 0, "Processus vivant", role=w.role,
          worker=w.id)
    return "\n".join(line for block in groups.values() for line in block) + "\n"
