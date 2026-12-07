"""Moteur d'inférence local : RustingStrata, lancé et arrêté par l'application (comme sur le serveur vast.ai).

Même ligne de commande que Y-GPU (`rustingstrata serve …`, mode GPU CUDA imposé, jamais de repli Vulkan sur le GPU
intégré). Le moteur écoute uniquement sur 127.0.0.1, protégé par une clé tirée au hasard à chaque lancement et passée
par l'environnement (STRATA_API_KEY), jamais par la ligne de commande. RustingStrata expose l'API
`/v1/chat/completions` : c'est par elle que l'application lui transmet les tâches.
"""
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


class StrataError(Exception):
    pass


def find_binary(configured=""):
    if configured:
        return configured if Path(configured).is_file() else ""
    return shutil.which("rustingstrata") or shutil.which("rustingstrata.exe") or ""


def build_command(binary, model_path, port, mmproj_path="", ctx=8192, parallel=1, vram_margin=512):
    for label, path in (("Binaire RustingStrata", binary), ("Modèle", model_path)):
        if not path or not Path(path).is_file():
            raise StrataError(f"{label} introuvable : {path or '(non renseigné)'}")
    if mmproj_path and not Path(mmproj_path).is_file():
        raise StrataError(f"Projecteur multimodal introuvable : {mmproj_path}")
    port = int(port)
    if not 1024 <= port <= 65535:
        raise StrataError("Port du moteur : entre 1024 et 65535.")
    args = [binary, "serve", "--model", str(model_path), "--addr", f"127.0.0.1:{port}", "--ctx", str(int(ctx)),
            "--parallel", str(int(parallel)), "--alias", re.sub(r"[^A-Za-z0-9._:-]", "-", Path(model_path).stem)[:80],
            "--no-webui", "--gpu", "--backend", "cuda", "--vram-margin", str(int(vram_margin))]
    if mmproj_path:
        args += ["--mmproj", str(mmproj_path)]
    return args


class LocalStrata:
    def __init__(self, binary, model_path, port=8080, mmproj_path="", ctx=8192, log_path=None):
        self.args = build_command(binary, model_path, port, mmproj_path, ctx)
        self.url = f"http://127.0.0.1:{int(port)}"
        self.api_key = secrets.token_urlsafe(24)
        self.log_path = log_path
        self.proc = None

    def start(self, timeout=600):
        env = {**os.environ, "STRATA_API_KEY": self.api_key}
        log = open(self.log_path, "ab") if self.log_path else subprocess.DEVNULL
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        self.proc = subprocess.Popen(self.args, env=env, stdout=log, stderr=subprocess.STDOUT, creationflags=flags)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise StrataError(f"RustingStrata s'est arrêté (code {self.proc.returncode}) : voir {self.log_path}")
            if self.ready():
                return self.url
            time.sleep(2)
        self.stop()
        raise StrataError("RustingStrata n'est pas prêt (chargement du modèle trop long).")

    def ready(self):
        req = urllib.request.Request(self.url + "/health", headers={"Authorization": f"Bearer {self.api_key}"})
        try:
            with urllib.request.urlopen(req, timeout=3) as resp:  # noqa: S310 (127.0.0.1)
                return resp.status == 200
        except (urllib.error.URLError, OSError):
            return False

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def stop(self):
        if self.running():
            self.proc.terminate()
            try:
                self.proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None
