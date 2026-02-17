"""HTTP transport for sending collected data to the cloud API.

This module implements retry logic with exponential backoff and
handles specific HTTP status codes appropriately.
"""

import asyncio
import logging
from dataclasses import dataclass
from enum import Enum
from typing import Any

import httpx
from pydantic import BaseModel

from pg_guard_agent import __version__
from pg_guard_agent.config import AgentSettings

logger = logging.getLogger(__name__)

# Constants
DEFAULT_TIMEOUT = 30.0
MAX_RETRIES = 3
INITIAL_BACKOFF = 1.0  # seconds
MAX_BACKOFF = 30.0  # seconds
BACKOFF_MULTIPLIER = 2.0


class SendStatus(str, Enum):
    """Result status of a send operation."""

    SUCCESS = "success"
    AUTH_ERROR = "auth_error"  # 401 - Invalid agent key
    PAYMENT_REQUIRED = "payment_required"  # 402 - Payment required
    RATE_LIMITED = "rate_limited"  # 429 - Rate limited
    SERVER_ERROR = "server_error"  # 5xx - Server error (after retries)
    NETWORK_ERROR = "network_error"  # Connection/timeout errors
    CLIENT_ERROR = "client_error"  # Other 4xx errors


@dataclass
class SendResult:
    """Result of a send operation."""

    success: bool
    status: SendStatus
    message: str
    retry_after: float | None = None  # For rate limiting


class IngestPayload(BaseModel):
    """Payload structure for the ingest endpoint."""

    data: dict[str, Any]

    class Config:
        """Pydantic configuration."""

        extra = "allow"


class DataSender:
    """HTTP client for sending collected data to the cloud API.

    Implements retry logic with exponential backoff and proper
    handling of various HTTP status codes.

    Usage:
        sender = DataSender(settings)
        await sender.connect()
        try:
            result = await sender.send(payload)
            if result.success:
                print("Data sent successfully")
        finally:
            await sender.disconnect()
    """

    def __init__(
        self,
        settings: AgentSettings,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = MAX_RETRIES,
    ) -> None:
        """Initialize the data sender.

        Args:
            settings: Agent settings containing API URL and key.
            timeout: Request timeout in seconds.
            max_retries: Maximum number of retry attempts for retryable errors.
        """
        self._settings = settings
        self._timeout = timeout
        self._max_retries = max_retries
        self._client: httpx.AsyncClient | None = None

    @property
    def _headers(self) -> dict[str, str]:
        """Build request headers."""
        return {
            "X-Agent-Key": self._settings.agent_key.get_secret_value(),
            "X-Agent-Version": __version__,
            "Content-Type": "application/json",
            "User-Agent": f"pg-guard-agent/{__version__}",
        }

    @property
    def _ingest_url(self) -> str:
        """Build the ingest endpoint URL."""
        return f"{self._settings.api_url}/v1/agent/ingest"

    async def connect(self) -> None:
        """Initialize the HTTP client."""
        if self._client is not None:
            return

        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout),
            headers=self._headers,
        )
        logger.debug("DataSender initialized for %s", self._settings.api_url)

    async def disconnect(self) -> None:
        """Close the HTTP client."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None
            logger.debug("DataSender closed")

    async def __aenter__(self) -> "DataSender":
        """Async context manager entry."""
        await self.connect()
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        """Async context manager exit."""
        await self.disconnect()

    async def send(self, payload: BaseModel | dict[str, Any]) -> SendResult:
        """Send data to the cloud API with retry logic.

        Args:
            payload: Pydantic model or dictionary to send as JSON.

        Returns:
            SendResult indicating success/failure and status details.

        Raises:
            RuntimeError: If the sender is not connected.
        """
        if self._client is None:
            raise RuntimeError("DataSender not connected. Call connect() first.")

        # Serialize payload
        if isinstance(payload, BaseModel):
            json_data = payload.model_dump(mode="json")
        else:
            json_data = payload

        return await self._send_with_retry(json_data)

    async def _send_with_retry(self, json_data: dict[str, Any]) -> SendResult:
        """Send data with exponential backoff retry logic.

        Args:
            json_data: JSON-serializable data to send.

        Returns:
            SendResult with the outcome of the send operation.
        """
        last_error: Exception | None = None
        backoff = INITIAL_BACKOFF

        for attempt in range(self._max_retries + 1):
            try:
                result = await self._do_send(json_data)

                # Check if we should retry
                if result.status == SendStatus.SERVER_ERROR and attempt < self._max_retries:
                    logger.warning(
                        "Server error (attempt %d/%d), retrying in %.1fs: %s",
                        attempt + 1,
                        self._max_retries + 1,
                        backoff,
                        result.message,
                    )
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * BACKOFF_MULTIPLIER, MAX_BACKOFF)
                    continue

                # Handle rate limiting with Retry-After
                if result.status == SendStatus.RATE_LIMITED and result.retry_after:
                    if attempt < self._max_retries:
                        wait_time = min(result.retry_after, MAX_BACKOFF)
                        logger.warning(
                            "Rate limited (attempt %d/%d), waiting %.1fs (Retry-After)",
                            attempt + 1,
                            self._max_retries + 1,
                            wait_time,
                        )
                        await asyncio.sleep(wait_time)
                        continue

                return result

            except httpx.TimeoutException as e:
                last_error = e
                if attempt < self._max_retries:
                    logger.warning(
                        "Request timeout (attempt %d/%d), retrying in %.1fs",
                        attempt + 1,
                        self._max_retries + 1,
                        backoff,
                    )
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * BACKOFF_MULTIPLIER, MAX_BACKOFF)
                    continue

            except httpx.RequestError as e:
                last_error = e
                if attempt < self._max_retries:
                    logger.warning(
                        "Network error (attempt %d/%d), retrying in %.1fs: %s",
                        attempt + 1,
                        self._max_retries + 1,
                        backoff,
                        str(e),
                    )
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * BACKOFF_MULTIPLIER, MAX_BACKOFF)
                    continue

        # All retries exhausted
        if last_error:
            logger.error(
                "Failed to send data after %d attempts: %s",
                self._max_retries + 1,
                str(last_error),
            )
            return SendResult(
                success=False,
                status=SendStatus.NETWORK_ERROR,
                message=f"Network error after {self._max_retries + 1} attempts: {last_error}",
            )

        # This shouldn't happen, but handle it gracefully
        return SendResult(
            success=False,
            status=SendStatus.SERVER_ERROR,
            message="Failed after all retry attempts",
        )

    async def _do_send(self, json_data: dict[str, Any]) -> SendResult:
        """Perform the actual HTTP POST request.

        Args:
            json_data: JSON data to send.

        Returns:
            SendResult based on the response status code.
        """
        assert self._client is not None

        response = await self._client.post(self._ingest_url, json=json_data)

        # Handle specific status codes
        status_code = response.status_code

        if status_code == 200 or status_code == 201 or status_code == 202:
            logger.debug("Data sent successfully to %s", self._ingest_url)
            return SendResult(
                success=True,
                status=SendStatus.SUCCESS,
                message="Data ingested successfully",
            )

        if status_code == 401:
            # Invalid agent key - don't retry
            logger.error(
                "Authentication failed: Invalid agent key. "
                "Check PGGUARD_AGENT_KEY environment variable."
            )
            return SendResult(
                success=False,
                status=SendStatus.AUTH_ERROR,
                message="Invalid agent key. Please check your PGGUARD_AGENT_KEY.",
            )

        if status_code == 402:
            # Payment required - don't retry
            logger.warning(
                "Payment required: Your PG Guard subscription may have expired or "
                "reached its limit. Visit https://app.pglens.dev to manage your subscription."
            )
            return SendResult(
                success=False,
                status=SendStatus.PAYMENT_REQUIRED,
                message="Payment required. Please check your subscription status.",
            )

        if status_code == 429:
            # Rate limited - respect Retry-After header
            retry_after = self._parse_retry_after(response)
            logger.warning(
                "Rate limited by API. Retry-After: %s seconds",
                retry_after or "not specified",
            )
            return SendResult(
                success=False,
                status=SendStatus.RATE_LIMITED,
                message="Rate limited by API",
                retry_after=retry_after,
            )

        if 500 <= status_code < 600:
            # Server error - should retry
            error_body = response.text[:200] if response.text else "No response body"
            logger.warning(
                "Server error %d: %s",
                status_code,
                error_body,
            )
            return SendResult(
                success=False,
                status=SendStatus.SERVER_ERROR,
                message=f"Server error {status_code}: {error_body}",
            )

        # Other client errors (4xx) - don't retry
        error_body = response.text[:200] if response.text else "No response body"
        logger.error(
            "Client error %d: %s",
            status_code,
            error_body,
        )
        return SendResult(
            success=False,
            status=SendStatus.CLIENT_ERROR,
            message=f"Client error {status_code}: {error_body}",
        )

    def _parse_retry_after(self, response: httpx.Response) -> float | None:
        """Parse the Retry-After header value.

        Args:
            response: HTTP response containing the header.

        Returns:
            Number of seconds to wait, or None if header is missing/invalid.
        """
        retry_after = response.headers.get("Retry-After")
        if not retry_after:
            return None

        try:
            # Try parsing as integer (seconds)
            return float(retry_after)
        except ValueError:
            # Could be an HTTP-date format, but we'll use default backoff
            logger.debug(
                "Could not parse Retry-After header '%s', using default backoff",
                retry_after,
            )
            return None
