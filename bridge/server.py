"""聚合网关 本地服务：管理 API + 模型网关 + 静态控制台。"""
from __future__ import annotations

import hmac
import json
import mimetypes
import os
import secrets
import threading
import time
import urllib.parse
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__
from . import cc_switch
from . import codex_config
from . import login as login_center
from .gateway import GatewayError, Router, anthropic_to_chat, chat_to_anthropic
from .model_checks import ModelChecks
from .providers.base import parse_model_ids
from .providers.catalog import add_registered_agent
from .providers.custom import create_custom_provider
from .task_hub import TaskHub
from .util import ProviderError, mask_text, new_id

WEB_DIR = Path(__file__).resolve().parent / "web"


class BridgeServer:
    def __init__(self, store, manager, host="127.0.0.1", port=18792):
        if host != "127.0.0.1":
            raise ValueError("聚合网关只允许监听 127.0.0.1。")
        self.store = store
        self.manager = manager
        self.host, self.port = host, port
        self.api_key = store.local_api_key()
        self.admin_token = secrets.token_urlsafe(24)
        self.logs = deque(maxlen=300)
        for entry in store.load_logs()[-150:]:
            self.logs.append(entry)
        self._first_chunks = {}
        self.router = Router(manager, log=self.record)
        self.task_hub = TaskHub(manager)
        self.model_checks = ModelChecks(manager, self.record)
        self.started_at = time.time()
        self.auto_connecting = False
        self.request_count = 0
        self._lock = threading.Lock()
        self._server = None
        self._thread = None

    # ---------------- 日志 ----------------
    def record(self, entry):
        entry = dict(entry)
        entry.setdefault("time", time.strftime("%Y-%m-%d %H:%M:%S"))
        with self._lock:
            self.logs.append(entry)
            self.request_count += 1
        try:
            self.store.append_log(entry, limit=200)
        except Exception:
            pass

    def clear_logs(self):
        with self._lock:
            self.logs.clear()
        self.store.clear_logs()

    # ---------------- 状态 ----------------
    def public_state(self):
        providers = []
        for provider in self.manager.ordered():
            state = dict(provider.state)
            state.pop("scan", None)
            providers.append(state)
        models = self.manager.public_models()
        codex_path = codex_config.default_config_path()
        try:
            codex_applied = codex_config.load_restore_record(codex_path) is not None
        except Exception:
            codex_applied = False
        return {
            "version": __version__,
            "gateway": {
                "host": self.host, "port": self.port, "running": self._server is not None,
                "baseUrl": "http://%s:%d/v1" % (self.host, self.port),
                "rootUrl": "http://%s:%d" % (self.host, self.port),
                "apiKey": self.api_key, "requests": self.request_count,
                "uptime": int(time.time() - self.started_at),
            },
            "providers": providers,
            "models": models,
            "logs": list(self.logs)[-120:][::-1],
            "settings": {"defaultModel": self.manager.settings.get("defaultModel") or ""},
            "codex": {"configPath": str(codex_path), "applied": codex_applied},
            "dataDir": str(self.store.root),
            "autoConnecting": self.auto_connecting,
            "routing": self.manager.routing_state(),
            "routeChain": self.manager.unified_route_state(),
            "recommendations": self.manager.recommendations(),
            "exposure": self.manager.exposure(),
        }

    # ---------------- 自动连接 ----------------
    def start_auto_connect(self):
        # 允许控制台在启动后主动触发一次完整扫描；用锁避免重复点击创建多个扫描线程。
        with self._lock:
            if self.auto_connecting:
                return False
            self.auto_connecting = True

        def work():
            try:
                self.manager.auto_connect_all()
            finally:
                with self._lock:
                    self.auto_connecting = False
        threading.Thread(target=work, daemon=True, name="auto-connect").start()
        return True

    # ---------------- 生命周期 ----------------
    def start(self):
        server_self = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            server_version = "AgentBridge/" + __version__

            def log_message(self, *_args):
                pass

            # ---------- 基础响应 ----------
            def _send(self, status, body=b"", content_type="application/json; charset=utf-8", extra=None):
                if isinstance(body, (dict, list)):
                    body = json.dumps(body, ensure_ascii=False).encode("utf-8")
                elif isinstance(body, str):
                    body = body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                if extra:
                    for key, value in extra.items():
                        self.send_header(key, value)
                self.end_headers()
                if body:
                    try:
                        self.wfile.write(body)
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                        pass

            def _json(self, status, value, extra=None):
                self._send(status, json.dumps(value, ensure_ascii=False).encode("utf-8"), extra=extra)

            def _error(self, status, message, code="error", kind="api_error"):
                self._json(status, {"error": {"message": message, "type": kind, "code": code}})

            def _gateway_error(self, status, message, code="error", kind="api_error"):
                self._json(status, {"error": {"message": message, "type": kind, "code": code}}, extra=self._cors())

            def _error_anthropic(self, status, message, code="api_error"):
                kind = server_self.anthropic_error_type(status)
                self._json(status, {"type": "error", "error": {"type": kind, "message": message, "code": code}},
                           extra=self._cors())

            def _cors(self):
                return {
                    "Access-Control-Allow-Origin": "*",
                    "Access-Control-Allow-Headers": "Authorization, Content-Type, x-api-key, anthropic-version, anthropic-beta",
                    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                }

            def _read_body(self, limit=16 * 1024 * 1024):
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = 0
                if length <= 0:
                    return None, 0
                if length > limit:
                    return None, length
                return self.rfile.read(length), length

            def _json_body(self):
                raw, length = self._read_body()
                if raw is None:
                    return None
                if not raw:
                    return {}
                try:
                    return json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeError):
                    return None

            # ---------- 鉴权 ----------
            def _gateway_auth_ok(self):
                auth = self.headers.get("Authorization") or ""
                key = self.headers.get("x-api-key") or ""
                if auth.lower().startswith("bearer "):
                    key = auth[7:].strip() or key
                return bool(key) and hmac.compare_digest(key.encode("utf-8"), server_self.api_key.encode("utf-8"))

            def _admin_ok(self):
                token = self.headers.get("X-Bridge-Token") or ""
                return bool(token) and hmac.compare_digest(token.encode("utf-8"), server_self.admin_token.encode("utf-8"))

            # ---------- 路由分发 ----------
            def do_OPTIONS(self):
                self._send(204, b"", content_type="text/plain", extra=self._cors())

            def do_GET(self):
                path = urllib.parse.urlsplit(self.path).path
                if path == "/health":
                    self._json(200, {"status": "ok", "version": __version__, "models": len(server_self.manager.public_models()),
                                     "providers": len([p for p in server_self.manager.providers.values() if p.state.get("status") == "connected"])})
                    return
                if path == "/v1/models":
                    if not self._gateway_auth_ok():
                        self._gateway_error(401, "Invalid API key.", "invalid_api_key", "authentication_error")
                        return
                    self._json(200, server_self.router.models_payload(), extra=self._cors())
                    return
                if path.startswith("/v1/models/"):
                    if not self._gateway_auth_ok():
                        self._gateway_error(401, "Invalid API key.", "invalid_api_key", "authentication_error")
                        return
                    model_id = urllib.parse.unquote(path[len("/v1/models/"):])
                    for item in server_self.router.models_payload()["data"]:
                        if item["id"] == model_id:
                            self._json(200, item, extra=self._cors())
                            return
                    self._gateway_error(404, "模型 %s 不存在或未启用。" % model_id, "model_not_found", "invalid_request_error")
                    return
                if path.startswith("/api/"):
                    if not self._admin_ok():
                        self._error(401, "管理会话已失效，请刷新页面。", "admin_unauthorized")
                        return
                    self._handle_admin_get(path)
                    return
                self._serve_static(path)

            def do_POST(self):
                path = urllib.parse.urlsplit(self.path).path
                if path in ("/v1/chat/completions", "/v1/responses", "/v1/messages"):
                    if not self._gateway_auth_ok():
                        if path == "/v1/messages":
                            self._error_anthropic(401, "Invalid API key.", "invalid_api_key")
                        else:
                            self._gateway_error(401, "Invalid API key.", "invalid_api_key", "authentication_error")
                        return
                    self._handle_gateway(path)
                    return
                if path.startswith("/api/"):
                    if not self._admin_ok():
                        self._error(401, "管理会话已失效，请刷新页面。", "admin_unauthorized")
                        return
                    body = self._json_body()
                    if body is None:
                        self._error(400, "请求体不是有效的 JSON。", "invalid_json")
                        return
                    self._handle_admin_post(path, body)
                    return
                self._error(404, "Not found.", "not_found")

            def do_DELETE(self):
                path = urllib.parse.urlsplit(self.path).path
                if path.startswith("/api/"):
                    if not self._admin_ok():
                        self._error(401, "管理会话已失效，请刷新页面。", "admin_unauthorized")
                        return
                    self._handle_admin_delete(path)
                    return
                self._error(404, "Not found.", "not_found")

            # ---------- 静态文件 ----------
            def _serve_static(self, path):
                if path in ("/", "/index.html"):
                    try:
                        html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
                    except OSError:
                        self._error(500, "控制台页面缺失。", "static_missing")
                        return
                    html = html.replace("__ADMIN_TOKEN__", server_self.admin_token).replace("__VERSION__", __version__)
                    self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
                    return
                safe = os.path.normpath(path.lstrip("/"))
                if safe.startswith("..") or os.path.isabs(safe):
                    self._error(404, "Not found.", "not_found")
                    return
                base = WEB_DIR
                if safe == "app-icon.svg":
                    base = WEB_DIR.parents[1]
                    if not (base / safe).is_file():
                        base = WEB_DIR
                target = (base / safe).resolve()
                if base.resolve() not in target.parents or not target.is_file():
                    self._error(404, "Not found.", "not_found")
                    return
                ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                    ctype += "; charset=utf-8"
                self._send(200, target.read_bytes(), ctype)

            # ---------- 管理 API ----------
            def _handle_admin_get(self, path):
                if path == "/api/state":
                    self._json(200, server_self.public_state())
                    return
                if path == "/api/tasks":
                    tasks = server_self.task_hub.list_tasks()
                    self._json(200, {"tasks": tasks,
                                     "active": sum(1 for task in tasks if task["status"] in ("queued", "running"))})
                    return
                if path.startswith("/api/tasks/"):
                    task_id = urllib.parse.unquote(path[len("/api/tasks/"):])
                    task = server_self.task_hub.get_task(task_id)
                    if task is None:
                        self._error(404, "没有找到这条任务记录。", "task_not_found")
                    else:
                        self._json(200, {"task": task})
                    return
                if path == "/api/codex/status":
                    self._json(200, server_self.public_state()["codex"])
                    return
                self._error(404, "未知的管理接口。", "not_found")

            def _handle_admin_post(self, path, body):
                parts = [urllib.parse.unquote(p) for p in path.split("/") if p]
                if path == "/api/tasks":
                    try:
                        self._json(202, {"task": server_self.task_hub.create(body)})
                    except ProviderError as exc:
                        self._error(exc.status or 400, exc.message, exc.code)
                    except Exception as exc:
                        self._error(500, "任务提交失败：%s" % mask_text(exc, 180), "task_internal_error")
                    return
                if path == "/api/models/test":
                    try:
                        self._json(200, server_self.model_checks.run(body))
                    except ProviderError as exc:
                        self._error(exc.status or 400, exc.message, exc.code)
                    return
                # 控制台的“扫描本机 Agent”按钮。扫描会在后台执行，前端通过 /api/state
                # 观察 autoConnecting 状态并在完成后读取更新后的 provider/model 列表。
                if path == "/api/scan":
                    started = server_self.start_auto_connect()
                    self._json(200, {
                        "started": bool(started),
                        "autoConnecting": bool(server_self.auto_connecting),
                    })
                    return
                # /api/providers/<key>/<action>
                if len(parts) >= 4 and parts[1] == "providers":
                    key, action = parts[2], parts[3]
                    provider = server_self.manager.get(key)
                    if provider is None:
                        self._error(404, "未找到该产品：%s" % key, "provider_not_found")
                        return
                    try:
                        result = server_self.admin_provider_action(provider, action, body)
                        self._json(200, result)
                    except ProviderError as exc:
                        self._error(400, exc.message, exc.code)
                    except Exception as exc:
                        self._error(500, "操作失败：%s" % mask_text(exc, 200), "internal_error")
                    return
                if path == "/api/providers" and parts == ["api", "providers"]:
                    try:
                        provider = create_custom_provider(server_self.manager, body)
                        self._json(200, {"key": provider.key, "state": provider.state})
                    except ProviderError as exc:
                        self._error(400, exc.message, exc.code)
                    return
                if path == "/api/pick-file":
                    path_value = server_self.store.pick_file(title=str(body.get("title") or "选择应用程序"))
                    self._json(200, {"path": path_value})
                    return
                if path == "/api/playground":
                    try:
                        result = server_self.playground(body)
                        self._json(200, result)
                    except GatewayError as exc:
                        self._error(exc.status, exc.message, exc.code, "gateway_error")
                    except ProviderError as exc:
                        self._error(exc.status or 400, exc.message, exc.code, "gateway_error")
                    except Exception as exc:
                        self._error(500, "测试失败：%s" % mask_text(exc, 200), "internal_error")
                    return
                if path == "/api/settings":
                    model = str(body.get("defaultModel") or "").strip()
                    server_self.manager.settings["defaultModel"] = model
                    server_self.manager.store.save_settings(server_self.manager.settings)
                    self._json(200, {"ok": True})
                    return
                if path == "/api/exposure":
                    self._json(200, {"exposure": server_self.manager.set_exposure(body)})
                    return
                if path == "/api/routing":
                    try:
                        self._json(200, server_self.manager.set_routing_policy(body))
                    except ProviderError as exc:
                        self._error(exc.status or 400, exc.message, exc.code)
                    return
                if path == "/api/routing/chain":
                    try:
                        self._json(200, {"unified": server_self.manager.set_route_chain(body.get("models"))})
                    except ProviderError as exc:
                        self._error(exc.status or 400, exc.message, exc.code)
                    return
                if path == "/api/routing/health/reset":
                    server_self.manager.reset_route_health()
                    self._json(200, {"chain": server_self.manager.unified_route_state()})
                    return
                if path == "/api/routing/health/requeue":
                    ref = str(body.get("publicId") or "").strip()
                    if not ref:
                        self._error(400, "请指定要重新加入队列的模型。", "bad_requeue_ref")
                        return
                    restored = server_self.manager.requeue_route_health(ref)
                    self._json(200, {
                        "ok": bool(restored),
                        "publicId": ref,
                        "message": ("已将 %s 重新加入调用队列。" % ref) if restored else ("%s 当前未处于停用状态。" % ref),
                        "chain": server_self.manager.unified_route_state(),
                    })
                    return
                if path == "/api/agents/register":
                    try:
                        name = str(body.get("name") or "").strip()
                        if not 1 <= len(name) <= 40:
                            raise ProviderError("请输入 1 到 40 个字符的产品名称。", code="bad_agent_name", status=400)
                        website = str(body.get("website") or "").strip()
                        if website and not website.startswith("https://"):
                            raise ProviderError("官网地址需以 https:// 开头。", code="bad_agent_website", status=400)
                        entry_key = add_registered_agent(server_self.manager, name, website=website, note=str(body.get("note") or "").strip()[:160])["key"]
                        self._json(200, {"key": entry_key, "state": server_self.manager.summary()})
                    except ProviderError as exc:
                        self._error(exc.status or 400, exc.message, exc.code)
                    return
                if path == "/api/routing/refresh":
                    self._json(200, server_self.manager.regenerate_routing())
                    return
                if path == "/api/routing/reset":
                    server_self.manager.route_events = []
                    server_self.manager.store.save_routing_events([])
                    self._json(200, {"ok": True})
                    return
                if path == "/api/dynamic/reload":
                    server_self.manager._register_builtin()
                    self._json(200, {"providers": server_self.manager.summary()})
                    return
                if path == "/api/key/reset":
                    server_self.api_key = server_self.store.reset_local_api_key()
                    self._json(200, {"apiKey": server_self.api_key})
                    return
                if path == "/api/logs/clear":
                    server_self.clear_logs()
                    self._json(200, {"ok": True})
                    return
                if path == "/api/codex/apply":
                    try:
                        result = server_self.apply_codex(body)
                        self._json(200, result)
                    except Exception as exc:
                        self._error(400, mask_text(exc, 300), "codex_config_failed")
                    return
                if path == "/api/codex/restore":
                    try:
                        self._json(200, {"restored": server_self.restore_codex()})
                    except Exception as exc:
                        self._error(400, mask_text(exc, 300), "codex_restore_failed")
                    return
                if path == "/api/cc-switch/import":
                    try:
                        apps = body.get("apps") if isinstance(body.get("apps"), list) else ["codex"]
                        slugs = body.get("slugs") if isinstance(body.get("slugs"), list) else None
                        self._json(200, cc_switch.import_provider_to_cc_switch(
                            server_self.manager, apps=apps, include_exposed=True,
                            server=server_self, slugs=slugs))
                    except ProviderError as exc:
                        self._error(exc.status or 400, exc.message, exc.code)
                    except Exception as exc:
                        self._error(400, mask_text(exc, 300), "cc_switch_import_failed")
                    return
                self._error(404, "未知的管理接口。", "not_found")

            def _handle_admin_delete(self, path):
                parts = [urllib.parse.unquote(p) for p in path.split("/") if p]
                if len(parts) == 3 and parts[1] == "providers":
                    key = parts[2]
                    provider = server_self.manager.get(key)
                    if provider is None:
                        self._error(404, "未找到该产品。", "provider_not_found")
                        return
                    if provider.builtin:
                        self._error(400, "内置产品不能删除，可以断开连接。", "not_deletable")
                        return
                    server_self.manager.remove(key)
                    self._json(200, {"ok": True})
                    return
                self._error(404, "未知的管理接口。", "not_found")

            # ---------- 网关 ----------
            def _handle_gateway(self, path):
                body = self._json_body()
                if not isinstance(body, dict):
                    if path == "/v1/messages":
                        self._error_anthropic(400, "请求体必须是有效的 JSON 对象。", "invalid_json")
                    else:
                        self._gateway_error(400, "请求体不是有效的 JSON 对象。", "invalid_json", "invalid_request_error")
                    return
                started = time.time()
                first_output_at = None
                endpoint = path.rsplit("/", 1)[-1]
                requested_model = str(body.get("model") or "")
                model_label = requested_model
                routed_model = ""
                provider_label = ""
                stream_mode = bool(body.get("stream"))
                status_label = "ok"
                status_code = 200
                error_label = ""
                tokens = {}
                http_headers = {k.lower(): v for k, v in self.headers.items()}
                app_label = (http_headers.get("user-agent") or http_headers.get("x-app") or "API 客户端").split("/")[0][:40] or "API 客户端"
                reasoning_effort = str(body.get("reasoning_effort") or (body.get("reasoning") or {}).get("effort") or (body.get("thinking") or {}).get("budget_tokens") or "")

                def note_first_chunk():
                    nonlocal first_output_at
                    if first_output_at is None:
                        first_output_at = time.time()

                def clean_chunk(chunk):
                    nonlocal routed_model
                    if chunk.get("_routed_model"):
                        routed_model = chunk["_routed_model"]
                    return {k: v for k, v in chunk.items() if not str(k).startswith("_")}

                try:
                    if path == "/v1/chat/completions":
                        provider, model_id, public_model, stream = server_self.router.chat_stream(body)
                        provider_label = provider.key
                        model_label = public_model
                        if stream_mode:
                            self._start_sse()
                            for chunk in stream:
                                if chunk.get("usage"):
                                    tokens = chunk["usage"]
                                for choice in chunk.get("choices") or []:
                                    delta = choice.get("delta") or {}
                                    if delta.get("content") or delta.get("reasoning_content") or delta.get("tool_calls"):
                                        note_first_chunk()
                                        break
                                self._write_sse_data(clean_chunk(chunk))
                            self._write_raw(b"data: [DONE]\n\n")
                        else:
                            chunks = [clean_chunk(c) for c in stream]
                            for c in chunks:
                                if c.get("choices"):
                                    note_first_chunk()
                            completion = server_self.router.chat_from_chunks(chunks, public_model)
                            tokens = completion.get("usage") or {}
                            self._json(200, completion, extra=self._cors())
                    elif path == "/v1/responses":
                        events, holder = server_self.router.responses(body)
                        if stream_mode:
                            self._start_sse()
                            for event in events:
                                if event.get("type") in ("response.output_item.added", "response.output_text.delta"):
                                    note_first_chunk()
                                self._write_sse_event(event["type"], event)
                            final = holder.get("response") or {}
                        else:
                            final = None
                            for event in events:
                                if event["type"] in ("response.completed", "response.incomplete", "response.failed"):
                                    final = event["response"]
                            final = final or {"status": "failed", "error": {"message": "no response"}}
                            self._json(502 if final.get("status") == "failed" else 200, final, extra=self._cors())
                        model_label = (final or {}).get("model") or model_label
                        routed_model = holder.get("routed_model") or routed_model
                        chat_u = (holder.get("response") or {}).get("_chat_usage")
                        if chat_u:
                            tokens = chat_u
                        else:
                            u = (final or {}).get("usage") or {}
                            details_in = u.get("input_tokens_details") or {}
                            details_out = u.get("output_tokens_details") or {}
                            tokens = {"prompt_tokens": u.get("input_tokens", 0), "completion_tokens": u.get("output_tokens", 0),
                                      "prompt_tokens_details": {"cached_tokens": details_in.get("cached_tokens", 0)},
                                      "completion_tokens_details": {"reasoning_tokens": details_out.get("reasoning_tokens", 0)}}
                        if final and final.get("status") == "failed":
                            status_label = "failed"
                            status_code = 502
                            error_label = ((final.get("error") or {}).get("message") or "")[:200]
                    elif path == "/v1/messages":
                        chat_body = anthropic_to_chat(body)
                        model_label = chat_body.get("model") or model_label
                        provider, model_id, public_model, stream = server_self.router.chat_stream(chat_body)
                        provider_label = provider.key
                        if stream_mode:
                            self._start_sse()
                            stats = {}
                            for event, data in server_self.anthropic_events(stream, model_label, stats):
                                if event == "error":
                                    status_label = "error"
                                    status_code = 502
                                    error_label = str((data.get("error") or {}).get("message") or "")[:200]
                                elif event in ("content_block_delta", "content_block_start"):
                                    note_first_chunk()
                                self._write_sse_event(event, data)
                            tokens = stats.get("usage") or tokens
                            if stats.get("routed_model"):
                                routed_model = stats["routed_model"]
                        else:
                            chunks = [clean_chunk(c) for c in stream]
                            completion = server_self.router.chat_from_chunks(chunks, public_model)
                            tokens = completion.get("usage") or {}
                            message = chat_to_anthropic(completion, model_label)
                            self._json(200, message, extra=self._cors())
                except GatewayError as exc:
                    status_label = "error"
                    status_code = exc.status or 502
                    error_label = exc.message[:200]
                    if getattr(self, "_sse_started", False):
                        try:
                            self._write_stream_error(path, exc.message, exc.code)
                        except Exception:
                            pass
                    elif path == "/v1/messages":
                        self._error_anthropic(exc.status, exc.message, exc.code)
                    else:
                        self._gateway_error(exc.status, exc.message, exc.code, "gateway_error")
                except ProviderError as exc:
                    status_label = "error"
                    status_code = exc.status or 502
                    error_label = exc.message[:200]
                    if getattr(self, "_sse_started", False):
                        try:
                            self._write_stream_error(path, exc.message, exc.code)
                        except Exception:
                            pass
                    elif path == "/v1/messages":
                        self._error_anthropic(exc.status or 502, exc.message, exc.code)
                    else:
                        self._gateway_error(exc.status or 502, exc.message, exc.code, "gateway_error")
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    status_label = "disconnected"
                except Exception as exc:
                    status_label = "error"
                    status_code = 500
                    error_label = mask_text(exc, 200)
                    if getattr(self, "_sse_started", False):
                        try:
                            self._write_stream_error(path, "网关内部错误：%s" % error_label, "internal_error")
                        except Exception:
                            pass
                    elif path == "/v1/messages":
                        self._error_anthropic(500, "网关内部错误：%s" % error_label, "internal_error")
                    else:
                        self._gateway_error(500, "网关内部错误：%s" % error_label, "internal_error", "gateway_error")
                finally:
                    self.close_connection = True
                    tokens = tokens or {}
                    details_in = tokens.get("prompt_tokens_details") or {}
                    details_out = tokens.get("completion_tokens_details") or {}
                    cached_tokens = tokens.get("cached_tokens", details_in.get("cached_tokens", tokens.get("prompt_cache_hit_tokens", 0))) or 0
                    cache_write_tokens = tokens.get("cache_creation_input_tokens", tokens.get("cache_write_tokens", 0)) or 0
                    reasoning_tokens = details_out.get("reasoning_tokens", 0) or 0
                    actual_ref = routed_model or model_label
                    actual_provider = actual_ref.split("/", 1)[0] if "/" in actual_ref else provider_label
                    actual_model = actual_ref.split("/", 1)[1] if "/" in actual_ref else actual_ref
                    billing = ""
                    for m in server_self.manager.public_models(include_disabled=True):
                        if m.get("publicId") == actual_ref:
                            billing = "免费" if m.get("free") else (m.get("billing") or ("倍率 ×%s" % m.get("multiplier") if m.get("multiplier") is not None else "计费未知"))
                            break
                    duration = round(time.time() - started, 2)
                    first_latency = round(first_output_at - started, 2) if first_output_at is not None else None
                    completion_tokens = tokens.get("completion_tokens", 0) or 0
                    gen_seconds = max(0.01, (time.time() - first_output_at)) if first_output_at is not None else max(0.01, duration)
                    tps = round(completion_tokens / gen_seconds, 1) if completion_tokens else 0
                    entry = {
                        "time": time.strftime("%Y-%m-%d %H:%M:%S"), "endpoint": "/v1/" + endpoint,
                        "model": model_label, "routed_model": actual_ref, "model_name": actual_model,
                        "provider": provider_label, "provider_name": actual_provider, "stream": stream_mode,
                        "app": app_label, "reasoning_effort": reasoning_effort or "—",
                        "status": status_label, "status_code": status_code, "duration": duration,
                        "first_latency": first_latency, "tps": tps,
                        "prompt_tokens": tokens.get("prompt_tokens", 0) or 0,
                        "completion_tokens": completion_tokens,
                        "cached_tokens": cached_tokens, "cache_write_tokens": cache_write_tokens,
                        "reasoning_tokens": reasoning_tokens, "billing": billing,
                        "error": error_label,
                    }
                    if status_label != "ok" or getattr(self, "_sse_started", False) or not stream_mode:
                        server_self.record(entry)

            def _start_sse(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.send_header("X-Accel-Buffering", "no")
                for key, value in self._cors().items():
                    self.send_header(key, value)
                self.end_headers()
                self._sse_started = True
                self.close_connection = True

            def _write_raw(self, data: bytes):
                try:
                    self.wfile.write(data)
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    raise

            def _write_sse_data(self, chunk):
                self._write_raw(("data: " + json.dumps(chunk, ensure_ascii=False, separators=(",", ":")) + "\n\n").encode("utf-8"))

            def _write_sse_event(self, event, data):
                payload = "event: %s\ndata: %s\n\n" % (event, json.dumps(data, ensure_ascii=False, separators=(",", ":")))
                self._write_raw(payload.encode("utf-8"))

            def _write_stream_error(self, path, message, code):
                if path == "/v1/chat/completions":
                    self._write_sse_data({"error": {"message": message, "type": "upstream_error", "code": code}})
                    self._write_raw(b"data: [DONE]\n\n")
                elif path == "/v1/messages":
                    kind = server_self.anthropic_error_type(502)
                    self._write_sse_event("error", {"type": "error", "error": {"type": kind, "message": message, "code": code}})
                elif path == "/v1/responses":
                    self._write_sse_event("error", {"type": "error", "code": code, "message": message})

        class Server(ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = False

        self._server = Server((self.host, self.port), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.2},
                                        daemon=True, name="agent-bridge-server")
        self._thread.start()
        return self

    def stop(self):
        server, self._server = self._server, None
        if server:
            server.shutdown()
            server.server_close()
        if self._thread:
            self._thread.join(timeout=2)
            self._thread = None
        self.task_hub.close()

    # ---------------- 管理动作实现 ----------------
    def admin_provider_action(self, provider, action, body):
        if action == "connect":
            mode = str(body.get("mode") or "auto")
            manual = {k: body.get(k) for k in ("appPath", "token", "baseUrl", "apiUrl", "platformUrl", "uid",
                                               "nickname", "jwt", "deviceId", "machineId", "name", "authHeader",
                                               "authPrefix", "cliPath", "protocol")
                      if body.get(k) not in (None, "")}
            if body.get("codexCompat") is not None:
                manual["codexCompat"] = bool(body.get("codexCompat"))
            if body.get("authPrefix") == "":
                manual["authPrefix"] = ""
            if body.get("modelIds") is not None:
                manual["modelIds"] = parse_model_ids(body.get("modelIds"))
            cfg = provider.config()
            if mode == "manual":
                cfg["mode"] = "manual"
            else:
                cfg["mode"] = "auto"
                cfg.pop("useManual", None)
            provider.save_config()
            state = provider.connect(mode, manual)
            if state.get("status") != "connected":
                raise ProviderError(state.get("error") or "连接失败。", "connect_failed")
            return {"state": state}
        if action == "disconnect":
            cfg = provider.config()
            cfg["mode"] = "auto"
            cfg.pop("useManual", None)
            provider.save_config()
            if not provider.builtin:
                return {"state": provider.reset()}
            return {"state": provider.reset()}
        if action == "refresh":
            state = provider.refresh()
            return {"state": state}
        if action == "models":
            model_id = str(body.get("modelId") or "")
            enabled = bool(body.get("enabled", True))
            if not model_id:
                raise ProviderError("缺少 modelId。", "bad_request")
            cfg = provider.config()
            disabled = set(cfg.get("disabledModels") or [])
            if enabled:
                disabled.discard(model_id)
            else:
                disabled.add(model_id)
            cfg["disabledModels"] = sorted(disabled)
            provider.save_config()
            for model in provider.state.get("models", []):
                if model["id"] == model_id:
                    model["enabled"] = enabled and model.get("callable", True) is not False
            return {"state": provider.state}
        if action == "manual-models":
            ids = parse_model_ids(body.get("modelIds") or "")
            cfg = provider.config()
            cfg["manualModels"] = ids
            provider.save_config()
            existing = {m["id"] for m in provider.state.get("models", [])}
            for model_id in ids:
                if model_id not in existing:
                    provider.state.setdefault("models", []).append({
                        "id": model_id, "name": model_id, "provider": provider.key, "billing": "手动添加",
                        "tools": provider.supports_tools, "enabled": True, "images": False, "reasoning": False, "note": "",
                    })
            return {"state": provider.state}
        if action == "remove-model":
            model_id = str(body.get("modelId") or "")
            cfg = provider.config()
            ids = [x for x in (cfg.get("manualModels") or []) if x != model_id]
            cfg["manualModels"] = ids
            provider.save_config()
            provider.state["models"] = [m for m in provider.state.get("models", []) if m["id"] != model_id]
            return {"state": provider.state}
        if action == "login-plan":
            return {"plan": login_center.login_plan(provider)}
        if action == "login-launch":
            return login_center.launch_login(provider)
        if action == "login-status":
            current = login_center.credential_fingerprint(provider)
            baseline = body.get("baseline")
            changed = login_center.fingerprint_changed(baseline, current)
            result = {
                "fingerprint": current["fingerprint"],
                "envPresent": current["envPresent"],
                "changed": changed,
                "status": provider.state.get("status"),
                "connected": provider.state.get("status") == "connected",
            }
            # 凭据发生变化且尚未连接时，自动接管：用官方登录态重新连接。
            if changed and not result["connected"]:
                try:
                    state = provider.connect("auto")
                    result["status"] = state.get("status")
                    result["connected"] = state.get("status") == "connected"
                    result["autoConnected"] = result["connected"]
                    if not result["connected"]:
                        result["message"] = state.get("error") or "检测到凭据变化，但连接失败。"
                except Exception as exc:
                    result["message"] = "自动连接失败：%s" % mask_text(exc, 160)
            return result
        raise ProviderError("未知操作：%s" % action, "unknown_action")

    def playground(self, body):
        model = str(body.get("model") or "").strip()
        prompt = str(body.get("prompt") or "").strip()
        if not model or not prompt:
            raise ProviderError("请选择模型并输入测试内容。", "bad_request")
        started = time.time()
        direct = None
        if model != "free" and "/" in model:
            key, model_id = model.split("/", 1)
            provider = self.manager.get(key)
            item = next((m for m in (provider.state.get("models") or []) if m.get("id") == model_id), None) if provider else None
            if provider and provider.state.get("status") == "connected" and item and item.get("enabled", True) and item.get("callable", True) is not False:
                direct = (provider, model_id)
        if direct:
            provider, model_id = direct
            payload = self.router.prepare_chat_payload({"messages": [{"role": "user", "content": prompt}],
                                                       "max_tokens": int(body.get("max_tokens") or 512),
                                                       "temperature": 0.3}, provider, model_id, model)
            completion = provider.chat(payload, model_id)
        else:
            completion = self.router.chat({"model": model, "messages": [{"role": "user", "content": prompt}],
                                           "max_tokens": int(body.get("max_tokens") or 512), "temperature": 0.3})
        choice = (completion.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        result = {
            "model": completion.get("model") or model,
            "requested": model,
            "routed": bool(completion.get("model") and completion.get("model") != model),
            "content": message.get("content") or "",
            "reasoning": message.get("reasoning_content") or "",
            "finish_reason": choice.get("finish_reason"),
            "usage": completion.get("usage") or {},
            "duration": round(time.time() - started, 2),
            "recommendations": self.manager.recommendations(),
        }
        self.record({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "endpoint": "playground", "model": result["model"],
                     "provider": model.split("/", 1)[0] if "/" in model else "", "stream": False,
                     "status": "ok", "duration": result["duration"],
                     "prompt_tokens": (result["usage"] or {}).get("prompt_tokens", 0),
                     "completion_tokens": (result["usage"] or {}).get("completion_tokens", 0), "error": ""})
        return result

    # ---------------- Anthropic 流式 ----------------
    @staticmethod
    def anthropic_error_type(status):
        return {
            400: "invalid_request_error", 401: "authentication_error", 403: "permission_error",
            404: "not_found_error", 413: "request_too_large", 429: "rate_limit_error",
            529: "overloaded_error",
        }.get(status, "api_error")

    def anthropic_events(self, stream, model, stats=None):
        stats = {} if stats is None else stats
        message_id = new_id("msg_")
        yield "message_start", {"type": "message_start", "message": {
            "id": message_id, "type": "message", "role": "assistant", "model": model, "content": [],
            "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 0, "output_tokens": 0}}}
        yield "ping", {"type": "ping"}
        next_index = 0
        text_index = None
        thinking_index = None
        tool_blocks = {}
        finish_reason = None
        usage = {}
        try:
            for chunk in stream:
                if chunk.get("_routed_model"):
                    stats["routed_model"] = chunk["_routed_model"]
                if chunk.get("usage"):
                    usage = chunk["usage"]
                    stats["usage"] = usage
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if choice.get("finish_reason"):
                        finish_reason = choice["finish_reason"]
                    reasoning = delta.get("reasoning_content")
                    if reasoning:
                        if thinking_index is None:
                            thinking_index = next_index
                            next_index += 1
                            yield "content_block_start", {"type": "content_block_start", "index": thinking_index,
                                                          "content_block": {"type": "thinking", "thinking": ""}}
                        yield "content_block_delta", {"type": "content_block_delta", "index": thinking_index,
                                                      "delta": {"type": "thinking_delta", "thinking": reasoning}}
                    text = delta.get("content")
                    if text:
                        if text_index is None:
                            text_index = next_index
                            next_index += 1
                            yield "content_block_start", {"type": "content_block_start", "index": text_index,
                                                          "content_block": {"type": "text", "text": ""}}
                        yield "content_block_delta", {"type": "content_block_delta", "index": text_index,
                                                      "delta": {"type": "text_delta", "text": text}}
                    for call in delta.get("tool_calls") or []:
                        key = call.get("index", 0)
                        fn = call.get("function") or {}
                        state = tool_blocks.get(key)
                        if state is None:
                            state = {"index": next_index, "id": call.get("id") or new_id("toolu_"), "name": "", "started": False}
                            next_index += 1
                            tool_blocks[key] = state
                        if fn.get("name") and not state["started"]:
                            state["name"] += fn["name"]
                            state["started"] = True
                            yield "content_block_start", {"type": "content_block_start", "index": state["index"],
                                                          "content_block": {"type": "tool_use", "id": state["id"],
                                                                            "name": state["name"], "input": {}}}
                        if fn.get("arguments"):
                            if not state["started"]:
                                state["started"] = True
                                yield "content_block_start", {"type": "content_block_start", "index": state["index"],
                                                              "content_block": {"type": "tool_use", "id": state["id"],
                                                                                "name": state["name"], "input": {}}}
                            yield "content_block_delta", {"type": "content_block_delta", "index": state["index"],
                                                          "delta": {"type": "input_json_delta", "partial_json": fn["arguments"]}}
        except GatewayError as exc:
            yield "error", {"type": "error", "error": {
                "type": BridgeServer.anthropic_error_type(exc.status), "message": exc.message, "code": exc.code}}
            return
        except Exception as exc:
            yield "error", {"type": "error", "error": {
                "type": "api_error", "message": "上游流式响应转换失败：%s" % mask_text(exc, 160)}}
            return
        finally:
            try:
                stream.close()
            except Exception:
                pass
        for index in (thinking_index, text_index):
            if index is not None:
                yield "content_block_stop", {"type": "content_block_stop", "index": index}
        for state in tool_blocks.values():
            if state["started"]:
                yield "content_block_stop", {"type": "content_block_stop", "index": state["index"]}
        stop_reason = {"tool_calls": "tool_use", "length": "max_tokens", "stop": "end_turn"}.get(finish_reason, "end_turn")
        yield "message_delta", {"type": "message_delta", "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                                "usage": {"output_tokens": (usage or {}).get("completion_tokens", 0) or 0}}
        yield "message_stop", {"type": "message_stop"}

    # ---------------- Codex 配置 ----------------
    def apply_codex(self, body):
        model = str(body.get("model") or "").strip()
        if not model:
            raise ProviderError("请选择要配置给 Codex 的模型。", "bad_request")
        base_url = "http://%s:%d/v1" % (self.host, self.port)
        self._set_env("AGENT_BRIDGE_API_KEY", self.api_key)
        path = codex_config.default_config_path()
        record = codex_config.apply_config(path, base_url, model, env_name="AGENT_BRIDGE_API_KEY")
        return {"ok": True, "configPath": str(path), "model": model, "backupPath": record.get("backup_path")}

    def restore_codex(self):
        path = codex_config.default_config_path()
        restored = codex_config.restore_config(path)
        self._restore_env("AGENT_BRIDGE_API_KEY")
        return restored

    def _env_backup_path(self):
        return Path(self.store.root) / "env-backup.json"

    def _set_env(self, name, value):
        if os.name != "nt":
            return
        import winreg
        backup_path = self._env_backup_path()
        try:
            backup = json.loads(backup_path.read_text(encoding="utf-8"))
        except Exception:
            backup = {}
        if name not in backup:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as env:
                    prior, kind = winreg.QueryValueEx(env, name)
                    backup[name] = {"exists": True, "value": prior, "type": kind}
            except FileNotFoundError:
                backup[name] = {"exists": False, "value": None, "type": winreg.REG_SZ}
            except Exception:
                backup[name] = {"exists": False, "value": None, "type": winreg.REG_SZ}
            backup_path.parent.mkdir(parents=True, exist_ok=True)
            backup_path.write_text(json.dumps(backup, ensure_ascii=False, indent=2), encoding="utf-8")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, "Environment") as env:
            winreg.SetValueEx(env, name, 0, winreg.REG_SZ, value)
        os.environ[name] = value

    def _restore_env(self, name):
        if os.name != "nt":
            return
        import winreg
        backup_path = self._env_backup_path()
        try:
            backup = json.loads(backup_path.read_text(encoding="utf-8"))
        except Exception:
            return
        info = backup.get(name)
        if not isinstance(info, dict):
            return
        try:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, "Environment") as env:
                if info.get("exists"):
                    winreg.SetValueEx(env, name, 0, info.get("type") or winreg.REG_SZ, info.get("value") or "")
                else:
                    try:
                        winreg.DeleteValue(env, name)
                    except FileNotFoundError:
                        pass
            os.environ.pop(name, None)
        except Exception:
            pass
        backup.pop(name, None)
        try:
            if backup:
                backup_path.write_text(json.dumps(backup, ensure_ascii=False, indent=2), encoding="utf-8")
            else:
                backup_path.unlink(missing_ok=True)
        except Exception:
            pass


def _patch_chat_from_chunks(self, chunks, public_model):
    """Router.chat_from_chunks 的补丁（放在这里避免循环依赖）。"""
    completion_id = new_id("chatcmpl-")
    created = int(time.time())
    content, reasoning, tool_calls = [], [], {}
    finish_reason, usage = None, None
    for chunk in chunks:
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
                index = call.get("index", 0)
                state = tool_calls.setdefault(index, {"id": call.get("id") or new_id("call_"), "type": "function",
                                                      "function": {"name": "", "arguments": ""}})
                if call.get("id"):
                    state["id"] = call["id"]
                fn = call.get("function") or {}
                state["function"]["name"] += fn.get("name") or ""
                state["function"]["arguments"] += fn.get("arguments") or ""
            if choice.get("finish_reason"):
                finish_reason = choice["finish_reason"]
    message = {"role": "assistant", "content": "".join(content)}
    if reasoning:
        message["reasoning_content"] = "".join(reasoning)
    if tool_calls:
        message["tool_calls"] = [tool_calls[i] for i in sorted(tool_calls)]
        if not message["content"]:
            message["content"] = None
    if finish_reason is None:
        finish_reason = "tool_calls" if tool_calls else "stop"
    return {
        "id": completion_id, "object": "chat.completion", "created": created, "model": public_model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        "usage": usage or {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }


Router.chat_from_chunks = _patch_chat_from_chunks
