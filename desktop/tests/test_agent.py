"""Agent desktop face à un faux Y-GPU et à une fausse instance RustingStrata (route /v1/chat/completions)."""
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from ygpu_desktop import config, strata  # noqa: E402
from ygpu_desktop.agent import Agent, AuthError  # noqa: E402

TOKEN = "ygnode_test"
STATE = {"tasks": [], "results": [], "engine_calls": [], "node_status": "active", "engine_status": 200}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, status, payload):
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path == "/v1/chat/completions":
            STATE["engine_calls"].append((self.headers.get("Authorization"), body))
            if STATE["engine_status"] != 200:
                return self._send(STATE["engine_status"], {})
            text = '{"coherence": "COHERENT"}' if body.get("response_format") else "Bonjour"
            return self._send(200, {"choices": [{"message": {"content": text}}],
                                    "usage": {"prompt_tokens": 7, "completion_tokens": 3}})
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            return self._send(401, {"message": "Jeton de machine invalide ou révoqué."})
        if self.path == "/api/v1/workshop/heartbeat":
            STATE["heartbeat"] = body
            return self._send(200, {"data": {"status": STATE["node_status"], "capabilities": ["chat", "validate"]}})
        if self.path == "/api/v1/workshop/tasks/claim":
            return self._send(200, {"data": STATE["tasks"].pop(0) if STATE["tasks"] else None})
        if self.path.startswith("/api/v1/workshop/tasks/"):
            STATE["results"].append((self.path, body))
            return self._send(200, {"data": {"accepted": True}})
        self._send(404, {})


class AgentTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        STATE.update(tasks=[], results=[], engine_calls=[], node_status="active", engine_status=200)
        self.cfg = config.Config(server_url=self.url, token=TOKEN, strata_managed=False, engine_url=self.url,
                                 engine_api_key="cle-strata")
        self.events = []
        self.agent = Agent(self.cfg, on_event=lambda k, t: self.events.append((k, t)))

    def test_validation_task(self):
        STATE["tasks"].append({"task_id": "req_1", "kind": "validate", "json": True, "max_tokens": 900,
                               "temperature": 0.1, "deadline_seconds": 60,
                               "messages": [{"role": "system", "content": "x"}, {"role": "user", "content": "y"}]})
        self.assertTrue(self.agent.step())
        auth, body = STATE["engine_calls"][0]
        self.assertEqual(auth, "Bearer cle-strata")
        self.assertEqual(body["response_format"], {"type": "json_object"})
        path, result = STATE["results"][0]
        self.assertEqual(path, "/api/v1/workshop/tasks/req_1/result")
        self.assertEqual(result, {"text": '{"coherence": "COHERENT"}', "tokens_in": 7, "tokens_out": 3})
        self.assertEqual(self.agent.done, 1)
        self.assertTrue(STATE["heartbeat"]["engine"].startswith("rustingstrata:"))

    def test_idle(self):
        self.assertFalse(self.agent.step())
        self.assertEqual(STATE["results"], [])

    def test_engine_failure_sends_nothing(self):
        STATE["engine_status"] = 500
        STATE["tasks"].append({"task_id": "req_2", "kind": "chat", "messages": [], "deadline_seconds": 30})
        self.assertTrue(self.agent.step())
        self.assertEqual(STATE["results"], [], "aucune réponse inventée : Y-GPU rendra la tâche au serveur")
        self.assertEqual(self.agent.failed, 1)

    def test_paused_node_does_not_claim(self):
        STATE["node_status"] = "paused"
        STATE["tasks"].append({"task_id": "req_3", "kind": "chat", "messages": []})
        self.agent.cfg.heartbeat_seconds = 0
        self.agent.stop_event.set()  # pas d'attente réelle
        self.assertFalse(self.agent.step())
        self.assertEqual(len(STATE["tasks"]), 1)

    def test_revoked_token_stops(self):
        self.agent.cfg.token = "ygnode_revoque"
        with self.assertRaises(AuthError):
            self.agent.step()
        self.agent.run()  # s'arrête de lui-même
        self.assertEqual(self.agent.state, "arrêté")


class ConfigTest(unittest.TestCase):
    def test_https_required_outside_lan(self):
        cfg = config.Config(server_url="http://gpu.exemple.sn", token=TOKEN, strata_managed=False)
        self.assertTrue(any("HTTPS" in e for e in config.validate(cfg)))
        cfg.server_url = "http://192.168.1.20:5000"
        self.assertEqual(config.validate(cfg), [])

    def test_saved_file_is_private(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(config, "config_dir", lambda: config.Path(d)):
            p = config.save(config.Config(token=TOKEN))
            if os.name == "posix":
                self.assertEqual(os.stat(p).st_mode & 0o777, 0o600)
            self.assertEqual(config.load().token, TOKEN)


class StrataTest(unittest.TestCase):
    def test_command_matches_server(self):
        with tempfile.TemporaryDirectory() as d:
            b, m, mm = (os.path.join(d, n) for n in ("rustingstrata", "Qwen3.5-4B-Q8_0.gguf", "mmproj-F16.gguf"))
            for f in (b, m, mm):
                open(f, "w").close()
            args = strata.build_command(b, m, 8080, mm)
            self.assertEqual(args[:2], [b, "serve"])
            self.assertIn("127.0.0.1:8080", args)
            self.assertEqual(args[args.index("--backend") + 1], "cuda")
            self.assertIn("--gpu", args)
            self.assertEqual(args[-2:], ["--mmproj", mm])
            self.assertFalse(any("KEY" in a.upper() for a in args), "clé jamais sur la ligne de commande")

    def test_missing_model(self):
        with self.assertRaises(strata.StrataError):
            strata.build_command("/inexistant", "/inexistant.gguf", 8080)


if __name__ == "__main__":
    unittest.main()
