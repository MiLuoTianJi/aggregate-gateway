"""CC Switch provider import tests.

Hard contract: importing must create a dedicated "聚合网关" provider row and NEVER
modify or overwrite the user's currently active provider.
"""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bridge import cc_switch
from bridge.util import ProviderError


SCHEMA = """
CREATE TABLE providers (
    id TEXT NOT NULL,
    app_type TEXT NOT NULL,
    name TEXT NOT NULL,
    settings_config TEXT NOT NULL,
    website_url TEXT,
    category TEXT,
    created_at INTEGER,
    sort_index INTEGER,
    notes TEXT,
    icon TEXT,
    icon_color TEXT,
    meta TEXT NOT NULL DEFAULT '{}',
    is_current BOOLEAN NOT NULL DEFAULT 0,
    in_failover_queue BOOLEAN NOT NULL DEFAULT 0,
    cost_multiplier TEXT NOT NULL DEFAULT '1.0',
    limit_daily_usd TEXT,
    limit_monthly_usd TEXT,
    provider_type TEXT,
    PRIMARY KEY (id, app_type)
);
CREATE TABLE provider_endpoints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider_id TEXT,
    app_type TEXT,
    url TEXT,
    added_at INTEGER
);
"""


class FakeStore:
    def local_api_key(self):
        return "sk-local-gateway-key-1234567890"


class FakeManager:
    def __init__(self):
        self.store = FakeStore()

    def unified_model_name(self):
        return "omniroute"

    def exposed_models(self):
        return [
            {"publicId": "workbuddy/kimi-k3", "id": "kimi-k3", "name": "Kimi K3",
             "billing": "免费", "free": True, "context": 128000, "enabled": True},
            {"publicId": "deepseek/ds-flash", "id": "ds-flash", "name": "DS Flash",
             "billing": "计费", "context": 64000, "enabled": True},
        ]


class FakeServer:
    host = "127.0.0.1"
    port = 18792

    def public_state(self):
        return {"gateway": {
            "baseUrl": "http://127.0.0.1:18792/v1",
            "rootUrl": "http://127.0.0.1:18792",
            "apiKey": "sk-local-gateway-key-1234567890",
        }}


class CcSwitchProviderImportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ccswitch-test-")
        self.db = Path(self.tmp.name) / "cc-switch.db"
        con = sqlite3.connect(str(self.db))
        con.executescript(SCHEMA)
        self.current_codex = (json.dumps({"auth": {"OPENAI_API_KEY": "keep-me-secret"},
                                          "config": 'model = "gpt-keep"\nbase = "keep"\n'},
                                         ensure_ascii=False))
        self.current_claude = json.dumps({"env": {"ANTHROPIC_AUTH_TOKEN": "keep-claude"}}, ensure_ascii=False)
        con.execute("INSERT INTO providers (id, app_type, name, settings_config, is_current) VALUES (?,?,?,?,1)",
                    ("user-codex-current", "codex", "星驰公益", self.current_codex))
        con.execute("INSERT INTO providers (id, app_type, name, settings_config, is_current) VALUES (?,?,?,?,1)",
                    ("user-claude-current", "claude", "星驰kiro", self.current_claude))
        con.commit()
        con.close()
        self.env_patch = mock.patch.dict("os.environ", {"CC_SWITCH_DB": str(self.db), "CODEX_HOME": self.tmp.name})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.addCleanup(self.tmp.cleanup)

    def _all_providers(self):
        con = sqlite3.connect(str(self.db))
        rows = con.execute("SELECT id, app_type, name, settings_config, is_current FROM providers").fetchall()
        con.close()
        return {(r[0], r[1]): r for r in rows}

    def _assert_current_untouched(self):
        rows = self._all_providers()
        self.assertEqual(rows[("user-codex-current", "codex")][3], self.current_codex)
        self.assertEqual(rows[("user-codex-current", "codex")][4], 1)
        self.assertEqual(rows[("user-claude-current", "claude")][3], self.current_claude)
        self.assertEqual(rows[("user-claude-current", "claude")][4], 1)

    def test_import_creates_new_provider_and_never_overwrites_current(self):
        r = cc_switch.import_provider_to_cc_switch(
            FakeManager(), apps=["codex", "claude", "opencode", "dsh"], server=FakeServer())
        self.assertTrue(r["ok"])
        self.assertTrue(r["activeUnchanged"])
        self.assertGreaterEqual(r["created"], 4)
        self._assert_current_untouched()
        rows = self._all_providers()
        for app in ("codex", "claude", "opencode", "dsh"):
            key = ("aggregate-gateway-local" if app in ("opencode", "dsh") else "aggregate-gateway-" + app, app)
            self.assertIn(key, rows)
            self.assertEqual(rows[key][2], "聚合网关")
            self.assertEqual(rows[key][4], 0, "our imported row must never be auto-activated")
        # Check payload contents
        codex_cfg = json.loads(rows[("aggregate-gateway-codex", "codex")][3])
        self.assertEqual(codex_cfg["auth"]["OPENAI_API_KEY"], "sk-local-gateway-key-1234567890")
        self.assertIn('base_url = "http://127.0.0.1:18792/v1"', codex_cfg["config"])
        slugs = [m["slug"] for m in codex_cfg["modelCatalog"]["models"]]
        self.assertIn("omniroute", slugs)
        self.assertIn("workbuddy/kimi-k3", slugs)
        claude_cfg = json.loads(rows[("aggregate-gateway-claude", "claude")][3])
        self.assertEqual(claude_cfg["env"]["ANTHROPIC_BASE_URL"], "http://127.0.0.1:18792")
        # Legacy entrypoint must ALSO never overwrite current provider
        cc_switch.import_to_cc_switch(FakeManager(), include_exposed=True)
        self._assert_current_untouched()

    def test_reimport_updates_our_row_without_duplicates(self):
        cc_switch.import_provider_to_cc_switch(FakeManager(), apps=["codex", "opencode"], server=FakeServer())
        r2 = cc_switch.import_provider_to_cc_switch(FakeManager(), apps=["codex", "opencode"], server=FakeServer())
        self.assertEqual(r2["created"], 0)
        self.assertEqual(r2["updated"], 2)
        rows = self._all_providers()
        ours = [k for k in rows if "aggregate-gateway" in k[0]]
        self.assertEqual(len(ours), 2)
        self._assert_current_untouched()

    def test_bad_inputs_raise_and_leave_db_unchanged(self):
        before = self._all_providers()
        with self.assertRaises(ProviderError):
            cc_switch.import_provider_to_cc_switch(FakeManager(), apps=["unknown-app"], server=FakeServer())
        with self.assertRaises(ProviderError):
            cc_switch.import_provider_to_cc_switch(FakeManager(), apps=[], server=FakeServer())
        with self.assertRaises(ProviderError):
            cc_switch.import_provider_to_cc_switch(FakeManager(), apps="codex", server=FakeServer())

        class EmptyManager(FakeManager):
            def exposed_models(self):
                return []

        with self.assertRaises(ProviderError):
            cc_switch.import_provider_to_cc_switch(EmptyManager(), apps=["codex"], server=FakeServer())
        self.assertEqual(self._all_providers(), before)


if __name__ == "__main__":
    unittest.main()
