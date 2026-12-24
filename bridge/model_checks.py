"""One short, explicitly requested text check, independent of routing and exposure."""
from __future__ import annotations

import threading
import time
from contextlib import closing

from .providers.base import is_free_model, quota_available
from .util import ProviderError, request_deadline


# Only show actionable categories. Upstream error bodies can contain credentials.
def _failure(exc):
    status = getattr(exc, "status", 0)
    code = getattr(exc, "code", "")
    if isinstance(exc, TimeoutError) or status in (408, 504) or "timed out" in getattr(exc, "hint", "").lower():
        return "请求超时", "请稍后重试，或在测试台等待较慢的模型。"
    if code == "network_error" or isinstance(exc, OSError):
        return "连接失败", "请检查服务地址、网络和代理设置。"
    if code == "upstream_protocol_error":
        return "回复异常", "没有收到完整回复，请检查接口协议。"
    return {
        400: ("参数不符", "请核对模型 ID、接口协议和模型是否支持文字对话。"),
        401: ("认证失败", "请检查 API Key 或重新登录。"),
        402: ("余额不足", "请检查账号余额或套餐。"),
        403: ("无权限", "请确认服务商允许此账号、模型及客户端接入。"),
        404: ("未找到", "请核对模型 ID 和接口地址，确认是否需选择 Responses。"),
        405: ("接口不符", "请确认服务商提供的接口协议。"),
        422: ("参数不符", "请检查接口协议和模型支持的参数。"),
        429: ("限流或欠额", "请检查剩余额度，或稍后重试。"),
    }.get(status, ("请求失败", "请检查上游服务和模型配置，或在测试台查看详情。"))


def _check_reply(provider, model_id, result):
    payload = {"model": model_id, "stream": True, "max_tokens": 64,
               "messages": [{"role": "user", "content": "只回复 OK"}]}
    got_text, finish = False, None
    # Never call Router.chat here. A backup model could otherwise mask a failure.
    with closing(provider.stream_chat(payload, model_id)) as stream:
        for chunk in stream:
            if chunk.get("error"):
                raise ProviderError("上游请求失败")
            if chunk.get("usage"):
                usage = chunk["usage"]
                for field in ("prompt_tokens", "completion_tokens"):
                    if isinstance(usage.get(field), int):
                        result[field] = usage[field]
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or choice.get("message") or {}
                text = delta.get("content")
                if isinstance(text, str) and text.strip():
                    got_text = True
                finish = choice.get("finish_reason") or finish
    if finish == "content_filter":
        return "已拦截", "服务商拦截了测试消息。"
    if not got_text:
        return "无文字回复", "模型没有返回文字，推理模型可能需要更多输出额度。请在测试台复查。"
    if finish not in ("stop", "length", "end_turn"):
        return "回复不完整", "没有收到正常结束标志，请检查上游连接。"
    return None


class ModelChecks:
    def __init__(self, manager, record, timeout=30):
        self.manager, self.record, self.timeout = manager, record, timeout
        self._lock = threading.Lock()
        self._active = set()

    def run(self, body):
        ref = body.get("model") if isinstance(body, dict) else None
        if not isinstance(ref, str) or not ref or "/" not in ref:
            raise ProviderError("请选择具体的模型。", "invalid_model", 400)
        key, model_id = ref.split("/", 1)
        provider = self.manager.get(key)
        if not provider or provider.state.get("status") != "connected":
            raise ProviderError("该服务尚未连接。", "not_connected", 409)
        item = next((m for m in provider.state.get("models", []) if m["id"] == model_id), None)
        if not item:
            raise ProviderError("模型不在当前目录中。", "model_not_found", 404)
        if not item.get("enabled", True) or item.get("callable") is False:
            raise ProviderError("模型已停用或不可调用。", "model_disabled", 409)
        if not quota_available((provider.state.get("plan") or {}).get("remaining")):
            raise ProviderError("该账号没有可用额度。", "quota_empty", 409)
        if body.get("freeOnly") and not is_free_model(item):
            raise ProviderError("计费信息已变化，已跳过该模型。", "billing_changed", 409)
        with self._lock:
            if ref in self._active or len(self._active) >= 2:
                raise ProviderError("仍有测试请求在处理，请稍后重试。", "check_busy", 429)
            self._active.add(ref)

        started = time.monotonic()
        result = {"model": ref, "ok": False, "prompt_tokens": 0, "completion_tokens": 0}

        def worker(result):
            try:
                with request_deadline(self.timeout):
                    problem = _check_reply(provider, model_id, result)
                if problem:
                    result["label"], result["message"] = problem
                else:
                    result.update(ok=True, label="连通", message="已收到文字回复。")
            except Exception as exc:
                result["label"], result["message"] = _failure(exc)
                if getattr(exc, "status", 0):
                    result["message"] = "HTTP %s · %s" % (exc.status, result["message"])
            finally:
                with self._lock:
                    self._active.discard(ref)

        # Adapters include blocking CLIs. Limit wait time and outstanding work even if one stalls.
        thread = threading.Thread(target=worker, args=(result,), daemon=True, name="model-check")
        try:
            thread.start()
        except RuntimeError:
            with self._lock:
                self._active.discard(ref)
            raise ProviderError("暂时无法开始测试，请稍后再试。", "check_busy", 503) from None
        thread.join(self.timeout)
        if thread.is_alive():
            result = dict(model=ref, ok=False, label="请求超时", message="等待超时，上游可能仍在处理请求。")
        result["durationMs"] = round((time.monotonic() - started) * 1000)
        self.record({"endpoint": "model-check", "model": ref, "provider": key, "stream": True,
                     "status": "ok" if result["ok"] else "error", "duration": result["durationMs"] / 1000,
                     "prompt_tokens": result.get("prompt_tokens", 0), "completion_tokens": result.get("completion_tokens", 0),
                     "error": "" if result["ok"] else result["label"]})
        return result
