"""Configuration management using pydantic-settings.

Environment Variables:
    PostgreSQL Connection:
        PG_HOST         - PostgreSQL host (default: localhost)
        PG_PORT         - PostgreSQL port (default: 5432)
        PG_USER         - Database user (default: postgres)
        PG_PASSWORD     - Database password (required)
        PG_DATABASE     - Database name (default: postgres)
        PG_SSLMODE      - SSL mode (default: prefer)

    PG Guard Agent:
        PGGUARD_AGENT_KEY       - API key for authentication (required)
        PGGUARD_API_URL         - API endpoint (default: https://api.pglens.dev)
        PGGUARD_COLLECT_INTERVAL - Collection interval in seconds (default: 60)
        PGGUARD_LOG_LEVEL       - Logging level (default: INFO)
        PGGUARD_REDACT_QUERIES  - Whether to redact query text (default: false)
"""

from enum import Enum
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class SSLMode(str, Enum):
    """PostgreSQL SSL connection modes."""

    DISABLE = "disable"
    ALLOW = "allow"
    PREFER = "prefer"
    REQUIRE = "require"
    VERIFY_CA = "verify-ca"
    VERIFY_FULL = "verify-full"


class LogLevel(str, Enum):
    """Supported logging levels."""

    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


class DatabaseSettings(BaseSettings):
    """PostgreSQL connection settings.

    All settings are loaded from environment variables with PG_ prefix.
    Example: PG_HOST, PG_PORT, PG_USER, PG_PASSWORD, PG_DATABASE, PG_SSLMODE
    """

    model_config = SettingsConfigDict(
        env_prefix="PG_",
        extra="ignore",
    )

    host: str = Field(
        default="localhost",
        description="PostgreSQL server hostname or IP address",
        examples=["localhost", "192.168.1.100", "postgres.example.com"],
    )
    port: int = Field(
        default=5432,
        ge=1,
        le=65535,
        description="PostgreSQL server port",
    )
    user: str = Field(
        default="postgres",
        min_length=1,
        description="Database user for authentication",
    )
    password: SecretStr = Field(
        default=SecretStr(""),
        description="Database password for authentication",
    )
    database: str = Field(
        default="postgres",
        min_length=1,
        description="Name of the database to connect to",
    )
    sslmode: SSLMode = Field(
        default=SSLMode.PREFER,
        description="SSL connection mode for PostgreSQL",
    )

    @field_validator("port", mode="before")
    @classmethod
    def validate_port(cls, v: int | str) -> int:
        """Validate port is a valid number."""
        try:
            port = int(v)
            if not 1 <= port <= 65535:
                raise ValueError(f"Port must be between 1 and 65535, got {port}")
            return port
        except (TypeError, ValueError) as e:
            raise ValueError(f"Invalid port value '{v}': must be an integer between 1 and 65535") from e

    @property
    def dsn(self) -> str:
        """Build PostgreSQL connection DSN (without password for logging)."""
        return f"postgresql://{self.user}@{self.host}:{self.port}/{self.database}?sslmode={self.sslmode.value}"

    @property
    def connection_params(self) -> dict:
        """Return connection parameters for asyncpg."""
        return {
            "host": self.host,
            "port": self.port,
            "user": self.user,
            "password": self.password.get_secret_value(),
            "database": self.database,
            "ssl": self.sslmode.value,
        }


class AgentSettings(BaseSettings):
    """PG Guard agent settings.

    All settings are loaded from environment variables with PGGUARD_ prefix.
    Example: PGGUARD_AGENT_KEY, PGGUARD_API_URL, PGGUARD_COLLECT_INTERVAL
    """

    model_config = SettingsConfigDict(
        env_prefix="PGGUARD_",
        extra="ignore",
    )

    agent_key: SecretStr = Field(
        ...,  # Required - no default
        min_length=1,
        description="API key for authenticating with PG Guard API. Get this from your PG Guard dashboard.",
    )
    api_url: str = Field(
        default="https://api.pglens.dev",
        description="PG Guard API endpoint URL",
    )
    collect_interval: int = Field(
        default=60,
        ge=10,
        le=3600,
        description="Interval in seconds between metric collections (min: 10, max: 3600)",
    )
    log_level: LogLevel = Field(
        default=LogLevel.INFO,
        description="Logging verbosity level",
    )
    redact_queries: bool = Field(
        default=False,
        description="When true, query text will be redacted before sending to API",
    )

    @field_validator("api_url", mode="after")
    @classmethod
    def validate_api_url(cls, v: str) -> str:
        """Validate and normalize API URL."""
        v = v.rstrip("/")
        if not v.startswith(("http://", "https://")):
            raise ValueError(
                f"Invalid API URL '{v}': must start with http:// or https://"
            )
        return v

    @field_validator("collect_interval", mode="before")
    @classmethod
    def validate_collect_interval(cls, v: int | str) -> int:
        """Validate collection interval."""
        try:
            interval = int(v)
            if interval < 10:
                raise ValueError(
                    f"Collection interval must be at least 10 seconds, got {interval}. "
                    "Lower intervals may cause excessive load on your database."
                )
            if interval > 3600:
                raise ValueError(
                    f"Collection interval must be at most 3600 seconds (1 hour), got {interval}."
                )
            return interval
        except (TypeError, ValueError) as e:
            if "Collection interval" in str(e):
                raise
            raise ValueError(
                f"Invalid collection interval '{v}': must be an integer between 10 and 3600 seconds"
            ) from e


class Settings(BaseSettings):
    """Root settings container for PG Guard Agent.

    Usage:
        settings = Settings.load()
        print(settings.db.host)
        print(settings.agent.collect_interval)

    Environment Variables Required:
        - PGGUARD_AGENT_KEY: Your PG Guard API key

    Environment Variables Optional (with defaults):
        - PG_HOST (localhost)
        - PG_PORT (5432)
        - PG_USER (postgres)
        - PG_PASSWORD ("")
        - PG_DATABASE (postgres)
        - PG_SSLMODE (prefer)
        - PGGUARD_API_URL (https://api.pglens.dev)
        - PGGUARD_COLLECT_INTERVAL (60)
        - PGGUARD_LOG_LEVEL (INFO)
        - PGGUARD_REDACT_QUERIES (false)
    """

    model_config = SettingsConfigDict(extra="ignore")

    db: DatabaseSettings = Field(default_factory=DatabaseSettings)
    agent: AgentSettings = Field(default_factory=AgentSettings)

    @model_validator(mode="after")
    def validate_settings(self) -> "Settings":
        """Perform cross-field validation."""
        # Warn if connecting without SSL to non-localhost
        if self.db.host not in ("localhost", "127.0.0.1", "::1"):
            if self.db.sslmode in (SSLMode.DISABLE, SSLMode.ALLOW):
                import warnings
                warnings.warn(
                    f"Connecting to remote host '{self.db.host}' with sslmode='{self.db.sslmode.value}'. "
                    "Consider using 'require' or 'verify-full' for better security.",
                    UserWarning,
                    stacklevel=2,
                )
        return self

    @classmethod
    def load(cls) -> "Settings":
        """Load settings from environment variables.

        Raises:
            pydantic.ValidationError: If required settings are missing or invalid.
                The error message will include details about which environment
                variables need to be set.

        Returns:
            Settings: Validated configuration object.

        Example:
            try:
                settings = Settings.load()
            except ValidationError as e:
                print("Configuration error:")
                for error in e.errors():
                    field = ".".join(str(loc) for loc in error["loc"])
                    print(f"  {field}: {error['msg']}")
                sys.exit(1)
        """
        try:
            return cls(
                db=DatabaseSettings(),
                agent=AgentSettings(),
            )
        except Exception as e:
            # Re-raise with more context for common errors
            error_msg = str(e)
            if "agent_key" in error_msg.lower() or "PGGUARD_AGENT_KEY" in error_msg:
                raise ValueError(
                    "PGGUARD_AGENT_KEY environment variable is required. "
                    "Get your API key from the PG Guard dashboard at https://app.pglens.dev"
                ) from e
            raise


# Convenience function for quick access
def get_settings() -> Settings:
    """Load and return settings from environment.

    This is a convenience wrapper around Settings.load() for use in
    dependency injection or quick access patterns.

    Returns:
        Settings: Validated configuration object.
    """
    return Settings.load()
