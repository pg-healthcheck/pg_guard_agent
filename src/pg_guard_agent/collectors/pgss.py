"""pg_stat_statements collector module.

Collects query statistics from the pg_stat_statements extension with
automatic version compatibility for PostgreSQL 12+ and 13+ column layouts.
"""

import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from pg_guard_agent.db import PostgresClient

from pg_guard_agent.db.errors import NotEnabled, PermissionDenied

logger = logging.getLogger(__name__)

# -----------------------------------------------------------------------------
# SQL Queries
# -----------------------------------------------------------------------------

# Check if pg_stat_statements extension is installed
SQL_CHECK_EXTENSION_INSTALLED = """
SELECT 1 FROM pg_extension WHERE extname = 'pg_stat_statements'
"""

# Check shared_preload_libraries for pg_stat_statements
SQL_SHOW_SHARED_PRELOAD_LIBRARIES = """
SHOW shared_preload_libraries
"""

# Check if the view is readable
SQL_CHECK_VIEW_READABLE = """
SELECT count(*) FROM pg_stat_statements
"""

# Get available columns from pg_stat_statements view
SQL_GET_VIEW_COLUMNS = """
SELECT column_name
FROM information_schema.columns
WHERE table_schema = 'public'
  AND table_name = 'pg_stat_statements'
"""

SQL_GET_VIEW_COLUMNS_ANY_SCHEMA = """
SELECT column_name
FROM information_schema.columns
WHERE table_name = 'pg_stat_statements'
"""

# Modern PostgreSQL (13+) uses total_exec_time/mean_exec_time
SQL_SNAPSHOT_MODERN = """
SELECT
    queryid,
    calls,
    total_exec_time AS total_exec_time_ms,
    mean_exec_time AS mean_exec_time_ms,
    rows,
    shared_blks_read,
    shared_blks_hit,
    temp_blks_written,
    {query_column}
FROM pg_stat_statements
WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
ORDER BY total_exec_time DESC
LIMIT 100
"""

# Legacy PostgreSQL (< 13) uses total_time/mean_time
SQL_SNAPSHOT_LEGACY = """
SELECT
    queryid,
    calls,
    total_time AS total_exec_time_ms,
    mean_time AS mean_exec_time_ms,
    rows,
    shared_blks_read,
    shared_blks_hit,
    temp_blks_written,
    {query_column}
FROM pg_stat_statements
WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
ORDER BY total_time DESC
LIMIT 100
"""

# Full statistics query for modern PostgreSQL (13+)
SQL_FULL_STATS_MODERN = """
SELECT
    queryid,
    userid,
    dbid,
    toplevel,
    calls,
    total_exec_time AS total_exec_time_ms,
    min_exec_time AS min_exec_time_ms,
    max_exec_time AS max_exec_time_ms,
    mean_exec_time AS mean_exec_time_ms,
    stddev_exec_time AS stddev_exec_time_ms,
    rows,
    shared_blks_hit,
    shared_blks_read,
    shared_blks_dirtied,
    shared_blks_written,
    local_blks_hit,
    local_blks_read,
    local_blks_dirtied,
    local_blks_written,
    temp_blks_read,
    temp_blks_written,
    blk_read_time,
    blk_write_time,
    wal_records,
    wal_fpi,
    wal_bytes,
    LEFT(query, 1000) AS query_text
FROM pg_stat_statements
WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
ORDER BY total_exec_time DESC
LIMIT 100
"""


# -----------------------------------------------------------------------------
# Pydantic Models
# -----------------------------------------------------------------------------


class PgStatStatementsRow(BaseModel):
    """Single row from pg_stat_statements."""

    queryid: int | None = None
    calls: int = 0
    total_exec_time_ms: float = 0.0
    mean_exec_time_ms: float = 0.0
    rows: int = 0
    shared_blks_read: int = 0
    shared_blks_hit: int = 0
    temp_blks_written: int = 0
    query_text: str | None = None


class PgStatStatementsSnapshot(BaseModel):
    """Snapshot of pg_stat_statements data."""

    collected_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    statements: list[PgStatStatementsRow] = Field(default_factory=list)
    extension_installed: bool = False
    view_readable: bool = False
    error: str | None = None


class PgStatStatementsFullRow(BaseModel):
    """Full row from pg_stat_statements with all available metrics."""

    queryid: int | None = None
    userid: int | None = None
    dbid: int | None = None
    toplevel: bool | None = None
    calls: int = 0
    total_exec_time_ms: float = 0.0
    min_exec_time_ms: float = 0.0
    max_exec_time_ms: float = 0.0
    mean_exec_time_ms: float = 0.0
    stddev_exec_time_ms: float = 0.0
    rows: int = 0
    shared_blks_hit: int = 0
    shared_blks_read: int = 0
    shared_blks_dirtied: int = 0
    shared_blks_written: int = 0
    local_blks_hit: int = 0
    local_blks_read: int = 0
    local_blks_dirtied: int = 0
    local_blks_written: int = 0
    temp_blks_read: int = 0
    temp_blks_written: int = 0
    blk_read_time: float = 0.0
    blk_write_time: float = 0.0
    wal_records: int | None = None
    wal_fpi: int | None = None
    wal_bytes: int | None = None
    query_text: str | None = None


# -----------------------------------------------------------------------------
# Helper Functions
# -----------------------------------------------------------------------------


async def _get_view_columns(client: "PostgresClient") -> set[str]:
    """Get available columns from pg_stat_statements view.

    Args:
        client: PostgresClient instance.

    Returns:
        Set of column names.
    """
    rows = await client.fetch(SQL_GET_VIEW_COLUMNS)
    if not rows:
        rows = await client.fetch(SQL_GET_VIEW_COLUMNS_ANY_SCHEMA)
    return {row["column_name"] for row in rows}


def _build_snapshot_query(available_columns: set[str]) -> str:
    """Build the appropriate snapshot query based on available columns.

    Args:
        available_columns: Set of column names available in pg_stat_statements.

    Returns:
        SQL query string.

    Raises:
        ValueError: If required timing columns are not available.
    """
    use_modern = "total_exec_time" in available_columns

    if not use_modern and "total_time" not in available_columns:
        raise ValueError(
            "pg_stat_statements view lacks required timing columns "
            "(neither total_exec_time nor total_time found)"
        )

    query_column = "LEFT(query, 1000) AS query_text" if "query" in available_columns else "NULL AS query_text"
    base_query = SQL_SNAPSHOT_MODERN if use_modern else SQL_SNAPSHOT_LEGACY

    return base_query.format(query_column=query_column)


# -----------------------------------------------------------------------------
# Collector Functions
# -----------------------------------------------------------------------------


async def check_extension_available(client: "PostgresClient") -> tuple[bool, bool]:
    """Check if pg_stat_statements is installed and readable.

    Args:
        client: PostgresClient instance.

    Returns:
        Tuple of (installed, readable).
    """
    try:
        result = await client.fetchval(SQL_CHECK_EXTENSION_INSTALLED)
        installed = result == 1

        if not installed:
            return False, False

        await client.fetchval(SQL_CHECK_VIEW_READABLE)
        return True, True

    except (PermissionDenied, NotEnabled):
        return True, False
    except Exception as e:
        logger.warning("Error checking pg_stat_statements availability: %s", e)
        return False, False


async def check_shared_preload_libraries(client: "PostgresClient") -> bool:
    """Check if pg_stat_statements is in shared_preload_libraries.

    Args:
        client: PostgresClient instance.

    Returns:
        True if configured in shared_preload_libraries.
    """
    try:
        result = await client.fetchval(SQL_SHOW_SHARED_PRELOAD_LIBRARIES)
        if result is None:
            return False
        libraries = [lib.strip().lower() for lib in str(result).split(",")]
        return "pg_stat_statements" in libraries
    except Exception as e:
        logger.warning("Error checking shared_preload_libraries: %s", e)
        return False


async def collect_statements(client: "PostgresClient") -> PgStatStatementsSnapshot:
    """Collect pg_stat_statements snapshot.

    Automatically detects available columns and builds the appropriate query
    for compatibility across PostgreSQL versions.

    Args:
        client: PostgresClient instance.

    Returns:
        PgStatStatementsSnapshot with collected data.
    """
    snapshot = PgStatStatementsSnapshot()

    try:
        # Check if extension is installed
        installed, readable = await check_extension_available(client)
        snapshot.extension_installed = installed
        snapshot.view_readable = readable

        if not installed:
            snapshot.error = "pg_stat_statements extension is not installed"
            return snapshot

        if not readable:
            snapshot.error = "pg_stat_statements view is not readable (permission denied)"
            return snapshot

        # Get available columns and build query
        columns = await _get_view_columns(client)
        query = _build_snapshot_query(columns)

        # Fetch data
        rows = await client.fetch(query)

        snapshot.statements = [
            PgStatStatementsRow(
                queryid=row.get("queryid"),
                calls=row.get("calls", 0) or 0,
                total_exec_time_ms=row.get("total_exec_time_ms", 0.0) or 0.0,
                mean_exec_time_ms=row.get("mean_exec_time_ms", 0.0) or 0.0,
                rows=row.get("rows", 0) or 0,
                shared_blks_read=row.get("shared_blks_read", 0) or 0,
                shared_blks_hit=row.get("shared_blks_hit", 0) or 0,
                temp_blks_written=row.get("temp_blks_written", 0) or 0,
                query_text=row.get("query_text"),
            )
            for row in rows
        ]

    except PermissionDenied as e:
        logger.warning("Permission denied for pg_stat_statements: %s", e)
        snapshot.error = "Permission denied"
    except NotEnabled as e:
        logger.warning("pg_stat_statements not enabled: %s", e)
        snapshot.error = "Extension not enabled"
    except Exception as e:
        logger.error("Error collecting pg_stat_statements: %s", e)
        snapshot.error = str(e)

    return snapshot


async def collect_full_statements(client: "PostgresClient") -> list[PgStatStatementsFullRow]:
    """Collect full pg_stat_statements data with all metrics.

    Args:
        client: PostgresClient instance.

    Returns:
        List of PgStatStatementsFullRow. Empty list on error.
    """
    try:
        # Check if extension is available
        installed, readable = await check_extension_available(client)
        if not installed or not readable:
            return []

        rows = await client.fetch(SQL_FULL_STATS_MODERN)
        return [
            PgStatStatementsFullRow(
                queryid=row.get("queryid"),
                userid=row.get("userid"),
                dbid=row.get("dbid"),
                toplevel=row.get("toplevel"),
                calls=row.get("calls", 0) or 0,
                total_exec_time_ms=row.get("total_exec_time_ms", 0.0) or 0.0,
                min_exec_time_ms=row.get("min_exec_time_ms", 0.0) or 0.0,
                max_exec_time_ms=row.get("max_exec_time_ms", 0.0) or 0.0,
                mean_exec_time_ms=row.get("mean_exec_time_ms", 0.0) or 0.0,
                stddev_exec_time_ms=row.get("stddev_exec_time_ms", 0.0) or 0.0,
                rows=row.get("rows", 0) or 0,
                shared_blks_hit=row.get("shared_blks_hit", 0) or 0,
                shared_blks_read=row.get("shared_blks_read", 0) or 0,
                shared_blks_dirtied=row.get("shared_blks_dirtied", 0) or 0,
                shared_blks_written=row.get("shared_blks_written", 0) or 0,
                local_blks_hit=row.get("local_blks_hit", 0) or 0,
                local_blks_read=row.get("local_blks_read", 0) or 0,
                local_blks_dirtied=row.get("local_blks_dirtied", 0) or 0,
                local_blks_written=row.get("local_blks_written", 0) or 0,
                temp_blks_read=row.get("temp_blks_read", 0) or 0,
                temp_blks_written=row.get("temp_blks_written", 0) or 0,
                blk_read_time=row.get("blk_read_time", 0.0) or 0.0,
                blk_write_time=row.get("blk_write_time", 0.0) or 0.0,
                wal_records=row.get("wal_records"),
                wal_fpi=row.get("wal_fpi"),
                wal_bytes=row.get("wal_bytes"),
                query_text=row.get("query_text"),
            )
            for row in rows
        ]

    except PermissionDenied:
        logger.warning("Permission denied for pg_stat_statements")
        return []
    except NotEnabled:
        logger.warning("pg_stat_statements not enabled")
        return []
    except Exception as e:
        logger.error("Error collecting full pg_stat_statements: %s", e)
        return []
