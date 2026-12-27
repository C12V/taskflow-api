"""Testes de integração HTTP para Auth, Boards, Colunas, Tarefas, Tags, Docs e Dashboard."""

from __future__ import annotations

import unittest

from tests.helpers import LiveServerTestCase


class TestApiCrud(LiveServerTestCase):
    def test_register_login_and_me(self) -> None:
        user, token = self.register_user("alice", "alice@example.com", "strongpass", "Alice")
        self.assertEqual(user["username"], "alice")
        self.assertNotIn("password_hash", user)

        # Registro duplicado -> 409
        status, _, _, _ = self.http_request(
            "POST",
            "/api/auth/register",
            body={"username": "alice", "email": "other@example.com", "password": "strongpass"},
        )
        self.assertEqual(status, 409)

        # Login por email
        status, _, _, login_data = self.http_request(
            "POST",
            "/api/auth/login",
            body={"email": "alice@example.com", "password": "strongpass"},
        )
        self.assertEqual(status, 200)
        self.assertIn("token", login_data)

        # Login com senha errada -> 401
        status, _, _, _ = self.http_request(
            "POST",
            "/api/auth/login",
            body={"username": "alice", "password": "wrongpassword"},
        )
        self.assertEqual(status, 401)

        # /api/auth/me sem token -> 401, com token inválido -> 401, com token válido -> 200
        status, _, _, _ = self.http_request("GET", "/api/auth/me")
        self.assertEqual(status, 401)
        status, _, _, _ = self.http_request("GET", "/api/auth/me", token="token.invalido.aqui")
        self.assertEqual(status, 401)
        status, _, _, me_data = self.http_request("GET", "/api/auth/me", token=token)
        self.assertEqual(status, 200)
        self.assertEqual(me_data["user"]["id"], user["id"])

    def test_boards_crud_and_full_include(self) -> None:
        _, token = self.register_user()

        status, _, _, created = self.http_request(
            "POST",
            "/api/boards",
            token=token,
            body={
                "title": "Roadmap 2026",
                "description": "Planejamento anual",
                "color": "#4f46e5",
                "default_columns": True,
            },
        )
        self.assertEqual(status, 201)
        board_id = created["id"]
        self.assertEqual(created["column_count"], 3)

        # List
        status, _, _, listing = self.http_request("GET", "/api/boards", token=token)
        self.assertEqual(status, 200)
        self.assertEqual(len(listing["items"]), 1)

        # Get full
        status, _, _, full = self.http_request(
            "GET", f"/api/boards/{board_id}?include=full", token=token
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(full["columns"]), 3)
        self.assertEqual(full["tasks"], [])

        # Update
        status, _, _, updated = self.http_request(
            "PATCH",
            f"/api/boards/{board_id}",
            token=token,
            body={"title": "Roadmap Atualizado", "color": "#10b981"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(updated["title"], "Roadmap Atualizado")
        self.assertEqual(updated["color"], "#10b981")

        # Delete
        status, _, _, deleted = self.http_request(
            "DELETE", f"/api/boards/{board_id}", token=token
        )
        self.assertEqual(status, 200)
        self.assertTrue(deleted["deleted"])

        status, _, _, _ = self.http_request("GET", f"/api/boards/{board_id}", token=token)
        self.assertEqual(status, 404)

    def test_columns_crud_and_ordering(self) -> None:
        _, token = self.register_user()
        _, _, _, board = self.http_request(
            "POST", "/api/boards", token=token, body={"title": "Kanban"}
        )
        board_id = board["id"]

        _, _, _, c1 = self.http_request(
            "POST",
            f"/api/boards/{board_id}/columns",
            token=token,
            body={"title": "Backlog", "position": 0},
        )
        _, _, _, c2 = self.http_request(
            "POST",
            f"/api/boards/{board_id}/columns",
            token=token,
            body={"title": "Doing", "position": 1, "wip_limit": 3, "color": "#3b82f6"},
        )

        status, _, _, cols = self.http_request(
            "GET", f"/api/boards/{board_id}/columns", token=token
        )
        self.assertEqual(status, 200)
        self.assertEqual([c["title"] for c in cols["items"]], ["Backlog", "Doing"])

        # Reorder & update
        status, _, _, updated = self.http_request(
            "PATCH",
            f"/api/columns/{c2['id']}",
            token=token,
            body={"title": "Em Progresso", "position": 0, "wip_limit": 4},
        )
        self.assertEqual(status, 200)
        self.assertEqual(updated["title"], "Em Progresso")
        self.assertEqual(updated["wip_limit"], 4)

        status, _, _, _ = self.http_request("DELETE", f"/api/columns/{c1['id']}", token=token)
        self.assertEqual(status, 200)
        _, _, _, cols_after = self.http_request(
            "GET", f"/api/boards/{board_id}/columns", token=token
        )
        self.assertEqual(len(cols_after["items"]), 1)

    def test_tasks_crud_move_and_tags_assignment(self) -> None:
        user, token = self.register_user()
        _, _, _, board = self.http_request(
            "POST",
            "/api/boards",
            token=token,
            body={"title": "Sprint 1", "default_columns": True},
        )
        _, _, _, cols = self.http_request(
            "GET", f"/api/boards/{board['id']}/columns", token=token
        )
        todo_id, doing_id = cols["items"][0]["id"], cols["items"][1]["id"]

        # Create tag explicitly
        status, _, _, tag = self.http_request(
            "POST", "/api/tags", token=token, body={"name": "backend", "color": "#0ea5e9"}
        )
        self.assertEqual(status, 201)

        # Create task referencing tag by ID and a new tag by name
        status, _, _, task = self.http_request(
            "POST",
            f"/api/boards/{board['id']}/tasks",
            token=token,
            body={
                "title": "Implementar login",
                "description": "Usar PBKDF2 + HMAC-SHA256",
                "column_id": todo_id,
                "priority": "high",
                "assignee_id": user["id"],
                "due_date": "2026-12-31",
                "tags": [tag["id"], "seguranca"],
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(task["priority"], "high")
        self.assertEqual(sorted(t["name"] for t in task["tags"]), ["backend", "seguranca"])

        # Move task to Doing and replace tags
        status, _, _, moved = self.http_request(
            "PATCH",
            f"/api/tasks/{task['id']}",
            token=token,
            body={"column_id": doing_id, "priority": "critical", "tags": ["seguranca"]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(moved["column_id"], doing_id)
        self.assertEqual(moved["priority"], "critical")
        self.assertEqual([t["name"] for t in moved["tags"]], ["seguranca"])

        # Get single task
        status, _, _, fetched = self.http_request("GET", f"/api/tasks/{task['id']}", token=token)
        self.assertEqual(status, 200)
        self.assertEqual(fetched["id"], task["id"])

        # Delete task
        status, _, _, _ = self.http_request("DELETE", f"/api/tasks/{task['id']}", token=token)
        self.assertEqual(status, 200)
        status, _, _, _ = self.http_request("GET", f"/api/tasks/{task['id']}", token=token)
        self.assertEqual(status, 404)

    def test_task_rejects_column_from_another_board(self) -> None:
        _, token = self.register_user()
        _, _, _, b1 = self.http_request(
            "POST", "/api/boards", token=token, body={"title": "Board 1", "default_columns": True}
        )
        _, _, _, b2 = self.http_request(
            "POST", "/api/boards", token=token, body={"title": "Board 2", "default_columns": True}
        )
        _, _, _, cols2 = self.http_request(
            "GET", f"/api/boards/{b2['id']}/columns", token=token
        )
        status, _, _, err = self.http_request(
            "POST",
            f"/api/boards/{b1['id']}/tasks",
            token=token,
            body={"title": "Cross-board", "column_id": cols2["items"][0]["id"]},
        )
        self.assertEqual(status, 400)
        self.assertEqual(err["error"]["code"], "validation_error")

    def test_cross_user_isolation_returns_403(self) -> None:
        _, token_a = self.register_user("alice", "alice@example.com", "secret123")
        _, token_b = self.register_user("bob", "bob@example.com", "secret123")

        _, _, _, board_a = self.http_request(
            "POST", "/api/boards", token=token_a, body={"title": "Privado", "default_columns": True}
        )
        _, _, _, cols_a = self.http_request(
            "GET", f"/api/boards/{board_a['id']}/columns", token=token_a
        )
        _, _, _, task_a = self.http_request(
            "POST",
            f"/api/boards/{board_a['id']}/tasks",
            token=token_a,
            body={"title": "Secreta", "column_id": cols_a["items"][0]["id"]},
        )
        _, _, _, tag_a = self.http_request(
            "POST", "/api/tags", token=token_a, body={"name": "privada"}
        )

        for method, path in (
            ("GET", f"/api/boards/{board_a['id']}"),
            ("PATCH", f"/api/boards/{board_a['id']}"),
            ("DELETE", f"/api/boards/{board_a['id']}"),
            ("PATCH", f"/api/columns/{cols_a['items'][0]['id']}"),
            ("GET", f"/api/tasks/{task_a['id']}"),
            ("DELETE", f"/api/tasks/{task_a['id']}"),
            ("DELETE", f"/api/tags/{tag_a['id']}"),
        ):
            status, _, _, _ = self.http_request(method, path, token=token_b, body={"title": "x"})
            self.assertEqual(status, 403, msg=f"{method} {path} deveria retornar 403")

    def test_tags_crud_and_duplicate_conflict(self) -> None:
        _, token = self.register_user()
        status, _, _, t1 = self.http_request(
            "POST", "/api/tags", token=token, body={"name": "Urgente", "color": "#ef4444"}
        )
        self.assertEqual(status, 201)

        # Case-insensitive uniqueness
        status, _, _, _ = self.http_request(
            "POST", "/api/tags", token=token, body={"name": "urgente"}
        )
        self.assertEqual(status, 409)

        status, _, _, listed = self.http_request("GET", "/api/tags", token=token)
        self.assertEqual(status, 200)
        self.assertEqual(len(listed["items"]), 1)

        status, _, _, _ = self.http_request("DELETE", f"/api/tags/{t1['id']}", token=token)
        self.assertEqual(status, 200)
        _, _, _, after = self.http_request("GET", "/api/tags", token=token)
        self.assertEqual(after["items"], [])

    def test_validation_errors(self) -> None:
        _, token = self.register_user()

        # Invalid JSON body
        status, _, _, _ = self.http_request(
            "POST",
            "/api/boards",
            token=token,
            raw_body=b"{not-json",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 400)

        # Invalid color
        status, _, _, _ = self.http_request(
            "POST", "/api/boards", token=token, body={"title": "Test", "color": "azul"}
        )
        self.assertEqual(status, 400)

        # Invalid priority and due_date
        _, _, _, board = self.http_request(
            "POST", "/api/boards", token=token, body={"title": "B", "default_columns": True}
        )
        _, _, _, cols = self.http_request(
            "GET", f"/api/boards/{board['id']}/columns", token=token
        )
        status, _, _, _ = self.http_request(
            "POST",
            f"/api/boards/{board['id']}/tasks",
            token=token,
            body={"title": "T", "column_id": cols["items"][0]["id"], "priority": "super"},
        )
        self.assertEqual(status, 400)

        status, _, _, _ = self.http_request(
            "POST",
            f"/api/boards/{board['id']}/tasks",
            token=token,
            body={"title": "T", "column_id": cols["items"][0]["id"], "due_date": "31/12/2026"},
        )
        self.assertEqual(status, 400)

    def test_routing_404_405_and_options_cors(self) -> None:
        status, _, _, _ = self.http_request("GET", "/api/nao-existe")
        self.assertEqual(status, 404)

        status, headers, _, _ = self.http_request("DELETE", "/api/health")
        self.assertEqual(status, 405)
        self.assertIn("GET", headers.get("allow", ""))

        status, headers, _, _ = self.http_request("OPTIONS", "/api/boards")
        self.assertEqual(status, 204)
        self.assertEqual(headers.get("access-control-allow-origin"), "*")

    def test_users_endpoint_hides_password_hash(self) -> None:
        _, token = self.register_user("alice", "alice@example.com", "secret123")
        self.register_user("bob", "bob@example.com", "secret123")
        status, _, _, data = self.http_request("GET", "/api/users", token=token)
        self.assertEqual(status, 200)
        self.assertEqual(len(data["items"]), 2)
        for u in data["items"]:
            self.assertNotIn("password_hash", u)
            self.assertNotIn("email", u)

    def test_health_docs_and_dashboard_html(self) -> None:
        status, headers, _, health = self.http_request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["database"]["journal_mode"], "wal")
        self.assertIn("x-ratelimit-limit", headers)

        status, _, _, docs = self.http_request("GET", "/api/docs")
        self.assertEqual(status, 200)
        self.assertEqual(docs["name"], "TaskFlow API")
        self.assertGreaterEqual(len(docs["endpoints"]), 15)

        status, headers, raw, _ = self.http_request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("content-type", ""))
        self.assertIn(b"TaskFlow", raw)


if __name__ == "__main__":
    unittest.main()
