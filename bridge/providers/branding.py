"""Offline product branding, with text avatars when an official icon is unavailable."""
import json
from functools import lru_cache
from pathlib import Path

LOGO_DIR = Path(__file__).resolve().parent.parent / 'web' / 'logos'

@lru_cache(maxsize=1)
def logo_sources():
    try:
        return json.loads((LOGO_DIR / 'sources.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}

def product_branding(provider):
    key = provider.key
    aliases = {'google': 'gemini', 'moonshot': 'kimi', 'github-copilot': 'github'}
    brand = getattr(provider, 'logo_brand', '') or aliases.get(provider.family, provider.family)
    if provider.family == 'local':
        brand = key
    source = logo_sources().get(brand, {})
    name = source.get('file') or ''
    logo = '/logos/' + name if name and Path(name).name == name and (LOGO_DIR / name).is_file() else ''
    integration = getattr(provider, 'integration', 'native')
    if provider.region == 'LOCAL':
        integration = 'local'
    labels = {'native': '本机账号', 'api': '公开 API', 'local': '本地服务', 'catalog': '客户端发现'}
    return {
        'logoUrl': logo,
        'officialUrl': getattr(provider, 'official_url', '') or source.get('site', ''),
        'website': getattr(provider, 'official_url', '') or source.get('site', ''),
        'productType': getattr(provider, 'product_type', 'api' if integration == 'api' else 'desktop'),
        'supportsManual': getattr(provider, 'supports_manual', integration != 'catalog'),
        'scanSupported': getattr(provider, 'scan_supported', True),
        'defaultBase': getattr(provider, 'default_base', ''),
        'apiKeyEnv': list(getattr(provider, 'env_keys', ())),
        'searchAliases': list(getattr(provider, 'spec', {}).get('aliases', ())),
        'integration': integration,
        'integrationLabel': labels.get(integration, integration),
        'supportsAutoConnect': integration != 'catalog',
    }
