# TaskFlow API

![Python](https://img.shields.io/badge/Python-3.13+-3776AB?logo=python&logoColor=white)
![Zero Dependencies](https://img.shields.io/badge/Depend%C3%AAncias-Zero%20(stdlib)-10b981)
![SQLite WAL](https://img.shields.io/badge/SQLite-WAL%20Mode-003B57?logo=sqlite&logoColor=white)
![Auth](https://img.shields.io/badge/Auth-PBKDF2%20%2B%20HMAC--SHA256-6366f1)
![License](https://img.shields.io/badge/Licen%C3%A7a-MIT-blue)

**TaskFlow API** é uma API REST completa para gerenciamento de quadros **Kanban** (usuários, boards, colunas, tarefas e tags), acompanhada de um **Dashboard Web interativo**, construída **100% com a biblioteca padrão do Python 3.13** — sem nenhuma dependência externa.

---

## Visão Geral

O projeto demonstra uma arquitetura backend limpa, segura e modular usando apenas módulos nativos do Python (`http.server`, `sqlite3`, `hashlib`, `hmac`, `secrets`, `json`, `csv`, `urllib`, `threading`, `unittest`). Ele oferece autenticação robusta baseada em PBKDF2 + tokens assinados HMAC-SHA256, migrações SQLite versionadas e idempotentes em modo WAL, roteador HTTP próprio com middlewares e rate limiting sliding-window em memória, filtros combinados, paginação, exportação JSON/CSV e uma interface Kanban em single-page HTML/CSS/JS servida diretamente em `/`.

---

## Arquitetura

```mermaid
flowchart LR
    Client["Cliente HTTP / Navegador"] --> Server["ThreadingHTTPServer (server.py)"]
    Server --> Router["Router HTTP (router.py)"]
    Router --> MW1["Middleware Rate Limiter (Sliding Window)"]
    MW1 --> MW2["Middleware Auth (HMAC-SHA256 Bearer)"]
    MW2 --> Handlers["Handlers REST (handlers.py)"]
    Handlers --> Static["Dashboard Kanban (static/index.html)"]
    Handlers --> AuthSvc["AuthService (PBKDF2 + HMAC)"]
    Handlers --> Repos["Modelos e Repositórios (models.py)"]
    Repos --> DB["Database Thread-Safe (db.py)"]
    DB --> SQLite[("SQLite (WAL + FK + schema_migrations)")]
```

---

## Funcionalidades

- **Zero dependências externas:** executa imediatamente com qualquer instalação padrão do Python 3.13+.
- **Autenticação e Segurança:**
  - Hash de senhas com `hashlib.pbkdf2_hmac` (SHA-256, salt aleatório de 16 bytes e comparação constante com `hmac.compare_digest`).
  - Tokens compactos assinados com **HMAC-SHA256**, incluindo `iat`, `exp` e `jti` com validação de expiração e assinatura.
  - Isolamento por proprietário (usuários só acessam e modificam seus próprios boards, colunas, tarefas e tags).
- **Banco SQLite Robusto:**
  - `PRAGMA journal_mode=WAL`, `PRAGMA foreign_keys=ON` e `PRAGMA busy_timeout=5000`.
  - Migrações automáticas versionadas e idempotentes registradas na tabela `schema_migrations`, com rollback atômico em caso de erro.
  - Deleção em cascata via chaves estrangeiras.
- **Roteador HTTP Próprio:**
  - Suporte a parâmetros de rota dinâmicos (ex: `/api/boards/{board_id}/tasks`).
  - Pipeline de middlewares, tratamento padronizado de erros JSON (`400`, `401`, `403`, `404`, `405`, `409`, `413`, `429`, `500`) e cabeçalhos CORS.
  - Rate limiting em memória por token Bearer ou IP, com cabeçalhos `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset` e `Retry-After` em respostas `429 Too Many Requests`.
- **CRUD Completo Kanban:** Boards, Colunas (com limite WIP e ordenação), Tarefas (prioridade, prazo, responsável, movimentação entre colunas) e Tags (criação explícita ou associação por ID/nome).
- **Filtros, Busca Textual e Paginação:** filtros por `column_id`, `status`, `priority`, `tag` (ID ou nome), `assignee` (ID ou username), busca textual `q` com escape seguro de caracteres `LIKE` (`%`, `_`, `\`), ordenação (`position`, `created_at`, `updated_at`, `priority`, `due_date`, `title`) e paginação (`page`, `per_page`, retornando `items`, `total`, `page`, `per_page`, `pages`).
- **Exportação:** download completo do board em **JSON** (com resumo estatístico) ou **CSV**, com `Content-Type` e `Content-Disposition` apropriados.
- **Dashboard Web Interativo:** servido em `/`, com login/registro, gestão de boards e tags, drag-and-drop e botões rápidos para mover cartões entre colunas, filtros ao vivo, exportação direta e visualizador de `/api/docs`.

---

## Endpoints da API

| Grupo | Método | Rota | Auth | Descrição |
| --- | --- | --- | :---: | --- |
| Web / Docs | `GET` | `/` | Não | Dashboard Web Kanban interativo |
| Web / Docs | `GET` | `/api/health` | Não | Status da API, uptime, modo WAL e migrações |
| Web / Docs | `GET` | `/api/docs` | Não | Documentação JSON estruturada de endpoints |
| Auth | `POST` | `/api/auth/register` | Não | Cadastro de usuário e emissão de token |
| Auth | `POST` | `/api/auth/login` | Não | Login por `username` ou `email` |
| Auth | `GET` | `/api/auth/me` | Sim | Perfil do usuário autenticado |
| Usuários | `GET` | `/api/users` | Sim | Lista pública (`id`, `username`, `display_name`) |
| Boards | `GET` | `/api/boards` | Sim | Lista boards do usuário |
| Boards | `POST` | `/api/boards` | Sim | Cria board (`default_columns` opcional) |
| Boards | `GET` | `/api/boards/{board_id}` | Sim | Detalhes do board (`?include=full` inclui colunas/tarefas) |
| Boards | `PATCH` | `/api/boards/{board_id}` | Sim | Atualiza título, descrição ou cor |
| Boards | `DELETE` | `/api/boards/{board_id}` | Sim | Remove board e filhos em cascata |
| Colunas | `GET` | `/api/boards/{board_id}/columns` | Sim | Lista colunas ordenadas por posição |
| Colunas | `POST` | `/api/boards/{board_id}/columns` | Sim | Cria nova coluna (`wip_limit`, `position`, `color`) |
| Colunas | `PATCH` | `/api/columns/{column_id}` | Sim | Atualiza coluna |
| Colunas | `DELETE` | `/api/columns/{column_id}` | Sim | Remove coluna e suas tarefas |
| Tarefas | `GET` | `/api/boards/{board_id}/tasks` | Sim | Lista tarefas com filtros, busca e paginação |
| Tarefas | `POST` | `/api/boards/{board_id}/tasks` | Sim | Cria tarefa com atribuição de tags |
| Tarefas | `GET` | `/api/tasks/{task_id}` | Sim | Detalhes completos da tarefa |
| Tarefas | `PATCH` | `/api/tasks/{task_id}` | Sim | Atualiza tarefa, move coluna e substitui tags |
| Tarefas | `DELETE` | `/api/tasks/{task_id}` | Sim | Exclui tarefa |
| Tags | `GET` | `/api/tags` | Sim | Lista tags do usuário com contagem |
| Tags | `POST` | `/api/tags` | Sim | Cria nova tag |
| Tags | `DELETE` | `/api/tags/{tag_id}` | Sim | Remove tag e associações |
| Exportação | `GET` | `/api/boards/{board_id}/export?format=json\|csv` | Sim | Exporta board em JSON ou CSV |

---

## Como Instalar e Executar

Nenhum pacote externo precisa ser instalado. Requer apenas **Python 3.13+**.

```bash
cd taskflow-api

# Executar servidor padrão em http://127.0.0.1:8000
PYTHONPATH=src python3 -m taskflow
```

### Opções de Linha de Comando e Variáveis de Ambiente

| Flag CLI | Variável de Ambiente | Padrão | Descrição |
| --- | --- | --- | --- |
| `--host` | `TASKFLOW_HOST` | `127.0.0.1` | Endereço de bind |
| `--port` | `TASKFLOW_PORT` | `8000` | Porta HTTP |
| `--db` | `TASKFLOW_DB` | `taskflow.db` | Caminho do arquivo SQLite |
| `--secret` | `TASKFLOW_SECRET` | aleatório | Chave secreta HMAC-SHA256 |
| `--rate-limit` | `TASKFLOW_RATE_LIMIT` | `120` | Requisições por janela |
| `--rate-limit-window` | `TASKFLOW_RATE_WINDOW` | `60` | Duração da janela (s) |
| `--token-ttl` | `TASKFLOW_TOKEN_TTL` | `86400` | Expiração do token (s) |
| `--quiet` | — | `false` | Silencia logs HTTP por requisição |

### Exemplo Rápido com `curl`

```bash
# 1. Registrar usuário e capturar token
TOKEN=$(curl -s -X POST http://127.0.0.1:8000/api/auth/register \
  -H "Content-Type: application/json" \
  -d '{"username":"carlos","email":"carlos@exemplo.com","password":"secret123","display_name":"Carlos"}' \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['token'])")

# 2. Criar board com colunas padrão
curl -s -X POST http://127.0.0.1:8000/api/boards \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"title":"Sprint 01","description":"Backlog inicial","default_columns":true}'

# 3. Exportar board 1 em CSV
curl -s -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:8000/api/boards/1/export?format=csv"
```

---

## Executando os Testes

A suíte utiliza `unittest` e levanta um servidor `ThreadingHTTPServer` real em porta efêmera (`127.0.0.1:0`) com bancos SQLite temporários:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

---

## Estrutura de Pastas

```text
taskflow-api/
├── .gitignore
├── LICENSE
├── pyproject.toml
├── README.md
├── src/
│   └── taskflow/
│       ├── __init__.py          # Versão e exportações públicas
│       ├── __main__.py          # CLI (python3 -m taskflow)
│       ├── auth.py              # PBKDF2-HMAC-SHA256 + tokens HMAC-SHA256
│       ├── db.py                # SQLite WAL, foreign keys e migrações versionadas
│       ├── handlers.py          # Handlers REST, middlewares e /api/docs
│       ├── models.py            # Dataclasses, validações e repositórios
│       ├── router.py            # Roteador HTTP, CORS e rate limiter em memória
│       ├── server.py            # ThreadingHTTPServer e factory create_server()
│       └── static/
│           └── index.html       # Dashboard Web Kanban interativo
└── tests/
    ├── __init__.py
    ├── helpers.py               # Base LiveServerTestCase (127.0.0.1:0)
    ├── test_api_crud.py         # Testes HTTP de CRUD, auth, isolamento e docs
    ├── test_auth.py             # Testes unitários PBKDF2 e tokens HMAC
    ├── test_db.py               # Testes de WAL, FK, migrações e rollback
    └── test_filters_export_ratelimit.py  # Filtros, busca, paginação, export e 429
```

---

## Licença

Distribuído sob a licença **MIT**. Consulte [LICENSE](LICENSE) para mais detalhes.
