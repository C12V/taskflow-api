"""Handlers REST completos, middlewares de auth/rate-limit e documentação da API."""

from __future__ import annotations

import csv
import io
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from taskflow import __version__
from taskflow.auth import (
    AuthError,
    AuthService,
    TokenExpiredError,
    extract_bearer_token,
)
from taskflow.db import Database, utc_now_iso
from taskflow.models import (
    AuthenticationError,
    NotFoundError,
    Repositories,
    User,
    ValidationError,
    optional_str,
    require_str,
    validate_color,
    validate_due_date,
    validate_email,
    validate_int,
    validate_password,
    validate_priority,
    validate_username,
)
from taskflow.router import (
    RateLimiter,
    Request,
    Response,
    Router,
    build_rate_limit_key,
    error_response,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"


@dataclass
class AppContext:
    """Dependências compartilhadas entre handlers e middlewares."""

    db: Database
    auth: AuthService
    rate_limiter: RateLimiter
    repos: Repositories
    started_at: float
    static_dir: Path = STATIC_DIR


def _parse_path_int(request: Request, name: str) -> int:
    raw = request.params.get(name, "")
    if not raw.isdigit():
        raise ValidationError(f"Parâmetro de rota '{name}' deve ser um inteiro positivo.")
    value = int(raw)
    if value < 1:
        raise ValidationError(f"Parâmetro de rota '{name}' deve ser >= 1.")
    return value


def _current_user(request: Request) -> User:
    user = request.context.get("user")
    if not isinstance(user, User):
        raise AuthenticationError("Autenticação necessária.")
    return user


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", value.lower()).strip("-")
    return slug[:48] or "board"


def _build_docs_payload() -> dict[str, Any]:
    return {
        "name": "TaskFlow API",
        "version": __version__,
        "description": (
            "API REST Kanban completa construída exclusivamente com a biblioteca padrão do Python 3.13."
        ),
        "authentication": {
            "type": "Bearer Token (HMAC-SHA256)",
            "header": "Authorization: Bearer <token>",
            "obtain_via": ["POST /api/auth/register", "POST /api/auth/login"],
        },
        "rate_limiting": {
            "headers": [
                "X-RateLimit-Limit",
                "X-RateLimit-Remaining",
                "X-RateLimit-Reset",
            ],
            "exceeded_status": 429,
        },
        "endpoints": [
            {
                "group": "Saúde & Documentação",
                "method": "GET",
                "path": "/",
                "auth": False,
                "description": "Dashboard Web Kanban interativo.",
            },
            {
                "group": "Saúde & Documentação",
                "method": "GET",
                "path": "/api/health",
                "auth": False,
                "description": "Status da aplicação, uptime, modo WAL e migrações aplicadas.",
            },
            {
                "group": "Saúde & Documentação",
                "method": "GET",
                "path": "/api/docs",
                "auth": False,
                "description": "Especificação JSON estruturada de todos os endpoints.",
            },
            {
                "group": "Autenticação",
                "method": "POST",
                "path": "/api/auth/register",
                "auth": False,
                "description": "Registra novo usuário e retorna token Bearer.",
                "body": {"username": "str", "email": "str", "password": "str", "display_name": "str?"},
            },
            {
                "group": "Autenticação",
                "method": "POST",
                "path": "/api/auth/login",
                "auth": False,
                "description": "Autentica com username/email e senha, retornando token Bearer.",
                "body": {"username": "str (ou email/identifier)", "password": "str"},
            },
            {
                "group": "Autenticação",
                "method": "GET",
                "path": "/api/auth/me",
                "auth": True,
                "description": "Retorna dados do usuário autenticado.",
            },
            {
                "group": "Usuários",
                "method": "GET",
                "path": "/api/users",
                "auth": True,
                "description": "Lista usuários públicos para atribuição de tarefas.",
            },
            {
                "group": "Boards",
                "method": "GET",
                "path": "/api/boards",
                "auth": True,
                "description": "Lista os boards do usuário autenticado.",
            },
            {
                "group": "Boards",
                "method": "POST",
                "path": "/api/boards",
                "auth": True,
                "description": "Cria um novo board.",
                "body": {
                    "title": "str",
                    "description": "str?",
                    "color": "#RRGGBB?",
                    "default_columns": "bool?",
                },
            },
            {
                "group": "Boards",
                "method": "GET",
                "path": "/api/boards/{board_id}",
                "auth": True,
                "description": "Retorna detalhes do board (use ?include=full para colunas e tarefas).",
            },
            {
                "group": "Boards",
                "method": "PATCH",
                "path": "/api/boards/{board_id}",
                "auth": True,
                "description": "Atualiza título, descrição ou cor de um board.",
            },
            {
                "group": "Boards",
                "method": "DELETE",
                "path": "/api/boards/{board_id}",
                "auth": True,
                "description": "Remove um board e suas colunas/tarefas em cascata.",
            },
            {
                "group": "Colunas",
                "method": "GET",
                "path": "/api/boards/{board_id}/columns",
                "auth": True,
                "description": "Lista as colunas do board ordenadas por posição.",
            },
            {
                "group": "Colunas",
                "method": "POST",
                "path": "/api/boards/{board_id}/columns",
                "auth": True,
                "description": "Cria uma nova coluna no board.",
                "body": {"title": "str", "position": "int?", "wip_limit": "int?", "color": "#RRGGBB?"},
            },
            {
                "group": "Colunas",
                "method": "PATCH",
                "path": "/api/columns/{column_id}",
                "auth": True,
                "description": "Atualiza título, posição, limite WIP ou cor de uma coluna.",
            },
            {
                "group": "Colunas",
                "method": "DELETE",
                "path": "/api/columns/{column_id}",
                "auth": True,
                "description": "Remove uma coluna e as tarefas associadas a ela.",
            },
            {
                "group": "Tarefas",
                "method": "GET",
                "path": "/api/boards/{board_id}/tasks",
                "auth": True,
                "description": "Lista tarefas com filtros, busca textual e paginação.",
                "query_params": {
                    "column_id": "int",
                    "status": "str (nome da coluna)",
                    "priority": "low | medium | high | critical",
                    "tag": "id ou nome da tag",
                    "assignee": "id ou username do responsável",
                    "q": "busca textual em título e descrição",
                    "sort": "position | created_at | updated_at | priority | due_date | title",
                    "order": "asc | desc",
                    "page": "int (padrão 1)",
                    "per_page": "int (padrão 20, máx 100)",
                },
            },
            {
                "group": "Tarefas",
                "method": "POST",
                "path": "/api/boards/{board_id}/tasks",
                "auth": True,
                "description": "Cria uma nova tarefa no board.",
                "body": {
                    "title": "str",
                    "column_id": "int",
                    "description": "str?",
                    "priority": "low|medium|high|critical?",
                    "position": "int?",
                    "assignee_id": "int?",
                    "due_date": "YYYY-MM-DD?",
                    "tags": "[int|str]?",
                },
            },
            {
                "group": "Tarefas",
                "method": "GET",
                "path": "/api/tasks/{task_id}",
                "auth": True,
                "description": "Obtém detalhes completos de uma tarefa.",
            },
            {
                "group": "Tarefas",
                "method": "PATCH",
                "path": "/api/tasks/{task_id}",
                "auth": True,
                "description": "Atualiza dados da tarefa, move entre colunas ou substitui tags.",
            },
            {
                "group": "Tarefas",
                "method": "DELETE",
                "path": "/api/tasks/{task_id}",
                "auth": True,
                "description": "Exclui uma tarefa.",
            },
            {
                "group": "Tags",
                "method": "GET",
                "path": "/api/tags",
                "auth": True,
                "description": "Lista as tags do usuário com contagem de tarefas.",
            },
            {
                "group": "Tags",
                "method": "POST",
                "path": "/api/tags",
                "auth": True,
                "description": "Cria uma nova tag.",
                "body": {"name": "str", "color": "#RRGGBB?"},
            },
            {
                "group": "Tags",
                "method": "DELETE",
                "path": "/api/tags/{tag_id}",
                "auth": True,
                "description": "Remove uma tag e suas associações.",
            },
            {
                "group": "Exportação",
                "method": "GET",
                "path": "/api/boards/{board_id}/export",
                "auth": True,
                "description": "Exporta o board em JSON ou CSV.",
                "query_params": {"format": "json | csv"},
            },
        ],
    }


def _make_rate_limit_middleware(ctx: AppContext):
    def middleware(request: Request, next_handler):
        route = request.context.get("route")
        if request.method.upper() == "OPTIONS" or (route is not None and route.rate_limit_exempt):
            return next_handler(request)

        key = build_rate_limit_key(request)
        status = ctx.rate_limiter.check(key)
        rl_headers = {
            "X-RateLimit-Limit": str(status.limit),
            "X-RateLimit-Remaining": str(status.remaining),
            "X-RateLimit-Reset": str(status.reset_at),
        }

        if not status.allowed:
            rl_headers["Retry-After"] = str(status.retry_after)
            return error_response(
                429,
                "rate_limit_exceeded",
                "Limite de requisições excedido. Tente novamente em instantes.",
                headers=rl_headers,
            )

        response = next_handler(request)
        for header_name, header_val in rl_headers.items():
            response.headers[header_name] = header_val
        return response

    return middleware


def _make_auth_middleware(ctx: AppContext):
    def middleware(request: Request, next_handler):
        route = request.context.get("route")
        if route is None or not route.auth_required or request.method.upper() == "OPTIONS":
            return next_handler(request)

        token = extract_bearer_token(request.get_header("authorization"))
        if not token:
            raise AuthenticationError("Token Bearer ausente no cabeçalho Authorization.")

        try:
            payload = ctx.auth.verify_token(token)
        except TokenExpiredError as exc:
            raise AuthenticationError("Token expirado. Faça login novamente.") from exc
        except AuthError as exc:
            raise AuthenticationError("Token inválido.") from exc

        user = ctx.repos.users.get_by_id(payload.user_id)
        if not user:
            raise AuthenticationError("Usuário associado ao token não existe mais.")

        request.context["user"] = user
        request.context["token_payload"] = payload
        return next_handler(request)

    return middleware


def build_router(ctx: AppContext) -> Router:
    """Registra middlewares e todas as rotas da TaskFlow API."""
    router = Router()
    router.use(_make_rate_limit_middleware(ctx))
    router.use(_make_auth_middleware(ctx))

    # --- Dashboard Web, Saúde e Documentação ---

    def serve_dashboard(_request: Request) -> Response:
        index_path = ctx.static_dir / "index.html"
        if not index_path.exists():
            raise NotFoundError("Arquivo static/index.html não encontrado.")
        return Response.html(index_path.read_text(encoding="utf-8"))

    def health(_request: Request) -> Response:
        db_health = ctx.db.health_check()
        uptime = round(max(0.0, time.monotonic() - ctx.started_at), 2)
        return Response.json(
            {
                "status": "ok",
                "version": __version__,
                "uptime_seconds": uptime,
                "timestamp": utc_now_iso(),
                "database": db_health,
            }
        )

    def docs(_request: Request) -> Response:
        return Response.json(_build_docs_payload())

    router.get("/", serve_dashboard, rate_limit_exempt=True)
    router.get("/api/health", health)
    router.get("/api/docs", docs)

    # --- Autenticação ---

    def auth_register(request: Request) -> Response:
        data = request.json()
        username = validate_username(data.get("username"))
        email = validate_email(data.get("email"))
        password = validate_password(data.get("password"))
        display_name = optional_str(data.get("display_name"), "display_name", max_len=80) or username

        password_hash = ctx.auth.hash_password(password)
        user = ctx.repos.users.create(
            username=username,
            email=email,
            password_hash=password_hash,
            display_name=display_name,
        )
        token = ctx.auth.create_token(user.id, user.username)
        return Response.json(
            {
                "user": user.to_dict(),
                "token": token,
                "token_type": "Bearer",
                "expires_in": ctx.auth.token_ttl_seconds,
            },
            status=201,
        )

    def auth_login(request: Request) -> Response:
        data = request.json()
        identifier = data.get("identifier") or data.get("username") or data.get("email")
        if not isinstance(identifier, str) or not identifier.strip():
            raise ValidationError("Informe 'username' ou 'email'.")
        password = data.get("password")
        if not isinstance(password, str) or not password:
            raise ValidationError("O campo 'password' é obrigatório.")

        result = ctx.repos.users.get_auth_by_identifier(identifier.strip())
        if not result:
            raise AuthenticationError("Credenciais inválidas.")

        user, stored_hash = result
        if not ctx.auth.verify_password(password, stored_hash):
            raise AuthenticationError("Credenciais inválidas.")

        token = ctx.auth.create_token(user.id, user.username)
        return Response.json(
            {
                "user": user.to_dict(),
                "token": token,
                "token_type": "Bearer",
                "expires_in": ctx.auth.token_ttl_seconds,
            }
        )

    def auth_me(request: Request) -> Response:
        user = _current_user(request)
        return Response.json({"user": user.to_dict()})

    def list_users(_request: Request) -> Response:
        return Response.json({"items": ctx.repos.users.list_public()})

    router.post("/api/auth/register", auth_register)
    router.post("/api/auth/login", auth_login)
    router.get("/api/auth/me", auth_me, auth_required=True)
    router.get("/api/users", list_users, auth_required=True)

    # --- Boards ---

    def list_boards(request: Request) -> Response:
        user = _current_user(request)
        boards = ctx.repos.boards.list_by_owner(user.id)
        return Response.json({"items": [b.to_dict() for b in boards]})

    def create_board(request: Request) -> Response:
        user = _current_user(request)
        data = request.json()
        title = require_str(data.get("title"), "title", min_len=1, max_len=120)
        description = optional_str(data.get("description"), "description", max_len=1000)
        color = validate_color(data.get("color"), default="#4f46e5")
        default_columns = bool(data.get("default_columns", False))

        board = ctx.repos.boards.create(
            owner_id=user.id,
            title=title,
            description=description,
            color=color,
            default_columns=default_columns,
        )
        return Response.json(board.to_dict(), status=201)

    def get_board(request: Request) -> Response:
        user = _current_user(request)
        board_id = _parse_path_int(request, "board_id")
        board = ctx.repos.boards.get_owned(board_id, user.id)
        payload = board.to_dict()
        if request.query_param("include") == "full":
            columns = ctx.repos.columns.list_by_board(board_id, user.id)
            tasks = ctx.repos.tasks.list_all_for_board(board_id, user.id)
            payload["columns"] = [c.to_dict() for c in columns]
            payload["tasks"] = [t.to_dict() for t in tasks]
        return Response.json(payload)

    def update_board(request: Request) -> Response:
        user = _current_user(request)
        board_id = _parse_path_int(request, "board_id")
        data = request.json()
        title = require_str(data["title"], "title", min_len=1, max_len=120) if "title" in data else None
        description = (
            optional_str(data["description"], "description", max_len=1000)
            if "description" in data
            else None
        )
        color = validate_color(data["color"]) if "color" in data else None
        board = ctx.repos.boards.update(
            board_id,
            user.id,
            title=title,
            description=description,
            color=color,
        )
        return Response.json(board.to_dict())

    def delete_board(request: Request) -> Response:
        user = _current_user(request)
        board_id = _parse_path_int(request, "board_id")
        ctx.repos.boards.delete(board_id, user.id)
        return Response.json({"deleted": True, "id": board_id})

    router.get("/api/boards", list_boards, auth_required=True)
    router.post("/api/boards", create_board, auth_required=True)
    router.get("/api/boards/{board_id}", get_board, auth_required=True)
    router.patch("/api/boards/{board_id}", update_board, auth_required=True)
    router.delete("/api/boards/{board_id}", delete_board, auth_required=True)

    # --- Colunas ---

    def list_columns(request: Request) -> Response:
        user = _current_user(request)
        board_id = _parse_path_int(request, "board_id")
        columns = ctx.repos.columns.list_by_board(board_id, user.id)
        return Response.json({"items": [c.to_dict() for c in columns]})

    def create_column(request: Request) -> Response:
        user = _current_user(request)
        board_id = _parse_path_int(request, "board_id")
        data = request.json()
        title = require_str(data.get("title"), "title", min_len=1, max_len=80)
        position = (
            validate_int(data.get("position"), "position", min_value=0, allow_none=True)
            if "position" in data
            else None
        )
        wip_limit = (
            validate_int(data.get("wip_limit"), "wip_limit", min_value=1, allow_none=True)
            if "wip_limit" in data
            else None
        )
        color = validate_color(data.get("color"), default="#64748b")

        column = ctx.repos.columns.create(
            board_id=board_id,
            owner_id=user.id,
            title=title,
            position=position,
            wip_limit=wip_limit,
            color=color,
        )
        return Response.json(column.to_dict(), status=201)

    def update_column(request: Request) -> Response:
        user = _current_user(request)
        column_id = _parse_path_int(request, "column_id")
        data = request.json()
        fields: dict[str, Any] = {}
        if "title" in data:
            fields["title"] = require_str(data["title"], "title", min_len=1, max_len=80)
        if "position" in data:
            fields["position"] = validate_int(data["position"], "position", min_value=0)
        if "wip_limit" in data:
            fields["wip_limit"] = validate_int(
                data["wip_limit"], "wip_limit", min_value=1, allow_none=True
            )
        if "color" in data:
            fields["color"] = validate_color(data["color"], default="#64748b")

        column = ctx.repos.columns.update(column_id, user.id, fields=fields)
        return Response.json(column.to_dict())

    def delete_column(request: Request) -> Response:
        user = _current_user(request)
        column_id = _parse_path_int(request, "column_id")
        ctx.repos.columns.delete(column_id, user.id)
        return Response.json({"deleted": True, "id": column_id})

    router.get("/api/boards/{board_id}/columns", list_columns, auth_required=True)
    router.post("/api/boards/{board_id}/columns", create_column, auth_required=True)
    router.patch("/api/columns/{column_id}", update_column, auth_required=True)
    router.delete("/api/columns/{column_id}", delete_column, auth_required=True)

    # --- Tarefas ---

    def list_tasks(request: Request) -> Response:
        user = _current_user(request)
        board_id = _parse_path_int(request, "board_id")

        raw_col_id = request.query_param("column_id")
        column_id = (
            validate_int(raw_col_id, "column_id", min_value=1) if raw_col_id is not None else None
        )
        raw_page = request.query_param("page", "1")
        raw_per_page = request.query_param("per_page", "20")
        page = validate_int(raw_page, "page", min_value=1) or 1
        per_page = validate_int(raw_per_page, "per_page", min_value=1, max_value=100) or 20

        result = ctx.repos.tasks.list_by_board(
            board_id,
            user.id,
            column_id=column_id,
            status=request.query_param("status"),
            priority=request.query_param("priority"),
            tag=request.query_param("tag"),
            assignee=request.query_param("assignee"),
            q=request.query_param("q"),
            sort=request.query_param("sort", "position") or "position",
            order=request.query_param("order", "asc") or "asc",
            page=page,
            per_page=per_page,
        )
        return Response.json(result.to_dict())

    def create_task(request: Request) -> Response:
        user = _current_user(request)
        board_id = _parse_path_int(request, "board_id")
        data = request.json()

        title = require_str(data.get("title"), "title", min_len=1, max_len=200)
        column_id = validate_int(data.get("column_id"), "column_id", min_value=1)
        assert column_id is not None
        description = optional_str(data.get("description"), "description", max_len=5000)
        priority = validate_priority(data.get("priority"), default="medium")
        position = (
            validate_int(data.get("position"), "position", min_value=0, allow_none=True)
            if "position" in data
            else None
        )
        assignee_id = (
            validate_int(data.get("assignee_id"), "assignee_id", min_value=1, allow_none=True)
            if "assignee_id" in data
            else None
        )
        due_date = validate_due_date(data.get("due_date")) if "due_date" in data else None

        task = ctx.repos.tasks.create(
            board_id=board_id,
            owner_id=user.id,
            column_id=column_id,
            title=title,
            description=description,
            priority=priority,
            position=position,
            assignee_id=assignee_id,
            due_date=due_date,
            raw_tags=data.get("tags"),
        )
        return Response.json(task.to_dict(), status=201)

    def get_task(request: Request) -> Response:
        user = _current_user(request)
        task_id = _parse_path_int(request, "task_id")
        task = ctx.repos.tasks.get_owned(task_id, user.id)
        return Response.json(task.to_dict())

    def update_task(request: Request) -> Response:
        user = _current_user(request)
        task_id = _parse_path_int(request, "task_id")
        data = request.json()
        fields: dict[str, Any] = {}

        if "title" in data:
            fields["title"] = require_str(data["title"], "title", min_len=1, max_len=200)
        if "description" in data:
            fields["description"] = optional_str(data["description"], "description", max_len=5000)
        if "column_id" in data:
            fields["column_id"] = validate_int(data["column_id"], "column_id", min_value=1)
        if "priority" in data:
            fields["priority"] = validate_priority(data["priority"])
        if "position" in data:
            fields["position"] = validate_int(data["position"], "position", min_value=0)
        if "assignee_id" in data:
            fields["assignee_id"] = validate_int(
                data["assignee_id"], "assignee_id", min_value=1, allow_none=True
            )
        if "due_date" in data:
            fields["due_date"] = validate_due_date(data["due_date"])

        task = ctx.repos.tasks.update(
            task_id,
            user.id,
            fields=fields,
            has_tags="tags" in data,
            raw_tags=data.get("tags"),
        )
        return Response.json(task.to_dict())

    def delete_task(request: Request) -> Response:
        user = _current_user(request)
        task_id = _parse_path_int(request, "task_id")
        ctx.repos.tasks.delete(task_id, user.id)
        return Response.json({"deleted": True, "id": task_id})

    router.get("/api/boards/{board_id}/tasks", list_tasks, auth_required=True)
    router.post("/api/boards/{board_id}/tasks", create_task, auth_required=True)
    router.get("/api/tasks/{task_id}", get_task, auth_required=True)
    router.patch("/api/tasks/{task_id}", update_task, auth_required=True)
    router.delete("/api/tasks/{task_id}", delete_task, auth_required=True)

    # --- Tags ---

    def list_tags(request: Request) -> Response:
        user = _current_user(request)
        tags = ctx.repos.tags.list_by_owner(user.id)
        return Response.json({"items": [t.to_dict() for t in tags]})

    def create_tag(request: Request) -> Response:
        user = _current_user(request)
        data = request.json()
        name = require_str(data.get("name"), "name", min_len=1, max_len=40)
        color = validate_color(data.get("color"), default="#0ea5e9")
        tag = ctx.repos.tags.create(owner_id=user.id, name=name, color=color)
        return Response.json(tag.to_dict(), status=201)

    def delete_tag(request: Request) -> Response:
        user = _current_user(request)
        tag_id = _parse_path_int(request, "tag_id")
        ctx.repos.tags.delete(tag_id, user.id)
        return Response.json({"deleted": True, "id": tag_id})

    router.get("/api/tags", list_tags, auth_required=True)
    router.post("/api/tags", create_tag, auth_required=True)
    router.delete("/api/tags/{tag_id}", delete_tag, auth_required=True)

    # --- Exportação JSON / CSV ---

    def export_board(request: Request) -> Response:
        user = _current_user(request)
        board_id = _parse_path_int(request, "board_id")
        export_format = (request.query_param("format", "json") or "json").strip().lower()
        if export_format not in ("json", "csv"):
            raise ValidationError("Formato de exportação inválido. Use 'json' ou 'csv'.")

        board = ctx.repos.boards.get_owned(board_id, user.id)
        columns = ctx.repos.columns.list_by_board(board_id, user.id)
        tasks = ctx.repos.tasks.list_all_for_board(board_id, user.id)
        slug = _slugify(board.title)

        if export_format == "json":
            priority_counts: dict[str, int] = {"low": 0, "medium": 0, "high": 0, "critical": 0}
            for task in tasks:
                priority_counts[task.priority] = priority_counts.get(task.priority, 0) + 1
            payload = {
                "exported_at": utc_now_iso(),
                "board": board.to_dict(),
                "summary": {
                    "columns_count": len(columns),
                    "tasks_count": len(tasks),
                    "by_priority": priority_counts,
                },
                "columns": [c.to_dict() for c in columns],
                "tasks": [t.to_dict() for t in tasks],
            }
            filename = f"board-{board.id}-{slug}.json"
            return Response.json(
                payload,
                headers={"Content-Disposition": f'attachment; filename="{filename}"'},
            )

        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(
            [
                "id",
                "title",
                "description",
                "column",
                "priority",
                "position",
                "assignee",
                "due_date",
                "tags",
                "created_at",
                "updated_at",
            ]
        )
        for task in tasks:
            writer.writerow(
                [
                    task.id,
                    task.title,
                    task.description,
                    task.column_title,
                    task.priority,
                    task.position,
                    task.assignee_username or "",
                    task.due_date or "",
                    ",".join(t.name for t in task.tags),
                    task.created_at,
                    task.updated_at,
                ]
            )
        filename = f"board-{board.id}-{slug}.csv"
        return Response.csv(buffer.getvalue(), filename=filename)

    router.get("/api/boards/{board_id}/export", export_board, auth_required=True)

    return router
