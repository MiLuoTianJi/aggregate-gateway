"""DeepSeek Harness（dsh）适配器。

凭据来源：$DSH_HOME/.credentials.yaml（默认 ~/.dsh）
  records.deepseek-account-platform/default.payload.token  —— 平台授权令牌
资料/余额：GET https://platform.deepseek.com/auth-api/v0/users/current
           GET https://platform.deepseek.com/api/v0/users/get_user_summary
           （请求头 x-dsh-auth-token + x-client-platform + x-client-version）
模型/对话：https://api.deepseek.com/models 与 /chat/completions（同样使用 x-dsh-auth-token）
"""
from __future__ import annotations

import os

import yaml

from ..discovery import expand_patterns, home_dir, read_json_file, registry_installs
from ..util import DEFAULT_UA, ProviderError, describe_http_error, http_json, mask_text, open_stream, parse_json_text
from .base import Provider, now_iso, sse_chunk

DEFAULT_PLATFORM = "https://platform.deepseek.com"
DEFAULT_INFERENCE = "https://api.deepseek.com"


def dsh_home():
    return os.environ.get("DSH_HOME") or os.path.join(home_dir(), ".dsh")


def discover_deepseek():
    home = dsh_home()
    cred = os.path.join(home, ".credentials.yaml")
    apps = []
    for entry in registry_installs(["deepseek harness", "deepseek-harness"]):
        icon = (entry.get("display_icon") or "").split(",")[0].strip().strip('"')
        if icon and icon.lower().endswith(".exe") and os.path.isfile(icon):
            apps.append(icon)
        location = entry.get("install_location") or ""
        if location:
            candidate = os.path.join(location, "DeepSeek Harness.exe")
            if os.path.isfile(candidate):
                apps.append(candidate)
    apps.extend(expand_patterns([
        r"{LOCALAPPDATA}\Programs\DeepSeek Harness\DeepSeek Harness.exe",
        r"{PROGRAMFILES}\DeepSeek Harness\DeepSeek Harness.exe",
    ]))
    for drive in "CDEF":
        candidate = "%s:\\APP\\deepseek-harness\\DeepSeek Harness.exe" % drive
        if os.path.isfile(candidate):
            apps.append(candidate)
    app_path = apps[0] if apps else ""
    runtime = read_json_file(os.path.join(home, "dsh-runtimes", "dsh-primary-runtime", "runtime.json")) or {}
    return {
        "found": bool(app_path) or os.path.isdir(home),
        "appPath": app_path,
        "authFile": cred,
        "authExists": os.path.isfile(cred),
        "dshHome": home,
        "desktopVersion": runtime.get("desktopVersion") or "",
    }


def parse_credentials(path):
    """解析 .credentials.yaml，返回 {token, issuer, refs, records}。"""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            doc = yaml.safe_load(handle) or {}
    except OSError:
        raise ProviderError("找不到 DeepSeek Harness 凭据文件，请先打开 DeepSeek Harness 并登录。",
                            code="auth_file_missing", hint=path) from None
    except yaml.YAMLError as exc:
        raise ProviderError("DeepSeek Harness 凭据文件格式无法解析。", code="auth_file_invalid",
                            hint=mask_text(exc, 120)) from None
    if not isinstance(doc, dict):
        raise ProviderError("DeepSeek Harness 凭据文件内容为空。", code="auth_file_invalid")
    records = doc.get("records") or {}
    refs = doc.get("refs") or {}
    record = records.get("deepseek-account-platform/default") if isinstance(records, dict) else None
    payload = (record or {}).get("payload") if isinstance(record, dict) else None
    token = (payload or {}).get("token") if isinstance(payload, dict) else ""
    issuer = (payload or {}).get("issuer") if isinstance(payload, dict) else ""
    return {
        "token": token if isinstance(token, str) else "",
        "issuer": issuer if isinstance(issuer, str) else "",
        "refs": refs if isinstance(refs, dict) else {},
        "records": records if isinstance(records, dict) else {},
    }


class DeepSeekHarness(Provider):
    key = "deepseek"
    family = "deepseek"
    name = "DeepSeek Harness"
    region = "GLOBAL"
    region_label = "官方账号"
    glyph = "D"
    tagline = "DeepSeek Harness · 开放平台账号"
    order = 30
    supports_tools = True

    def __init__(self, store, settings):
        super().__init__(store, settings)
        self._scan = None

    def scan(self):
        info = discover_deepseek()
        if info["authExists"]:
            info["detail"] = "已找到 DeepSeek Harness 登录凭据。"
        elif os.path.isdir(info["dshHome"]):
            info["detail"] = "找到 .dsh 目录，但还没有登录记录，请先在 DeepSeek Harness 中登录。"
        else:
            info["detail"] = "未检测到 DeepSeek Harness，可手动填写平台令牌。"
        self._scan = info
        return info

    def _manual(self, manual):
        manual = manual or {}
        token = str(manual.get("token") or "").strip()
        if not token:
            token = self.store.get_secrets(self.key).get("token", "")
        if not token:
            raise ProviderError("请填写 DeepSeek 平台令牌（.credentials.yaml 中的 token）。", code="manual_token_required")
        platform = str(manual.get("platformUrl") or self.config().get("platformUrl") or DEFAULT_PLATFORM).rstrip("/")
        inference = str(manual.get("baseUrl") or self.config().get("baseUrl") or DEFAULT_INFERENCE).rstrip("/")
        return {"token": token, "platform": platform, "inference": inference}

    def _client_version(self):
        scan = self._scan or self.scan()
        version = scan.get("desktopVersion") or "0.3.0-rc.2"
        # 去掉可能的前缀符号，只保留版本号
        return version.lstrip("v") or "0.3.0-rc.2"

    def _headers(self, session, browser=False, accept="application/json"):
        headers = {
            "Accept": accept,
            "x-dsh-auth-token": session["token"],
            "x-client-platform": "win32",
            "x-client-version": session.get("clientVersion") or self._client_version(),
        }
        if browser:
            headers.update({
                "User-Agent": DEFAULT_UA,
                "Origin": session["platform"],
                "Referer": session["platform"] + "/usage",
            })
        return headers

    def connect(self, mode="auto", manual=None):
        cfg = self.config()
        manual = manual or {}
        try:
            if mode == "manual" or (mode == "auto" and (cfg.get("useManual") or cfg.get("mode") == "manual")):
                session = self._manual(manual)
                source = "manual"
                if manual.get("token"):
                    self.store.set_secrets(self.key, {"token": session["token"]})
                    cfg["useManual"] = True
                    if manual.get("baseUrl"):
                        cfg["baseUrl"] = manual["baseUrl"].strip().rstrip("/")
                    if manual.get("platformUrl"):
                        cfg["platformUrl"] = manual["platformUrl"].strip().rstrip("/")
                    self.save_config()
            else:
                scan = self.scan()
                creds = parse_credentials(scan["authFile"])
                if not creds["token"]:
                    raise ProviderError("DeepSeek Harness 尚未登录（凭据文件中没有账号令牌），请先在客户端登录。",
                                        code="not_logged_in")
                issuer = (creds["issuer"] or DEFAULT_PLATFORM).rstrip("/")
                session = {
                    "token": creds["token"],
                    "platform": (cfg.get("platformUrl") or issuer or DEFAULT_PLATFORM).rstrip("/"),
                    "inference": (cfg.get("baseUrl") or DEFAULT_INFERENCE).rstrip("/"),
                }
                source = "auto"
            session["clientVersion"] = self._client_version()
            profile = self._fetch_profile(session)
            balance = self._fetch_balance(session)
            models = self._fetch_models(session)
            extra_ids = [x for x in (cfg.get("manualModels") or []) if isinstance(x, str) and x]
            existing = {m["id"] for m in models}
            for model_id in extra_ids:
                if model_id not in existing:
                    models.append({"id": model_id, "name": model_id, "billing": "手动添加", "tools": True})
            models = self.apply_model_flags(models)
            self.session = session
            name = profile.get("name") or "DeepSeek 用户"
            meta = {
                "appPath": (self._scan or {}).get("appPath", ""),
                "authFile": (self._scan or {}).get("authFile", ""),
                "baseUrl": session["inference"],
                "platformUrl": session["platform"],
                "note": "",
                "scan": self._scan or self.scan(),
                "expiresAt": None,
            }
            return self.set_state(
                status="connected", source=source, error="", plan=balance, models=models,
                account={"name": name, "uid": profile.get("uid", ""), "detail": profile.get("detail") or "DeepSeek 开放平台"},
                meta=meta,
            )
        except ProviderError as exc:
            return self.fail(exc.message + ((" · " + exc.hint) if exc.hint else ""), code=exc.code)
        except Exception as exc:
            return self.fail("读取 DeepSeek Harness 登录信息失败：%s" % mask_text(exc, 200))

    def _fetch_profile(self, session):
        status, payload = http_json("GET", session["platform"] + "/auth-api/v0/users/current",
                                    headers=self._headers(session, browser=True), timeout=25)
        if status in (401, 403):
            raise ProviderError("DeepSeek 平台令牌已失效，请在 DeepSeek Harness 中重新登录。",
                                code="token_expired", status=status)
        if status != 200 or not isinstance(payload, dict):
            raise ProviderError(describe_http_error(status, payload, "DeepSeek 平台"), code="profile_http_%s" % status, status=status)
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        biz = data.get("biz_data") if isinstance(data.get("biz_data"), dict) else data
        masked_mobile = biz.get("mobile_number") or ""
        email = biz.get("email") or ""
        name = masked_mobile or email or "DeepSeek 用户"
        detail = email if (masked_mobile and email and email != masked_mobile) else "DeepSeek 开放平台账号"
        return {
            "uid": str(biz.get("id") or ""),
            "name": name,
            "detail": detail,
        }

    def _fetch_balance(self, session):
        status, payload = http_json("GET", session["platform"] + "/api/v0/users/get_user_summary",
                                    headers=self._headers(session, browser=True), timeout=25)
        if status != 200 or not isinstance(payload, dict):
            raise ProviderError(describe_http_error(status, payload, "DeepSeek 余额接口"), code="balance_http_%s" % status, status=status)
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        biz = data.get("biz_data") if isinstance(data.get("biz_data"), dict) else data
        wallets = biz.get("normal_wallets") or []
        bonus = biz.get("bonus_wallets") or []
        currency, balance = "CNY", 0.0
        for wallet in wallets:
            if isinstance(wallet, dict):
                currency = wallet.get("currency") or currency
                try:
                    balance += float(wallet.get("balance") or 0)
                except (TypeError, ValueError):
                    pass
        bonus_total = 0.0
        for wallet in bonus or []:
            if isinstance(wallet, dict):
                try:
                    bonus_total += float(wallet.get("balance") or 0)
                except (TypeError, ValueError):
                    pass
        packages = [{"code": "normal", "total": None, "remaining": round(balance, 4), "used": None, "unit": currency}]
        if bonus_total:
            packages.append({"code": "bonus", "total": None, "remaining": round(bonus_total, 4), "used": None, "unit": currency})
        return {
            "planName": "按量计费",
            "isPaid": balance > 0 or bonus_total > 0,
            "total": None,
            "remaining": round(balance + bonus_total, 4),
            "used": None,
            "unit": currency,
            "currency": currency,
            "unlimited": False,
            "expiresAt": None,
            "packages": packages,
            "note": "平台账户余额",
        }

    def _fetch_models(self, session):
        status, payload = http_json("GET", session["inference"] + "/models", headers=self._headers(session), timeout=25)
        if status in (401, 403):
            raise ProviderError("DeepSeek 账号令牌无法访问模型接口，请重新登录 DeepSeek Harness。",
                                code="token_expired", status=status)
        if status != 200 or not isinstance(payload, dict):
            raise ProviderError(describe_http_error(status, payload, "DeepSeek 模型接口"), code="models_http_%s" % status, status=status)
        models = []
        for item in payload.get("data") or []:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            caps = item.get("api_capabilities") or {}
            models.append({
                "id": item["id"],
                "name": item.get("name") or item["id"],
                "context": item.get("context_window"),
                "maxOutput": item.get("max_output_tokens"),
                "billing": "按量计费（账户余额）",
                "description": str(item.get("description") or item.get("desc") or "").strip(),
                "tools": True,
                "images": "image" in (item.get("input_modalities") or []),
                "reasoning": bool(item.get("effort") or caps.get("reasoning")),
                "note": "",
            })
        if not models:
            raise ProviderError("DeepSeek 没有返回可用模型。", code="no_models")
        return models

    def refresh(self):
        if not self.session:
            return self.connect("auto")
        try:
            plan = self._fetch_balance(self.session)
            models = self._fetch_models(self.session)
            extra_ids = [x for x in (self.config().get("manualModels") or []) if isinstance(x, str) and x]
            existing = {m["id"] for m in models}
            for model_id in extra_ids:
                if model_id not in existing:
                    models.append({"id": model_id, "name": model_id, "billing": "手动添加", "tools": True})
            models = self.apply_model_flags(models)
            return self.set_state(status="connected", error="", plan=plan, models=models)
        except ProviderError as exc:
            return self.fail(exc.message, code=exc.code)

    def stream_chat(self, payload, model):
        if not self.session:
            raise ProviderError("DeepSeek Harness 尚未连接。", code="not_connected", status=503)
        body = dict(payload)
        body["model"] = model
        body["stream"] = True
        headers = self._headers(self.session, accept="text/event-stream")
        headers["Content-Type"] = "application/json"
        headers["Accept"] = "text/event-stream"
        with open_stream("POST", self.session["inference"] + "/chat/completions", headers=headers, body=body, timeout=300) as (status, resp_headers, resp):
            ctype = ""
            for k, v in resp_headers.items():
                if k.lower() == "content-type":
                    ctype = v.lower()
            if "text/event-stream" not in ctype:
                raw = resp.read(524288).decode("utf-8", "replace")
                parsed = parse_json_text(raw)
                if isinstance(parsed, dict) and parsed.get("choices"):
                    import time as _time
                    created, cid = int(_time.time()), "chatcmpl-" + os.urandom(8).hex()
                    for choice in parsed.get("choices") or []:
                        msg = choice.get("message") or {}
                        delta = {"role": "assistant", "content": msg.get("content")}
                        if msg.get("reasoning_content"):
                            delta["reasoning_content"] = msg["reasoning_content"]
                        if msg.get("tool_calls"):
                            delta["tool_calls"] = [dict(c, index=i) for i, c in enumerate(msg["tool_calls"])]
                        yield sse_chunk(cid, model, created, delta=delta, finish_reason=choice.get("finish_reason"))
                    if parsed.get("usage"):
                        yield sse_chunk(cid, model, created, choices=[], usage=parsed["usage"])
                    return
                raise ProviderError(describe_http_error(status, parsed, "DeepSeek"), code="upstream_error", status=502)
            from ..util import iter_sse
            for event, data in iter_sse(resp):
                if not data or data.strip() == "[DONE]":
                    continue
                chunk = parse_json_text(data)
                if not isinstance(chunk, dict):
                    continue
                if chunk.get("error"):
                    err = chunk["error"]
                    message = err.get("message") if isinstance(err, dict) else str(err)
                    raise ProviderError("DeepSeek 模型报错：%s" % mask_text(message, 200), code="upstream_error", status=502)
                chunk["model"] = model
                yield chunk
