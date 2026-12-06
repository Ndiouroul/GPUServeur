"""Accès temporaire et limité à un fichier (readme_cons §11.5) : lien signé valable pour UN fichier, expirant.

Utilisé pour transmettre une image ou une page de document au serveur GPU sans exposer le stockage : le lien ne
permet de consulter aucun autre fichier, et expire (15 minutes par défaut).
"""
import hashlib
import hmac
import time
from urllib.parse import quote


def _key(secret):
    return hashlib.sha256(("cons-media-link:" + secret).encode()).digest()


def sign(secret, key, exp):
    return hmac.new(_key(secret), f"{key}|{int(exp)}".encode(), hashlib.sha256).hexdigest()


def url(base, route, secret, key, ttl=900):
    exp = int(time.time()) + int(ttl)
    return f"{base.rstrip('/')}{route}/{quote(key)}?exp={exp}&sig={sign(secret, key, exp)}"


def check(secret, key, exp, sig):
    try:
        exp = int(exp)
    except (TypeError, ValueError):
        return False
    return exp >= time.time() and hmac.compare_digest(sign(secret, key, exp), sig or "")
