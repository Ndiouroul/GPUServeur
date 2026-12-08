"""Paramètres d'exploitation versionnés en base (modifiables depuis le tableau de bord, historisés)."""
import copy
import json

from sqlalchemy import func, select

from ..db import Session
from ..models import SettingsVersion
from ..utils import DomainError
from .common import audit

DEFAULTS = {
    # Facturation à l'usage des projets (readme_cons §5.1) : les échecs et le moteur de repli ne sont jamais facturés.
    "pricing": {"chat_per_1k_tokens": 5.0, "validation_per_request": 25.0, "validation_per_image": 10.0,
                "currency": "XOF"},
    # Machines internes (application desktop sur les ordinateurs de l'entreprise) : renfort du serveur vast.ai.
    # Une validation part vers une machine quand la file du serveur dépasse `overflow_queue` demandes, ou quand
    # elle attend depuis plus de `overflow_wait_seconds` ; sans réponse en `max_task_seconds`, elle revient au serveur.
    "workshop": {"overflow_queue": 3, "overflow_wait_seconds": 20, "max_task_seconds": 180,
                 "claim_wait_seconds": 20, "chat_wait_seconds": 45, "online_seconds": 90},
    # Alertes (§19.2) : seuils configurables, une situation persistante n'envoie pas un e-mail à chaque collecte.
    "alerts": {"gpu_util_warning": 85, "gpu_util_critical": 95, "vram_warning": 85, "vram_critical": 95,
               "temp_warning": 80, "temp_critical": 87, "queue_warning": 50, "queue_critical": 200,
               "training_stall_minutes": 30, "disk_free_warning_mb": 20480, "app_unreachable_minutes": 30,
               "repeat_hours": 6, "sample_seconds": 30, "samples_retention_days": 14},
    # Inférence (§6, §15.2).
    "inference": {"chat_max_tokens": 1024, "chat_temperature": 0.4, "chat_timeout_seconds": 60,
                  "validation_sync_wait_seconds": 20, "validation_timeout_seconds": 120, "max_attempts": 3,
                  "payload_retention_days": 7, "callback_max_attempts": 8, "max_images": 8, "max_image_mb": 8,
                  "slot_wait_seconds": 10, "health_interval_seconds": 15, "max_restarts": 5,
                  # Politique CPU (README §6.4) : GPU par défaut. `cpu_offload` laisse RustingStrata placer en
                  # mémoire vive ce qui ne tient pas en VRAM (experts MoE), sous contrôle de la mémoire vive ;
                  # `gpu_required` interdit l'inférence entièrement sur CPU (--fast-cpu) tant qu'il vaut vrai.
                  "gpu_required": True, "cpu_offload": True, "min_gpu_share": 0.5},
    # Ressources (§9) : marges de sécurité, priorités (1 conversation, 2 validation, 3 entraînement).
    "resources": {"vram_reserve_mb": 1024, "ram_reserve_mb": 2048, "defer_training_if_validation_queue": 20,
                  "max_concurrent_training": 1},
    "training": {"default_split": [0.9, 0.05, 0.05], "max_rows": 2000000, "max_text_chars": 32000,
                 "stalled_minutes": 30},
    "backups": {"hour": 2, "retention_days": 14, "verify": True},
    # Plan des modèles Cons (provision.py) :
    # - 1 modèle de validation multimodal Qwen 3.5 4B Q4 (GGUF + mmproj), 1 instance partagée.
    # - 5 modèles de conversation Qwen 3.5 0.8B Q4 (un par app), chacun avec sa propre instance,
    #   spécialisés par application et full-finetunables (base Transformers 0.8B téléchargée).
    "cons": {"enabled": True, "auto_start": True,
             "validation_repo": "unsloth/Qwen3.5-4B-GGUF", "validation_files": "Qwen3.5-4B-Q4_K_M.gguf mmproj-F16.gguf",
             "conversation_models_enabled": True, "training_enabled": True,
             "conversation_repo": "unsloth/Qwen3.5-0.8B-GGUF", "conversation_files": "Qwen3.5-0.8B-Q4_K_M.gguf",
             "training_repo": "Qwen/Qwen3.5-0.8B",
             "conversation_apps": "etune efood emotors eshops daraji",
             "validation_apps": "efood eshops emotors etune etransit daraji",
             "validation_ctx": 8192, "conversation_ctx": 8192,
             # Arbitrage mémoire : validation 4B et conversations 0.8B ne tournent pas ensemble si ça ne tient pas.
             "arbitration_enabled": True, "arbitration_interval_seconds": 60, "validation_idle_seconds": 120},
}


def _merge(base, data):
    out = copy.deepcopy(base)
    for section, values in (data or {}).items():
        if section in out and isinstance(values, dict):
            out[section].update({k: v for k, v in values.items() if k in out[section]})
    return out


def latest():
    return Session.scalar(select(SettingsVersion).order_by(SettingsVersion.number.desc()).limit(1))


def current():
    row = latest()
    return _merge(DEFAULTS, row.data if row else {})


def section(name):
    return current()[name]


def version_number():
    row = latest()
    return row.number if row else 0


def ensure_default():
    if not latest():
        Session.add(SettingsVersion(number=1, data=copy.deepcopy(DEFAULTS), reason="Valeurs initiales"))
        Session.flush()


def _coerce(default, raw):
    if isinstance(default, bool):
        return str(raw).lower() in ("1", "true", "on", "oui")
    if isinstance(default, int):
        return int(float(raw))
    if isinstance(default, float):
        return float(raw)
    if isinstance(default, list):
        if isinstance(raw, str):
            raw = raw.strip()
            value = json.loads(raw) if raw.startswith("[") else [float(x) for x in raw.replace(";", ",").split(",") if x.strip()]
        else:
            value = raw
        if not isinstance(value, list) or not all(isinstance(x, (int, float)) for x in value):
            raise ValueError
        return value
    return str(raw)[:80]


def update(form, reason=""):
    """Nouvelle version à partir d'un formulaire « section.clé » ; les valeurs sont typées et bornées (≥ 0)."""
    data = current()
    changed = {}
    for key, raw in form.items():
        if "." not in key:
            continue
        sec, name = key.split(".", 1)
        if sec not in DEFAULTS or name not in DEFAULTS[sec]:
            continue
        try:
            value = _coerce(DEFAULTS[sec][name], raw)
        except (TypeError, ValueError):
            raise DomainError(f"Valeur invalide pour {key}.")
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value < 0:
            raise DomainError(f"{key} doit être positif.")
        if data[sec][name] != value:
            data[sec][name] = value
            changed[key] = value
    if not changed:
        return None
    if abs(sum(data["training"]["default_split"]) - 1) > 0.001 or len(data["training"]["default_split"]) != 3:
        raise DomainError("La répartition entraînement / validation / test doit compter 3 valeurs de somme 1.")
    n = (Session.scalar(select(func.max(SettingsVersion.number))) or 0) + 1
    row = SettingsVersion(number=n, data=data, reason=(reason or "")[:255])
    Session.add(row)
    audit("settings.updated", "settings", row.id, version=n, changed=sorted(changed))
    return row


def history(limit=30):
    return Session.scalars(select(SettingsVersion).order_by(SettingsVersion.number.desc()).limit(limit)).all()
