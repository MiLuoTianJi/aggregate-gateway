"""Qoder 国内 / 国际适配器（实验性）。

Qoder 是 VS Code 系 IDE（国内版与通义灵码同源）。本适配器：
  - 扫描 Qoder / Qoder CN 的安装目录与用户数据目录；
  - 尝试从 state.vscdb 的 secret:// 条目（Chromium OSCrypt/DPAPI 加密）、
    本地 config.toml / settings.json 中提取令牌与 API 地址；
  - 由于 Qoder 的云端接口未公开且不同版本差异较大，自动模式只在能确定
    OpenAI 兼容 API 地址时启用；否则请使用「手动填写」输入 API 地址、令牌与模型 ID。
  - 手动模式下完全按 OpenAI 兼容接口调用（/models、/chat/completions）。
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import tempfile
import threading
import time

from ..chromium_secret import decrypt_buffer_value, local_state_key
from ..discovery import appdata_dir, drive_letters, expand_patterns, home_dir, read_json_file, registry_installs
from ..qoder_cli import (ATTACHMENT_INSTRUCTION, StreamSnapshotTracker, build_attachment_text,
                         build_positional_prompt, cli_home_candidates, find_qoder_cli, list_cli_models,
                         resolve_cli_model, spawn_cli, token_env_name)
from ..util import (DEFAULT_UA, ProviderError, describe_http_error, http_json, iter_sse, mask_text, new_id,
                    open_stream, parse_json_text)
from .base import Provider, parse_model_ids, sse_chunk

try:
    import tomllib
except Exception:  # pragma: no cover
    tomllib = None

TOKEN_KEYS = ("token", "accessToken", "access_token", "apiKey", "api_key", "userToken", "jwt", "secret")
BASE_KEYS = ("base_url", "baseUrl", "apiBase", "api_base", "endpoint", "apiEndpoint")


def qoder_paths(region):
    folder = "Qoder CN" if region == "CN" else "Qoder"
    home_name = ".qoder-cn" if region == "CN" else ".qoder"
    return {
        "appdata": os.path.join(appdata_dir(), folder),
        "home": os.path.join(home_dir(), home_name),
        "storage": os.path.join(appdata_dir(), folder, "User", "globalStorage", "storage.json"),
        "stateDb": os.path.join(appdata_dir(), folder, "User", "globalStorage", "state.vscdb"),
        "localState": os.path.join(appdata_dir(), folder, "Local State"),
    }


def discover_qoder(region):
    folder = "Qoder CN" if region == "CN" else "Qoder"
    exe_name = "Qoder CN.exe" if region == "CN" else "Qoder.exe"
    paths = qoder_paths(region)
    apps = []
    for entry in registry_installs(["qoder"]):
        name = (entry.get("name") or "").lower()
        is_cn = "cn" in name
        if region == "CN" and not is_cn:
            continue
        if region == "INTL" and is_cn:
            continue
        icon = (entry.get("display_icon") or "").split(",")[0].strip().strip('"')
        if icon.lower().endswith(".exe") and os.path.isfile(icon):
            apps.append(icon)
        location = entry.get("install_location") or ""
        candidate = os.path.join(location, exe_name)
        if location and os.path.isfile(candidate):
            apps.append(candidate)
    patterns = [
        r"{LOCALAPPDATA}\Programs\%s\%s" % (folder, exe_name),
        r"{PROGRAMFILES}\%s\%s" % (folder, exe_name),
        r"{LOCALAPPDATA}\%s\%s" % (folder, exe_name),
    ]
    for drive in drive_letters():
        patterns.append("%s:\\APP\\%s\\%s" % (drive, folder, exe_name))
        patterns.append("%s:\\%s\\%s" % (drive, folder, exe_name))
    apps.extend(expand_patterns(patterns))
    app = apps[0] if apps else ""
    data_exists = os.path.isdir(paths["appdata"]) or os.path.isdir(paths["home"])
    cli_path = find_qoder_cli(region)
    cli_homes = cli_home_candidates(region)
    cli_home = next((str(p) for p in cli_homes if p.is_dir()), str(cli_homes[0]))
    cli_has_auth = bool(os.environ.get(token_env_name(region))) or any(p.is_dir() for p in cli_homes)
    return {
        "found": bool(app) or data_exists or bool(cli_path),
        "appPath": app,
        "authFile": paths["stateDb"] if os.path.isfile(paths["stateDb"]) else paths["storage"],
        "authExists": os.path.isfile(paths["stateDb"]) or os.path.isfile(paths["storage"]) or os.path.isfile(os.path.join(paths["home"], "config.toml")) or (bool(cli_path) and cli_has_auth),
        "detail": "",
        "region": region,
        "paths": paths,
        "cliPath": cli_path,
        "cliFound": bool(cli_path),
        "cliHome": cli_home,
        "cliHasAuth": cli_has_auth,
    }


def _extract_from_mapping(doc):
    """从任意 JSON/dict 中递归找令牌与 base_url。"""
    tokens, bases = [], []

    def walk(obj, depth=0):
        if depth > 4:
            return
        if isinstance(obj, dict):
            for key, value in obj.items():
                low = str(key).lower()
                if isinstance(value, str) and value.strip():
                    if low in [k.lower() for k in TOKEN_KEYS] and len(value.strip()) >= 12:
                        tokens.append(value.strip())
                    if low in [k.lower() for k in BASE_KEYS] and value.strip().startswith("http"):
                        bases.append(value.strip().rstrip("/"))
                else:
                    walk(value, depth + 1)
        elif isinstance(obj, list):
            for item in obj[:20]:
                walk(item, depth + 1)

    walk(doc)
    return tokens, bases


def extract_qoder_credentials(region):
    """尽力从本地提取 Qoder 令牌/API 地址；返回 {token, baseUrl, source, account}。"""
    paths = qoder_paths(region)
    result = {"token": "", "baseUrl": "", "source": "", "account": ""}

    # 1) ~/.qoder/config.toml 或 model_config.json
    for name in ("config.toml", "settings.json", "model_config.json", "auth.json"):
        path = os.path.join(paths["home"], name)
        if not os.path.isfile(path):
            continue
        try:
            if name.endswith(".toml") and tomllib is not None:
                with open(path, "rb") as handle:
                    doc = tomllib.load(handle)
            else:
                doc = read_json_file(path)
        except Exception:
            continue
        tokens, bases = _extract_from_mapping(doc)
        if tokens and not result["token"]:
            result.update(token=tokens[0], source=path)
        if bases and not result["baseUrl"]:
            result["baseUrl"] = bases[0]

    # 2) state.vscdb 的 secret:// 条目（Chromium OSCrypt）与普通 JSON 条目
    if os.path.isfile(paths["stateDb"]):
        key = local_state_key(paths["appdata"])
        try:
            con = sqlite3.connect("file:%s?mode=ro" % paths["stateDb"].replace("?", "%3f"), uri=True, timeout=1.5)
            try:
                rows = con.execute(
                    "SELECT key, value FROM ItemTable WHERE key LIKE '%secret://%' OR key LIKE '%qoder%' "
                    "OR key LIKE '%lingma%' OR key LIKE '%Auth%' OR key LIKE '%auth%' OR key LIKE '%token%'"
                ).fetchall()
            finally:
                con.close()
        except Exception:
            rows = []
        for db_key, value in rows:
            if not isinstance(value, str) or not value:
                continue
            plain = decrypt_buffer_value(value, key) if value.lstrip().startswith("{") else None
            text = plain or value
            doc = None
            try:
                doc = json.loads(text)
            except Exception:
                doc = None
            if isinstance(doc, dict):
                tokens, bases = _extract_from_mapping(doc)
                # Lingma cosyAuthSecret 结构
                if doc.get("token"):
                    tokens.insert(0, str(doc["token"]))
                if doc.get("name") and not result["account"]:
                    result["account"] = str(doc.get("name"))
                if tokens and not result["token"]:
                    result.update(token=tokens[0], source="%s#%s" % (os.path.basename(paths["stateDb"]), db_key[:60]))
                if bases and not result["baseUrl"]:
                    result["baseUrl"] = bases[0]
            elif isinstance(text, str) and len(text) > 20 and text.count(".") == 2 and text.startswith("eyJ"):
                if not result["token"]:
                    result.update(token=text.strip(), source="%s#%s" % (os.path.basename(paths["stateDb"]), db_key[:60]))

    # 3) 纯文本 token 文件
    for name in ("token", "trae-jwt-token", "qoder-token", "access_token"):
        path = os.path.join(paths["home"], name)
        if os.path.isfile(path) and not result["token"]:
            try:
                text = open(path, "r", encoding="utf-8", errors="ignore").read().strip()
                if 12 < len(text) < 4096:
                    result.update(token=text, source=path)
            except OSError:
                pass
    return result


class QoderBase(Provider):
    family = "qoder"
    glyph = "Q"
    order = 40
    experimental = False
    supports_tools = True
    cli_command = "qoderclicn"
    cli_token_env = "QODERCN_PERSONAL_ACCESS_TOKEN"

    region = "CN"
    default_base = ""
    region_label = "国内版"

    def __init__(self, store, settings):
        super().__init__(store, settings)
        self._scan = None

    def scan(self):
        info = discover_qoder(self.region)
        creds = extract_qoder_credentials(self.region) if info.get("authExists") else {"token": "", "baseUrl": ""}
        info["hasToken"] = bool(creds.get("token"))
        info["baseUrl"] = creds.get("baseUrl", "")
        info["tokenSource"] = creds.get("source", "")
        cli_path = info.get("cliPath") or ""
        cli_home = info.get("cliHome") or ""
        cli_ready = bool(cli_path) and (info.get("cliHasAuth") or info.get("hasToken"))
        if cli_ready:
            info["detail"] = "已检测到 Qoder CLI（%s），可通过官方 CLI 登录态调用。" % os.path.basename(cli_path)
        elif cli_path:
            info["detail"] = "已检测到 Qoder CLI（%s），但尚未登录；请运行 %s login，或设置 %s，或手动填写令牌。" % (
                os.path.basename(cli_path), self.cli_command, self.cli_token_env)
        elif info["hasToken"]:
            info["detail"] = "已在本机找到 Qoder 登录令牌；如未自动识别 API 地址，请在「手动填写」中补充。"
        elif info["found"]:
            info["detail"] = "检测到 Qoder %s，但未找到 Qoder CLI 或可读取的登录令牌；请安装并登录 %s，或手动填写 OpenAI 兼容 API 地址、令牌与模型 ID。" % (
                "国内版" if self.region == "CN" else "国际版", self.cli_command)
        else:
            info["detail"] = "未检测到 Qoder %s 或 Qoder CLI。可安装并登录 %s，或手动填写 OpenAI 兼容 API 地址、令牌与模型 ID。" % (
                "国内版" if self.region == "CN" else "国际版", self.cli_command)
        self._scan = info
        return info

    def reset(self):
        self.supports_tools = True
        return super().reset()

    def _manual_session(self, manual):
        manual = manual or {}
        cfg = self.config()
        saved = self.store.get_secrets(self.key)
        token = str(manual.get("token") or "").strip() or saved.get("token", "")
        base = str(manual.get("baseUrl") or "").strip() or cfg.get("baseUrl", "") or saved.get("baseUrl", "")
        if not token:
            # 自动探测到的本地令牌可直接沿用
            try:
                token = extract_qoder_credentials(self.region).get("token", "")
            except Exception:
                token = ""
        if not token:
            raise ProviderError("请填写 Qoder 的登录令牌。", code="manual_token_required")
        if not base:
            raise ProviderError("请填写 Qoder 的 API 地址（OpenAI 兼容，例如 https://服务地址/v1）。", code="manual_base_required")
        return {"token": token, "base": base.rstrip("/"), "source": "manual", "account": str(manual.get("nickname") or cfg.get("nickname") or "Qoder 账号")}

    def _cli_session(self, scan, manual):
        """构造 CLI 后端会话：使用官方 qoderclicn / qodercli 的登录态。"""
        cli_path = str(manual.get("cliPath") or "").strip() or scan.get("cliPath") or ""
        saved = self.store.get_secrets(self.key)
        token = str(manual.get("token") or "").strip() or os.environ.get(self.cli_token_env, "") or saved.get("token", "")
        timeout = int(self.config().get("cliTimeout") or 25)
        try:
            models = list_cli_models(cli_path, self.region, token=token, timeout=timeout)
        except ProviderError:
            # 未显式设置令牌时，CLI 可能已用自身的登录缓存；空令牌再试一次。
            if not token:
                raise
            models = list_cli_models(cli_path, self.region, token="", timeout=timeout)
        catalog = {m["id"]: m for m in models}
        for item in models:
            item["billing"] = "Qoder CLI"
        session = {
            "backend": "cli", "cliPath": cli_path, "cliToken": token, "cliCatalog": catalog,
            "source": "cli", "account": "Qoder CLI 登录态", "token": token, "base": "",
        }
        return session, models

    def connect(self, mode="auto", manual=None):
        cfg = self.config()
        manual = manual or {}
        try:
            manual_cli = str(manual.get("cliPath") or "").strip()
            force_api = not manual_cli and (mode == "manual" or bool(cfg.get("useManual"))
                                            or cfg.get("mode") == "manual")
            scan = self.scan() if (manual_cli or not force_api) else (self._scan or {})
            cli_path = manual_cli or scan.get("cliPath") or ""
            # 检测到（或手动指定）CLI 时优先走官方 CLI 后端（复用其登录态，避免逆向私有接口）。
            if cli_path and (manual_cli or not force_api):
                try:
                    session, models = self._cli_session(scan, manual)
                except ProviderError as exc:
                    hint = "请先运行 `%s login` 登录，或设置 %s，也可点击「手动填写」用 API 地址接入。" % (
                        self.cli_command, self.cli_token_env)
                    return self.fail(exc.message + " · " + hint, code=exc.code)
                models = self._merge_manual_models(models, manual, cfg)
                self.session = session
                if manual_cli:
                    cfg.pop("useManual", None)
                    self.save_config()
                meta = {
                    "appPath": scan.get("appPath", ""), "authFile": scan.get("authFile", ""),
                    "baseUrl": "", "backend": "cli", "cliPath": cli_path,
                    "note": "通过官方 CLI（%s）登录态调用，未使用私有接口。" % os.path.basename(cli_path),
                    "scan": scan, "expiresAt": None,
                }
                return self.set_state(
                    status="connected", source="cli", error="", plan=None,
                    models=self.apply_model_flags(models),
                    account={"name": session["account"], "uid": "", "detail": "官方 CLI 登录态"},
                    meta=meta,
                )

            if mode == "manual" or force_api:
                session = self._manual_session(manual)
                session["backend"] = "api"
                if manual.get("token"):
                    self.store.set_secrets(self.key, {"token": session["token"]})
                    cfg["useManual"] = True
                    cfg["baseUrl"] = session["base"]
                    self.save_config()
                elif manual.get("baseUrl"):
                    cfg["baseUrl"] = session["base"]
                    self.save_config()
            else:
                scan = self._scan or self.scan()
                creds = extract_qoder_credentials(self.region)
                base = cfg.get("baseUrl") or creds.get("baseUrl") or self.default_base
                if not creds.get("token"):
                    raise ProviderError("未在 Qoder 本地存储中找到登录令牌。请先在 Qoder 中登录，或点击「手动填写」输入令牌与 API 地址。",
                                        code="token_not_found", hint=scan.get("detail", ""))
                if not base:
                    raise ProviderError("已找到 Qoder 令牌，但未能自动识别 API 地址。请点击「手动填写」补充 API 地址与模型 ID（令牌已自动带入）。",
                                        code="base_required", hint="Qoder 为实验性适配：不同版本接口差异较大。")
                session = {"token": creds["token"], "base": base.rstrip("/"), "source": "auto",
                           "backend": "api", "account": creds.get("account") or "Qoder 用户"}
            session.setdefault("manualModels", [x for x in (cfg.get("manualModels") or []) if isinstance(x, str) and x])
            models = None
            model_error = ""
            try:
                models = self._fetch_models(session)
            except ProviderError as exc:
                model_error = exc.message
            if not models:
                if session["manualModels"]:
                    models = [{"id": m, "name": m, "billing": "手动添加", "tools": True} for m in session["manualModels"]]
                else:
                    raise ProviderError(model_error or "没有可用模型，请在「手动填写」中填写模型 ID。", code="models_unavailable")
            models = self._merge_manual_models(models, manual, cfg)
            self.session = session
            meta = {
                "appPath": (self._scan or {}).get("appPath", ""),
                "authFile": (self._scan or {}).get("authFile", ""),
                "baseUrl": session["base"], "backend": "api",
                "note": model_error or "Qoder 为实验性适配，接口随客户端版本可能变化。",
                "scan": self._scan or self.scan(),
                "expiresAt": None,
            }
            return self.set_state(
                status="connected", source=session["source"], error="", plan=None, models=self.apply_model_flags(models),
                account={"name": session.get("account") or "Qoder 用户", "uid": "",
                         "detail": "手动配置" if session["source"] == "manual" else "本机登录"},
                meta=meta,
            )
        except ProviderError as exc:
            return self.fail(exc.message + ((" · " + exc.hint) if exc.hint else ""), code=exc.code)
        except Exception as exc:
            return self.fail("读取 Qoder 登录信息失败：%s" % mask_text(exc, 200))

    def _merge_manual_models(self, models, manual, cfg):
        models = list(models or [])
        if manual.get("modelIds"):
            cfg["manualModels"] = manual["modelIds"]
            self.save_config()
        manual_ids = manual.get("modelIds") or cfg.get("manualModels") or []
        existing = {m["id"] for m in models}
        for model_id in manual_ids:
            if model_id not in existing:
                models.append({"id": model_id, "name": model_id, "billing": "手动添加", "tools": True})
                existing.add(model_id)
        return models

    def refresh(self):
        if not self.session:
            return self.connect("auto")
        try:
            if self.session.get("backend") == "cli":
                models = list_cli_models(self.session["cliPath"], self.region,
                                         token=self.session.get("cliToken", ""))
                catalog = {m["id"]: m for m in models}
                for item in models:
                    item["billing"] = "Qoder CLI"
                self.session["cliCatalog"] = catalog
                models = self._merge_manual_models(models, {}, self.config())
            else:
                try:
                    models = self._fetch_models(self.session)
                except ProviderError:
                    models = None
                if not models:
                    models = self.state.get("models") or []
            models = self.apply_model_flags(models)
            return self.set_state(status="connected", error="", models=models)
        except ProviderError as exc:
            return self.fail(exc.message, code=exc.code)

    def _headers(self, session, accept="application/json"):
        return {"Accept": accept, "Content-Type": "application/json",
                "Authorization": "Bearer " + session["token"], "User-Agent": DEFAULT_UA}

    def _fetch_models(self, session):
        status, payload = http_json("GET", session["base"] + "/models", headers=self._headers(session), timeout=20)
        if status in (401, 403):
            raise ProviderError("Qoder 令牌无效或已过期（HTTP %s）。" % status, code="token_expired", status=status)
        if status != 200 or not isinstance(payload, dict):
            raise ProviderError(describe_http_error(status, payload, "Qoder"), code="models_http_%s" % status, status=status)
        items = payload.get("data") if isinstance(payload.get("data"), list) else payload.get("models")
        models = []
        for item in items or []:
            if isinstance(item, dict) and item.get("id"):
                models.append({"id": str(item["id"]), "name": str(item.get("name") or item["id"]),
                               "billing": "Qoder 计费", "tools": True,
                               "description": str(item.get("description") or item.get("desc") or "").strip(),
                               "context": item.get("context_window") or item.get("context_length")})
            elif isinstance(item, str) and item:
                models.append({"id": item, "name": item, "billing": "Qoder 计费", "tools": True})
        if not models:
            raise ProviderError("Qoder 没有返回可用模型。", code="no_models")
        return models

    def stream_chat(self, payload, model):
        if not self.session:
            raise ProviderError("Qoder 尚未连接。", code="not_connected", status=503)
        if self.session.get("backend") == "cli":
            yield from self._cli_stream_chat(payload, model)
            return
        body = dict(payload)
        body["model"] = model
        body["stream"] = True
        headers = self._headers(self.session, accept="text/event-stream")
        with open_stream("POST", self.session["base"] + "/chat/completions", headers=headers, body=body, timeout=300) as (status, resp_headers, resp):
            ctype = ""
            for k, v in resp_headers.items():
                if k.lower() == "content-type":
                    ctype = v.lower()
            if "text/event-stream" not in ctype:
                raw = resp.read(524288).decode("utf-8", "replace")
                parsed = parse_json_text(raw)
                if isinstance(parsed, dict) and parsed.get("choices"):
                    created, cid = int(time.time()), new_id("chatcmpl-")
                    for choice in parsed.get("choices") or []:
                        msg = choice.get("message") or {}
                        delta = {"role": "assistant", "content": msg.get("content")}
                        if msg.get("tool_calls"):
                            delta["tool_calls"] = [dict(c, index=i) for i, c in enumerate(msg["tool_calls"])]
                        yield sse_chunk(cid, model, created, delta=delta, finish_reason=choice.get("finish_reason"))
                    if parsed.get("usage"):
                        yield sse_chunk(cid, model, created, choices=[], usage=parsed["usage"])
                    return
                raise ProviderError(describe_http_error(status, parsed or raw, "Qoder"), code="upstream_error", status=502)
            for event, data in iter_sse(resp):
                if not data or data.strip() == "[DONE]":
                    continue
                chunk = parse_json_text(data)
                if not isinstance(chunk, dict):
                    continue
                if chunk.get("error"):
                    err = chunk["error"]
                    message = err.get("message") if isinstance(err, dict) else str(err)
                    raise ProviderError("Qoder 模型报错：%s" % mask_text(message, 200), code="upstream_error", status=502)
                chunk["model"] = model
                yield chunk


    def _cli_stream_chat(self, payload, model):
        """通过官方 CLI 的 --print --output-format stream-json 执行对话，并转成 OpenAI chunk。"""
        session = self.session
        cli_path = session["cliPath"]
        catalog = session.get("cliCatalog") or {}
        cli_model, effort = resolve_cli_model(model, catalog)
        env = dict(os.environ)
        if session.get("cliToken"):
            env[self.cli_token_env] = session["cliToken"]
        env.pop("PYTHONPATH", None)

        prompt = build_attachment_text(payload) if any(
            isinstance(m, dict) and any(k in m for k in ("tools", "tool_calls", "function_call"))
            for m in (payload.get("messages") or [])
        ) else build_positional_prompt(payload)
        args = ["-p", prompt, "--output-format", "stream-json", "--model", cli_model]
        if effort:
            args += ["--reasoning-effort", effort]
        if not (payload.get("tools") or any(
                isinstance(m, dict) and m.get("tool_calls") for m in (payload.get("messages") or []))):
            args.append("--no-tools")

        created, cid = int(time.time()), new_id("chatcmpl-")
        tracker = StreamSnapshotTracker()
        with tempfile.TemporaryFile(mode="w+b") as err_file:
            proc = spawn_cli(cli_path, args, env, tempfile.gettempdir(), err_file)
            try:
                assert proc.stdout is not None
                for line in proc.stdout:
                    record = parse_json_text(line)
                    if not isinstance(record, dict):
                        continue
                    for delta in tracker.push(record):
                        yield sse_chunk(cid, model, created, delta={"role": "assistant", "content": delta})
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except Exception:
                    pass
            err_file.seek(0)
            stderr = err_file.read().decode("utf-8", "replace")
        for delta in tracker.finish():
            yield sse_chunk(cid, model, created, delta={"role": "assistant", "content": delta})
        if tracker.usage:
            yield sse_chunk(cid, model, created, choices=[], usage=tracker.usage)
        if not tracker.saw_delta:
            detail = " ".join(line for line in stderr.splitlines()
                              if line.strip() and not line.strip().startswith(("Assertion", "Warning")))[:240]
            raise ProviderError("Qoder CLI 未返回对话结果。%s" % (detail or "请先确认已运行 `%s login`。" % self.cli_command),
                                code="cli_no_output", status=502)
        yield sse_chunk(cid, model, created, delta={}, finish_reason="stop")


class QoderCN(QoderBase):
    key = "qoder-cn"
    name = "Qoder"
    region = "CN"
    region_label = "国内版"
    tagline = "Qoder CN（灵码系）· 实验性适配"
    order = 40


class QoderIntl(QoderBase):
    key = "qoder-intl"
    name = "Qoder"
    region = "INTL"
    region_label = "国际版"
    tagline = "Qoder International · 实验性适配"
    order = 41
    cli_command = "qodercli"
    cli_token_env = "QODER_PAT"
