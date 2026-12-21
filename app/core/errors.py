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
