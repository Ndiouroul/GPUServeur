"""Entraînement (Full Fine-Tuning, LoRA, QLoRA) et évaluation avec Hugging Face Transformers (README §7.3–7.5).

- perte calculée sur les seules réponses de l'assistant (les consignes ne sont pas apprises par cœur) ;
- progression, métriques et checkpoints enregistrés en continu (le navigateur peut être fermé) ;
- annulation prise en compte à chaque pas ; reprise depuis un checkpoint enregistré ;
- LoRA / QLoRA fusionnés dans les poids finaux : la version produite est un modèle complet, exportable.
"""
import json
import math
import os
import shutil

from ..db import Session
from ..models import Checkpoint, DatasetVersion, ModelVersion
from ..services import datasets, library, storage, tasks, training


def _torch():
    import torch
    return torch


def materialize(v, dst):
    """Copie locale des fichiers d'une version (noms relatifs conservés)."""
    os.makedirs(dst, exist_ok=True)
    for f in v.files or []:
        target = os.path.join(dst, f["name"])
        if not os.path.realpath(target).startswith(os.path.realpath(dst) + os.sep):
            raise ValueError("Nom de fichier de version non sûr.")
        if not os.path.exists(target):
            storage.get_file(f["key"], target)
    return dst


def _load_jsonl(key, path, limit=None):
    if not storage.exists(key):
        return []
    storage.get_file(key, path)
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
                if limit and len(rows) >= limit:
                    break
    return rows


def render(tokenizer, messages, add_generation_prompt=False):
    if getattr(tokenizer, "chat_template", None):
        return tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=add_generation_prompt)
    text = "".join(f"<|{m['role']}|>\n{m['content']}\n" for m in messages)
    return text + ("<|assistant|>\n" if add_generation_prompt else "")


def encode(tokenizer, example, max_len):
    """input_ids + labels masqués (-100) hors de la dernière réponse de l'assistant."""
    msgs = example["messages"]
    prompt = render(tokenizer, msgs[:-1], add_generation_prompt=True)
    full = render(tokenizer, msgs)
    p_ids = tokenizer(prompt, add_special_tokens=False)["input_ids"]
    ids = tokenizer(full, add_special_tokens=False)["input_ids"]
    if tokenizer.eos_token_id is not None and (not ids or ids[-1] != tokenizer.eos_token_id):
        ids = ids + [tokenizer.eos_token_id]
    truncated = len(ids) > max_len
    ids = ids[:max_len]
    cut = min(len(p_ids), len(ids))
    labels = [-100] * cut + ids[cut:]
    return {"input_ids": ids, "labels": labels, "truncated": truncated}


class Collator:
    def __init__(self, pad_id):
        self.pad_id = pad_id

    def __call__(self, batch):
        torch = _torch()
        n = max(len(b["input_ids"]) for b in batch)
        ids = [b["input_ids"] + [self.pad_id] * (n - len(b["input_ids"])) for b in batch]
        labels = [b["labels"] + [-100] * (n - len(b["labels"])) for b in batch]
        mask = [[1] * len(b["input_ids"]) + [0] * (n - len(b["input_ids"])) for b in batch]
        return {"input_ids": torch.tensor(ids), "labels": torch.tensor(labels), "attention_mask": torch.tensor(mask)}


def _dtype(precision, device):
    torch = _torch()
    if device == "cpu" or precision == "fp32":
        return torch.float32
    return torch.bfloat16 if precision == "bf16" else torch.float16


def _upload_dir(local_dir, prefix):
    files = []
    for root, _dirs, names in os.walk(local_dir):
        for name in sorted(names):
            path = os.path.join(root, name)
            rel = os.path.relpath(path, local_dir).replace(os.sep, "/")
            meta = storage.put_file(f"{prefix}/{rel}", path)
            files.append({"name": rel, "key": meta["key"], "size": meta["size"], "sha256": meta["sha256"],
                          "role": library.role_of(rel)})
    return files


def train(job, task, work):
    import transformers
    from transformers import AutoModelForCausalLM, AutoTokenizer, Trainer, TrainerCallback, TrainingArguments
    torch = _torch()
    p = dict(job.params or {})
    device = (task.params or {}).get("device") or ("cuda" if torch.cuda.is_available() else "cpu")
    if device == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("GPU attendu mais indisponible dans le conteneur Processing.")
    base = Session.get(ModelVersion, job.base_version_id)
    dv = Session.get(DatasetVersion, job.dataset_version_id)
    tasks.progress(task, 0.01, "Récupération du modèle de base")
    base_dir = materialize(base, os.path.join(work, "base"))
    tasks.progress(task, 0.03, "Tokenisation du dataset")
    tok = AutoTokenizer.from_pretrained(base_dir)
    if tok.pad_token_id is None:
        tok.pad_token = tok.eos_token
    max_len = int(p["context_length"])
    train_rows = _load_jsonl(datasets.split_key(dv, "train"), os.path.join(work, "train.jsonl"))
    val_rows = _load_jsonl(datasets.split_key(dv, "validation"), os.path.join(work, "validation.jsonl"))
    if not train_rows:
        raise RuntimeError("Jeu d'entraînement vide.")
    train_ds = [encode(tok, r, max_len) for r in train_rows]
    val_ds = [encode(tok, r, max_len) for r in val_rows]
    train_ds = [e for e in train_ds if any(x != -100 for x in e["labels"])]
    tokens = sum(len(e["input_ids"]) for e in train_ds)
    job.last_metrics = {**(job.last_metrics or {}), "train_tokens": tokens, "train_examples": len(train_ds),
                        "truncated": sum(1 for e in train_ds if e["truncated"]), "device": device}
    Session.commit()

    dtype = _dtype(p["precision"], device)
    kwargs = {"torch_dtype": dtype}
    if job.method == "qlora":
        if device != "cuda":
            raise RuntimeError("QLoRA nécessite un GPU CUDA.")
        from transformers import BitsAndBytesConfig
        kwargs = {"quantization_config": BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4",
                                                            bnb_4bit_compute_dtype=dtype), "device_map": {"": 0}}
    model = AutoModelForCausalLM.from_pretrained(base_dir, **kwargs)
    if p.get("gradient_checkpointing"):
        model.gradient_checkpointing_enable()
        model.config.use_cache = False
    if job.method in ("lora", "qlora"):
        from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
        if job.method == "qlora":
            model = prepare_model_for_kbit_training(model)
        model = get_peft_model(model, LoraConfig(r=int(p["lora_r"]), lora_alpha=int(p["lora_alpha"]),
                                                 lora_dropout=float(p["lora_dropout"]), task_type="CAUSAL_LM",
                                                 target_modules="all-linear"))

    out_dir = os.path.join(work, "out")
    resume_path = None
    if job.resume_checkpoint_id:
        ckp = Session.get(Checkpoint, job.resume_checkpoint_id)
        resume_path = os.path.join(out_dir, f"checkpoint-{ckp.step}")
        for f in ckp.files:
            storage.get_file(f["key"], os.path.join(resume_path, f["name"]))

    has_val = bool(val_ds)
    args = TrainingArguments(
        output_dir=out_dir, per_device_train_batch_size=int(p["batch_size"]),
        per_device_eval_batch_size=int(p["batch_size"]), gradient_accumulation_steps=int(p["gradient_accumulation"]),
        num_train_epochs=float(p["epochs"]), learning_rate=float(p["learning_rate"]),
        warmup_ratio=float(p["warmup_ratio"]), weight_decay=float(p["weight_decay"]),
        logging_steps=max(1, min(10, int(p["checkpoint_steps"]))), save_steps=int(p["checkpoint_steps"]),
        save_total_limit=2, eval_strategy="steps" if has_val else "no",
        eval_steps=int(p["eval_steps"]) if has_val else None,
        bf16=device == "cuda" and p["precision"] == "bf16", fp16=device == "cuda" and p["precision"] == "fp16",
        optim="paged_adamw_8bit" if job.method == "qlora" else p["optimizer"], report_to=[],
        use_cpu=device == "cpu", seed=int(p["seed"]), dataloader_num_workers=0, remove_unused_columns=False,
        save_safetensors=True, disable_tqdm=True)

    class Progress(TrainerCallback):
        def on_train_begin(self, a, state, control, **kw):
            training.on_start(job, state.max_steps)
            Session.commit()

        def on_log(self, a, state, control, logs=None, **kw):
            mem = int(torch.cuda.max_memory_allocated() / 1048576) if device == "cuda" else None
            training.on_log(job, state.global_step, state.epoch, logs or {}, mem)
            frac = state.global_step / state.max_steps if state.max_steps else 0
            if tasks.progress(task, 0.05 + 0.85 * frac, f"Pas {state.global_step}/{state.max_steps}"):
                control.should_training_stop = True
                job.cancel_requested = True
            Session.commit()

        def on_save(self, a, state, control, **kw):
            local = os.path.join(out_dir, f"checkpoint-{state.global_step}")
            if os.path.isdir(local):
                prefix = f"checkpoints/{job.app_code}/{job.number}/step-{state.global_step}"
                training.on_checkpoint(job, state.global_step, prefix, _upload_dir(local, prefix))
                Session.commit()

    trainer = Trainer(model=model, args=args, train_dataset=train_ds, eval_dataset=val_ds or None,
                      data_collator=Collator(tok.pad_token_id), callbacks=[Progress()])
    trainer.train(resume_from_checkpoint=resume_path)
    Session.refresh(job)
    if job.cancel_requested:
        return None
    tasks.progress(task, 0.92, "Enregistrement du modèle final")
    final_dir = os.path.join(work, "final")
    if job.method in ("lora", "qlora"):
        adapter_dir = os.path.join(work, "adapter")
        trainer.model.save_pretrained(adapter_dir)
        del model, trainer
        from peft import PeftModel
        base_model = AutoModelForCausalLM.from_pretrained(base_dir, torch_dtype=_dtype(p["precision"], "cuda"
                                                          if device == "cuda" else "cpu"))
        merged = PeftModel.from_pretrained(base_model, adapter_dir).merge_and_unload()
        merged.save_pretrained(final_dir, safe_serialization=True)
    else:
        trainer.model.config.use_cache = True
        trainer.save_model(final_dir)
    tok.save_pretrained(final_dir)
    with open(os.path.join(final_dir, "ygpu_training.json"), "w") as fh:
        json.dump({"job": job.number, "app": job.app_code, "method": job.method, "params": p,
                   "base_version_id": job.base_version_id, "dataset_version_id": job.dataset_version_id,
                   "transformers": transformers.__version__, "torch": torch.__version__}, fh, indent=2)
    prefix = f"trained_models/{job.app_code}/{job.number}"
    files = _upload_dir(final_dir, prefix)
    return training.on_complete(job, prefix, files)


# =========================================================================== évaluation
def _loss(model, tok, rows, max_len, device):
    torch = _torch()
    total, count = 0.0, 0
    model.eval()
    with torch.no_grad():
        for r in rows:
            e = encode(tok, r, max_len)
            if not any(x != -100 for x in e["labels"]):
                continue
            ids = torch.tensor([e["input_ids"]], device=device)
            labels = torch.tensor([e["labels"]], device=device)
            out = model(input_ids=ids, labels=labels)
            n = sum(1 for x in e["labels"][1:] if x != -100)
            total += float(out.loss) * n
            count += n
    return (total / count) if count else None


def _functional(model, tok, rows, device, max_new_tokens=128):
    torch = _torch()
    cases = [r for r in rows if r.get("expect")][:50]
    passed, samples = 0, []
    for r in cases:
        prompt = render(tok, r["messages"][:-1], add_generation_prompt=True)
        enc = tok(prompt, return_tensors="pt", add_special_tokens=False)
        # Seuls input_ids / attention_mask : certains tokenizers ajoutent token_type_ids, refusé par generate().
        ids = {k: enc[k].to(device) for k in ("input_ids", "attention_mask") if k in enc}
        with torch.no_grad():
            out = model.generate(**ids, max_new_tokens=max_new_tokens, do_sample=False,
                                 pad_token_id=tok.pad_token_id if tok.pad_token_id is not None else tok.eos_token_id)
        text = tok.decode(out[0][ids["input_ids"].shape[1]:], skip_special_tokens=True)
        ok = all(k.lower() in text.lower() for k in r["expect"])
        passed += ok
        if len(samples) < 5:
            samples.append({"expect": r["expect"], "output": text[:400], "passed": ok})
    return (passed / len(cases) if cases else None), len(cases), samples


def _eval_version(v, rows, work, name, device, max_len):
    from transformers import AutoModelForCausalLM, AutoTokenizer
    torch = _torch()
    d = materialize(v, os.path.join(work, name))
    tok = AutoTokenizer.from_pretrained(d)
    if tok.pad_token_id is None:
        tok.pad_token = tok.eos_token
    model = AutoModelForCausalLM.from_pretrained(d, torch_dtype=torch.float32 if device == "cpu" else torch.bfloat16)
    model.to(device)
    loss = _loss(model, tok, rows[:200], max_len, device)
    rate, n, samples = _functional(model, tok, rows, device)
    del model
    if device == "cuda":
        torch.cuda.empty_cache()
    shutil.rmtree(d, ignore_errors=True)
    return loss, rate, n, samples


def evaluate(e, task, work):
    torch = _torch()
    device = "cuda" if torch.cuda.is_available() else "cpu"
    v = Session.get(ModelVersion, e.version_id)
    dv = Session.get(DatasetVersion, e.dataset_version_id)
    rows = _load_jsonl(datasets.split_key(dv, "test"), os.path.join(work, "test.jsonl")) or \
        _load_jsonl(datasets.split_key(dv, "validation"), os.path.join(work, "validation.jsonl"))
    if not rows:
        raise RuntimeError("Aucun jeu de test ni de validation pour évaluer.")
    max_len = int(((v.config or {}).get("params") or {}).get("context_length") or 2048)
    tasks.progress(task, 0.1, "Évaluation du modèle entraîné")
    loss, rate, n, samples = _eval_version(v, rows, work, "trained", device, max_len)
    metrics = {"eval_loss": loss, "perplexity": math.exp(loss) if loss is not None and loss < 50 else None,
               "functional_pass_rate": rate, "functional_cases": n, "samples": samples,
               "test_examples": len(rows), "device": device}
    if e.baseline_version_id:
        tasks.progress(task, 0.55, "Évaluation du modèle de base (référence)")
        b = Session.get(ModelVersion, e.baseline_version_id)
        bl, br, _, bs = _eval_version(b, rows, work, "baseline", device, max_len)
        metrics.update({"baseline_eval_loss": bl, "baseline_perplexity": math.exp(bl) if bl is not None and bl < 50
                        else None, "baseline_functional_pass_rate": br, "baseline_samples": bs})
    training.on_evaluated(e, metrics)
    return metrics
