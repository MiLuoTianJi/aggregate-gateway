"""Runtime-loaded OpenAI-compatible providers."""
from __future__ import annotations

from .openai_compat import OpenAICompatProvider


class DynamicAPIProvider(OpenAICompatProvider):
    integration = "api"

    def __init__(self, store, settings, spec, order=180):
        self.spec = spec
        self.key = spec["key"]
        self.family = spec.get("family") or "custom"
        self.name = spec.get("name") or self.key
        self.glyph = (self.name or "?")[:2]
        self.region = spec.get("region") or "GLOBAL"
        self.region_label = spec.get("regionLabel") or "动态服务"
        self.official_url = spec.get("website") or ""
        self.default_base = spec.get("baseUrl") or ""
        self.base_suffix = spec.get("baseSuffix") or "/v1"
        self.env_keys = tuple(spec.get("envKeys") or ())
        self.env_base_keys = tuple(spec.get("envBaseKeys") or ())
        self.order = order
        self.tagline = spec.get("tagline") or "动态 OpenAI 兼容服务"
        self.login_plan_data = {
            "kind": "apikey", "qr_url": self.official_url,
            "steps": ["在服务商控制台创建 API Key。", "在手动配置中填写 API Key 和地址。"],
        }
        super().__init__(store, settings)
        self.state.update({"supportsManual": True, "scanSupported": True, "productType": "api"})


def _safe_key(key):
    return isinstance(key, str) and 1 <= len(key) <= 80 and all(c.isalnum() or c in "-_" for c in key)


def load_dynamic_providers(store, settings):
    providers = []
    for key, spec in (settings.get("dynamicProviders") or {}).items():
        if not isinstance(spec, dict) or not _safe_key(key):
            continue
        item = dict(spec)
        item["key"] = key
        if not item.get("baseUrl") or not str(item["baseUrl"]).startswith(("https://", "http://127.0.0.1", "http://localhost")):
            continue
        providers.append(DynamicAPIProvider(store, settings, item, 180 + len(providers)))
    return providers
