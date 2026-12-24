"""Automatic free-first routing."""
import tempfile
import unittest

from bridge.gateway import Router, GatewayError
from bridge.providers.base import Provider, ProviderManager, normalize_model
from bridge.store import StateStore


class FakeProvider(Provider):
    family = "custom"
    region = "TEST"
    region_label = "test"
    builtin = False

    def __init__(self, store, settings, key, models, fail=False):
        self.key = key
        self.name = key
        self.glyph = key[:1]
        self.order = 1
        super().__init__(store, settings)
        self.state["status"] = "connected"
        self.state["models"] = models
        self.fail = fail

    def stream_chat(self, payload, model):
        if self.fail:
            raise RuntimeError("quota exhausted")
        yield {"id": "c", "model": model, "choices": [{"index": 0, "delta": {"role": "assistant", "content": model}, "finish_reason": "stop"}]}


class RoutingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ab-route-")
        self.store = StateStore(root=self.tmp.name)
        self.manager = ProviderManager(self.store)
        self.manager.settings["routing"] = {"enabled": True, "preferFree": True, "allowPaidFallback": True, "maxAttempts": 3}

    def tearDown(self):
        self.tmp.cleanup()

    def test_failed_explicit_model_falls_through_to_auto_candidates(self):
        free = FakeProvider(self.store, self.manager.settings, "free", [normalize_model({"id": "a", "billing": "免费", "free": True}, "free")], fail=True)
        cheap = FakeProvider(self.store, self.manager.settings, "cheap", [normalize_model({"id": "b", "billing": "x0.1"}, "cheap")])
        expensive = FakeProvider(self.store, self.manager.settings, "expensive", [normalize_model({"id": "c", "billing": "x2"}, "expensive")])
        self.manager.providers = {p.key: p for p in (free, cheap, expensive)}
        result = Router(self.manager).chat({"model": "free/a", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(result["model"], "cheap/b")
        self.assertTrue(any(e["result"] == "error" for e in self.manager.route_events))

    def test_auto_request_starts_with_free_when_no_model_specified(self):
        free = FakeProvider(self.store, self.manager.settings, "free", [normalize_model({"id": "a", "free": True, "billing": "免费"}, "free")])
        paid = FakeProvider(self.store, self.manager.settings, "paid", [normalize_model({"id": "b", "billing": "x0.8"}, "paid")])
        self.manager.providers = {p.key: p for p in (paid, free)}
        result = Router(self.manager).chat({"model": "", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(result["model"], "free/a")

    def test_stream_selects_next_model_before_first_token(self):
        free = FakeProvider(self.store, self.manager.settings, "free", [normalize_model({"id": "a", "free": True, "billing": "免费"}, "free")], fail=True)
        paid = FakeProvider(self.store, self.manager.settings, "paid", [normalize_model({"id": "b", "billing": "x0.8"}, "paid")])
        self.manager.providers = {p.key: p for p in (free, paid)}
        provider, model_id, public_model, stream = Router(self.manager).chat_stream({"model": "", "messages": [{"role": "user", "content": "hi"}]})
        chunks = list(stream)
        self.assertEqual(chunks[0]["model"], "paid/b")

    def test_all_candidates_exhausted_exposes_paid_recommendation(self):
        free = FakeProvider(self.store, self.manager.settings, "free", [normalize_model({"id": "a", "free": True, "billing": "免费"}, "free")], fail=True)
        paid = FakeProvider(self.store, self.manager.settings, "paid", [normalize_model({"id": "b", "billing": "x0.8"}, "paid")], fail=True)
        self.manager.providers = {p.key: p for p in (free, paid)}
        provider, model_id, public_model, stream = Router(self.manager).chat_stream({"model": "free/a", "messages": [{"role": "user", "content": "hi"}]})
        with self.assertRaises(GatewayError):
            list(stream)
        self.assertEqual(self.manager.recommendations()[0]["publicId"], "paid/b")


    def test_unknown_multiplier_is_not_free(self):
        """Trae-style records: multiplier unknown but billing is credits -> paid."""
        provider = FakeProvider(self.store, self.manager.settings, "trae", [
            normalize_model({"id": "deepseek-V3", "billing": "Trae 积分"}, "trae"),
            normalize_model({"id": "seed_m8", "billing": "Trae 积分"}, "trae"),
        ])
        self.manager.providers = {"trae": provider}
        self.assertEqual(self.manager.free_models(), [])
        self.assertEqual(ProviderManager.recommendations(self.manager)[0]["publicId"], "trae/deepseek-V3")

    def test_zero_multiplier_counts_as_free(self):
        free = FakeProvider(self.store, self.manager.settings, "wb", [normalize_model({"id": "zero", "multiplier": 0, "billing": ""}, "wb")])
        paid = FakeProvider(self.store, self.manager.settings, "paid", [normalize_model({"id": "b", "billing": "x0.8", "multiplier": 0.8}, "paid")])
        self.manager.providers = {p.key: p for p in (free, paid)}
        self.assertEqual([m["publicId"] for m in self.manager.free_models()], ["wb/zero"])
        result = Router(self.manager).chat({"model": "free", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(result["model"], "wb/zero")

    def test_auto_stops_free_routing_when_switch_is_off(self):
        free = FakeProvider(self.store, self.manager.settings, "free", [normalize_model({"id": "a", "free": True, "billing": "免费"}, "free")])
        paid = FakeProvider(self.store, self.manager.settings, "paid", [normalize_model({"id": "b", "billing": "x0.8", "multiplier": 0.8}, "paid")])
        self.manager.providers = {p.key: p for p in (free, paid)}
        self.manager.set_routing_policy({"freeRouting": False})
        with self.assertRaises(GatewayError) as caught:
            Router(self.manager).chat({"model": "auto", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(caught.exception.code, "no_free_route")

    def test_free_alias_routes_only_free_models(self):
        free = FakeProvider(self.store, self.manager.settings, "free", [normalize_model({"id": "a", "free": True, "billing": "免费"}, "free")])
        paid = FakeProvider(self.store, self.manager.settings, "paid", [normalize_model({"id": "b", "billing": "x0.8"}, "paid")])
        self.manager.providers = {p.key: p for p in (free, paid)}
        result = Router(self.manager).chat({"model": "free", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(result["model"], "free/a")
        self.assertIn("free", [x["id"] for x in Router(self.manager).models_payload()["data"]])

class ExplicitModelErrorTest(unittest.TestCase):
    """A model the caller named must not be silently replaced."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ab-explicit-")
        self.store = StateStore(root=self.tmp.name)
        self.manager = ProviderManager(self.store)
        self.manager.settings["routing"] = {"enabled": True, "preferFree": True, "allowPaidFallback": True, "maxAttempts": 5}

    def tearDown(self):
        self.tmp.cleanup()

    def _provider(self, key, models, error):
        class Broken(FakeProvider):
            def stream_chat(self, payload, model):
                raise error(model)
                yield {}
        return Broken(self.store, self.manager.settings, key, models)

    def test_explicit_model_permission_error_is_reported(self):
        from bridge.util import ProviderError
        denied = self._provider("wb", [normalize_model({"id": "gpt-6-luna", "billing": "x0.3"}, "wb")],
                                lambda model: ProviderError("model [%s] is not allowed for user type [personal_free_user]" % model,
                                                            code="upstream_error", status=400))
        free = FakeProvider(self.store, self.manager.settings, "free", [normalize_model({"id": "ds", "free": True, "billing": "免费"}, "free")])
        self.manager.providers = {p.key: p for p in (denied, free)}
        with self.assertRaises(GatewayError) as caught:
            Router(self.manager).chat({"model": "wb/gpt-6-luna", "messages": [{"role": "user", "content": "hi"}]})
        self.assertIn("not allowed", caught.exception.message)
        self.assertFalse(any(e.get("to") == "free/ds" for e in self.manager.route_events))

    def test_explicit_model_quota_error_still_falls_back(self):
        from bridge.util import ProviderError
        quota = self._provider("wb", [normalize_model({"id": "gpt-6-luna", "billing": "x0.3"}, "wb")],
                               lambda model: ProviderError("quota exhausted", code="quota_exhausted", status=429))
        free = FakeProvider(self.store, self.manager.settings, "free", [normalize_model({"id": "ds", "free": True, "billing": "免费"}, "free")])
        self.manager.providers = {p.key: p for p in (quota, free)}
        result = Router(self.manager).chat({"model": "wb/gpt-6-luna", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(result["model"], "free/ds")

    def test_explicit_model_connection_error_still_falls_back(self):
        from bridge.util import ProviderError
        broken = self._provider("wb", [normalize_model({"id": "gpt-6-luna", "billing": "x0.3"}, "wb")],
                                lambda model: ProviderError("无法连接到上游模型服务", code="network_error", status=0))
        free = FakeProvider(self.store, self.manager.settings, "free", [normalize_model({"id": "ds", "free": True, "billing": "免费"}, "free")])
        self.manager.providers = {p.key: p for p in (broken, free)}
        result = Router(self.manager).chat({"model": "wb/gpt-6-luna", "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(result["model"], "free/ds")

    def test_model_description_is_preserved(self):
        provider = FakeProvider(self.store, self.manager.settings, "wb", [
            normalize_model({"id": "m1", "description": "适合长文写作的旗舰模型"}, "wb")])
        self.manager.providers = {"wb": provider}
        model = self.manager.public_models()[0]
        self.assertEqual(model["description"], "适合长文写作的旗舰模型")


class DynamicProviderPersistenceTest(unittest.TestCase):
    def test_dynamic_service_is_saved_and_hot_loaded(self):
        import tempfile
        from unittest import mock
        from bridge.providers.custom import create_dynamic_provider
        with tempfile.TemporaryDirectory(prefix="ab-dyn-") as directory:
            store = StateStore(root=directory)
            manager = ProviderManager(store)
            with mock.patch("bridge.providers.openai_compat.http_json", return_value=(200, {"data": [{"id": "m1"}]} )):
                provider = create_dynamic_provider(manager, {"name": "Dynamic One", "baseUrl": "https://example.com/v1", "token": "key", "key": "dynamic-one"})
            self.assertEqual(provider.state["status"], "connected")
            fresh = ProviderManager(StateStore(root=directory))
            self.assertIn(provider.key, fresh.providers)
