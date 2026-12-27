"""Gerenciamento de conexão SQLite (WAL + Foreign Keys) e migrações versionadas."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator


def utc_now_iso() -> str:
    """Retorna timestamp UTC atual em formato ISO-8601."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@dataclass(frozen=True)
class Migration:
    """Representa uma migração versionada do schema SQLite."""

    version: int
    name: str
    statements: tuple[str, ...]


MIGRATIONS: tuple[Migration, ...] = (
    Migration(
        version=1,
        name="initial_schema",
        statements=(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                display_name TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS boards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                color TEXT NOT NULL DEFAULT '#4f46e5',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE CASCADE
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS columns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                board_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                position INTEGER NOT NULL DEFAULT 0,
                wip_limit INTEGER,
                color TEXT NOT NULL DEFAULT '#64748b',
                created_at TEXT NOT NULL,
                FOREIGN KEY (board_id) REFERENCES boards(id) ON DELETE CASCADE
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                board_id INTEGER NOT NULL,
                column_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                priority TEXT NOT NULL DEFAULT 'medium'
                    CHECK (priority IN ('low', 'medium', 'high', 'critical')),
                position INTEGER NOT NULL DEFAULT 0,
                assignee_id INTEGER,
                due_date TEXT,
                created_by INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (board_id) REFERENCES boards(id) ON DELETE CASCADE,
                FOREIGN KEY (column_id) REFERENCES columns(id) ON DELETE CASCADE,
                FOREIGN KEY (assignee_id) REFERENCES users(id) ON DELETE SET NULL,
                FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE CASCADE
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS tags (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL,
                name TEXT NOT NULL COLLATE NOCASE,
                color TEXT NOT NULL DEFAULT '#0ea5e9',
                created_at TEXT NOT NULL,
                UNIQUE (owner_id, name),
                FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE CASCADE
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS task_tags (
                task_id INTEGER NOT NULL,
                tag_id INTEGER NOT NULL,
                PRIMARY KEY (task_id, tag_id),
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE,
                FOREIGN KEY (tag_id) REFERENCES tags(id) ON DELETE CASCADE
            )
            """,
        ),
    ),
    Migration(
        version=2,
        name="performance_indexes",
        statements=(
            "CREATE INDEX IF NOT EXISTS idx_boards_owner ON boards(owner_id)",
            "CREATE INDEX IF NOT EXISTS idx_columns_board_pos ON columns(board_id, position, id)",
            "CREATE INDEX IF NOT EXISTS idx_tasks_board_col_pos ON tasks(board_id, column_id, position, id)",
            "CREATE INDEX IF NOT EXISTS idx_tasks_priority ON tasks(priority)",
            "CREATE INDEX IF NOT EXISTS idx_tasks_assignee ON tasks(assignee_id)",
            "CREATE INDEX IF NOT EXISTS idx_tags_owner ON tags(owner_id)",
            "CREATE INDEX IF NOT EXISTS idx_task_tags_tag ON task_tags(tag_id)",
        ),
    ),
)


class Database:
    """Wrapper thread-safe sobre SQLite com modo WAL, FK e migrações automáticas."""

    def __init__(
        self,
        db_path: str | Path = "taskflow.db",
        *,
        auto_migrate: bool = True,
        migrations: tuple[Migration, ...] = MIGRATIONS,
    ) -> None:
        self._is_memory = str(db_path) == ":memory:"
        self.db_path = ":memory:" if self._is_memory else str(Path(db_path).expanduser())
        self.migrations = tuple(sorted(migrations, key=lambda m: m.version))
        self._write_lock = threading.RLock()
        self._local = threading.local()
        self._connections: list[sqlite3.Connection] = []
        self._connections_lock = threading.Lock()
        self._memory_conn: sqlite3.Connection | None = None
        self._closed = False

        if not self._is_memory:
            parent = Path(self.db_path).parent
            parent.mkdir(parents=True, exist_ok=True)

        if self._is_memory:
            self._memory_conn = self._open_connection()

        # Garante que os pragmas (incluindo WAL) sejam aplicados imediatamente
        _ = self.connection()

        if auto_migrate:
            self.migrate()

    def _open_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self.db_path,
            timeout=15.0,
            isolation_level=None,  # Controle explícito via BEGIN / COMMIT / ROLLBACK
            # Permite que db.close() encerre conexões abertas por worker threads encerradas
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        if not self._is_memory:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
        return conn

    def release_thread_connection(self) -> None:
        """Fecha e remove a conexão associada à thread atual (útil em ThreadingHTTPServer)."""
        if self._is_memory:
            return
        conn = getattr(self._local, "conn", None)
        if conn is None:
            return
        del self._local.conn
        with self._connections_lock:
            try:
                self._connections.remove(conn)
            except ValueError:
                pass
        try:
            conn.close()
        except sqlite3.Error:
            pass

    def connection(self) -> sqlite3.Connection:
        """Retorna a conexão SQLite apropriada para a thread atual."""
        if self._closed:
            raise RuntimeError("Conexão com o banco de dados já foi encerrada.")

        if self._is_memory:
            assert self._memory_conn is not None
            return self._memory_conn

        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._open_connection()
            self._local.conn = conn
            with self._connections_lock:
                self._connections.append(conn)
        return conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Executa um bloco em transação atômica com serialização de escrita."""
        with self._write_lock:
            conn = self.connection()
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            else:
                if conn.in_transaction:
                    conn.execute("COMMIT")

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """Fornece conexão para operações de leitura thread-safe."""
        if self._is_memory:
            with self._write_lock:
                yield self.connection()
        else:
            yield self.connection()

    def _ensure_migrations_table(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at TEXT NOT NULL
            )
            """
        )

    def migrate(self) -> list[int]:
        """Aplica migrações pendentes de forma idempotente e retorna versões aplicadas."""
        applied_now: list[int] = []
        with self._write_lock:
            conn = self.connection()
            self._ensure_migrations_table(conn)
            existing = {
                int(row["version"])
                for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
            }

            for migration in self.migrations:
                if migration.version in existing:
                    continue
                conn.execute("BEGIN IMMEDIATE")
                try:
                    for statement in migration.statements:
                        conn.execute(statement)
                    conn.execute(
                        "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                        (migration.version, migration.name, utc_now_iso()),
                    )
                    conn.execute("COMMIT")
                    applied_now.append(migration.version)
                except Exception:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
        return applied_now

    def get_applied_migrations(self) -> list[dict[str, object]]:
        """Lista todas as migrações já registradas em ``schema_migrations``."""
        with self.read() as conn:
            self._ensure_migrations_table(conn)
            rows = conn.execute(
                "SELECT version, name, applied_at FROM schema_migrations ORDER BY version ASC"
            ).fetchall()
            return [dict(row) for row in rows]

    def get_journal_mode(self) -> str:
        """Retorna o modo de journal atual do SQLite (ex: ``wal``)."""
        with self.read() as conn:
            row = conn.execute("PRAGMA journal_mode").fetchone()
            return str(row[0]).lower() if row else ""

    def get_foreign_keys_enabled(self) -> bool:
        """Indica se ``PRAGMA foreign_keys`` está ativo na conexão atual."""
        with self.read() as conn:
            row = conn.execute("PRAGMA foreign_keys").fetchone()
            return bool(row[0]) if row else False

    def health_check(self) -> dict[str, object]:
        """Executa verificação rápida de saúde do banco."""
        with self.read() as conn:
            conn.execute("SELECT 1").fetchone()
            journal = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
            fk = bool(conn.execute("PRAGMA foreign_keys").fetchone()[0])
            row = conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()
            migrations_count = int(row[0]) if row else 0
        return {
            "status": "ok",
            "journal_mode": journal,
            "foreign_keys": fk,
            "migrations_applied": migrations_count,
        }

    def close(self) -> None:
        """Fecha todas as conexões abertas por este gerenciador."""
        with self._write_lock:
            if self._closed:
                return
            self._closed = True
            if self._memory_conn is not None:
                try:
                    self._memory_conn.close()
                finally:
                    self._memory_conn = None

            with self._connections_lock:
                for conn in self._connections:
                    try:
                        conn.close()
                    except sqlite3.Error:
                        pass
                self._connections.clear()

            if hasattr(self._local, "conn"):
                del self._local.conn
