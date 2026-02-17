"""Custom exceptions for PostgreSQL connections.

All exceptions are designed to provide safe, sanitized error messages
that never expose credentials or sensitive connection details.
"""

from typing import Any


class PostgresClientError(Exception):
    """Base exception for PostgreSQL client operations.

    Provides sanitized error messages safe for logging.
    """

    def __init__(
        self,
        message: str,
        *,
        original_error: Exception | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.message = message
        self.original_error = original_error
        self.details = details or {}
        super().__init__(message)

    def __str__(self) -> str:
        return self.message

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self.message!r})"


class ConnectionFailed(PostgresClientError):
    """Failed to establish connection to the PostgreSQL instance.

    This may be due to:
    - Network connectivity issues
    - Invalid host/port
    - Authentication failures (credentials not exposed)
    - SSL/TLS handshake failures
    - Connection timeout
    """

    def __init__(
        self,
        message: str = "Failed to connect to PostgreSQL instance",
        *,
        original_error: Exception | None = None,
        host: str | None = None,
        port: int | None = None,
        reason: str | None = None,
    ) -> None:
        details: dict[str, Any] = {}
        if host:
            details["host"] = host
        if port:
            details["port"] = port
        if reason:
            details["reason"] = reason

        super().__init__(message, original_error=original_error, details=details)


class PermissionDenied(PostgresClientError):
    """User lacks required permissions for the requested operation.

    Common causes:
    - Missing SELECT privileges on pg_stat_statements
    - No access to system catalogs
    - Insufficient role privileges
    """

    def __init__(
        self,
        message: str = "Permission denied for this operation",
        *,
        original_error: Exception | None = None,
        required_permission: str | None = None,
    ) -> None:
        details: dict[str, Any] = {}
        if required_permission:
            details["required_permission"] = required_permission

        super().__init__(message, original_error=original_error, details=details)


class NeedsRestart(PostgresClientError):
    """PostgreSQL server requires a restart for configuration to take effect.

    This occurs when:
    - pg_stat_statements is added to shared_preload_libraries but not loaded
    - Other extensions require server restart
    """

    def __init__(
        self,
        message: str = "PostgreSQL server restart required",
        *,
        original_error: Exception | None = None,
        config_param: str | None = None,
    ) -> None:
        details: dict[str, Any] = {}
        if config_param:
            details["config_param"] = config_param

        super().__init__(message, original_error=original_error, details=details)


class NotEnabled(PostgresClientError):
    """Required PostgreSQL extension or feature is not enabled.

    Common cases:
    - pg_stat_statements extension not installed/created
    - track_io_timing not enabled
    - Other required settings disabled
    """

    def __init__(
        self,
        message: str = "Required feature is not enabled",
        *,
        original_error: Exception | None = None,
        feature: str | None = None,
        enable_hint: str | None = None,
    ) -> None:
        details: dict[str, Any] = {}
        if feature:
            details["feature"] = feature
        if enable_hint:
            details["enable_hint"] = enable_hint

        super().__init__(message, original_error=original_error, details=details)
