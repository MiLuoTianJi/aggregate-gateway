import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bridge import codex_config
from bridge.providers import ProviderManager
from bridge.providers.custom import CustomProvider, normalize_chat_url, parse_model_ids, validate_auth
from bridge.store import StateStore
from bridge.util import ProviderError


class FakeOpenAI(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    received = []

    def log_message(self, *_args):
        pass

    def _send(self, status, payload, ctype="application/json"):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/v1/models":
            self._send(200, {"object": "list", "data": [{"id": "relay-a"}, {"id": "relay-b"}]})
        else:
            self._send(404, {"error": {"message": "not found"}})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        FakeOpenAI.received.append((self.path, self.headers.get("Authorization"), body))
        if self.path != "/v1/chat/completions":
            self._send(404, {"error": {"message": "not found"}})
            return
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            for piece in ["relay", "-ok"]:
                chunk = {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": body["model"],
                         "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}]}
                self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
                self.wfile.flush()
            done = {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": body["model"],
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}}
            self.wfile.write(("data: " + json.dumps(done) + "\n\ndata: [DONE]\n\n").encode())
        else:
            self._send(200, {"id": "c1", "object": "chat.completion", "created": 1, "model": body["model"],
                             "choices": [{"index": 0, "message": {"role": "assistant", "content": "relay-ok"}, "finish_reason": "stop"}],
                             "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}})


class CustomProviderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeOpenAI)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ab-custom-")
        self.store = StateStore(root=self.tmp.name)
        self.settings = self.store.load_settings()

    def tearDown(self):
        self.tmp.cleanup()

    def test_url_and_auth_validation(self):
        info = normalize_chat_url("https://api.example.com")
        self.assertEqual(info["chatUrl"], "https://api.example.com/v1/chat/completions")
        self.assertEqual(info["modelsUrl"], "https://api.example.com/v1/models")
        info = normalize_chat_url("https://api.example.com/v1/chat/completions")
        self.assertEqual(info["base"], "https://api.example.com/v1")
        with self.assertRaises(ProviderError):
            normalize_chat_url("http://api.example.com/v1")  # 非回环 HTTP 被拒绝
        with self.assertRaises(ProviderError):
            normalize_chat_url("https://user:pass@api.example.com/v1")
        with self.assertRaises(ProviderError):
            validate_auth("Content-Type", "")
        self.assertEqual(parse_model_ids("a, b\nc，d"), ["a", "b", "c", "d"])

    def test_connect_discover_and_stream(self):
        provider = CustomProvider(self.store, self.settings, "custom-test", {"name": "测试中转", "endpoint": ""})
        state = provider.connect("manual", {"name": "测试中转", "baseUrl": "http://127.0.0.1:%d/v1" % self.port,
                                            "token": "sk-test-key", "modelIds": ""})
        self.assertEqual(state["status"], "connected", state.get("error"))
        self.assertEqual([m["id"] for m in state["models"]], ["relay-a", "relay-b"])
        self.assertEqual(state["meta"]["baseUrl"], "http://127.0.0.1:%d/v1" % self.port)
        # API Key 已用 DPAPI 加密保存，不落明文
        raw_secrets = open(os.path.join(self.tmp.name, "secrets.json"), encoding="utf-8").read()
        self.assertNotIn("sk-test-key", raw_secrets)
        # 流式对话
        result = provider.chat({"messages": [{"role": "user", "content": "hi"}]}, "relay-a")
        self.assertEqual(result["choices"][0]["message"]["content"], "relay-ok")
        self.assertEqual(result["usage"]["total_tokens"], 5)
        self.assertEqual(FakeOpenAI.received[-1][1], "Bearer sk-test-key")
        self.assertEqual(FakeOpenAI.received[-1][2]["model"], "relay-a")
        # 刷新模型
        state = provider.refresh()
        self.assertEqual(state["status"], "connected")

    def test_manager_custom_persistence(self):
        manager = ProviderManager(self.store)
        self.settings = manager.settings
        provider = CustomProvider(self.store, manager.settings, "custom-persist", {"name": "持久化", "endpoint": ""})
        manager.add(provider)
        manager.settings.setdefault("customProviders", {})["custom-persist"] = {
            "name": "持久化", "endpoint": "http://127.0.0.1:%d/v1" % self.port, "authHeader": "Authorization",
            "authPrefix": "Bearer ", "models": "relay-a"}
        self.store.save_settings(manager.settings)
        self.store.set_secrets("custom-persist", {"apiKey": "sk-test-key"})
        # 重新加载
        manager2 = ProviderManager(self.store)
        loaded = manager2.get("custom-persist")
        self.assertIsNotNone(loaded)
        state = loaded.connect("auto")
        self.assertEqual(state["status"], "connected", state.get("error"))
        self.assertEqual([m["id"] for m in state["models"]], ["relay-a"])


class CodexConfigTest(unittest.TestCase):
    def test_apply_and_restore(self):
        with tempfile.TemporaryDirectory(prefix="ab-codex-") as tmp:
            path = os.path.join(tmp, "config.toml")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write('# my comment\nmodel = "old"\n')
            record = codex_config.apply_config(path, "http://127.0.0.1:18792/v1", "deepseek/deepseek-flash")
            text = open(path, encoding="utf-8").read()
            self.assertIn("model = \"deepseek/deepseek-flash\"", text)
            self.assertIn("agent_bridge", text)
            self.assertIn("wire_api = \"responses\"", text)
            self.assertIn("env_key = \"AGENT_BRIDGE_API_KEY\"", text)
            self.assertIn("# my comment", text)
            self.assertTrue(record["backup_path"])
            self.assertTrue(codex_config.restore_config(path))
            self.assertEqual(open(path, encoding="utf-8").read(), '# my comment\nmodel = "old"\n')

    def test_rejects_remote_gateway(self):
        with tempfile.TemporaryDirectory(prefix="ab-codex-") as tmp:
            path = os.path.join(tmp, "config.toml")
            with self.assertRaises(codex_config.ConfigError):
                codex_config.apply_config(path, "http://example.com/v1", "m")


if __name__ == "__main__":
    unittest.main(verbosity=2)
