"""Compte administrateur unique « dash » (README §3) et jetons d'API d'administration.

- créé automatiquement à l'initialisation (ADMIN_PASSWORD_HASH ou ADMIN_PASSWORD), jamais depuis l'interface ;
- la création d'un second administrateur est impossible (contrôle applicatif + table à une seule ligne) ;
- verrouillage après échecs répétés, sessions invalidées au changement de mot de passe ;
- les applications n'utilisent jamais ce compte : elles ont leurs propres clés (services/apps.py).
"""
import logging
from datetime import timedelta

from sqlalchemy import func, select
from werkzeug.security import check_password_hash, generate_password_hash

from ..db import Session
from ..models import Admin, AdminToken
from ..security import new_token, split_token, token_hash
from ..utils import DomainError, NotFound, utcnow
from .common import audit

log = logging.getLogger("gpuserv.auth")
MAX_FAILURES = 5
LOCK_MINUTES = 15
_DUMMY = generate_password_hash("ygpu-dummy-password")


def admin():
    return Session.scalar(select(Admin).limit(1))


def ensure_admin(config):
    """Crée le compte unique « dashwood » (administrateur système, socle/sysaccount) s'il n'existe pas, une seule
    fois, au bootstrap. Un compte existant sous un autre nom est renommé « dashwood » (mot de passe inchangé).
    Sans mot de passe fourni, rien n'est créé (et c'est journalisé)."""
    from ..socle.sysaccount import SYSTEM_PSEUDO
    existing = admin()
    if existing is not None:
        if existing.username != SYSTEM_PSEUDO:
            log.info("Compte administrateur « %s » renommé « %s » (administrateur système).", existing.username,
                     SYSTEM_PSEUDO)
            existing.username = SYSTEM_PSEUDO
        return None
    pw_hash = config.get("ADMIN_PASSWORD_HASH") or ""
    if not pw_hash and config.get("ADMIN_PASSWORD"):
        validate_password(config["ADMIN_PASSWORD"])
        pw_hash = generate_password_hash(config["ADMIN_PASSWORD"])
    if not pw_hash:
        log.error("Compte administrateur non créé : définissez ADMIN_PASSWORD_HASH (ou ADMIN_PASSWORD).")
        return None
    if not pw_hash.startswith(("scrypt:", "pbkdf2:")):
        raise RuntimeError("ADMIN_PASSWORD_HASH doit être un hash werkzeug (scrypt: ou pbkdf2:).")
    a = Admin(username=SYSTEM_PSEUDO, email=config.get("ADMIN_EMAIL") or "",
              password_hash=pw_hash)
    Session.add(a)
    Session.flush()
    log.info("Compte administrateur « %s » créé.", a.username)
    return a


def validate_password(pw):
    if len(pw or "") < 12 or pw.isalpha() or pw.isdigit():
        raise DomainError("Mot de passe : 12 caractères au moins, avec des lettres et des chiffres ou symboles.")


def login(username, password, ip=""):
    a = admin()
    now = utcnow()
    if not a or (username or "").strip() != a.username:
        check_password_hash(_DUMMY, password or "")  # temps constant : pas d'énumération
        raise DomainError("Identifiant ou mot de passe incorrect.")
    if a.locked_until and a.locked_until > now:
        raise DomainError("Trop de tentatives : compte verrouillé quelques minutes.")
    if not check_password_hash(a.password_hash, password or ""):
        a.failed_logins += 1
        if a.failed_logins >= MAX_FAILURES:
            a.locked_until, a.failed_logins = now + timedelta(minutes=LOCK_MINUTES), 0
            audit("admin.locked", "admin", a.id, actor="anonymous", ip=ip)
        Session.commit()
        raise DomainError("Identifiant ou mot de passe incorrect.")
    a.failed_logins, a.locked_until, a.last_login_at, a.last_login_ip = 0, None, now, (ip or "")[:64]
    audit("admin.login", "admin", a.id, ip=ip)
    return a


def change_password(a, current_pw, new_pw):
    if not check_password_hash(a.password_hash, current_pw or ""):
        raise DomainError("Mot de passe actuel incorrect.")
    validate_password(new_pw)
    a.password_hash = generate_password_hash(new_pw)
    a.session_version += 1  # déconnecte toutes les autres sessions
    audit("admin.password_changed", "admin", a.id)


# ------------------------------------------------------------------ jetons d'API d'administration
def create_token(name, days=90):
    name = (name or "").strip()[:80]
    if len(name) < 2:
        raise DomainError("Nommez le jeton.")
    days = max(1, min(int(days or 90), 365))
    raw, prefix, digest = new_token("ygadm")
    t = AdminToken(name=name, prefix=prefix, token_hash=digest, expires_at=utcnow() + timedelta(days=days))
    Session.add(t)
    Session.flush()
    audit("admin_token.created", "admin_token", t.id, name=name, days=days)
    return t, raw


def revoke_token(token_id):
    t = Session.get(AdminToken, token_id or "")
    if not t:
        raise NotFound("Jeton introuvable.")
    t.revoked_at = t.revoked_at or utcnow()
    audit("admin_token.revoked", "admin_token", t.id)


def tokens():
    return Session.scalars(select(AdminToken).order_by(AdminToken.created_at.desc())).all()


def authenticate_token(raw):
    prefix, raw = split_token(raw, "ygadm")
    if not prefix:
        return None
    t = Session.scalar(select(AdminToken).where(AdminToken.token_hash == token_hash(raw)))
    if not t or t.revoked_at or (t.expires_at and t.expires_at < utcnow()):
        return None
    t.last_used_at = utcnow()
    return t
