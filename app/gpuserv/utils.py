import hashlib
import json
import re
import secrets
import unicodedata
import uuid
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP


class DomainError(ValueError):
    """Erreur métier présentée telle quelle à l'utilisateur."""

    status = 400


class NotFound(DomainError):
    status = 404


class Forbidden(DomainError):
    status = 403


class Conflict(DomainError):
    status = 409


def utcnow():
    # Datetimes naïfs en UTC : comportement identique SQLite / PostgreSQL.
    return datetime.now(timezone.utc).replace(tzinfo=None)


def new_id(prefix=""):
    return f"{prefix}{uuid.uuid4().hex[:16]}"


def token(nbytes=32):
    return secrets.token_urlsafe(nbytes)


def sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def slugify(value, fallback="element"):
    value = unicodedata.normalize("NFKD", value or "").encode("ascii", "ignore").decode("ascii")
    value = re.sub(r"[^a-zA-Z0-9\s-]", "", value).strip().lower()
    value = re.sub(r"[\s_-]+", "-", value).strip("-")
    return value[:60] or fallback


def money(value):
    """Montant en FCFA, arrondi à 2 décimales."""
    if value is None or value == "":
        return Decimal("0")
    try:
        return Decimal(str(value).replace(" ", "").replace(",", ".")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except Exception:
        raise DomainError("Montant invalide.")


def qty(value, field="Quantité", positive=True, allow_zero=False):
    """Quantité décimale (kg, litres, pièces) à 3 décimales."""
    try:
        number = Decimal(str(value).replace(" ", "").replace(",", ".")).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    except Exception:
        raise DomainError(f"{field} invalide.")
    if not number.is_finite():
        raise DomainError(f"{field} invalide.")
    if positive and (number < 0 or (number == 0 and not allow_zero)):
        raise DomainError(f"{field} doit être positive.")
    return number


def fmt_qty(value):
    """Affichage d'une quantité sans zéros inutiles (1,5 ; 20 ; 0,25)."""
    try:
        number = Decimal(value).normalize()
    except Exception:
        return str(value)
    text = f"{number:f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(".", ",")


def positive_int(value, field="Quantité", minimum=0):
    try:
        number = int(str(value).strip())
    except Exception:
        raise DomainError(f"{field} invalide.")
    if number < minimum:
        raise DomainError(f"{field} doit être supérieur ou égal à {minimum}.")
    return number


def canonical_json(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def fcfa(value):
    try:
        amount = Decimal(value)
    except Exception:
        return f"{value} FCFA"
    if amount == amount.to_integral_value():
        text = f"{int(amount):,}".replace(",", " ")
    else:
        text = f"{amount:,.2f}".replace(",", " ").replace(".", ",")
    return f"{text} FCFA"


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def clean_email(value):
    email = (value or "").strip().lower()
    if not EMAIL_RE.match(email):
        raise DomainError("Adresse email invalide.")
    return email


def clean_phone(value, required=False):
    phone = re.sub(r"[^\d+]", "", value or "")
    if required and len(phone) < 8:
        raise DomainError("Numéro de téléphone invalide.")
    return phone


# Numéros mobiles sénégalais (maquette) : 9 chiffres commençant par 70, 75, 76, 77 ou 78.
SN_MOBILE_RE = re.compile(r"^7[05678]\d{7}$")
PAY_PREFIXES = {"wave": ("70", "75", "76", "77", "78"), "om": ("77", "78"), "free": ("76",)}


def sn_phone(value, required=True, method=None):
    """Normalise un mobile sénégalais en 9 chiffres (sans +221). ``method`` : wave | om | free (préfixes de
    l'opérateur). Renvoie "" si facultatif et vide."""
    digits = re.sub(r"\D", "", value or "")
    if digits.startswith("00221"):
        digits = digits[5:]
    elif digits.startswith("221") and len(digits) == 12:
        digits = digits[3:]
    if not digits and not required:
        return ""
    if not SN_MOBILE_RE.match(digits):
        raise DomainError("Numéro mobile sénégalais invalide (9 chiffres commençant par 70, 75, 76, 77 ou 78).")
    if method in PAY_PREFIXES and not digits.startswith(PAY_PREFIXES[method]):
        names = {"wave": "Wave", "om": "Orange Money", "free": "Free Money"}
        raise DomainError(f"Ce numéro n'est pas compatible avec {names[method]} "
                          f"(préfixes {', '.join(PAY_PREFIXES[method])}).")
    return digits


def fmt_phone(digits):
    d = re.sub(r"\D", "", digits or "")
    return f"+221 {d[:2]} {d[2:5]} {d[5:7]} {d[7:]}" if len(d) == 9 else d


def mask_phone(digits):
    d = re.sub(r"\D", "", digits or "")
    return f"+221 {d[:2]} *** ** {d[7:]}" if len(d) == 9 else ""
