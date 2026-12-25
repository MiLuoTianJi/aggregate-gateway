"""自定义 OpenAI 兼容服务（第三方中转站 / 自建网关 / Qoder 等手动接入）。

支持：自定义 API 地址、API Key、认证头与前缀、模型 ID（留空时尝试 GET /models）。
"""
from __future__ import annotations

import ipaddress
import re
import urllib.parse

from ..store import safe_slug
from ..util import ProviderError, describe_http_error, http_json, mask_text
from .base import Provider, parse_model_ids
from .compat_stream import stream_compatible

_HTTP_TOKEN = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_RESERVED_HEADERS = {
    "accept", "accept-encoding", "connection", "content-length", "content-type", "cookie", "host",
    "proxy-authorization", "proxy-connection", "te", "trailer", "transfer-encoding", "upgrade", "user-agent",
}
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
# 一些中转站只放行 Codex 客户端：会检查 originator 请求头（Codex CLI 自带）。
# 网关转发时默认不带该头，遇到这类 403 时自动补上并记住，后续请求直接复用。
CODEX_COMPAT_HEADER = "originator"
CODEX_COMPAT_VALUE = "codex_cli_rs"
_CODEX_CLIENT_HINTS = ("client_not_allowed", "仅支持最新官方交互式编程客户端", "仅支持 codex", "仅支持官方 codex")


def is_codex_client_rejection(exc):
    """上游是否因“仅允许 Codex 客户端”而拒绝（403）。"""
    status = getattr(exc, "status", 0) or 0
    if status != 403:
        return False
    text = str(getattr(exc, "message", "") or exc).lower()
    return any(hint in text for hint in _CODEX_CLIENT_HINTS)


def validate_auth(name="Authorization", prefix="Bearer "):
    if not isinstance(name, str) or not _HTTP_TOKEN.fullmatch(name):
        raise ProviderError("认证请求头名称无效。", code="invalid_auth_header")
    if name.lower() in _RESERVED_HEADERS:
        raise ProviderError("不能把该 HTTP 请求头用作认证头。", code="invalid_auth_header")
    if not isinstance(prefix, str) or len(prefix) > 64 or _CONTROL.search(prefix):
        raise ProviderError("认证前缀无效。", code="invalid_auth_prefix")
    return name, prefix


def normalize_chat_url(endpoint):
    if not isinstance(endpoint, str) or not endpoint.strip():
        raise ProviderError("请输入 API 地址。", code="bad_endpoint")
    value = endpoint.strip()
    if _CONTROL.search(value):
        raise ProviderError("API 地址格式无效。", code="bad_endpoint")
    try:
        parsed = urllib.parse.urlsplit(value)
        hostname = parsed.hostname
        parsed.port
    except ValueError:
        raise ProviderError("API 地址格式无效。", code="bad_endpoint") from None
    if parsed.scheme.lower() not in ("https", "http") or not hostname:
        raise ProviderError("API 地址需以 https:// 开头（本机服务可用 http://127.0.0.1）。", code="bad_endpoint")
    if parsed.username is not None or parsed.password is not None:
        raise ProviderError("请勿把账号或密钥写在 API 地址里。", code="bad_endpoint")
    if parsed.query or parsed.fragment:
        raise ProviderError("API 地址不能包含查询参数或片段。", code="bad_endpoint")
    is_loopback = hostname.lower() == "localhost"
    try:
        is_loopback = is_loopback or ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        pass
    if parsed.scheme.lower() == "http" and not is_loopback:
        raise ProviderError("远程 API 必须使用 HTTPS；HTTP 仅允许本机回环地址。", code="bad_endpoint")
    path = parsed.path.rstrip("/")
    suffix = next((s for s in ("/chat/completions", "/responses") if path.endswith(s)), "")
    base_path = path[:-len(suffix)] if suffix else path if path.endswith("/v1") else path + "/v1"
    origin = "%s://%s" % (parsed.scheme.lower(), parsed.netloc)
    base = origin + base_path
    return {
        "origin": origin, "base": base, "chatUrl": base + "/chat/completions",
        "responsesUrl": base + "/responses", "modelsUrl": base + "/models",
        "protocol": {"/responses": "responses", "/chat/completions": "chat"}.get(suffix, "auto"),
    }


class CustomProvider(Provider):
    family = "custom"
    builtin = False
    glyph = "+"
    region = "CUSTOM"
    region_label = "自定义"
    tagline = "OpenAI 兼容接口"
    order = 90
    supports_tools = True
    experimental = False

    def __init__(self, store, settings, key, cfg):
        self.key = key
        self.name = (cfg.get("name") if isinstance(cfg, dict) else "") or "自定义服务"
        super().__init__(store, settings)

    def _cfg(self):
        return self.settings.get("customProviders", {}).get(self.key, {})

    def scan(self):
        cfg = self._cfg()
        return {
            "found": True,
            "appPath": "",
            "authFile": "",
            "authExists": bool(self.store.get_secrets(self.key).get("apiKey")),
            "detail": "自定义 OpenAI 兼容服务：%s" % (cfg.get("endpoint") or "未填写地址"),
            "region": "CUSTOM",
            "custom": True,
        }

    def connect(self, mode="auto", manual=None):
        manual = manual or {}
        cfg = dict(self._cfg())
        saved = self.store.get_secrets(self.key)
        try:
            endpoint = str(manual.get("baseUrl") or cfg.get("endpoint") or "").strip()
            provided_key = str(manual.get("token") or "").strip()
            api_key = provided_key or saved.get("apiKey", "")
            name = str(manual.get("name") or cfg.get("name") or self.name).strip() or "自定义服务"
            header = str(manual.get("authHeader") or cfg.get("authHeader") or "Authorization").strip()
            prefix = manual.get("authPrefix") if manual.get("authPrefix") is not None else cfg.get("authPrefix", "Bearer ")
            model_ids = manual.get("modelIds")
            if model_ids is None:
                model_ids = parse_model_ids(cfg.get("models") or "")
            else:
                model_ids = parse_model_ids(model_ids)
            if not endpoint:
                raise ProviderError("请填写 API 地址。", code="bad_endpoint")
            if not api_key:
                raise ProviderError("请填写 API Key。", code="missing_api_key")
            header, prefix = validate_auth(header, prefix if isinstance(prefix, str) else "")
            urls = normalize_chat_url(endpoint)
            protocol = manual.get("protocol") or cfg.get("protocol") or "auto"
            if protocol not in ("auto", "chat", "responses"):
                raise ProviderError("请选择有效的接口协议。", code="bad_protocol")
            if not provided_key and cfg.get("endpoint") and urls["origin"] != normalize_chat_url(cfg["endpoint"])["origin"]:
                raise ProviderError("切换服务地址后请重新填写 API Key。", code="missing_api_key")
            codex_compat = cfg.get("codexCompat")
            if manual.get("codexCompat") is not None:
                codex_compat = bool(manual.get("codexCompat"))
            if manual.get("baseUrl") or provided_key or manual.get("name") or manual.get("protocol") or manual.get("codexCompat") is not None:
                # 显式保存
                provider_cfg = self.settings.setdefault("customProviders", {}).setdefault(self.key, {})
                provider_cfg.update({
                    "name": name, "endpoint": endpoint, "authHeader": header, "authPrefix": prefix,
                    "models": ",".join(model_ids), "protocol": protocol,
                })
                if codex_compat is not None:
                    provider_cfg["codexCompat"] = bool(codex_compat)
                self.store.set_secrets(self.key, {"apiKey": api_key})
                self.store.save_settings(self.settings)
            if not model_ids:
                model_ids = self._discover_models(urls, api_key, header, prefix)
            if not model_ids:
                raise ProviderError("没有可用模型，请填写模型 ID 或检查 /models 接口。", code="no_models")
            models = [{"id": m, "name": m, "billing": "服务商计费", "tools": True} for m in model_ids]
            models = self.apply_model_flags(models)
            effective = urls["protocol"] if protocol == "auto" else protocol
            self.session = {"apiKey": api_key, "header": header, "prefix": prefix, "urls": urls,
                            "endpoint": endpoint, "protocol": effective, "codexCompat": bool(codex_compat)}
            self.name = name
            self.state["name"] = name
            return self.set_state(
                status="connected", source="manual", error="", plan=None, models=models,
                account={"name": name, "uid": "", "detail": {"chat": "Chat Completions", "responses": "Responses", "auto": "自动适配"}[effective]},
                meta={"appPath": "", "authFile": "", "baseUrl": urls["base"], "chatUrl": urls["chatUrl"],
                      "endpoint": endpoint, "authHeader": header, "authPrefix": prefix, "protocol": protocol,
                      "codexCompat": bool(codex_compat),
                      "modelIds": self._cfg().get("models", ""),
                      "note": "费用与额度由该服务商计算。", "expiresAt": None},
            )
        except ProviderError as exc:
            return self.fail(exc.message, code=exc.code)
        except Exception as exc:
            return self.fail("连接自定义服务失败：%s" % mask_text(exc, 200))

    @staticmethod
    def _discover_models(urls, api_key, header, prefix):
        status, payload = http_json("GET", urls["modelsUrl"],
                                    headers={"Accept": "application/json", header: prefix + api_key}, timeout=20)
        if status != 200 or not isinstance(payload, dict):
            raise ProviderError(describe_http_error(status, payload, "模型服务"), code="models_http_%s" % status, status=status)
        data = payload.get("data") if isinstance(payload.get("data"), list) else payload.get("models")
        out = []
        for item in data or []:
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip():
                out.append(item["id"].strip())
            elif isinstance(item, str) and item.strip():
                out.append(item.strip())
        return out

    def refresh(self):
        if not self.session or self._cfg().get("models"):
            return self.connect("auto")
        try:
            urls = self.session["urls"]
            ids = self._discover_models(urls, self.session["apiKey"], self.session["header"], self.session["prefix"])
            models = self.apply_model_flags([{"id": m, "name": m, "billing": "服务商计费", "tools": True} for m in ids])
            return self.set_state(status="connected", error="", models=models)
        except ProviderError as exc:
            return self.fail(exc.message, code=exc.code)

    def _stream_headers(self, session, codex_compat=False):
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream",
                   session["header"]: session["prefix"] + session["apiKey"]}
        if codex_compat:
            headers[CODEX_COMPAT_HEADER] = CODEX_COMPAT_VALUE
        return headers

    def _remember_codex_compat(self):
        """成功后记住：该服务只接受 Codex 客户端请求头。"""
        self.session["codexCompat"] = True
        try:
            cfg = self.settings.setdefault("customProviders", {}).setdefault(self.key, {})
            cfg["codexCompat"] = True
            self.store.save_settings(self.settings)
        except Exception:
            pass
        meta = dict(self.state.get("meta") or {})
        meta["codexCompat"] = True
        self.state["meta"] = meta

    def stream_chat(self, payload, model):
        if not self.session:
            raise ProviderError("自定义服务尚未连接。", code="not_connected", status=503)
        session = self.session
        codex_compat = bool(session.get("codexCompat"))
        emitted = False
        try:
            for chunk in stream_compatible(payload, model, model, session["urls"],
                                           self._stream_headers(session, codex_compat), session["protocol"]):
                emitted = True
                yield chunk
            return
        except ProviderError as exc:
            if emitted or codex_compat or not is_codex_client_rejection(exc):
                raise
        # 上游提示“仅允许 Codex 客户端”：补上 originator 头重试，成功后记住配置。
        marked = False
        for chunk in stream_compatible(payload, model, model, session["urls"],
                                       self._stream_headers(session, True), session["protocol"]):
            if not marked:
                marked = True
                self._remember_codex_compat()
            yield chunk


def load_custom_providers(store, settings):
    providers = []
    for key, cfg in (settings.get("customProviders") or {}).items():
        if isinstance(cfg, dict):
            providers.append(CustomProvider(store, settings, key, cfg))
    return providers


def create_dynamic_provider(manager, payload):
    """Persist a declarative OpenAI-compatible provider and connect it once."""
    from .dynamic import DynamicAPIProvider
    name = str(payload.get("name") or "").strip() or "动态服务"
    key = safe_slug(str(payload.get("key") or name), "agent")
    key = "dynamic-" + key if not key.startswith("dynamic-") else key
    existing = {p.key for p in manager.providers.values()}
    base = key
    n = 2
    while key in existing:
        key = "%s-%d" % (base, n)
        n += 1
    endpoint = str(payload.get("baseUrl") or "").strip()
    normalize_chat_url(endpoint)
    spec = {
        "name": name, "baseUrl": endpoint, "website": str(payload.get("website") or ""),
        "family": str(payload.get("family") or "custom"), "region": str(payload.get("region") or "GLOBAL"),
        "regionLabel": str(payload.get("regionLabel") or "动态服务"),
    }
    provider = DynamicAPIProvider(manager.store, manager.settings, dict(spec, key=key))
    state = provider.connect("manual", {"token": payload.get("token") or "", "baseUrl": endpoint,
                                        "modelIds": payload.get("modelIds") or ""})
    if state.get("status") != "connected":
        raise ProviderError(state.get("error") or "连接失败。", code="connect_failed")
    manager.settings.setdefault("dynamicProviders", {})[key] = spec
    manager.store.save_settings(manager.settings)
    manager.add(provider)
    return provider

def create_custom_provider(manager, payload):
    """Create a persistent custom service; no source-code change is required."""
    if payload.get("dynamic"):
        return create_dynamic_provider(manager, payload)
    name = str(payload.get("name") or "").strip() or "自定义服务"
    endpoint = str(payload.get("baseUrl") or payload.get("endpoint") or "").strip()
    if not endpoint:
        raise ProviderError("请填写 API 地址。", code="bad_endpoint")
    normalize_chat_url(endpoint)  # 提前校验
    existing = {p.key for p in manager.providers.values()}
    base = "custom-" + safe_slug(name, "relay")
    key = base
    n = 2
    while key in existing:
        key = "%s-%d" % (base, n)
        n += 1
    cfg = {
        "name": name,
        "endpoint": endpoint,
        "protocol": payload.get("protocol") or "auto",
        "authHeader": str(payload.get("authHeader") or "Authorization").strip(),
        "authPrefix": payload.get("authPrefix") if payload.get("authPrefix") is not None else "Bearer ",
        "models": ",".join(parse_model_ids(payload.get("modelIds") or "")),
    }
    if payload.get("codexCompat") is not None:
        cfg["codexCompat"] = bool(payload.get("codexCompat"))
    manager.settings.setdefault("customProviders", {})[key] = cfg
    provider = CustomProvider(manager.store, manager.settings, key, cfg)
    manager.add(provider)
    manager.store.save_settings(manager.settings)
    state = provider.connect("manual", {
        "name": name, "baseUrl": endpoint, "token": payload.get("token") or "",
        "modelIds": cfg["models"], "authHeader": cfg["authHeader"], "authPrefix": cfg["authPrefix"],
    })
    if state.get("status") != "connected":
        manager.remove(key)
        raise ProviderError(state.get("error") or "连接失败。", code="connect_failed")
    return provider
