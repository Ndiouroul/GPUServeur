"""Superviseur du conteneur ygpu-inference (README §6, §9, §15.5).

Réalise l'état souhaité des instances RustingStrata : récupère les fichiers du modèle (GGUF, MMProj) dans un
cache local, lance le processus (liste d'arguments, jamais de shell), contrôle sa santé, redémarre une instance
défaillante (dans la limite configurée), libère la mémoire GPU à l'arrêt. Il mesure aussi le GPU qu'il voit.

Usage : python -m gpuserv.supervisor
"""
import logging
import os
import signal
import subprocess
import time

from flask import current_app
from sqlalchemy import select

from . import create_app
from .db import Session
from .engines import rustingstrata
from .models import Instance, ModelVersion
from .security import instance_key
from .services import library, resources, settings, storage
from .services.common import event
from .utils import utcnow

log = logging.getLogger("gpuserv.supervisor")
_running = True
PROCS = {}  # instance_id -> {"proc", "port", "started", "fails", "log"}


def _stop(*_):
    global _running
    _running = False


def _ports():
    lo, hi = (int(x) for x in current_app.config["INFERENCE_PORT_RANGE"].split("-"))
    used = {p["port"] for p in PROCS.values()}
    return next((p for p in range(lo, hi + 1) if p not in used), None)


def _cache(v):
    """Fichiers GGUF / MMProj de la version dans le cache local du conteneur (copie vérifiée par empreinte)."""
    root = os.path.join(current_app.config["MODEL_CACHE_PATH"], v.id)
    os.makedirs(root, exist_ok=True)
    out = {}
    for role in ("gguf", "mmproj"):
        f = library.file_of(v, role)
        if not f:
            continue
        path = os.path.join(root, os.path.basename(f["name"]))
        if storage.backend() == "local":
            path = storage.local_path(f["key"])  # pas de copie : lecture directe du volume
        elif not os.path.exists(path) or os.path.getsize(path) != int(f["size"]):
            storage.get_file(f["key"], path)
            if storage.sha256_file(path) != f["sha256"]:
                os.remove(path)
                raise RuntimeError(f"Empreinte incorrecte pour {f['name']}")
        out[role] = path
    if "gguf" not in out:
        raise RuntimeError("Fichier GGUF absent de la version.")
    return out


def _launch(inst):
    binary = current_app.config.get("STRATA_BIN")
    if not binary or not os.path.isfile(binary) or not os.access(binary, os.X_OK):
        raise RuntimeError("Binaire RustingStrata introuvable (STRATA_BIN).")
    if (inst.params or {}).get("run_mode") != "cpu" and not resources.probe_gpus():
        raise RuntimeError("Aucun GPU NVIDIA visible : l'inférence se fait sur GPU par défaut (réglage gpu_required).")
    v = Session.get(ModelVersion, inst.model_version_id)
    files = _cache(v)
    port = _ports()
    if port is None:
        raise RuntimeError("Plus de port libre dans INFERENCE_PORT_RANGE.")
    args = rustingstrata.build_command(binary, current_app.config.get("STRATA_ARGS"), files["gguf"], port,
                                       inst.params or {}, files.get("mmproj", ""), alias=inst.name)
    log_dir = os.path.join(current_app.config["STORAGE_PATH"], "logs", "instances")
    os.makedirs(log_dir, exist_ok=True)
    log_path = os.path.join(log_dir, f"{inst.id}.log")
    fh = open(log_path, "ab")
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "LD_LIBRARY_PATH",
                                                        "CUDA_VISIBLE_DEVICES", "NVIDIA_VISIBLE_DEVICES", "STRATA_NVRTC",
                                                        "XDG_CACHE_HOME", "__GL_SHADER_DISK_CACHE_PATH")}
    # Le processus ne reçoit aucun secret de Y-GPU (base, clés, jetons) : environnement minimal, plus sa propre clé
    # d'accès (STRATA_API_KEY, hors de la liste des processus) et ses dossiers de cache (noyaux, calibration).
    env["STRATA_API_KEY"] = instance_key(inst.id)
    env.setdefault("XDG_CACHE_HOME", os.path.join(current_app.config["MODEL_CACHE_PATH"], "strata-cache"))
    env.setdefault("XDG_DATA_HOME", os.path.join(current_app.config["MODEL_CACHE_PATH"], "strata-data"))
    env.setdefault("HOME", current_app.config["MODEL_CACHE_PATH"])
    proc = subprocess.Popen(args, stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env,
                            start_new_session=True, close_fds=True)
    PROCS[inst.id] = {"proc": proc, "port": port, "started": time.time(), "fails": 0, "log": fh}
    inst.pid, inst.port = proc.pid, port
    inst.endpoint = f"http://{current_app.config['INFERENCE_HOST']}:{port}"
    inst.status, inst.started_at = "starting", utcnow()
    event("inference", f"Instance {inst.name} lancée (port {port})", ref_type="instance", ref_id=inst.id)


def _terminate(inst_id, wait=20):
    p = PROCS.pop(inst_id, None)
    if not p:
        return
    proc = p["proc"]
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=wait)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    p["log"].close()


def _tail(inst_id, n=600):
    path = os.path.join(current_app.config["STORAGE_PATH"], "logs", "instances", f"{inst_id}.log")
    try:
        with open(path, "rb") as fh:
            fh.seek(max(0, os.path.getsize(path) - n))
            return fh.read().decode(errors="replace")
    except OSError:
        return ""


def reconcile():
    cfg = settings.section("inference")
    for inst in Session.scalars(select(Instance).where(Instance.engine == "rustingstrata")).all():
        p = PROCS.get(inst.id)
        alive = p is not None and p["proc"].poll() is None
        restart_flag = (inst.params or {}).get("restart_requested")
        if inst.desired_state == "stopped" or (restart_flag and inst.status == "stopping"):
            if p:
                _terminate(inst.id)
            if restart_flag and inst.desired_state == "running":
                inst.params = {k: v for k, v in (inst.params or {}).items() if k != "restart_requested"}
                inst.status = "starting"
            elif inst.status != "stopped":
                inst.status, inst.pid, inst.endpoint = "stopped", 0, ""
                event("inference", f"Instance {inst.name} arrêtée, mémoire GPU libérée", ref_type="instance",
                      ref_id=inst.id)
            continue
        # état souhaité : running
        if p and not alive:
            code = p["proc"].returncode
            _terminate(inst.id)
            inst.restarts += 1
            inst.last_error = f"Processus terminé (code {code}) : {_tail(inst.id)[-400:]}"
            if inst.restarts > int(cfg["max_restarts"]):
                inst.status, inst.desired_state = "failed", "stopped"
                event("inference", f"Instance {inst.name} en échec après {inst.restarts} redémarrages", "error",
                      "instance", inst.id)
                continue
            inst.status = "starting"
            event("inference", f"Instance {inst.name} défaillante : redémarrage", "warning", "instance", inst.id)
        if inst.id not in PROCS and inst.status in ("starting", "running", "stopping"):
            try:
                _launch(inst)
            except Exception as exc:  # erreur de lancement : instance en échec, jamais de boucle infinie
                inst.status, inst.desired_state, inst.last_error = "failed", "stopped", str(exc)[:1000]
                event("inference", f"Instance {inst.name} : lancement impossible", "error", "instance", inst.id,
                      error=str(exc)[:300])
            continue
        p = PROCS.get(inst.id)
        if not p:
            continue
        healthy = rustingstrata.health(inst.endpoint, api_key=instance_key(inst.id))
        if healthy:
            p["fails"] = 0
            inst.last_health_at = utcnow()
            if inst.status != "running":
                served = rustingstrata.models(inst.endpoint, api_key=instance_key(inst.id))
                inst.stats = {**(inst.stats or {}), "served_models": served, "served_model": served[0] if served else ""}
                inst.status = "running"
                event("inference", f"Instance {inst.name} prête ({int(time.time() - p['started'])} s)",
                      ref_type="instance", ref_id=inst.id)
        elif inst.status == "starting" and time.time() - p["started"] > 600:
            inst.last_error = "Démarrage trop long (10 min) : " + _tail(inst.id)[-400:]
            _terminate(inst.id)
            inst.status, inst.desired_state = "failed", "stopped"
            event("inference", f"Instance {inst.name} : démarrage expiré", "error", "instance", inst.id)
        elif inst.status == "running":
            p["fails"] += 1
            if p["fails"] >= 3:  # trois contrôles de santé manqués : redémarrage
                _terminate(inst.id)
                inst.restarts += 1
                inst.status = "starting"
                event("inference", f"Instance {inst.name} ne répond plus : redémarrage", "warning", "instance",
                      inst.id)


def reset_on_boot():
    """Au démarrage du conteneur, aucun processus n'existe : les instances voulues seront relancées."""
    for inst in Session.scalars(select(Instance).where(Instance.engine == "rustingstrata")).all():
        if inst.desired_state == "running":
            inst.status, inst.pid = "starting", 0
        elif inst.status != "failed":
            inst.status, inst.pid, inst.endpoint = "stopped", 0, ""


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    app = create_app(AUTO_MIGRATE=False)
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    name = resources.worker_name("inference")
    with app.app_context():
        reset_on_boot()
        Session.commit()
        Session.remove()
    last_sample = 0
    log.info("Superviseur d'inférence démarré (%s)", name)
    while _running:
        with app.app_context():
            try:
                every = int(settings.section("alerts")["sample_seconds"])
                gpus = resources.probe_gpus() if time.time() - last_sample >= every else None
                resources.heartbeat(name, "inference", ["rustingstrata"],
                                    {"gpus": len(gpus) if gpus is not None else None,
                                     "strata": bool(current_app.config.get("STRATA_BIN")),
                                     "processes": len(PROCS)})
                if gpus is not None:
                    resources.sample("inference")
                    last_sample = time.time()
                reconcile()
                Session.commit()
            except Exception:
                Session.rollback()
                log.exception("Erreur du superviseur")
            finally:
                Session.remove()
        time.sleep(3)
    with app.app_context():
        for inst_id in list(PROCS):
            _terminate(inst_id)


if __name__ == "__main__":
    main()
