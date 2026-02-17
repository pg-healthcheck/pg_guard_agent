# syntax=docker/dockerfile:1

# =============================================================================
# Stage 1: Builder - Build wheel with minimal dependencies
# =============================================================================
FROM python:3.12-slim AS builder

WORKDIR /build

# Install build dependencies only (pinned for reproducibility)
RUN pip install --no-cache-dir hatchling==1.25.0

# Copy only files needed for building
COPY pyproject.toml README.md ./
COPY src ./src

# Build wheel
RUN pip wheel --no-deps --wheel-dir /wheels .


# =============================================================================
# Stage 2: Production - Minimal runtime image
# =============================================================================
FROM python:3.12-slim AS production

# Labels for container metadata
LABEL org.opencontainers.image.title="pg-guard-agent" \
      org.opencontainers.image.description="PostgreSQL monitoring agent" \
      org.opencontainers.image.vendor="PG Lens" \
      org.opencontainers.image.source="https://github.com/pg-healthcheck/pg_guard_agent"

# Prevent Python from writing bytecode and buffering stdout/stderr
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    # Reduce pip cache and disable version check
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Create non-root user with minimal privileges
RUN groupadd --gid 1000 agent \
    && useradd --uid 1000 --gid agent --shell /sbin/nologin --no-create-home agent

# Copy wheel from builder stage
COPY --from=builder /wheels/*.whl /tmp/

# Install the package and clean up in a single layer
RUN pip install /tmp/*.whl \
    && rm -rf /tmp/*.whl /root/.cache

# Remove unnecessary files to minimize image size
RUN rm -rf /var/lib/apt/lists/* \
    && find /usr/local -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true \
    && find /usr/local -type f -name '*.pyc' -delete 2>/dev/null || true

# Switch to non-root user
USER agent

# Health check - verify the agent process is responsive
# Uses a simple Python import check since the agent doesn't expose HTTP
HEALTHCHECK --interval=30s --timeout=10s --start-period=10s --retries=3 \
    CMD ["python", "-c", "from pg_guard_agent import __version__; print(__version__)"]

# Default entrypoint
ENTRYPOINT ["pg-guard-agent"]
