"""Plan comptable et règles d'imputation de GPUServeur (Workshop Cloud).

Dimensions : scope_id = projet client (Y-Shops, Y-Thioune…), party_id = machine contributrice,
item_id = modèle, category = type de tâche ou de charge.

Flux :
- l'usage IA des projets est facturé à l'usage (relevé journalier par projet) ; les échecs ne le sont jamais ;
- les tâches exécutées par les machines des contributeurs sont rémunérées : la rémunération est reversée au
  projet du contributeur, qui crédite son compte de rémunération (Y-Shops, Y-Thioune…) ;
- règlements reçus des projets, reversements, charges d'infrastructure et investissements matériels.
"""
from decimal import Decimal

from ..utils import money

CHART = {
    "2183": ("Matériel informatique et GPU", "asset"),
    "411": ("Projets clients — usage IA facturé", "asset"),
    "4012": ("Projets — rémunérations GPU à reverser", "liability"),
    "401": ("Fournisseurs (hébergement, énergie, matériel)", "liability"),
    "521": ("Banque", "asset"),
    "5215": ("Wave — compte société", "asset"),
    "5216": ("Orange Money — compte société", "asset"),
    "571": ("Caisse", "asset"),
    "101": ("Capital / apports", "equity"),
    "611": ("Calcul sous-traité (contributeurs GPU)", "expense"),
    "6061": ("Énergie", "expense"),
    "613": ("Hébergement et réseau", "expense"),
    "62": ("Autres charges d'exploitation", "expense"),
    "6811": ("Dotations aux amortissements", "expense"),
    "28183": ("Amortissement du matériel", "asset"),
    "706": ("Prestations IA facturées", "revenue"),
    "7097": ("Avoirs accordés sur prestations IA", "revenue"),
}
REVENUE_ACCOUNTS = ("706", "7097")
COST_ACCOUNTS = ("611",)
EXPENSE_ACCOUNTS = ("6061", "613", "62", "6811")
TREASURY_ACCOUNTS = ("521", "5215", "5216", "571")
RECEIVABLE_ACCOUNTS = ("411",)
PAYABLE_ACCOUNTS = ("4012", "401")
NON_NEGATIVE_ACCOUNTS = ("571",)  # une caisse ne peut pas être négative

SOURCES = {"bank": "521", "wave": "5215", "orange_money": "5216", "cash": "571", "supplier": "401"}
EXPENSE_CATEGORIES = {"energy": "6061", "hosting": "613", "other": "62"}

LABELS = {
    "usage.invoiced": "Relevé d'usage IA", "usage.credit_note": "Avoir sur usage IA",
    "contribution.accrued": "Rémunération GPU due",
    "contribution.cancelled": "Rémunération GPU annulée (refus du projet)", "project.payment.received": "Règlement reçu d'un projet",
    "contribution.payout.sent": "Reversement de rémunérations GPU", "expense.recorded": "Charge d'infrastructure",
    "supplier.paid": "Règlement fournisseur", "asset.acquired": "Acquisition de matériel",
    "asset.depreciated": "Amortissement du matériel", "capital.contributed": "Apport en capital",
    "manual": "Écriture manuelle autorisée", "reversal": "Contre-passation",
}


def _d(account, amount):
    return (account, money(amount), Decimal("0"))


def _c(account, amount):
    return (account, Decimal("0"), money(amount))


def pair(debit, credit, amount):
    amount = money(amount)
    if amount == 0 or debit is None or credit is None or debit == credit:
        return []
    if amount < 0:
        debit, credit, amount = credit, debit, -amount
    return [_d(debit, amount), _c(credit, amount)]


def rules(event_type, p):
    """Traduit un événement métier en lignes débit/crédit. [] = événement sans impact comptable."""
    amount = Decimal(str(p.get("amount") or 0))
    if event_type == "usage.invoiced":
        return pair("411", "706", amount)
    if event_type == "usage.credit_note":
        return pair("7097", "411", amount)
    if event_type == "contribution.accrued":
        return pair("611", "4012", amount)
    if event_type == "contribution.cancelled":
        return pair("4012", "611", amount)
    if event_type == "project.payment.received":
        return pair(SOURCES.get(p.get("method")), "411", amount)
    if event_type == "contribution.payout.sent":
        return pair("4012", SOURCES.get(p.get("method")), amount)
    if event_type == "expense.recorded":
        return pair(EXPENSE_CATEGORIES.get(p.get("category"), "62"), SOURCES.get(p.get("source")), amount)
    if event_type == "supplier.paid":
        return pair("401", SOURCES.get(p.get("method")), amount)
    if event_type == "asset.acquired":
        return pair("2183", SOURCES.get(p.get("source")), amount)
    if event_type == "asset.depreciated":
        return pair("6811", "28183", amount)
    if event_type == "capital.contributed":
        return pair(SOURCES.get(p.get("method")), "101", amount)
    return []


def extra_dashboard(period, position):
    s = lambda v: str(money(v))  # noqa: E731
    return {
        "ai_revenue": s(-period["706"]), "credit_notes": s(period["7097"]),
        "contributor_cost": s(period["611"]),
        "contributions_to_pay": s(-position["4012"]),
        "equipment_net": s(position["2183"] + position["28183"]),
    }
