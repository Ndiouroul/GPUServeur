"""Sauvegardes (README §15.3 ; readme_cons §12.2) : toutes les 24 h, exports cohérents des bases (pg_dump),
compression, horodatage, empreinte, vérification d'intégrité, rétention, copie indépendante facultative,
journalisation et restauration.

Les modèles et datasets sont dans SeaweedFS (volume persistant) ; la copie indépendante (BACKUP_S3_*) peut
recevoir les sauvegardes de bases et, au besoin, être étendue aux objets.
"""
import gzip
import hashlib
import json
import os
import shutil
import subprocess
from datetime import timedelta
from urllib.parse import unquote, urlsplit

from flask import current_app
from sqlalchemy import select

from ..db import Session
from ..models import Backup
from ..utils import DomainError, utcnow
from . import settings, storage
from .common import event


def _pg_env(dsn):
    u = urlsplit(dsn.replace("postgresql+psycopg://", "postgresql://"))
    return {"PGHOST": u.hostname or "", "PGPORT": str(u.port or 5432), "PGUSER": unquote(u.username or ""),
            "PGPASSWORD": unquote(u.password or ""), "PGDATABASE": (u.path or "/").lstrip("/")}


def _dump(dsn, out_path):
    exe = shutil.which("pg_dump")
    if not exe:
        raise DomainError("pg_dump introuvable dans l'image.")
    env = {"PATH": os.environ.get("PATH", ""), **_pg_env(dsn)}
    with gzip.open(out_path, "wb", compresslevel=6) as gz:
        proc = subprocess.Popen([exe, "--format=plain", "--no-owner", "--no-privileges"], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env)
        for chunk in iter(lambda: proc.stdout.read(1024 * 1024), b""):
            gz.write(chunk)
        err = proc.stderr.read().decode(errors="replace")
        if proc.wait() != 0:
            raise DomainError(f"pg_dump en échec : {err[-300:]}")


def _verify(path, digest):
    if storage.sha256_file(path) != digest:
        return False
    with gzip.open(path, "rb") as gz:
        head = gz.read(4096)
        while gz.read(8 * 1024 * 1024):
            pass
    return b"PostgreSQL database dump" in head


def _replica(path, key):
    cfg = current_app.config
    if not (cfg.get("BACKUP_S3_ENDPOINT") and cfg.get("BACKUP_S3_BUCKET")):
        return ""
    import boto3
    boto3.client("s3", endpoint_url=cfg["BACKUP_S3_ENDPOINT"], aws_access_key_id=cfg["BACKUP_S3_ACCESS_KEY"],
                 aws_secret_access_key=cfg["BACKUP_S3_SECRET_KEY"]).upload_file(path, cfg["BACKUP_S3_BUCKET"], key)
    return f"{cfg['BACKUP_S3_BUCKET']}/{key}"


def run(kinds=("postgres", "accounting", "settings")):
    cfg = current_app.config
    stamp = utcnow().strftime("%Y%m%d-%H%M%S")
    work = storage.scratch_dir("backups")
    done = []
    for kind in kinds:
        b = Backup(kind=kind)
        Session.add(b)
        Session.commit()
        path = os.path.join(work, f"{kind}-{stamp}.gz")
        try:
            if kind == "settings":
                from .settings import history
                data = [{"number": s.number, "data": s.data, "reason": s.reason,
                         "created_at": s.created_at.isoformat()} for s in history(1000)]
                with gzip.open(path, "wb") as gz:
                    gz.write(b"-- PostgreSQL database dump (parametres Y-GPU, JSON)\n" +
                             json.dumps(data, ensure_ascii=False, indent=1).encode())
            else:
                dsn = cfg["DATABASE_URL"] if kind == "postgres" else cfg["ACCOUNTING_DATABASE_URL"]
                if not dsn.startswith("postgresql") or (kind == "accounting" and dsn == cfg["DATABASE_URL"]):
                    Session.delete(b)
                    Session.commit()
                    continue
                _dump(dsn, path)
            digest = storage.sha256_file(path)
            meta = storage.put_file(f"backups/{kind}/{stamp[:6]}/{kind}-{stamp}.sql.gz", path)
            b.key, b.size_bytes, b.sha256 = meta["key"], meta["size"], digest
            if settings.section("backups")["verify"]:
                check = os.path.join(work, "verify.gz")
                storage.get_file(b.key, check)
                b.verified = _verify(check, digest)
                b.verified_at = utcnow()
                os.remove(check)
                if not b.verified:
                    raise DomainError("Vérification d'intégrité de la sauvegarde en échec.")
            b.replica_key = _replica(path, meta["key"])
            b.status, b.finished_at = "completed", utcnow()
            event("backups", f"Sauvegarde {kind} terminée ({b.size_bytes // 1024} Ko)", ref_type="backup", ref_id=b.id)
        except Exception as exc:  # journalisée et alertée, jamais silencieuse
            Session.rollback()
            b = Session.get(Backup, b.id)
            b.status, b.error, b.finished_at = "failed", str(exc)[:2000], utcnow()
            event("backups", f"Sauvegarde {kind} en échec", "error", "backup", b.id, error=str(exc)[:300])
        finally:
            if os.path.exists(path):
                os.remove(path)
        Session.commit()
        done.append(b)
    return done


def prune():
    days = int(settings.section("backups")["retention_days"])
    limit = utcnow() - timedelta(days=days)
    n = 0
    for b in Session.scalars(select(Backup).where(Backup.created_at < limit, Backup.deleted_at.is_(None),
                                                  Backup.status == "completed")).all():
        try:
            storage.delete(b.key)
        except DomainError:
            pass
        b.deleted_at = utcnow()
        n += 1
    return n


def verify(b):
    """Vérification périodique ou à la demande : relit l'archive et recalcule son empreinte."""
    if b.status != "completed" or b.deleted_at:
        raise DomainError("Sauvegarde indisponible.")
    path = os.path.join(storage.scratch_dir("backups"), f"check-{b.id}.gz")
    try:
        storage.get_file(b.key, path)
        b.verified, b.verified_at = _verify(path, b.sha256), utcnow()
    finally:
        if os.path.exists(path):
            os.remove(path)
    return b.verified


def restore_command(b):
    """Procédure de restauration (affichée, jamais exécutée automatiquement sur la base en service)."""
    return (f"docker compose exec worker flask --app wsgi:app ygpu backup-fetch {b.id} /tmp/restore.sql.gz && "
            "gunzip -c /tmp/restore.sql.gz | psql \"$TARGET_DSN\"")


def recent(limit=60):
    return Session.scalars(select(Backup).order_by(Backup.created_at.desc()).limit(limit)).all()


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()
