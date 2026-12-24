import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bridge.trae_crypto import decrypt_auth_blob, encrypt_auth_blob


class TraeCryptoTest(unittest.TestCase):
    def test_roundtrip(self):
        payload = {"token": "eyJhbGciOiJSUzI1NiJ9.payload.signature", "userId": "123",
                   "account": {"username": "测试用户"}, "refreshToken": "r" * 61}
        blob = encrypt_auth_blob(payload)
        self.assertTrue(blob.startswith("dGMFEAAA"))  # base64 of 74 65 03 10 00 00
        self.assertEqual(decrypt_auth_blob(blob), payload)

    def test_rejects_garbage(self):
        with self.assertRaises(Exception):
            decrypt_auth_blob("AAAA")
        with self.assertRaises(Exception):
            decrypt_auth_blob("eyJub3QiOiAidHJhZSI=")

    def test_tampered_ciphertext_rejected(self):
        blob = encrypt_auth_blob({"token": "abc"})
        raw = bytearray(__import__("base64").b64decode(blob))
        raw[-1] ^= 0xFF
        with self.assertRaises(Exception):
            decrypt_auth_blob(__import__("base64").b64encode(bytes(raw)).decode())


if __name__ == "__main__":
    unittest.main(verbosity=2)
