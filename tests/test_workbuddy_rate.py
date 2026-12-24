"""WorkBuddy credit multiplier fidelity and duplicate-name disambiguation."""
import tempfile
import unittest
from unittest import mock

from bridge.providers.base import ProviderManager
from bridge.providers.workbuddy import WorkBuddyCN, credit_rate, parse_rate
from bridge.store import StateStore


class WorkBuddyRateTest(unittest.TestCase):
    def test_string_and_numeric_multipliers_keep_precision(self):
        self.assertEqual(parse_rate('x0.11'), 0.11)
        self.assertEqual(parse_rate('X0.001'), 0.001)
        self.assertEqual(parse_rate('0.075'), 0.075)
        self.assertEqual(parse_rate(0.11), 0.11)
        self.assertEqual(parse_rate(0), 0)
        self.assertIsNone(parse_rate(True))
        self.assertIsNone(parse_rate(-0.1))
        self.assertIsNone(parse_rate(None))

    def test_rate_text_never_rounds_tiny_values_to_zero(self):
        self.assertEqual(credit_rate(0.11), '0.11')
        self.assertEqual(credit_rate(0.001), '0.001')
        self.assertEqual(credit_rate(0.000001), '0.000001')
        self.assertEqual(credit_rate(0), '0')
        self.assertEqual(credit_rate(None), '未知')


class WorkBuddyModelCatalogRateTest(unittest.TestCase):
    def test_catalog_payload_preserves_011_and_uses_numeric_fallback(self):
        with tempfile.TemporaryDirectory(prefix='ab-rate-') as directory:
            provider = ProviderManager(StateStore(root=directory)).get('workbuddy-intl')
            payload = {'models': [
                {'id': 'deepseek-v4.1-flash-sg', 'name': 'DeepSeek-V4.1-Flash', 'credits': 'x0.11',
                 'maxInputTokens': 1000000, 'maxOutputTokens': 128000},
                {'id': 'deepseek-v4.1-flash', 'name': 'DeepSeek-V4.1-Flash', 'credits': 'x0.00',
                 'maxInputTokens': 1000000, 'maxOutputTokens': 393216},
                {'id': 'numeric-rate', 'name': 'Numeric rate', 'multiplier': 0.125,
                 'maxInputTokens': 100000, 'maxOutputTokens': 8192},
            ]}
            with mock.patch('bridge.providers.workbuddy.http_json', return_value=(200, payload)):
                models, _ = provider._fetch_models({'base': 'https://www.workbuddy.ai', 'token': 'test-token'})
        by_id = {model['id']: model for model in models}
        self.assertEqual(by_id['deepseek-v4.1-flash-sg']['multiplier'], 0.11)
        self.assertEqual(by_id['deepseek-v4.1-flash-sg']['billing'], '×0.11 积分')
        self.assertEqual(by_id['deepseek-v4.1-flash']['multiplier'], 0.0)
        self.assertEqual(by_id['numeric-rate']['multiplier'], 0.125)


class WorkBuddySessionIdentityTest(unittest.TestCase):
    def test_chat_headers_reuse_device_identity_and_mark_missing_token(self):
        with tempfile.TemporaryDirectory(prefix='ab-session-id-') as directory:
            provider = WorkBuddyCN(StateStore(root=directory), StateStore(root=directory).load_settings())
            session = {'base': 'https://www.workbuddy.cn', 'token': 'test-token', 'uid': 'uid-1',
                       'domain': 'www.workbuddy.cn', 'appPath': 'D:/WorkBuddy/WorkBuddy-app.exe',
                       'clientVersion': '5.13.2', 'expiresAtMs': 4102444800000,
                       'sessionState': 'session-from-desktop'}
            with mock.patch.object(provider, '_turing_device_token', return_value='device-1'), \
                 mock.patch.object(provider, '_qimei36', return_value='qimei-1'):
                first = provider._chat_headers(session)
                second = provider._chat_headers(session)
            self.assertEqual(first['X-Device-Token'], 'device-1')
            self.assertEqual(second['X-Device-Token'], 'device-1')
            self.assertEqual(first['X-Device-Id-List'], '{"qimei36":"qimei-1"}')
            self.assertEqual(first['X-Conversation-ID'], 'session-from-desktop')
            self.assertNotIn('X-Device-Token-Error', first)
            with mock.patch.object(provider, '_turing_device_token', return_value=''), \
                 mock.patch.object(provider, '_qimei36', return_value=''):
                missing = provider._chat_headers(session)
            self.assertEqual(missing['X-Device-Token-Error'], 'TURING_PENDING')
            self.assertNotIn('X-Device-Token', missing)


    def test_refresh_uses_the_official_plugin_route_and_keeps_new_access_token(self):
        with tempfile.TemporaryDirectory(prefix='ab-refresh-') as directory:
            provider = WorkBuddyCN(StateStore(root=directory), StateStore(root=directory).load_settings())
            session = {'base': 'https://www.workbuddy.cn', 'token': 'old', 'uid': 'uid-1',
                       'domain': 'www.workbuddy.cn', 'refreshToken': 'refresh-1',
                       'clientVersion': '5.13.2', 'expiresAtMs': 1}
            payload = {'code': 0, 'data': {'data': {'access_token': 'new-token', 'refresh_token': 'refresh-2', 'expires_in': 3600}}}
            with mock.patch('bridge.providers.workbuddy.http_json', return_value=(200, payload)) as request:
                renewed = provider._refresh_access_token(session)
            self.assertEqual(request.call_args.args[0], 'POST')
            self.assertTrue(request.call_args.args[1].endswith('/v2/plugin/auth/token/refresh'))
            self.assertEqual(renewed['token'], 'new-token')
            self.assertEqual(renewed['refreshToken'], 'refresh-2')
            self.assertGreater(renewed['expiresAtMs'], 0)
