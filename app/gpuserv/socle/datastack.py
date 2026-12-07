"""Pile de données Cons à l'initialisation (bootstrap) : SeaweedFS pour les fichiers, ArangoDB pour les relations.

- `migrate_local_files` : reprise idempotente des fichiers d'un ancien stockage local vers le bucket SeaweedFS (même
  clé, aucun écrasement d'un objet existant ; l'original local est conservé jusqu'à suppression manuelle).
- `wait_arango` : attend ArangoDB et crée la base du projet.
"""
import logging
import mimetypes
import os
import time

log = logging.getLogger("cons.datastack")


def migrate_local_files(local_root, client, bucket):
    """Copie les fichiers de `local_root` absents du bucket. Renvoie (copiés, déjà présents)."""
    if not local_root or not os.path.isdir(local_root):
        return 0, 0
    copied = present = 0
    real_root = os.path.realpath(local_root)
    for folder, _, files in os.walk(real_root):
        for name in files:
            full = os.path.join(folder, name)
            if os.path.islink(full) or not os.path.realpath(full).startswith(real_root + os.sep):
                continue
            key = os.path.relpath(full, real_root).replace(os.sep, "/")
            try:
                client.head_object(Bucket=bucket, Key=key)
                present += 1
                continue
            except Exception:  # absent du bucket (404) : on le copie
                pass
            ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
            with open(full, "rb") as fh:
                client.put_object(Bucket=bucket, Key=key, Body=fh, ContentType=ctype)
            copied += 1
    if copied:
        log.info("SeaweedFS : %s fichier(s) local(aux) repris dans %s (%s déjà présents)", copied, bucket, present)
    return copied, present


def wait_arango(attempts=30, delay=2):
    """Connexion à ArangoDB (création de la base du projet). Faux si injoignable après `attempts` essais."""
    from . import graph
    if not graph.enabled():
        return True
    for i in range(attempts):
        try:
            graph._state["db"] = None
            db = graph.connect()
            db.collections()
            log.info("ArangoDB : base %s prête", db.name)
            return True
        except Exception as exc:
            if i == attempts - 1:
                log.error("ArangoDB injoignable : %s", exc)
            time.sleep(delay)
    return False
