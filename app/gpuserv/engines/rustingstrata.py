"""Client des instances RustingStrata (README §6).

Les applications n'accèdent jamais directement aux processus RustingStrata (§2.2) : seul ce module, côté
serveur, leur parle sur le réseau interne du conteneur d'inférence. Protocole : API de complétion de type
OpenAI : ``/v1/chat/completions`` (contenu multimodal en ``image_url`` data-URI) et ``/v1/models`` (modèles
chargés : identifiant exact à utiliser dans les requêtes), plus ``/health`` lorsqu'il existe.
"""
import base64
import time

from . import EngineError, EngineUnavailable


def models(endpoint, timeout=3):
    """Identifiants des modèles servis (GET /v1/models) ; liste vide si l'instance ne répond pas."""
    import requests
    try:
        resp = requests.get(endpoint.rstrip("/") + "/v1/models", timeout=timeout, allow_redirects=False)
        if resp.status_code != 200:
            return []
        data = resp.json().get("data") or []
        return [str(m.get("id"))[:200] for m in data if isinstance(m, dict) and m.get("id")][:20]
    except (requests.RequestException, ValueError, AttributeError):
        return []


def health(endpoint, timeout=3):
    """Instance prête : /health en 200, ou à défaut au moins un modèle listé par /v1/models."""
    import requests
    try:
        resp = requests.get(endpoint.rstrip("/") + "/health", timeout=timeout, allow_redirects=False)
        if resp.status_code == 200:
            return True
    except requests.RequestException:
        pass
    return bool(models(endpoint, timeout))


def chat(endpoint, messages, model="", max_tokens=1024, temperature=0.4, timeout=60, json_mode=False):
    """Renvoie {text, tokens_in, tokens_out, ms}. Lève EngineUnavailable / EngineError."""
    import requests
    body = {"model": model or "default", "messages": messages, "max_tokens": int(max_tokens),
            "temperature": float(temperature), "stream": False}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    started = time.monotonic()
    try:
        resp = requests.post(endpoint.rstrip("/") + "/v1/chat/completions", json=body, timeout=timeout,
                             allow_redirects=False)
    except requests.RequestException as exc:
        raise EngineUnavailable(type(exc).__name__)
    if resp.status_code in (429, 503) or resp.status_code >= 500:
        raise EngineUnavailable(f"HTTP {resp.status_code}")
    if resp.status_code >= 400:
        raise EngineError(f"HTTP {resp.status_code}")
    try:
        data = resp.json()
        text = data["choices"][0]["message"]["content"] or ""
    except (ValueError, KeyError, IndexError, TypeError):
        raise EngineError("Réponse du moteur inexploitable")
    usage = data.get("usage") or {}
    return {"text": text, "tokens_in": int(usage.get("prompt_tokens") or 0),
            "tokens_out": int(usage.get("completion_tokens") or 0), "ms": int((time.monotonic() - started) * 1000)}


def image_part(data, mime):
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(data).decode()}"}}


def build_command(binary, template, model_path, port, params, mmproj_path=""):
    """Ligne de commande (liste, sans shell). Gabarit configurable (STRATA_ARGS), valeurs validées en amont."""
    import shlex
    template = template or ("--model {model} --host {host} --port {port} --ctx-size {ctx} "
                            "--n-gpu-layers {gpu_layers} --parallel {parallel} --threads {threads}")
    values = {"model": model_path, "port": str(int(port)), "host": params.get("host", "0.0.0.0"),
              "ctx": str(int(params.get("ctx", 4096))), "gpu_layers": str(int(params.get("gpu_layers", 999))),
              "parallel": str(int(params.get("parallel", 2))), "threads": str(int(params.get("threads", 4))),
              "mmproj": mmproj_path}
    args = [binary]
    for part in shlex.split(template):
        args.append(part.format(**values))
    if mmproj_path and "{mmproj}" not in template:
        args += ["--mmproj", mmproj_path]
    return args
