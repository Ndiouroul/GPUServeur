"""Resource Manager (README §9, §19) : mesures GPU / CPU / RAM, historique, estimations mémoire et admission.

- GPU : ``nvidia-smi`` (conteneur qui voit le GPU) ou NVIDIA DCGM Exporter (DCGM_EXPORTER_URL) ;
- la VRAM n'est jamais assimilée à la taille des fichiers : cache KV, activations, gradients et états de
  l'optimiseur sont estimés (§9) ;
- une instance ou un entraînement qui dépasse les ressources réellement disponibles n'est pas lancé.
"""
import logging
import os
import re
import shutil
import subprocess
import time
from datetime import timedelta

from flask import current_app
from sqlalchemy import func, select

from ..db import Session
from ..models import Instance, InferenceRequest, ResourceSample, Task, TrainingJob, WorkerHeartbeat
from ..utils import utcnow
from . import settings, storage

log = logging.getLogger("gpuserv.resources")
_cpu_prev = {}


# =========================================================================== mesures
def probe_gpus():
    """Liste de GPU : index, name, util, mem_used_mb, mem_total_mb, temp, power_w (None si inconnu)."""
    exe = shutil.which("nvidia-smi")
    if exe:
        try:
            out = subprocess.run([exe, "--query-gpu=index,name,utilization.gpu,memory.used,memory.total,"
                                       "temperature.gpu,power.draw", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=10, check=True).stdout
            gpus = []
            for line in out.strip().splitlines():
                p = [x.strip() for x in line.split(",")]
                if len(p) >= 7:
                    gpus.append({"index": _num(p[0], int), "name": p[1][:60], "util": _num(p[2]),
                                 "mem_used_mb": _num(p[3], int), "mem_total_mb": _num(p[4], int),
                                 "temp": _num(p[5]), "power_w": _num(p[6])})
            return gpus
        except (subprocess.SubprocessError, OSError) as exc:
            log.warning("nvidia-smi indisponible : %s", type(exc).__name__)
    url = current_app.config.get("DCGM_EXPORTER_URL")
    if url:
        return _probe_dcgm(url)
    return []


def _num(v, cast=float):
    try:
        return cast(float(v))
    except (TypeError, ValueError):
        return None


DCGM = {"DCGM_FI_DEV_GPU_UTIL": "util", "DCGM_FI_DEV_FB_USED": "mem_used_mb", "DCGM_FI_DEV_FB_FREE": "mem_free_mb",
        "DCGM_FI_DEV_GPU_TEMP": "temp", "DCGM_FI_DEV_POWER_USAGE": "power_w"}
METRIC_RE = re.compile(r'^(\w+)\{([^}]*)\}\s+([0-9.eE+-]+)')


def _probe_dcgm(url):
    import requests
    try:
        text = requests.get(url + "/metrics", timeout=5).text
    except requests.RequestException:
        return []
    gpus = {}
    for line in text.splitlines():
        m = METRIC_RE.match(line)
        if not m or m.group(1) not in DCGM:
            continue
        labels = dict(re.findall(r'(\w+)="([^"]*)"', m.group(2)))
        g = gpus.setdefault(labels.get("gpu", "0"), {"index": _num(labels.get("gpu", 0), int),
                                                     "name": labels.get("modelName", "GPU")[:60]})
        g[DCGM[m.group(1)]] = _num(m.group(3))
    out = []
    for g in gpus.values():
        if g.get("mem_used_mb") is not None and g.get("mem_free_mb") is not None:
            g["mem_total_mb"] = int(g["mem_used_mb"] + g.pop("mem_free_mb"))
        out.append(g)
    return sorted(out, key=lambda g: g.get("index") or 0)


def probe_host():
    out = {}
    try:
        with open("/proc/stat") as fh:
            vals = [int(x) for x in fh.readline().split()[1:]]
        idle, total = vals[3] + (vals[4] if len(vals) > 4 else 0), sum(vals)
        prev = _cpu_prev.get("v")
        _cpu_prev["v"] = (idle, total)
        if prev and total > prev[1]:
            out["cpu_pct"] = round(100 * (1 - (idle - prev[0]) / (total - prev[1])), 1)
        mem = {}
        with open("/proc/meminfo") as fh:
            for line in fh:
                k, v = line.split(":", 1)
                mem[k] = int(v.split()[0]) // 1024
        out["ram_total_mb"] = mem.get("MemTotal")
        out["ram_used_mb"] = mem.get("MemTotal", 0) - mem.get("MemAvailable", 0)
    except (OSError, ValueError, IndexError):
        pass
    out["disk_free_mb"] = storage.usage().get("free_mb")
    return out


def sample(source="worker", with_gpu=True):
    host = probe_host()
    s = ResourceSample(source=source, gpus=probe_gpus() if with_gpu else [], cpu_pct=host.get("cpu_pct"),
                       ram_used_mb=host.get("ram_used_mb"), ram_total_mb=host.get("ram_total_mb"),
                       disk_free_mb=host.get("disk_free_mb"), queue_depth=queue_depth(),
                       running_instances=Session.scalar(select(func.count()).select_from(Instance).where(
                           Instance.status == "running")) or 0,
                       running_training=Session.scalar(select(func.count()).select_from(TrainingJob).where(
                           TrainingJob.status == "running")) or 0)
    Session.add(s)
    return s


def queue_depth():
    return Session.scalar(select(func.count()).select_from(InferenceRequest).where(
        InferenceRequest.status == "queued")) or 0


def latest_gpus(max_age_minutes=5):
    rows = Session.scalars(select(ResourceSample).where(
        ResourceSample.at >= utcnow() - timedelta(minutes=max_age_minutes))
        .order_by(ResourceSample.at.desc()).limit(40)).all()
    return next((r.gpus for r in rows if r.gpus), [])


def latest_host():
    return Session.scalar(select(ResourceSample).order_by(ResourceSample.at.desc()).limit(1))


def history(hours=24, source=None, limit=2000):
    q = select(ResourceSample).where(ResourceSample.at >= utcnow() - timedelta(hours=hours))
    if source:
        q = q.where(ResourceSample.source == source)
    return Session.scalars(q.order_by(ResourceSample.at).limit(limit)).all()


def gpu_series(hours=24, points=120):
    """Séries agrégées (moyenne et pic par intervalle) pour les graphiques du GPU Monitor."""
    rows = [r for r in history(hours) if r.gpus]
    if not rows:
        return []
    start = rows[0].at
    span = max(1.0, (rows[-1].at - start).total_seconds())
    buckets = {}
    for r in rows:
        b = min(points - 1, int((r.at - start).total_seconds() / span * points))
        for g in r.gpus:
            total = g.get("mem_total_mb") or 0
            vram = 100 * (g.get("mem_used_mb") or 0) / total if total else None
            d = buckets.setdefault(b, {"at": r.at, "util": [], "vram": [], "temp": [], "power": []})
            for key, val in (("util", g.get("util")), ("vram", vram), ("temp", g.get("temp")),
                             ("power", g.get("power_w"))):
                if val is not None:
                    d[key].append(val)
    out = []
    for b in sorted(buckets):
        d = buckets[b]
        out.append({"at": d["at"], **{k: (round(sum(v) / len(v), 1) if v else None) for k, v in d.items() if k != "at"},
                    **{f"{k}_max": (round(max(v), 1) if v else None) for k, v in d.items() if k != "at"}})
    return out


def peaks(hours=24):
    best = {}
    for r in history(hours):
        for g in r.gpus or []:
            total = g.get("mem_total_mb") or 0
            vals = {"util": g.get("util"), "temp": g.get("temp"), "power_w": g.get("power_w"),
                    "vram_pct": round(100 * (g.get("mem_used_mb") or 0) / total, 1) if total else None}
            for k, v in vals.items():
                if v is not None and (k not in best or v > best[k][0]):
                    best[k] = (v, r.at)
    return best


# =========================================================================== estimations mémoire (§9)
def _bytes_per(precision):
    return {"fp32": 4, "bf16": 2, "fp16": 2}.get(precision, 2)


def kv_cache_mb(info, ctx, parallel):
    layers = int(info.get("num_hidden_layers") or 0)
    kv_heads = int(info.get("num_key_value_heads") or info.get("num_attention_heads") or 0)
    head_dim = int(info.get("head_dim") or (int(info.get("hidden_size") or 0) // max(1, int(
        info.get("num_attention_heads") or 1))))
    if not (layers and kv_heads and head_dim):
        return int(ctx * parallel * 0.25)  # repli prudent : ~0,25 Mo par jeton de contexte
    return int(2 * layers * kv_heads * head_dim * ctx * parallel * 2 / 1048576)


def estimate_instance(model_info, weights_bytes, params):
    """VRAM d'une instance : poids (GGUF + MMProj) + cache KV + tampons de calcul."""
    ctx, parallel = int(params.get("ctx", 4096)), int(params.get("parallel", 2))
    gpu_layers = int(params.get("gpu_layers", 999))
    layers = int(model_info.get("num_hidden_layers") or 0) or 1
    share = 1.0 if gpu_layers >= layers else max(0.0, gpu_layers / layers)
    weights = int(weights_bytes * 1.05 / 1048576)
    kv = kv_cache_mb(model_info, ctx, parallel)
    overhead = 300 + int(ctx * parallel * 0.02)
    vram = int((weights + kv) * share + overhead) if share else 0
    return {"vram_mb": vram, "ram_mb": int((weights + kv) * (1 - share)) + 512, "weights_mb": weights,
            "kv_cache_mb": kv, "overhead_mb": overhead, "gpu_share": round(share, 2)}


def estimate_training(model_info, params_b, method, p):
    """Mémoire d'entraînement : poids, gradients, états de l'optimiseur, copie maîtresse et activations."""
    n = float(params_b or 0) * 1e9
    prec = p.get("precision", "bf16")
    wb = _bytes_per(prec)
    optim_bytes = {"adamw_torch": 8, "adamw_8bit": 2, "adafactor": 4, "sgd": 4}.get(p.get("optimizer", "adamw_torch"), 8)
    trainable = n if method == "full" else n * 0.01
    weights = n * (0.55 if method == "qlora" else wb)
    grads = trainable * (4 if prec == "fp32" else wb)
    optim = trainable * optim_bytes
    master = trainable * 4 if prec in ("bf16", "fp16") and method == "full" else 0
    layers = int(model_info.get("num_hidden_layers") or 24)
    hidden = int(model_info.get("hidden_size") or 1024)
    tokens = int(p.get("batch_size", 1)) * int(p.get("context_length", 1024))
    act = tokens * hidden * layers * (2 if p.get("gradient_checkpointing", True) else 16) * wb
    total = (weights + grads + optim + master + act) * 1.15 + 600 * 1048576
    mb = lambda x: int(x / 1048576)  # noqa: E731
    return {"vram_mb": mb(total), "weights_mb": mb(weights), "gradients_mb": mb(grads), "optimizer_mb": mb(optim),
            "master_weights_mb": mb(master), "activations_mb": mb(act), "trainable_params": int(trainable)}


# =========================================================================== admission
def gpu_capacity():
    """(total, utilisée mesurée) en Mo sur le GPU le plus libre ; (0, 0) si aucun GPU détecté."""
    gpus = latest_gpus()
    if not gpus:
        return 0, 0
    best = max(gpus, key=lambda g: (g.get("mem_total_mb") or 0) - (g.get("mem_used_mb") or 0))
    total = int(best.get("mem_total_mb") or 0)
    limit = int(current_app.config.get("GPU_MEMORY_LIMIT_MB") or 0)
    if limit:
        total = min(total, limit)
    return total, int(best.get("mem_used_mb") or 0)


def reserved_mb(exclude_instance=None, exclude_job=None):
    inst = sum(i.vram_mb or 0 for i in Session.scalars(select(Instance).where(
        Instance.status.in_(("starting", "running")), Instance.engine != "local")).all() if i.id != exclude_instance)
    jobs = sum(int((j.estimate or {}).get("vram_mb", 0)) for j in Session.scalars(select(TrainingJob).where(
        TrainingJob.status == "running")).all() if j.id != exclude_job and (j.estimate or {}).get("device") == "cuda")
    return inst + jobs


def vram_available(exclude_instance=None, exclude_job=None):
    total, used = gpu_capacity()
    if not total:
        return None
    reserve = int(settings.section("resources")["vram_reserve_mb"])
    committed = max(used, reserved_mb(exclude_instance, exclude_job))
    return max(0, total - committed - reserve)


def ram_available():
    s = latest_host()
    if not s or not s.ram_total_mb:
        return None
    return max(0, s.ram_total_mb - (s.ram_used_mb or 0) - int(settings.section("resources")["ram_reserve_mb"]))


# =========================================================================== état général
def workers():
    rows = Session.scalars(select(WorkerHeartbeat).order_by(WorkerHeartbeat.role)).all()
    limit = utcnow() - timedelta(minutes=2)
    return [{"id": w.id, "role": w.role, "capabilities": w.capabilities, "info": w.info, "seen_at": w.seen_at,
             "alive": w.seen_at and w.seen_at >= limit} for w in rows]


def heartbeat(name, role, capabilities=(), info=None):
    w = Session.get(WorkerHeartbeat, name)
    if w is None:
        w = WorkerHeartbeat(id=name, role=role)
        Session.add(w)
    w.capabilities, w.info, w.seen_at = list(capabilities), info or {}, utcnow()


def overview():
    host = latest_host()
    total, used = gpu_capacity()
    return {
        "gpus": latest_gpus(), "vram_total_mb": total, "vram_used_mb": used,
        "vram_reserved_mb": reserved_mb(), "vram_available_mb": vram_available(),
        "cpu_pct": host.cpu_pct if host else None, "ram_used_mb": host.ram_used_mb if host else None,
        "ram_total_mb": host.ram_total_mb if host else None, "disk_free_mb": host.disk_free_mb if host else None,
        "queue_depth": queue_depth(),
        "tasks": {s: Session.scalar(select(func.count()).select_from(Task).where(Task.status == s)) or 0
                  for s in ("queued", "deferred", "running")},
        "training_running": Session.scalar(select(func.count()).select_from(TrainingJob).where(
            TrainingJob.status == "running")) or 0,
        "workers": workers(), "sampled_at": host.at if host else None,
    }


def purge_samples():
    days = int(settings.section("alerts")["samples_retention_days"])
    old = Session.scalars(select(ResourceSample).where(ResourceSample.at < utcnow() - timedelta(days=days))
                          .limit(5000)).all()
    for r in old:
        Session.delete(r)
    return len(old)


def worker_name(role):
    return f"{role}@{os.uname().nodename}:{os.getpid()}"[:64]


def monotonic():
    return time.monotonic()
