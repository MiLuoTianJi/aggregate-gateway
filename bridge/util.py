"""HTTP / SSE / 通用小工具。只依赖标准库。"""
from __future__ import annotations

import json
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from contextvars import ContextVar

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class ProviderError(RuntimeError):
    """面向用户的可读错误（不包含凭据）。"""

    def __init__(self, message, code="provider_error", status=0, hint=""):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.hint = hint


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """上游凭据不跟随重定向，避免泄露到其他主机。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def now_ms():
    return int(time.time() * 1000)


def new_id(prefix=""):
    return prefix + uuid.uuid4().hex


def mask_secret(value, keep=4):
    if not isinstance(value, str) or not value:
        return ""
    if len(value) <= keep * 2 + 2:
        return "•" * len(value)
    return value[:keep] + "…" + value[-keep:]


def mask_text(text, limit=600):
    """从错误文本中抹掉疑似令牌，再截断。"""
    if not isinstance(text, str):
        text = str(text)
    text = re.sub(r"eyJ[A-Za-z0-9_\-.]{16,}", "[凭据已隐藏]", text)
    text = re.sub(r"(?i)bearer\s+[A-Za-z0-9_\-.]{10,}", "Bearer [凭据已隐藏]", text)
    text = re.sub(r"\b(sk|gx|oc|ak)-[A-Za-z0-9_\-]{12,}", "[凭据已隐藏]", text)
    text = re.sub(r"\b(st|rt)_[A-Za-z0-9_\-]{12,}", "[凭据已隐藏]", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


_request_deadline = ContextVar("request_deadline", default=None)


@contextmanager
def request_deadline(seconds):
    """Bound network waits in this check only, including protocol negotiation."""
    token = _request_deadline.set(time.monotonic() + seconds)
    try:
        yield
    finally:
        _request_deadline.reset(token)


def _remaining_timeout(timeout):
    deadline = _request_deadline.get()
    if deadline is None:
        return timeout
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("Request timed out")
    return min(timeout, left)


def _opener():
    # 使用系统代理设置（与桌面客户端一致），但拒绝跨主机重定向。
    return urllib.request.build_opener(NoRedirectHandler())


def http_request(method, url, headers=None, body=None, timeout=30, max_bytes=8 * 1024 * 1024):
    """发起 HTTP 请求，返回 (status, headers, bytes)。HTTP 错误码不抛异常。"""
    data = None
    if body is not None:
        if isinstance(body, (bytes, bytearray)):
            data = bytes(body)
        elif isinstance(body, str):
            data = body.encode("utf-8")
        else:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req_headers = {"User-Agent": DEFAULT_UA, "Accept": "application/json, text/plain, */*"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method.upper())
    try:
        with _opener().open(req, timeout=_remaining_timeout(timeout)) as resp:
            raw = resp.read(max_bytes)
            return resp.status, dict(resp.headers.items()), raw
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(max_bytes)
        except Exception:
            raw = b""
        return exc.code, dict(exc.headers.items()) if exc.headers else {}, raw
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise ProviderError(
            "网络连接失败：无法连接到上游服务。请检查网络或代理后重试。",
            code="network_error",
            hint=mask_text(reason, 160),
        ) from None


def http_json(method, url, headers=None, body=None, timeout=30):
    """返回 (status, parsed_json_or_text)。"""
    status, resp_headers, raw = http_request(method, url, headers=headers, body=body, timeout=timeout)
    text = raw.decode("utf-8", "replace")
    try:
        return status, json.loads(text) if text.strip() else None
    except ValueError:
        return status, text


def describe_http_error(status, payload, provider_label="上游"):
    """把 HTTP 状态与响应体变成一句用户能看懂的话。"""
    detail = ""
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            err = err.get("message")
        detail = (
            payload.get("message")
            or payload.get("msg")
            or payload.get("error_description")
            or (err if isinstance(err, str) else "")
            or ""
        )
    elif isinstance(payload, str):
        if "<html" in payload.lower() or "<!doctype" in payload.lower() or "apisix" in payload.lower():
            detail = ""
        else:
            detail = re.sub(r"<[^>]+>", " ", payload)
    detail = mask_text(detail, 200)
    if status == 401:
        msg = "%s 返回 401：登录已过期或凭据无效，请在对应客户端重新登录后再读取。" % provider_label
    elif status == 403:
        msg = "%s 返回 403：账号无权访问或请求被风控拦截。" % provider_label
    elif status == 429:
        msg = "%s 返回 429：请求过于频繁或额度不足，请稍后再试。" % provider_label
    elif status == 404:
        msg = "%s 返回 404：接口不存在，客户端版本可能已变更。" % provider_label
    elif status >= 500:
        msg = "%s 返回 %s：上游服务暂时不可用，请稍后重试。" % (provider_label, status)
    else:
        msg = "%s 返回 HTTP %s。" % (provider_label, status)
    if detail:
        msg += "（%s）" % detail
    return msg


def iter_sse(byte_lines):
    """把上游字节行流解析成 (event, data_str) 序列。"""
    event, data = None, []
    for raw in byte_lines:
        if _request_deadline.get() is not None:
            _remaining_timeout(1)
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if not line:
            if data:
                yield event or "message", "\n".join(data)
            event, data = None, []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())
    if data:
        yield event or "message", "\n".join(data)


@contextmanager
def open_stream(method, url, headers=None, body=None, timeout=120):
    """打开流式响应；产出 (status, headers, line_iterator)。调用方负责读取。"""
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if not isinstance(body, (bytes, bytearray)) else bytes(body)
    req_headers = {"User-Agent": DEFAULT_UA}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method.upper())
    try:
        resp = _opener().open(req, timeout=_remaining_timeout(timeout))
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(65536)
        except Exception:
            raw = b""
        text = raw.decode("utf-8", "replace")
        try:
            payload = json.loads(text) if text.strip() else None
        except ValueError:
            payload = text
        raise ProviderError(
            describe_http_error(exc.code, payload),
            code="upstream_http_%s" % exc.code,
            status=exc.code,
        ) from None
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
        raise ProviderError(
            "无法连接到上游模型服务，请检查网络或代理。",
            code="network_error",
            hint=mask_text(getattr(exc, "reason", exc), 160),
        ) from None
    try:
        yield resp.status, dict(resp.headers.items()), resp
    finally:
        try:
            resp.close()
        except Exception:
            pass


def read_json_stream(resp, limit=4 * 1024 * 1024):
    """非 SSE 的普通响应：读出并解析 JSON。"""
    raw = resp.read(limit)
    text = raw.decode("utf-8", "replace")
    try:
        return json.loads(text) if text.strip() else None
    except ValueError:
        return text


def parse_json_text(text):
    try:
        return json.loads(text) if isinstance(text, str) and text.strip() else None
    except ValueError:
        return None


def join_url(base, path):
    return base.rstrip("/") + "/" + path.lstrip("/")


def same_origin(url, allowed_hosts):
    try:
        host = urllib.parse.urlsplit(url).hostname or ""
    except ValueError:
        return False
    return host.lower() in {h.lower() for h in allowed_hosts}
