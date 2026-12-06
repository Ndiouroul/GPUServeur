"""Processus du service comptable : consomme les événements, clôture les journées, contrôle l'intégrité.

Usage : python -m gpuserv.accounting.worker
"""
import logging
import os
import signal
import time

from ..config import _dsn
from ..db import make_engine
from . import backup, consumer, ledger
from .app import configure_from_env
from .db import AccSession, create_all

log = logging.getLogger("gpuserv.accounting")
_running = True


def _stop(*_):
    global _running
    _running = False


def tick(ops_engine):
    count = consumer.poll_outbox(ops_engine)
    closed = ledger.close_pending()
    AccSession.commit()
    return count, closed


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    configure_from_env()
    create_all()
    ops_url = _dsn(os.getenv("OPERATIONS_READ_DSN") or os.getenv("POSTGRES_DSN") or os.getenv("DATABASE_URL"))
    if not ops_url:
        raise SystemExit("OPERATIONS_READ_DSN est requis (lecture de l'outbox opérationnelle).")
    ops_engine = make_engine(ops_url)
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    interval = float(os.getenv("ACCOUNTING_POLL_SECONDS", "2"))
    last_integrity = 0.0
    log.info("Service comptable démarré.")
    while _running:
        try:
            count, closed = tick(ops_engine)
            if count or closed:
                log.info("%s événement(s) traité(s), %s clôture(s).", count, closed)
            if backup.due():
                try:
                    backup.run()
                except Exception:
                    log.exception("Sauvegarde comptable en échec (nouvel essai au prochain tour)")
                    time.sleep(60)
            if time.time() - last_integrity > 6 * 3600:
                problems = ledger.integrity_check()
                AccSession.commit()
                last_integrity = time.time()
                if problems:
                    log.error("Contrôle d'intégrité : %s problème(s).", len(problems))
        except Exception:
            AccSession.rollback()
            log.exception("Erreur du consommateur comptable")
            time.sleep(5)
        finally:
            AccSession.remove()
        time.sleep(interval)


if __name__ == "__main__":
    main()
