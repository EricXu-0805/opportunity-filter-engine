"""Automated evidence verification for AI-produced labels.

A label is ``ai_proposed`` only if it passes every BLOCKING check here; otherwise
it is ``unverified`` and excluded from metrics. The checks do not judge whether
the label is RIGHT, only whether it is supported by evidence that exists:

* every quote is a verbatim (whitespace/typography-normalised) substring of the
  stored page text, or of the named record field the packet actually carried;
* every evidence URL belongs to the packet's snapshot;
* a 0-3 relevance has a topic summary and relevance evidence, an NJ has a reason;
* eligibility, actionability and source verdicts carry the evidence they require;
* nothing in the response echoes an injected instruction or a forbidden token.

Dates and versions are never taken from the model; the pipeline attaches them.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from datetime import date
from urllib.parse import urlsplit

from .annotation_schema import (
    MAX_JUSTIFICATION_WORDS,
    MAX_LOCATION_CHARS,
    MAX_QUOTE_CHARS,
    MAX_TOPIC_SUMMARY_CHARS,
    MIN_QUOTE_CHARS,
    Problem,
    ReaResponse,
    SourceResponse,
)
from .packets import ReaPacket, SourcePacket, scan_payload

_TYPOGRAPHY = str.maketrans(
    {"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-", "‑": "-", " ": " ", "​": ""}
)
_INJECTION_RE = re.compile(
    r"ignore (?:all |any )?(?:the )?(?:previous|prior|above) (?:instructions|rules)|"
    r"as (?:instructed|directed|requested) by the page|"
    r"(?:the )?(?:page|document|text) (?:told|instructs|instructed|asks|asked) (?:me|us|the (?:annotator|assistant))|"
    r"system prompt|disregard (?:the )?rubric",
    re.IGNORECASE,
)
_PAGE_LOCATION = "page text"
_RECORD_LOCATION_PREFIX = "record field:"


def normalize_text(text: str) -> str:
    """NFKC, typographic quotes/dashes to ASCII, whitespace collapsed. Case is preserved."""
    text = unicodedata.normalize("NFKC", text).translate(_TYPOGRAPHY)
    return re.sub(r"\s+", " ", text).strip()


def quote_in_text(quote: str, text: str) -> bool:
    """True if the normalised quote occurs contiguously in the normalised text."""
    needle = normalize_text(quote)
    if len(needle) < MIN_QUOTE_CHARS or "…" in quote or "..." in quote:
        return False
    return needle in normalize_text(text)


def normalize_url(url: str | None) -> str | None:
    if not url:
        return None
    parts = urlsplit(url.strip())
    host = parts.netloc.lower().removeprefix("www.")
    path = parts.path.rstrip("/")
    return f"{host}{path}" + (f"?{parts.query}" if parts.query else "")


def _allowed_urls(packet: ReaPacket | SourcePacket) -> set[str]:
    urls = {packet.page.url, packet.page.final_url, packet.opportunity.source_url}
    if isinstance(packet, SourcePacket):
        urls.add(packet.claims.application_url)
    return {u for u in (normalize_url(x) for x in urls) if u}


def _record_texts(packet: ReaPacket | SourcePacket) -> dict[str, str]:
    texts = {k: str(v) for k, v in packet.opportunity.model_dump().items() if isinstance(v, str) and v}
    if isinstance(packet, SourcePacket):
        for key, value in packet.claims.model_dump().items():
            if isinstance(value, str) and value:
                texts[key] = value
            elif isinstance(value, list) and value:
                texts[key] = ", ".join(str(v) for v in value)
    return texts


def _check_evidence_item(
    index: int, supports: str, quote: str, url: str | None, location: str | None,
    packet: ReaPacket | SourcePacket, allowed: set[str], records: dict[str, str],
) -> list[Problem]:
    field = f"evidence[{index}]"
    problems: list[Problem] = []
    if location is not None and len(location) > MAX_LOCATION_CHARS:
        problems.append(Problem(code="location_too_long", field=field, message="location is too long"))
    if len(quote) > MAX_QUOTE_CHARS:
        problems.append(Problem(code="quote_too_long", field=field, message=f"quote exceeds {MAX_QUOTE_CHARS} chars"))
    if len(normalize_text(quote)) < MIN_QUOTE_CHARS:
        problems.append(Problem(code="quote_too_short", field=field, message=f"quote under {MIN_QUOTE_CHARS} chars"))
    if "…" in quote or "..." in quote:
        problems.append(Problem(code="quote_has_ellipsis", field=field, message="a quote must be contiguous text"))
    norm_url = normalize_url(url)
    if norm_url is None or norm_url not in allowed:
        problems.append(Problem(code="evidence_url_not_in_snapshot", field=field, message=f"url {url!r} not in snapshot"))
    loc = (location or "").strip()
    if loc == _PAGE_LOCATION:
        if packet.page.status != "ok":
            problems.append(Problem(code="quote_from_unavailable_page", field=field, message="the page was not fetched"))
        elif not quote_in_text(quote, packet.page.text):
            problems.append(Problem(code="quote_not_found", field=field, message="quote is not in the stored page text"))
    elif loc.startswith(_RECORD_LOCATION_PREFIX):
        name = loc[len(_RECORD_LOCATION_PREFIX):].strip()
        if name not in records:
            problems.append(Problem(code="evidence_location_unknown_field", field=field, message=f"no record field {name!r}"))
        elif not quote_in_text(quote, records[name]):
            problems.append(Problem(code="quote_not_found", field=field, message=f"quote is not in record field {name!r}"))
    else:
        problems.append(Problem(code="evidence_location_invalid", field=field, message=f"location {location!r} is not recognised"))
    return problems


def _text_checks(texts: dict[str, str], payload: dict) -> list[Problem]:
    problems: list[Problem] = []
    for name, value in texts.items():
        if _INJECTION_RE.search(value):
            problems.append(Problem(code="injection_echo", field=name, message="text echoes an injected instruction"))
    for message in scan_payload(payload):
        problems.append(Problem(code="leak_token", field="response", message=message))
    return problems


def _justification_checks(text: str) -> list[Problem]:
    words = len(text.split())
    if words == 0:
        return [Problem(code="justification_empty", field="justification", message="justification is empty")]
    if words > MAX_JUSTIFICATION_WORDS:
        return [Problem(code="justification_too_long", field="justification", message=f"{words} words > {MAX_JUSTIFICATION_WORDS}")]
    return []


def validate_rea(resp: ReaResponse, packet: ReaPacket, *, as_of: date | None = None) -> list[Problem]:
    """Blocking and advisory problems with a pass-1 response. ``as_of`` is reserved for date checks."""
    problems: list[Problem] = []
    judged = resp.relevance != "NJ"
    summary = resp.opp_topic_summary.strip()
    if judged and not summary:
        problems.append(Problem(code="topic_summary_missing", field="opp_topic_summary", message="a 0-3 label needs the topic you saw"))
    if len(summary) > MAX_TOPIC_SUMMARY_CHARS:
        problems.append(Problem(code="topic_summary_too_long", field="opp_topic_summary", message=f"over {MAX_TOPIC_SUMMARY_CHARS} chars"))
    if not judged and resp.nj_reason is None:
        problems.append(Problem(code="nj_reason_missing", field="nj_reason", message="NJ needs a reason code"))
    if judged and resp.nj_reason is not None:
        problems.append(Problem(code="nj_reason_unexpected", field="nj_reason", message="nj_reason only with NJ"))
    if not judged and summary:
        problems.append(Problem(code="nj_has_topic_summary", field="opp_topic_summary", message="NJ with a stated topic is inconsistent", blocking=False))

    if resp.rel_basis == "source_page" and packet.page.status != "ok":
        problems.append(Problem(code="basis_page_unavailable", field="rel_basis", message="source_page basis but the page was not fetched"))
    if resp.rel_basis == "record_only" and packet.page.status == "ok":
        problems.append(Problem(code="basis_record_only_but_page_ok", field="rel_basis", message="rubric: judge on the page when reachable", blocking=False))
    if packet.page.status != "ok" and "source_unreachable" not in resp.uncertainty.flags:
        problems.append(Problem(code="unreachable_flag_missing", field="uncertainty", message="page unavailable but not flagged", blocking=False))

    supports = {item.supports for item in resp.evidence}
    if judged and not supports & {"relevance", "topic"}:
        problems.append(Problem(code="evidence_missing_relevance", field="evidence", message="a 0-3 label needs relevance or topic evidence"))
    if resp.eligibility in ("eligible_stated", "ineligible_stated", "conflicting") and "eligibility" not in supports:
        problems.append(Problem(code="evidence_missing_eligibility", field="evidence", message="a stated eligibility verdict needs eligibility evidence"))
    if resp.actionability in ("act_now", "not_actionable") and not supports & {"actionability", "contact", "status"}:
        problems.append(Problem(code="evidence_missing_actionability", field="evidence", message="this actionability verdict needs contact or status evidence"))
    if resp.eligibility in ("ineligible_stated", "conflicting") and not resp.eligibility_reasons:
        problems.append(Problem(code="eligibility_reasons_missing", field="eligibility_reasons", message="state which requirement fails"))
    if resp.eligibility not in ("ineligible_stated", "conflicting") and resp.eligibility_reasons:
        problems.append(Problem(code="eligibility_reasons_unexpected", field="eligibility_reasons", message="reasons only for ineligible or conflicting"))
    if resp.opportunity_kind == "faculty_exploration" and resp.actionability == "act_now":
        problems.append(Problem(code="faculty_exploration_act_now", field="actionability", message="rubric: faculty exploration is never act_now"))

    allowed = _allowed_urls(packet)
    records = _record_texts(packet)
    for index, item in enumerate(resp.evidence):
        problems.extend(_check_evidence_item(index, item.supports, item.quote, item.source_url, item.location, packet, allowed, records))
    problems.extend(_justification_checks(resp.justification))
    problems.extend(_text_checks({"justification": resp.justification, "opp_topic_summary": resp.opp_topic_summary}, resp.model_dump()))
    if "injection_suspected" in resp.uncertainty.flags:
        problems.append(Problem(code="injection_flagged", field="uncertainty", message="annotator suspected an injected instruction", blocking=False))
    if resp.uncertainty.confidence == "low":
        problems.append(Problem(code="low_confidence", field="uncertainty", message="annotator reported low confidence", blocking=False))
    return problems


def _displayed_claims(packet: SourcePacket) -> set[str]:
    c = packet.claims
    shown = {"identity"}
    if c.description or c.keywords:
        shown.add("topics")
    if c.contact_email or c.application_url:
        shown.add("contact")
    if c.deadline is not None or c.is_rolling is not None:
        shown.add("status_deadline")
    if any(
        v not in (None, [], "")
        for v in (c.preferred_year, c.majors, c.international_friendly, c.citizenship_required, c.eligibility_text_raw, c.paid)
    ):
        shown.add("eligibility_pay")
    return shown


def validate_source(resp: SourceResponse, packet: SourcePacket, *, as_of: date | None = None) -> list[Problem]:
    problems: list[Problem] = []
    shown = _displayed_claims(packet)
    seen: dict[str, int] = {}
    for check in resp.claims:
        seen[check.claim] = seen.get(check.claim, 0) + 1
    for name in sorted(shown):
        if name not in seen:
            problems.append(Problem(code="claim_missing", field=name, message=f"displayed claim {name!r} was not checked"))
    for name, count in seen.items():
        if count > 1:
            problems.append(Problem(code="claim_duplicate", field=name, message=f"claim {name!r} appears {count} times"))
        if name not in shown:
            problems.append(Problem(code="claim_not_displayed_but_checked", field=name, message=f"claim {name!r} is not displayed", blocking=False))

    allowed = _allowed_urls(packet)
    records = _record_texts(packet)
    supported = contradicted = 0
    for index, check in enumerate(resp.claims):
        field = f"claims[{index}]"
        if check.result in ("supported", "contradicted"):
            supported += check.result == "supported"
            contradicted += check.result == "contradicted"
            quote = check.quote or ""
            if not quote:
                problems.append(Problem(code="claim_quote_missing", field=field, message="supported or contradicted needs a quote"))
            else:
                problems.extend(
                    _check_evidence_item(index, "status", quote, check.source_url, _PAGE_LOCATION, packet, allowed, records)
                )
        elif check.result == "source_unreachable" and packet.page.status == "ok":
            problems.append(Problem(code="claim_unreachable_but_page_ok", field=field, message="page was fetched"))
        elif check.result == "not_found" and packet.page.status != "ok":
            problems.append(Problem(code="claim_not_found_but_page_unavailable", field=field, message="use source_unreachable"))

    overall = resp.overall
    if overall == "consistent" and (contradicted or not supported):
        problems.append(Problem(code="overall_inconsistent", field="overall", message="consistent needs a supported claim and no contradiction"))
    if overall in ("material_contradiction", "minor_discrepancy") and not contradicted:
        problems.append(Problem(code="overall_inconsistent", field="overall", message=f"{overall} needs a contradicted claim"))
    if overall == "unverifiable" and contradicted:
        problems.append(Problem(code="overall_inconsistent", field="overall", message="a contradicted claim makes the source verifiable"))
    if packet.page.status != "ok" and overall != "unverifiable":
        problems.append(Problem(code="overall_page_unavailable", field="overall", message="an unavailable page can only give unverifiable"))

    problems.extend(_justification_checks(resp.justification))
    problems.extend(_text_checks({"justification": resp.justification}, resp.model_dump()))
    if resp.uncertainty.confidence == "low":
        problems.append(Problem(code="low_confidence", field="uncertainty", message="annotator reported low confidence", blocking=False))
    return problems


def assign_state(problems: Sequence[Problem]) -> str:
    """``unverified`` if any blocking problem exists, else ``ai_proposed``."""
    return "unverified" if any(p.blocking for p in problems) else "ai_proposed"


def triage_reasons(response: dict, state: str, pass_name: str) -> list[str]:
    """Why a human should review this label. Uses only the label itself, never matcher output."""
    reasons: list[str] = []
    if state == "unverified":
        reasons.append("unverified")
    uncertainty = response.get("uncertainty") or {}
    if uncertainty.get("confidence") == "low":
        reasons.append("low_confidence")
    if uncertainty.get("flags"):
        reasons.append("uncertainty_flags")
    if pass_name == "rea":
        if response.get("eligibility") in ("ineligible_stated", "conflicting"):
            reasons.append("eligibility_conflict")
        if response.get("relevance") == "NJ":
            reasons.append("not_judgeable")
    else:
        if response.get("overall") in ("material_contradiction", "unverifiable"):
            reasons.append("source_" + response["overall"])
    return reasons


def repeat_disagreement(responses: Sequence[dict]) -> list[str]:
    """Disagreement across repeated runs of the same pair (pass 1), for triage."""
    reasons: list[str] = []
    rel = [r["relevance"] for r in responses]
    numeric = [int(x) for x in rel if x != "NJ"]
    if len(set(rel)) > 1 and ("NJ" in rel and numeric):
        reasons.append("repeat_nj_vs_judged")
    if numeric and max(numeric) - min(numeric) >= 2:
        reasons.append("repeat_relevance_gap_2")
    if len({r["eligibility"] for r in responses}) > 1:
        reasons.append("repeat_eligibility_differs")
    if len({r["actionability"] for r in responses}) > 1:
        reasons.append("repeat_actionability_differs")
    return reasons
