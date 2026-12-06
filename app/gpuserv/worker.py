"""Worker (conteneur ygpu-worker) : tâches planifiées, file de validation (priorité 2), tâches légères.

Usage : python -m gpuserv.worker
- boucle principale : mesures, alertes, rappels signés, crédits Workshop Cloud, admission des entraînements,
  facturation journalière, purge, sauvegardes ;
- VALIDATION_THREADS fils traitent la file de validation (réveillés par Redis) ;
- un fil exécute les tâches légères (téléchargements, préparation de datasets, exports safetensors).
"""
import logging
import os
import signal
import threading
import time

from . import create_app
from .db import Session

log = logging.getLogger("gpuserv.worker")
_running = threading.Event()
_running.set()


def _stop(*_):
    _running.clear()


def validation_loop(app):
    from .services import inference, ratelimit
    while _running.is_set():
        with app.app_context():
            try:
                done = inference.process_queue(limit=5)
            except Exception:
                Session.rollback()
                log.exception("File de validation")
                done = 0
            finally:
                Session.remove()
            if not done:
                ratelimit.wait("validation", 5)


def light_tasks_loop(app):
    from . import processing
    name = f"{processing.resources.worker_name('worker')}-light"
    while _running.is_set():
        processing.loop(app, ["light"], name, once=True)
        time.sleep(1)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    app = create_app(AUTO_MIGRATE=False)
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    threads = [threading.Thread(target=validation_loop, args=(app,), daemon=True, name=f"validation-{i}")
               for i in range(int(os.getenv("VALIDATION_THREADS", "4")))]
    if os.getenv("WORKER_LIGHT_TASKS", "true").lower() in ("1", "true", "yes"):
        threads.append(threading.Thread(target=light_tasks_loop, args=(app,), daemon=True, name="light-tasks"))
    for t in threads:
        t.start()
    from .services import jobs, resources
    name = resources.worker_name("worker")
    interval = int(os.getenv("WORKER_INTERVAL_SECONDS", "10"))
    log.info("Worker Y-GPU démarré (%s, intervalle %ss, %s fils)", name, interval, len(threads))
    while _running.is_set():
        with app.app_context():
            try:
                resources.heartbeat(name, "worker", ["scheduler", "validation", "light"], {"threads": len(threads)})
                Session.commit()
                report = jobs.tick()
                busy = {k: v for k, v in report.items() if v not in (0, None, {}, [])}
                if busy:
                    log.info("Tick : %s", busy)
            except Exception:
                Session.rollback()
                log.exception("Échec du tick")
            finally:
                Session.remove()
        for _ in range(interval):
            if not _running.is_set():
                break
            time.sleep(1)


if __name__ == "__main__":
    main()
