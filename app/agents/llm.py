"""Shared Groq/LangChain gateway: structured output, retries, timeouts, usage accounting."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

import groq
import structlog
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage, HumanMessage
from langchain_groq import ChatGroq
from pydantic import BaseModel, SecretStr, ValidationError
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.core.config import Settings, get_settings
from app.core.errors import LLMConfigurationError, LLMError, LLMValidationError

logger = structlog.get_logger(__name__)

T = TypeVar("T", bound=BaseModel)

_TRANSIENT_ERRORS: tuple[type[BaseException], ...] = (
    TimeoutError,
    ConnectionError,
    groq.APIConnectionError,
    groq.APITimeoutError,
    groq.RateLimitError,
    groq.InternalServerError,
)

_MAX_ERROR_CHARS = 2000

_JSON_SCHEMA_MODELS = frozenset({"openai/gpt-oss-20b", "openai/gpt-oss-120b"})


@dataclass(frozen=True, slots=True)
class LLMUsage:
    """Token usage reported by one or more LLM calls."""

    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


@dataclass(frozen=True, slots=True)
class StructuredLLMResult(Generic[T]):
    """Validated structured output plus call metadata."""

    output: T
    usage: LLMUsage
    attempts: int
    repaired: bool


class LLMGateway:
    """Single entry point for Groq chat-model calls with structured Pydantic output."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        chat_model: BaseChatModel | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._chat_model = chat_model

    def _get_chat_model(self) -> BaseChatModel:
        """Return the injected model or lazily construct the Groq chat model."""
        if self._chat_model is not None:
            return self._chat_model
        if not self._settings.groq_api_key:
            raise LLMConfigurationError("GROQ_API_KEY is not configured")
        self._chat_model = ChatGroq(
            groq_api_key=SecretStr(self._settings.groq_api_key),
            model_name=self._settings.groq_model,
            temperature=self._settings.groq_temperature,
            max_tokens=self._settings.groq_max_tokens,
            request_timeout=float(self._settings.llm_timeout_seconds),
            max_retries=0,
        )
        return self._chat_model

    async def structured(
        self,
        *,
        output_schema: type[T],
        messages: Sequence[BaseMessage],
        operation: str = "structured_output",
    ) -> StructuredLLMResult[T]:
        """Invoke the LLM for a Pydantic model, with one validation repair attempt."""
        model = self._get_chat_model()
        structured_kwargs: dict[str, Any] = {}
        if self._settings.groq_model in _JSON_SCHEMA_MODELS:
            structured_kwargs = {"method": "json_schema", "strict": True}
        runnable = model.with_structured_output(
            output_schema,
            include_raw=True,
            **structured_kwargs,
        )
        started = time.perf_counter()

        output, raw, error, first_attempts = await self._run_once(
            runnable,
            output_schema,
            list(messages),
            operation,
        )
        usage = _extract_usage(raw, self._settings.groq_model)
        total_attempts = first_attempts

        if output is not None:
            self._log_completion(
                operation=operation,
                usage=usage,
                attempts=total_attempts,
                repaired=False,
                started=started,
            )
            return StructuredLLMResult(
                output=output,
                usage=usage,
                attempts=total_attempts,
                repaired=False,
            )

        repair_messages = list(messages)
        if isinstance(raw, BaseMessage):
            repair_messages.append(raw)
        repair_messages.append(
            HumanMessage(
                content=(
                    "Your previous structured response did not pass validation. "
                    f"The error was:\n{(error or 'invalid output')[:_MAX_ERROR_CHARS]}\n\n"
                    "Return a corrected object that matches the requested schema exactly. "
                    'Do not invent requirements and use "unknown" for missing information.'
                )
            )
        )
        repaired_output, repaired_raw, repair_error, repair_attempts = await self._run_once(
            runnable,
            output_schema,
            repair_messages,
            operation,
        )
        total_attempts += repair_attempts
        if repaired_raw is not None:
            usage = _add_usage(usage, _extract_usage(repaired_raw, self._settings.groq_model))

        if repaired_output is None:
            self._log_failure(
                operation=operation,
                attempts=total_attempts,
                error=repair_error,
            )
            raise LLMValidationError(
                "LLM failed to produce valid structured output after one repair attempt",
                details={
                    "operation": operation,
                    "error": (repair_error or "invalid output")[:_MAX_ERROR_CHARS],
                },
            )

        self._log_completion(
            operation=operation,
            usage=usage,
            attempts=total_attempts,
            repaired=True,
            started=started,
        )
        return StructuredLLMResult(
            output=repaired_output,
            usage=usage,
            attempts=total_attempts,
            repaired=True,
        )

    async def _run_once(
        self,
        runnable: Any,
        output_schema: type[T],
        messages: list[BaseMessage],
        operation: str,
    ) -> tuple[T | None, Any, str | None, int]:
        """Run one logical call and validate its output without repairing it."""
        try:
            response, attempts = await self._invoke_with_retry(runnable, messages, operation)
        except _TRANSIENT_ERRORS as exc:
            raise LLMError(
                "llm_unavailable",
                f"LLM request failed after retries: {type(exc).__name__}",
            ) from exc
        except groq.GroqError as exc:
            raise LLMError(
                "llm_request_failed",
                f"LLM request failed: {type(exc).__name__}",
            ) from exc
        except ValidationError as exc:
            return None, None, _format_error(str(exc)), 1

        parsed, raw, parsing_error = _unpack_response(response)
        if parsing_error is not None or parsed is None:
            return (
                None,
                raw,
                _format_error(parsing_error or "model returned no structured output"),
                attempts,
            )
        try:
            validated = output_schema.model_validate(parsed)
        except ValidationError as exc:
            return None, raw, _format_error(str(exc)), attempts
        return validated, raw, None, attempts

    async def _invoke_with_retry(
        self,
        runnable: Any,
        messages: list[BaseMessage],
        operation: str,
    ) -> tuple[Any, int]:
        """Invoke a runnable with bounded retries for transient transport errors."""
        max_attempts = max(1, self._settings.llm_max_retries)
        timeout = float(self._settings.llm_timeout_seconds)
        attempts = 0

        def _log_retry(retry_state: Any) -> None:
            outcome = retry_state.outcome
            exc = outcome.exception() if outcome is not None else None
            logger.warning(
                "llm_retry_scheduled",
                operation=operation,
                attempt=int(retry_state.attempt_number),
                error_type=type(exc).__name__ if exc is not None else "unknown",
            )

        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(max_attempts),
            wait=wait_exponential(multiplier=0.5, min=0.5, max=8),
            retry=retry_if_exception_type(_TRANSIENT_ERRORS),
            before_sleep=_log_retry,
            reraise=True,
        ):
            with attempt:
                attempts = int(attempt.retry_state.attempt_number)
                response = await asyncio.wait_for(
                    runnable.ainvoke(messages),
                    timeout=timeout,
                )
                return response, attempts
        logger.error("llm_retry_loop_exhausted", operation=operation, attempts=attempts)
        raise LLMError("llm_request_failed", "LLM request failed before completion")

    def _log_completion(
        self,
        *,
        operation: str,
        usage: LLMUsage,
        attempts: int,
        repaired: bool,
        started: float,
    ) -> None:
        logger.info(
            "llm_structured_completed",
            operation=operation,
            model=usage.model,
            attempts=attempts,
            repaired=repaired,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            total_tokens=usage.total_tokens,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    def _log_failure(self, *, operation: str, attempts: int, error: str | None) -> None:
        logger.warning(
            "llm_structured_failed",
            operation=operation,
            attempts=attempts,
            error_type="validation_error" if error else "unknown",
        )


def _unpack_response(response: Any) -> tuple[Any, Any, str | None]:
    """Normalize include_raw output and direct Pydantic responses."""
    if isinstance(response, dict) and ("parsed" in response or "raw" in response):
        raw = response.get("raw")
        parsed = response.get("parsed")
        parsing_error = response.get("parsing_error")
        return parsed, raw, str(parsing_error) if parsing_error is not None else None
    return response, None, None


def _format_error(error: str) -> str:
    """Trim validation error messages before sending them to logs or repair prompts."""
    return error.strip()[:_MAX_ERROR_CHARS]


def _coerce_int(value: object) -> int:
    """Convert token counts defensively."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float):
        return max(0, int(value))
    if isinstance(value, str):
        try:
            return max(0, int(value))
        except ValueError:
            return 0
    return 0


def _extract_usage(raw: Any, default_model: str) -> LLMUsage:
    """Read token usage from LangChain message metadata when available."""
    if raw is None:
        return LLMUsage(model=default_model)

    response_metadata = getattr(raw, "response_metadata", None)
    metadata = response_metadata if isinstance(response_metadata, dict) else {}
    model_name = metadata.get("model_name") or metadata.get("model") or default_model

    usage_metadata = getattr(raw, "usage_metadata", None)
    if isinstance(usage_metadata, dict):
        prompt = _coerce_int(usage_metadata.get("input_tokens"))
        completion = _coerce_int(usage_metadata.get("output_tokens"))
        total = _coerce_int(usage_metadata.get("total_tokens")) or prompt + completion
        return LLMUsage(
            model=str(model_name),
            prompt_tokens=prompt,
            completion_tokens=completion,
            total_tokens=total,
        )

    token_usage = metadata.get("token_usage")
    if isinstance(token_usage, dict):
        prompt = _coerce_int(token_usage.get("prompt_tokens"))
        completion = _coerce_int(token_usage.get("completion_tokens"))
        total = _coerce_int(token_usage.get("total_tokens")) or prompt + completion
        return LLMUsage(
            model=str(model_name),
            prompt_tokens=prompt,
            completion_tokens=completion,
            total_tokens=total,
        )

    return LLMUsage(model=str(model_name))


def _add_usage(first: LLMUsage, second: LLMUsage) -> LLMUsage:
    """Sum usage across attempts, keeping the latest reported model name."""
    return LLMUsage(
        model=second.model or first.model,
        prompt_tokens=first.prompt_tokens + second.prompt_tokens,
        completion_tokens=first.completion_tokens + second.completion_tokens,
        total_tokens=first.total_tokens + second.total_tokens,
    )
