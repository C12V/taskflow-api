"""Testes de banco SQLite: modo WAL, foreign keys, migrações idempotentes e rollback."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from taskflow.db import Database, MIGRATIONS, Migration
from taskflow.models import Repositories


class TestDatabaseModule(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = Path(tempfile.mkdtemp(prefix="taskflow_db_"))
        self.db_path = self.temp_dir / "taskflow.db"

    def tearDown(self) -> None:
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_wal_mode_and_foreign_keys_enabled(self) -> None:
        db = Database(self.db_path)
        try:
            self.assertEqual(db.get_journal_mode(), "wal")
            self.assertTrue(db.get_foreign_keys_enabled())
            health = db.health_check()
            self.assertEqual(health["status"], "ok")
            self.assertEqual(health["journal_mode"], "wal")
            self.assertTrue(health["foreign_keys"])
            self.assertEqual(health["migrations_applied"], len(MIGRATIONS))
        finally:
            db.close()

    def test_migrations_applied_and_idempotent(self) -> None:
        db = Database(self.db_path, auto_migrate=False)
        try:
            first = db.migrate()
            self.assertEqual(first, [m.version for m in MIGRATIONS])
            second = db.migrate()
            self.assertEqual(second, [])
            applied = db.get_applied_migrations()
            self.assertEqual([m["version"] for m in applied], [1, 2])
            self.assertEqual(applied[0]["name"], "initial_schema")
            self.assertEqual(applied[1]["name"], "performance_indexes")
        finally:
            db.close()

        # Reabrir o mesmo banco não deve reaplicar migrações
        db2 = Database(self.db_path, auto_migrate=True)
        try:
            self.assertEqual(db2.migrate(), [])
            self.assertEqual(len(db2.get_applied_migrations()), len(MIGRATIONS))
        finally:
            db2.close()

    def test_failed_migration_rolls_back_atomically(self) -> None:
        bad_migration = Migration(
            version=99,
            name="broken_migration",
            statements=(
                "CREATE TABLE temp_should_rollback (id INTEGER PRIMARY KEY)",
                "INVALID SQL STATEMENT HERE",
            ),
        )
        db = Database(self.db_path, migrations=(*MIGRATIONS, bad_migration), auto_migrate=False)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                db.migrate()
            versions = [m["version"] for m in db.get_applied_migrations()]
            self.assertNotIn(99, versions)
            with db.read() as conn:
                row = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='temp_should_rollback'"
                ).fetchone()
                self.assertIsNone(row)
        finally:
            db.close()

    def test_cascade_delete_board_removes_children(self) -> None:
        db = Database(self.db_path)
        try:
            repos = Repositories.from_db(db)
            user = repos.users.create(
                username="carlos",
                email="carlos@example.com",
                password_hash="pbkdf2_sha256$1000$aa$bb",
                display_name="Carlos",
            )
            board = repos.boards.create(owner_id=user.id, title="Projeto", default_columns=True)
            cols = repos.columns.list_by_board(board.id, user.id)
            tag = repos.tags.create(owner_id=user.id, name="backend", color="#10b981")
            repos.tasks.create(
                board_id=board.id,
                owner_id=user.id,
                column_id=cols[0].id,
                title="Criar migrações",
                raw_tags=[tag.id],
            )
            repos.boards.delete(board.id, user.id)

            with db.read() as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM columns").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM task_tags").fetchone()[0], 0)
                # Tag pertence ao usuário, não ao board
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM tags").fetchone()[0], 1)
        finally:
            db.close()

    def test_in_memory_database_supports_repositories(self) -> None:
        db = Database(":memory:")
        try:
            repos = Repositories.from_db(db)
            user = repos.users.create(
                username="memuser",
                email="mem@example.com",
                password_hash="pbkdf2_sha256$1000$aa$bb",
                display_name="Memory User",
            )
            board = repos.boards.create(owner_id=user.id, title="MemBoard", default_columns=True)
            self.assertEqual(board.column_count, 3)
            self.assertEqual(db.health_check()["status"], "ok")
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
