"""opencode config import."""
import json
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


if __name__ == "__main__":
    unittest.main()
