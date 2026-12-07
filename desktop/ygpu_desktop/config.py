"""Configuration locale : fichier JSON dans le dossier de configuration de l'utilisateur, lisible par lui seul."""
import ipaddress
import json
import os
import sys
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from urllib.parse import urlparse


def config_dir():
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "ygpu-desktop"


@dataclass
class Config:
    server_url: str = ""                         # ex. https://gpu.exemple.sn (Y-GPU)
    token: str = ""                              # jeton ygnode_… donné par le tableau de bord Y-GPU
    # Moteur : RustingStrata lancé par l'application (par défaut), ou une instance RustingStrata déjà démarrée.
    strata_managed: bool = True
    strata_bin: str = ""                         # vide = « rustingstrata » trouvé dans le PATH
    model_path: str = ""                         # ex. Qwen3.5-4B-Q8_0.gguf (validation multimodale)
    mmproj_path: str = ""                        # ex. mmproj-F16.gguf (images)
    strata_port: int = 8080
    strata_ctx: int = 8192
    engine_url: str = "http://127.0.0.1:8080"    # instance RustingStrata existante (strata_managed = false)
    engine_model: str = ""                       # alias du modèle (vide = celui chargé)
    engine_api_key: str = ""                     # clé de l'instance existante (facultatif)
    allow_insecure: bool = False                 # HTTP vers un serveur Y-GPU hors réseau local (déconseillé)
    heartbeat_seconds: int = 30


def _path():
    return config_dir() / "config.json"


def load():
    p = _path()
    if not p.exists():
        return Config()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Config()
    known = {f.name for f in fields(Config)}
    return Config(**{k: v for k, v in data.items() if k in known})


def save(cfg):
    d = config_dir()
    d.mkdir(parents=True, exist_ok=True)
    p = _path()
    tmp = p.with_suffix(".tmp")
    # Le jeton donne accès aux tâches de l'entreprise : fichier réservé à l'utilisateur.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(asdict(cfg), fh, indent=2)
    os.replace(tmp, p)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return p


def _private_host(host):
    if host in ("localhost",) or host.endswith(".local") or host.endswith(".lan"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback


def validate(cfg):
    """Liste des problèmes bloquants (vide si la configuration est utilisable)."""
    errors = []
    try:
        cfg.strata_port, cfg.strata_ctx = int(cfg.strata_port), int(cfg.strata_ctx)
    except (TypeError, ValueError):
        errors.append("Port et contexte du moteur : nombres entiers attendus.")
    urls = [("Adresse de Y-GPU", cfg.server_url)]
    if cfg.strata_managed:
        from . import strata
        if not strata.find_binary(cfg.strata_bin):
            errors.append("RustingStrata introuvable : indiquez le chemin du binaire.")
        if not cfg.model_path or not os.path.isfile(cfg.model_path):
            errors.append("Modèle : indiquez le fichier .gguf.")
    else:
        urls.append(("Instance RustingStrata", cfg.engine_url))
    for label, url in urls:
        u = urlparse(url or "")
        if u.scheme not in ("http", "https") or not u.hostname:
            errors.append(f"{label} : adresse http(s) attendue.")
    u = urlparse(cfg.server_url or "")
    if u.scheme == "http" and u.hostname and not _private_host(u.hostname) and not cfg.allow_insecure:
        errors.append("Adresse de Y-GPU : HTTPS obligatoire hors réseau local (le jeton circulerait en clair).")
    if not (cfg.token or "").startswith("ygnode_"):
        errors.append("Jeton : collez le jeton ygnode_… affiché par Y-GPU (Ordinateurs internes).")
    return errors
