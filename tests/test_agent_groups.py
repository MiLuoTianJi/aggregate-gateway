"""前端分组回归。使用 Playwright 和本机 Edge，所有请求均由测试数据响应。"""
from pathlib import Path
import unittest
from urllib.parse import urlsplit

try:
    from playwright.sync_api import sync_playwright, expect
except ImportError:
    sync_playwright = None

WEB = Path(__file__).resolve().parents[1] / "bridge" / "web"


def sample_state():
    providers, models = [], []
    for key, name, count in [("alpha", "Alpha", 120), ("beta", "Beta", 3)]:
        entries = [dict(id=f"m{i}", name=f"模型 {i}", enabled=True, free=i % 2 == 0,
                        billing="免费" if i % 2 == 0 else "按量计费") for i in range(count)]
        providers.append(dict(key=key, name=name, family="custom", status="connected", models=entries))
        models.extend(dict(m, provider=key, providerName=name, exposed=True, publicId=f"{key}/{m['id']}") for m in entries)
    return dict(providers=providers, models=models, gateway={}, routeChain={"models": []})


def catalog_state():
    providers, models = [], []
    sources = [("workbuddy", "WorkBuddy", 75), ("qoder", "Qoder", 36), ("trae", "Trae", 27),
               ("deepseek", "DeepSeek", 14), ("gemini", "Gemini CLI", 2),
               ("qwen", "Qwen Code / 通义千问", 3), ("zhipu", "智谱 GLM", 2)]
    names = {"gemini": ["gemini-2.5-flash", "gemini-2.5-pro"],
             "qwen": ["qwen-max", "qwen-plus", "qwen-turbo"], "zhipu": ["glm-4-plus", "glm-4-flash"]}
    for key, name, count in sources:
        entries = []
        for i in range(count):
            ident = names[key][i] if key in names else f"model-{i:02}"
            label = ident
            if key not in names and i < 2:
                label = "deepseek-v4.1-flash"
                ident = label + ("-sg" if i else "")
            if i == 72:
                label, ident = "视觉模型 · " + "LongName" * 12, "vendor/" + "version-" * 16 + "-preview"
            free = i == 0 and key not in names
            exposed = free and key != "deepseek"
            m = dict(id=ident, name=label, context=128000, maxOutput=8192, enabled=True, tools=True,
                     images=i % 2 == 0, reasoning=i % 3 == 0, description="支持多轮对话", vendor=name,
                     multiplier=0 if free else 1.25, billing="免费" if free else "×1.25 积分")
            entries.append(m)
            models.append(dict(m, provider=key, providerName=name, publicId=f"{key}/{ident}",
                               exposed=exposed, free=free, remaining=0 if key == "trae" else 120))
        providers.append(dict(key=key, name=name, family=key, status="connected", models=entries,
                              account={"name": "演示账号"}, plan={"remaining": 0 if key == "trae" else 120, "used": 20}))
    visible = [m["publicId"] for m in models if m["exposed"]]
    return dict(providers=providers, models=models, gateway={"baseUrl": "http://127.0.0.1:18792/v1", "apiKey":"ab-demo-only-for-testing-0000"},
                exposure={"mode": "selected", "models": visible}, routing={"freeModels": 3},
                routeChain={"name": "omniroute", "models": visible, "ready": 2})


@unittest.skipUnless(sync_playwright, "可选的界面测试需要 Playwright")
class AgentGroupTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="msedge", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.state = sample_state()
        self.writes, self.errors = [], []
        self.page = self.browser.new_page(viewport={"width": 1080, "height": 680})
        self.page.set_default_timeout(4500)
        self.addCleanup(self.page.close)
        self.page.route("**/*", self.respond)
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.goto("http://127.0.0.1/")
        self.alpha = self.page.locator('.agent-group-toggle[data-key="alpha"]')
        self.beta = self.page.locator('.agent-group-toggle[data-key="beta"]')
        expect(self.page.locator(".gateway-banner")).to_be_visible()
        expect(self.page.locator(".chain-panel")).to_have_count(0)

    def order_page(self):
        self.page.locator('.nav-item[data-view="expose"]').click()
        self.page.locator('#expose-order').click()

    def respond(self, route):
        path = urlsplit(route.request.url).path
        if route.request.method != "GET":
            self.writes.append(path)
            body = route.request.post_data_json
            if path == '/api/routing/chain':
                self.state['routeChain'] = dict(body, ready=len(body['models']))
                route.fulfill(json={'unified': self.state['routeChain']})
            elif path == '/api/exposure':
                self.state['exposure'] = body
                for m in self.state['models']:
                    m['exposed'] = body['mode'] == 'all' or m['publicId'] in body['models']
                route.fulfill(json={'exposure': body})
            else:
                route.fulfill(json={})
        elif path == "/api/tasks":
            route.fulfill(json={"tasks": []})
        elif path == "/api/state":
            route.fulfill(json=self.state)
        elif path in ("/", "/app.js", "/app.css"):
            route.fulfill(path=WEB / (path[1:] or "index.html"))
        else:
            route.fulfill(status=204)

    def tearDown(self):
        self.assertEqual(self.errors, [])
        self.assertEqual(self.writes, [])

    def test_model_checks_filtered_group_single_and_status(self):
        page, requests = self.page, []
        def reply(route):
            body = route.request.post_data_json
            requests.append(body)
            ok = body['model'] != 'beta/m1'
            route.fulfill(json={'model': body['model'], 'ok': ok, 'durationMs': 425,
                                'label': '连通' if ok else '无权限', 'message': 'OK' if ok else 'HTTP 403 · 无权限'})
        page.route('**/api/models/test', reply)
        page.locator('.nav-item[data-view="models"]').click()
        page.locator('[data-action="test-group"][data-key="beta"]').click()
        expect(page.locator('#modal')).to_contain_text('测试 3 个模型')
        expect(page.locator('#modal')).to_contain_text('1 个模型收费或计费未知')
        page.locator('[data-action="close-modal"]').click()
        self.assertFalse(requests)
        page.fill('#modelSearch', 'beta')
        page.locator('[data-action="test-filtered"]').click()
        page.locator('[data-action="test-start"]').click()
        expect(page.locator('.check-summary')).to_contain_text('测试完成 3 / 3')
        expect(page.locator('.check-button.passed')).to_have_count(2)
        expect(page.locator('.check-reason')).to_contain_text('HTTP 403')
        self.assertEqual(requests, [{'model': 'beta/m%d' % i, 'freeOnly': i != 1} for i in range(3)])
        page.fill('#modelSearch', '')
        expect(self.beta).to_contain_text('连通 2 / 失败 1')
        page.select_option('#modelFilter', 'failed')
        expect(page.locator('.model-main-row')).to_have_count(1)
        page.locator('[data-action="model-layout"][data-layout="grid"]').click()
        page.locator('.check-button.failed').click()
        page.locator('[data-action="test-start"]').click()
        expect(page.locator('.check-summary')).to_contain_text('测试完成 1 / 1')
        self.assertEqual(requests[-1]['model'], 'beta/m1')
        self.assertEqual(len(requests), 4)
        page.select_option('#modelFilter', 'passed')
        expect(page.locator('.check-button.passed')).to_have_count(2)
        page.select_option('#modelFilter', 'untested')
        expect(page.locator('.model-grid-card')).to_have_count(120)

    def test_model_checks_stop_and_skip(self):
        page, pending = self.page, []
        self.state['models'][-1]['remaining'] = 0
        self.state['models'][-2]['enabled'] = False
        page.reload()
        page.route('**/api/models/test', lambda route: pending.append(route))
        page.locator('.nav-item[data-view="models"]').click()
        self.beta.click()
        expect(page.locator('.check-button:disabled')).to_have_count(2)
        page.locator('[data-action="test-filtered"]').click()
        expect(page.locator('#modal')).to_contain_text('测试 121 个模型')
        expect(page.locator('#modal')).to_contain_text('已排除 2 个')
        with page.expect_request('**/api/models/test'):
            page.locator('[data-action="test-start"]').click()
        page.locator('[data-action="test-stop"]').click()
        pending[0].fulfill(json={'model': 'alpha/m0', 'ok': True, 'durationMs': 2})
        expect(page.locator('.check-summary')).to_contain_text('已停止 1 / 121')
        self.assertEqual(len(pending), 1)
        page.locator('[data-action="test-group"][data-key="beta"]').click()
        expect(page.locator('#modal')).to_contain_text('测试 1 个模型')
        page.locator('[data-action="close-modal"]').click()

    def test_custom_protocol_modal(self):
        page = self.page
        page.locator('[data-action="add-custom"]').first.click()
        expect(page.locator('#m-protocol')).to_have_value('auto')
        page.select_option('#m-protocol', 'responses')
        page.fill('#m-baseUrl', 'http://127.0.0.1:11111/v1')
        page.fill('#m-modelIds', 'vendor/a')
        page.fill('#m-token', 'test-local')
        page.route('**/api/providers', lambda route: route.fulfill(json={'key': 'beta'}))
        with page.expect_request('**/api/providers') as response:
            page.locator('[data-action="save-custom"]').click()
        data = response.value.post_data_json
        self.assertEqual(data['protocol'], 'responses')
        self.assertEqual(data['authPrefix'], 'Bearer ')
        self.assertEqual(data['modelIds'], 'vendor/a')

    def test_order_search_save_and_reset(self):
        page = self.page
        self.order_page()
        page.fill('#chainSearch', 'beta')
        for index in range(3):
            page.locator('.chain-option').nth(index).click()
        page.locator('.chain-row').last.get_by_label('置顶').click()
        page.locator('.chain-row').last.get_by_label('上移').click()
        page.locator('#expose-visibility').click()
        expect(page.locator('#expose-order')).to_contain_text('未保存')
        expect(page.locator('#exposeSearch')).to_have_value('')
        page.locator('#expose-order').click()
        expect(page.locator('#chainSearch')).to_have_value('beta')
        order = ['beta/m2', 'beta/m1', 'beta/m0']
        self.assertEqual(page.locator('.chain-copy code').all_text_contents(), order)
        page.locator('[data-action="chain-save"]').click()
        expect(page.locator('[data-action="chain-save"]')).to_be_disabled()
        expect(page.locator('.chain-picker-head .badge')).to_contain_text('3 / 3')
        self.assertEqual(self.state['routeChain']['models'], order)
        self.assertEqual(self.writes, ['/api/routing/chain'])
        self.writes.clear()
        page.reload()
        expect(page.locator('.chain-row')).to_have_count(3)
        page.locator('.chain-row').first.get_by_label('下移').click()
        page.locator('.chain-row').first.get_by_label('移除').click()
        expect(page.locator('.chain-row')).to_have_count(2)
        page.locator('[data-action="chain-reset"]').click()
        self.assertEqual(page.locator('.chain-copy code').all_text_contents(), order)
        self.assertEqual(page.evaluate('window.scrollY'), 0)

    def test_order_drag_and_position_input(self):
        page = self.page
        self.order_page()
        page.fill('#chainSearch', 'beta')
        for index in range(3):
            page.locator('.chain-option').nth(index).click()
        expect(page.locator('.chain-row')).to_have_count(3)
        expect(page.locator('.chain-copy code')).to_have_text(['beta/m0', 'beta/m1', 'beta/m2'])

        # 拖动第 3 项手柄到第 1 项上方
        handle = page.locator('.chain-drag-handle').nth(2)
        first_row = page.locator('.chain-row').first
        handle.scroll_into_view_if_needed()
        hbox = handle.bounding_box()
        box = first_row.bounding_box()
        page.mouse.move(hbox['x'] + hbox['width'] / 2, hbox['y'] + hbox['height'] / 2)
        page.mouse.down()
        page.mouse.move(hbox['x'] + hbox['width'] / 2, max(4, box['y'] + 5), steps=8)
        page.mouse.up()
        self.assertEqual(page.locator('.chain-copy code').all_text_contents(),
                         ['beta/m2', 'beta/m0', 'beta/m1'])
        self.assertEqual(page.locator('.chain-step').nth(0).input_value(), '1')
        self.assertEqual(page.locator('.chain-step').nth(2).input_value(), '3')

        # 输入编号把第 3 位移到第 1 位（回车提交）
        third_input = page.locator('input.chain-step').nth(2)
        third_input.click()
        third_input.fill('1')
        page.keyboard.press('Enter')
        self.assertEqual(page.locator('.chain-copy code').all_text_contents(),
                         ['beta/m1', 'beta/m2', 'beta/m0'])
        self.assertEqual([el.input_value() for el in page.locator('input.chain-step').all()], ['1', '2', '3'])

        # 越界编号自动收敛到末尾；撤销恢复原顺序
        first_input = page.locator('input.chain-step').first
        first_input.fill('99')
        first_input.press('Tab')
        self.assertEqual(page.locator('.chain-copy code').all_text_contents(),
                         ['beta/m2', 'beta/m0', 'beta/m1'])
        page.locator('[data-action="chain-save"]').click()
        expect(page.locator('[data-action="chain-save"]')).to_be_disabled()
        page.locator('.chain-row').nth(1).get_by_label('上移').click()
        page.locator('[data-action="chain-reset"]').click()
        self.assertEqual(page.locator('.chain-copy code').all_text_contents(),
                         ['beta/m2', 'beta/m0', 'beta/m1'])
        self.assertEqual(self.errors, [])
        self.writes.clear()

    def test_visibility_search_only_changes_matches(self):
        page = self.page
        page.locator('.nav-item[data-view="expose"]').click()
        page.fill('#exposeSearch', 'beta/m1')
        expect(page.locator('.expose-row')).to_have_count(1)
        page.locator('[data-action="expose-none"]').click()
        expect(page.locator('#navExposeCount')).to_have_text('122')
        expect(page.locator('.expose-row input')).not_to_be_checked()
        self.assertNotIn('beta/m1', self.state['exposure']['models'])
        page.locator('.expose-row').click()
        expect(page.locator('#navExposeCount')).to_have_text('123')
        page.fill('#exposeSearch', 'beta')
        page.locator('[data-action="expose-group"]').click()
        expect(page.locator('#navExposeCount')).to_have_text('120')
        page.locator('[data-action="expose-all"]').click()
        expect(page.locator('#navExposeCount')).to_have_text('123')
        self.assertEqual(self.writes, ['/api/exposure'] * 4)
        self.writes.clear()
        page.fill('#exposeSearch', '')
        expect(self.beta).to_have_attribute('aria-expanded', 'false')

    def test_free_count_filters_and_disabled_models(self):
        page = self.page
        for model in self.state['models']:
            model['exposed'] = False
        self.state['routing'] = {'freeModels': 0}
        self.state['providers'][1]['models'].extend([
            dict(id='disabled', name='已关', enabled=False, free=True),
            dict(id='blocked', name='不可用', enabled=False, callable=False)])
        page.reload()
        page.locator('.nav-item[data-view="free"]').click()
        expect(page.locator('#navExposeCount')).to_have_text('0')
        expect(page.locator('.settings-summary')).to_contain_text('0 个候选')
        page.fill('#freeSearch', 'beta')
        expect(page.locator('.free-row')).to_have_count(3)
        expect(page.locator('.free-row').last).to_contain_text('已停用')
        page.locator('.nav-item[data-view="models"]').click()
        page.select_option('#modelFilter', 'disabled')
        expect(page.locator('.model-main-row')).to_have_count(2)
        expect(page.locator('.model-main-row .switch').last).to_be_disabled()
        page.select_option('#modelFilter', 'hidden')
        expect(page.locator('.model-main-row')).to_have_count(123)
        page.locator('[data-action="reset-filters"]').click()
        expect(self.beta).to_have_attribute('aria-expanded', 'false')
        page.locator('.nav-item[data-view="playground"]').click()
        # Playground can test any connected & enabled model even when not exposed
        expect(page.locator('[data-action="pg-run"]')).to_be_enabled()

    def test_playground_drawer_search_and_polling(self):
        page = self.page
        page.locator('[data-action="open"][data-key="alpha"]').click()
        page.locator('[data-action="drawer-tab"][data-tab="models"]').click()
        page.fill('#d-manualModels', 'draft-id')
        page.fill('#drawerSearch', 'm119')
        expect(page.locator('.dr-model:visible')).to_have_count(1)
        expect(page.locator('#d-manualModels')).to_have_value('draft-id')
        page.locator('[data-action="close-drawer"]').click()
        page.locator('.nav-item[data-view="playground"]').click()
        page.fill('#pgPrompt', '保留测试内容')
        page.locator('[data-action="pg-toggle-model"]').click()
        page.fill('#pgSearch', 'm119')
        page.wait_for_timeout(2700)
        expect(page.locator('#pgSearch')).to_be_focused()
        expect(page.locator('.model-selection-panel .picker-option')).to_have_count(1)
        page.press('#pgSearch', 'Enter')
        expect(page.locator('.model-picker-second')).to_contain_text('alpha/m119')
        page.locator('[data-action="pg-free"]').click()
        page.locator('[data-action="pg-toggle-model"]').click()
        expect(page.locator('#pgSearch')).to_have_value('')
        page.locator('[data-action="pg-select"]').nth(1).click()
        expect(page.locator('.model-picker-second')).to_contain_text('alpha/m1')
        expect(page.locator('#pgPrompt')).to_have_value('保留测试内容')

    def test_large_dropdown_search_does_not_change_selection(self):
        page = self.page
        page.locator('.nav-item[data-view="guide"]').click()
        expect(page.locator('#guideModelSel')).to_have_value('alpha/m0')
        page.fill('#optionSearch', 'beta/m2')
        expect(page.locator('#guideModelSel option')).to_have_count(2)
        expect(page.locator('#guideModelSel')).to_have_value('alpha/m0')
        page.select_option('#guideModelSel', 'beta/m2')
        expect(page.locator('#code-py')).to_contain_text('beta/m2')
        page.locator('.nav-item[data-view="tasks"]').click()
        page.select_option('#taskWorkflow', 'single')
        page.select_option('#taskCostPolicy', 'selected')
        page.fill('#taskPrompt', '只测试选择')
        page.fill('#optionSearch', 'alpha/m119')
        expect(page.locator('#taskModel option')).to_have_count(2)
        page.select_option('#taskModel', 'alpha/m119')
        page.fill('#optionSearch', 'not-found')
        expect(page.locator('#taskModel')).to_have_value('alpha/m119')
        expect(page.locator('#taskPrompt')).to_have_value('只测试选择')

    def test_overview_catalog_shortcut(self):
        page = self.page
        page.locator('[data-action="provider-expand"][data-key="alpha"]').click()
        page.locator('[data-action="go-view"][data-key="alpha"]').click()
        expect(page.locator('#modelAgent')).to_have_value('alpha')
        expect(page.locator('.model-main-row')).to_have_count(120)
        expect(self.alpha).to_be_in_viewport()

    def test_entire_catalog(self):
        page = self.page
        self.state = catalog_state()
        page.reload()
        page.locator('.nav-item[data-view="models"]').click()
        expect(page.locator('#navModelCount')).to_have_text('159')
        page.locator('#expandGroups').click()
        refs = [m['publicId'] for m in self.state['models']]
        expected = [m['publicId'] for m in self.state['models'] if m['exposed']]
        self.assertEqual(page.locator('.model-expand code').all_text_contents(), refs)
        self.assertEqual(page.locator('.model-main-row .badge.ok').count(), len(expected))
        self.assertEqual(page.locator('.model-main-row .free-badge').count(), 4)
        actual = page.locator('.model-main-row').evaluate_all('''rows => rows.map(row => [
          row.querySelector('.model-expand b').textContent, row.querySelector('[data-copy]').dataset.copy,
          row.querySelector('td:nth-child(3)').textContent, row.querySelector('.badge').textContent,
          Array.from(row.querySelectorAll('.cap'), cap => cap.textContent)])''')
        for model, (name, ref, cost, status, caps) in zip(self.state['models'], actual, strict=True):
            self.assertIn(model['name'], name)
            self.assertEqual(ref, model['publicId'])
            self.assertEqual(cost, model['billing'])
            self.assertEqual(status, '对外可见' if model['exposed'] else '未公开')
            self.assertEqual(caps, [label for key, label in [('tools', '工具'), ('images', '视觉'), ('reasoning', '推理')] if model[key]])
        self.assertTrue(page.locator('.model-panel').evaluate_all('(panels) => panels.every(el => el.scrollWidth <= el.clientWidth)'))
        page.locator('[data-action="model-layout"][data-layout="grid"]').click()
        self.assertEqual(page.locator('.model-card code').all_text_contents(), refs)
        self.order_page()
        page.locator('#expandGroups').click()
        self.assertEqual(page.locator('.chain-option small').all_text_contents(), refs)
        expect(page.locator('.chain-row.is-blocked')).to_contain_text('额度已用尽')
        page.locator('#expose-visibility').click()
        page.locator('#expandGroups').click()
        self.assertEqual(page.locator('.expose-row code').all_text_contents(), refs)
        self.assertEqual(page.locator('.expose-row.on code').all_text_contents(), expected)
        page.locator('.nav-item[data-view="guide"]').click()
        page.locator('[data-action="guide-tab"][data-tab="codex"]').click()
        self.assertEqual(page.locator('#guideModelSel option').evaluate_all('(items) => items.map(el => el.value)'), expected)

    def test_route_groups_and_draft(self):
        page = self.page
        self.order_page()
        expect(page.locator(".chain-option")).to_have_count(0)
        self.alpha.click()
        expect(page.locator(".chain-option")).to_have_count(120)
        page.locator(".chain-option").nth(60).scroll_into_view_if_needed()
        expect(self.alpha).to_be_in_viewport()
        self.alpha.click()
        expect(self.alpha).to_be_in_viewport()
        self.beta.press("Enter")
        page.locator(".chain-option").first.click()
        page.locator("#expandGroups").click()
        expect(page.locator(".chain-option")).to_have_count(123)
        page.locator("#collapseGroups").click()
        expect(page.locator(".chain-option")).to_have_count(0)
        expect(self.beta).to_contain_text("已加入 1")
        expect(page.locator(".chain-row")).to_contain_text("beta/m0")

    def test_catalog_search_layout_and_persistence(self):
        page = self.page
        page.locator('.nav-item[data-view="models"]').click()
        self.beta.click()
        expect(page.locator(".model-main-row")).to_have_count(3)
        page.locator(".model-expand").first.click()
        page.locator('[data-action="model-layout"][data-layout="grid"]').click()
        expect(page.locator(".model-grid-card.expanded")).to_have_count(1)
        page.locator("#modelSearch").fill("模型 119")
        expect(page.locator(".model-grid-card")).to_have_count(1)
        self.alpha.click()
        expect(page.locator(".model-grid-card")).to_have_count(0)
        page.locator("#modelSearch").fill("")
        expect(page.locator(".model-grid-card")).to_have_count(3)
        page.select_option("#modelAgent", "alpha")
        expect(self.alpha).to_have_attribute("aria-expanded", "true")
        page.select_option("#modelAgent", "all")
        page.reload()
        expect(self.alpha).to_have_attribute("aria-expanded", "false")
        expect(self.beta).to_have_attribute("aria-expanded", "true")
        expect(page.locator(".model-main-row")).to_have_count(3)

    def test_exposure_and_free_are_independent(self):
        page = self.page
        page.locator('.nav-item[data-view="expose"]').click()
        self.beta.click()
        expect(page.locator(".expose-row input:checked")).to_have_count(3)
        page.locator('.nav-item[data-view="free"]').click()
        expect(self.beta).to_have_attribute("aria-expanded", "false")
        page.locator("#expandGroups").click()
        expect(page.locator(".free-row")).to_have_count(62)
        page.locator("#collapseGroups").click()
        page.locator('.nav-item[data-view="expose"]').click()
        expect(page.locator(".expose-row input:checked")).to_have_count(3)


if __name__ == "__main__":
    unittest.main()
