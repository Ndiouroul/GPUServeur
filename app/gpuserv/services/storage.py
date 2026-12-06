"""Stockage des fichiers (README §5.3, §13) : modèles, datasets, checkpoints, évaluations, exports, sauvegardes.

Deux backends :
- ``local`` : dossier STORAGE_PATH/objects (développement, ou volume persistant) ;
- ``s3`` : SeaweedFS via son API compatible S3 (STORAGE_BACKEND=s3), transferts multipart en flux.
La base ne conserve que les clés, tailles et empreintes. Les fichiers volumineux ne passent jamais en mémoire.

Organisation logique des clés (§13) : base_models/, trained_models/<app>/, adapters/, datasets/<app>/,
checkpoints/, evaluations/, exports/, logs/, backups/.
"""
import hashlib
import os
import shutil

from flask import current_app

from ..utils import DomainError

CHUNK = 8 * 1024 * 1024
ROOTS = ("base_models", "trained_models", "adapters", "datasets", "checkpoints", "evaluations", "exports", "logs",
         "backups", "uploads", "tmp")


def backend():
    return os.getenv("STORAGE_BACKEND", "local")


def _s3():
    import boto3
    from botocore.config import Config as BotoConfig
    return boto3.client("s3", endpoint_url=os.getenv("SEAWEED_ENDPOINT"),
                        aws_access_key_id=os.getenv("SEAWEED_ACCESS_KEY"),
                        aws_secret_access_key=os.getenv("SEAWEED_SECRET_KEY"),
                        region_name=os.getenv("SEAWEED_REGION", "us-east-1"),
                        config=BotoConfig(retries={"max_attempts": 5, "mode": "standard"}))


def bucket():
    return os.getenv("SEAWEED_BUCKET", "ygpu-files")


def clean_key(key):
    """Clé relative sûre, sous l'une des racines connues : pas de remontée, d'octet nul ni de séparateur Windows."""
    key = (key or "").strip().strip("/")
    parts = key.split("/")
    if (not key or ".." in parts or "." in parts or "" in parts or "\x00" in key or "\\" in key or len(key) > 600
            or parts[0] not in ROOTS):
        raise DomainError("Chemin de stockage invalide.")
    return key


def _root():
    root = os.path.join(current_app.config["STORAGE_PATH"], "objects")
    os.makedirs(root, exist_ok=True)
    return os.path.realpath(root)


def local_path(key):
    root = _root()
    path = os.path.realpath(os.path.join(root, clean_key(key)))
    if os.path.commonpath([root, path]) != root:
        raise DomainError("Chemin de stockage invalide.")
    return path


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def put_file(key, src_path):
    """Copie un fichier local vers le stockage ; renvoie {key, size, sha256}."""
    key = clean_key(key)
    digest, size = sha256_file(src_path), os.path.getsize(src_path)
    if backend() == "s3":
        _s3().upload_file(src_path, bucket(), key)
    else:
        dst = local_path(key)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        tmp = dst + ".part"
        shutil.copyfile(src_path, tmp)
        os.replace(tmp, dst)
    return {"key": key, "size": size, "sha256": digest}


def put_bytes(key, data):
    key = clean_key(key)
    if backend() == "s3":
        _s3().put_object(Bucket=bucket(), Key=key, Body=data)
    else:
        dst = local_path(key)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst + ".part", "wb") as fh:
            fh.write(data)
        os.replace(dst + ".part", dst)
    return {"key": key, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def get_file(key, dst_path):
    key = clean_key(key)
    os.makedirs(os.path.dirname(dst_path) or ".", exist_ok=True)
    if backend() == "s3":
        _s3().download_file(bucket(), key, dst_path + ".part")
    else:
        shutil.copyfile(local_path(key), dst_path + ".part")
    os.replace(dst_path + ".part", dst_path)
    return dst_path


def get_bytes(key, limit=64 * 1024 * 1024):
    key = clean_key(key)
    if backend() == "s3":
        obj = _s3().get_object(Bucket=bucket(), Key=key)
        if obj.get("ContentLength", 0) > limit:
            raise DomainError("Fichier trop volumineux pour être lu en mémoire.")
        return obj["Body"].read()
    path = local_path(key)
    if os.path.getsize(path) > limit:
        raise DomainError("Fichier trop volumineux pour être lu en mémoire.")
    with open(path, "rb") as fh:
        return fh.read()


def open_stream(key):
    """Itérateur d'octets (téléchargement par l'API), sans charger le fichier en mémoire."""
    key = clean_key(key)
    if backend() == "s3":
        body = _s3().get_object(Bucket=bucket(), Key=key)["Body"]
        return body.iter_chunks(CHUNK)
    path = local_path(key)

    def gen():
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(CHUNK), b""):
                yield chunk
    return gen()


def exists(key):
    key = clean_key(key)
    if backend() == "s3":
        try:
            _s3().head_object(Bucket=bucket(), Key=key)
            return True
        except Exception:
            return False
    return os.path.isfile(local_path(key))


def size(key):
    key = clean_key(key)
    if backend() == "s3":
        return int(_s3().head_object(Bucket=bucket(), Key=key)["ContentLength"])
    return os.path.getsize(local_path(key))


def list_prefix(prefix):
    prefix = clean_key(prefix)
    out = []
    if backend() == "s3":
        paginator = _s3().get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket(), Prefix=prefix + "/"):
            out += [{"key": o["Key"], "size": o["Size"]} for o in page.get("Contents", [])]
        return out
    base = local_path(prefix)
    root = _root()
    for dirpath, _dirs, files in os.walk(base):
        for name in files:
            if name.endswith(".part"):
                continue
            full = os.path.join(dirpath, name)
            out.append({"key": os.path.relpath(full, root).replace(os.sep, "/"), "size": os.path.getsize(full)})
    return sorted(out, key=lambda o: o["key"])


def delete(key):
    key = clean_key(key)
    if backend() == "s3":
        _s3().delete_object(Bucket=bucket(), Key=key)
        return True
    path = local_path(key)
    if os.path.isfile(path):
        os.remove(path)
        return True
    return False


def delete_prefix(prefix):
    n = 0
    for o in list_prefix(prefix):
        n += bool(delete(o["key"]))
    return n


def usage():
    """Espace libre du volume local (le stockage objet distant est supervisé par SeaweedFS)."""
    try:
        st = shutil.disk_usage(_root())
        return {"free_mb": st.free // 1048576, "total_mb": st.total // 1048576}
    except OSError:
        return {}


def scratch_dir(*parts):
    """Dossier de travail local (téléchargements, préparation, entraînement)."""
    path = os.path.join(current_app.config["STORAGE_PATH"], "work", *parts)
    os.makedirs(path, exist_ok=True)
    return path
