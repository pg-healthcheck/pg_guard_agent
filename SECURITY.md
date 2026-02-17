# Security

This document explains what data pg-guard-agent collects, how it's transmitted, and the security measures in place to protect your database information.

## What Data Is Collected

The agent collects **performance statistics only**—no actual row data from your tables is ever accessed or transmitted.

### 1. Query Statistics (pg_stat_statements)

When `pg_stat_statements` is available, the agent collects:

| Field | Description |
|-------|-------------|
| `queryid` | Hash identifier for the query pattern |
| `calls` | Number of times the query was executed |
| `total_exec_time_ms` | Total execution time in milliseconds |
| `mean_exec_time_ms` | Average execution time per call |
| `rows` | Total rows returned or affected |
| `shared_blks_hit` | Shared buffer cache hits |
| `shared_blks_read` | Shared blocks read from disk |
| `temp_blks_written` | Temporary blocks written |
| `query_text` | Normalized SQL query (first 1000 characters) |

**Important:** Query text contains the query template with parameters replaced by `$1`, `$2`, etc. Actual parameter values are NOT collected.

### 2. Connection & Activity Statistics

From `pg_stat_activity`:

| Field | Description |
|-------|-------------|
| `pid` | Backend process ID |
| `usename` | Database user name |
| `application_name` | Client application name |
| `state` | Connection state (active, idle, etc.) |
| `wait_event_type` | Type of wait event |
| `wait_event` | Specific wait event |
| `runtime_ms` | Query execution duration |
| `query_preview` | First 200-500 characters of running query |
| `client_addr` | Client IP address (for connection details) |

**What we track:**
- Total connection count and breakdown by state
- Long-running queries (>5 seconds)
- Blocking and blocked query pairs
- Lock information and contention
- Idle-in-transaction connections

### 3. Table & Vacuum Statistics

From `pg_stat_user_tables` and related views:

| Field | Description |
|-------|-------------|
| `schemaname` | Schema name |
| `relname` | Table name |
| `total_bytes` | Total table size including indexes |
| `n_live_tup` | Estimated live row count |
| `n_dead_tup` | Estimated dead (deleted) row count |
| `last_vacuum` | Last manual vacuum timestamp |
| `last_autovacuum` | Last autovacuum timestamp |
| `vacuum_count` | Number of vacuum operations |
| `n_tup_ins/upd/del` | Insert/update/delete counts since stats reset |

**Additional tracking:**
- Table bloat estimation
- Transaction ID (XID) wraparound risk
- Currently running vacuum processes
- Tables needing vacuum or analyze

### 4. Index Statistics

From `pg_stat_user_indexes`:

| Field | Description |
|-------|-------------|
| `schemaname` | Schema name |
| `relname` | Table name |
| `indexrelname` | Index name |
| `idx_scan` | Number of index scans |
| `idx_tup_read` | Tuples read via index |
| `idx_tup_fetch` | Tuples fetched via index |
| `index_size_bytes` | Index size in bytes |
| `indexdef` | Index definition (CREATE INDEX statement) |

**Additional tracking:**
- Unused or rarely-used indexes
- Duplicate or redundant indexes
- Index bloat estimation
- Tables with high sequential scan activity (missing index candidates)

### 5. Database Metadata

| Field | Description |
|-------|-------------|
| `pg_version` | PostgreSQL version string |
| `pgss_version` | pg_stat_statements extension version |
| `instance_id` | Derived identifier (hash of agent key) |

## What Is NOT Collected

The agent explicitly does **NOT** collect:

- ❌ Actual table row data
- ❌ Query parameter values (only parameterized templates)
- ❌ Database passwords or credentials
- ❌ SSL certificates or keys
- ❌ Configuration file contents
- ❌ User passwords or hashes from `pg_authid`
- ❌ Backup data or WAL contents
- ❌ File system contents

## Where Data Is Sent

All collected metrics are sent to the PG Guard cloud API:

| Setting | Default Value |
|---------|--------------|
| API Endpoint | `https://api.pglens.dev` |
| Ingest Path | `/v1/agent/ingest` |
| Protocol | HTTPS (TLS 1.2+) |

You can configure a custom endpoint via `PGGUARD_API_URL` if using a self-hosted or on-premise deployment.

### Data Transmission Security

- **Encryption in Transit:** All data is transmitted over HTTPS with TLS 1.2 or higher
- **No Plain HTTP:** The agent validates the API URL starts with `https://` (or `http://` for local testing only)
- **Certificate Verification:** Standard certificate verification is performed

## How Authentication Works

### Agent Authentication

The agent authenticates with the PG Guard API using an **Agent Key**:

1. **Obtain Key:** Get your agent key from the [PG Guard Dashboard](https://app.pglens.dev)
2. **Configure:** Set `PGGUARD_AGENT_KEY` environment variable
3. **Transmission:** Key is sent via `X-Agent-Key` HTTP header on every request
4. **Validation:** The API validates the key and associates data with your account

```
X-Agent-Key: pgguard_ak_xxxxxxxxxxxxxxxxxxxx
X-Agent-Version: 0.1.0
Content-Type: application/json
```

### Agent Key Security

- Agent keys are **write-only**—they can push data but cannot read or modify existing data
- Keys are scoped to specific instances/databases
- Keys can be revoked immediately from the dashboard
- The agent never logs the full key (only derives a hash for instance identification)

### Database Authentication

The agent connects to PostgreSQL using standard authentication:

| Variable | Usage |
|----------|-------|
| `PG_USER` | Database username |
| `PG_PASSWORD` | Database password (stored as `SecretStr`, never logged) |
| `PG_SSLMODE` | SSL mode for connection encryption |

**Recommended Setup:**

```sql
-- Create a dedicated monitoring user with minimal privileges
CREATE USER pgguard_monitor WITH PASSWORD 'strong_password';

-- Grant read access to statistics views
GRANT pg_read_all_stats TO pgguard_monitor;

-- Grant access to pg_stat_statements
GRANT SELECT ON pg_stat_statements TO pgguard_monitor;
```

## Data Redaction Options

### Query Text Redaction

Enable `PGGUARD_REDACT_QUERIES=true` to prevent SQL query text from being transmitted:

```bash
PGGUARD_REDACT_QUERIES=true
```

When enabled:
- ✅ Query performance metrics (timing, rows, etc.) are still collected
- ✅ Query ID (hash) is collected for grouping
- ❌ Actual SQL query text is NOT sent

This is useful when:
- Query text contains sensitive table/column names
- Compliance requirements prohibit sending SQL outside your infrastructure
- You only need performance metrics, not query analysis

### What Gets Redacted

| Field | With Redaction OFF | With Redaction ON |
|-------|-------------------|-------------------|
| `query_text` | `SELECT * FROM users WHERE email = $1` | `[REDACTED]` or `null` |
| `query_preview` | `UPDATE orders SET status...` | `[REDACTED]` or `null` |
| `queryid` | `1234567890` | `1234567890` ✓ |
| Performance metrics | Collected | Collected ✓ |

## Security Best Practices

### 1. Use a Dedicated Database User

```sql
-- Create monitoring user with limited privileges
CREATE USER pgguard_monitor WITH PASSWORD 'secure_random_password';
GRANT CONNECT ON DATABASE your_database TO pgguard_monitor;
GRANT pg_read_all_stats TO pgguard_monitor;
GRANT SELECT ON pg_stat_statements TO pgguard_monitor;

-- Do NOT grant:
-- - SUPERUSER
-- - CREATE/ALTER/DROP privileges  
-- - INSERT/UPDATE/DELETE on any tables
```

### 2. Enable SSL for Database Connections

```bash
PG_SSLMODE=require  # Minimum for production
# Or for full verification:
PG_SSLMODE=verify-full
```

### 3. Secure Agent Key Storage

```bash
# Use environment variables, not command-line arguments
export PGGUARD_AGENT_KEY="pgguard_ak_..."

# Or use secrets management
docker run -e PGGUARD_AGENT_KEY="$(vault kv get -field=key secret/pgguard)" ...
```

**Avoid:**
```bash
# DON'T do this - key visible in process list
pg-guard-agent --agent-key=pgguard_ak_xxx  # Bad!
```

### 4. Network Security

- Run the agent within your private network
- Use firewall rules to allow only necessary outbound connections
- Consider using a proxy for additional logging/control

### 5. Regular Key Rotation

- Rotate agent keys periodically
- Immediately revoke keys if compromised
- Use separate keys for different environments (dev/staging/prod)

## Data Retention

Refer to the [PG Guard Privacy Policy](https://pglens.dev/privacy) for information about:
- How long collected data is retained
- Data deletion procedures
- GDPR compliance
- Data export options

## Incident Response

If you suspect a security issue:

1. **Revoke Agent Key** immediately from the dashboard
2. **Stop the Agent** container/process
3. **Review Logs** for unusual activity
4. **Contact Support** at security@pglens.dev

## Compliance Considerations

### SOC 2

The agent supports SOC 2 compliance by:
- Collecting only performance metadata
- Encrypting all data in transit
- Supporting query redaction for sensitive environments
- Providing audit logging via agent logs

### GDPR

If `query_text` could contain personal data:
- Enable `PGGUARD_REDACT_QUERIES=true`
- Ensure your PostgreSQL queries use parameterized statements
- Review collected data in the PG Guard dashboard

### HIPAA

For HIPAA environments:
- Enable query redaction
- Use dedicated monitoring user
- Ensure TLS encryption (default)
- Review BAA requirements with PG Guard

## Questions

For security questions or to report vulnerabilities:

- Email: security@pglens.dev
- Security documentation: https://docs.pglens.dev/security
