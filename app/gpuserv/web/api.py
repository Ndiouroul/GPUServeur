"""API centrale /api/v1 (README §10 ; readme_cons §10.3, §13).

Trois catégories d'appelants, jamais confondues (§3.2) :
- applications OpenCore : clé technique propre (Bearer), services et modèles autorisés, limites ;
- machines Workshop Cloud : jeton de machine (Bearer « ygnode_… ») ;
- administrateur : session du tableau de bord ou jeton d'API « ygadm_… » (opérations administratives).

Deux familles de réponses :
- contrat YGPUClient des applications (``/conversations``, ``/validation/requests``) : objet JSON à plat, tel
  que les clients existants le lisent (analysis_status, coherence, findings, reply, model…) ;
- autres routes : enveloppe Cons {success, code, message, data, error, request_id}.
"""
import time

from flask import Blueprint, Response, current_app, g, jsonify, request, stream_with_context
from sqlalchemy import select

from ..db import Session
from ..models import AccessLog, Export
from ..security import equal
from ..utils import DomainError, Forbidden, NotFound
from ..services import (admin_auth, apps, inference, instances, library, ratelimit, resources, storage, training,
                        workshop)
from ..services.common import correlation_id

bp = Blueprint("api", __name__, url_prefix="/api/v1")


class Unauthorized(DomainError):
    status = 401


# =========================================================================== enveloppes et journal
def envelope(data=None, code="ok", message="", status=200):
    return jsonify(success=True, code=code, message=message, data=data, error=None,
                   request_id=correlation_id()), status


def error_response(status, code, message):
    return jsonify(success=False, code=code, message=message, data=None,
                   error={"status": status, "message": message}, request_id=correlation_id()), status


def log_access(response):
    """Journalisation des accès techniques et administratifs par l'API (§15.4)."""
    try:
        Session.add(AccessLog(principal=g.get("principal") or "anonymous", method=request.method,
                              path=request.path[:160], status=response.status_code,
                              duration_ms=int((time.monotonic() - g.get("started", time.monotonic())) * 1000),
                              ip=(request.remote_addr or "")[:64], request_id=correlation_id()))
        Session.commit()
    except Exception:  # le journal ne doit jamais casser une réponse
        Session.rollback()
    response.headers["X-Request-ID"] = correlation_id()
    return response


@bp.before_request
def _limits():
    if request.content_length and request.content_length > current_app.config["MAX_API_BODY"]:
        raise DomainError("Requête trop volumineuse.")
    ip = request.remote_addr or ""
    if ratelimit.blocked(f"authfail:{ip}", 30, 300):
        raise apps.TooMany("Trop d'échecs d'authentification depuis cette adresse.")


def _bearer():
    header = request.headers.get("Authorization") or ""
    return header[7:].strip() if header.startswith("Bearer ") else ""


def _fail_auth(message="Authentification requise."):
    ratelimit.hit(f"authfail:{request.remote_addr or ''}", 30, 300)
    raise Unauthorized(message)


def _app():
    a = apps.authenticate(_bearer())
    if a is None:
        _fail_auth("Clé d'application invalide, révoquée ou application désactivée.")
    g.principal, g.client_app = f"app:{a.code}", a
    return a


def _admin():
    if g.get("admin"):
        g.principal = "admin"
        return g.admin
    raw = _bearer()
    if raw.startswith("ygadm_") and admin_auth.authenticate_token(raw):
        g.principal = "admin:token"
        return True
    _fail_auth("Accès réservé à l'administrateur.")


def _app_or_admin():
    raw = _bearer()
    if g.get("admin") or raw.startswith("ygadm_"):
        _admin()
        return None
    return _app()


def _node():
    n = workshop.authenticate(_bearer())
    if n is None:
        _fail_auth("Jeton de machine invalide ou révoqué.")
    g.principal = f"node:{n.id}"
    return n


def _body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise DomainError("Corps JSON (objet) attendu.")
    return data


def _idem():
    key = (request.headers.get("Idempotency-Key") or "").strip()
    return key or None


# =========================================================================== santé
@bp.route("/health")
def health():
    """État minimal (aucune information sensible) : base de données, Redis, instances en service."""
    db_ok = True
    try:
        Session.execute(select(1))
    except Exception:
        db_ok = False
    r = ratelimit.redis()
    redis_ok = None
    if r is not None:
        try:
            redis_ok = bool(r.ping())
        except Exception:
            redis_ok = False
    status = "ok" if db_ok and redis_ok is not False else "degraded"
    return jsonify(status=status, database=db_ok, redis=redis_ok,
                   instances_running=len([i for i in instances.all_instances() if i.status == "running"])), \
        200 if db_ok else 503


# =========================================================================== contrat YGPUClient (applications)
@bp.route("/conversations", methods=["POST"])
def conversation_open():
    a = _app()
    data = _body()
    conv = inference.open_conversation(a, str(data.get("conversation_id") or ""), data.get("user"))
    return jsonify(conversation_id=conv.external_id, status="open", created_at=conv.created_at.isoformat()), 201


@bp.route("/conversations/<conversation_id>/messages", methods=["POST"])
def conversation_message(conversation_id):
    a = _app()
    return jsonify(inference.chat(a, conversation_id, _body(), _idem()))


@bp.route("/validation/requests", methods=["POST"])
def validation_submit():
    a = _app()
    view, created = inference.submit_validation(a, _body())
    status = 200 if view.get("analysis_status") in ("COMPLETED", "FAILED") else 202
    return jsonify(view), status


@bp.route("/validation/requests/<request_id>")
def validation_status(request_id):
    a = _app()
    return jsonify(inference.get_validation(a, request_id))


# =========================================================================== inférence (§10)
@bp.route("/inference/chat", methods=["POST"])
def inference_chat():
    a = _app()
    data = _body()
    cid = str(data.get("conversation_id") or f"adhoc-{correlation_id()[:32]}")
    return envelope(inference.chat(a, cid, data, _idem()))


@bp.route("/inference/validate", methods=["POST"])
def inference_validate():
    a = _app()
    view, _ = inference.submit_validation(a, _body())
    return envelope(view, "completed" if view.get("analysis_status") == "COMPLETED" else "accepted",
                    status=200 if view.get("analysis_status") in ("COMPLETED", "FAILED") else 202)


@bp.route("/inference/validate/<request_id>")
def inference_validate_status(request_id):
    a = _app()
    return envelope(inference.get_validation(a, request_id))


@bp.route("/inference/status")
def inference_status():
    a = _app_or_admin()
    data = inference.status_overview()
    if a is not None:
        data["instances"] = [i for i in data["instances"] if not i["apps"] or a.code in i["apps"]]
        for i in data["instances"]:
            i.pop("apps", None)
    return envelope(data)


@bp.route("/inference/instances")
def inference_instances():
    a = _app_or_admin()
    rows = []
    for inst in instances.all_instances():
        if a is not None and inst.app_codes and a.code not in inst.app_codes:
            continue
        row = {"id": inst.id, "name": inst.name, "kind": inst.kind, "engine": inst.engine, "status": inst.status,
               "shared": not inst.app_codes}
        if a is None:
            row.update(apps=inst.app_codes, params=inst.params, vram_mb=inst.vram_mb, restarts=inst.restarts,
                       model_version_id=inst.model_version_id, stats=inst.stats)
        rows.append(row)
    return envelope(rows)


# =========================================================================== applications (§10, admin)
def ser_app(a, detail=False):
    out = {"id": a.id, "code": a.code, "name": a.name, "status": a.status, "services": a.services,
           "created_at": a.created_at.isoformat()}
    if detail:
        out.update(description=a.description, internal_url=a.internal_url, callback_url=a.callback_url,
                   limits=a.limits, model_ids=a.model_ids, media_hosts=a.media_hosts,
                   allow_external_nodes=a.allow_external_nodes, callback_secret_set=bool(a.callback_secret_enc),
                   outbound_token_set=bool(a.outbound_token_enc), last_seen_at=a.last_seen_at and
                   a.last_seen_at.isoformat(), keys=[{"id": k.id, "prefix": k.prefix, "label": k.label,
                                                      "revoked": bool(k.revoked_at)} for k in apps.keys(a)])
    return out


class _Form(dict):
    def getlist(self, key):
        v = self.get(key)
        return v if isinstance(v, list) else ([] if v in (None, "") else [v])


@bp.route("/apps/register", methods=["POST"])
def apps_register():
    _admin()
    a, raw = apps.register(_Form(_body()))
    return envelope({**ser_app(a, True), "api_key": raw}, "registered", "Clé affichée une seule fois.", 201)


@bp.route("/apps")
def apps_list():
    _admin()
    return envelope([ser_app(a) for a in apps.all_apps()])


@bp.route("/apps/<app_id>", methods=["GET", "PATCH"])
def apps_detail(app_id):
    _admin()
    a = apps.get(app_id)
    if request.method == "PATCH":
        data = _Form(_body())
        apps.update(a, data)
        if "callback_secret" in data or "outbound_token" in data:
            apps.set_secrets(a, data.get("callback_secret"), data.get("outbound_token"))
    return envelope(ser_app(a, True))


@bp.route("/apps/<app_id>/disable", methods=["POST"])
def apps_disable(app_id):
    _admin()
    return envelope(ser_app(apps.set_status(apps.get(app_id), "disabled")), "disabled")


@bp.route("/apps/<app_id>/enable", methods=["POST"])
def apps_enable(app_id):
    _admin()
    return envelope(ser_app(apps.set_status(apps.get(app_id), "active")), "enabled")


@bp.route("/apps/<app_id>/keys", methods=["POST"])
def apps_new_key(app_id):
    _admin()
    k, raw = apps.create_key(apps.get(app_id), str(_body().get("label") or "")[:80])
    return envelope({"id": k.id, "prefix": k.prefix, "api_key": raw}, "created", "Clé affichée une seule fois.", 201)


# =========================================================================== modèles (§10)
def ser_model(m):
    return {"id": m.id, "slug": m.slug, "name": m.name, "family": m.family, "kind": m.kind, "app": m.app_code,
            "hf_repo": m.hf_repo, "architecture": m.architecture, "params_b": m.params_b, "license": m.license,
            "multimodal": m.multimodal, "context_length": m.context_length, "status": m.status}


def ser_version(v):
    return {"id": v.id, "number": v.number, "status": v.status, "source": v.source, "size_bytes": v.size_bytes,
            "files": [{"name": f["name"], "size": f["size"], "sha256": f["sha256"], "role": f["role"]}
                      for f in v.files or []], "metrics": v.metrics, "training_job_id": v.training_job_id,
            "dataset_version_id": v.dataset_version_id, "created_at": v.created_at.isoformat(),
            "published_at": v.published_at and v.published_at.isoformat()}


def _visible_model(model_id):
    a = _app_or_admin()
    if a is not None:
        apps.require_service(a, "models")
        m = next((m for m in library.accessible_to(a) if m.id == model_id), None)
        if m is None:
            raise NotFound("Modèle introuvable.")
        return a, m
    return None, library.get(model_id)


@bp.route("/models")
def models_list():
    a = _app_or_admin()
    if a is not None:
        apps.require_service(a, "models")
    rows = library.accessible_to(a) if a is not None else library.models(include_archived=True)
    return envelope([ser_model(m) for m in rows])


@bp.route("/models/<model_id>")
def models_detail(model_id):
    _, m = _visible_model(model_id)
    return envelope(ser_model(m))


@bp.route("/models/<model_id>/versions")
def models_versions(model_id):
    a, m = _visible_model(model_id)
    rows = library.versions(m)
    if a is not None:
        rows = [v for v in rows if v.status == "published"]
    return envelope([ser_version(v) for v in rows])


def _stream(f, filename):
    resp = Response(stream_with_context(storage.open_stream(f["key"])), mimetype="application/octet-stream")
    resp.headers["Content-Disposition"] = f'attachment; filename="{filename.rsplit("/", 1)[-1][:120]}"'
    resp.headers["Content-Length"] = str(f["size"])
    resp.headers["X-Content-SHA256"] = f["sha256"]
    return resp


@bp.route("/models/<model_id>/versions/<version_id>/files/<path:name>")
def models_file(model_id, version_id, name):
    a, m = _visible_model(model_id)
    v = library.get_version(version_id)
    if v.model_id != m.id or (a is not None and v.status != "published"):
        raise NotFound("Version introuvable.")
    f = next((f for f in v.files or [] if f["name"] == name), None)
    if not f:
        raise NotFound("Fichier introuvable.")
    return _stream(f, name)


# =========================================================================== exports (§7.6)
def ser_export(x):
    return {"id": x.id, "version_id": x.version_id, "app": x.app_code, "format": x.format, "status": x.status,
            "manifest": x.manifest, "created_at": x.created_at.isoformat(),
            "verified_at": x.verified_at and x.verified_at.isoformat()}


def _export(export_id):
    a = _app_or_admin()
    x = Session.get(Export, export_id or "")
    if not x or (a is not None and x.app_code != a.code):
        raise NotFound("Export introuvable.")
    return a, x


@bp.route("/exports")
def exports_list():
    a = _app_or_admin()
    return envelope([ser_export(x) for x in training.exports(a.code if a is not None else None)])


@bp.route("/exports/<export_id>")
def exports_detail(export_id):
    return envelope(ser_export(_export(export_id)[1]))


@bp.route("/exports/<export_id>/files/<path:name>")
def exports_file(export_id, name):
    a, x = _export(export_id)
    if x.status not in ("ready", "delivered", "verified"):
        raise DomainError("Export non prêt.")
    f = next((f for f in (x.manifest or {}).get("files", []) if f["name"] == name), None)
    if not f:
        raise NotFound("Fichier introuvable.")
    f = {**f, "key": f"{x.package_prefix}/{name}"}
    if a is not None and x.status == "ready":
        from ..utils import utcnow
        x.status, x.delivered_at = "delivered", utcnow()
        Session.commit()
    return _stream(f, name)


@bp.route("/exports/<export_id>/ack", methods=["POST"])
def exports_ack(export_id):
    a, x = _export(export_id)
    if a is None:
        raise Forbidden("Seule l'application destinataire confirme la réception.")
    return envelope(ser_export(training.acknowledge_export(x, a, _body().get("checksums"))), "verified")


# =========================================================================== entraînements (§10)
def ser_job(j):
    return {"id": j.id, "number": j.number, "app": j.app_code, "method": j.method, "status": j.status,
            "progress": j.progress, "step": j.step, "total_steps": j.total_steps, "epoch": j.epoch,
            "params": j.params, "estimate": j.estimate, "defer_reason": j.defer_reason,
            "last_metrics": j.last_metrics, "result_version_id": j.result_version_id, "error": j.error[:500],
            "base_version_id": j.base_version_id, "dataset_version_id": j.dataset_version_id,
            "created_at": j.created_at.isoformat()}


def _job(job_id):
    a = _app_or_admin()
    j = training.get(job_id)
    if a is not None:
        apps.require_service(a, "training")
        if j.app_code != a.code:
            raise NotFound("Entraînement introuvable.")
    return a, j


@bp.route("/training/jobs", methods=["GET", "POST"])
def training_jobs():
    a = _app_or_admin()
    if a is not None:
        apps.require_service(a, "training")
    if request.method == "POST":
        data = _Form(_body())
        if a is not None:
            data["app_code"] = a.code  # une application n'entraîne que son propre modèle
        if _idem():
            data["idempotency_key"] = _idem()
        j = training.create(data, requested_by=f"app:{a.code}" if a is not None else "admin")
        return envelope(ser_job(j), j.status, status=201)
    return envelope([ser_job(j) for j in training.jobs(a.code if a is not None else None)])


@bp.route("/training/jobs/<job_id>")
def training_job(job_id):
    return envelope(ser_job(_job(job_id)[1]))


@bp.route("/training/jobs/<job_id>/cancel", methods=["POST"])
def training_cancel(job_id):
    return envelope(ser_job(training.cancel(_job(job_id)[1])), "cancel_requested")


@bp.route("/training/jobs/<job_id>/resume", methods=["POST"])
def training_resume(job_id):
    return envelope(ser_job(training.resume(_job(job_id)[1])), "resumed", status=201)


# =========================================================================== ressources (§10)
def _resources_caller():
    a = _app_or_admin()
    if a is not None:
        apps.require_service(a, "resources")
    return a


@bp.route("/resources")
def resources_overview():
    a = _resources_caller()
    data = resources.overview()
    data["workers"] = [{"role": w["role"], "alive": w["alive"]} for w in data["workers"]]
    if a is not None:
        data = {k: data[k] for k in ("vram_total_mb", "vram_available_mb", "queue_depth", "training_running")}
    return envelope(data)


@bp.route("/resources/gpu")
def resources_gpu():
    _resources_caller()
    total, used = resources.gpu_capacity()
    return envelope({"gpus": resources.latest_gpus(), "vram_total_mb": total, "vram_used_mb": used,
                     "vram_reserved_mb": resources.reserved_mb(), "vram_available_mb": resources.vram_available()})


# =========================================================================== Workshop Cloud
@bp.route("/workshop/nodes", methods=["POST"])
def workshop_enroll():
    a = _app_or_admin()
    data = _body()
    if a is None:
        a = apps.by_code(str(data.get("app_code") or ""))
        if a is None:
            raise DomainError("app_code inconnu.")
    else:
        apps.require_service(a, "workshop")
    n, raw = workshop.enroll(a, data, actor=g.principal)
    return envelope({"node_id": n.id, "token": raw, "app": a.code}, "enrolled", "Jeton affiché une seule fois.", 201)


@bp.route("/workshop/heartbeat", methods=["POST"])
def workshop_heartbeat():
    n = _node()
    data = request.get_json(silent=True) or {}
    if isinstance(data, dict) and data.get("vram_mb"):
        try:
            n.vram_mb = max(0, min(int(data["vram_mb"]), 1024 * 1024))
        except (TypeError, ValueError):
            pass
    return envelope({"status": n.status})


@bp.route("/workshop/tasks/claim", methods=["POST"])
def workshop_claim():
    n = _node()
    task = workshop.claim(n)
    return envelope(task, "task" if task else "idle")


@bp.route("/workshop/tasks/<task_id>/result", methods=["POST"])
def workshop_result(task_id):
    n = _node()
    return envelope(workshop.submit(n, task_id, _body()))


# =========================================================================== métriques Prometheus (§19.1)
@bp.route("/metrics")
def metrics():
    token = current_app.config.get("SERVICE_TOKEN") or ""
    if not (token and equal(_bearer(), token)) and not g.get("admin"):
        _fail_auth("Jeton de service requis.")
    g.principal = "prometheus"
    from ..services import metrics as m
    return Response(m.render(), mimetype="text/plain; version=0.0.4")
