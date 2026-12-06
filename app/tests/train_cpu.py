"""Test réel du Training Studio sur CPU (sans réseau, sans GPU) avec un très petit modèle Llama créé localement.

Usage (image PyTorch + transformers + peft) : SMOKE_DIR=/tmp/ygpu-train python tests/train_cpu.py
Chaîne vérifiée : import du dataset → préparation → entraînement LoRA (perte sur les réponses seules,
checkpoints, métriques) → fusion → version du modèle spécialisé → évaluation contre le modèle de base (loss et
tests fonctionnels) → export safetensors avec manifeste → accusé de réception vérifié → reprise au checkpoint.
"""
import io
import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
WORK = os.environ.get("SMOKE_DIR") or tempfile.mkdtemp(prefix="ygpu-train-")
shutil.rmtree(WORK, ignore_errors=True)
os.makedirs(WORK)
os.environ.update(STORAGE_PATH=os.path.join(WORK, "storage"), ADMIN_PASSWORD="Train-Password-2026!",
                  FLASK_SECRET_KEY="t" * 40, SECRETS_KEY="u" * 40, REDIS_URL="", STORAGE_BACKEND="local",
                  APP_ENV="development", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")

ERRORS = []


def check(cond, label):
    print(("  ok  " if cond else "  ÉCHEC ") + label)
    if not cond:
        ERRORS.append(label)


# ------------------------------------------------------------------ très petit modèle local
from tokenizers import Tokenizer, models, pre_tokenizers, trainers  # noqa: E402
from transformers import LlamaConfig, LlamaForCausalLM, PreTrainedTokenizerFast  # noqa: E402

TINY = os.path.join(WORK, "tiny")
corpus = ["Quel est le prix du thieboudienne ? Le thieboudienne coûte 2500 francs.",
          "Bonjour, que proposez-vous ? Nous proposons du yassa, du mafé et du thiéré.",
          "Livrez-vous à Dakar ? Oui, nous livrons partout à Dakar en 30 minutes."] * 20
tk = Tokenizer(models.BPE(unk_token="<unk>"))
tk.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
tk.train_from_iterator(corpus, trainers.BpeTrainer(vocab_size=400, special_tokens=[
    "<unk>", "<pad>", "</s>", "<|user|>", "<|assistant|>", "<|system|>"],
    initial_alphabet=pre_tokenizers.ByteLevel.alphabet()))
from tokenizers import decoders  # noqa: E402
tk.decoder = decoders.ByteLevel()
tok = PreTrainedTokenizerFast(tokenizer_object=tk, unk_token="<unk>", pad_token="<pad>", eos_token="</s>")
tok.save_pretrained(TINY)
cfg = LlamaConfig(vocab_size=len(tok), hidden_size=64, intermediate_size=128, num_hidden_layers=2,
                  num_attention_heads=4, num_key_value_heads=4, max_position_embeddings=256,
                  pad_token_id=tok.pad_token_id, eos_token_id=tok.eos_token_id, bos_token_id=None)
LlamaForCausalLM(cfg).save_pretrained(TINY, safe_serialization=True)

from gpuserv import create_app  # noqa: E402
from gpuserv.db import Session  # noqa: E402

app = create_app(TESTING=True)
with app.app_context():
    from sqlalchemy import select
    from werkzeug.datastructures import FileStorage
    from gpuserv import processing
    from gpuserv.models import Checkpoint, Evaluation, Export, ModelEntry, TrainingJob
    from gpuserv.services import apps, datasets, library, storage, tasks, training

    def run_all(caps=("torch", "light")):
        n = 0
        while True:
            t = tasks.claim("train-test", list(caps))
            if t is None:
                return n
            print(f"     → tâche {t.kind}")
            processing.run_task(t)
            Session.commit()
            n += 1

    print("== Modèle de base local")
    m = ModelEntry(slug="tiny-llama", name="Tiny Llama (test)", family="conversation", kind="base",
                   architecture="LlamaForCausalLM", params_b=0.0001, context_length=256, info={})
    Session.add(m)
    Session.flush()
    v = library.new_version(m, "upload", status="ready", label="local")
    files = []
    for name in sorted(os.listdir(TINY)):
        meta = storage.put_file(f"{v.storage_prefix}/{name}", os.path.join(TINY, name))
        files.append({"name": name, "key": meta["key"], "size": meta["size"], "sha256": meta["sha256"],
                      "role": library.role_of(name)})
    v.files, v.size_bytes = files, sum(f["size"] for f in files)
    Session.commit()
    check(library.file_of(v, "weights") is not None, "poids safetensors reconnus")

    print("== Dataset")
    d = datasets.create({"name": "Menu", "app_code": "efood", "kind": "conversation"})
    rows = []
    for i in range(24):
        rows.append({"messages": [{"role": "user", "content": "Quel est le prix du thieboudienne ?"},
                                  {"role": "assistant", "content": "Le thieboudienne coûte 2500 francs."}]})
        rows.append({"messages": [{"role": "user", "content": "Livrez-vous à Dakar ?"},
                                  {"role": "assistant", "content": f"Oui, nous livrons partout à Dakar ({i})."}]})
    rows.append({"question": "Quel est le prix du thieboudienne ?", "answer": "2500 francs", "expect": ["2500"]})
    data = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows).encode()
    dv = datasets.upload(d, FileStorage(io.BytesIO(data), filename="menu.jsonl"), {"split": "0.8,0.1,0.1"})
    Session.commit()
    run_all(("light",))
    Session.refresh(dv)
    check(dv.status == "ready" and dv.stats["splits"]["test"] >= 1, f"dataset préparé {dv.stats.get('splits')}")

    print("== Entraînement LoRA sur CPU")
    j = training.create({"app_code": "efood", "base_version_id": v.id, "dataset_version_id": dv.id, "method": "lora",
                         "epochs": "4", "batch_size": "4", "gradient_accumulation": "1", "learning_rate": "0.005",
                         "context_length": "128", "checkpoint_steps": "5", "eval_steps": "5", "precision": "fp32",
                         "device": "cpu", "gradient_checkpointing": "0", "lora_r": "8", "lora_alpha": "16"})
    Session.commit()
    check(j.status == "queued", f"entraînement admis ({j.status} {j.defer_reason})")
    run_all()
    Session.refresh(j)
    check(j.status == "completed", f"entraînement terminé ({j.status} {j.error[:300]})")
    pts = training.metrics(j)
    losses = [p.loss for p in pts if p.loss is not None]
    check(len(losses) >= 2 and losses[-1] < losses[0], f"la perte diminue ({losses[:1]} → {losses[-1:]})")
    check(any(p.eval_loss is not None for p in pts), "perte de validation mesurée")
    ckps = Session.scalars(select(Checkpoint).where(Checkpoint.job_id == j.id)).all()
    check(len(ckps) >= 2, f"checkpoints enregistrés ({len(ckps)})")
    res = library.get_version(j.result_version_id)
    spec = library.get(res.model_id)
    check(spec.app_code == "efood" and spec.kind == "finetuned", "modèle spécialisé de l'application produit")
    check(library.file_of(res, "weights") is not None, "poids fusionnés (LoRA → modèle complet)")
    check((j.last_metrics or {}).get("train_examples", 0) > 0, "statistiques de tokenisation")

    print("== Évaluation contre le modèle de base")
    run_all()
    e = Session.scalar(select(Evaluation).where(Evaluation.version_id == res.id))
    Session.refresh(res)
    check(e is not None and e.status == "completed", f"évaluation terminée ({e.status if e else None} {e.error if e else ''})")
    mt = e.metrics or {}
    check(mt.get("eval_loss") is not None and mt.get("baseline_eval_loss") is not None, "loss modèle et référence")
    tl, bl = mt.get("eval_loss"), mt.get("baseline_eval_loss")
    check(tl is not None and bl is not None and tl < bl, f"meilleure loss que la base ({tl} < {bl})")
    check(mt.get("functional_cases") == 1, "test fonctionnel exécuté")
    check(e.verdict in ("improved", "inconclusive", "regressed") and res.status == "evaluated",
          f"verdict rendu ({e.verdict}) et version évaluée")

    print("== Export et accusé de réception")
    x = training.request_export(res, "efood", "safetensors")
    Session.commit()
    run_all(("light",))
    x = Session.get(Export, x.id)
    check(x.status == "ready" and x.manifest.get("files"), f"paquet prêt avec manifeste ({x.status} {x.error[:200]})")
    sums = {f["name"]: f["sha256"] for f in x.manifest["files"]}
    efood, eshops = apps.by_code("efood"), apps.by_code("eshops")
    try:
        training.acknowledge_export(x, efood, {k: "0" * 64 for k in sums})
        check(False, "empreintes fausses refusées")
    except Exception:
        check(True, "empreintes fausses refusées")
    try:
        training.acknowledge_export(x, eshops, sums)
        check(False, "accusé d'une autre application refusé")
    except Exception:
        check(True, "accusé d'une autre application refusé")
    training.acknowledge_export(x, efood, sums)
    Session.commit()
    check(x.status == "verified", "transfert vérifié")
    try:
        training.request_export(res, "eshops", "safetensors")
        check(False, "export vers une autre application refusé")
    except Exception:
        Session.rollback()
        check(True, "export vers une autre application refusé")

    print("== Reprise au dernier checkpoint")
    j = Session.get(TrainingJob, j.id)
    j.status = "failed"
    Session.commit()
    j2 = training.resume(j)
    Session.commit()
    check(j2.resume_checkpoint_id is not None, "nouvel entraînement repris depuis un checkpoint")
    run_all(("torch",))
    Session.refresh(j2)
    check(j2.status == "completed", f"reprise terminée ({j2.status} {j2.error[:300]})")

print()
if ERRORS:
    print(f"{len(ERRORS)} échec(s) :")
    for x in ERRORS:
        print(" -", x)
    sys.exit(1)
print("Entraînement, évaluation, export et reprise : tous les contrôles sont passés.")
