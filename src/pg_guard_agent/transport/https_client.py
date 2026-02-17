"""HTTPS transport for pushing metrics to cloud API."""

import logging
from datetime import datetime, timezone
from typing import Any

import httpx
from pydantic import BaseModel

from pg_guard_agent.collectors.base import CollectorResult
from pg_guard_agent.config import AgentSettings

logger = logging.getLogger(__name__)

# Default timeout for API requests in seconds
DEFAULT_TIMEOUT = 30.0


class MetricsPayload(BaseModel):
    """Payload structure for metrics push."""

    timestamp: datetime
    collectors: list[dict[str, Any]]


class HttpsTransport:
    """HTTPS client for pushing metrics to cloud API."""

    def __init__(self, settings: AgentSettings, timeout: float = DEFAULT_TIMEOUT) -> None:
        self._settings = settings
        self._timeout = timeout
        self._client: httpx.AsyncClient | None = None

    async def connect(self) -> None:
        """Initialize the HTTP client."""
        if self._client is not None:
            return

        self._client = httpx.AsyncClient(
            base_url=self._settings.api_url,
            timeout=httpx.Timeout(self._timeout),
            headers={
                "Authorization": f"Bearer {self._settings.agent_key.get_secret_value()}",
                "Content-Type": "application/json",
                "User-Agent": "pg-guard-agent/0.1.0",
            },
        )
        logger.info("HTTPS transport initialized for %s", self._settings.api_url)

    async def disconnect(self) -> None:
        """Close the HTTP client."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None
            logger.info("HTTPS transport closed")

    async def push(self, results: list[CollectorResult]) -> bool:
        """Push collector results to the cloud API.

        Args:
            results: List of collector results to push.

        Returns:
            True if push was successful, False otherwise.
        """
        if self._client is None:
            raise RuntimeError("Transport not connected")

        payload = MetricsPayload(
            timestamp=datetime.now(timezone.utc),
            collectors=[
                {
                    "name": r.collector_name,
                    "collected_at": r.collected_at.isoformat(),
                    "row_count": r.row_count,
                    "data": r.data,
                }
                for r in results
            ],
        )

        try:
            response = await self._client.post(
                "/api/v1/metrics",
                json=payload.model_dump(mode="json"),
            )
            response.raise_for_status()

            logger.info(
                "Successfully pushed metrics: %d collectors, %d total rows",
                len(results),
                sum(r.row_count for r in results),
            )
            return True

        except httpx.HTTPStatusError as e:
            logger.error(
                "Failed to push metrics: HTTP %d - %s",
                e.response.status_code,
                e.response.text[:200],
            )
            return False

        except httpx.RequestError as e:
            logger.error("Failed to push metrics: %s", str(e))
            return False

    async def health_check(self) -> bool:
        """Check if the API is reachable.

        Returns:
            True if API is healthy, False otherwise.
        """
        if self._client is None:
            raise RuntimeError("Transport not connected")

        try:
            response = await self._client.get("/api/v1/health")
            return response.status_code == 200
        except httpx.RequestError:
            return False
