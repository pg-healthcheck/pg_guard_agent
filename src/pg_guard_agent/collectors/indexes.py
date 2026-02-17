"""Index statistics and bloat collector module.

Collects index statistics, bloat estimation, usage analysis,
and duplicate index detection from PostgreSQL system views.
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

# Index statistics
SQL_INDEX_STATS = """
SELECT
    s.schemaname,
    s.relname,
    s.indexrelname,
    s.idx_scan,
    s.idx_tup_read,
    s.idx_tup_fetch,
    pg_relation_size(s.indexrelid) AS index_size_bytes,
    pg_table_size(s.relid) AS table_size_bytes,
    pg_get_indexdef(s.indexrelid) AS indexdef
FROM pg_stat_user_indexes s
JOIN pg_index i ON s.indexrelid = i.indexrelid
WHERE s.schemaname NOT IN ('pg_catalog', 'information_schema')
ORDER BY pg_relation_size(s.indexrelid) DESC
LIMIT 200
"""

# Index bloat estimation based on dead tuple ratio
SQL_INDEX_BLOAT_ESTIMATE = """
WITH index_stats AS (
    SELECT
        schemaname,
        relname,
        indexrelname,
        pg_relation_size(indexrelid) AS index_size_bytes,
        COALESCE(
            (SELECT n_dead_tup::float / NULLIF(n_live_tup + n_dead_tup, 0)
             FROM pg_stat_user_tables t
             WHERE t.schemaname = s.schemaname AND t.relname = s.relname),
            0
        ) AS dead_ratio
    FROM pg_stat_user_indexes s
    WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
      AND pg_relation_size(indexrelid) > 1048576
)
SELECT
    schemaname,
    relname,
    indexrelname,
    index_size_bytes,
    (index_size_bytes * LEAST(dead_ratio * 1.5, 0.9))::bigint AS estimated_bloat_bytes,
    LEAST(dead_ratio * 1.5, 0.9) AS bloat_ratio
FROM index_stats
WHERE dead_ratio > 0.2
ORDER BY estimated_bloat_bytes DESC
LIMIT 50
"""

# Detailed bloat estimation using pg_stats
SQL_INDEX_BLOAT_DETAILED = """
WITH constants AS (
    SELECT
        current_setting('block_size')::integer AS bs,
        CASE WHEN substring(version(), 12, 3) IN ('8.0','8.1','8.2') THEN 27 ELSE 23 END AS hdr,
        CASE WHEN version() ~ 'mingw32' OR version() ~ '64-bit' THEN 8 ELSE 4 END AS ma
),
index_aligned AS (
    SELECT
        nspname AS schemaname,
        tblname AS relname,
        idxname AS indexrelname,
        bs * (relpages)::bigint AS real_size,
        bs * (
            CEIL(
                CASE
                    WHEN reltuples > 0
                    THEN reltuples / (
                        (bs - 24) /
                        GREATEST(
                            (CASE WHEN avg_width > 0 THEN avg_width ELSE 10 END) + 8,
                            1
                        )
                    )
                    ELSE 0
                END
            )
        )::bigint AS estimated_size
    FROM (
        SELECT
            n.nspname,
            ct.relname AS tblname,
            ci.relname AS idxname,
            ci.relpages,
            ci.reltuples,
            COALESCE(SUM(s.avg_width), 10) AS avg_width
        FROM pg_class ci
        JOIN pg_namespace n ON n.oid = ci.relnamespace
        JOIN pg_index i ON i.indexrelid = ci.oid
        JOIN pg_class ct ON ct.oid = i.indrelid
        LEFT JOIN pg_stats s ON s.schemaname = n.nspname
            AND s.tablename = ct.relname
            AND s.attname = ANY(
                SELECT a.attname
                FROM pg_attribute a
                WHERE a.attrelid = ci.oid AND a.attnum > 0
            )
        WHERE ci.relkind = 'i'
          AND n.nspname NOT IN ('pg_catalog', 'information_schema')
        GROUP BY n.nspname, ct.relname, ci.relname, ci.relpages, ci.reltuples
    ) x,
    constants
    WHERE relpages > 0
)
SELECT
    schemaname,
    relname,
    indexrelname,
    real_size AS index_size_bytes,
    GREATEST(real_size - estimated_size, 0) AS estimated_bloat_bytes,
    CASE
        WHEN real_size > 0 THEN GREATEST((real_size - estimated_size)::float / real_size, 0)
        ELSE 0
    END AS bloat_ratio
FROM index_aligned
WHERE real_size > 1048576
  AND (real_size - estimated_size) > 524288
ORDER BY (real_size - estimated_size) DESC
LIMIT 50
"""

# Index usage summary with usage categories
SQL_INDEX_USAGE_SUMMARY = """
SELECT
    schemaname,
    relname,
    indexrelname,
    idx_scan,
    idx_tup_read,
    idx_tup_fetch,
    pg_size_pretty(pg_relation_size(indexrelid)) AS index_size,
    pg_relation_size(indexrelid) AS index_size_bytes,
    CASE
        WHEN idx_scan = 0 THEN 'unused'
        WHEN idx_scan < 10 THEN 'rarely_used'
        WHEN idx_scan < 100 THEN 'low_usage'
        ELSE 'active'
    END AS usage_category
FROM pg_stat_user_indexes
WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
ORDER BY
    CASE
        WHEN idx_scan = 0 THEN 1
        WHEN idx_scan < 10 THEN 2
        ELSE 3
    END,
    pg_relation_size(indexrelid) DESC
LIMIT 100
"""

# Duplicate index detection
SQL_DUPLICATE_INDEXES = """
WITH index_cols AS (
    SELECT
        n.nspname AS schemaname,
        ct.relname AS table_name,
        ci.relname AS index_name,
        pg_get_indexdef(ci.oid) AS index_def,
        array_agg(a.attname ORDER BY array_position(i.indkey, a.attnum)) AS columns,
        pg_relation_size(ci.oid) AS index_size
    FROM pg_index i
    JOIN pg_class ci ON ci.oid = i.indexrelid
    JOIN pg_class ct ON ct.oid = i.indrelid
    JOIN pg_namespace n ON n.oid = ci.relnamespace
    JOIN pg_attribute a ON a.attrelid = ct.oid AND a.attnum = ANY(i.indkey)
    WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
      AND ci.relkind = 'i'
    GROUP BY n.nspname, ct.relname, ci.relname, ci.oid, i.indkey
)
SELECT
    a.schemaname,
    a.table_name,
    a.index_name,
    a.columns AS index_columns,
    a.index_size,
    b.index_name AS duplicate_of,
    b.columns AS duplicate_columns
FROM index_cols a
JOIN index_cols b ON a.schemaname = b.schemaname
    AND a.table_name = b.table_name
    AND a.index_name < b.index_name
    AND (
        a.columns = b.columns
        OR (
            array_length(a.columns, 1) < array_length(b.columns, 1)
            AND a.columns = b.columns[1:array_length(a.columns, 1)]
        )
    )
ORDER BY a.schemaname, a.table_name, a.index_name
"""

# Index bloat from vacuum_sql (simple version)
SQL_INDEX_BLOAT_SIMPLE = """
SELECT
    schemaname,
    relname,
    indexrelname AS index_name,
    pg_relation_size(indexrelid) AS index_bytes,
    idx_scan AS index_scans,
    idx_tup_read,
    idx_tup_fetch,
    CASE
        WHEN idx_scan = 0 AND pg_relation_size(indexrelid) > 1024 * 1024
        THEN true
        ELSE false
    END AS potentially_unused
FROM pg_stat_user_indexes
ORDER BY pg_relation_size(indexrelid) DESC
LIMIT 50
"""

# Tables with high sequential scan activity (missing index candidates)
SQL_HIGH_SEQ_SCAN_TABLES = """
SELECT
    schemaname,
    relname,
    seq_scan,
    seq_tup_read,
    idx_scan,
    idx_tup_fetch,
    seq_tup_read / NULLIF(seq_scan, 0) AS avg_rows_per_seq_scan
FROM pg_stat_user_tables
WHERE seq_scan > 100
  AND seq_tup_read / NULLIF(seq_scan, 0) > 1000
ORDER BY seq_tup_read DESC
LIMIT 20
"""


# -----------------------------------------------------------------------------
# Pydantic Models
# -----------------------------------------------------------------------------


class IndexStats(BaseModel):
    """Index statistics."""

    schemaname: str
    relname: str
    indexrelname: str
    idx_scan: int = 0
    idx_tup_read: int = 0
    idx_tup_fetch: int = 0
    index_size_bytes: int = 0
    table_size_bytes: int = 0
    indexdef: str | None = None


class IndexBloatEstimate(BaseModel):
    """Index bloat estimation."""

    schemaname: str
    relname: str
    indexrelname: str
    index_size_bytes: int = 0
    estimated_bloat_bytes: int = 0
    bloat_ratio: float = 0.0


class IndexUsageSummary(BaseModel):
    """Index usage summary with category."""

    schemaname: str
    relname: str
    indexrelname: str
    idx_scan: int = 0
    idx_tup_read: int = 0
    idx_tup_fetch: int = 0
    index_size: str | None = None
    index_size_bytes: int = 0
    usage_category: str = "unknown"


class DuplicateIndex(BaseModel):
    """Duplicate or redundant index."""

    schemaname: str
    table_name: str
    index_name: str
    index_columns: list[str] = Field(default_factory=list)
    index_size: int = 0
    duplicate_of: str
    duplicate_columns: list[str] = Field(default_factory=list)


class IndexBloatSimple(BaseModel):
    """Simple index bloat/usage info."""

    schemaname: str
    relname: str
    index_name: str
    index_bytes: int = 0
    index_scans: int = 0
    idx_tup_read: int = 0
    idx_tup_fetch: int = 0
    potentially_unused: bool = False


class HighSeqScanTable(BaseModel):
    """Table with high sequential scan activity (missing index candidate)."""

    schemaname: str
    relname: str
    seq_scan: int = 0
    seq_tup_read: int = 0
    idx_scan: int | None = None
    idx_tup_fetch: int | None = None
    avg_rows_per_seq_scan: int | None = None


class IndexSnapshot(BaseModel):
    """Full snapshot of index data."""

    collected_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    index_stats: list[IndexStats] = Field(default_factory=list)
    bloat_estimates: list[IndexBloatEstimate] = Field(default_factory=list)
    usage_summary: list[IndexUsageSummary] = Field(default_factory=list)
    duplicate_indexes: list[DuplicateIndex] = Field(default_factory=list)
    simple_bloat: list[IndexBloatSimple] = Field(default_factory=list)
    high_seq_scan_tables: list[HighSeqScanTable] = Field(default_factory=list)


# -----------------------------------------------------------------------------
# Collector Functions
# -----------------------------------------------------------------------------


async def collect_index_stats(client: "PostgresClient") -> list[IndexStats]:
    """Collect index statistics.

    Args:
        client: PostgresClient instance.

    Returns:
        List of IndexStats. Empty list on error.
    """
    try:
        rows = await client.fetch(SQL_INDEX_STATS)
        return [
            IndexStats(
                schemaname=row["schemaname"],
                relname=row["relname"],
                indexrelname=row["indexrelname"],
                idx_scan=row.get("idx_scan", 0) or 0,
                idx_tup_read=row.get("idx_tup_read", 0) or 0,
                idx_tup_fetch=row.get("idx_tup_fetch", 0) or 0,
                index_size_bytes=row.get("index_size_bytes", 0) or 0,
                table_size_bytes=row.get("table_size_bytes", 0) or 0,
                indexdef=row.get("indexdef"),
            )
            for row in rows
        ]
    except PermissionDenied:
        logger.warning("Permission denied for pg_stat_user_indexes")
        return []
    except Exception as e:
        logger.error("Error fetching index stats: %s", e)
        return []


async def collect_index_bloat_estimate(client: "PostgresClient") -> list[IndexBloatEstimate]:
    """Collect index bloat estimation based on dead tuple ratio.

    Args:
        client: PostgresClient instance.

    Returns:
        List of IndexBloatEstimate. Empty list on error.
    """
    try:
        rows = await client.fetch(SQL_INDEX_BLOAT_ESTIMATE)
        return [
            IndexBloatEstimate(
                schemaname=row["schemaname"],
                relname=row["relname"],
                indexrelname=row["indexrelname"],
                index_size_bytes=row.get("index_size_bytes", 0) or 0,
                estimated_bloat_bytes=row.get("estimated_bloat_bytes", 0) or 0,
                bloat_ratio=float(row.get("bloat_ratio", 0) or 0),
            )
            for row in rows
        ]
    except PermissionDenied:
        logger.warning("Permission denied for index bloat estimate")
        return []
    except Exception as e:
        logger.error("Error fetching index bloat estimate: %s", e)
        return []


async def collect_index_bloat_detailed(client: "PostgresClient") -> list[IndexBloatEstimate]:
    """Collect detailed index bloat estimation using pg_stats.

    More accurate but slower than the simple estimate.

    Args:
        client: PostgresClient instance.

    Returns:
        List of IndexBloatEstimate. Empty list on error.
    """
    try:
        rows = await client.fetch(SQL_INDEX_BLOAT_DETAILED)
        return [
            IndexBloatEstimate(
                schemaname=row["schemaname"],
                relname=row["relname"],
                indexrelname=row["indexrelname"],
                index_size_bytes=row.get("index_size_bytes", 0) or 0,
                estimated_bloat_bytes=row.get("estimated_bloat_bytes", 0) or 0,
                bloat_ratio=float(row.get("bloat_ratio", 0) or 0),
            )
            for row in rows
        ]
    except PermissionDenied:
        logger.warning("Permission denied for detailed index bloat")
        return []
    except Exception as e:
        logger.error("Error fetching detailed index bloat: %s", e)
        return []


async def collect_index_usage_summary(client: "PostgresClient") -> list[IndexUsageSummary]:
    """Collect index usage summary with usage categories.

    Args:
        client: PostgresClient instance.

    Returns:
        List of IndexUsageSummary. Empty list on error.
    """
    try:
        rows = await client.fetch(SQL_INDEX_USAGE_SUMMARY)
        return [
            IndexUsageSummary(
                schemaname=row["schemaname"],
                relname=row["relname"],
                indexrelname=row["indexrelname"],
                idx_scan=row.get("idx_scan", 0) or 0,
                idx_tup_read=row.get("idx_tup_read", 0) or 0,
                idx_tup_fetch=row.get("idx_tup_fetch", 0) or 0,
                index_size=row.get("index_size"),
                index_size_bytes=row.get("index_size_bytes", 0) or 0,
                usage_category=row.get("usage_category", "unknown") or "unknown",
            )
            for row in rows
        ]
    except PermissionDenied:
        logger.warning("Permission denied for index usage summary")
        return []
    except Exception as e:
        logger.error("Error fetching index usage summary: %s", e)
        return []


async def collect_duplicate_indexes(client: "PostgresClient") -> list[DuplicateIndex]:
    """Detect duplicate or redundant indexes.

    Args:
        client: PostgresClient instance.

    Returns:
        List of DuplicateIndex. Empty list on error.
    """
    try:
        rows = await client.fetch(SQL_DUPLICATE_INDEXES)
        return [
            DuplicateIndex(
                schemaname=row["schemaname"],
                table_name=row["table_name"],
                index_name=row["index_name"],
                index_columns=list(row.get("index_columns", []) or []),
                index_size=row.get("index_size", 0) or 0,
                duplicate_of=row["duplicate_of"],
                duplicate_columns=list(row.get("duplicate_columns", []) or []),
            )
            for row in rows
        ]
    except PermissionDenied:
        logger.warning("Permission denied for duplicate index detection")
        return []
    except Exception as e:
        logger.error("Error detecting duplicate indexes: %s", e)
        return []


async def collect_index_bloat_simple(client: "PostgresClient") -> list[IndexBloatSimple]:
    """Collect simple index bloat and usage info.

    Args:
        client: PostgresClient instance.

    Returns:
        List of IndexBloatSimple. Empty list on error.
    """
    try:
        rows = await client.fetch(SQL_INDEX_BLOAT_SIMPLE)
        return [
            IndexBloatSimple(
                schemaname=row["schemaname"],
                relname=row["relname"],
                index_name=row["index_name"],
                index_bytes=row.get("index_bytes", 0) or 0,
                index_scans=row.get("index_scans", 0) or 0,
                idx_tup_read=row.get("idx_tup_read", 0) or 0,
                idx_tup_fetch=row.get("idx_tup_fetch", 0) or 0,
                potentially_unused=row.get("potentially_unused", False) or False,
            )
            for row in rows
        ]
    except PermissionDenied:
        logger.warning("Permission denied for simple index bloat")
        return []
    except Exception as e:
        logger.error("Error fetching simple index bloat: %s", e)
        return []


async def collect_high_seq_scan_tables(client: "PostgresClient") -> list[HighSeqScanTable]:
    """Collect tables with high sequential scan activity.

    These are candidates for missing indexes.

    Args:
        client: PostgresClient instance.

    Returns:
        List of HighSeqScanTable. Empty list on error.
    """
    try:
        rows = await client.fetch(SQL_HIGH_SEQ_SCAN_TABLES)
        return [
            HighSeqScanTable(
                schemaname=row["schemaname"],
                relname=row["relname"],
                seq_scan=row.get("seq_scan", 0) or 0,
                seq_tup_read=row.get("seq_tup_read", 0) or 0,
                idx_scan=row.get("idx_scan"),
                idx_tup_fetch=row.get("idx_tup_fetch"),
                avg_rows_per_seq_scan=row.get("avg_rows_per_seq_scan"),
            )
            for row in rows
        ]
    except PermissionDenied:
        logger.warning("Permission denied for high seq scan tables")
        return []
    except Exception as e:
        logger.error("Error fetching high seq scan tables: %s", e)
        return []


async def collect_all_index_data(client: "PostgresClient") -> IndexSnapshot:
    """Collect all index data in one batch.

    Args:
        client: PostgresClient instance.

    Returns:
        IndexSnapshot with all collected data.
    """
    snapshot = IndexSnapshot()

    snapshot.index_stats = await collect_index_stats(client)
    snapshot.bloat_estimates = await collect_index_bloat_estimate(client)
    snapshot.usage_summary = await collect_index_usage_summary(client)
    snapshot.duplicate_indexes = await collect_duplicate_indexes(client)
    snapshot.simple_bloat = await collect_index_bloat_simple(client)
    snapshot.high_seq_scan_tables = await collect_high_seq_scan_tables(client)

    return snapshot
