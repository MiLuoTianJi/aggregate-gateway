"""Published API integrations and read-only discovery of popular Agent clients.

Client discovery never interprets subscription login tokens as API credentials.
Discovered clients never expose callable models without a dedicated adapter. See docs/product-sources.md for source links.
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from ..discovery import appdata_dir, expand_patterns, home_dir, localappdata_dir, registry_installs
from ..store import safe_slug
from .openai_compat import OpenAICompatProvider, discover_env_or_config
from .base import Provider
from ..util import ProviderError

def api(key, name, base, env, site, brand=None, region='GLOBAL', base_suffix='/v1'):
    return {'key': key, 'name': name, 'base': base, 'env': tuple(env),
            'site': site, 'brand': brand or key, 'region': region, 'suffix': base_suffix}

API_PRODUCTS = (
    api('doubao', '豆包 / 火山方舟', 'https://ark.cn-beijing.volces.com/api/v3',
        ('ARK_API_KEY', 'VOLCENGINE_API_KEY', 'DOUBAO_API_KEY'), 'https://www.volcengine.com/product/ark', 'doubao', 'CN'),
    api('minimax', 'MiniMax', 'https://api.minimaxi.com/v1',
        ('MINIMAX_API_KEY',), 'https://platform.minimaxi.com/', region='CN'),
    api('siliconflow', '硅基流动', 'https://api.siliconflow.cn/v1',
        ('SILICONFLOW_API_KEY',), 'https://siliconflow.cn/', region='CN'),
    api('openrouter', 'OpenRouter', 'https://openrouter.ai/api/v1',
        ('OPENROUTER_API_KEY',), 'https://openrouter.ai/'),
    api('groq', 'Groq', 'https://api.groq.com/openai/v1',
        ('GROQ_API_KEY',), 'https://console.groq.com/'),
    api('mistral', 'Mistral / Le Chat', 'https://api.mistral.ai/v1',
        ('MISTRAL_API_KEY',), 'https://mistral.ai/'),
    api('together', 'Together AI', 'https://api.together.xyz/v1',
        ('TOGETHER_API_KEY',), 'https://www.together.ai/'),
    api('xai', 'Grok / xAI', 'https://api.x.ai/v1',
        ('XAI_API_KEY',), 'https://x.ai/'),
    api('perplexity', 'Perplexity / Sonar', 'https://api.perplexity.ai',
        ('PERPLEXITY_API_KEY', 'PPLX_API_KEY'), 'https://www.perplexity.ai/', base_suffix=''),
    api('nvidia', 'NVIDIA NIM', 'https://integrate.api.nvidia.com/v1',
        ('NVIDIA_API_KEY', 'NVIDIA_NIM_API_KEY'), 'https://build.nvidia.com/'),
    api('hunyuan', '腾讯混元', 'https://api.hunyuan.cloud.tencent.com/v1',
        ('HUNYUAN_API_KEY',), 'https://hunyuan.tencent.com/', 'tencent', 'CN'),
    api('qianfan', '百度千帆', 'https://qianfan.baidubce.com/v2',
        ('QIANFAN_API_KEY', 'BAIDU_QIANFAN_API_KEY'), 'https://qianfan.cloud.baidu.com/', 'baidu', 'CN'),
    api('spark', '讯飞星火', 'https://spark-api-open.xf-yun.com/v1',
        ('SPARK_API_KEY', 'SPARK_API_PASSWORD'), 'https://xinghuo.xfyun.cn/', region='CN'),
    api('modelscope', '魔搭 ModelScope', 'https://api-inference.modelscope.cn/v1',
        ('MODELSCOPE_API_KEY', 'MODELSCOPE_SDK_TOKEN'), 'https://modelscope.cn/', region='CN'),
    api('fireworks', 'Fireworks AI', 'https://api.fireworks.ai/inference/v1',
        ('FIREWORKS_API_KEY',), 'https://fireworks.ai/'),
    api('cerebras', 'Cerebras', 'https://api.cerebras.ai/v1',
        ('CEREBRAS_API_KEY',), 'https://www.cerebras.ai/'),
    api('sambanova', 'SambaNova', 'https://api.sambanova.ai/v1',
        ('SAMBANOVA_API_KEY',), 'https://cloud.sambanova.ai/'),
    api('dashscope-intl', 'Qwen / 百炼国际版', 'https://dashscope-intl.aliyuncs.com/compatible-mode/v1',
        ('DASHSCOPE_INTL_API_KEY',), 'https://www.alibabacloud.com/product/modelstudio', 'qwen'),
)

def client(key, name, brand, site, folders, exes=(), extension='', region='GLOBAL', aliases=(), clis=(), product_type='desktop'):
    return {'key': key, 'name': name, 'brand': brand, 'site': site, 'folders': tuple(folders),
            'exes': tuple(exes), 'extension': extension, 'region': region, 'aliases': tuple(aliases),
            'clis': tuple(clis), 'productType': 'extension' if extension else product_type}

CLIENT_PRODUCTS = (
    client('doubao-work', '豆包工作', 'doubao', 'https://www.doubao.com/work', ('DoubaoWork', 'Doubao Work', '豆包工作'), ('DoubaoWork.exe', 'Doubao Work.exe', '豆包工作.exe'), region='CN'),
    client('qwenwork', '千问 Work / QwenWork', 'qwenwork', 'https://qwenwork.cn/', ('QwenWork', 'Qwen Work', '千问办公'), ('QwenWork.exe', 'Qwen Work.exe', '千问办公.exe'), region='CN', aliases=('千问工作', '千问办公')),
    client('qwen-go', '千问 Go!', 'qianwen', 'https://www.qianwen.com/', (), region='CN', product_type='cloud'),
    client('codex-cli', 'Codex CLI', 'openai', 'https://developers.openai.com/codex/cli/', (), clis=('codex',), product_type='cli'),
    client('claude-code', 'Claude Code', 'anthropic', 'https://code.claude.com/docs/', (), clis=('claude',), product_type='cli'),
    client('gemini-cli', 'Gemini CLI', 'gemini', 'https://geminicli.com/', (), clis=('gemini',), product_type='cli'),
    client('qwen-code', 'Qwen Code', 'qwen', 'https://qwenlm.github.io/qwen-code-docs/', (), clis=('qwen',), product_type='cli'),
    client('codebuddy-cli', 'CodeBuddy CLI', 'codebuddy', 'https://www.codebuddy.cn/docs/cli', (), clis=('codebuddy',), region='CN', product_type='cli'),
    client('kimi-code', 'Kimi Code', 'kimi', 'https://www.kimi.com/code', (), clis=('kimi',), region='CN', product_type='cli'),
    client('aider', 'Aider', 'aider', 'https://aider.chat/', (), clis=('aider',), product_type='cli'),
    client('kiro', 'Kiro', 'kiro', 'https://kiro.dev/', ('Kiro',), ('Kiro.exe',)),
    client('comate', '文心快码 / Comate', 'comate', 'https://comate.baidu.com/', ('Comate',), ('Comate.exe',), extension='baidu.comate-*', region='CN'),
    client('replit-agent', 'Replit Agent', 'replit', 'https://replit.com/ai', (), product_type='cloud'),
    client('minimax-agent', 'MiniMax Agent', 'minimax', 'https://agent.minimaxi.com/', (), region='CN', product_type='cloud'),
    client('doubao-desktop', '豆包桌面版', 'doubao', 'https://www.doubao.com/',
           ('Doubao', '豆包'), ('Doubao.exe', '豆包.exe'), region='CN'),
    client('qianwen-desktop', '千问', 'qianwen', 'https://www.qianwen.com/',
           ('Qianwen', 'Qwen', '千问'), ('Qianwen.exe', 'Qwen.exe', '千问.exe'), region='CN'),
    client('cursor', 'Cursor', 'cursor', 'https://cursor.com/', ('Cursor',), ('Cursor.exe',)),
    client('windsurf', 'Windsurf', 'windsurf', 'https://windsurf.com/', ('Windsurf',), ('Windsurf.exe',)),
    client('github-copilot', 'GitHub Copilot', 'github', 'https://github.com/features/copilot', (), extension='github.copilot-*'),
    client('antigravity', 'Google Antigravity', 'antigravity', 'https://antigravity.google/', ('Antigravity',), ('Antigravity.exe',)),
    client('augment', 'Augment Code', 'augment', 'https://www.augmentcode.com/', (), extension='augment.vscode-augment-*'),
    client('tabnine', 'Tabnine', 'tabnine', 'https://www.tabnine.com/', ('TabNine',), extension='tabnine.tabnine-vscode-*'),
    client('zed', 'Zed', 'zed', 'https://zed.dev/', ('Zed',), ('zed.exe',)),
    client('manus', 'Manus', 'manus', 'https://manus.im/', ('Manus',), ('Manus.exe',)),
    client('codebuddy', '腾讯 CodeBuddy', 'codebuddy', 'https://www.codebuddy.cn/', ('CodeBuddy',), ('CodeBuddy.exe',), region='CN'),
    client('iflow', 'iFlow / 心流', 'iflow', 'https://iflow.cn/', ('iFlow', '心流'), ('iFlow.exe',), region='CN'),
    client('coze', '扣子 / Coze', 'coze', 'https://www.coze.cn/', ('Coze', '扣子'), ('Coze.exe',), region='CN'),
    client('cline', 'Cline', 'cline', 'https://cline.bot/', (), extension='saoudrizwan.claude-dev-*'),
    client('roo-code', 'Roo Code', 'roo-code', 'https://roocode.com/', (), extension='rooveterinaryinc.roo-cline-*'),
    client('continue', 'Continue', 'continue', 'https://www.continue.dev/', (), extension='continue.continue-*'),
    client('amazon-q', 'Amazon Q Developer', 'amazon-q', 'https://aws.amazon.com/q/developer/', (), extension='amazonwebservices.amazon-q-vscode-*'),
)

class CatalogAPIProvider(OpenAICompatProvider):
    integration = 'api'

    def __init__(self, store, settings, spec, order=70):
        self.spec = spec
        self.key = spec['key']
        self.family = spec['brand']
        self.logo_brand = spec['brand']
        self.name = spec['name']
        self.glyph = self.name[:2]
        self.region = spec['region']
        self.region_label = '国内服务' if self.region == 'CN' else '国际服务'
        self.official_url = spec['site']
        self.default_base = spec['base']
        self.base_suffix = spec.get('suffix', '/v1')
        self.env_keys = spec['env']
        self.env_base_keys = (self.key.upper().replace('-', '_') + '_BASE_URL',)
        self.order = order
        self.tagline = self.env_keys[0] + ' · OpenAI 兼容接口'
        self.billing_label = self.name + '计费'
        self.note = '使用官方 API Key；订阅权益与 API 余额独立，以服务商控制台为准。'
        self.login_plan_data = {
            'kind': 'apikey', 'qr_url': self.official_url, 'env': self.env_keys[0],
            'steps': ['在官方平台创建 API Key，并确认所需模型已开通。',
                      '手动填写 API Key 或配置 ' + self.env_keys[0] + ' 后重新扫描。若服务商没有模型列表接口，请填写官方模型 ID。'],
        }
        super().__init__(store, settings)

    def discover(self, environ=None, home=None):
        environ = os.environ if environ is None else environ
        info = discover_env_or_config(
            environ, home or home_dir(), ('.' + self.key,), self.env_keys, self.env_base_keys,
            config_keys=self.env_keys + ('OPENAI_API_KEY',),
            config_base_keys=self.env_base_keys + ('OPENAI_BASE_URL',),
        )
        if not info.get('token'):
            info['detail'] = '未检测到 ' + ' / '.join(self.env_keys) + '。可手动填写官方 API Key。'
        return self._info(**info, accountName=self.name + ' API')

    def _parse_models(self, payload):
        models = super()._parse_models(payload)
        # Only mark a hosted model free when its published pricing explicitly says so.
        if self.key == 'openrouter' and isinstance(payload, dict):
            by_id = {str(item.get('id')): item for item in payload.get('data', []) if isinstance(item, dict)}
            for model in models:
                pricing = by_id.get(model['id'], {}).get('pricing')
                if not isinstance(pricing, dict):
                    continue
                try:
                    free = pricing.get('prompt') is not None and pricing.get('completion') is not None and float(pricing['prompt']) == 0 and float(pricing['completion']) == 0
                except (TypeError, ValueError):
                    free = False
                if free:
                    model['billing'] = '免费'
                    model['tier'] = 'free'
        return models

class ClientDiscoveryProvider(Provider):
    integration = 'catalog'
    default_base = ''

    def __init__(self, store, settings, spec, order=100):
        self.spec = spec
        self.key = spec['key']
        self.family = spec['brand']
        self.logo_brand = spec['brand']
        self.name = spec['name']
        self.glyph = self.name[:2]
        self.region = spec['region']
        self.region_label = '国内产品' if self.region == 'CN' else '国际产品'
        self.official_url = spec['site']
        self.order = order
        self.product_type = spec.get('productType', 'desktop')
        self.supports_manual = False
        self.scan_supported = self.product_type != 'cloud'
        self.tagline = '云端 Agent · 官方产品目录' if not self.scan_supported else '识别本机安装 · 官方产品目录'
        self.note = ('在官方应用或网页中使用，不参与本机安装扫描。' if not self.scan_supported else '仅识别安装或配置痕迹，不读取订阅令牌。') + '当前未适配模型转发，安装或登录后不会自动产生可调用模型。'
        self.login_plan_data = {
            'kind': 'desktop', 'qr_url': self.official_url,
            'steps': ['可打开官网安装产品，或在已安装客户端中完成登录。',
                      '当前集成仅发现客户端，不读取其订阅令牌；模型转发请使用已适配服务或添加自定义接口。'],
        }
        super().__init__(store, settings)
        self.state['searchAliases'] = list(spec.get('aliases') or ())

    def scan(self):
        if not self.scan_supported:
            return {'found': False, 'appPath': '', 'authFile': '', 'authExists': False, 'region': self.region, 'detail': self.note}
        candidates = []
        for command in self.spec.get('clis', ()):
            executable = shutil.which(command)
            if executable:
                candidates.append(executable)
        roots = [localappdata_dir(), os.path.join(localappdata_dir(), 'Programs'),
                 os.environ.get('ProgramFiles', ''), os.environ.get('ProgramFiles(x86)', '')]
        for root in filter(None, roots):
            for folder in self.spec['folders']:
                for exe in self.spec['exes']:
                    candidates.extend(expand_patterns([os.path.join(root, folder, exe),
                                                       os.path.join(root, folder, 'app-*', exe)]))
        keywords = self.spec['folders'] or (self.name,)
        for installed in registry_installs(keywords):
            location = installed.get('install_location') or ''
            if location:
                candidates.extend(expand_patterns([os.path.join(location, exe) for exe in self.spec['exes']]))
            icon = (installed.get('display_icon') or '').split(',')[0].strip().strip(chr(34))
            if os.path.basename(icon).lower() in {exe.lower() for exe in self.spec['exes']} and os.path.isfile(icon):
                candidates.append(icon)
        folders = [os.path.join(appdata_dir(), name) for name in self.spec['folders']]
        if self.spec['extension']:
            for root in ('.vscode', '.cursor', '.windsurf', '.vscode-insiders'):
                folders.extend(str(path) for path in Path(home_dir(), root, 'extensions').glob(self.spec['extension']) if path.is_dir())
        found_dir = next((folder for folder in folders if os.path.isdir(folder)), '')
        app = next((path for path in candidates if os.path.isfile(path)), '')
        found = bool(app or found_dir)
        return {'found': found, 'appPath': app, 'authFile': '', 'authExists': False,
                'configDir': found_dir, 'region': self.region,
                'detail': ('已发现本机安装；' if found else '未发现本机安装；') + self.note}

    def connect(self, mode='auto', manual=None):
        scan = self.scan()
        self.session = None
        return self.set_state(status='disconnected', source='detected' if scan['found'] else None,
                              error='', account=None, plan=None, models=[],
                              meta={'detected': scan['found'], 'appPath': scan['appPath'],
                                    'configDir': scan.get('configDir', ''), 'note': scan['detail'], 'scan': scan})

    def refresh(self):
        return self.connect('auto')

    def stream_chat(self, payload, model):
        raise ProviderError('此产品目前仅提供安装识别，尚未适配模型转发。', code='discovery_only', status=400)

def create_catalog_providers(store, settings):
    return ([CatalogAPIProvider(store, settings, spec, 70 + i) for i, spec in enumerate(API_PRODUCTS)] +
            [ClientDiscoveryProvider(store, settings, spec, 100 + i) for i, spec in enumerate(CLIENT_PRODUCTS)])


def load_registered_agents(store, settings):
    """Local placeholders for future/unknown Agents: identity only, never a token."""
    providers = []
    for key, spec in (settings.get('registeredAgents') or {}).items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,59}", str(key)) or not isinstance(spec, dict):
            continue
        name = str(spec.get('name') or '').strip()
        if not name:
            continue
        provider = ClientDiscoveryProvider(store, settings, {
            'key': key, 'name': name[:40], 'brand': spec.get('brand') or 'custom',
            'site': spec.get('site') or '', 'folders': (), 'exes': (), 'extension': '',
            'region': spec.get('region') or 'GLOBAL', 'aliases': (), 'clis': (),
            'productType': 'cloud', 'registered': True,
        }, 170 + len(providers))
        provider.integration = 'registered'
        provider.tagline = '已登记 · 等待官方接口'
        provider.note = ('本机登记的未知 Agent 占位项：不读取客户端令牌，不提供可调用模型。'
                         '若产品提供 OpenAI 兼容接口，请通过「添加自定义服务」接入。')
        provider.state['registered'] = True
        providers.append(provider)
    return providers


def add_registered_agent(manager, name, website='', note=''):
    """Persist a name-only placeholder so future Agents are visible on the overview."""
    name = str(name or '').strip()
    if not name:
        raise ProviderError('请填写产品名称。', code='bad_agent_name')
    settings = manager.settings
    registered = settings.setdefault('registeredAgents', {})
    base = 'future-' + (re.sub(r'[^a-z0-9-]+', '-', safe_slug(name, 'agent')).strip('-')[:40] or 'agent')
    key = base
    n = 2
    while key in manager.providers or key in registered:
        key = '%s-%d' % (base, n)
        n += 1
    registered[key] = {'name': name[:40], 'site': website, 'note': str(note or '')[:160]}
    manager.store.save_settings(settings)
    provider = load_registered_agents(manager.store, settings)
    entry = next((p for p in provider if p.key == key), None)
    if entry is None:
        raise ProviderError('登记失败，请重试。', code='register_failed')
    manager.add(entry)
    return {'key': key, 'provider': entry.state}
