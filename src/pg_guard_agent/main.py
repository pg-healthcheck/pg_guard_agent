"""Main entry point for pg-guard-agent.

This module contains the main Agent class and entry points for running
the PostgreSQL monitoring agent. It handles:
- Configuration loading from environment
- Logging setup
- Graceful shutdown (SIGTERM, SIGINT)
- Main collection loop with error handling
"""

import asyncio
import hashlib
import logging
import signal
import sys
from typing import NoReturn

from pg_guard_agent import __version__
from pg_guard_agent.collector import collect_snapshot
from pg_guard_agent.config import Settings
from pg_guard_agent.db import PostgresClient
from pg_guard_agent.transport import DataSender

logger = logging.getLogger(__name__)


def configure_logging(level: str) -> None:
    """Configure logging with the specified level.

    Args:
        level: Log level string (DEBUG, INFO, WARNING, ERROR, CRITICAL).
    """
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stderr,
        force=True,
    )
    # Reduce noise from httpx and httpcore
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def derive_instance_id(agent_key: str) -> str:
    """Derive a stable instance ID from the agent key.

    Creates a deterministic ID that doesn't expose the actual key.

    Args:
        agent_key: The agent API key.

    Returns:
        A short hash-based instance identifier.
    """
    return hashlib.sha256(agent_key.encode()).hexdigest()[:16]


def log_startup_info(settings: Settings, instance_id: str) -> None:
    """Log startup information without exposing secrets.

    Args:
        settings: Application settings.
        instance_id: The derived instance ID.
    """
    logger.info("=" * 60)
    logger.info("pg-guard-agent v%s starting", __version__)
    logger.info("=" * 60)
    logger.info("Instance ID: %s", instance_id)
    logger.info("PostgreSQL: %s:%d/%s", settings.db.host, settings.db.port, settings.db.database)
    logger.info("API URL: %s", settings.agent.api_url)
    logger.info("Collection interval: %d seconds", settings.agent.collect_interval)
    logger.info("Log level: %s", settings.agent.log_level.value)
    logger.info("SSL mode: %s", settings.db.sslmode.value)
    logger.info("Redact queries: %s", settings.agent.redact_queries)
    logger.info("=" * 60)


class Agent:
    """PostgreSQL monitoring agent.

    This class orchestrates the collection of PostgreSQL statistics and
    pushes them to the cloud API. It handles:
    - Database connection management
    - Periodic data collection
    - HTTP transport with retry logic
    - Graceful shutdown

    Example:
        settings = Settings.load()
        agent = Agent(settings)
        await agent.start()
        try:
            await agent.run()
        finally:
            await agent.stop()
    """

    def __init__(self, settings: Settings) -> None:
        """Initialize the agent.

        Args:
            settings: Application settings loaded from environment.
        """
        self._settings = settings
        self._instance_id = derive_instance_id(
            settings.agent.agent_key.get_secret_value()
        )
        self._db_client = PostgresClient(
            host=settings.db.host,
            port=settings.db.port,
            dbname=settings.db.database,
            username=settings.db.user,
            password=settings.db.password.get_secret_value(),
            sslmode=settings.db.sslmode.value,
        )
        self._sender = DataSender(settings.agent)
        self._running = False
        self._shutdown_event = asyncio.Event()

    @property
    def instance_id(self) -> str:
        """Return the derived instance ID."""
        return self._instance_id

    async def start(self) -> None:
        """Initialize agent components.

        Establishes connections to the database and API.
        """
        log_startup_info(self._settings, self._instance_id)

        logger.info("Connecting to PostgreSQL...")
        await self._db_client.connect()
        logger.info("PostgreSQL connection established")

        logger.info("Initializing HTTP transport...")
        await self._sender.connect()
        logger.info("HTTP transport ready")

        self._running = True
        logger.info("Agent started successfully")

    async def stop(self) -> None:
        """Shutdown agent components gracefully.

        Closes all connections and cleans up resources.
        """
        logger.info("Stopping pg-guard-agent...")
        self._running = False
        self._shutdown_event.set()

        await self._sender.disconnect()
        await self._db_client.close()

        logger.info("Agent stopped")

    async def collect_and_push(self) -> bool:
        """Run one collection cycle.

        Collects all statistics from PostgreSQL and pushes them to the cloud API.

        Returns:
            True if collection and push were successful, False otherwise.
        """
        logger.debug("Starting collection cycle")

        # Collect snapshot
        result = await collect_snapshot(self._db_client, self._instance_id)

        if not result.success:
            logger.error("Collection failed: %s", result.error)
            return False

        if result.snapshot is None:
            logger.warning("Collection returned no snapshot")
            return False

        # Log collection summary
        snapshot = result.snapshot
        logger.info(
            "Collected: status=%s, statements=%d, connections=%d, tables=%d, indexes=%d",
            snapshot.status.status.value,
            len(snapshot.statements.statements) if snapshot.statements else 0,
            snapshot.activity.connections.total if snapshot.activity else 0,
            len(snapshot.tables.top_tables) if snapshot.tables else 0,
            len(snapshot.indexes.index_stats) if snapshot.indexes else 0,
        )

        # Push to cloud API
        send_result = await self._sender.send(snapshot.model_dump(mode="json"))

        if send_result.success:
            logger.debug("Successfully pushed snapshot to API")
            return True
        else:
            logger.warning(
                "Failed to push snapshot: %s (status=%s)",
                send_result.message,
                send_result.status.value,
            )
            return False

    async def run(self) -> None:
        """Run the main collection loop.

        Continuously collects statistics at the configured interval until
        shutdown is requested. Errors in individual collection cycles are
        logged but don't stop the loop.
        """
        interval = self._settings.agent.collect_interval
        logger.info("Starting collection loop (interval=%ds)", interval)

        while self._running:
            try:
                await self.collect_and_push()
            except Exception as e:
                # Log but don't crash - continue collecting
                logger.exception("Unexpected error in collection cycle: %s", e)

            # Wait for next interval or shutdown signal
            try:
                await asyncio.wait_for(
                    self._shutdown_event.wait(),
                    timeout=interval,
                )
                # Shutdown was requested
                break
            except asyncio.TimeoutError:
                # Normal timeout - continue to next collection
                pass

        logger.info("Collection loop stopped")


async def run_agent() -> None:
    """Main async entry point.

    Loads configuration, sets up signal handlers, and runs the agent
    until a shutdown signal is received.
    """
    # Load configuration
    try:
        settings = Settings.load()
    except ValueError as e:
        # Configuration error
        logger.error("Configuration error: %s", e)
        sys.exit(1)

    # Configure logging based on settings
    configure_logging(settings.agent.log_level.value)

    agent = Agent(settings)

    # Setup signal handlers for graceful shutdown
    loop = asyncio.get_running_loop()

    def handle_signal(sig: signal.Signals) -> None:
        sig_name = sig.name if hasattr(sig, "name") else str(sig)
        logger.info("Received %s signal, initiating shutdown...", sig_name)
        asyncio.create_task(agent.stop())

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, lambda s=sig: handle_signal(s))

    try:
        await agent.start()
        await agent.run()
    except Exception as e:
        logger.exception("Fatal error: %s", e)
        raise
    finally:
        if agent._running:
            await agent.stop()


def main() -> NoReturn:
    """Synchronous entry point for the agent.

    This is the main entry point when running the agent as a script
    or via the console_scripts entry point.
    """
    try:
        asyncio.run(run_agent())
    except KeyboardInterrupt:
        # Clean exit on Ctrl+C
        pass
    except SystemExit:
        raise
    except Exception as e:
        # Log any unhandled exceptions
        logger.error("Agent crashed: %s", e)
        sys.exit(1)

    sys.exit(0)


if __name__ == "__main__":
    main()
