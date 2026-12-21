"""Application errors with stable HTTP mappings."""

from uuid import UUID


class ApplicationError(Exception):
    """A deliberate application error safe to return to an API client."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int,
        *,
        details: list[dict[str, object]] | dict[str, object] | None = None,
        run_id: UUID | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details
        self.run_id = run_id


class LLMConfigurationError(ApplicationError):
    """Raised when the LLM gateway is missing required configuration."""

    def __init__(self, message: str) -> None:
        super().__init__("llm_not_configured", message, 503)


class LLMError(ApplicationError):
    """Raised when an LLM call fails after retries."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: list[dict[str, object]] | dict[str, object] | None = None,
    ) -> None:
        super().__init__(code, message, 502, details=details)


class LLMValidationError(LLMError):
    """Raised when structured LLM output stays invalid after one repair attempt."""

    def __init__(
        self,
        message: str,
        *,
        details: list[dict[str, object]] | dict[str, object] | None = None,
    ) -> None:
        super().__init__("llm_output_invalid", message, details=details)
