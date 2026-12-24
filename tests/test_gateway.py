import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bridge.gateway import Router, anthropic_to_chat, chat_to_anthropic
from bridge.providers.base import Provider, normalize_model
from bridge.server import BridgeServer
from bridge.store import StateStore
from bridge.util import ProviderError


class MockProvider(Provider):
    key = "mock"
    family = "custom"
    name = "Mock 服务"
    region = "CUSTOM"
    region_label = "测试"
    glyph = "M"
    builtin = False
    supports_tools = True

    def __init__(self, store, settings):
        super().__init__(store, settings)
        self.state = self._empty_state()
        self.state.update({
            "status": "connected", "source": "manual",
            "account": {"name": "测试账号", "uid": "u1", "detail": "测试"},
            "plan": {"planName": "Test", "isPaid": False, "total": 100, "remaining": 60, "used": 40,
                     "unit": "credits", "currency": "credits", "unlimited": False, "expiresAt": None,
                     "packages": [], "note": "测试额度"},
            "models": [
                normalize_model({"id": "alpha", "name": "Alpha", "context": 128000, "billing": "×1 积分"}, self.key),
                normalize_model({"id": "beta", "name": "Beta", "context": 32000, "billing": "×0.5 积分"}, self.key),
            ],
        })

    def stream_chat(self, payload, model):
        messages = payload.get("messages") or []
        last = messages[-1].get("content") if messages else ""
        if isinstance(last, list):
            last = " ".join(str(p.get("text", "")) for p in last if isinstance(p, dict))
        if payload.get("tools") and "天气" in str(last):
            yield {"id": "mock-1", "object": "chat.completion.chunk", "created": 1, "model": model,
                   "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": [
                       {"index": 0, "id": "call_mock", "type": "function",
                        "function": {"name": "get_weather", "arguments": '{"city":"北京"}'}}]}, "finish_reason": None}]}
            yield {"id": "mock-1", "object": "chat.completion.chunk", "created": 1, "model": model,
                   "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
                   "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}
            return
        for piece in ["你好", "，我是 ", "Mock"]:
            yield {"id": "mock-1", "object": "chat.completion.chunk", "created": 1, "model": model,
                   "choices": [{"index": 0, "delta": {"role": "assistant", "content": piece}, "finish_reason": None}]}
        yield {"id": "mock-1", "object": "chat.completion.chunk", "created": 1, "model": model,
               "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
               "usage": {"prompt_tokens": 8, "completion_tokens": 4, "total_tokens": 12}}


class GatewayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="ab-gw-")
        cls.store = StateStore(root=cls.tmp.name)
        from bridge.providers import ProviderManager
        cls.manager = ProviderManager(cls.store)
        cls.mock = MockProvider(cls.store, cls.manager.settings)
        cls.manager.add(cls.mock)
        cls.server = BridgeServer(cls.store, cls.manager, port=0).start()
        cls.base = "http://127.0.0.1:%d" % cls.server.port
        cls.key = cls.server.api_key
        cls.admin = cls.server.admin_token

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        cls.tmp.cleanup()

    # ---------- 辅助 ----------
    def request(self, path, method="GET", body=None, headers=None):
        hdrs = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(self.base + path, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")

    def gateway(self, path, body, stream=False):
        return self.request(path, "POST", body, {"Authorization": "Bearer " + self.key})

    def admin_api(self, path, method="GET", body=None, token=None):
        return self.request(path, method, body, {"X-Bridge-Token": token if token is not None else self.admin})

    # ---------- 测试 ----------
    def test_health_and_models_auth(self):
        status, raw = self.request("/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["status"], "ok")
        status, _ = self.request("/v1/models")
        self.assertEqual(status, 401)
        status, raw = self.request("/v1/models", headers={"Authorization": "Bearer " + self.key})
        self.assertEqual(status, 200)
        ids = [m["id"] for m in json.loads(raw)["data"]]
        self.assertIn("mock/alpha", ids)
        self.assertIn("mock/beta", ids)
        # x-api-key 同样可用
        status, _ = self.request("/v1/models", headers={"x-api-key": self.key})
        self.assertEqual(status, 200)

    def test_manual_scan_endpoint_is_admin_only_and_deduplicated(self):
        status, _ = self.request("/api/scan", "POST", {})
        self.assertEqual(status, 401)

        started = threading.Event()
        release = threading.Event()

        def blocking_scan():
            started.set()
            release.wait(2)
            return {}

        with mock.patch.object(self.manager, "auto_connect_all", side_effect=blocking_scan):
            status, raw = self.admin_api("/api/scan", "POST", {})
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(raw)["started"])
            self.assertTrue(started.wait(1))

            status, raw = self.admin_api("/api/scan", "POST", {})
            self.assertEqual(status, 200)
            self.assertFalse(json.loads(raw)["started"])
            release.set()
            deadline = time.time() + 2
            while self.server.auto_connecting and time.time() < deadline:
                time.sleep(0.01)
            self.assertFalse(self.server.auto_connecting)

    def test_chat_non_stream(self):
        status, raw = self.gateway("/v1/chat/completions", {
            "model": "mock/alpha", "messages": [{"role": "user", "content": "你好"}]})
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertEqual(data["object"], "chat.completion")
        self.assertEqual(data["model"], "mock/alpha")
        self.assertEqual(data["choices"][0]["message"]["content"], "你好，我是 Mock")
        self.assertEqual(data["choices"][0]["finish_reason"], "stop")
        self.assertEqual(data["usage"]["total_tokens"], 12)

    def test_chat_stream(self):
        status, raw = self.gateway("/v1/chat/completions", {
            "model": "mock/alpha", "messages": [{"role": "user", "content": "你好"}], "stream": True})
        self.assertEqual(status, 200)
        self.assertIn("data: [DONE]", raw)
        chunks = [json.loads(line[6:]) for line in raw.splitlines() if line.startswith("data: ") and "[DONE]" not in line]
        text = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks if c.get("choices"))
        self.assertEqual(text, "你好，我是 Mock")
        self.assertEqual(chunks[0]["model"], "mock/alpha")

    def test_bare_model_and_unknown(self):
        status, raw = self.gateway("/v1/chat/completions", {
            "model": "alpha", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["model"], "alpha")
        status, raw = self.gateway("/v1/chat/completions", {
            "model": "mock/nope", "messages": [{"role": "user", "content": "hi"}]})
        # mock 未限制模型，未知前缀才 404
        self.assertIn(status, (200, 404))
        status, raw = self.gateway("/v1/chat/completions", {
            "model": "unknown/x", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(raw)["error"]["code"], "model_not_found")

    def test_disabled_and_unavailable_models_are_blocked(self):
        self.admin_api("/api/providers/mock/models", "POST", {"modelId": "beta", "enabled": False})
        try:
            status, raw = self.gateway("/v1/chat/completions", {
                "model": "mock/beta", "messages": [{"role": "user", "content": "hi"}]})
            self.assertEqual(status, 403)
            self.assertEqual(json.loads(raw)["error"]["code"], "model_disabled")

            status, raw = self.gateway("/v1/chat/completions", {
                "model": "beta", "messages": [{"role": "user", "content": "hi"}]})
            self.assertEqual(status, 403)
            self.assertEqual(json.loads(raw)["error"]["code"], "model_disabled")

            status, raw = self.gateway("/v1/responses", {"model": "mock/beta", "input": "hi"})
            self.assertEqual(status, 403)
            self.assertEqual(json.loads(raw)["error"]["code"], "model_disabled")
        finally:
            self.admin_api("/api/providers/mock/models", "POST", {"modelId": "beta", "enabled": True})

        self.mock.state["models"].append(normalize_model({"id": "gamma", "name": "Gamma", "callable": False}, self.mock.key))
        try:
            status, raw = self.gateway("/v1/chat/completions", {
                "model": "mock/gamma", "messages": [{"role": "user", "content": "hi"}]})
            self.assertEqual(status, 400)
            self.assertEqual(json.loads(raw)["error"]["code"], "model_unavailable")
        finally:
            self.mock.state["models"] = [m for m in self.mock.state["models"] if m["id"] != "gamma"]

    def test_tools_passthrough(self):
        tools = [{"type": "function", "function": {"name": "get_weather", "description": "天气",
                                                    "parameters": {"type": "object", "properties": {"city": {"type": "string"}}}}}]
        status, raw = self.gateway("/v1/chat/completions", {
            "model": "mock/alpha", "messages": [{"role": "user", "content": "查一下北京天气"}], "tools": tools})
        self.assertEqual(status, 200)
        message = json.loads(raw)["choices"][0]["message"]
        self.assertEqual(message["tool_calls"][0]["function"]["name"], "get_weather")
        self.assertEqual(json.loads(message["tool_calls"][0]["function"]["arguments"]), {"city": "北京"})
        self.assertEqual(json.loads(raw)["choices"][0]["finish_reason"], "tool_calls")

    def test_responses_non_stream_and_stream(self):
        body = {"model": "mock/alpha", "input": "你好", "max_output_tokens": 32}
        status, raw = self.gateway("/v1/responses", body)
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertEqual(data["status"], "completed")
        text = "".join(p["text"] for item in data["output"] for p in item.get("content", []))
        self.assertEqual(text, "你好，我是 Mock")
        self.assertEqual(data["usage"]["input_tokens"], 8)

        body["stream"] = True
        status, raw = self.gateway("/v1/responses", body)
        self.assertEqual(status, 200)
        self.assertIn("event: response.created", raw)
        self.assertIn("event: response.output_text.delta", raw)
        self.assertIn("event: response.completed", raw)

    def test_responses_tools(self):
        tools = [{"type": "function", "name": "get_weather", "description": "天气",
                  "parameters": {"type": "object", "properties": {"city": {"type": "string"}}}}]
        status, raw = self.gateway("/v1/responses", {
            "model": "mock/alpha", "input": [{"role": "user", "content": "查一下北京天气"}], "tools": tools})
        self.assertEqual(status, 200)
        data = json.loads(raw)
        call = next(item for item in data["output"] if item["type"] == "function_call")
        self.assertEqual(call["name"], "get_weather")
        self.assertEqual(json.loads(call["arguments"]), {"city": "北京"})

    def test_responses_builtin_tools_are_ignored(self):
        tools = [
            {"type": "web_search"},
            {"type": "web_search_preview"},
            {"type": "image_generation"},
            {"type": "function", "name": "get_weather", "description": "天气",
             "parameters": {"type": "object", "properties": {"city": {"type": "string"}}}},
        ]
        status, raw = self.gateway("/v1/responses", {
            "model": "mock/alpha", "input": [{"role": "user", "content": "查一下北京天气"}],
            "tools": tools, "tool_choice": {"type": "web_search"}})
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertEqual(data["status"], "completed")
        call = next(item for item in data["output"] if item["type"] == "function_call")
        self.assertEqual(call["name"], "get_weather")

        # 仅带内置工具 + required 时也不应报错
        status, raw = self.gateway("/v1/responses", {
            "model": "mock/alpha", "input": "你好", "tools": [{"type": "web_search"}],
            "tool_choice": "required"})
        self.assertEqual(status, 200)

    def test_anthropic_non_stream_and_stream(self):
        body = {"model": "mock/alpha", "max_tokens": 64, "messages": [{"role": "user", "content": "你好"}]}
        status, raw = self.gateway("/v1/messages", body)
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertEqual(data["type"], "message")
        self.assertEqual(data["content"][0]["text"], "你好，我是 Mock")
        self.assertEqual(data["stop_reason"], "end_turn")

        body["stream"] = True
        status, raw = self.gateway("/v1/messages", body)
        self.assertEqual(status, 200)
        self.assertIn("event: message_start", raw)
        self.assertIn("event: content_block_delta", raw)
        self.assertIn("event: message_stop", raw)
        self.assertIn("你好", raw)

    def test_anthropic_tools_conversion(self):
        chat = anthropic_to_chat({
            "model": "mock/alpha", "max_tokens": 64, "system": "sys",
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "查天气"}]},
                {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_1", "name": "get_weather", "input": {"city": "上海"}}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "晴 25 度"}]},
            ],
            "tools": [{"name": "get_weather", "description": "天气", "input_schema": {"type": "object", "properties": {"city": {"type": "string"}}}}],
        })
        self.assertEqual(chat["messages"][0], {"role": "system", "content": "sys"})
        self.assertEqual(chat["messages"][2]["tool_calls"][0]["function"]["name"], "get_weather")
        self.assertEqual(chat["messages"][3]["role"], "tool")
        self.assertEqual(chat["tools"][0]["function"]["name"], "get_weather")
        back = chat_to_anthropic({"choices": [{"message": {"content": None, "tool_calls": [
            {"id": "call_1", "function": {"name": "get_weather", "arguments": '{"city":"北京"}'}}]}, "finish_reason": "tool_calls"}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2}}, "mock/alpha")
        self.assertEqual(back["stop_reason"], "tool_use")
        self.assertEqual(back["content"][0]["input"], {"city": "北京"})

    def test_models_detail_endpoint(self):
        headers = {"Authorization": "Bearer " + self.key}
        status, raw = self.request("/v1/models/mock/alpha", headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["id"], "mock/alpha")
        status, raw = self.request("/v1/models/mock%2Falpha", headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["id"], "mock/alpha")
        status, raw = self.request("/v1/models/mock/nope", headers=headers)
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(raw)["error"]["code"], "model_not_found")
        status, _ = self.request("/v1/models/mock/alpha")
        self.assertEqual(status, 401)

    def test_anthropic_error_shape(self):
        status, raw = self.gateway("/v1/messages", {
            "model": "mock/alpha", "max_tokens": 32, "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(status, 200)
        status, raw = self.request("/v1/messages", "POST", {
            "model": "mock/alpha", "max_tokens": 32, "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(status, 401)
        error = json.loads(raw)
        self.assertEqual(error["type"], "error")
        self.assertEqual(error["error"]["type"], "authentication_error")

        self.admin_api("/api/providers/mock/models", "POST", {"modelId": "beta", "enabled": False})
        try:
            status, raw = self.gateway("/v1/messages", {
                "model": "mock/beta", "max_tokens": 32, "messages": [{"role": "user", "content": "hi"}]})
            self.assertEqual(status, 403)
            error = json.loads(raw)
            self.assertEqual(error["type"], "error")
            self.assertEqual(error["error"]["type"], "permission_error")
            self.assertEqual(error["error"]["code"], "model_disabled")
        finally:
            self.admin_api("/api/providers/mock/models", "POST", {"modelId": "beta", "enabled": True})

    def test_streaming_upstream_error_events(self):
        def failing_stream(payload, model):
            yield {"id": "mock-1", "object": "chat.completion.chunk", "created": 1, "model": model,
                   "choices": [{"index": 0, "delta": {"role": "assistant", "content": "部分"}, "finish_reason": None}]}
            raise ProviderError("上游连接中断", code="upstream_error", status=502)

        with mock.patch.object(self.mock, "stream_chat", side_effect=failing_stream):
            status, raw = self.gateway("/v1/chat/completions", {
                "model": "mock/alpha", "messages": [{"role": "user", "content": "hi"}], "stream": True})
            self.assertEqual(status, 200)
            self.assertIn("上游连接中断", raw)
            self.assertIn("data: [DONE]", raw)

            status, raw = self.gateway("/v1/responses", {
                "model": "mock/alpha", "input": "hi", "stream": True})
            self.assertEqual(status, 200)
            self.assertIn("event: response.failed", raw)
            self.assertIn("上游连接中断", raw)

            status, raw = self.gateway("/v1/messages", {
                "model": "mock/alpha", "max_tokens": 32,
                "messages": [{"role": "user", "content": "hi"}], "stream": True})
            self.assertEqual(status, 200)
            self.assertIn("event: error", raw)
            self.assertIn("上游连接中断", raw)

    def test_admin_api_auth_and_actions(self):
        status, _ = self.admin_api("/api/state", token="wrong")
        self.assertEqual(status, 401)
        status, raw = self.admin_api("/api/state")
        self.assertEqual(status, 200)
        state = json.loads(raw)
        self.assertEqual(state["gateway"]["baseUrl"], self.base + "/v1")
        self.assertTrue(any(p["key"] == "mock" for p in state["providers"]))
        self.assertEqual(len(state["models"]), 2)

        # 停用模型
        status, raw = self.admin_api("/api/providers/mock/models", "POST", {"modelId": "beta", "enabled": False})
        self.assertEqual(status, 200)
        status, raw = self.admin_api("/api/state")
        state = json.loads(raw)
        self.assertEqual([m["publicId"] for m in state["models"]], ["mock/alpha"])
        # 重新启用
        self.admin_api("/api/providers/mock/models", "POST", {"modelId": "beta", "enabled": True})

        # 手动追加模型
        status, _ = self.admin_api("/api/providers/mock/manual-models", "POST", {"modelIds": "gamma, delta"})
        self.assertEqual(status, 200)
        status, raw = self.admin_api("/api/state")
        ids = [m["publicId"] for m in json.loads(raw)["models"]]
        self.assertIn("mock/gamma", ids)
        # 清理，避免影响其他用例
        for model_id in ("gamma", "delta"):
            self.admin_api("/api/providers/mock/remove-model", "POST", {"modelId": model_id})

    def test_playground(self):
        status, raw = self.admin_api("/api/playground", "POST", {"model": "mock/alpha", "prompt": "你好"})
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertEqual(data["content"], "你好，我是 Mock")
        self.assertEqual(data["finish_reason"], "stop")

    def test_index_has_admin_token(self):
        status, html = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn(self.admin, html)
        self.assertNotIn("__ADMIN_TOKEN__", html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
