"""Facturation à l'usage des projets et écritures de gestion (readme_cons §5.1, comptabilité type Y-Shops).

- relevé journalier par application : seules les requêtes réussies sur un vrai moteur sont facturées ;
- les contributions Workshop Cloud sont comptabilisées dès leur reconnaissance (charge / dette envers le projet) ;
- règlements, reversements, charges d'infrastructure et matériel sont saisis par l'administrateur.
Toutes les écritures passent par l'outbox → service comptable (partie double, chaîne SHA-256, clôtures HMAC).
"""
from decimal import Decimal

from sqlalchemy import func, select

from ..accounting import chart
from ..db import Session, lock_row
from ..models import ClientApp, UsageDaily
from ..utils import DomainError, money, utcnow
from .common import audit, emit

MANUAL = {
    "project.payment.received": ("Règlement reçu d'un projet", "method", True),
    "contribution.payout.sent": ("Reversement des rémunérations GPU à un projet", "method", True),
    "expense.recorded": ("Charge d'infrastructure (énergie, hébergement, autre)", "source", False),
    "supplier.paid": ("Règlement fournisseur", "method", False),
    "asset.acquired": ("Acquisition de matériel (GPU, serveur)", "source", False),
    "asset.depreciated": ("Dotation aux amortissements", None, False),
    "capital.contributed": ("Apport en capital", "method", False),
    "usage.credit_note": ("Avoir sur usage IA (geste commercial)", None, True),
}


def invoice_pending(today=None):
    """Émet un relevé par application et par jour clos (une seule fois par ligne, verrouillée)."""
    today = today or utcnow().date()
    n = 0
    for row in Session.scalars(lock_row(select(UsageDaily).where(UsageDaily.day < today,
                                                                 UsageDaily.invoiced_at.is_(None)),
                                        skip_locked=True)).all():
        app = Session.get(ClientApp, row.app_id)
        if row.amount and row.amount > 0:
            emit("usage.invoiced", f"usage:{app.code}:{row.day.isoformat()}", amount=row.amount,
                 number=f"{app.code.upper()}-{row.day.isoformat()}",
                 dims={"scope_id": app.code, "category": "ai_usage"},
                 chat=row.chat_requests, validations=row.validations, tokens=row.tokens_in + row.tokens_out)
            n += 1
        row.invoiced_at = utcnow()
    return n


def record(form):
    """Écriture de gestion saisie par l'administrateur (montant, moyen, projet concerné, justificatif)."""
    kind = form.get("event_type")
    if kind not in MANUAL:
        raise DomainError("Type d'opération invalide.")
    label, source_field, needs_app = MANUAL[kind]
    amount = money(form.get("amount"))
    if amount <= 0:
        raise DomainError("Montant strictement positif requis.")
    payload = {"amount": amount, "number": (form.get("reference") or "")[:40] or None}
    dims = {}
    if needs_app:
        app = Session.scalar(select(ClientApp).where(ClientApp.code == form.get("app_code")))
        if not app:
            raise DomainError("Projet concerné requis.")
        dims["scope_id"] = app.code
    if source_field:
        value = form.get(source_field)
        if value not in chart.SOURCES or (source_field == "method" and value == "supplier"):
            raise DomainError("Moyen de paiement / source invalide.")
        payload[source_field] = value
    if kind == "expense.recorded":
        if form.get("category") not in chart.EXPENSE_CATEGORIES:
            raise DomainError("Catégorie de charge invalide.")
        payload["category"] = form["category"]
        dims["category"] = form["category"]
    note = (form.get("note") or "").strip()[:255]
    if len(note) < 3:
        raise DomainError("Justification requise (référence de la pièce, motif).")
    ev = emit(kind, payload["number"] or kind, **payload, dims=dims, note=note)
    audit("accounting.entry", "outbox", ev.id, event=kind, amount=str(amount))
    return ev


def usage(app_id=None, days=31):
    from datetime import timedelta
    since = utcnow().date() - timedelta(days=days)
    q = select(UsageDaily).where(UsageDaily.day >= since)
    if app_id:
        q = q.where(UsageDaily.app_id == app_id)
    return Session.scalars(q.order_by(UsageDaily.day.desc())).all()


def totals_by_app(days=31):
    from datetime import timedelta
    since = utcnow().date() - timedelta(days=days)
    rows = Session.execute(select(UsageDaily.app_id, func.sum(UsageDaily.chat_requests), func.sum(UsageDaily.validations),
                                  func.sum(UsageDaily.failures), func.sum(UsageDaily.tokens_in + UsageDaily.tokens_out),
                                  func.sum(UsageDaily.amount), func.sum(UsageDaily.gpu_ms))
                           .where(UsageDaily.day >= since).group_by(UsageDaily.app_id)).all()
    return {r[0]: {"chat": r[1] or 0, "validations": r[2] or 0, "failures": r[3] or 0, "tokens": r[4] or 0,
                   "amount": money(r[5] or Decimal("0")), "gpu_hours": round((r[6] or 0) / 3600000, 2)} for r in rows}
