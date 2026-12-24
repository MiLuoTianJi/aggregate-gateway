"""Translate authorized Chat Completions and Responses endpoints into chat chunks."""
from __future__ import annotations

import re
import time

from ..util import ProviderError, iter_sse, mask_text, new_id, open_stream, parse_json_text, read_json_stream
from .base import extract_text, sse_chunk


def responses_payload(payload, model):
    items, instructions = [], []
    for message in payload.get("messages") or []:
        role, content = message.get("role"), message.get("content")
        if role in ("system", "developer"):
            instructions.append(extract_text(content))
            continue
        if role == "tool":
            items.append({"type": "function_call_output", "call_id": message.get("tool_call_id"),
                          "output": extract_text(content)})
            continue
        if isinstance(content, list):
            parts = []
            for part in content:
                if isinstance(part, str):
                    parts.append({"type": "input_text", "text": part})
                elif part.get("type") in ("text", "input_text", "output_text"):
                    parts.append({"type": "input_text", "text": part.get("text", "")})
                elif part.get("type") in ("image_url", "input_image"):
                    image = part.get("image_url")
                    if isinstance(image, str):
                        image = {"url": image}
                    parts.append({"type": "input_image", "image_url": image["url"],
                                  "detail": image.get("detail", "auto")})
                else:
                    raise ProviderError("此接口仅支持文字和图片输入。", "unsupported_content", 400)
            content = parts
        if content or not message.get("tool_calls"):
            items.append({"role": role, "content": content or ""})
        for call in message.get("tool_calls") or []:
            fn = call["function"]
            items.append({"type": "function_call", "call_id": call["id"], "name": fn["name"],
                          "arguments": fn.get("arguments") or "{}"})
    body = {"model": model, "input": items, "stream": True, "store": False}
    if instructions:
        body["instructions"] = "\n".join(instructions)
    limit = payload.get("max_completion_tokens") or payload.get("max_tokens")
    if limit:
        body["max_output_tokens"] = limit
    for key in ("temperature", "top_p", "parallel_tool_calls"):
        if payload.get(key) is not None:
            body[key] = payload[key]
    if payload.get("reasoning_effort"):
        body["reasoning"] = {"effort": payload["reasoning_effort"]}
    if payload.get("tools"):
        body["tools"] = [dict(tool["function"], type="function") for tool in payload["tools"]]
    choice = payload.get("tool_choice")
    if choice is not None:
        body["tool_choice"] = ({"type": "function", "name": choice["function"]["name"]}
                               if isinstance(choice, dict) else choice)
    fmt = payload.get("response_format")
    if isinstance(fmt, dict):
        body["text"] = {"format": dict(fmt["json_schema"], type="json_schema") if fmt.get("json_schema") else fmt}
    return body


def _check_error(data):
    err = data.get("error")
    if err or data.get("type") in ("error", "response.failed") or data.get("status") in ("failed", "cancelled"):
        detail = err.get("message") if isinstance(err, dict) else err or data.get("message")
        raise ProviderError("上游模型报错：" + mask_text(detail or "请求失败", 200), "upstream_error", 502)


def _chat_chunks(resp, streaming, model):
    if streaming:
        for _, raw in iter_sse(resp):
            if raw.strip() == "[DONE]":
                return
            chunk = parse_json_text(raw)
            if isinstance(chunk, dict):
                _check_error(chunk)
                chunk["model"] = model
                yield chunk
        return
    data = read_json_stream(resp)
    if isinstance(data, dict):
        _check_error(data)
    if not isinstance(data, dict) or not data.get("choices"):
        raise ProviderError("上游未返回 Chat Completions 格式的回复。", "upstream_protocol_error", 502)
    cid, created = new_id("chatcmpl-"), int(time.time())
    for choice in data["choices"]:
        delta = dict(choice.get("message") or {})
        if delta.get("tool_calls"):
            delta["tool_calls"] = [dict(call, index=i) for i, call in enumerate(delta["tool_calls"])]
        reason = choice.get("finish_reason") or ("tool_calls" if delta.get("tool_calls") else "stop")
        yield sse_chunk(cid, model, created, delta=delta, finish_reason=reason)
    if data.get("usage"):
        yield sse_chunk(cid, model, created, choices=[], usage=data["usage"])


def _response_events(resp, streaming):
    if not streaming:
        data = read_json_stream(resp)
        if not isinstance(data, dict):
            raise ProviderError("上游未返回 Responses 格式的回复。", "upstream_protocol_error", 502)
        yield "response.completed", {"response": data}
        return
    for event, raw in iter_sse(resp):
        if raw.strip() == "[DONE]":
            break
        data = parse_json_text(raw)
        if isinstance(data, dict):
            yield data.get("type") or event, data


def _response_chunks(resp, streaming, model):
    cid, created = new_id("chatcmpl-"), int(time.time())
    seen_text, calls = set(), {}
    output, final = False, None

    def emit(**delta):
        nonlocal output
        output = True
        return sse_chunk(cid, model, created, delta=dict(delta, role="assistant"))

    def complete_item(index, item):
        # The final response can repeat streamed data or be the only output received.
        if item.get("type") == "function_call":
            calls[index] = item
        for pos, part in enumerate(item.get("content") or []):
            if (index, pos) not in seen_text and part.get("type") in ("output_text", "text") and part.get("text"):
                seen_text.add((index, pos))
                yield emit(content=part["text"])

    for kind, event in _response_events(resp, streaming):
        index = event.get("output_index", 0)
        pos = (index, event.get("content_index", 0))
        if kind in ("response.failed", "error") or event.get("error"):
            _check_error(event.get("response") or event)
            raise ProviderError("上游请求失败。", "upstream_error", 502)
        if kind == "response.output_text.delta" and event.get("delta"):
            seen_text.add(pos)
            yield emit(content=event["delta"])
        elif kind == "response.output_text.done" and pos not in seen_text and event.get("text"):
            seen_text.add(pos)
            yield emit(content=event["text"])
        elif kind in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta") and event.get("delta"):
            yield emit(reasoning_content=event["delta"])
        elif kind == "response.output_item.added" and event.get("item", {}).get("type") == "function_call":
            calls[index] = event["item"]
        elif kind == "response.function_call_arguments.delta" and index in calls:
            calls[index]["arguments"] = (calls[index].get("arguments") or "") + event["delta"]
        elif kind == "response.function_call_arguments.done" and index in calls:
            calls[index]["arguments"] = event["arguments"]
        elif kind == "response.output_item.done":
            yield from complete_item(index, event["item"])
        elif kind in ("response.completed", "response.incomplete"):
            final = event.get("response") or {}
            _check_error(final)
            for i, item in enumerate(final.get("output") or []):
                yield from complete_item(i, item)
            break
    if final is None:
        raise ProviderError("上游在回复完成前断开。", "upstream_protocol_error", 502)
    incomplete = kind == "response.incomplete" or final.get("status") == "incomplete"
    if incomplete:
        reason = "content_filter" if (final.get("incomplete_details") or {}).get("reason") == "content_filter" else "length"
    else:
        reason = "tool_calls" if calls else "stop"
        for i, (_, call) in enumerate(sorted(calls.items())):
            yield emit(tool_calls=[{"index": i, "id": call["call_id"], "type": "function",
                                    "function": {"name": call["name"], "arguments": call.get("arguments") or "{}"}}])
    if not output and not incomplete:
        raise ProviderError("上游没有返回内容。", "upstream_protocol_error", 502)
    usage = final.get("usage") or {}
    inp, out = usage.get("input_tokens") or 0, usage.get("output_tokens") or 0
    yield sse_chunk(cid, model, created, delta={}, finish_reason=reason,
                    usage={"prompt_tokens": inp, "completion_tokens": out, "total_tokens": inp + out})


def _requires_responses(message):
    # A mention in a generic error or a list of URLs isn't a reason to send a second request.
    if re.search(r"(?:\bnot|\bnever|\bcannot|\bcan't|不要|请勿|不能|禁止)\s*(?:use|使用|改用)", message, re.I):
        return False
    target = r"(?:/(?:v1/)?responses|responses\s+api)(?![a-z0-9_])"
    directive = r"(?:\buse|\brequires?|\btry|\bswitch to|\bonly supports?|\bplease call|使用|改用|仅支持|只支持|请调用)"
    return bool(re.search(directive + r"[\s:：'\x60\x22]*(?:the )?(?:post )?" + target, message, re.I) or
                re.search(target + r"\s+(?:is required|only|must be used)", message, re.I))


def stream_compatible(payload, model, upstream_id, urls, headers, protocol):
    """Only negotiate on an explicit pre-stream protocol mismatch, never on auth errors."""
    if protocol != "responses":
        body = dict(payload, model=upstream_id, stream=True)
        opened = False
        try:
            with open_stream("POST", urls["chatUrl"], headers=headers, body=body, timeout=300) as (_, meta, resp):
                opened = True
                yield from _chat_chunks(resp, _is_sse(meta), model)
            return
        except ProviderError as exc:
            if opened or protocol != "auto" or exc.status not in (400, 404, 405, 422):
                raise
            if not _requires_responses(exc.message):
                raise
    body = responses_payload(payload, upstream_id)
    with open_stream("POST", urls["responsesUrl"], headers=headers, body=body, timeout=300) as (_, meta, resp):
        yield from _response_chunks(resp, _is_sse(meta), model)


def _is_sse(headers):
    return any(k.lower() == "content-type" and "text/event-stream" in v.lower() for k, v in headers.items())
