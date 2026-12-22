"""Structured logging configuration with secret and prompt redaction."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, MutableMapping, Sequence
from typing import Any
from urllib.parse import unquote, urlsplit

import structlog

from app.core.config import get_settings

REDACTED = "[REDACTED]"

_SENSITIVE_KEY_PARTS: tuple[str, ...] = (
    "api_key",
    "apikey",
    "password",
    "secret",
    "token",
    "authorization",
    "x-api-key",
    "system_prompt",
    "prompt",
    "messages",
    "chain_of_thought",
    "reasoning",
    "thought",
    "raw_response",
    "plan_data",
    "env",
    "dsn",
    "database_url",
)

_GROQ_KEY_RE = re.compile(r"\bgsk_[A-Za-z0-9_-]{8,}\b")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_KV_SECRET_RE = re.compile(
    r"(?i)\b(api[_-]?key|password|secret|token|authorization)\s*([:=])\s*([^\s,;]+)"
)


def _is_sensitive_key(key: str) -> bool:
    """Return True when a structured log field name must be redacted."""
    lowered = key.lower()
    if lowered in {"prompt_tokens", "completion_tokens", "total_tokens", "prompt_version"}:
        return False
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def _configured_secret_values() -> tuple[str, ...]:
    """Collect active secret values so accidental interpolation is stripped."""
    try:
        settings = get_settings()
    except Exception:
        return ()
    candidates = [
        settings.groq_api_key,
        settings.api_key,
        settings.postgres_password.get_secret_value(),
    ]
    if settings.database_url_override:
        raw_override = settings.database_url_override.get_secret_value()
        candidates.append(raw_override)
        override_password = urlsplit(raw_override).password
        if override_password:
            candidates.append(unquote(override_password))
    candidates.extend([settings.database_url, settings.psycopg_dsn])
    return tuple(dict.fromkeys(value for value in candidates if value and len(value) >= 6))


def redact_text(text: str, *, extra_secrets: Sequence[str] = ()) -> str:
    """Mask known API keys, tokens, bearer headers, and explicit secret values."""
    cleaned = _GROQ_KEY_RE.sub(REDACTED, text)
    cleaned = _BEARER_RE.sub(f"Bearer {REDACTED}", cleaned)
    cleaned = _KV_SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", cleaned)
    for secret in extra_secrets:
        if secret and len(secret) >= 6:
            cleaned = cleaned.replace(secret, REDACTED)
    return cleaned


def _redact_value(value: Any, *, extra_secrets: Sequence[str]) -> Any:
    """Recursively redact sensitive mapping keys and secret string patterns."""
    if isinstance(value, str):
        return redact_text(value, extra_secrets=extra_secrets)
    if isinstance(value, Mapping):
        return {
            str(key): (
                REDACTED
                if _is_sensitive_key(str(key))
                else _redact_value(item, extra_secrets=extra_secrets)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_value(item, extra_secrets=extra_secrets) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_value(item, extra_secrets=extra_secrets) for item in value)
    return value


def redact_sensitive_processor(
    _logger: Any,
    _method_name: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    """Structlog processor ensuring secrets, prompts, and reasoning are never emitted."""
    secrets = _configured_secret_values()
    for key in list(event_dict.keys()):
        if key in {"event", "timestamp", "level", "logger"}:
            if isinstance(event_dict[key], str):
                event_dict[key] = redact_text(event_dict[key], extra_secrets=secrets)
            continue
        if _is_sensitive_key(str(key)):
            event_dict[key] = REDACTED
        else:
            event_dict[key] = _redact_value(event_dict[key], extra_secrets=secrets)
    return event_dict


def configure_logging(log_level: str | None = None, *, json_output: bool | None = None) -> None:
    """Configure stdlib Python logging and structlog with mandatory redaction."""
    settings = get_settings()
    level_name = (log_level or settings.log_level).upper()
    level = getattr(logging, level_name, logging.INFO)
    use_json = (settings.app_env == "production") if json_output is None else json_output

    renderer: structlog.types.Processor = (
        structlog.processors.JSONRenderer() if use_json else structlog.dev.ConsoleRenderer()
    )

    shared_processors: list[structlog.types.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        redact_sensitive_processor,
    ]

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared_processors,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            renderer,
        ],
    )

    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    if root_logger.handlers:
        for handler in root_logger.handlers:
            handler.setFormatter(formatter)
            handler.setLevel(level)
    else:
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        stream_handler.setLevel(level)
        root_logger.addHandler(stream_handler)
