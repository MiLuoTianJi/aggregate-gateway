"""Trae 国内 / 国际适配器。

登录态来自 Trae 桌面端本地存储：
  %APPDATA%\\Trae CN\\User\\globalStorage\\storage.json 中的 iCubeAuthInfo://icube.cloudide
  （用 bridge.trae_crypto 解密，得到 UserJwt / refreshToken / 账号信息）
  ~/.trae-cn/trae-jwt-token 作为账号接口令牌。
能力：
  - 账号信息：POST {apiHost}/cloudide/api/v3/trae/GetUserInfo
  - 套餐/积分：POST {apiHost}/trae/api/v2/pay/ide_user_ent_usage
  - 模型列表：GET  {ideHost}/api/ide/v1/model_list?type=llm_raw_chat
  - 对话：    POST {ideHost}/api/ide/v1/chat（SSE，转换为 OpenAI chunk）
说明：Trae 的 chat 接口不支持 OpenAI 结构化 tools，模型能力以纯文本为主。
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from datetime import datetime

from ..discovery import (appdata_dir, drive_letters, expand_patterns, home_dir, read_json_file, read_text_file,
                         registry_installs)
from ..trae_crypto import decrypt_auth_blob
from ..util import (DEFAULT_UA, ProviderError, describe_http_error, http_json, iter_sse, mask_text, new_id,
                    open_stream, parse_json_text)
from .base import Provider, extract_text, sse_chunk

APP_ID = "6eefa01c-1036-4c7e-9ca5-d891f63bfcd8"
IDE_VERSION = "3.4.33"
IDE_VERSION_CODE = "20260212"
IDE_VERSION_TYPE = "stable"
IDE_HOST_CN = "https://trae-api-cn.mchost.guru"
IDE_HOST_INTL = "https://trae-api-sg.mchost.guru"
API_HOST_CN = "https://api.trae.cn"
API_HOST_INTL = "https://api.trae.ai"


def trae_paths(region):
    if region == "CN":
        home = os.path.join(home_dir(), ".trae-cn")
        appdata = os.path.join(appdata_dir(), "Trae CN")
    else:
        home = os.path.join(home_dir(), ".trae")
        appdata = os.path.join(appdata_dir(), "Trae")
    return {
        "home": home,
        "appdata": appdata,
        "storage": os.path.join(appdata, "User", "globalStorage", "storage.json"),
        "stateDb": os.path.join(appdata, "User", "globalStorage", "state.vscdb"),
        "jwtFile": os.path.join(home, "trae-jwt-token"),
    }


def discover_trae(region):
    paths = trae_paths(region)
    apps = []
    for entry in registry_installs(["trae"]):
        name = (entry.get("name") or "").lower()
        is_cn = "cn" in name
        if (region == "CN") != is_cn:
            continue
        icon = (entry.get("display_icon") or "").split(",")[0].strip().strip('"')
        if icon.lower().endswith(".exe") and os.path.isfile(icon):
            apps.append(icon)
        location = entry.get("install_location") or ""
        exe = "Trae CN.exe" if region == "CN" else "Trae.exe"
        candidate = os.path.join(location, exe)
        if location and os.path.isfile(candidate):
            apps.append(candidate)
    exe_name = "Trae CN.exe" if region == "CN" else "Trae.exe"
    folder = "Trae CN" if region == "CN" else "Trae"
    patterns = [
        r"{LOCALAPPDATA}\Programs\%s\%s" % (folder, exe_name),
        r"{PROGRAMFILES}\%s\%s" % (folder, exe_name),
        r"{LOCALAPPDATA}\%s\%s" % (folder, exe_name),
    ]
    for drive in drive_letters():
        patterns.append("%s:\\APP\\%s\\%s" % (drive, folder, exe_name))
        patterns.append("%s:\\%s\\%s" % (drive, folder, exe_name))
    apps.extend(expand_patterns(patterns))
    seen, unique = set(), []
    for app in apps:
        key = os.path.normcase(os.path.abspath(app))
        if key not in seen:
            seen.add(key)
            unique.append(os.path.abspath(app))
    return {
        "found": bool(unique),
        "appPath": unique[0] if unique else "",
        "authFile": paths["storage"],
        "authExists": os.path.isfile(paths["storage"]),
        "jwtFile": paths["jwtFile"],
        "jwtExists": os.path.isfile(paths["jwtFile"]),
        "stateDb": paths["stateDb"],
        "detail": "",
        "region": region,
    }


def _iso_seconds(value):
    if not isinstance(value, (int, float)) or not value:
        return None
    try:
        return datetime.fromtimestamp(int(value)).isoformat(timespec="seconds")
    except (ValueError, OSError):
        return None


def _load_model_cache(state_db_path, user_id):
    """读取 Trae 客户端缓存的模型目录（仅用于补充展示名/上下文）。"""
    if not os.path.isfile(state_db_path) or not user_id:
        return {}
    try:
        con = sqlite3.connect("file:%s?mode=ro" % state_db_path.replace("?", "%3f"), uri=True, timeout=1.5)
        try:
            row = con.execute("SELECT value FROM ItemTable WHERE key = ?",
                              ("%s:AI.agent.model.model_list_map" % user_id,)).fetchone()
        finally:
            con.close()
        data = json.loads(row[0]) if row and row[0] else {}
    except Exception:
        return {}
    merged = {}
    for scene in ("assistant", "agent", "solo_agent"):
        for item in data.get(scene) or []:
            if isinstance(item, dict) and item.get("name"):
                merged.setdefault(item["name"], item)
    return merged


class TraeBase(Provider):
    family = "trae"
    glyph = "T"
    order = 20
    supports_tools = False
    experimental_note = "Trae 的对话接口不支持结构化工具调用，仅作为纯文本模型使用。"

    region = "CN"
    default_ide_host = IDE_HOST_CN
    default_api_host = API_HOST_CN
    pay_version = "v2"

    def __init__(self, store, settings):
        super().__init__(store, settings)
        self._scan = None

    # ---------------- 扫描 ----------------
    def scan(self):
        info = discover_trae(self.region)
        cfg = self.config()
        if cfg.get("appPath") and os.path.isfile(cfg["appPath"]):
            info["appPath"] = cfg["appPath"]
            info["found"] = True
        if info["authExists"] and info["jwtExists"]:
            info["detail"] = "已找到 Trae 登录凭据与令牌文件。"
        elif info["authExists"]:
            info["detail"] = "找到登录凭据，但缺少 trae-jwt-token（不影响模型调用，账号信息可能不可用）。"
        else:
            info["detail"] = "未检测到 Trae %s 的登录凭据，请先打开并登录 Trae，或手动填写 UserJwt。" % ("国际版" if self.region == "INTL" else "国内版")
        self._scan = info
        return info

    # ---------------- 凭据 ----------------
    def _auto_session(self):
        scan = self.scan()
        storage_path = scan["authFile"]
        if not os.path.isfile(storage_path):
            raise ProviderError("找不到 Trae 的登录存储（storage.json），请先打开并登录 Trae %s。"
                                % ("国际版" if self.region == "INTL" else "国内版"),
                                code="auth_file_missing", hint=storage_path)
        storage = read_json_file(storage_path)
        if not isinstance(storage, dict):
            raise ProviderError("Trae 的 storage.json 无法解析，请重新登录 Trae。", code="auth_file_invalid")
        blob = storage.get("iCubeAuthInfo://icube.cloudide")
        if not isinstance(blob, str) or not blob:
            raise ProviderError("Trae 尚未登录（storage.json 中没有账号凭据），请先在客户端登录。", code="not_logged_in")
        try:
            auth = decrypt_auth_blob(blob)
        except Exception as exc:
            raise ProviderError("Trae 凭据解密失败，客户端版本可能已更新。可改用「手动填写」粘贴 UserJwt。",
                                code="decrypt_failed", hint=mask_text(exc, 120)) from None
        token = auth.get("token")
        if not isinstance(token, str) or not token:
            raise ProviderError("Trae 凭据中没有可用的 UserJwt，请重新登录。", code="decrypt_failed")
        device_id = ""
        for key in storage:
            if key.startswith("iCubeAuthInfo://icube-dc:"):
                device_id = key.rsplit(":", 1)[-1]
                break
        jwt = read_text_file(scan["jwtFile"]).strip()
        user_region = ((auth.get("userRegion") or {}).get("region") or "").upper()
        account = auth.get("account") or {}
        api_host = (auth.get("host") or "").rstrip("/")
        if not api_host:
            api_host = self.default_api_host
        session = {
            "token": token,
            "jwt": jwt,
            "refreshToken": auth.get("refreshToken") or "",
            "userId": str(auth.get("userId") or account.get("userId") or ""),
            "nickname": account.get("username") or "",
            "host": api_host,
            "region": user_region or self.region,
            "ideHost": self.default_ide_host,
            "deviceId": device_id,
            "machineId": str(storage.get("telemetry.machineId") or ""),
            "storage": storage,
            "storagePath": storage_path,
            "stateDb": scan["stateDb"],
            "expiresAt": auth.get("expiredAt") or "",
            "source": "auto",
        }
        return session

    def _manual_session(self, manual):
        manual = manual or {}
        saved = self.store.get_secrets(self.key)
        token = str(manual.get("token") or "").strip() or saved.get("token", "")
        if not token:
            raise ProviderError("请填写 Trae 的 UserJwt（storage.json 解密后的 token 字段）。", code="manual_token_required")
        cfg = self.config()
        session = {
            "token": token,
            "jwt": str(manual.get("jwt") or "").strip() or saved.get("jwt", ""),
            "refreshToken": "",
            "userId": str(manual.get("userId") or cfg.get("userId") or ""),
            "nickname": str(manual.get("nickname") or ""),
            "host": (manual.get("apiUrl") or cfg.get("apiUrl") or self.default_api_host).rstrip("/"),
            "region": self.region,
            "ideHost": (manual.get("baseUrl") or cfg.get("baseUrl") or self.default_ide_host).rstrip("/"),
            "deviceId": str(manual.get("deviceId") or cfg.get("deviceId") or ""),
            "machineId": str(manual.get("machineId") or cfg.get("machineId") or ""),
            "storage": {},
            "storagePath": "",
            "stateDb": trae_paths(self.region)["stateDb"],
            "expiresAt": "",
            "source": "manual",
        }
        return session

    # ---------------- 请求头 ----------------
    def _ide_headers(self, session, accept="application/json"):
        return {
            "Accept": accept,
            "Content-Type": "application/json",
            "x-app-id": APP_ID,
            "x-device-brand": "LENOVO",
            "x-device-cpu": "AMD",
            "x-device-id": session.get("deviceId") or "0",
            "x-device-type": "windows",
            "x-ide-token": session["token"],
            "x-ide-version": IDE_VERSION,
            "x-ide-version-code": IDE_VERSION_CODE,
            "x-ide-version-type": IDE_VERSION_TYPE,
            "x-machine-id": session.get("machineId") or "",
            "x-os-version": "Windows 11",
        }

    # ---------------- 账号 ----------------
    def _fetch_account(self, session):
        candidates = [t for t in (session.get("jwt"), session.get("token")) if t]
        last_status, last_payload = 0, None
        for token in candidates:
            status, payload = http_json(
                "POST", session["host"] + "/cloudide/api/v3/trae/GetUserInfo",
                headers={"Content-Type": "application/json", "Accept": "application/json",
                         "x-cloudide-token": token, "User-Agent": DEFAULT_UA},
                body={"ReqSource": "IDE", "IDEVersion": IDE_VERSION, "GetUIDFusionInfo": True}, timeout=25)
            last_status, last_payload = status, payload
            if status == 200 and isinstance(payload, dict) and isinstance(payload.get("Result"), dict):
                result = payload["Result"]
                return {
                    "uid": str(result.get("UserID") or result.get("UID") or session.get("userId") or ""),
                    "name": result.get("ScreenName") or session.get("nickname") or "Trae 用户",
                    "mobile": result.get("NonPlainTextMobile") or "",
                    "region": result.get("Region") or result.get("AIRegion") or session.get("region") or "",
                }
        return None

    # ---------------- 套餐/积分 ----------------
    def _fetch_plan(self, session):
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "Authorization": "Cloud-IDE-JWT " + session["token"], "User-Agent": DEFAULT_UA}
        versions = [self.pay_version] if self.pay_version == "v2" else ["v2", "v1"]
        last_status, last_payload = 0, None
        payload = None
        for version in versions:
            status, body = http_json("POST", "%s/trae/api/%s/pay/ide_user_ent_usage" % (session["host"], version),
                                     headers=headers, body={"require_usage": True, "req_source": 1}, timeout=25)
            last_status, last_payload = status, body
            if status == 200 and isinstance(body, dict) and body.get("code") in (0, None):
                payload = body
                break
        if payload is None:
            raise ProviderError(describe_http_error(last_status, last_payload, "Trae 额度接口"),
                                code="billing_http_%s" % last_status, status=last_status)
        total = payload.get("total_quota")
        remaining = payload.get("total_balance")
        consumed = ((payload.get("usage_summary") or {}).get("consumed_amount"))
        packs = []
        names = []
        for pack in payload.get("user_entitlement_pack_list") or []:
            if not isinstance(pack, dict):
                continue
            desc = pack.get("display_desc") or ""
            if desc and pack.get("is_hide") is not True:
                names.append(desc)
            expire = pack.get("expire_time")
            packs.append({
                "code": str((pack.get("entitlement_base_info") or {}).get("entitlement_id") or ""),
                "name": desc,
                "remaining": None, "total": None, "used": None,
                "expiresAt": _iso_seconds(expire),
            })
        plan_name = names[0] if names else ("免费" if self.region == "CN" else "Free")
        is_paid = not any(word in plan_name.lower() for word in ("免费", "free", "trial", "体验"))
        expire_at = next((p["expiresAt"] for p in packs if p.get("expiresAt")), None)
        expire_at = expire_at
        try:
            total_f = float(total) if total is not None else None
            remain_f = float(remaining) if remaining is not None else None
            used_f = float(consumed) if consumed is not None else (
                max(0.0, total_f - remain_f) if total_f is not None and remain_f is not None else None)
        except (TypeError, ValueError):
            total_f = remain_f = used_f = None
        return {
            "planName": plan_name,
            "isPaid": is_paid,
            "total": total_f, "remaining": remain_f, "used": used_f,
            "unit": "credits", "currency": "credits",
            "unlimited": False,
            "expiresAt": expire_at,
            "packages": packs,
            "note": "Trae 积分",
        }

    # ---------------- 模型 ----------------
    def _fetch_models(self, session):
        status, payload = http_json("GET", session["ideHost"] + "/api/ide/v1/model_list?type=llm_raw_chat",
                                    headers=self._ide_headers(session), timeout=25)
        if status in (401, 403):
            raise ProviderError("Trae 的 UserJwt 已失效，请打开 Trae 重新登录后再读取。",
                                code="token_expired", status=status)
        if status != 200 or not isinstance(payload, dict):
            raise ProviderError(describe_http_error(status, payload, "Trae 模型接口"), code="models_http_%s" % status, status=status)
        configs = payload.get("model_configs") or []
        cache = _load_model_cache(session.get("stateDb") or "", session.get("userId") or "")
        models = []
        for item in configs:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            if not name or item.get("status") is False:
                continue
            cached = cache.get(name) or {}
            ctx = None
            window = cached.get("context_window_size")
            if isinstance(window, dict):
                mx = window.get("max")
                ctx = mx[0] if isinstance(mx, list) and mx else (mx if isinstance(mx, int) else None)
            if ctx is None:
                ctx = item.get("prompt_max_tokens") or cached.get("prompt_max_tokens")
            max_out = cached.get("max_tokens")
            level = cached.get("fee_model_level")
            callable_model = name not in ("deepseek-v4-flash", "deepseek-v4-pro")
            models.append({
                "id": name,
                "name": item.get("display_name") or cached.get("display_name") or name,
                "context": ctx,
                "maxOutput": max_out,
                "billing": ("消耗等级 %s" % level) if level is not None else "Trae 积分",
                "tools": False,
                "images": bool(item.get("multimodal") or cached.get("multimodal")),
                "reasoning": (item.get("model_type") == "reasoning_model" or cached.get("model_type") == "reasoning_model"),
                "note": "不支持结构化工具调用" if callable_model else "当前版本 chat 接口不支持该模型（实测返回 model is unknown）",
                "description": str(item.get("description") or item.get("desc") or cached.get("description") or "").strip(),
                "callable": callable_model,
            })
        if not models:
            raise ProviderError("Trae 没有返回可用的对话模型。", code="no_models")
        return models

    # ---------------- 连接 ----------------
    def connect(self, mode="auto", manual=None):
        cfg = self.config()
        manual = manual or {}
        try:
            if mode == "manual" or (mode == "auto" and (cfg.get("useManual") or cfg.get("mode") == "manual")):
                session = self._manual_session(manual)
                source = "manual"
                if manual.get("token"):
                    self.store.set_secrets(self.key, {"token": session["token"], "jwt": session["jwt"]})
                    cfg["useManual"] = True
                    for key in ("baseUrl", "apiUrl", "userId", "deviceId", "machineId"):
                        if manual.get(key):
                            cfg[key] = str(manual[key]).strip()
                    self.save_config()
            else:
                session = self._auto_session()
                source = "auto"
                if manual.get("appPath"):
                    cfg["appPath"] = manual["appPath"]
                    self.save_config()
            if manual.get("baseUrl"):
                session["ideHost"] = manual["baseUrl"].strip().rstrip("/")
            if manual.get("apiUrl"):
                session["host"] = manual["apiUrl"].strip().rstrip("/")
            account = None
            account_error = ""
            try:
                account = self._fetch_account(session)
            except ProviderError as exc:
                account_error = exc.message
            plan, plan_error = None, ""
            try:
                plan = self._fetch_plan(session)
            except ProviderError as exc:
                plan_error = exc.message
            models = None
            model_error = ""
            try:
                models = self._fetch_models(session)
            except ProviderError as exc:
                model_error = exc.message
            if models is None:
                if manual.get("modelIds") or cfg.get("manualModels"):
                    models = [{"id": m, "name": m, "billing": "手动添加", "tools": False}
                              for m in (manual.get("modelIds") or cfg.get("manualModels") or [])]
                else:
                    raise ProviderError(model_error, code="models_unavailable")
            if manual.get("modelIds"):
                cfg["manualModels"] = [m for m in manual["modelIds"] if m]
                self.save_config()
            extra_ids = [x for x in (cfg.get("manualModels") or []) if isinstance(x, str) and x]
            existing = {m["id"] for m in models}
            for model_id in extra_ids:
                if model_id not in existing:
                    models.append({"id": model_id, "name": model_id, "billing": "手动添加", "tools": False})
            models = self.apply_model_flags(models)
            self.session = session
            if not session.get("userId") and account:
                session["userId"] = account.get("uid") or ""
            name = (account or {}).get("name") or session.get("nickname") or "Trae 用户"
            detail_bits = [(account or {}).get("mobile"), "手动令牌" if source == "manual" else "本机登录"]
            meta = {
                "appPath": (self._scan or {}).get("appPath", "") or cfg.get("appPath", ""),
                "authFile": session.get("storagePath", ""),
                "baseUrl": session["ideHost"],
                "apiUrl": session["host"],
                "uid": session.get("userId", ""),
                "deviceId": session.get("deviceId", ""),
                "expiresAt": session.get("expiresAt") or None,
                "note": " · ".join(x for x in (account_error, plan_error, model_error) if x),
                "scan": self._scan or self.scan(),
                "capabilityNote": self.experimental_note,
            }
            return self.set_state(
                status="connected", source=source, error="", plan=plan, models=models,
                account={"name": name, "uid": session.get("userId", ""),
                         "detail": " · ".join(x for x in detail_bits if x)},
                meta=meta,
            )
        except ProviderError as exc:
            return self.fail(exc.message + ((" · " + exc.hint) if exc.hint else ""), code=exc.code)
        except Exception as exc:
            return self.fail("读取 Trae 登录信息失败：%s" % mask_text(exc, 200))

    def refresh(self):
        if not self.session:
            return self.connect("auto")
        try:
            plan, plan_error = None, ""
            try:
                plan = self._fetch_plan(self.session)
            except ProviderError as exc:
                plan_error = exc.message
            models = None
            try:
                models = self._fetch_models(self.session)
            except ProviderError as exc:
                if not self.state.get("models"):
                    raise
                models = self.state.get("models") or []
            models = self.apply_model_flags(models)
            meta = dict(self.state.get("meta") or {})
            meta["note"] = plan_error
            return self.set_state(status="connected", error="", plan=plan, models=models, meta=meta)
        except ProviderError as exc:
            return self.fail(exc.message, code=exc.code)

    # ---------------- 对话 ----------------
    @staticmethod
    def build_chat_body(messages, model):
        """把 OpenAI messages 转成 Trae /api/ide/v1/chat 的请求体。"""
        normalized = []
        system_parts = []
        for msg in messages or []:
            if not isinstance(msg, dict):
                continue
            role = msg.get("role") or "user"
            text = extract_text(msg.get("content"))
            if role in ("system", "developer"):
                if text:
                    system_parts.append(text)
                continue
            if role == "tool":
                name = msg.get("name") or "tool"
                normalized.append({"role": "user", "content": "[工具 %s 返回]\n%s" % (name, text)})
                continue
            if role == "assistant":
                if msg.get("tool_calls"):
                    calls = []
                    for call in msg["tool_calls"]:
                        fn = call.get("function") or {}
                        calls.append("%s(%s)" % (fn.get("name", ""), fn.get("arguments", "")))
                    if calls:
                        text = (text + "\n" if text else "") + "[调用工具] " + "; ".join(calls)
                normalized.append({"role": "assistant", "content": text})
                continue
            normalized.append({"role": "user", "content": text})
        last_user = -1
        for i in range(len(normalized) - 1, -1, -1):
            if normalized[i]["role"] == "user":
                last_user = i
                break
        if last_user < 0:
            history_src, user_input = [], "你好"
        else:
            history_src = normalized[:last_user]
            user_input = normalized[last_user]["content"]
            trailing = normalized[last_user + 1:]
            if trailing:
                extra = "\n\n".join(m["content"] for m in trailing if m.get("content"))
                if extra:
                    user_input = (user_input + "\n\n" + extra).strip()
        if system_parts:
            user_input = "【系统指令】\n" + "\n\n".join(system_parts) + "\n\n【用户消息】\n" + user_input
        history = []
        for msg in history_src:
            history.append({"role": msg["role"], "content": msg["content"],
                            "status": "success", "locale": "zh-cn"})
        current_turn = sum(1 for m in history_src if m["role"] == "user")
        last_assistant = next((m for m in reversed(history_src) if m["role"] == "assistant"), None)
        last_info = {}
        if last_assistant is not None:
            last_info = {"turn": max(0, current_turn - 1), "is_error": False, "response": last_assistant["content"]}
        return {
            "chat_history": history,
            "context_resolvers": [],
            "conversation_id": str(uuid.uuid4()),
            "current_turn": current_turn,
            "generate_suggested_questions": False,
            "intent_name": "general_qa_intent",
            "is_preset": True,
            "last_llm_response_info": last_info,
            "model_name": model,
            "multi_media": [],
            "provider": "",
            "session_id": str(uuid.uuid4()),
            "user_input": user_input,
            "valid_turns": list(range(current_turn)),
            "variables": json.dumps({"locale": "zh-cn", "current_time": datetime.now().strftime("%Y%m%d %H:%M:%S %A")}),
        }

    def stream_chat(self, payload, model):
        if not self.session:
            raise ProviderError("Trae 尚未连接。", code="not_connected", status=503)
        body = self.build_chat_body(payload.get("messages") or [], model)
        headers = self._ide_headers(self.session, accept="text/event-stream")
        headers["Accept"] = "text/event-stream"
        completion_id = new_id("chatcmpl-")
        created = int(time.time())
        usage = None
        finish_reason = None
        started = False
        with open_stream("POST", self.session["ideHost"] + "/api/ide/v1/chat", headers=headers, body=body, timeout=300) as (status, resp_headers, resp):
            ctype = ""
            for k, v in resp_headers.items():
                if k.lower() == "content-type":
                    ctype = v.lower()
            if "text/event-stream" not in ctype:
                raw = resp.read(262144).decode("utf-8", "replace")
                parsed = parse_json_text(raw)
                raise ProviderError(describe_http_error(status, parsed or raw, "Trae"), code="upstream_error", status=502)
            for event, data in iter_sse(resp):
                if not data:
                    continue
                try:
                    payload_obj = json.loads(data)
                except ValueError:
                    continue
                if event == "metadata":
                    if isinstance(payload_obj, dict) and payload_obj.get("prompt_completion_id"):
                        completion_id = "chatcmpl-trae-%s" % payload_obj["prompt_completion_id"]
                    continue
                if event == "output":
                    if not isinstance(payload_obj, dict):
                        continue
                    response_text = payload_obj.get("response") or ""
                    reasoning = payload_obj.get("reasoning_content") or ""
                    if not started:
                        started = True
                    if response_text or reasoning:
                        delta = {"role": "assistant"}
                        if response_text:
                            delta["content"] = response_text
                        if reasoning:
                            delta["reasoning_content"] = reasoning
                        yield sse_chunk(completion_id, model, created, delta=delta)
                    continue
                if event == "token_usage":
                    if isinstance(payload_obj, dict):
                        usage = {
                            "prompt_tokens": payload_obj.get("prompt_tokens", 0),
                            "completion_tokens": payload_obj.get("completion_tokens", 0),
                            "total_tokens": payload_obj.get("total_tokens", 0),
                        }
                    continue
                if event == "done":
                    finish_reason = (payload_obj or {}).get("finish_reason") if isinstance(payload_obj, dict) else None
                    continue
                if event == "error":
                    message = ""
                    if isinstance(payload_obj, dict):
                        message = payload_obj.get("message") or payload_obj.get("error") or ""
                    raise ProviderError("Trae 模型报错：%s" % mask_text(message or data, 200), code="upstream_error", status=502)
            if not started and finish_reason is None:
                raise ProviderError("Trae 没有返回模型输出，请稍后重试或换一个模型。", code="upstream_protocol_error", status=502)
            final = {"role": "assistant"}
            yield sse_chunk(completion_id, model, created, delta=final, finish_reason=finish_reason or "stop")
            if usage:
                yield sse_chunk(completion_id, model, created, choices=[], usage=usage)


class TraeCN(TraeBase):
    key = "trae-cn"
    name = "Trae"
    region = "CN"
    region_label = "国内版"
    tagline = "Trae CN · 内置模型"
    default_ide_host = IDE_HOST_CN
    default_api_host = API_HOST_CN
    pay_version = "v2"
    order = 20


class TraeIntl(TraeBase):
    key = "trae-intl"
    name = "Trae"
    region = "INTL"
    region_label = "国际版"
    tagline = "Trae International · 内置模型"
    default_ide_host = IDE_HOST_INTL
    default_api_host = API_HOST_INTL
    pay_version = "v1"
    order = 21
    experimental = True
