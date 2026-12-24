"""Chromium/Electron safeStorage (v10 / v11) 解密，用于读取本机客户端密钥与 Cookie。

Windows 下：Local State 的 os_crypt.encrypted_key 经 DPAPI 解出 32 字节主密钥，
密文格式为 b"v10"/b"v11" + nonce(12) + AES-256-GCM(ciphertext+tag)。
部分客户端（例如豆包工作）会在明文前附加 32 字节应用绑定前缀，解密后按需剥离。
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
from ctypes import wintypes

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi_decrypt(data: bytes) -> bytes:
    buf = ctypes.create_string_buffer(data)
    source = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    target = _Blob()
    fn = ctypes.windll.crypt32.CryptUnprotectData
    fn.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p,
                   ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    fn.restype = wintypes.BOOL
    if not fn(ctypes.byref(source), None, None, None, None, 0, ctypes.byref(target)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(target.pbData)


def local_state_key(user_data_dir: str):
    """从 userData 目录的 Local State 解出 Chromium 主密钥；失败返回 None。"""
    if os.name != "nt":
        return None
    try:
        with open(os.path.join(user_data_dir, "Local State"), "r", encoding="utf-8") as handle:
            state = json.load(handle)
        encrypted = base64.b64decode((state.get("os_crypt") or {}).get("encrypted_key") or "")
        if not encrypted.startswith(b"DPAPI"):
            return None
        return _dpapi_decrypt(encrypted[5:])
    except Exception:
        return None


def strip_app_prefix(plaintext: bytes) -> bytes:
    """剥离部分客户端在明文前附加的 32 字节应用绑定前缀。"""
    if len(plaintext) <= 32:
        return plaintext
    prefix = plaintext[:32]
    value = plaintext[32:]
    prefix_is_binary = any(byte < 32 or byte > 126 for byte in prefix)
    value_is_text = bool(value) and all(32 <= byte <= 126 for byte in value)
    return value if prefix_is_binary and value_is_text else plaintext


def decrypt_v10(blob: bytes, key: bytes):
    """解密 v10 / v11 密文，返回明文字符串；失败返回 None。"""
    if not key or not isinstance(blob, (bytes, bytearray)) or bytes(blob[:3]) not in (b"v10", b"v11"):
        return None
    try:
        plain = AESGCM(key).decrypt(bytes(blob[3:15]), bytes(blob[15:]), None)
        plain = strip_app_prefix(plain)
        return plain.decode("utf-8", "replace")
    except Exception:
        return None


def decrypt_buffer_value(value, key):
    """解密 state.vscdb 中形如 {"type":"Buffer","data":[...]} 的值。"""
    if not isinstance(value, str) or not value.strip().startswith("{"):
        return None
    try:
        doc = json.loads(value)
        data = doc.get("data")
        if isinstance(data, list):
            raw = bytes(data)
        else:
            return None
    except Exception:
        return None
    return decrypt_v10(raw, key)
