"""Anthropic / Claude Code 适配器（Anthropic Messages API）。

只使用 API Key / Auth Token，不读取 Claude 订阅 OAuth 令牌。
内部把 OpenAI Chat Completions 请求转换为 Anthropic Messages，并把 Anthropic SSE 转回 OpenAI chunk。
"""
from __future__ import annotations

import ipaddress
import json
import os
import time
import urllib.parse

from ..discovery import home_dir
from ..util import (ProviderError, describe_http_error, iter_sse, mask_text, new_id, open_stream,
                    parse_json_text)
from .base import Provider, parse_model_ids, sse_chunk
from .openai_compat import discover_env_or_config, env_first

DEFAULT_BASE = "https://api.anthropic.com"
DEFAULT_VERSION = "2023-06-01"


def normalize_anthropic_base(endpoint):
    if not isinstance(endpoint, str) or not endpoint.strip():
        raise ProviderError("请输入 API 地址。", code="bad_endpoint")
    value = endpoint.strip()
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ProviderError("API 地址格式无效。", code="bad_endpoint")
    if "://" not in value:
        value = "https://" + value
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
    if path.endswith("/v1/messages"):
        path = path[: -len("/messages")]
    elif path.endswith("/messages"):
        path = path[: -len("/messages")]
    if not path:
        path = "/v1"
    elif not path.endswith("/v1"):
        path += "/v1"
    origin = "%s://%s" % (parsed.scheme.lower(), parsed.netloc)
    base = origin + path
    return {"origin": origin, "base": base, "messagesUrl": base + "/messages", "modelsUrl": base + "/models"}


def _text_from_content(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(p.get("text", "")) for p in content if isinstance(p, dict) and p.get("type") in ("text", "input_text"))
    if content is None:
        return ""
    return str(content)


def _image_block(url):
    if not isinstance(url, str) or not url.strip():
        return None
    if url.startswith("data:"):
        try:
            header, data = url.split(",", 1)
            media_type = header[5:].split(";", 1)[0] or "image/png"
            if ";base64" not in header:
                return None
            return {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": data}}
        except ValueError:
            return None
    if url.startswith("http://") or url.startswith("https://"):
        return {"type": "image", "source": {"type": "url", "url": url}}
    return None


def _tool_arguments(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {"_raw": value}
        except ValueError:
            return {"_raw": value}
    return {}


def openai_to_anthropic(payload, model=None):
    """OpenAI Chat Completions 请求 → Anthropic Messages 请求。"""
    if not isinstance(payload, dict):
        raise ProviderError("请求体必须是 JSON 对象。", code="bad_request", status=400)
    messages = []
    system_parts = []

    def add(role, blocks):
        if not blocks:
            return
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"].extend(blocks)
        else:
            messages.append({"role": role, "content": list(blocks)})

    for message in payload.get("messages") or []:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        content = message.get("content")
        if role in ("system", "developer"):
            text = _text_from_content(content)
            if text:
                system_parts.append(text)
            continue
        if role == "assistant":
            blocks = []
            text = _text_from_content(content)
            if text:
                blocks.append({"type": "text", "text": text})
            for call in message.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                function = call.get("function") or {}
                name = function.get("name") or call.get("name") or ""
                if not name:
                    continue
                blocks.append({
                    "type": "tool_use", "id": call.get("id") or new_id("toolu_"), "name": name,
                    "input": _tool_arguments(function.get("arguments")),
                })
            add("assistant", blocks)
            continue
        if role == "tool":
            tool_id = message.get("tool_call_id") or ""
            result_text = _text_from_content(content)
            add("user", [{"type": "tool_result", "tool_use_id": tool_id, "content": result_text}])
            continue
        # user
        blocks = []
        if isinstance(content, str):
            blocks.append({"type": "text", "text": content})
        elif isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                kind = part.get("type")
                if kind in ("text", "input_text"):
                    blocks.append({"type": "text", "text": str(part.get("text", ""))})
                elif kind in ("image_url", "input_image"):
                    image = part.get("image_url")
                    url = image.get("url") if isinstance(image, dict) else image
                    block = _image_block(url)
                    if block:
                        blocks.append(block)
        add("user", blocks)

    out = {
        "model": model or payload.get("model") or "",
        "max_tokens": int(payload.get("max_tokens") or payload.get("max_completion_tokens") or 4096),
        "messages": messages,
        "stream": True,
    }
    if system_parts:
        out["system"] = "\n\n".join(system_parts)
    for key in ("temperature", "top_p"):
        if payload.get(key) is not None:
            out[key] = payload[key]
    if payload.get("stop") is not None:
        stop = payload["stop"]
        out["stop_sequences"] = [stop] if isinstance(stop, str) else list(stop)
    tools = []
    for tool in payload.get("tools") or []:
        if not isinstance(tool, dict):
            continue
        function = tool.get("function") if isinstance(tool.get("function"), dict) else tool
        name = function.get("name")
        if not name:
            continue
        tools.append({
            "name": name,
            "description": function.get("description") or "",
            "input_schema": function.get("parameters") or {"type": "object", "properties": {}},
        })
    if tools:
        out["tools"] = tools
        choice = payload.get("tool_choice")
        if choice == "auto":
            out["tool_choice"] = {"type": "auto"}
        elif choice == "required":
            out["tool_choice"] = {"type": "any"}
        elif choice == "none":
            out["tool_choice"] = {"type": "none"}
        elif isinstance(choice, dict):
            name = (choice.get("function") or {}).get("name") if isinstance(choice.get("function"), dict) else None
            if name:
                out["tool_choice"] = {"type": "tool", "name": name}
    return out


def _anthropic_headers(token, auth_style="x-api-key", accept="application/json"):
    headers = {"anthropic-version": DEFAULT_VERSION, "Accept": accept}
    if auth_style == "bearer":
        headers["Authorization"] = "Bearer " + token
    else:
        headers["x-api-key"] = token
    return headers


def _stop_reason(value):
    return {
        "end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length",
        "tool_use": "tool_calls", "pause_turn": "stop", "refusal": "content_filter",
    }.get(value, "stop")


def iter_anthropic_chunks(events, model):
    """Anthropic SSE 事件 → OpenAI chat.completion.chunk。events 产出 (event, data_str_or_dict)。"""
    cid = new_id("chatcmpl-")
    created = int(time.time())
    started = False
    tool_indexes = {}
    next_tool = 0
    finish_reason = None
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    finished = False

    def role_chunk():
        return sse_chunk(cid, model, created, delta={"role": "assistant"})

    for event, raw in events:
        data = raw if isinstance(raw, dict) else parse_json_text(raw)
        if not isinstance(data, dict):
            continue
        kind = data.get("type") or event
        if kind == "message_start":
            message = data.get("message") or {}
            input_tokens = (message.get("usage") or {}).get("input_tokens", 0) or 0
            usage["prompt_tokens"] = input_tokens
            usage["total_tokens"] = input_tokens + usage["completion_tokens"]
            if not started:
                started = True
                yield role_chunk()
        elif kind == "content_block_start":
            block = data.get("content_block") or {}
            index = data.get("index", 0)
            if block.get("type") == "tool_use":
                openai_index = next_tool
                next_tool += 1
                tool_indexes[index] = openai_index
                if not started:
                    started = True
                    yield role_chunk()
                yield sse_chunk(cid, model, created, delta={"tool_calls": [{
                    "index": openai_index, "id": block.get("id") or new_id("call_"), "type": "function",
                    "function": {"name": block.get("name") or "", "arguments": ""},
                }]})
            elif block.get("type") == "text" and block.get("text"):
                if not started:
                    started = True
                    yield role_chunk()
                yield sse_chunk(cid, model, created, delta={"content": block["text"]})
        elif kind == "content_block_delta":
            delta = data.get("delta") or {}
            dtype = delta.get("type")
            if dtype == "text_delta":
                text = delta.get("text") or ""
                if text:
                    if not started:
                        started = True
                        yield role_chunk()
                    yield sse_chunk(cid, model, created, delta={"content": text})
            elif dtype == "thinking_delta":
                thinking = delta.get("thinking") or ""
                if thinking:
                    if not started:
                        started = True
                        yield role_chunk()
                    yield sse_chunk(cid, model, created, delta={"reasoning_content": thinking})
            elif dtype == "input_json_delta":
                partial = delta.get("partial_json") or ""
                if partial:
                    index = tool_indexes.get(data.get("index", 0), 0)
                    yield sse_chunk(cid, model, created, delta={"tool_calls": [{
                        "index": index, "function": {"arguments": partial},
                    }]})
        elif kind == "message_delta":
            delta = data.get("delta") or {}
            if delta.get("stop_reason"):
                finish_reason = _stop_reason(delta.get("stop_reason"))
            out_tokens = (data.get("usage") or {}).get("output_tokens")
            if out_tokens is not None:
                usage["completion_tokens"] = out_tokens or 0
                usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
        elif kind == "message_stop":
            if not finished:
                finished = True
                if not started:
                    started = True
                    yield role_chunk()
                yield sse_chunk(cid, model, created, delta={}, finish_reason=finish_reason or "stop", usage=usage)
        elif kind == "error":
            err = data.get("error") or {}
            message = err.get("message") if isinstance(err, dict) else str(err)
            raise ProviderError("Anthropic 流式报错：%s" % mask_text(message or "未知错误", 200),
                                code="upstream_error", status=502)
    if not finished:
        if not started:
            yield role_chunk()
        yield sse_chunk(cid, model, created, delta={}, finish_reason=finish_reason or "stop", usage=usage)


def anthropic_message_to_chunks(message, model):
    """非流式 Anthropic message → OpenAI chunks 列表。"""
    cid = new_id("chatcmpl-")
    created = int(time.time())
    chunks = [sse_chunk(cid, model, created, delta={"role": "assistant"})]
    tool_index = 0
    for block in message.get("content") or []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text" and block.get("text"):
            chunks.append(sse_chunk(cid, model, created, delta={"content": block["text"]}))
        elif block.get("type") == "thinking" and block.get("thinking"):
            chunks.append(sse_chunk(cid, model, created, delta={"reasoning_content": block["thinking"]}))
        elif block.get("type") == "tool_use":
            chunks.append(sse_chunk(cid, model, created, delta={"tool_calls": [{
                "index": tool_index, "id": block.get("id") or new_id("call_"), "type": "function",
                "function": {"name": block.get("name") or "", "arguments": json.dumps(block.get("input") or {}, ensure_ascii=False)},
            }]}))
            tool_index += 1
    usage = message.get("usage") or {}
    prompt = usage.get("input_tokens", 0) or 0
    completion = usage.get("output_tokens", 0) or 0
    chunks.append(sse_chunk(cid, model, created, delta={}, finish_reason=_stop_reason(message.get("stop_reason")),
                            usage={"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion}))
    return chunks


class AnthropicProvider(Provider):
    integration = 'api'
    key = "anthropic"
    family = "anthropic"
    name = "Anthropic / Claude Code"
    region = "GLOBAL"
    region_label = "国际版"
    glyph = "A"
    tagline = "ANTHROPIC_API_KEY · Claude Code 本地配置"
    order = 51
    experimental = False
    supports_tools = True
    default_base = DEFAULT_BASE

    def __init__(self, store, settings):
        super().__init__(store, settings)
        self._scan = None

    def _info(self, **values):
        info = {"token": "", "baseUrl": self.default_base, "source": "", "authFile": "", "detail": "",
                "found": False, "authStyle": "x-api-key"}
        info.update(values)
        if not info.get("baseUrl"):
            info["baseUrl"] = self.default_base
        return info

    def discover(self, environ=None, home=None):
        environ = os.environ if environ is None else environ
        home = home or home_dir()
        env_keys = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
        base_keys = ("ANTHROPIC_BASE_URL",)
        info = discover_env_or_config(environ, home, (".claude",), env_keys, base_keys,
                                      config_keys=env_keys, config_base_keys=base_keys)
        token = info.get("token") or ""
        if token:
            key_name = info.get("keyName") or ""
            style = "bearer" if key_name == "ANTHROPIC_AUTH_TOKEN" else "x-api-key"
            return self._info(**info, authStyle=style)
        base, _ = env_first(environ, base_keys)
        return self._info(
            baseUrl=info.get("baseUrl") or base or self.default_base, found=bool(info.get("found")),
            detail="未检测到 ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN。该适配器仅支持 API Key，不读取 Claude 订阅 OAuth 令牌。",
        )

    def scan(self):
        info = self.discover()
        self._scan = info
        has_token = bool(info.get("token"))
        return {
            "found": bool(info.get("found")) or has_token, "appPath": "",
            "authFile": info.get("authFile") or "", "authExists": has_token,
            "detail": info.get("detail") or ("已检测到 Anthropic 凭据。" if has_token else "未检测到 API Key，可手动填写。"),
            "region": self.region,
        }

    @staticmethod
    def _headers(token, auth_style="x-api-key", accept="application/json"):
        return _anthropic_headers(token, auth_style, accept)

    def _parse_models(self, payload):
        items = payload.get("data") if isinstance(payload, dict) else None
        out = []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            model_id = str(item.get("id") or "").strip()
            if not model_id:
                continue
            out.append({
                "id": model_id, "name": str(item.get("display_name") or model_id),
                "description": str(item.get("description") or item.get("desc") or "").strip(),
                "billing": "Anthropic 计费", "tools": True, "images": True, "reasoning": False,
            })
        return out

    def _load_models(self, urls, token, auth_style, manual_ids):
        ids = parse_model_ids(manual_ids)
        if ids:
            return self.apply_model_flags([{"id": m, "name": m, "billing": "Anthropic 计费", "tools": True, "images": True} for m in ids])
        from ..util import http_json
        status, payload = http_json("GET", urls["modelsUrl"], headers=self._headers(token, auth_style), timeout=15)
        if status == 200:
            raw = self._parse_models(payload)
        elif status in (401, 403):
            raise ProviderError(describe_http_error(status, payload, self.name), code="models_http_%s" % status)
        elif status in (404, 405):
            raise ProviderError("Anthropic 兼容接口不支持 /models，请在“模型 ID”中手动填写至少一个模型。", code="models_unsupported")
        else:
            raise ProviderError(describe_http_error(status, payload, self.name), code="models_http_%s" % status)
        if not raw:
            raise ProviderError("Anthropic 没有返回可用模型，请手动填写模型 ID。", code="no_models")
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
                model_ids = parse_model_ids(cfg.get("manualModels") or []) if raw_ids is None else parse_model_ids(raw_ids)
                if not base:
                    raise ProviderError("请填写 API 地址。", code="bad_endpoint")
                if not token:
                    raise ProviderError("请填写 Anthropic API Key。", code="manual_token_required")
                auth_style = "x-api-key"
                source, auth_file, detail = "manual", "", "手动配置"
            else:
                info = self.discover()
                token = info.get("token") or ""
                base = info.get("baseUrl") or self.default_base
                auth_style = info.get("authStyle") or "x-api-key"
                source = info.get("source") or "config"
                auth_file = info.get("authFile") or ""
                detail = info.get("detail") or ""
                if not token:
                    raise ProviderError(detail or "未找到 Anthropic API Key，请手动填写。", code="auth_not_found")
                model_ids = parse_model_ids(cfg.get("manualModels") or [])
            urls = normalize_anthropic_base(base)
            models = self._load_models(urls, token, auth_style, model_ids)
            if mode == "manual":
                if manual.get("token"):
                    self.store.set_secrets(self.key, {"apiKey": token})
                if manual.get("baseUrl") or manual.get("modelIds") is not None:
                    cfg["baseUrl"] = base
                    if manual.get("modelIds") is not None:
                        cfg["manualModels"] = model_ids
                    self.save_config()
            self.session = {"token": token, "authStyle": auth_style, "urls": urls, "base": urls["base"]}
            return self.set_state(
                status="connected", source=source, error="",
                account={"name": "Anthropic API Key", "uid": "", "detail": detail or self.region_label},
                plan=None, models=models,
                meta={"appPath": "", "authFile": auth_file, "baseUrl": urls["base"],
                      "note": "套餐与余额请在 Anthropic Console 查看；Claude 订阅 OAuth 令牌不支持。"},
            )
        except ProviderError as exc:
            return self.fail(exc.message, exc.code)
        except Exception as exc:
            return self.fail("连接 Anthropic 失败：%s" % mask_text(exc, 200))

    def refresh(self):
        if not self.session:
            return self.connect("auto")
        try:
            cfg = self.config()
            models = self._load_models(self.session["urls"], self.session["token"], self.session["authStyle"],
                                       parse_model_ids(cfg.get("manualModels") or []))
            return self.set_state(status="connected", error="", models=models)
        except ProviderError as exc:
            return self.fail(exc.message, exc.code)

    def stream_chat(self, payload, model):
        if not self.session:
            raise ProviderError("Anthropic 尚未连接。", code="not_connected", status=503)
        body = openai_to_anthropic(payload, model)
        headers = self._headers(self.session["token"], self.session["authStyle"], "text/event-stream")
        headers["Content-Type"] = "application/json"
        with open_stream("POST", self.session["urls"]["messagesUrl"], headers=headers, body=body, timeout=300) as (status, resp_headers, resp):
            ctype = ""
            for key, value in resp_headers.items():
                if key.lower() == "content-type":
                    ctype = value.lower()
            if "text/event-stream" not in ctype:
                raw = resp.read(524288).decode("utf-8", "replace")
                parsed = parse_json_text(raw)
                if isinstance(parsed, dict) and parsed.get("content"):
                    for chunk in anthropic_message_to_chunks(parsed, model):
                        yield chunk
                    return
                raise ProviderError(describe_http_error(status, parsed or raw, self.name), code="upstream_error", status=502)
            for chunk in iter_anthropic_chunks(iter_sse(resp), model):
                yield chunk
