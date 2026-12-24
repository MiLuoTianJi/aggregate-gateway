"""Browser regressions for scroll jumps, log stacking layout and CC Switch import."""
from pathlib import Path
import unittest
from urllib.parse import urlsplit

try:
    from playwright.sync_api import sync_playwright, expect
except ImportError:
    sync_playwright = None

WEB = Path(__file__).resolve().parents[1] / "bridge" / "web"


def state_with_data():
    providers, models = [], []
    for i, (key, name) in enumerate([("opencode", "OpenCode"), ("workbuddy", "WorkBuddy")]):
        entries = []
        for j in range(40):
            free = j % 2 == 0
            m = dict(id=f"m{j}", name=f"模型{j}", enabled=True, free=free,
                     billing="免费" if free else "计费", context=128000, reasoning=True)
            entries.append(m)
            models.append(dict(m, provider=key, providerName=name, exposed=True, publicId=f"{key}/m{j}"))
        providers.append(dict(key=key, name=name, family=key, status="connected", models=entries))
    logs = []
    for i in range(30):
        logs.append({
            "time": f"2026-12-25 02:20:{i:02d}", "endpoint": "/v1/responses", "model": "omniroute",
            "routed_model": "workbuddy/m0", "model_name": "kimi-k3.2-flash",
            "provider": "", "provider_name": "workbuddy-intl", "stream": True,
            "app": "deepseek-harness", "reasoning_effort": "max", "status": "ok", "status_code": 200,
            "duration": 11.43, "first_latency": 6.64, "tps": 19.8,
            "prompt_tokens": 11655, "completion_tokens": 226, "cached_tokens": 119500,
            "cache_write_tokens": 0, "reasoning_tokens": 12, "billing": "免费", "error": "",
        })
    return dict(providers=providers, models=models,
                gateway={"baseUrl": "http://127.0.0.1:18792/v1", "apiKey": "test-key", "requests": 1},
                exposure={"mode": "selected", "models": [m["publicId"] for m in models]},
                routing={"freeModels": 40, "policy": {"freeRouting": True}},
                routeChain={"name": "omniroute", "models": ["workbuddy/m0"], "ready": 1,
                            "status": [{"publicId": "workbuddy/m0", "ready": True, "reason": ""}]},
                logs=logs)


@unittest.skipUnless(sync_playwright, "可选界面测试需要 Playwright")
class UiRegressionsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="msedge", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.state = state_with_data()
        self.errors = []
        self.import_calls = []
        self.page = self.browser.new_page(viewport={"width": 1400, "height": 850})
        self.page.set_default_timeout(5000)
        self.addCleanup(self.page.close)
        self.page.route("**/*", self.respond)
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.goto("http://127.0.0.1/")
        expect(self.page.locator(".gateway-banner")).to_be_visible()

    def respond(self, route):
        path = urlsplit(route.request.url).path
        if route.request.method == "POST":
            if path == "/api/cc-switch/import":
                self.import_calls.append(route.request.post_data_json)
                route.fulfill(json={"ok": True, "created": 3, "models": 42, "activeUnchanged": True})
                return
            route.fulfill(json={})
            return
        if path == "/api/state":
            route.fulfill(json=self.state)
        elif path == "/api/tasks":
            route.fulfill(json={"tasks": []})
        elif path == "/" or path == "/index.html":
            html = (WEB / "index.html").read_text(encoding="utf-8")
            html = html.replace("__ADMIN_TOKEN__", "test-admin-token").replace("__VERSION__", "0.3.0")
            route.fulfill(status=200, content_type="text/html", body=html)
        elif path == "/app.js":
            route.fulfill(path=WEB / "app.js", content_type="application/javascript")
        elif path == "/app.css":
            route.fulfill(path=WEB / "app.css", content_type="text/css")
        else:
            route.fulfill(status=204)

    def test_poll_with_changed_data_preserves_outer_and_inner_scroll(self):
        page = self.page
        page.locator('.nav-item[data-view="models"]').click()
        page.locator("#expandGroups").click()
        page.wait_for_timeout(200)
        root_scroll = 120
        page.evaluate(f"document.getElementById('viewRoot').scrollTop = {root_scroll};")
        page.wait_for_timeout(100)
        before_outer = page.evaluate("document.getElementById('viewRoot').scrollTop")
        self.assertGreater(before_outer, 50)
        # Force changed data so polling ACTUALLY re-renders the DOM (not skipped by signature).
        self.state["gateway"]["requests"] += 1
        page.wait_for_timeout(2900)
        after_outer = page.evaluate("document.getElementById('viewRoot').scrollTop")
        self.assertEqual(after_outer, before_outer)

    def test_no_nested_scroll_containers_on_main_page(self):
        page = self.page
        page.locator('.nav-item[data-view="expose"]').click()
        page.locator('#expose-order').click()
        page.locator('#expandGroups').click()
        page.wait_for_timeout(200)
        # Internal panels must be fully expanded (no inner scrollbars): only #viewRoot scrolls.
        internal = page.locator(".chain-options, .chain-list, .agent-group-body, .overview-scroll, .logs-scroll")
        for el in internal.all():
            self.assertLessEqual(el.evaluate("el => el.scrollHeight - el.clientHeight"), 2,
                                 "inner scroller must not exist: " + el.get_attribute("class"))
        overflow = page.locator("#viewRoot").evaluate("el => getComputedStyle(el).overflowY")
        self.assertIn(overflow, ("auto", "scroll"))
        page.mouse.wheel(0, 400)
        page.wait_for_timeout(200)
        self.assertGreater(page.evaluate("document.getElementById('viewRoot').scrollTop"), 50)

    def test_logs_default_all_columns_and_stacked_layout(self):
        page = self.page
        page.locator('.nav-item[data-view="logs"]').click()
        page.wait_for_timeout(200)
        headers = page.locator(".logs-table thead th").all_text_contents()
        self.assertEqual(len(headers), 9)
        self.assertIn("应用 / 供应商", headers[0])
        self.assertIn("模型 / 费用", headers[1])
        # 应用 above 供应商
        app_box = page.locator(".log-app-stack .log-app").first.bounding_box()
        prov_box = page.locator(".log-app-stack .log-provider").first.bounding_box()
        self.assertLess(app_box["y"], prov_box["y"])
        # 模型 above 费用
        m_box = page.locator(".log-model-stack .log-model").first.bounding_box()
        c_box = page.locator(".log-model-stack .log-model-cost").first.bounding_box()
        self.assertLess(m_box["y"], c_box["y"])
        # Token 2 lines (top arrows + cache)
        tok_box = page.locator(".log-tok").first.bounding_box()
        cache_box = page.locator(".log-tok-cache").first.bounding_box()
        self.assertGreater(cache_box["y"], tok_box["y"])
        # Latency has 3 lines + left vertical bar
        self.assertEqual(page.locator(".lat-line").first.locator("..").locator(".lat-line").count(), 3)
        # Fits viewport width without horizontal scrollbar
        fits = page.locator(".logs-scroll").evaluate("el => el.scrollWidth <= el.clientWidth + 2")
        self.assertTrue(fits, "logs table must not overflow horizontally")

    def test_cc_switch_modal_import_sends_selected_apps(self):
        page = self.page
        page.locator('.nav-item[data-view="expose"]').click()
        btn = page.locator('[data-action="cc-switch-open-modal"]').first
        btn.scroll_into_view_if_needed()
        btn.click()
        expect(page.locator('#modal')).to_contain_text('新增一条独立的「聚合网关」供应商')
        page.locator('input[name="ccApp"][value="codex"]').uncheck()
        page.locator('input[name="ccApp"][value="claude"]').check()
        page.locator('input[name="ccApp"][value="opencode"]').check()
        page.locator('[data-action="cc-switch-confirm-import"]').click()
        expect(page.locator('#toasts')).to_contain_text('已在 CC Switch 新增')
        self.assertEqual(len(self.import_calls), 1)
        self.assertEqual(self.import_calls[0]["apps"], ["claude", "opencode"])
        self.assertEqual(self.errors, [])

    def test_expose_chain_is_two_column_and_requeue_button_notifies(self):
        page = self.page
        page.locator('.nav-item[data-view="expose"]').click()
        page.locator('#expose-order').click()
        page.wait_for_timeout(150)
        picker = page.locator(".chain-picker").bounding_box()
        body = page.locator(".chain-body").bounding_box()
        self.assertLess(picker["x"], body["x"], "left/right layout: picker must be left of chain")
        self.assertLess(abs(picker["y"] - body["y"]), 80, "two panels must align on the same row")
        # Simulate a failed/disabled chain entry from /api/state
        self.state["routeChain"]["status"][0]["disabled"] = True
        self.state["routeChain"]["status"][0]["ready"] = False
        self.state["routeChain"]["status"][0]["reason"] = "最近调用失败，已暂停自动重试，需手动重新加入队列"
        req = []
        def reply(route):
            req.append(route.request.post_data_json)
            route.fulfill(json={
                "ok": True, "publicId": "workbuddy/m0",
                "message": "已将 workbuddy/m0 重新加入调用队列。",
                "chain": self.state["routeChain"],
            })
        page.route('**/api/routing/health/requeue', reply)
        page.reload()
        page.locator('.nav-item[data-view="expose"]').click()
        page.locator('#expose-order').click()
        btn = page.locator('[data-action="chain-requeue"]').first
        expect(btn).to_be_visible()
        btn.click()
        expect(page.locator('#toasts')).to_contain_text('重新加入调用队列')
        self.assertEqual(req[0]["publicId"], "workbuddy/m0")
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
