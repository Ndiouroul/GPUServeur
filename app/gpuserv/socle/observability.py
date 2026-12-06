"""Observabilité commune Cons (readme_cons §27).

- Journaux JSON structurés : service, niveau, date UTC, identifiant de requête, de corrélation, projet appelant,
  code d'erreur. Les valeurs sensibles (mots de passe, jetons, en-têtes Authorization, cookies) sont masquées.
- Identifiant de requête (X-Request-ID) et de corrélation (X-Correlation-ID) propagés et renvoyés.
- Métriques HTTP (requêtes, erreurs, temps de réponse en histogramme) agrégées dans Redis quand il est configuré,
  pour additionner les processus gunicorn ; sinon en mémoire du processus.
- Métriques système du conteneur : CPU, mémoire, disque, réseau.
"""
import json
import logging
import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone

from flask import g, has_request_context, request

BUCKETS_MS = (25, 50, 100, 250, 500, 1000, 2500, 5000, 10000)
_SENSITIVE = re.compile(
    r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{6,}|"
    r"((?:password|passwd|pwd|secret|token|api[_-]?key|authorization|cookie)[\"']?\s*[:=]\s*[\"']?)[^\s\"'&,;]{3,}")
_ID = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_local = {"lock": threading.Lock(), "values": {}}
_state = {"service": "cons", "redis": None, "prefix": "cons"}


def redact(text):
    return _SENSITIVE.sub(lambda m: (m.group(1) or m.group(2) or "") + "***", str(text))


def _context():
    if not has_request_context():
        return {}
    return {"request_id": getattr(g, "request_id", ""), "correlation_id": getattr(g, "correlation_id", ""),
            "project": getattr(g, "calling_project", ""), "method": request.method, "path": request.path}


class JsonFormatter(logging.Formatter):
    """Une ligne JSON par événement de journal (pas de contenu privé : messages masqués)."""

    def __init__(self, service):
        super().__init__()
        self.service = service

    def format(self, record):
        data = {"ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds")
                .replace("+00:00", "Z"), "level": record.levelname, "service": self.service, "logger": record.name,
                "message": redact(record.getMessage())}
        data.update({k: v for k, v in _context().items() if v})
        for key in ("error_code", "status", "duration_ms", "event_id", "job"):
            if hasattr(record, key):
                data[key] = getattr(record, key)
        if record.exc_info:
            data["exception"] = redact(self.formatException(record.exc_info))[-4000:]
        return json.dumps(data, ensure_ascii=False, default=str)


def configure_logging(service, level=None):
    """Remplace la configuration de journalisation (format JSON par défaut ; LOG_FORMAT=text pour du texte)."""
    _state["service"] = service
    root = logging.getLogger()
    if getattr(root, "_cons_configured", None) == service:
        return
    handler = logging.StreamHandler()
    if os.getenv("LOG_FORMAT", "json").lower() == "text":
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    else:
        handler.setFormatter(JsonFormatter(service))
    root.handlers[:] = [handler]
    root.setLevel(level or os.getenv("LOG_LEVEL", "INFO").upper())
    root._cons_configured = service


# ------------------------------------------------------------------ compteurs
def _incr(values):
    client = _state["redis"]
    if client is not None:
        try:
            pipe = client.pipeline(transaction=False)
            for field, amount in values.items():
                if isinstance(amount, float):
                    pipe.hincrbyfloat(f"{_state['prefix']}:metrics", field, amount)
                else:
                    pipe.hincrby(f"{_state['prefix']}:metrics", field, amount)
            pipe.execute()
            return
        except Exception:  # Redis indisponible : on retombe sur la mémoire du processus
            pass
    with _local["lock"]:
        for field, amount in values.items():
            _local["values"][field] = _local["values"].get(field, 0) + amount


def _snapshot():
    client = _state["redis"]
    if client is not None:
        try:
            raw = client.hgetall(f"{_state['prefix']}:metrics")
            return {(k.decode() if isinstance(k, bytes) else k): float(v) for k, v in raw.items()}
        except Exception:
            pass
    with _local["lock"]:
        return dict(_local["values"])


def record_http(method, endpoint, status, duration_ms):
    endpoint = endpoint or "unmatched"
    base = f"{method}|{endpoint}|{status}"
    values = {f"req|{base}": 1, f"sum|{method}|{endpoint}": float(duration_ms), f"cnt|{method}|{endpoint}": 1}
    for le in BUCKETS_MS:
        if duration_ms <= le:
            values[f"bkt|{method}|{endpoint}|{le}"] = 1
    _incr(values)


def install(app, service, redis_url=None, prefix=None):
    """Branche identifiants de requête, journaux JSON et mesure des temps de réponse sur l'application Flask."""
    configure_logging(service)
    _state["prefix"] = prefix or service
    if redis_url:
        try:
            import redis
            _state["redis"] = redis.Redis.from_url(redis_url, socket_timeout=0.5, socket_connect_timeout=0.5)
        except Exception:
            _state["redis"] = None

    @app.before_request
    def _cons_ids():
        g.request_started = time.perf_counter()
        rid = request.headers.get("X-Request-ID", "")
        g.request_id = rid if _ID.match(rid) else uuid.uuid4().hex
        cid = request.headers.get("X-Correlation-ID", "")
        if not getattr(g, "correlation_id", None):
            g.correlation_id = cid if _ID.match(cid) else g.request_id

    @app.after_request
    def _cons_measure(response):
        started = getattr(g, "request_started", None)
        if started is not None:
            ms = (time.perf_counter() - started) * 1000
            rule = request.url_rule.rule if request.url_rule else "unmatched"
            if not request.path.startswith("/static/"):
                record_http(request.method, rule, response.status_code, ms)
            if response.status_code >= 500:
                logging.getLogger(service).error("Réponse %s", response.status_code,
                                                 extra={"status": response.status_code, "duration_ms": round(ms)})
        response.headers.setdefault("X-Request-ID", getattr(g, "request_id", ""))
        if getattr(g, "correlation_id", ""):
            response.headers.setdefault("X-Correlation-ID", g.correlation_id)
        response.headers.setdefault("X-API-Version", "1")
        return response
    return app


# ------------------------------------------------------------------ exposition Prometheus
def _esc(value):
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def _system(prefix, paths):
    out = []
    try:
        with open("/proc/self/stat") as fh:
            parts = fh.read().rsplit(")", 1)[1].split()
        ticks = os.sysconf("SC_CLK_TCK")
        out.append((f"{prefix}_process_cpu_seconds_total", "counter", "Temps CPU du processus.",
                    [("", (int(parts[11]) + int(parts[12])) / ticks)]))
        with open("/proc/self/status") as fh:
            rss = next((int(line.split()[1]) * 1024 for line in fh if line.startswith("VmRSS:")), 0)
        out.append((f"{prefix}_process_resident_memory_bytes", "gauge", "Mémoire résidente.", [("", rss)]))
    except (OSError, ValueError, IndexError):
        pass
    try:
        load1, _, _ = os.getloadavg()
        out.append((f"{prefix}_host_load1", "gauge", "Charge moyenne sur 1 minute.", [("", load1)]))
        with open("/proc/meminfo") as fh:
            info = {line.split(":")[0]: int(line.split()[1]) * 1024 for line in fh if ":" in line}
        out.append((f"{prefix}_host_memory_bytes", "gauge", "Mémoire de l'hôte.",
                    [('{kind="total"}', info.get("MemTotal", 0)), ('{kind="available"}', info.get("MemAvailable", 0))]))
    except (OSError, ValueError):
        pass
    disk = []
    for label, path in (paths or {}).items():
        try:
            st = os.statvfs(path)
            disk.append((f'{{volume="{_esc(label)}",kind="total"}}', st.f_blocks * st.f_frsize))
            disk.append((f'{{volume="{_esc(label)}",kind="free"}}', st.f_bavail * st.f_frsize))
        except OSError:
            continue
    if disk:
        out.append((f"{prefix}_disk_bytes", "gauge", "Espace disque des volumes.", disk))
    try:
        rx = tx = 0
        with open("/proc/net/dev") as fh:
            for line in fh.readlines()[2:]:
                name, data = line.split(":", 1)
                if name.strip() != "lo":
                    cols = data.split()
                    rx, tx = rx + int(cols[0]), tx + int(cols[8])
        out.append((f"{prefix}_network_bytes_total", "counter", "Octets réseau du conteneur.",
                    [('{direction="rx"}', rx), ('{direction="tx"}', tx)]))
    except (OSError, ValueError, IndexError):
        pass
    return out


def render(prefix, extra=None, paths=None):
    """Texte d'exposition Prometheus : métriques HTTP + système + `extra` [(nom, type, aide, [(labels, valeur)])]."""
    families = {}
    snap = _snapshot()
    req, errors, sums, cnts, bkts = [], {}, [], [], {}
    for field, value in sorted(snap.items()):
        parts = field.split("|")
        if parts[0] == "req" and len(parts) == 4:
            req.append((f'{{method="{_esc(parts[1])}",endpoint="{_esc(parts[2])}",status="{parts[3]}"}}', value))
            if parts[3].isdigit() and int(parts[3]) >= 500:
                key = f'{{method="{_esc(parts[1])}",endpoint="{_esc(parts[2])}"}}'
                errors[key] = errors.get(key, 0) + value
        elif parts[0] == "sum" and len(parts) == 3:
            sums.append((parts[1], parts[2], value / 1000))
        elif parts[0] == "cnt" and len(parts) == 3:
            cnts.append((parts[1], parts[2], value))
        elif parts[0] == "bkt" and len(parts) == 4:
            bkts[(parts[1], parts[2], int(parts[3]))] = value
    families[f"{prefix}_http_requests_total"] = ("counter", "Requêtes HTTP par route et statut.", req)
    families[f"{prefix}_http_server_errors_total"] = ("counter", "Réponses 5xx par route.", list(errors.items()))
    hist = []
    for method, endpoint, count in cnts:
        lbl = f'method="{_esc(method)}",endpoint="{_esc(endpoint)}"'
        for le in BUCKETS_MS:
            hist.append((f'_bucket{{{lbl},le="{le / 1000}"}}', bkts.get((method, endpoint, le), 0)))
        hist.append((f'_bucket{{{lbl},le="+Inf"}}', count))
        hist.append((f"_count{{{lbl}}}", count))
        total = next((s for m, e, s in sums if m == method and e == endpoint), 0)
        hist.append((f"_sum{{{lbl}}}", total))
    lines = []
    for name, (kind, help_text, samples) in families.items():
        lines += [f"# HELP {name} {help_text}", f"# TYPE {name} {kind}"]
        lines += [f"{name}{lbl} {val:g}" for lbl, val in samples]
    name = f"{prefix}_http_request_duration_seconds"
    lines += [f"# HELP {name} Temps de réponse HTTP.", f"# TYPE {name} histogram"]
    lines += [f"{name}{suffix} {val:g}" for suffix, val in hist]
    for name, kind, help_text, samples in _system(prefix, paths) + list(extra or []):
        lines += [f"# HELP {name} {help_text}", f"# TYPE {name} {kind}"]
        lines += [f"{name}{lbl} {float(val):g}" for lbl, val in samples]
    lines.append(f'{prefix}_build_info{{service="{_esc(_state["service"])}"}} 1')
    return "\n".join(lines) + "\n"
