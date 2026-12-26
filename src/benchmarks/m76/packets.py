"""Blind annotation packets.

What the annotator is allowed to see, enforced structurally and by scanning.

* Structural: packet models are ``extra='forbid'`` and are built field by field
  from a whitelist. There is no field a score, rank, bucket, stratum or
  matcher-generated reason could travel in, and the builders refuse a
  ``MatchResult``-like object outright.
* Scanning: ``scan_payload`` rejects forbidden keys at any depth and forbidden
  machine tokens in any string, and runs over the final request body as well.
* Preparedness is excluded by construction. The profile card carries topical and
  eligibility attributes only (no skills, experience level, résumé state),
  because research relevance is topical alignment alone.

Two packets, two passes: ``ReaPacket`` (relevance, eligibility, actionability)
sees the profile, the opportunity's identity and the official page text;
``SourcePacket`` (source consistency) sees the opportunity's displayed claims and
the page. Source pages are untrusted data.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator, Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

PAIR_ID_RE = re.compile(r"^(?:[0-9a-f]{16}|fixture-[a-z0-9-]{3,40})$")
MAX_PAGE_CHARS = 60_000
MAX_DESCRIPTION_CHARS = 4_000

# Matcher outputs and benchmark bookkeeping the annotator must never receive.
FORBIDDEN_KEYS = frozenset(
    {
        "score", "final_score", "eligibility_score", "readiness_score", "upside_score", "rank", "served_rank",
        "bucket", "reasons_fit", "reasons_gap", "next_steps", "ai_reason", "unknowns", "field_relevant",
        "actionable", "evidence_rank", "matcher_version", "stratum", "probe", "probe_type", "duplicate", "track",
        "opportunity_id", "profile_id", "match_reasons", "fit_reasons", "is_holdout", "holdout",
    }
)
# Machine-form tokens that do not occur in natural prose.
FORBIDDEN_TOKENS = (
    "final_score", "eligibility_score", "readiness_score", "upside_score", "reasons_fit", "reasons_gap",
    "ai_reason", "served_rank", "high_priority", "good_match", "low_fit", "matcher_version", "evidence_rank",
)

# The profile card is an allow-list. Excluded on purpose: hard_skills, experience_level, resume_ready,
# can_cold_email, exploring, search_weight, preferences, include_cross_school, name.
PROFILE_CARD_FIELDS = (
    "school", "home_school", "year", "major", "college", "international_student", "seeking_type",
    "desired_fields", "secondary_interests", "research_interests_text", "coursework",
)
PROFILE_CARD_EXCLUDED = (
    "hard_skills", "experience_level", "resume_ready", "can_cold_email", "exploring", "search_weight",
    "preferences", "include_cross_school", "name",
)


class PacketError(ValueError):
    pass


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PageSnapshot(_Strict):
    url: str
    final_url: str | None
    status: Literal["ok", "blocked", "unreachable", "non_text"]
    fetched_at: str | None
    sha256: str | None
    text: str
    truncated: bool
    original_chars: int


class ProfileCard(_Strict):
    school: str
    home_school: str
    year: str
    major: str
    college: str
    international_student: bool
    seeking_type: list[str]
    desired_fields: list[str]
    secondary_interests: list[str]
    research_interests_text: str
    coursework: list[str]


class OpportunityIdentity(_Strict):
    title: str
    school: str | None
    organization: str | None
    department: str | None
    lab_or_program: str | None
    pi_name: str | None
    record_kind: Literal["faculty_contact", "listing", "unknown"]
    source_url: str | None


class DisplayedClaims(_Strict):
    description: str
    description_truncated: bool
    keywords: list[str]
    deadline: str | None
    deadline_is_estimate: bool | None
    is_rolling: bool | None
    paid: str | None
    location: str | None
    contact_email: str | None
    preferred_year: list[str]
    majors: list[str]
    international_friendly: str | None
    citizenship_required: bool | None
    eligibility_text_raw: str | None
    application_url: str | None
    contact_method: str | None


class ReaPacket(_Strict):
    pair_id: str
    profile: ProfileCard
    opportunity: OpportunityIdentity
    page: PageSnapshot


class SourcePacket(_Strict):
    pair_id: str
    opportunity: OpportunityIdentity
    claims: DisplayedClaims
    page: PageSnapshot


def make_page_snapshot(
    *,
    url: str,
    text: str,
    status: str,
    fetched_at: str | None,
    final_url: str | None = None,
    max_chars: int = MAX_PAGE_CHARS,
) -> PageSnapshot:
    """Wrap fetched page text. ``fetched_at`` comes from the fetcher, never from the model.

    Truncation is recorded (``truncated`` / ``original_chars``), never silent, and the
    hash covers the FULL original text so a stored snapshot can be matched to it.
    """
    full_hash = hashlib.sha256(text.encode("utf-8")).hexdigest() if text else None
    clipped = text[:max_chars]
    return PageSnapshot(
        url=url, final_url=final_url, status=status, fetched_at=fetched_at, sha256=full_hash,
        text=clipped, truncated=len(text) > max_chars, original_chars=len(text),
    )


def _reject_matcher_object(obj: Any) -> None:
    if isinstance(obj, Mapping):
        bad = sorted(k for k in obj if str(k).lower() in FORBIDDEN_KEYS)
        if bad:
            raise PacketError(f"matcher or benchmark fields passed to a packet builder: {bad}")
        return
    if any(hasattr(obj, name) for name in ("final_score", "bucket", "reasons_fit")):
        raise PacketError("a matcher result object was passed to a packet builder")


def build_profile_card(profile: Mapping[str, Any]) -> ProfileCard:
    """Allow-list projection of a ranker-side profile dict."""
    return ProfileCard(**{name: profile.get(name, [] if name in _LIST_FIELDS else "") for name in PROFILE_CARD_FIELDS})


_LIST_FIELDS = {"seeking_type", "desired_fields", "secondary_interests", "coursework"}


def build_identity(record: Mapping[str, Any]) -> OpportunityIdentity:
    _reject_matcher_object(record)
    from src.evidence import record_kind

    return OpportunityIdentity(
        title=str(record.get("title") or ""),
        school=record.get("school"),
        organization=record.get("organization"),
        department=record.get("department"),
        lab_or_program=record.get("lab_or_program"),
        pi_name=record.get("pi_name"),
        record_kind=record_kind(dict(record)),
        source_url=record.get("source_url") or record.get("url"),
    )


def build_claims(record: Mapping[str, Any]) -> DisplayedClaims:
    """The claims the product DISPLAYS for this record, for the source-consistency pass."""
    _reject_matcher_object(record)
    elig = record.get("eligibility") or {}
    app = record.get("application") or {}
    description = str(record.get("description_clean") or "")
    return DisplayedClaims(
        description=description[:MAX_DESCRIPTION_CHARS],
        description_truncated=len(description) > MAX_DESCRIPTION_CHARS,
        keywords=[str(k) for k in (record.get("keywords") or [])][:40],
        deadline=record.get("deadline"),
        deadline_is_estimate=record.get("deadline_is_estimate"),
        is_rolling=record.get("is_rolling"),
        paid=record.get("paid"),
        location=record.get("location"),
        contact_email=record.get("contact_email"),
        preferred_year=[str(y) for y in (elig.get("preferred_year") or [])],
        majors=[str(m) for m in (elig.get("majors") or [])],
        international_friendly=elig.get("international_friendly"),
        citizenship_required=elig.get("citizenship_required"),
        eligibility_text_raw=elig.get("eligibility_text_raw"),
        application_url=app.get("application_url"),
        contact_method=app.get("contact_method"),
    )


def build_rea_packet(pair_id: str, profile: Mapping[str, Any], record: Mapping[str, Any], page: PageSnapshot) -> ReaPacket:
    _reject_matcher_object(profile)
    return ReaPacket(
        pair_id=pair_id, profile=build_profile_card(profile), opportunity=build_identity(record), page=page
    )


def build_source_packet(pair_id: str, record: Mapping[str, Any], page: PageSnapshot) -> SourcePacket:
    return SourcePacket(pair_id=pair_id, opportunity=build_identity(record), claims=build_claims(record), page=page)


def _walk(node: Any, path: str = "") -> Iterator[tuple[str, str, Any]]:
    """Yield (path, kind, value) for every dict key and string value."""
    if isinstance(node, Mapping):
        for key, value in node.items():
            yield f"{path}/{key}", "key", key
            yield from _walk(value, f"{path}/{key}")
    elif isinstance(node, list | tuple):
        for index, item in enumerate(node):
            yield from _walk(item, f"{path}[{index}]")
    elif isinstance(node, str):
        yield path, "string", node


def scan_payload(payload: Any) -> list[str]:
    """Forbidden keys at any depth and forbidden tokens in any string."""
    problems: list[str] = []
    for path, kind, value in _walk(payload):
        if kind == "key" and str(value).lower() in FORBIDDEN_KEYS:
            problems.append(f"forbidden key {value!r} at {path}")
        elif kind == "string":
            lowered = value.lower()
            for token in FORBIDDEN_TOKENS:
                if token in lowered:
                    problems.append(f"forbidden token {token!r} in value at {path}")
    return problems


def packet_problems(packet: ReaPacket | SourcePacket) -> list[str]:
    """Every reason this packet may not be sent to the annotator; empty means clean."""
    problems = scan_payload(packet.model_dump())
    if not PAIR_ID_RE.match(packet.pair_id):
        problems.append(f"pair_id {packet.pair_id!r} is not an opaque id")
    page = packet.page
    if page.status == "ok" and not page.text.strip():
        problems.append("page status is ok but the text is empty")
    if page.status != "ok" and page.text.strip():
        problems.append(f"page status is {page.status} but text is present")
    if page.status == "ok" and not (page.fetched_at and page.sha256):
        problems.append("an ok page needs fetched_at and sha256 from the fetcher")
    if isinstance(packet, ReaPacket):
        absent = set(PROFILE_CARD_EXCLUDED) & set(packet.profile.model_dump())
        if absent:
            problems.append(f"preparedness or product fields present in the profile card: {sorted(absent)}")
    return problems


def assert_packet_clean(packet: ReaPacket | SourcePacket) -> None:
    problems = packet_problems(packet)
    if problems:
        raise PacketError("; ".join(problems))


def input_hash(packet: ReaPacket | SourcePacket) -> str:
    body = json.dumps(packet.model_dump(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()
