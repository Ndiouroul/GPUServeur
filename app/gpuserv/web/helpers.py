import time
from collections import defaultdict, deque
from functools import wraps
from threading import Lock

from flask import abort, current_app, flash, g, redirect, request, url_for

from ..services import access


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not g.get("user"):
            if request.path.startswith("/api/"):
                abort(401)
            flash("Connectez-vous pour accéder à votre espace.", "info")
            return redirect(url_for("auth.login", next=request.full_path if request.method == "GET" else None))
        return fn(*args, **kwargs)
    return wrapper


def operational_required(fn):
    """Compte opérationnel (profil complet + téléphone vérifié, §3.4)."""
    @wraps(fn)
    @login_required
    def wrapper(*args, **kwargs):
        if g.user.state != "active":
            flash("Complétez votre profil et vérifiez votre téléphone pour continuer.", "info")
            return redirect(url_for("account.profile"))
        return fn(*args, **kwargs)
    return wrapper


def roles_required(*roles):
    def decorator(fn):
        @wraps(fn)
        @operational_required
        def wrapper(*args, **kwargs):
            if not access.has_role(g.user, *roles):
                abort(403)
            return fn(*args, **kwargs)
        return wrapper
    return decorator


staff_required = roles_required(*access.ROLES)


def base_url():
    return current_app.config.get("PUBLIC_BASE_URL") or request.url_root.rstrip("/")


def client_ip():
    # Jamais X-Forwarded-For brut : ProxyFix ne s'applique que si TRUSTED_PROXY_COUNT > 0.
    return request.remote_addr or ""


def safe_next(target):
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return None


def form_items(prefix="items"):
    """Lit des lignes product_id/quantity depuis un formulaire (champs répétés)."""
    ids = request.form.getlist(f"{prefix}_product")
    quantities = request.form.getlist(f"{prefix}_quantity")
    return [(p, q) for p, q in zip(ids, quantities) if p and q]


class RateLimiter:
    """Limiteur partagé via Redis (§17.3) ; repli mémoire par processus si Redis est absent."""

    def __init__(self, name, limit, window):
        self.name, self.limit, self.window = name, limit, window
        self.hits = defaultdict(deque)
        self.lock = Lock()

    @staticmethod
    def _redis():
        url = current_app.config.get("REDIS_URL")
        if not url or current_app.config.get("TESTING"):
            return None
        client = current_app.extensions.get("gpuserv_redis")
        if client is None:
            try:
                import redis
                client = redis.Redis.from_url(url, socket_timeout=0.5, socket_connect_timeout=0.5)
                current_app.extensions["gpuserv_redis"] = client
            except Exception:
                return None
        return client

    def _key(self, key):
        return f"rl:{self.name}:{key}"

    def _mem(self, key, now):
        q = self.hits[key]
        while q and now - q[0] > self.window:
            q.popleft()
        return q

    def count(self, key):
        r = self._redis()
        if r is not None:
            try:
                return int(r.get(self._key(key)) or 0)
            except Exception:
                pass
        with self.lock:
            return len(self._mem(key, time.monotonic()))

    def blocked(self, key):
        return self.count(key) >= self.limit

    def hit(self, key):
        r = self._redis()
        if r is not None:
            try:
                pipe = r.pipeline()
                pipe.incr(self._key(key))
                pipe.expire(self._key(key), self.window, nx=True)
                pipe.execute()
                return
            except Exception:
                pass
        with self.lock:
            now = time.monotonic()
            self._mem(key, now).append(now)

    def check(self, key):
        if self.blocked(key):
            abort(429)
        self.hit(key)

    def reset(self, key=None):
        r = self._redis()
        if r is not None and key:
            try:
                r.delete(self._key(key))
            except Exception:
                pass
        with self.lock:
            if key is None:
                self.hits.clear()
            else:
                self.hits.pop(key, None)


auth_limiter = RateLimiter("auth", limit=10, window=600)
login_account_limiter = RateLimiter("login_acc", limit=10, window=900)
login_ip_limiter = RateLimiter("login_ip", limit=100, window=900)
otp_limiter = RateLimiter("otp", limit=10, window=900)
api_limiter = RateLimiter("api", limit=600, window=60)
LIMITERS = (auth_limiter, login_account_limiter, login_ip_limiter, otp_limiter, api_limiter)
