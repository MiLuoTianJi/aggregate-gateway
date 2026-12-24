"""登录中心测试：登录方案、二维码、凭据指纹、唤起白名单、自动接管 API。"""
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bridge import login as login_center
from bridge.providers import ProviderManager
from bridge.server import BridgeServer
from bridge.store import StateStore


class LoginPlanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ab-login-plan-")
        self.mgr = ProviderManager(StateStore(root=self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_all_builtin_have_plan(self):
        for p in self.mgr.ordered():
            plan = login_center.login_plan(p)
            self.assertIn(plan["kind"], ("desktop", "cli", "apikey", "none"), p.key)
            self.assertTrue(plan["steps"], p.key)

    def test_desktop_plan_has_qr_and_steps(self):
        plan = login_center.login_plan(self.mgr.get("workbuddy-cn"))
        self.assertEqual(plan["kind"], "desktop")
        self.assertIn("<svg", plan["qrSvg"])
        self.assertIn("www.workbuddy.cn", plan["qrUrl"])

    def test_cli_plan_command_per_region(self):
        cn = login_center.login_plan(self.mgr.get("qoder-cn"))
        intl = login_center.login_plan(self.mgr.get("qoder-intl"))
        self.assertEqual(cn["kind"], "cli")
        self.assertEqual(cn["loginCommand"], "qoderclicn")
        self.assertEqual(intl["loginCommand"], "qodercli")

    def test_apikey_plan_has_key_page(self):
        plan = login_center.login_plan(self.mgr.get("openai"))
        self.assertEqual(plan["kind"], "apikey")
        self.assertEqual(plan["env"], "OPENAI_API_KEY")
        self.assertIn("api-keys", plan["qrUrl"])

    def test_qr_svg_is_deterministic_for_url(self):
        a = login_center.qr_svg("https://example.com/x")
        b = login_center.qr_svg("https://example.com/x")
        self.assertEqual(a, b)
        self.assertTrue(a.startswith("<?xml"))


class FingerprintTest(unittest.TestCase):
    def test_fingerprint_changes_when_file_written(self):
        path = os.path.join(tempfile.gettempdir(), "ab-login-fp-%d.yaml" % int(time.time() * 1000))
        old = (path, -1, -1)
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("token: x")
            st = os.stat(path)
            new = (path, st.st_mtime_ns, st.st_size)
            self.assertTrue(login_center.fingerprint_changed(
                {"fingerprint": [old]}, {"fingerprint": [new]}))
            self.assertFalse(login_center.fingerprint_changed(
                {"fingerprint": [new]}, {"fingerprint": [new]}))
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    def test_env_present_change_detected(self):
        self.assertTrue(login_center.fingerprint_changed(
            {"fingerprint": [], "envPresent": False},
            {"fingerprint": [], "envPresent": True}))


class LaunchWhitelistTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ab-login-launch-")
        self.store = StateStore(root=self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_whitelisted_app_path_can_launch(self):
        provider = mock.Mock()
        provider.key = "workbuddy-cn"
        provider.family = "workbuddy"
        provider.region = "CN"
        exe = os.path.join(self.tmp.name, "WorkBuddy.exe")
        with open(exe, "wb") as fh:
            fh.write(b"")
        provider.scan.return_value = {"appPath": exe}
        plan = login_center._LOGIN_PLANS["workbuddy-cn"]
        target = login_center._launch_target(provider, plan)
        self.assertIsNotNone(target)
        self.assertEqual(target[0], [exe])

    def test_non_whitelisted_executable_rejected(self):
        provider = mock.Mock()
        provider.key = "workbuddy-cn"
        provider.family = "workbuddy"
        provider.region = "CN"
        bad = os.path.join(self.tmp.name, "malware.exe")
        with open(bad, "wb") as fh:
            fh.write(b"")
        provider.scan.return_value = {"appPath": bad}
        plan = login_center._LOGIN_PLANS["workbuddy-cn"]
        self.assertIsNone(login_center._launch_target(provider, plan))

    def test_launch_never_uses_shell(self):
        provider = mock.Mock()
        provider.key = "workbuddy-cn"
        provider.family = "workbuddy"
        provider.region = "CN"
        exe = os.path.join(self.tmp.name, "WorkBuddy.exe")
        with open(exe, "wb") as fh:
            fh.write(b"")
        provider.scan.return_value = {"appPath": exe}
        with mock.patch("bridge.login.subprocess.Popen") as popen:
            result = login_center.launch_login(provider)
        self.assertTrue(result["launched"])
        self.assertFalse(popen.call_args.kwargs.get("shell", False))
        argv = popen.call_args.args[0]
        self.assertEqual(argv, [exe])


class LoginApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="ab-login-api-")
        cls.store = StateStore(root=cls.tmp.name)
        cls.manager = ProviderManager(cls.store)
        cls.server = BridgeServer(cls.store, cls.manager, port=0).start()
        cls.base = "http://127.0.0.1:%d" % cls.server.port
        cls.admin = cls.server.admin_token

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        cls.tmp.cleanup()

    def api(self, key, action, body=None):
        data = json.dumps(body or {}).encode("utf-8")
        req = urllib.request.Request(self.base + "/api/providers/%s/%s" % (key, action), data=data,
            headers={"Content-Type": "application/json", "X-Bridge-Token": self.admin}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_login_plan_api(self):
        status, body = self.api("workbuddy-cn", "login-plan")
        self.assertEqual(status, 200)
        self.assertEqual(body["plan"]["kind"], "desktop")
        self.assertIn("<svg", body["plan"]["qrSvg"])

    def test_login_status_api_no_false_positive(self):
        status, body = self.api("openai", "login-status", {"baseline": None})
        self.assertEqual(status, 200)
        self.assertFalse(body["changed"])
        self.assertIn("fingerprint", body)

    def test_login_status_auto_connects_on_change(self):
        # 让 provider 处于未连接；基线为空而当前指纹变化；connect 返回已连接状态。
        provider = self.manager.get("qoder-cn")
        with mock.patch.object(provider, "state", {"status": "disconnected"}), \
             mock.patch.object(provider, "connect", return_value={"status": "connected"}), \
             mock.patch("bridge.login.credential_fingerprint") as fp:
            fp.return_value = {"fingerprint": [("x", 1, 1)], "envPresent": False, "checkedAt": 0}
            status, body = self.api("qoder-cn", "login-status", {"baseline": {"fingerprint": [], "envPresent": False}})
        self.assertEqual(status, 200)
        self.assertTrue(body["changed"])
        self.assertTrue(body["autoConnected"])
        self.assertTrue(body["connected"])

    def test_login_launch_apikey_never_opens_browser(self):
        with mock.patch("webbrowser.open") as browser_open:
            status, body = self.api("openai", "login-launch")
        self.assertEqual(status, 200)
        self.assertFalse(body["launched"])
        self.assertIn("api-keys", body["url"])
        browser_open.assert_not_called()


if __name__ == "__main__":
    unittest.main()
