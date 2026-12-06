"""Paramètres régionaux communs (readme_cons §32, §33).

Stockage interne normalisé : dates en UTC, montants en Decimal avec code devise ISO 4217, langues en codes
ISO 639-1. Ce module choisit la langue d'affichage et formate dates, nombres et montants selon la langue et le
fuseau de l'utilisateur. Les traductions métier restent la responsabilité de chaque projet.
"""
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

# Décimales par devise (ISO 4217) : le franc CFA n'a pas de subdivision.
CURRENCY_DECIMALS = {"XOF": 0, "XAF": 0, "GNF": 0, "EUR": 2, "USD": 2, "GBP": 2, "MAD": 2, "NGN": 2, "GHS": 2}
CURRENCY_SYMBOLS = {"XOF": "FCFA", "XAF": "FCFA", "EUR": "€", "USD": "$", "GBP": "£"}
FORMATS = {
    "fr": {"date": "%d/%m/%Y", "datetime": "%d/%m/%Y %H:%M", "thousands": " ", "decimal": ","},
    "wo": {"date": "%d/%m/%Y", "datetime": "%d/%m/%Y %H:%M", "thousands": " ", "decimal": ","},
    "en": {"date": "%Y-%m-%d", "datetime": "%Y-%m-%d %H:%M", "thousands": ",", "decimal": "."},
    "ar": {"date": "%d/%m/%Y", "datetime": "%d/%m/%Y %H:%M", "thousands": ",", "decimal": "."},
}
LANGUAGE_NAMES = {"fr": "Français", "en": "English", "wo": "Wolof", "ar": "العربية"}


def available(config_value, default="fr"):
    langs = [x.strip().lower() for x in (config_value or default).split(",") if x.strip().lower() in FORMATS]
    return langs or [default]


def negotiate(accept_language, langs, preferred=None):
    """Langue retenue : préférence de l'utilisateur, puis Accept-Language, puis première langue du projet."""
    if preferred and preferred in langs:
        return preferred
    weighted = []
    for part in (accept_language or "").split(",")[:20]:
        code, _, q = part.strip().partition(";q=")
        try:
            weighted.append((float(q or 1), code.split("-")[0].lower()))
        except ValueError:
            continue
    for _, code in sorted(weighted, reverse=True):
        if code in langs:
            return code
    return langs[0]


def to_local(dt, tz="Africa/Dakar"):
    """Datetime UTC naïf (convention de stockage) → datetime dans le fuseau de l'utilisateur."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    try:
        return dt.astimezone(ZoneInfo(tz)) if ZoneInfo else dt
    except Exception:
        return dt


def format_date(value, lang="fr", tz="Africa/Dakar", with_time=False):
    if value is None:
        return ""
    if isinstance(value, datetime):
        value = to_local(value, tz)
    f = FORMATS.get(lang, FORMATS["fr"])
    return value.strftime(f["datetime" if with_time and isinstance(value, datetime) else "date"])


def format_number(value, lang="fr", decimals=0):
    if value is None:
        return ""
    q = Decimal(str(value)).quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP)
    sign = "-" if q < 0 else ""
    whole, _, frac = f"{abs(q):f}".partition(".")
    f = FORMATS.get(lang, FORMATS["fr"])
    groups = []
    while whole:
        groups.insert(0, whole[-3:])
        whole = whole[:-3]
    out = sign + f["thousands"].join(groups or ["0"])
    return out + (f["decimal"] + frac if decimals and frac else "")


def round_money(amount, currency="XOF"):
    """Arrondi monétaire normalisé (demi supérieur) à la précision de la devise."""
    d = CURRENCY_DECIMALS.get(currency.upper(), 2)
    return Decimal(str(amount)).quantize(Decimal(1).scaleb(-d), rounding=ROUND_HALF_UP)


def format_money(amount, currency="XOF", lang="fr"):
    d = CURRENCY_DECIMALS.get(currency.upper(), 2)
    symbol = CURRENCY_SYMBOLS.get(currency.upper(), currency.upper())
    return f"{format_number(round_money(amount, currency), lang, d)} {symbol}"
