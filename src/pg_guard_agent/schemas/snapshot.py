"""Pydantic models for the agent snapshot payload.

These models define the structure of data sent from the PG Guard agent
to the backend API. They mirror what the backend's collector expects
when storing fallback snapshots and pg_stat_statements data.
"""

from datetime import UTC, datetime

from pydantic import BaseModel, Field


# -----------------------------------------------------------------------------
# Query Statistics (pg_stat_statements)
# -----------------------------------------------------------------------------


class QueryStatRow(BaseModel):
    """Single row from pg_stat_statements.

    Maps to the backend's SnapshotRow and QueryStatsSnapshot models.
    """

    queryid: int | None = None
    calls: int = 0
    total_exec_time_ms: float = 0.0
    mean_exec_time_ms: float = 0.0
    rows: int = 0
    shared_blks_read: int = 0
    shared_blks_hit: int = 0
    temp_blks_written: int = 0
    query_text: str | None = None


# -----------------------------------------------------------------------------
# Connection Summary
# -----------------------------------------------------------------------------


class ConnectionSummary(BaseModel):
    """Connection counts by state.

    Maps to backend's FallbackMetrics connection fields.
    """

    total: int = 0
    max_connections: int = 0
    active: int = 0
    idle: int = 0
    idle_in_transaction: int = 0
    idle_in_transaction_aborted: int = 0
    fastpath_function_call: int = 0
    disabled: int = 0
    other: int = 0


# -----------------------------------------------------------------------------
# Activity / Long Running Queries
# -----------------------------------------------------------------------------


class ActivityRow(BaseModel):
    """Long-running query information from pg_stat_activity.

    Maps to backend's FallbackActivityRow model.
    """

    pid: int
    usename: str | None = None
    application_name: str | None = None
    state: str | None = None
    runtime_ms: float = 0.0
    wait_event_type: str | None = None
    wait_event: str | None = None
    query_preview: str | None = None


# -----------------------------------------------------------------------------
# Lock / Blocking Queries
# -----------------------------------------------------------------------------


class LockRow(BaseModel):
    """Blocking/blocked query pair from pg_locks.

    Maps to backend's FallbackLockRow model.
    """

    blocked_pid: int
    blocker_pid: int
    blocked_runtime_ms: float = 0.0
    blocker_runtime_ms: float = 0.0
    blocked_query_preview: str | None = None
    blocker_query_preview: str | None = None


# -----------------------------------------------------------------------------
# Table Statistics
# -----------------------------------------------------------------------------


class TableStatRow(BaseModel):
    """Table statistics from pg_stat_user_tables.

    Maps to backend's FallbackTableRow model.
    """

    schemaname: str
    relname: str
    total_bytes: int = 0
    n_live_tup: int = 0
    n_dead_tup: int = 0
    last_vacuum: datetime | None = None
    last_autovacuum: datetime | None = None
    last_analyze: datetime | None = None
    last_autoanalyze: datetime | None = None


# -----------------------------------------------------------------------------
# Index Statistics
# -----------------------------------------------------------------------------


class IndexStatRow(BaseModel):
    """Index statistics from pg_stat_user_indexes.

    Provides index usage and size information for monitoring.
    """

    schemaname: str
    relname: str
    indexrelname: str
    idx_scan: int = 0
    idx_tup_read: int = 0
    idx_tup_fetch: int = 0
    index_size_bytes: int = 0
    table_size_bytes: int = 0
    indexdef: str | None = None


# -----------------------------------------------------------------------------
# Vacuum Statistics
# -----------------------------------------------------------------------------


class VacuumStatRow(BaseModel):
    """Vacuum and bloat statistics for a table.

    Combines data from pg_stat_user_tables with autovacuum thresholds
    to provide vacuum health information.
    """

    schemaname: str
    relname: str
    total_bytes: int = 0
    table_bytes: int = 0
    index_bytes: int = 0
    n_live_tup: int = 0
    n_dead_tup: int = 0
    dead_tuple_pct: float = 0.0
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


# -----------------------------------------------------------------------------
# Top-Level Agent Snapshot
# -----------------------------------------------------------------------------


class AgentSnapshot(BaseModel):
    """Complete snapshot payload sent from agent to backend.

    This is the top-level model that contains all collected data from
    the monitored PostgreSQL instance. The backend API expects this
    structure when receiving agent push requests.

    Attributes:
        agent_version: Version of the PG Guard agent.
        instance_key: Unique key derived from the agent key (identifies the instance).
        captured_at: Timestamp when the snapshot was captured (UTC).
        pgss_available: Whether pg_stat_statements was readable.
        db_size_bytes: Total database size in bytes.
        query_stats: Query statistics from pg_stat_statements (None if unavailable).
        connections: Connection counts grouped by state.
        long_running_queries: Queries exceeding the long-running threshold.
        blocking_queries: Current blocking/blocked query pairs.
        table_stats: Top tables by size with tuple counts.
        index_stats: Index usage and size statistics.
        vacuum_stats: Vacuum health and bloat information.
    """

    agent_version: str
    instance_key: str
    captured_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    pgss_available: bool = False
    db_size_bytes: int = 0

    # pg_stat_statements data (None if not available/readable)
    query_stats: list[QueryStatRow] | None = None

    # Activity and connection data
    connections: ConnectionSummary = Field(default_factory=ConnectionSummary)
    long_running_queries: list[ActivityRow] = Field(default_factory=list)
    blocking_queries: list[LockRow] = Field(default_factory=list)

    # Table and index statistics
    table_stats: list[TableStatRow] = Field(default_factory=list)
    index_stats: list[IndexStatRow] = Field(default_factory=list)
    vacuum_stats: list[VacuumStatRow] = Field(default_factory=list)

    class Config:
        """Pydantic configuration."""

        json_encoders = {
            datetime: lambda v: v.isoformat() if v else None,
        }
