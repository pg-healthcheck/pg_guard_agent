#!/usr/bin/env python3
"""
Manual test script for pg-guard-agent against local PostgreSQL.

This script runs a single collection cycle and prints the results.
Useful for verifying the agent works before deployment.

Usage:
    # Start test PostgreSQL first:
    docker compose -f docker-compose.test.yml up -d

    # Run this script:
    python scripts/test_local.py

    # With custom settings:
    PG_HOST=localhost PG_PORT=5433 python scripts/test_local.py
"""

import asyncio
import json
import os
import sys
from pathlib import Path

# Add src to path for running without installing
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from pg_guard_agent.collector import collect_with_client
from pg_guard_agent.db import PostgresClient


# Default test configuration (matches docker-compose.test.yml)
DEFAULT_CONFIG = {
    "host": os.getenv("PG_HOST", "localhost"),
    "port": int(os.getenv("PG_PORT", "5433")),
    "database": os.getenv("PG_DATABASE", "pgguard_test"),
    "username": os.getenv("PG_USER", "pgguard_test"),
    "password": os.getenv("PG_PASSWORD", "pgguard_test_pass"),
    "sslmode": os.getenv("PG_SSLMODE", "disable"),  # Disable SSL for local testing
}


def print_section(title: str) -> None:
    """Print a section header."""
    print(f"\n{'=' * 60}")
    print(f"  {title}")
    print("=" * 60)


def print_subsection(title: str) -> None:
    """Print a subsection header."""
    print(f"\n  {title}")
    print("  " + "-" * 40)


async def test_connection() -> bool:
    """Test basic PostgreSQL connection."""
    print_section("Testing Connection")
    
    client = PostgresClient(
        host=DEFAULT_CONFIG["host"],
        port=DEFAULT_CONFIG["port"],
        dbname=DEFAULT_CONFIG["database"],
        username=DEFAULT_CONFIG["username"],
        password=DEFAULT_CONFIG["password"],
        sslmode=DEFAULT_CONFIG["sslmode"],
    )
    
    try:
        await client.connect()
        version = await client.fetchval("SELECT version()")
        print(f"  ✓ Connected successfully")
        print(f"  PostgreSQL: {version[:60]}...")
        await client.close()
        return True
    except Exception as e:
        print(f"  ✗ Connection failed: {e}")
        print(f"\n  Make sure PostgreSQL is running:")
        print(f"    docker compose -f docker-compose.test.yml up -d")
        return False


async def test_collection() -> None:
    """Run a full collection cycle and display results."""
    print_section("Running Collection")
    
    result = await collect_with_client(
        host=DEFAULT_CONFIG["host"],
        port=DEFAULT_CONFIG["port"],
        database=DEFAULT_CONFIG["database"],
        username=DEFAULT_CONFIG["username"],
        password=DEFAULT_CONFIG["password"],
        instance_id="test-instance-001",
        sslmode=DEFAULT_CONFIG["sslmode"],
    )
    
    if not result.success:
        print(f"  ✗ Collection failed: {result.error}")
        return
    
    snapshot = result.snapshot
    print(f"  ✓ Collection successful")
    
    # Status
    print_subsection("Status")
    print(f"    Status: {snapshot.status.status.value}")
    print(f"    Message: {snapshot.status.message}")
    print(f"    PGSS Available: {snapshot.status.pgss_available}")
    
    # Metadata
    print_subsection("Database Metadata")
    if snapshot.metadata.pg_version:
        print(f"    PostgreSQL: {snapshot.metadata.pg_version[:60]}...")
    if snapshot.metadata.pgss_version:
        print(f"    pg_stat_statements: v{snapshot.metadata.pgss_version}")
    
    # Statements
    print_subsection("pg_stat_statements")
    if snapshot.statements and snapshot.statements.statements:
        statements = snapshot.statements.statements
        print(f"    Total statements: {len(statements)}")
        if statements:
            total_calls = sum(s.calls for s in statements)
            total_time = sum(s.total_exec_time_ms for s in statements)
            print(f"    Total calls: {total_calls:,}")
            print(f"    Total time: {total_time:.2f} ms")
            
            # Top 3 by calls
            print("\n    Top 3 queries by calls:")
            for i, stmt in enumerate(sorted(statements, key=lambda x: x.calls, reverse=True)[:3], 1):
                query = stmt.query_text or ""
                query_preview = (query[:50] + "...") if len(query) > 50 else query
                print(f"      {i}. [{stmt.calls:,} calls] {query_preview}")
    else:
        print("    No statements collected (extension may be warming up)")
    
    # Activity
    print_subsection("Activity")
    if snapshot.activity:
        conn = snapshot.activity.connections
        print(f"    Total connections: {conn.total} (max: {conn.max_connections})")
        print(f"    Active: {conn.active}, Idle: {conn.idle}")
        print(f"    Idle in transaction: {conn.idle_in_transaction}")
        if snapshot.activity.waiting_queries:
            print(f"    Waiting queries: {len(snapshot.activity.waiting_queries)}")
        if snapshot.activity.long_running_queries:
            print(f"    Long-running queries: {len(snapshot.activity.long_running_queries)}")
    
    # Tables
    print_subsection("Table Stats")
    if snapshot.tables and snapshot.tables.top_tables:
        tables = snapshot.tables.top_tables
        print(f"    Tables tracked: {len(tables)}")
        for t in tables[:5]:
            size_mb = t.total_bytes / (1024 * 1024)
            print(f"      - {t.schemaname}.{t.relname}: {t.n_live_tup:,} rows, {size_mb:.2f} MB")
    
    # Indexes
    print_subsection("Index Stats")
    if snapshot.indexes and snapshot.indexes.index_stats:
        indexes = snapshot.indexes.index_stats
        print(f"    Indexes tracked: {len(indexes)}")
        unused = [idx for idx in indexes if idx.idx_scan == 0]
        if unused:
            print(f"    Unused indexes: {len(unused)}")
        for idx in indexes[:5]:
            print(f"      - {idx.indexrelname}: {idx.idx_scan} scans")
    
    # JSON output option
    print_section("JSON Output (truncated)")
    json_output = snapshot.model_dump(mode="json")
    # Remove large arrays for display
    if "statements" in json_output and json_output["statements"]:
        json_output["statements"]["statements"] = f"[{len(snapshot.statements.statements)} items]"
    if "tables" in json_output and json_output["tables"]:
        json_output["tables"]["top_tables"] = f"[{len(snapshot.tables.top_tables)} items]"
    if "indexes" in json_output and json_output["indexes"]:
        json_output["indexes"]["index_stats"] = f"[{len(snapshot.indexes.index_stats)} items]"
    
    print(json.dumps(json_output, indent=2, default=str)[:2000])
    print("\n  ... (truncated)")


async def generate_activity() -> None:
    """Generate some database activity for testing."""
    print_section("Generating Test Activity")
    
    client = PostgresClient(
        host=DEFAULT_CONFIG["host"],
        port=DEFAULT_CONFIG["port"],
        dbname=DEFAULT_CONFIG["database"],
        username=DEFAULT_CONFIG["username"],
        password=DEFAULT_CONFIG["password"],
        sslmode=DEFAULT_CONFIG["sslmode"],
    )
    
    try:
        await client.connect()
        
        # Run some queries
        queries = [
            "SELECT COUNT(*) FROM test_users",
            "SELECT COUNT(*) FROM test_orders WHERE status = 'pending'",
            "SELECT u.username, COUNT(o.id) FROM test_users u JOIN test_orders o ON u.id = o.user_id GROUP BY u.username LIMIT 10",
            "SELECT AVG(total_amount), MAX(total_amount), MIN(total_amount) FROM test_orders",
            "SELECT * FROM test_orders ORDER BY created_at DESC LIMIT 20",
        ]
        
        for i, query in enumerate(queries, 1):
            await client.fetch(query)
            print(f"  ✓ Query {i}/{len(queries)} executed")
        
        print(f"\n  Generated {len(queries)} queries")
        await client.close()
        
    except Exception as e:
        print(f"  ✗ Activity generation failed: {e}")


async def main() -> None:
    """Main entry point."""
    print("\n" + "=" * 60)
    print("  PG Guard Agent - Local Test")
    print("=" * 60)
    print(f"\n  Target: {DEFAULT_CONFIG['host']}:{DEFAULT_CONFIG['port']}/{DEFAULT_CONFIG['database']}")
    print(f"  User: {DEFAULT_CONFIG['username']}")
    
    # Test connection first
    if not await test_connection():
        sys.exit(1)
    
    # Generate some activity
    await generate_activity()
    
    # Run collection
    await test_collection()
    
    print("\n" + "=" * 60)
    print("  Test Complete!")
    print("=" * 60 + "\n")


if __name__ == "__main__":
    asyncio.run(main())
