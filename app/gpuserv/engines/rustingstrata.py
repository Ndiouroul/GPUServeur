"""Client des instances RustingStrata (README §6).

Les applications n'accèdent jamais directement aux processus RustingStrata (§2.2) : seul ce module, côté
serveur, leur parle sur le réseau interne du conteneur d'inférence. Protocole : API de complétion de type
OpenAI : ``/v1/chat/completions`` (contenu multimodal en ``image_url`` data-URI) et ``/v1/models`` (modèles
chargés : identifiant exact à utiliser dans les requêtes), plus ``/health`` lorsqu'il existe.
"""
import base64
import time

from . import EngineError, EngineUnavailable


def _headers(api_key):
    return {"Authorization": f"Bearer {api_key}"} if api_key else {}


def models(endpoint, timeout=3, api_key=""):
    """Identifiants des modèles servis (GET /v1/models) ; liste vide si l'instance ne répond pas."""
    import requests
    try:
        resp = requests.get(endpoint.rstrip("/") + "/v1/models", timeout=timeout, allow_redirects=False,
                            headers=_headers(api_key))
        if resp.status_code != 200:
            return []
        data = resp.json().get("data") or []
        return [str(m.get("id"))[:200] for m in data if isinstance(m, dict) and m.get("id")][:20]
    except (requests.RequestException, ValueError, AttributeError):
        return []


def health(endpoint, timeout=3, api_key=""):
    """Instance prête : /health en 200 (RustingStrata répond 503 tant que le modèle charge), ou à défaut au moins un
    modèle listé par /v1/models (moteurs compatibles sans /health)."""
    import requests
    try:
        resp = requests.get(endpoint.rstrip("/") + "/health", timeout=timeout, allow_redirects=False,
                            headers=_headers(api_key))
        if resp.status_code == 200:
            return True
        if resp.status_code == 503:
            return False
    except requests.RequestException:
        pass
    return bool(models(endpoint, timeout, api_key))


def chat(endpoint, messages, model="", max_tokens=1024, temperature=0.4, timeout=60, json_mode=False, api_key=""):
    """Renvoie {text, tokens_in, tokens_out, ms}. Lève EngineUnavailable / EngineError."""
    import requests
    body = {"model": model or "default", "messages": messages, "max_tokens": int(max_tokens),
            "temperature": float(temperature), "stream": False}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    started = time.monotonic()
    try:
        resp = requests.post(endpoint.rstrip("/") + "/v1/chat/completions", json=body, timeout=timeout,
                             allow_redirects=False, headers=_headers(api_key))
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


DEFAULT_TEMPLATE = ("serve --model {model} --addr {host}:{port} --ctx {ctx} --parallel {parallel} --alias {alias} "
                    "--no-webui {device}")
# Le mode d'exécution est décidé par l'admission (politique CPU des réglages) : le gabarit ne peut pas l'imposer.
MODE_FLAGS = ("--gpu", "--fast-cpu", "--backend")


def build_command(binary, template, model_path, port, params, mmproj_path="", alias="model"):
    """Ligne de commande RustingStrata (liste, sans shell) : `rustingstrata serve …` (docs/USAGE.md du moteur).

    Gabarit configurable (STRATA_ARGS), valeurs validées en amont. `{device}` dépend du mode retenu
    par l'admission (`params.run_mode`). En `gpu` et `gpu+offload`, il vaut `--gpu --backend cuda --vram-margin N` :
    CUDA est imposé, donc jamais de repli Vulkan sur le GPU intégré. En débordement, RustingStrata place en mémoire
    vive les experts qui ne tiennent pas en VRAM. En `cpu`, il vaut `--fast-cpu`, seulement si le réglage
    gpu_required est désactivé.
    La clé d'accès de l'instance passe par l'environnement (STRATA_API_KEY), jamais par la ligne de commande."""
    import re
    import shlex
    template = template or DEFAULT_TEMPLATE
    if params.get("run_mode") == "cpu":
        device = ["--fast-cpu"]
    else:
        device = ["--gpu", "--backend", "cuda", "--vram-margin", str(int(params.get("vram_margin", 512)))]
    values = {"model": model_path, "port": str(int(port)), "host": params.get("host", "0.0.0.0"),
              "ctx": str(int(params.get("ctx", 4096))), "parallel": str(int(params.get("parallel", 2))),
              "mmproj": mmproj_path, "alias": re.sub(r"[^A-Za-z0-9._:-]", "-", alias or "model")[:80]}
    parts = shlex.split(template)
    forbidden = [p for p in parts if p.split("=")[0] in MODE_FLAGS]
    if forbidden or "{device}" not in parts:
        raise ValueError("Gabarit STRATA_ARGS refusé : il doit contenir {device}, et le mode d'exécution "
                         f"(GPU / CPU) relève des réglages ({', '.join(forbidden) or '{device} absent'}).")
    args = [binary]
    for part in parts:
        if part == "{device}":
            args += device
        else:
            args.append(part.format(**values))
    if mmproj_path and "{mmproj}" not in template:
        args += ["--mmproj", mmproj_path]
    return args
