"""PostgreSQL client with connection pooling.

Provides a secure async client for connecting to monitored PostgreSQL instances
using asyncpg with connection pooling and proper exception handling.
"""

import logging
import re
from typing import Any

import asyncpg
from asyncpg import Pool
from asyncpg.exceptions import (
    ConnectionDoesNotExistError,
    InsufficientPrivilegeError,
    InvalidAuthorizationSpecificationError,
    InvalidCatalogNameError,
    InvalidPasswordError,
    PostgresConnectionError,
    PostgresError,
    UndefinedFunctionError,
    UndefinedTableError,
)

from pg_guard_agent.db.errors import (
    ConnectionFailed,
    NeedsRestart,
    NotEnabled,
    PermissionDenied,
    PostgresClientError,
)
from pg_guard_agent.db.ssl import build_ssl_context

logger = logging.getLogger(__name__)

# Patterns for identifying credential-related strings in error messages
_CREDENTIAL_PATTERNS = [
    re.compile(r'password\s*[=:]\s*["\']?[^"\';\s]+', re.IGNORECASE),
    re.compile(r'user(name)?\s*[=:]\s*["\']?[^"\';\s]+', re.IGNORECASE),
    re.compile(r"postgresql://[^@]+@", re.IGNORECASE),  # Connection strings
]


def _sanitize_error_message(message: str) -> str:
    """Remove any credential-like patterns from error messages.

    This is a defense-in-depth measure to prevent accidental credential leakage
    in error messages that might be logged or returned to clients.
    """
    sanitized = message
    for pattern in _CREDENTIAL_PATTERNS:
        sanitized = pattern.sub("[REDACTED]", sanitized)
    return sanitized


def _safe_host_port(host: str, port: int) -> str:
    """Return a safe host:port string for logging (no credentials)."""
    return f"{host}:{port}"


class PostgresClient:
    """Async PostgreSQL client for database instances.

    Uses asyncpg with connection pooling for efficient connection management.
    All operations are designed to never expose credentials in logs or errors.

    Example:
        client = PostgresClient(
            host="db.example.com",
            port=5432,
            dbname="mydb",
            username="readonly",
            password="secret",
            sslmode="require",
        )
        await client.connect()
        try:
            rows = await client.fetch("SELECT * FROM pg_stat_activity")
        finally:
            await client.close()
    """

    def __init__(
        self,
        *,
        host: str,
        port: int = 5432,
        dbname: str,
        username: str,
        password: str,
        sslmode: str = "require",
        connect_timeout: float = 10.0,
        statement_timeout: int = 30000,  # milliseconds
        application_name: str = "pg-guard-agent",
        min_pool_size: int = 1,
        max_pool_size: int = 5,
        ca_cert_path: str | None = None,
    ) -> None:
        """Initialize the PostgreSQL client.

        Args:
            host: PostgreSQL server hostname or IP address.
            port: PostgreSQL server port (default: 5432).
            dbname: Database name to connect to.
            username: Database username.
            password: Database password.
            sslmode: SSL mode - disable/require/verify-ca/verify-full.
            connect_timeout: Connection timeout in seconds (default: 10).
            statement_timeout: Statement timeout in milliseconds (default: 30000).
            application_name: Application name for pg_stat_activity.
            min_pool_size: Minimum number of connections in pool (default: 1).
            max_pool_size: Maximum number of connections in pool (default: 5).
            ca_cert_path: Path to CA certificate for SSL verification.
        """
        self._host = host
        self._port = port
        self._dbname = dbname
        self._username = username
        self._password = password  # Never log this!
        self._sslmode = sslmode
        self._connect_timeout = connect_timeout
        self._statement_timeout = statement_timeout
        self._application_name = application_name
        self._min_pool_size = min_pool_size
        self._max_pool_size = max_pool_size
        self._ca_cert_path = ca_cert_path

        self._pool: Pool | None = None

    @property
    def host(self) -> str:
        """Return the host this client connects to."""
        return self._host

    @property
    def port(self) -> int:
        """Return the port this client connects to."""
        return self._port

    @property
    def dbname(self) -> str:
        """Return the database name."""
        return self._dbname

    def _safe_identifier(self) -> str:
        """Return a safe identifier for logging (no credentials)."""
        return f"{self._username}@{self._host}:{self._port}/{self._dbname}"

    async def connect(self) -> None:
        """Establish connection pool to the PostgreSQL instance.

        Raises:
            ConnectionFailed: If connection cannot be established.
        """
        if self._pool is not None:
            return

        try:
            ssl_context = build_ssl_context(self._sslmode, self._ca_cert_path)

            logger.debug(
                "Creating connection pool to %s:%d/%s (sslmode=%s)",
                self._host,
                self._port,
                self._dbname,
                self._sslmode,
            )

            self._pool = await asyncpg.create_pool(
                host=self._host,
                port=self._port,
                database=self._dbname,
                user=self._username,
                password=self._password,
                ssl=ssl_context,
                timeout=self._connect_timeout,
                command_timeout=self._statement_timeout / 1000.0,
                min_size=self._min_pool_size,
                max_size=self._max_pool_size,
                server_settings={
                    "application_name": self._application_name,
                    "statement_timeout": str(self._statement_timeout),
                },
            )

            logger.info(
                "Connection pool created for %s:%d/%s",
                self._host,
                self._port,
                self._dbname,
            )

        except Exception as e:
            raise self._map_connection_exception(e) from e

    def _map_connection_exception(self, exc: Exception) -> PostgresClientError:
        """Map asyncpg connection exceptions to our custom exceptions.

        Never exposes credentials in error messages.
        """
        safe_host = _safe_host_port(self._host, self._port)
        safe_msg = _sanitize_error_message(str(exc))

        if isinstance(
            exc, (InvalidPasswordError, InvalidAuthorizationSpecificationError)
        ):
            return ConnectionFailed(
                message=f"Authentication failed for {safe_host}",
                original_error=exc,
                host=self._host,
                port=self._port,
                reason="authentication_failed",
            )

        if isinstance(exc, InvalidCatalogNameError):
            return ConnectionFailed(
                message=f"Database does not exist on {safe_host}",
                original_error=exc,
                host=self._host,
                port=self._port,
                reason="database_not_found",
            )

        if isinstance(exc, PostgresConnectionError):
            return ConnectionFailed(
                message=f"Cannot connect to {safe_host}: {safe_msg}",
                original_error=exc,
                host=self._host,
                port=self._port,
                reason="connection_error",
            )

        if isinstance(exc, OSError):
            # Network-level errors (connection refused, timeout, etc.)
            return ConnectionFailed(
                message=f"Network error connecting to {safe_host}",
                original_error=exc,
                host=self._host,
                port=self._port,
                reason="network_error",
            )

        if isinstance(exc, TimeoutError):
            return ConnectionFailed(
                message=f"Connection timeout to {safe_host}",
                original_error=exc,
                host=self._host,
                port=self._port,
                reason="timeout",
            )

        if isinstance(exc, ValueError) and "ssl" in str(exc).lower():
            return ConnectionFailed(
                message=f"SSL configuration error for {safe_host}: {safe_msg}",
                original_error=exc,
                host=self._host,
                port=self._port,
                reason="ssl_error",
            )

        # Generic fallback
        return ConnectionFailed(
            message=f"Failed to connect to {safe_host}",
            original_error=exc,
            host=self._host,
            port=self._port,
            reason="unknown",
        )

    def _map_query_exception(
        self, exc: Exception, query: str | None = None
    ) -> PostgresClientError:
        """Map asyncpg query exceptions to our custom exceptions.

        Never exposes credentials or sensitive query parameters.
        """
        safe_msg = _sanitize_error_message(str(exc))

        if isinstance(exc, InsufficientPrivilegeError):
            return PermissionDenied(
                message=f"Permission denied: {safe_msg}",
                original_error=exc,
            )

        if isinstance(exc, UndefinedTableError):
            # Check if this is pg_stat_statements related
            if query and "pg_stat_statements" in query.lower():
                return NotEnabled(
                    message="pg_stat_statements extension is not installed",
                    original_error=exc,
                    feature="pg_stat_statements",
                    enable_hint="Run 'CREATE EXTENSION pg_stat_statements' as superuser",
                )
            return NotEnabled(
                message=f"Required table does not exist: {safe_msg}",
                original_error=exc,
            )

        if isinstance(exc, UndefinedFunctionError):
            return NotEnabled(
                message=f"Required function is not available: {safe_msg}",
                original_error=exc,
            )

        if isinstance(exc, ConnectionDoesNotExistError):
            return ConnectionFailed(
                message="Connection was closed unexpectedly",
                original_error=exc,
                host=self._host,
                port=self._port,
                reason="connection_closed",
            )

        if isinstance(exc, PostgresError):
            error_msg = safe_msg.lower()

            # Check for shared_preload_libraries requirement
            if "shared_preload_libraries" in error_msg:
                return NeedsRestart(
                    message="Extension requires PostgreSQL restart",
                    original_error=exc,
                    config_param="shared_preload_libraries",
                )

            return PostgresClientError(
                message=f"Database error: {safe_msg}",
                original_error=exc,
            )

        # Re-raise connection-related exceptions through connection mapper
        if isinstance(exc, (OSError, TimeoutError, PostgresConnectionError)):
            return self._map_connection_exception(exc)

        return PostgresClientError(
            message=f"Unexpected error: {safe_msg}",
            original_error=exc,
        )

    async def _ensure_pool(self) -> Pool:
        """Ensure connection pool exists, creating if necessary."""
        if self._pool is None:
            await self.connect()
        assert self._pool is not None
        return self._pool

    async def test_connection(self) -> bool:
        """Test if connection to the PostgreSQL instance works.

        Returns:
            True if connection is successful.

        Raises:
            ConnectionFailed: If connection fails.
            PermissionDenied: If authentication succeeds but permission is denied.
        """
        try:
            pool = await self._ensure_pool()
            async with pool.acquire() as conn:
                result = await conn.fetchval("SELECT 1")
                if result != 1:
                    raise ConnectionFailed(
                        message="Unexpected response from test query",
                        host=self._host,
                        port=self._port,
                        reason="invalid_response",
                    )

            logger.debug(
                "Connection test successful for %s:%d",
                self._host,
                self._port,
            )
            return True

        except PostgresClientError:
            raise
        except Exception as e:
            raise self._map_connection_exception(e) from e

    async def execute(
        self,
        query: str,
        *args: Any,
        timeout: float | None = None,
    ) -> str:
        """Execute a query without returning results.

        Args:
            query: SQL query to execute.
            *args: Query parameters (positional).
            timeout: Optional query timeout in seconds.

        Returns:
            Status string from the query execution.

        Raises:
            ConnectionFailed: If connection is lost.
            PermissionDenied: If user lacks required permissions.
            NotEnabled: If required extension/feature is not available.
            PostgresClientError: For other database errors.
        """
        try:
            pool = await self._ensure_pool()
            async with pool.acquire() as conn:
                result = await conn.execute(query, *args, timeout=timeout)

            logger.debug("Query executed, status=%s, host=%s", result, self._host)
            return result

        except PostgresClientError:
            raise
        except Exception as e:
            raise self._map_query_exception(e, query) from e

    async def fetch(
        self,
        query: str,
        *args: Any,
        timeout: float | None = None,
    ) -> list[asyncpg.Record]:
        """Execute a query and return all results.

        Args:
            query: SQL query to execute.
            *args: Query parameters (positional).
            timeout: Optional query timeout in seconds.

        Returns:
            List of records from the query.

        Raises:
            ConnectionFailed: If connection is lost.
            PermissionDenied: If user lacks required permissions.
            NotEnabled: If required extension/feature is not available.
            PostgresClientError: For other database errors.
        """
        try:
            pool = await self._ensure_pool()
            async with pool.acquire() as conn:
                rows = await conn.fetch(query, *args, timeout=timeout)

            logger.debug(
                "Query fetched %d rows from %s",
                len(rows),
                self._host,
            )
            return rows

        except PostgresClientError:
            raise
        except Exception as e:
            raise self._map_query_exception(e, query) from e

    async def fetchrow(
        self,
        query: str,
        *args: Any,
        timeout: float | None = None,
    ) -> asyncpg.Record | None:
        """Execute a query and return the first row.

        Args:
            query: SQL query to execute.
            *args: Query parameters (positional).
            timeout: Optional query timeout in seconds.

        Returns:
            First record from the query, or None if no results.

        Raises:
            ConnectionFailed: If connection is lost.
            PermissionDenied: If user lacks required permissions.
            NotEnabled: If required extension/feature is not available.
            PostgresClientError: For other database errors.
        """
        try:
            pool = await self._ensure_pool()
            async with pool.acquire() as conn:
                row = await conn.fetchrow(query, *args, timeout=timeout)

            logger.debug(
                "Query fetchrow, found=%s, host=%s",
                row is not None,
                self._host,
            )
            return row

        except PostgresClientError:
            raise
        except Exception as e:
            raise self._map_query_exception(e, query) from e

    async def fetchval(
        self,
        query: str,
        *args: Any,
        column: int = 0,
        timeout: float | None = None,
    ) -> Any:
        """Execute a query and return a single value.

        Args:
            query: SQL query to execute.
            *args: Query parameters (positional).
            column: Column index to return (default: 0).
            timeout: Optional query timeout in seconds.

        Returns:
            Value from the specified column of the first row.

        Raises:
            ConnectionFailed: If connection is lost.
            PermissionDenied: If user lacks required permissions.
            NotEnabled: If required extension/feature is not available.
            PostgresClientError: For other database errors.
        """
        try:
            pool = await self._ensure_pool()
            async with pool.acquire() as conn:
                value = await conn.fetchval(
                    query, *args, column=column, timeout=timeout
                )

            logger.debug("Query fetchval from %s", self._host)
            return value

        except PostgresClientError:
            raise
        except Exception as e:
            raise self._map_query_exception(e, query) from e

    async def close(self) -> None:
        """Close the connection pool and release all connections.

        Safe to call multiple times.
        """
        if self._pool is not None:
            logger.debug(
                "Closing connection pool for %s:%d",
                self._host,
                self._port,
            )
            await self._pool.close()
            self._pool = None
            logger.info(
                "Connection pool closed for %s:%d",
                self._host,
                self._port,
            )

    async def __aenter__(self) -> "PostgresClient":
        """Async context manager entry - establishes connection pool."""
        await self.connect()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: Any,
    ) -> None:
        """Async context manager exit - closes connection pool."""
        await self.close()
