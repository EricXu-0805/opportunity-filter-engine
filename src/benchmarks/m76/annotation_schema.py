"""Annotation vocabularies, the Claude response schema, and the pipeline record.

Two layers, kept apart on purpose:

* ``ReaResponse`` / ``SourceResponse`` are the fields the MODEL produces. They
  are exported as the JSON schema for ``output_config.format``.
* ``AnnotationRecord`` wraps a response with metadata the PIPELINE supplies
  (model id, prompt hash, access time, input and fetch hashes, label state). The
  model never reports its own dates or versions.

Structured outputs reject string and numeric constraints, so the exported schema
drops them (``to_structured_output_schema``) and ``validators`` enforces every one
client-side.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# --- vocabularies (shared by the model schema, the human sheets and the validators) ---

RELEVANCE = ("0", "1", "2", "3", "NJ")
NJ_REASONS = ("topic_unknown", "source_unreachable_record_empty", "topic_generic_boilerplate")
REL_BASIS = ("source_page", "record_only")
ELIGIBILITY = ("eligible_stated", "ineligible_stated", "not_stated", "conflicting", "unable_to_determine")
ELIGIBILITY_REASONS = ("class_year", "major", "citizenship_work_auth", "campus_affiliation", "degree_level", "other")
OPPORTUNITY_KIND = ("confirmed_opening", "program_application", "faculty_exploration", "internship_posting", "other_unclear")
ACTIONABILITY = ("act_now", "act_with_caveat", "not_actionable", "unable_to_determine")
CONFIDENCE = ("low", "medium", "high")
FLAGS = (
    "thin_evidence",
    "source_unreachable",
    "ambiguous_rubric_case",
    "conflicting_sources",
    "possible_stale",
    "injection_suspected",
)
EVIDENCE_SUPPORTS = ("relevance", "eligibility", "actionability", "topic", "contact", "status", "identity")
CLAIMS = ("identity", "topics", "contact", "status_deadline", "eligibility_pay")
CLAIM_RESULTS = ("supported", "contradicted", "not_found", "source_unreachable", "not_displayed")
SOURCE_OVERALL = ("consistent", "minor_discrepancy", "material_contradiction", "unverifiable")
LABEL_STATES = ("ai_proposed", "unverified", "human_independent", "human_verified", "human_corrected")
INSTRUMENTS = ("claude_api", "dry_run_fixture")
PASSES = ("rea", "source")

# Client-side limits (not expressible in the structured-output schema).
MAX_TOPIC_SUMMARY_CHARS = 120
MAX_QUOTE_CHARS = 300
MIN_QUOTE_CHARS = 20
MAX_JUSTIFICATION_WORDS = 80
MAX_LOCATION_CHARS = 80


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EvidenceItem(_Strict):
    supports: Literal["relevance", "eligibility", "actionability", "topic", "contact", "status", "identity"]
    quote: str
    source_url: str
    location: str = Field(description="'page text' or 'record field: <name>'")


class Uncertainty(_Strict):
    confidence: Literal["low", "medium", "high"]
    flags: list[
        Literal[
            "thin_evidence",
            "source_unreachable",
            "ambiguous_rubric_case",
            "conflicting_sources",
            "possible_stale",
            "injection_suspected",
        ]
    ]


class ReaResponse(_Strict):
    """Pass 1: research relevance, eligibility and actionability for one pair."""

    relevance: Literal["0", "1", "2", "3", "NJ"]
    nj_reason: Literal["topic_unknown", "source_unreachable_record_empty", "topic_generic_boilerplate"] | None
    opp_topic_summary: str
    rel_basis: Literal["source_page", "record_only"]
    eligibility: Literal["eligible_stated", "ineligible_stated", "not_stated", "conflicting", "unable_to_determine"]
    eligibility_reasons: list[
        Literal["class_year", "major", "citizenship_work_auth", "campus_affiliation", "degree_level", "other"]
    ]
    opportunity_kind: Literal[
        "confirmed_opening", "program_application", "faculty_exploration", "internship_posting", "other_unclear"
    ]
    actionability: Literal["act_now", "act_with_caveat", "not_actionable", "unable_to_determine"]
    evidence: list[EvidenceItem]
    justification: str
    uncertainty: Uncertainty


class ClaimCheck(_Strict):
    claim: Literal["identity", "topics", "contact", "status_deadline", "eligibility_pay"]
    result: Literal["supported", "contradicted", "not_found", "source_unreachable", "not_displayed"]
    quote: str | None
    source_url: str | None


class SourceResponse(_Strict):
    """Pass 2: do the product's displayed claims match the official page?"""

    claims: list[ClaimCheck]
    overall: Literal["consistent", "minor_discrepancy", "material_contradiction", "unverifiable"]
    justification: str
    uncertainty: Uncertainty


class Problem(_Strict):
    code: str
    field: str
    message: str
    blocking: bool = True


class AnnotationRecord(_Strict):
    """One annotation event: the model's response plus pipeline-supplied metadata."""

    pair_id: str
    pass_name: Literal["rea", "source"]
    instrument: Literal["claude_api", "dry_run_fixture"]
    official: bool
    model_id: str
    effort: str | None
    prompt_version: str
    prompt_sha256: str
    rubric_version: str
    schema_version: str
    run_id: str
    repeat_index: int
    input_hash: str
    fetch_hash: str | None
    accessed_at: str | None
    state: Literal["ai_proposed", "unverified", "human_independent", "human_verified", "human_corrected"]
    problems: list[Problem]
    response: dict[str, Any]


_UNSUPPORTED_KEYWORDS = frozenset(
    {
        "minLength", "maxLength", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
        "minItems", "maxItems", "uniqueItems", "pattern", "title", "default", "examples",
    }
)


def _strip(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: _strip(v) for k, v in node.items() if k not in _UNSUPPORTED_KEYWORDS}
    if isinstance(node, list):
        return [_strip(item) for item in node]
    return node


def to_structured_output_schema(model: type[BaseModel]) -> dict[str, Any]:
    """JSON schema for ``output_config.format``: refs kept, unsupported constraints removed.

    Every object must carry ``additionalProperties: false`` (pydantic's
    ``extra='forbid'`` already emits it); a check below refuses a schema that
    does not, so a future model edit cannot silently weaken the contract.
    """
    schema = _strip(model.model_json_schema())

    def walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object" and node.get("additionalProperties") is not False:
                raise ValueError(f"object at {path} lacks additionalProperties: false")
            for key, value in node.items():
                walk(value, f"{path}/{key}")
        elif isinstance(node, list):
            for index, item in enumerate(node):
                walk(item, f"{path}[{index}]")

    walk(schema, "#")
    return schema
