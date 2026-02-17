"""Integration tests for the collector module.

These tests require a running PostgreSQL instance with pg_stat_statements.
Run with: docker compose -f docker-compose.test.yml up -d

Usage:
    pytest tests/test_collector_integration.py -v

Skip if no database:
    pytest -v -m "not integration"
"""

import os

import pytest

from pg_guard_agent.collector import (
    PGSS_WARMING_UP_THRESHOLD,
    InstanceStatus,
    collect_with_client,
)
from pg_guard_agent.db import PostgresClient


# Test database configuration (matches docker-compose.test.yml)
TEST_DB_CONFIG = {
    "host": os.getenv("PG_HOST", "localhost"),
    "port": int(os.getenv("PG_PORT", "5433")),
    "database": os.getenv("PG_DATABASE", "pgguard_test"),
    "username": os.getenv("PG_USER", "pgguard_test"),
    "password": os.getenv("PG_PASSWORD", "pgguard_test_pass"),
    "sslmode": os.getenv("PG_SSLMODE", "disable"),
}


def get_test_client() -> PostgresClient:
    """Create a test database client (not connected)."""
    return PostgresClient(
        host=TEST_DB_CONFIG["host"],
        port=TEST_DB_CONFIG["port"],
        dbname=TEST_DB_CONFIG["database"],
        username=TEST_DB_CONFIG["username"],
        password=TEST_DB_CONFIG["password"],
        sslmode=TEST_DB_CONFIG["sslmode"],
    )


async def is_db_available() -> bool:
    """Check if test database is available."""
    client = get_test_client()
    try:
        await client.connect()
        await client.close()
        return True
    except Exception:
        return False


async def warm_up_pgss() -> None:
    """Generate enough activity to get past WARMING_UP threshold.
    
    This runs varied queries multiple times to ensure pg_stat_statements
    has data and total_calls > PGSS_WARMING_UP_THRESHOLD.
    """
    client = get_test_client()
    await client.connect()
    
    # Run varied queries enough times to exceed the threshold
    queries = [
        "SELECT 1",
        "SELECT COUNT(*) FROM test_users",
        "SELECT COUNT(*) FROM test_orders",
        "SELECT * FROM test_users LIMIT 5",
        "SELECT * FROM test_orders WHERE status = 'pending' LIMIT 5",
    ]
    
    # Run each query multiple times to exceed PGSS_WARMING_UP_THRESHOLD
    iterations = (PGSS_WARMING_UP_THRESHOLD // len(queries)) + 3
    for _ in range(iterations):
        for query in queries:
            try:
                await client.fetch(query)
            except Exception:
                # Tables might not exist yet
                pass
    
    await client.close()


async def setup_test_tables() -> None:
    """Create test tables if they don't exist (for fresh databases)."""
    client = get_test_client()
    await client.connect()
    
    setup_sql = """
    -- Create test tables if they don't exist
    CREATE TABLE IF NOT EXISTS test_users (
        id SERIAL PRIMARY KEY,
        username VARCHAR(100) NOT NULL,
        email VARCHAR(255) NOT NULL,
        created_at TIMESTAMP DEFAULT NOW()
    );
    
    CREATE TABLE IF NOT EXISTS test_orders (
        id SERIAL PRIMARY KEY,
        user_id INTEGER REFERENCES test_users(id),
        total_amount DECIMAL(10, 2),
        status VARCHAR(50),
        created_at TIMESTAMP DEFAULT NOW()
    );
    
    -- Insert sample data if empty
    INSERT INTO test_users (username, email) 
    SELECT 'user_' || i, 'user_' || i || '@example.com'
    FROM generate_series(1, 50) AS i
    ON CONFLICT DO NOTHING;
    
    INSERT INTO test_orders (user_id, total_amount, status)
    SELECT 
        (i % 50) + 1,
        (random() * 1000)::decimal(10,2),
        CASE (i % 4) 
            WHEN 0 THEN 'pending'
            WHEN 1 THEN 'processing'
            WHEN 2 THEN 'shipped'
            ELSE 'delivered'
        END
    FROM generate_series(1, 200) AS i
    ON CONFLICT DO NOTHING;
    
    -- Analyze for stats
    ANALYZE test_users;
    ANALYZE test_orders;
    """
    
    try:
        await client.execute(setup_sql)
    except Exception:
        # Might fail on managed databases - that's ok if init.sql ran
        pass
    
    await client.close()


# -----------------------------------------------------------------------------
# Fixtures
# -----------------------------------------------------------------------------

# Track if we've already warmed up (module-level state)
_db_warmed_up = False


@pytest.fixture
async def db_ready() -> bool:
    """Fixture that ensures DB is ready with data.
    
    Uses module-level flag to only warm up once per test session.
    """
    global _db_warmed_up
    
    if not await is_db_available():
        pytest.skip(
            "Test database not available. Run: docker compose -f docker-compose.test.yml up -d"
        )
        return False
    
    # Only warm up once per session
    if not _db_warmed_up:
        await setup_test_tables()
        await warm_up_pgss()
        _db_warmed_up = True
    
    return True


@pytest.fixture
async def db_client(db_ready: bool) -> PostgresClient:
    """Create a connected database client for individual tests."""
    client = get_test_client()
    await client.connect()
    yield client
    await client.close()


# Mark all tests in this module as integration tests
pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
]


# -----------------------------------------------------------------------------
# Tests
# -----------------------------------------------------------------------------


class TestCollectorIntegration:
    """Integration tests for collector against real PostgreSQL."""

    async def test_collect_with_client_success(self, db_ready: bool) -> None:
        """Test full collection cycle returns valid snapshot."""
        result = await collect_with_client(
            host=TEST_DB_CONFIG["host"],
            port=TEST_DB_CONFIG["port"],
            database=TEST_DB_CONFIG["database"],
            username=TEST_DB_CONFIG["username"],
            password=TEST_DB_CONFIG["password"],
            instance_id="test-instance",
            sslmode=TEST_DB_CONFIG["sslmode"],
        )

        assert result.success is True
        assert result.snapshot is not None
        assert result.snapshot.instance_id == "test-instance"
        assert result.error is None

    async def test_collection_status_ok_after_warmup(self, db_ready: bool) -> None:
        """Test that collection returns OK status after database is warmed up."""
        result = await collect_with_client(
            host=TEST_DB_CONFIG["host"],
            port=TEST_DB_CONFIG["port"],
            database=TEST_DB_CONFIG["database"],
            username=TEST_DB_CONFIG["username"],
            password=TEST_DB_CONFIG["password"],
            instance_id="test-instance",
            sslmode=TEST_DB_CONFIG["sslmode"],
        )

        assert result.success is True
        # After warm_up_pgss(), status should be OK (not WARMING_UP)
        assert result.snapshot.status.status == InstanceStatus.OK
        assert result.snapshot.status.pgss_available is True

    async def test_pgss_statements_collected(self, db_ready: bool) -> None:
        """Test that pg_stat_statements data is collected after warmup."""
        result = await collect_with_client(
            host=TEST_DB_CONFIG["host"],
            port=TEST_DB_CONFIG["port"],
            database=TEST_DB_CONFIG["database"],
            username=TEST_DB_CONFIG["username"],
            password=TEST_DB_CONFIG["password"],
            instance_id="test-instance",
            sslmode=TEST_DB_CONFIG["sslmode"],
        )

        assert result.success is True
        assert result.snapshot.statements is not None
        # Should have statements after warmup
        assert len(result.snapshot.statements.statements) > 0
        
        # Total calls should exceed threshold
        total_calls = sum(s.calls for s in result.snapshot.statements.statements)
        assert total_calls >= PGSS_WARMING_UP_THRESHOLD

    async def test_activity_data_collected(self, db_ready: bool) -> None:
        """Test that activity stats are collected."""
        result = await collect_with_client(
            host=TEST_DB_CONFIG["host"],
            port=TEST_DB_CONFIG["port"],
            database=TEST_DB_CONFIG["database"],
            username=TEST_DB_CONFIG["username"],
            password=TEST_DB_CONFIG["password"],
            instance_id="test-instance",
            sslmode=TEST_DB_CONFIG["sslmode"],
        )

        assert result.success is True
        assert result.snapshot.activity is not None
        assert result.snapshot.activity.connections is not None
        # Should have at least 1 connection (our own during collection)
        assert result.snapshot.activity.connections.total >= 1
        assert result.snapshot.activity.connections.max_connections > 0

    async def test_table_data_collected(self, db_ready: bool) -> None:
        """Test that table stats are collected."""
        result = await collect_with_client(
            host=TEST_DB_CONFIG["host"],
            port=TEST_DB_CONFIG["port"],
            database=TEST_DB_CONFIG["database"],
            username=TEST_DB_CONFIG["username"],
            password=TEST_DB_CONFIG["password"],
            instance_id="test-instance",
            sslmode=TEST_DB_CONFIG["sslmode"],
        )

        assert result.success is True
        assert result.snapshot.tables is not None
        # Test tables should exist after setup
        assert len(result.snapshot.tables.top_tables) > 0
        table_names = [t.relname for t in result.snapshot.tables.top_tables]
        assert "test_users" in table_names or "test_orders" in table_names

    async def test_index_data_collected(self, db_ready: bool) -> None:
        """Test that index stats are collected."""
        result = await collect_with_client(
            host=TEST_DB_CONFIG["host"],
            port=TEST_DB_CONFIG["port"],
            database=TEST_DB_CONFIG["database"],
            username=TEST_DB_CONFIG["username"],
            password=TEST_DB_CONFIG["password"],
            instance_id="test-instance",
            sslmode=TEST_DB_CONFIG["sslmode"],
        )

        assert result.success is True
        assert result.snapshot.indexes is not None
        # Should have indexes (at least primary keys from test tables)
        assert len(result.snapshot.indexes.index_stats) > 0

    async def test_metadata_collected(self, db_ready: bool) -> None:
        """Test that database metadata is collected."""
        result = await collect_with_client(
            host=TEST_DB_CONFIG["host"],
            port=TEST_DB_CONFIG["port"],
            database=TEST_DB_CONFIG["database"],
            username=TEST_DB_CONFIG["username"],
            password=TEST_DB_CONFIG["password"],
            instance_id="test-instance",
            sslmode=TEST_DB_CONFIG["sslmode"],
        )

        assert result.success is True
        assert result.snapshot.metadata is not None
        assert result.snapshot.metadata.pg_version is not None
        assert "PostgreSQL" in result.snapshot.metadata.pg_version
        assert result.snapshot.metadata.pgss_version is not None

    async def test_snapshot_serializable(self, db_ready: bool) -> None:
        """Test that snapshot can be serialized to JSON."""
        result = await collect_with_client(
            host=TEST_DB_CONFIG["host"],
            port=TEST_DB_CONFIG["port"],
            database=TEST_DB_CONFIG["database"],
            username=TEST_DB_CONFIG["username"],
            password=TEST_DB_CONFIG["password"],
            instance_id="test-instance",
            sslmode=TEST_DB_CONFIG["sslmode"],
        )

        assert result.success is True
        # Should serialize without errors
        json_data = result.snapshot.model_dump(mode="json")
        assert "instance_id" in json_data
        assert "status" in json_data
        assert "collected_at" in json_data
        assert "statements" in json_data
        assert "activity" in json_data
        assert "tables" in json_data
        assert "indexes" in json_data


class TestCollectorErrorHandling:
    """Tests for collector error handling (no db_ready needed)."""

    async def test_connection_failed_returns_proper_status(self) -> None:
        """Test that connection failure returns proper error."""
        result = await collect_with_client(
            host="nonexistent.host.invalid",
            port=5432,
            database="test",
            username="test",
            password="test",
            instance_id="test-instance",
            sslmode="disable",
        )

        assert result.success is False
        assert result.error is not None
        # Should still have a snapshot with CONNECTION_FAILED status
        if result.snapshot:
            assert result.snapshot.status.status == InstanceStatus.CONNECTION_FAILED

    async def test_wrong_password_fails(self) -> None:
        """Test that wrong credentials return proper error."""
        if not await is_db_available():
            pytest.skip("Test database not available")

        result = await collect_with_client(
            host=TEST_DB_CONFIG["host"],
            port=TEST_DB_CONFIG["port"],
            database=TEST_DB_CONFIG["database"],
            username=TEST_DB_CONFIG["username"],
            password="wrong_password_12345",
            instance_id="test-instance",
            sslmode=TEST_DB_CONFIG["sslmode"],
        )

        assert result.success is False
        assert result.error is not None


class TestCollectorColdStart:
    """Tests specifically for cold-start / empty database scenarios.
    
    These tests verify the collector handles a freshly started database
    with empty pg_stat_statements correctly (returns WARMING_UP status).
    """

    async def test_empty_pgss_returns_warming_up(self) -> None:
        """Test that empty pg_stat_statements returns WARMING_UP status.
        
        Note: This test is tricky to run in isolation because we can't easily
        reset pg_stat_statements without superuser. We check the logic instead.
        """
        if not await is_db_available():
            pytest.skip("Test database not available")
        
        # Reset pg_stat_statements if we have permission
        client = get_test_client()
        await client.connect()
        
        try:
            await client.execute("SELECT pg_stat_statements_reset()")
        except Exception:
            # No permission to reset - skip this test
            await client.close()
            pytest.skip("Cannot reset pg_stat_statements (needs superuser)")
        
        await client.close()
        
        # Now collect - should return WARMING_UP since we just reset
        result = await collect_with_client(
            host=TEST_DB_CONFIG["host"],
            port=TEST_DB_CONFIG["port"],
            database=TEST_DB_CONFIG["database"],
            username=TEST_DB_CONFIG["username"],
            password=TEST_DB_CONFIG["password"],
            instance_id="test-instance",
            sslmode=TEST_DB_CONFIG["sslmode"],
        )
        
        assert result.success is True
        # After reset, should be WARMING_UP (not enough calls yet)
        assert result.snapshot.status.status == InstanceStatus.WARMING_UP
        assert result.snapshot.status.pgss_available is True
        
        # Re-warm for other tests
        await warm_up_pgss()
