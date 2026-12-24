"""新增国内外 Agent / 模型服务适配器测试。"""
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bridge.providers import ProviderManager
from bridge.providers.anthropic import (
    AnthropicProvider, anthropic_message_to_chunks, iter_anthropic_chunks, openai_to_anthropic,
)
from bridge.providers.openai_compat import (
    GeminiProvider, KimiProvider, LMStudioProvider, OllamaProvider, OpenAIProvider, QwenProvider, ZhipuProvider,
    normalize_openai_base,
)
from bridge.store import StateStore


class FakeCompat(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    models_status = 200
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
        if self.path.endswith("/models"):
            if FakeCompat.models_status != 200:
                self._send(FakeCompat.models_status, {"error": {"message": "no models"}})
            else:
                self._send(200, {"object": "list", "data": [{"id": "model-a"}, {"id": "model-b"}]})
        elif self.path == "/api/tags":
            self._send(200, {"models": [{"name": "llama3:latest", "details": {"parameter_size": "8B"}}]})
        else:
            self._send(404, {"error": {"message": "not found"}})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        FakeCompat.received.append((self.path, self.headers.get("Authorization"), body))
        if not self.path.endswith("/chat/completions"):
            self._send(404, {"error": {"message": "not found"}})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        chunk = {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": body["model"],
                 "choices": [{"index": 0, "delta": {"content": "compat-ok"}, "finish_reason": None}]}
        self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
        done = {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": body["model"],
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3}}
        self.wfile.write(("data: " + json.dumps(done) + "\n\ndata: [DONE]\n\n").encode())


class FakeAnthropic(BaseHTTPRequestHandler):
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
        FakeAnthropic.received.append(("GET", self.path, {k.lower(): v for k, v in self.headers.items()}, None))
        if self.path == "/v1/models":
            self._send(200, {"data": [{"id": "claude-test", "display_name": "Claude Test"}]})
        else:
            self._send(404, {"error": {"message": "not found"}})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        FakeAnthropic.received.append(("POST", self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        if self.path != "/v1/messages":
            self._send(404, {"error": {"message": "not found"}})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        events = [
            ("message_start", {"type": "message_start", "message": {"id": "msg_1", "usage": {"input_tokens": 7}}}),
            ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "claude-"}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "ok"}}),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 2}}),
            ("message_stop", {"type": "message_stop"}),
        ]
        for event, data in events:
            self.wfile.write(("event: %s\ndata: %s\n\n" % (event, json.dumps(data))).encode())
            self.wfile.flush()


class NewProviderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.compat = ThreadingHTTPServer(("127.0.0.1", 0), FakeCompat)
        cls.compat_port = cls.compat.server_address[1]
        cls.compat_thread = threading.Thread(target=cls.compat.serve_forever, daemon=True)
        cls.compat_thread.start()
        cls.anthropic = ThreadingHTTPServer(("127.0.0.1", 0), FakeAnthropic)
        cls.anthropic_port = cls.anthropic.server_address[1]
        cls.anthropic_thread = threading.Thread(target=cls.anthropic.serve_forever, daemon=True)
        cls.anthropic_thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.compat.shutdown()
        cls.compat.server_close()
        cls.anthropic.shutdown()
        cls.anthropic.server_close()

    def setUp(self):
        FakeCompat.models_status = 200
        FakeCompat.received = []
        FakeAnthropic.received = []
        self.tmp = tempfile.TemporaryDirectory(prefix="ab-newprov-")
        self.store = StateStore(root=self.tmp.name)
        self.settings = self.store.load_settings()

    def tearDown(self):
        self.tmp.cleanup()

    def test_provider_manager_registers_all_new_products(self):
        manager = ProviderManager(self.store)
        for key in ("openai", "anthropic", "gemini", "qwen", "kimi", "zhipu", "ollama", "lmstudio"):
            self.assertIn(key, manager.providers)

    def test_normalize_openai_base(self):
        self.assertEqual(normalize_openai_base("https://api.openai.com")["chatUrl"],
                         "https://api.openai.com/v1/chat/completions")
        self.assertEqual(normalize_openai_base("https://generativelanguage.googleapis.com/v1beta/openai")["base"],
                         "https://generativelanguage.googleapis.com/v1beta/openai")
        self.assertEqual(normalize_openai_base("https://dashscope.aliyuncs.com/compatible-mode/v1")["base"],
                         "https://dashscope.aliyuncs.com/compatible-mode/v1")
        self.assertEqual(normalize_openai_base("https://open.bigmodel.cn/api/paas/v4")["base"],
                         "https://open.bigmodel.cn/api/paas/v4")
        self.assertEqual(normalize_openai_base("http://127.0.0.1:11434")["base"], "http://127.0.0.1:11434/v1")
        with self.assertRaises(Exception):
            normalize_openai_base("http://api.example.com/v1")

    def test_discovery_env_and_local_config(self):
        home = tempfile.mkdtemp(prefix="ab-home-")
        try:
            info = OpenAIProvider(self.store, self.settings).discover(environ={"OPENAI_API_KEY": "sk-env"}, home=home)
            self.assertEqual(info["token"], "sk-env")
            self.assertEqual(info["source"], "env")
            self.assertEqual(info["baseUrl"], "https://api.openai.com/v1")

            codex_dir = os.path.join(home, ".codex")
            os.makedirs(codex_dir, exist_ok=True)
            with open(os.path.join(codex_dir, "auth.json"), "w", encoding="utf-8") as handle:
                json.dump({"OPENAI_API_KEY": "sk-codex"}, handle)
            info = OpenAIProvider(self.store, self.settings).discover(environ={}, home=home)
            self.assertEqual(info["token"], "sk-codex")
            self.assertEqual(info["source"], "config")

            with open(os.path.join(codex_dir, "auth.json"), "w", encoding="utf-8") as handle:
                json.dump({"tokens": {"access_token": "oauth-token"}}, handle)
            info = OpenAIProvider(self.store, self.settings).discover(environ={}, home=home)
            self.assertEqual(info["token"], "")
            self.assertTrue(info["found"])
            self.assertIn("仅支持 OpenAI API Key", info["detail"])

            gem_dir = os.path.join(home, ".gemini")
            os.makedirs(gem_dir, exist_ok=True)
            with open(os.path.join(gem_dir, ".env"), "w", encoding="utf-8") as handle:
                handle.write("GEMINI_API_KEY=gemini-key\n")
            info = GeminiProvider(self.store, self.settings).discover(environ={}, home=home)
            self.assertEqual(info["token"], "gemini-key")
            self.assertEqual(info["source"], "config")

            qwen_dir = os.path.join(home, ".qwen")
            os.makedirs(qwen_dir, exist_ok=True)
            with open(os.path.join(qwen_dir, ".env"), "w", encoding="utf-8") as handle:
                handle.write("OPENAI_API_KEY=qwen-key\nOPENAI_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1\n")
            info = QwenProvider(self.store, self.settings).discover(environ={}, home=home)
            self.assertEqual(info["token"], "qwen-key")
            self.assertIn("compatible-mode", info["baseUrl"])
            # 全局 OPENAI_API_KEY 不应被误当成 Qwen Key
            info = QwenProvider(self.store, self.settings).discover(environ={"OPENAI_API_KEY": "global-openai"}, home=self.tmp.name)
            self.assertEqual(info["token"], "")
        finally:
            import shutil
            shutil.rmtree(home, ignore_errors=True)

    def test_connect_and_stream_openai_compat(self):
        provider = OpenAIProvider(self.store, self.settings)
        base = "http://127.0.0.1:%d/v1" % self.compat_port
        state = provider.connect("manual", {"baseUrl": base, "token": "sk-test", "modelIds": ""})
        self.assertEqual(state["status"], "connected", state.get("error"))
        self.assertEqual([m["id"] for m in state["models"]], ["model-a", "model-b"])
        with open(os.path.join(self.tmp.name, "secrets.json"), encoding="utf-8") as handle:
            raw_secrets = handle.read()
        self.assertNotIn("sk-test", raw_secrets)
        result = provider.chat({"messages": [{"role": "user", "content": "hi"}]}, "model-a")
        self.assertEqual(result["choices"][0]["message"]["content"], "compat-ok")
        self.assertEqual(FakeCompat.received[-1][1], "Bearer sk-test")

        # 环境变量自动发现
        env = {"OPENAI_API_KEY": "sk-auto", "OPENAI_BASE_URL": base}
        with mock.patch.dict(os.environ, env, clear=False):
            state = OpenAIProvider(self.store, self.settings).connect("auto")
        self.assertEqual(state["status"], "connected", state.get("error"))
        self.assertEqual(state["source"], "env")

    def test_local_ollama_and_lmstudio(self):
        FakeCompat.models_status = 404
        provider = OllamaProvider(self.store, self.settings)
        base = "http://127.0.0.1:%d/v1" % self.compat_port
        state = provider.connect("manual", {"baseUrl": base, "token": "", "modelIds": ""})
        self.assertEqual(state["status"], "connected", state.get("error"))
        self.assertEqual([m["id"] for m in state["models"]], ["llama3:latest"])
        self.assertIn("8B", state["models"][0]["note"])
        result = provider.chat({"messages": [{"role": "user", "content": "hi"}]}, "llama3:latest")
        self.assertEqual(result["choices"][0]["message"]["content"], "compat-ok")

        FakeCompat.models_status = 200
        with mock.patch.dict(os.environ, {"LMSTUDIO_HOST": "http://127.0.0.1:%d" % self.compat_port}, clear=False):
            state = LMStudioProvider(self.store, self.settings).connect("auto")
        self.assertEqual(state["status"], "connected", state.get("error"))
        self.assertEqual(state["source"], "local")

    def test_gemini_default_model_fallback(self):
        FakeCompat.models_status = 404
        provider = GeminiProvider(self.store, self.settings)
        base = "http://127.0.0.1:%d/missing" % self.compat_port
        state = provider.connect("manual", {"baseUrl": base, "token": "gemini-key", "modelIds": ""})
        self.assertEqual(state["status"], "connected", state.get("error"))
        self.assertIn("gemini-2.5-flash", [m["id"] for m in state["models"]])

    def test_anthropic_provider_and_conversion(self):
        request = openai_to_anthropic({
            "model": "claude-test", "max_tokens": 128, "stream": True,
            "messages": [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "查天气"},
                {"role": "assistant", "content": None, "tool_calls": [{
                    "id": "call_1", "type": "function", "function": {"name": "get_weather", "arguments": '{"city":"北京"}'}}]},
                {"role": "tool", "tool_call_id": "call_1", "content": "晴"},
            ],
            "tools": [{"type": "function", "function": {"name": "get_weather", "parameters": {"type": "object"}}}],
            "tool_choice": "auto",
        }, "claude-test")
        self.assertEqual(request["system"], "sys")
        self.assertEqual(request["max_tokens"], 128)
        self.assertEqual(request["messages"][1]["content"][0]["type"], "tool_use")
        self.assertEqual(request["messages"][2]["content"][0]["type"], "tool_result")
        self.assertEqual(request["tools"][0]["name"], "get_weather")
        self.assertEqual(request["tool_choice"], {"type": "auto"})

        events = [
            ("message_start", {"type": "message_start", "message": {"usage": {"input_tokens": 3}}}),
            ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "想"}}),
            ("content_block_start", {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "答"}}),
            ("content_block_start", {"type": "content_block_start", "index": 2, "content_block": {"type": "tool_use", "id": "toolu_1", "name": "get_weather"}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": '{"city":"北京"}'}}),
            ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 4}}),
            ("message_stop", {"type": "message_stop"}),
        ]
        chunks = list(iter_anthropic_chunks(events, "claude-test"))
        text = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks if c.get("choices"))
        thinking = "".join(c["choices"][0]["delta"].get("reasoning_content", "") for c in chunks if c.get("choices"))
        self.assertEqual(text, "答")
        self.assertEqual(thinking, "想")
        self.assertEqual(chunks[-1]["choices"][0]["finish_reason"], "tool_calls")
        self.assertEqual(chunks[-1]["usage"]["total_tokens"], 7)
        tool_deltas = [c["choices"][0]["delta"]["tool_calls"][0] for c in chunks
                       if c.get("choices") and c["choices"][0]["delta"].get("tool_calls")]
        self.assertEqual(tool_deltas[0]["function"]["name"], "get_weather")
        self.assertIn("北京", "".join(d.get("function", {}).get("arguments", "") for d in tool_deltas))

        provider = AnthropicProvider(self.store, self.settings)
        env = {"ANTHROPIC_API_KEY": "sk-ant-test", "ANTHROPIC_BASE_URL": "http://127.0.0.1:%d" % self.anthropic_port}
        with mock.patch.dict(os.environ, env, clear=False):
            state = provider.connect("auto")
        self.assertEqual(state["status"], "connected", state.get("error"))
        self.assertEqual([m["id"] for m in state["models"]], ["claude-test"])
        result = provider.chat({"messages": [{"role": "user", "content": "hi"}]}, "claude-test")
        self.assertEqual(result["choices"][0]["message"]["content"], "claude-ok")
        self.assertEqual(result["usage"]["total_tokens"], 9)
        self.assertEqual(FakeAnthropic.received[0][2].get("x-api-key"), "sk-ant-test")
        self.assertEqual(FakeAnthropic.received[0][2].get("anthropic-version"), "2023-06-01")


if __name__ == "__main__":
    unittest.main(verbosity=2)
