# Testing pg-guard-agent

Quick guide for manual testing of the agent locally.

## Prerequisites

- Docker and Docker Compose
- Python 3.11+ with the project installed (or virtual environment)

## Quick Start

### 1. Start Test PostgreSQL

```bash
# Start PostgreSQL with pg_stat_statements enabled
docker compose -f docker-compose.test.yml up -d

# Check it's running
docker compose -f docker-compose.test.yml ps

# View logs if needed
docker compose -f docker-compose.test.yml logs -f
```

This starts PostgreSQL 16 on port **5433** (to avoid conflicts with local postgres) with:
- `pg_stat_statements` extension pre-loaded and enabled
- Test tables and sample data
- User: `pgguard_test` / Password: `pgguard_test_pass`

### 2. Run Test Script

```bash
# Activate virtual environment
source .venv/bin/activate

# Run the test script
python scripts/test_local.py
```

The script will:
1. Test the database connection
2. Generate some query activity
3. Run a full collection cycle
4. Display collected metrics (statements, activity, tables, indexes)

### 3. Run the Full Agent (Optional)

To test the full agent loop with API pushing:

```bash
# Set required environment variables
export PG_HOST=localhost
export PG_PORT=5433
export PG_DATABASE=pgguard_test
export PG_USER=pgguard_test
export PG_PASSWORD=pgguard_test_pass
export PG_SSLMODE=disable

export PGGUARD_AGENT_KEY=your_api_key_here
export PGGUARD_API_URL=https://api.pglens.dev
export PGGUARD_COLLECT_INTERVAL=15  # Faster for testing
export PGGUARD_LOG_LEVEL=DEBUG

# Run the agent
python -m pg_guard_agent
```

Or use a `.env.test` file:

```bash
# Copy and edit the test env file
cp env.example .env.test
# Edit .env.test with test values...

# Source it and run
source .env.test && python -m pg_guard_agent
```

## Environment Variables

| Variable | Default (Test) | Description |
|----------|----------------|-------------|
| `PG_HOST` | localhost | PostgreSQL host |
| `PG_PORT` | 5433 | PostgreSQL port (test uses 5433) |
| `PG_DATABASE` | pgguard_test | Database name |
| `PG_USER` | pgguard_test | Database user |
| `PG_PASSWORD` | pgguard_test_pass | Database password |
| `PG_SSLMODE` | disable | SSL mode (disable for local test) |

## Checking pg_stat_statements

Connect to the test database and verify:

```bash
# Connect via docker
docker exec -it pgguard-test-postgres psql -U pgguard_test -d pgguard_test

# Or via psql locally
psql -h localhost -p 5433 -U pgguard_test -d pgguard_test
```

```sql
-- Check extension is installed
SELECT * FROM pg_extension WHERE extname = 'pg_stat_statements';

-- Check it's in shared_preload_libraries
SHOW shared_preload_libraries;

-- View collected statements
SELECT calls, total_exec_time, query 
FROM pg_stat_statements 
ORDER BY total_exec_time DESC 
LIMIT 10;

-- Reset stats (if needed)
SELECT pg_stat_statements_reset();
```

## Cleanup

```bash
# Stop and remove containers
docker compose -f docker-compose.test.yml down

# Also remove volumes (wipes data)
docker compose -f docker-compose.test.yml down -v
```

## Troubleshooting

### Connection Refused

```
Connection failed: could not connect to server
```

Make sure the container is running:
```bash
docker compose -f docker-compose.test.yml ps
docker compose -f docker-compose.test.yml logs postgres
```

### Permission Denied on pg_stat_statements

```
Permission denied for view pg_stat_statements
```

The init script should grant permissions, but you can manually fix:
```bash
docker exec -it pgguard-test-postgres psql -U postgres -d pgguard_test \
  -c "GRANT SELECT ON pg_stat_statements TO pgguard_test;"
```

### No Statements Collected

If `pg_stat_statements` shows no data:
1. Run some queries (the test script does this automatically)
2. Check the extension is properly loaded:
   ```sql
   SHOW shared_preload_libraries;  -- Should include pg_stat_statements
   ```
3. Check the view is readable:
   ```sql
   SELECT * FROM pg_stat_statements LIMIT 1;
   ```

## Expected Output

A successful test run should show:

```
============================================================
  PG Guard Agent - Local Test
============================================================

  Target: localhost:5433/pgguard_test
  User: pgguard_test

============================================================
  Testing Connection
============================================================
  ✓ Connected successfully
  PostgreSQL: PostgreSQL 16.x...

============================================================
  Generating Test Activity
============================================================
  ✓ Query 1/5 executed
  ...

============================================================
  Running Collection
============================================================
  ✓ Collection successful

  Status
  ----------------------------------------
    Status: ok
    Message: All checks passed
    PGSS Available: True

  pg_stat_statements
  ----------------------------------------
    Total statements: 15
    Total calls: 45
    ...
```
