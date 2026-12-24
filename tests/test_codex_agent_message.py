"""Codex Responses input items: agent_message and other non-chat history entries."""
import tempfile
import unittest

from bridge.gateway import GatewayError, convert_responses_input, Router
from bridge.providers.base import Provider, ProviderManager, normalize_model
from bridge.store import StateStore
from bridge.util import ProviderError


class EchoProvider(Provider):
    family = "custom"
    region = "TEST"
    region_label = "test"
    builtin = False

    def __init__(self, store, settings, key, models):
        self.key = key
        self.name = key
        self.glyph = key[:1]
        self.order = 1
        super().__init__(store, settings)
        self.state["status"] = "connected"
        self.state["models"] = models

    def stream_chat(self, payload, model):
        yield {"id": "c", "model": model,
               "choices": [{"index": 0, "delta": {"role": "assistant", "content": "ok"},
                            "finish_reason": "stop"}]}


class CodexAgentMessageTest(unittest.TestCase):
    def test_agent_message_is_accepted_and_kept_as_assistant_context(self):
        items = [
            {"type": "message", "role": "user", "content": "hello"},
            {"type": "agent_message", "text": "previous agent summary"},
            {"type": "reasoning", "summary": "hidden"},
            {"type": "message", "role": "user", "content": "continue"},
        ]
        messages = convert_responses_input(items, "system prompt")
        self.assertEqual([m["role"] for m in messages], ["system", "user", "assistant", "user"])
        self.assertEqual(messages[2]["content"], "previous agent summary")

    def test_agent_message_without_text_is_skipped_and_bad_input_still_rejected(self):
        items = [
            {"type": "message", "role": "user", "content": "hi"},
            {"type": "agent_message"},
            {"type": "unknown_future_type"},
        ]
        with self.assertRaises(GatewayError) as caught:
            convert_responses_input(items)
        self.assertIn("unknown_future_type", caught.exception.message)
        self.assertEqual(convert_responses_input(items[:2])[0]["content"], "hi")

    def test_unified_omniroute_end_to_end_with_codex_agent_message(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = StateStore(root=tmp.name)
        manager = ProviderManager(store)
        provider = EchoProvider(store, manager.settings, "demo",
                                [normalize_model({"id": "m", "name": "m"}, "demo")])
        manager.add(provider)
        manager.set_route_chain(["demo/m"])
        result = Router(manager).chat({
            "model": "omniroute",
            "input": [
                {"type": "message", "role": "user", "content": "hi"},
                {"type": "agent_message", "text": "context"},
            ],
        })
        self.assertEqual(result["model"], "omniroute")
        self.assertEqual(result["choices"][0]["message"]["content"], "ok")


if __name__ == "__main__":
    unittest.main()
