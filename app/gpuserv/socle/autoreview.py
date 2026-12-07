"""Validation automatique par l'IA de Y-GPU de tout élément créé ou modifié (structures, établissements, boutiques,
produits, profils, contenus…), commune à tous les projets Cons.

Principe :
- le projet déclare ses entités (``register``) : champs textuels utiles, champs image, propriétaire, libellé ;
- à chaque ``flush``, toute création ou modification d'un champ déclaré ouvre (ou relance) une revue ``ai_reviews`` ;
- le worker (``process``) envoie l'élément à Y-GPU (modèle de validation multimodal Qwen3.5-4B + mmproj) avec le
  contexte du site, suit l'analyse, puis avise le propriétaire et la modération si l'élément est refusé ou douteux.

Contrôles demandés au modèle (consignes côté Y-GPU) : l'élément relève-t-il du site (ex. pas de véhicule sur Y-Food) ?
la photo correspond-elle grossièrement à la description (un plat n'est pas décrit comme un véhicule) ? Aucune analyse
fine (marque, modèle, ingrédients…) n'est demandée. La décision reste au projet : la revue est une proposition.
"""
import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import JSON, DateTime, Integer, String, event, inspect, select
from sqlalchemy.orm import Mapped, mapped_column

from . import ai_review

log = logging.getLogger("cons.autoreview")
REGISTRY = {}          # classe → réglages
CONFIG = {"prefix": "cons", "site": "", "notify": None, "moderators": None, "link": None}
STATUS_LABELS = {"queued": "En attente d'envoi", "pending": "Analyse en cours", "accepted": "Validé par l'IA",
                 "review_required": "À vérifier", "rejected": "Refusé par l'IA", "disabled": "IA non configurée",
                 "failed": "Analyse impossible",
                 "unavailable": "En attente de Y-GPU"}
_MODEL = {}


def _now():
    """UTC naïf (convention des bases Cons)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def make_model(Base):
    """Table ``ai_reviews`` (une ligne par élément, relancée à chaque modification significative)."""
    if "model" in _MODEL:
        return _MODEL["model"]

    class AIReview(Base):
        __tablename__ = "ai_reviews"
        id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
        entity_type: Mapped[str] = mapped_column(String(40), index=True)
        entity_id: Mapped[str] = mapped_column(String(64), index=True)
        operation: Mapped[str] = mapped_column(String(10), default="CREATE")
        revision: Mapped[int] = mapped_column(Integer, default=1)
        fingerprint: Mapped[str] = mapped_column(String(64), default="")
        status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
        review: Mapped[dict] = mapped_column(JSON, default=dict)
        result: Mapped[dict] = mapped_column(JSON, default=dict)
        attempts: Mapped[int] = mapped_column(Integer, default=0)
        next_attempt_at = mapped_column(DateTime, nullable=True)
        created_at = mapped_column(DateTime, default=_now)
        updated_at = mapped_column(DateTime, default=_now, onupdate=_now)

    _MODEL["model"] = AIReview
    return AIReview


def configure(prefix, site, notify=None, moderators=None, link=None):
    """prefix : préfixe des identifiants de requête ; site : description du site (contexte de validation) ;
    notify(user_id, title, body, link) ; moderators() → [user_id] ; link(entity_type, obj) → URL interne."""
    CONFIG.update(prefix=prefix, site=site, notify=notify, moderators=moderators, link=link)


def register(cls, entity_type, label, fields, images=(), owner=None, title=None, category=None):
    """fields : {attribut: libellé} des textes examinés ; images : attributs contenant une clé ou une liste de clés
    de fichiers ; owner(obj) → user_id à aviser ; title(obj) → nom affiché ; category(obj) → catégorie déclarée."""
    REGISTRY[cls] = {"type": entity_type, "label": label, "fields": dict(fields), "images": tuple(images),
                     "owner": owner, "title": title, "category": category}


# ------------------------------------------------------------------ détection des créations / modifications
def _watched(obj):
    for cls, spec in REGISTRY.items():
        if isinstance(obj, cls):
            return spec
    return None


def _changed(obj, spec):
    state = inspect(obj)
    for attr in list(spec["fields"]) + list(spec["images"]):
        if attr in state.attrs and state.attrs[attr].history.has_changes():
            return True
    return False


def _before_flush(session, flush_context, instances):
    pending = session.info.setdefault("autoreview", {})
    for obj in list(session.new):
        spec = _watched(obj)
        if spec:
            pending[id(obj)] = (obj, spec, "CREATE")
    for obj in list(session.dirty):
        spec = _watched(obj)
        if spec and id(obj) not in pending and session.is_modified(obj) and _changed(obj, spec):
            pending[id(obj)] = (obj, spec, "UPDATE")


def _after_flush_postexec(session, flush_context):
    pending = session.info.pop("autoreview", None)
    if not pending or "model" not in _MODEL:
        return
    AIReview = _MODEL["model"]
    for obj, spec, operation in pending.values():
        entity_id = str(getattr(obj, "id", "") or "")
        if not entity_id or inspect(obj).deleted:
            continue
        fp = _fingerprint(obj, spec)
        row = session.scalar(select(AIReview).where(AIReview.entity_type == spec["type"],
                                                    AIReview.entity_id == entity_id))
        if row is None:
            session.add(AIReview(entity_type=spec["type"], entity_id=entity_id, operation=operation,
                                 fingerprint=fp, status="queued", next_attempt_at=_now()))
        elif row.fingerprint != fp:
            row.revision, row.operation, row.fingerprint = row.revision + 1, operation, fp
            row.status, row.review, row.result, row.attempts = "queued", {}, {}, 0
            row.next_attempt_at = _now()


def install(Session):
    """Branche la détection sur la fabrique de sessions du projet (à appeler une fois)."""
    factory = getattr(Session, "session_factory", Session)
    if getattr(factory, "_cons_autoreview", False):
        return
    event.listen(factory, "before_flush", _before_flush)
    event.listen(factory, "after_flush_postexec", _after_flush_postexec)
    factory._cons_autoreview = True


# ------------------------------------------------------------------ préparation et envoi à Y-GPU
def _keys(obj, spec):
    keys = []
    for attr in spec["images"]:
        v = getattr(obj, attr, None)
        if isinstance(v, str) and v:
            keys.append(v)
        elif isinstance(v, (list, tuple)):
            keys += [x if isinstance(x, str) else (x or {}).get("key", "") for x in v]
    return [k for k in keys if k and not k.startswith(("http://", "https://", "data:"))][:6]


def _texts(obj, spec):
    out = {}
    for attr, label in spec["fields"].items():
        v = getattr(obj, attr, None)
        if isinstance(v, (list, tuple)):
            v = ", ".join(str(x) for x in v if x)
        elif isinstance(v, dict):
            v = json.dumps(v, ensure_ascii=False)
        if v not in (None, ""):
            out[label] = str(v)[:2000]
    return out


def _fingerprint(obj, spec):
    raw = json.dumps({"t": _texts(obj, spec), "i": _keys(obj, spec)}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def _title(obj, spec):
    try:
        return (spec["title"](obj) if spec["title"] else getattr(obj, "name", "") or getattr(obj, "title", "")) or ""
    except Exception:  # noqa: BLE001 — un libellé manquant ne bloque jamais la revue
        return ""


def build(obj, spec, row):
    texts = _texts(obj, spec)
    category = ""
    if spec["category"]:
        try:
            category = spec["category"](obj) or ""
        except Exception:  # noqa: BLE001
            category = ""
    entity = {"type": spec["type"], "id": row.entity_id, "version": row.revision,
              "description": "\n".join(f"{k} : {v}" for k, v in texts.items())[:8000],
              "texts": [f"{k} : {v}" for k, v in texts.items()][:30],
              "data": {"nature": spec["label"], "titre": _title(obj, spec)},
              "images": ai_review.media(_keys(obj, spec))}
    context = {"operation": row.operation, "task": "coherence", "category": category or spec["label"],
               "site_context": CONFIG["site"]}
    return entity, context


def _decision(result):
    status = str((result or {}).get("status") or "").lower()
    return status if status in ("accepted", "review_required", "rejected") else "review_required"


def _alert(row, obj, spec, status, result):
    notify, mods = CONFIG.get("notify"), CONFIG.get("moderators")
    if not notify or status == "accepted":
        return
    name = _title(obj, spec) or spec["label"]
    issues = "; ".join((result or {}).get("detected_issues") or [])[:400] or (result or {}).get("summary") or ""
    title = (f"{spec['label'].capitalize()} « {name} » refusé par l'IA" if status == "rejected"
             else f"{spec['label'].capitalize()} « {name} » à vérifier")
    body = issues or "L'élément ne semble pas correspondre au site ou sa photo ne correspond pas à sa description."
    link = ""
    if CONFIG.get("link"):
        try:
            link = CONFIG["link"](spec["type"], obj) or ""
        except Exception:  # noqa: BLE001
            link = ""
    targets = set()
    if spec["owner"]:
        try:
            targets.add(spec["owner"](obj))
        except Exception:  # noqa: BLE001
            pass
    if mods:
        targets |= set(mods() or [])
    for uid in filter(None, targets):
        notify(uid, title, body, link)


def process(Session, limit=10):
    """Worker : envoie les revues en attente et relit les analyses en cours. Idempotent ; jamais d'exception réseau."""
    if "model" not in _MODEL:
        return 0
    AIReview = _MODEL["model"]
    classes = {spec["type"]: (cls, spec) for cls, spec in REGISTRY.items()}
    now, done = _now(), 0
    rows = Session.scalars(select(AIReview).where(
        AIReview.status.in_(("queued", "pending", "unavailable")),
        (AIReview.next_attempt_at.is_(None)) | (AIReview.next_attempt_at <= now))
        .order_by(AIReview.next_attempt_at).limit(limit)).all()
    for row in rows:
        cls, spec = classes.get(row.entity_type, (None, None))
        obj = Session.get(cls, row.entity_id) if cls else None
        if obj is None:
            Session.delete(row)
            continue
        request_id = f"{CONFIG['prefix']}-{row.entity_type}-{row.entity_id}-r{row.revision}"[:80]
        current = dict(row.review or {})
        current.pop("attempts", None)  # Y-GPU momentanément indisponible : on réessaie sans jamais abandonner
        review = ai_review.advance(current, lambda: build(obj, spec, row), request_id)
        row.review, row.attempts = review, row.attempts + 1
        state = review.get("state")
        if state == "done":
            row.result = review.get("result") or {}
            row.status = _decision(row.result)
            row.next_attempt_at = None
            _alert(row, obj, spec, row.status, row.result)
        elif state == "pending":
            row.status, row.next_attempt_at = "pending", now + timedelta(seconds=15)
        elif state in ("refused", "disabled"):
            row.status, row.next_attempt_at = ("failed" if state == "refused" else "disabled"), None
        else:  # unavailable : Y-GPU injoignable ou sans instance, nouvel essai plus tard (jamais abandonné)
            row.status = "unavailable"
            row.next_attempt_at = now + timedelta(seconds=min(1800, 30 * 2 ** min(row.attempts, 6)))
        done += 1
    return done


def status_of(Session, entity_type, entity_id):
    if "model" not in _MODEL:
        return None
    AIReview = _MODEL["model"]
    return Session.scalar(select(AIReview).where(AIReview.entity_type == entity_type,
                                                 AIReview.entity_id == str(entity_id)))


def recent(Session, limit=200, status=None):
    if "model" not in _MODEL:
        return []
    AIReview = _MODEL["model"]
    q = select(AIReview).order_by(AIReview.updated_at.desc()).limit(limit)
    if status:
        q = q.where(AIReview.status == status)
    return Session.scalars(q).all()
