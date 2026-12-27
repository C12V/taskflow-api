"""TaskFlow API — API REST Kanban em Python puro (stdlib only)."""

from __future__ import annotations

__version__ = "1.0.0"
__all__ = ["__version__", "create_server"]


def create_server(*args, **kwargs):
    """Importa e delega para ``taskflow.server.create_server``."""
    from taskflow.server import create_server as _create_server

    return _create_server(*args, **kwargs)
