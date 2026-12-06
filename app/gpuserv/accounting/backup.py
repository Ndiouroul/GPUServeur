"""Sauvegarde quotidienne de la base comptable, faite par le service comptable lui-même (readme_cons §12.2).

La base comptable est sur un réseau isolé : ni le worker applicatif ni l'application n'y accèdent. Le worker
comptable produit donc ses propres exports (pg_dump compressé, horodaté, empreinte SHA-256, vérification,
rétention) dans un volume dédié ; le tableau de bord en consulte la liste via l'API comptable.
"""
import hashlib
import logging
import os
from datetime import datetime, timedelta, timezone

log = logging.getLogger("gpuserv.accounting.backup")


def _dir():
    return os.getenv("ACCOUNTING_BACKUP_DIR", "")


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def due(now=None):
    """Vrai si la sauvegarde du jour n'existe pas encore et que l'heure prévue est passée."""
    root = _dir()
    if not root or not os.getenv("ACCOUNTING_DATABASE_URL", "").startswith("postgres"):
        return False
    now = now or datetime.now(timezone.utc)
    if now.hour < int(os.getenv("ACCOUNTING_BACKUP_HOUR", "2")):
        return False
    prefix = f"accounting-{now.strftime('%Y%m%d')}"
    return not any(n.startswith(prefix) and n.endswith(".sql.gz") for n in os.listdir(root))


def run():
    from ..services.backups import _dump, _verify  # pg_dump sans shell, mot de passe par variable d'environnement
    from ..config import _dsn
    root = _dir()
    os.makedirs(root, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    path = os.path.join(root, f"accounting-{stamp}.sql.gz")
    tmp = path + ".part"
    try:
        _dump(_dsn(os.environ["ACCOUNTING_DATABASE_URL"]), tmp)
        digest = _sha(tmp)
        if not _verify(tmp, digest):
            raise RuntimeError("vérification d'intégrité en échec")
        os.replace(tmp, path)
        with open(path + ".sha256", "w") as fh:
            fh.write(f"{digest}  {os.path.basename(path)}\n")
        log.info("Sauvegarde comptable : %s (%s octets)", os.path.basename(path), os.path.getsize(path))
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    prune()
    return path


def prune():
    days = int(os.getenv("ACCOUNTING_BACKUP_RETENTION_DAYS", "14"))
    limit = datetime.now(timezone.utc) - timedelta(days=days)
    for name in os.listdir(_dir()):
        full = os.path.join(_dir(), name)
        if name.startswith("accounting-") and datetime.fromtimestamp(os.path.getmtime(full), timezone.utc) < limit:
            os.remove(full)


def listing():
    root = _dir()
    if not root or not os.path.isdir(root):
        return []
    out = []
    for name in sorted(os.listdir(root), reverse=True):
        if not name.endswith(".sql.gz"):
            continue
        full = os.path.join(root, name)
        try:
            with open(full + ".sha256") as fh:
                expected = fh.read().split()[0]
        except OSError:
            expected = ""
        out.append({"name": name, "size": os.path.getsize(full), "sha256": expected,
                    "created_at": datetime.fromtimestamp(os.path.getmtime(full), timezone.utc).isoformat()})
    return out[:60]


def verify(name):
    """Recalcule l'empreinte d'une archive (nom simple, jamais un chemin)."""
    if not name or "/" in name or "\\" in name or not name.startswith("accounting-") or not name.endswith(".sql.gz"):
        raise ValueError("Nom de sauvegarde invalide.")
    full = os.path.join(_dir(), name)
    with open(full + ".sha256") as fh:
        expected = fh.read().split()[0]
    return _sha(full) == expected
