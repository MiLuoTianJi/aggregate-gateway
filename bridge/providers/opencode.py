"""opencode adapter: reuse the OpenAI-compatible providers from opencode's config.

opencode stores its providers in ~/.config/opencode/opencode.json:

    {"provider": {"xingchi": {"npm": "@ai-sdk/openai",
                              "options": {"baseURL": "https://api.example.com/v1",
                                          "apiKey": "sk-..."},
                              "models": {"gpt-6.2-sol": {"name": "...", "limit": {...}}}}}}

Each entry is an OpenAI-compatible endpoint, so the gateway imports every
provider once and exposes all of its models through the normal routing layer.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from ..discovery import home_dir
from ..util import ProviderError, mask_text
from .base import parse_model_ids
from .compat_stream import stream_compatible
from .openai_compat import OpenAICompatProvider, normalize_openai_base

CONFIG_FILES = ("opencode.json", "opencode.jsonc", "config.json")


def _config_dirs():
    home = Path(home_dir())
    dirs = [home / ".config" / "opencode"]
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        dirs.append(Path(xdg) / "opencode")
    extra = os.environ.get("OPENCODE_CONFIG_DIR")
    if extra:
        dirs.append(Path(extra))
    return dirs


def _strip_jsonc(text):
    """Drop // and /* */ comments plus trailing commas so json.loads works."""
    out = []
    i, n = 0, len(text)
    in_string = False
    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue
        if text.startswith("//", i):
            while i < n and text[i] not in "\r\n":
                i += 1
            continue
        if text.startswith("/*", i):
            close = text.find("*/", i + 2)
            i = n if close < 0 else close + 2
            continue
        out.append(ch)
        i += 1
    cleaned = "".join(out)
    result, j = [], 0
    while j < len(cleaned):
        ch = cleaned[j]
        if ch == ",":
            k = j + 1
            while k < len(cleaned) and cleaned[k] in " \t\r\n":
                k += 1
            if k < len(cleaned) and cleaned[k] in "}]":
                j += 1
                continue
        result.append(ch)
        j += 1
    return "".join(result)


def find_config():
    """Return (path, parsed dict) for the first readable opencode config."""
    for folder in _config_dirs():
        for name in CONFIG_FILES:
            path = folder / name
            if not path.is_file():
                continue
            try:
                raw = path.read_text(encoding="utf-8", errors="replace")
                data = json.loads(_strip_jsonc(raw))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and isinstance(data.get("provider"), dict):
                return path, data
    return None, {}


def _auth_tokens():
    """opencode keeps plain API keys in auth.json; map provider -> key."""
    tokens = {}
    home = Path(home_dir())
    candidates = [home / ".local" / "share" / "opencode" / "auth.json",
                  home / ".config" / "opencode" / "auth.json"]
    for path in candidates:
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            for key, value in data.items():
                if isinstance(value, str):
                    tokens.setdefault(key, value)
                elif isinstance(value, dict) and value.get("type", "api") == "api":
                    for field in ("apiKey", "key"):
                        if isinstance(value.get(field), str):
                            tokens.setdefault(key, value[field])
                            break
    return tokens


def _option_provider(entry):
    """Only providers that speak the OpenAI wire protocol can be forwarded."""
    npm = str((entry or {}).get("npm") or "").strip().lower()
    if not npm:
        return True
    # @ai-sdk/openai and @ai-sdk/openai-compatible share the chat/completions wire format.
    return npm.endswith("openai") or npm.endswith("openai-compatible") or "/openai/" in npm


class OpenCodeProvider(OpenAICompatProvider):
    """All OpenAI-compatible providers from opencode's config as one product."""

    key = "opencode"
    family = "opencode"
    name = "opencode"
    region = "GLOBAL"
    region_label = "本地配置"
    glyph = "OC"
    order = 55
    builtin = True
    experimental = False
    supports_tools = True
    requires_key = False
    tagline = "读取 opencode 配置里的自定义 Provider"
    official_url = "https://opencode.ai/"
    billing_label = "opencode 计费"
    base_suffix = ""

    def __init__(self, store, settings):
        super().__init__(store, settings)
        self.state["searchAliases"] = ["open code", "sst opencode", "opencode.ai", "sst"]
        self.state["supportsManual"] = True
        self.state["scanSupported"] = True
        self.state["productType"] = "cli"

    # ---------------- 配置解析 ----------------
    def _entries(self):
        path, data = find_config()
        tokens = _auth_tokens()
        entries = []
        for name, item in (data.get("provider") or {}).items():
            if not isinstance(item, dict) or not isinstance(name, str):
                continue
            options = item.get("options") if isinstance(item.get("options"), dict) else {}
            if not _option_provider(item):
                continue
            base = str(options.get("baseURL") or options.get("baseUrl") or "").strip()
            if not base.startswith(("http://", "https://")):
                continue
            token = str(options.get("apiKey") or "").strip() or tokens.get(name, "")
            models = []
            for model_id, model in (item.get("models") or {}).items():
                if not isinstance(model_id, str) or not model_id:
                    continue
                model = model if isinstance(model, dict) else {}
                limit = model.get("limit") if isinstance(model.get("limit"), dict) else {}
                modalities = model.get("modalities") if isinstance(model.get("modalities"), dict) else {}
                inputs = modalities.get("input") if isinstance(modalities.get("input"), list) else []
                models.append({
                    "id": model_id,
                    "name": str(model.get("name") or model_id),
                    "context": limit.get("context"),
                    "maxOutput": limit.get("output"),
                    "description": str(model.get("description") or "").strip(),
                    "billing": self.billing_label,
                    "tools": bool(model.get("tool_call", True)),
                    "images": any(x in ("image", "pdf") for x in inputs),
                    "reasoning": bool(model.get("reasoning")),
                })
            if models:
                entries.append({"name": name, "base": base, "token": token, "models": models})
        return path, entries

    def scan(self):
        path, entries = self._entries()
        found = bool(path)
        model_count = sum(len(item["models"]) for item in entries)
        if not found:
            detail = "未找到 ~/.config/opencode/opencode.json；安装并配置 opencode 后重新扫描。"
        elif not entries:
            detail = "已找到 opencode 配置，但其中没有可转发的 OpenAI 兼容 Provider。"
        else:
            detail = "已读取 %s 中的 %d 个 Provider、%d 个模型。" % (path.name, len(entries), model_count)
        return {"found": found, "appPath": str(path or ""), "authFile": str(path or ""),
                "authExists": bool(entries), "detail": detail, "region": self.region}

    # ---------------- 连接 ----------------
    def connect(self, mode="auto", manual=None):
        manual = manual or {}
        try:
            if mode == "manual" and (manual.get("token") or manual.get("baseUrl")):
                base = str(manual.get("baseUrl") or "").strip()
                token = str(manual.get("token") or "").strip()
                if not base:
                    raise ProviderError("请填写 API 地址。", code="bad_endpoint")
                models = [{"id": m, "name": m, "billing": self.billing_label}
                          for m in parse_model_ids(manual.get("modelIds"))]
                entries = [{"name": "manual", "base": base, "token": token, "models": models}]
                path = None
            else:
                path, entries = self._entries()
            if not entries:
                detail = ("未找到 opencode 配置。" if not path
                          else "opencode 配置里没有可转发的 OpenAI 兼容 Provider。")
                return self.fail(detail, code="not_found")
            routes = {}
            merged, seen = [], set()
            for entry in entries:
                try:
                    base = entry["base"].rstrip("/")
                    urls = normalize_openai_base(base.removesuffix("/responses"), self.base_suffix)
                    protocol = ("responses" if base.endswith("/responses") else
                                "chat" if base.endswith("/chat/completions") else "auto")
                except ProviderError:
                    continue
                urls = dict(urls, responsesUrl=urls["base"] + "/responses")
                for model in entry["models"]:
                    public_id = model["id"]
                    if public_id in seen:
                        public_id = "%s:%s" % (entry["name"], model["id"])
                    if public_id in seen:
                        continue
                    seen.add(public_id)
                    routes[public_id] = (model["id"], urls, entry["token"], protocol)
                    merged.append(dict(model, id=public_id))
            if not merged:
                return self.fail("opencode 配置里的 Provider 地址无效。", code="bad_endpoint")
            self.session = {"routes": routes}
            return self.set_state(
                status="connected", source="config", error="",
                account={"name": "opencode 配置", "uid": "", "detail": str(path or "手动配置")},
                plan=None, models=self.apply_model_flags(merged),
                meta={"appPath": str(path or ""), "authFile": str(path or ""),
                      "baseUrl": entries[0]["base"],
                      "note": "模型与凭据来自 opencode 配置，共 %d 个 Provider。" % len(entries)},
            )
        except ProviderError as exc:
            return self.fail(exc.message, exc.code)
        except Exception as exc:
            return self.fail("读取 opencode 配置失败：%s" % mask_text(exc, 200))

    def refresh(self):
        return self.connect("auto")

    # ---------------- 转发 ----------------
    def stream_chat(self, payload, model):
        route = (self.session or {}).get("routes", {}).get(model)
        if not route:
            raise ProviderError("模型未在 opencode 配置中登记。", code="model_not_found", status=404)
        upstream_id, urls, token, protocol = route
        headers = {"Accept": "text/event-stream", "Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        yield from stream_compatible(payload, model, upstream_id, urls, headers, protocol)
