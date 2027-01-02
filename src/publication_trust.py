"""The publication-trust boundary: fail-closed attribution gating.

A publication may be used for professor-specific matching or personalization
ONLY when its attribution to that professor is explicitly verified —
``metadata.publication_attribution_status == "verified_author_id"``, stamped
by ``src/collectors/openalex_enrich.apply_works`` when the works were fetched
through a resolved OpenAlex author id (the gated ``_match_author``
institution + surname + field resolution).

Everything else fails closed: ``name_match`` (works whose only person linkage
is a name-derived key), ``pending_remediation`` (works a superseded gate chose,
withdrawn from trust until the current gate has re-judged them), records
enriched before the stamp existed (field absent), and unknown/junk values are
all treated as UNVERIFIED. Unverified works may stay in the corpus as internal
attribution *candidates* for the recollection/verification effort, but no
serving or generation path may use them as professor-specific signal: not match
scoring or match reasons, not Ask-AI context, not resume personalization, not
cold-email personalization, and not API/frontend exposure as the professor's
publications.

The allowed condition is equality with the verified literal — never a
"not rejected" / "not unverified" complement, which would fail OPEN on new or
malformed statuses.

This module is dependency-free so both the pipeline (``src/``) and serving
(``backend/``) sides import the SAME predicate instead of drifting copies.
``backend/lib/publication_attribution.py`` re-exports it for backend callers.

WHY THE GATE VERSION LIVES HERE TOO. "Verified" is a claim made by a specific
version of the attribution rule, and that rule has been wrong before: gate 1
judged a paper by the nine-field family the professor's *department* could
plausibly touch, which let a conflated OpenAlex entity's search-agent and
geochemistry papers through to a UIUC MRI professor. So trust is really two
questions — "is it stamped verified" and "by which gate" — and a consumer that
can only ask the first keeps citing whatever a superseded rule allowed. Both
answers belong to the one authority rather than to the collector that happens
to write them.
"""
from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

VERIFIED_AUTHOR_ID = "verified_author_id"
NAME_MATCH = "name_match"
# Trust withdrawn pending re-judgement by the current gate. Written by the
# historical remediation (scripts/remediate_publications.py) over records a
# superseded gate had stamped verified: the papers stay on the record as
# candidates for the re-harvest, the trust does not. Deliberately a real status
# rather than a deleted stamp, because "we took this back on purpose and it is
# queued" and "nobody ever looked at this" are different facts, and the ledger,
# the operator queue and the next harvest all need to tell them apart.
PENDING_REMEDIATION = "pending_remediation"
_KNOWN_STATUSES = frozenset({VERIFIED_AUTHOR_ID, NAME_MATCH, PENDING_REMEDIATION})

# Which per-work gate produced a record's stored papers.
#   1  the department's OpenAlex field family alone. A proxy for the author and
#      a poor one in both directions: Electrical & Computer Engineering spans
#      nine fields including Computer Science and Environmental Science, so a
#      conflated entity's papers all passed, while the professor's own imaging
#      work, filed under Medicine, did not.
#   2  the author's own published fields, falling back to the family only when
#      we don't have them (#846), with the roster's direct name evidence
#      allowed to reclaim a record the field gate discarded (#853).
#   3  the same, minus a book's front matter: OpenAlex indexes "Introduction"
#      and "Preface" as works, and they were being offered to students as a
#      professor's recent publications (#857).
#
# Bump this when the rule deciding "could this paper be theirs" changes. Every
# record an older gate stamped then re-enters the remediation population by
# construction — no migration, no hand-maintained list of affected ids. That
# is not theoretical: #857 bumped it to 3 while the gate-2 remediation was
# still running, and the population recomputed itself without anyone editing
# a list.
CURRENT_WORKS_GATE = 3

# How many calendar years old a record's newest listed paper may be before the
# whole list stops being served (M152). The detail page titles the list "Recent
# publications" and the e-mail flow lets a student say they read one of them;
# faculty-jhu-som-ab46342e, a Neuroscience row, was serving three 1996-1999
# head-and-neck cancer papers that way. Ten is the reviewer's choice
# (2026-11-16) because it fits the word "Recent"; it is not a measured
# threshold, and this is the one place to change it. The rule reads dates only
# and judges nobody's authorship.
RECENT_WORKS_MAX_AGE_YEARS = 10


# Publisher-reviewed works incorrectly attached to these individual roster IDs.
# Keep the matching scoped to the record so coauthors and future legitimate
# works from the same OpenAlex author entity stay eligible.
_REVIEWED_EXCLUSIONS = {
    "faculty-asu-ece-36055db6": {
        "10.1177/00219983251392704": "Simulation and experimental study on laser cutting of C/C composite finger seal",
        "10.1109/isdeiv60861.2025.11256064": (
            "MHD Simulation of Vacuum Arcs Distribution Characteristics under Critical Short Circuit Interrupting Current"
        ),
    },
    "faculty-tamu-mays-2157ba4d": {
        "10.5370/kiee.2026.75.5.1039": (
            "Day–Ahead Load Forecasting Using MSTL–VMD–Based Multi–Seasonal Decomposition "
            "and LSTM–Based Component–Wise Prediction"
        ),
    },
    # Truthfulness audit sample publication-002 (data/audits/samples/
    # publication.json, 2026-11-26). The publisher's Crossref record for this
    # DOI, read 2026-11-27, gives every author an electrical engineering
    # affiliation at two colleges in Tamil Nadu and none at Tennessee; the
    # audit adds that college's publication list and staff page. The row's
    # bound author entity carries an ORCID and 34 works, none of them this
    # paper any more, so the binding stays.
    "faculty-utk-mabe-e496c152": {
        "10.1109/iciccs65191.2025.10984683": (
            "Lithium Ion Battery Pack Robust State of Charge and Charging Method Estimation using Fuzzy Logic"
        ),
    },
}


# Professors whose papers, or whose topics from the same index, were read and
# found to be in whole or in part another person's of that name: record id ->
# what was kept (docs/publication_remediation.md). Read on import, so that a
# missing file stops a deployment and not every page of a professor with papers.
NAMESAKES: dict[str, dict] = json.loads(
    (Path(__file__).resolve().parents[1] / "data" / "audits" / "publication_namesakes.json").read_text(encoding="utf-8")
)["professors"]


def namesake_review(opp: dict) -> dict | None:
    """What a reader kept of this professor's papers and index-made topics, or
    None when there is no such verdict or the record names another author than
    the one that was read. The index holds two people as one there, so whatever
    it adds later is as likely the other one's: what the verdict does not name
    has not been read."""
    review = NAMESAKES.get(opp.get("id"))
    author = (opp.get("metadata") or {}).get("publication_author_id")
    # The index writes an author as A901 or as https://openalex.org/A901.
    if review and author and "author" in review and author.rsplit("/", 1)[-1] != review["author"].rsplit("/", 1)[-1]:
        return None
    return review


def _title_words(title: str) -> str:
    return "".join(c for c in title.casefold() if c.isalnum())


def exclude_reviewed_works(opp: dict, works: list) -> list:
    """``works`` without what a reader found to be another person's."""
    if not isinstance(works, list):
        return works
    review = namesake_review(opp)
    # A record that names no author is about to be matched, perhaps to another
    # one than was read.
    if review and ("author" not in review or (opp.get("metadata") or {}).get("publication_author_id")):
        kept = {_title_words(title) for title in review.get("papers", ())}
        works = [
            work for work in works
            if isinstance(work, dict) and _title_words(str(work.get("title") or "")) in kept
        ]
    excluded = _REVIEWED_EXCLUSIONS.get(opp.get("id"))
    if not excluded:
        return works
    titles = {_title_words(title) for title in excluded.values()}
    return [
        work for work in works
        if not isinstance(work, dict) or (
            str(work.get("doi") or "").casefold().removeprefix("https://doi.org/") not in excluded
            and _title_words(str(work.get("title") or "")) not in titles
        )
    ]


def attribution_status(opp: dict) -> str | None:
    """The record's stamped status, or ``None`` for legacy/unexpected values."""
    status = (opp.get("metadata") or {}).get("publication_attribution_status")
    return status if status in _KNOWN_STATUSES else None


def works_are_verified(opp: dict) -> bool:
    """True ONLY for explicitly verified attribution (fail closed).

    Positive equality with the verified literal, never a complement: a status
    this module has not heard of — a new pipeline stage, a typo, a half-applied
    migration — has to read as untrusted, and ``!= rejected`` would read it as
    trusted.
    """
    return attribution_status(opp) == VERIFIED_AUTHOR_ID


def record_works_gate(opp: dict) -> int:
    """The gate that chose this record's stored works.

    Absent means gate 1: every write since the field existed sets it, so the
    only records without one are those written before it did.
    """
    gate = (opp.get("metadata") or {}).get("works_gate")
    return gate if isinstance(gate, int) else 1


def works_are_current_gate(opp: dict) -> bool:
    """Whether this record's papers were chosen by the gate in force today."""
    return record_works_gate(opp) >= CURRENT_WORKS_GATE


def is_pending_remediation(opp: dict) -> bool:
    """Whether trust in these papers has been withdrawn pending re-judgement."""
    return attribution_status(opp) == PENDING_REMEDIATION


def needs_publication_remediation(opp: dict) -> bool:
    """Whether this record's papers are trusted on a superseded gate's word.

    The authoritative membership test for the historical remediation
    population, defined once here. A record qualifies when it is *currently
    trusted* and that trust was granted by a gate older than the one in force —
    exactly the set whose citations no living rule has ever approved.

    Records already withdrawn (``pending_remediation``) are NOT in this set:
    the invalidation step has dealt with them and the ledger tracks them from
    there. Ask ``is_pending_remediation`` for those.
    """
    return works_are_verified(opp) and not works_are_current_gate(opp)


# The questions every consumer actually asks, answered in one place so no
# feature re-implements a slightly different (and drift-prone) check.

def can_use_publications_for_personalization(opp: dict) -> bool:
    """May this record's publications drive professor-specific output?"""
    return works_are_verified(opp)


def newest_work_is_recent(works: object, *, today: date | None = None) -> bool:
    """Whether the newest year on a paper list is at most
    ``RECENT_WORKS_MAX_AGE_YEARS`` calendar years before this one.

    False when no paper on it has a year: a recency nobody can read is not
    shown as one.
    """
    years = [
        work["year"] for work in (works if isinstance(works, list) else [])
        if isinstance(work, dict) and type(work.get("year")) is int
    ]
    this_year = (today or datetime.now(UTC).date()).year
    return bool(years) and this_year - max(years) <= RECENT_WORKS_MAX_AGE_YEARS


def works_may_be_served(opp: dict, works: object, *, today: date | None = None) -> bool:
    """Whether ``works``, a non-empty paper list of ``opp``, is recent enough
    to serve (M152). Detail, cards and every writing flow ask this one function."""
    return newest_work_is_recent(works, today=today)


def verified_recent_works(opp: dict, *, today: date | None = None) -> list[dict]:
    """``metadata.recent_works`` when attribution is explicitly verified and
    the list may be served (``works_may_be_served``), else ``[]``. The ONLY
    sanctioned way for a serving/generation path to read a record's
    publications."""
    if not works_are_verified(opp):
        return []
    works = exclude_reviewed_works(opp, (opp.get("metadata") or {}).get("recent_works") or [])
    return works if works and works_may_be_served(opp, works, today=today) else []
