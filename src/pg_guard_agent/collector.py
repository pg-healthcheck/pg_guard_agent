"""Unified collector for PostgreSQL statistics.

This module provides the main entry point for collecting all PostgreSQL
statistics from a monitored instance. It orchestrates the individual
collectors and returns a complete snapshot that can be pushed to the cloud.

The collector handles:
- pg_stat_statements detection with version compatibility (PG 12+/13+)
- Automatic fallback to activity/table/index stats when pg_stat_statements
  is not available or not configured
- Status tracking (OK, NO_PGSS, NEEDS_RESTART, WARMING_UP, etc.)
"""

import logging
from datetime import datetime, timezone
from enum import Enum
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from pg_guard_agent.db import PostgresClient

from pg_guard_agent.collectors.activity import (
    ActivitySnapshot,
    collect_all_activity_data,
)
from pg_guard_agent.collectors.indexes import (
    IndexSnapshot,
    collect_all_index_data,
)
from pg_guard_agent.collectors.pgss import (
    PgStatStatementsSnapshot,
    collect_statements,
)
from pg_guard_agent.collectors.tables import (
    TableVacuumSnapshot,
    collect_all_table_data,
)
from pg_guard_agent.db.errors import (
    ConnectionFailed,
    NeedsRestart,
    NotEnabled,
    PermissionDenied,
    PostgresClientError,
)

logger = logging.getLogger(__name__)

# Minimum number of calls across all queries to consider pg_stat_statements "warmed up"
PGSS_WARMING_UP_THRESHOLD = 10


# -----------------------------------------------------------------------------
# SQL Queries for Metadata
# -----------------------------------------------------------------------------

SQL_GET_PG_VERSION = "SELECT version()"

SQL_GET_PGSS_VERSION = """
SELECT extversion FROM pg_extension WHERE extname = 'pg_stat_statements'
"""

SQL_CHECK_EXTENSION_INSTALLED = """
SELECT 1 FROM pg_extension WHERE extname = 'pg_stat_statements'
"""

SQL_SHOW_SHARED_PRELOAD_LIBRARIES = """
SHOW shared_preload_libraries
"""

SQL_CHECK_VIEW_READABLE = """
SELECT 1 FROM pg_stat_statements LIMIT 1
"""


# -----------------------------------------------------------------------------
# Status and Result Models
# -----------------------------------------------------------------------------


class InstanceStatus(str, Enum):
    """Status of the PostgreSQL instance being monitored."""

    OK = "ok"  # All checks passed, pg_stat_statements is working
    NO_PGSS = "no_pgss"  # pg_stat_statements extension not installed
    NEEDS_RESTART = "needs_restart"  # Extension needs server restart
    PERMISSION_DENIED = "permission_denied"  # Can't read pg_stat_statements
    WARMING_UP = "warming_up"  # Extension working but collecting baseline data
    CONNECTION_FAILED = "connection_failed"  # Cannot connect to the database


class CollectionStatus(BaseModel):
    """Status information about the collection result."""

    status: InstanceStatus
    message: str
    pgss_available: bool = False
    config_check_skipped: bool = False


class DatabaseMetadata(BaseModel):
    """PostgreSQL database metadata."""

    pg_version: str | None = None
    pgss_version: str | None = None


class CollectionSnapshot(BaseModel):
    """Complete snapshot of all collected PostgreSQL statistics.

    This model contains all the data collected from a PostgreSQL instance
    in a single collection run. It's designed to be serialized and pushed
    to the cloud API.
    """

    # Collection metadata
    collected_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    instance_id: str
    status: CollectionStatus

    # Database metadata
    metadata: DatabaseMetadata = Field(default_factory=DatabaseMetadata)

    # pg_stat_statements data (may be empty if not available)
    statements: PgStatStatementsSnapshot | None = None

    # Fallback/complementary data (always collected)
    activity: ActivitySnapshot | None = None
    tables: TableVacuumSnapshot | None = None
    indexes: IndexSnapshot | None = None


class CollectionResult(BaseModel):
    """Result of a collection attempt."""

    success: bool
    snapshot: CollectionSnapshot | None = None
    error: str | None = None


# -----------------------------------------------------------------------------
# Helper Functions
# -----------------------------------------------------------------------------


async def _get_db_metadata(client: "PostgresClient") -> DatabaseMetadata:
    """Get PostgreSQL version and pg_stat_statements version.

    Args:
        client: PostgresClient instance.

    Returns:
        DatabaseMetadata with version information.
    """
    metadata = DatabaseMetadata()

    try:
        pg_version = await client.fetchval(SQL_GET_PG_VERSION)
        metadata.pg_version = str(pg_version) if pg_version else None
    except Exception as e:
        logger.warning("Failed to get PostgreSQL version: %s", e)

    try:
        pgss_version = await client.fetchval(SQL_GET_PGSS_VERSION)
        metadata.pgss_version = str(pgss_version) if pgss_version else None
    except Exception:
        # Extension might not be installed
        pass

    return metadata


async def _check_extension_installed(client: "PostgresClient") -> bool:
    """Check if pg_stat_statements extension is installed.

    Args:
        client: PostgresClient instance.

    Returns:
        True if extension is installed.
    """
    try:
        result = await client.fetchval(SQL_CHECK_EXTENSION_INSTALLED)
        return result == 1
    except Exception as e:
        logger.debug("Error checking extension: %s", e)
        return False


async def _check_shared_preload_libraries(
    client: "PostgresClient",
) -> tuple[bool | None, bool]:
    """Check if pg_stat_statements is in shared_preload_libraries.

    Args:
        client: PostgresClient instance.

    Returns:
        Tuple of (in_preload, permission_denied).
        in_preload is None if we couldn't check due to permissions.
    """
    try:
        result = await client.fetchval(SQL_SHOW_SHARED_PRELOAD_LIBRARIES)
        if result is None:
            return False, False
        libraries = [lib.strip().lower() for lib in str(result).split(",")]
        return "pg_stat_statements" in libraries, False
    except PermissionDenied:
        # User lacks pg_read_all_settings role - can't check config.
        # This is common on managed databases (Digital Ocean, etc.)
        return None, True
    except Exception as e:
        logger.warning("Error checking shared_preload_libraries: %s", e)
        return None, False


async def _check_view_readable(client: "PostgresClient") -> tuple[bool, str | None]:
    """Check if pg_stat_statements view is readable.

    Args:
        client: PostgresClient instance.

    Returns:
        Tuple of (readable, error_type).
        error_type is 'permission_denied', 'not_enabled', or None.
    """
    try:
        await client.fetchval(SQL_CHECK_VIEW_READABLE)
        return True, None
    except PermissionDenied:
        return False, "permission_denied"
    except NotEnabled:
        return False, "not_enabled"
    except Exception as e:
        logger.warning("Error checking view readability: %s", e)
        return False, "unknown"


# -----------------------------------------------------------------------------
# Main Collection Functions
# -----------------------------------------------------------------------------


async def _collect_fallback_data(
    client: "PostgresClient",
) -> tuple[ActivitySnapshot, TableVacuumSnapshot, IndexSnapshot]:
    """Collect all fallback/complementary data.

    This data is always useful regardless of pg_stat_statements availability.

    Args:
        client: PostgresClient instance.

    Returns:
        Tuple of (activity, tables, indexes) snapshots.
    """
    activity = await collect_all_activity_data(client)
    tables = await collect_all_table_data(client)
    indexes = await collect_all_index_data(client)

    return activity, tables, indexes


async def _run_pgss_checks(
    client: "PostgresClient",
) -> tuple[CollectionStatus, bool]:
    """Run all pg_stat_statements availability checks.

    Args:
        client: PostgresClient instance.

    Returns:
        Tuple of (status, should_collect_pgss).
    """
    # Check 1: Extension installed?
    extension_installed = await _check_extension_installed(client)

    if not extension_installed:
        return CollectionStatus(
            status=InstanceStatus.NO_PGSS,
            message=(
                "pg_stat_statements extension is not installed. "
                "Run 'CREATE EXTENSION pg_stat_statements;' as a superuser."
            ),
            pgss_available=False,
        ), False

    # Check 2: shared_preload_libraries
    in_preload, config_permission_denied = await _check_shared_preload_libraries(client)

    if in_preload is False:
        return CollectionStatus(
            status=InstanceStatus.NEEDS_RESTART,
            message=(
                "pg_stat_statements is not in shared_preload_libraries. "
                "Add 'pg_stat_statements' to shared_preload_libraries in postgresql.conf "
                "and restart PostgreSQL."
            ),
            pgss_available=False,
        ), False

    # Check 3: Can SELECT from pg_stat_statements?
    readable, error_type = await _check_view_readable(client)

    if not readable:
        if error_type == "permission_denied":
            if config_permission_denied:
                message = (
                    "Permission denied reading pg_stat_statements. "
                    "On managed databases (Digital Ocean, etc.), pg_stat_statements "
                    "may need to be enabled through the provider's control panel. "
                    "If already enabled, grant SELECT permission: "
                    "GRANT SELECT ON pg_stat_statements TO <username>;"
                )
            else:
                message = (
                    "Permission denied when reading pg_stat_statements. "
                    "Grant SELECT permission: GRANT SELECT ON pg_stat_statements TO <username>;"
                )
            return CollectionStatus(
                status=InstanceStatus.PERMISSION_DENIED,
                message=message,
                pgss_available=False,
                config_check_skipped=config_permission_denied,
            ), False

        elif error_type == "not_enabled":
            if config_permission_denied:
                message = (
                    "pg_stat_statements view does not exist. "
                    "On managed databases (Digital Ocean, etc.), enable pg_stat_statements "
                    "through the provider's control panel or database configuration settings. "
                    "After enabling, PostgreSQL may need to restart."
                )
            else:
                message = (
                    "pg_stat_statements view does not exist. "
                    "Ensure pg_stat_statements is in shared_preload_libraries and restart PostgreSQL."
                )
            return CollectionStatus(
                status=InstanceStatus.NEEDS_RESTART,
                message=message,
                pgss_available=False,
                config_check_skipped=config_permission_denied,
            ), False

        else:
            return CollectionStatus(
                status=InstanceStatus.NO_PGSS,
                message="Failed to verify pg_stat_statements availability.",
                pgss_available=False,
            ), False

    # All checks passed
    if config_permission_denied:
        logger.info(
            "pg_stat_statements is working (config check was skipped due to permissions)"
        )

    return CollectionStatus(
        status=InstanceStatus.OK,
        message="All checks passed",
        pgss_available=True,
        config_check_skipped=config_permission_denied,
    ), True


async def collect_snapshot(
    client: "PostgresClient",
    instance_id: str,
) -> CollectionResult:
    """Collect a complete snapshot from a PostgreSQL instance.

    This is the main entry point for data collection. It:
    1. Checks pg_stat_statements availability with version compatibility
    2. Collects pg_stat_statements data if available
    3. Always collects activity/table/index data (fallback or complementary)
    4. Returns a complete snapshot with status information

    Args:
        client: Connected PostgresClient instance.
        instance_id: Unique identifier for this PostgreSQL instance.

    Returns:
        CollectionResult with the snapshot or error information.
    """
    try:
        # Ensure we're connected
        await client.connect()

        logger.info("Starting collection for instance %s", instance_id)

        # Get database metadata
        metadata = await _get_db_metadata(client)
        logger.debug(
            "Database metadata: pg_version=%s, pgss_version=%s",
            metadata.pg_version,
            metadata.pgss_version,
        )

        # Run pg_stat_statements checks
        status, should_collect_pgss = await _run_pgss_checks(client)

        # Collect pg_stat_statements if available
        statements_snapshot = None
        if should_collect_pgss:
            statements_snapshot = await collect_statements(client)

            # Check if warming up
            if statements_snapshot and statements_snapshot.statements:
                total_calls = sum(s.calls for s in statements_snapshot.statements)
                if (
                    len(statements_snapshot.statements) == 0
                    or total_calls < PGSS_WARMING_UP_THRESHOLD
                ):
                    status = CollectionStatus(
                        status=InstanceStatus.WARMING_UP,
                        message=(
                            "Collecting baseline data. First query rankings typically appear "
                            "after traffic hits the database (usually 1–24 hours)."
                        ),
                        pgss_available=True,
                        config_check_skipped=status.config_check_skipped,
                    )
                    logger.info(
                        "pg_stat_statements is warming up: %d statements, %d total calls",
                        len(statements_snapshot.statements),
                        total_calls,
                    )
            elif statements_snapshot and statements_snapshot.error:
                # Collection failed despite checks passing
                logger.warning(
                    "pg_stat_statements collection failed: %s",
                    statements_snapshot.error,
                )

        # Always collect fallback/complementary data
        activity, tables, indexes = await _collect_fallback_data(client)

        # Build the complete snapshot
        snapshot = CollectionSnapshot(
            instance_id=instance_id,
            status=status,
            metadata=metadata,
            statements=statements_snapshot,
            activity=activity,
            tables=tables,
            indexes=indexes,
        )

        logger.info(
            "Collection completed: status=%s, pgss_statements=%d, "
            "activity_connections=%d, tables=%d, indexes=%d",
            status.status.value,
            len(statements_snapshot.statements) if statements_snapshot else 0,
            activity.connections.total if activity else 0,
            len(tables.top_tables) if tables else 0,
            len(indexes.index_stats) if indexes else 0,
        )

        return CollectionResult(success=True, snapshot=snapshot)

    except ConnectionFailed as e:
        logger.error("Connection failed: %s", e)
        return CollectionResult(
            success=False,
            error=str(e),
            snapshot=CollectionSnapshot(
                instance_id=instance_id,
                status=CollectionStatus(
                    status=InstanceStatus.CONNECTION_FAILED,
                    message=str(e),
                    pgss_available=False,
                ),
            ),
        )

    except PostgresClientError as e:
        logger.error("Database error: %s", e)
        return CollectionResult(
            success=False,
            error=str(e),
        )

    except Exception as e:
        logger.exception("Unexpected error during collection")
        return CollectionResult(
            success=False,
            error=f"Unexpected error: {e}",
        )


async def collect_with_client(
    host: str,
    port: int,
    database: str,
    username: str,
    password: str,
    instance_id: str,
    *,
    sslmode: str = "require",
    ca_cert_path: str | None = None,
) -> CollectionResult:
    """Collect a snapshot using provided connection parameters.

    Convenience function that creates a client, collects data, and cleans up.

    Args:
        host: PostgreSQL server hostname.
        port: PostgreSQL server port.
        database: Database name.
        username: Database username.
        password: Database password.
        instance_id: Unique identifier for this instance.
        sslmode: SSL mode (disable/require/verify-ca/verify-full).
        ca_cert_path: Optional path to CA certificate.

    Returns:
        CollectionResult with the snapshot or error information.
    """
    from pg_guard_agent.db import PostgresClient

    client = PostgresClient(
        host=host,
        port=port,
        dbname=database,
        username=username,
        password=password,
        sslmode=sslmode,
        ca_cert_path=ca_cert_path,
    )

    try:
        return await collect_snapshot(client, instance_id)
    finally:
        await client.close()
