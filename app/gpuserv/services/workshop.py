"""Workshop Cloud (readme_cons §5.1) : machines contributrices et rémunération des tâches réellement exécutées.

- une machine est rattachée à une application et à l'allocation GPU que l'utilisateur y a déclarée ;
- elle reçoit un jeton propre (haché), ne traite que des conversations de SON application, et seulement si
  cette application l'a autorisé (les validations restent sur les instances internes : un résultat d'une
  machine tierce ne peut pas décider d'une publication) ;
- le temps rémunéré est mesuré par le serveur (réservation → résultat), plafonné : la valeur déclarée par la
  machine n'est jamais crue ;
- la contribution est créditée à l'application par appel serveur à serveur authentifié et idempotent
  (référence unique) ; l'application crédite le compte de rémunération de son utilisateur.
"""
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select

from ..db import Session, lock_row
from ..models import ClientApp, Contribution, InferenceRequest, WorkerNode
from ..security import new_token, token_hash
from ..utils import DomainError, NotFound, utcnow
from . import apps, ratelimit, settings
from .common import audit, emit, event


def get(node_id):
    n = Session.get(WorkerNode, node_id or "")
    if not n:
        raise NotFound("Machine introuvable.")
    return n


def nodes(app_id=None):
    q = select(WorkerNode)
    if app_id:
        q = q.where(WorkerNode.app_id == app_id)
    return Session.scalars(q.order_by(WorkerNode.created_at.desc())).all()


def enroll(app, form, actor="admin"):
    """Rattache une machine (allocation déclarée dans l'application). Le jeton n'est affiché qu'une fois."""
    name = (form.get("name") or "").strip()[:80]
    allocation = (form.get("allocation_id") or "").strip()[:40]
    contributor = (form.get("contributor_ref") or form.get("user_id") or "").strip()[:40]
    if len(name) < 2 or not (allocation or contributor):
        raise DomainError("Nom de la machine et allocation (ou contributeur) requis.")
    for v in (allocation, contributor):
        if v and not all(c.isalnum() or c in "-_:." for c in v):
            raise DomainError("Identifiant d'allocation ou de contributeur invalide.")
    try:
        vram = max(0, min(int(form.get("vram_mb") or 0), 1024 * 1024))
    except ValueError:
        raise DomainError("Mémoire GPU invalide.")
    raw, prefix, digest = new_token("ygnode")
    n = WorkerNode(app_id=app.id, allocation_id=allocation, contributor_ref=contributor, name=name, prefix=prefix,
                   token_hash=digest, gpu_model=(form.get("gpu_model") or "")[:80], vram_mb=vram)
    Session.add(n)
    Session.flush()
    audit("workshop.node_enrolled", "node", n.id, actor=actor, app=app.code)
    return n, raw


def set_status(n, status):
    if status not in ("active", "paused", "revoked") or n.status == "revoked":
        raise DomainError("Action invalide.")
    n.status = status
    audit(f"workshop.node_{status}", "node", n.id)


def authenticate(raw):
    if not raw or not raw.startswith("ygnode_") or len(raw) > 200:
        return None
    n = Session.scalar(select(WorkerNode).where(WorkerNode.token_hash == token_hash(raw)))
    if not n or n.status == "revoked":
        return None
    app = Session.get(ClientApp, n.app_id)
    if not app or app.status != "active":
        return None
    n.last_seen_at = utcnow()
    return n


def claim(n, wait=True):
    """Réserve une conversation en attente de l'application de la machine (attente longue courte)."""
    if n.status != "active":
        return None
    app = Session.get(ClientApp, n.app_id)
    if not app.allow_external_nodes:
        return None
    w = settings.section("workshop")
    deadline = utcnow() + timedelta(seconds=int(w["claim_wait_seconds"]) if wait else 0)
    while True:
        req = Session.scalar(lock_row(
            select(InferenceRequest).where(InferenceRequest.app_id == n.app_id, InferenceRequest.route == "workshop",
                                           InferenceRequest.status == "queued", InferenceRequest.kind == "chat")
            .order_by(InferenceRequest.created_at).limit(1), skip_locked=True))
        if req is not None:
            req.status, req.node_id, req.claimed_at, req.started_at = "running", n.id, utcnow(), utcnow()
            Session.commit()
            p = req.payload or {}
            return {"task_id": req.id, "kind": "chat", "messages": p.get("messages", []),
                    "max_tokens": p.get("max_tokens", 1024), "temperature": p.get("temperature", 0.4),
                    "deadline_seconds": int(w["max_task_seconds"])}
        Session.commit()
        if utcnow() >= deadline:
            return None
        ratelimit.wait(f"workshop:{n.app_id}", 2)


def submit(n, task_id, body):
    """Résultat d'une machine : contrôlé, mesuré par le serveur, puis rémunéré."""
    req = Session.scalar(lock_row(select(InferenceRequest).where(InferenceRequest.id == str(task_id or ""))))
    if not req or req.node_id != n.id or req.kind != "chat":
        raise NotFound("Tâche inconnue pour cette machine.")
    if req.status != "running":
        raise DomainError("Tâche déjà clôturée (délai dépassé ou résultat déjà reçu).")
    w = settings.section("workshop")
    elapsed_ms = int((utcnow() - req.claimed_at).total_seconds() * 1000)
    if elapsed_ms > int(w["max_task_seconds"]) * 1000:
        req.status, req.error, req.completed_at = "failed", "Délai dépassé par la machine contributrice", utcnow()
        n.tasks_failed += 1
        return {"accepted": False, "reason": "deadline"}
    text = body.get("text") if isinstance(body, dict) else None
    if not isinstance(text, str) or not text.strip() or len(text) > 20000:
        req.status, req.error, req.completed_at = "failed", "Réponse invalide de la machine contributrice", utcnow()
        n.tasks_failed += 1
        return {"accepted": False, "reason": "invalid"}

    def _int(key, cap):
        try:
            return max(0, min(int(body.get(key) or 0), cap))
        except (TypeError, ValueError):
            return 0
    req.tokens_in, req.tokens_out = _int("tokens_in", 200000), _int("tokens_out", 20000)
    req.result = {"text": text.strip()}
    req.gpu_ms, req.status, req.completed_at, req.engine = elapsed_ms, "completed", utcnow(), "workshop"
    req.model = f"workshop:{n.id}"
    n.tasks_done += 1
    amount = (Decimal(str(w["rate_per_gpu_hour"])) * Decimal(elapsed_ms) / Decimal(3600000)).quantize(Decimal("0.01"))
    if amount > 0:
        c = Contribution(node_id=n.id, app_id=n.app_id, request_id=req.id, reference=f"ygpu-ctb-{req.id}",
                         gpu_ms=elapsed_ms, amount=amount, next_at=utcnow())
        Session.add(c)
        app = Session.get(ClientApp, n.app_id)
        emit("contribution.accrued", c.reference, amount=amount, number=c.reference,
             dims={"scope_id": app.code, "party_id": n.id, "category": "chat"})
    return {"accepted": True, "gpu_ms": elapsed_ms, "amount": str(amount)}


def expire_claims():
    """Une machine qui ne répond pas : la tâche est clôturée en échec (la conversation a déjà expiré côté API)."""
    w = settings.section("workshop")
    limit = utcnow() - timedelta(seconds=int(w["max_task_seconds"]))
    n = 0
    for req in Session.scalars(lock_row(select(InferenceRequest).where(
            InferenceRequest.route == "workshop", InferenceRequest.status.in_(("running", "queued")),
            InferenceRequest.created_at < limit), skip_locked=True)).all():
        req.status, req.error, req.completed_at = "failed", "Aucune réponse de machine contributrice", utcnow()
        if req.node_id:
            node = Session.get(WorkerNode, req.node_id)
            if node:
                node.tasks_failed += 1
        n += 1
    return n


def push_contributions(limit=50):
    """Crédit des contributions auprès des applications (idempotent : référence unique, rejouable)."""
    now = utcnow()
    sent = 0
    rows = Session.scalars(lock_row(select(Contribution).where(
        Contribution.status == "pending", (Contribution.next_at.is_(None)) | (Contribution.next_at <= now))
        .limit(limit), skip_locked=True)).all()
    for c in rows:
        app = Session.get(ClientApp, c.app_id)
        node = Session.get(WorkerNode, c.node_id)
        body = {"reference": c.reference, "amount": str(c.amount), "allocation_id": node.allocation_id or None,
                "user_id": node.contributor_ref or None, "gpu_seconds": round(c.gpu_ms / 1000, 3), "task": "chat",
                "gpu": node.gpu_model, "tasks": 1, "period": c.created_at.date().isoformat()}
        c.attempts += 1
        try:
            status, data = apps.call_app(app, "POST", app.contribution_path or "/api/v1/gpu/contributions", body)
        except DomainError as exc:
            c.error = str(exc)[:255]
            c.next_at = now + timedelta(minutes=min(2 ** c.attempts, 720))
            continue
        if status in (200, 201):
            c.status, c.sent_at, c.error = "sent", now, ""
            sent += 1
        elif status in (400, 404, 409, 422):
            # Allocation révoquée ou contributeur inconnu : définitif, la machine est suspendue.
            c.status, c.error = "failed", f"Refus de l'application (HTTP {status})"
            node.status = "paused" if node.status == "active" else node.status
            emit("contribution.cancelled", c.reference, amount=c.amount, number=c.reference,
                 dims={"scope_id": app.code, "party_id": node.id, "category": "chat"})
            event("workshop", f"Contribution refusée par {app.code} : machine suspendue", "warning", "node", node.id)
        else:
            c.error = f"HTTP {status}"
            c.next_at = now + timedelta(minutes=min(2 ** c.attempts, 720))
    return sent


def contributions(app_id=None, limit=200):
    q = select(Contribution)
    if app_id:
        q = q.where(Contribution.app_id == app_id)
    return Session.scalars(q.order_by(Contribution.created_at.desc()).limit(limit)).all()
