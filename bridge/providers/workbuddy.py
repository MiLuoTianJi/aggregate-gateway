"""WorkBuddy 国内 / 国际适配器。

凭据读取基于 MIT 项目 workbuddy-shared-model 的公开思路并做了扩展：
  - 自动发现国内（WorkBuddy.exe）与国际版（WorkBuddyAI.exe）安装；
  - 借 Electron 内部绑定导出 atRestSecretKey，AES-256-GCM 解开凭据信封；
  - 支持手动指定程序路径、手动粘贴 access token；
  - 查询套餐/积分（billing/meter）与模型目录（enterprises/personal/models）；
  - 通过 /v2/chat/completions 流式调用内置模型。
"""
from __future__ import annotations

import base64
import glob
import hashlib
import json
import os
import re
import struct
import subprocess
import time
import urllib.error
import uuid
from datetime import datetime

from ..discovery import (appdata_dir, drive_letters, expand_patterns, home_dir, localappdata_dir,
                         newest_first, read_json_file, registry_installs, version_tuple)
from ..util import (DEFAULT_UA, ProviderError, describe_http_error, http_json, iter_sse, mask_text,
                    new_id, open_stream, parse_json_text)
from .base import Provider, extract_text, now_iso, sse_chunk

AUTH_REL = ("CodeBuddyExtension", "Data", "Public", "auth")

PAID_LINES = [
    {"freeId": "hy3", "paidId": "hy3-x", "displayName": "Hy3"},
    {"freeId": "hy4", "paidId": "hy4-x", "displayName": "Hy4"},
]


# ------------------------------------------------------------------ 加解密

def _lp(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def _aad(key_id: str, suite: int) -> bytes:
    return (
        b"WB-AAD\0" + b"\x01" + _lp(b"WBEV1") + _lp(b"sym-v1")
        + struct.pack(">I", suite) + _lp(key_id.encode("utf-8")) + b"\x02\x00\x00"
    )


def _b64d(value):
    if isinstance(value, str):
        return base64.b64decode(value)
    if isinstance(value, (bytes, bytearray)):
        return base64.b64decode(bytes(value))
    raise ValueError("bad base64 field")


def open_envelope(wrap, key: bytes) -> str:
    """解一个 WorkBuddy 信封字段；本来就是明文则原样返回。"""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if not isinstance(wrap, dict) or wrap.get("$wbEncrypted") != 1:
        return wrap if isinstance(wrap, str) and wrap else ""
    env = json.loads(_b64d(wrap.get("envelope")).decode("utf-8"))
    kid = hashlib.sha256(key).hexdigest()[:16]
    if str(env.get("keyId")) != kid:
        raise ValueError("信封 keyId 与本地密钥不匹配（WorkBuddy 版本可能已变更）")
    aad = _aad(str(env.get("keyId")), int(env.get("suite", 0)))
    plain = AESGCM(key).decrypt(_b64d(env.get("nonce")), _b64d(env.get("ciphertext")) + _b64d(env.get("authTag")), aad)
    return plain.decode("utf-8")


def _at_rest_key(exe: str) -> bytes:
    """借 WorkBuddy 自身的 Electron 内部绑定导出主密钥。"""
    code = ("try{process.stdout.write(process._linkedBinding('electron_browser_workbuddy_storage')"
            ".loggerGet())}catch(e){process.exitCode=3;process.stderr.write(String((e&&e.message)||e))}")
    env = dict(os.environ)
    env["ELECTRON_RUN_AS_NODE"] = "1"
    env.pop("PYTHONPATH", None)
    try:
        cp = subprocess.run([exe, "-e", code], env=env, capture_output=True, timeout=60,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as exc:
        if getattr(exc, "winerror", None) == 740 or "740" in str(exc):
            raise ProviderError("读取 WorkBuddy 登录信息需要管理员权限，请右键以管理员身份运行本程序。",
                                code="elevation_required") from None
        raise ProviderError("无法启动 WorkBuddy 程序读取密钥：%s" % mask_text(exc, 120), code="exec_failed") from None
    except subprocess.TimeoutExpired:
        raise ProviderError("读取 WorkBuddy 密钥超时，请重试。", code="timeout") from None
    if cp.returncode != 0 or not cp.stdout:
        raise ProviderError("读取登录信息失败。请确认 WorkBuddy 已登录、路径正确，必要时以管理员身份重试。",
                            code="decrypt_failed")
    try:
        secret = json.loads(cp.stdout.decode("utf-8", "replace")).get("atRestSecretKey", "")
    except ValueError:
        secret = ""
    if not secret:
        raise ProviderError("WorkBuddy 返回的主密钥为空，客户端版本可能已变更。", code="decrypt_failed")
    return hashlib.sha256(secret.encode("utf-8")).digest()


def _iso_ms(ms):
    if not ms:
        return None
    try:
        return datetime.fromtimestamp(int(ms) / 1000).isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError):
        return None


def parse_rate(value):
    """Parse a WorkBuddy credit multiplier, preserving sub-0.1 precision."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        match = re.search(r"(?:x|×)?\s*([0-9]+(?:\.[0-9]+)?)", value.strip(), re.I)
        if not match:
            return None
        try:
            number = float(match.group(1))
        except ValueError:
            return None
    else:
        return None
    return number if 0 <= number < 1000 else None


def credit_rate(value):
    """Format a credit rate without turning 0.001 into 0.00."""
    if value is None:
        return "未知"
    text = ("%.6f" % float(value)).rstrip("0").rstrip(".")
    return text or "0"


# ------------------------------------------------------------------ 应用发现

def _runtime_executable(path):
    """启动器（WorkBuddy.exe）不能执行 Electron JS，需要换到 versions/*/xxx-app.exe。"""
    path = str(path or "").strip().strip('"')
    if not os.path.isfile(path):
        return ""
    name = os.path.basename(path).lower()
    if name in ("workbuddy.exe", "workbuddyai.exe"):
        folder = os.path.dirname(path)
        candidates = []
        for pattern in ("versions/*/WorkBuddy-app.exe", "versions/*/WorkBuddyAI-app.exe",
                        "versions/*/WorkBuddy.exe", "versions/*/WorkBuddyAI.exe"):
            candidates.extend(glob.glob(os.path.join(folder, pattern)))
        candidates = [p for p in candidates if os.path.isfile(p)]
        if candidates:
            return newest_first(candidates)[0]
        return ""
    return path


def _product_info(exe):
    """读取 resources/app.asar.unpacked/cli/product.json。"""
    for base in (os.path.dirname(exe), os.path.dirname(os.path.dirname(exe))):
        path = os.path.join(base, "resources", "app.asar.unpacked", "cli", "product.json")
        data = read_json_file(path)
        if isinstance(data, dict):
            return data
    return {}


def _detect_region(exe, info=None):
    info = info if info is not None else _product_info(exe)
    endpoint = str(info.get("endpoint") or "")
    product = str(info.get("productName") or "")
    if "workbuddy.ai" in endpoint or "AI" in product and "WorkBuddy AI" in product:
        return "INTL"
    if endpoint:
        return "CN"
    return "INTL" if "workbuddyai" in exe.lower() else "CN"


def _candidate_patterns():
    patterns = [
        r"{LOCALAPPDATA}\WorkBuddyAI\versions\*\WorkBuddyAI-app.exe",
        r"{LOCALAPPDATA}\Programs\WorkBuddyAI\versions\*\WorkBuddyAI-app.exe",
        r"{PROGRAMFILES}\WorkBuddyAI\versions\*\WorkBuddyAI-app.exe",
        r"{PROGRAMFILESX86}\WorkBuddyAI\versions\*\WorkBuddyAI-app.exe",
        r"{LOCALAPPDATA}\WorkBuddy\versions\*\WorkBuddy-app.exe",
        r"{LOCALAPPDATA}\Programs\WorkBuddy\versions\*\WorkBuddy-app.exe",
        r"{PROGRAMFILES}\WorkBuddy\versions\*\WorkBuddy-app.exe",
        r"{PROGRAMFILESX86}\WorkBuddy\versions\*\WorkBuddy-app.exe",
        r"{LOCALAPPDATA}\WorkBuddy\WorkBuddy.exe",
        r"{LOCALAPPDATA}\Programs\WorkBuddy\WorkBuddy.exe",
        r"{LOCALAPPDATA}\WorkBuddyAI\WorkBuddyAI.exe",
        r"{LOCALAPPDATA}\Programs\WorkBuddyAI\WorkBuddyAI.exe",
        r"{PROGRAMFILES}\WorkBuddy\WorkBuddy.exe",
        r"{PROGRAMFILES}\WorkBuddyAI\WorkBuddyAI.exe",
        r"{PROGRAMFILESX86}\WorkBuddy\WorkBuddy.exe",
        r"{PROGRAMFILESX86}\WorkBuddyAI\WorkBuddyAI.exe",
        r"{USERPROFILE}\AppData\Local\WorkBuddy\WorkBuddy.exe",
        r"{USERPROFILE}\AppData\Local\WorkBuddyAI\WorkBuddyAI.exe",
    ]
    for drive in drive_letters():
        root = "%s:\\" % drive
        for suffix in (
            r"WorkBuddy\WorkBuddy.exe", r"WorkBuddyAI\WorkBuddyAI.exe",
            r"APP\WorkBuddy\WorkBuddy.exe", r"APP\WorkBuddyAI\WorkBuddyAI.exe",
            r"Apps\WorkBuddy\WorkBuddy.exe", r"Apps\WorkBuddyAI\WorkBuddyAI.exe",
            r"Program Files\WorkBuddy\WorkBuddy.exe", r"Program Files\WorkBuddyAI\WorkBuddyAI.exe",
            r"WorkBuddy\versions\*\WorkBuddy-app.exe", r"WorkBuddyAI\versions\*\WorkBuddyAI-app.exe",
            r"APP\WorkBuddy\versions\*\WorkBuddy-app.exe", r"APP\WorkBuddyAI\versions\*\WorkBuddyAI-app.exe",
        ):
            patterns.append(root + suffix)
    return patterns


def discover_workbuddy():
    """返回全部 WorkBuddy 安装：[{region, appPath, launcher, version, productName}]。"""
    found = []

    def add(path):
        runtime = _runtime_executable(path)
        if not runtime:
            return
        for item in found:
            if os.path.normcase(item["appPath"]) == os.path.normcase(runtime):
                return
        info = _product_info(runtime)
        found.append({
            "region": _detect_region(runtime, info),
            "appPath": runtime,
            "launcher": path,
            "version": ".".join(str(x) for x in version_tuple(runtime)),
            "productName": info.get("productName") or "",
        })

    for entry in registry_installs(["workbuddy"]):
        icon = entry.get("display_icon") or ""
        icon = icon.split(",")[0].strip().strip('"')
        if icon and icon.lower().endswith(".exe"):
            add(icon)
        location = entry.get("install_location") or ""
        if location:
            for name in ("WorkBuddy.exe", "WorkBuddyAI.exe"):
                add(os.path.join(location, name))
    for path in expand_patterns(_candidate_patterns()):
        add(path)
    found.sort(key=lambda item: (version_tuple(item["appPath"]), item["appPath"].lower()), reverse=True)
    return found


def auth_file_for(region):
    auth_id = "workbuddy-desktop-ai" if region == "INTL" else "workbuddy-desktop"
    primary = os.path.join(localappdata_dir(), *AUTH_REL, auth_id + ".info")
    alt = os.path.join(home_dir(), ".workbuddy", "auth", auth_id + ".info")
    existing = [path for path in (primary, alt) if os.path.isfile(path)]
    if existing:
        return max(existing, key=lambda path: os.path.getmtime(path))
    return primary


# ------------------------------------------------------------------ 适配器

class WorkBuddyBase(Provider):
    family = "workbuddy"
    glyph = "W"
    supports_tools = True
    order = 10

    region = "CN"
    default_base = "https://www.workbuddy.cn"
    product_label = "WorkBuddy"
    chat_note = "已自动附加 WorkBuddy 官方网关请求头与设备令牌；若仍提示 11128，请更新 WorkBuddy 客户端并重新连接。"

    def __init__(self, store, settings):
        super().__init__(store, settings)
        self._scan_cache = None
        self._device_token_cache = {"key": "", "value": "", "expires": 0}

    # ---------- 扫描 ----------
    def scan(self):
        apps = discover_workbuddy()
        mine = [a for a in apps if a["region"] == self.region]
        cfg = self.config()
        manual_path = cfg.get("appPath") or ""
        app = None
        if manual_path:
            runtime = _runtime_executable(manual_path)
            if runtime:
                app = {"appPath": runtime, "launcher": manual_path, "region": self.region,
                       "version": ".".join(str(x) for x in version_tuple(runtime)), "productName": ""}
        if app is None and mine:
            app = mine[0]
        auth_file = auth_file_for(self.region)
        result = {
            "found": bool(app),
            "appPath": app["appPath"] if app else "",
            "launcher": app["launcher"] if app else "",
            "version": app.get("version", "") if app else "",
            "authFile": auth_file,
            "authExists": os.path.isfile(auth_file),
            "detail": "",
            "region": self.region,
            "candidates": [a["appPath"] for a in mine],
        }
        if app and result["authExists"]:
            result["detail"] = "已找到 WorkBuddy 程序和登录凭据文件。"
        elif app:
            result["detail"] = "已找到 WorkBuddy 程序，但还没有登录凭据文件，请先在 WorkBuddy 中登录。"
        else:
            result["detail"] = "未检测到 WorkBuddy %s 安装，可手动选择应用路径或手动填写登录令牌。" % ("国际版" if self.region == "INTL" else "国内版")
        self._scan_cache = result
        return result

    def _base_url(self):
        return (self.config().get("baseUrl") or self.default_base).rstrip("/")

    def _resolve_app(self, manual=None):
        manual_path = (manual or {}).get("appPath") or self.config().get("appPath") or ""
        scan = self.scan()
        app_path = ""
        if manual_path:
            app_path = _runtime_executable(manual_path)
            if not app_path:
                raise ProviderError("所选路径不是有效的 WorkBuddy 程序，请选择 WorkBuddy.exe / WorkBuddyAI.exe 或其 versions 目录下的 *-app.exe。",
                                    code="bad_app_path")
        elif scan.get("appPath"):
            app_path = scan["appPath"]
        return app_path, scan

    # ---------- 读取凭据 ----------
    def _load_auto_credential(self, app_path, scan):
        auth_file = scan.get("authFile") or auth_file_for(self.region)
        if not app_path:
            raise ProviderError("未找到 WorkBuddy %s 程序，请点击「选择应用路径」指定，或改用「手动填写」。"
                                % ("国际版" if self.region == "INTL" else "国内版"),
                                code="app_not_found", hint=scan.get("detail", ""))
        if not os.path.isfile(auth_file):
            raise ProviderError("找不到登录凭据文件，请先打开 WorkBuddy 并登录。", code="auth_file_missing",
                                hint=auth_file)
        doc = read_json_file(auth_file)
        if not isinstance(doc, dict):
            raise ProviderError("登录凭据文件格式无法识别，请重新登录 WorkBuddy。", code="auth_file_invalid")
        auth = doc.get("auth") if isinstance(doc.get("auth"), dict) else doc
        account = doc.get("account") if isinstance(doc.get("account"), dict) else {}
        key = _at_rest_key(app_path)

        def plain(value):
            try:
                return open_envelope(value, key)
            except Exception:
                return ""

        raw_token = auth.get("accessToken")
        token = raw_token if isinstance(raw_token, str) and raw_token.startswith("eyJ") else plain(raw_token)
        if not token:
            raise ProviderError("解出的 accessToken 为空。WorkBuddy 版本升级可能改了加密格式，请改用「手动填写」粘贴令牌。",
                                code="decrypt_failed")
        raw_refresh = auth.get("refreshToken")
        refresh_token = raw_refresh if isinstance(raw_refresh, str) and raw_refresh.startswith("eyJ") else plain(raw_refresh)
        session_state = auth.get("sessionState") if isinstance(auth.get("sessionState"), str) else ""
        domain = auth.get("domain") or ("www.workbuddy.ai" if self.region == "INTL" else "www.workbuddy.cn")
        raw_uid = account.get("uid")
        uid = raw_uid if isinstance(raw_uid, str) else plain(raw_uid)
        nickname = plain(account.get("nickname"))
        enterprise_raw = (account.get("enterpriseId") or account.get("enterprise_id") or doc.get("enterpriseId"))
        enterprise_id = plain(enterprise_raw) if enterprise_raw else ""
        exp = auth.get("expiresAt") or 0
        exp_ms = exp if exp > 0xE8D4A51000 else exp * 1000
        return {
            "token": token,
            "uid": uid or "",
            "nickname": nickname or "",
            "domain": domain,
            "enterpriseId": enterprise_id or "",
            "expiresAtMs": exp_ms,
            "authFile": auth_file,
            "appPath": app_path,
            "clientVersion": scan.get("version") or "",
            "refreshToken": refresh_token or "",
            "sessionState": session_state or "",
            "authFileMtime": os.path.getmtime(auth_file) if os.path.isfile(auth_file) else 0,
        }

    def _manual_credential(self, manual):
        manual = manual or {}
        token = str(manual.get("token") or self.config().get("manualToken") or "").strip()
        if not token:
            saved = self.store.get_secrets(self.key)
            token = saved.get("token", "")
        if not token:
            raise ProviderError("请填写 WorkBuddy 登录令牌（accessToken）。", code="manual_token_required")
        base = str(manual.get("baseUrl") or self.config().get("baseUrl") or self.default_base).rstrip("/")
        uid = str(manual.get("uid") or "").strip()
        nickname = str(manual.get("nickname") or "").strip()
        app_path, client_version = "", ""
        try:
            scan = self.scan()
            app_path = scan.get("appPath") or ""
            client_version = scan.get("version") or ""
            if not uid and app_path and scan.get("authExists"):
                doc = read_json_file(scan["authFile"]) or {}
                account = doc.get("account") if isinstance(doc.get("account"), dict) else {}
                raw_uid = account.get("uid")
                if isinstance(raw_uid, str) and raw_uid:
                    uid = raw_uid
                elif raw_uid and app_path:
                    key = _at_rest_key(app_path)
                    uid = open_envelope(raw_uid, key)
                if not nickname:
                    raw_nick = account.get("nickname")
                    nickname = raw_nick if isinstance(raw_nick, str) else (open_envelope(raw_nick, key) if raw_nick else "")
        except Exception:
            pass
        return {"token": token, "uid": uid, "nickname": nickname or "手动配置账号", "domain": "",
                "enterpriseId": "", "expiresAtMs": 0, "authFile": "", "appPath": app_path,
                "clientVersion": client_version, "base": base, "refreshToken": "", "sessionState": ""}

    # ---------- 请求头 ----------
    def _headers(self, session, accept="application/json, text/plain, */*"):
        base = session["base"]
        version = session.get("clientVersion") or "5.13.1"
        headers = {
            "Accept": accept,
            "Authorization": "Bearer " + session["token"],
            "X-Request-ID": uuid.uuid4().hex,
            "X-Requested-With": "XMLHttpRequest",
            "Origin": base,
            "Referer": base + "/",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                          "WorkBuddy/%s Chrome/138.0.0.0 Electron/38.0.0 Safari/537.36" % version,
        }
        if session.get("uid"):
            headers["X-User-Id"] = session["uid"]
        domain = session.get("domain") or ("www.workbuddy.ai" if self.region == "INTL" else "www.workbuddy.cn")
        headers["X-Domain"] = domain
        if session.get("enterpriseId"):
            headers["X-Enterprise-Id"] = session["enterpriseId"]
            headers["X-Tenant-Id"] = session["enterpriseId"]
        return headers

    def _turing_device_token(self, session):
        """使用 WorkBuddy 安装包自带的 Turing SDK 生成并缓存官方设备令牌。"""
        app_path = session.get("appPath") or ""
        if os.name != "nt" or not app_path:
            return ""
        cache_key = "%s|%s" % (app_path, session.get("clientVersion") or "")
        now = time.time()
        cache = self._device_token_cache
        if cache.get("key") == cache_key and cache.get("value") and now < cache.get("expires", 0):
            return cache["value"]
        resources = os.path.join(os.path.dirname(app_path), "resources")
        product_path = os.path.join(resources, "app.asar.unpacked", "cli", "product.json")
        sdk_dir = os.path.join(resources, "app.asar.unpacked", "native", "turing-sdk")
        if not (os.path.isfile(product_path) and os.path.isdir(sdk_dir)):
            return ""
        config = read_json_file(product_path) or {}
        turing = ((config.get("config") or {}).get("turingSdk") or {}) if isinstance(config, dict) else {}
        try:
            channel = int(turing.get("channelId"))
        except (TypeError, ValueError):
            return ""
        product_name = str(config.get("productName") or ("WorkBuddy AI" if self.region == "INTL" else "WorkBuddy"))
        version = str(session.get("clientVersion") or "0.0.0")
        script = (
            "const sdk=require(%s);"
            "(async()=>{sdk.configure(%d,%s,%s);"
            "const token=await sdk.fetchDeviceToken({usingCachedMessage:true,includesOutdatedMessage:true,"
            "includesDeviceInfo:true,timeoutMs:8000});"
            "if(!token)process.exit(2);process.stdout.write(String(token));"
            "})().catch(e=>{process.stderr.write(String(e&&e.message||e));process.exit(1);});"
        ) % (json.dumps(sdk_dir), channel, json.dumps(product_name), json.dumps(version))
        env = dict(os.environ)
        env["ELECTRON_RUN_AS_NODE"] = "1"
        env.pop("PYTHONPATH", None)
        try:
            cp = subprocess.run([app_path, "-e", script], env=env, capture_output=True, text=True, timeout=25,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:
            return ""
        token = (cp.stdout or "").strip()
        if cp.returncode != 0 or not token:
            return ""
        # The desktop client keeps one device token for its session. Refreshing it
        # every four minutes makes a gateway request look like a fresh device and
        # can invalidate the account's active desktop session upstream.
        expires_at = session.get("expiresAtMs") or 0
        ttl = 24 * 60 * 60
        if expires_at:
            ttl = max(60, min(ttl, int(expires_at / 1000 - now)))
        self._device_token_cache = {"key": cache_key, "value": token, "expires": now + ttl}
        return token

    def _qimei36(self):
        value = (os.environ.get("CODEBUDDY_QIMEI36") or "").strip()
        if value:
            return value
        folders = ("~/.workbuddy-ai", "~/.workbuddy") if self.region == "INTL" else ("~/.workbuddy", "~/.workbuddy-ai")
        for folder in folders:
            doc = read_json_file(os.path.join(home_dir(), folder, "qimei-cache.json"))
            if isinstance(doc, dict):
                qimei = doc.get("qimei36")
                if isinstance(qimei, str) and qimei.strip():
                    return qimei.strip()
        return ""

    def _chat_headers(self, session):
        headers = self._headers(session, accept="text/event-stream")
        headers["Content-Type"] = "application/json"
        trace = uuid.uuid4().hex
        span = uuid.uuid4().hex[:16]
        parent = uuid.uuid4().hex[:16]
        headers.update({
            "X-Conversation-ID": session.get("sessionState") or str(uuid.uuid4()),
            "X-Conversation-Request-ID": str(uuid.uuid4()),
            "X-Conversation-Message-ID": str(uuid.uuid4()),
            "X-Request-ID": str(uuid.uuid4()),
            "X-Agent-Intent": "craft",
            "X-Agent-Purpose": "conversation",
            "x-codebuddy-request": "1",
            "X-IDE-Type": "WorkBuddy",
            "X-IDE-Name": "WorkBuddy",
            "X-IDE-Version": "0.0.0",
            "X-Private-Data": "true",
            "X-Product": "SaaS",
            "traceparent": "00-%s-%s-01" % (trace, span),
            "b3": "%s-%s-1-%s" % (trace, span, parent),
            "X-B3-TraceId": trace, "X-B3-ParentSpanId": parent, "X-B3-SpanId": span, "X-B3-Sampled": "1",
            "X-Trace-ID": trace,
            "X-Custom-Channel-Id": "unknown",
        })
        device_token = self._turing_device_token(session)
        if device_token:
            headers["X-Device-Token"] = device_token
        else:
            headers["X-Device-Token-Error"] = "TURING_PENDING"
        qimei = self._qimei36()
        if qimei:
            headers["X-Device-Id-List"] = json.dumps({"qimei36": qimei}, separators=(",", ":"))
        return headers

    def _refresh_access_token(self, session):
        """Renew this borrowed desktop session instead of repeatedly sending a revoked token."""
        refresh_token = session.get("refreshToken") or ""
        if not refresh_token:
            return session
        base = session["base"]
        headers = self._headers(session, accept="application/json, text/plain, */*")
        headers["Content-Type"] = "application/json"
        headers["X-Refresh-Token"] = refresh_token
        headers["X-Auth-Refresh-Source"] = "plugin"
        status, payload = http_json("POST", base + "/v2/plugin/auth/token/refresh", headers=headers, body={}, timeout=25)
        data = (payload.get("data") if isinstance(payload, dict) else None)
        data = data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), dict) else data
        if not isinstance(data, dict):
            raise ProviderError("WorkBuddy 会话已失效，请重新登录桌面客户端后再读取。",
                                code="auth_expired", status=status or 401)
        data = {("accessToken" if key == "access_token" else "refreshToken" if key == "refresh_token" else "expiresIn" if key == "expires_in" else key): value for key, value in data.items()}
        if status != 200 or not data.get("accessToken"):
            raise ProviderError("WorkBuddy 会话已失效，请重新登录桌面客户端后再读取。",
                                code="auth_expired", status=status or 401)
        session = dict(session)
        session["token"] = data["accessToken"]
        for source, target in (("refreshToken", "refreshToken"), ("refreshExpiresIn", "refreshExpiresIn")):
            if data.get(source):
                session[target] = data[source]
        try:
            expires_in = int(data.get("expiresIn") or 0)
            if expires_in > 0:
                session["expiresAtMs"] = int((time.time() + expires_in) * 1000)
        except (TypeError, ValueError):
            pass
        return session

    # ---------- 套餐/积分 ----------
    def _fetch_plan(self, session):
        base = session["base"]
        headers = self._headers(session, accept="application/json, text/plain, */*")
        headers["Content-Type"] = "application/json"
        if session.get("enterpriseId"):
            status, payload = http_json("POST", base + "/billing/meter/get-enterprise-user-usage", headers=headers,
                                        body={}, timeout=25)
            if status == 200 and isinstance(payload, dict) and payload.get("data") is not None:
                data = payload.get("data") or {}
                limit = data.get("limit_num")
                used = data.get("used_num") or 0
                unlimited = limit == -1
                total = None if unlimited else float(limit or 0)
                remaining = None if unlimited else max(0.0, total - float(used))
                return {
                    "planName": "企业版",
                    "isPaid": True,
                    "total": total, "remaining": remaining, "used": float(used),
                    "unit": "credits", "currency": "credits",
                    "unlimited": unlimited,
                    "expiresAt": _iso_ms(session.get("expiresAtMs")),
                    "packages": [],
                    "note": "企业额度",
                }
        status, payload = http_json("POST", base + "/billing/meter/get-user-resource-summary", headers=headers,
                                    body={}, timeout=25)
        if status != 200:
            raise ProviderError(describe_http_error(status, payload, "WorkBuddy 计费接口"),
                                code="billing_http_%s" % status, status=status)
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise ProviderError("WorkBuddy 计费接口返回了无法识别的数据。", code="billing_invalid")
        packages = []
        total = remain = used = 0.0
        for item in data.get("Packages") or []:
            if not isinstance(item, dict):
                continue
            try:
                p_total = float(item.get("CycleTotalCapacity") or 0)
                p_remain = float(item.get("CycleRemainCapacity") or 0)
                p_used = float(item.get("CycleUsedCapacity") or 0)
            except (TypeError, ValueError):
                continue
            packages.append({
                "code": item.get("PackageCode") or "",
                "total": p_total, "remaining": p_remain, "used": p_used,
                "unit": item.get("CapacityUnit") or "credits",
            })
            total += p_total
            remain += p_remain
            used += p_used
        if not packages and data.get("TotalCredits") is not None:
            try:
                remain = float(data.get("TotalCredits") or 0)
            except (TypeError, ValueError):
                remain = 0.0
        plan_name = str(data.get("SubscriptionPackageName") or "").strip() or ("Free" if not data.get("IsPaidUser") else "Pro")
        return {
            "planName": plan_name,
            "isPaid": bool(data.get("IsPaidUser")),
            "total": round(total, 4),
            "remaining": round(remain, 4),
            "used": round(used, 4),
            "unit": "credits", "currency": "credits",
            "unlimited": False,
            "expiresAt": _iso_ms(session.get("expiresAtMs")),
            "packages": packages,
            "note": "套餐额度",
        }

    # ---------- 模型目录 ----------
    def _fetch_models(self, session):
        base = session["base"]
        headers = self._headers(session)
        paths = (["/v2/enterprises/personal/models", "/console/enterprises/personal/models"]
                 if self.region == "CN" else
                 ["/console/enterprises/personal/models", "/v2/enterprises/personal/models"])
        data, last_status, last_payload = None, 0, None
        for path in paths:
            status, payload = http_json("GET", base + path, headers=headers, timeout=25)
            last_status, last_payload = status, payload
            if status == 200 and isinstance(payload, dict):
                inner = payload.get("data") if isinstance(payload.get("data"), dict) else payload
                if isinstance(inner.get("models"), list):
                    data = inner
                    break
        if last_status == 401:
            session = self._refresh_access_token(session)
            if self.session is not None:
                self.session = session
            status, payload = http_json("GET", base + paths[0], headers=self._headers(session), timeout=25)
            last_status, last_payload = status, payload
            if status == 200 and isinstance(payload, dict):
                inner = payload.get("data") if isinstance(payload.get("data"), dict) else payload
                if isinstance(inner.get("models"), list):
                    data = inner
        if data is None:
            raise ProviderError(describe_http_error(last_status, last_payload, "WorkBuddy 模型目录"),
                                code="models_http_%s" % last_status, status=last_status)
        raw = data.get("models") or []
        cli_ids = None
        for agent in data.get("agents") or []:
            if isinstance(agent, dict) and agent.get("name") == "cli" and isinstance(agent.get("models"), list):
                cli_ids = [x for x in agent["models"] if isinstance(x, str)]
                break
        roster_ids = []
        for m in raw:
            if not isinstance(m, dict):
                continue
            if m.get("disabled") is True or not isinstance(m.get("id"), str) or not m.get("id"):
                continue
            if m.get("maxInputTokens", 0) <= 0 or m.get("maxOutputTokens", 0) <= 0:
                continue
            roster_ids.append(m["id"])
        roster = set(cli_ids if cli_ids else roster_ids)
        models = []
        for m in raw:
            if not isinstance(m, dict) or m.get("disabled") is True:
                continue
            model_id = m.get("id")
            if not isinstance(model_id, str) or not model_id:
                continue
            if m.get("maxInputTokens", 0) <= 0 or m.get("maxOutputTokens", 0) <= 0:
                continue
            if model_id.startswith(("auto", "fast-model", "balanced-model", "deep-model")):
                continue
            rate = parse_rate(m.get("credits"))
            if rate is None:
                for field in ("multiplier", "modelCredits", "creditMultiplier", "ratio", "rate"):
                    rate = parse_rate(m.get(field))
                    if rate is not None:
                        break
            tier = ""
            for line in PAID_LINES:
                if model_id == line["freeId"]:
                    tier = "每日限免（用完切 %s）" % line["paidId"]
                elif model_id == line["paidId"]:
                    tier = "付费线"
            description = ""
            for field in ("description", "desc", "intro", "introduction", "summary",
                          "modelDescription", "displayDesc", "model_desc", "remark", "tagline"):
                value = m.get(field)
                if isinstance(value, str) and value.strip():
                    description = value.strip()
                    break
            if not description:
                # WorkBuddy 的模型目录按语言分字段返回介绍，中文客户端优先中文。
                fields = ("descriptionEn", "descriptionZh") if self.region == "INTL" else ("descriptionZh", "descriptionEn")
                for field in fields:
                    value = m.get(field)
                    if isinstance(value, str) and value.strip():
                        description = value.strip()
                        break
            if not description and m.get("vendor"):
                description = "%s 提供" % m["vendor"]
            if not description and isinstance(m.get("tags"), list):
                description = " · ".join(str(x).strip() for x in m["tags"] if str(x).strip())
            models.append({
                "id": model_id,
                "name": m.get("name") or model_id,
                "context": m.get("maxInputTokens"),
                "maxOutput": m.get("maxOutputTokens"),
                "multiplier": rate,
                "description": description,
                "billing": ("×%s 积分" % credit_rate(rate)) if rate is not None else "积分倍率未知",
                "tools": m.get("supportsToolCall") is not False,
                "images": m.get("disabledMultimodal") is not True and m.get("supportsImages") is True,
                "reasoning": bool(m.get("supportsReasoning") or m.get("reasoning") or m.get("onlyReasoning")),
                "vendor": str(m.get("vendor") or "").strip(),
                "logoUrl": str(m.get("iconUrl_en") or m.get("iconUrl") or "").strip(),
                "maxAllowedSize": m.get("maxAllowedSize"),
                "note": tier,
                "tier": tier,
                "inCliRoster": model_id in roster,
            })
        models.sort(key=lambda x: (x["multiplier"] if x["multiplier"] is not None else 1e9, x["id"]))
        return models, (cli_ids or roster_ids)

    # ---------- 连接 ----------
    def connect(self, mode="auto", manual=None):
        cfg = self.config()
        manual = manual or {}
        saved_manual = cfg.get("mode") == "manual" or cfg.get("useManual")
        try:
            if mode == "manual" or (mode == "auto" and saved_manual and (cfg.get("baseUrl") or cfg.get("manualToken"))):
                session = self._manual_credential(manual)
                source = "manual"
                if manual.get("token"):
                    self.store.set_secrets(self.key, {"token": session["token"]})
                    cfg["useManual"] = True
                    if manual.get("baseUrl"):
                        cfg["baseUrl"] = manual["baseUrl"].strip()
                    if manual.get("uid"):
                        cfg["uid"] = manual["uid"].strip()
                    self.save_config()
            else:
                app_path, scan = self._resolve_app(manual)
                cred = self._load_auto_credential(app_path, scan)
                session = dict(cred)
                session["base"] = self._base_url() if cfg.get("baseUrl") else (
                    "https://www.workbuddy.ai" if self.region == "INTL" else "https://www.workbuddy.cn")
                source = "auto"
                if manual.get("appPath"):
                    cfg["appPath"] = manual["appPath"]
                    self.save_config()
            # 手动模式下如果填写了自定义 baseUrl，覆盖默认值
            if manual.get("baseUrl"):
                session["base"] = manual["baseUrl"].strip().rstrip("/")
            elif source == "auto":
                session["base"] = session.get("base") or self._base_url()
            session.setdefault("clientVersion", "5.13.1")
            models, roster = self._fetch_models(session)
            if isinstance(self.session, dict):
                session = self.session
            plan, plan_error = None, ""
            try:
                plan = self._fetch_plan(session)
            except ProviderError as exc:
                plan_error = exc.message
            extra_ids = [x for x in (cfg.get("manualModels") or []) if isinstance(x, str) and x]
            existing = {m["id"] for m in models}
            for model_id in extra_ids:
                if model_id not in existing:
                    models.append({"id": model_id, "name": model_id, "billing": "手动添加", "tools": True})
            models = self.apply_model_flags(models)
            self.session = session
            account_name = session.get("nickname") or ("WorkBuddy 用户" if session.get("uid") else "手动配置账号")
            meta = {
                "appPath": session.get("appPath", ""),
                "authFile": session.get("authFile", ""),
                "baseUrl": session["base"],
                "uid": session.get("uid", ""),
                "domain": session.get("domain", ""),
                "expiresAt": datetime.fromtimestamp(session["expiresAtMs"] / 1000).isoformat(timespec="seconds")
                if session.get("expiresAtMs") else None,
                "scan": self._scan_cache or self.scan(),
                "note": plan_error or "",
                "capabilityNote": getattr(self, "chat_note", ""),
            }
            return self.set_state(
                status="connected", source=source, error="", plan=plan, models=models,
                account={"name": account_name, "uid": session.get("uid", ""),
                         "detail": "%s · %s" % (self.product_label, "手动令牌" if source == "manual" else "本机登录")},
                meta=meta,
            )
        except ProviderError as exc:
            return self.fail(exc.message + ((" · " + exc.hint) if exc.hint else ""), code=exc.code)
        except Exception as exc:
            return self.fail("读取 WorkBuddy 登录信息失败：%s" % mask_text(exc, 200))

    def refresh(self):
        if not self.session:
            return self.connect("auto")
        session = self.session
        try:
            models, _ = self._fetch_models(session)
            plan, plan_error = None, ""
            try:
                plan = self._fetch_plan(session)
            except ProviderError as exc:
                plan_error = exc.message
            extra_ids = [x for x in (self.config().get("manualModels") or []) if isinstance(x, str) and x]
            existing = {m["id"] for m in models}
            for model_id in extra_ids:
                if model_id not in existing:
                    models.append({"id": model_id, "name": model_id, "billing": "手动添加", "tools": True})
            models = self.apply_model_flags(models)
            meta = dict(self.state.get("meta") or {})
            meta["note"] = plan_error
            return self.set_state(status="connected", error="", plan=plan, models=models, meta=meta)
        except ProviderError as exc:
            if exc.status in (401, 403):
                return self.fail(exc.message + " 请重新登录 WorkBuddy 后再读取。", code=exc.code)
            meta = dict(self.state.get("meta") or {})
            meta["note"] = exc.message
            return self.set_state(meta=meta)

    # ---------- 对话 ----------
    def stream_chat(self, payload, model):
        if not self.session:
            raise ProviderError("WorkBuddy 尚未连接。", code="not_connected", status=503)
        base = self.session["base"]
        body = dict(payload)
        body["model"] = model
        body["stream"] = True
        body.pop("stream_options", None)
        messages = body.get("messages")
        if not isinstance(messages, list) or not messages:
            raise ProviderError("请求缺少 messages。", code="invalid_request", status=400)
        # WorkBuddy 网关要求首条消息必须是 system 提示词；外部请求没有时补一条默认提示。
        if not isinstance(messages[0], dict) or messages[0].get("role") != "system":
            body["messages"] = [{"role": "system", "content": "You are a helpful assistant."}] + list(messages)
        headers = self._chat_headers(self.session)
        completion_id = new_id("chatcmpl-")
        created = int(__import__("time").time())
        usage = None
        finish_reason = None
        saw_chunk = False
        with open_stream("POST", base + "/v2/chat/completions", headers=headers, body=body, timeout=300) as (status, resp_headers, resp):
            content_type = ""
            for k, v in resp_headers.items():
                if k.lower() == "content-type":
                    content_type = v.lower()
            if "text/event-stream" not in content_type:
                text = resp.read(262144).decode("utf-8", "replace")
                parsed = parse_json_text(text)
                if isinstance(parsed, dict) and isinstance(parsed.get("choices"), list):
                    # 少数情况下上游直接返回完整 JSON
                    for chunk in self._chunks_from_completion(parsed, completion_id, created, model):
                        yield chunk
                    return
                if isinstance(parsed, dict):
                    code_num = parsed.get("code")
                    if code_num == 11128 or "request illegal" in str(parsed.get("msg") or "").lower():
                        raise ProviderError(
                            "WorkBuddy %s 的聊天接口未通过渠道校验（11128）。请确认 WorkBuddy 已登录且客户端版本较新，"
                            "然后重新连接；如果仍失败，请改用其他已连接模型或自定义中转站。"
                            % ("国际版" if self.region == "INTL" else "国内版"),
                            code="channel_verification", status=502)
                    raise ProviderError(describe_http_error(status, parsed, "WorkBuddy"),
                                        code="upstream_error", status=status or 502)
                raise ProviderError("WorkBuddy 返回了无法识别的响应。", code="upstream_protocol_error", status=502)
            for event, data in iter_sse(resp):
                if not data or data.strip() == "[DONE]":
                    continue
                chunk = parse_json_text(data)
                if not isinstance(chunk, dict):
                    continue
                if chunk.get("error"):
                    err = chunk["error"]
                    message = err.get("message") if isinstance(err, dict) else str(err)
                    code_num = err.get("code") if isinstance(err, dict) else None
                    raise ProviderError("WorkBuddy 模型报错：%s" % mask_text(message, 200),
                                        code="upstream_error",
                                        status=400 if code_num in (400, 403) else 502)
                saw_chunk = True
                chunk["model"] = model
                if chunk.get("usage"):
                    usage = chunk["usage"]
                for choice in chunk.get("choices") or []:
                    if choice.get("finish_reason"):
                        finish_reason = choice["finish_reason"]
                yield chunk
            if not saw_chunk:
                raise ProviderError("WorkBuddy 没有返回任何内容，请稍后重试。", code="upstream_protocol_error", status=502)
            if usage:
                yield sse_chunk(completion_id, model, created, choices=[], usage=usage)

    @staticmethod
    def _chunks_from_completion(completion, completion_id, created, model):
        for choice in completion.get("choices") or []:
            message = choice.get("message") or {}
            delta = {"role": "assistant"}
            if message.get("content") is not None:
                delta["content"] = message["content"]
            if message.get("reasoning_content"):
                delta["reasoning_content"] = message["reasoning_content"]
            if message.get("tool_calls"):
                delta["tool_calls"] = [dict(call, index=i) for i, call in enumerate(message["tool_calls"])]
            yield sse_chunk(completion_id, model, created, delta=delta, finish_reason=choice.get("finish_reason"))
        if completion.get("usage"):
            yield sse_chunk(completion_id, model, created, choices=[], usage=completion["usage"])


class WorkBuddyCN(WorkBuddyBase):
    key = "workbuddy-cn"
    name = "WorkBuddy"
    region = "CN"
    region_label = "国内版"
    tagline = "腾讯 WorkBuddy 桌面端"
    default_base = "https://www.workbuddy.cn"
    product_label = "WorkBuddy"
    order = 10


class WorkBuddyIntl(WorkBuddyBase):
    key = "workbuddy-intl"
    name = "WorkBuddy AI"
    region = "INTL"
    region_label = "国际版"
    tagline = "WorkBuddy AI 国际版"
    default_base = "https://www.workbuddy.ai"
    product_label = "WorkBuddy AI"
    order = 11
    chat_note = "已自动附加 WorkBuddy AI 官方网关请求头、Turing 设备令牌与设备标识；若仍提示 11128，请更新 WorkBuddy AI 客户端并重新连接。"
