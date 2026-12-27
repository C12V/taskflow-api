"""Modelos de domínio, validações, exceções HTTP e repositórios SQLite."""

from __future__ import annotations

import math
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from taskflow.db import Database, utc_now_iso

VALID_PRIORITIES: tuple[str, ...] = ("low", "medium", "high", "critical")
PRIORITY_ORDER_SQL = (
    "CASE t.priority "
    "WHEN 'critical' THEN 4 "
    "WHEN 'high' THEN 3 "
    "WHEN 'medium' THEN 2 "
    "WHEN 'low' THEN 1 "
    "ELSE 0 END"
)

USERNAME_RE = re.compile(r"^[a-zA-Z0-9._-]{3,32}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

DEFAULT_BOARD_COLUMNS: tuple[tuple[str, str, int | None], ...] = (
    ("A Fazer", "#64748b", None),
    ("Em Progresso", "#3b82f6", 5),
    ("Concluído", "#10b981", None),
)


class AppError(Exception):
    """Exceção base da aplicação mapeada para resposta HTTP estruturada."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 500,
        code: str = "internal_error",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.details = details or {}


class ValidationError(AppError):
    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, status_code=400, code="validation_error", details=details)


class AuthenticationError(AppError):
    def __init__(self, message: str = "Autenticação necessária.") -> None:
        super().__init__(message, status_code=401, code="unauthorized")


class ForbiddenError(AppError):
    def __init__(self, message: str = "Você não tem permissão para acessar este recurso.") -> None:
        super().__init__(message, status_code=403, code="forbidden")


class NotFoundError(AppError):
    def __init__(self, message: str = "Recurso não encontrado.") -> None:
        super().__init__(message, status_code=404, code="not_found")


class ConflictError(AppError):
    def __init__(self, message: str = "Conflito de recurso.") -> None:
        super().__init__(message, status_code=409, code="conflict")


class PayloadTooLargeError(AppError):
    def __init__(self, message: str = "Corpo da requisição excede o limite permitido.") -> None:
        super().__init__(message, status_code=413, code="payload_too_large")


# --- Helpers de validação ---


def require_str(value: Any, field_name: str, *, min_len: int = 1, max_len: int = 200) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"O campo '{field_name}' deve ser uma string.")
    cleaned = value.strip()
    if len(cleaned) < min_len:
        raise ValidationError(f"O campo '{field_name}' deve ter pelo menos {min_len} caractere(s).")
    if len(cleaned) > max_len:
        raise ValidationError(f"O campo '{field_name}' deve ter no máximo {max_len} caractere(s).")
    return cleaned


def optional_str(value: Any, field_name: str, *, max_len: int = 2000, default: str = "") -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValidationError(f"O campo '{field_name}' deve ser uma string.")
    cleaned = value.strip()
    if len(cleaned) > max_len:
        raise ValidationError(f"O campo '{field_name}' deve ter no máximo {max_len} caractere(s).")
    return cleaned


def validate_username(value: Any) -> str:
    cleaned = require_str(value, "username", min_len=3, max_len=32)
    if not USERNAME_RE.match(cleaned):
        raise ValidationError(
            "O campo 'username' deve conter apenas letras, números, '.', '_' ou '-' (3 a 32 caracteres)."
        )
    return cleaned


def validate_email(value: Any) -> str:
    cleaned = require_str(value, "email", min_len=5, max_len=160).lower()
    if not EMAIL_RE.match(cleaned):
        raise ValidationError("O campo 'email' deve ser um endereço de e-mail válido.")
    return cleaned


def validate_password(value: Any) -> str:
    if not isinstance(value, str):
        raise ValidationError("O campo 'password' deve ser uma string.")
    if len(value) < 6:
        raise ValidationError("A senha deve ter pelo menos 6 caracteres.")
    if len(value) > 256:
        raise ValidationError("A senha deve ter no máximo 256 caracteres.")
    return value


def validate_color(value: Any, default: str = "#4f46e5") -> str:
    if value is None or value == "":
        return default
    if not isinstance(value, str) or not HEX_COLOR_RE.match(value.strip()):
        raise ValidationError("O campo 'color' deve estar no formato hexadecimal '#RRGGBB'.")
    return value.strip().lower()


def validate_priority(value: Any, default: str = "medium") -> str:
    if value is None or value == "":
        return default
    if not isinstance(value, str):
        raise ValidationError("O campo 'priority' deve ser uma string.")
    normalized = value.strip().lower()
    if normalized not in VALID_PRIORITIES:
        raise ValidationError(
            f"Prioridade inválida: '{value}'. Valores aceitos: {', '.join(VALID_PRIORITIES)}."
        )
    return normalized


def validate_due_date(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ValidationError("O campo 'due_date' deve ser uma data ISO (YYYY-MM-DD).")
    cleaned = value.strip()
    try:
        date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValidationError("O campo 'due_date' deve estar no formato YYYY-MM-DD.") from exc
    return cleaned


def validate_int(
    value: Any,
    field_name: str,
    *,
    min_value: int | None = None,
    max_value: int | None = None,
    allow_none: bool = False,
) -> int | None:
    if value is None:
        if allow_none:
            return None
        raise ValidationError(f"O campo '{field_name}' é obrigatório.")
    if isinstance(value, bool):
        raise ValidationError(f"O campo '{field_name}' deve ser um número inteiro.")
    try:
        parsed = int(value)
    except (ValueError, TypeError) as exc:
        raise ValidationError(f"O campo '{field_name}' deve ser um número inteiro.") from exc
    if min_value is not None and parsed < min_value:
        raise ValidationError(f"O campo '{field_name}' deve ser >= {min_value}.")
    if max_value is not None and parsed > max_value:
        raise ValidationError(f"O campo '{field_name}' deve ser <= {max_value}.")
    return parsed


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# --- Dataclasses de domínio ---


@dataclass
class User:
    id: int
    username: str
    email: str
    display_name: str
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "username": self.username,
            "email": self.email,
            "display_name": self.display_name,
            "created_at": self.created_at,
        }


@dataclass
class Tag:
    id: int
    owner_id: int
    name: str
    color: str
    created_at: str
    task_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "owner_id": self.owner_id,
            "name": self.name,
            "color": self.color,
            "created_at": self.created_at,
            "task_count": self.task_count,
        }


@dataclass
class Board:
    id: int
    owner_id: int
    title: str
    description: str
    color: str
    created_at: str
    updated_at: str
    column_count: int = 0
    task_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "owner_id": self.owner_id,
            "title": self.title,
            "description": self.description,
            "color": self.color,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "column_count": self.column_count,
            "task_count": self.task_count,
        }


@dataclass
class Column:
    id: int
    board_id: int
    title: str
    position: int
    wip_limit: int | None
    color: str
    created_at: str
    task_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "board_id": self.board_id,
            "title": self.title,
            "position": self.position,
            "wip_limit": self.wip_limit,
            "color": self.color,
            "created_at": self.created_at,
            "task_count": self.task_count,
        }


@dataclass
class Task:
    id: int
    board_id: int
    column_id: int
    title: str
    description: str
    priority: str
    position: int
    assignee_id: int | None
    due_date: str | None
    created_by: int
    created_at: str
    updated_at: str
    column_title: str = ""
    assignee_username: str | None = None
    assignee_display_name: str | None = None
    tags: list[Tag] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "board_id": self.board_id,
            "column_id": self.column_id,
            "column_title": self.column_title,
            "title": self.title,
            "description": self.description,
            "priority": self.priority,
            "position": self.position,
            "assignee_id": self.assignee_id,
            "assignee_username": self.assignee_username,
            "assignee_display_name": self.assignee_display_name,
            "due_date": self.due_date,
            "created_by": self.created_by,
            "tags": [
                {"id": t.id, "name": t.name, "color": t.color}
                for t in self.tags
            ],
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass
class PaginatedResult:
    items: list[dict[str, Any]]
    total: int
    page: int
    per_page: int

    @property
    def pages(self) -> int:
        if self.total == 0:
            return 0
        return math.ceil(self.total / self.per_page)

    def to_dict(self) -> dict[str, Any]:
        return {
            "items": self.items,
            "total": self.total,
            "page": self.page,
            "per_page": self.per_page,
            "pages": self.pages,
        }


# --- Repositórios ---


class UserRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def _row_to_user(row: sqlite3.Row) -> User:
        return User(
            id=int(row["id"]),
            username=str(row["username"]),
            email=str(row["email"]),
            display_name=str(row["display_name"]),
            created_at=str(row["created_at"]),
        )

    def create(
        self,
        *,
        username: str,
        email: str,
        password_hash: str,
        display_name: str,
    ) -> User:
        now = utc_now_iso()
        try:
            with self.db.transaction() as conn:
                cursor = conn.execute(
                    """
                    INSERT INTO users (username, email, password_hash, display_name, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (username, email, password_hash, display_name, now),
                )
                user_id = int(cursor.lastrowid)
        except sqlite3.IntegrityError as exc:
            raise ConflictError("Usuário ou e-mail já cadastrado.") from exc

        return User(
            id=user_id,
            username=username,
            email=email,
            display_name=display_name,
            created_at=now,
        )

    def get_by_id(self, user_id: int) -> User | None:
        with self.db.read() as conn:
            row = conn.execute(
                "SELECT id, username, email, display_name, created_at FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
        return self._row_to_user(row) if row else None

    def get_auth_by_identifier(self, identifier: str) -> tuple[User, str] | None:
        with self.db.read() as conn:
            row = conn.execute(
                """
                SELECT id, username, email, display_name, password_hash, created_at
                FROM users
                WHERE username = ? OR email = ?
                LIMIT 1
                """,
                (identifier, identifier.lower()),
            ).fetchone()
        if not row:
            return None
        return self._row_to_user(row), str(row["password_hash"])

    def list_public(self) -> list[dict[str, Any]]:
        with self.db.read() as conn:
            rows = conn.execute(
                "SELECT id, username, display_name FROM users ORDER BY username ASC"
            ).fetchall()
        return [
            {
                "id": int(row["id"]),
                "username": str(row["username"]),
                "display_name": str(row["display_name"]),
            }
            for row in rows
        ]


class TagRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def _row_to_tag(row: sqlite3.Row) -> Tag:
        keys = row.keys()
        return Tag(
            id=int(row["id"]),
            owner_id=int(row["owner_id"]),
            name=str(row["name"]),
            color=str(row["color"]),
            created_at=str(row["created_at"]),
            task_count=int(row["task_count"]) if "task_count" in keys else 0,
        )

    def create(self, *, owner_id: int, name: str, color: str) -> Tag:
        now = utc_now_iso()
        try:
            with self.db.transaction() as conn:
                cursor = conn.execute(
                    "INSERT INTO tags (owner_id, name, color, created_at) VALUES (?, ?, ?, ?)",
                    (owner_id, name, color, now),
                )
                tag_id = int(cursor.lastrowid)
        except sqlite3.IntegrityError as exc:
            raise ConflictError(f"A tag '{name}' já existe.") from exc

        return Tag(id=tag_id, owner_id=owner_id, name=name, color=color, created_at=now)

    def list_by_owner(self, owner_id: int) -> list[Tag]:
        with self.db.read() as conn:
            rows = conn.execute(
                """
                SELECT t.id, t.owner_id, t.name, t.color, t.created_at,
                       COUNT(tt.task_id) AS task_count
                FROM tags t
                LEFT JOIN task_tags tt ON tt.tag_id = t.id
                WHERE t.owner_id = ?
                GROUP BY t.id
                ORDER BY t.name ASC
                """,
                (owner_id,),
            ).fetchall()
        return [self._row_to_tag(row) for row in rows]

    def get_owned(self, tag_id: int, owner_id: int) -> Tag:
        with self.db.read() as conn:
            row = conn.execute(
                """
                SELECT t.id, t.owner_id, t.name, t.color, t.created_at,
                       COUNT(tt.task_id) AS task_count
                FROM tags t
                LEFT JOIN task_tags tt ON tt.tag_id = t.id
                WHERE t.id = ?
                GROUP BY t.id
                """,
                (tag_id,),
            ).fetchone()
        if not row:
            raise NotFoundError("Tag não encontrada.")
        tag = self._row_to_tag(row)
        if tag.owner_id != owner_id:
            raise ForbiddenError("Você não tem permissão para acessar esta tag.")
        return tag

    def delete(self, tag_id: int, owner_id: int) -> None:
        self.get_owned(tag_id, owner_id)
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM tags WHERE id = ? AND owner_id = ?", (tag_id, owner_id))

    def resolve_tag_ids(
        self,
        conn: sqlite3.Connection,
        owner_id: int,
        raw_tags: Any,
    ) -> list[int]:
        """Resolve lista de IDs ou nomes de tags pertencentes ao usuário (criando por nome se necessário)."""
        if raw_tags is None:
            return []
        if not isinstance(raw_tags, list):
            raise ValidationError("O campo 'tags' deve ser uma lista de IDs ou nomes.")

        resolved: list[int] = []
        seen: set[int] = set()
        for item in raw_tags:
            if isinstance(item, bool):
                raise ValidationError("Item inválido na lista 'tags'.")
            if isinstance(item, int):
                row = conn.execute(
                    "SELECT id FROM tags WHERE id = ? AND owner_id = ?",
                    (item, owner_id),
                ).fetchone()
                if not row:
                    raise NotFoundError(f"Tag com ID {item} não encontrada.")
                tag_id = int(row["id"])
            elif isinstance(item, str):
                name = require_str(item, "tag", min_len=1, max_len=40)
                row = conn.execute(
                    "SELECT id FROM tags WHERE owner_id = ? AND name = ?",
                    (owner_id, name),
                ).fetchone()
                if row:
                    tag_id = int(row["id"])
                else:
                    cursor = conn.execute(
                        "INSERT INTO tags (owner_id, name, color, created_at) VALUES (?, ?, ?, ?)",
                        (owner_id, name, "#0ea5e9", utc_now_iso()),
                    )
                    tag_id = int(cursor.lastrowid)
            else:
                raise ValidationError("Cada item em 'tags' deve ser um ID inteiro ou nome string.")

            if tag_id not in seen:
                seen.add(tag_id)
                resolved.append(tag_id)
        return resolved


class BoardRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def _row_to_board(row: sqlite3.Row) -> Board:
        keys = row.keys()
        return Board(
            id=int(row["id"]),
            owner_id=int(row["owner_id"]),
            title=str(row["title"]),
            description=str(row["description"]),
            color=str(row["color"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            column_count=int(row["column_count"]) if "column_count" in keys else 0,
            task_count=int(row["task_count"]) if "task_count" in keys else 0,
        )

    def create(
        self,
        *,
        owner_id: int,
        title: str,
        description: str = "",
        color: str = "#4f46e5",
        default_columns: bool = False,
    ) -> Board:
        now = utc_now_iso()
        with self.db.transaction() as conn:
            cursor = conn.execute(
                """
                INSERT INTO boards (owner_id, title, description, color, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (owner_id, title, description, color, now, now),
            )
            board_id = int(cursor.lastrowid)
            col_count = 0
            if default_columns:
                for pos, (col_title, col_color, wip) in enumerate(DEFAULT_BOARD_COLUMNS):
                    conn.execute(
                        """
                        INSERT INTO columns (board_id, title, position, wip_limit, color, created_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (board_id, col_title, pos, wip, col_color, now),
                    )
                    col_count += 1

        return Board(
            id=board_id,
            owner_id=owner_id,
            title=title,
            description=description,
            color=color,
            created_at=now,
            updated_at=now,
            column_count=col_count,
            task_count=0,
        )

    def list_by_owner(self, owner_id: int) -> list[Board]:
        with self.db.read() as conn:
            rows = conn.execute(
                """
                SELECT b.id, b.owner_id, b.title, b.description, b.color,
                       b.created_at, b.updated_at,
                       (SELECT COUNT(*) FROM columns c WHERE c.board_id = b.id) AS column_count,
                       (SELECT COUNT(*) FROM tasks t WHERE t.board_id = b.id) AS task_count
                FROM boards b
                WHERE b.owner_id = ?
                ORDER BY b.updated_at DESC, b.id DESC
                """,
                (owner_id,),
            ).fetchall()
        return [self._row_to_board(row) for row in rows]

    def get_owned(self, board_id: int, owner_id: int) -> Board:
        with self.db.read() as conn:
            row = conn.execute(
                """
                SELECT b.id, b.owner_id, b.title, b.description, b.color,
                       b.created_at, b.updated_at,
                       (SELECT COUNT(*) FROM columns c WHERE c.board_id = b.id) AS column_count,
                       (SELECT COUNT(*) FROM tasks t WHERE t.board_id = b.id) AS task_count
                FROM boards b
                WHERE b.id = ?
                """,
                (board_id,),
            ).fetchone()
        if not row:
            raise NotFoundError("Board não encontrado.")
        board = self._row_to_board(row)
        if board.owner_id != owner_id:
            raise ForbiddenError("Você não tem permissão para acessar este board.")
        return board

    def update(
        self,
        board_id: int,
        owner_id: int,
        *,
        title: str | None = None,
        description: str | None = None,
        color: str | None = None,
    ) -> Board:
        current = self.get_owned(board_id, owner_id)
        new_title = current.title if title is None else title
        new_description = current.description if description is None else description
        new_color = current.color if color is None else color
        now = utc_now_iso()

        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE boards
                SET title = ?, description = ?, color = ?, updated_at = ?
                WHERE id = ? AND owner_id = ?
                """,
                (new_title, new_description, new_color, now, board_id, owner_id),
            )
        return self.get_owned(board_id, owner_id)

    def delete(self, board_id: int, owner_id: int) -> None:
        self.get_owned(board_id, owner_id)
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM boards WHERE id = ? AND owner_id = ?", (board_id, owner_id))


class ColumnRepository:
    def __init__(self, db: Database, board_repo: BoardRepository) -> None:
        self.db = db
        self.board_repo = board_repo

    @staticmethod
    def _row_to_column(row: sqlite3.Row) -> Column:
        keys = row.keys()
        return Column(
            id=int(row["id"]),
            board_id=int(row["board_id"]),
            title=str(row["title"]),
            position=int(row["position"]),
            wip_limit=int(row["wip_limit"]) if row["wip_limit"] is not None else None,
            color=str(row["color"]),
            created_at=str(row["created_at"]),
            task_count=int(row["task_count"]) if "task_count" in keys else 0,
        )

    def create(
        self,
        *,
        board_id: int,
        owner_id: int,
        title: str,
        position: int | None = None,
        wip_limit: int | None = None,
        color: str = "#64748b",
    ) -> Column:
        self.board_repo.get_owned(board_id, owner_id)
        now = utc_now_iso()
        with self.db.transaction() as conn:
            if position is None:
                row = conn.execute(
                    "SELECT COALESCE(MAX(position), -1) + 1 AS next_pos FROM columns WHERE board_id = ?",
                    (board_id,),
                ).fetchone()
                pos = int(row["next_pos"])
            else:
                pos = position

            cursor = conn.execute(
                """
                INSERT INTO columns (board_id, title, position, wip_limit, color, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (board_id, title, pos, wip_limit, color, now),
            )
            col_id = int(cursor.lastrowid)
            conn.execute("UPDATE boards SET updated_at = ? WHERE id = ?", (now, board_id))

        return Column(
            id=col_id,
            board_id=board_id,
            title=title,
            position=pos,
            wip_limit=wip_limit,
            color=color,
            created_at=now,
            task_count=0,
        )

    def list_by_board(self, board_id: int, owner_id: int) -> list[Column]:
        self.board_repo.get_owned(board_id, owner_id)
        with self.db.read() as conn:
            rows = conn.execute(
                """
                SELECT c.id, c.board_id, c.title, c.position, c.wip_limit, c.color, c.created_at,
                       COUNT(t.id) AS task_count
                FROM columns c
                LEFT JOIN tasks t ON t.column_id = c.id
                WHERE c.board_id = ?
                GROUP BY c.id
                ORDER BY c.position ASC, c.id ASC
                """,
                (board_id,),
            ).fetchall()
        return [self._row_to_column(row) for row in rows]

    def get_owned(self, column_id: int, owner_id: int) -> Column:
        with self.db.read() as conn:
            row = conn.execute(
                """
                SELECT c.id, c.board_id, c.title, c.position, c.wip_limit, c.color, c.created_at,
                       b.owner_id,
                       (SELECT COUNT(*) FROM tasks t WHERE t.column_id = c.id) AS task_count
                FROM columns c
                JOIN boards b ON b.id = c.board_id
                WHERE c.id = ?
                """,
                (column_id,),
            ).fetchone()
        if not row:
            raise NotFoundError("Coluna não encontrada.")
        if int(row["owner_id"]) != owner_id:
            raise ForbiddenError("Você não tem permissão para acessar esta coluna.")
        return self._row_to_column(row)

    def update(
        self,
        column_id: int,
        owner_id: int,
        *,
        fields: dict[str, Any],
    ) -> Column:
        current = self.get_owned(column_id, owner_id)
        new_title = fields.get("title", current.title)
        new_position = fields.get("position", current.position)
        new_wip = fields.get("wip_limit", current.wip_limit)
        new_color = fields.get("color", current.color)
        now = utc_now_iso()

        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE columns
                SET title = ?, position = ?, wip_limit = ?, color = ?
                WHERE id = ?
                """,
                (new_title, new_position, new_wip, new_color, column_id),
            )
            conn.execute("UPDATE boards SET updated_at = ? WHERE id = ?", (now, current.board_id))

        return self.get_owned(column_id, owner_id)

    def delete(self, column_id: int, owner_id: int) -> None:
        current = self.get_owned(column_id, owner_id)
        now = utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM columns WHERE id = ?", (column_id,))
            conn.execute("UPDATE boards SET updated_at = ? WHERE id = ?", (now, current.board_id))


class TaskRepository:
    def __init__(
        self,
        db: Database,
        board_repo: BoardRepository,
        tag_repo: TagRepository,
    ) -> None:
        self.db = db
        self.board_repo = board_repo
        self.tag_repo = tag_repo

    def _attach_tags(self, conn: sqlite3.Connection, tasks: list[Task]) -> None:
        if not tasks:
            return
        task_ids = [t.id for t in tasks]
        placeholders = ",".join("?" for _ in task_ids)
        rows = conn.execute(
            f"""
            SELECT tt.task_id, tg.id, tg.owner_id, tg.name, tg.color, tg.created_at
            FROM task_tags tt
            JOIN tags tg ON tg.id = tt.tag_id
            WHERE tt.task_id IN ({placeholders})
            ORDER BY tg.name ASC
            """,
            task_ids,
        ).fetchall()
        tags_by_task: dict[int, list[Tag]] = {}
        for row in rows:
            tid = int(row["task_id"])
            tags_by_task.setdefault(tid, []).append(
                Tag(
                    id=int(row["id"]),
                    owner_id=int(row["owner_id"]),
                    name=str(row["name"]),
                    color=str(row["color"]),
                    created_at=str(row["created_at"]),
                )
            )
        for task in tasks:
            task.tags = tags_by_task.get(task.id, [])

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> Task:
        return Task(
            id=int(row["id"]),
            board_id=int(row["board_id"]),
            column_id=int(row["column_id"]),
            column_title=str(row["column_title"]),
            title=str(row["title"]),
            description=str(row["description"]),
            priority=str(row["priority"]),
            position=int(row["position"]),
            assignee_id=int(row["assignee_id"]) if row["assignee_id"] is not None else None,
            assignee_username=str(row["assignee_username"]) if row["assignee_username"] is not None else None,
            assignee_display_name=(
                str(row["assignee_display_name"]) if row["assignee_display_name"] is not None else None
            ),
            due_date=str(row["due_date"]) if row["due_date"] is not None else None,
            created_by=int(row["created_by"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def _validate_column_on_board(
        self,
        conn: sqlite3.Connection,
        column_id: int,
        board_id: int,
    ) -> None:
        row = conn.execute(
            "SELECT board_id FROM columns WHERE id = ?",
            (column_id,),
        ).fetchone()
        if not row:
            raise NotFoundError("Coluna informada não encontrada.")
        if int(row["board_id"]) != board_id:
            raise ValidationError("A coluna informada não pertence a este board.")

    def _validate_assignee(self, conn: sqlite3.Connection, assignee_id: int | None) -> None:
        if assignee_id is None:
            return
        row = conn.execute("SELECT id FROM users WHERE id = ?", (assignee_id,)).fetchone()
        if not row:
            raise NotFoundError("Usuário responsável (assignee) não encontrado.")

    def create(
        self,
        *,
        board_id: int,
        owner_id: int,
        column_id: int,
        title: str,
        description: str = "",
        priority: str = "medium",
        position: int | None = None,
        assignee_id: int | None = None,
        due_date: str | None = None,
        raw_tags: Any = None,
    ) -> Task:
        self.board_repo.get_owned(board_id, owner_id)
        now = utc_now_iso()

        with self.db.transaction() as conn:
            self._validate_column_on_board(conn, column_id, board_id)
            self._validate_assignee(conn, assignee_id)
            tag_ids = self.tag_repo.resolve_tag_ids(conn, owner_id, raw_tags)

            if position is None:
                row = conn.execute(
                    "SELECT COALESCE(MAX(position), -1) + 1 AS next_pos FROM tasks WHERE column_id = ?",
                    (column_id,),
                ).fetchone()
                pos = int(row["next_pos"])
            else:
                pos = position

            cursor = conn.execute(
                """
                INSERT INTO tasks (
                    board_id, column_id, title, description, priority, position,
                    assignee_id, due_date, created_by, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    board_id,
                    column_id,
                    title,
                    description,
                    priority,
                    pos,
                    assignee_id,
                    due_date,
                    owner_id,
                    now,
                    now,
                ),
            )
            task_id = int(cursor.lastrowid)

            for tag_id in tag_ids:
                conn.execute(
                    "INSERT INTO task_tags (task_id, tag_id) VALUES (?, ?)",
                    (task_id, tag_id),
                )
            conn.execute("UPDATE boards SET updated_at = ? WHERE id = ?", (now, board_id))

        return self.get_owned(task_id, owner_id)

    def get_owned(self, task_id: int, owner_id: int) -> Task:
        with self.db.read() as conn:
            row = conn.execute(
                """
                SELECT t.*, c.title AS column_title, b.owner_id AS board_owner_id,
                       u.username AS assignee_username, u.display_name AS assignee_display_name
                FROM tasks t
                JOIN boards b ON b.id = t.board_id
                JOIN columns c ON c.id = t.column_id
                LEFT JOIN users u ON u.id = t.assignee_id
                WHERE t.id = ?
                """,
                (task_id,),
            ).fetchone()
            if not row:
                raise NotFoundError("Tarefa não encontrada.")
            if int(row["board_owner_id"]) != owner_id:
                raise ForbiddenError("Você não tem permissão para acessar esta tarefa.")
            task = self._row_to_task(row)
            self._attach_tags(conn, [task])
            return task

    def update(
        self,
        task_id: int,
        owner_id: int,
        *,
        fields: dict[str, Any],
        has_tags: bool = False,
        raw_tags: Any = None,
    ) -> Task:
        current = self.get_owned(task_id, owner_id)
        now = utc_now_iso()

        new_column_id = fields.get("column_id", current.column_id)
        new_title = fields.get("title", current.title)
        new_description = fields.get("description", current.description)
        new_priority = fields.get("priority", current.priority)
        new_position = fields.get("position", current.position)
        new_assignee_id = fields.get("assignee_id", current.assignee_id)
        new_due_date = fields.get("due_date", current.due_date)

        with self.db.transaction() as conn:
            self._validate_column_on_board(conn, new_column_id, current.board_id)
            self._validate_assignee(conn, new_assignee_id)

            conn.execute(
                """
                UPDATE tasks
                SET column_id = ?, title = ?, description = ?, priority = ?,
                    position = ?, assignee_id = ?, due_date = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_column_id,
                    new_title,
                    new_description,
                    new_priority,
                    new_position,
                    new_assignee_id,
                    new_due_date,
                    now,
                    task_id,
                ),
            )

            if has_tags:
                tag_ids = self.tag_repo.resolve_tag_ids(conn, owner_id, raw_tags)
                conn.execute("DELETE FROM task_tags WHERE task_id = ?", (task_id,))
                for tag_id in tag_ids:
                    conn.execute(
                        "INSERT INTO task_tags (task_id, tag_id) VALUES (?, ?)",
                        (task_id, tag_id),
                    )
            conn.execute("UPDATE boards SET updated_at = ? WHERE id = ?", (now, current.board_id))

        return self.get_owned(task_id, owner_id)

    def delete(self, task_id: int, owner_id: int) -> None:
        current = self.get_owned(task_id, owner_id)
        now = utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
            conn.execute("UPDATE boards SET updated_at = ? WHERE id = ?", (now, current.board_id))

    def list_by_board(
        self,
        board_id: int,
        owner_id: int,
        *,
        column_id: int | None = None,
        status: str | None = None,
        priority: str | None = None,
        tag: str | None = None,
        assignee: str | None = None,
        q: str | None = None,
        sort: str = "position",
        order: str = "asc",
        page: int = 1,
        per_page: int = 20,
    ) -> PaginatedResult:
        self.board_repo.get_owned(board_id, owner_id)

        where: list[str] = ["t.board_id = ?"]
        params: list[Any] = [board_id]

        if column_id is not None:
            where.append("t.column_id = ?")
            params.append(column_id)

        if status:
            where.append("LOWER(c.title) = LOWER(?)")
            params.append(status.strip())

        if priority:
            normalized_priority = validate_priority(priority)
            where.append("t.priority = ?")
            params.append(normalized_priority)

        if tag:
            tag_val = tag.strip()
            if tag_val.isdigit():
                where.append(
                    "EXISTS (SELECT 1 FROM task_tags tt WHERE tt.task_id = t.id AND tt.tag_id = ?)"
                )
                params.append(int(tag_val))
            else:
                where.append(
                    """
                    EXISTS (
                        SELECT 1 FROM task_tags tt
                        JOIN tags tg ON tg.id = tt.tag_id
                        WHERE tt.task_id = t.id AND LOWER(tg.name) = LOWER(?)
                    )
                    """
                )
                params.append(tag_val)

        if assignee:
            assignee_val = assignee.strip()
            if assignee_val.isdigit():
                where.append("t.assignee_id = ?")
                params.append(int(assignee_val))
            else:
                where.append("LOWER(u.username) = LOWER(?)")
                params.append(assignee_val)

        if q:
            pattern = f"%{_escape_like(q.strip())}%"
            where.append("(t.title LIKE ? ESCAPE '\\' OR t.description LIKE ? ESCAPE '\\')")
            params.extend([pattern, pattern])

        where_sql = " AND ".join(where)

        sort_map = {
            "position": "c.position {order}, t.position {order}, t.id {order}",
            "created_at": "t.created_at {order}, t.id {order}",
            "updated_at": "t.updated_at {order}, t.id {order}",
            "priority": f"{PRIORITY_ORDER_SQL} {{order}}, t.position ASC, t.id ASC",
            "due_date": "CASE WHEN t.due_date IS NULL THEN 1 ELSE 0 END ASC, t.due_date {order}, t.id ASC",
            "title": "LOWER(t.title) {order}, t.id ASC",
        }
        order_dir = "DESC" if order.lower() == "desc" else "ASC"
        sort_key = sort.lower()
        if sort_key not in sort_map:
            raise ValidationError(
                f"Campo de ordenação inválido: '{sort}'. Valores aceitos: {', '.join(sort_map)}."
            )
        order_sql = sort_map[sort_key].format(order=order_dir)

        offset = (page - 1) * per_page

        with self.db.read() as conn:
            total_row = conn.execute(
                f"""
                SELECT COUNT(*) AS total
                FROM tasks t
                JOIN columns c ON c.id = t.column_id
                LEFT JOIN users u ON u.id = t.assignee_id
                WHERE {where_sql}
                """,
                params,
            ).fetchone()
            total = int(total_row["total"]) if total_row else 0

            rows = conn.execute(
                f"""
                SELECT t.*, c.title AS column_title,
                       u.username AS assignee_username, u.display_name AS assignee_display_name
                FROM tasks t
                JOIN columns c ON c.id = t.column_id
                LEFT JOIN users u ON u.id = t.assignee_id
                WHERE {where_sql}
                ORDER BY {order_sql}
                LIMIT ? OFFSET ?
                """,
                [*params, per_page, offset],
            ).fetchall()

            tasks = [self._row_to_task(row) for row in rows]
            self._attach_tags(conn, tasks)

        return PaginatedResult(
            items=[t.to_dict() for t in tasks],
            total=total,
            page=page,
            per_page=per_page,
        )

    def list_all_for_board(self, board_id: int, owner_id: int) -> list[Task]:
        self.board_repo.get_owned(board_id, owner_id)
        with self.db.read() as conn:
            rows = conn.execute(
                """
                SELECT t.*, c.title AS column_title,
                       u.username AS assignee_username, u.display_name AS assignee_display_name
                FROM tasks t
                JOIN columns c ON c.id = t.column_id
                LEFT JOIN users u ON u.id = t.assignee_id
                WHERE t.board_id = ?
                ORDER BY c.position ASC, t.position ASC, t.id ASC
                """,
                (board_id,),
            ).fetchall()
            tasks = [self._row_to_task(row) for row in rows]
            self._attach_tags(conn, tasks)
        return tasks


@dataclass
class Repositories:
    users: UserRepository
    boards: BoardRepository
    columns: ColumnRepository
    tags: TagRepository
    tasks: TaskRepository

    @classmethod
    def from_db(cls, db: Database) -> "Repositories":
        users = UserRepository(db)
        boards = BoardRepository(db)
        columns = ColumnRepository(db, boards)
        tags = TagRepository(db)
        tasks = TaskRepository(db, boards, tags)
        return cls(users=users, boards=boards, columns=columns, tags=tags, tasks=tasks)
