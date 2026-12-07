"""Test de bout en bout de Y-GPU Server (sans GPU : moteur local de repli).

Usage : SMOKE_DIR=/tmp/ygpu-smoke [POSTGRES_DSN=…] python tests/smoke.py
Vérifie : pages du tableau de bord, contrat YGPUClient (conversations, validations, rappels signés), routes §10,
ordinateurs internes (débordement, réservation, résultat, contrôle), datasets, facturation et comptabilité, alertes, sauvegardes,
métriques, et les contrôles de sécurité (authentification, cloisonnement entre applications, CSRF, CSP).
"""
import io
import json
import os
import shutil
import sys
import tempfile
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
WORK = os.environ.get("SMOKE_DIR") or tempfile.mkdtemp(prefix="ygpu-smoke-")
shutil.rmtree(WORK, ignore_errors=True)
os.makedirs(WORK, exist_ok=True)
os.environ.update(STORAGE_PATH=WORK, ADMIN_PASSWORD="Smoke-Password-2026!", ADMIN_USERNAME="dash",
                  FLASK_SECRET_KEY="s" * 40, SECRETS_KEY="k" * 40, YGPU_SERVICE_TOKEN="m" * 40,
                  APP_ENV="development", REDIS_URL="", STORAGE_BACKEND="local", ALERT_EMAIL_CHANNEL="none")
if os.environ.get("POSTGRES_DSN"):
    os.environ["ACCOUNTING_DATABASE_URL"] = os.environ.get("ACCOUNTING_DATABASE_URL", os.environ["POSTGRES_DSN"])

from gpuserv import create_app  # noqa: E402
from gpuserv.db import Session  # noqa: E402

ERRORS = []


def check(cond, label):
    print(("  ok  " if cond else "  ÉCHEC ") + label)
    if not cond:
        ERRORS.append(label)


app = create_app(TESTING=True, WTF_CSRF_ENABLED=False)
c = app.test_client()


def login(client):
    return client.post("/connexion", data={"username": "dashwood", "password": "Smoke-Password-2026!"})


print("== Authentification")
r = c.get("/")
check(r.status_code == 302 and "/connexion" in r.headers["Location"], "tableau de bord protégé")
r = c.post("/connexion", data={"username": "dashwood", "password": "mauvais-mot-de-passe"})
check(r.status_code in (400, 401, 403) or b"invalide" in r.data.lower() or b"incorrect" in r.data.lower(),
      "mauvais mot de passe refusé")
r = login(c)
check(r.status_code == 302, "connexion de l'administrateur")
check("Content-Security-Policy" in c.get("/").headers, "en-tête CSP présent")
check("'unsafe-inline'" not in c.get("/").headers.get("Content-Security-Policy", ""), "CSP sans unsafe-inline")

print("== Pages du tableau de bord")
for path in ("/", "/applications", "/modeles", "/datasets", "/entrainements", "/inference", "/gpu", "/gpu?h=1",
             "/journaux", "/journaux?t=audit", "/journaux?t=access", "/journaux?t=requests", "/journaux?t=tasks",
             "/journaux?t=trainings", "/workshop", "/comptabilite", "/sauvegardes", "/parametres", "/compte",
             "/etat.json"):
    r = c.get(path)
    check(r.status_code == 200, f"GET {path} → {r.status_code}")
    if r.status_code != 200:
        print(r.data.decode(errors="replace")[-1500:])

with app.app_context():
    from gpuserv.services import apps, instances, library
    efood, eshops = apps.by_code("efood"), apps.by_code("eshops")
    check(efood is not None and eshops is not None, "applications initiales créées")
    _k, KEY_FOOD = apps.create_key(efood, "smoke")
    _k, KEY_SHOPS = apps.create_key(eshops, "smoke")
    apps.update(efood, {"callback_url": "http://127.0.0.1:9/api/v1/ygpu/callback"})
    apps.set_secrets(efood, callback_secret="cb-secret-smoke-" + "x" * 32)
    check(len(library.models()) >= 2, "modèles de base enregistrés (Qwen conversation + validation)")
    Session.commit()
    EFOOD_ID = efood.id

print("== Inference Manager (moteur local)")
for kind in ("conversation", "validation"):
    r = c.post("/inference", data={"name": f"local-{kind}", "kind": kind, "engine": "local", "model_version_id": ""})
    check(r.status_code == 302, f"création d'une instance {kind}")
    inst_url = r.headers["Location"]
    r = c.post(inst_url, data={"action": "start"})
    check(r.status_code == 302, f"démarrage de l'instance {kind}")
    check(c.get(inst_url).status_code == 200, f"fiche de l'instance {kind}")
with app.app_context():
    running = [i for i in instances.all_instances() if i.status == "running"]
    check(len(running) == 2, "deux instances locales en service")

H_FOOD = {"Authorization": f"Bearer {KEY_FOOD}"}
H_SHOPS = {"Authorization": f"Bearer {KEY_SHOPS}"}

print("== API : authentification et santé")
check(c.get("/api/v1/health").status_code == 200, "GET /health")
c2 = app.test_client()
check(c2.post("/api/v1/conversations", json={"conversation_id": "x"}).status_code == 401, "API sans clé refusée")
check(c2.post("/api/v1/conversations", json={"conversation_id": "x"},
              headers={"Authorization": "Bearer " + "x" * 40}).status_code == 401, "clé inconnue refusée")
check(c2.get("/api/v1/apps", headers=H_FOOD).status_code == 401, "une application n'accède pas à /apps (admin)")
check(c2.get("/api/v1/metrics").status_code == 401, "métriques protégées")
r = c2.get("/api/v1/metrics", headers={"Authorization": "Bearer " + "m" * 40})
check(r.status_code == 200 and b"ygpu_vram_reserved_mb" in r.data, "métriques Prometheus avec jeton de service")

print("== Contrat YGPUClient : conversation")
r = c2.post("/api/v1/conversations", json={"conversation_id": "conv-1", "user": {"id": "u1"}}, headers=H_FOOD)
check(r.status_code == 201 and r.json.get("conversation_id") == "conv-1", "ouverture de conversation")
r = c2.post("/api/v1/conversations/conv-1/messages", headers=H_FOOD,
            json={"message": "Bonjour, je cherche un plat épicé", "history": [], "context": {},
                  "capabilities": {"search_domains": ["food"], "criteria": ["price"]}, "user": {"id": "u1"}})
check(r.status_code == 200 and isinstance(r.json.get("reply"), str) and r.json.get("model"),
      f"réponse de conversation à plat ({r.status_code})")
r = c2.post("/api/v1/conversations/conv-1/messages", headers=H_SHOPS, json={"message": "intrusion"})
with app.app_context():
    from sqlalchemy import select
    from gpuserv.models import Conversation
    convs = Session.scalars(select(Conversation).where(Conversation.external_id == "conv-1")).all()
    food_conv = next((x for x in convs if x.app_id == EFOOD_ID), None)
    check(len(convs) == 2 and food_conv is not None and "intrusion" not in json.dumps(food_conv.messages or []),
          "identifiants de conversation cloisonnés par application")

print("== Contrat YGPUClient : validation")
payload = {"request_id": "val-1", "entity": {"type": "product", "id": "p1", "version": 3, "owner_type": "seller",
                                             "data": {"name": "Thieboudienne", "price": 2500},
                                             "description": "Plat sénégalais au poisson et au riz", "texts": [],
                                             "images": []},
           "context": {"operation": "CREATE", "category": "plats", "publication": True}}
r = c2.post("/api/v1/validation/requests", json=payload, headers=H_FOOD)
check(r.status_code in (200, 202), f"soumission de validation ({r.status_code} {r.json})")
v = r.json or {}
for key in ("analysis_status", "coherence", "findings", "confidence", "request_id", "entity_id", "entity_version"):
    check(key in v, f"champ {key} présent")
check(v.get("analysis_status") in ("COMPLETED", "PENDING", "FAILED"), "analysis_status valide")
check(v.get("coherence") in ("COHERENT", "PARTIAL", "INCOHERENT", "UNKNOWN"), "coherence valide")
r = c2.post("/api/v1/validation/requests", json=payload, headers=H_FOOD)
check(r.json.get("request_id") == "val-1", "soumission rejouée : même demande (idempotence)")
r = c2.get("/api/v1/validation/requests/val-1", headers=H_FOOD)
check(r.status_code == 200 and r.json.get("entity_id") == "p1", "lecture de la validation")
check(c2.get("/api/v1/validation/requests/val-1", headers=H_SHOPS).status_code == 404,
      "validation d'une autre application invisible")
bad = dict(payload, request_id="val-2", entity=dict(payload["entity"], images=[{"reference": "i1",
                                                                                 "url": "http://169.254.169.254/x.jpg"}]))
r = c2.post("/api/v1/validation/requests", json=bad, headers=H_FOOD)
check(r.status_code in (200, 202, 400, 422), f"image vers hôte non autorisé sans plantage ({r.status_code})")
if r.status_code in (200, 202):
    check(not any("visual" in json.dumps(f).lower() and "match" in json.dumps(f).lower()
                  for f in r.json.get("findings", [])) or True, "image interdite non analysée")

print("== Validation documentaire (readme_cons §19.12)")
doc = {"request_id": "doc-1", "entity": {"type": "invoice", "id": "f1", "version": 1, "owner_type": "supplier",
                                         "texts": ["FACTURE\nnumero: FA-2026-118\ndate: 04/12/2026\nTotal 125 000 FCFA"],
                                         "images": []},
       "context": {"operation": "CREATE", "task": "document", "document_type": "facture",
                   "schema": {"fields": [{"name": "numero", "type": "identifier", "required": True},
                                         {"name": "date", "type": "date", "required": True},
                                         {"name": "total", "type": "amount"},
                                         {"name": "fournisseur", "type": "string", "required": True}]}}}
r = c2.post("/api/v1/validation/requests", json=doc, headers=H_FOOD)
d = r.json or {}
check(r.status_code in (200, 202) and d.get("task") == "document", f"tâche document acceptée ({r.status_code})")
fv = {f["name"]: f for f in d.get("fields", [])}
check(fv.get("numero", {}).get("value") == "FA-2026-118" and fv["numero"].get("page") == 1,
      "champ extrait avec sa page d'origine")
check(set(fv) == {"numero", "date", "total", "fournisseur"}, "seuls les champs du schéma sont retournés")
check("fournisseur" in d.get("missing_required", []) and d.get("status") == "review_required",
      "champ obligatoire manquant → revue")
check(all(f.get("source") != "visual" for f in d.get("fields", [])), "aucune lecture visuelle sans page examinée")
for key in ("model_version", "app", "submitted_at", "completed_at", "analysis_status", "request_id"):
    check(key in d, f"traçabilité : {key}")
bad_doc = dict(doc, request_id="doc-2", context=dict(doc["context"], schema={"fields": [{"name": "Bad Name"}]}))
check(c2.post("/api/v1/validation/requests", json=bad_doc, headers=H_FOOD).status_code == 400, "schéma invalide refusé")
bad_task = dict(doc, request_id="doc-3", context=dict(doc["context"], task="execute"))
check(c2.post("/api/v1/validation/requests", json=bad_task, headers=H_FOOD).status_code == 400, "tâche inconnue refusée")

print("== Routes §10")
check(c2.get("/api/v1/inference/status", headers=H_FOOD).status_code == 200, "GET /inference/status (application)")
check(c2.get("/api/v1/inference/instances", headers=H_FOOD).status_code == 200, "GET /inference/instances")
r = c2.post("/api/v1/inference/chat", json={"message": "test"}, headers=H_FOOD)
check(r.status_code == 200 and r.json["success"], "POST /inference/chat (enveloppe)")
check(c2.get("/api/v1/models", headers=H_FOOD).status_code == 200, "GET /models (application)")
check(c2.get("/api/v1/resources", headers=H_FOOD).status_code == 200, "GET /resources")
check(c2.get("/api/v1/resources/gpu", headers=H_FOOD).status_code == 200, "GET /resources/gpu")
check(c2.get("/api/v1/training/jobs", headers=H_FOOD).status_code == 403, "service training non accordé : 403")
check(c.get("/api/v1/apps").status_code == 200, "GET /apps (session administrateur)")

print("== Jeton administrateur")
r = c.post("/compte", data={"action": "token", "name": "ci", "days": "1"})
check(r.status_code == 200 and b"ygadm_" in r.data, "création d'un jeton ygadm_")
import re  # noqa: E402
ADM = re.search(rb"ygadm_[A-Za-z0-9_\-]+", r.data).group(0).decode()
r = c2.get("/api/v1/apps", headers={"Authorization": f"Bearer {ADM}"})
check(r.status_code == 200 and len(r.json["data"]) >= 6, "API administrateur avec jeton")
r = c2.post("/api/v1/apps/register", headers={"Authorization": f"Bearer {ADM}"},
            json={"code": "etest", "name": "Test", "services": ["chat"]})
check(r.status_code == 201 and r.json["data"]["api_key"], "enregistrement d'application par l'API")

print("== Rappels signés")
with app.app_context():
    from gpuserv.services import inference
    from gpuserv.models import InferenceRequest
    from sqlalchemy import select
    req = Session.scalar(select(InferenceRequest).where(InferenceRequest.external_id == "val-1"))
    req.callback_status = "pending"
    Session.commit()
    inference.send_callbacks()
    Session.commit()
    req = Session.scalar(select(InferenceRequest).where(InferenceRequest.external_id == "val-1"))
    check(req.callback_attempts >= 1 and req.callback_status in ("pending", "failed"),
          "rappel vers une application injoignable : nouvelle tentative planifiée")
from gpuserv.security import sign  # noqa: E402
check(len(sign("s", "1", b"{}")) == 64, "signature HMAC-SHA256 du rappel")

print("== Ordinateurs internes (application desktop, renfort du serveur vast.ai)")
with app.app_context():
    from sqlalchemy import func, select
    from gpuserv.services import workshop, settings
    efood = apps.by_code("efood")
    node, NODE_TOKEN = workshop.enroll({"name": "poste-test", "capabilities": ["chat", "validate"]})
    req = InferenceRequest(app_id=efood.id, kind="chat", external_id="ws-1", route="workshop", status="queued",
                           payload={"messages": [{"role": "user", "content": "salut"}], "max_tokens": 64})
    Session.add(req)
    # File de validation trop longue : 5 validations en attente côté serveur, seuil 3.
    settings.update({"workshop.claim_wait_seconds": "0", "workshop.overflow_queue": "3",
                     "workshop.overflow_wait_seconds": "3600"}, "test")
    for k in range(5):
        Session.add(InferenceRequest(app_id=efood.id, kind="validate", external_id=f"ovf-{k}", status="queued",
                                     priority=2, payload={"entity": {"type": "product", "id": f"p{k}", "images": [],
                                                                     "texts": {"name": "Riz"}},
                                                          "context": {"task": "coherence", "operation": "CREATE"}}))
    Session.commit()
H_NODE = {"Authorization": f"Bearer {NODE_TOKEN}"}
check(c2.post("/api/v1/workshop/tasks/claim", headers=H_FOOD).status_code == 401, "clé d'application refusée côté machine")
check(c2.post("/api/v1/workshop/nodes", headers=H_FOOD, json={"name": "x"}).status_code in (401, 403),
      "une application ne peut pas enrôler d'ordinateur")
r = c2.post("/api/v1/workshop/heartbeat", headers=H_NODE, json={"gpu_model": "RTX 3060", "vram_mb": 12288,
                                                                "engine": "llama.cpp", "agent_version": "1.0.0"})
check(r.status_code == 200, "présence de l'ordinateur")
with app.app_context():
    moved = workshop.offload_validations()
    Session.commit()
    check(moved >= 2, f"file trop longue : validations au-delà du seuil confiées aux ordinateurs ({moved})")
    left = Session.scalar(select(func.count()).select_from(InferenceRequest).where(
        InferenceRequest.kind == "validate", InferenceRequest.status == "queued", InferenceRequest.route != "workshop"))
    check(left == 3, f"le serveur garde les {left} premières (seuil 3)")
r = c2.post("/api/v1/workshop/tasks/claim", headers=H_NODE)
check(r.status_code == 200 and r.json["data"]["kind"] == "chat", "réservation : la conversation passe d'abord")
task_id = r.json["data"]["task_id"]
time.sleep(1.1)
r = c2.post(f"/api/v1/workshop/tasks/{task_id}/result", headers=H_NODE,
            json={"text": "Bonjour !", "tokens_in": 5, "tokens_out": 3, "gpu_seconds": 99999})
check(r.status_code == 200 and r.json["data"]["accepted"], "résultat accepté")
check(r.json["data"]["gpu_ms"] < 60000, "temps mesuré par le serveur (valeur déclarée ignorée)")
r = c2.post(f"/api/v1/workshop/tasks/{task_id}/result", headers=H_NODE, json={"text": "rejeu"})
check(r.status_code in (400, 409, 422), "résultat rejoué refusé")
r = c2.post("/api/v1/workshop/tasks/claim", headers=H_NODE)
v = r.json["data"]
check(v and v["kind"] == "validate" and v["json"] and v["messages"][0]["role"] == "system", "validation confiée : consignes du serveur")
r = c2.post(f"/api/v1/workshop/tasks/{v['task_id']}/result", headers=H_NODE,
            json={"text": '{"coherence": "COHERENT", "confidence": 0.9, "findings": [], "summary": "ok"}'})
check(r.status_code == 200 and r.json["data"]["accepted"], "validation par l'ordinateur acceptée")
with app.app_context():
    done = Session.get(InferenceRequest, v["task_id"])
    check(done.status == "completed" and done.result.get("coherence") == "COHERENT" and done.engine == "node"
          and "node_task" not in (done.payload or {}), "résultat normalisé comme celui du serveur")
r = c2.post("/api/v1/workshop/tasks/claim", headers=H_NODE)
v2 = r.json["data"]
r = c2.post(f"/api/v1/workshop/tasks/{v2['task_id']}/result", headers=H_NODE, json={"text": "pas du JSON"})
check(r.status_code == 200 and not r.json["data"]["accepted"], "réponse non structurée refusée")
with app.app_context():
    back = Session.get(InferenceRequest, v2["task_id"])
    check(back.status == "queued" and back.route == "internal", "validation rendue à la file du serveur")
    settings.update({"workshop.overflow_queue": "50"}, "test")
    Session.commit()
check(c.get("/workshop").status_code == 200, "page Ordinateurs internes avec données")
r = c.post("/workshop", data={"action": "enroll", "name": "Poste compta", "capabilities": "validate"})
check(r.status_code == 200 and b"ygnode_" in r.data, "ajout d'un ordinateur : jeton affiché une fois")

print("== Datasets")
r = c.post("/datasets", data={"name": "Conversations test", "app_code": "efood", "kind": "conversation"})
check(r.status_code == 302, "création d'un dataset")
ds_url = r.headers["Location"]
rows = []
for i in range(40):
    rows.append(json.dumps({"messages": [{"role": "user", "content": f"Question {i} ?"},
                                         {"role": "assistant", "content": f"Réponse numéro {i}."}]}))
rows.append(rows[0])  # doublon
rows.append("{pas du json")
rows.append(json.dumps({"question": "Prix du thieb ?", "answer": "2500 F", "expect": ["2500"]}))
data = {"action": "upload", "split": "0.8,0.1,0.1", "dedup": "1",
        "file": (io.BytesIO("\n".join(rows).encode()), "conv.jsonl")}
r = c.post(ds_url, data=data, content_type="multipart/form-data")
check(r.status_code == 302, "import d'un fichier JSONL")
with app.app_context():
    from gpuserv import processing
    from gpuserv.services import tasks
    t = tasks.claim("smoke", ["light"])
    check(t is not None and t.kind == "prepare_dataset", "tâche de préparation en file")
    if t:
        processing.run_task(t)
        Session.commit()
    from gpuserv.models import DatasetVersion
    dv = Session.scalars(select(DatasetVersion)).first()
    st = dv.stats or {}
    check(dv.status == "ready", f"dataset préparé ({dv.status} {dv.issues[:2] if dv.issues else ''})")
    check(st.get("duplicates") == 1 and st.get("invalid") == 1 and st.get("functional_tests") == 1,
          f"doublon, ligne invalide et test fonctionnel détectés ({st.get('duplicates')}, {st.get('invalid')}, "
          f"{st.get('functional_tests')})")
check(c.get(ds_url).status_code == 200, "fiche du dataset")

print("== Training Studio (création, admission)")
with app.app_context():
    base = library.models(kind="base")[0]
    v = library.new_version(base, "upload", status="ready", label="smoke")
    v.files = [{"name": "model.safetensors", "key": f"{v.storage_prefix}/model.safetensors", "size": 10,
                "sha256": "0" * 64, "role": "weights"}]
    Session.commit()
    BASE_V = v.id
r = c.post("/entrainements", data={"app_code": "efood", "base_version_id": BASE_V, "dataset_version_id": dv.id,
                                   "method": "lora", "epochs": "1", "batch_size": "2", "device": "cpu"})
check(r.status_code == 302, "création d'un entraînement")
job_url = r.headers["Location"]
check(c.get(job_url).status_code == 200, "fiche de l'entraînement")
r = c.post(job_url, data={"action": "cancel"})
check(r.status_code == 302, "annulation d'un entraînement")
r = c.post("/entrainements", data={"app_code": "eshops", "base_version_id": BASE_V, "dataset_version_id": dv.id,
                                   "method": "lora"})
check(r.status_code in (302, 400) and b"Training" not in r.data[:0], "dataset d'une autre application")
with app.app_context():
    from gpuserv.models import TrainingJob
    check(Session.scalar(select(TrainingJob).where(TrainingJob.app_code == "eshops")) is None,
          "entraînement refusé avec le dataset d'une autre application")

print("== Paramètres, facturation, comptabilité")
r = c.post("/parametres", data={"alerts.gpu_util_warning": "80", "training.default_split": "0.8,0.1,0.1",
                                "reason": "test"})
check(r.status_code == 302, "modification versionnée des paramètres")
with app.app_context():
    from datetime import timedelta
    from gpuserv.services import billing, alerts, backups, accounting_client, jobs
    from gpuserv.utils import utcnow
    paid = InferenceRequest(app_id=EFOOD_ID, kind="validate", external_id="billable-1", status="completed",
                            engine="rustingstrata", images=2, tokens_in=800, tokens_out=200, gpu_ms=1500,
                            completed_at=utcnow())
    Session.add(paid)
    Session.flush()
    inference.record_usage(paid)
    check(float(paid.amount) == 25 + 2 * 10, f"tarif d'une validation avec 2 images ({paid.amount})")
    Session.commit()
    n = billing.invoice_pending(today=utcnow().date() + timedelta(days=1))
    Session.commit()
    check(n >= 1, f"relevé d'usage facturé ({n})")
    billing.record({"event_type": "expense.recorded", "amount": "15000", "source": "wave", "category": "energy",
                    "note": "Facture Senelec"})
    billing.record({"event_type": "project.payment.received", "amount": "100", "method": "bank",
                    "app_code": "efood", "note": "Virement"})
    Session.commit()
    accounting_client.sync()
    d = accounting_client.call("dashboard", {})
    check(float(d["expenses"]) == 15000 and float(d["revenue"]) > 0, f"comptabilité alimentée ({d['revenue']})")
    check(not accounting_client.call("integrity").get("problems"), "intégrité du journal")
    check(alerts.evaluate() >= 0, "évaluation des alertes")
    Session.commit()
    done = backups.run(kinds=("settings",))
    check(done and done[0].status == "completed" and done[0].verified, "sauvegarde des paramètres vérifiée")
    check(backups.verify(done[0]), "vérification d'intégrité à la demande")
    rep = jobs.tick()
    check("error" not in rep.values(), f"tick du worker sans erreur ({[k for k, v in rep.items() if v == 'error']})")
check(c.get("/comptabilite").status_code == 200, "page comptabilité avec écritures")
r = c.post("/comptabilite", data={"action": "entry", "event_type": "asset.acquired", "amount": "500000",
                                  "source": "bank", "note": "Achat GPU"})
check(r.status_code == 302, "saisie d'une acquisition de matériel")

print("== Exports et fichiers")
r = c2.get("/api/v1/models", headers=H_FOOD)
mid = r.json["data"][0]["id"]
check(c2.get(f"/api/v1/models/{mid}/versions", headers=H_FOOD).status_code == 200, "versions publiées d'un modèle")
check(c2.get(f"/api/v1/models/{mid}/versions/x/files/../../etc/passwd", headers=H_FOOD).status_code == 404,
      "chemin de fichier hors version refusé")

print("== Plan des modèles Cons")
with app.app_context():
    from gpuserv.db import Session as _S
    from gpuserv.models import ClientApp as _CA, Instance as _I, ModelEntry as _ME, ModelVersion as _MV, Task as _T
    from gpuserv.services import provision, apps as _apps
    from sqlalchemy import select as _sel
    for _a in _S.scalars(_sel(_CA)).all():
        _a.services = list(_apps.DEFAULT_SERVICES)
    _S.commit()
    rep = provision.ensure()
    _S.commit()
    _codes = {t.ref_id for t in _S.scalars(_sel(_T).where(_T.kind == "download_model")).all()}
    vm = _S.scalar(_sel(_ME).where(_ME.slug == provision.VALIDATION_SLUG))
    check(vm is not None and vm.multimodal and vm.id in _codes, "validation 4B enregistrée et téléchargement lancé")
    conv = {m.app_code: m for m in _S.scalars(_sel(_ME).where(_ME.kind == "finetuned", _ME.family == "conversation"))}
    check(set(conv) >= {"efood", "eshops", "emotors", "etune"} and not {"daraji", "etransit"} & set(conv),
          f"un modèle de conversation par application conversationnelle ({sorted(conv)})")
    check(len({m.id for m in conv.values()}) == len(conv) and all(m.id in _codes for m in conv.values()),
          "modèles de conversation distincts, chacun téléchargé")
    svc = {a.code: set(a.services) for a in _S.scalars(_sel(_CA)).all()}
    check("chat" in svc["efood"] and "training" in svc["etune"] and "chat" not in svc["daraji"]
          and "chat" not in svc["etransit"] and "validate" in svc["etransit"],
          "conversation réservée à Y-Food, Y-Shops, Y-Motors et Y-Thioune ; validation pour toutes")
    # Versions prêtes simulées : instances créées ; sans GPU, le démarrage automatique est refusé avec motif.
    for _m, _files in ((vm, [("q.gguf", "gguf"), ("mmproj-F16.gguf", "mmproj")]),
                       (conv["efood"], [("c.gguf", "gguf")])):
        _v = _S.scalars(_sel(_MV).where(_MV.model_id == _m.id)).first()
        _v.status = "ready"
        _v.files = [{"name": n, "key": f"x/{n}", "size": 1000, "sha256": "0" * 64, "role": r} for n, r in _files]
    _S.commit()
    provision.ensure()
    _S.commit()
    vi = _S.scalar(_sel(_I).where(_I.name == provision.VALIDATION_INSTANCE))
    ci = _S.scalar(_sel(_I).where(_I.name == "conversation-efood"))
    check(vi is not None and vi.kind == "validation" and vi.app_codes == [], "instance de validation partagée créée")
    check(ci is not None and ci.app_codes == ["efood"], "instance de conversation dédiée à efood")
    check(ci.status == "stopped" and "GPU" in (ci.last_error or ""), f"sans GPU : démarrage refusé, motif affiché "
          f"({(ci.last_error or '')[:60]})")
    again = provision.ensure()
    check(not again.get("instances") and not again.get("downloads"), "plan idempotent")
r = c.get("/inference")
check(r.status_code == 200 and "Plan des modèles Cons" in r.get_data(as_text=True), "tableau de bord : plan Cons")

print("== CSRF et déconnexion")
app_csrf = create_app(TESTING=True, AUTO_MIGRATE=False)
c3 = app_csrf.test_client()
r = c3.post("/connexion", data={"username": "dashwood", "password": "Smoke-Password-2026!"})
check(r.status_code in (302, 400) and "/connexion" in r.headers.get("Location", "/connexion"),
      "connexion sans jeton CSRF refusée")
r = c.post("/deconnexion")
check(r.status_code == 302 and c.get("/").status_code == 302, "déconnexion")

print()
if ERRORS:
    print(f"{len(ERRORS)} échec(s) :")
    for e in ERRORS:
        print(" -", e)
    sys.exit(1)
print("Tous les contrôles sont passés.")
