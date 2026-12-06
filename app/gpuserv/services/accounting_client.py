"""Accès au service comptable : HTTP interne en production (ACCOUNTING_URL + jeton), appel direct en
développement et en test (base comptable distincte ou tables acc_* séparées). Seul l'administrateur y accède."""
import requests
from flask import current_app

from ..db import get_engine
from ..utils import DomainError

_local_ready = {"url": None}


def _local():
    from ..accounting import db as acc_db, ledger
    url = current_app.config["ACCOUNTING_DATABASE_URL"]
    if _local_ready["url"] != url:
        acc_db.init(url)
        acc_db.create_all()
        _local_ready["url"] = url
    ledger.settings["signing_key"] = current_app.config.get("ACCOUNTING_SIGNING_KEY") or current_app.config["SECRET_KEY"]
    ledger.settings["timezone"] = current_app.config.get("TIMEZONE", "Africa/Dakar")


def sync():
    if current_app.config.get("ACCOUNTING_URL"):
        return 0
    _local()
    from ..accounting import consumer
    from ..accounting.db import AccSession
    from ..db import Session
    Session.commit()
    try:
        count = consumer.poll_outbox(get_engine())
        AccSession.commit()
        return count
    finally:
        AccSession.remove()


def call(op, params=None, actor="admin"):
    url = current_app.config.get("ACCOUNTING_URL")
    if url:
        try:
            resp = requests.post(f"{url}/api/{op}", json={"params": params or {}, "actor": actor}, timeout=15,
                                 headers={"Authorization": f"Bearer {current_app.config['ACCOUNTING_API_TOKEN']}"})
        except requests.RequestException:
            raise DomainError("Service comptable momentanément indisponible.")
        data = resp.json() if resp.headers.get("Content-Type", "").startswith("application/json") else {}
        if resp.status_code >= 400:
            raise DomainError(data.get("error") or "Erreur du service comptable.")
        return data
    sync()
    _local()
    from ..accounting.api import dispatch
    from ..accounting.db import AccSession
    try:
        return dispatch(op, params or {}, actor)
    finally:
        AccSession.remove()
