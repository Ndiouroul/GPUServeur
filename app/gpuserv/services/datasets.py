"""Gestion des datasets (README §7.2 ; readme_cons §11.3) : import (ordinateur ou Hugging Face), catégorisation,
vérification des formats, nettoyage, normalisation, détection des données incorrectes, séparation
entraînement / validation / test et versions. Chaque entraînement référence une version précise.

Format normalisé (JSONL, une ligne par exemple) : {"messages": [{"role", "content"}...], "images": [...]?,
"expect": [...]?} — ``expect`` (facultatif) définit un test fonctionnel : mots attendus dans la réponse.
Formats acceptés : JSONL, JSON (liste), CSV, Parquet ; archive ZIP (data.* + images/) pour le multimodal.
"""
import csv
import hashlib
import io
import json
import os
import random
import re
import zipfile

from sqlalchemy import func, select

from ..db import Session
from ..models import ClientApp, Dataset, DatasetVersion, TrainingJob
from ..utils import Conflict, DomainError, NotFound, slugify, utcnow
from . import hf, settings, storage, tasks
from .common import audit

KINDS = {"conversation": "Conversations textuelles", "qa": "Questions / réponses", "instruction": "Instructions",
         "dialogue": "Dialogues structurés", "image_caption": "Images avec descriptions",
         "image_annotation": "Images avec annotations", "multimodal": "Données multimodales"}
MULTIMODAL = {"image_caption", "image_annotation", "multimodal"}
FORMATS = ("jsonl", "json", "csv", "parquet", "zip")
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
ROLE_MAP = {"human": "user", "user": "user", "gpt": "assistant", "assistant": "assistant", "bot": "assistant",
            "model": "assistant", "system": "system"}


def get(dataset_id):
    d = Session.get(Dataset, dataset_id or "")
    if not d:
        raise NotFound("Dataset introuvable.")
    return d


def get_version(version_id):
    v = Session.get(DatasetVersion, version_id or "")
    if not v:
        raise NotFound("Version de dataset introuvable.")
    return v


def all_datasets(app_code=None):
    q = select(Dataset)
    if app_code:
        q = q.where(Dataset.app_code == app_code)
    return Session.scalars(q.order_by(Dataset.app_code, Dataset.name)).all()


def versions(d):
    return Session.scalars(select(DatasetVersion).where(DatasetVersion.dataset_id == d.id)
                           .order_by(DatasetVersion.number.desc())).all()


def ready_versions(app_code=None):
    q = select(DatasetVersion).join(Dataset, Dataset.id == DatasetVersion.dataset_id).where(
        DatasetVersion.status == "ready")
    if app_code:
        q = q.where(Dataset.app_code == app_code)
    return Session.scalars(q.order_by(DatasetVersion.created_at.desc())).all()


def create(form):
    name = (form.get("name") or "").strip()[:120]
    if len(name) < 3:
        raise DomainError("Nom du dataset requis.")
    kind = form.get("kind") if form.get("kind") in KINDS else None
    if not kind:
        raise DomainError("Type de données invalide.")
    app_code = form.get("app_code") or None
    if app_code and not Session.scalar(select(ClientApp.id).where(ClientApp.code == app_code)):
        raise DomainError("Application inconnue.")
    slug, n = slugify(f"{app_code or 'commun'}-{name}")[:70], 2
    while Session.scalar(select(Dataset.id).where(Dataset.slug == slug)):
        slug, n = f"{slugify(f'{app_code or 'commun'}-{name}')[:66]}-{n}", n + 1
    d = Dataset(slug=slug, name=name, kind=kind, app_code=app_code, description=(form.get("description") or "")[:4000])
    Session.add(d)
    Session.flush()
    audit("dataset.created", "dataset", d.id, kind=kind, app=app_code)
    return d


def _prefix(d, number):
    return f"datasets/{d.app_code or 'commun'}/{d.slug}/v{number}"


def _split(form):
    raw = form.get("split")
    if not raw:
        return settings.section("training")["default_split"]
    try:
        parts = [float(x) for x in str(raw).replace(";", ",").split(",")]
    except ValueError:
        raise DomainError("Répartition invalide (ex. 0.9,0.05,0.05).")
    if len(parts) != 3 or any(p < 0 for p in parts) or abs(sum(parts) - 1) > 0.001 or parts[0] <= 0:
        raise DomainError("Répartition : trois valeurs positives de somme 1.")
    return parts


def _new_version(d, **kw):
    number = (Session.scalar(select(func.max(DatasetVersion.number)).where(DatasetVersion.dataset_id == d.id)) or 0) + 1
    v = DatasetVersion(dataset_id=d.id, number=number, **kw)
    Session.add(v)
    Session.flush()
    v.prepared_prefix = _prefix(d, number)
    return v


def upload(d, file_storage, form):
    """Import depuis l'ordinateur de l'administrateur : fichier copié tel quel, puis préparé par Processing."""
    if not file_storage or not file_storage.filename:
        raise DomainError("Fichier requis.")
    name = re.sub(r"[^\w.-]", "_", file_storage.filename)[-120:]
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in FORMATS:
        raise DomainError("Formats acceptés : JSONL, JSON, CSV, Parquet, ZIP.")
    if ext == "zip" and d.kind not in MULTIMODAL:
        raise DomainError("Une archive ZIP est réservée aux datasets multimodaux (données + images).")
    tmp = os.path.join(storage.scratch_dir("uploads"), f"{os.urandom(8).hex()}.{ext}")
    file_storage.save(tmp)
    try:
        if os.path.getsize(tmp) == 0:
            raise DomainError("Fichier vide.")
        v = _new_version(d, source="upload", filename=name, format=ext, split_ratio={"ratio": _split(form)},
                         options=_options(form), status="queued")
        meta = storage.put_file(f"{v.prepared_prefix}/raw.{ext}", tmp)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    v.raw_key, v.raw_sha256 = meta["key"], meta["sha256"]
    tasks.create("prepare_dataset", "dataset_version", v.id, {}, priority=4)
    audit("dataset.version_uploaded", "dataset", d.id, version=v.number, size=meta["size"])
    return v


def import_hf(d, form):
    repo = hf.check_repo(form.get("hf_repo"))
    path = hf.check_path((form.get("hf_file") or "").strip())
    ext = path.rsplit(".", 1)[-1].lower()
    if ext not in FORMATS:
        raise DomainError("Fichier attendu : .jsonl, .json, .csv ou .parquet du dépôt.")
    v = _new_version(d, source="huggingface", source_ref=f"{repo}:{path}", filename=path.rsplit("/", 1)[-1],
                     format=ext, split_ratio={"ratio": _split(form)}, options=_options(form), status="queued")
    tasks.create("import_hf_dataset", "dataset_version", v.id, {"repo": repo, "path": path,
                                                                "revision": form.get("revision") or "main"}, priority=4)
    audit("dataset.hf_import", "dataset", d.id, version=v.number, repo=repo)
    return v


def _options(form):
    def num(key, default, lo, hi):
        try:
            return max(lo, min(hi, int(form.get(key) or default)))
        except ValueError:
            raise DomainError(f"{key} invalide.")
    return {"max_chars": num("max_chars", settings.section("training")["max_text_chars"], 200, 200000),
            "min_chars": num("min_chars", 2, 0, 1000), "dedup": form.get("dedup", "1") in ("1", "on", "true"),
            "seed": num("seed", 42, 0, 2 ** 31), "system_prompt": (form.get("system_prompt") or "")[:2000]}


def rebuild(v, form):
    """Nouvelle préparation d'une version (autres options ou autre répartition) → nouvelle version."""
    d = get(v.dataset_id)
    if not v.raw_key:
        raise DomainError("Fichier source absent.")
    nv = _new_version(d, source=v.source, source_ref=v.source_ref, filename=v.filename, format=v.format,
                      raw_key=v.raw_key, raw_sha256=v.raw_sha256, split_ratio={"ratio": _split(form)},
                      options=_options(form), status="queued")
    tasks.create("prepare_dataset", "dataset_version", nv.id, {}, priority=4)
    return nv


def delete_version(v):
    if Session.scalar(select(TrainingJob.id).where(TrainingJob.dataset_version_id == v.id)):
        raise Conflict("Version utilisée par un entraînement : elle est conservée pour la traçabilité.")
    storage.delete_prefix(v.prepared_prefix) if v.prepared_prefix else None
    Session.delete(v)


# =========================================================================== préparation (Processing)
def _rows(path, fmt, zip_member=None):
    """Itère les enregistrements bruts (dict) d'un fichier."""
    if fmt == "parquet":
        try:
            import pyarrow.parquet as pq
        except ImportError:
            raise DomainError("Lecture Parquet indisponible (pyarrow manquant).")
        table = pq.read_table(path)
        for batch in table.to_batches(10000):
            yield from batch.to_pylist()
        return
    opener = (lambda: io.TextIOWrapper(zip_member, encoding="utf-8")) if zip_member else \
        (lambda: open(path, encoding="utf-8"))
    with opener() as fh:
        if fmt == "jsonl":
            for i, line in enumerate(fh, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except ValueError:
                    yield {"__error__": f"ligne {i} : JSON invalide"}
        elif fmt == "json":
            data = json.load(fh)
            if isinstance(data, dict):
                data = next((v for v in data.values() if isinstance(v, list)), [data])
            yield from data
        elif fmt == "csv":
            yield from csv.DictReader(fh)


def _clean(text, max_chars):
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    text = CONTROL.sub("", text).replace("\r\n", "\n").strip()
    return text if len(text) <= max_chars else None


def normalize(rec, kind, opts):
    """Enregistrement brut → exemple normalisé, ou (None, raison)."""
    if not isinstance(rec, dict):
        return None, "enregistrement non structuré"
    if rec.get("__error__"):
        return None, rec["__error__"]
    mx = int(opts.get("max_chars", 32000))
    msgs = None
    if isinstance(rec.get("messages"), list):
        msgs = [{"role": ROLE_MAP.get(str(m.get("role", "")).lower()), "content": m.get("content")}
                for m in rec["messages"] if isinstance(m, dict)]
    elif isinstance(rec.get("conversations"), list):  # ShareGPT
        msgs = [{"role": ROLE_MAP.get(str(m.get("from", m.get("role", ""))).lower()),
                 "content": m.get("value", m.get("content"))} for m in rec["conversations"] if isinstance(m, dict)]
    elif rec.get("instruction") is not None:  # Alpaca
        prompt = str(rec.get("instruction") or "") + (("\n\n" + str(rec["input"])) if rec.get("input") else "")
        msgs = [{"role": "user", "content": prompt}, {"role": "assistant", "content": rec.get("output")}]
    elif rec.get("question") is not None:
        msgs = [{"role": "user", "content": rec.get("question")}, {"role": "assistant", "content": rec.get("answer")}]
    elif rec.get("prompt") is not None:
        msgs = [{"role": "user", "content": rec.get("prompt")},
                {"role": "assistant", "content": rec.get("response", rec.get("completion"))}]
    elif kind in MULTIMODAL and (rec.get("caption") or rec.get("text") or rec.get("annotations")):
        target = rec.get("caption") or rec.get("text") or json.dumps(rec.get("annotations"), ensure_ascii=False)
        msgs = [{"role": "user", "content": rec.get("prompt") or "Décris cette image."},
                {"role": "assistant", "content": target}]
    if not msgs:
        return None, "structure non reconnue (messages, conversations, instruction/output, question/answer, prompt)"
    out = []
    for m in msgs:
        if m["role"] is None:
            return None, "rôle de message inconnu"
        content = _clean(m["content"], mx)
        if content is None:
            return None, f"texte trop long (> {mx} caractères)"
        if len(content) < int(opts.get("min_chars", 2)):
            return None, "message vide ou trop court"
        out.append({"role": m["role"], "content": content})
    if not any(m["role"] == "assistant" for m in out) or out[-1]["role"] != "assistant":
        return None, "aucune réponse attendue (le dernier message doit être de l'assistant)"
    if opts.get("system_prompt") and out[0]["role"] != "system":
        out.insert(0, {"role": "system", "content": opts["system_prompt"]})
    ex = {"messages": out}
    images = rec.get("images") or ([rec["image"]] if rec.get("image") else [])
    if images:
        if kind not in MULTIMODAL:
            return None, "image dans un dataset textuel"
        ex["images"] = [str(i)[:300] for i in images[:8]]
    elif kind in ("image_caption", "image_annotation"):
        return None, "image manquante"
    if isinstance(rec.get("expect"), list):
        ex["expect"] = [str(x)[:120] for x in rec["expect"][:10] if str(x).strip()]
    return ex, None


def prepare(v, on_progress=None):
    """Vérifie, nettoie, normalise, déduplique et découpe la version ; écrit train/validation/test.jsonl."""
    d = get(v.dataset_id)
    opts = v.options or {}
    work = storage.scratch_dir("datasets", v.id)
    src = os.path.join(work, f"raw.{v.format}")
    storage.get_file(v.raw_key, src)
    if storage.sha256_file(src) != v.raw_sha256:
        raise DomainError("Empreinte du fichier source incorrecte (stockage altéré).")
    max_rows = int(settings.section("training")["max_rows"])
    examples, issues, seen = [], [], set()
    stats = {"rows": 0, "valid": 0, "invalid": 0, "duplicates": 0, "chars": 0, "images": 0, "functional_tests": 0}
    archive = None
    sources = [(src, v.format, None)]
    if v.format == "zip":
        archive = zipfile.ZipFile(src)
        members = [n for n in archive.namelist() if not n.endswith("/")]
        if any(n.startswith("/") or ".." in n.split("/") for n in members):
            raise DomainError("Archive refusée : chemins non sûrs.")
        if sum(i.file_size for i in archive.infolist()) > 20 * 1024 ** 3:
            raise DomainError("Archive trop volumineuse une fois décompressée.")
        data_files = [n for n in members if n.rsplit(".", 1)[-1].lower() in ("jsonl", "json", "csv")
                      and not n.startswith("images/")]
        if not data_files:
            raise DomainError("Archive : fichier de données (data.jsonl, .json ou .csv) introuvable.")
        sources = [(None, n.rsplit(".", 1)[-1].lower(), n) for n in data_files[:5]]
        image_names = {n for n in members if n.startswith("images/")}
    for path, fmt, member in sources:
        handle = archive.open(member) if member else None
        for rec in _rows(path, fmt, handle):
            stats["rows"] += 1
            if stats["rows"] > max_rows:
                issues.append({"row": stats["rows"], "issue": f"limite de {max_rows} lignes atteinte"})
                break
            ex, why = normalize(rec, d.kind, opts)
            if ex and ex.get("images") and archive is not None:
                missing = [i for i in ex["images"] if f"images/{i.split('/')[-1]}" not in image_names]
                if missing:
                    ex, why = None, f"image absente de l'archive : {missing[0][:60]}"
            if ex is None:
                stats["invalid"] += 1
                if len(issues) < 200:
                    issues.append({"row": stats["rows"], "issue": why})
                continue
            digest = hashlib.sha256(json.dumps(ex["messages"], sort_keys=True, ensure_ascii=False).encode()).digest()
            if opts.get("dedup", True) and digest in seen:
                stats["duplicates"] += 1
                continue
            seen.add(digest)
            stats["valid"] += 1
            stats["chars"] += sum(len(m["content"]) for m in ex["messages"])
            stats["images"] += len(ex.get("images") or [])
            stats["functional_tests"] += 1 if ex.get("expect") else 0
            examples.append(ex)
            if on_progress and stats["rows"] % 5000 == 0:
                on_progress(stats["rows"])
    if not examples:
        v.status, v.stats, v.issues = "invalid", stats, issues
        raise DomainError("Aucun exemple exploitable après vérification.")
    ratio = (v.split_ratio or {}).get("ratio") or settings.section("training")["default_split"]
    random.Random(int(opts.get("seed", 42))).shuffle(examples)
    n = len(examples)
    n_val = int(n * ratio[1]) if n >= 20 else 0
    n_test = int(n * ratio[2]) if n >= 20 else 0
    # Les cas de test fonctionnel vont en priorité dans le jeu de test.
    examples.sort(key=lambda e: 0 if e.get("expect") else 1)
    test, rest = examples[:max(n_test, sum(1 for e in examples if e.get("expect")))], examples[max(
        n_test, sum(1 for e in examples if e.get("expect"))):]
    val, train = rest[:n_val], rest[n_val:]
    if not train:
        train, test = test, []
    files = []
    for split, rows in (("train", train), ("validation", val), ("test", test)):
        out = os.path.join(work, f"{split}.jsonl")
        with open(out, "w", encoding="utf-8") as fh:
            for ex in rows:
                fh.write(json.dumps(ex, ensure_ascii=False) + "\n")
        meta = storage.put_file(f"{v.prepared_prefix}/{split}.jsonl", out)
        files.append({"split": split, "rows": len(rows), **meta})
    if archive is not None:
        for name in sorted(image_names)[:200000]:
            with archive.open(name) as fh:
                data = fh.read(50 * 1024 * 1024 + 1)
            if len(data) <= 50 * 1024 * 1024:
                storage.put_bytes(f"{v.prepared_prefix}/images/{name.split('/')[-1]}", data)
        archive.close()
    stats["approx_tokens"] = stats["chars"] // 4  # tokenisation exacte au lancement de l'entraînement
    stats["splits"] = {f["split"]: f["rows"] for f in files}
    stats["files"] = files
    v.stats, v.issues, v.status, v.prepared_at = stats, issues, "ready", utcnow()
    for f in os.listdir(work):
        os.remove(os.path.join(work, f))
    return v


def split_key(v, split):
    return f"{v.prepared_prefix}/{split}.jsonl"
