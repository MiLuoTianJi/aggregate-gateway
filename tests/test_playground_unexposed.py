"""Playground must be able to test connected custom providers even before exposure."""
import tempfile
import unittest

from bridge.providers import ProviderManager
from bridge.providers.base import normalize_model
from bridge.providers.custom import CustomProvider
from bridge.server import BridgeServer
from bridge.store import StateStore


class DummyCustom(CustomProvider):
    def stream_chat(self, payload, model):
        yield {"id": "c", "model": model, "choices": [
            {"index": 0, "delta": {"role": "assistant", "content": "unexposed-ok"},
             "finish_reason": "stop"}]}


class PlaygroundUnexposedTest(unittest.TestCase):
    def test_playground_directly_tests_unexposed_custom_model(self):
        tmp = tempfile.TemporaryDirectory(prefix="ab-pg-unexposed-")
        self.addCleanup(tmp.cleanup)
        store = StateStore(root=tmp.name)
        manager = ProviderManager(store)
        key = "custom-星驰getway"
        cfg = {"name": "星驰getway", "endpoint": "https://api.example.com/v1",
               "protocol": "responses", "models": "gpt-6.3-astra"}
        p = DummyCustom(store, manager.settings, key, cfg)
        p.state["status"] = "connected"
        p.state["models"] = [normalize_model({"id": "gpt-6.3-astra", "name": "gpt-6.3-astra"}, key)]
        manager.add(p)
        # Keep exposure whitelist empty -> model is NOT exposed to /v1/models
        manager.set_exposure({"mode": "selected", "models": []})
        self.assertEqual(manager.exposed_models(), [])
        server = BridgeServer(store, manager, host="127.0.0.1", port=0)
        result = server.playground({"model": key + "/gpt-6.3-astra", "prompt": "hi"})
        self.assertEqual(result["content"], "unexposed-ok")
        self.assertEqual(result["requested"], key + "/gpt-6.3-astra")

    def test_playground_rejects_disconnected_model(self):
        tmp = tempfile.TemporaryDirectory(prefix="ab-pg-reject-")
        self.addCleanup(tmp.cleanup)
        store = StateStore(root=tmp.name)
        manager = ProviderManager(store)
        server = BridgeServer(store, manager, host="127.0.0.1", port=0)
        from bridge.gateway import GatewayError
        with self.assertRaises(GatewayError):
            server.playground({"model": "custom-nonexistent/m", "prompt": "hi"})


if __name__ == "__main__":
    unittest.main()
