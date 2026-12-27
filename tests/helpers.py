"""Helpers compartilhados para testes HTTP reais com ThreadingHTTPServer efêmero."""

from __future__ import annotations

import http.client
import json
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any

from taskflow.server import create_server


class LiveServerTestCase(unittest.TestCase):
    """Sobe uma instância real de ``ThreadingHTTPServer`` em ``127.0.0.1:0`` com DB temporário."""

    rate_limit: int = 500
    rate_limit_window: int = 60
    secret_key: str = "test-secret-key-for-taskflow-suite"

    def setUp(self) -> None:
        self.temp_dir = Path(tempfile.mkdtemp(prefix="taskflow_test_"))
        self.db_path = self.temp_dir / "test.db"
        self.server = create_server(
            host="127.0.0.1",
            port=0,
            db_path=self.db_path,
            secret_key=self.secret_key,
            pbkdf2_iterations=5_000,  # Rápido nos testes mantendo PBKDF2 real
            rate_limit=self.rate_limit,
            rate_limit_window=self.rate_limit_window,
            quiet=True,
        )
        self.host, self.port = self.server.server_address[0], self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def http_request(
        self,
        method: str,
        path: str,
        *,
        body: Any = None,
        raw_body: bytes | None = None,
        token: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes, Any]:
        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        req_headers = dict(headers) if headers else {}
        if token:
            req_headers["Authorization"] = f"Bearer {token}"

        payload: bytes | None = raw_body
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")

        try:
            conn.request(method.upper(), path, body=payload, headers=req_headers)
            resp = conn.getresponse()
            data = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            status = resp.status
        finally:
            conn.close()

        parsed: Any = None
        content_type = resp_headers.get("content-type", "")
        if "application/json" in content_type and data:
            parsed = json.loads(data.decode("utf-8"))
        return status, resp_headers, data, parsed

    def register_user(
        self,
        username: str = "alice",
        email: str = "alice@example.com",
        password: str = "secret123",
        display_name: str = "Alice Dev",
    ) -> tuple[dict[str, Any], str]:
        status, _, _, data = self.http_request(
            "POST",
            "/api/auth/register",
            body={
                "username": username,
                "email": email,
                "password": password,
                "display_name": display_name,
            },
        )
        self.assertEqual(status, 201, msg=f"Falha ao registrar {username}: {data}")
        return data["user"], data["token"]
