"""本地持久化：非敏感设置用 JSON，令牌用 Windows DPAPI 加密保存。"""
from __future__ import annotations

import base64
import ctypes
import json
import os
import re
import secrets
import tempfile
import threading
from ctypes import wintypes
from pathlib import Path

APP_DIR_NAME = "AggregateGateway"


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def dpapi_available():
    return os.name == "nt"


def _crypt(data, decrypt=False):
    buf = ctypes.create_string_buffer(data)
    source = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    target = _Blob()
    api = ctypes.windll.crypt32.CryptUnprotectData if decrypt else ctypes.windll.crypt32.CryptProtectData
    api.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p,
                    ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    api.restype = wintypes.BOOL
    if not api(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        free = ctypes.windll.kernel32.LocalFree
        free.argtypes = [ctypes.c_void_p]
        free.restype = ctypes.c_void_p
        free(ctypes.cast(target.pbData, ctypes.c_void_p))


def _default_root():
    env = os.environ.get("AGENT_BRIDGE_HOME") or os.environ.get("AGGREGATE_GATEWAY_HOME")
    if env:
        return Path(env)
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        current = Path(base) / APP_DIR_NAME
        legacy = Path(base) / "AgentBridge"
        return legacy if not current.exists() and legacy.exists() else current
    current = Path.home() / ".aggregate-gateway"
    legacy = Path.home() / ".agent-bridge"
    return legacy if not current.exists() and legacy.exists() else current


class StateStore:
    """线程安全的设置/密钥存储。"""

    def __init__(self, root=None, demo=False):
        self.root = Path(root or _default_root())
        self.demo = demo
        self._lock = threading.RLock()

    # ---------- 基础文件操作 ----------
    def _write_json(self, name, value):
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            path = self.root / name
            fd, temporary = tempfile.mkstemp(prefix=".bridge-", suffix=".tmp", dir=str(self.root))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    json.dump(value, stream, ensure_ascii=False, indent=2)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, str(path))
            finally:
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass

    def _read_json(self, name, default=None):
        try:
            value = json.loads((self.root / name).read_text(encoding="utf-8"))
            return value
        except (OSError, ValueError):
            return default

    # ---------- 设置 ----------
    def load_settings(self):
        value = self._read_json("settings.json", {})
        return value if isinstance(value, dict) else {}

    def save_settings(self, value):
        self._write_json("settings.json", value)

    # ---------- 密钥（DPAPI 加密整包） ----------
    def _protect(self, raw: bytes) -> bytes:
        if self.demo or not dpapi_available():
            return b"plain:" + raw
        return b"dpapi:" + _crypt(raw)

    def _unprotect(self, raw: bytes) -> bytes:
        if raw.startswith(b"plain:"):
            return raw[6:]
        if raw.startswith(b"dpapi:"):
            return _crypt(raw[6:], decrypt=True)
        raise ValueError("unknown secret format")

    def _load_secret_store(self):
        doc = self._read_json("secrets.json")
        if not isinstance(doc, dict) or "blob" not in doc:
            return {}
        try:
            raw = self._unprotect(base64.b64decode(doc["blob"]))
            value = json.loads(raw.decode("utf-8"))
            return value if isinstance(value, dict) else {}
        except Exception:
            raise RuntimeError("无法解密本地凭据库。请使用保存凭据时的 Windows 账户运行本程序。") from None

    def _save_secret_store(self, store):
        raw = json.dumps(store, ensure_ascii=False).encode("utf-8")
        self._write_json("secrets.json", {"version": 1, "blob": base64.b64encode(self._protect(raw)).decode("ascii")})

    def get_secrets(self, namespace):
        """返回某个命名空间下的全部密钥 dict（副本）。"""
        try:
            store = self._load_secret_store()
        except RuntimeError:
            return {}
        value = store.get(namespace)
        return dict(value) if isinstance(value, dict) else {}

    def set_secrets(self, namespace, values):
        with self._lock:
            store = self._load_secret_store()
            if values:
                store[namespace] = dict(values)
            else:
                store.pop(namespace, None)
            self._save_secret_store(store)

    def clear_secrets(self, namespace):
        self.set_secrets(namespace, {})

    # ---------- 本地网关 API Key ----------
    def local_api_key(self):
        with self._lock:
            doc = self._read_json("local-key.json")
            if isinstance(doc, dict) and isinstance(doc.get("key"), str) and len(doc["key"]) >= 24:
                return doc["key"]
            key = "sk-bridge-" + secrets.token_urlsafe(28)
            self._write_json("local-key.json", {"key": key})
            return key

    def reset_local_api_key(self):
        with self._lock:
            key = "sk-bridge-" + secrets.token_urlsafe(28)
            self._write_json("local-key.json", {"key": key})
            return key

    # ---------- 自动路由事件 ----------
    def load_routing_events(self):
        events = self._read_json("routing-events.json", [])
        return events if isinstance(events, list) else []

    def save_routing_events(self, events):
        with self._lock:
            self._write_json("routing-events.json", list(events)[-80:])

    # ---------- 请求日志 ----------
    def append_log(self, entry, limit=400):
        with self._lock:
            logs = self._read_json("requests.json", [])
            if not isinstance(logs, list):
                logs = []
            logs.append(entry)
            if len(logs) > limit:
                logs = logs[-limit:]
            self._write_json("requests.json", logs)

    def load_logs(self):
        logs = self._read_json("requests.json", [])
        return logs if isinstance(logs, list) else []

    def clear_logs(self):
        with self._lock:
            self._write_json("requests.json", [])

    # ---------- 文件选择对话框（Win32 原生，不依赖 Tcl/Tk） ----------
    @staticmethod
    def pick_file(title="选择应用程序", filetypes=None):
        if os.name != "nt":
            return ""
        try:
            import ctypes
            from ctypes import wintypes

            class OPENFILENAMEW(ctypes.Structure):
                _fields_ = [
                    ("lStructSize", wintypes.DWORD),
                    ("hwndOwner", wintypes.HWND),
                    ("hInstance", wintypes.HINSTANCE),
                    ("lpstrFilter", wintypes.LPCWSTR),
                    ("lpstrCustomFilter", wintypes.LPWSTR),
                    ("nMaxCustFilter", wintypes.DWORD),
                    ("nFilterIndex", wintypes.DWORD),
                    ("lpstrFile", wintypes.LPWSTR),
                    ("nMaxFile", wintypes.DWORD),
                    ("lpstrFileTitle", wintypes.LPWSTR),
                    ("nMaxFileTitle", wintypes.DWORD),
                    ("lpstrInitialDir", wintypes.LPCWSTR),
                    ("lpstrTitle", wintypes.LPCWSTR),
                    ("Flags", wintypes.DWORD),
                    ("nFileOffset", wintypes.WORD),
                    ("nFileExtension", wintypes.WORD),
                    ("lpstrDefExt", wintypes.LPCWSTR),
                    ("lCustData", wintypes.LPARAM),
                    ("lpfnHook", wintypes.LPVOID),
                    ("lpTemplateName", wintypes.LPCWSTR),
                    ("pvReserved", wintypes.LPVOID),
                    ("dwReserved", wintypes.DWORD),
                    ("FlagsEx", wintypes.DWORD),
                ]

            pairs = filetypes or [("应用程序", "*.exe"), ("所有文件", "*.*")]
            filter_text = "\0".join(str(part) for pair in pairs for part in pair) + "\0\0"
            filter_buffer = ctypes.create_unicode_buffer(filter_text)
            path_buffer = ctypes.create_unicode_buffer(32768)
            title_buffer = ctypes.create_unicode_buffer(512)
            ofn = OPENFILENAMEW()
            ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
            ofn.hwndOwner = wintypes.HWND(ctypes.windll.user32.GetForegroundWindow())
            ofn.lpstrFilter = ctypes.cast(filter_buffer, wintypes.LPCWSTR)
            ofn.lpstrFile = ctypes.cast(path_buffer, wintypes.LPWSTR)
            ofn.nMaxFile = len(path_buffer)
            ofn.lpstrFileTitle = ctypes.cast(title_buffer, wintypes.LPWSTR)
            ofn.nMaxFileTitle = len(title_buffer)
            ofn.lpstrTitle = str(title or "选择应用程序")
            ofn.Flags = (
                0x00000004  # OFN_HIDEREADONLY
                | 0x00000008  # OFN_NOCHANGEDIR
                | 0x00000800  # OFN_PATHMUSTEXIST
                | 0x00001000  # OFN_FILEMUSTEXIST
                | 0x00080000  # OFN_EXPLORER
            )
            return path_buffer.value if StateStore._win32_open_file_dialog(ofn, path_buffer) else ""
        except Exception:
            return ""

    @staticmethod
    def _win32_open_file_dialog(ofn, path_buffer):
        """调用 GetOpenFileNameW；拆分出来便于测试，也不把 COM 初始化耦合到结构体构造。"""
        import ctypes

        hr = ctypes.windll.ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
        try:
            return bool(ctypes.windll.comdlg32.GetOpenFileNameW(ctypes.byref(ofn)))
        finally:
            if hr == 0:
                ctypes.windll.ole32.CoUninitialize()


def safe_slug(text, fallback="item"):
    text = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff_-]+", "-", str(text or "")).strip("-").lower()
    return text[:32] or fallback
