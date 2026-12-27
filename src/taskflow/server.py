"""Servidor HTTP multi-threaded configurável baseado em ``ThreadingHTTPServer``."""

from __future__ import annotations

import logging
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from taskflow.auth import DEFAULT_PBKDF2_ITERATIONS, DEFAULT_TOKEN_TTL_SECONDS, AuthService
from taskflow.db import Database
from taskflow.handlers import AppContext, STATIC_DIR, build_router
from taskflow.models import Repositories
from taskflow.router import RateLimiter, Request, Response, Router, error_response

MAX_REQUEST_BODY_BYTES = 2 * 1024 * 1024  # 2 MiB

logger = logging.getLogger("taskflow")


class TaskFlowHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer contendo contexto de aplicação e roteador."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        app_context: AppContext,
        router: Router,
        quiet: bool = False,
    ) -> None:
        self.app_context = app_context
        self.router = router
        self.quiet = quiet
        super().__init__(server_address, TaskFlowRequestHandler)

    def server_close(self) -> None:
        try:
            super().server_close()
        finally:
            self.app_context.db.close()


class TaskFlowRequestHandler(BaseHTTPRequestHandler):
    """Adapter entre ``BaseHTTPRequestHandler`` e o ``Router`` interno."""

    protocol_version = "HTTP/1.1"
    server: TaskFlowHTTPServer

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        if not self.server.quiet:
            logger.info("%s - %s", self.client_address[0], format % args)

    def _read_body(self) -> bytes | None:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            return b""
        try:
            content_length = int(raw_length)
        except ValueError:
            return None
        if content_length < 0 or content_length > MAX_REQUEST_BODY_BYTES:
            return None
        if content_length == 0:
            return b""
        return self.rfile.read(content_length)

    def _write_response(self, response: Response) -> None:
        self.send_response(response.status)
        body = response.body
        has_content_length = any(k.lower() == "content-length" for k in response.headers)
        for key, value in response.headers.items():
            self.send_header(key, value)
        if not has_content_length:
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _handle_request(self) -> None:
        parsed = urlsplit(self.path)
        query = parse_qs(parsed.query, keep_blank_values=False)
        headers = {k.lower(): v for k, v in self.headers.items()}

        body = self._read_body()
        if body is None:
            response = error_response(
                413,
                "payload_too_large",
                f"Corpo da requisição inválido ou maior que {MAX_REQUEST_BODY_BYTES} bytes.",
            )
            self._write_response(response)
            return

        request = Request(
            method=self.command,
            path=parsed.path or "/",
            raw_path=self.path,
            query=query,
            headers=headers,
            body=body,
            client_ip=self.client_address[0] if self.client_address else "unknown",
        )
        try:
            response = self.server.router.dispatch(request)
            self._write_response(response)
        finally:
            self.server.app_context.db.release_thread_connection()

    def do_GET(self) -> None:
        self._handle_request()

    def do_HEAD(self) -> None:
        self._handle_request()

    def do_POST(self) -> None:
        self._handle_request()

    def do_PUT(self) -> None:
        self._handle_request()

    def do_PATCH(self) -> None:
        self._handle_request()

    def do_DELETE(self) -> None:
        self._handle_request()

    def do_OPTIONS(self) -> None:
        self._handle_request()


def create_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    *,
    db_path: str | Path = "taskflow.db",
    secret_key: str | None = None,
    token_ttl_seconds: int = DEFAULT_TOKEN_TTL_SECONDS,
    pbkdf2_iterations: int = DEFAULT_PBKDF2_ITERATIONS,
    rate_limit: int = 120,
    rate_limit_window: int = 60,
    static_dir: Path = STATIC_DIR,
    quiet: bool = False,
) -> TaskFlowHTTPServer:
    """Factory para instanciar o servidor TaskFlow (produção ou testes com ``port=0``)."""
    db = Database(db_path=db_path, auto_migrate=True)
    auth = AuthService(
        secret_key=secret_key,
        token_ttl_seconds=token_ttl_seconds,
        pbkdf2_iterations=pbkdf2_iterations,
    )
    rate_limiter = RateLimiter(max_requests=rate_limit, window_seconds=rate_limit_window)
    repos = Repositories.from_db(db)
    ctx = AppContext(
        db=db,
        auth=auth,
        rate_limiter=rate_limiter,
        repos=repos,
        started_at=time.monotonic(),
        static_dir=static_dir,
    )
    router = build_router(ctx)
    return TaskFlowHTTPServer(
        (host, port),
        app_context=ctx,
        router=router,
        quiet=quiet,
    )
