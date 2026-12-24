"""OpenAI 兼容 Provider 基类与常见国内外产品适配。

覆盖：OpenAI / Codex、Gemini CLI、Qwen Code、Kimi、智谱 GLM，以及本机 Ollama / LM Studio。
这些适配器只使用环境变量、本地配置文件中的 API Key 或本机免鉴权端点，不读取或复用订阅制客户端的 OAuth 令牌。
"""
from __future__ import annotations

import ipaddress
import os
import re
import time
import urllib.parse

from ..discovery import home_dir, read_json_file, read_text_file
from ..util import (ProviderError, describe_http_error, http_json, iter_sse, mask_text, new_id,
                    open_stream, parse_json_text)
from .base import Provider, parse_model_ids, sse_chunk

_ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def parse_env_text(text):
    """解析简单 .env 文本，返回键值字典。"""
    out = {}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not _ENV_KEY.match(key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].strip()
        out[key] = value
    return out


def read_env_file(path):
    return parse_env_text(read_text_file(path, 512 * 1024))


def env_first(environ, names):
    for name in names or ():
        value = environ.get(name) if hasattr(environ, "get") else None
        if isinstance(value, str) and value.strip():
            return value.strip(), name
    return "", ""


def normalize_openai_base(endpoint, default_suffix="/v1"):
    """把用户填写的地址规范成 OpenAI 兼容 Base URL，返回 origin/base/chatUrl/modelsUrl。"""
    if not isinstance(endpoint, str) or not endpoint.strip():
        raise ProviderError("请输入 API 地址。", code="bad_endpoint")
    value = endpoint.strip()
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ProviderError("API 地址格式无效。", code="bad_endpoint")
    if "://" not in value:
        value = "http://" + value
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
    if path.endswith("/chat/completions"):
        path = path[: -len("/chat/completions")]
    elif path.endswith("/models"):
        path = path[: -len("/models")]
    known_suffixes = (
        "/v1", "/v2", "/v3", "/v4", "/openai", "/v1beta", "/v1beta/openai",
        "/compatible-mode/v1", "/api/paas/v4", "/api/v3", "/api/v1",
    )
    if not path:
        path = default_suffix
    elif not any(path.endswith(suffix) for suffix in known_suffixes):
        path += default_suffix
    origin = "%s://%s" % (parsed.scheme.lower(), parsed.netloc)
    base = origin + path
    return {"origin": origin, "base": base, "chatUrl": base + "/chat/completions", "modelsUrl": base + "/models"}


def discover_env_or_config(environ, home, app_dirs, env_keys, base_keys,
                           config_keys=None, config_base_keys=None,
                           config_files=(".env",), settings_files=("settings.json",)):
    """按环境变量 → 配置目录 .env → JSON 配置的顺序查找 API Key 与 Base URL。"""
    environ = os.environ if environ is None else environ
    home = home or home_dir()
    token, key_name = env_first(environ, env_keys)
    base, _ = env_first(environ, base_keys)
    if token:
        return {
            "token": token, "keyName": key_name, "baseUrl": base, "source": "env", "authFile": "",
            "detail": "已从环境变量 %s 读取 API Key。" % key_name, "found": True,
        }
    keys = tuple(config_keys or env_keys)
    bases = tuple(config_base_keys or base_keys)
    found_dir = False
    for relative in app_dirs:
        folder = os.path.join(home, relative)
        if os.path.isdir(folder):
            found_dir = True
        for filename in config_files:
            path = os.path.join(folder, filename)
            values = read_env_file(path)
            if not values:
                continue
            found_base, _ = env_first(values, bases)
            if found_base and not base:
                base = found_base
            found_token, found_key_name = env_first(values, keys)
            if found_token:
                return {
                    "token": found_token, "keyName": found_key_name, "baseUrl": base, "source": "config",
                    "authFile": path, "detail": "已从 %s 读取 API Key。" % path, "found": True,
                }
        for filename in settings_files:
            path = os.path.join(folder, filename)
            doc = read_json_file(path)
            if not isinstance(doc, dict):
                continue
            blocks = []
            if isinstance(doc.get("env"), dict):
                blocks.append(doc["env"])
            blocks.append(doc)
            for block in blocks:
                found_base, _ = env_first(block, bases)
                if found_base and not base:
                    base = found_base
                found_token, found_key_name = env_first(block, keys)
                if found_token:
                    return {
                        "token": found_token, "keyName": found_key_name, "baseUrl": base, "source": "config",
                        "authFile": path, "detail": "已从 %s 读取 API Key。" % path, "found": True,
                    }
    return {"token": "", "keyName": "", "baseUrl": base, "source": "", "authFile": "", "detail": "", "found": found_dir}


class OpenAICompatProvider(Provider):
    integration = 'api'
    base_suffix = '/v1'
    family = "openai"
    region = "GLOBAL"
    order = 60
    experimental = False
    supports_tools = True
    default_base = ""
    env_keys = ()
    env_base_keys = ()
    requires_key = True
    default_models = ()
    billing_label = "服务商计费"
    models_timeout = 10
    local_hint = ""
    note = ""

    def _info(self, **values):
        info = {
            "token": "", "baseUrl": self.default_base, "source": "", "authFile": "",
            "detail": "", "found": False, "accountName": self.name + " API",
        }
        info.update(values)
        if not info.get("baseUrl"):
            info["baseUrl"] = self.default_base
        return info

    def discover(self, environ=None, home=None):
        environ = os.environ if environ is None else environ
        home = home or home_dir()
        info = discover_env_or_config(environ, home, (), self.env_keys, self.env_base_keys)
        if info.get("token"):
            info["accountName"] = self.name + " API"
            return self._info(**info)
        detail = "未检测到 %s。请设置环境变量 %s，或在“手动填写”中输入 API Key。" % (
            " / ".join(self.env_keys), self.env_keys[0] if self.env_keys else "API Key")
        return self._info(baseUrl=info.get("baseUrl"), found=bool(info.get("found")), detail=detail,
                          accountName=self.name + " API")

    def scan(self):
        info = self.discover()
        self._scan = info
        has_token = bool(info.get("token"))
        found = bool(info.get("found")) or has_token or not self.requires_key
        detail = info.get("detail") or ("已检测到可用凭据。" if has_token else "未检测到可用凭据，可手动填写 API Key。")
        return {
            "found": found, "appPath": "", "authFile": info.get("authFile") or "",
            "authExists": has_token or not self.requires_key, "detail": detail, "region": self.region,
        }

    def _auth_headers(self, token, accept="application/json"):
        headers = {"Accept": accept}
        if token:
            headers["Authorization"] = "Bearer " + token
        return headers

    def _parse_models(self, payload):
        items = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(items, list) and isinstance(payload, dict):
            items = payload.get("models")
        out = []
        for item in items if isinstance(items, list) else []:
            context = None
            tools, images, reasoning = True, False, False
            if isinstance(item, str):
                model_id, name = item.strip(), item.strip()
            elif isinstance(item, dict):
                model_id = str(item.get("id") or item.get("name") or item.get("model") or "").strip()
                name = str(item.get("display_name") or item.get("displayName") or item.get("name") or model_id)
                context = item.get("context_length") or item.get("context_window") or item.get("max_context_length")
                caps = item.get("capabilities")
                if isinstance(caps, dict):
                    tools = bool(caps.get("tools", item.get("tools", True)))
                    images = bool(caps.get("vision", item.get("vision", False)))
                    reasoning = bool(caps.get("reasoning", item.get("reasoning", False)))
                else:
                    tools = bool(item.get("tools", True))
                    images = bool(item.get("vision", False))
                    reasoning = bool(item.get("reasoning", False))
            else:
                continue
            if not model_id:
                continue
            out.append({
                "id": model_id, "name": name, "billing": self.billing_label,
                "description": str(item.get("description") or item.get("desc") or item.get("intro") or "").strip() if isinstance(item, dict) else "",
                "context": context if isinstance(context, int) else None,
                "tools": tools, "images": images, "reasoning": reasoning,
            })
        return out

    def _fallback_models(self, urls, token):
        return [{"id": model, "name": model, "billing": self.billing_label} for model in self.default_models]

    def _load_models(self, urls, token, manual_ids):
        ids = parse_model_ids(manual_ids)
        if ids:
            raw = [{"id": model, "name": model, "billing": self.billing_label} for model in ids]
        else:
            status, payload = http_json("GET", urls["modelsUrl"], headers=self._auth_headers(token),
                                        timeout=self.models_timeout)
            if status == 200:
                raw = self._parse_models(payload)
            elif status in (401, 403):
                raise ProviderError(describe_http_error(status, payload, self.name), code="models_http_%s" % status)
            elif status in (404, 405):
                raw = self._fallback_models(urls, token)
                if not raw:
                    raise ProviderError("%s 不支持 /models 接口，请在“模型 ID”中手动填写至少一个模型。" % self.name,
                                        code="models_unsupported")
            else:
                raise ProviderError(describe_http_error(status, payload, self.name), code="models_http_%s" % status)
        if not raw:
            raise ProviderError("%s 没有返回可用模型，请检查账号权限或手动填写模型 ID。" % self.name, code="no_models")
        return self.apply_model_flags(raw)

    def connect(self, mode="auto", manual=None):
        manual = manual or {}
        cfg = self.config()
        saved = self.store.get_secrets(self.key)
        try:
            if mode == "manual":
                token = str(manual.get("token") or "").strip() or saved.get("apiKey", "")
                base = str(manual.get("baseUrl") or cfg.get("baseUrl") or self.default_base).strip()
                raw_ids = manual.get("modelIds")
                if raw_ids is None:
                    model_ids = parse_model_ids(cfg.get("manualModels") or [])
                else:
                    model_ids = parse_model_ids(raw_ids)
                source = "manual"
                if not base:
                    raise ProviderError("请填写 API 地址。", code="bad_endpoint")
                if self.requires_key and not token:
                    raise ProviderError("请填写 API Key。", code="manual_token_required")
                account_name = self.name + " API"
                detail = "手动配置"
                auth_file = ""
            else:
                info = self.discover()
                token = info.get("token") or ""
                base = info.get("baseUrl") or self.default_base
                auth_file = info.get("authFile") or ""
                source = info.get("source") or "local"
                account_name = info.get("accountName") or self.name
                detail = info.get("detail") or ""
                if self.requires_key and not token:
                    raise ProviderError(detail or "未找到 %s 的 API Key，请手动填写。" % self.name, code="auth_not_found")
                model_ids = parse_model_ids(cfg.get("manualModels") or [])
            urls = normalize_openai_base(base, self.base_suffix)
            models = self._load_models(urls, token, model_ids)
            if mode == "manual":
                if manual.get("token"):
                    self.store.set_secrets(self.key, {"apiKey": token})
                if manual.get("baseUrl") or manual.get("modelIds") is not None:
                    cfg["baseUrl"] = base
                    if manual.get("modelIds") is not None:
                        cfg["manualModels"] = model_ids
                    self.save_config()
            self.session = {"token": token, "urls": urls, "base": urls["base"]}
            note = self.note or ("本地模型，不消耗云端积分。" if not self.requires_key else "套餐与余额请在服务商控制台查看。")
            return self.set_state(
                status="connected", source=source, error="",
                account={"name": account_name, "uid": "", "detail": detail or self.region_label},
                plan=None, models=models,
                meta={"appPath": "", "authFile": auth_file, "baseUrl": urls["base"], "note": note},
            )
        except ProviderError as exc:
            if exc.code == "network_error" and self.local_hint:
                return self.fail(self.local_hint, exc.code)
            return self.fail(exc.message, exc.code)
        except Exception as exc:
            return self.fail("连接 %s 失败：%s" % (self.name, mask_text(exc, 200)))

    def refresh(self):
        if not self.session:
            return self.connect("auto")
        try:
            cfg = self.config()
            models = self._load_models(self.session["urls"], self.session["token"],
                                       parse_model_ids(cfg.get("manualModels") or []))
            return self.set_state(status="connected", error="", models=models)
        except ProviderError as exc:
            return self.fail(exc.message, exc.code)

    def stream_chat(self, payload, model):
        if not self.session:
            raise ProviderError("%s 尚未连接。" % self.name, code="not_connected", status=503)
        body = dict(payload)
        body["model"] = model
        body["stream"] = True
        headers = self._auth_headers(self.session["token"], "text/event-stream")
        headers["Content-Type"] = "application/json"
        with open_stream("POST", self.session["urls"]["chatUrl"], headers=headers, body=body, timeout=300) as (status, resp_headers, resp):
            ctype = ""
            for key, value in resp_headers.items():
                if key.lower() == "content-type":
                    ctype = value.lower()
            if "text/event-stream" not in ctype:
                raw = resp.read(524288).decode("utf-8", "replace")
                parsed = parse_json_text(raw)
                if isinstance(parsed, dict) and parsed.get("choices"):
                    created, cid = int(time.time()), new_id("chatcmpl-")
                    for choice in parsed.get("choices") or []:
                        message = choice.get("message") or {}
                        delta = {"role": "assistant", "content": message.get("content")}
                        if message.get("reasoning_content"):
                            delta["reasoning_content"] = message["reasoning_content"]
                        if message.get("tool_calls"):
                            delta["tool_calls"] = [dict(call, index=i) for i, call in enumerate(message["tool_calls"])]
                        yield sse_chunk(cid, model, created, delta=delta, finish_reason=choice.get("finish_reason"))
                    if parsed.get("usage"):
                        yield sse_chunk(cid, model, created, choices=[], usage=parsed["usage"])
                    return
                raise ProviderError(describe_http_error(status, parsed or raw, self.name), code="upstream_error", status=502)
            for event, data in iter_sse(resp):
                if not data or data.strip() == "[DONE]":
                    continue
                chunk = parse_json_text(data)
                if not isinstance(chunk, dict):
                    continue
                if chunk.get("error"):
                    err = chunk["error"]
                    message = err.get("message") if isinstance(err, dict) else str(err)
                    raise ProviderError("%s 模型报错：%s" % (self.name, mask_text(message, 200)),
                                        code="upstream_error", status=502)
                chunk["model"] = model
                yield chunk


class OpenAIProvider(OpenAICompatProvider):
    key = "openai"
    family = "openai"
    name = "OpenAI / Codex"
    region = "GLOBAL"
    region_label = "国际版"
    glyph = "AI"
    tagline = "OPENAI_API_KEY · Codex CLI 本地配置"
    order = 50
    default_base = "https://api.openai.com/v1"
    env_keys = ("OPENAI_API_KEY",)
    env_base_keys = ("OPENAI_BASE_URL", "OPENAI_API_BASE")

    def discover(self, environ=None, home=None):
        environ = os.environ if environ is None else environ
        home = home or home_dir()
        token, key_name = env_first(environ, self.env_keys)
        base, _ = env_first(environ, self.env_base_keys)
        auth_file = ""
        found = bool(token)
        detail = ""
        source = "env" if token else ""
        if token:
            detail = "已从环境变量 %s 读取 API Key。" % key_name
        else:
            codex_home = environ.get("CODEX_HOME") or os.path.join(home, ".codex")
            auth_file = os.path.join(codex_home, "auth.json")
            doc = read_json_file(auth_file)
            if isinstance(doc, dict):
                found = True
                value = doc.get("OPENAI_API_KEY")
                if isinstance(value, str) and value.strip():
                    token = value.strip()
                    source = "config"
                    detail = "已从 Codex 本地配置 %s 读取 API Key。" % auth_file
                elif doc.get("tokens"):
                    detail = "检测到 Codex 登录令牌，但该适配器仅支持 OpenAI API Key（不调用 ChatGPT 订阅令牌）。请设置 OPENAI_API_KEY 或手动填写。"
                else:
                    detail = "找到 Codex 配置，但其中没有可用的 OpenAI API Key。"
            elif os.path.isdir(codex_home):
                found = True
                detail = "找到 Codex 配置目录，但没有 auth.json；请设置 OPENAI_API_KEY 或手动填写。"
            else:
                detail = "未检测到 OPENAI_API_KEY 或 Codex 配置。请设置环境变量，或在“手动填写”中输入 API Key。"
        return self._info(token=token, baseUrl=base or self.default_base, source=source, authFile=auth_file,
                          detail=detail, found=found, accountName="OpenAI API")


class GeminiProvider(OpenAICompatProvider):
    key = "gemini"
    family = "google"
    name = "Gemini CLI"
    region = "GLOBAL"
    region_label = "国际版"
    glyph = "G"
    tagline = "GEMINI_API_KEY · Google AI Studio"
    order = 52
    default_base = "https://generativelanguage.googleapis.com/v1beta/openai"
    env_keys = ("GEMINI_API_KEY", "GOOGLE_API_KEY")
    env_base_keys = ("GEMINI_BASE_URL", "GOOGLE_GEMINI_BASE_URL")
    default_models = ("gemini-2.5-flash", "gemini-2.5-pro")
    billing_label = "Google AI 计费"

    def discover(self, environ=None, home=None):
        environ = os.environ if environ is None else environ
        home = home or home_dir()
        info = discover_env_or_config(environ, home, (".gemini",), self.env_keys, self.env_base_keys)
        if info.get("token"):
            return self._info(**info, accountName="Gemini API")
        return self._info(
            baseUrl=info.get("baseUrl") or self.default_base, found=bool(info.get("found")),
            detail="未检测到 GEMINI_API_KEY / GOOGLE_API_KEY。可设置环境变量，或在 ~/.gemini/.env 中配置，或手动填写。",
            accountName="Gemini API",
        )


class QwenProvider(OpenAICompatProvider):
    key = "qwen"
    family = "qwen"
    name = "Qwen Code / 通义千问"
    region = "CN"
    region_label = "国内版"
    glyph = "Q"
    tagline = "DASHSCOPE_API_KEY · 阿里云百炼兼容接口"
    order = 53
    default_base = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    env_keys = ("DASHSCOPE_API_KEY", "QWEN_API_KEY")
    env_base_keys = ("DASHSCOPE_BASE_URL", "QWEN_BASE_URL")
    default_models = ("qwen-max", "qwen-plus", "qwen-turbo")
    billing_label = "阿里云百炼计费"

    def discover(self, environ=None, home=None):
        environ = os.environ if environ is None else environ
        home = home or home_dir()
        info = discover_env_or_config(
            environ, home, (".qwen",), self.env_keys, self.env_base_keys,
            config_keys=("DASHSCOPE_API_KEY", "QWEN_API_KEY", "OPENAI_API_KEY"),
            config_base_keys=("OPENAI_BASE_URL", "DASHSCOPE_BASE_URL", "QWEN_BASE_URL"),
        )
        if info.get("token"):
            return self._info(**info, accountName="通义千问 / DashScope")
        return self._info(
            baseUrl=info.get("baseUrl") or self.default_base, found=bool(info.get("found")),
            detail="未检测到 DASHSCOPE_API_KEY / QWEN_API_KEY。可设置环境变量、~/.qwen/.env，或手动填写。",
            accountName="通义千问 / DashScope",
        )


class KimiProvider(OpenAICompatProvider):
    key = "kimi"
    family = "moonshot"
    name = "Kimi / Moonshot"
    region = "CN"
    region_label = "国内版"
    glyph = "K"
    tagline = "MOONSHOT_API_KEY · Kimi 开放平台"
    order = 54
    default_base = "https://api.moonshot.cn/v1"
    env_keys = ("MOONSHOT_API_KEY", "KIMI_API_KEY")
    env_base_keys = ("MOONSHOT_BASE_URL", "KIMI_BASE_URL")
    billing_label = "Moonshot 计费"

    def discover(self, environ=None, home=None):
        environ = os.environ if environ is None else environ
        home = home or home_dir()
        info = discover_env_or_config(
            environ, home, (".kimi", ".moonshot"), self.env_keys, self.env_base_keys,
            config_keys=("MOONSHOT_API_KEY", "KIMI_API_KEY", "OPENAI_API_KEY"),
            config_base_keys=("OPENAI_BASE_URL", "MOONSHOT_BASE_URL", "KIMI_BASE_URL"),
        )
        if info.get("token"):
            return self._info(**info, accountName="Kimi / Moonshot")
        return self._info(
            baseUrl=info.get("baseUrl") or self.default_base, found=bool(info.get("found")),
            detail="未检测到 MOONSHOT_API_KEY / KIMI_API_KEY。可设置环境变量、~/.kimi/.env，或手动填写。",
            accountName="Kimi / Moonshot",
        )


class ZhipuProvider(OpenAICompatProvider):
    key = "zhipu"
    family = "zhipu"
    name = "智谱 GLM"
    region = "CN"
    region_label = "国内版"
    glyph = "Z"
    tagline = "ZHIPUAI_API_KEY · 智谱开放平台"
    order = 55
    default_base = "https://open.bigmodel.cn/api/paas/v4"
    env_keys = ("ZHIPUAI_API_KEY", "ZHIPU_API_KEY", "GLM_API_KEY")
    env_base_keys = ("ZHIPU_BASE_URL", "GLM_BASE_URL")
    default_models = ("glm-4-plus", "glm-4-flash")
    billing_label = "智谱计费"

    def discover(self, environ=None, home=None):
        environ = os.environ if environ is None else environ
        home = home or home_dir()
        info = discover_env_or_config(environ, home, (".zhipu",), self.env_keys, self.env_base_keys)
        if info.get("token"):
            return self._info(**info, accountName="智谱 GLM")
        return self._info(
            baseUrl=info.get("baseUrl") or self.default_base, found=bool(info.get("found")),
            detail="未检测到 ZHIPUAI_API_KEY / ZHIPU_API_KEY / GLM_API_KEY。可设置环境变量、~/.zhipu/.env，或手动填写。",
            accountName="智谱 GLM",
        )


class OllamaProvider(OpenAICompatProvider):
    key = "ollama"
    family = "local"
    name = "Ollama"
    region = "LOCAL"
    region_label = "本机"
    glyph = "OL"
    tagline = "本机 Ollama · 默认 127.0.0.1:11434"
    order = 60
    requires_key = False
    default_base = "http://127.0.0.1:11434/v1"
    env_keys = ()
    env_base_keys = ("OLLAMA_HOST", "OLLAMA_BASE_URL")
    models_timeout = 2
    billing_label = "本地模型"
    local_hint = "无法连接到本机 Ollama。请先启动 Ollama（默认 127.0.0.1:11434），或手动填写其他本机地址。"
    note = "本地模型，不消耗云端积分；工具调用与视觉能力取决于具体模型。"

    def discover(self, environ=None, home=None):
        environ = os.environ if environ is None else environ
        base, _ = env_first(environ, self.env_base_keys)
        if base and "://" not in base:
            base = "http://" + base
        return self._info(baseUrl=base or self.default_base, source="local", found=True,
                          detail="默认连接本机 Ollama（127.0.0.1:11434）。", accountName="Ollama 本机")

    def _fallback_models(self, urls, token):
        # Ollama 旧版本 /v1/models 不可用时回退到原生 /api/tags。
        status, payload = http_json("GET", urls["origin"] + "/api/tags", headers={"Accept": "application/json"}, timeout=self.models_timeout)
        if status != 200 or not isinstance(payload, dict):
            raise ProviderError("Ollama 未返回模型列表，请确认已拉取模型（ollama pull）。", code="no_models")
        out = []
        for item in payload.get("models") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or item.get("model") or "").strip()
            if not name:
                continue
            details = item.get("details") if isinstance(item.get("details"), dict) else {}
            out.append({"id": name, "name": name, "billing": self.billing_label,
                        "note": details.get("parameter_size") or ""})
        return out


class LMStudioProvider(OpenAICompatProvider):
    key = "lmstudio"
    family = "local"
    name = "LM Studio"
    region = "LOCAL"
    region_label = "本机"
    glyph = "LM"
    tagline = "本机 LM Studio · 默认 127.0.0.1:1234"
    order = 61
    requires_key = False
    default_base = "http://127.0.0.1:1234/v1"
    env_keys = ()
    env_base_keys = ("LMSTUDIO_HOST", "LMSTUDIO_BASE_URL")
    models_timeout = 2
    billing_label = "本地模型"
    local_hint = "无法连接到本机 LM Studio。请先在 LM Studio 中启动 Local Server（默认 127.0.0.1:1234）。"
    note = "本地模型，不消耗云端积分；请先在 LM Studio 中加载模型并启动 Local Server。"

    def discover(self, environ=None, home=None):
        environ = os.environ if environ is None else environ
        base, _ = env_first(environ, self.env_base_keys)
        if base and "://" not in base:
            base = "http://" + base
        return self._info(baseUrl=base or self.default_base, source="local", found=True,
                          detail="默认连接本机 LM Studio（127.0.0.1:1234）。", accountName="LM Studio 本机")
