"""opencode config import."""
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bridge.providers.base import ProviderManager
from bridge.providers.opencode import OpenCodeProvider, _strip_jsonc, find_config
from bridge.store import StateStore


CONFIG = {
    "provider": {
        "xingchi": {
            "npm": "@ai-sdk/openai",
            "options": {"baseURL": "https://api.example.com/v1", "apiKey": "sk-test"},
            "models": {
                "gpt-6.2-sol": {"name": "gpt-6.2-sol",
                                "limit": {"context": 272000, "output": 128000},
                                "modalities": {"input": ["text", "image"]},
                                "reasoning": True},
                "gpt-6.1-sol": {"name": "gpt-6.1-sol"},
            },
        },
        "mirror": {
            "npm": "@ai-sdk/openai",
            "options": {"baseURL": "https://mirror.example.com/v1", "apiKey": "sk-mirror"},
            "models": {"gpt-6.1-sol": {"name": "gpt-6.1-sol"}},
        },
        "non-openai": {
            "npm": "@ai-sdk/anthropic",
            "options": {"baseURL": "https://claude.example.com"},
            "models": {"claude-x": {"name": "claude-x"}},
        },
    }
}


class OpenCodeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ab-opencode-")
        self.home = Path(self.tmp.name)
        folder = self.home / ".config" / "opencode"
        folder.mkdir(parents=True)
        (folder / "opencode.json").write_text(json.dumps(CONFIG), encoding="utf-8")
        self.store = StateStore(root=str(self.home / "data"))
        self.manager = ProviderManager(self.store)

    def tearDown(self):
        self.tmp.cleanup()

    def test_provider_is_registered(self):
        self.assertIn("opencode", self.manager.providers)

    def test_config_is_discovered(self):
        with mock.patch("bridge.providers.opencode.home_dir", return_value=str(self.home)):
            path, data = find_config()
        self.assertEqual(path.name, "opencode.json")
        self.assertIn("provider", data)

    def test_models_are_imported_and_disambiguated(self):
        provider = OpenCodeProvider(self.store, self.manager.settings)
        with mock.patch("bridge.providers.opencode.home_dir", return_value=str(self.home)):
            state = provider.connect("auto")
        self.assertEqual(state["status"], "connected")
        ids = [m["id"] for m in state["models"]]
        self.assertIn("gpt-6.2-sol", ids)
        self.assertIn("mirror:gpt-6.1-sol", ids)
        self.assertNotIn("claude-x", ids)
        luna = next(m for m in state["models"] if m["id"] == "gpt-6.2-sol")
        self.assertEqual(luna["context"], 272000)
        self.assertTrue(luna["images"])
        self.assertTrue(luna["reasoning"])

    def test_jsonc_comments_are_tolerated(self):
        text = '{\n // comment\n "a": 1,\n "b": [1,2,],\n}'
        self.assertEqual(json.loads(_strip_jsonc(text)), {"a": 1, "b": [1, 2]})


OFFICIAL_CLOUD_MODELS = {
    "object": "list",
    "data": [
        {
            "id": "big-pickle", "name": "Big Pickle", "type": "chat",
            "modalities": {"input": ["text"], "output": ["text"]},
            "capabilities": {"tools": {"supported": True}, "reasoning": {"supported": True}},
            "limit": {"context": 200000, "output": 32000},
            "cost": {"text": {"input": {"price": 0}, "output": {"price": 0}}},
            "api": {"chat-completions": {"base_url": "https://opencode.ai/inference/openai/v1"}},
            "recommended_api": "chat-completions",
        },
        {
            "id": "muse-ember-1.1-free", "name": "Muse Ember Free", "type": "chat",
            "modalities": {"input": ["text", "image/png"], "output": ["text"]},
            "capabilities": {"tools": {"supported": True}, "reasoning": {"supported": True}},
            "limit": {"context": 1048576, "output": 128000},
            "cost": {"text": {"input": {"price": 0}, "output": {"price": 0}}},
            "api": {"responses": {"base_url": "https://opencode.ai/inference/openai/v1"}},
            "recommended_api": "responses",
        },
        {
            "id": "gpt-6.2-sol", "name": "Paid Same Name", "type": "chat",
            "modalities": {"input": ["text"], "output": ["text"]},
            "cost": {"text": {"input": {"price": 1.5}, "output": {"price": 6}}},
            "api": {"chat-completions": {"base_url": "https://opencode.ai/inference/openai/v1"}},
            "recommended_api": "chat-completions",
        },
        {
            "id": "jev-1.13-free", "type": "decision",
            "cost": {"text": {"input": {"price": 0}, "output": {"price": 0}}},
            "api": {"systemone": {"base_url": "https://opencode.ai/inference/systemone/v1"}},
        },
        {
            "id": "output-only-zero", "type": "chat",
            "cost": {"text": {"input": {"price": 0.042}, "output": {"price": 0}}},
            "api": {"chat-completions": {"base_url": "https://opencode.ai/inference/openai/v1"}},
        },
        {
            "id": "fake-free-name-free", "type": "chat",
            "cost": {"text": {"input": {"price": 2}, "output": {"price": 1}}},
            "api": {"chat-completions": {"base_url": "https://opencode.ai/inference/openai/v1"}},
        },
    ],
}


def make_db(home, access="st_valid_token_123456789", expires=9999999999999, org="org_test_123"):
    db_dir = home / ".local" / "share" / "opencode"
    db_dir.mkdir(parents=True, exist_ok=True)
    db = db_dir / "opencode.db"
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE credential (id TEXT PRIMARY KEY, integration_id TEXT, label TEXT, value TEXT, active INTEGER, time_updated INTEGER)")
    con.execute("INSERT INTO credential VALUES (?,?,?,?,?,?)", (
        "c1", "opencode", "me", json.dumps({
            "type": "oauth", "access": access, "refresh": "rt_secret_123456789",
            "expires": expires, "metadata": {"orgID": org, "orgName": "Personal"},
        }), 1, 100))
    con.commit()
    con.close()
    return db


class OpenCodeOfficialFreeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ab-oc-official-")
        self.home = Path(self.tmp.name)
        self.folder = self.home / ".config" / "opencode"
        self.folder.mkdir(parents=True)
        (self.folder / "opencode.json").write_text(json.dumps({
            "provider": {
                "xingchi": {
                    "npm": "@ai-sdk/openai",
                    "options": {"baseURL": "https://api.xingchiapi.com/v1", "apiKey": "{env:OC_TEST_XC_KEY}"},
                    "models": {
                        "gpt-6.2-sol": {"name": "xingchi version"},
                        "oc-unconfig-provider-bad-models": {},
                    },
                },
                "bad-models-shape": {
                    "npm": "@ai-sdk/openai",
                    "options": {"baseURL": "https://bad.example.com/v1", "apiKey": "sk-bad"},
                    "models": ["not", "a", "dict"],
                },
            }
        }), encoding="utf-8")
        self.store = StateStore(root=str(self.home / "data"))
        self.manager = ProviderManager(self.store)

    def tearDown(self):
        self.tmp.cleanup()

    def _connect(self):
        provider = OpenCodeProvider(self.store, self.manager.settings)
        with mock.patch("bridge.providers.opencode.home_dir", return_value=str(self.home)), \
             mock.patch("bridge.providers.opencode.http_json", return_value=(200, OFFICIAL_CLOUD_MODELS)) as hj, \
             mock.patch.dict(os.environ, {"OC_TEST_XC_KEY": "real-env-key"}), \
             mock.patch.dict(os.environ, {"OPENCODE_API_KEY": ""}, clear=False):
            # OPENCODE_API_KEY="" -> falls through to sqlite; write db first
            make_db(self.home)
            state = provider.connect("auto")
        return provider, state, hj

    def test_official_free_models_survive_manager_and_flags(self):
        from bridge.providers.base import is_free_model
        provider, state, _ = self._connect()
        self.assertEqual(state["status"], "connected")
        ids = [m["id"] for m in state["models"]]
        # Official bare IDs, custom colliding ones prefixed with provider name
        self.assertIn("big-pickle", ids)
        self.assertIn("muse-ember-1.1-free", ids)
        self.assertIn("gpt-6.2-sol", ids)
        self.assertIn("xingchi:gpt-6.2-sol", ids)
        self.assertNotIn("jev-1.13-free", ids)
        self.manager.providers["opencode"] = provider
        pub = {m["publicId"]: m for m in self.manager.public_models()}
        for fid in ("big-pickle", "muse-ember-1.1-free"):
            self.assertTrue(pub["opencode/" + fid]["free"], fid + " must be marked free in public_models")
            self.assertEqual(pub["opencode/" + fid]["billing"], "免费")
        for fid in ("gpt-6.2-sol", "output-only-zero", "fake-free-name-free"):
            self.assertFalse(pub["opencode/" + fid]["free"], fid + " must NOT be marked free")
            self.assertEqual(pub["opencode/" + fid]["billing"], "OpenCode 计费")

    def test_per_model_protocol_and_official_ownership(self):
        provider, state, _ = self._connect()
        routes = provider.session["routes"]
        _, _, token, proto, hdrs = routes["big-pickle"]
        self.assertEqual(proto, "chat")
        self.assertTrue(token.startswith("st_"))
        self.assertEqual(hdrs.get("x-opencode-org-id"), "org_test_123")
        _, _, _, mproto, _ = routes["muse-ember-1.1-free"]
        self.assertEqual(mproto, "responses")
        # Collision: bare gpt-6.2-sol must go to OFFICIAL endpoint, not xingchi
        _, urls, t, _, _ = routes["gpt-6.2-sol"]
        self.assertEqual(urls["base"], "https://opencode.ai/inference/openai/v1")
        self.assertTrue(t.startswith("st_"))
        # xingchi env expansion worked for its own route
        _, _, xtoken, _, _ = routes["xingchi:gpt-6.2-sol"]
        self.assertEqual(xtoken, "real-env-key")

    def test_expired_oauth_and_bad_db_and_bad_shapes(self):
        # expired token
        make_db(self.home, access="st_expired_1234567890", expires=1)
        provider = OpenCodeProvider(self.store, self.manager.settings)
        with mock.patch("bridge.providers.opencode.home_dir", return_value=str(self.home)):
            with mock.patch.dict(os.environ, {"OPENCODE_API_KEY": ""}, clear=False):
                st = provider.connect("auto")
        # Custom config still works, expired token NOT used
        routes = st.get("meta", {})
        self.assertNotIn("st_expired_1234567890", json.dumps(st, ensure_ascii=False))
        # corrupt db value
        db = self.home / ".local" / "share" / "opencode" / "opencode.db"
        con = sqlite3.connect(str(db))
        con.execute("UPDATE credential SET value='not-json'")
        con.commit()
        con.close()
        with mock.patch("bridge.providers.opencode.home_dir", return_value=str(self.home)):
            with mock.patch.dict(os.environ, {"OPENCODE_API_KEY": ""}, clear=False):
                tok, _, _, expired = __import__("bridge.providers.opencode", fromlist=["_official_credential"])._official_credential()
        self.assertEqual(tok, "")
        self.assertFalse(expired)

    def test_local_catalog_bad_cost_and_ssrf_guard(self):
        from bridge.providers.opencode import _free_cost_list, _is_loopback_http, _local_service_catalog
        self.assertFalse(_free_cost_list([]))
        self.assertFalse(_free_cost_list(None))
        self.assertFalse(_free_cost_list([{"input": 0, "output": 0}, {"input": 0.5, "output": 0}]))
        self.assertFalse(_free_cost_list([{"input": False, "output": False}]))
        self.assertTrue(_free_cost_list([{"input": 0, "output": 0}]))
        self.assertFalse(_is_loopback_http("https://evil.example.com"))
        self.assertFalse(_is_loopback_http("http://169.254.169.254/latest"))
        self.assertFalse(_is_loopback_http("http://user:pass@127.0.0.1:4096"))
        self.assertTrue(_is_loopback_http("http://127.0.0.1:28894"))
        # non-loopback service.json must not trigger HTTP request
        state_dir = self.home / ".local" / "state" / "opencode"
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "service.json").write_text(json.dumps({"url": "http://evil.example.com", "password": "pw"}), encoding="utf-8")
        with mock.patch("bridge.providers.opencode.home_dir", return_value=str(self.home)), \
             mock.patch("bridge.providers.opencode.http_json") as hj:
            self.assertIsNone(_local_service_catalog())
            self.assertFalse(hj.called)


class FreeFlagCoreTest(unittest.TestCase):
    def test_normalize_preserves_free_and_rejects_bool_multiplier(self):
        from bridge.providers.base import is_free_model, normalize_model
        m = normalize_model({"id": "x", "free": True, "billing": "计费"}, "p")
        self.assertIs(m["free"], True)
        self.assertTrue(is_free_model(m))
        self.assertFalse(is_free_model({"multiplier": False, "billing": "积分"}))
        self.assertFalse(is_free_model({"providerMultiplier": False, "billing": "积分"}))
        self.assertFalse(is_free_model(normalize_model({"id": "a", "free": "yes", "billing": "积分"}, "p")))


if __name__ == "__main__":
    unittest.main()
