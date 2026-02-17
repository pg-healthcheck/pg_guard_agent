"""Activity collector module.

Collects connection statistics, blocking queries, long-running queries,
and lock information from PostgreSQL system views.
"""

import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from pg_guard_agent.db import PostgresClient

from pg_guard_agent.db.errors import PermissionDenied

logger = logging.getLogger(__name__)

# Default threshold for long-running queries (seconds)
DEFAULT_LONG_RUNNING_THRESHOLD_SECONDS = 5

# -----------------------------------------------------------------------------
# SQL Queries
# -----------------------------------------------------------------------------

# Long running queries with parameterized threshold
SQL_LONG_RUNNING_QUERIES = """
SELECT
    pid,
    usename,
    application_name,
    state,
    EXTRACT(EPOCH FROM (now() - query_start)) * 1000 AS runtime_ms,
    wait_event_type,
    wait_event,
    LEFT(query, 500) AS query_preview
FROM pg_stat_activity
WHERE state = 'active'
  AND query_start IS NOT NULL
  AND now() - query_start > interval '1 second' * $1
  AND pid != pg_backend_pid()
ORDER BY runtime_ms DESC
LIMIT 20
"""

# Blocking/blocked query pairs
SQL_BLOCKING_QUERIES = """
WITH locks AS (
    SELECT
        blocked.pid AS blocked_pid,
        blocked.query AS blocked_query,
        blocked.query_start AS blocked_query_start,
        blocker.pid AS blocker_pid,
        blocker.query AS blocker_query,
        blocker.query_start AS blocker_query_start
    FROM pg_locks blocked_locks
    JOIN pg_stat_activity blocked ON blocked_locks.pid = blocked.pid
    JOIN pg_locks blocker_locks ON (
        blocked_locks.locktype = blocker_locks.locktype
        AND blocked_locks.database IS NOT DISTINCT FROM blocker_locks.database
        AND blocked_locks.relation IS NOT DISTINCT FROM blocker_locks.relation
        AND blocked_locks.page IS NOT DISTINCT FROM blocker_locks.page
        AND blocked_locks.tuple IS NOT DISTINCT FROM blocker_locks.tuple
        AND blocked_locks.virtualxid IS NOT DISTINCT FROM blocker_locks.virtualxid
        AND blocked_locks.transactionid IS NOT DISTINCT FROM blocker_locks.transactionid
        AND blocked_locks.classid IS NOT DISTINCT FROM blocker_locks.classid
        AND blocked_locks.objid IS NOT DISTINCT FROM blocker_locks.objid
        AND blocked_locks.objsubid IS NOT DISTINCT FROM blocker_locks.objsubid
        AND blocked_locks.pid != blocker_locks.pid
    )
    JOIN pg_stat_activity blocker ON blocker_locks.pid = blocker.pid
    WHERE NOT blocked_locks.granted
      AND blocker_locks.granted
)
SELECT
    blocked_pid,
    COALESCE(EXTRACT(EPOCH FROM (now() - blocked_query_start)) * 1000, 0) AS blocked_runtime_ms,
    blocker_pid,
    COALESCE(EXTRACT(EPOCH FROM (now() - blocker_query_start)) * 1000, 0) AS blocker_runtime_ms,
    LEFT(blocked_query, 300) AS blocked_query_preview,
    LEFT(blocker_query, 300) AS blocker_query_preview
FROM locks
ORDER BY blocked_runtime_ms DESC
LIMIT 20
"""

# Connection summary by state
SQL_CONNECTIONS_SUMMARY = """
SELECT
    state,
    COUNT(*) AS count
FROM pg_stat_activity
WHERE pid != pg_backend_pid()
GROUP BY state
ORDER BY count DESC
"""

# Total connections
SQL_CONNECTIONS_TOTAL = """
SELECT COUNT(*) AS total FROM pg_stat_activity WHERE pid != pg_backend_pid()
"""

# Max connections setting
SQL_MAX_CONNECTIONS = """
SELECT setting::int AS max_connections FROM pg_settings WHERE name = 'max_connections'
"""

# Active locks summary
SQL_LOCKS_SUMMARY = """
SELECT
    locktype,
    mode,
    granted,
    COUNT(*) AS count
FROM pg_locks
GROUP BY locktype, mode, granted
ORDER BY count DESC
LIMIT 50
"""

# Detailed lock information
SQL_LOCKS_DETAILED = """
SELECT
    l.locktype,
    l.database,
    l.relation::regclass::text AS relation_name,
    l.page,
    l.tuple,
    l.virtualxid,
    l.transactionid::text AS transactionid,
    l.mode,
    l.granted,
    a.pid,
    a.usename,
    a.application_name,
    a.state,
    LEFT(a.query, 200) AS query_preview,
    EXTRACT(EPOCH FROM (now() - a.query_start)) * 1000 AS runtime_ms
FROM pg_locks l
JOIN pg_stat_activity a ON l.pid = a.pid
WHERE a.pid != pg_backend_pid()
ORDER BY a.query_start
LIMIT 100
"""

# Waiting queries (queries waiting for locks)
SQL_WAITING_QUERIES = """
SELECT
    pid,
    usename,
    application_name,
    state,
    wait_event_type,
    wait_event,
    EXTRACT(EPOCH FROM (now() - query_start)) * 1000 AS runtime_ms,
    LEFT(query, 300) AS query_preview
FROM pg_stat_activity
WHERE wait_event_type IS NOT NULL
  AND state != 'idle'
  AND pid != pg_backend_pid()
ORDER BY runtime_ms DESC
LIMIT 20
"""

# Idle in transaction connections
SQL_IDLE_IN_TRANSACTION = """
SELECT
    pid,
    usename,
    application_name,
    state,
    EXTRACT(EPOCH FROM (now() - state_change)) * 1000 AS idle_time_ms,
    EXTRACT(EPOCH FROM (now() - xact_start)) * 1000 AS transaction_time_ms,
    LEFT(query, 200) AS last_query_preview
FROM pg_stat_activity
WHERE state LIKE 'idle in transaction%'
  AND pid != pg_backend_pid()
ORDER BY xact_start
LIMIT 20
"""

# Connection details (for monitoring)
SQL_CONNECTION_DETAILS = """
SELECT
    pid,
    usename,
    application_name,
    client_addr::text,
    client_port,
    state,
    wait_event_type,
    wait_event,
    backend_start,
    xact_start,
    query_start,
    state_change,
    backend_type
FROM pg_stat_activity
WHERE pid != pg_backend_pid()
  AND datname = current_database()
ORDER BY backend_start
"""


# -----------------------------------------------------------------------------
# Pydantic Models
# -----------------------------------------------------------------------------


class LongRunningQuery(BaseModel):
    """Long-running query information."""

    pid: int
    usename: str | None = None
    application_name: str | None = None
    state: str | None = None
    runtime_ms: float = 0.0
    wait_event_type: str | None = None
    wait_event: str | None = None
    query_preview: str | None = None


class BlockingQuery(BaseModel):
    """Blocking/blocked query pair."""

    blocked_pid: int
    blocked_runtime_ms: float = 0.0
    blocker_pid: int
    blocker_runtime_ms: float = 0.0
    blocked_query_preview: str | None = None
    blocker_query_preview: str | None = None


class ConnectionsSummary(BaseModel):
    """Connection counts by state."""

    total: int = 0
    max_connections: int = 0
    active: int = 0
    idle: int = 0
    idle_in_transaction: int = 0
    idle_in_transaction_aborted: int = 0
    fastpath_function_call: int = 0
    disabled: int = 0
    other: int = 0


class LockSummary(BaseModel):
    """Lock count by type and mode."""

    locktype: str
    mode: str
    granted: bool
    count: int = 0


class LockDetail(BaseModel):
    """Detailed lock information."""

    locktype: str
    database: int | None = None
    relation_name: str | None = None
    page: int | None = None
    tuple: int | None = None
    virtualxid: str | None = None
    transactionid: str | None = None
    mode: str
    granted: bool
    pid: int
    usename: str | None = None
    application_name: str | None = None
    state: str | None = None
    query_preview: str | None = None
    runtime_ms: float | None = None


class WaitingQuery(BaseModel):
    """Query waiting for resources."""

    pid: int
    usename: str | None = None
    application_name: str | None = None
    state: str | None = None
    wait_event_type: str | None = None
    wait_event: str | None = None
    runtime_ms: float = 0.0
    query_preview: str | None = None


class IdleInTransaction(BaseModel):
    """Idle in transaction connection."""

    pid: int
    usename: str | None = None
    application_name: str | None = None
    state: str | None = None
    idle_time_ms: float = 0.0
    transaction_time_ms: float = 0.0
    last_query_preview: str | None = None


class ConnectionDetail(BaseModel):
    """Detailed connection information."""

    pid: int
    usename: str | None = None
    application_name: str | None = None
    client_addr: str | None = None
    client_port: int | None = None
    state: str | None = None
    wait_event_type: str | None = None
    wait_event: str | None = None
    backend_start: datetime | None = None
    xact_start: datetime | None = None
    query_start: datetime | None = None
    state_change: datetime | None = None
    backend_type: str | None = None


class ActivitySnapshot(BaseModel):
    """Full snapshot of database activity."""

    collected_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    connections: ConnectionsSummary = Field(default_factory=ConnectionsSummary)
    long_running_queries: list[LongRunningQuery] = Field(default_factory=list)
    blocking_queries: list[BlockingQuery] = Field(default_factory=list)
    lock_summary: list[LockSummary] = Field(default_factory=list)
    lock_details: list[LockDetail] = Field(default_factory=list)
    waiting_queries: list[WaitingQuery] = Field(default_factory=list)
    idle_in_transaction: list[IdleInTransaction] = Field(default_factory=list)


# -----------------------------------------------------------------------------
# Collector Functions
# -----------------------------------------------------------------------------


async def collect_long_running_queries(
    client: "PostgresClient",
    threshold_seconds: int = DEFAULT_LONG_RUNNING_THRESHOLD_SECONDS,
) -> list[LongRunningQuery]:
    """Collect currently running queries that exceed the threshold.

    Args:
        client: PostgresClient instance.
        threshold_seconds: Minimum runtime in seconds to be included.

    Returns:
        List of LongRunningQuery. Empty list on error.
    """
    try:
        rows = await client.fetch(SQL_LONG_RUNNING_QUERIES, threshold_seconds)
        return [
            LongRunningQuery(
                pid=row["pid"],
                usename=row.get("usename"),
                application_name=row.get("application_name"),
                state=row.get("state"),
                runtime_ms=float(row.get("runtime_ms", 0) or 0),
                wait_event_type=row.get("wait_event_type"),
                wait_event=row.get("wait_event"),
                query_preview=row.get("query_preview"),
            )
            for row in rows
        ]
    except PermissionDenied:
        logger.warning("Permission denied for pg_stat_activity")
        return []
    except Exception as e:
        logger.error("Error fetching long running queries: %s", e)
        return []


async def collect_blocking_queries(client: "PostgresClient") -> list[BlockingQuery]:
    """Collect current blocking/blocked query pairs.

    Args:
        client: PostgresClient instance.

    Returns:
        List of BlockingQuery. Empty list on error.
    """
    try:
        rows = await client.fetch(SQL_BLOCKING_QUERIES)
        return [
            BlockingQuery(
                blocked_pid=row["blocked_pid"],
                blocked_runtime_ms=float(row.get("blocked_runtime_ms", 0) or 0),
                blocker_pid=row["blocker_pid"],
                blocker_runtime_ms=float(row.get("blocker_runtime_ms", 0) or 0),
                blocked_query_preview=row.get("blocked_query_preview"),
                blocker_query_preview=row.get("blocker_query_preview"),
            )
            for row in rows
        ]
    except PermissionDenied:
        logger.warning("Permission denied for pg_locks or pg_stat_activity")
        return []
    except Exception as e:
        logger.error("Error fetching blocking queries: %s", e)
        return []


async def collect_connections_summary(client: "PostgresClient") -> ConnectionsSummary:
    """Collect connection counts grouped by state.

    Args:
        client: PostgresClient instance.

    Returns:
        ConnectionsSummary with counts by state.
    """
    summary = ConnectionsSummary()

    try:
        # Get state counts
        rows = await client.fetch(SQL_CONNECTIONS_SUMMARY)
        total = await client.fetchval(SQL_CONNECTIONS_TOTAL)
        max_conn = await client.fetchval(SQL_MAX_CONNECTIONS)

        summary.total = total or 0
        summary.max_connections = max_conn or 0

        for row in rows:
            state = row["state"]
            count = row["count"]

            if state == "active":
                summary.active = count
            elif state == "idle":
                summary.idle = count
            elif state == "idle in transaction":
                summary.idle_in_transaction = count
            elif state == "idle in transaction (aborted)":
                summary.idle_in_transaction_aborted = count
            elif state == "fastpath function call":
                summary.fastpath_function_call = count
            elif state == "disabled":
                summary.disabled = count
            elif state is None:
                summary.other += count
            else:
                summary.other += count

    except PermissionDenied:
        logger.warning("Permission denied for pg_stat_activity")
    except Exception as e:
        logger.error("Error fetching connections summary: %s", e)

    return summary


async def collect_lock_summary(client: "PostgresClient") -> list[LockSummary]:
    """Collect lock counts grouped by type and mode.

    Args:
        client: PostgresClient instance.

    Returns:
        List of LockSummary. Empty list on error.
    """
    try:
        rows = await client.fetch(SQL_LOCKS_SUMMARY)
        return [
            LockSummary(
                locktype=row["locktype"],
                mode=row["mode"],
                granted=row["granted"],
                count=row.get("count", 0) or 0,
            )
            for row in rows
        ]
    except PermissionDenied:
        logger.warning("Permission denied for pg_locks")
        return []
    except Exception as e:
        logger.error("Error fetching lock summary: %s", e)
        return []


async def collect_lock_details(client: "PostgresClient") -> list[LockDetail]:
    """Collect detailed lock information.

    Args:
        client: PostgresClient instance.

    Returns:
        List of LockDetail. Empty list on error.
    """
    try:
        rows = await client.fetch(SQL_LOCKS_DETAILED)
        return [
            LockDetail(
                locktype=row["locktype"],
                database=row.get("database"),
                relation_name=row.get("relation_name"),
                page=row.get("page"),
                tuple=row.get("tuple"),
                virtualxid=row.get("virtualxid"),
                transactionid=row.get("transactionid"),
                mode=row["mode"],
                granted=row["granted"],
                pid=row["pid"],
                usename=row.get("usename"),
                application_name=row.get("application_name"),
                state=row.get("state"),
                query_preview=row.get("query_preview"),
                runtime_ms=row.get("runtime_ms"),
            )
            for row in rows
        ]
    except PermissionDenied:
        logger.warning("Permission denied for lock details")
        return []
    except Exception as e:
        logger.error("Error fetching lock details: %s", e)
        return []


async def collect_waiting_queries(client: "PostgresClient") -> list[WaitingQuery]:
    """Collect queries waiting for resources.

    Args:
        client: PostgresClient instance.

    Returns:
        List of WaitingQuery. Empty list on error.
    """
    try:
        rows = await client.fetch(SQL_WAITING_QUERIES)
        return [
            WaitingQuery(
                pid=row["pid"],
                usename=row.get("usename"),
                application_name=row.get("application_name"),
                state=row.get("state"),
                wait_event_type=row.get("wait_event_type"),
                wait_event=row.get("wait_event"),
                runtime_ms=float(row.get("runtime_ms", 0) or 0),
                query_preview=row.get("query_preview"),
            )
            for row in rows
        ]
    except PermissionDenied:
        logger.warning("Permission denied for waiting queries")
        return []
    except Exception as e:
        logger.error("Error fetching waiting queries: %s", e)
        return []


async def collect_idle_in_transaction(client: "PostgresClient") -> list[IdleInTransaction]:
    """Collect connections that are idle in transaction.

    Args:
        client: PostgresClient instance.

    Returns:
        List of IdleInTransaction. Empty list on error.
    """
    try:
        rows = await client.fetch(SQL_IDLE_IN_TRANSACTION)
        return [
            IdleInTransaction(
                pid=row["pid"],
                usename=row.get("usename"),
                application_name=row.get("application_name"),
                state=row.get("state"),
                idle_time_ms=float(row.get("idle_time_ms", 0) or 0),
                transaction_time_ms=float(row.get("transaction_time_ms", 0) or 0),
                last_query_preview=row.get("last_query_preview"),
            )
            for row in rows
        ]
    except PermissionDenied:
        logger.warning("Permission denied for idle in transaction")
        return []
    except Exception as e:
        logger.error("Error fetching idle in transaction: %s", e)
        return []


async def collect_connection_details(client: "PostgresClient") -> list[ConnectionDetail]:
    """Collect detailed connection information.

    Args:
        client: PostgresClient instance.

    Returns:
        List of ConnectionDetail. Empty list on error.
    """
    try:
        rows = await client.fetch(SQL_CONNECTION_DETAILS)
        return [
            ConnectionDetail(
                pid=row["pid"],
                usename=row.get("usename"),
                application_name=row.get("application_name"),
                client_addr=row.get("client_addr"),
                client_port=row.get("client_port"),
                state=row.get("state"),
                wait_event_type=row.get("wait_event_type"),
                wait_event=row.get("wait_event"),
                backend_start=row.get("backend_start"),
                xact_start=row.get("xact_start"),
                query_start=row.get("query_start"),
                state_change=row.get("state_change"),
                backend_type=row.get("backend_type"),
            )
            for row in rows
        ]
    except PermissionDenied:
        logger.warning("Permission denied for connection details")
        return []
    except Exception as e:
        logger.error("Error fetching connection details: %s", e)
        return []


async def collect_all_activity_data(
    client: "PostgresClient",
    long_running_threshold_seconds: int = DEFAULT_LONG_RUNNING_THRESHOLD_SECONDS,
) -> ActivitySnapshot:
    """Collect all activity data in one batch.

    Args:
        client: PostgresClient instance.
        long_running_threshold_seconds: Threshold for long-running queries.

    Returns:
        ActivitySnapshot with all collected data.
    """
    snapshot = ActivitySnapshot()

    snapshot.connections = await collect_connections_summary(client)
    snapshot.long_running_queries = await collect_long_running_queries(
        client, long_running_threshold_seconds
    )
    snapshot.blocking_queries = await collect_blocking_queries(client)
    snapshot.lock_summary = await collect_lock_summary(client)
    snapshot.lock_details = await collect_lock_details(client)
    snapshot.waiting_queries = await collect_waiting_queries(client)
    snapshot.idle_in_transaction = await collect_idle_in_transaction(client)

    return snapshot
