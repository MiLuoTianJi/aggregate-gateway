"""Published API endpoints and client discovery must remain distinct."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bridge.login import login_plan, _launch_target
from bridge.providers.base import ProviderManager
from bridge.providers.catalog import API_PRODUCTS, CLIENT_PRODUCTS, CatalogAPIProvider, ClientDiscoveryProvider
from bridge.providers.openai_compat import normalize_openai_base
from bridge.store import StateStore

class CatalogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='ab-catalog-')
        self.addCleanup(self.tmp.cleanup)
        self.store = StateStore(root=self.tmp.name)
        self.manager = ProviderManager(self.store)

    def test_all_products_registered_with_integration_metadata(self):
        for spec in API_PRODUCTS + CLIENT_PRODUCTS:
            p = self.manager.get(spec['key'])
            self.assertIsNotNone(p, spec['key'])
            self.assertIn(p.state['integration'], ('api', 'catalog'))
            self.assertTrue(p.state['officialUrl'].startswith('https://'))
            if p.state['logoUrl']:
                self.assertTrue(p.state['logoUrl'].startswith('/logos/'))

    def test_requested_agent_products_have_distinct_entries(self):
        for key in ('doubao-work', 'qwenwork', 'qwen-go', 'codex-cli', 'claude-code', 'gemini-cli', 'codebuddy-cli', 'kimi-code', 'comate', 'kiro'):
            provider = self.manager.get(key)
            self.assertIsNotNone(provider, key)
            self.assertFalse(provider.state['supportsManual'])
            self.assertEqual(provider.state['integration'], 'catalog')
        self.assertGreaterEqual(len(CLIENT_PRODUCTS), 27)

    def test_cloud_agents_do_not_probe_local_software_or_claim_connected(self):
        for key in ('qwen-go', 'replit-agent', 'minimax-agent'):
            provider = self.manager.get(key)
            with mock.patch('bridge.providers.catalog.shutil.which') as which, mock.patch('bridge.providers.catalog.registry_installs') as registry:
                state = provider.connect()
            which.assert_not_called()
            registry.assert_not_called()
            self.assertFalse(state['scanSupported'])
            self.assertEqual(state['productType'], 'cloud')
            self.assertEqual(state['status'], 'disconnected')
            self.assertFalse(state['models'])
            self.assertFalse(state['meta']['scan']['found'])

    def test_cli_detection_is_read_only_and_does_not_offer_subscription_models(self):
        executable = Path(self.tmp.name, 'codex.cmd')
        executable.write_text('@echo off', encoding='utf-8')
        provider = self.manager.get('codex-cli')
        with mock.patch('bridge.providers.catalog.shutil.which', return_value=str(executable)), mock.patch('bridge.providers.catalog.registry_installs', return_value=[]):
            state = provider.connect('manual', {'token': 'must-not-be-saved', 'baseUrl': 'https://example.com/v1'})
        self.assertTrue(state['meta']['scan']['found'])
        self.assertEqual(state['meta']['scan']['appPath'], str(executable))
        self.assertEqual(state['status'], 'disconnected')
        self.assertFalse(state['models'])
        self.assertIsNone(provider.session)
        self.assertNotIn('must-not-be-saved', json.dumps(state))
        self.assertFalse(self.store.get_secrets(provider.key))

    def test_product_scoped_api_keys_cannot_be_confused_with_openai(self):
        for spec in API_PRODUCTS:
            p = self.manager.get(spec['key'])
            with self.subTest(spec=spec['key']):
                info = p.discover(environ={'OPENAI_API_KEY': 'unrelated-key'}, home=self.tmp.name)
                self.assertFalse(info['token'])
                info = p.discover(environ={spec['env'][0]: 'scoped-key'}, home=self.tmp.name)
                self.assertEqual(info['token'], 'scoped-key')

    def test_product_local_env_is_supported(self):
        folder = Path(self.tmp.name, '.doubao')
        folder.mkdir()
        (folder / '.env').write_text('OPENAI_API_KEY=ark-key\nOPENAI_BASE_URL=https://ark.cn-beijing.volces.com/api/v3\n', encoding='utf-8')
        p = self.manager.get('doubao')
        info = p.discover(environ={}, home=self.tmp.name)
        self.assertEqual(info['token'], 'ark-key')
        self.assertEqual(info['source'], 'config')

    def test_endpoint_suffixes_remain_service_specific(self):
        for spec in API_PRODUCTS:
            urls = normalize_openai_base(spec['base'], spec['suffix'])
            self.assertEqual(urls['base'], spec['base'], spec['key'])
        p = self.manager.get('perplexity')
        with mock.patch('bridge.providers.openai_compat.http_json', return_value=(200, {'data': [{'id': 'sonar'}]})):
            state = p.connect('manual', {'token': 'test'})
        self.assertEqual(state['status'], 'connected')
        self.assertEqual(p.session['urls']['chatUrl'], 'https://api.perplexity.ai/chat/completions')

    def test_openrouter_free_badge_requires_explicit_zero_price(self):
        p = self.manager.get('openrouter')
        models = p._parse_models({'data': [
            {'id': 'free', 'pricing': {'prompt': '0', 'completion': '0'}},
            {'id': 'paid', 'pricing': {'prompt': '0', 'completion': '0.1'}},
            {'id': 'unknown:free'}, {'id': 'invalid', 'pricing': {'prompt': 'bad', 'completion': '0'}},
        ]})
        self.assertEqual(models[0]['billing'], '免费')
        self.assertTrue(all(model.get('tier') != 'free' for model in models[1:]))

    def test_discovered_client_is_not_a_connected_model_provider(self):
        local = Path(self.tmp.name, 'Local')
        app = local / 'Programs' / 'Cursor' / 'Cursor.exe'
        app.parent.mkdir(parents=True)
        app.write_bytes(b'')
        p = self.manager.get('cursor')
        with mock.patch('bridge.providers.catalog.localappdata_dir', return_value=str(local)), \
             mock.patch('bridge.providers.catalog.appdata_dir', return_value=str(local)), \
             mock.patch('bridge.providers.catalog.registry_installs', return_value=[]):
            state = p.connect('auto')
            self.assertEqual(state['status'], 'disconnected')
            self.assertTrue(state['meta']['detected'])
            self.assertFalse(state['models'])
            self.assertIsNone(p.session)
            self.assertEqual(_launch_target(p, p.login_plan_data)[0], [str(app)])
        self.assertFalse([m for m in self.manager.public_models() if m['provider'] == 'cursor'])

    def test_extension_discovery_never_reads_subscription_tokens(self):
        ext = Path(self.tmp.name, '.vscode', 'extensions', 'github.copilot-1.2.3')
        ext.mkdir(parents=True)
        (ext / 'auth.json').write_text(json.dumps({'access_token': 'private-subscription-token'}), encoding='utf-8')
        p = self.manager.get('github-copilot')
        with mock.patch('bridge.providers.catalog.home_dir', return_value=self.tmp.name), \
             mock.patch('bridge.providers.catalog.registry_installs', return_value=[]):
            state = p.connect('auto')
        self.assertTrue(state['meta']['detected'])
        self.assertEqual(state['status'], 'disconnected')
        self.assertNotIn('private-subscription-token', json.dumps(state))
        self.assertFalse(state['supportsAutoConnect'])

    def test_catalogue_login_plans_explain_real_capabilities(self):
        api_plan = login_plan(self.manager.get('doubao'))
        self.assertEqual(api_plan['kind'], 'apikey')
        self.assertEqual(api_plan['env'], 'ARK_API_KEY')
        client = self.manager.get('cursor')
        with mock.patch.object(client, 'scan', return_value={'appPath': ''}):
            plan = login_plan(client)
        self.assertEqual(plan['kind'], 'desktop')
        self.assertIn('仅发现', ''.join(plan['steps']))
        self.assertFalse(plan['canLaunch'])

if __name__ == '__main__':
    unittest.main()
