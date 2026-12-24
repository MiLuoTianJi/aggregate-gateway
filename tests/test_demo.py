"""演示模式：只加载模拟 Provider，不读取真实账号。"""
import tempfile
import unittest

from app import build_parser
from bridge.providers.base import ProviderManager
from bridge.store import StateStore


class DemoModeTest(unittest.TestCase):
    def test_demo_mode_uses_only_mock_provider(self):
        with tempfile.TemporaryDirectory(prefix="ab-demo-test-") as root:
            store = StateStore(root=root, demo=True)
            manager = ProviderManager(store)
            self.assertEqual(list(manager.providers.keys()), ["demo"])

            statuses = manager.auto_connect_all()
            self.assertEqual(statuses, {"demo": "connected"})
            models = manager.public_models()
            self.assertEqual(len(models), 3)
            self.assertTrue(all(m["publicId"].startswith("demo/") for m in models))

            provider = manager.get("demo")
            completion = provider.chat(
                {"model": "demo-chat", "messages": [{"role": "user", "content": "你好"}]},
                "demo-chat",
            )
            self.assertIn("你好", completion["choices"][0]["message"]["content"])
            self.assertEqual(provider.state["source"], "demo")

    def test_no_auto_connect_flag(self):
        args = build_parser().parse_args(["--no-auto-connect", "--no-browser", "--port", "18888"])
        self.assertTrue(args.no_auto_connect)
        self.assertTrue(args.no_browser)
        self.assertEqual(args.port, 18888)


if __name__ == "__main__":
    unittest.main()
