"""Accès Hugging Face (README §7.1, §7.2 ; readme_cons §11.3) : recherche, fiches, licences, configurations,
arborescences et téléchargement en flux. Aucun contenu utilisateur n'est jamais transmis à Hugging Face.
"""
import fnmatch
import hashlib
import os
import re
from urllib.parse import quote

from flask import current_app

from ..utils import DomainError

REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}/[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")
REV_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
PATH_RE = re.compile(r"^[A-Za-z0-9_.@+=-][A-Za-z0-9_./@+=-]{0,250}$")


def check_repo(repo):
    repo = (repo or "").strip()
    if not REPO_RE.match(repo):
        raise DomainError("Dépôt Hugging Face invalide (format « organisation/nom »).")
    return repo


def check_path(path):
    if not PATH_RE.match(path or "") or ".." in path.split("/"):
        raise DomainError("Chemin de fichier invalide.")
    return path


def _headers():
    h = {"User-Agent": "Y-GPU-Server/1"}
    if current_app.config.get("HF_TOKEN"):
        h["Authorization"] = f"Bearer {current_app.config['HF_TOKEN']}"
    return h


def _get(path, params=None, timeout=20):
    import requests
    try:
        resp = requests.get(current_app.config["HF_ENDPOINT"] + path, params=params, headers=_headers(),
                            timeout=timeout)
    except requests.RequestException as exc:
        raise DomainError(f"Hugging Face injoignable ({type(exc).__name__}).")
    if resp.status_code == 401 or resp.status_code == 403:
        raise DomainError("Accès refusé par Hugging Face (dépôt privé ou soumis à conditions : HF_TOKEN).")
    if resp.status_code == 404:
        raise DomainError("Introuvable sur Hugging Face.")
    if resp.status_code >= 400:
        raise DomainError(f"Hugging Face : erreur {resp.status_code}.")
    return resp.json()


def search_models(query, limit=20, task=None):
    params = {"search": (query or "")[:80], "limit": min(int(limit), 50), "sort": "downloads", "direction": -1}
    if task:
        params["pipeline_tag"] = task
    return [{"id": m.get("id") or m.get("modelId"), "downloads": m.get("downloads"), "likes": m.get("likes"),
             "pipeline": m.get("pipeline_tag"), "tags": (m.get("tags") or [])[:12]}
            for m in _get("/api/models", params)]


def search_datasets(query, limit=20):
    params = {"search": (query or "")[:80], "limit": min(int(limit), 50), "sort": "downloads", "direction": -1}
    return [{"id": d.get("id"), "downloads": d.get("downloads"), "tags": (d.get("tags") or [])[:12]}
            for d in _get("/api/datasets", params)]


def tree(repo, revision="main", kind="models"):
    repo = check_repo(repo)
    if not REV_RE.match(revision or ""):
        raise DomainError("Révision invalide.")
    items = _get(f"/api/{kind}/{repo}/tree/{quote(revision)}", {"recursive": "true"}, timeout=30)
    return [{"path": i["path"], "size": int(i.get("size") or (i.get("lfs") or {}).get("size") or 0),
             "sha256": (i.get("lfs") or {}).get("oid", "")}
            for i in items if i.get("type") == "file"]


def model_info(repo, revision="main"):
    """Fiche technique : licence, architecture, taille, formats, composants multimodaux, configuration."""
    repo = check_repo(repo)
    info = _get(f"/api/models/{repo}", {"revision": revision} if revision != "main" else None)
    files = tree(repo, revision)
    names = [f["path"] for f in files]
    card = info.get("cardData") or {}
    cfg = {}
    if "config.json" in names:
        import requests
        try:
            cfg = requests.get(f"{current_app.config['HF_ENDPOINT']}/{repo}/resolve/{quote(revision)}/config.json",
                               headers=_headers(), timeout=20).json()
        except (requests.RequestException, ValueError):
            cfg = {}
    text_cfg = cfg.get("text_config") if isinstance(cfg.get("text_config"), dict) else cfg
    ggufs = [f for f in files if f["path"].endswith(".gguf")]
    mmproj = [f for f in ggufs if "mmproj" in f["path"].lower()]
    weights = [f for f in files if f["path"].endswith((".safetensors", ".bin")) and "/" not in f["path"].strip("/")
               or f["path"].endswith(".safetensors")]
    st_bytes = sum(f["size"] for f in weights if f["path"].endswith(".safetensors"))
    params_b = (info.get("safetensors") or {}).get("total") or 0
    if not params_b and st_bytes:
        params_b = st_bytes / 2  # bf16 par défaut
    summary = {
        "license": str(card.get("license") or info.get("license") or "")[:80],
        "pipeline": info.get("pipeline_tag"), "gated": bool(info.get("gated")),
        "architecture": ((cfg.get("architectures") or [""])[0] or cfg.get("model_type") or "")[:80],
        "model_type": cfg.get("model_type", ""),
        "multimodal": bool(cfg.get("vision_config") or mmproj or info.get("pipeline_tag") in
                           ("image-text-to-text", "image-to-text")),
        "params_b": round(float(params_b) / 1e9, 3) if params_b else 0,
        "context_length": int(text_cfg.get("max_position_embeddings") or 0),
        "num_hidden_layers": text_cfg.get("num_hidden_layers"), "hidden_size": text_cfg.get("hidden_size"),
        "num_attention_heads": text_cfg.get("num_attention_heads"),
        "num_key_value_heads": text_cfg.get("num_key_value_heads"), "head_dim": text_cfg.get("head_dim"),
        "formats": sorted({"gguf" if ggufs else "", "safetensors" if st_bytes else ""} - {""}),
        "gguf_files": [{"path": f["path"], "size": f["size"]} for f in ggufs if f not in mmproj][:40],
        "mmproj_files": [{"path": f["path"], "size": f["size"]} for f in mmproj][:10],
        "total_size": sum(f["size"] for f in files),
        "has_tokenizer": any(n.startswith("tokenizer") for n in names),
        "files": len(files),
    }
    summary["compatibility"] = compatibility(summary)
    return summary


def compatibility(s):
    """Contrôles de compatibilité RustingStrata (§6.2 : à confirmer avant de retenir les fichiers)."""
    checks = []
    if s.get("gguf_files"):
        checks.append(("ok", "Fichier(s) GGUF disponible(s) : exécutable par RustingStrata."))
    elif "safetensors" in s.get("formats", []):
        checks.append(("warn", "Pas de GGUF : conversion nécessaire avant inférence (export GGUF)."))
    else:
        checks.append(("error", "Aucun format de poids reconnu."))
    if s.get("multimodal"):
        if s.get("mmproj_files"):
            checks.append(("ok", "Projecteur multimodal (MMProj) disponible."))
        elif s.get("gguf_files"):
            checks.append(("error", "Modèle multimodal sans MMProj : les images ne pourront pas être analysées."))
    if s.get("gated"):
        checks.append(("warn", "Dépôt soumis à conditions : HF_TOKEN et acceptation de la licence requis."))
    if not s.get("license"):
        checks.append(("warn", "Licence non déclarée : à vérifier avant usage."))
    checks.append(("warn", "Compatibilité exacte avec la version de RustingStrata à confirmer par un démarrage test."))
    return checks


def download(repo, revision, path, dst, progress=None, kind="models", cancelled=None):
    """Télécharge un fichier (reprise possible via .part) ; renvoie (taille, sha256)."""
    import requests
    repo, path = check_repo(repo), check_path(path)
    prefix = "" if kind == "models" else "datasets/"
    url = f"{current_app.config['HF_ENDPOINT']}/{prefix}{repo}/resolve/{quote(revision)}/{quote(path)}"
    part = dst + ".part"
    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    done = os.path.getsize(part) if os.path.exists(part) else 0
    headers = dict(_headers())
    if done:
        headers["Range"] = f"bytes={done}-"
    with requests.get(url, headers=headers, stream=True, timeout=60) as resp:
        if resp.status_code == 416:
            done = 0
        elif resp.status_code not in (200, 206):
            raise DomainError(f"Téléchargement refusé ({resp.status_code}) : {path}")
        if resp.status_code == 200:
            done = 0
        total = done + int(resp.headers.get("Content-Length") or 0)
        with open(part, "ab" if done else "wb") as fh:
            for chunk in resp.iter_content(4 * 1024 * 1024):
                fh.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
                if cancelled and cancelled():
                    raise DomainError("Téléchargement annulé.")
    h = hashlib.sha256()
    with open(part, "rb") as fh:
        for chunk in iter(lambda: fh.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    os.replace(part, dst)
    return os.path.getsize(dst), h.hexdigest()


def select_files(files, patterns):
    """Filtre l'arborescence avec des motifs (« *.gguf », « tokenizer* »…) ; sans motif : tout."""
    pats = [p.strip() for p in (patterns or []) if p.strip()]
    if not pats:
        return files
    return [f for f in files if any(fnmatch.fnmatch(f["path"], p) for p in pats)]
