# pg-guard-agent

A lightweight PostgreSQL monitoring agent that continuously collects performance statistics and metrics from your PostgreSQL database, then securely transmits them to the PG Guard cloud platform for analysis, alerting, and visualization. The agent monitors query performance via `pg_stat_statements`, tracks connection pools and blocking queries, identifies table bloat and vacuum needs, analyzes index usage patterns, and detects potential issues like transaction ID wraparound—all while running with minimal overhead in the background.

## Quick Start with Docker

### 1. Pull or Build the Image

```bash
# Build locally
docker build -t pg-guard-agent .

# Or use docker-compose
docker-compose build
```

### 2. Run the Agent

```bash
docker run -d \
  --name pg-guard-agent \
  --restart unless-stopped \
  -e PG_HOST=your-postgres-host \
  -e PG_PORT=5432 \
  -e PG_DATABASE=your_database \
  -e PG_USER=postgres \
  -e PG_PASSWORD=your_password \
  -e PGGUARD_AGENT_KEY=your_api_key_here \
  pg-guard-agent
```

### 3. Using Docker Compose

Create a `.env` file from the example:

```bash
cp env.example .env
# Edit .env with your configuration
```

Then run:

```bash
docker-compose up -d
```

### 4. View Logs

```bash
docker logs -f pg-guard-agent
```

## Configuration Reference

All configuration is done via environment variables:

### PostgreSQL Connection

| Variable | Description | Default | Required |
|----------|-------------|---------|----------|
| `PG_HOST` | PostgreSQL server hostname or IP | `localhost` | No |
| `PG_PORT` | PostgreSQL server port | `5432` | No |
| `PG_DATABASE` | Database name to connect to | `postgres` | No |
| `PG_USER` | Database user for authentication | `postgres` | No |
| `PG_PASSWORD` | Database password | `""` | Yes* |
| `PG_SSLMODE` | SSL connection mode | `prefer` | No |

**SSL Modes:** `disable`, `allow`, `prefer`, `require`, `verify-ca`, `verify-full`

> *Password may not be required if using peer authentication or other methods.

### PG Guard Agent Settings

| Variable | Description | Default | Required |
|----------|-------------|---------|----------|
| `PGGUARD_AGENT_KEY` | API key from PG Guard dashboard | — | **Yes** |
| `PGGUARD_API_URL` | PG Guard API endpoint | `https://api.pglens.dev` | No |
| `PGGUARD_COLLECT_INTERVAL` | Collection interval in seconds (10-3600) | `60` | No |
| `PGGUARD_LOG_LEVEL` | Logging verbosity | `INFO` | No |
| `PGGUARD_REDACT_QUERIES` | Redact SQL query text before sending | `false` | No |

**Log Levels:** `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`

### Example Configuration

```bash
# Required
export PGGUARD_AGENT_KEY="pgguard_ak_xxxxxxxxxxxx"

# PostgreSQL connection
export PG_HOST="db.example.com"
export PG_PORT="5432"
export PG_DATABASE="production"
export PG_USER="pgguard_monitor"
export PG_PASSWORD="secure_password"
export PG_SSLMODE="require"

# Optional tuning
export PGGUARD_COLLECT_INTERVAL="30"
export PGGUARD_LOG_LEVEL="INFO"
export PGGUARD_REDACT_QUERIES="true"
```

## Building from Source

### Prerequisites

- Python 3.11 or later
- pip or pipx

### Install Dependencies

```bash
# Create virtual environment
python -m venv .venv
source .venv/bin/activate

# Install in development mode
pip install -e ".[dev]"
```

### Run the Agent

```bash
# Set required environment variables
export PGGUARD_AGENT_KEY="your_api_key"
export PG_HOST="localhost"
export PG_PASSWORD="your_password"

# Run the agent
pg-guard-agent
```

### Build Docker Image

```bash
docker build -t pg-guard-agent:latest .
```

### Run Tests

```bash
# Install dev dependencies
pip install -e ".[dev]"

# Run tests
pytest

# Run with coverage
pytest --cov=pg_guard_agent
```

### Code Quality

```bash
# Format and lint
ruff check --fix .
ruff format .

# Type checking
mypy src/
```

## Troubleshooting

### Connection Refused

**Symptom:** `Connection refused` or `could not connect to server`

**Solutions:**
1. Verify PostgreSQL is running and accepting connections
2. Check `PG_HOST` and `PG_PORT` are correct
3. Ensure PostgreSQL is configured to accept connections from the agent's IP in `pg_hba.conf`
4. If using Docker, ensure network connectivity (try `--network host` or proper network configuration)

```bash
# Test connectivity
docker run --rm -it postgres:15 psql "postgresql://user:pass@host:5432/db"
```

### Authentication Failed

**Symptom:** `password authentication failed for user`

**Solutions:**
1. Verify `PG_USER` and `PG_PASSWORD` are correct
2. Check user has login privilege: `ALTER USER username LOGIN;`
3. Ensure `pg_hba.conf` allows the authentication method you're using

### pg_stat_statements Not Available

**Symptom:** Status shows `NO_PGSS` or `NEEDS_RESTART`

**Solutions:**
1. Install the extension:
   ```sql
   CREATE EXTENSION IF NOT EXISTS pg_stat_statements;
   ```
2. Add to `postgresql.conf`:
   ```
   shared_preload_libraries = 'pg_stat_statements'
   ```
3. Restart PostgreSQL
4. Grant permissions:
   ```sql
   GRANT SELECT ON pg_stat_statements TO your_user;
   ```

### Permission Denied

**Symptom:** `PERMISSION_DENIED` status or missing data

**Solutions:**
1. Grant necessary permissions:
   ```sql
   -- For pg_stat_statements
   GRANT SELECT ON pg_stat_statements TO your_user;
   
   -- For system views (if needed)
   GRANT pg_read_all_stats TO your_user;
   ```

2. On managed databases (AWS RDS, Digital Ocean, etc.), enable `pg_stat_statements` through the provider's control panel.

### SSL Connection Issues

**Symptom:** SSL-related connection errors

**Solutions:**
1. Try different SSL modes:
   ```bash
   PG_SSLMODE=require    # Encrypt but don't verify certificate
   PG_SSLMODE=verify-ca  # Verify server certificate
   ```
2. Ensure your PostgreSQL server has SSL enabled
3. For self-signed certificates, you may need to provide CA certificate

### Agent Not Sending Data

**Symptom:** Agent runs but data doesn't appear in dashboard

**Solutions:**
1. Check logs for API errors:
   ```bash
   docker logs pg-guard-agent 2>&1 | grep -i error
   ```
2. Verify `PGGUARD_AGENT_KEY` is correct
3. Test network connectivity to API endpoint:
   ```bash
   curl -I https://api.pglens.dev/health
   ```
4. Check for firewall rules blocking outbound HTTPS

### High CPU or Memory Usage

**Symptom:** Agent consuming excessive resources

**Solutions:**
1. Increase collection interval:
   ```bash
   PGGUARD_COLLECT_INTERVAL=120  # Every 2 minutes instead of 1
   ```
2. Check for database issues causing slow queries
3. Review agent logs for repeated errors

### Viewing Debug Logs

```bash
# Set debug logging
export PGGUARD_LOG_LEVEL=DEBUG

# Or with Docker
docker run -e PGGUARD_LOG_LEVEL=DEBUG ... pg-guard-agent
```

## Installation Options

| Method | Best For | Documentation |
|--------|----------|---------------|
| **Docker** | Quick start, single host | See below |
| **Docker Compose** | Development, simple deployments | See below |
| **Kubernetes (Helm)** | Production, orchestrated environments | [Helm Chart](./charts/pg-guard-agent/) |
| **pip** | Development, custom integrations | [Installation Guide](./docs/INSTALLATION.md) |

For detailed installation instructions, see the [Installation Guide](./docs/INSTALLATION.md).

### Container Registries

The agent is available from:

```bash
# GitHub Container Registry (recommended)
docker pull ghcr.io/pg-healthcheck/pg_guard_agent:latest

# Docker Hub
docker pull pg-healthcheck/pg_guard_agent:latest
```

## Support

- Documentation: https://docs.pglens.dev
- Dashboard: https://app.pglens.dev
- Issues: https://github.com/pg-healthcheck/pg_guard_agent/issues

## License

MIT License - see [LICENSE](LICENSE) for details.
