"""Sauvegardes communes Cons (readme_cons §26) — automatisées, chiffrées, horodatées, contrôlées, conservées selon
une politique définie, copiables vers une infrastructure indépendante, et testées par restauration.

Aucune dépendance à Flask : utilisé par le worker applicatif (base opérationnelle + fichiers) et par le worker
comptable (base comptable isolée).

Format d'une archive `<nom>-<AAAAMMJJ-HHMMSS>.<type>.cbk` (chiffrement AES-256-GCM par blocs de 1 Mio) :
    en-tête  : b"CONSBK1\\n" + identifiant de clé (8 o) + préfixe de nonce (8 o)
    blocs    : longueur (4 o, gros-boutiste) + texte chiffré (avec étiquette GCM)
    données associées de chaque bloc : en-tête + numéro de bloc + drapeau « dernier bloc »
Toute troncature, réorganisation ou altération est détectée au déchiffrement. Un fichier `.sha256` accompagne
chaque archive. Le contenu chiffré est un flux gzip (dump SQL PostgreSQL ou archive tar de fichiers).

Clé : BACKUP_ENCRYPTION_KEY (32 octets en base64 urlsafe, ou phrase longue dérivée par SHA-256). Sans la clé, les
sauvegardes sont illisibles : elle doit être conservée hors du serveur (coffre de secrets).
"""
import base64
import gzip
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import tarfile
import threading
import time
import zlib
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote, urlsplit

MAGIC = b"CONSBK1\n"
CHUNK = 1024 * 1024
NAME_RE = re.compile(r"^[a-z0-9_-]{1,40}-\d{8}-\d{6}\.(sql|files)\.cbk$")
STATUS_FILE = "status.json"


class BackupError(Exception):
    pass


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ------------------------------------------------------------------ chiffrement par blocs
def load_key(raw=None):
    raw = (raw if raw is not None else os.getenv("BACKUP_ENCRYPTION_KEY", "")).strip()
    if not raw:
        raise BackupError("BACKUP_ENCRYPTION_KEY absent : sauvegardes chiffrées impossibles.")
    try:
        key = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
        if len(key) == 32:
            return key
    except (ValueError, TypeError):
        pass
    if len(raw) < 32:
        raise BackupError("BACKUP_ENCRYPTION_KEY trop courte (32 caractères minimum).")
    return hashlib.sha256(raw.encode()).digest()


def key_id(key):
    return hashlib.sha256(b"cons-backup-key" + key).digest()[:8]


class EncryptingWriter:
    """Objet fichier en écriture : chiffre ce qu'on lui écrit, bloc par bloc, vers `fh`."""

    def __init__(self, fh, key):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        self.fh, self.aead, self.buf, self.n = fh, AESGCM(key), bytearray(), 0
        self.prefix = os.urandom(8)
        self.header = MAGIC + key_id(key) + self.prefix
        fh.write(self.header)
        self.closed = False

    def _emit(self, data, last):
        nonce = self.prefix + struct.pack(">I", self.n)
        aad = self.header + struct.pack(">IB", self.n, 1 if last else 0)
        ct = self.aead.encrypt(nonce, bytes(data), aad)
        self.fh.write(struct.pack(">I", len(ct)) + ct)
        self.n += 1

    def write(self, data):
        self.buf += data
        while len(self.buf) > CHUNK:
            self._emit(self.buf[:CHUNK], False)
            del self.buf[:CHUNK]
        return len(data)

    def flush(self):
        pass

    def close(self):
        if not self.closed:
            self._emit(self.buf, True)
            self.buf = bytearray()
            self.closed = True


def decrypt_chunks(fh, key):
    """Génère les blocs déchiffrés ; lève BackupError si la clé est fausse ou l'archive altérée/tronquée."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    header = fh.read(len(MAGIC) + 16)
    if len(header) != len(MAGIC) + 16 or not header.startswith(MAGIC):
        raise BackupError("Format d'archive inconnu.")
    if header[len(MAGIC):len(MAGIC) + 8] != key_id(key):
        raise BackupError("Archive chiffrée avec une autre clé.")
    prefix, aead, n = header[-8:], AESGCM(key), 0
    while True:
        size_raw = fh.read(4)
        if len(size_raw) != 4:
            raise BackupError("Archive tronquée (dernier bloc absent).")
        (size,) = struct.unpack(">I", size_raw)
        if size > CHUNK + 64:
            raise BackupError("Bloc de taille invalide.")
        ct = fh.read(size)
        nonce = prefix + struct.pack(">I", n)
        for last in (0, 1):
            try:
                data = aead.decrypt(nonce, ct, header + struct.pack(">IB", n, last))
                break
            except InvalidTag:
                data = None
        if data is None:
            raise BackupError(f"Bloc {n} altéré ou clé incorrecte.")
        yield data
        n += 1
        if last:
            if fh.read(1):
                raise BackupError("Données inattendues après le dernier bloc.")
            return


def decompressed(path, key):
    """Génère le contenu en clair (gzip décompressé) de l'archive."""
    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    with open(path, "rb") as fh:
        for chunk in decrypt_chunks(fh, key):
            out = d.decompress(chunk)
            if out:
                yield out
    tail = d.flush()
    if tail:
        yield tail
    if not d.eof:
        raise BackupError("Flux compressé incomplet.")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


# ------------------------------------------------------------------ PostgreSQL
def pg_env(dsn):
    u = urlsplit(dsn.replace("postgresql+psycopg://", "postgresql://").replace("postgresql+psycopg2://",
                                                                                "postgresql://"))
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PGHOST": u.hostname or "", "PGPORT": str(u.port or 5432),
            "PGUSER": unquote(u.username or ""), "PGPASSWORD": unquote(u.password or ""),
            "PGDATABASE": (u.path or "/").lstrip("/"), "PGCONNECT_TIMEOUT": "10"}


def _exe(name):
    exe = shutil.which(name)
    if not exe:
        raise BackupError(f"{name} introuvable dans l'image (paquet postgresql-client).")
    return exe


def dump_postgres(dsn, out_path, key):
    """pg_dump (texte, sans propriétaire ni droits) → gzip → chiffrement, en flux (aucun fichier en clair)."""
    env = pg_env(dsn)
    proc = subprocess.Popen([_exe("pg_dump"), "--format=plain", "--no-owner", "--no-privileges"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    err = []
    reader = threading.Thread(target=lambda: err.append(proc.stderr.read()), daemon=True)
    reader.start()
    try:
        with open(out_path, "wb") as raw:
            enc = EncryptingWriter(raw, key)
            with gzip.GzipFile(fileobj=enc, mode="wb", compresslevel=6, mtime=0) as gz:
                first = True
                for chunk in iter(lambda: proc.stdout.read(CHUNK), b""):
                    if first:  # pg_dump ≥ 17 : paramètre inconnu des serveurs 16, retiré de l'en-tête
                        chunk, first = chunk.replace(b"SET transaction_timeout = 0;\n", b"", 1), False
                    gz.write(chunk)
            enc.close()
    except BaseException:
        # Échec côté lecteur (chiffrement, disque…) : pg_dump ne serait plus lu et attendrait indéfiniment.
        proc.kill()
        proc.wait()
        _remove(out_path)
        raise
    finally:
        code = proc.wait()
        reader.join(5)
    if code != 0:
        _remove(out_path)
        raise BackupError("pg_dump en échec : " + (b"".join(err).decode(errors="replace")[-300:]))


def verify_sql(path, key):
    """Déchiffre et décompresse intégralement ; contrôle l'en-tête et la fin du dump."""
    head, tail, size = b"", b"", 0
    for chunk in decompressed(path, key):
        if len(head) < 4096:
            head += chunk[:4096 - len(head)]
        tail = (tail + chunk)[-4096:]
        size += len(chunk)
    if b"PostgreSQL database dump" not in head:
        raise BackupError("En-tête de dump PostgreSQL absent.")
    if b"PostgreSQL database dump complete" not in tail:
        raise BackupError("Fin de dump absente : dump incomplet.")
    return size


def _psycopg_connect(dsn, dbname=None):
    import psycopg
    env = pg_env(dsn)
    return psycopg.connect(host=env["PGHOST"], port=int(env["PGPORT"]), user=env["PGUSER"],
                           password=env["PGPASSWORD"], dbname=dbname or env["PGDATABASE"], autocommit=True,
                           connect_timeout=10)


def restore_test(path, dsn, key, timeout=3600):
    """Test de restauration réel : base temporaire sur le même serveur, chargement du dump, comptage des tables
    et des lignes, puis suppression de la base. Ne touche jamais la base en service."""
    src = pg_env(dsn)["PGDATABASE"]
    temp = f"{src[:30]}_rt_{utcnow().strftime('%Y%m%d%H%M%S')}"
    if not re.fullmatch(r"[a-z0-9_]{1,63}", temp):
        raise BackupError("Nom de base temporaire invalide.")
    with _psycopg_connect(dsn) as conn:
        extensions = [r[0] for r in conn.execute("SELECT extname FROM pg_extension WHERE extname <> 'plpgsql'")]
        conn.execute(f'CREATE DATABASE "{temp}"')
    started = time.time()
    try:
        with _psycopg_connect(dsn, temp) as conn:
            for ext in extensions:
                if re.fullmatch(r"[a-z0-9_]{1,63}", ext):
                    conn.execute(f'CREATE EXTENSION IF NOT EXISTS "{ext}"')
            if "timescaledb" in extensions:
                conn.execute("SELECT timescaledb_pre_restore()")
        env = {**pg_env(dsn), "PGDATABASE": temp}
        proc = subprocess.Popen([_exe("psql"), "-X", "-q", "-v", "ON_ERROR_STOP=1", "-o", os.devnull],
                                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=env)
        err = []
        reader = threading.Thread(target=lambda: err.append(proc.stderr.read()), daemon=True)
        reader.start()
        try:
            for chunk in decompressed(path, key):
                if time.time() - started > timeout:
                    raise BackupError("Restauration trop longue.")
                proc.stdin.write(chunk)
            proc.stdin.close()
        except BrokenPipeError:
            pass
        except BaseException:
            proc.kill()  # déchiffrement ou délai en échec : psql ne doit pas rester connecté à la base temporaire
            proc.wait()
            raise
        code = proc.wait(timeout=max(60, timeout - (time.time() - started)))
        reader.join(5)
        if code != 0:
            raise BackupError("Restauration en échec : " + b"".join(err).decode(errors="replace")[-300:])
        with _psycopg_connect(dsn, temp) as conn:
            if "timescaledb" in extensions:
                conn.execute("SELECT timescaledb_post_restore()")
            tables = conn.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public' "
                                  "AND table_type = 'BASE TABLE'").fetchone()[0]
            rows = conn.execute("SELECT coalesce(sum(n_live_tup), 0) FROM pg_stat_user_tables").fetchone()[0]
        if not tables:
            raise BackupError("Aucune table restaurée.")
        return {"tables": int(tables), "rows_estimate": int(rows), "seconds": round(time.time() - started, 1)}
    finally:
        try:
            with _psycopg_connect(dsn) as conn:
                conn.execute(f'DROP DATABASE IF EXISTS "{temp}" WITH (FORCE)')
        except Exception:
            pass


# ------------------------------------------------------------------ fichiers (SeaweedFS / dossier local)
def dump_files(source, out_path, key, max_bytes=None):
    """Archive tar.gz chiffrée des fichiers. `source` : ("dir", chemin) ou ("s3", client_boto3, bucket)."""
    total, count = 0, 0
    with open(out_path, "wb") as raw:
        enc = EncryptingWriter(raw, key)
        with tarfile.open(fileobj=enc, mode="w|gz") as tar:
            if source[0] == "dir":
                root = source[1]
                for folder, _, files in os.walk(root):
                    for name in sorted(files):
                        full = os.path.join(folder, name)
                        if os.path.islink(full):
                            continue
                        total += os.path.getsize(full)
                        if max_bytes and total > max_bytes:
                            raise BackupError("Volume de fichiers supérieur à BACKUP_FILES_MAX_GB.")
                        tar.add(full, arcname=os.path.relpath(full, root), recursive=False)
                        count += 1
            else:
                _, client, bucket = source
                for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket):
                    for obj in page.get("Contents", []):
                        total += obj["Size"]
                        if max_bytes and total > max_bytes:
                            raise BackupError("Volume de fichiers supérieur à BACKUP_FILES_MAX_GB.")
                        info = tarfile.TarInfo(obj["Key"].lstrip("/"))
                        info.size = obj["Size"]
                        info.mtime = obj["LastModified"].timestamp()
                        body = client.get_object(Bucket=bucket, Key=obj["Key"])["Body"]
                        tar.addfile(info, body)
                        count += 1
        enc.close()
    return {"files": count, "bytes": total}


def verify_files(path, key):
    """Relit toute l'archive (déchiffrement, décompression, structure tar) et compte les fichiers."""
    import io

    class _Stream(io.RawIOBase):
        def __init__(self, gen):
            self.gen, self.buf = gen, b""

        def readable(self):
            return True

        def readinto(self, b):
            while not self.buf:
                try:
                    self.buf = next(self.gen)
                except StopIteration:
                    return 0
            n = min(len(b), len(self.buf))
            b[:n], self.buf = self.buf[:n], self.buf[n:]
            return n

    count = 0
    with tarfile.open(fileobj=io.BufferedReader(_Stream(decompressed(path, key))), mode="r|") as tar:
        for member in tar:
            if member.name.startswith("/") or ".." in member.name.split("/"):
                raise BackupError(f"Chemin suspect dans l'archive : {member.name[:80]}")
            count += 1
    return {"files": count}


# ------------------------------------------------------------------ gestionnaire
def _remove(path):
    for p in (path, path + ".sha256"):
        try:
            os.remove(p)
        except OSError:
            pass


class Manager:
    """Sauvegardes d'un service dans un dossier dédié (volume), avec état, rétention et copie indépendante."""

    def __init__(self, directory, service, key=None, retention_days=14, keep_min=7, remote=None, on_failure=None):
        self.dir, self.service = directory, re.sub(r"[^a-z0-9_-]", "", service.lower())[:30] or "cons"
        self.key = key if key is not None else load_key()
        self.retention_days, self.keep_min = int(retention_days), int(keep_min)
        self.remote, self.on_failure = remote or {}, on_failure
        try:
            os.makedirs(self.dir, exist_ok=True)
        except OSError:  # consultation depuis un conteneur en lecture seule
            pass

    # -- état
    def _status_path(self):
        return os.path.join(self.dir, STATUS_FILE)

    def status(self):
        try:
            with open(self._status_path()) as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return {"history": []}

    def _log(self, entry):
        st = self.status()
        st["history"] = ([entry] + st.get("history", []))[:100]
        st.setdefault("last", {})[entry["action"] + ":" + entry.get("kind", "")] = entry
        tmp = self._status_path() + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(st, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, self._status_path())
        if entry["status"] != "ok" and self.on_failure:
            try:
                self.on_failure(entry)
            except Exception:
                pass
        return entry

    def path(self, name):
        if not NAME_RE.match(name or ""):
            raise BackupError("Nom d'archive invalide.")
        full = os.path.join(self.dir, name)
        if not os.path.isfile(full):
            raise BackupError("Archive introuvable.")
        return full

    def listing(self):
        out = []
        if not os.path.isdir(self.dir):
            return out
        for name in sorted(os.listdir(self.dir), reverse=True):
            if NAME_RE.match(name):
                full = os.path.join(self.dir, name)
                out.append({"name": name, "kind": name.rsplit(".", 2)[1], "size": os.path.getsize(full),
                            "created_at": datetime.fromtimestamp(os.path.getmtime(full), timezone.utc)
                            .replace(tzinfo=None).isoformat(timespec="seconds")})
        return out

    def last_success(self, action="backup", kind="sql"):
        return next((h for h in self.status().get("history", [])
                     if h["action"] == action and h.get("kind") == kind and h["status"] == "ok"), None)

    def due(self, every_hours=24, action="backup", kind="sql"):
        last = self.last_success(action, kind)
        if not last:
            return True
        return utcnow() - datetime.fromisoformat(last["at"]) >= timedelta(hours=every_hours) - timedelta(minutes=5)

    # -- opérations
    def backup_postgres(self, dsn, label="db"):
        return self._run("sql", label, lambda out: dump_postgres(dsn, out, self.key) or {},
                         lambda out: {"plain_bytes": verify_sql(out, self.key)})

    def backup_files(self, source, label="files", max_bytes=None):
        return self._run("files", label, lambda out: dump_files(source, out, self.key, max_bytes),
                         lambda out: verify_files(out, self.key))

    def _run(self, kind, label, produce, check):
        label = re.sub(r"[^a-z0-9_-]", "", label.lower())[:40] or kind
        name = f"{label}-{utcnow().strftime('%Y%m%d-%H%M%S')}.{kind}.cbk"
        out = os.path.join(self.dir, name)
        started = time.time()
        entry = {"action": "backup", "kind": kind, "label": label, "name": name, "at": utcnow().isoformat()}
        try:
            info = produce(out) or {}
            digest = sha256_file(out)
            with open(out + ".sha256", "w") as fh:
                fh.write(f"{digest}  {name}\n")
            info.update(check(out) or {})
            info["sha256"] = digest
            info["size"] = os.path.getsize(out)
            info["replica"] = self._replicate(out, name)
            entry.update(status="ok", **info)
        except Exception as exc:
            _remove(out)
            entry.update(status="failed", error=str(exc)[:300])
        entry["seconds"] = round(time.time() - started, 1)
        self.prune()
        return self._log(entry)

    def verify(self, name):
        full = self.path(name)
        entry = {"action": "verify", "kind": name.rsplit(".", 2)[1], "name": name, "at": utcnow().isoformat()}
        try:
            with open(full + ".sha256") as fh:
                expected = fh.read().split()[0]
            if sha256_file(full) != expected:
                raise BackupError("Empreinte SHA-256 différente : archive altérée.")
            info = verify_sql(full, self.key) if entry["kind"] == "sql" else verify_files(full, self.key)
            entry.update(status="ok", **(info if isinstance(info, dict) else {"plain_bytes": info}))
        except (OSError, IndexError, BackupError) as exc:
            entry.update(status="failed", error=str(exc)[:300])
        return self._log(entry)

    def restore_test(self, dsn, name=None, label=None):
        """Restaure la dernière archive SQL (ou `name`) dans une base temporaire puis la supprime."""
        if name is None:
            names = [b["name"] for b in self.listing() if b["kind"] == "sql"
                     and (label is None or b["name"].startswith(label + "-"))]
            if not names:
                return self._log({"action": "restore_test", "kind": "sql", "at": utcnow().isoformat(),
                                  "status": "failed", "error": "Aucune sauvegarde à restaurer."})
            name = names[0]
        entry = {"action": "restore_test", "kind": "sql", "name": name, "at": utcnow().isoformat()}
        try:
            entry.update(status="ok", **restore_test(self.path(name), dsn, self.key))
        except Exception as exc:
            entry.update(status="failed", error=str(exc)[:300])
        return self._log(entry)

    def prune(self):
        """Rétention : supprime les archives plus anciennes que `retention_days`, en gardant toujours les
        `keep_min` plus récentes de chaque type et étiquette."""
        limit = utcnow() - timedelta(days=self.retention_days)
        groups = {}
        for b in self.listing():
            groups.setdefault(b["name"].split("-", 1)[0] + b["kind"], []).append(b)
        removed = 0
        for items in groups.values():
            for b in items[self.keep_min:]:
                if datetime.fromisoformat(b["created_at"]) < limit:
                    _remove(os.path.join(self.dir, b["name"]))
                    removed += 1
        return removed

    def _replicate(self, path, name):
        r = self.remote
        if not (r.get("endpoint") and r.get("bucket")):
            return ""
        import boto3
        client = boto3.client("s3", endpoint_url=r["endpoint"], aws_access_key_id=r.get("access_key"),
                              aws_secret_access_key=r.get("secret_key"), region_name=r.get("region") or "us-east-1")
        key = f"{self.service}/{name}"
        client.upload_file(path, r["bucket"], key)
        client.upload_file(path + ".sha256", r["bucket"], key + ".sha256")
        return f"{r['bucket']}/{key}"


def remote_from_env(prefix="BACKUP_REMOTE_"):
    return {"endpoint": os.getenv(prefix + "ENDPOINT", ""), "bucket": os.getenv(prefix + "BUCKET", ""),
            "access_key": os.getenv(prefix + "ACCESS_KEY", ""), "secret_key": os.getenv(prefix + "SECRET_KEY", ""),
            "region": os.getenv(prefix + "REGION", "")}


def from_env(service, directory=None, on_failure=None):
    return Manager(directory or os.getenv("BACKUP_DIR", "/backups"), service,
                   retention_days=int(os.getenv("BACKUP_RETENTION_DAYS", "14")),
                   keep_min=int(os.getenv("BACKUP_KEEP_MIN", "7")), remote=remote_from_env(), on_failure=on_failure)
