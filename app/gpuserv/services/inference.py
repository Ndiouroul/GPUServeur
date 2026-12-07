"""Inference Manager côté requêtes (README §6, §10, §15.2 ; readme_cons §10.3, §11).

- conversation (priorité 1) : transmise directement à une instance disponible, sans file d'attente ;
- validation multimodale (priorité 2) : mise en file, traitée tout de suite si une instance est libre, sinon
  par le worker ; résultat par interrogation (GET) ou rappel signé ;
- chaque requête a un identifiant unique ; un client qui réessaie avec le même ``request_id`` (validation) ou la
  même clé d'idempotence (conversation) n'est jamais traité ni facturé deux fois ;
- facturation à l'usage, jamais pour un échec ni pour le moteur local de repli.
Y-GPU ne prend aucune décision métier : le statut de validation est une recommandation, la décision finale
appartient à l'application (§6.3).
"""
import json
import logging
import re
import time
import uuid
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from ..db import Session, lock_row
from ..security import instance_key
from ..engines import EngineError, EngineUnavailable, local as local_engine, rustingstrata
from ..models import ClientApp, Conversation, Instance, InferenceRequest, ModelEntry, ModelVersion, UsageDaily
from ..utils import DomainError, NotFound, utcnow
from . import apps, imagefetch, ratelimit, settings
from .common import event

log = logging.getLogger("gpuserv.inference")
ROLES = {"user", "assistant", "system"}
SEVERITY = {"LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}
COHERENCE = ("COHERENT", "PARTIAL", "INCOHERENT", "UNKNOWN")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")


class Unavailable(DomainError):
    status = 503


def _cfg():
    return settings.section("inference")


# =========================================================================== routage
def _model_of(inst):
    v = Session.get(ModelVersion, inst.model_version_id) if inst.model_version_id else None
    return (Session.get(ModelEntry, v.model_id) if v else None), v


def candidates(app, kind):
    """Instances en service pour l'application : spécialisées d'abord, puis partagées ; moteur local en dernier."""
    rows = Session.scalars(select(Instance).where(Instance.kind == kind, Instance.status == "running")).all()
    out = []
    for inst in rows:
        if inst.app_codes and app.code not in inst.app_codes:
            continue
        model, _ = _model_of(inst)
        if app.model_ids and model is not None and model.id not in app.model_ids:
            continue
        if model is not None and model.app_code and model.app_code != app.code:
            continue  # un modèle spécialisé ne sert que son application (§7.4)
        rank = (2 if inst.engine == "local" else 0) + (0 if inst.app_codes else 1)
        out.append((rank, inst.created_at, inst))
    return [i for _, _, i in sorted(out, key=lambda t: (t[0], t[1]))]


def _capacity(inst):
    return max(1, int((inst.params or {}).get("parallel", 2)))


def acquire(app, kind, wait_seconds=0):
    """(instance, jeton de créneau) ou (None, None) si aucune instance n'a de place dans le délai."""
    deadline = time.monotonic() + max(0, wait_seconds)
    while True:
        insts = candidates(app, kind)
        if not insts:
            return None, None
        for inst in insts:
            if inst.engine == "local":
                return inst, None
            tok = ratelimit.acquire_slot(inst.id, _capacity(inst))
            if tok:
                return inst, tok
        if time.monotonic() >= deadline:
            return None, None
        time.sleep(0.25)


def _served_model(inst):
    """Identifiant exact annoncé par RustingStrata (/v1/models), sinon le nom de la version."""
    return (inst.stats or {}).get("served_model") or _model_name(inst)


def _model_name(inst):
    model, v = _model_of(inst)
    if inst.engine == "local":
        return "local"
    return f"{model.slug}@v{v.number}" if model and v else inst.name


# =========================================================================== consommation et facturation
def _usage_row(app_id, day):
    row = Session.scalar(lock_row(select(UsageDaily).where(UsageDaily.app_id == app_id, UsageDaily.day == day)))
    if row is None:
        try:
            with Session.begin_nested():
                row = UsageDaily(app_id=app_id, day=day)
                Session.add(row)
                Session.flush()
        except IntegrityError:
            row = Session.scalar(lock_row(select(UsageDaily).where(UsageDaily.app_id == app_id,
                                                                  UsageDaily.day == day)))
    return row


def price(req):
    """Montant à facturer pour une requête réussie (0 pour le moteur local)."""
    if req.status != "completed" or req.engine == "local":
        return Decimal("0")
    p = settings.section("pricing")
    if req.kind == "chat":
        amount = Decimal(str(p["chat_per_1k_tokens"])) * Decimal(req.tokens_in + req.tokens_out) / 1000
    else:
        amount = Decimal(str(p["validation_per_request"])) + Decimal(str(p["validation_per_image"])) * req.images
    return amount.quantize(Decimal("0.01"))


def record_usage(req):
    row = _usage_row(req.app_id, (req.completed_at or utcnow()).date())
    if req.status != "completed":
        row.failures += 1
        return
    req.amount = price(req)
    if req.engine == "local":
        row.local_requests += 1
    elif req.kind == "chat":
        row.chat_requests += 1
    else:
        row.validations += 1
    row.tokens_in += req.tokens_in
    row.tokens_out += req.tokens_out
    row.images += req.images
    row.gpu_ms += req.gpu_ms
    row.amount = (row.amount or Decimal("0")) + req.amount


def _bump_instance(inst, ok, ms):
    if inst is None:
        return
    st = dict(inst.stats or {})
    st["requests"] = int(st.get("requests", 0)) + 1
    st["errors"] = int(st.get("errors", 0)) + (0 if ok else 1)
    if ok:
        n = st["requests"] - st["errors"]
        st["avg_ms"] = int((int(st.get("avg_ms", 0)) * (n - 1) + ms) / max(1, n))
    st["last_at"] = utcnow().isoformat(timespec="seconds")
    inst.stats = st


# =========================================================================== conversation (§6.1)
def _clean_text(value, limit, field):
    if not isinstance(value, str):
        raise DomainError(f"{field} : texte attendu.")
    value = value.replace("\x00", "").strip()
    if len(value) > limit:
        raise DomainError(f"{field} : {limit} caractères au plus.")
    return value


def _history(raw):
    if raw in (None, ""):
        return []
    if not isinstance(raw, list) or len(raw) > 60:
        raise DomainError("history : liste de 60 messages au plus.")
    out = []
    for m in raw:
        if not isinstance(m, dict) or m.get("role") not in ROLES:
            raise DomainError("history : chaque message doit avoir un rôle user, assistant ou system.")
        out.append({"role": m["role"], "content": _clean_text(m.get("content") or "", 8000, "history.content")})
    return out


def _small_json(value, field, limit=8192):
    if value in (None, ""):
        return {}
    if not isinstance(value, dict) or len(json.dumps(value, default=str)) > limit:
        raise DomainError(f"{field} : objet JSON de {limit // 1024} Ko au plus.")
    return value


def system_prompt(app, capabilities):
    base = (f"Tu es l'assistant de l'application {app.name}. Réponds en français, de façon brève, exacte et utile, "
            "uniquement dans le domaine de cette application. N'invente jamais d'offre, de prix, de disponibilité ni "
            "de coordonnées : l'application fournit les résultats réels. Ne demande aucune donnée personnelle.")
    if capabilities.get("search_domains"):
        base += (" Si l'utilisateur cherche quelque chose, propose une recherche : réponds UNIQUEMENT par un objet JSON "
                 '{"reply": "<phrase courte>", "search": {"domain": "<un de ' +
                 json.dumps(capabilities["search_domains"][:12], ensure_ascii=False) + '>", "criteria": {…}}} '
                 "avec seulement ces critères : " + json.dumps((capabilities.get("criteria") or [])[:40],
                                                                ensure_ascii=False) +
                 '. Sinon réponds {"reply": "<réponse>", "search": null}.')
    return base


def _parse_reply(text, capabilities):
    """Extrait {reply, search} si le modèle a répondu en JSON ; sinon le texte brut est la réponse."""
    text = (text or "").strip()
    if capabilities.get("search_domains"):
        data = _first_json(text)
        if isinstance(data, dict) and isinstance(data.get("reply"), str):
            out = {"reply": data["reply"][:6000]}
            s = data.get("search")
            if isinstance(s, dict) and s.get("domain") in capabilities["search_domains"]:
                allowed = set(capabilities.get("criteria") or [])
                crit = {k: v for k, v in (s.get("criteria") or {}).items()
                        if k in allowed and isinstance(v, (str, int, float, bool))}
                out["search"] = {"domain": s["domain"], "criteria": crit}
            return out
    return {"reply": text[:6000]}


def _first_json(text):
    start = text.find("{")
    while start != -1:
        depth = 0
        for i in range(start, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except ValueError:
                        break
        start = text.find("{", start + 1)
    return None


def open_conversation(app, conversation_id, user_ref=""):
    apps.require_service(app, "chat")
    if not ID_RE.match(conversation_id or ""):
        raise DomainError("conversation_id invalide (80 caractères alphanumériques au plus).")
    conv = Session.scalar(select(Conversation).where(Conversation.app_id == app.id,
                                                     Conversation.external_id == conversation_id))
    if conv is None:
        try:
            with Session.begin_nested():
                conv = Conversation(app_id=app.id, external_id=conversation_id,
                                    user_ref=re.sub(r"[^\w:-]", "", str(user_ref or ""))[:40])
                Session.add(conv)
                Session.flush()
        except IntegrityError:
            conv = Session.scalar(select(Conversation).where(Conversation.app_id == app.id,
                                                             Conversation.external_id == conversation_id))
    return conv


def chat(app, conversation_id, body, idempotency_key=None):
    """Message de conversation : renvoie {conversation_id, reply, search?, model, engine, request_id, usage}."""
    apps.require_service(app, "chat")
    if not isinstance(body, dict):
        raise DomainError("Objet JSON attendu.")
    message = _clean_text(body.get("message") or "", 8000, "message")
    if not message:
        raise DomainError("message requis.")
    history = _history(body.get("history"))
    context = _small_json(body.get("context"), "context")
    capabilities = _small_json(body.get("capabilities"), "capabilities")
    cfg = _cfg()
    if idempotency_key:
        if not ID_RE.match(idempotency_key):
            raise DomainError("Clé d'idempotence invalide.")
        prev = Session.scalar(select(InferenceRequest).where(InferenceRequest.app_id == app.id,
                                                             InferenceRequest.kind == "chat",
                                                             InferenceRequest.external_id == idempotency_key))
        if prev and prev.status == "completed":
            return prev.result
    apps.check_limits(app, tokens_estimate=len(message) // 3)
    conv = open_conversation(app, conversation_id, body.get("user"))
    conv.messages += 1
    conv.last_at = utcnow()
    messages = [{"role": "system", "content": system_prompt(app, capabilities)}]
    if context:
        messages.append({"role": "system", "content": "Contexte de la conversation (fourni par l'application) : " +
                         json.dumps(context, ensure_ascii=False)[:4000]})
    messages += [m for m in history if m["role"] != "system"][-40:]
    if not history or history[-1].get("content") != message or history[-1].get("role") != "user":
        messages.append({"role": "user", "content": message})
    req = InferenceRequest(app_id=app.id, kind="chat", external_id=idempotency_key or uuid.uuid4().hex,
                           conversation_id=conversation_id, status="running", priority=1, started_at=utcnow())
    Session.add(req)
    try:
        Session.flush()
    except IntegrityError:
        Session.rollback()
        raise DomainError("Requête déjà en cours de traitement.")
    Session.commit()  # la requête est tracée même si le moteur échoue ensuite

    inst, slot = acquire(app, "conversation", int(cfg["slot_wait_seconds"]))
    started = time.monotonic()
    try:
        if inst is not None:
            req.instance_id, req.route = inst.id, "internal"
            if inst.engine == "local":
                out = local_engine.chat(messages, app.code)
            else:
                out = rustingstrata.chat(inst.endpoint, messages, model=_served_model(inst), api_key=instance_key(inst.id),
                                         max_tokens=int((inst.params or {}).get("max_tokens") or cfg["chat_max_tokens"]),
                                         temperature=float((inst.params or {}).get("temperature",
                                                                                   cfg["chat_temperature"])),
                                         timeout=int(cfg["chat_timeout_seconds"]))
            req.engine, req.model = inst.engine, _model_name(inst)
        elif _workshop_available(app):
            out = _via_workshop(app, req, messages, cfg)
        else:
            raise EngineUnavailable("Aucune instance conversationnelle disponible")
    except (EngineUnavailable, EngineError) as exc:
        req.status, req.error, req.completed_at = "failed", str(exc)[:255], utcnow()
        req.latency_ms = int((time.monotonic() - started) * 1000)
        _bump_instance(inst, False, 0)
        record_usage(req)
        Session.commit()
        raise Unavailable(f"Service conversationnel indisponible : {exc}")
    finally:
        if inst is not None and slot:
            ratelimit.release_slot(inst.id, slot)
    parsed = _parse_reply(out["text"], capabilities)
    req.tokens_in, req.tokens_out = out.get("tokens_in", 0), out.get("tokens_out", 0)
    req.latency_ms = int((time.monotonic() - started) * 1000)
    req.gpu_ms = 0 if req.engine == "local" else int(out.get("ms") or req.latency_ms)
    req.status, req.completed_at = "completed", utcnow()
    record_usage(req)
    _bump_instance(inst, True, req.latency_ms)
    result = {"conversation_id": conversation_id, **parsed, "model": req.model, "engine": req.engine,
              "request_id": req.id,
              "usage": {"tokens_in": req.tokens_in, "tokens_out": req.tokens_out, "amount": str(req.amount)}}
    req.result = result
    return result


# =========================================================================== machines internes (débordement)
def _workshop_available(app):
    """Une machine interne en ligne peut-elle prendre la conversation ? (débordement du serveur)"""
    from . import workshop
    return workshop.online("chat")


def _via_workshop(app, req, messages, cfg):
    """Met la conversation à disposition des machines internes (ordinateurs de l'entreprise) et attend la réponse."""
    w = settings.section("workshop")
    req.route, req.status, req.engine = "workshop", "queued", "workshop"
    req.payload = {"messages": messages, "max_tokens": int(cfg["chat_max_tokens"]),
                   "temperature": float(cfg["chat_temperature"])}
    Session.commit()
    ratelimit.wake("workshop")
    deadline = time.monotonic() + int(w["chat_wait_seconds"])
    while time.monotonic() < deadline:
        time.sleep(0.3)
        Session.expire(req)
        if req.status == "completed":
            res = req.result or {}
            return {"text": res.get("text", ""), "tokens_in": req.tokens_in, "tokens_out": req.tokens_out,
                    "ms": req.gpu_ms}
        if req.status == "failed":
            raise EngineUnavailable(req.error or "Échec de la machine interne")
    # Délai dépassé : la requête est retirée de la file (aucune machine ne la recevra plus).
    row = Session.scalar(lock_row(select(InferenceRequest).where(InferenceRequest.id == req.id)))
    if row.status == "completed":
        res = row.result or {}
        return {"text": res.get("text", ""), "tokens_in": row.tokens_in, "tokens_out": row.tokens_out,
                "ms": row.gpu_ms}
    if row.node_id:
        from ..models import WorkerNode
        node = Session.get(WorkerNode, row.node_id)
        if node:
            node.tasks_failed += 1
    row.payload = {}
    raise EngineUnavailable("Aucune machine interne n'a répondu à temps")


# =========================================================================== validation (§6.2, §6.3)
def _clean_entity(raw):
    if not isinstance(raw, dict):
        raise DomainError("entity : objet attendu.")
    images = raw.get("images") or []
    if not isinstance(images, list) or len(images) > int(_cfg()["max_images"]):
        raise DomainError(f"entity.images : {_cfg()['max_images']} images au plus.")
    clean_images = []
    for im in images:
        if not isinstance(im, dict):
            raise DomainError("entity.images : objets attendus.")
        clean_images.append({k: str(im[k])[:2048] if k != "data_base64" else str(im[k])
                             for k in ("reference", "url", "mime", "role", "data_base64") if im.get(k)})
    texts = raw.get("texts") or []
    if not isinstance(texts, list):
        raise DomainError("entity.texts : liste attendue.")
    return {"type": str(raw.get("type") or "")[:40], "id": str(raw.get("id") or "")[:64],
            "version": raw.get("version"), "owner_type": str(raw.get("owner_type") or "")[:30],
            "description": str(raw.get("description") or "")[:8000],
            "texts": [str(t)[:2000] for t in texts[:30]],
            "data": _small_json(raw.get("data"), "entity.data", 32768), "images": clean_images}


def submit_validation(app, payload):
    """Enregistre (ou retrouve) une demande ; la traite aussitôt si une instance est libre."""
    apps.require_service(app, "validate")
    if not isinstance(payload, dict):
        raise DomainError("Objet JSON attendu.")
    rid = str(payload.get("request_id") or "")
    if not ID_RE.match(rid):
        raise DomainError("request_id requis (80 caractères alphanumériques au plus).")
    existing = Session.scalar(select(InferenceRequest).where(InferenceRequest.app_id == app.id,
                                                             InferenceRequest.kind == "validate",
                                                             InferenceRequest.external_id == rid))
    if existing:
        return view(existing), False  # rejeu : jamais retraitée ni refacturée
    entity = _clean_entity(payload.get("entity"))
    context = _small_json(payload.get("context"), "context")
    operation = str(context.get("operation") or payload.get("operation") or "UPDATE").upper()
    if operation not in ("CREATE", "UPDATE"):
        raise DomainError("context.operation : CREATE ou UPDATE.")
    context["operation"] = operation
    task = str(context.get("task") or "coherence").lower()
    if task not in TASKS:
        raise DomainError(f"context.task : {', '.join(TASKS)}.")
    context["task"] = task
    if task == "document":
        context["schema"] = _document_schema(context.get("schema"))
        context["document_type"] = str(context.get("document_type") or "")[:60]
    apps.check_limits(app)
    req = InferenceRequest(app_id=app.id, kind="validate", external_id=rid, status="queued", priority=2,
                           payload={"entity": entity, "context": context}, images=len(entity["images"]),
                           next_attempt_at=utcnow(),
                           callback_status="pending" if app.callback_url else "none")
    Session.add(req)
    try:
        Session.flush()
    except IntegrityError:
        Session.rollback()
        existing = Session.scalar(select(InferenceRequest).where(InferenceRequest.app_id == app.id,
                                                                 InferenceRequest.kind == "validate",
                                                                 InferenceRequest.external_id == rid))
        return view(existing), False
    Session.commit()
    wait = int(_cfg()["validation_sync_wait_seconds"])
    if wait > 0 and candidates(app, "validation"):
        claimed = Session.scalar(lock_row(select(InferenceRequest).where(InferenceRequest.id == req.id,
                                                                         InferenceRequest.status == "queued"),
                                          skip_locked=True))
        if claimed:
            process_validation(claimed, slot_wait=min(wait, 5))
            Session.commit()
    else:
        ratelimit.wake("validation")
    return view(req), True


def view(req):
    """Représentation client (contrat YGPUClient) : statut d'analyse + résultat si terminé."""
    base = {"request_id": req.external_id, "ygpu_request_id": req.id}
    if req.status == "completed":
        return {**base, **(req.result or {}), "analysis_status": "COMPLETED"}
    if req.status == "failed":
        return {**base, "analysis_status": "FAILED", "error": req.error or "Échec de l'analyse"}
    if req.status == "cancelled":
        return {**base, "analysis_status": "CANCELLED"}
    return {**base, "analysis_status": "RUNNING" if req.status == "running" else "PENDING",
            "queued_at": req.created_at.isoformat(timespec="seconds"), "attempts": req.attempts}


def get_validation(app, request_id):
    req = Session.scalar(select(InferenceRequest).where(InferenceRequest.app_id == app.id,
                                                        InferenceRequest.kind == "validate",
                                                        InferenceRequest.external_id == str(request_id or "")))
    if not req:
        raise NotFound("Demande de validation inconnue.")
    return view(req)


TASKS = ("coherence", "document")
FIELD_TYPES = ("string", "date", "number", "amount", "identifier", "boolean")


def _document_schema(raw):
    """Schéma d'extraction défini par le projet : [{name, type, description, required}] (50 champs au plus)."""
    fields = (raw or {}).get("fields") if isinstance(raw, dict) else raw
    out = []
    for f in (fields or [])[:50]:
        if not isinstance(f, dict) or not re.fullmatch(r"[a-z][a-z0-9_]{0,59}", str(f.get("name") or "")):
            raise DomainError("schema.fields : noms en minuscules (a-z, 0-9, _).")
        kind = str(f.get("type") or "string").lower()
        out.append({"name": f["name"], "type": kind if kind in FIELD_TYPES else "string",
                    "description": str(f.get("description") or "")[:200], "required": bool(f.get("required"))})
    return {"fields": out}


DOCUMENT_PROMPT = (
    "Tu es le service d'analyse documentaire de l'écosystème Cons (application {app}). Tu reçois les pages d'un "
    "document rendues en images et, le cas échéant, le texte extrait (OCR) page par page. Type attendu : "
    "« {doc_type} ». Tu ne décides pas : tu extrais et tu signales. Règles :\n"
    "1. Classe le document (document_type) et indique ta confiance.\n"
    "2. Extrais UNIQUEMENT les champs du schéma ci-dessous ; une valeur illisible ou absente vaut null. Pour chaque "
    "champ : page (numéro à partir de 1), zone (ex. « haut-gauche », « tableau 1 ligne 3 »), source (\"visual\" si "
    "lu sur l'image, \"text\" si lu dans le texte fourni) et confidence (0 à 1). N'invente jamais une valeur.\n"
    "3. Liste les sections reconnues, les zones illisibles et les incohérences apparentes.\n"
    "Schéma : {schema}\n"
    "Réponds UNIQUEMENT par un objet JSON : {{\"document_type\": \"…\", \"classification_confidence\": 0.0-1.0, "
    "\"sections\": [\"…\"], \"fields\": [{{\"name\": \"…\", \"value\": …, \"page\": 1, \"zone\": \"…\", "
    "\"source\": \"visual|text\", \"confidence\": 0.0-1.0}}], \"tables\": [{{\"page\": 1, \"rows\": [[\"…\"]]}}], "
    "\"illegible_zones\": [{{\"page\": 1, \"zone\": \"…\"}}], \"inconsistencies\": [\"…\"], "
    "\"confidence\": 0.0-1.0}}")


def _normalize_document(data, schema, pages_analyzed, pages_submitted, expected_type=""):
    """Contrôle de forme de la sortie du modèle (§19.12) : champs du schéma seulement, types bornés, provenance."""
    def conf(v):
        try:
            return round(max(0.0, min(1.0, float(v))), 3)
        except (TypeError, ValueError):
            return 0.0

    wanted = {f["name"]: f for f in schema.get("fields", [])}
    fields, seen = [], set()
    for f in (data.get("fields") or [])[:100]:
        if not isinstance(f, dict) or f.get("name") not in wanted or f["name"] in seen:
            continue
        seen.add(f["name"])
        value = f.get("value")
        if isinstance(value, (dict, list)):
            value = None
        source = str(f.get("source") or "text").lower()
        source = source if source in ("visual", "text") else "text"
        if source == "visual" and not pages_analyzed:
            value, source = None, "text"  # aucune page examinée : aucune lecture visuelle recevable
        try:
            page = int(f.get("page")) if f.get("page") is not None else None
        except (TypeError, ValueError):
            page = None
        fields.append({"name": f["name"], "type": wanted[f["name"]]["type"],
                       "value": None if value is None else str(value)[:500],
                       "page": page if page and 1 <= page <= max(pages_submitted, 1) else None,
                       "zone": str(f.get("zone") or "")[:80], "source": source,
                       "confidence": conf(f.get("confidence")) if value is not None else 0.0})
    for name, spec in wanted.items():
        if name not in seen:
            fields.append({"name": name, "type": spec["type"], "value": None, "page": None, "zone": "",
                           "source": "", "confidence": 0.0})
    missing = [f["name"] for f in fields if wanted[f["name"]]["required"] and f["value"] is None]
    doc_type = str(data.get("document_type") or "")[:60]
    inconsistencies = [str(x)[:300] for x in (data.get("inconsistencies") or [])[:30]]
    illegible = []
    for z in (data.get("illegible_zones") or [])[:50]:
        if isinstance(z, dict):
            illegible.append({"page": z.get("page") if isinstance(z.get("page"), int) else None,
                              "zone": str(z.get("zone") or "")[:80]})
    tables = []
    for t in (data.get("tables") or [])[:10]:
        if isinstance(t, dict) and isinstance(t.get("rows"), list):
            tables.append({"page": t.get("page") if isinstance(t.get("page"), int) else None,
                           "rows": [[str(c)[:200] for c in r[:20]] for r in t["rows"][:100] if isinstance(r, list)]})
    confidence = conf(data.get("confidence"))
    if pages_submitted and pages_analyzed < pages_submitted:
        confidence = min(confidence, 0.6)
    type_ok = not expected_type or doc_type.lower() == expected_type.lower()
    findings = [{"category": "MISSING_FIELD", "severity": "MEDIUM", "basis": "declared",
                 "description": f"Champ obligatoire non trouvé : {n}"} for n in missing]
    findings += [{"category": "INCONSISTENCY", "severity": "MEDIUM", "basis": "visual" if pages_analyzed else
                  "declared", "description": x} for x in inconsistencies]
    if not type_ok:
        findings.append({"category": "DOCUMENT_TYPE", "severity": "HIGH", "basis": "visual" if pages_analyzed
                         else "declared", "description": f"Document classé « {doc_type} », attendu « {expected_type} »."})
    if illegible:
        findings.append({"category": "ILLEGIBLE", "severity": "LOW", "basis": "visual",
                         "description": f"{len(illegible)} zone(s) illisible(s)."})
    worst = max([SEVERITY[f["severity"]] for f in findings] or [0])
    status = "accepted" if worst < SEVERITY["MEDIUM"] and confidence >= 0.7 else "review_required"
    coherence = "COHERENT" if not findings else ("INCOHERENT" if not type_ok else "PARTIAL")
    return {"task": "document", "document_type": doc_type, "expected_type": expected_type, "type_match": type_ok,
            "classification_confidence": conf(data.get("classification_confidence")),
            "sections": [str(x)[:80] for x in (data.get("sections") or [])[:30]], "fields": fields,
            "tables": tables, "illegible_zones": illegible, "inconsistencies": inconsistencies,
            "missing_required": missing, "coherence": coherence, "findings": findings,
            "detected_issues": [f["description"] for f in findings][:20], "confidence": confidence,
            "status": status, "images_analyzed": pages_analyzed, "pages_analyzed": pages_analyzed}


VALIDATION_PROMPT = (
    "Tu es le service de validation multimodale de l'écosystème Cons. Tu examines un élément ({category}) créé ou "
    "modifié sur l'application {app} (opération {op}).\n"
    "Contexte du site : {site}\n"
    "Tu fais UNIQUEMENT deux contrôles simples, au niveau de la nature générale des choses :\n"
    "A. PERTINENCE : l'élément relève-t-il de ce site ? (ex. un véhicule ou un vêtement n'a rien à faire sur un site "
    "de restauration ; un plat n'a rien à faire sur un site automobile). Hors sujet → category_match = false et une "
    "constatation OFF_TOPIC de gravité CRITICAL.\n"
    "B. PHOTO / DESCRIPTION : la photo montre-t-elle la même NATURE de chose que la description ? (une photo de plat "
    "accompagnée d'une description de véhicule est incohérente). Incohérent → image_description_match = false et une "
    "constatation IMAGE_MISMATCH de gravité HIGH (CRITICAL si les natures sont sans rapport). Sans image : null.\n"
    "N'identifie PAS les détails : ni marque, ni modèle, ni ingrédients, ni personnes, ni qualité, ni prix. Une "
    "simple appréciation de nature suffit (« un véhicule », « un plat », « un logo », « une boutique »). Signale aussi "
    "un contenu manifestement interdit (violence, nudité, arnaque) en CRITICAL.\n"
    "Réponds UNIQUEMENT par un objet JSON : {{\"coherence\": \"COHERENT|PARTIAL|INCOHERENT|UNKNOWN\", "
    "\"category_match\": true|false|null, \"image_description_match\": true|false|null, "
    "\"findings\": [{{\"category\": \"OFF_TOPIC|IMAGE_MISMATCH|FORBIDDEN|OTHER\", \"severity\": "
    "\"LOW|MEDIUM|HIGH|CRITICAL\", \"basis\": \"visual|declared\", \"description\": \"…\"}}], "
    "\"observations\": {{\"visual\": [\"nature générale de chaque image\"], \"declared_unverifiable\": []}}, "
    "\"confidence\": 0.0-1.0, \"summary\": \"une phrase en français\"}}")


def _normalize(data, images_analyzed, images_submitted):
    coherence = str(data.get("coherence") or "UNKNOWN").upper()
    coherence = coherence if coherence in COHERENCE else "UNKNOWN"
    findings = []
    for f in (data.get("findings") or [])[:50]:
        if not isinstance(f, dict):
            continue
        basis = str(f.get("basis") or "declared").lower()
        basis = basis if basis in ("visual", "declared") else "declared"
        if basis == "visual" and not images_analyzed:
            continue  # aucune image examinée : aucune constatation visuelle n'est recevable
        sev = str(f.get("severity") or "MEDIUM").upper()
        findings.append({"category": str(f.get("category") or "OTHER")[:60].upper(),
                         "severity": sev if sev in SEVERITY else "MEDIUM", "basis": basis,
                         "description": str(f.get("description") or "")[:300]})
    try:
        confidence = max(0.0, min(1.0, float(data.get("confidence") or 0)))
    except (TypeError, ValueError):
        confidence = 0.0
    obs = data.get("observations") if isinstance(data.get("observations"), dict) else {}
    visual = [str(x)[:200] for x in (obs.get("visual") or [])[:20]] if images_analyzed else []
    unverifiable = [str(x)[:120] for x in (obs.get("declared_unverifiable") or [])[:30]]
    img_match = data.get("image_description_match") if images_analyzed else None
    if images_submitted and images_analyzed < images_submitted:
        confidence = min(confidence, 0.6)
        findings.append({"category": "IMAGE_UNAVAILABLE", "severity": "LOW", "basis": "declared",
                         "description": f"{images_submitted - images_analyzed} image(s) non examinée(s)."})
    cm_raw, im_raw = data.get("category_match"), (data.get("image_description_match") if images_analyzed else None)
    worst = max([SEVERITY[f["severity"]] for f in findings] or [0])
    off_topic = cm_raw is False and confidence >= 0.6           # hors sujet pour le site
    mismatch = im_raw is False and confidence >= 0.8            # photo sans rapport avec la description
    if worst >= SEVERITY["CRITICAL"] or off_topic or mismatch or (coherence == "INCOHERENT" and confidence >= 0.8):
        status = "rejected"
    elif coherence == "COHERENT" and worst < SEVERITY["HIGH"] and confidence >= 0.7 and cm_raw is not False \
            and im_raw is not False:
        status = "accepted"
    else:
        status = "review_required"
    cm = data.get("category_match")
    return {"coherence": coherence, "findings": findings, "confidence": round(confidence, 3), "status": status,
            "category_match": cm if isinstance(cm, bool) else None,
            "image_description_match": img_match if isinstance(img_match, bool) else None,
            "detected_issues": [f["description"] for f in findings if f["description"]][:20],
            "observations": {"visual": visual, "declared_unverifiable": unverifiable},
            "summary": str(data.get("summary") or "")[:500], "images_analyzed": images_analyzed}


def process_validation(req, slot_wait=0):
    """Traite une demande réservée (status queued, verrouillée par l'appelant). Renvoie l'état obtenu."""
    app = Session.get(ClientApp, req.app_id)
    cfg = _cfg()
    if app is None or app.status != "active":
        req.status, req.error, req.completed_at = "cancelled", "Application désactivée", utcnow()
        return "cancelled"
    inst, slot = acquire(app, "validation", slot_wait)
    if inst is None:
        req.next_attempt_at = utcnow() + timedelta(seconds=10)
        return "waiting"
    req.status, req.started_at, req.instance_id = "running", utcnow(), inst.id
    req.attempts += 1
    Session.commit()
    started = time.monotonic()
    payload = req.payload or {}
    entity, context = payload.get("entity") or {}, payload.get("context") or {}
    try:
        images, refused = [], []
        if inst.engine != "local":
            limit = int(cfg["max_image_mb"]) * 1024 * 1024
            for im in entity.get("images") or []:
                try:
                    images.append(imagefetch.fetch(app, im, limit))
                except imagefetch.ImageRejected as exc:
                    refused.append(str(exc))
        task = context.get("task") or "coherence"
        if inst.engine == "local":
            raw = (local_engine.document(entity, context) if task == "document"
                   else local_engine.validate(entity, context))
            out = {"tokens_in": 0, "tokens_out": 0, "ms": 0}
        else:
            messages = validation_messages(app, entity, context, images)
            out = rustingstrata.chat(inst.endpoint, messages, model=_served_model(inst), api_key=instance_key(inst.id),
                                     max_tokens=2000 if task == "document" else 900,
                                     temperature=0.1, timeout=int(cfg["validation_timeout_seconds"]), json_mode=True)
            raw = _first_json(out["text"])
            if not isinstance(raw, dict):
                raise EngineError("Analyse non structurée")
        result = validation_result(raw, entity, context, len(images), refused)
    except (EngineUnavailable, EngineError) as exc:
        _bump_instance(inst, False, 0)
        if req.attempts < int(cfg["max_attempts"]):
            req.status, req.error = "queued", str(exc)[:255]
            req.next_attempt_at = utcnow() + timedelta(seconds=15 * 2 ** (req.attempts - 1))
            return "retry"
        req.status, req.error, req.completed_at = "failed", str(exc)[:255], utcnow()
        req.latency_ms = int((time.monotonic() - started) * 1000)
        record_usage(req)
        event("inference", "Validation en échec", "warning", "request", req.id, error=req.error, app=app.code)
        return "failed"
    finally:
        if slot:
            ratelimit.release_slot(inst.id, slot)
    req.latency_ms = int((time.monotonic() - started) * 1000)
    complete_validation(req, app, result, out, inst.engine, _model_name(inst),
                        gpu_ms=0 if inst.engine == "local" else int(out.get("ms") or req.latency_ms))
    _bump_instance(inst, True, req.latency_ms)
    return "completed"


def validation_messages(app, entity, context, images):
    """Consignes et contenu (texte + images en data URL) d'une validation : identiques sur le serveur et sur les
    machines internes, pour un résultat comparable quel que soit l'exécutant."""
    text_part = {k: entity.get(k) for k in ("type", "id", "owner_type", "description", "texts", "data")}
    content = [{"type": "text", "text": "Élément à analyser :\n" + json.dumps(text_part, ensure_ascii=False)[:24000]}]
    content += [rustingstrata.image_part(data, mime) for data, mime in images]
    if (context.get("task") or "coherence") == "document":
        system = DOCUMENT_PROMPT.format(app=app.name, doc_type=context.get("document_type") or "inconnu",
                                        schema=json.dumps(context.get("schema") or {}, ensure_ascii=False))
    else:
        system = VALIDATION_PROMPT.format(app=app.name, op=context.get("operation", "UPDATE"),
                                          category=context.get("category", "?"),
                                          site=str(context.get("site_context") or app.name)[:600])
    return [{"role": "system", "content": system}, {"role": "user", "content": content}]


def validation_result(raw, entity, context, images_count, refused=()):
    """Réponse brute du modèle → résultat normalisé (contrat YGPUClient). Aucune valeur n'est reprise sans contrôle."""
    if (context.get("task") or "coherence") == "document":
        result = _normalize_document(raw, context.get("schema") or {}, images_count,
                                     len(entity.get("images") or []), context.get("document_type") or "")
    else:
        result = {"task": "coherence", **_normalize(raw, images_count, len(entity.get("images") or []))}
    if refused:
        result["image_errors"] = list(refused)[:8]
    return result


def complete_validation(req, app, result, out, engine, model, gpu_ms=0):
    payload = req.payload or {}
    entity = payload.get("entity") or {}
    req.engine, req.model = engine, model
    req.tokens_in, req.tokens_out = out.get("tokens_in", 0), out.get("tokens_out", 0)
    req.gpu_ms = gpu_ms
    req.images = result["images_analyzed"]
    req.status, req.completed_at, req.error = "completed", utcnow(), ""
    req.result = {"request_id": req.external_id, "entity_id": entity.get("id"),
                  "entity_version": entity.get("version"), "entity_type": entity.get("type"), **result,
                  "model": req.model, "model_version": req.model, "engine": req.engine,
                  "app": app.code, "submitted_at": req.created_at.isoformat(timespec="seconds") + "Z",
                  "completed_at": req.completed_at.isoformat(timespec="seconds") + "Z"}
    record_usage(req)


def process_queue(limit=5):
    """Worker : traite les validations en attente (verrou SKIP LOCKED, plusieurs workers possibles)."""
    done = 0
    for _ in range(limit):
        req = Session.scalar(lock_row(
            select(InferenceRequest).where(InferenceRequest.kind == "validate", InferenceRequest.status == "queued",
                                           InferenceRequest.route != "workshop",
                                           or_(InferenceRequest.next_attempt_at.is_(None),
                                               InferenceRequest.next_attempt_at <= utcnow()))
            .order_by(InferenceRequest.priority, InferenceRequest.created_at).limit(1), skip_locked=True))
        if req is None:
            break
        state = process_validation(req)
        Session.commit()
        if state == "waiting":
            break
        done += 1
    return done


# =========================================================================== rappels signés
def send_callbacks(limit=50):
    now = utcnow()
    rows = Session.scalars(lock_row(
        select(InferenceRequest).where(InferenceRequest.kind == "validate",
                                       InferenceRequest.callback_status == "pending",
                                       InferenceRequest.status.in_(("completed", "failed")),
                                       or_(InferenceRequest.callback_next_at.is_(None),
                                           InferenceRequest.callback_next_at <= now))
        .limit(limit), skip_locked=True)).all()
    sent = 0
    for req in rows:
        app = Session.get(ClientApp, req.app_id)
        ok = apps.send_callback(app, view(req)) if app else None
        req.callback_attempts += 1
        if ok is None:
            req.callback_status = "none"
        elif ok:
            req.callback_status, sent = "sent", sent + 1
        elif req.callback_attempts >= int(_cfg()["callback_max_attempts"]):
            req.callback_status = "failed"
            event("inference", "Rappel abandonné (l'application peut interroger le résultat)", "warning",
                  "request", req.id, app=app.code)
        else:
            req.callback_next_at = now + timedelta(seconds=30 * 2 ** min(req.callback_attempts, 8))
    return sent


def purge(days=None):
    """Conservation limitée des contenus soumis (texte, images référencées, messages Workshop)."""
    days = days or int(_cfg()["payload_retention_days"])
    limit = utcnow() - timedelta(days=days)
    rows = Session.scalars(select(InferenceRequest).where(InferenceRequest.purged.is_(False),
                                                          InferenceRequest.created_at < limit,
                                                          InferenceRequest.status.in_(
                                                              ("completed", "failed", "cancelled"))).limit(2000)).all()
    for r in rows:
        r.payload, r.purged = {}, True
        if r.kind == "chat":
            r.result = {k: v for k, v in (r.result or {}).items() if k in ("model", "engine", "usage")}
    return len(rows)


def status_overview():
    q = lambda *c: Session.scalar(select(func.count()).select_from(InferenceRequest).where(*c)) or 0  # noqa: E731
    since = utcnow() - timedelta(hours=24)
    return {
        "queued_validations": q(InferenceRequest.kind == "validate", InferenceRequest.status == "queued"),
        "running": q(InferenceRequest.status == "running"),
        "workshop_queue": q(InferenceRequest.route == "workshop", InferenceRequest.status == "queued"),
        "last_24h": {"completed": q(InferenceRequest.status == "completed", InferenceRequest.created_at >= since),
                     "failed": q(InferenceRequest.status == "failed", InferenceRequest.created_at >= since)},
        "instances": [{"id": i.id, "name": i.name, "kind": i.kind, "engine": i.engine, "status": i.status,
                       "shared": not i.app_codes, "apps": i.app_codes or []}
                      for i in Session.scalars(select(Instance).order_by(Instance.kind, Instance.name)).all()],
    }
