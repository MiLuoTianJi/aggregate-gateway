"""Expose/hide models to the public API."""
import tempfile
import unittest

from bridge.gateway import Router, GatewayError
from bridge.providers.base import ProviderManager, normalize_model
from bridge.store import StateStore
from tests.test_routing import FakeProvider


class ExposureTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ab-expose-")
        self.store = StateStore(root=self.tmp.name)
        self.manager = ProviderManager(self.store)
        self.manager.settings["routing"] = {"enabled": True, "preferFree": False, "allowPaidFallback": True}

    def tearDown(self):
        self.tmp.cleanup()

    def _with_two(self):
        a = FakeProvider(self.store, self.manager.settings, "wb", [
            normalize_model({"id": "gpt-a", "billing": "x0.1"}, "wb"),
            normalize_model({"id": "gpt-b", "billing": "x0.2"}, "wb"),
        ])
        b = FakeProvider(self.store, self.manager.settings, "trae", [
            normalize_model({"id": "seed", "billing": "x0.3"}, "trae"),
        ])
        self.manager.providers = {"wb": a, "trae": b}

    def test_default_mode_exposes_everything(self):
        self._with_two()
        self.assertEqual(self.manager.exposure()["mode"], "all")
        self.assertEqual(len(self.manager.exposed_models()), 3)

    def test_selected_mode_limits_public_models(self):
        self._with_two()
        self.manager.set_exposure({"mode": "selected", "models": ["wb/gpt-a"]})
        exposed = [m["publicId"] for m in self.manager.exposed_models()]
        self.assertEqual(exposed, ["wb/gpt-a"])
        payload = Router(self.manager).models_payload()
        ids = {m["id"] for m in payload["data"]}
        self.assertIn("wb/gpt-a", ids)
        self.assertNotIn("wb/gpt-b", ids)
        self.assertNotIn("trae/seed", ids)

    def test_hidden_model_cannot_be_called(self):
        self._with_two()
        self.manager.set_exposure({"mode": "selected", "models": ["wb/gpt-a"]})
        router = Router(self.manager)
        with self.assertRaises(GatewayError):
            router.chat({"model": "wb/gpt-b", "messages": [{"role": "user", "content": "hi"}]})

    def test_new_models_are_exposed_in_all_mode(self):
        self._with_two()
        self.manager.set_exposure({"mode": "selected", "models": ["wb/gpt-a"]})
        self.manager.set_exposure({"mode": "all"})
        self.assertEqual(len(self.manager.exposed_models()), 3)

    def test_hide_helper_removes_ids(self):
        self._with_two()
        self.manager.set_exposure({"mode": "selected", "models": ["wb/gpt-a", "wb/gpt-b"]})
        self.manager.set_exposure({"hide": ["wb/gpt-b"]})
        self.assertEqual([m["publicId"] for m in self.manager.exposed_models()], ["wb/gpt-a"])

    def test_free_route_respects_exposure(self):
        free = FakeProvider(self.store, self.manager.settings, "free", [
            normalize_model({"id": "hidden", "free": True, "billing": "免费"}, "free"),
            normalize_model({"id": "shown", "free": True, "billing": "免费"}, "free"),
        ])
        self.manager.providers = {"free": free}
        self.manager.set_exposure({"mode": "selected", "models": ["free/shown"]})
        self.assertEqual([m["publicId"] for m in self.manager.free_models()], ["free/shown"])


if __name__ == "__main__":
    unittest.main()
