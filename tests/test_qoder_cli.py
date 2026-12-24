"""Qoder 国内 / 国际版 CLI 后端测试：模型发现、快照还原、连接与对话。"""
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bridge.qoder_cli import (StreamSnapshotTracker, active_cli_models, cli_home_candidates,
                              find_qoder_cli, list_cli_models, parse_cli_models, resolve_cli_model,
                              token_env_name)
from bridge.providers.qoder import QoderCN, QoderIntl
from bridge.store import StateStore


class _FakeProc:
    def __init__(self, records):
        self.stdout = io.StringIO("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records))
        self.returncode = 0

    def wait(self, timeout=None):
        return self.returncode


class QoderCliUtilTest(unittest.TestCase):
    def test_find_cli_handles_path_without_typeerror(self):
        with mock.patch("bridge.qoder_cli.shutil.which", return_value=""), \
             mock.patch.dict(os.environ, {"APPDATA": "", "LOCALAPPDATA": "", "USERPROFILE": tempfile.gettempdir()}, clear=False):
            for region in ("CN", "INTL"):
                self.assertIsInstance(find_qoder_cli(region), str)

    def test_token_env_names(self):
        self.assertEqual(token_env_name("CN"), "QODERCN_PERSONAL_ACCESS_TOKEN")
        self.assertEqual(token_env_name("INTL"), "QODER_PAT")

    def test_cli_command_and_env_per_region(self):
        self.assertEqual(QoderCN.cli_command, "qoderclicn")
        self.assertEqual(QoderIntl.cli_command, "qodercli")
        self.assertEqual(QoderCN.cli_token_env, "QODERCN_PERSONAL_ACCESS_TOKEN")
        self.assertEqual(QoderIntl.cli_token_env, "QODER_PAT")

    def test_parse_cli_models(self):
        out = "MODEL              ID\nQwen3.8 Max        (qwen3.8-max)\nAuto               (auto…)\nWarning: something\nLite               (lite)"
        models = parse_cli_models(out)
        ids = [m["id"] for m in models]
        self.assertIn("qwen3.8-max", ids)
        self.assertIn("lite", ids)
        self.assertNotIn("warning:-something", ids)
        self.assertIn("auto", ids)

    def test_resolve_cli_model_with_effort(self):
        catalog = {m["id"]: m for m in active_cli_models()}
        name, effort = resolve_cli_model("qwen3.8-max-effort-high", catalog)
        self.assertEqual(name, "Qwen3.8-Max")
        self.assertEqual(effort, "high")
        name, effort = resolve_cli_model("auto")
        self.assertEqual(name, "auto")
        self.assertEqual(effort, "")

    def test_snapshot_tracker_deltas(self):
        tracker = StreamSnapshotTracker()
        self.assertEqual(tracker.push({"type": "assistant", "message": {"id": "m1", "content": [
            {"type": "text", "text": "你"}]}}), ["你"])
        self.assertEqual(tracker.push({"type": "assistant", "message": {"id": "m1", "content": [
            {"type": "text", "text": "你好"}]}}), ["好"])
        tracker.push({"type": "result", "result": "你好"})
        self.assertEqual(tracker.finish(), [])
        tracker.push({"type": "assistant", "message": {"id": "m2", "content": [
            {"type": "text", "text": "完整回复"}]}})
        # 新消息 id 重置快照，应输出全量
        self.assertEqual(tracker.push({"type": "assistant", "message": {"id": "m3", "content": [
            {"type": "text", "text": "X"}]}}), ["X"])

    def test_list_cli_models(self):
        def fake_run(cli_path, args, env, cwd, timeout=15):
            return 0, "Auto (auto)\nLite (lite)\n", ""
        with mock.patch("bridge.qoder_cli.run_cli_simple", side_effect=fake_run):
            models = list_cli_models("C:/fake/qoderclicn.cmd", "CN")
        self.assertTrue(any(m["id"] == "auto" for m in models))
        self.assertTrue(any(m["id"] == "qoder-cn" for m in models))


class QoderCliProviderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ab-qoder-cli-")
        self.store = StateStore(root=self.tmp.name)
        self.settings = {"providers": {}}

    def tearDown(self):
        self.tmp.cleanup()

    def _scan(self, region, cli_path):
        return {"found": True, "appPath": "", "authFile": "", "detail": "", "region": region,
                "paths": {}, "cliPath": cli_path, "cliFound": True, "cliHome": "", "cliHasAuth": True,
                "authExists": True, "hasToken": False}

    def test_connect_cli_backend_cn(self):
        provider = QoderCN(self.store, self.settings)
        models = [{"id": "auto", "name": "Auto", "cliModel": "auto", "reasoning": True}]
        with mock.patch.object(provider, "scan", return_value=self._scan("CN", "C:/fake/qoderclicn.cmd")), \
             mock.patch("bridge.providers.qoder.list_cli_models", return_value=models):
            state = provider.connect("auto")
        self.assertEqual(state["status"], "connected")
        self.assertEqual(state["source"], "cli")
        self.assertEqual(state["meta"]["backend"], "cli")
        self.assertTrue(any(m["id"] == "auto" for m in state["models"]))
        self.assertEqual(provider.session["backend"], "cli")

    def test_connect_cli_backend_intl_uses_qodercli(self):
        provider = QoderIntl(self.store, self.settings)
        models = [{"id": "auto", "name": "Auto", "cliModel": "auto"}]
        with mock.patch.object(provider, "scan", return_value=self._scan("INTL", "C:/fake/qodercli.exe")), \
             mock.patch("bridge.providers.qoder.list_cli_models", return_value=models) as list_models:
            state = provider.connect("auto")
        self.assertEqual(state["status"], "connected")
        self.assertEqual(list_models.call_args[0][1], "INTL")

    def test_manual_cli_path_overrides_api_mode(self):
        provider = QoderCN(self.store, self.settings)
        self.settings["providers"]["qoder-cn"] = {"mode": "manual"}
        models = [{"id": "auto", "name": "Auto", "cliModel": "auto"}]
        with mock.patch("bridge.providers.qoder.list_cli_models", return_value=models) as list_models:
            state = provider.connect("manual", manual={"cliPath": "C:/custom/qoderclicn.cmd", "modelIds": []})
        self.assertEqual(state["status"], "connected")
        self.assertEqual(state["source"], "cli")
        self.assertEqual(list_models.call_args[0][0], "C:/custom/qoderclicn.cmd")

    def test_chat_cli_backend_streams_text(self):
        provider = QoderCN(self.store, self.settings)
        models = [{"id": "auto", "name": "Auto", "cliModel": "auto"}]
        with mock.patch.object(provider, "scan", return_value=self._scan("CN", "C:/fake/qoderclicn.cmd")), \
             mock.patch("bridge.providers.qoder.list_cli_models", return_value=models):
            provider.connect("auto")
        records = [
            {"type": "assistant", "message": {"id": "m1", "content": [{"type": "text", "text": "你"}]}},
            {"type": "assistant", "message": {"id": "m1", "content": [{"type": "text", "text": "你好"}]}},
            {"type": "result", "result": "你好", "usage": {"prompt_tokens": 5, "completion_tokens": 2}},
        ]
        with mock.patch("bridge.providers.qoder.spawn_cli", return_value=_FakeProc(records)) as spawn:
            completion = provider.chat({"messages": [{"role": "user", "content": "hi"}]}, "auto")
        args = spawn.call_args[0][1]
        self.assertIn("--output-format", args)
        self.assertIn("stream-json", args)
        self.assertIn("你好", completion["choices"][0]["message"]["content"])
        self.assertEqual(completion["usage"]["total_tokens"], 7)
        self.assertEqual(completion["choices"][0]["finish_reason"], "stop")

    def test_chat_cli_no_output_raises(self):
        provider = QoderCN(self.store, self.settings)
        models = [{"id": "auto", "name": "Auto", "cliModel": "auto"}]
        with mock.patch.object(provider, "scan", return_value=self._scan("CN", "C:/fake/qoderclicn.cmd")), \
             mock.patch("bridge.providers.qoder.list_cli_models", return_value=models):
            provider.connect("auto")
        from bridge.util import ProviderError
        with mock.patch("bridge.providers.qoder.spawn_cli", return_value=_FakeProc([])):
            with self.assertRaises(ProviderError):
                provider.chat({"messages": [{"role": "user", "content": "hi"}]}, "auto")


if __name__ == "__main__":
    unittest.main()
