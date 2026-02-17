"""Database client module."""

from pg_guard_agent.db.client import PostgresClient
from pg_guard_agent.db.errors import (
    ConnectionFailed,
    NeedsRestart,
    NotEnabled,
    PermissionDenied,
    PostgresClientError,
)
from pg_guard_agent.db.ssl import build_ssl_context

__all__ = [
    "PostgresClient",
    "PostgresClientError",
    "ConnectionFailed",
    "PermissionDenied",
    "NeedsRestart",
    "NotEnabled",
    "build_ssl_context",
]
