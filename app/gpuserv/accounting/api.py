"""Opérations exposées par le service comptable (HTTP interne, ou appel direct en développement/tests).

Le service comptable ne connaît pas les utilisateurs : l'application principale authentifie la personne,
vérifie ses droits puis transmet son identifiant (« actor ») et les filtres autorisés.
"""
from decimal import Decimal

from ..utils import DomainError
from . import ledger
from .db import AccSession


def _filters(params):
    return {k: params.get(k) for k in ledger.DIM_KEYS if params.get(k)}


def _days(params):
    today = ledger.local_today()
    end = ledger.parse_day(params.get("end"), today)
    start = ledger.parse_day(params.get("start"), end.replace(day=1))
    if start > end:
        raise DomainError("La date de début doit précéder la date de fin.")
    return start, end


def op_dashboard(params, actor):
    start, end = _days(params)
    return ledger.dashboard(start, end, _filters(params))


def op_report(params, actor):
    start, end = _days(params)
    return ledger.report(start, end, params.get("group_by") or "scope_id", _filters(params))


def op_journal(params, actor):
    return {"entries": ledger.journal(params.get("limit") or 200, params.get("before"), params.get("type"),
                                      _filters(params))}


def op_chart(params, actor):
    return {"chart": {k: {"label": v[0], "nature": v[1]} for k, v in ledger.CHART.items()},
            "treasury": list(ledger.chart.TREASURY_ACCOUNTS)}


def op_anomalies(params, actor):
    return {"anomalies": ledger.anomalies(params.get("status"))}


def op_resolve(params, actor):
    a = ledger.resolve_anomaly(params.get("id"), actor, params.get("status"), params.get("resolution"),
                               params.get("correction_seq"))
    AccSession.commit()
    return {"id": a.id, "status": a.status}


def op_closures(params, actor):
    return {"closures": ledger.closures()}


def op_close(params, actor):
    count = ledger.close_pending()
    AccSession.commit()
    return {"closed": count}


def op_declare(params, actor):
    dec = ledger.declare_cash(ledger.parse_day(params.get("day"), ledger.local_today()), params.get("account"),
                              params.get("amount"), actor)
    AccSession.commit()
    return {"id": dec.id}


def op_integrity(params, actor):
    problems = ledger.integrity_check()
    AccSession.commit()
    return {"problems": problems}


def op_reverse(params, actor):
    try:
        seq = int(params.get("seq") or 0)
    except (TypeError, ValueError):
        raise DomainError("Numéro d'écriture invalide.")
    entry = ledger.reverse(seq, actor, params.get("reason"))
    AccSession.commit()
    return ledger.serialize(entry)


def op_manual(params, actor):
    try:
        lines = [(l.get("account"), Decimal(str(l.get("debit") or 0)), Decimal(str(l.get("credit") or 0)))
                 for l in params.get("lines") or []]
    except (ArithmeticError, ValueError, AttributeError):
        raise DomainError("Lignes d'écriture invalides.")
    entry = ledger.manual_entry(actor, params.get("label"), lines, _filters(params), params.get("justification"))
    AccSession.commit()
    return ledger.serialize(entry)


def op_status(params, actor):
    from .consumer import totals
    from .models import Cursor
    cur = AccSession.get(Cursor, "outbox")
    return {"position": cur.position if cur else 0, "events": totals()}


def op_backups(params, actor):
    from . import backup
    if params.get("verify"):
        try:
            return {"name": params["verify"], "verified": backup.verify(str(params["verify"]))}
        except (OSError, ValueError):
            raise DomainError("Sauvegarde comptable introuvable.")
    return {"backups": backup.listing(), "enabled": bool(backup._dir())}


OPS = {"backups": op_backups, "dashboard": op_dashboard, "report": op_report, "journal": op_journal, "chart": op_chart,
       "anomalies": op_anomalies, "resolve": op_resolve, "closures": op_closures, "close": op_close,
       "declare": op_declare, "integrity": op_integrity, "reverse": op_reverse, "manual": op_manual,
       "status": op_status}
WRITE_OPS = ("resolve", "close", "declare", "integrity", "reverse", "manual")


def dispatch(op, params, actor):
    if op not in OPS:
        raise DomainError("Opération comptable inconnue.")
    try:
        return OPS[op](params or {}, actor or "system")
    except Exception:
        AccSession.rollback()
        raise
