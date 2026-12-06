"""Grand livre — noyau commun Cons (readme_cons §5, §5.1 ; référence Y-Shops / Y-GPU).

- chaque écriture est équilibrée (débit = crédit) et porte l'empreinte SHA-256 de la précédente ;
- aucune suppression : une correction est une contre-passation liée à l'écriture d'origine ;
- clé d'idempotence = identifiant de l'événement source ;
- clôture journalière signée HMAC (soldes, chaîne, soldes de caisse déclarés), anomalies justifiées.

Le plan comptable, les règles d'imputation et la synthèse du tableau de bord sont propres au projet :
voir accounting/chart.py. Ce fichier est identique d'un projet Cons à l'autre.
"""
import hashlib
import hmac
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text

from ..utils import DomainError, NotFound, canonical_json, money, sha256, utcnow
from . import chart
from .db import AccSession, is_postgres
from .models import Anomaly, CashDeclaration, Closure, Entry, Line

GENESIS = "0" * 64
CHART = chart.CHART
LABELS = chart.LABELS
DIM_KEYS = ("scope_id", "party_id", "item_id", "category")
settings = {"signing_key": "dev-only-change-me", "timezone": "Africa/Dakar"}
CHAIN_LOCK = 7340021


def tz():
    return ZoneInfo(settings.get("timezone") or "Africa/Dakar")


def day_bounds(day):
    start = datetime.combine(day, time.min, tzinfo=tz()).astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
    return start, start + timedelta(days=1)


def local_today():
    return datetime.now(tz()).date()


def rules(event_type, payload):
    return chart.rules(event_type, payload)


# ------------------------------------------------------------------ journal chaîné
def _digest(entry, lines):
    body = {"seq": entry.seq, "event": entry.event_id, "type": entry.event_type, "label": entry.label,
            "amount": str(money(entry.amount)), "dims": entry.dims, "reverses": entry.reverses_seq,
            "actor": entry.actor, "justification": entry.justification,
            "occurred": entry.occurred_at.isoformat(timespec="seconds"),
            "lines": [[l.account, str(money(l.debit)), str(money(l.credit))] for l in lines]}
    return sha256(entry.prev_hash + canonical_json(body))


def _merge(lines):
    """Fusionne les lignes d'un même compte (lisibilité, contrôle d'équilibre)."""
    merged = defaultdict(lambda: [Decimal("0"), Decimal("0")])
    for account, debit, credit in lines:
        if account not in CHART:
            raise DomainError(f"Compte inconnu : {account}")
        merged[account][0] += debit
        merged[account][1] += credit
    result = []
    for account, (debit, credit) in merged.items():
        net = debit - credit
        if net > 0:
            result.append((account, net, Decimal("0")))
        elif net < 0:
            result.append((account, Decimal("0"), -net))
    return result


def post(event_type, lines, dims=None, event_id=None, label=None, occurred_at=None, reverses_seq=None, actor="system",
         justification=""):
    """Ajoute une écriture équilibrée en fin de chaîne. Retourne (entrée, créée ?)."""
    if event_id:
        existing = AccSession.scalar(select(Entry).where(Entry.event_id == event_id))
        if existing:
            return existing, False
    lines = _merge(lines)
    debit = sum((l[1] for l in lines), Decimal("0"))
    credit = sum((l[2] for l in lines), Decimal("0"))
    if debit != credit:
        raise DomainError("Écriture déséquilibrée : refusée.")
    if debit <= 0:
        raise DomainError("Écriture sans montant.")
    if is_postgres():
        AccSession.execute(text(f"SELECT pg_advisory_xact_lock({CHAIN_LOCK})"))  # sérialise la fin de chaîne
    last = AccSession.scalar(select(Entry).order_by(Entry.seq.desc()).limit(1))
    now = utcnow().replace(microsecond=0)
    dims = {k: str(v)[:40] for k, v in (dims or {}).items() if k in DIM_KEYS and v}
    entry = Entry(seq=(last.seq + 1) if last else 1, event_id=event_id, event_type=event_type,
                  label=(label or LABELS.get(event_type, event_type))[:200], amount=debit, dims=dims,
                  reverses_seq=reverses_seq, actor=actor or "system", justification=justification or "",
                  occurred_at=(occurred_at or now).replace(microsecond=0), created_at=now,
                  prev_hash=last.hash if last else GENESIS, hash="")
    objs = [Line(account=a, debit=d, credit=c, occurred_at=entry.occurred_at, **{k: dims.get(k) for k in DIM_KEYS})
            for a, d, c in lines]
    entry.hash = _digest(entry, objs)
    AccSession.add(entry)
    AccSession.flush()
    for obj in objs:
        obj.entry_seq = entry.seq
        AccSession.add(obj)
    AccSession.flush()
    AccSession.expire(entry, ["lines"])
    return entry, True


def verify_chain(upto_seq=None):
    problems = []
    q = select(Entry).order_by(Entry.seq)
    if upto_seq:
        q = q.where(Entry.seq <= upto_seq)
    prev, expected = GENESIS, 1
    for e in AccSession.scalars(q):
        if e.seq != expected:
            problems.append({"seq": e.seq, "problem": f"Séquence rompue (attendu {expected})."})
        if e.prev_hash != prev:
            problems.append({"seq": e.seq, "problem": "Chaînage rompu."})
        if _digest(e, e.lines) != e.hash:
            problems.append({"seq": e.seq, "problem": "Empreinte invalide : écriture modifiée."})
        if sum((l.debit for l in e.lines), Decimal("0")) != sum((l.credit for l in e.lines), Decimal("0")):
            problems.append({"seq": e.seq, "problem": "Écriture déséquilibrée."})
        prev, expected = e.hash, e.seq + 1
    return problems


def reverse(seq, actor, reason):
    """Contre-passation : écriture miroir liée à l'origine (jamais de suppression)."""
    original = AccSession.get(Entry, seq)
    if not original:
        raise NotFound("Écriture introuvable.")
    if original.event_type == "reversal":
        raise DomainError("Une contre-passation ne se contre-passe pas : passez une écriture autorisée.")
    if AccSession.scalar(select(Entry.seq).where(Entry.reverses_seq == seq)):
        raise DomainError("Cette écriture a déjà été contre-passée.")
    if len((reason or "").strip()) < 10:
        raise DomainError("Justifiez la contre-passation (10 caractères minimum).")
    lines = [(l.account, l.credit, l.debit) for l in original.lines]
    return post("reversal", lines, dims=original.dims, label=f"Contre-passation de l'écriture n°{seq}",
                reverses_seq=seq, actor=actor, justification=reason.strip())[0]


def manual_entry(actor, label, lines, dims, justification):
    """Écriture autorisée (corrige une anomalie) : comptes connus, équilibre, justification obligatoire."""
    if len((justification or "").strip()) < 10:
        raise DomainError("Justification obligatoire (10 caractères minimum).")
    clean = []
    for account, debit, credit in lines:
        if account not in CHART:
            raise DomainError(f"Compte inconnu : {account}")
        d, c = money(debit or 0), money(credit or 0)
        if d < 0 or c < 0:
            raise DomainError("Montants négatifs interdits.")
        clean.append((account, d, c))
    return post("manual", clean, dims=dims, label=(label or "Écriture manuelle")[:200], actor=actor,
                justification=justification.strip())[0]


# ------------------------------------------------------------------ soldes et tableau de bord
def _filtered(q, filters):
    """Filtre par dimension ; une liste de valeurs vaut « l'une de ces valeurs » (vue consolidée)."""
    for key in DIM_KEYS:
        value = (filters or {}).get(key)
        if isinstance(value, (list, tuple)):
            q = q.where(getattr(Line, key).in_([str(v) for v in value][:500]))
        elif value:
            q = q.where(getattr(Line, key) == value)
    return q


def balances(since=None, until=None, filters=None):
    q = select(Line.account, func.coalesce(func.sum(Line.debit), 0), func.coalesce(func.sum(Line.credit), 0))
    if since:
        q = q.where(Line.occurred_at >= since)
    if until:
        q = q.where(Line.occurred_at < until)
    q = _filtered(q, filters or {})
    result = {acc: Decimal("0") for acc in CHART}
    for account, debit, credit in AccSession.execute(q.group_by(Line.account)):
        result[account] = money(Decimal(debit) - Decimal(credit))
    return result


def _daily(account_list, start, end, filters, sign=-1):
    by_day = defaultdict(lambda: Decimal("0"))
    q = select(Line.occurred_at, Line.debit, Line.credit).where(Line.account.in_(account_list),
                                                                Line.occurred_at >= start, Line.occurred_at < end)
    for occurred, debit, credit in AccSession.execute(_filtered(q, filters or {})):
        local = occurred.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz()).date()
        by_day[local] += sign * (Decimal(debit) - Decimal(credit))
    return by_day


def dashboard(start_day, end_day, filters=None):
    start, _ = day_bounds(start_day)
    _, end = day_bounds(end_day)
    period = balances(start, end, filters)
    position = balances(until=end, filters=filters)
    by_day = _daily(chart.REVENUE_ACCOUNTS, start, end, filters)
    days, d = [], start_day
    while d <= end_day and len(days) < 370:
        days.append((d.isoformat(), str(money(by_day.get(d, 0)))))
        d += timedelta(days=1)
    s = lambda v: str(money(v))  # noqa: E731
    revenue = -sum((period[a] for a in chart.REVENUE_ACCOUNTS), Decimal("0"))
    costs = sum((period[a] for a in chart.COST_ACCOUNTS), Decimal("0"))
    expenses = sum((period[a] for a in chart.EXPENSE_ACCOUNTS), Decimal("0"))
    data = {
        "period": {"start": start_day.isoformat(), "end": end_day.isoformat()},
        "revenue": s(revenue), "direct_costs": s(costs), "gross_margin": s(revenue - costs), "expenses": s(expenses),
        "net_result": s(revenue - costs - expenses),
        "treasury": {a: [CHART[a][0], s(position[a])] for a in chart.TREASURY_ACCOUNTS},
        "treasury_total": s(sum((position[a] for a in chart.TREASURY_ACCOUNTS), Decimal("0"))),
        "receivables": {a: [CHART[a][0], s(position[a])] for a in chart.RECEIVABLE_ACCOUNTS},
        "payables": {a: [CHART[a][0], s(-position[a])] for a in chart.PAYABLE_ACCOUNTS},
        "days": days, "accounts": {a: [CHART[a][0], s(v)] for a, v in position.items() if v},
        "open_anomalies": AccSession.scalar(select(func.count()).select_from(Anomaly)
                                            .where(Anomaly.status == "open")) or 0,
    }
    data.update(chart.extra_dashboard(period, position))
    return data


def report(start_day, end_day, group_by="scope_id", filters=None):
    """Rapport par période : produits, coûts et charges ventilés selon une dimension."""
    if group_by not in DIM_KEYS:
        raise DomainError("Dimension de regroupement invalide.")
    start, _ = day_bounds(start_day)
    _, end = day_bounds(end_day)
    col = getattr(Line, group_by)
    q = select(col, Line.account, func.coalesce(func.sum(Line.debit), 0), func.coalesce(func.sum(Line.credit), 0)) \
        .where(Line.occurred_at >= start, Line.occurred_at < end)
    rows = defaultdict(lambda: {"revenue": Decimal("0"), "direct_costs": Decimal("0"), "expenses": Decimal("0")})
    for key, account, debit, credit in AccSession.execute(_filtered(q, filters or {}).group_by(col, Line.account)):
        net = Decimal(debit) - Decimal(credit)
        if account in chart.REVENUE_ACCOUNTS:
            rows[key or "—"]["revenue"] -= net
        elif account in chart.COST_ACCOUNTS:
            rows[key or "—"]["direct_costs"] += net
        elif account in chart.EXPENSE_ACCOUNTS:
            rows[key or "—"]["expenses"] += net
    out = []
    for key, v in sorted(rows.items(), key=lambda kv: -kv[1]["revenue"]):
        out.append({"key": key, "revenue": str(money(v["revenue"])), "direct_costs": str(money(v["direct_costs"])),
                    "expenses": str(money(v["expenses"])),
                    "margin": str(money(v["revenue"] - v["direct_costs"] - v["expenses"]))})
    return {"group_by": group_by, "rows": out, "period": {"start": start_day.isoformat(), "end": end_day.isoformat()}}


def journal(limit=200, before_seq=None, event_type=None, filters=None):
    q = select(Entry).order_by(Entry.seq.desc()).limit(min(int(limit or 200), 1000))
    if before_seq:
        q = q.where(Entry.seq < int(before_seq))
    if event_type:
        q = q.where(Entry.event_type == event_type)
    filters = {k: v for k, v in (filters or {}).items() if v and k in DIM_KEYS}
    if filters:
        q = q.where(Entry.seq.in_(_filtered(select(Line.entry_seq), filters)))
    return [serialize(e) for e in AccSession.scalars(q)]


def serialize(e):
    return {"seq": e.seq, "type": e.event_type, "label": e.label, "amount": str(money(e.amount)), "dims": e.dims,
            "occurred_at": e.occurred_at.isoformat(), "reverses": e.reverses_seq, "actor": e.actor,
            "justification": e.justification, "hash": e.hash, "prev_hash": e.prev_hash,
            "lines": [{"account": l.account, "label": CHART[l.account][0], "debit": str(money(l.debit)),
                       "credit": str(money(l.credit))} for l in e.lines]}


# ------------------------------------------------------------------ clôtures, déclarations et anomalies
def _sign(payload):
    key = (settings.get("signing_key") or "").encode()
    return hmac.new(key, canonical_json(payload).encode(), hashlib.sha256).hexdigest()


def closure_payload(c):
    return {"day": c.day.isoformat(), "opening": c.opening, "movements": c.movements, "closing": c.closing,
            "declared": c.declared or {}, "entries": c.entries_count, "last_seq": c.last_seq,
            "chain": c.chain_hash, "status": c.status}


def verify_closure(c):
    return hmac.compare_digest(c.signature, _sign(closure_payload(c)))


def declare_cash(day, account, amount, actor):
    """Déclaration du solde réel d'un compte de trésorerie (caisse, mobile money, banque) pour une journée."""
    if account not in chart.TREASURY_ACCOUNTS:
        raise DomainError("Seuls les comptes de trésorerie se déclarent.")
    if AccSession.get(Closure, day):
        raise DomainError("Cette journée est déjà clôturée.")
    dec = CashDeclaration(day=day, account=account, amount=money(amount), actor=actor)
    AccSession.add(dec)
    AccSession.flush()
    return dec


def daily_close(day):
    existing = AccSession.get(Closure, day)
    if existing:
        return existing, False
    start, end = day_bounds(day)
    opening, movements, closing = balances(until=start), balances(start, end), balances(until=end)
    problems = [{"problem": f"Solde incohérent : {CHART[a][0]}"} for a in CHART
                if opening[a] + movements[a] != closing[a]]
    if sum(closing.values(), Decimal("0")) != 0:
        problems.append({"problem": "Balance générale déséquilibrée."})
    for a in chart.NON_NEGATIVE_ACCOUNTS:
        if closing[a] < 0:
            problems.append({"problem": f"Solde négatif impossible : {CHART[a][0]} ({closing[a]})."})
    declared = {}
    for dec in AccSession.scalars(select(CashDeclaration).where(CashDeclaration.day == day)
                                  .order_by(CashDeclaration.created_at)):
        declared[dec.account] = str(money(dec.amount))  # la dernière déclaration fait foi
    for account, value in declared.items():
        if money(value) != closing[account]:
            problems.append({"problem": f"Écart de trésorerie {CHART[account][0]} : déclaré {value}, "
                                        f"comptable {closing[account]}."})
    last = AccSession.scalar(select(Entry).where(Entry.created_at < end).order_by(Entry.seq.desc()).limit(1))
    if last:
        problems += verify_chain(last.seq)
    count = AccSession.scalar(select(func.count()).select_from(Entry).where(Entry.occurred_at >= start,
                                                                            Entry.occurred_at < end)) or 0
    c = Closure(day=day, opening={k: str(v) for k, v in opening.items() if v},
                movements={k: str(v) for k, v in movements.items() if v},
                closing={k: str(v) for k, v in closing.items() if v}, declared=declared, entries_count=count,
                last_seq=last.seq if last else 0, chain_hash=last.hash if last else GENESIS,
                status="anomaly" if problems else "ok", signature="")
    c.signature = _sign(closure_payload(c))
    AccSession.add(c)
    AccSession.flush()
    if problems:
        raise_anomaly("daily_closure", f"Clôture du {day:%d/%m/%Y} : {len(problems)} incohérence(s).",
                      {"day": day.isoformat(), "problems": problems[:50]})
    return c, True


def raise_anomaly(kind, description, details=None):
    a = Anomaly(kind=kind, description=description[:255], details=details or {})
    AccSession.add(a)
    AccSession.flush()
    return a


def resolve_anomaly(anomaly_id, actor, status, resolution, correction_seq=None):
    a = AccSession.get(Anomaly, anomaly_id)
    if not a:
        raise NotFound("Anomalie introuvable.")
    if a.status != "open":
        raise DomainError("Anomalie déjà traitée.")
    if status not in ("justified", "corrected"):
        raise DomainError("Statut invalide.")
    if len((resolution or "").strip()) < 10:
        raise DomainError("Expliquez la justification ou la correction.")
    if status == "corrected":
        if not correction_seq or not AccSession.get(Entry, int(correction_seq)):
            raise DomainError("Une correction doit référencer l'écriture autorisée qui la porte.")
        resolution = f"{resolution.strip()} (écriture n°{int(correction_seq)})"
    a.status, a.resolution, a.resolved_by, a.resolved_at = status, resolution.strip(), actor, utcnow()
    return a


def integrity_check():
    problems = verify_chain()
    for c in AccSession.scalars(select(Closure)):
        if not verify_closure(c):
            problems.append({"problem": f"Signature invalide pour la clôture du {c.day:%d/%m/%Y}."})
    if problems:
        raise_anomaly("integrity", f"Contrôle d'intégrité : {len(problems)} problème(s).", {"problems": problems[:50]})
    return problems


def anomalies(status=None):
    q = select(Anomaly).order_by(Anomaly.created_at.desc()).limit(300)
    if status:
        q = q.where(Anomaly.status == status)
    return [{"id": a.id, "kind": a.kind, "description": a.description, "details": a.details, "status": a.status,
             "resolution": a.resolution, "resolved_by": a.resolved_by,
             "created_at": a.created_at.isoformat()} for a in AccSession.scalars(q)]


def closures(limit=60):
    return [{"day": c.day.isoformat(), "status": c.status, "entries": c.entries_count, "last_seq": c.last_seq,
             "valid_signature": verify_closure(c), "closing": c.closing, "declared": c.declared or {}}
            for c in AccSession.scalars(select(Closure).order_by(Closure.day.desc()).limit(limit))]


def close_pending(today=None):
    """Clôture (à minuit, heure locale) toutes les journées passées non clôturées."""
    today = today or local_today()
    first = AccSession.scalar(select(func.min(Entry.occurred_at)))
    if first is None:
        return 0
    day = first.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz()).date()
    last_closed = AccSession.scalar(select(func.max(Closure.day)))
    if last_closed:
        day = max(day, last_closed + timedelta(days=1))
    count = 0
    while day < today:
        _, created = daily_close(day)
        count += int(created)
        day += timedelta(days=1)
    return count


def parse_day(value, default=None):
    if not value:
        return default
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise DomainError("Date invalide.")
