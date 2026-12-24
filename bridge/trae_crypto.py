"""Trae 本地凭据（storage.json 中 iCubeAuthInfo://*）的解密实现。

Trae 桌面端使用自研的 byteCrypto：32 字节随机密钥 + AES-128-CBC，
密钥/IV 由 SHA-512 与固定常量派生；明文前 64 字节为校验哈希。
该算法来自对 Trae CN 2.3.x 客户端 main.js 的分析，仅用于读取本机当前用户的登录态。
"""
from __future__ import annotations

import base64
import hashlib
import os

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

_WGE = bytes([
    82, 9, 106, 213, 48, 54, 165, 56, 191, 64, 163, 158, 129, 243, 215, 251,
    124, 227, 57, 130, 155, 47, 255, 135, 52, 142, 67, 68, 196, 222, 233, 203,
    84, 123, 148, 50, 166, 194, 35, 61, 238, 76, 149, 11, 66, 250, 195, 78,
    8, 46, 161, 102, 40, 217, 36, 178, 118, 91, 162, 73, 109, 139, 209, 37,
])
_YGE = bytes([
    31, 221, 168, 51, 136, 7, 199, 49, 177, 18, 16, 89, 39, 128, 236, 95,
    96, 81, 127, 169, 25, 181, 74, 13, 45, 229, 122, 159, 147, 201, 156, 239,
    160, 224, 59, 77, 174, 42, 245, 176, 200, 235, 187, 60, 131, 83, 153, 97,
    23, 43, 4, 126, 186, 119, 214, 38, 225, 105, 20, 99, 85, 33, 12, 125,
])
_PAD = bytes(a ^ b for a, b in zip(_WGE, _YGE))
_HEADER = bytes([116, 99, 5, 16, 0, 0])  # 't','c',5,16,0,0 -> AES 变体


def _derive(key32: bytes):
    block = bytearray(128)
    block[0:64] = hashlib.sha512(key32).digest()
    block[64:128] = _PAD
    digest = hashlib.sha512(bytes(block)).digest()
    return digest[:16], digest[16:32]


def decrypt_auth_blob(b64_value: str) -> dict:
    """解密 storage.json 里的 iCubeAuthInfo://* 值，返回 JSON 对象。"""
    import json
    raw = base64.b64decode(b64_value)
    if len(raw) < 38 or raw[:6] != _HEADER:
        raise ValueError("不是受支持的 Trae 凭据格式")
    key32, ciphertext = raw[6:38], raw[38:]
    key, iv = _derive(key32)
    decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    padded = decryptor.update(ciphertext) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    plain = unpadder.update(padded) + unpadder.finalize()
    if len(plain) < 64 or hashlib.sha512(plain[64:]).digest() != plain[:64]:
        raise ValueError("Trae 凭据校验失败")
    return json.loads(plain[64:].decode("utf-8"))


def encrypt_auth_blob(payload: dict) -> str:
    """反向实现（仅用于测试与诊断）。"""
    import json
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    key32 = os.urandom(32)
    key, iv = _derive(key32)
    plain = hashlib.sha512(body).digest() + body
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plain) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    ciphertext = encryptor.update(padded) + encryptor.finalize()
    return base64.b64encode(_HEADER + key32 + ciphertext).decode("ascii")
