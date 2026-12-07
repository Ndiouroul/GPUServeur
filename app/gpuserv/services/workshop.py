"""Machines internes (application desktop Y-GPU) : renfort du serveur GPU vast.ai.

Circuit d'une validation (ex. Yessal-Gui / Y-Thioune) :
  application web → Y-GPU (vast.ai) → file trop longue → machine interne (GPU de l'ordinateur)
  → réponse à Y-GPU → contrôle et normalisation → rappel signé à l'application, qui décide.

- les machines sont des ordinateurs de l'entreprise, enrôlés depuis le tableau de bord de Y-GPU : jeton propre
  (haché, affiché une seule fois), révocable ; aucune rémunération ;
- une machine sert toutes les applications, pour les capacités qu'on lui a données (conversation, validation) ;
- Y-GPU prépare lui-même la tâche (consignes, texte, images déjà contrôlées) : la machine n'accède jamais aux
  applications ni à leurs fichiers, et ne reçoit que ce qui est nécessaire au calcul ;
- la réponse d'une machine n'est jamais reprise telle quelle : une validation est normalisée exactement comme
  celle du serveur ; une réponse invalide ou tardive renvoie la demande dans la file du serveur ;
- la décision finale reste celle de l'application.
"""
from datetime import timedelta

from sqlalchemy import func, or_, select

from ..db import Session, lock_row
from ..models import ClientApp, InferenceRequest, WorkerNode
from ..security import new_token, token_hash
from ..utils import DomainError, NotFound, utcnow
from . import imagefetch, ratelimit, settings
from .common import audit, event

CAPABILITIES = {"chat": "Conversations", "validate": "Validations"}


def _cfg():
    return settings.section("workshop")


def get(node_id):
    n = Session.get(WorkerNode, node_id or "")
    if not n:
        raise NotFound("Machine introuvable.")
    return n


def nodes():
    return Session.scalars(select(WorkerNode).order_by(WorkerNode.created_at.desc())).all()


def _caps(form):
    raw = form.getlist("capabilities") if hasattr(form, "getlist") else form.get("capabilities")
    if isinstance(raw, str):
        raw = raw.replace(",", " ").split()
    caps = [c for c in (raw or []) if c in CAPABILITIES]
    return caps or list(CAPABILITIES)


def enroll(form, actor="admin"):
    """Ajoute un ordinateur interne. Le jeton (à saisir dans l'application desktop) n'est affiché qu'une fois."""
    name = (form.get("name") or "").strip()[:80]
    if len(name) < 2:
        raise DomainError("Nommez l'ordinateur (ex. « Poste compta 2 »).")
    raw, prefix, digest = new_token("ygnode")
    n = WorkerNode(name=name, prefix=prefix, token_hash=digest, capabilities=_caps(form),
                   location=(form.get("location") or "").strip()[:80])
    Session.add(n)
    Session.flush()
    audit("node.enrolled", "node", n.id, actor=actor, capabilities=n.capabilities)
    return n, raw


def update(n, form):
    if n.status == "revoked":
        raise DomainError("Machine révoquée.")
    n.capabilities = _caps(form)
    n.location = (form.get("location") or n.location or "").strip()[:80]
    audit("node.updated", "node", n.id, capabilities=n.capabilities)


def set_status(n, status):
    if status not in ("active", "paused", "revoked") or n.status == "revoked":
        raise DomainError("Action invalide.")
    n.status = status
    if status != "active":
        _release(n, "Machine suspendue ou révoquée")
    audit(f"node.{status}", "node", n.id)


def authenticate(raw):
    if not raw or not raw.startswith("ygnode_") or len(raw) > 200:
        return None
    n = Session.scalar(select(WorkerNode).where(WorkerNode.token_hash == token_hash(raw)))
    if not n or n.status == "revoked":
        return None
    n.last_seen_at = utcnow()
    return n


def heartbeat(n, data):
    """L'application desktop signale sa présence et décrit sa machine (valeurs bornées, purement informatives)."""
    if not isinstance(data, dict):
        return
    try:
        if data.get("vram_mb") is not None:
            n.vram_mb = max(0, min(int(data["vram_mb"]), 1024 * 1024))
    except (TypeError, ValueError):
        pass
    for field, size in (("gpu_model", 80), ("engine", 80), ("agent_version", 20)):
        if isinstance(data.get(field), str):
            setattr(n, field, data[field].strip()[:size])


def online(capability=None):
    """Au moins une machine active, vue récemment, capable de la tâche ?"""
    limit = utcnow() - timedelta(seconds=int(_cfg()["online_seconds"]))
    rows = Session.scalars(select(WorkerNode).where(WorkerNode.status == "active",
                                                    WorkerNode.last_seen_at >= limit)).all()
    return [n for n in rows if capability is None or capability in (n.capabilities or list(CAPABILITIES))]


# =========================================================================== débordement des validations
def offload_validations():
    """File du serveur trop longue (ou demande qui attend trop) → la demande est confiée aux machines internes.

    La tâche est préparée ici : consignes et contenu identiques à ceux du serveur, images téléchargées et contrôlées
    par Y-GPU (hôtes autorisés, taille, type). Retourne le nombre de demandes confiées."""
    from . import inference
    machines = online("validate")
    if not machines:
        return 0
    w = _cfg()
    threshold, wait = int(w["overflow_queue"]), int(w["overflow_wait_seconds"])
    old = utcnow() - timedelta(seconds=wait)
    queued = Session.scalars(lock_row(select(InferenceRequest).where(
        InferenceRequest.kind == "validate", InferenceRequest.status == "queued",
        InferenceRequest.route != "workshop")
        .order_by(InferenceRequest.priority, InferenceRequest.created_at).limit(threshold + 4 * len(machines)),
        skip_locked=True)).all()
    moved = 0
    for i, req in enumerate(queued):
        if i < threshold and req.created_at > old:
            continue  # le serveur la prendra : la file reste courte
        app = Session.get(ClientApp, req.app_id)
        if app is None or app.status != "active":
            continue
        payload = dict(req.payload or {})
        entity, context = payload.get("entity") or {}, payload.get("context") or {}
        images, refused = [], []
        limit = int(inference._cfg()["max_image_mb"]) * 1024 * 1024
        for im in entity.get("images") or []:
            try:
                images.append(imagefetch.fetch(app, im, limit))
            except imagefetch.ImageRejected as exc:
                refused.append(str(exc))
        payload["node_task"] = {"messages": inference.validation_messages(app, entity, context, images),
                                "images": len(images), "refused": refused[:8],
                                "max_tokens": 2000 if context.get("task") == "document" else 900}
        req.payload = payload
        req.route, req.node_id = "workshop", None
        moved += 1
    if moved:
        ratelimit.wake("workshop")
        event("workshop", f"{moved} validation(s) confiée(s) aux machines internes (file du serveur trop longue)",
              "info", "queue", "validate")
    return moved


# =========================================================================== protocole de l'application desktop
def claim(n, wait=True):
    """Réserve la plus ancienne tâche confiée aux machines internes, selon les capacités de la machine."""
    if n.status != "active":
        return None
    caps = n.capabilities or list(CAPABILITIES)
    kinds = [k for k in ("validate", "chat") if k in caps]
    if not kinds:
        return None
    w = _cfg()
    deadline = utcnow() + timedelta(seconds=int(w["claim_wait_seconds"]) if wait else 0)
    while True:
        req = Session.scalar(lock_row(
            select(InferenceRequest).where(InferenceRequest.route == "workshop", InferenceRequest.status == "queued",
                                           InferenceRequest.kind.in_(kinds))
            .order_by(InferenceRequest.priority, InferenceRequest.created_at).limit(1), skip_locked=True))
        if req is not None:
            req.status, req.node_id, req.claimed_at, req.started_at = "running", n.id, utcnow(), utcnow()
            Session.commit()
            p = req.payload or {}
            if req.kind == "validate":
                t = p.get("node_task") or {}
                return {"task_id": req.id, "kind": "validate", "messages": t.get("messages", []),
                        "max_tokens": int(t.get("max_tokens") or 900), "temperature": 0.1, "json": True,
                        "deadline_seconds": int(w["max_task_seconds"])}
            return {"task_id": req.id, "kind": "chat", "messages": p.get("messages", []),
                    "max_tokens": p.get("max_tokens", 1024), "temperature": p.get("temperature", 0.4), "json": False,
                    "deadline_seconds": int(w["max_task_seconds"])}
        Session.commit()
        if utcnow() >= deadline:
            return None
        ratelimit.wait("workshop", 2)


def _int(body, key, cap):
    try:
        return max(0, min(int(body.get(key) or 0), cap))
    except (TypeError, ValueError):
        return 0


def _back_to_server(req, reason):
    """Une validation que la machine n'a pas menée à bien repart dans la file du serveur (rien n'est perdu).
    Chaque échec compte dans la limite de tentatives : au-delà, la demande est clôturée en échec (rappel envoyé)."""
    from . import inference
    payload = dict(req.payload or {})
    payload.pop("node_task", None)
    req.payload = payload
    req.attempts += 1
    if req.attempts >= int(inference._cfg()["max_attempts"]):
        req.status, req.error, req.completed_at, req.node_id = "failed", reason[:255], utcnow(), None
        inference.record_usage(req)
        return
    req.route, req.status, req.node_id, req.error = "internal", "queued", None, reason[:255]
    req.next_attempt_at = utcnow()


def submit(n, task_id, body):
    """Résultat d'une machine : contrôlé, mesuré par le serveur, puis transmis comme un résultat du serveur."""
    from . import inference
    req = Session.scalar(lock_row(select(InferenceRequest).where(InferenceRequest.id == str(task_id or ""))))
    if not req or req.node_id != n.id or req.route != "workshop":
        raise NotFound("Tâche inconnue pour cette machine.")
    if req.status != "running":
        raise DomainError("Tâche déjà clôturée (délai dépassé ou résultat déjà reçu).")
    w = _cfg()
    elapsed_ms = int((utcnow() - req.claimed_at).total_seconds() * 1000)
    text = body.get("text") if isinstance(body, dict) else None
    late = elapsed_ms > int(w["max_task_seconds"]) * 1000
    invalid = not isinstance(text, str) or not text.strip() or len(text) > 40000
    if late or invalid:
        n.tasks_failed += 1
        reason = "Délai dépassé par la machine interne" if late else "Réponse invalide de la machine interne"
        if req.kind == "validate":
            _back_to_server(req, reason)
        else:
            req.status, req.error, req.completed_at = "failed", reason, utcnow()
        return {"accepted": False, "reason": "deadline" if late else "invalid"}
    out = {"tokens_in": _int(body, "tokens_in", 200000), "tokens_out": _int(body, "tokens_out", 40000)}
    model = f"node:{n.name}"[:80]
    if req.kind == "validate":
        raw = inference._first_json(text)
        if not isinstance(raw, dict):
            n.tasks_failed += 1
            _back_to_server(req, "Analyse non structurée (machine interne)")
            return {"accepted": False, "reason": "unstructured"}
        p = req.payload or {}
        t = p.get("node_task") or {}
        entity, context = p.get("entity") or {}, p.get("context") or {}
        result = inference.validation_result(raw, entity, context, int(t.get("images") or 0), t.get("refused") or ())
        req.latency_ms = int((utcnow() - req.created_at).total_seconds() * 1000)
        inference.complete_validation(req, Session.get(ClientApp, req.app_id), result, out, "node", model,
                                      gpu_ms=elapsed_ms)
        payload = dict(req.payload or {})
        payload.pop("node_task", None)  # images et consignes : inutiles une fois le résultat obtenu
        req.payload = payload
    else:
        req.tokens_in, req.tokens_out = out["tokens_in"], out["tokens_out"]
        req.result = {"text": text.strip()}
        req.gpu_ms, req.status, req.completed_at, req.engine = elapsed_ms, "completed", utcnow(), "node"
        req.model = model
    n.tasks_done += 1
    return {"accepted": True, "gpu_ms": elapsed_ms}


def _release(n, reason):
    """Tâches en cours d'une machine suspendue : les validations reviennent au serveur."""
    for req in Session.scalars(lock_row(select(InferenceRequest).where(
            InferenceRequest.node_id == n.id, InferenceRequest.status == "running"), skip_locked=True)).all():
        if req.kind == "validate":
            _back_to_server(req, reason)
        else:
            req.status, req.error, req.completed_at = "failed", reason, utcnow()


def expire_claims():
    """Machine qui ne répond pas : validation rendue au serveur ; conversation clôturée (déjà expirée côté API)."""
    w = _cfg()
    limit = utcnow() - timedelta(seconds=int(w["max_task_seconds"]))
    count = 0
    rows = Session.scalars(lock_row(select(InferenceRequest).where(
        InferenceRequest.route == "workshop",
        or_(InferenceRequest.status == "running", InferenceRequest.status == "queued"),
        or_(InferenceRequest.claimed_at < limit,
            (InferenceRequest.claimed_at.is_(None)) & (InferenceRequest.created_at < limit - timedelta(minutes=10)))),
        skip_locked=True)).all()
    for req in rows:
        if req.node_id:
            node = Session.get(WorkerNode, req.node_id)
            if node:
                node.tasks_failed += 1
        if req.kind == "validate":
            _back_to_server(req, "Aucune réponse de la machine interne")
        else:
            req.status, req.error, req.completed_at = "failed", "Aucune réponse de machine interne", utcnow()
        count += 1
    return count


def overview():
    q = lambda *c: Session.scalar(select(func.count()).select_from(InferenceRequest).where(*c)) or 0  # noqa: E731
    since = utcnow() - timedelta(hours=24)
    return {"waiting": q(InferenceRequest.route == "workshop", InferenceRequest.status == "queued"),
            "running": q(InferenceRequest.route == "workshop", InferenceRequest.status == "running"),
            "done_24h": q(InferenceRequest.engine == "node", InferenceRequest.status == "completed",
                          InferenceRequest.completed_at >= since),
            "server_queue": q(InferenceRequest.kind == "validate", InferenceRequest.status == "queued",
                              InferenceRequest.route != "workshop")}

