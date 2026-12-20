"""Application settings loaded from environment variables."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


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
    allowed_hosts: str = "localhost,127.0.0.1"
    cors_origins: str = ""

    database_url: str = "postgresql+psycopg://rkitect:rkitect@localhost:5432/rkitect"
    db_echo: bool = False
    db_pool_size: int = 5
    db_max_overflow: int = 10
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
    max_plan_bytes: int = 2_000_000
    grounding_min_evidence: int = 1

    trace_retention_days: int = 30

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

    @property
    def psycopg_dsn(self) -> str:
        """Return a libpq-compatible DSN for the LangGraph Postgres checkpointer."""
        return self.database_url.replace("postgresql+psycopg://", "postgresql://", 1)


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
