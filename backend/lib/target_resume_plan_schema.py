"""Strict whole-document selection-plan wire contract; no implicit trimming."""
from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.lib.request_body import known_keys
from backend.lib.target_resume_support_schema import ResumeSupportGroup

PIPELINE_VERSION = "full-target-plan-v6"
MAX_PROMPT_CHARACTERS = 120000
MAX_BODY_BYTES = 2 * 1024 * 1024 + 64 * 1024


class PlanOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    _known_keys = model_validator(mode="before")(known_keys)
    target_pages: Literal[1, 2]

    @field_validator("target_pages", mode="before")
    @classmethod
    def integer_pages(cls, value):
        if type(value) is not int:
            raise ValueError("invalid_target_pages")
        return value


class FullTargetPlanRequest(BaseModel):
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
    options: PlanOptions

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
