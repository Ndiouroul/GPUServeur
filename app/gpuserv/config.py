"""Configuration technique de Y-GPU Server (variables d'environnement, README §12).

Les règles d'exploitation (seuils d'alerte, tarifs à l'usage, rémunération Workshop Cloud, délais, conservation)
ne sont pas ici : elles sont versionnées en base (services/settings.py) et modifiables depuis le tableau de bord.
"""
import os


def _bool(name, default=False):
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _int(name, default):
    try:
        return int(os.getenv(name) or default)
    except ValueError:
        return default


def _dsn(value):
    if value and value.startswith(("postgres://", "postgresql://", "postgresql+psycopg2://")):
        return "postgresql+psycopg://" + value.split("://", 1)[1]
    return value


class Config:
    def __init__(self, **overrides):
        base_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        self.ENV = os.getenv("APP_ENV", "development")
        self.SECRET_KEY = os.getenv("FLASK_SECRET_KEY") or os.getenv("SECRET_KEY") or "dev-only-change-me"
        # Clé de chiffrement des secrets réutilisables (secret de rappel, jeton sortant). Distincte de SECRET_KEY.
        self.SECRETS_KEY = os.getenv("SECRETS_KEY") or self.SECRET_KEY
        self.STORAGE_PATH = os.getenv("STORAGE_PATH") or os.path.join(base_dir, "storage")
        dsn = _dsn(os.getenv("POSTGRES_DSN") or os.getenv("DATABASE_URL"))
        self.DATABASE_URL = dsn or "sqlite:///" + os.path.join(self.STORAGE_PATH, "ygpu.sqlite3")
        self.ACCOUNTING_DATABASE_URL = _dsn(os.getenv("ACCOUNTING_DATABASE_URL")) or self.DATABASE_URL
        self.ACCOUNTING_URL = (os.getenv("ACCOUNTING_URL") or "").rstrip("/")
        self.ACCOUNTING_API_TOKEN = os.getenv("ACCOUNTING_API_TOKEN", "")
        self.ACCOUNTING_SIGNING_KEY = os.getenv("ACCOUNTING_SIGNING_KEY", "")
        self.DB_ECHO = _bool("POSTGRES_ECHO")
        self.AUTO_MIGRATE = _bool("AUTO_MIGRATE", True)
        self.PUBLIC_BASE_URL = (os.getenv("PUBLIC_BASE_URL") or "").rstrip("/")
        self.TIMEZONE = os.getenv("APP_TIMEZONE", "Africa/Dakar")
        self.REDIS_URL = os.getenv("REDIS_URL", "")

        # Compte administrateur unique (§3.1). ADMIN_PASSWORD_HASH (hash werkzeug) est préféré au mot de passe clair.
        self.ADMIN_USERNAME = "dashwood"  # compte unique = administrateur système (socle/sysaccount), non configurable
        self.ADMIN_PASSWORD_HASH = os.getenv("ADMIN_PASSWORD_HASH", "")
        self.ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
        self.ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "")

        # SMTP (§19.4) : SMTP_* prioritaires, MAIL_* acceptés pour compatibilité avec l'ancien .env.
        self.MAIL_SERVER = os.getenv("SMTP_HOST") or os.getenv("MAIL_SERVER", "")
        self.MAIL_PORT = _int("SMTP_PORT", os.getenv("MAIL_PORT") or 587)
        self.MAIL_USERNAME = os.getenv("SMTP_USERNAME") or os.getenv("MAIL_USERNAME", "")
        self.MAIL_PASSWORD = os.getenv("SMTP_PASSWORD") or os.getenv("MAIL_PASSWORD", "")
        self.MAIL_USE_TLS = _bool("SMTP_USE_TLS", _bool("MAIL_USE_TLS", True))
        self.MAIL_USE_SSL = _bool("MAIL_USE_SSL", False)
        self.MAIL_DEFAULT_SENDER = (os.getenv("ALERT_EMAIL_FROM") or os.getenv("MAIL_DEFAULT_SENDER", "")
                                    or self.MAIL_USERNAME)
        self.ALERT_EMAIL_TO = os.getenv("ALERT_EMAIL_TO") or self.ADMIN_EMAIL
        # app : le worker envoie les alertes ; alertmanager : laissées à Alertmanager (profil monitoring).
        self.ALERT_EMAIL_CHANNEL = os.getenv("ALERT_EMAIL_CHANNEL", "app")

        # Hugging Face (§7.1). Aucune donnée utilisateur n'est jamais envoyée à Hugging Face.
        self.HF_TOKEN = os.getenv("HF_TOKEN", "")
        self.HF_ENDPOINT = (os.getenv("HF_ENDPOINT") or "https://huggingface.co").rstrip("/")
        # Désactivé par défaut : le déploiement cible n'utilise qu'un seul modèle (validation 4B + mmproj).
        self.BASE_CHAT_REPO = os.getenv("BASE_CHAT_REPO", "")
        # Désactivé par défaut : le plan Cons (settings.cons) enregistre/télécharge le modèle unique.
        self.BASE_VALIDATION_REPO = os.getenv("BASE_VALIDATION_REPO", "")

        # Moteur d'inférence (§6) : RustingStrata, lancé par le superviseur du conteneur ygpu-inference.
        self.INFERENCE_ENGINE = os.getenv("INFERENCE_ENGINE", "rustingstrata")
        self.STRATA_BIN = os.getenv("STRATA_BIN", "")
        self.STRATA_ARGS = os.getenv("STRATA_ARGS", "")
        self.INFERENCE_HOST = os.getenv("INFERENCE_HOST", "inference")  # nom du conteneur sur le réseau interne
        self.INFERENCE_PORT_RANGE = os.getenv("INFERENCE_PORT_RANGE", "18100-18199")
        self.MODEL_CACHE_PATH = os.getenv("MODEL_CACHE_PATH") or os.path.join(self.STORAGE_PATH, "model-cache")
        self.GPU_MEMORY_LIMIT_MB = _int("GPU_MEMORY_LIMIT", 0)  # 0 = mémoire réelle du GPU
        self.DCGM_EXPORTER_URL = (os.getenv("DCGM_EXPORTER_URL") or "").rstrip("/")
        # Conversion GGUF (§7.6) : commande sans shell, ex. « python /opt/llama.cpp/convert_hf_to_gguf.py {src}
        # --outfile {out} --outtype {outtype} ».
        self.GGUF_CONVERT_CMD = os.getenv("GGUF_CONVERT_CMD", "")

        # Workshop Cloud et appels sortants vers les applications OpenCore (réseau privé).
        self.APP_CALL_TIMEOUT = float(os.getenv("APP_CALL_TIMEOUT", "10") or 10)
        self.ALLOW_HTTP_INTERNAL = _bool("ALLOW_HTTP_INTERNAL", True)
        self.SERVICE_TOKEN = os.getenv("YGPU_SERVICE_TOKEN", "")  # Prometheus (/api/v1/metrics)

        # Sauvegardes (§15.3, readme_cons §12.2) : copie indépendante facultative (autre stockage S3).
        self.BACKUP_S3_ENDPOINT = os.getenv("BACKUP_S3_ENDPOINT", "")
        self.BACKUP_S3_BUCKET = os.getenv("BACKUP_S3_BUCKET", "")
        self.BACKUP_S3_ACCESS_KEY = os.getenv("BACKUP_S3_ACCESS_KEY", "")
        self.BACKUP_S3_SECRET_KEY = os.getenv("BACKUP_S3_SECRET_KEY", "")

        self.SESSION_HOURS = _int("SESSION_HOURS", 12)
        self.TRUSTED_PROXY_COUNT = _int("TRUSTED_PROXY_COUNT", 0)
        self.TESTING = False
        self.MAX_CONTENT_LENGTH = _int("MAX_UPLOAD_MB", 2048) * 1024 * 1024  # datasets
        self.MAX_API_BODY = 16 * 1024 * 1024
        self.SESSION_COOKIE_HTTPONLY = True
        self.SESSION_COOKIE_SAMESITE = "Strict"
        self.SESSION_COOKIE_SECURE = _bool("SESSION_COOKIE_SECURE", self.ENV == "production")
        self.SESSION_COOKIE_NAME = "ygpu_session"
        self.WTF_CSRF_TIME_LIMIT = None

        for key, value in overrides.items():
            setattr(self, key, value)

    def as_dict(self):
        return {k: v for k, v in self.__dict__.items() if k.isupper()}


def check_production(config):
    """Refuse de démarrer en production avec une configuration dangereuse."""
    if config.get("ENV") != "production":
        return
    problems = []
    if config.get("SECRET_KEY") == "dev-only-change-me" or len(config.get("SECRET_KEY") or "") < 32:
        problems.append("FLASK_SECRET_KEY doit contenir au moins 32 caractères aléatoires")
    if config.get("SECRETS_KEY") == config.get("SECRET_KEY"):
        problems.append("SECRETS_KEY doit être distincte de FLASK_SECRET_KEY")
    if config.get("ADMIN_PASSWORD") and len(config["ADMIN_PASSWORD"]) < 12:
        problems.append("ADMIN_PASSWORD doit contenir au moins 12 caractères (ou utilisez ADMIN_PASSWORD_HASH)")
    if not config.get("ACCOUNTING_URL"):
        problems.append("ACCOUNTING_URL est obligatoire (service comptable indépendant)")
    if config.get("SERVICE_TOKEN") and len(config["SERVICE_TOKEN"]) < 32:
        problems.append("YGPU_SERVICE_TOKEN doit contenir au moins 32 caractères")
    if config.get("DATABASE_URL", "").startswith("sqlite"):
        problems.append("PostgreSQL est obligatoire en production")
    if problems:
        raise RuntimeError("Configuration de production refusée : " + " ; ".join(problems) + ".")
