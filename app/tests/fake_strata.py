#!/usr/bin/env python3
"""Faux binaire RustingStrata pour les tests (aucun modèle réel) : même ligne de commande, API compatible OpenAI.

Sert GET /v1/models (identifiant = nom du fichier GGUF) et POST /v1/chat/completions ; pas de /health, pour
vérifier le repli du contrôle de santé sur /v1/models. Une requête d'analyse (« Réponds UNIQUEMENT par un objet
JSON ») reçoit un JSON de validation ou d'extraction documentaire ; les autres reçoivent un texte.
"""
import argparse
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

p = argparse.ArgumentParser()
p.add_argument("--model", required=True)
p.add_argument("--host", default="127.0.0.1")
p.add_argument("--port", type=int, required=True)
p.add_argument("--mmproj", default="")
args, _ = p.parse_known_args()
MODEL_ID = os.path.basename(args.model)


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, data):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/v1/models":
            return self._send(200, {"object": "list", "data": [{"id": MODEL_ID, "object": "model"}]})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            return self._send(404, {"error": "not found"})
        req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        if req.get("model") != MODEL_ID:
            return self._send(404, {"error": f"model {req.get('model')} not loaded"})
        system = next((m["content"] for m in req["messages"] if m["role"] == "system"), "")
        images = sum(1 for m in req["messages"] if isinstance(m.get("content"), list)
                     for part in m["content"] if part.get("type") == "image_url")
        if "documentaire" in system:
            text = json.dumps({"document_type": "facture", "classification_confidence": 0.9,
                               "fields": [{"name": "numero", "value": "FA-1", "page": 1, "zone": "haut-droite",
                                           "source": "visual", "confidence": 0.95}], "confidence": 0.9})
        elif "UNIQUEMENT par un objet JSON" in system:
            text = json.dumps({"coherence": "COHERENT", "category_match": True, "image_description_match": True,
                               "findings": [], "observations": {"visual": [f"{images} image(s) vue(s)"],
                                                                "declared_unverifiable": []},
                               "confidence": 0.9, "summary": "ok"})
        else:
            text = f"Réponse de {MODEL_ID}"
        self._send(200, {"id": "c1", "object": "chat.completion", "model": MODEL_ID,
                         "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                                      "finish_reason": "stop"}],
                         "usage": {"prompt_tokens": 12, "completion_tokens": 7, "total_tokens": 19}})


ThreadingHTTPServer((args.host, args.port), H).serve_forever()
