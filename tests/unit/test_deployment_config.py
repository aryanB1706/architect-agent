"""Deployment configuration tests for Render and production runtime settings."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings
from app.main import create_app

ROOT = Path(__file__).resolve().parents[2]


def test_database_url_overrides_discrete_postgres_settings() -> None:
    settings = Settings(
        _env_file=None,
        database_url_override="postgresql://dbuser:dbpass@dpg-example-a:5432/rkitect",
        postgres_host="ignored-host",
        postgres_port=6543,
        postgres_user="ignored-user",
        postgres_password="ignored-password",  # noqa: S106
        postgres_db="ignored-db",
        postgres_sslmode="require",
    )

    assert settings.database_url == (
        "postgresql+psycopg://dbuser:dbpass@dpg-example-a:5432/rkitect?sslmode=require"
    )
    assert settings.psycopg_dsn == (
        "postgresql://dbuser:dbpass@dpg-example-a:5432/rkitect?sslmode=require"
    )


def test_database_url_preserves_query_and_rejects_non_postgres_urls() -> None:
    settings = Settings(
        _env_file=None,
        database_url_override=(
            "postgresql://dbuser:p%40ssword@dpg-example-a:5432/rkitect?sslmode=require"
        ),
    )
    assert "sslmode=require" in settings.database_url
    assert "p%40ssword" in settings.database_url

    with pytest.raises(ValidationError, match="PostgreSQL"):
        Settings(_env_file=None, database_url_override="mysql://user:pass@host/db")

    with pytest.raises(ValidationError, match="host and database"):
        Settings(_env_file=None, database_url_override="postgresql://user:pass@host")

    with pytest.raises(ValidationError, match="valid PostgreSQL connection URL"):
        Settings(_env_file=None, database_url_override="not a url")


def test_database_url_password_is_redacted_from_logs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    override_value = "db-override-secret-123"
    settings = Settings(
        _env_file=None,
        database_url_override=f"postgresql://dbuser:{override_value}@dpg-example-a:5432/rkitect",
    )
    monkeypatch.setattr("app.core.logging.get_settings", lambda: settings)

    from app.core.logging import redact_sensitive_processor

    cleaned = redact_sensitive_processor(
        None,
        "error",
        {"event": "db_error", "detail": f"unexpected failure for {override_value}"},
    )

    assert override_value not in str(cleaned)
    assert "[REDACTED]" in str(cleaned)


def test_database_settings_require_url_or_credentials() -> None:
    with pytest.raises(ValidationError, match="DATABASE_URL or all required PostgreSQL"):
        Settings(_env_file=None, postgres_user="", postgres_password="", postgres_db="")


def _production_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "app_env": "production",
        "allowed_hosts": "rkitect-ai.onrender.com",
        "api_key": "test-production-api-key",
        "postgres_user": "rkitect",
        "postgres_password": "test-password",
        "postgres_db": "rkitect",
        "cors_origins": "",
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


def test_production_app_disables_docs_and_enforces_allowed_hosts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.main.get_settings", lambda: _production_settings())
    production_app = create_app()
    client = TestClient(production_app, base_url="http://rkitect-ai.onrender.com")

    health = client.get("/health")
    docs = client.get("/docs")
    openapi = client.get("/openapi.json")
    untrusted = TestClient(production_app, base_url="http://untrusted.example").get("/health")

    assert health.status_code == 200
    assert health.json()["environment"] == "production"
    assert docs.status_code == 404
    assert openapi.status_code == 404
    assert untrusted.status_code == 400


def test_cors_is_disabled_unless_explicitly_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.main.get_settings", lambda: _production_settings())
    default_app = create_app()
    response = TestClient(default_app, base_url="http://rkitect-ai.onrender.com").get(
        "/health",
        headers={"Origin": "https://frontend.example"},
    )
    assert "access-control-allow-origin" not in response.headers

    monkeypatch.setattr(
        "app.main.get_settings",
        lambda: _production_settings(cors_origins="https://frontend.example"),
    )
    cors_app = create_app()
    cors_response = TestClient(cors_app, base_url="http://rkitect-ai.onrender.com").get(
        "/health",
        headers={"Origin": "https://frontend.example"},
    )
    assert cors_response.headers["access-control-allow-origin"] == "https://frontend.example"


def test_unexpected_errors_return_safe_error_envelope(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.main.get_settings", lambda: _production_settings())
    production_app: FastAPI = create_app()

    @production_app.get("/boom")
    async def boom() -> dict[str, str]:
        raise RuntimeError("internal-secret-detail")

    response = TestClient(
        production_app,
        base_url="http://rkitect-ai.onrender.com",
        raise_server_exceptions=False,
    ).get("/boom")

    assert response.status_code == 500
    error = response.json()["error"]
    assert error["code"] == "internal_error"
    assert error["message"] == "The request could not be completed"
    assert "internal-secret-detail" not in response.text


def test_render_blueprint_and_production_requirements_are_configured() -> None:
    blueprint = yaml.safe_load((ROOT / "render.yaml").read_text(encoding="utf-8"))
    web_service = blueprint["services"][0]
    database = blueprint["databases"][0]
    env_vars = {item["key"]: item for item in web_service["envVars"]}

    assert web_service["type"] == "web"
    assert web_service["runtime"] == "docker"
    assert web_service["healthCheckPath"] == "/health"
    assert web_service["dockerCommand"] == "/usr/local/bin/rkitect-start"
    assert web_service["dockerfilePath"] == "./deploy/Dockerfile"
    assert database["name"] == "rkitect-ai-db"
    assert env_vars["APP_ENV"]["value"] == "production"
    assert env_vars["API_KEY_REQUIRED"]["value"] == "true"
    assert env_vars["API_KEY"]["sync"] is False
    assert env_vars["API_KEY"].get("value") is None
    assert env_vars["GROQ_API_KEY"]["sync"] is False
    assert env_vars["GROQ_API_KEY"].get("value") is None
    assert env_vars["DATABASE_URL"]["fromDatabase"] == {
        "name": "rkitect-ai-db",
        "property": "connectionString",
    }
    assert "value" not in env_vars["ALLOWED_HOSTS"]
    assert env_vars["ALLOWED_HOSTS"]["fromService"]["envVarKey"] == "RENDER_EXTERNAL_HOSTNAME"
    assert env_vars["CORS_ORIGINS"]["value"] == ""

    start_script = (ROOT / "deploy" / "render-start.sh").read_text(encoding="utf-8")
    assert "alembic upgrade head" in start_script
    assert '--port "${PORT:-10000}"' in start_script
    assert "\r\n" not in (ROOT / "deploy" / "render-start.sh").read_bytes().decode("utf-8")
    gitattributes = (ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "*.sh text eol=lf" in gitattributes

    production_requirements = (ROOT / "requirements-prod.txt").read_text(encoding="utf-8")
    requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    development_requirements = (ROOT / "requirements-dev.txt").read_text(encoding="utf-8")
    assert "fastapi==" in production_requirements
    assert "pytest" not in production_requirements
    assert "-r requirements-prod.txt" in requirements
    assert "-r requirements-prod.txt" in development_requirements
