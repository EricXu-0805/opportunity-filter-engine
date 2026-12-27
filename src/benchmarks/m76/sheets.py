"""Blind annotation sheets for the human reviewer.

Context columns are read-only and come from the same blind packets the AI sees:
no score, rank, bucket, stratum, reasons, probe type or duplicate status, and no
AI label (the independent sheet is built before any AI label is shown). The label
columns use exactly the vocabulary of ``annotation_schema``, and the human's
evidence quotes get the same verbatim check against the stored page text as the
AI's, so the two instruments are held to one standard.

Header-only templates are public (``docs/m76/templates``); filled sheets are
private and are written only through ``private_guard``.
"""
from __future__ import annotations

import csv
import random
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .annotation_schema import (
    ACTIONABILITY,
    CLAIM_RESULTS,
    ELIGIBILITY,
    ELIGIBILITY_REASONS,
    MAX_TOPIC_SUMMARY_CHARS,
    NJ_REASONS,
    OPPORTUNITY_KIND,
    REL_BASIS,
    RELEVANCE,
    SOURCE_OVERALL,
)
from .packets import DisplayedClaims, OpportunityIdentity, ProfileCard, ReaPacket, SourcePacket, scan_payload
from .validators import normalize_url, quote_in_text

SOURCE_STATUS = ("ok", "blocked", "unreachable", "non_text", "changed_since_collection")

CONTEXT_COLUMNS = (
    "pair_id", "profile_school", "profile_year", "profile_major", "profile_college", "profile_international",
    "profile_seeking", "profile_desired_fields", "profile_interests_text", "profile_coursework",
    "opp_title", "opp_school", "opp_department", "opp_pi_name", "opp_record_kind", "opp_source_url",
)
LABEL_COLUMNS = (
    "rel", "nj_reason", "opp_topic_summary", "rel_basis", "eligibility", "eligibility_reasons",
    "opportunity_kind", "actionability", "evidence_quote", "evidence_url", "page_accessed_at", "source_status",
    "domain_familiarity", "time_spent_s", "notes", "labeled_at",
)
RELEVANCE_SHEET_COLUMNS = CONTEXT_COLUMNS + LABEL_COLUMNS

SOURCE_CONTEXT_COLUMNS = (
    "pair_id", "opp_title", "opp_source_url", "displayed_description", "displayed_keywords", "displayed_deadline",
    "displayed_contact", "displayed_eligibility_pay",
)
SOURCE_LABEL_COLUMNS = (
    "claim_identity", "claim_topics", "claim_contact", "claim_status_deadline", "claim_eligibility_pay", "overall",
    "source_quote", "source_url_checked", "accessed_at", "source_status", "notes",
)
SOURCE_SHEET_COLUMNS = SOURCE_CONTEXT_COLUMNS + SOURCE_LABEL_COLUMNS

ALLOWED_VALUES: dict[str, Sequence[str]] = {
    "rel": RELEVANCE, "nj_reason": ("",) + NJ_REASONS, "rel_basis": REL_BASIS, "eligibility": ELIGIBILITY,
    "opportunity_kind": OPPORTUNITY_KIND, "actionability": ACTIONABILITY, "source_status": SOURCE_STATUS,
    "domain_familiarity": ("1", "2", "3", "4", "5"),
    **{f"claim_{c}": CLAIM_RESULTS for c in ("identity", "topics", "contact", "status_deadline", "eligibility_pay")},
    "overall": SOURCE_OVERALL,
}

# The owner's single working sheet for the offline pilot (PROJECT_LOG D-051). It carries the opportunity id,
# which the blind sheets leave out, and plain names for three M76 label columns.
ANNOTATION_NAMES = {"rel": "fit_0_3", "actionability": "availability", "overall": "site_agreement"}
ANNOTATION_CONTEXT_COLUMNS = (
    "pair_id", "opportunity_id", *CONTEXT_COLUMNS[1:], *(c for c in SOURCE_CONTEXT_COLUMNS if c.startswith("displayed_")),
)
ANNOTATION_LABEL_COLUMNS = (
    "fit_0_3", "availability", "site_agreement", "site_discrepancy",
    *(c for c in LABEL_COLUMNS if c not in ANNOTATION_NAMES),
)
ANNOTATION_SHEET_COLUMNS = ANNOTATION_CONTEXT_COLUMNS + ANNOTATION_LABEL_COLUMNS
ANNOTATION_ALLOWED_VALUES: dict[str, Sequence[str]] = {
    **{ANNOTATION_NAMES.get(k, k): v for k, v in ALLOWED_VALUES.items()}, "eligibility_reasons": ELIGIBILITY_REASONS,
}


def _join(values: Sequence[Any]) -> str:
    return "; ".join(str(v) for v in values)


def relevance_row(packet: ReaPacket) -> dict[str, str]:
    return relevance_row_from(packet.pair_id, packet.profile, packet.opportunity)


def relevance_row_from(pair_id: str, p: ProfileCard, o: OpportunityIdentity) -> dict[str, str]:
    """A blank relevance row from the same allow-listed card and identity a packet carries (no page needed)."""
    row = {
        "pair_id": pair_id, "profile_school": p.school, "profile_year": p.year, "profile_major": p.major,
        "profile_college": p.college, "profile_international": "yes" if p.international_student else "no",
        "profile_seeking": _join(p.seeking_type), "profile_desired_fields": _join(p.desired_fields),
        "profile_interests_text": p.research_interests_text, "profile_coursework": _join(p.coursework),
        "opp_title": o.title, "opp_school": o.school or "", "opp_department": o.department or "",
        "opp_pi_name": o.pi_name or "", "opp_record_kind": o.record_kind, "opp_source_url": o.source_url or "",
    }
    return {**row, **{c: "" for c in LABEL_COLUMNS}}


def source_row(packet: SourcePacket) -> dict[str, str]:
    return source_row_from(packet.pair_id, packet.opportunity, packet.claims)


def source_row_from(pair_id: str, identity: OpportunityIdentity, c: DisplayedClaims) -> dict[str, str]:
    """A blank source-consistency row from the displayed claims (no page needed)."""
    row = {
        "pair_id": pair_id, "opp_title": identity.title,
        "opp_source_url": identity.source_url or "", "displayed_description": c.description,
        "displayed_keywords": _join(c.keywords),
        "displayed_deadline": f"{c.deadline or ''}{' (estimate)' if c.deadline_is_estimate else ''}".strip(),
        "displayed_contact": _join([x for x in (c.contact_email, c.application_url) if x]),
        "displayed_eligibility_pay": _join(
            [f"years: {_join(c.preferred_year)}" if c.preferred_year else "", f"majors: {_join(c.majors)}" if c.majors else "",
             f"international: {c.international_friendly}" if c.international_friendly else "",
             f"pay: {c.paid}" if c.paid else ""]
        ).strip("; "),
    }
    return {**row, **{col: "" for col in SOURCE_LABEL_COLUMNS}}


def annotation_row_from(relevance: Mapping[str, str], identity: OpportunityIdentity, claims: DisplayedClaims) -> dict[str, str]:
    """A blank annotation row, without the opportunity id, from a blank relevance row and the displayed claims."""
    row = {**source_row_from(relevance["pair_id"], identity, claims), **relevance}
    return {c: row[c] if c in ANNOTATION_CONTEXT_COLUMNS else "" for c in ANNOTATION_SHEET_COLUMNS if c != "opportunity_id"}


def blind_rows(rows: Sequence[dict[str, str]], *, shuffle_seed: str) -> list[dict[str, str]]:
    """Leak-scanned rows in a seeded shuffled order, so row order carries no information."""
    out = [dict(row) for row in rows]
    for row in out:
        problems = scan_payload(row)
        if problems:
            raise ValueError(f"blind sheet row leaks matcher information: {problems}")
    random.Random(shuffle_seed).shuffle(out)
    return out


def blind_relevance_rows(packets: Sequence[ReaPacket], *, shuffle_seed: str) -> list[dict[str, str]]:
    """One row per pair, in a seeded shuffled order so row order carries no information."""
    return blind_rows([relevance_row(p) for p in packets], shuffle_seed=shuffle_seed)


def validate_returned_relevance_rows(
    rows: Sequence[Mapping[str, str]], packets: Mapping[str, ReaPacket] | None = None
) -> list[str]:
    """Problems in a human-completed relevance sheet; evidence quotes are checked against the page when given."""
    problems: list[str] = []
    for index, row in enumerate(rows, start=1):
        pid = row.get("pair_id", f"row{index}")
        for col, allowed in ALLOWED_VALUES.items():
            if col in row and col in LABEL_COLUMNS and row[col] not in allowed and not (col == "domain_familiarity" and not row[col]):
                problems.append(f"{pid}: {col}={row[col]!r} not in {list(allowed)}")
        rel = row.get("rel", "")
        if rel == "":
            problems.append(f"{pid}: rel is empty")
            continue
        summary = row.get("opp_topic_summary", "").strip()
        if rel != "NJ" and not summary:
            problems.append(f"{pid}: a 0-3 label needs opp_topic_summary")
        if len(summary) > MAX_TOPIC_SUMMARY_CHARS:
            problems.append(f"{pid}: opp_topic_summary over {MAX_TOPIC_SUMMARY_CHARS} chars")
        if rel == "NJ" and not row.get("nj_reason"):
            problems.append(f"{pid}: NJ needs nj_reason")
        reasons = [r.strip() for r in row.get("eligibility_reasons", "").split(";") if r.strip()]
        bad = [r for r in reasons if r not in ELIGIBILITY_REASONS]
        if bad:
            problems.append(f"{pid}: unknown eligibility_reasons {bad}")
        if row.get("eligibility") in ("ineligible_stated", "conflicting") and not reasons:
            problems.append(f"{pid}: eligibility {row.get('eligibility')} needs reasons")
        quote = row.get("evidence_quote", "").strip()
        if quote and packets is not None and pid in packets:
            packet = packets[pid]
            if packet.page.status == "ok" and not quote_in_text(quote, packet.page.text):
                problems.append(f"{pid}: evidence_quote is not in the stored page text")
            url = normalize_url(row.get("evidence_url"))
            allowed_urls = {normalize_url(u) for u in (packet.page.url, packet.page.final_url, packet.opportunity.source_url)}
            if url not in allowed_urls:
                problems.append(f"{pid}: evidence_url is not in the snapshot")
        elif rel != "NJ" and not quote and row.get("source_status", "ok") == "ok":
            problems.append(f"{pid}: a judged label needs evidence_quote and evidence_url")
    return problems


def header_csv(columns: Sequence[str]) -> str:
    import io

    buffer = io.StringIO()
    csv.writer(buffer, lineterminator="\n").writerow(columns)
    return buffer.getvalue()


def write_public_template(path: Path, columns: Sequence[str]) -> None:
    """Header-only template. Never call this with data."""
    Path(path).write_text(header_csv(columns), encoding="utf-8")
