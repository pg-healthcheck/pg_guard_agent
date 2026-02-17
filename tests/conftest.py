"""Pytest configuration and fixtures."""

import pytest

from pg_guard_agent.config import AgentSettings, DatabaseSettings, Settings


@pytest.fixture
def db_settings() -> DatabaseSettings:
    """Test database settings."""
    return DatabaseSettings(
        host="localhost",
        port=5432,
        database="test_db",
        user="test_user",
        password="test_password",
        sslmode="prefer",
    )


@pytest.fixture
def agent_settings() -> AgentSettings:
    """Test agent settings."""
    return AgentSettings(
        agent_key="test_api_key_12345",
        api_url="https://api.test.pglens.dev",
        collect_interval=5,
        log_level="DEBUG",
        redact_queries=False,
    )


@pytest.fixture
def settings(
    db_settings: DatabaseSettings,
    agent_settings: AgentSettings,
) -> Settings:
    """Complete test settings."""
    return Settings(
        db=db_settings,
        agent=agent_settings,
    )
