"""Only local, simulated API providers. No account discovery or paid requests."""
import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from bridge.model_checks import ModelChecks
from bridge.providers.base import ProviderManager
from bridge.providers.custom import create_custom_provider, normalize_chat_url
from bridge.providers.opencode import OpenCodeProvider
from bridge.server import BridgeServer
from bridge.store import StateStore
from bridge.util import ProviderError, http_json, http_request


class ResponsesOnly(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def reply(self, data, status=200):
        sse = isinstance(data, list)
        if sse:
            text = "".join("data: %s\n\n" % json.dumps(event) for event in data)
        else:
            text = json.dumps(data)
        self.send_response(status)
        self.send_header("Content-Type", "text/event-stream" if sse else "application/json")
        self.end_headers()
        self.wfile.write(text.encode())

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append((self.path, body, self.headers.get("Authorization")))
        ident = body["model"]
        if ident == "blocked":
            return self.reply({"error": {"message": "restricted /responses sk-private-example"}}, 403)
        if ident == "unrelated":
            return self.reply({"error": {"message": "Model not found on /chat/completions or /responses"}}, 404)
        if ident == "heartbeat":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            try:
                for _ in range(150):
                    self.wfile.write(b": heartbeat\n\n")
                    self.wfile.flush()
                    time.sleep(.02)
            except OSError:
                self.server.heartbeat_closed.set()
            return
        if ident == "limited":
            return self.reply({"error": {"message": "private info"}}, 429)
        if self.path != "/v1/responses":
            return self.reply({"error": {"message": "Use /v1/responses instead"}}, 400)
        answer = {"type": "message", "content": [{"type": "output_text", "text": "OK"}]}
        final = {"status": "completed", "output": [answer], "usage": {"input_tokens": 3, "output_tokens": 1}}
        if ident == "json":
            return self.reply(final)
        if ident == "empty":
            return self.reply({"status": "completed", "output": []})
        events = [{"type": "response.output_text.delta", "delta": part} for part in "OK"]
        if ident == "broken":
            return self.reply(events)
        if ident == "error":
            return self.reply(events + [{"type": "response.failed", "response": {"error": {"message": "lost"}}}])
        if ident == "tool":
            call = {"type": "function_call", "call_id": "c1", "name": "lookup", "arguments": ""}
            events = [{"type": "response.output_item.added", "item": call, "output_index": 0},
                      {"type": "response.function_call_arguments.delta", "output_index": 0, "delta": "{}"}]
            final["output"] = [dict(call, arguments="{}")]
        if ident == "final":
            events = []
        self.reply(events + [{"type": "response.completed", "response": final}])


class BridgeChecksTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), ResponsesOnly)
        cls.endpoint = "http://127.0.0.1:%s/v1" % cls.httpd.server_port
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.httpd.server_close)
        cls.addClassCleanup(cls.httpd.shutdown)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = StateStore(root=tmp.name, demo=True)
        self.manager = ProviderManager(self.store)
        self.manager.get("demo").connect()
        self.httpd.calls = []
        self.provider = create_custom_provider(self.manager, {
            "name": "relay", "baseUrl": self.endpoint, "protocol": "responses", "token": "sk-local-dummy",
            "modelIds": "vendor/basic, json, empty, broken, error, blocked, limited, tool, final, heartbeat"})
        self.server = BridgeServer(self.store, self.manager, port=0)
        self.addCleanup(self.server.stop)
        self.ref = self.provider.key + "/vendor/basic"

    def post(self, path, body, admin=False):
        headers = ({"X-Bridge-Token": self.server.admin_token} if admin else
                   {"Authorization": "Bearer " + self.server.api_key})
        return http_json("POST", "http://127.0.0.1:%d%s" % (self.server.port, path), headers=headers, body=body)

    def test_client_to_responses_only_server(self):
        self.server.start()
        messages = [{"role": "system", "content": "test"}, {"role": "user", "content": "hi"}]
        status, data = self.post("/v1/chat/completions", {"model": self.ref, "messages": messages})
        self.assertEqual(status, 200, data)
        self.assertEqual(data["choices"][0]["message"]["content"], "OK")
        self.assertEqual(data["usage"]["total_tokens"], 4)
        path, body, key = self.httpd.calls[0]
        self.assertEqual(path, "/v1/responses")
        self.assertEqual(key, "Bearer sk-local-dummy")
        self.assertFalse(body["store"])
        self.assertEqual(body["instructions"], "test")
        self.assertEqual(body["model"], "vendor/basic")
        self.assertEqual(body["input"], messages[1:])
        status, data = self.post("/v1/responses", {"model": self.ref, "input": "hi"})
        self.assertEqual(data["output"][0]["content"][0]["text"], "OK")
        status, data = self.post("/v1/messages", {"model": self.ref, "max_tokens": 64, "messages": messages[1:]})
        self.assertEqual(data["content"][0]["text"], "OK")
        status, _, raw = http_request("POST", "http://127.0.0.1:%d/v1/chat/completions" % self.server.port,
                                      headers={"Authorization": "Bearer " + self.server.api_key},
                                      body={"model": self.ref, "messages": messages, "stream": True})
        self.assertEqual(status, 200)
        self.assertIn(b"[DONE]", raw)
        self.assertEqual(raw.count(b'"content":'), 2)

    def test_function_call_history_and_output(self):
        result = self.provider.chat({"messages": [{"role": "user", "content": "hello"},
            {"role": "assistant", "tool_calls": [{"id": "a", "function": {"name": "lookup", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "a", "content": "found"}], "max_tokens": 128,
            "tools": [{"type": "function", "function": {"name": "lookup"}}]}, "tool")
        choice = result["choices"][0]
        self.assertEqual(choice["finish_reason"], "tool_calls")
        calls = choice["message"]["tool_calls"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["function"], {"name": "lookup", "arguments": "{}"})
        body = self.httpd.calls[0][1]
        self.assertEqual(body["max_output_tokens"], 128)
        self.assertEqual(body["tools"][0]["name"], "lookup")
        self.assertEqual(body["input"][-1], {"type": "function_call_output", "call_id": "a", "output": "found"})

    def test_protocol_selection_and_persistence(self):
        urls = normalize_chat_url(self.endpoint + "/responses/")
        self.assertEqual(urls["base"], self.endpoint)
        self.assertEqual(urls["modelsUrl"], self.endpoint + "/models")
        self.assertEqual(urls["protocol"], "responses")
        self.assertEqual(self.store.load_settings()["customProviders"][self.provider.key]["protocol"], "responses")
        self.assertEqual(self.provider.refresh()["status"], "connected")
        for model in ("json", "final"):
            result = self.provider.chat({"messages": [{"role": "user", "content": "hi"}]}, model)
            self.assertEqual(result["choices"][0]["message"]["content"], "OK")
        self.assertEqual([x[0] for x in self.httpd.calls], ["/v1/responses"] * 2)
        self.server.admin_provider_action(self.provider, "connect", {"mode": "manual", "protocol": "auto"})
        self.provider.chat({"messages": [{"role": "user", "content": "hi"}]}, "json")
        self.assertEqual([x[0] for x in self.httpd.calls[-2:]], ["/v1/chat/completions", "/v1/responses"])
        with self.assertRaises(ProviderError):
            self.provider.chat({"messages": [{"role": "user", "content": "hi"}]}, "blocked")
        self.assertEqual(len(self.httpd.calls), 5)
        self.assertEqual(self.httpd.calls[-1][0], "/v1/chat/completions")

    def test_unrelated_errors_do_not_trigger_a_second_request(self):
        self.server.admin_provider_action(self.provider, "connect", {"mode": "manual", "protocol": "auto"})
        with self.assertRaises(ProviderError) as caught:
            self.provider.chat({"messages": [{"role": "user", "content": "test"}]}, "unrelated")
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual([path for path, *_ in self.httpd.calls], ["/v1/chat/completions"])

    def test_changed_origin_requires_a_new_key(self):
        for token in ("", "    "):
            state = self.provider.connect("manual", {"baseUrl": "https://example.invalid/v1", "token": token})
            self.assertEqual(state["status"], "error")
            self.assertIn("重新填写 API Key", state["error"])
            self.assertEqual(self.provider._cfg()["endpoint"], self.endpoint)
        self.assertFalse(self.httpd.calls)

    def test_heartbeat_cannot_keep_check_open(self):
        self.httpd.heartbeat_closed = threading.Event()
        checks = ModelChecks(self.manager, self.server.record, timeout=.25)
        result = checks.run({"model": self.provider.key + "/heartbeat"})
        self.assertFalse(result["ok"])
        self.assertEqual(result["label"], "请求超时")
        self.assertTrue(self.httpd.heartbeat_closed.wait(1.5))
        self.assertTrue(checks.run({"model": self.ref})["ok"])

    def test_admin_only_exact_model_no_exposure_change(self):
        self.server.start()
        self.manager.set_exposure({"mode": "selected", "models": []})
        body = {"model": self.ref, "prompt": "do not pass arbitrary prompts", "max_tokens": 500}
        self.assertEqual(self.post("/api/models/test", body)[0], 401)
        self.assertFalse(self.httpd.calls)
        status, result = self.post("/api/models/test", body, True)
        self.assertEqual(status, 200, result)
        self.assertTrue(result["ok"])
        self.assertEqual(result["model"], self.ref)
        self.assertEqual(result["completion_tokens"], 1)
        self.assertEqual(self.httpd.calls[0][1]["max_output_tokens"], 64)
        self.assertEqual(self.httpd.calls[0][1]["input"][0]["content"], "只回复 OK")
        self.assertEqual(self.manager.exposed_models(), [])
        self.assertNotIn("只回复", str(self.store.load_logs()))

    def test_unavailable_never_sent(self):
        checks = self.server.model_checks
        for ref in ("free", "auto", "omniroute", "vendor/basic", "custom-relay/missing"):
            with self.assertRaises(ProviderError):
                checks.run({"model": ref})
        with self.assertRaises(ProviderError):
            checks.run({"model": self.ref, "freeOnly": True})
        self.provider.state["plan"] = {"remaining": 0}
        with self.assertRaises(ProviderError):
            checks.run({"model": self.ref})
        self.provider.state["plan"] = None
        self.provider.state["models"][0]["enabled"] = False
        with self.assertRaises(ProviderError):
            checks.run({"model": self.ref})
        self.assertFalse(self.httpd.calls)

    def test_failures_do_not_route_to_demo(self):
        for ident in ("blocked", "limited", "empty", "broken", "error"):
            with self.subTest(ident=ident):
                result = self.server.model_checks.run({"model": self.provider.key + "/" + ident})
                self.assertFalse(result["ok"])
                self.assertNotIn("private", str(result))
                self.assertEqual(self.httpd.calls[-1][1]["model"], ident)
        self.assertEqual(len(self.httpd.calls), 5)
        self.assertFalse(self.manager.route_events)
        self.assertNotIn("private", str(self.store.load_logs()))

    def test_timeout_cannot_change_result_later(self):
        resume, finished = threading.Event(), threading.Event()
        def stalled(*_args):
            resume.wait(2)
            yield {"choices": [{"delta": {"content": "OK"}, "finish_reason": "stop"}]}
            finished.set()
        with patch.object(self.provider, "stream_chat", stalled):
            checks = ModelChecks(self.manager, self.server.record, timeout=0.02)
            result = checks.run({"model": self.ref})
            with self.assertRaises(ProviderError):
                checks.run({"model": self.ref})
            resume.set()
            self.assertTrue(finished.wait(2))
        self.assertFalse(result["ok"])
        self.assertEqual(result["label"], "请求超时")

    def test_opencode_upstream_identity(self):
        provider = OpenCodeProvider(self.store, self.manager.settings)
        entries = [{"name": "a", "base": self.endpoint, "token": "one", "models": [{"id": "same"}]},
                   {"name": "b", "base": self.endpoint + "/responses", "token": "two",
                    "models": [{"id": "same"}, {"id": "vendor/unique"}]}]
        with patch.object(provider, "_entries", return_value=(None, entries)):
            self.assertEqual(provider.connect()["status"], "connected")
        for model in ("b:same", "vendor/unique"):
            provider.chat({"messages": [{"role": "user", "content": "test"}]}, model)
        self.assertEqual([(path, body["model"], key) for path, body, key in self.httpd.calls],
                         [("/v1/responses", "same", "Bearer two"), ("/v1/responses", "vendor/unique", "Bearer two")])
