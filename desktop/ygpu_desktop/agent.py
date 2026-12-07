"""Boucle de travail : présence, réservation d'une tâche, calcul local, envoi du résultat.

- seul Y-GPU est contacté avec le jeton ; le moteur local ne reçoit que le contenu de la tâche ;
- une tâche est calculée une seule fois ; en cas d'échec local, rien n'est renvoyé et Y-GPU rend la demande au
  serveur après son délai (aucune réponse inventée) ;
- jeton refusé (révoqué) : l'agent s'arrête ; ordinateur suspendu : il attend sans réserver de tâche.
"""
import json
import logging
import threading
import time
import urllib.error
import urllib.request

from . import __version__, gpu

log = logging.getLogger("ygpu_desktop")


class AuthError(Exception):
    pass


class EngineFailure(Exception):
    pass


def _post(url, body, headers=None, timeout=60):
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json", "Accept": "application/json",
                                          "User-Agent": f"ygpu-desktop/{__version__}", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (schéma vérifié par config.validate)
            return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8") or "{}")
        except ValueError:
            payload = {}
        return exc.code, payload


class Agent:
    def __init__(self, cfg, on_event=None):
        self.cfg = cfg
        self.on_event = on_event or (lambda kind, text: None)
        self.stop_event = threading.Event()
        self.thread = None
        self.done = self.failed = 0
        self.state = "arrêté"
        self.capabilities = []
        self._last_beat = 0.0
        self.hardware = gpu.detect()
        self.engine = None  # RustingStrata lancé par l'application
        self.engine_url, self.engine_key = cfg.engine_url, cfg.engine_api_key

    # ------------------------------------------------------------------ Y-GPU
    def _api(self, path, body, timeout=60):
        url = self.cfg.server_url.rstrip("/") + "/api/v1" + path
        status, payload = _post(url, body, {"Authorization": f"Bearer {self.cfg.token}"}, timeout)
        if status in (401, 403):
            raise AuthError(payload.get("message") or "Jeton refusé par Y-GPU.")
        return status, payload

    def heartbeat(self):
        status, payload = self._api("/workshop/heartbeat", {
            **self.hardware, "engine": self._engine_label(), "agent_version": __version__}, timeout=20)
        if status != 200:
            raise ConnectionError(f"Y-GPU injoignable (HTTP {status})")
        data = payload.get("data") or {}
        self.capabilities = data.get("capabilities") or []
        self._last_beat = time.monotonic()
        return data.get("status", "active")

    def _engine_label(self):
        from pathlib import Path
        name = Path(self.cfg.model_path).stem if self.cfg.strata_managed and self.cfg.model_path else self.cfg.engine_model
        return f"rustingstrata:{name or 'instance'}"[:80]

    def start_engine(self):
        """Lance RustingStrata sur le GPU de l'ordinateur (si l'application le gère) et attend qu'il soit prêt."""
        if not self.cfg.strata_managed or (self.engine and self.engine.running()):
            return
        from . import config, strata
        self.on_event("info", "Démarrage de RustingStrata (chargement du modèle sur le GPU)…")
        self.engine = strata.LocalStrata(strata.find_binary(self.cfg.strata_bin), self.cfg.model_path,
                                         self.cfg.strata_port, self.cfg.mmproj_path, self.cfg.strata_ctx,
                                         log_path=config.config_dir() / "rustingstrata.log")
        self.engine_url = self.engine.start()
        self.engine_key = self.engine.api_key
        self.on_event("ok", f"RustingStrata prêt sur {self.engine_url}")

    def stop_engine(self):
        if self.engine:
            self.engine.stop()
            self.engine = None

    # ------------------------------------------------------------------ moteur local
    def infer(self, task):
        body = {"model": self.cfg.engine_model or "default", "messages": task.get("messages") or [],
                "max_tokens": int(task.get("max_tokens") or 1024), "temperature": float(task.get("temperature", 0.4)),
                "stream": False}
        if task.get("json"):
            body["response_format"] = {"type": "json_object"}
        headers = {"Authorization": f"Bearer {self.engine_key}"} if self.engine_key else {}
        timeout = max(10, int(task.get("deadline_seconds") or 120) - 5)
        try:
            status, data = _post(self.engine_url.rstrip("/") + "/v1/chat/completions", body, headers, timeout)
        except (OSError, ValueError) as exc:
            raise EngineFailure(f"RustingStrata injoignable : {type(exc).__name__}")
        if status != 200:
            raise EngineFailure(f"RustingStrata : HTTP {status}")
        try:
            text = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            raise EngineFailure("Réponse de RustingStrata inexploitable")
        usage = data.get("usage") or {}
        return {"text": text, "tokens_in": int(usage.get("prompt_tokens") or 0),
                "tokens_out": int(usage.get("completion_tokens") or 0)}

    def test_engine(self):
        self.start_engine()
        out = self.infer({"messages": [{"role": "user", "content": "Réponds juste : OK"}], "max_tokens": 8,
                          "temperature": 0, "deadline_seconds": 60})
        return out["text"].strip()

    # ------------------------------------------------------------------ cycle
    def step(self):
        """Un cycle : présence si nécessaire, puis au plus une tâche. Retourne True si une tâche a été traitée."""
        if time.monotonic() - self._last_beat >= self.cfg.heartbeat_seconds:
            node_status = self.heartbeat()
            if node_status != "active":
                self._set_state("suspendu par Y-GPU")
                self.stop_event.wait(self.cfg.heartbeat_seconds)
                self._last_beat = 0.0
                return False
        self._set_state("en attente de tâche")
        status, payload = self._api("/workshop/tasks/claim", {}, timeout=90)
        task = payload.get("data") if status == 200 else None
        if not task:
            return False
        kind = "validation" if task.get("kind") == "validate" else "conversation"
        self._set_state(f"calcul d'une {kind}")
        started = time.monotonic()
        try:
            out = self.infer(task)
        except EngineFailure as exc:
            self.failed += 1
            self.on_event("error", f"{kind} non traitée : {exc}")
            if self.engine and not self.engine.running():
                self.engine = None  # arrêt inattendu : relancé au prochain cycle
            return True
        status, payload = self._api(f"/workshop/tasks/{task['task_id']}/result", out, timeout=60)
        data = payload.get("data") or {}
        if status == 200 and data.get("accepted"):
            self.done += 1
            self.on_event("ok", f"{kind} envoyée à Y-GPU ({time.monotonic() - started:.1f} s)")
        else:
            self.failed += 1
            self.on_event("warn", f"{kind} refusée par Y-GPU : {data.get('reason') or payload.get('message') or status}")
        return True

    def run(self):
        backoff = 5
        self.on_event("info", f"Démarrage — GPU : {self.hardware['gpu_model'] or 'non détecté'}")
        while not self.stop_event.is_set():
            try:
                self.start_engine()
                self.step()
                backoff = 5
            except AuthError as exc:
                self._set_state("jeton refusé")
                self.on_event("error", f"{exc} Arrêt : demandez un nouveau jeton dans Y-GPU.")
                break
            except Exception as exc:  # noqa: BLE001 — l'agent ne doit jamais s'arrêter sur une erreur passagère
                from .strata import StrataError
                if isinstance(exc, StrataError):
                    self._set_state("moteur indisponible")
                    self.on_event("error", f"{exc}")
                    self.engine = None
                    self.stop_event.wait(60)
                    continue
                self._set_state("Y-GPU injoignable")
                self.on_event("warn", f"Y-GPU injoignable ({exc}), nouvel essai dans {backoff} s")
                self._last_beat = 0.0
                self.stop_event.wait(backoff)
                backoff = min(backoff * 2, 120)
        self.stop_engine()
        self._set_state("arrêté")

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self.run, name="ygpu-agent", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()

    def _set_state(self, state):
        if state != self.state:
            self.state = state
            self.on_event("state", state)
