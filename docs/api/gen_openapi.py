"""Génère docs/api/openapi.yaml à partir de la table de routes réelle (/api/v1) et des docstrings.

Usage (depuis app/) : python ../docs/api/gen_openapi.py > ../docs/api/openapi.yaml"""
import json, os, re, sys, tempfile
os.environ.setdefault("STORAGE_PATH", tempfile.mkdtemp(prefix="ygpu-openapi-"))
from gpuserv import create_app
app = create_app(TESTING=True, AUTO_MIGRATE=False)
FLAT = {"/conversations", "/conversations/{conversation_id}/messages", "/validation/requests",
        "/validation/requests/{request_id}"}
APP_ONLY = FLAT | {"/inference/chat", "/inference/validate", "/inference/validate/{request_id}",
                   "/exports/{export_id}/ack"}
ADMIN_ONLY = {"/apps", "/apps/register", "/apps/{app_id}", "/apps/{app_id}/disable", "/apps/{app_id}/enable",
              "/apps/{app_id}/keys"}
NODE = {"/workshop/heartbeat", "/workshop/tasks/claim", "/workshop/tasks/{task_id}/result"}
PUBLIC = {"/health"}
SERVICE = {"/metrics"}
paths, seen = {}, {}
for rule in sorted(app.url_map.iter_rules(), key=lambda r: r.rule):
    if not rule.rule.startswith("/api/v1"):
        continue
    path = re.sub(r"<(?:[a-z]+:)?([a-z_]+)>", r"{\1}", rule.rule[len("/api/v1"):]) or "/"
    view = app.view_functions[rule.endpoint]
    doc = (view.__doc__ or "").strip().split("\n")[0] or rule.endpoint.split(".")[-1].replace("_", " ")
    tag = path.strip("/").split("/")[0] or "root"
    for m in sorted(rule.methods - {"HEAD", "OPTIONS"}):
        oid = f"{rule.endpoint.split('.')[-1]}_{m.lower()}"
        seen[oid] = seen.get(oid, 0) + 1
        ok = {"$ref": "#/components/responses/Flat"} if path in FLAT else {"$ref": "#/components/responses/Envelope"}
        op = {"tags": [tag], "summary": doc, "operationId": oid if seen[oid] == 1 else f"{oid}_{seen[oid]}",
              "responses": {"200": ok, "4XX": {"$ref": "#/components/responses/Error"},
                            "503": {"description": "Aucune instance disponible : le client bascule sur son moteur local"}}}
        params = re.findall(r"{([a-z_]+)}", path)
        if params:
            op["parameters"] = [{"name": p, "in": "path", "required": True, "schema": {"type": "string"}} for p in params]
        if path in PUBLIC:
            op["security"] = [{}]
        elif path in SERVICE:
            op["security"] = [{"serviceToken": []}, {"adminSession": []}]
        elif path in NODE:
            op["security"] = [{"nodeToken": []}]
        elif path in APP_ONLY:
            op["security"] = [{"appKey": []}]
        elif path in ADMIN_ONLY:
            op["security"] = [{"adminToken": []}, {"adminSession": []}]
        else:
            op["security"] = [{"appKey": []}, {"adminToken": []}, {"adminSession": []}]
        if m in ("POST", "PUT", "PATCH"):
            op["requestBody"] = {"required": False, "content": {
                "application/json": {"schema": {"type": "object", "additionalProperties": True}}}}
            op["parameters"] = op.get("parameters", []) + [{"name": "Idempotency-Key", "in": "header", "required": False,
                                                            "schema": {"type": "string", "maxLength": 80}}]
        paths.setdefault(path, {})[m.lower()] = op
spec = {
  "openapi": "3.0.3",
  "info": {"title": "Y-GPU Server API", "version": "1.0.0",
           "description": "API centrale /api/v1 de Y-GPU Server, générée depuis la table de routes. Le contrat des "
                          "clients YGPUClient (conversations, validation/requests) répond par un objet à plat ; les "
                          "autres routes par l'enveloppe {success, code, message, data, error, request_id}. Rappels "
                          "signés vers l'application : POST {callback_url}, en-têtes X-YGPU-Timestamp et "
                          "X-YGPU-Signature = HMAC-SHA256(secret, timestamp + '.' + corps), fenêtre 300 s. "
                          "Régénérer : python ../docs/api/gen_openapi.py (depuis app/)."},
  "servers": [{"url": "/api/v1"}],
  "paths": paths,
  "components": {
    "securitySchemes": {
      "appKey": {"type": "http", "scheme": "bearer", "description": "Clé technique de l'application (YGPU_API_KEY), stockée hachée, révocable ; services, modèles et limites propres."},
      "adminToken": {"type": "http", "scheme": "bearer", "description": "Jeton d'API administrateur « ygadm_… » (durée limitée, révocable)."},
      "adminSession": {"type": "apiKey", "in": "cookie", "name": "ygpu_session", "description": "Session du tableau de bord de l'administrateur unique."},
      "nodeToken": {"type": "http", "scheme": "bearer", "description": "Jeton de machine Workshop Cloud « ygnode_… »."},
      "serviceToken": {"type": "http", "scheme": "bearer", "description": "YGPU_SERVICE_TOKEN (Prometheus)."}},
    "schemas": {
      "Envelope": {"type": "object", "properties": {
        "success": {"type": "boolean"}, "code": {"type": "string"}, "message": {"type": "string"},
        "data": {}, "error": {"type": "object", "nullable": True}, "request_id": {"type": "string"}}},
      "ValidationResult": {"type": "object", "properties": {
        "request_id": {"type": "string"}, "entity_id": {"type": "string"}, "entity_version": {},
        "analysis_status": {"type": "string", "enum": ["COMPLETED", "PENDING", "FAILED"]},
        "coherence": {"type": "string", "enum": ["COHERENT", "PARTIAL", "INCOHERENT", "UNKNOWN"]},
        "confidence": {"type": "number"}, "status": {"type": "string", "enum": ["accepted", "rejected", "review_required"]},
        "findings": {"type": "array", "items": {"type": "object", "properties": {
          "category": {"type": "string"}, "severity": {"type": "string"}, "description": {"type": "string"}}}}}},
      "ChatReply": {"type": "object", "properties": {
        "conversation_id": {"type": "string"}, "reply": {"type": "string"}, "model": {"type": "string"},
        "search": {"type": "object", "nullable": True}, "request_id": {"type": "string"}}}},
    "responses": {
      "Envelope": {"description": "Succès", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Envelope"}}}},
      "Flat": {"description": "Succès (contrat YGPUClient, objet à plat)", "content": {"application/json": {"schema": {
        "oneOf": [{"$ref": "#/components/schemas/ValidationResult"}, {"$ref": "#/components/schemas/ChatReply"}]}}}},
      "Error": {"description": "Erreur métier, authentification, droits, conflit ou limite de débit",
                "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Envelope"}}}}}}}
def y(o, ind=0):
    sp = "  " * ind
    if isinstance(o, dict):
        if not o: return "{}"
        return "\n".join(f"{sp}{json.dumps(k) if not re.fullmatch(r'[A-Za-z_$][\w\-/.$]*', k) else k}:" +
                         (" " + y(v) if not isinstance(v, (dict, list)) or not v else "\n" + y(v, ind + 1)) for k, v in o.items())
    if isinstance(o, list):
        if not o: return "[]"
        out = []
        for v in o:
            if isinstance(v, (dict, list)) and v:
                body = y(v, ind + 1).lstrip()
                out.append(f"{sp}- {body}")
            else:
                out.append(f"{sp}- {y(v)}")
        return "\n".join(out)
    return json.dumps(o, ensure_ascii=False)
sys.stdout.write("# Généré automatiquement — ne pas modifier à la main.\n" + y(spec) + "\n")
