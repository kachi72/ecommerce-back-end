"""Typed application configuration."""

from enum import StrEnum
from functools import lru_cache

from pydantic import AnyHttpUrl, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from ekumidayomi.auth.settings import AuthSettings
from ekumidayomi.catalogue.settings import CatalogueSettings
from ekumidayomi.email.settings import ResendSettings
from ekumidayomi.outbox.settings import OutboxWorkerSettings
from ekumidayomi.users.settings import ProfileRateLimitSettings


class AppEnvironment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


class LogLevel(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


class LogFormat(StrEnum):
    JSON = "json"
    CONSOLE = "console"


class Settings(BaseSettings):
    """Load and validate root and grouped configuration through one settings boundary."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="EKUMIDAYOMI_",
        env_nested_delimiter="__",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: AppEnvironment = AppEnvironment.DEVELOPMENT
    app_name: str = "Ẹkúmidáyọ̀mí API"
    debug: bool = False
    api_prefix: str = "/api/v1"
    service_name: str = Field(
        default="ekumidayomi-api",
        min_length=1,
        max_length=100,
        pattern=r"^[a-z][a-z0-9-]*$",
    )
    log_level: LogLevel = LogLevel.INFO
    log_format: LogFormat = LogFormat.JSON
    trust_incoming_request_ids: bool = False
    tracing_endpoint: AnyHttpUrl | None = None

    database_url: str = (
        "postgresql+asyncpg://ekumidayomi:development-only@localhost:5432/ekumidayomi"
    )
    test_database_url: str = (
        "postgresql+asyncpg://ekumidayomi:test-only@localhost:5433/ekumidayomi_test"
    )
    database_pool_size: int = Field(default=10, ge=1, le=50)
    database_max_overflow: int = Field(default=10, ge=0, le=50)
    database_connect_timeout_seconds: float = Field(default=5.0, gt=0, le=30)

    redis_url: str = "redis://localhost:6379/0"
    redis_connect_timeout_seconds: float = Field(default=2.0, gt=0, le=30)
    redis_operation_timeout_seconds: float = Field(default=2.0, gt=0, le=30)

    allowed_hosts: list[str] = ["localhost", "127.0.0.1", "testserver"]
    cors_origins: list[str] = []
    secure_cookies: bool = False
    secret_key: SecretStr = SecretStr("development-only-change-me")
    check_dependencies_on_startup: bool = True
    catalogue: CatalogueSettings = Field(default_factory=CatalogueSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    resend: ResendSettings | None = None
    outbox_worker: OutboxWorkerSettings = Field(default_factory=OutboxWorkerSettings)
    profile_rate_limits: ProfileRateLimitSettings = Field(default_factory=ProfileRateLimitSettings)

    @property
    def active_database_url(self) -> str:
        """Return the database URL for the active environment."""
        if self.app_env is AppEnvironment.TEST:
            return self.test_database_url
        return self.database_url

    @model_validator(mode="after")
    def validate_environment_safety(self) -> "Settings":
        if self.app_env is AppEnvironment.TEST and self.database_url == self.test_database_url:
            raise ValueError("test_database_url must differ from database_url")

        if self.app_env is AppEnvironment.PRODUCTION:
            unsafe_secrets = {
                "development-only-change-me",
                "change-me",
                "changeme",
                "secret",
            }
            if self.debug:
                raise ValueError("debug must be disabled in production")
            if not self.secure_cookies:
                raise ValueError("secure_cookies must be enabled in production")
            if "*" in self.allowed_hosts:
                raise ValueError("wildcard allowed_hosts are forbidden in production")
            if "*" in self.cors_origins:
                raise ValueError("wildcard cors_origins are forbidden in production")
            if not self.allowed_hosts:
                raise ValueError("allowed_hosts must not be empty in production")
            if self.secret_key.get_secret_value().lower() in unsafe_secrets:
                raise ValueError("a non-placeholder secret_key is required in production")

        return self


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide validated settings instance."""
    return Settings()
