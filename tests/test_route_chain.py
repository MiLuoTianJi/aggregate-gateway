"""Unified model: caller-visible order, quota fallback, and explicit failures."""
import tempfile
import unittest

from bridge.gateway import GatewayError, Router
from bridge.providers.base import Provider, ProviderManager, normalize_model
from bridge.store import StateStore
from bridge.util import ProviderError


class ChainProvider(Provider):
    family = "custom"
    region = "TEST"
    region_label = "test"
    builtin = False

    def __init__(self, store, settings, key, models, behavior=None):
        self.key = key
        self.name = key.upper()
        self.glyph = key[:1]
        self.order = 1
        super().__init__(store, settings)
        self.state["status"] = "connected"
        self.state["plan"] = {"remaining": 100}
        self.state["models"] = models
        self.behavior = behavior or (lambda model: model)
        self.calls = []

    def stream_chat(self, payload, model):
        self.calls.append(model)
        self.behavior(model)
        yield {"id": "c", "model": model,
               "choices": [{"index": 0, "delta": {"role": "assistant", "content": model},
                            "finish_reason": "stop"}]}


class RouteChainTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ab-chain-")
        self.store = StateStore(root=self.tmp.name)
        self.manager = ProviderManager(self.store)
        self.manager.settings["routing"] = {"enabled": True, "preferFree": True,
                                            "allowPaidFallback": True, "maxAttempts": 5}

    def tearDown(self):
        self.tmp.cleanup()

    def provider(self, key, model_id, behavior=None):
        provider = ChainProvider(self.store, self.manager.settings, key,
                                 [normalize_model({"id": model_id, "name": model_id}, key)],
                                 behavior)
        self.manager.add(provider)
        return provider

    def set_chain(self, *refs):
        self.manager.set_route_chain(list(refs))

    def request(self, model="omniroute"):
        return Router(self.manager).chat({"model": model, "messages": [{"role": "user", "content": "hi"}]})

    def test_unified_model_uses_saved_order_not_catalog_order(self):
        first = self.provider("zeta", "m")
        second = self.provider("alpha", "m")
        self.set_chain("zeta/m", "alpha/m")
        result = self.request()
        self.assertEqual(first.calls, ["m"])
        self.assertEqual(second.calls, [])
        self.assertEqual(result["model"], "omniroute")

    def test_quota_failure_moves_to_next_entry_and_never_returns_early(self):
        def no_quota(model):
            raise ProviderError("quota exhausted", code="quota_exhausted", status=429)
        broken = self.provider("first", "m", no_quota)
        healthy = self.provider("second", "m")
        self.set_chain("first/m", "second/m")
        result = self.request()
        self.assertEqual(broken.calls, ["m"])
        self.assertEqual(healthy.calls, ["m"])
        self.assertEqual(result["choices"][0]["message"]["content"], "m")
        # The single response keeps the caller-visible unified id across the switch.
        self.assertEqual(result["model"], "omniroute")

    def test_exclusions_are_skipped_with_reasons_until_nothing_remains(self):
        disabled = self.provider("off", "m")
        disabled.state["models"][0]["enabled"] = False
        exhausted = self.provider("empty", "m")
        exhausted.state["plan"]["remaining"] = 0
        self.set_chain("off/m", "empty/m")
        with self.assertRaises(GatewayError) as caught:
            self.request()
        self.assertEqual(caught.exception.code, "route_chain_unavailable")
        self.assertIn("off/m", caught.exception.message)
        self.assertIn("empty/m", caught.exception.message)

    def test_empty_chain_is_an_actionable_configuration_error(self):
        self.provider("only", "m")
        with self.assertRaises(GatewayError) as caught:
            self.request()
        self.assertEqual(caught.exception.code, "route_chain_empty")
        self.assertIn("omniroute", caught.exception.message)
        self.assertIn("对外暴露 → 模型顺序", caught.exception.message)

    def test_removed_member_is_reported_not_silently_dropped(self):
        healthy = self.provider("here", "m")
        self.set_chain("gone/m", "here/m")
        state = self.manager.unified_route_state()
        self.assertEqual(state["status"][0]["publicId"], "gone/m")
        self.assertFalse(state["status"][0]["ready"])
        self.assertEqual(state["ready"], 1)
        result = self.request()
        self.assertEqual(result["choices"][0]["message"]["content"], "m")
        self.assertEqual(healthy.calls, ["m"])

    def test_unified_name_is_visible_and_configurable(self):
        provider = self.provider("one", "m")
        self.set_chain("one/m")
        payload = Router(self.manager).models_payload()
        unified = next(item for item in payload["data"] if item["id"] == "omniroute")
        self.assertEqual(unified["route_chain"], ["one/m"])
        self.assertEqual(provider.calls, [])
        self.manager.settings["routing"]["unifiedModel"] = "my-gateway"
        self.set_chain("one/m")
        self.assertEqual(self.manager.unified_model_name(), "my-gateway")
        self.request("my-gateway")
        self.assertEqual(provider.calls, ["m"])

    def test_failed_member_stays_disabled_until_manual_requeue(self):
        flaky = self.provider("flaky", "m", lambda model: (_ for _ in ()).throw(RuntimeError("boom")))
        self.provider("stable", "m")
        self.set_chain("flaky/m", "stable/m")
        self.request()
        state = self.manager.unified_route_state()
        entry = next(item for item in state["status"] if item["publicId"] == "flaky/m")
        self.assertFalse(entry["ready"])
        self.assertTrue(entry["disabled"])
        # Second request never retries flaky automatically
        self.request()
        self.assertEqual(flaky.calls, ["m"])
        self.assertTrue(self.manager.requeue_route_health("flaky/m"))
        self.assertTrue(self.manager.unified_route_state()["status"][0]["ready"])
        self.request()
        self.assertEqual(flaky.calls, ["m", "m"])

    def test_omni_route_aliases_share_one_chain(self):
        provider = self.provider("one", "m")
        self.set_chain("one/m")
        for alias in ("omniroute", "agent-gateway", "agent-getway"):
            self.request(alias)
        self.assertEqual(provider.calls, ["m", "m", "m"])
        self.assertEqual(self.manager.route_chain(), ["one/m"])


class RouteChainApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import json
        import threading
        import urllib.error
        import urllib.request
        from bridge.server import BridgeServer
        cls.json, cls.urllib_error, cls.urllib_request = json, urllib.error, urllib.request
        cls.tmp = tempfile.TemporaryDirectory(prefix="ab-chain-api-")
        store = StateStore(root=cls.tmp.name)
        manager = ProviderManager(store)
        provider = ChainProvider(store, manager.settings, "api-one",
                                 [normalize_model({"id": "m", "name": "M"}, "api-one")])
        manager.add(provider)
        cls.manager = manager
        cls.server = BridgeServer(store, manager, port=0).start()
        cls.base = "http://127.0.0.1:%d" % cls.server.port
        cls.admin = cls.server.admin_token
        cls.key = cls.server.api_key

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        cls.tmp.cleanup()

    def admin_post(self, path, body):
        request = self.urllib_request.Request(
            self.base + path, data=self.json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Bridge-Token": self.admin}, method="POST")
        with self.urllib_request.urlopen(request, timeout=5) as response:
            return response.status, self.json.loads(response.read().decode("utf-8"))

    def test_chain_can_be_saved_and_is_exposed_in_state(self):
        status, body = self.admin_post("/api/routing/chain", {"models": ["api-one/m", "api-one/m"]})
        self.assertEqual(status, 200)
        self.assertEqual(body["unified"]["models"], ["api-one/m"])
        request = self.urllib_request.Request(self.base + "/api/state",
                                              headers={"X-Bridge-Token": self.admin})
        with self.urllib_request.urlopen(request, timeout=5) as response:
            state = self.json.loads(response.read().decode("utf-8"))
        self.assertEqual(state["routeChain"]["name"], "omniroute")
        self.assertEqual(state["routeChain"]["models"], ["api-one/m"])

    def test_invalid_chain_is_rejected_without_breaking_state(self):
        self.admin_post("/api/routing/chain", {"models": ["api-one/m"]})
        for index, models in enumerate(("api-one/m", [""], [None], ["x" * 301], list(range(300)))):
            request = self.urllib_request.Request(
                self.base + "/api/routing/chain",
                data=self.json.dumps({"models": models}).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-Bridge-Token": self.admin},
                method="POST")
            with self.assertRaises(self.urllib_error.HTTPError, msg="invalid chain %d accepted" % index) as caught:
                self.urllib_request.urlopen(request, timeout=5)
            self.assertEqual(caught.exception.code, 400)
        self.assertEqual(self.manager.route_chain(), ["api-one/m"])

    def test_management_endpoints_require_admin_token(self):
        request = self.urllib_request.Request(
            self.base + "/api/routing/chain", data=b'{"models":["api-one/m"]}',
            headers={"Content-Type": "application/json"}, method="POST")
        with self.assertRaises(self.urllib_error.HTTPError) as caught:
            self.urllib_request.urlopen(request, timeout=5)
        self.assertEqual(caught.exception.code, 401)

    def test_registered_agent_endpoint_creates_a_non_model_placeholder(self):
        status, body = self.admin_post("/api/agents/register",
                                       {"name": "未来 Agent", "website": "https://example.com"})
        self.assertEqual(status, 200)
        provider = self.manager.get(body["key"])
        self.assertIsNotNone(provider)
        self.assertEqual(provider.state["models"], [])
        self.assertEqual(provider.state["status"], "disconnected")


class RegisteredAgentTest(unittest.TestCase):
    def test_registered_agent_is_identity_only_and_persists(self):
        with tempfile.TemporaryDirectory(prefix="ab-register-") as directory:
            from bridge.providers.catalog import add_registered_agent
            manager = ProviderManager(StateStore(root=directory))
            entry = add_registered_agent(manager, "未来 Agent", website="https://example.com")
            provider = manager.get(entry["key"])
            self.assertEqual(provider.state["status"], "disconnected")
            self.assertEqual(provider.state["models"], [])
            self.assertTrue(provider.state.get("registered"))
            self.assertNotIn(provider.key, [m["provider"] for m in manager.public_models()])
            fresh = ProviderManager(StateStore(root=directory))
            self.assertIn(entry["key"], fresh.providers)
            self.assertEqual(fresh.get(entry["key"]).name, "未来 Agent")
