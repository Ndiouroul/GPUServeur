"""Modèle de données de Y-GPU Server (README §5.2 : PostgreSQL, source de vérité et de traçabilité).

Conventions :
- identifiants texte préfixés, lisibles dans les journaux ;
- les fichiers volumineux (modèles, datasets, checkpoints, exports, sauvegardes) sont dans le stockage objet :
  la base ne conserve que leurs clés, tailles et empreintes (§5.3, §13) ;
- les secrets (clés d'applications, jetons) sont stockés hachés ; les rares secrets qu'il faut pouvoir réutiliser
  (secret de rappel, jeton sortant vers une application) sont chiffrés (security.py) ;
- chaque opération porte un état identifiable : pending, queued, running, completed, failed, cancelled (§15.1).
Les tables de la comptabilité (service indépendant) sont dans ``accounting/models.py``.
"""
from decimal import Decimal

from sqlalchemy import (JSON, Boolean, Date, DateTime, Float, ForeignKey, Index, Integer, Numeric, String, Text,
                        UniqueConstraint, BigInteger)
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base
from .utils import new_id, utcnow

MONEY = Numeric(14, 2)
ZERO = Decimal("0")


def pk(prefix):
    return mapped_column(String(32), primary_key=True, default=lambda: new_id(prefix))


def created():
    return mapped_column(DateTime, default=utcnow, nullable=False)


def updated():
    return mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


def fk(target, nullable=True, index=True):
    return mapped_column(String(32), ForeignKey(target), nullable=nullable, index=index)


# =========================================================================== administration (§3)
class Admin(Base):
    """Compte humain unique « dashwood » (administrateur système). Aucun autre compte humain ne peut être créé (§3.1)."""
    __tablename__ = "admins"
    id: Mapped[str] = pk("adm_")
    username: Mapped[str] = mapped_column(String(40), unique=True)
    email: Mapped[str] = mapped_column(String(160), default="")
    password_hash: Mapped[str] = mapped_column(String(255))
    session_version: Mapped[int] = mapped_column(Integer, default=1)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until = mapped_column(DateTime, nullable=True)
    last_login_at = mapped_column(DateTime, nullable=True)
    last_login_ip: Mapped[str] = mapped_column(String(64), default="")
    created_at = created()


class AdminToken(Base):
    """Jeton d'API de l'administrateur (opérations administratives par l'API, §10). Haché, révocable."""
    __tablename__ = "admin_tokens"
    id: Mapped[str] = pk("atk_")
    name: Mapped[str] = mapped_column(String(80))
    prefix: Mapped[str] = mapped_column(String(16), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at = mapped_column(DateTime, nullable=True)
    last_used_at = mapped_column(DateTime, nullable=True)
    revoked_at = mapped_column(DateTime, nullable=True)
    created_at = created()


# =========================================================================== registre des applications (§2)
class ClientApp(Base):
    __tablename__ = "client_apps"
    id: Mapped[str] = pk("app_")
    code: Mapped[str] = mapped_column(String(20), unique=True)        # etune, efood, etransit, eshops, daraji…
    name: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(Text, default="")
    internal_url: Mapped[str] = mapped_column(String(255), default="")  # adresse sur le réseau privé OpenCore
    status: Mapped[str] = mapped_column(String(12), default="active")  # active | disabled
    services: Mapped[list] = mapped_column(JSON, default=list)         # chat, validate, models, training, workshop
    model_ids: Mapped[list] = mapped_column(JSON, default=list)        # modèles accessibles (vide = ceux de l'app)
    limits: Mapped[dict] = mapped_column(JSON, default=dict)           # rpm, daily_requests, daily_tokens…
    callback_url: Mapped[str] = mapped_column(String(255), default="")
    callback_secret_enc: Mapped[str] = mapped_column(Text, default="")
    outbound_token_enc: Mapped[str] = mapped_column(Text, default="")  # jeton de service pour appeler l'app
    media_hosts: Mapped[list] = mapped_column(JSON, default=list)      # hôtes autorisés pour les images
    allow_external_nodes: Mapped[bool] = mapped_column(Boolean, default=False)  # Workshop Cloud (conversation)
    contribution_path: Mapped[str] = mapped_column(String(120), default="/api/v1/gpu/contributions")
    last_seen_at = mapped_column(DateTime, nullable=True)
    last_contact_ok_at = mapped_column(DateTime, nullable=True)
    last_contact_error: Mapped[str] = mapped_column(String(255), default="")
    created_at = created()
    updated_at = updated()
    disabled_at = mapped_column(DateTime, nullable=True)


class AppKey(Base):
    """Clé technique d'une application : « ygpu_<préfixe>_<secret> », stockée hachée (SHA-256)."""
    __tablename__ = "app_keys"
    id: Mapped[str] = pk("key_")
    app_id: Mapped[str] = fk("client_apps.id", nullable=False)
    prefix: Mapped[str] = mapped_column(String(16), index=True)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    label: Mapped[str] = mapped_column(String(80), default="")
    last_used_at = mapped_column(DateTime, nullable=True)
    revoked_at = mapped_column(DateTime, nullable=True)
    created_at = created()


# =========================================================================== bibliothèque de modèles (§7.1)
class ModelEntry(Base):
    __tablename__ = "models"
    id: Mapped[str] = pk("mdl_")
    slug: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    family: Mapped[str] = mapped_column(String(16), default="conversation")  # conversation | validation | other
    kind: Mapped[str] = mapped_column(String(16), default="base")  # base | finetuned | checkpoint | adapter | inference
    app_code: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)  # modèle spécialisé
    parent_id: Mapped[str | None] = fk("models.id")
    hf_repo: Mapped[str] = mapped_column(String(160), default="")
    revision: Mapped[str] = mapped_column(String(64), default="main")
    architecture: Mapped[str] = mapped_column(String(80), default="")
    params_b: Mapped[float] = mapped_column(Float, default=0)
    license: Mapped[str] = mapped_column(String(80), default="")
    multimodal: Mapped[bool] = mapped_column(Boolean, default=False)
    context_length: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="registered")  # registered|downloading|ready|failed|archived
    info: Mapped[dict] = mapped_column(JSON, default=dict)  # résumé de config, contrôles de compatibilité
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at = created()
    updated_at = updated()


class ModelVersion(Base):
    __tablename__ = "model_versions"
    __table_args__ = (UniqueConstraint("model_id", "number"),)
    id: Mapped[str] = pk("mv_")
    model_id: Mapped[str] = fk("models.id", nullable=False)
    number: Mapped[int] = mapped_column(Integer)
    label: Mapped[str] = mapped_column(String(80), default="")
    source: Mapped[str] = mapped_column(String(16), default="download")  # download | training | import | export
    status: Mapped[str] = mapped_column(String(16), default="pending")
    # pending | ready | evaluated | published | archived | failed
    storage_prefix: Mapped[str] = mapped_column(String(255), default="")
    files: Mapped[list] = mapped_column(JSON, default=list)  # [{name, key, size, sha256, role}]
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    training_job_id: Mapped[str | None] = fk("training_jobs.id")
    dataset_version_id: Mapped[str | None] = fk("dataset_versions.id")
    config: Mapped[dict] = mapped_column(JSON, default=dict)   # configuration d'entraînement utilisée
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)  # résultats d'évaluation retenus
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at = created()
    published_at = mapped_column(DateTime, nullable=True)


# =========================================================================== datasets (§7.2)
class Dataset(Base):
    __tablename__ = "datasets"
    id: Mapped[str] = pk("ds_")
    slug: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    app_code: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(20), default="conversation")
    description: Mapped[str] = mapped_column(Text, default="")
    created_at = created()


class DatasetVersion(Base):
    __tablename__ = "dataset_versions"
    __table_args__ = (UniqueConstraint("dataset_id", "number"),)
    id: Mapped[str] = pk("dv_")
    dataset_id: Mapped[str] = fk("datasets.id", nullable=False)
    number: Mapped[int] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(16), default="upload")  # upload | huggingface
    source_ref: Mapped[str] = mapped_column(String(255), default="")
    filename: Mapped[str] = mapped_column(String(160), default="")
    format: Mapped[str] = mapped_column(String(10), default="jsonl")
    raw_key: Mapped[str] = mapped_column(String(255), default="")
    raw_sha256: Mapped[str] = mapped_column(String(64), default="")
    prepared_prefix: Mapped[str] = mapped_column(String(255), default="")
    split_ratio: Mapped[dict] = mapped_column(JSON, default=dict)
    options: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="uploaded")  # uploaded|queued|processing|ready|invalid|failed
    stats: Mapped[dict] = mapped_column(JSON, default=dict)
    issues: Mapped[list] = mapped_column(JSON, default=list)
    created_at = created()
    prepared_at = mapped_column(DateTime, nullable=True)


# =========================================================================== tâches lourdes (§8)
class Task(Base):
    """File des tâches du conteneur Processing (téléchargement, préparation, entraînement, évaluation, export)."""
    __tablename__ = "tasks"
    id: Mapped[str] = pk("tsk_")
    kind: Mapped[str] = mapped_column(String(24), index=True)
    requires: Mapped[str] = mapped_column(String(12), default="light")  # light | torch
    status: Mapped[str] = mapped_column(String(12), default="queued", index=True)
    # pending | queued | deferred | running | completed | failed | cancelled
    priority: Mapped[int] = mapped_column(Integer, default=3)  # 1 = plus prioritaire
    ref_type: Mapped[str] = mapped_column(String(20), default="")
    ref_id: Mapped[str] = mapped_column(String(32), default="", index=True)
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    progress: Mapped[float] = mapped_column(Float, default=0)
    message: Mapped[str] = mapped_column(String(255), default="")
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    worker_id: Mapped[str] = mapped_column(String(64), default="")
    heartbeat_at = mapped_column(DateTime, nullable=True)
    not_before = mapped_column(DateTime, nullable=True)
    created_at = created()
    started_at = mapped_column(DateTime, nullable=True)
    finished_at = mapped_column(DateTime, nullable=True)


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # nom du processus
    role: Mapped[str] = mapped_column(String(16))  # worker | processing | inference
    capabilities: Mapped[list] = mapped_column(JSON, default=list)
    info: Mapped[dict] = mapped_column(JSON, default=dict)
    seen_at = mapped_column(DateTime, default=utcnow)


# =========================================================================== entraînements (§7.3–7.6)
class TrainingJob(Base):
    __tablename__ = "training_jobs"
    id: Mapped[str] = pk("trn_")
    number: Mapped[str] = mapped_column(String(24), unique=True)
    app_code: Mapped[str] = mapped_column(String(20), index=True)
    base_version_id: Mapped[str] = fk("model_versions.id", nullable=False)
    dataset_version_id: Mapped[str] = fk("dataset_versions.id", nullable=False)
    method: Mapped[str] = mapped_column(String(8), default="full")  # full | lora | qlora
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)
    # pending | queued | deferred | running | completed | failed | cancelled
    defer_reason: Mapped[str] = mapped_column(String(255), default="")
    estimate: Mapped[dict] = mapped_column(JSON, default=dict)
    progress: Mapped[float] = mapped_column(Float, default=0)
    step: Mapped[int] = mapped_column(Integer, default=0)
    total_steps: Mapped[int] = mapped_column(Integer, default=0)
    epoch: Mapped[float] = mapped_column(Float, default=0)
    last_metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    resume_checkpoint_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    result_version_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    task_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    error: Mapped[str] = mapped_column(Text, default="")
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(80), unique=True, nullable=True)
    requested_by: Mapped[str] = mapped_column(String(40), default="")  # admin | app:<code>
    created_at = created()
    started_at = mapped_column(DateTime, nullable=True)
    finished_at = mapped_column(DateTime, nullable=True)


class TrainingMetric(Base):
    __tablename__ = "training_metrics"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = fk("training_jobs.id", nullable=False)
    step: Mapped[int] = mapped_column(Integer)
    epoch: Mapped[float] = mapped_column(Float, default=0)
    loss: Mapped[float | None] = mapped_column(Float, nullable=True)
    eval_loss: Mapped[float | None] = mapped_column(Float, nullable=True)
    learning_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    gpu_mem_mb: Mapped[int | None] = mapped_column(Integer, nullable=True)
    at = created()


class Checkpoint(Base):
    __tablename__ = "checkpoints"
    id: Mapped[str] = pk("ckp_")
    job_id: Mapped[str] = fk("training_jobs.id", nullable=False)
    step: Mapped[int] = mapped_column(Integer)
    prefix: Mapped[str] = mapped_column(String(255))
    files: Mapped[list] = mapped_column(JSON, default=list)
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    created_at = created()


class Evaluation(Base):
    __tablename__ = "evaluations"
    id: Mapped[str] = pk("evl_")
    version_id: Mapped[str] = fk("model_versions.id", nullable=False)
    baseline_version_id: Mapped[str | None] = fk("model_versions.id")
    dataset_version_id: Mapped[str] = fk("dataset_versions.id", nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="queued")
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    verdict: Mapped[str] = mapped_column(String(16), default="")  # improved | regressed | inconclusive
    task_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at = created()
    finished_at = mapped_column(DateTime, nullable=True)


class Export(Base):
    """Export d'une version vers l'application destinataire, vérifié par empreintes (§7.6)."""
    __tablename__ = "exports"
    id: Mapped[str] = pk("exp_")
    version_id: Mapped[str] = fk("model_versions.id", nullable=False)
    app_code: Mapped[str] = mapped_column(String(20), index=True)
    format: Mapped[str] = mapped_column(String(16), default="safetensors")  # safetensors | gguf
    quantization: Mapped[str] = mapped_column(String(10), default="")
    status: Mapped[str] = mapped_column(String(12), default="queued")
    # queued | running | ready | delivered | verified | failed | cancelled
    manifest: Mapped[dict] = mapped_column(JSON, default=dict)
    package_prefix: Mapped[str] = mapped_column(String(255), default="")
    task_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at = created()
    delivered_at = mapped_column(DateTime, nullable=True)
    verified_at = mapped_column(DateTime, nullable=True)


# =========================================================================== inférence (§6)
class Instance(Base):
    __tablename__ = "instances"
    id: Mapped[str] = pk("ins_")
    name: Mapped[str] = mapped_column(String(80), unique=True)
    kind: Mapped[str] = mapped_column(String(16))  # conversation | validation
    engine: Mapped[str] = mapped_column(String(16), default="rustingstrata")  # rustingstrata | local
    model_version_id: Mapped[str | None] = fk("model_versions.id")
    app_codes: Mapped[list] = mapped_column(JSON, default=list)  # vide = instance partagée
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    port: Mapped[int] = mapped_column(Integer, default=0)
    endpoint: Mapped[str] = mapped_column(String(255), default="")
    desired_state: Mapped[str] = mapped_column(String(10), default="stopped")  # running | stopped
    status: Mapped[str] = mapped_column(String(12), default="stopped")  # stopped|starting|running|failed|stopping
    vram_mb: Mapped[int] = mapped_column(Integer, default=0)  # réservation estimée
    restarts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str] = mapped_column(Text, default="")
    pid: Mapped[int] = mapped_column(Integer, default=0)
    last_health_at = mapped_column(DateTime, nullable=True)
    started_at = mapped_column(DateTime, nullable=True)
    stats: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at = created()


class InferenceRequest(Base):
    __tablename__ = "inference_requests"
    __table_args__ = (UniqueConstraint("app_id", "kind", "external_id"),)
    id: Mapped[str] = pk("req_")
    app_id: Mapped[str] = fk("client_apps.id", nullable=False)
    kind: Mapped[str] = mapped_column(String(10))  # chat | validate
    external_id: Mapped[str] = mapped_column(String(80))  # request_id de l'application ou clé d'idempotence
    conversation_id: Mapped[str] = mapped_column(String(80), default="")
    instance_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    node_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    route: Mapped[str] = mapped_column(String(12), default="internal")  # internal | workshop
    status: Mapped[str] = mapped_column(String(12), default="queued", index=True)
    priority: Mapped[int] = mapped_column(Integer, default=2)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)  # purgé après la durée de conservation
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    engine: Mapped[str] = mapped_column(String(16), default="")
    model: Mapped[str] = mapped_column(String(80), default="")
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    images: Mapped[int] = mapped_column(Integer, default=0)
    gpu_ms: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    amount: Mapped[Decimal] = mapped_column(MONEY, default=ZERO)
    error: Mapped[str] = mapped_column(String(255), default="")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at = mapped_column(DateTime, nullable=True)
    claimed_at = mapped_column(DateTime, nullable=True)
    callback_status: Mapped[str] = mapped_column(String(10), default="none")  # none|pending|sent|failed
    callback_attempts: Mapped[int] = mapped_column(Integer, default=0)
    callback_next_at = mapped_column(DateTime, nullable=True)
    purged: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at = created()
    started_at = mapped_column(DateTime, nullable=True)
    completed_at = mapped_column(DateTime, nullable=True)


class Conversation(Base):
    """Métadonnées d'une conversation (le contenu n'est pas conservé : l'application envoie l'historique)."""
    __tablename__ = "conversations"
    __table_args__ = (UniqueConstraint("app_id", "external_id"),)
    id: Mapped[str] = pk("cnv_")
    app_id: Mapped[str] = fk("client_apps.id", nullable=False)
    external_id: Mapped[str] = mapped_column(String(80))
    user_ref: Mapped[str] = mapped_column(String(40), default="")
    messages: Mapped[int] = mapped_column(Integer, default=0)
    created_at = created()
    last_at = mapped_column(DateTime, default=utcnow)


class UsageDaily(Base):
    """Consommation par application et par jour : base de la facturation à l'usage (échecs jamais facturés)."""
    __tablename__ = "usage_daily"
    __table_args__ = (UniqueConstraint("app_id", "day"),)
    id: Mapped[str] = pk("use_")
    app_id: Mapped[str] = fk("client_apps.id", nullable=False)
    day = mapped_column(Date, nullable=False)
    chat_requests: Mapped[int] = mapped_column(Integer, default=0)
    validations: Mapped[int] = mapped_column(Integer, default=0)
    failures: Mapped[int] = mapped_column(Integer, default=0)
    local_requests: Mapped[int] = mapped_column(Integer, default=0)
    tokens_in: Mapped[int] = mapped_column(BigInteger, default=0)
    tokens_out: Mapped[int] = mapped_column(BigInteger, default=0)
    images: Mapped[int] = mapped_column(Integer, default=0)
    gpu_ms: Mapped[int] = mapped_column(BigInteger, default=0)
    amount: Mapped[Decimal] = mapped_column(MONEY, default=ZERO)
    invoiced_at = mapped_column(DateTime, nullable=True)


# =========================================================================== Workshop Cloud (readme_cons §5.1)
class WorkerNode(Base):
    """Ordinateur interne de l'entreprise (application desktop Y-GPU) : renfort du serveur vast.ai quand sa file
    d'attente est trop longue. Sert toutes les applications ; aucune rémunération."""
    __tablename__ = "worker_nodes"
    id: Mapped[str] = pk("nod_")
    app_id: Mapped[str] = fk("client_apps.id")  # historique (anciennes machines Workshop) ; vide = toutes
    allocation_id: Mapped[str] = mapped_column(String(40), default="")  # historique
    contributor_ref: Mapped[str] = mapped_column(String(40), default="")  # historique
    capabilities: Mapped[list] = mapped_column(JSON, default=lambda: ["chat", "validate"])
    agent_version: Mapped[str] = mapped_column(String(20), default="")
    engine: Mapped[str] = mapped_column(String(80), default="")  # moteur local déclaré par l'application desktop
    location: Mapped[str] = mapped_column(String(80), default="")  # bureau, service… (libre)
    name: Mapped[str] = mapped_column(String(80))
    prefix: Mapped[str] = mapped_column(String(16), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    gpu_model: Mapped[str] = mapped_column(String(80), default="")
    vram_mb: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(10), default="active")  # active | paused | revoked
    tasks_done: Mapped[int] = mapped_column(Integer, default=0)
    tasks_failed: Mapped[int] = mapped_column(Integer, default=0)
    last_seen_at = mapped_column(DateTime, nullable=True)
    created_at = created()


class Contribution(Base):
    __tablename__ = "contributions"
    id: Mapped[str] = pk("ctb_")
    node_id: Mapped[str] = fk("worker_nodes.id", nullable=False)
    app_id: Mapped[str] = fk("client_apps.id", nullable=False)
    request_id: Mapped[str] = mapped_column(String(32), default="")
    reference: Mapped[str] = mapped_column(String(80), unique=True)
    gpu_ms: Mapped[int] = mapped_column(Integer, default=0)
    amount: Mapped[Decimal] = mapped_column(MONEY, default=ZERO)
    status: Mapped[str] = mapped_column(String(10), default="pending")  # pending | sent | failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_at = mapped_column(DateTime, nullable=True)
    error: Mapped[str] = mapped_column(String(255), default="")
    created_at = created()
    sent_at = mapped_column(DateTime, nullable=True)


# =========================================================================== ressources et supervision (§9, §19)
class ResourceSample(Base):
    __tablename__ = "resource_samples"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(12), default="worker")  # worker | inference | processing
    gpus: Mapped[list] = mapped_column(JSON, default=list)
    cpu_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    ram_used_mb: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ram_total_mb: Mapped[int | None] = mapped_column(Integer, nullable=True)
    disk_free_mb: Mapped[int | None] = mapped_column(Integer, nullable=True)
    queue_depth: Mapped[int] = mapped_column(Integer, default=0)
    running_instances: Mapped[int] = mapped_column(Integer, default=0)
    running_training: Mapped[int] = mapped_column(Integer, default=0)
    at = mapped_column(DateTime, default=utcnow, index=True)


class Alert(Base):
    __tablename__ = "alerts"
    id: Mapped[str] = pk("alr_")
    rule: Mapped[str] = mapped_column(String(40), index=True)
    resource: Mapped[str] = mapped_column(String(80), default="")
    level: Mapped[str] = mapped_column(String(10))  # warning | critical
    status: Mapped[str] = mapped_column(String(10), default="firing")  # firing | resolved
    value: Mapped[str] = mapped_column(String(40), default="")
    threshold: Mapped[str] = mapped_column(String(40), default="")
    message: Mapped[str] = mapped_column(String(255), default="")
    started_at = created()
    last_seen_at = mapped_column(DateTime, default=utcnow)
    resolved_at = mapped_column(DateTime, nullable=True)
    notified_at = mapped_column(DateTime, nullable=True)
    resolution_notified: Mapped[bool] = mapped_column(Boolean, default=False)


class Backup(Base):
    __tablename__ = "backups"
    id: Mapped[str] = pk("bak_")
    kind: Mapped[str] = mapped_column(String(16))  # postgres | accounting | settings
    status: Mapped[str] = mapped_column(String(12), default="running")  # running | completed | failed
    key: Mapped[str] = mapped_column(String(255), default="")
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    sha256: Mapped[str] = mapped_column(String(64), default="")
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    verified_at = mapped_column(DateTime, nullable=True)
    replica_key: Mapped[str] = mapped_column(String(255), default="")
    error: Mapped[str] = mapped_column(Text, default="")
    deleted_at = mapped_column(DateTime, nullable=True)
    created_at = created()
    finished_at = mapped_column(DateTime, nullable=True)


# =========================================================================== transverses
class SettingsVersion(Base):
    __tablename__ = "settings_versions"
    id: Mapped[str] = pk("set_")
    number: Mapped[int] = mapped_column(Integer, unique=True)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    reason: Mapped[str] = mapped_column(String(255), default="")
    created_at = created()


class AccessLog(Base):
    """Journal des accès techniques (applications, nœuds, jetons d'administration) — §15.4."""
    __tablename__ = "access_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    principal: Mapped[str] = mapped_column(String(48), index=True)  # app:<code> | node:<id> | admin | anonymous
    method: Mapped[str] = mapped_column(String(8))
    path: Mapped[str] = mapped_column(String(160))
    status: Mapped[int] = mapped_column(Integer)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    ip: Mapped[str] = mapped_column(String(64), default="")
    request_id: Mapped[str] = mapped_column(String(80), default="")
    at = mapped_column(DateTime, default=utcnow, index=True)


class EventLog(Base):
    """Journal structuré des événements techniques et erreurs (Logs & History, §11, §15.1)."""
    __tablename__ = "event_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    level: Mapped[str] = mapped_column(String(8), default="info")  # info | warning | error
    source: Mapped[str] = mapped_column(String(24), index=True)
    message: Mapped[str] = mapped_column(String(255))
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    ref_type: Mapped[str] = mapped_column(String(20), default="")
    ref_id: Mapped[str] = mapped_column(String(32), default="")
    at = mapped_column(DateTime, default=utcnow, index=True)


class AuditLog(Base):
    """Actions de l'administrateur — jamais de secret ni de mot de passe."""
    __tablename__ = "audit_logs"
    id: Mapped[str] = pk("aud_")
    actor: Mapped[str] = mapped_column(String(48), index=True)
    action: Mapped[str] = mapped_column(String(60), index=True)
    resource_type: Mapped[str] = mapped_column(String(30))
    resource_id: Mapped[str] = mapped_column(String(32), default="")
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    origin: Mapped[str] = mapped_column(String(80), default="")
    created_at = created()


class OutboxEvent(Base):
    """Transactional outbox : écrit dans la même transaction que l'opération (lu par le service comptable)."""
    __tablename__ = "outbox_events"
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String(36), unique=True)
    event_type: Mapped[str] = mapped_column(String(60), index=True)
    entity_id: Mapped[str] = mapped_column(String(64), default="")
    correlation_id: Mapped[str] = mapped_column(String(64), default="")
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    occurred_at = created()


class Counter(Base):
    __tablename__ = "document_counters"
    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[int] = mapped_column(Integer, default=0)


class JobRun(Base):
    __tablename__ = "job_runs"
    id: Mapped[str] = pk("job_")
    job: Mapped[str] = mapped_column(String(60))
    key: Mapped[str] = mapped_column(String(80), unique=True)
    status: Mapped[str] = mapped_column(String(10), default="running")
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    started_at = created()
    finished_at = mapped_column(DateTime, nullable=True)


Index("ix_requests_queue", InferenceRequest.status, InferenceRequest.kind, InferenceRequest.priority)
Index("ix_requests_app_created", InferenceRequest.app_id, InferenceRequest.created_at)
Index("ix_tasks_queue", Task.status, Task.requires, Task.priority)
Index("ix_metrics_job_step", TrainingMetric.job_id, TrainingMetric.step)
