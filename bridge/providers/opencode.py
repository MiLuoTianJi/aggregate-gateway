"""opencode adapter: merge OpenCode's official models with custom providers in opencode.json.

Official models (including free ones) live under OpenCode's built-in `opencode`
provider at https://opencode.ai/inference/openai/v1 and are NOT written to
opencode.json. Credentials are read read-only from OpenCode's local SQLite
credential store (opencode.db) or auth.json / OPENCODE_API_KEY.
"""
from __future__ import annotations

import ipaddress
import json
import math
import os
import sqlite3
import time
import urllib.parse
from pathlib import Path

from ..discovery import home_dir
from ..util import ProviderError, http_json, mask_text, now_ms
from .base import parse_model_ids
from .compat_stream import stream_compatible
from .openai_compat import OpenAICompatProvider, normalize_openai_base

CONFIG_FILES = ("opencode.json", "opencode.jsonc", "config.json")
DEFAULT_OFFICIAL_BASE = "https://opencode.ai/inference/openai/v1"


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


def _expand_env_value(value):
    """Expand {env:VAR} placeholders used in opencode.json options."""
    text = str(value or "").strip()
    if text.startswith("{env:") and text.endswith("}"):
        name = text[5:-1].strip()
        return os.environ.get(name, "") if name else ""
    return text


def _official_credential():
    """Return (token, org_id, note, expired_only) from local OpenCode credential stores."""
    env_token = (os.environ.get("OPENCODE_API_KEY") or "").strip()
    if env_token:
        return env_token, "", "环境变量 OPENCODE_API_KEY", False
    home = Path(home_dir())
    found_expired = False
    db = home / ".local" / "share" / "opencode" / "opencode.db"
    if db.is_file():
        try:
            con = sqlite3.connect("file:" + db.as_posix() + "?mode=ro", uri=True, timeout=2)
            try:
                rows = con.execute(
                    "SELECT value FROM credential WHERE integration_id='opencode' AND active=1 "
                    "ORDER BY time_updated DESC"
                ).fetchall()
            finally:
                con.close()
            for (raw,) in rows:
                try:
                    data = json.loads(raw) if isinstance(raw, str) else None
                except (TypeError, ValueError):
                    continue
                if not isinstance(data, dict):
                    continue
                kind = data.get("type")
                if kind == "api":
                    key = str(data.get("key") or data.get("apiKey") or "").strip()
                    if key:
                        meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
                        return key, str(meta.get("orgID") or ""), "opencode.db (API Key)", False
                    continue
                access = str(data.get("access") or "").strip()
                if not access:
                    continue
                expires = data.get("expires")
                try:
                    exp_ms = float(expires) if expires is not None and not isinstance(expires, bool) else None
                except (TypeError, ValueError):
                    exp_ms = None
                if exp_ms is not None and math.isfinite(exp_ms) and exp_ms <= now_ms():
                    found_expired = True
                    continue
                meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
                org = str(meta.get("orgID") or "").strip()
                label = str(meta.get("orgName") or meta.get("email") or "").strip()
                note = "OpenCode 官方账号" + ("（" + label + "）" if label else "")
                return access, org, note, False
        except (sqlite3.Error, OSError):
            pass
    legacy = _auth_tokens().get("opencode", "")
    if legacy:
        return legacy, "", "auth.json", False
    if found_expired:
        return "", "", "OpenCode 登录已过期，请在 OpenCode 中重新登录", True
    return "", "", "", False


def _is_number_zero(value):
    """Strict numeric zero (bool / string / None / NaN are NOT zero)."""
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value)) and float(value) == 0


def _free_cost_text(item):
    if not isinstance(item, dict):
        return False
    cost = item.get("cost")
    if not isinstance(cost, dict):
        return False
    text = cost.get("text")
    if not isinstance(text, dict):
        return False
    inp, out = text.get("input"), text.get("output")
    if not isinstance(inp, dict) or not isinstance(out, dict):
        return False
    return _is_number_zero(inp.get("price")) and _is_number_zero(out.get("price"))


def _free_cost_list(cost):
    """Local /api/model cost list: free only when every tier has input=0 AND output=0."""
    if not isinstance(cost, list) or not cost:
        return False
    for entry in cost:
        if not isinstance(entry, dict):
            return False
        if not (_is_number_zero(entry.get("input")) and _is_number_zero(entry.get("output"))):
            return False
    return True


def _is_loopback_http(url):
    try:
        parsed = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError:
        return False
    if parsed.scheme.lower() != "http" or parsed.username or parsed.password:
        return False
    host = (parsed.hostname or "").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _local_service_catalog():
    """Read account-scoped model list from a running OpenCode local service, if reachable.

    Returns dict {model_id: local_entry} or None when service is unavailable.
    """
    home = Path(home_dir())
    candidates = []
    xdg = os.environ.get("XDG_STATE_HOME")
    if xdg:
        candidates.append(Path(xdg) / "opencode" / "service.json")
    candidates.append(home / ".local" / "state" / "opencode" / "service.json")
    candidates.append(home / ".config" / "opencode" / "service.json")
    for path in candidates:
        if not path.is_file():
            continue
        try:
            info = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        if not isinstance(info, dict):
            continue
        url = str(info.get("url") or "http://127.0.0.1:4096").strip().rstrip("/")
        password = str(info.get("password") or "").strip()
        if not _is_loopback_http(url):
            continue
        import base64
        auth = "Basic " + base64.b64encode(("opencode:" + password).encode("utf-8")).decode("ascii")
        try:
            status, payload = http_json("GET", url + "/api/model",
                                        headers={"Authorization": auth}, timeout=4)
        except Exception:
            continue
        if status != 200 or not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            continue
        catalog = {}
        for item in payload["data"]:
            if not isinstance(item, dict):
                continue
            mid = item.get("modelID") or item.get("id")
            if isinstance(mid, str) and mid and item.get("providerID") in (None, "opencode"):
                catalog[mid] = item
        if catalog:
            return catalog
    return None


def _local_allowed(mid, local):
    if local is None:
        return True
    if local.get("enabled") is False or local.get("status") == "deprecated":
        return False
    caps = local.get("capabilities") if isinstance(local.get("capabilities"), dict) else {}
    outputs = caps.get("output")
    if isinstance(outputs, list) and outputs and "text" not in outputs:
        return False
    return True


def _local_is_free(local, cloud_item):
    if isinstance(local, dict) and "cost" in local:
        return _free_cost_list(local.get("cost"))
    return _free_cost_text(cloud_item)


def _official_models(token, org_id, local_catalog=None):
    base = DEFAULT_OFFICIAL_BASE
    status, payload = http_json("GET", base + "/models",
                                headers={"Authorization": "Bearer " + token}, timeout=15)
    if status != 200 or not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ProviderError("OpenCode 官方模型列表读取失败（HTTP %s）。" % status, code="models_failed", status=502)
    models = []
    for item in payload["data"]:
        if not isinstance(item, dict):
            continue
        mid = item.get("id")
        if not isinstance(mid, str) or not mid.strip():
            continue
        mid = mid.strip()
        kind = item.get("type")
        if kind is not None and kind != "chat":
            continue
        modalities = item.get("modalities") if isinstance(item.get("modalities"), dict) else {}
        outputs = modalities.get("output")
        if isinstance(outputs, list) and outputs and "text" not in outputs:
            continue
        apis = item.get("api") if isinstance(item.get("api"), dict) else {}
        chat_ep = apis.get("chat-completions") if isinstance(apis.get("chat-completions"), dict) else None
        resp_ep = apis.get("responses") if isinstance(apis.get("responses"), dict) else None
        rec = item.get("recommended_api")
        if rec == "responses" and resp_ep is not None:
            chosen, protocol = resp_ep, "responses"
        elif rec == "chat-completions" and chat_ep is not None:
            chosen, protocol = chat_ep, "chat"
        elif resp_ep is not None and chat_ep is None:
            chosen, protocol = resp_ep, "responses"
        elif chat_ep is not None:
            chosen, protocol = chat_ep, "chat"
        else:
            continue
        raw_base = str(chosen.get("base_url") or base).strip().rstrip("/")
        if not raw_base.startswith("https://"):
            raw_base = base
        try:
            urls = dict(normalize_openai_base(raw_base.removesuffix("/responses")))
            urls = dict(urls, responsesUrl=urls["base"] + "/responses")
        except ProviderError:
            continue
        local = local_catalog.get(mid) if local_catalog is not None else None
        if not _local_allowed(mid, local):
            continue
        free = _local_is_free(local, item)
        caps = item.get("capabilities") if isinstance(item.get("capabilities"), dict) else {}
        tools_cap = caps.get("tools")
        tools = bool(tools_cap.get("supported", True)) if isinstance(tools_cap, dict) else True
        reason_cap = caps.get("reasoning")
        reasoning = bool(reason_cap.get("supported")) if isinstance(reason_cap, dict) else False
        inputs = modalities.get("input") if isinstance(modalities.get("input"), list) else []
        limit = item.get("limit") if isinstance(item.get("limit"), dict) else {}
        headers = {"x-opencode-org-id": org_id} if org_id else {}
        models.append({
            "id": mid,
            "name": str(item.get("name") or mid),
            "context": limit.get("context"),
            "maxOutput": limit.get("output"),
            "description": str(item.get("description") or "").strip(),
            "billing": "免费" if free else "OpenCode 计费",
            "tier": "free" if free else "",
            "free": free,
            "multiplier": 0 if free else None,
            "tools": tools,
            "images": any(isinstance(x, str) and x.startswith("image") for x in inputs),
            "reasoning": reasoning,
            "_base": urls["base"],
            "_urls": urls,
            "_protocol": protocol,
            "_headers": headers,
        })
    return models


def _option_provider(entry):
    """Only providers that speak the OpenAI wire protocol can be forwarded."""
    npm = str((entry or {}).get("npm") or "").strip().lower()
    if not npm:
        return True
    # @ai-sdk/openai and @ai-sdk/openai-compatible share the chat/completions wire format.
    return npm.endswith("openai") or npm.endswith("openai-compatible") or "/openai/" in npm


class OpenCodeProvider(OpenAICompatProvider):
    """Official OpenCode models plus OpenAI-compatible providers from opencode's config."""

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
    tagline = "读取 OpenCode 官方模型（含免费模型）与 opencode.json 自定义渠道"
    official_url = "https://opencode.ai/"
    billing_label = "OpenCode 计费"
    base_suffix = ""

    def __init__(self, store, settings):
        super().__init__(store, settings)
        self.state["searchAliases"] = ["open code", "sst opencode", "opencode.ai", "sst", "免费", "free"]
        self.state["supportsManual"] = True
        self.state["scanSupported"] = True
        self.state["productType"] = "cli"

    # ---------------- 配置解析 ----------------
    def _entries(self):
        path, data = find_config()
        tokens = _auth_tokens()
        entries = []
        providers = data.get("provider") if isinstance(data.get("provider"), dict) else {}
        for name, item in providers.items():
            if not isinstance(item, dict) or not isinstance(name, str):
                continue
            options = item.get("options") if isinstance(item.get("options"), dict) else {}
            if not _option_provider(item):
                continue
            base = str(options.get("baseURL") or options.get("baseUrl") or "").strip()
            if not base.startswith(("http://", "https://")):
                continue
            token = _expand_env_value(options.get("apiKey")) or tokens.get(name, "")
            headers = options.get("headers") if isinstance(options.get("headers"), dict) else {}
            clean_headers = {str(k): str(v) for k, v in headers.items() if isinstance(k, str) and isinstance(v, (str, int, float))}
            raw_models = item.get("models") if isinstance(item.get("models"), dict) else {}
            models = []
            for model_id, model in raw_models.items():
                if not isinstance(model_id, str) or not model_id:
                    continue
                model = model if isinstance(model, dict) else {}
                limit = model.get("limit") if isinstance(model.get("limit"), dict) else {}
                modalities = model.get("modalities") if isinstance(model.get("modalities"), dict) else {}
                inputs = modalities.get("input") if isinstance(modalities.get("input"), list) else []
                cost = model.get("cost") if isinstance(model.get("cost"), dict) else {}
                free = (_is_number_zero(cost.get("input")) and _is_number_zero(cost.get("output"))) if cost else False
                models.append({
                    "id": model_id,
                    "name": str(model.get("name") or model_id),
                    "context": limit.get("context"),
                    "maxOutput": limit.get("output"),
                    "description": str(model.get("description") or "").strip(),
                    "billing": "免费" if free else self.billing_label,
                    "tier": "free" if free else "",
                    "free": free,
                    "multiplier": 0 if free else None,
                    "tools": bool(model.get("tool_call", True)),
                    "images": any(x in ("image", "pdf") for x in inputs),
                    "reasoning": bool(model.get("reasoning")),
                })
            if models:
                entries.append({"name": name, "base": base, "token": token, "models": models, "headers": clean_headers})
        return path, entries

    def _official_entry(self):
        token, org_id, note, expired = _official_credential()
        if expired:
            return None, token, note
        if not token:
            return None, "", ""
        local_catalog = _local_service_catalog()
        try:
            models = _official_models(token, org_id, local_catalog)
        except ProviderError as exc:
            return None, token, exc.message
        if not models:
            return None, token, "OpenCode 官方渠道当前没有可用的聊天模型"
        entry = {"name": "opencode", "base": DEFAULT_OFFICIAL_BASE, "token": token,
                 "models": models, "official": True, "headers": models[0].get("_headers") or {}}
        return entry, token, note

    def scan(self):
        path, entries = self._entries()
        official, token, note = self._official_entry()
        all_entries = ([official] if official else []) + entries
        model_count = sum(len(item["models"]) for item in all_entries)
        free_count = sum(1 for item in all_entries for m in item["models"] if m.get("free"))
        found = bool(path or token)
        if official:
            detail = "已读取 OpenCode 官方模型（%d 个免费）及 %d 个配置渠道，共 %d 个模型。" % (
                sum(1 for m in official["models"] if m.get("free")), len(entries), model_count)
        elif token and note.startswith("OpenCode 登录已过期"):
            detail = note
        elif token:
            detail = "已找到 OpenCode 官方登录态，但官方模型列表暂未拉到，当前仅显示 %d 个配置渠道。" % len(entries)
        elif not found:
            detail = "未找到 OpenCode 登录态或 ~/.config/opencode/opencode.json；登录 opencode 后重新扫描。"
        elif not entries:
            detail = "已找到 opencode 配置，但其中没有可转发的 OpenAI 兼容 Provider，也未找到官方登录态。"
        else:
            detail = "已读取 %s 中的 %d 个自定义 Provider。" % (path.name if path else "", len(entries))
        return {"found": found, "appPath": str(path or ""), "authFile": str(path or ""),
                "authExists": bool(entries or official), "detail": detail, "region": self.region}

    # ---------------- 连接 ----------------
    def connect(self, mode="auto", manual=None):
        manual = manual or {}
        try:
            official, _, note = (self._official_entry() if mode != "manual" else (None, "", ""))
            path, custom_entries = (None, []) if (mode == "manual" and (manual.get("token") or manual.get("baseUrl"))) else self._entries()
            if mode == "manual" and (manual.get("token") or manual.get("baseUrl")):
                base = str(manual.get("baseUrl") or "").strip()
                token = str(manual.get("token") or "").strip()
                if not base:
                    raise ProviderError("请填写 API 地址。", code="bad_endpoint")
                models = [{"id": m, "name": m, "billing": self.billing_label}
                          for m in parse_model_ids(manual.get("modelIds"))]
                custom_entries = [{"name": "manual", "base": base, "token": token, "models": models, "headers": {}}]
                path = None
            entries = ([official] if official else []) + custom_entries
            if not entries:
                if note and note.startswith("OpenCode 登录已过期"):
                    return self.fail(note + "，或在「手动配置」里填写 API 地址与 Key。", code="token_expired")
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
                    m_urls = model.get("_urls") or urls
                    m_proto = model.get("_protocol") or protocol
                    extra_headers = dict(entry.get("headers") or {})
                    extra_headers.update(model.get("_headers") or {})
                    routes[public_id] = (model["id"], m_urls, entry["token"], m_proto, extra_headers)
                    clean_model = {k: v for k, v in model.items() if not k.startswith("_")}
                    merged.append(dict(clean_model, id=public_id))
            if not merged:
                return self.fail("opencode 配置里的 Provider 地址无效。", code="bad_endpoint")
            self.session = {"routes": routes}
            free_total = sum(1 for m in merged if m.get("free"))
            return self.set_state(
                status="connected", source="config", error="",
                account={"name": "OpenCode" + ("（含免费模型）" if official else " 配置"),
                         "uid": "", "detail": str(path or note or "手动配置")},
                plan=None, models=self.apply_model_flags(merged),
                meta={"appPath": str(path or ""), "authFile": str(path or ""),
                      "baseUrl": entries[0]["base"],
                      "note": "官方渠道与自定义渠道共 %d 个来源，其中免费模型 %d 个。" % (len(entries), free_total)},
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
        if len(route) == 5:
            upstream_id, urls, token, protocol, extra_headers = route
        else:
            upstream_id, urls, token, protocol = route
            extra_headers = {}
        headers = {"Accept": "text/event-stream", "Content-Type": "application/json"}
        headers.update(extra_headers or {})
        if token:
            headers["Authorization"] = "Bearer " + token
        yield from stream_compatible(payload, model, upstream_id, urls, headers, protocol)
