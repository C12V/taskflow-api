"""Ponto de entrada CLI: ``PYTHONPATH=src python3 -m taskflow``."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys

from taskflow import __version__
from taskflow.server import create_server


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="taskflow",
        description="TaskFlow API — Servidor REST Kanban em Python puro (stdlib only).",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("TASKFLOW_HOST", "127.0.0.1"),
        help="Endereço de bind (padrão: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("TASKFLOW_PORT", "8000")),
        help="Porta HTTP (padrão: 8000)",
    )
    parser.add_argument(
        "--db",
        default=os.environ.get("TASKFLOW_DB", "taskflow.db"),
        help="Caminho do arquivo SQLite (padrão: taskflow.db)",
    )
    parser.add_argument(
        "--secret",
        default=os.environ.get("TASKFLOW_SECRET"),
        help="Chave secreta HMAC-SHA256 (se omitida, gera chave aleatória)",
    )
    parser.add_argument(
        "--rate-limit",
        type=int,
        default=int(os.environ.get("TASKFLOW_RATE_LIMIT", "120")),
        help="Máximo de requisições por janela (padrão: 120)",
    )
    parser.add_argument(
        "--rate-limit-window",
        type=int,
        default=int(os.environ.get("TASKFLOW_RATE_WINDOW", "60")),
        help="Janela de rate limiting em segundos (padrão: 60)",
    )
    parser.add_argument(
        "--token-ttl",
        type=int,
        default=int(os.environ.get("TASKFLOW_TOKEN_TTL", "86400")),
        help="Tempo de expiração do token em segundos (padrão: 86400)",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Desativa logs de acesso HTTP por requisição",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"taskflow-api {__version__}",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    server = create_server(
        host=args.host,
        port=args.port,
        db_path=args.db,
        secret_key=args.secret,
        token_ttl_seconds=args.token_ttl,
        rate_limit=args.rate_limit,
        rate_limit_window=args.rate_limit_window,
        quiet=args.quiet,
    )

    host, port = server.server_address[0], server.server_address[1]
    print(f"TaskFlow API v{__version__} rodando em http://{host}:{port}")
    print(f"  Dashboard Web : http://{host}:{port}/")
    print(f"  API Docs      : http://{host}:{port}/api/docs")
    print(f"  Health Check  : http://{host}:{port}/api/health")
    print(f"  SQLite DB     : {server.app_context.db.db_path} (WAL)")

    def _shutdown(signum, _frame):
        logging.getLogger("taskflow").info("Sinal %s recebido, encerrando servidor...", signum)
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _shutdown)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nEncerrando TaskFlow API...")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
