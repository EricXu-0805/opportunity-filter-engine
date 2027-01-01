"""Strict wire contract for full-target résumé suggestions; no legacy trimming."""
from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.lib.request_body import known_keys
from backend.lib.target_resume_support_schema import ResumeSupportGroup

PIPELINE_VERSION = "full-target-v6"
MAX_DOCUMENT_BYTES = 2 * 1024 * 1024
MAX_BODY_BYTES = MAX_DOCUMENT_BYTES + 64 * 1024
MAX_UNITS = 20
# One generation call writes at most this many experience rewrites.
MAX_EXPERIENCE_UNITS = 8
MAX_ORIGINAL_CHARACTERS = 16000
MAX_EXPERIENCE_CHARACTERS = 6000
MAX_TARGET_CHARACTERS = 24000
MAX_PROMPT_CHARACTERS = 60000
# Direction is repeated in every batch; a longer statement is refused by name, never clipped.
MAX_DIRECTION_CHARACTERS = 8000
MAX_SAFE_INTEGER = 9007199254740991


class FullTargetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    _known_keys = model_validator(mode="before")(known_keys)
    version: Literal[1]
    request_id: str = Field(min_length=1, max_length=80)
    locale: Literal["en", "zh"]
    include_check_version: bool = False
    include_generation_version: bool = False
    # A JSON string, which a strict UUID field refuses. Sent, the answer carries `ai_usage`.
    action_id: UUID | None = Field(default=None, strict=False)
    draft: dict[str, Any]
    document_signature: str = Field(pattern=r"^v1:sha256:[0-9a-f]{64}$")
    support_groups: list[ResumeSupportGroup] | None = Field(default=None, max_length=24)
    selected_unit_ids: list[str] = Field(min_length=1, max_length=MAX_UNITS)

    @field_validator("support_groups", mode="before")
    @classmethod
    def support_selection_is_list(cls, value):
        if type(value) is not list:
            raise ValueError("invalid_support_groups")
        return value

    @field_validator("version", mode="before")
    @classmethod
    def integer_version(cls, value):
        if type(value) is not int:
            raise ValueError("invalid_version")
        return value

    @field_validator("request_id")
    @classmethod
    def safe_id(cls, value):
        if not value.strip() or "\x00" in value:
            raise ValueError("invalid_request_id")
        value.encode("utf-8")
        return value
