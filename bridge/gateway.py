"""统一模型网关：OpenAI Chat Completions / Responses / Anthropic Messages。

只做协议转换与路由，不直接监听端口（由 bridge.server 调用）。
"""
from __future__ import annotations

import copy
import hashlib
import json
import time
import uuid
from collections import OrderedDict

from .util import ProviderError

MAX_BODY_BYTES = 16 * 1024 * 1024


class GatewayError(Exception):
    def __init__(self, message, code="invalid_request_error", status=400):
        super().__init__(message)
        self.message, self.code, self.status = message, code, status


def _identifier(prefix):
    return prefix + uuid.uuid4().hex


def _as_text(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


# ====================================================================== Responses 协议转换

def _wire_name(name, namespace=None):
    if not namespace:
        return name
    full = namespace.replace(".", "__") + "__" + name
    if len(full) > 64:
        return full[:45] + "_" + hashlib.sha256(full.encode()).hexdigest()[:16]
    return full


def _tool_identities(tools, namespace=None):
    identities = {}
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        if tool.get("type") == "namespace":
            child_namespace = ((namespace + ".") if namespace else "") + str(tool.get("name", ""))
            identities.update(_tool_identities(tool.get("tools"), child_namespace))
        elif tool.get("name"):
            identities[_wire_name(tool["name"], namespace)] = {"name": tool["name"], "namespace": namespace}
    return identities


def _content(value, role):
    if isinstance(value, str) or value is None:
        return value
    if not isinstance(value, list):
        raise GatewayError("Message content must be text or a content array.")
    converted = []
    for part in value:
        if not isinstance(part, dict):
            raise GatewayError("Every content part must be an object.")
        kind = part.get("type")
        if kind in ("input_text", "output_text", "text"):
            converted.append({"type": "text", "text": str(part.get("text", ""))})
        elif kind in ("input_image", "image_url"):
            image = part.get("image_url")
            if isinstance(image, str):
                image = {"url": image}
                if part.get("detail"):
                    image["detail"] = part["detail"]
            if not isinstance(image, dict) or not image.get("url"):
                raise GatewayError("Images require an image_url; file IDs are unsupported.")
            converted.append({"type": "image_url", "image_url": image})
        elif kind == "refusal" and role == "assistant":
            converted.append({"type": "text", "text": str(part.get("refusal", ""))})
        else:
            raise GatewayError("Unsupported message content type: %s" % kind)
    if role == "assistant" and all(p["type"] == "text" for p in converted):
        return "".join(p["text"] for p in converted)
    return converted


def convert_responses_input(items, instructions=None):
    if isinstance(items, str):
        items = [{"role": "user", "content": items}]
    if not isinstance(items, list):
        raise GatewayError("input must be a string or an array.")
    messages = []
    if instructions:
        messages.append({"role": "system", "content": str(instructions)})
    for item in items:
        if not isinstance(item, dict):
            raise GatewayError("Every input item must be an object.")
        kind = item.get("type", "message")
        if kind == "message":
            role = item.get("role", "user")
            if role not in ("system", "developer", "user", "assistant", "tool"):
                raise GatewayError("Unsupported message role: %s" % role)
            role = "system" if role == "developer" else role
            message = {"role": role, "content": _content(item.get("content", ""), role)}
            if role == "tool":
                if not item.get("tool_call_id"):
                    raise GatewayError("Tool messages require tool_call_id.")
                message["tool_call_id"] = item["tool_call_id"]
            messages.append(message)
        elif kind in ("function_call", "custom_tool_call"):
            call_id, name = item.get("call_id"), item.get("name")
            if not call_id or not name:
                raise GatewayError("Tool calls require call_id and name.")
            arguments = item.get("arguments", "{}")
            if kind == "custom_tool_call":
                arguments = json.dumps({"input": item.get("input", "")}, ensure_ascii=False)
            call = {"id": call_id, "type": "function",
                    "function": {"name": _wire_name(name, item.get("namespace")), "arguments": _as_text(arguments)}}
            if messages and messages[-1]["role"] == "assistant" and messages[-1].get("tool_calls"):
                messages[-1]["tool_calls"].append(call)
            else:
                messages.append({"role": "assistant", "content": None, "tool_calls": [call]})
        elif kind in ("function_call_output", "custom_tool_call_output"):
            if not item.get("call_id"):
                raise GatewayError("Tool output requires call_id.")
            messages.append({"role": "tool", "tool_call_id": item["call_id"], "content": _as_text(item.get("output", ""))})
        elif kind in ("reasoning", "agent_message", "message_search", "web_search_call",
                      "file_search_call", "computer_call", "computer_call_output", "local_shell_call",
                      "local_shell_call_output", "mcp_call", "mcp_list_tools", "mcp_approval_request",
                      "mcp_approval_response"):
            # Codex / Responses history carries non-chat context items (agent messages, tool
            # traces, reasoning). Skip them instead of rejecting the whole request; an
            # agent_message may hold required context, so fold its text into history when present.
            if kind == "agent_message":
                text = item.get("text")
                if isinstance(text, str) and text.strip():
                    messages.append({"role": "assistant", "content": text})
            continue
        else:
            raise GatewayError("Unsupported input item type: %s" % kind)
    if not messages:
        raise GatewayError("At least one input message is required.")
    return messages


def convert_responses_tools(tools, namespace=None):
    converted, custom_names = [], set()
    if tools is None:
        return converted, custom_names
    if not isinstance(tools, list):
        raise GatewayError("tools must be an array.")
    for tool in tools:
        if not isinstance(tool, dict):
            raise GatewayError("Every tool must be an object.")
        kind = tool.get("type")
        if kind == "namespace":
            if not tool.get("name"):
                raise GatewayError("Tool namespaces require a name.")
            child_namespace = ((namespace + ".") if namespace else "") + tool["name"]
            children, child_custom = convert_responses_tools(tool.get("tools", []), child_namespace)
            converted.extend(children)
            custom_names.update(child_custom)
            continue
        elif kind == "function":
            function = {k: v for k, v in tool.items() if k in ("name", "description", "parameters", "strict")}
            if not function.get("name"):
                raise GatewayError("Function tools require a name.")
            function.setdefault("parameters", {"type": "object", "properties": {}})
        elif kind == "custom":
            name = tool.get("name")
            if not name:
                raise GatewayError("Custom tools require a name.")
            custom_names.add(_wire_name(name, namespace))
            description = tool.get("description", "")
            grammar = tool.get("format", {})
            if isinstance(grammar, dict) and grammar.get("definition"):
                description += "\nThe input must follow this grammar:\n" + str(grammar["definition"])
            function = {"name": name, "description": description,
                        "parameters": {"type": "object", "properties": {"input": {"type": "string"}},
                                       "required": ["input"], "additionalProperties": False}}
        else:
            # Codex 桌面版等客户端会默认附带 web_search / image_generation 等服务端内置工具，
            # 即使配置了关闭也可能继续发送。桥接端无法执行这些工具，直接忽略而不是让整个请求失败。
            continue
        if namespace:
            function["description"] = "[Tool namespace: %s]\n" % namespace + function.get("description", "")
            function["name"] = _wire_name(function["name"], namespace)
        converted.append({"type": "function", "function": function})
    return converted, custom_names


def convert_responses_request(request, model, history_items=None):
    if not isinstance(request, dict):
        raise GatewayError("The request body must be an object.")
    tools, custom_names = convert_responses_tools(request.get("tools"))
    items = history_items if history_items is not None else request.get("input", "")
    body = {"model": model, "messages": convert_responses_input(items, request.get("instructions")), "stream": True}
    if tools:
        body["tools"] = tools
    for key in ("temperature", "top_p", "parallel_tool_calls"):
        if key in request and request[key] is not None:
            body[key] = request[key]
    if request.get("max_output_tokens") is not None:
        body["max_tokens"] = request["max_output_tokens"]
    choice = request.get("tool_choice")
    if isinstance(choice, dict):
        if choice.get("type") not in ("function", "custom") or not choice.get("name"):
            # 指向已被忽略的内置工具的 tool_choice 退回 auto。
            choice = "auto"
        else:
            choice = {"type": "function", "function": {"name": _wire_name(choice["name"], choice.get("namespace"))}}
    if choice == "required" and not tools:
        choice = "auto"
    if choice is not None:
        body["tool_choice"] = choice
    text_format = request.get("text", {}).get("format", {}) if isinstance(request.get("text"), dict) else {}
    if text_format.get("type") == "json_schema":
        schema = {k: v for k, v in text_format.items() if k != "type"}
        body["response_format"] = {"type": "json_schema", "json_schema": schema}
    elif text_format.get("type") == "json_object":
        body["response_format"] = {"type": "json_object"}
    return body, custom_names


def responses_usage(chat_usage):
    chat_usage = chat_usage or {}
    prompt = chat_usage.get("prompt_tokens", 0) or 0
    completion = chat_usage.get("completion_tokens", 0) or 0
    details_in = chat_usage.get("prompt_tokens_details") or {}
    details_out = chat_usage.get("completion_tokens_details") or {}
    return {
        "input_tokens": prompt,
        "input_tokens_details": {"cached_tokens": details_in.get("cached_tokens", 0)},
        "output_tokens": completion,
        "output_tokens_details": {"reasoning_tokens": details_out.get("reasoning_tokens", 0)},
        "total_tokens": chat_usage.get("total_tokens", prompt + completion),
    }


# ====================================================================== Anthropic 协议转换

def anthropic_to_chat(body):
    """Anthropic Messages 请求 → OpenAI Chat Completions 请求。"""
    if not isinstance(body, dict):
        raise GatewayError("请求体必须是 JSON 对象。")
    messages = []
    system = body.get("system")
    if system:
        if isinstance(system, str):
            messages.append({"role": "system", "content": system})
        elif isinstance(system, list):
            text = "\n".join(str(p.get("text", "")) for p in system if isinstance(p, dict) and p.get("type") == "text")
            if text:
                messages.append({"role": "system", "content": text})
    for msg in body.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role") or "user"
        content = msg.get("content")
        if isinstance(content, str):
            messages.append({"role": role, "content": content})
            continue
        if not isinstance(content, list):
            continue
        texts, tool_calls, tool_results, images = [], [], [], []
        for block in content:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "text":
                texts.append(str(block.get("text", "")))
            elif kind == "image":
                source = block.get("source") or {}
                if source.get("type") == "base64":
                    images.append({"type": "image_url", "image_url": {
                        "url": "data:%s;base64,%s" % (source.get("media_type") or "image/png", source.get("data") or "")}})
                elif source.get("type") == "url":
                    images.append({"type": "image_url", "image_url": {"url": source.get("url") or ""}})
            elif kind == "tool_use":
                tool_calls.append({
                    "id": block.get("id") or _identifier("call_"),
                    "type": "function",
                    "function": {"name": block.get("name") or "", "arguments": json.dumps(block.get("input") or {}, ensure_ascii=False)},
                })
            elif kind == "tool_result":
                result_content = block.get("content")
                if isinstance(result_content, list):
                    result_text = "\n".join(str(p.get("text", "")) for p in result_content if isinstance(p, dict))
                else:
                    result_text = _as_text(result_content or "")
                tool_results.append({"role": "tool", "tool_call_id": block.get("tool_use_id") or "", "content": result_text})
            elif kind == "thinking":
                continue
        if role == "assistant":
            message = {"role": "assistant", "content": "\n".join(t for t in texts if t) or (None if tool_calls else "")}
            if tool_calls:
                message["tool_calls"] = tool_calls
            messages.append(message)
        else:
            messages.extend(tool_results)
            if texts or images:
                if images:
                    parts = [{"type": "text", "text": t} for t in texts if t] + images
                    messages.append({"role": "user", "content": parts})
                else:
                    messages.append({"role": "user", "content": "\n".join(texts)})
    tools = []
    for tool in body.get("tools") or []:
        if isinstance(tool, dict) and tool.get("name"):
            tools.append({"type": "function", "function": {
                "name": tool["name"], "description": tool.get("description") or "",
                "parameters": tool.get("input_schema") or {"type": "object", "properties": {}}}})
    out = {"model": body.get("model") or "", "messages": messages, "stream": True}
    if tools:
        out["tools"] = tools
    choice = body.get("tool_choice")
    if isinstance(choice, dict):
        kind = choice.get("type")
        if kind == "auto":
            out["tool_choice"] = "auto"
        elif kind == "any":
            out["tool_choice"] = "required"
        elif kind == "tool" and choice.get("name"):
            out["tool_choice"] = {"type": "function", "function": {"name": choice["name"]}}
        elif kind == "none":
            out["tool_choice"] = "none"
    if body.get("max_tokens") is not None:
        out["max_tokens"] = body["max_tokens"]
    for key in ("temperature", "top_p"):
        if body.get(key) is not None:
            out[key] = body[key]
    if body.get("stop_sequences"):
        out["stop"] = body["stop_sequences"]
    return out


def chat_to_anthropic(completion, model):
    """非流式：OpenAI chat.completion → Anthropic message。"""
    choice = (completion.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    content = []
    if message.get("reasoning_content"):
        content.append({"type": "thinking", "thinking": message["reasoning_content"]})
    if message.get("content"):
        content.append({"type": "text", "text": message["content"]})
    for call in message.get("tool_calls") or []:
        fn = call.get("function") or {}
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except ValueError:
            args = {"_raw": fn.get("arguments") or ""}
        content.append({"type": "tool_use", "id": call.get("id") or _identifier("toolu_"), "name": fn.get("name") or "", "input": args})
    stop = choice.get("finish_reason")
    stop_reason = {"tool_calls": "tool_use", "length": "max_tokens", "stop": "end_turn"}.get(stop, "end_turn")
    usage = completion.get("usage") or {}
    return {
        "id": _identifier("msg_"), "type": "message", "role": "assistant", "model": model,
        "content": content or [{"type": "text", "text": ""}],
        "stop_reason": stop_reason, "stop_sequence": None,
        "usage": {"input_tokens": usage.get("prompt_tokens", 0) or 0, "output_tokens": usage.get("completion_tokens", 0) or 0},
    }


# ====================================================================== 路由核心

class Router:
    def __init__(self, manager, log=None):
        self.manager = manager
        self.log = log or (lambda entry: None)
        self._history = OrderedDict()

    # ---------------- 模型目录 ----------------
    def models_payload(self):
        data = []
        for model in self.manager.exposed_models():
            data.append({
                "id": model["publicId"],
                "object": "model",
                "created": 0,
                "owned_by": model.get("provider", "agent-bridge"),
                "name": model.get("name") or model["id"],
                "provider": model.get("provider"),
                "provider_name": model.get("providerName"),
                "context_window": model.get("context"),
                "max_output_tokens": model.get("maxOutput"),
                "capabilities": {
                    "tools": bool(model.get("tools", True)),
                    "vision": bool(model.get("images")),
                    "reasoning": bool(model.get("reasoning")),
                },
                "billing": model.get("billing") or "",
                "description": model.get("description") or "",
                "exposed": True,
            })
        data.insert(0, {"id": "free", "object": "model", "created": 0, "owned_by": "aggregate-gateway",
                        "name": "免费模型自动路由", "provider": "free-router",
                        "capabilities": {"tools": True, "vision": False, "reasoning": False},
                        "billing": "自动选择免费模型"})
        data.insert(0, {"id": "auto", "object": "model", "created": 0, "owned_by": "aggregate-gateway",
                        "name": "自动路由（免费优先）", "provider": "auto-router",
                        "capabilities": {"tools": True, "vision": False, "reasoning": False},
                        "billing": "免费优先，失败自动切换"})
        unified = self.manager.unified_route_state()
        data.insert(0, {"id": unified["name"], "object": "model", "created": 0, "owned_by": "aggregate-gateway",
                        "name": "统一模型 · 按你的顺序跨 Agent 路由", "provider": "unified-router",
                        "capabilities": {"tools": True, "vision": True, "reasoning": True},
                        "billing": "%d 个候选，仅按已保存顺序回退" % len(unified["models"]),
                        "route_chain": unified["models"]})
        return {"object": "list", "data": data}

    def resolve(self, model_ref):
        try:
            provider, model_id = self.manager.resolve(model_ref)
        except ProviderError as exc:
            raise GatewayError(exc.message, code=exc.code or "model_not_found", status=exc.status or 404) from None
        return provider, model_id

    def prepare_chat_payload(self, body, provider=None, model_id=None, public_model=None):
        if isinstance(provider, str) and model_id is None:
            provider, model_id = self.resolve(provider)
        if provider is None:
            provider, model_id = self.resolve(body.get("model") or "")
        if not isinstance(body, dict):
            raise GatewayError("请求体必须是 JSON 对象。")
        messages = body.get("messages")
        if (not isinstance(messages, list) or not messages) and "input" in body:
            messages = convert_responses_request(body, model_id or body.get("model") or "omniroute")[0]["messages"]
        if not isinstance(messages, list) or not messages:
            raise GatewayError("messages 不能为空。")
        payload = {}
        passthrough = ("messages", "temperature", "top_p", "max_tokens", "max_completion_tokens", "stop",
                       "presence_penalty", "frequency_penalty", "seed", "response_format", "thinking",
                       "reasoning_effort", "stream_options")
        for key in passthrough:
            if key in body and body[key] is not None:
                payload[key] = copy.deepcopy(body[key])
        payload.pop("stream_options", None)
        if provider.supports_tools and body.get("tools"):
            payload["tools"] = copy.deepcopy(body["tools"])
            if body.get("tool_choice") is not None:
                payload["tool_choice"] = copy.deepcopy(body["tool_choice"])
            if body.get("parallel_tool_calls") is not None:
                payload["parallel_tool_calls"] = body["parallel_tool_calls"]
        payload["model"] = model_id
        payload["stream"] = True
        return payload

    # ---------------- Chat Completions ----------------
    def _attempt_model(self, request, model):
        provider, model_id = self.resolve(model["publicId"])
        payload = self.prepare_chat_payload(request, provider, model_id, model["publicId"])
        return provider, model_id, provider.stream_chat(payload, model_id)

    def unified_route_candidates(self):
        """Only the user's saved chain, in its saved order. Disabled entries surface reasons."""
        unified = self.manager.unified_model_name()
        if not self.manager.route_chain():
            raise GatewayError("统一模型 %s 还没有配置路由顺序。请在「对外暴露 → 模型顺序」中添加模型并保存顺序。" % unified,
                               code="route_chain_empty", status=503)
        state = self.manager.routing_state().get("unified") or {}
        status = {item["publicId"]: item for item in state.get("status") or []}
        candidates = []
        for ref in self.manager.route_chain():
            item = (status.get(ref) or {})
            if item.get("ready"):
                candidates.append(({"publicId": ref}, "chain"))
        return candidates, status

    def chat_stream(self, body):
        """Return provider/model/public model/stream, falling back before first token."""
        request = copy.deepcopy(body) if isinstance(body, dict) else {}
        requested = str(request.get("model") or "").strip()
        policy = self.manager.settings.get("routing") or {}
        unified = self.manager.unified_model_name()
        if requested in (unified, "omniroute", "agent-gateway", "agent-getway", "aggregate-gateway"):
            return self._chain_stream(request, unified, policy)
        attempts = int(policy.get("maxAttempts") or 5)
        require_tools = bool(request.get("tools"))
        route_request = "" if requested in ("auto", "free") else requested
        try:
            candidates = list(self.manager.route_candidates(route_request, require_tools=require_tools))
        except ProviderError as exc:
            raise GatewayError(exc.message, code=exc.code or "model_not_found",
                               status=exc.status or 404) from None
        if requested == "free":
            free_refs = self.manager.free_route_refs()
            candidates = [pair for pair in candidates if pair[0].get("publicId") in free_refs or pair[0].get("providerMultiplier") in (0, 0.0)]
            if not candidates:
                candidates = list(self.manager.route_candidates("", require_tools=require_tools))
                candidates = [pair for pair in candidates if pair[0].get("free") or pair[0].get("publicId") in free_refs]
        elif requested == "auto" and not policy.get("freeRouting", True):
            candidates = []
        if requested in ("auto", "free") and not candidates:
            raise GatewayError("没有可用的免费模型。请在免费模型页面检查 Agent 登录态或开启自动路由。", code="no_free_route", status=503)
        if not policy.get("enabled", True):
            candidates = candidates[:1]
        if not policy.get("allowPaidFallback", True):
            candidates = [pair for pair in candidates if pair[1] == "explicit" or pair[0].get("free") or pair[0].get("providerMultiplier") in (0, 0.0)]
        if requested in ("auto", "free") and not candidates:
            try:
                self.resolve(route_request)
            except ProviderError as exc:
                raise GatewayError(exc.message, code=exc.code or "model_not_found", status=exc.status or 404) from None
        for index, (model, reason) in enumerate(candidates[:max(1, attempts)]):
            try:
                provider, model_id = self.resolve(model["publicId"])
                payload = self.prepare_chat_payload(request, provider, model_id, model["publicId"])
                iterator = provider.stream_chat(payload, model_id)
            except ProviderError as exc:
                if reason == "explicit":
                    raise GatewayError(exc.message, code=exc.code or "model_not_found", status=exc.status or 404) from None
                self.manager.record_route({"from": requested, "to": model.get("publicId", ""), "reason": reason, "result": "error", "attempt": index + 1, "error": str(exc)[:160]})
                continue
            except Exception as exc:
                self.manager.record_route({"from": requested, "to": model.get("publicId", ""), "reason": reason, "result": "error", "attempt": index + 1, "error": str(exc)[:160]})
                continue
            public_model = requested if reason == "explicit" and requested and "/" not in requested else model["publicId"]
            return provider, model_id, public_model, self._consume_with_fallback(iterator, payload, candidates, index, requested, public_model, explicit=(reason == "explicit"))
        message = "No usable model has a remaining free quota."
        recommendations = self.manager.recommendations()
        if recommendations:
            message += " Paid recommendations: " + ", ".join(x["publicId"] for x in recommendations)
        raise GatewayError(message, code="no_route", status=503)

    def _chain_stream(self, request, requested, policy):
        """The unified model tries only the user's saved chain, in its saved order."""
        unified = self.manager.unified_model_name()
        candidates, status = self.unified_route_candidates()
        if not candidates:
            blocked = "；".join("%s（%s）" % (item["publicId"], item["reason"] or "不可用")
                               for item in status.values() if not item.get("ready"))
            raise GatewayError("统一模型 %s 的路由候选当前都不可用%s。请调整路由顺序或恢复对应 Agent。" % (unified, "：" + blocked if blocked else ""),
                               code="route_chain_unavailable", status=503)
        state = {"attempts": 0, "last": None}

        def open_next(start):
            """Open the first chain entry from start that can produce a stream. Returns (index, iterator)."""
            for index in range(start, len(candidates)):
                ref = candidates[index][0]["publicId"]
                state["attempts"] = index + 1
                try:
                    provider, model_id = self.resolve(ref)
                    payload = self.prepare_chat_payload(request, provider, model_id, ref)
                    iterator = provider.stream_chat(payload, model_id)
                except Exception as exc:
                    self.manager.note_route_failure(ref)
                    self.manager.record_route({"from": requested, "to": ref, "reason": "chain",
                                               "result": "error", "attempt": index + 1, "error": str(exc)[:160]})
                    state["last"] = getattr(exc, "message", str(exc))
                    continue
                self.manager.record_route({"from": requested, "to": ref, "reason": "chain",
                                           "result": "selected", "attempt": index + 1})
                return index, ref, iterator
            return None, None, None

        def stream():
            index, ref, iterator = first_index, first_ref, probe
            while True:
                emitted = False
                try:
                    for chunk in iterator:
                        if not isinstance(chunk, dict):
                            continue
                        emitted = True
                        chunk["_routed_model"] = ref
                        chunk["model"] = unified
                        if not chunk.get("id"):
                            chunk["id"] = _identifier("chatcmpl-")
                        if not chunk.get("object"):
                            chunk["object"] = "chat.completion.chunk"
                        yield chunk
                    self.manager.note_route_success(ref)
                    return
                except Exception as exc:
                    empty = bool((getattr(exc, "code", "") or "").lower() in ("quota_exhausted", "no_quota"))
                    self.manager.note_route_failure(ref, empty=empty)
                    if emitted:
                        raise GatewayError(getattr(exc, "message", str(exc))[:200],
                                           code=getattr(exc, "code", "stream_error"), status=502) from None
                    self.manager.record_route({"from": requested, "to": ref, "reason": "chain",
                                               "result": "error", "attempt": index + 1, "error": str(exc)[:160]})
                    state["last"] = getattr(exc, "message", str(exc))
                    index, ref, iterator = open_next(index + 1)
                    if iterator is None:
                        raise GatewayError("统一路由的所有候选都在返回内容前失败：%s" % str(state["last"] or "未知错误")[:200],
                                           code="route_chain_failed", status=503) from None

        # The first candidate is probed here so later failures are reported lazily;
        # probing resolves early, while the stream still retries before any content.
        first_index, first_ref, probe = open_next(0)
        if probe is None:
            raise GatewayError("统一路由的所有候选都失败了。%s" % ("最后错误：" + str(state["last"])[:200] if state["last"] else ""),
                               code="route_chain_failed", status=503)
        provider, model_id = self.resolve(first_ref)
        return provider, model_id, unified, stream()

    @staticmethod
    def _fallback_allowed(exc, explicit):
        """Decide whether a failed attempt may silently continue on another model.

        A model the caller picked by name must keep its identity. Only transient
        failures (quota, rate limits, networking, upstream 5xx) justify a switch;
        permission or validation errors on an explicit model belong to the user.
        """
        if not explicit:
            return True
        status = int(getattr(exc, "status", 0) or 0)
        if status in (429, 408) or status >= 500:
            return True
        if status in (400, 401, 403, 404):
            return False
        code = str(getattr(exc, "code", "") or "").lower()
        transient = ("rate", "quota", "limit", "timeout", "connect", "network",
                     "temporarily", "overloaded", "unavailable", "stream_error")
        if any(word in code for word in transient):
            return True
        text = str(getattr(exc, "message", exc) or "").lower()
        if any(word in text for word in ("额度", "配额", "quota", "429", "rate limit",
                                         "too many requests", "超时", "timed out",
                                         "connection", "connection reset", "temporarily",
                                         "overloaded", "service unavailable")):
            return True
        return False

    def _consume_with_fallback(self, iterator, request, candidates, index, requested, public_model, explicit=False):
        while True:
            emitted = False
            try:
                for chunk in iterator:
                    if not isinstance(chunk, dict):
                        continue
                    emitted = True
                    if 0 <= index < len(candidates):
                        chunk["_routed_model"] = candidates[index][0].get("publicId") or public_model
                    chunk["model"] = public_model
                    if not chunk.get("id"):
                        chunk["id"] = _identifier("chatcmpl-")
                    if not chunk.get("object"):
                        chunk["object"] = "chat.completion.chunk"
                    yield chunk
                return
            except Exception as exc:
                if emitted:
                    raise GatewayError(getattr(exc, "message", str(exc))[:200], code=getattr(exc, "code", "stream_error"), status=502) from None
                if explicit and not self._fallback_allowed(exc, True):
                    raise GatewayError(getattr(exc, "message", str(exc))[:300],
                                       code=getattr(exc, "code", "upstream_error"),
                                       status=getattr(exc, "status", 0) or 502) from None
                self.manager.record_route({"from": requested, "to": candidates[index][0].get("publicId", ""), "reason": "auto", "result": "error", "attempt": index + 1, "error": str(exc)[:160]})
                index += 1
                if index >= len(candidates):
                    recommendations = self.manager.recommendations()
                    message = getattr(exc, "message", str(exc))[:200]
                    if recommendations:
                        message += " Paid recommendations: " + ", ".join(x["publicId"] for x in recommendations)
                    self.manager.record_route({"from": requested, "to": candidates[0][0].get("publicId", "") if candidates else "", "reason": "auto", "result": "no_route", "attempt": 0, "error": message[:160]})
                    raise GatewayError(message, code="no_route", status=503) from None
                model = candidates[index][0]
                provider, model_id = self.resolve(model["publicId"])
                payload = self.prepare_chat_payload(request, provider, model_id, model["publicId"])
                public_model = model["publicId"]
                explicit = False
                iterator = provider.stream_chat(payload, model_id)

    def chat(self, body):
        """Non-streaming aggregation over the fallback-aware stream."""
        provider, model_id, public_model, stream = self.chat_stream(body)
        completion_id = _identifier("chatcmpl-")
        created = int(time.time())
        content, reasoning, tool_calls = [], [], {}
        finish_reason, usage = None, None
        used_model = public_model
        try:
            for chunk in stream:
                if chunk.get("model"):
                    used_model = chunk["model"]
                if chunk.get("usage"):
                    usage = chunk["usage"]
                if chunk.get("id"):
                    completion_id = chunk["id"]
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if delta.get("content"):
                        content.append(delta["content"])
                    if delta.get("reasoning_content"):
                        reasoning.append(delta["reasoning_content"])
                    for call in delta.get("tool_calls") or []:
                        idx = call.get("index", 0)
                        state = tool_calls.setdefault(idx, {"id": call.get("id") or _identifier("call_"), "type": "function", "function": {"name": "", "arguments": ""}})
                        fn = call.get("function") or {}
                        state["function"]["name"] += fn.get("name") or ""
                        state["function"]["arguments"] += fn.get("arguments") or ""
                    if choice.get("finish_reason"):
                        finish_reason = choice["finish_reason"]
        finally:
            try:
                stream.close()
            except Exception:
                pass
        message = {"role": "assistant", "content": "".join(content)}
        if reasoning:
            message["reasoning_content"] = "".join(reasoning)
        if tool_calls:
            message["tool_calls"] = [tool_calls[i] for i in sorted(tool_calls)]
        return {"id": completion_id, "object": "chat.completion", "created": created, "model": used_model, "choices": [{"index": 0, "message": message, "finish_reason": finish_reason or ("tool_calls" if tool_calls else "stop")}], "usage": usage or {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}}

    # ---------------- Responses (Codex) ----------------
    def responses(self, request):
        """返回 (events_iterator, final_response_holder)。事件为 Responses SSE 事件 dict。"""
        if not isinstance(request, dict):
            raise GatewayError("The request body must be an object.")
        requested = str(request.get("model") or "").strip()
        items = request.get("input", "")
        if isinstance(items, str):
            items = [{"role": "user", "content": items}]
        previous = request.get("previous_response_id")
        if previous:
            history = copy.deepcopy(self._history.get(previous))
            if history is None:
                raise GatewayError("The previous response is unavailable. Send complete input history (store=false is supported).",
                                   code="previous_response_not_found", status=404)
            if not isinstance(items, list):
                raise GatewayError("input must be a string or an array.")
            items = history + items
        chat_body, custom_names = convert_responses_request(request, requested or "placeholder", items)
        if isinstance(request.get("reasoning"), dict) and request["reasoning"].get("effort"):
            chat_body["reasoning_effort"] = request["reasoning"]["effort"]
        provider, model_id, public_model, upstream = self.chat_stream(chat_body)
        identities = _tool_identities(request.get("tools"))
        response_id = _identifier("resp_")
        model_label = requested or public_model
        response = {
            "id": response_id, "object": "response", "created_at": int(time.time()), "status": "in_progress",
            "error": None, "incomplete_details": None, "instructions": request.get("instructions"),
            "max_output_tokens": request.get("max_output_tokens"), "model": model_label, "output": [],
            "parallel_tool_calls": request.get("parallel_tool_calls", True), "previous_response_id": request.get("previous_response_id"),
            "reasoning": request.get("reasoning", {"effort": None, "summary": None}), "store": request.get("store", True),
            "temperature": request.get("temperature", 1.0), "text": request.get("text", {"format": {"type": "text"}}),
            "tool_choice": request.get("tool_choice", "auto"), "tools": request.get("tools", []),
            "top_p": request.get("top_p", 1.0), "truncation": "disabled", "usage": None, "metadata": request.get("metadata", {}),
        }
        holder = {"response": None, "routed_model": ""}

        def events():
            sequence = 0

            def event(kind, **fields):
                nonlocal sequence
                value = {"type": kind, "sequence_number": sequence}
                sequence += 1
                value.update(copy.deepcopy(fields))
                return value

            yield event("response.created", response=response)
            yield event("response.in_progress", response=response)
            outputs, text_item, text_index, tool_states = [], None, None, {}
            chat_usage, finish_reason, saw_choice = {}, None, False
            try:
                for chunk in upstream:
                    if chunk.get("usage"):
                        chat_usage = chunk["usage"]
                    if chunk.get("_routed_model"):
                        holder["routed_model"] = chunk["_routed_model"]
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    choice = choices[0]
                    saw_choice = True
                    if choice.get("finish_reason"):
                        finish_reason = choice["finish_reason"]
                    delta = choice.get("delta") or choice.get("message") or {}
                    fragment = delta.get("content")
                    if fragment:
                        if not isinstance(fragment, str):
                            raise GatewayError("The selected model returned unsupported content.", code="upstream_protocol_error", status=502)
                        if text_item is None:
                            text_index = len(outputs)
                            text_item = {"id": _identifier("msg_"), "type": "message", "status": "in_progress", "role": "assistant", "content": []}
                            outputs.append(text_item)
                            yield event("response.output_item.added", output_index=text_index, item=text_item)
                            text_item["content"] = [{"type": "output_text", "text": "", "annotations": [], "logprobs": []}]
                            yield event("response.content_part.added", item_id=text_item["id"], output_index=text_index, content_index=0, part=text_item["content"][0])
                        text_item["content"][0]["text"] += fragment
                        yield event("response.output_text.delta", item_id=text_item["id"], output_index=text_index, content_index=0, delta=fragment, logprobs=[])
                    for tool in delta.get("tool_calls") or []:
                        index = tool.get("index", 0)
                        if index not in tool_states:
                            tool_states[index] = {"id": _identifier("fc_"), "call_id": tool.get("id") or _identifier("call_"),
                                                  "name": "", "arguments": "", "output_index": None, "item": None}
                        state = tool_states[index]
                        if tool.get("id") and state["item"] is None:
                            state["call_id"] = tool["id"]
                        function = tool.get("function") or {}
                        state["name"] += function.get("name", "")
                        argument_delta = function.get("arguments", "")
                        state["arguments"] += argument_delta
                        if state["name"] and state["name"] not in custom_names:
                            if state["item"] is None:
                                state["output_index"] = len(outputs)
                                identity = identities.get(state["name"], {"name": state["name"], "namespace": None})
                                state["item"] = {"id": state["id"], "type": "function_call", "status": "in_progress", "arguments": "",
                                                 "call_id": state["call_id"], "name": identity["name"]}
                                if identity.get("namespace"):
                                    state["item"]["namespace"] = identity["namespace"]
                                outputs.append(state["item"])
                                yield event("response.output_item.added", output_index=state["output_index"], item=state["item"])
                                argument_delta = state["arguments"]
                            if argument_delta:
                                state["item"]["arguments"] += argument_delta
                                yield event("response.function_call_arguments.delta", item_id=state["id"], output_index=state["output_index"], delta=argument_delta)
                if not saw_choice:
                    raise GatewayError("%s returned no chat completion." % provider.name, code="upstream_protocol_error", status=502)
                if finish_reason is None:
                    raise GatewayError("%s disconnected before completion. Retry the request." % provider.name, code="upstream_protocol_error", status=502)
                if text_item is not None:
                    part = text_item["content"][0]
                    yield event("response.output_text.done", item_id=text_item["id"], output_index=text_index, content_index=0, text=part["text"], logprobs=[])
                    yield event("response.content_part.done", item_id=text_item["id"], output_index=text_index, content_index=0, part=part)
                    text_item["status"] = "completed"
                    yield event("response.output_item.done", output_index=text_index, item=text_item)
                for index, state in sorted(tool_states.items()):
                    if not state["name"]:
                        raise GatewayError("%s returned a tool call without a name." % provider.name, code="upstream_protocol_error", status=502)
                    if state["name"] in custom_names:
                        try:
                            custom_input = json.loads(state["arguments"])["input"]
                        except (ValueError, KeyError, TypeError):
                            raise GatewayError("The model returned malformed custom tool input. Try another model.", code="upstream_protocol_error", status=502) from None
                        if not isinstance(custom_input, str):
                            raise GatewayError("Custom tool input must be text.", code="upstream_protocol_error", status=502)
                        state["output_index"] = len(outputs)
                        identity = identities.get(state["name"], {"name": state["name"], "namespace": None})
                        item = {"id": state["id"], "type": "custom_tool_call", "status": "in_progress", "call_id": state["call_id"],
                                "name": identity["name"], "input": ""}
                        if identity.get("namespace"):
                            item["namespace"] = identity["namespace"]
                        outputs.append(item)
                        yield event("response.output_item.added", output_index=state["output_index"], item=item)
                        yield event("response.custom_tool_call_input.delta", item_id=item["id"], output_index=state["output_index"], delta=custom_input)
                        item["input"], item["status"] = custom_input, "completed"
                        yield event("response.custom_tool_call_input.done", item_id=item["id"], output_index=state["output_index"], input=custom_input)
                    else:
                        item = state["item"]
                        item["status"] = "completed"
                        yield event("response.function_call_arguments.done", item_id=item["id"], output_index=state["output_index"], arguments=item["arguments"], name=item["name"])
                    yield event("response.output_item.done", output_index=state["output_index"], item=item)
                response["output"], response["usage"] = outputs, responses_usage(chat_usage)
                if finish_reason in ("length", "content_filter"):
                    response["status"] = "incomplete"
                    response["incomplete_details"] = {"reason": "max_output_tokens" if finish_reason == "length" else "content_filter"}
                    yield event("response.incomplete", response=response)
                else:
                    response["status"] = "completed"
                    if request.get("store", True):
                        self._history[response_id] = copy.deepcopy(items + outputs)
                        while len(self._history) > 64:
                            self._history.popitem(last=False)
                    yield event("response.completed", response=response)
                holder["response"] = response
            except GatewayError as exc:
                response["status"], response["output"] = "failed", outputs
                response["error"] = {"code": exc.code, "message": exc.message}
                response["usage"] = responses_usage(chat_usage)
                holder["response"] = response
                yield event("response.failed", response=response)
            except Exception:
                response["status"], response["output"] = "failed", outputs
                response["error"] = {"code": "upstream_protocol_error",
                                     "message": "The upstream stream could not be converted. Try another model or refresh the connection."}
                response["usage"] = responses_usage(chat_usage)
                holder["response"] = response
                yield event("response.failed", response=response)
            finally:
                try:
                    upstream.close()
                except Exception:
                    pass

        return events(), holder
