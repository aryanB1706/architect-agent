"""Application settings loaded from environment variables."""

from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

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

    database_url_override: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("DATABASE_URL", "database_url_override"),
    )
    postgres_host: str = Field(default="localhost", min_length=1)
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_user: str = ""
    postgres_password: SecretStr = Field(default=SecretStr(""))
    postgres_db: str = ""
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

    @model_validator(mode="after")
    def validate_database_configuration(self) -> "Settings":
        """Require either DATABASE_URL or the discrete PostgreSQL settings."""
        if self.database_url_override:
            raw_url = self.database_url_override.get_secret_value()
            try:
                parsed = make_url(raw_url)
            except ArgumentError as exc:
                raise ValueError("DATABASE_URL must be a valid PostgreSQL connection URL") from exc
            if not parsed.drivername.startswith("postgres"):
                raise ValueError("DATABASE_URL must be a PostgreSQL connection URL")
            if not parsed.host or not parsed.database:
                raise ValueError("DATABASE_URL must include a host and database name")
            return self
        missing = [
            name
            for name, value in (
                ("POSTGRES_USER", self.postgres_user),
                ("POSTGRES_PASSWORD", self.postgres_password.get_secret_value()),
                ("POSTGRES_DB", self.postgres_db),
            )
            if not value
        ]
        if missing:
            raise ValueError(
                "Set DATABASE_URL or all required PostgreSQL variables: " + ", ".join(missing)
            )
        return self

    def _database_url(self, drivername: str) -> str:
        if self.database_url_override:
            parsed = make_url(self.database_url_override.get_secret_value())
            query = dict(parsed.query)
            if self.postgres_sslmode:
                query["sslmode"] = self.postgres_sslmode
            return URL.create(
                drivername=drivername,
                username=parsed.username,
                password=parsed.password,
                host=parsed.host,
                port=parsed.port,
                database=parsed.database,
                query=query,
            ).render_as_string(hide_password=False)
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
        """Return the SQLAlchemy async URL from DATABASE_URL or PostgreSQL settings."""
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
