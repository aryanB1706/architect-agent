"""Shared Pydantic configuration for API and domain schemas."""

from pydantic import BaseModel, ConfigDict


class Schema(BaseModel):
    """Base model that rejects unknown fields and trims user-facing strings."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
