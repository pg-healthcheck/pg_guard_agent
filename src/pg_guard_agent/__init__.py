"""PostgreSQL monitoring agent."""

__version__ = "0.1.0"

from pg_guard_agent.collector import (
    CollectionResult,
    CollectionSnapshot,
    CollectionStatus,
    InstanceStatus,
    collect_snapshot,
    collect_with_client,
)

__all__ = [
    "__version__",
    "CollectionResult",
    "CollectionSnapshot",
    "CollectionStatus",
    "InstanceStatus",
    "collect_snapshot",
    "collect_with_client",
]
