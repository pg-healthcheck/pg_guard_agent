"""Table statistics and vacuum collector module.

Collects table statistics, dead tuple info, vacuum timing, bloat estimation,
and transaction ID wraparound risk from PostgreSQL system views.
"""

import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from pg_guard_agent.db import PostgresClient

from pg_guard_agent.db.errors import PermissionDenied

logger = logging.getLogger(__name__)

# -----------------------------------------------------------------------------
# SQL Queries
# -----------------------------------------------------------------------------

# Top tables by total size with vacuum info
SQL_TOP_TABLES_BY_SIZE = """
SELECT
    schemaname,
    relname,
    pg_total_relation_size(format('%I.%I', schemaname, relname)::regclass) AS total_bytes,
    n_live_tup,
    n_dead_tup,
    last_vacuum,
    last_autovacuum,
    last_analyze,
    last_autoanalyze
FROM pg_stat_user_tables
ORDER BY pg_total_relation_size(format('%I.%I', schemaname, relname)::regclass) DESC
LIMIT 50
"""

# Dead tuples / vacuum candidates
SQL_DEAD_TUPLES = """
SELECT
    schemaname,
    relname,
    n_live_tup,
    n_dead_tup,
    CASE
        WHEN n_live_tup > 0 THEN ROUND((n_dead_tup::numeric / n_live_tup) * 100, 2)
        ELSE 0
    END AS dead_tuple_ratio,
    last_vacuum,
    last_autovacuum,
    last_analyze,
    last_autoanalyze
FROM pg_stat_user_tables
WHERE n_dead_tup > 0
ORDER BY n_dead_tup DESC
LIMIT 50
"""

# Comprehensive table bloat stats
SQL_TABLE_BLOAT_STATS = """
WITH table_stats AS (
    SELECT
        schemaname,
        relname,
        n_live_tup,
        n_dead_tup,
        n_tup_ins,
        n_tup_upd,
        n_tup_del,
        n_tup_hot_upd,
        last_vacuum,
        last_autovacuum,
        last_analyze,
        last_autoanalyze,
        vacuum_count,
        autovacuum_count,
        analyze_count,
        autoanalyze_count,
        n_mod_since_analyze
    FROM pg_stat_user_tables
),
table_sizes AS (
    SELECT
        n.nspname AS schemaname,
        c.relname,
        pg_total_relation_size(c.oid) AS total_bytes,
        pg_relation_size(c.oid) AS table_bytes,
        pg_indexes_size(c.oid) AS index_bytes,
        c.reltuples::bigint AS estimated_rows
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind = 'r'
      AND n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
),
autovacuum_settings AS (
    SELECT
        (SELECT setting::float FROM pg_settings WHERE name = 'autovacuum_vacuum_threshold') AS base_threshold,
        (SELECT setting::float FROM pg_settings WHERE name = 'autovacuum_vacuum_scale_factor') AS scale_factor,
        (SELECT setting::float FROM pg_settings WHERE name = 'autovacuum_analyze_threshold') AS analyze_threshold,
        (SELECT setting::float FROM pg_settings WHERE name = 'autovacuum_analyze_scale_factor') AS analyze_scale_factor
)
SELECT
    ts.schemaname,
    ts.relname,
    COALESCE(sz.total_bytes, 0) AS total_bytes,
    COALESCE(sz.table_bytes, 0) AS table_bytes,
    COALESCE(sz.index_bytes, 0) AS index_bytes,
    ts.n_live_tup,
    ts.n_dead_tup,
    CASE
        WHEN ts.n_live_tup + ts.n_dead_tup > 0
        THEN ROUND((ts.n_dead_tup::numeric / (ts.n_live_tup + ts.n_dead_tup)) * 100, 2)
        ELSE 0
    END AS dead_tuple_pct,
    ts.n_tup_ins,
    ts.n_tup_upd,
    ts.n_tup_del,
    ts.n_tup_hot_upd,
    CASE
        WHEN ts.n_tup_upd > 0
        THEN ROUND((ts.n_tup_hot_upd::numeric / ts.n_tup_upd) * 100, 2)
        ELSE 0
    END AS hot_update_pct,
    ts.last_vacuum,
    ts.last_autovacuum,
    ts.last_analyze,
    ts.last_autoanalyze,
    ts.vacuum_count,
    ts.autovacuum_count,
    ts.analyze_count,
    ts.autoanalyze_count,
    ts.n_mod_since_analyze,
    CASE
        WHEN ts.n_dead_tup > (av.base_threshold + (av.scale_factor * ts.n_live_tup))
        THEN true
        ELSE false
    END AS needs_vacuum,
    CASE
        WHEN ts.n_mod_since_analyze > (av.analyze_threshold + (av.analyze_scale_factor * ts.n_live_tup))
        THEN true
        ELSE false
    END AS needs_analyze,
    EXTRACT(EPOCH FROM (now() - COALESCE(ts.last_autovacuum, ts.last_vacuum))) / 86400.0 AS days_since_vacuum,
    EXTRACT(EPOCH FROM (now() - COALESCE(ts.last_autoanalyze, ts.last_analyze))) / 86400.0 AS days_since_analyze
FROM table_stats ts
LEFT JOIN table_sizes sz ON sz.schemaname = ts.schemaname AND sz.relname = ts.relname
CROSS JOIN autovacuum_settings av
WHERE ts.schemaname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
ORDER BY ts.n_dead_tup DESC
LIMIT 100
"""

# Transaction ID wraparound risk
SQL_TRANSACTION_ID_WRAPAROUND = """
WITH settings AS (
    SELECT
        (SELECT setting::bigint FROM pg_settings WHERE name = 'autovacuum_freeze_max_age') AS freeze_max_age,
        2147483647 AS max_xid
),
table_ages AS (
    SELECT
        n.nspname AS schemaname,
        c.relname,
        age(c.relfrozenxid) AS xid_age,
        c.relfrozenxid::text::bigint AS frozen_xid
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind IN ('r', 't')
      AND n.nspname NOT IN ('pg_catalog', 'information_schema')
)
SELECT
    ta.schemaname,
    ta.relname,
    ta.xid_age,
    ta.frozen_xid,
    s.freeze_max_age,
    s.max_xid,
    ROUND((ta.xid_age::numeric / s.max_xid) * 100, 2) AS pct_towards_wraparound,
    ROUND((ta.xid_age::numeric / s.freeze_max_age) * 100, 2) AS pct_towards_forced_vacuum,
    CASE
        WHEN ta.xid_age > s.freeze_max_age * 0.95 THEN 'critical'
        WHEN ta.xid_age > s.freeze_max_age * 0.75 THEN 'warning'
        WHEN ta.xid_age > s.freeze_max_age * 0.5 THEN 'elevated'
        ELSE 'healthy'
    END AS wraparound_risk
FROM table_ages ta
CROSS JOIN settings s
ORDER BY ta.xid_age DESC
LIMIT 50
"""

# Database-level XID status
SQL_DATABASE_XID_STATUS = """
SELECT
    datname,
    age(datfrozenxid) AS db_xid_age,
    datfrozenxid::text::bigint AS db_frozen_xid,
    (SELECT setting::bigint FROM pg_settings WHERE name = 'autovacuum_freeze_max_age') AS freeze_max_age
FROM pg_database
WHERE datname NOT IN ('template0')
ORDER BY age(datfrozenxid) DESC
"""

# Currently running vacuum processes
SQL_RUNNING_VACUUMS = """
SELECT
    pid,
    COALESCE(NULLIF(application_name, ''), 'autovacuum') AS application_name,
    query,
    state,
    EXTRACT(EPOCH FROM (now() - query_start)) * 1000 AS runtime_ms,
    wait_event_type,
    wait_event
FROM pg_stat_activity
WHERE query ILIKE '%vacuum%'
  AND pid != pg_backend_pid()
  AND state != 'idle'
ORDER BY query_start
"""

# Vacuum progress (PostgreSQL 9.6+)
SQL_VACUUM_PROGRESS = """
SELECT
    p.pid,
    a.query,
    p.relid::regclass::text AS table_name,
    p.phase,
    p.heap_blks_total,
    p.heap_blks_scanned,
    p.heap_blks_vacuumed,
    p.index_vacuum_count,
    p.max_dead_tuples,
    p.num_dead_tuples,
    CASE
        WHEN p.heap_blks_total > 0
        THEN ROUND((p.heap_blks_scanned::numeric / p.heap_blks_total) * 100, 2)
        ELSE 0
    END AS progress_pct
FROM pg_stat_progress_vacuum p
JOIN pg_stat_activity a ON a.pid = p.pid
"""

# Maintenance summary
SQL_MAINTENANCE_SUMMARY = """
SELECT
    COUNT(*) AS total_tables,
    SUM(CASE WHEN n_dead_tup > 10000 THEN 1 ELSE 0 END) AS tables_with_high_dead_tuples,
    SUM(n_dead_tup) AS total_dead_tuples,
    SUM(n_live_tup) AS total_live_tuples,
    SUM(CASE WHEN last_vacuum IS NULL AND last_autovacuum IS NULL THEN 1 ELSE 0 END) AS never_vacuumed,
    SUM(CASE WHEN last_analyze IS NULL AND last_autoanalyze IS NULL THEN 1 ELSE 0 END) AS never_analyzed,
    SUM(CASE
        WHEN EXTRACT(EPOCH FROM (now() - COALESCE(last_autovacuum, last_vacuum))) > 86400 * 7
        THEN 1 ELSE 0
    END) AS not_vacuumed_7_days,
    AVG(
        CASE
            WHEN n_live_tup + n_dead_tup > 0
            THEN (n_dead_tup::numeric / (n_live_tup + n_dead_tup)) * 100
            ELSE 0
        END
    ) AS avg_dead_tuple_pct
FROM pg_stat_user_tables
WHERE schemaname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
"""

# Database size
SQL_DATABASE_SIZE = """
SELECT pg_database_size(current_database()) AS db_size_bytes
"""

# Table statistics (basic view for index advisor)
SQL_TABLE_STATS = """
SELECT
    schemaname,
    relname,
    n_live_tup,
    n_dead_tup,
    seq_scan,
    seq_tup_read,
    idx_scan,
    idx_tup_fetch,
    last_vacuum,
    last_analyze,
    pg_table_size(schemaname || '.' || relname) AS table_size_bytes
FROM pg_stat_user_tables
WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
ORDER BY seq_scan DESC
LIMIT 100
"""


# -----------------------------------------------------------------------------
# Pydantic Models
# -----------------------------------------------------------------------------


class TableSizeInfo(BaseModel):
    """Table size and vacuum info."""

    schemaname: str
    relname: str
    total_bytes: int = 0
    n_live_tup: int = 0
    n_dead_tup: int = 0
    last_vacuum: datetime | None = None
    last_autovacuum: datetime | None = None
    last_analyze: datetime | None = None
    last_autoanalyze: datetime | None = None


class DeadTupleInfo(BaseModel):
    """Dead tuple information for a table."""

    schemaname: str
    relname: str
    n_live_tup: int = 0
    n_dead_tup: int = 0
    dead_tuple_ratio: float = 0.0
    last_vacuum: datetime | None = None
    last_autovacuum: datetime | None = None
    last_analyze: datetime | None = None
    last_autoanalyze: datetime | None = None


class TableBloatStats(BaseModel):
    """Comprehensive table bloat statistics."""

    schemaname: str
    relname: str
    total_bytes: int = 0
    table_bytes: int = 0
    index_bytes: int = 0
    n_live_tup: int = 0
    n_dead_tup: int = 0
    dead_tuple_pct: float = 0.0
    n_tup_ins: int = 0
    n_tup_upd: int = 0
    n_tup_del: int = 0
    n_tup_hot_upd: int = 0
    hot_update_pct: float = 0.0
    last_vacuum: datetime | None = None
    last_autovacuum: datetime | None = None
    last_analyze: datetime | None = None
    last_autoanalyze: datetime | None = None
    vacuum_count: int = 0
    autovacuum_count: int = 0
    analyze_count: int = 0
    autoanalyze_count: int = 0
    n_mod_since_analyze: int = 0
    needs_vacuum: bool = False
    needs_analyze: bool = False
    days_since_vacuum: float | None = None
    days_since_analyze: float | None = None


class XidWraparoundInfo(BaseModel):
    """Transaction ID wraparound risk for a table."""

    schemaname: str
    relname: str
    xid_age: int = 0
    frozen_xid: int = 0
    freeze_max_age: int = 0
    max_xid: int = 2147483647
    pct_towards_wraparound: float = 0.0
    pct_towards_forced_vacuum: float = 0.0
    wraparound_risk: str = "healthy"


class DatabaseXidStatus(BaseModel):
    """Database-level transaction ID status."""

    datname: str
    db_xid_age: int = 0
    db_frozen_xid: int = 0
    freeze_max_age: int = 0


class RunningVacuum(BaseModel):
    """Currently running vacuum process."""

    pid: int
    application_name: str
    query: str | None = None
    state: str | None = None
    runtime_ms: float = 0.0
    wait_event_type: str | None = None
    wait_event: str | None = None


class VacuumProgress(BaseModel):
    """Vacuum operation progress."""

    pid: int
    query: str | None = None
    table_name: str | None = None
    phase: str | None = None
    heap_blks_total: int = 0
    heap_blks_scanned: int = 0
    heap_blks_vacuumed: int = 0
    index_vacuum_count: int = 0
    max_dead_tuples: int = 0
    num_dead_tuples: int = 0
    progress_pct: float = 0.0


class MaintenanceSummary(BaseModel):
    """Overall table maintenance summary."""

    total_tables: int = 0
    tables_with_high_dead_tuples: int = 0
    total_dead_tuples: int = 0
    total_live_tuples: int = 0
    never_vacuumed: int = 0
    never_analyzed: int = 0
    not_vacuumed_7_days: int = 0
    avg_dead_tuple_pct: float = 0.0


class TableStats(BaseModel):
    """Basic table statistics for index advisor."""

    schemaname: str
    relname: str
    n_live_tup: int = 0
    n_dead_tup: int = 0
    seq_scan: int = 0
    seq_tup_read: int = 0
    idx_scan: int | None = None
    idx_tup_fetch: int | None = None
    last_vacuum: datetime | None = None
    last_analyze: datetime | None = None
    table_size_bytes: int = 0


class TableVacuumSnapshot(BaseModel):
    """Full snapshot of table and vacuum data."""

    collected_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    db_size_bytes: int = 0
    top_tables: list[TableSizeInfo] = Field(default_factory=list)
    dead_tuples: list[DeadTupleInfo] = Field(default_factory=list)
    bloat_stats: list[TableBloatStats] = Field(default_factory=list)
    xid_wraparound: list[XidWraparoundInfo] = Field(default_factory=list)
    db_xid_status: list[DatabaseXidStatus] = Field(default_factory=list)
    running_vacuums: list[RunningVacuum] = Field(default_factory=list)
    vacuum_progress: list[VacuumProgress] = Field(default_factory=list)
    maintenance_summary: MaintenanceSummary | None = None


# -----------------------------------------------------------------------------
# Collector Functions
# -----------------------------------------------------------------------------


async def collect_database_size(client: "PostgresClient") -> int:
    """Collect current database size in bytes.

    Args:
        client: PostgresClient instance.

    Returns:
        Database size in bytes.
    """
    try:
        result = await client.fetchval(SQL_DATABASE_SIZE)
        return result or 0
    except Exception as e:
        logger.error("Error fetching database size: %s", e)
        return 0


async def collect_top_tables(client: "PostgresClient") -> list[TableSizeInfo]:
    """Collect top tables by size with vacuum info.

    Args:
        client: PostgresClient instance.

    Returns:
        List of TableSizeInfo. Empty list on error.
    """
    try:
        rows = await client.fetch(SQL_TOP_TABLES_BY_SIZE)
        return [
            TableSizeInfo(
                schemaname=row["schemaname"],
                relname=row["relname"],
                total_bytes=row.get("total_bytes", 0) or 0,
                n_live_tup=row.get("n_live_tup", 0) or 0,
                n_dead_tup=row.get("n_dead_tup", 0) or 0,
                last_vacuum=row.get("last_vacuum"),
                last_autovacuum=row.get("last_autovacuum"),
                last_analyze=row.get("last_analyze"),
                last_autoanalyze=row.get("last_autoanalyze"),
            )
            for row in rows
        ]
    except PermissionDenied:
        logger.warning("Permission denied for pg_stat_user_tables")
        return []
    except Exception as e:
        logger.error("Error fetching top tables: %s", e)
        return []


async def collect_dead_tuples(client: "PostgresClient") -> list[DeadTupleInfo]:
    """Collect tables with dead tuples (vacuum candidates).

    Args:
        client: PostgresClient instance.

    Returns:
        List of DeadTupleInfo. Empty list on error.
    """
    try:
        rows = await client.fetch(SQL_DEAD_TUPLES)
        return [
            DeadTupleInfo(
                schemaname=row["schemaname"],
                relname=row["relname"],
                n_live_tup=row.get("n_live_tup", 0) or 0,
                n_dead_tup=row.get("n_dead_tup", 0) or 0,
                dead_tuple_ratio=float(row.get("dead_tuple_ratio", 0) or 0),
                last_vacuum=row.get("last_vacuum"),
                last_autovacuum=row.get("last_autovacuum"),
                last_analyze=row.get("last_analyze"),
                last_autoanalyze=row.get("last_autoanalyze"),
            )
            for row in rows
        ]
    except PermissionDenied:
        logger.warning("Permission denied for pg_stat_user_tables")
        return []
    except Exception as e:
        logger.error("Error fetching dead tuples: %s", e)
        return []


async def collect_bloat_stats(client: "PostgresClient") -> list[TableBloatStats]:
    """Collect comprehensive table bloat statistics.

    Args:
        client: PostgresClient instance.

    Returns:
        List of TableBloatStats. Empty list on error.
    """
    try:
        rows = await client.fetch(SQL_TABLE_BLOAT_STATS)
        return [
            TableBloatStats(
                schemaname=row["schemaname"],
                relname=row["relname"],
                total_bytes=row.get("total_bytes", 0) or 0,
                table_bytes=row.get("table_bytes", 0) or 0,
                index_bytes=row.get("index_bytes", 0) or 0,
                n_live_tup=row.get("n_live_tup", 0) or 0,
                n_dead_tup=row.get("n_dead_tup", 0) or 0,
                dead_tuple_pct=float(row.get("dead_tuple_pct", 0) or 0),
                n_tup_ins=row.get("n_tup_ins", 0) or 0,
                n_tup_upd=row.get("n_tup_upd", 0) or 0,
                n_tup_del=row.get("n_tup_del", 0) or 0,
                n_tup_hot_upd=row.get("n_tup_hot_upd", 0) or 0,
                hot_update_pct=float(row.get("hot_update_pct", 0) or 0),
                last_vacuum=row.get("last_vacuum"),
                last_autovacuum=row.get("last_autovacuum"),
                last_analyze=row.get("last_analyze"),
                last_autoanalyze=row.get("last_autoanalyze"),
                vacuum_count=row.get("vacuum_count", 0) or 0,
                autovacuum_count=row.get("autovacuum_count", 0) or 0,
                analyze_count=row.get("analyze_count", 0) or 0,
                autoanalyze_count=row.get("autoanalyze_count", 0) or 0,
                n_mod_since_analyze=row.get("n_mod_since_analyze", 0) or 0,
                needs_vacuum=row.get("needs_vacuum", False) or False,
                needs_analyze=row.get("needs_analyze", False) or False,
                days_since_vacuum=row.get("days_since_vacuum"),
                days_since_analyze=row.get("days_since_analyze"),
            )
            for row in rows
        ]
    except PermissionDenied:
        logger.warning("Permission denied for table bloat stats")
        return []
    except Exception as e:
        logger.error("Error fetching table bloat stats: %s", e)
        return []


async def collect_xid_wraparound(client: "PostgresClient") -> list[XidWraparoundInfo]:
    """Collect transaction ID wraparound risk data.

    Args:
        client: PostgresClient instance.

    Returns:
        List of XidWraparoundInfo. Empty list on error.
    """
    try:
        rows = await client.fetch(SQL_TRANSACTION_ID_WRAPAROUND)
        return [
            XidWraparoundInfo(
                schemaname=row["schemaname"],
                relname=row["relname"],
                xid_age=row.get("xid_age", 0) or 0,
                frozen_xid=row.get("frozen_xid", 0) or 0,
                freeze_max_age=row.get("freeze_max_age", 0) or 0,
                max_xid=row.get("max_xid", 2147483647) or 2147483647,
                pct_towards_wraparound=float(row.get("pct_towards_wraparound", 0) or 0),
                pct_towards_forced_vacuum=float(row.get("pct_towards_forced_vacuum", 0) or 0),
                wraparound_risk=row.get("wraparound_risk", "healthy") or "healthy",
            )
            for row in rows
        ]
    except PermissionDenied:
        logger.warning("Permission denied for XID wraparound stats")
        return []
    except Exception as e:
        logger.error("Error fetching XID wraparound stats: %s", e)
        return []


async def collect_database_xid_status(client: "PostgresClient") -> list[DatabaseXidStatus]:
    """Collect database-level transaction ID status.

    Args:
        client: PostgresClient instance.

    Returns:
        List of DatabaseXidStatus. Empty list on error.
    """
    try:
        rows = await client.fetch(SQL_DATABASE_XID_STATUS)
        return [
            DatabaseXidStatus(
                datname=row["datname"],
                db_xid_age=row.get("db_xid_age", 0) or 0,
                db_frozen_xid=row.get("db_frozen_xid", 0) or 0,
                freeze_max_age=row.get("freeze_max_age", 0) or 0,
            )
            for row in rows
        ]
    except PermissionDenied:
        logger.warning("Permission denied for database XID stats")
        return []
    except Exception as e:
        logger.error("Error fetching database XID stats: %s", e)
        return []


async def collect_running_vacuums(client: "PostgresClient") -> list[RunningVacuum]:
    """Collect currently running vacuum processes.

    Args:
        client: PostgresClient instance.

    Returns:
        List of RunningVacuum. Empty list on error.
    """
    try:
        rows = await client.fetch(SQL_RUNNING_VACUUMS)
        return [
            RunningVacuum(
                pid=row["pid"],
                application_name=row.get("application_name", "autovacuum") or "autovacuum",
                query=row.get("query"),
                state=row.get("state"),
                runtime_ms=float(row.get("runtime_ms", 0) or 0),
                wait_event_type=row.get("wait_event_type"),
                wait_event=row.get("wait_event"),
            )
            for row in rows
        ]
    except PermissionDenied:
        logger.warning("Permission denied for running vacuums")
        return []
    except Exception as e:
        logger.error("Error fetching running vacuums: %s", e)
        return []


async def collect_vacuum_progress(client: "PostgresClient") -> list[VacuumProgress]:
    """Collect progress of currently running vacuum operations.

    Args:
        client: PostgresClient instance.

    Returns:
        List of VacuumProgress. Empty list on error.
    """
    try:
        rows = await client.fetch(SQL_VACUUM_PROGRESS)
        return [
            VacuumProgress(
                pid=row["pid"],
                query=row.get("query"),
                table_name=row.get("table_name"),
                phase=row.get("phase"),
                heap_blks_total=row.get("heap_blks_total", 0) or 0,
                heap_blks_scanned=row.get("heap_blks_scanned", 0) or 0,
                heap_blks_vacuumed=row.get("heap_blks_vacuumed", 0) or 0,
                index_vacuum_count=row.get("index_vacuum_count", 0) or 0,
                max_dead_tuples=row.get("max_dead_tuples", 0) or 0,
                num_dead_tuples=row.get("num_dead_tuples", 0) or 0,
                progress_pct=float(row.get("progress_pct", 0) or 0),
            )
            for row in rows
        ]
    except PermissionDenied:
        logger.warning("Permission denied for vacuum progress")
        return []
    except Exception as e:
        # pg_stat_progress_vacuum may not exist in older PG versions
        logger.debug("Vacuum progress not available: %s", e)
        return []


async def collect_maintenance_summary(client: "PostgresClient") -> MaintenanceSummary | None:
    """Collect overall table maintenance summary.

    Args:
        client: PostgresClient instance.

    Returns:
        MaintenanceSummary or None on error.
    """
    try:
        row = await client.fetchrow(SQL_MAINTENANCE_SUMMARY)
        if row:
            return MaintenanceSummary(
                total_tables=row.get("total_tables", 0) or 0,
                tables_with_high_dead_tuples=row.get("tables_with_high_dead_tuples", 0) or 0,
                total_dead_tuples=row.get("total_dead_tuples", 0) or 0,
                total_live_tuples=row.get("total_live_tuples", 0) or 0,
                never_vacuumed=row.get("never_vacuumed", 0) or 0,
                never_analyzed=row.get("never_analyzed", 0) or 0,
                not_vacuumed_7_days=row.get("not_vacuumed_7_days", 0) or 0,
                avg_dead_tuple_pct=float(row.get("avg_dead_tuple_pct", 0) or 0),
            )
        return None
    except PermissionDenied:
        logger.warning("Permission denied for maintenance summary")
        return None
    except Exception as e:
        logger.error("Error fetching maintenance summary: %s", e)
        return None


async def collect_table_stats(client: "PostgresClient") -> list[TableStats]:
    """Collect basic table statistics for index advisor.

    Args:
        client: PostgresClient instance.

    Returns:
        List of TableStats. Empty list on error.
    """
    try:
        rows = await client.fetch(SQL_TABLE_STATS)
        return [
            TableStats(
                schemaname=row["schemaname"],
                relname=row["relname"],
                n_live_tup=row.get("n_live_tup", 0) or 0,
                n_dead_tup=row.get("n_dead_tup", 0) or 0,
                seq_scan=row.get("seq_scan", 0) or 0,
                seq_tup_read=row.get("seq_tup_read", 0) or 0,
                idx_scan=row.get("idx_scan"),
                idx_tup_fetch=row.get("idx_tup_fetch"),
                last_vacuum=row.get("last_vacuum"),
                last_analyze=row.get("last_analyze"),
                table_size_bytes=row.get("table_size_bytes", 0) or 0,
            )
            for row in rows
        ]
    except PermissionDenied:
        logger.warning("Permission denied for table stats")
        return []
    except Exception as e:
        logger.error("Error fetching table stats: %s", e)
        return []


async def collect_all_table_data(client: "PostgresClient") -> TableVacuumSnapshot:
    """Collect all table and vacuum data in one batch.

    Args:
        client: PostgresClient instance.

    Returns:
        TableVacuumSnapshot with all collected data.
    """
    snapshot = TableVacuumSnapshot()

    snapshot.db_size_bytes = await collect_database_size(client)
    snapshot.top_tables = await collect_top_tables(client)
    snapshot.dead_tuples = await collect_dead_tuples(client)
    snapshot.bloat_stats = await collect_bloat_stats(client)
    snapshot.xid_wraparound = await collect_xid_wraparound(client)
    snapshot.db_xid_status = await collect_database_xid_status(client)
    snapshot.running_vacuums = await collect_running_vacuums(client)
    snapshot.vacuum_progress = await collect_vacuum_progress(client)
    snapshot.maintenance_summary = await collect_maintenance_summary(client)

    return snapshot
