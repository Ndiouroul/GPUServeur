"""Secrets : hachage des jetons présentés (clés d'applications, nœuds, jetons d'administration) et chiffrement
des rares secrets qu'il faut pouvoir réutiliser (secret de rappel HMAC, jeton de service sortant)."""
import base64
import hashlib
import hmac
import secrets

from flask import current_app


def new_token(kind):
    """Jeton « <kind>_<préfixe>_<secret> » ; renvoie (jeton complet, préfixe, empreinte)."""
    prefix = secrets.token_hex(4)
    raw = f"{kind}_{prefix}_{secrets.token_urlsafe(32)}"
    return raw, prefix, token_hash(raw)


def token_hash(raw):
    return hashlib.sha256((raw or "").encode()).hexdigest()


def split_token(raw, kind):
    """(préfixe, raw) si le jeton a la bonne forme, sinon (None, None)."""
    parts = (raw or "").split("_", 2)
    if len(parts) != 3 or parts[0] != kind or len(parts[1]) != 8 or len(raw) > 200:
        return None, None
    return parts[1], raw


def _fernet():
    from cryptography.fernet import Fernet
    key = current_app.config.get("SECRETS_KEY") or current_app.config["SECRET_KEY"]
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"ygpu-secrets:" + key.encode()).digest()))


def instance_key(instance_id):
    """Clé d'accès d'une instance RustingStrata (STRATA_API_KEY) : dérivée du secret du serveur, jamais stockée ni
    exposée ; seuls le superviseur et le service d'inférence de Y-GPU la connaissent."""
    key = current_app.config.get("SECRETS_KEY") or current_app.config["SECRET_KEY"]
    return hmac.new(key.encode(), b"ygpu-strata-instance:" + str(instance_id).encode(), hashlib.sha256).hexdigest()


def encrypt(value):
    return _fernet().encrypt(value.encode()).decode() if value else ""


def decrypt(value):
    if not value:
        return ""
    try:
        return _fernet().decrypt(value.encode()).decode()
    except Exception:  # clé changée : le secret doit être ressaisi
        return ""


def sign(secret, timestamp, body):
    return hmac.new(secret.encode(), str(timestamp).encode() + b"." + body, hashlib.sha256).hexdigest()


def equal(a, b):
    return hmac.compare_digest((a or "").encode(), (b or "").encode())
