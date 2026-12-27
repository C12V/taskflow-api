"""Testes de filtros, busca textual, paginação, exportação JSON/CSV e rate limiting."""

from __future__ import annotations

import csv
import io
import unittest

from tests.helpers import LiveServerTestCase


class TestFiltersAndExport(LiveServerTestCase):
    def _seed_board(self):
        alice, token_a = self.register_user("alice", "alice@example.com", "secret123", "Alice")
        bob, _ = self.register_user("bob", "bob@example.com", "secret123", "Bob")

        _, _, _, board = self.http_request(
            "POST",
            "/api/boards",
            token=token_a,
            body={"title": "Engenharia Core", "default_columns": True},
        )
        _, _, _, cols = self.http_request(
            "GET", f"/api/boards/{board['id']}/columns", token=token_a
        )
        todo_id, doing_id, done_id = (c["id"] for c in cols["items"])

        specs = [
            {
                "title": "Configurar CI/CD",
                "description": "Pipeline de testes 100% automatizado",
                "column_id": todo_id,
                "priority": "high",
                "assignee_id": alice["id"],
                "due_date": "2026-10-10",
                "tags": ["devops", "infra"],
            },
            {
                "title": "Otimizar queries SQL",
                "description": "Adicionar índices compostos no SQLite",
                "column_id": doing_id,
                "priority": "critical",
                "assignee_id": bob["id"],
                "due_date": "2026-09-20",
                "tags": ["backend", "db"],
            },
            {
                "title": "Atualizar README",
                "description": "Incluir diagrama Mermaid e badges_ok",
                "column_id": done_id,
                "priority": "low",
                "assignee_id": alice["id"],
                "due_date": "2026-11-01",
                "tags": ["docs"],
            },
            {
                "title": "Implementar export CSV",
                "description": "Gerar arquivo com cabeçalhos, vírgulas e aspas",
                "column_id": doing_id,
                "priority": "medium",
                "assignee_id": alice["id"],
                "due_date": "2026-10-05",
                "tags": ["backend", "api"],
            },
            {
                "title": "Revisar rate limiter",
                "description": "Validar resposta 429 em pico de tráfego",
                "column_id": todo_id,
                "priority": "high",
                "assignee_id": bob["id"],
                "due_date": "2026-10-01",
                "tags": ["backend", "seguranca"],
            },
        ]
        for spec in specs:
            status, _, _, _ = self.http_request(
                "POST", f"/api/boards/{board['id']}/tasks", token=token_a, body=spec
            )
            self.assertEqual(status, 201)

        return board["id"], token_a, alice, bob, (todo_id, doing_id, done_id)

    def test_filter_by_column_id_and_status(self) -> None:
        board_id, token, _, _, (_, doing_id, _) = self._seed_board()

        status, _, _, by_col = self.http_request(
            "GET", f"/api/boards/{board_id}/tasks?column_id={doing_id}", token=token
        )
        self.assertEqual(status, 200)
        self.assertEqual(by_col["total"], 2)

        status, _, _, by_status = self.http_request(
            "GET", f"/api/boards/{board_id}/tasks?status=conclu%C3%ADdo", token=token
        )
        self.assertEqual(status, 200)
        self.assertEqual(by_status["total"], 1)
        self.assertEqual(by_status["items"][0]["title"], "Atualizar README")

    def test_filter_by_priority_tag_and_assignee(self) -> None:
        board_id, token, _, bob, _ = self._seed_board()

        _, _, _, by_prio = self.http_request(
            "GET", f"/api/boards/{board_id}/tasks?priority=high", token=token
        )
        self.assertEqual(by_prio["total"], 2)

        _, _, _, by_tag_name = self.http_request(
            "GET", f"/api/boards/{board_id}/tasks?tag=backend", token=token
        )
        self.assertEqual(by_tag_name["total"], 3)

        # Resolve tag ID
        _, _, _, all_tags = self.http_request("GET", "/api/tags", token=token)
        db_tag_id = next(t["id"] for t in all_tags["items"] if t["name"] == "db")
        _, _, _, by_tag_id = self.http_request(
            "GET", f"/api/boards/{board_id}/tasks?tag={db_tag_id}", token=token
        )
        self.assertEqual(by_tag_id["total"], 1)
        self.assertEqual(by_tag_id["items"][0]["title"], "Otimizar queries SQL")

        _, _, _, by_assignee_name = self.http_request(
            "GET", f"/api/boards/{board_id}/tasks?assignee=bob", token=token
        )
        self.assertEqual(by_assignee_name["total"], 2)

        _, _, _, by_assignee_id = self.http_request(
            "GET", f"/api/boards/{board_id}/tasks?assignee={bob['id']}", token=token
        )
        self.assertEqual(by_assignee_id["total"], 2)

    def test_text_search_and_like_escaping(self) -> None:
        board_id, token, _, _, _ = self._seed_board()

        # Busca em título
        _, _, _, q1 = self.http_request(
            "GET", f"/api/boards/{board_id}/tasks?q=sqlite", token=token
        )
        self.assertEqual(q1["total"], 1)
        self.assertEqual(q1["items"][0]["title"], "Otimizar queries SQL")

        # Caracteres especiais LIKE (% e _) devem ser literais
        _, _, _, q_pct = self.http_request(
            "GET", f"/api/boards/{board_id}/tasks?q=100%25", token=token
        )
        self.assertEqual(q_pct["total"], 1)
        self.assertEqual(q_pct["items"][0]["title"], "Configurar CI/CD")

        _, _, _, q_under = self.http_request(
            "GET", f"/api/boards/{board_id}/tasks?q=badges_ok", token=token
        )
        self.assertEqual(q_under["total"], 1)
        self.assertEqual(q_under["items"][0]["title"], "Atualizar README")

    def test_pagination_and_sorting(self) -> None:
        board_id, token, _, _, _ = self._seed_board()

        _, _, _, p1 = self.http_request(
            "GET", f"/api/boards/{board_id}/tasks?sort=priority&order=desc&page=1&per_page=2", token=token
        )
        self.assertEqual(p1["total"], 5)
        self.assertEqual(p1["page"], 1)
        self.assertEqual(p1["per_page"], 2)
        self.assertEqual(p1["pages"], 3)
        self.assertEqual(len(p1["items"]), 2)
        self.assertEqual(p1["items"][0]["priority"], "critical")

        _, _, _, p3 = self.http_request(
            "GET", f"/api/boards/{board_id}/tasks?sort=priority&order=desc&page=3&per_page=2", token=token
        )
        self.assertEqual(len(p3["items"]), 1)
        self.assertEqual(p3["items"][0]["priority"], "low")

    def test_export_json_headers_and_content(self) -> None:
        board_id, token, _, _, _ = self._seed_board()
        status, headers, _, data = self.http_request(
            "GET", f"/api/boards/{board_id}/export?format=json", token=token
        )
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers.get("content-type", ""))
        self.assertIn("attachment; filename=", headers.get("content-disposition", ""))
        self.assertIn(".json", headers.get("content-disposition", ""))
        self.assertEqual(data["board"]["id"], board_id)
        self.assertEqual(data["summary"]["columns_count"], 3)
        self.assertEqual(data["summary"]["tasks_count"], 5)
        self.assertEqual(data["summary"]["by_priority"]["critical"], 1)
        self.assertEqual(len(data["tasks"]), 5)

    def test_export_csv_headers_and_content(self) -> None:
        board_id, token, _, _, _ = self._seed_board()
        status, headers, raw, _ = self.http_request(
            "GET", f"/api/boards/{board_id}/export?format=csv", token=token
        )
        self.assertEqual(status, 200)
        self.assertIn("text/csv", headers.get("content-type", ""))
        self.assertIn("attachment; filename=", headers.get("content-disposition", ""))
        self.assertIn(".csv", headers.get("content-disposition", ""))

        reader = csv.DictReader(io.StringIO(raw.decode("utf-8")))
        rows = list(reader)
        self.assertEqual(len(rows), 5)
        self.assertEqual(
            reader.fieldnames,
            [
                "id", "title", "description", "column", "priority",
                "position", "assignee", "due_date", "tags", "created_at", "updated_at",
            ],
        )
        csv_task = next(r for r in rows if r["title"] == "Implementar export CSV")
        self.assertEqual(csv_task["assignee"], "alice")
        self.assertEqual(csv_task["tags"], "api,backend")
        self.assertIn("vírgulas", csv_task["description"])

        # Formato inválido -> 400
        status, _, _, _ = self.http_request(
            "GET", f"/api/boards/{board_id}/export?format=xml", token=token
        )
        self.assertEqual(status, 400)


class TestRateLimiting(LiveServerTestCase):
    rate_limit = 5
    rate_limit_window = 60

    def test_rate_limit_headers_and_429_response(self) -> None:
        for expected_remaining in (4, 3, 2, 1, 0):
            status, headers, _, _ = self.http_request("GET", "/api/health")
            self.assertEqual(status, 200)
            self.assertEqual(headers.get("x-ratelimit-limit"), "5")
            self.assertEqual(headers.get("x-ratelimit-remaining"), str(expected_remaining))

        status, headers, _, data = self.http_request("GET", "/api/health")
        self.assertEqual(status, 429)
        self.assertEqual(headers.get("x-ratelimit-limit"), "5")
        self.assertEqual(headers.get("x-ratelimit-remaining"), "0")
        self.assertIn("retry-after", headers)
        self.assertEqual(data["error"]["code"], "rate_limit_exceeded")

        # Dashboard estático continua acessível (isento de rate limit)
        status, _, _, _ = self.http_request("GET", "/")
        self.assertEqual(status, 200)

    def test_rate_limit_isolated_per_bearer_token(self) -> None:
        # Esgota bucket de token A
        for _ in range(5):
            status, _, _, _ = self.http_request("GET", "/api/health", token="token-a")
            self.assertEqual(status, 200)
        status, _, _, _ = self.http_request("GET", "/api/health", token="token-a")
        self.assertEqual(status, 429)

        # Token B possui janela independente
        status, headers, _, _ = self.http_request("GET", "/api/health", token="token-b")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("x-ratelimit-remaining"), "4")


if __name__ == "__main__":
    unittest.main()
