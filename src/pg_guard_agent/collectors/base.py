"""Base collector interface."""

from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field

from pg_guard_agent.db import PostgresClient


class CollectorResult(BaseModel):
    """Result from a statistics collection."""

    collector_name: str
    collected_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    data: list[dict[str, Any]]
    row_count: int = 0

    def model_post_init(self, __context: Any) -> None:
        """Set row count after initialization."""
        self.row_count = len(self.data)


class BaseCollector(ABC):
    """Abstract base class for statistics collectors."""

    name: str = "base"

    def __init__(self, db_client: PostgresClient) -> None:
        self._db = db_client

    @abstractmethod
    async def collect(self) -> CollectorResult:
        """Collect statistics from PostgreSQL.

        Returns:
            CollectorResult containing the collected data.
        """
        ...

    def _serialize_row(self, row: dict[str, Any]) -> dict[str, Any]:
        """Serialize a row for JSON transport.

        Handles datetime and other non-JSON-serializable types.
        """
        result: dict[str, Any] = {}
        for key, value in row.items():
            if isinstance(value, datetime):
                result[key] = value.isoformat()
            elif value is None:
                result[key] = None
            else:
                result[key] = value
        return result
