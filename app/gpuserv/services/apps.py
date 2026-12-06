"""Registre des applications OpenCore (README §2, §3.2).

Aucune application ne peut solliciter Y-GPU sans être déclarée et active. Chaque application possède :
clé technique propre (hachée), services autorisés, modèles accessibles, limites de consommation, statut,
adresse interne, URL de rappel signée et jeton sortant (Workshop Cloud). Les applications ne sont jamais
authentifiées par le compte administrateur.
"""
import json
import logging
import os
import re
import time
from urllib.parse import urlsplit

from flask import current_app
from sqlalchemy import select

from ..db import Session
from ..models import AppKey, ClientApp, ModelEntry, UsageDaily
from ..security import decrypt, encrypt, new_token, sign, token_hash
from ..utils import Conflict, DomainError, NotFound, utcnow
from . import ratelimit
from .common import audit, event

log = logging.getLogger("gpuserv.apps")

SERVICES = {"chat": "Conversation", "validate": "Validation multimodale",
            "models": "Lecture et téléchargement des modèles", "training": "Demandes d'entraînement",
            "resources": "État des ressources", "workshop": "Rattachement de machines Workshop Cloud"}
DEFAULT_SERVICES = ["chat", "validate", "models", "resources"]
DEFAULT_LIMITS = {"rpm": 120, "daily_requests": 20000, "daily_tokens": 5000000, "max_concurrent": 8}
# Applications initiales (§2) — Y-Motors est ajoutée : son backend dispose déjà d'un client Y-GPU.
# Chemin de crédit des contributions Workshop Cloud propre à chaque application.
CONTRIBUTION_PATHS = {"eshops": "/api/v1/internal/gpu/contributions"}
DEFAULT_APPS = [
    ("etune", "eTune (Y-Thioune)", "Marché et gestion locale Y-Thioune.", "ETUNE"),
    ("efood", "eFood (Y-Food)", "Restauration, commandes et livraisons Y-Food.", "EFOOD"),
    ("etransit", "eTransit (Y-Transit)", "Transport et livraison Y-Transit.", "ETRANSIT"),
    ("eshops", "eShops (Y-Shops)", "Boutiques, distribution et gestion locale Y-Shops.", "ESHOPS"),
    ("daraji", "Daraji (DARRAJII-XAMXAM)", "Tutorat et accompagnement scolaire.", "DARAJI"),
    ("emotors", "eMotors (Y-Motors)", "Véhicules, pièces et services automobiles Y-Motors.", "EMOTORS"),
]
CODE_RE = re.compile(r"^[a-z][a-z0-9_-]{1,19}$")
HOST_RE = re.compile(r"^[A-Za-z0-9.-]{1,253}(:\d{1,5})?$")


def get(app_id):
    a = Session.get(ClientApp, app_id or "")
    if not a:
        raise NotFound("Application introuvable.")
    return a


def by_code(code):
    return Session.scalar(select(ClientApp).where(ClientApp.code == (code or "")))


def all_apps():
    return Session.scalars(select(ClientApp).order_by(ClientApp.code)).all()


def active_codes():
    return [a.code for a in all_apps() if a.status == "active"]


def _check_url(url, field):
    url = (url or "").strip()
    if not url:
        return ""
    parts = urlsplit(url)
    if parts.scheme not in ("https", "http") or not parts.hostname or parts.username or parts.password:
        raise DomainError(f"{field} : URL http(s) sans identifiants attendue.")
    if parts.scheme == "http" and not current_app.config.get("ALLOW_HTTP_INTERNAL"):
        raise DomainError(f"{field} : HTTPS obligatoire.")
    if len(url) > 255:
        raise DomainError(f"{field} : trop longue.")
    return url.rstrip("/")


def _limits(form, base=None):
    out = dict(base or DEFAULT_LIMITS)
    for k in DEFAULT_LIMITS:
        raw = form.get(f"limit_{k}")
        if raw not in (None, ""):
            try:
                out[k] = max(0, int(raw))
            except ValueError:
                raise DomainError(f"Limite « {k} » invalide.")
    return out


def _hosts(raw):
    hosts = [h.strip().lower() for h in re.split(r"[\s,]+", raw or "") if h.strip()]
    for h in hosts:
        if not HOST_RE.match(h):
            raise DomainError(f"Hôte d'images invalide : {h[:40]}")
    return hosts[:20]


def _models(ids):
    ids = [i for i in (ids or []) if i]
    known = set(Session.scalars(select(ModelEntry.id).where(ModelEntry.id.in_(ids))).all()) if ids else set()
    return [i for i in ids if i in known]


def register(form):
    code = (form.get("code") or "").strip().lower()
    if not CODE_RE.match(code):
        raise DomainError("Code : 2 à 20 caractères (minuscules, chiffres, - ou _), commençant par une lettre.")
    if by_code(code):
        raise Conflict("Une application porte déjà ce code.")
    name = (form.get("name") or "").strip()[:80]
    if len(name) < 2:
        raise DomainError("Nom requis.")
    services = [s for s in (form.getlist("services") if hasattr(form, "getlist") else form.get("services") or [])
                if s in SERVICES] or list(DEFAULT_SERVICES)
    a = ClientApp(code=code, name=name, description=(form.get("description") or "")[:2000],
                  internal_url=_check_url(form.get("internal_url"), "Adresse interne"),
                  callback_url=_check_url(form.get("callback_url"), "URL de rappel"), services=services,
                  limits=_limits(form), media_hosts=_hosts(form.get("media_hosts")),
                  model_ids=_models(form.getlist("model_ids") if hasattr(form, "getlist") else form.get("model_ids")))
    Session.add(a)
    Session.flush()
    _, raw = create_key(a, "Clé initiale")
    audit("app.registered", "app", a.id, code=code)
    return a, raw


def update(a, form):
    if form.get("name"):
        a.name = form["name"].strip()[:80]
    if "description" in form:
        a.description = (form.get("description") or "")[:2000]
    if "internal_url" in form:
        a.internal_url = _check_url(form.get("internal_url"), "Adresse interne")
    if "callback_url" in form:
        a.callback_url = _check_url(form.get("callback_url"), "URL de rappel")
    if form.get("contribution_path"):
        path = form["contribution_path"].strip()
        if not re.fullmatch(r"/[A-Za-z0-9/_.-]{1,119}", path) or ".." in path:
            raise DomainError("Chemin de crédit des contributions invalide.")
        a.contribution_path = path
    if "media_hosts" in form:
        a.media_hosts = _hosts(form.get("media_hosts"))
    getlist = form.getlist if hasattr(form, "getlist") else (lambda k: form.get(k) or [])
    if form.get("services_present") or "services" in form:
        a.services = [s for s in getlist("services") if s in SERVICES]
    if form.get("models_present") or "model_ids" in form:
        a.model_ids = _models(getlist("model_ids"))
    if any(f"limit_{k}" in form for k in DEFAULT_LIMITS):
        a.limits = _limits(form, a.limits)
    if form.get("external_present") or "allow_external_nodes" in form:
        a.allow_external_nodes = str(form.get("allow_external_nodes") or "").lower() in ("1", "true", "on")
    audit("app.updated", "app", a.id, services=a.services, external=a.allow_external_nodes)
    return a


def set_status(a, status):
    if status not in ("active", "disabled"):
        raise DomainError("Statut invalide.")
    a.status = status
    a.disabled_at = utcnow() if status == "disabled" else None
    audit(f"app.{status}", "app", a.id)
    return a


def set_secrets(a, callback_secret=None, outbound_token=None):
    """Secret HMAC des rappels (= YGPU_CALLBACK_SECRET de l'application) et jeton de service de l'application."""
    if callback_secret is not None:
        if callback_secret and len(callback_secret) < 32:
            raise DomainError("Le secret de rappel doit contenir au moins 32 caractères.")
        a.callback_secret_enc = encrypt(callback_secret)
    if outbound_token is not None:
        if outbound_token and len(outbound_token) < 16:
            raise DomainError("Le jeton de service doit contenir au moins 16 caractères.")
        a.outbound_token_enc = encrypt(outbound_token)
    audit("app.secrets_updated", "app", a.id, callback=callback_secret is not None, outbound=outbound_token is not None)


# ------------------------------------------------------------------ clés techniques
def create_key(a, label=""):
    raw, prefix, digest = new_token("ygpu")
    k = AppKey(app_id=a.id, prefix=prefix, key_hash=digest, label=(label or "")[:80])
    Session.add(k)
    Session.flush()
    audit("app.key_created", "app", a.id, prefix=prefix)
    return k, raw


def import_key(a, raw, label="Clé importée (.env)"):
    """Clé déjà configurée côté application (YGPU_API_KEY) : seule son empreinte est conservée."""
    if len(raw or "") < 32:
        raise DomainError("Une clé importée doit contenir au moins 32 caractères.")
    digest = token_hash(raw)
    if Session.scalar(select(AppKey.id).where(AppKey.key_hash == digest)):
        return None
    k = AppKey(app_id=a.id, prefix=raw[:4] + "…", key_hash=digest, label=label)
    Session.add(k)
    return k


def revoke_key(a, key_id):
    k = Session.get(AppKey, key_id or "")
    if not k or k.app_id != a.id:
        raise NotFound("Clé introuvable.")
    k.revoked_at = k.revoked_at or utcnow()
    audit("app.key_revoked", "app", a.id, prefix=k.prefix)


def keys(a):
    return Session.scalars(select(AppKey).where(AppKey.app_id == a.id).order_by(AppKey.created_at.desc())).all()


def authenticate(raw):
    """Application active correspondant à la clé présentée, ou None. Comparaison par empreinte SHA-256."""
    if len(raw or "") < 32 or len(raw) > 200:
        return None
    k = Session.scalar(select(AppKey).where(AppKey.key_hash == token_hash(raw)))
    if not k or k.revoked_at:
        return None
    a = Session.get(ClientApp, k.app_id)
    if not a or a.status != "active":
        return None
    now = utcnow()
    if not k.last_used_at or (now - k.last_used_at).total_seconds() > 60:
        k.last_used_at = now
        a.last_seen_at = now
    return a


def require_service(a, service):
    if service not in (a.services or []):
        from ..utils import Forbidden
        raise Forbidden(f"Service « {service} » non autorisé pour cette application.")


# ------------------------------------------------------------------ limites de consommation
def check_limits(a, tokens_estimate=0):
    lim = {**DEFAULT_LIMITS, **(a.limits or {})}
    if ratelimit.hit(f"app:{a.id}", int(lim.get("rpm") or 0)):
        raise TooMany("Limite de requêtes par minute atteinte.")
    today = utcnow().date()
    u = Session.scalar(select(UsageDaily).where(UsageDaily.app_id == a.id, UsageDaily.day == today))
    if u:
        if lim.get("daily_requests") and u.chat_requests + u.validations + u.failures >= int(lim["daily_requests"]):
            raise TooMany("Quota journalier de requêtes atteint.")
        if lim.get("daily_tokens") and u.tokens_in + u.tokens_out + tokens_estimate > int(lim["daily_tokens"]):
            raise TooMany("Quota journalier de jetons atteint.")


class TooMany(DomainError):
    status = 429


# ------------------------------------------------------------------ appels sortants (réseau privé)
def call_app(a, method, path, payload):
    """Appel serveur à serveur vers l'application (Workshop Cloud) : jeton de service, pas de redirection."""
    token = decrypt(a.outbound_token_enc)
    if not a.internal_url or not token:
        raise DomainError("Adresse interne ou jeton de service de l'application non configuré.")
    import requests
    body = json.dumps(payload, separators=(",", ":")).encode()
    try:
        resp = requests.request(method, a.internal_url + path, data=body, allow_redirects=False,
                                timeout=current_app.config.get("APP_CALL_TIMEOUT", 10),
                                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                                         "User-Agent": "Y-GPU-Server/1"})
    except requests.RequestException as exc:
        a.last_contact_error = f"{type(exc).__name__}"[:255]
        raise DomainError(f"Application injoignable ({type(exc).__name__}).")
    if resp.status_code >= 500 or resp.status_code == 429:
        a.last_contact_error = f"HTTP {resp.status_code}"
        raise DomainError(f"Application indisponible (HTTP {resp.status_code}).")
    a.last_contact_ok_at, a.last_contact_error = utcnow(), ""
    try:
        data = resp.json()
    except ValueError:
        data = {}
    return resp.status_code, data


def send_callback(a, payload):
    """Rappel signé (X-YGPU-Timestamp, X-YGPU-Signature = HMAC-SHA256 de « timestamp.corps »)."""
    secret = decrypt(a.callback_secret_enc)
    if not a.callback_url or not secret:
        return None  # l'application interroge GET /validation/requests/<id>
    import requests
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    ts = str(int(time.time()))
    try:
        resp = requests.post(a.callback_url, data=body, allow_redirects=False,
                             timeout=current_app.config.get("APP_CALL_TIMEOUT", 10),
                             headers={"Content-Type": "application/json", "X-YGPU-Timestamp": ts,
                                      "X-YGPU-Signature": sign(secret, ts, body), "User-Agent": "Y-GPU-Server/1"})
    except requests.RequestException as exc:
        a.last_contact_error = type(exc).__name__
        return False
    if resp.status_code < 300 or resp.status_code in (404, 409):
        # 404 / 409 : demande inconnue ou résultat déjà appliqué côté application — inutile d'insister.
        a.last_contact_ok_at, a.last_contact_error = utcnow(), ""
        return True
    a.last_contact_error = f"Rappel HTTP {resp.status_code}"
    return False


def ping(a):
    """Test de communication interne (§17 phase 2) : santé de l'application sur le réseau privé."""
    if not a.internal_url:
        raise DomainError("Adresse interne non configurée.")
    import requests
    for path in ("/api/v1/health", "/sante", "/health", "/"):
        try:
            started = time.monotonic()
            resp = requests.get(a.internal_url + path, timeout=5, allow_redirects=False)
            if resp.status_code < 500:
                a.last_contact_ok_at, a.last_contact_error = utcnow(), ""
                return {"path": path, "status": resp.status_code, "ms": int((time.monotonic() - started) * 1000)}
        except requests.RequestException as exc:
            a.last_contact_error = type(exc).__name__
    raise DomainError("Application injoignable sur son adresse interne.")


# ------------------------------------------------------------------ initialisation
def ensure_defaults():
    """Enregistre les applications initiales. Les clés/secrets éventuellement fournis par le .env (<CODE>_API_KEY,
    <CODE>_CALLBACK_SECRET, <CODE>_SERVICE_TOKEN, <CODE>_URL) sont importés ; sinon une clé est générée depuis
    le tableau de bord."""
    for code, name, desc, env in DEFAULT_APPS:
        a = by_code(code)
        if not a:
            a = ClientApp(code=code, name=name, description=desc, services=list(DEFAULT_SERVICES),
                          limits=dict(DEFAULT_LIMITS),
                          contribution_path=CONTRIBUTION_PATHS.get(code, "/api/v1/gpu/contributions"))
            Session.add(a)
            Session.flush()
            event("apps", f"Application {code} enregistrée", ref_type="app", ref_id=a.id)
        url = os.getenv(f"{env}_URL", "")
        if url and not a.internal_url:
            try:
                a.internal_url = _check_url(url, "Adresse interne")
            except DomainError as exc:
                log.warning("%s_URL ignorée : %s", env, exc)
        raw = os.getenv(f"{env}_API_KEY", "")
        if raw:
            try:
                import_key(a, raw)
            except DomainError as exc:
                log.warning("%s_API_KEY ignorée : %s", env, exc)
        secret = os.getenv(f"{env}_CALLBACK_SECRET", "")
        if secret and len(secret) >= 32 and not a.callback_secret_enc:
            a.callback_secret_enc = encrypt(secret)
        tok = os.getenv(f"{env}_SERVICE_TOKEN", "")
        if tok and len(tok) >= 16 and not a.outbound_token_enc:
            a.outbound_token_enc = encrypt(tok)
