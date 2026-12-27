"""Testes unitários de hash PBKDF2 e tokens assinados com HMAC-SHA256."""

from __future__ import annotations

import base64
import json
import unittest

from taskflow.auth import (
    AuthService,
    InvalidTokenError,
    TokenExpiredError,
    extract_bearer_token,
    hash_password,
    verify_password,
)


class TestAuthModule(unittest.TestCase):
    def test_hash_password_format_and_unique_salt(self) -> None:
        h1 = hash_password("minha-senha-segura", iterations=5_000)
        h2 = hash_password("minha-senha-segura", iterations=5_000)
        self.assertTrue(h1.startswith("pbkdf2_sha256$5000$"))
        self.assertEqual(len(h1.split("$")), 4)
        self.assertNotEqual(h1, h2, "Salts aleatórios devem gerar hashes distintos")

    def test_verify_password_correct_and_incorrect(self) -> None:
        stored = hash_password("s3nh@Forte!", iterations=5_000)
        self.assertTrue(verify_password("s3nh@Forte!", stored))
        self.assertFalse(verify_password("s3nh@Errada!", stored))
        self.assertFalse(verify_password("", stored))

    def test_verify_password_rejects_malformed_hashes(self) -> None:
        for bad in ("", "md5$10$abc$def", "pbkdf2_sha256$0$abc$def", "pbkdf2_sha256$10$bad"):
            self.assertFalse(verify_password("qualquer", bad))

    def test_create_and_verify_valid_token(self) -> None:
        service = AuthService(secret_key="super-secret", token_ttl_seconds=3600)
        token = service.create_token(42, "carlos", now=1_000_000)
        payload = service.verify_token(token, now=1_001_000)
        self.assertEqual(payload.user_id, 42)
        self.assertEqual(payload.username, "carlos")
        self.assertEqual(payload.iat, 1_000_000)
        self.assertEqual(payload.exp, 1_003_600)
        self.assertTrue(payload.jti)

    def test_verify_token_rejects_tampered_payload(self) -> None:
        service = AuthService(secret_key="super-secret")
        token = service.create_token(1, "alice", now=1_000)
        header, _, sig = token.split(".")
        fake_payload = base64.urlsafe_b64encode(
            json.dumps({"sub": 999, "username": "admin", "iat": 1_000, "exp": 9_999_999}).encode()
        ).rstrip(b"=").decode()
        tampered = f"{header}.{fake_payload}.{sig}"
        with self.assertRaises(InvalidTokenError):
            service.verify_token(tampered, now=1_500)

    def test_verify_token_rejects_wrong_secret(self) -> None:
        s1 = AuthService(secret_key="secret-a")
        s2 = AuthService(secret_key="secret-b")
        token = s1.create_token(7, "bob", now=1_000)
        with self.assertRaises(InvalidTokenError):
            s2.verify_token(token, now=1_100)

    def test_verify_token_rejects_expired_token(self) -> None:
        service = AuthService(secret_key="super-secret", token_ttl_seconds=60)
        token = service.create_token(5, "eva", now=1_000)
        with self.assertRaises(TokenExpiredError):
            service.verify_token(token, now=1_060)
        with self.assertRaises(TokenExpiredError):
            service.verify_token(token, now=2_000)

    def test_extract_bearer_token(self) -> None:
        self.assertEqual(extract_bearer_token("Bearer abc.def.ghi"), "abc.def.ghi")
        self.assertEqual(extract_bearer_token("bearer   xyz123  "), "xyz123")
        self.assertIsNone(extract_bearer_token(None))
        self.assertIsNone(extract_bearer_token(""))
        self.assertIsNone(extract_bearer_token("Basic dXNlcjpwYXNz"))
        self.assertIsNone(extract_bearer_token("Bearer   "))


if __name__ == "__main__":
    unittest.main()
