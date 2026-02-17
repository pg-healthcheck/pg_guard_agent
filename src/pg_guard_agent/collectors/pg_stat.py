"""PostgreSQL pg_stat_* view collectors."""

from pg_guard_agent.collectors.base import BaseCollector, CollectorResult


class PgStatDatabaseCollector(BaseCollector):
    """Collector for pg_stat_database view."""

    name = "pg_stat_database"

    async def collect(self) -> CollectorResult:
        """Collect database-level statistics."""
        query = """
            SELECT
                datid,
                datname,
                numbackends,
                xact_commit,
                xact_rollback,
                blks_read,
                blks_hit,
                tup_returned,
                tup_fetched,
                tup_inserted,
                tup_updated,
                tup_deleted,
                conflicts,
                temp_files,
                temp_bytes,
                deadlocks,
                checksum_failures,
                checksum_last_failure,
                blk_read_time,
                blk_write_time,
                session_time,
                active_time,
                idle_in_transaction_time,
                sessions,
                sessions_abandoned,
                sessions_fatal,
                sessions_killed,
                stats_reset
            FROM pg_stat_database
            WHERE datname = current_database()
        """
        rows = await self._db.fetch(query)
        data = [self._serialize_row(row) for row in rows]
        return CollectorResult(collector_name=self.name, data=data)


class PgStatActivityCollector(BaseCollector):
    """Collector for pg_stat_activity view."""

    name = "pg_stat_activity"

    async def collect(self) -> CollectorResult:
        """Collect current session activity statistics."""
        query = """
            SELECT
                datid,
                datname,
                pid,
                leader_pid,
                usesysid,
                usename,
                application_name,
                client_addr::text,
                client_hostname,
                client_port,
                backend_start,
                xact_start,
                query_start,
                state_change,
                wait_event_type,
                wait_event,
                state,
                backend_xid::text,
                backend_xmin::text,
                query_id,
                LEFT(query, 1000) as query,
                backend_type
            FROM pg_stat_activity
            WHERE datname = current_database()
              AND pid != pg_backend_pid()
        """
        rows = await self._db.fetch(query)
        data = [self._serialize_row(row) for row in rows]
        return CollectorResult(collector_name=self.name, data=data)


class PgStatUserTablesCollector(BaseCollector):
    """Collector for pg_stat_user_tables view."""

    name = "pg_stat_user_tables"

    async def collect(self) -> CollectorResult:
        """Collect user table statistics."""
        query = """
            SELECT
                relid,
                schemaname,
                relname,
                seq_scan,
                seq_tup_read,
                idx_scan,
                idx_tup_fetch,
                n_tup_ins,
                n_tup_upd,
                n_tup_del,
                n_tup_hot_upd,
                n_live_tup,
                n_dead_tup,
                n_mod_since_analyze,
                n_ins_since_vacuum,
                last_vacuum,
                last_autovacuum,
                last_analyze,
                last_autoanalyze,
                vacuum_count,
                autovacuum_count,
                analyze_count,
                autoanalyze_count
            FROM pg_stat_user_tables
            ORDER BY schemaname, relname
        """
        rows = await self._db.fetch(query)
        data = [self._serialize_row(row) for row in rows]
        return CollectorResult(collector_name=self.name, data=data)


class PgStatStatementsCollector(BaseCollector):
    """Collector for pg_stat_statements extension view."""

    name = "pg_stat_statements"

    async def collect(self) -> CollectorResult:
        """Collect query statistics from pg_stat_statements.

        Note: Requires pg_stat_statements extension to be installed and loaded.
        """
        # Check if extension is available
        check_query = """
            SELECT EXISTS (
                SELECT 1 FROM pg_extension WHERE extname = 'pg_stat_statements'
            ) as exists
        """
        result = await self._db.fetchrow(check_query)
        if not result or not result.get("exists"):
            return CollectorResult(collector_name=self.name, data=[])

        query = """
            SELECT
                userid,
                dbid,
                toplevel,
                queryid,
                LEFT(query, 1000) as query,
                plans,
                total_plan_time,
                min_plan_time,
                max_plan_time,
                mean_plan_time,
                calls,
                total_exec_time,
                min_exec_time,
                max_exec_time,
                mean_exec_time,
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
                wal_bytes
            FROM pg_stat_statements
            WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
            ORDER BY total_exec_time DESC
            LIMIT 100
        """
        rows = await self._db.fetch(query)
        data = [self._serialize_row(row) for row in rows]
        return CollectorResult(collector_name=self.name, data=data)
