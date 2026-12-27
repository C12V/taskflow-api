"""Autenticação: hash PBKDF2-HMAC-SHA256 e tokens assinados com HMAC-SHA256."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass

ALGORITHM = "pbkdf2_sha256"
DEFAULT_PBKDF2_ITERATIONS = 120_000
SALT_LENGTH_BYTES = 16
DEFAULT_TOKEN_TTL_SECONDS = 86_400  # 24 horas


class AuthError(Exception):
    """Erro base de autenticação."""


class InvalidTokenError(AuthError):
    """Token malformado ou com assinatura inválida."""


class TokenExpiredError(AuthError):
    """Token expirado."""


@dataclass(frozen=True)
class TokenPayload:
    """Claims extraídas de um token válido."""

    user_id: int
    username: str
    iat: int
    exp: int
    jti: str


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode((data + padding).encode("ascii"))


def hash_password(password: str, iterations: int = DEFAULT_PBKDF2_ITERATIONS) -> str:
    """Gera hash seguro PBKDF2-HMAC-SHA256 com salt aleatório."""
    if not isinstance(password, str) or not password:
        raise ValueError("A senha deve ser uma string não vazia.")
    if iterations < 1_000:
        raise ValueError("O número de iterações PBKDF2 deve ser pelo menos 1000.")

    salt = secrets.token_bytes(SALT_LENGTH_BYTES)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        iterations,
    )
    return f"{ALGORITHM}${iterations}${_b64url_encode(salt)}${_b64url_encode(digest)}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verifica senha contra hash armazenado usando comparação em tempo constante."""
    if not isinstance(password, str) or not isinstance(stored_hash, str):
        return False

    parts = stored_hash.split("$")
    if len(parts) != 4:
        return False

    algorithm, iterations_str, salt_b64, expected_b64 = parts
    if algorithm != ALGORITHM:
        return False

    try:
        iterations = int(iterations_str)
        if iterations < 1:
            return False
        salt = _b64url_decode(salt_b64)
        expected = _b64url_decode(expected_b64)
    except (ValueError, TypeError):
        return False

    derived = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        iterations,
    )
    return hmac.compare_digest(derived, expected)


def extract_bearer_token(authorization_header: str | None) -> str | None:
    """Extrai o token de um cabeçalho ``Authorization: Bearer <token>``."""
    if not authorization_header:
        return None
    parts = authorization_header.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


class AuthService:
    """Serviço responsável por senhas e tokens assinados via HMAC-SHA256."""

    def __init__(
        self,
        secret_key: str | None = None,
        *,
        token_ttl_seconds: int = DEFAULT_TOKEN_TTL_SECONDS,
        pbkdf2_iterations: int = DEFAULT_PBKDF2_ITERATIONS,
    ) -> None:
        self.secret_key = secret_key if secret_key else secrets.token_urlsafe(32)
        self._secret_bytes = self.secret_key.encode("utf-8")
        self.token_ttl_seconds = int(token_ttl_seconds)
        self.pbkdf2_iterations = int(pbkdf2_iterations)

    def hash_password(self, password: str) -> str:
        """Gera hash da senha utilizando as iterações configuradas."""
        return hash_password(password, iterations=self.pbkdf2_iterations)

    def verify_password(self, password: str, stored_hash: str) -> bool:
        """Valida senha em tempo constante."""
        return verify_password(password, stored_hash)

    def _sign(self, signing_input: str) -> str:
        signature = hmac.new(
            self._secret_bytes,
            signing_input.encode("ascii"),
            hashlib.sha256,
        ).digest()
        return _b64url_encode(signature)

    def create_token(
        self,
        user_id: int,
        username: str,
        *,
        ttl_seconds: int | None = None,
        now: float | None = None,
    ) -> str:
        """Emite token assinado no formato ``header.payload.signature``."""
        current = int(time.time() if now is None else now)
        ttl = self.token_ttl_seconds if ttl_seconds is None else int(ttl_seconds)
        header = {"alg": "HS256", "typ": "TFW"}
        payload = {
            "sub": int(user_id),
            "username": str(username),
            "iat": current,
            "exp": current + ttl,
            "jti": secrets.token_hex(8),
        }
        header_b64 = _b64url_encode(json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8"))
        payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
        signing_input = f"{header_b64}.{payload_b64}"
        signature_b64 = self._sign(signing_input)
        return f"{signing_input}.{signature_b64}"

    def verify_token(self, token: str, *, now: float | None = None) -> TokenPayload:
        """Valida assinatura, estrutura e expiração do token."""
        if not isinstance(token, str):
            raise InvalidTokenError("Token inválido.")

        parts = token.strip().split(".")
        if len(parts) != 3:
            raise InvalidTokenError("Formato de token inválido.")

        header_b64, payload_b64, signature_b64 = parts
        if not header_b64 or not payload_b64 or not signature_b64:
            raise InvalidTokenError("Token incompleto.")

        signing_input = f"{header_b64}.{payload_b64}"
        expected_signature = self._sign(signing_input)
        if not hmac.compare_digest(signature_b64, expected_signature):
            raise InvalidTokenError("Assinatura do token inválida.")

        try:
            header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
            payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise InvalidTokenError("Conteúdo do token corrompido.") from exc

        if not isinstance(header, dict) or header.get("alg") != "HS256":
            raise InvalidTokenError("Algoritmo de token não suportado.")

        if not isinstance(payload, dict):
            raise InvalidTokenError("Payload de token inválido.")

        try:
            user_id = int(payload["sub"])
            username = str(payload["username"])
            iat = int(payload["iat"])
            exp = int(payload["exp"])
            jti = str(payload.get("jti", ""))
        except (KeyError, ValueError, TypeError) as exc:
            raise InvalidTokenError("Claims obrigatórias ausentes ou inválidas.") from exc

        current = time.time() if now is None else now
        if current >= exp:
            raise TokenExpiredError("Token expirado.")

        return TokenPayload(user_id=user_id, username=username, iat=iat, exp=exp, jti=jti)
