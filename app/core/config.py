"""Application settings loaded from environment variables."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

PostgresSSLMode = Literal[
    "disable",
    "allow",
    "prefer",
    "require",
    "verify-ca",
    "verify-full",
]


class Settings(BaseSettings):
    """Runtime configuration for Rkitect AI."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "Rkitect AI"
    app_env: str = "development"
    log_level: str = "INFO"
    api_host: str = "127.0.0.1"
    api_port: int = 8000

    api_key: str = Field(default="dev-only-change-me", min_length=8)
    api_key_required: bool = True
    allowed_hosts: str = "localhost,127.0.0.1"
    cors_origins: str = ""

    postgres_host: str = Field(default="localhost", min_length=1)
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_user: str = Field(min_length=1)
    postgres_password: SecretStr = Field(min_length=1)
    postgres_db: str = Field(min_length=1)
    postgres_sslmode: PostgresSSLMode | None = None
    db_echo: bool = False
    db_pool_size: int = Field(default=5, ge=1)
    db_max_overflow: int = Field(default=10, ge=0)
    db_pool_recycle_seconds: int = Field(default=1800, ge=-1)
    checkpoint_schema: str = "langgraph"

    groq_api_key: str = ""
    groq_model: str = "llama-3.3-70b-versatile"
    groq_temperature: float = 0.1
    groq_max_tokens: int = 4096
    llm_timeout_seconds: int = 60
    llm_max_retries: int = 3

    approval_required_severities: str = "high,critical"
    approval_ttl_hours: int = 72
    specialist_concurrency: int = 5
    max_plan_bytes: int = Field(default=2_000_000, ge=1)
    grounding_min_evidence: int = 1

    trace_retention_days: int = 30

    def _database_url(self, drivername: str) -> str:
        query = {"sslmode": self.postgres_sslmode} if self.postgres_sslmode else {}
        return URL.create(
            drivername=drivername,
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
            query=query,
        ).render_as_string(hide_password=False)

    @property
    def database_url(self) -> str:
        """Return the SQLAlchemy async URL built from PostgreSQL environment variables."""
        return self._database_url("postgresql+psycopg")

    @property
    def psycopg_dsn(self) -> str:
        """Return a libpq-compatible DSN for the LangGraph Postgres checkpointer."""
        return self._database_url("postgresql")

    @property
    def allowed_hosts_list(self) -> list[str]:
        return [host.strip() for host in self.allowed_hosts.split(",") if host.strip()]

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def approval_severities(self) -> set[str]:
        return {
            item.strip().lower()
            for item in self.approval_required_severities.split(",")
            if item.strip()
        }


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
