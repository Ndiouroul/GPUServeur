"""Intégration RustingStrata de bout en bout, sans GPU : le vrai superviseur lance un faux binaire compatible
(tests/fake_strata.py) avec la même ligne de commande, le surveille, relève le modèle servi (/v1/models), puis
l'API Y-GPU l'utilise pour la conversation, la validation multimodale et l'extraction documentaire.

Usage : SMOKE_DIR=/tmp/ygpu-strata python tests/strata_integration.py
"""
import os
import shutil
import sys
import tempfile
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
WORK = os.environ.get("SMOKE_DIR") or tempfile.mkdtemp(prefix="ygpu-strata-")
shutil.rmtree(WORK, ignore_errors=True)
os.makedirs(WORK)
os.environ.update(STORAGE_PATH=WORK, ADMIN_PASSWORD="Strata-Password-2026!", FLASK_SECRET_KEY="s" * 40,
                  SECRETS_KEY="k" * 40, APP_ENV="development", REDIS_URL="", STORAGE_BACKEND="local",
                  ALERT_EMAIL_CHANNEL="none", STRATA_BIN=os.path.join(ROOT, "tests", "fake_strata.py"),
                  INFERENCE_HOST="127.0.0.1", INFERENCE_PORT_RANGE="18300-18320",
                  MODEL_CACHE_PATH=os.path.join(WORK, "cache"))

from gpuserv import create_app  # noqa: E402
from gpuserv.db import Session  # noqa: E402

ERR = []


def check(cond, label):
    print(("  ok  " if cond else "  ÉCHEC ") + label)
    if not cond:
        ERR.append(label)


app = create_app(TESTING=True, WTF_CSRF_ENABLED=False)
c = app.test_client()
with app.app_context():
    from gpuserv import supervisor
    from gpuserv.models import Instance, ModelEntry
    from gpuserv.services import apps, instances, library, storage
    efood = apps.by_code("efood")
    _k, KEY = apps.create_key(efood, "strata")
    m = ModelEntry(slug="qwen-vl-test", name="Qwen VL (test)", family="validation", kind="inference",
                   multimodal=True, architecture="Qwen2VLForConditionalGeneration", params_b=4, context_length=4096,
                   info={})
    Session.add(m)
    Session.flush()
    v = library.new_version(m, "upload", status="ready", label="test")
    files = []
    for name, data in (("qwen-vl-q4.gguf", b"GGUF" + b"\0" * 2048), ("mmproj-qwen-vl.gguf", b"GGUF" + b"\1" * 512)):
        src = os.path.join(WORK, name)
        with open(src, "wb") as fh:
            fh.write(data)
        meta = storage.put_file(f"{v.storage_prefix}/{name}", src)
        files.append({"name": name, "key": meta["key"], "size": meta["size"], "sha256": meta["sha256"],
                      "role": library.role_of(name)})
    v.files = files
    Session.commit()
    check(library.file_of(v, "gguf") and library.file_of(v, "mmproj"), "version GGUF + MMProj enregistrée")
    ids = {}
    from gpuserv.services import resources
    from gpuserv.utils import DomainError
    # Sans GPU : démarrage refusé (jamais d'inférence sur le CPU).
    cpu_inst = instances.create({"name": "strata-sans-gpu", "kind": "conversation", "engine": "rustingstrata",
                                 "model_version_id": v.id, "ctx": "2048"})
    try:
        instances.start(cpu_inst)
        refused = False
    except DomainError as exc:
        refused = "CPU" in str(exc)
    check(refused, "démarrage refusé sans GPU NVIDIA (aucune inférence sur le CPU)")
    # Modèle trop gros pour la VRAM : refusé aussi (RustingStrata placerait des experts sur le CPU).
    real_avail, real_probe = resources.vram_available, resources.probe_gpus
    resources.vram_available = lambda **_kw: 600
    try:
        instances.start(cpu_inst)
        refused = False
    except DomainError as exc:
        refused = "VRAM" in str(exc)
    check(refused, "démarrage refusé quand le modèle ne tient pas entièrement en VRAM")
    Session.delete(cpu_inst)
    Session.commit()
    # GPU simulé (12 Go, RTX 3060) pour la suite : le faux binaire ne calcule rien.
    resources.vram_available = lambda **_kw: 12288
    resources.probe_gpus = lambda: [{"index": 0, "name": "RTX 3060 (simulée)", "mem_total_mb": 12288}]
    from gpuserv.engines import rustingstrata as _rs
    try:
        _rs.build_command("/bin/x", "serve --model {model} --fast-cpu {device}", "/m.gguf", 1, {})
        refused = False
    except ValueError:
        refused = True
    check(refused, "gabarit STRATA_ARGS avec option CPU refusé")
    for kind in ("conversation", "validation"):
        inst = instances.create({"name": f"strata-{kind}", "kind": kind, "engine": "rustingstrata",
                                 "model_version_id": v.id, "ctx": "2048"})
        instances.start(inst)
        Session.commit()
        ids[kind] = inst.id
    deadline = time.time() + 30
    while time.time() < deadline:
        supervisor.reconcile()
        Session.commit()
        states = {k: Session.get(Instance, i).status for k, i in ids.items()}
        if all(s == "running" for s in states.values()):
            break
        time.sleep(0.5)
    check(all(s == "running" for s in states.values()), f"instances séparées lancées par le superviseur {states}")
    inst = Session.get(Instance, ids["validation"])
    check(inst.stats.get("served_model") == "strata-validation",
          f"modèle servi (alias) relevé via /v1/models ({inst.stats})")
    proc = supervisor.PROCS[inst.id]["proc"]
    check("--mmproj" in proc.args, "MMProj transmis à l'instance de validation")
    check(proc.args[1] == "serve" and "--addr" in proc.args and "--gpu" in proc.args
          and proc.args[proc.args.index("--backend") + 1] == "cuda" and "--no-webui" in proc.args
          and not any(a in proc.args for a in ("--fast-cpu", "--prefill-cpu", "--threads")),
          f"ligne de commande `rustingstrata serve --gpu --backend cuda`, sans option CPU ({proc.args[1:]})")
    from gpuserv.security import instance_key
    check(instance_key(inst.id) not in " ".join(proc.args), "clé d'instance absente de la ligne de commande")
    import requests as _rq
    check(_rq.get(inst.endpoint + "/v1/models", timeout=3).status_code == 401, "instance protégée par sa clé")

H = {"Authorization": f"Bearer {KEY}"}
r = c.post("/api/v1/conversations", json={"conversation_id": "cv-strata", "user": "u1"}, headers=H)
r = c.post("/api/v1/conversations/cv-strata/messages", json={"message": "Bonjour", "content": "Bonjour"}, headers=H)
check(r.status_code == 200 and "strata-conversation" in (r.json or {}).get("reply", ""),
      f"conversation servie par RustingStrata ({r.status_code} {str(r.json)[:120]})")
payload = {"request_id": "strata-v1", "entity": {"type": "product", "id": "p1", "version": 1,
                                                 "description": "Plat de riz au poisson", "images": [],
                                                 "data": {"name": "Thieboudienne"}},
           "context": {"operation": "CREATE", "category": "plats"}}
r = c.post("/api/v1/validation/requests", json=payload, headers=H)
d = r.json or {}
check(d.get("engine") == "rustingstrata" and d.get("coherence") == "COHERENT", f"validation par RustingStrata ({d})")
doc = {"request_id": "strata-d1", "entity": {"type": "invoice", "id": "f1", "version": 1, "texts": ["FACTURE"],
                                             "images": []},
       "context": {"operation": "CREATE", "task": "document", "document_type": "facture",
                   "schema": {"fields": [{"name": "numero", "type": "identifier", "required": True}]}}}
d = c.post("/api/v1/validation/requests", json=doc, headers=H).json or {}
f = {x["name"]: x for x in d.get("fields", [])}
check(d.get("task") == "document" and d.get("document_type") == "facture", "classification documentaire")
check(f.get("numero", {}).get("value") is None and d.get("status") == "review_required",
      "valeur « lue sur l'image » écartée quand aucune page n'a été transmise → revue")

with app.app_context():
    for i in ids.values():
        instances.stop(Session.get(Instance, i))
    Session.commit()
    supervisor.reconcile()
    Session.commit()
    check(not supervisor.PROCS, "instances arrêtées, processus terminés (mémoire libérée)")
print()
if ERR:
    print(f"{len(ERR)} échec(s)")
    sys.exit(1)
print("Intégration RustingStrata : tous les contrôles sont passés.")
