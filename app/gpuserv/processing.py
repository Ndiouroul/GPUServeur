"""Conteneur Processing (README §8) : exécute les tâches lourdes indépendamment de Flask.

Usage : python -m gpuserv.processing [--light]
- capacités « light » (téléchargements, préparation de datasets, exports safetensors) toujours disponibles ;
- capacité « torch » (entraînement, évaluation, conversion GGUF) si PyTorch et Transformers sont installés.
La progression est écrite en base : l'entraînement continue même si l'administrateur ferme son navigateur.
"""
import logging
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time

from . import create_app
from .db import Session
from .models import DatasetVersion, Evaluation, Export, ModelEntry, ModelVersion, TrainingJob
from .services import datasets, hf, library, ratelimit, resources, storage, tasks, training
from .services.common import event
from .utils import DomainError, utcnow

log = logging.getLogger("gpuserv.processing")
_running = True


def _stop(*_):
    global _running
    _running = False


def capabilities(light_only=False):
    caps = ["light"]
    if not light_only:
        try:
            import torch  # noqa: F401
            import transformers  # noqa: F401
            caps.append("torch")
        except ImportError:
            pass
    return caps


# =========================================================================== gestionnaires
def h_download_model(t, work):
    m = Session.get(ModelEntry, t.ref_id)
    v = Session.get(ModelVersion, t.params["version_id"])
    files = hf.select_files(hf.tree(m.hf_repo, m.revision), t.params.get("patterns"))
    if not files:
        raise DomainError("Aucun fichier ne correspond aux motifs demandés.")
    total = sum(f["size"] for f in files)
    free = storage.usage().get("free_mb")
    if free is not None and total / 1048576 > free * 0.95 and storage.backend() == "local":
        raise DomainError(f"Espace disque insuffisant ({total // 1048576} Mo requis, {free} Mo libres).")
    done, out = 0, []
    for f in files:
        path = hf.check_path(f["path"])
        local = os.path.join(work, path)
        base = done

        state = {"next": 0}

        def cb(n, _total, base=base, state=state):
            if n >= state["next"]:
                state["next"] = n + 64 * 1048576
                if tasks.progress(t, (base + n) / max(1, total), f"{path} : {(base + n) // 1048576} Mo"):
                    raise DomainError("Téléchargement annulé.")
        size, digest = hf.download(m.hf_repo, m.revision, path, local, progress=cb)
        if f.get("sha256") and f["sha256"] != digest:
            raise DomainError(f"Empreinte incorrecte pour {path} : fichier corrompu.")
        meta = storage.put_file(f"{v.storage_prefix}/{path}", local)
        os.remove(local)
        out.append({"name": path, "key": meta["key"], "size": size, "sha256": digest, "role": library.role_of(path)})
        done += size
    v.files, v.size_bytes, v.status = out, done, "ready"
    m.status = "ready"
    if not m.info or not m.info.get("formats"):
        try:
            library.refresh_info(m)
        except DomainError:
            pass
    event("library", f"{m.name} v{v.number} téléchargé ({done // 1048576} Mo)", ref_type="model", ref_id=m.id)
    return {"files": len(out), "bytes": done}


def h_import_hf_dataset(t, work):
    v = Session.get(DatasetVersion, t.ref_id)
    v.status = "processing"
    Session.commit()
    p = t.params
    local = os.path.join(work, f"raw.{v.format}")
    hf.download(p["repo"], p.get("revision") or "main", p["path"], local, kind="datasets")
    meta = storage.put_file(f"{v.prepared_prefix}/raw.{v.format}", local)
    v.raw_key, v.raw_sha256 = meta["key"], meta["sha256"]
    Session.commit()
    return h_prepare_dataset(t, work)


def h_prepare_dataset(t, work):
    v = Session.get(DatasetVersion, t.ref_id)
    v.status = "processing"
    Session.commit()
    datasets.prepare(v, on_progress=lambda n: tasks.progress(t, None, f"{n} lignes vérifiées"))
    return {"valid": v.stats.get("valid"), "invalid": v.stats.get("invalid")}


def h_train(t, work):
    from .trainer import hf as trainer
    j = Session.get(TrainingJob, t.ref_id)
    if j.status == "cancelled":
        return {"cancelled": True}
    j.status = "running"
    Session.commit()
    v = trainer.train(j, t, work)
    if v is None:
        training.on_failed(j, "Annulé par l'administrateur.", cancelled=True)
        t.status = "cancelled"
        return {"cancelled": True}
    return {"version_id": v.id}


def h_evaluate(t, work):
    from .trainer import hf as trainer
    e = Session.get(Evaluation, t.ref_id)
    e.status = "running"
    Session.commit()
    return trainer.evaluate(e, t, work)


def h_export(t, work):
    """Paquet destiné à l'application : fichiers + manifeste d'empreintes ; GGUF converti si demandé (§7.6)."""
    from flask import current_app
    x = Session.get(Export, t.ref_id)
    v = Session.get(ModelVersion, x.version_id)
    m = Session.get(ModelEntry, v.model_id)
    x.status = "running"
    Session.commit()
    files = []
    if x.format == "gguf" and not library.file_of(v, "gguf"):
        cmd = current_app.config.get("GGUF_CONVERT_CMD")
        if not cmd:
            raise DomainError("GGUF_CONVERT_CMD n'est pas configuré : conversion GGUF impossible.")
        from .trainer.hf import materialize
        src = materialize(v, os.path.join(work, "src"))
        out = os.path.join(work, f"{m.slug}-v{v.number}-{x.quantization or 'f16'}.gguf")
        args = [part.format(src=src, out=out, outtype=x.quantization or "f16") for part in shlex.split(cmd)]
        tasks.progress(t, 0.2, "Conversion GGUF")
        proc = subprocess.run(args, capture_output=True, text=True, timeout=6 * 3600)
        if proc.returncode != 0 or not os.path.exists(out):
            raise DomainError("Conversion GGUF en échec : " + (proc.stderr or proc.stdout)[-800:])
        meta = storage.put_file(f"{x.package_prefix}/{os.path.basename(out)}", out)
        gguf = {"name": os.path.basename(out), "key": meta["key"], "size": meta["size"], "sha256": meta["sha256"],
                "role": "gguf"}
        files.append(gguf)
        # La version devient servable par RustingStrata (instance de conversation de l'application).
        v.files = list(v.files or []) + [gguf]
        keep = [f for f in v.files if f["role"] in ("tokenizer", "config", "mmproj")]
    else:
        keep = [f for f in v.files if x.format != "gguf" or f["role"] in ("gguf", "mmproj", "tokenizer", "config")]
    for i, f in enumerate(keep):
        local = os.path.join(work, "copy", f["name"])
        storage.get_file(f["key"], local)
        meta = storage.put_file(f"{x.package_prefix}/{f['name']}", local)
        if meta["sha256"] != f["sha256"]:
            raise DomainError(f"Empreinte modifiée pendant la copie : {f['name']}")
        os.remove(local)
        files.append({"name": f["name"], "key": meta["key"], "size": meta["size"], "sha256": meta["sha256"],
                      "role": f["role"]})
        tasks.progress(t, 0.5 + 0.5 * (i + 1) / max(1, len(keep)), f"Copie {f['name']}")
    x.manifest = {"model": m.name, "slug": m.slug, "version": v.number, "app": x.app_code, "format": x.format,
                  "quantization": x.quantization, "architecture": m.architecture, "params_b": m.params_b,
                  "training_job_id": v.training_job_id, "dataset_version_id": v.dataset_version_id,
                  "metrics": {k: v.metrics.get(k) for k in ("eval_loss", "functional_pass_rate", "verdict")
                              if k in (v.metrics or {})},
                  "files": [{"name": f["name"], "size": f["size"], "sha256": f["sha256"], "role": f["role"]}
                            for f in files], "created_at": utcnow().isoformat(timespec="seconds") + "Z"}
    x.status = "ready"
    event("exports", f"Export {m.slug} v{v.number} prêt pour {x.app_code}", ref_type="export", ref_id=x.id)
    return {"files": len(files)}


HANDLERS = {"download_model": h_download_model, "import_hf_dataset": h_import_hf_dataset,
            "prepare_dataset": h_prepare_dataset, "train": h_train, "evaluate": h_evaluate, "export": h_export}


def _on_failure(t, error):
    """Répercute l'échec sur l'objet concerné (modèle, dataset, entraînement, évaluation, export)."""
    if t.kind == "download_model":
        m = Session.get(ModelEntry, t.ref_id)
        v = Session.get(ModelVersion, (t.params or {}).get("version_id") or "")
        if v:
            v.status = "failed"
        if m and m.status == "downloading":
            m.status = "failed" if not library.latest_ready(m) else "ready"
    elif t.kind in ("prepare_dataset", "import_hf_dataset"):
        v = Session.get(DatasetVersion, t.ref_id)
        if v and v.status != "invalid":
            v.status = "failed"
            v.issues = (v.issues or []) + [{"row": 0, "issue": str(error)[:300]}]
    elif t.kind == "train":
        j = Session.get(TrainingJob, t.ref_id)
        if j and j.status not in ("completed", "cancelled"):
            training.on_failed(j, error)
    elif t.kind == "evaluate":
        e = Session.get(Evaluation, t.ref_id)
        if e:
            e.status, e.error, e.finished_at = "failed", str(error)[:4000], utcnow()
    elif t.kind == "export":
        x = Session.get(Export, t.ref_id)
        if x:
            x.status, x.error = "failed", str(error)[:4000]


def run_task(t):
    work = storage.scratch_dir("tasks", t.id)
    try:
        result = HANDLERS[t.kind](t, work)
        if t.status == "running":
            tasks.finish(t, result if isinstance(result, dict) else {})
        Session.commit()
        return True
    except Exception as exc:  # toute erreur est enregistrée (§15.1), jamais silencieuse
        Session.rollback()
        log.exception("Tâche %s (%s) en échec", t.id, t.kind)
        t = Session.get(type(t), t.id)
        tasks.fail(t, f"{type(exc).__name__}: {exc}")
        _on_failure(t, f"{type(exc).__name__}: {exc}")
        Session.commit()
        return False
    finally:
        shutil.rmtree(work, ignore_errors=True)


def loop(app, caps, name, once=False):
    last_sample = 0
    while _running:
        with app.app_context():
            try:
                resources.heartbeat(name, "processing", caps, {"pid": os.getpid()})
                if "torch" in caps and time.time() - last_sample > 60:
                    resources.sample("processing")
                    last_sample = time.time()
                Session.commit()
                t = tasks.claim(name, caps)
                if t is not None:
                    run_task(t)
                    if once:
                        return
                    continue
                if once:
                    return
            except Exception:
                Session.rollback()
                log.exception("Erreur de la boucle Processing")
            finally:
                Session.remove()
            ratelimit.wait(f"tasks:{caps[-1]}", 5)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    caps = capabilities("--light" in sys.argv)
    app = create_app(AUTO_MIGRATE=False)
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    name = resources.worker_name("processing")
    log.info("Processing démarré (%s), capacités : %s", name, ", ".join(caps))
    loop(app, caps, name)


if __name__ == "__main__":
    main()
