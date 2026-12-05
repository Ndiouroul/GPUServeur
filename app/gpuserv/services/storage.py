"""Stockage des fichiers (images, factures, QR codes, archives).

Deux backends :
- `local` (par défaut) : dossier STORAGE_PATH/uploads ;
- `s3` : SeaweedFS via son API compatible S3 (STORAGE_BACKEND=s3, nécessite boto3).
La base de données ne conserve que les clés des fichiers.
"""
import io
import mimetypes
import os

from flask import current_app
from werkzeug.utils import secure_filename

from ..utils import DomainError, new_id

SIGNATURES = {
    "png": [b"\x89PNG\r\n\x1a\n"],
    "jpg": [b"\xff\xd8\xff"],
    "jpeg": [b"\xff\xd8\xff"],
    "gif": [b"GIF87a", b"GIF89a"],
    "webp": [b"RIFF"],
    "pdf": [b"%PDF"],
}
IMAGE_EXT = {"png", "jpg", "jpeg", "gif", "webp"}
DOC_EXT = IMAGE_EXT | {"pdf"}


def _backend():
    return os.getenv("STORAGE_BACKEND", "local")


def _local_root():
    root = os.path.join(current_app.config["STORAGE_PATH"], "uploads")
    os.makedirs(root, exist_ok=True)
    return root


def _s3():
    import boto3  # importé à la demande
    return boto3.client("s3", endpoint_url=os.getenv("SEAWEED_ENDPOINT"),
                        aws_access_key_id=os.getenv("SEAWEED_ACCESS_KEY"),
                        aws_secret_access_key=os.getenv("SEAWEED_SECRET_KEY"),
                        region_name=os.getenv("SEAWEED_REGION", "us-east-1"))


def _bucket():
    return os.getenv("SEAWEED_BUCKET", "gpuserv-files")


def put_bytes(key, data, content_type=None):
    key = key.strip("/")
    if ".." in key.split("/"):
        raise DomainError("Chemin de fichier invalide.")
    if _backend() == "s3":
        _s3().put_object(Bucket=_bucket(), Key=key, Body=data,
                         ContentType=content_type or mimetypes.guess_type(key)[0] or "application/octet-stream")
    else:
        path = os.path.join(_local_root(), key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
    return key


def get_bytes(key):
    key = (key or "").strip("/")
    if not key or ".." in key.split("/"):
        return None
    if _backend() == "s3":
        try:
            return _s3().get_object(Bucket=_bucket(), Key=key)["Body"].read()
        except Exception:
            return None
    path = os.path.join(_local_root(), key)
    if not os.path.isfile(path):
        return None
    with open(path, "rb") as fh:
        return fh.read()


def save_upload(file_storage, folder, allowed=IMAGE_EXT, max_mb=8):
    """Valide (extension + signature binaire + taille) puis enregistre un fichier envoyé."""
    if not file_storage or not getattr(file_storage, "filename", ""):
        return None
    name = secure_filename(file_storage.filename)
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in allowed:
        raise DomainError(f"Format non supporté ({', '.join(sorted(allowed))}).")
    data = file_storage.read()
    if len(data) > max_mb * 1024 * 1024:
        raise DomainError(f"Fichier trop volumineux (max {max_mb} Mo).")
    if not any(data.startswith(sig) for sig in SIGNATURES[ext]):
        raise DomainError("Le contenu du fichier ne correspond pas à son extension.")
    if ext == "webp" and data[8:12] != b"WEBP":
        raise DomainError("Le contenu du fichier ne correspond pas à son extension.")
    key = f"{folder.strip('/')}/{new_id('f_')}.{ext}"
    return put_bytes(key, data)


def open_stream(key):
    data = get_bytes(key)
    return (io.BytesIO(data), mimetypes.guess_type(key)[0] or "application/octet-stream") if data is not None else (None, None)
