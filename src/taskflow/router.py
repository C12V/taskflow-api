"""Roteador HTTP com parâmetros de rota, middlewares e rate limiting em memória."""

from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

from taskflow.models import AppError, ValidationError

HandlerFunc = Callable[["Request"], "Response"]
MiddlewareFunc = Callable[["Request", HandlerFunc], "Response"]

_PARAM_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


@dataclass
class Request:
    """Representação estruturada de uma requisição HTTP."""

    method: str
    path: str
    raw_path: str
    query: dict[str, list[str]] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    client_ip: str = "127.0.0.1"
    params: dict[str, str] = field(default_factory=dict)
    context: dict[str, Any] = field(default_factory=dict)

    def get_header(self, name: str, default: str | None = None) -> str | None:
        return self.headers.get(name.lower(), default)

    def query_param(self, name: str, default: str | None = None) -> str | None:
        values = self.query.get(name)
        if not values:
            return default
        return values[0]

    def json(self) -> dict[str, Any]:
        if not self.body:
            raise ValidationError("Corpo JSON obrigatório.")
        try:
            parsed = json.loads(self.body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValidationError("JSON inválido no corpo da requisição.") from exc
        if not isinstance(parsed, dict):
            raise ValidationError("O corpo JSON deve ser um objeto.")
        return parsed


@dataclass
class Response:
    """Representação estruturada de uma resposta HTTP."""

    status: int = 200
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    content_type: str = "application/json; charset=utf-8"

    def __post_init__(self) -> None:
        has_ct = any(k.lower() == "content-type" for k in self.headers)
        if not has_ct and self.content_type:
            self.headers["Content-Type"] = self.content_type

    @classmethod
    def json(
        cls,
        data: Any,
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
    ) -> "Response":
        payload = json.dumps(data, ensure_ascii=False, indent=None).encode("utf-8")
        return cls(
            status=status,
            body=payload,
            headers=dict(headers) if headers else {},
            content_type="application/json; charset=utf-8",
        )

    @classmethod
    def html(
        cls,
        content: str,
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
    ) -> "Response":
        return cls(
            status=status,
            body=content.encode("utf-8"),
            headers=dict(headers) if headers else {},
            content_type="text/html; charset=utf-8",
        )

    @classmethod
    def csv(
        cls,
        content: str,
        *,
        filename: str,
        status: int = 200,
    ) -> "Response":
        return cls(
            status=status,
            body=content.encode("utf-8"),
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
            content_type="text/csv; charset=utf-8",
        )

    @classmethod
    def empty(cls, *, status: int = 204, headers: dict[str, str] | None = None) -> "Response":
        return cls(status=status, body=b"", headers=dict(headers) if headers else {}, content_type="")


@dataclass(frozen=True)
class RateLimitStatus:
    allowed: bool
    limit: int
    remaining: int
    reset_at: int
    retry_after: int


class RateLimiter:
    """Rate limiter sliding-window em memória, thread-safe, por IP ou token."""

    def __init__(
        self,
        *,
        max_requests: int = 120,
        window_seconds: int = 60,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.max_requests = max(1, int(max_requests))
        self.window_seconds = max(1, int(window_seconds))
        self._clock = clock
        self._buckets: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._checks = 0

    def _prune(self, now: float) -> None:
        cutoff = now - self.window_seconds
        empty_keys: list[str] = []
        for key, timestamps in self._buckets.items():
            while timestamps and timestamps[0] <= cutoff:
                timestamps.popleft()
            if not timestamps:
                empty_keys.append(key)
        for key in empty_keys:
            del self._buckets[key]

    def check(self, key: str) -> RateLimitStatus:
        """Registra tentativa para ``key`` e retorna status da janela atual."""
        now = self._clock()
        cutoff = now - self.window_seconds

        with self._lock:
            self._checks += 1
            if self._checks % 256 == 0:
                self._prune(now)

            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = deque()
                self._buckets[key] = bucket

            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= self.max_requests:
                oldest = bucket[0]
                reset_time = oldest + self.window_seconds
                retry_after = max(1, math.ceil(reset_time - now))
                return RateLimitStatus(
                    allowed=False,
                    limit=self.max_requests,
                    remaining=0,
                    reset_at=int(reset_time),
                    retry_after=retry_after,
                )

            bucket.append(now)
            remaining = max(0, self.max_requests - len(bucket))
            reset_time = bucket[0] + self.window_seconds
            return RateLimitStatus(
                allowed=True,
                limit=self.max_requests,
                remaining=remaining,
                reset_at=int(reset_time),
                retry_after=0,
            )

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()
            self._checks = 0


def build_rate_limit_key(request: Request) -> str:
    """Deriva chave de rate limit por token Bearer (hash curto) ou IP do cliente."""
    auth_header = request.get_header("authorization")
    if auth_header and auth_header.lower().startswith("bearer "):
        token = auth_header.split(" ", 1)[1].strip()
        if token:
            digest = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
            return f"tok:{digest}"
    return f"ip:{request.client_ip}"


@dataclass(frozen=True)
class Route:
    method: str
    pattern: str
    regex: re.Pattern[str]
    handler: HandlerFunc
    auth_required: bool = False
    rate_limit_exempt: bool = False


def _compile_pattern(pattern: str) -> re.Pattern[str]:
    parts: list[str] = ["^"]
    pos = 0
    for match in _PARAM_RE.finditer(pattern):
        parts.append(re.escape(pattern[pos : match.start()]))
        param_name = match.group(1)
        parts.append(f"(?P<{param_name}>[^/]+)")
        pos = match.end()
    parts.append(re.escape(pattern[pos:]))
    parts.append("$")
    return re.compile("".join(parts))


def error_response(
    status_code: int,
    code: str,
    message: str,
    *,
    details: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> Response:
    payload: dict[str, Any] = {"error": {"code": code, "message": message}}
    if details:
        payload["error"]["details"] = details
    return Response.json(payload, status=status_code, headers=headers)


class Router:
    """Roteador HTTP com regex de parâmetros, CORS, 405 e pipeline de middlewares."""

    def __init__(self) -> None:
        self._routes: list[Route] = []
        self._middlewares: list[MiddlewareFunc] = []

    def use(self, middleware: MiddlewareFunc) -> None:
        self._middlewares.append(middleware)

    def add_route(
        self,
        method: str,
        pattern: str,
        handler: HandlerFunc,
        *,
        auth_required: bool = False,
        rate_limit_exempt: bool = False,
    ) -> None:
        normalized_method = method.upper()
        self._routes.append(
            Route(
                method=normalized_method,
                pattern=pattern,
                regex=_compile_pattern(pattern),
                handler=handler,
                auth_required=auth_required,
                rate_limit_exempt=rate_limit_exempt,
            )
        )

    def get(self, pattern: str, handler: HandlerFunc, **kwargs: Any) -> None:
        self.add_route("GET", pattern, handler, **kwargs)

    def post(self, pattern: str, handler: HandlerFunc, **kwargs: Any) -> None:
        self.add_route("POST", pattern, handler, **kwargs)

    def patch(self, pattern: str, handler: HandlerFunc, **kwargs: Any) -> None:
        self.add_route("PATCH", pattern, handler, **kwargs)

    def delete(self, pattern: str, handler: HandlerFunc, **kwargs: Any) -> None:
        self.add_route("DELETE", pattern, handler, **kwargs)

    def _match(self, method: str, path: str) -> tuple[Route | None, dict[str, str], list[str]]:
        allowed_methods: list[str] = []
        for route in self._routes:
            match = route.regex.match(path)
            if not match:
                continue
            if route.method not in allowed_methods:
                allowed_methods.append(route.method)
            if route.method == method:
                return route, match.groupdict(), allowed_methods
        return None, {}, allowed_methods

    def dispatch(self, request: Request) -> Response:
        # Normaliza trailing slash apenas para rotas diferentes de "/"
        path = request.path
        if len(path) > 1 and path.endswith("/"):
            path = path.rstrip("/")
            request.path = path

        route, params, allowed_methods = self._match(request.method.upper(), path)
        if route is not None:
            request.params = params
            request.context["route"] = route

        def terminal_handler(req: Request) -> Response:
            if req.method.upper() == "OPTIONS":
                return Response.empty(
                    status=204,
                    headers={"Allow": ", ".join(allowed_methods or ["GET", "POST", "PATCH", "DELETE", "OPTIONS"])},
                )
            if route is None:
                if allowed_methods:
                    return error_response(
                        405,
                        "method_not_allowed",
                        f"Método {req.method.upper()} não permitido para '{req.path}'.",
                        headers={"Allow": ", ".join(sorted(allowed_methods))},
                    )
                return error_response(
                    404,
                    "not_found",
                    f"Rota não encontrada: {req.method.upper()} {req.path}",
                )
            return route.handler(req)

        # Compõe middlewares na ordem registrada (primeiro adicionado é o mais externo)
        call_next = terminal_handler
        for mw in reversed(self._middlewares):
            prev = call_next
            call_next = lambda req, _mw=mw, _next=prev: _mw(req, _next)  # noqa: E731

        try:
            response = call_next(request)
        except AppError as exc:
            response = error_response(
                exc.status_code,
                exc.code,
                exc.message,
                details=exc.details or None,
            )
        except Exception:
            response = error_response(
                500,
                "internal_error",
                "Ocorreu um erro interno inesperado.",
            )

        # Cabeçalhos padrão de CORS e segurança básica
        response.headers.setdefault("Access-Control-Allow-Origin", "*")
        response.headers.setdefault(
            "Access-Control-Allow-Methods",
            "GET, POST, PUT, PATCH, DELETE, OPTIONS",
        )
        response.headers.setdefault(
            "Access-Control-Allow-Headers",
            "Content-Type, Authorization",
        )
        response.headers.setdefault(
            "Access-Control-Expose-Headers",
            "X-RateLimit-Limit, X-RateLimit-Remaining, X-RateLimit-Reset, Content-Disposition",
        )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        return response
