"""Limitation de débit et compteurs partagés (Redis ; repli en mémoire par processus en développement)."""
import threading
import time

from flask import current_app

_lock = threading.Lock()
_mem = {}
_client = {"url": None, "conn": None}


def redis():
    url = current_app.config.get("REDIS_URL") if current_app else ""
    if not url:
        return None
    if _client["url"] != url:
        import redis as redis_lib
        _client.update(url=url, conn=redis_lib.Redis.from_url(url, socket_timeout=2, socket_connect_timeout=2))
    return _client["conn"]


def hit(bucket, limit, window=60):
    """Incrémente le compteur de la fenêtre courante ; renvoie True si la limite est dépassée."""
    if not limit:
        return False
    slot = int(time.time() // window)
    key = f"ygpu:rl:{bucket}:{slot}"
    r = redis()
    if r is not None:
        try:
            pipe = r.pipeline()
            pipe.incr(key)
            pipe.expire(key, window + 5)
            count = pipe.execute()[0]
            return count > limit
        except Exception:
            pass  # Redis indisponible : repli en mémoire plutôt que d'ouvrir les vannes
    with _lock:
        for k in [k for k in _mem if not k.endswith(f":{slot}")][:1000]:
            _mem.pop(k, None)
        _mem[key] = _mem.get(key, 0) + 1
        return _mem[key] > limit


def blocked(bucket, limit, window=60):
    slot = int(time.time() // window)
    key = f"ygpu:rl:{bucket}:{slot}"
    r = redis()
    if r is not None:
        try:
            return int(r.get(key) or 0) >= limit
        except Exception:
            pass
    with _lock:
        return _mem.get(key, 0) >= limit


# ------------------------------------------------------------------ créneaux d'exécution par instance
def acquire_slot(name, capacity, ttl=300):
    """Réserve un créneau de traitement (instance d'inférence) ; renvoie un jeton ou None si complet."""
    r = redis()
    token = f"{time.time():.6f}"
    key = f"ygpu:slots:{name}"
    if r is not None:
        try:
            now = time.time()
            r.zremrangebyscore(key, 0, now - ttl)
            if r.zcard(key) >= capacity:
                return None
            r.zadd(key, {token: now})
            r.expire(key, ttl)
            if r.zrank(key, token) >= capacity:  # course : on rend la place
                r.zrem(key, token)
                return None
            return token
        except Exception:
            pass
    with _lock:
        now = time.time()
        held = [t for t in _mem.get(key, []) if now - float(t) < ttl]
        if len(held) >= capacity:
            _mem[key] = held
            return None
        held.append(token)
        _mem[key] = held
        return token


def release_slot(name, token):
    if not token:
        return
    key = f"ygpu:slots:{name}"
    r = redis()
    if r is not None:
        try:
            r.zrem(key, token)
            return
        except Exception:
            pass
    with _lock:
        _mem[key] = [t for t in _mem.get(key, []) if t != token]


def busy_slots(name, ttl=300):
    r = redis()
    key = f"ygpu:slots:{name}"
    if r is not None:
        try:
            r.zremrangebyscore(key, 0, time.time() - ttl)
            return int(r.zcard(key))
        except Exception:
            pass
    with _lock:
        return len([t for t in _mem.get(key, []) if time.time() - float(t) < ttl])


def wake(channel):
    """Réveille les workers en attente (file de validation, Workshop Cloud) ; facultatif."""
    r = redis()
    if r is not None:
        try:
            r.lpush(f"ygpu:wake:{channel}", "1")
            r.ltrim(f"ygpu:wake:{channel}", 0, 50)
            r.expire(f"ygpu:wake:{channel}", 120)
        except Exception:
            pass


def wait(channel, seconds):
    """Attend un réveil (Redis BLPOP) ou le délai ; renvoie True si réveillé."""
    r = redis()
    if r is not None:
        try:
            return r.blpop([f"ygpu:wake:{channel}"], timeout=max(1, int(seconds))) is not None
        except Exception:
            pass
    time.sleep(min(seconds, 1.0))
    return False
