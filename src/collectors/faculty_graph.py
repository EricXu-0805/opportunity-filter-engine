"""School-agnostic faculty-directory engine (curated-seed first, scrape-optional).

Generalizes the UC Berkeley department faculty collectors (``ucb_common`` +
the ``ucb_*_faculty`` configs) into a reusable engine so a new school's faculty
coverage is a config module under ``schools/`` — not a fresh collector.

Why curated-seed-first (unlike the Berkeley collectors, which scrape live):
some schools' department directories sit behind a bot wall (e.g. University of
Michigan's lsa/engin pages return Cloudflare 403 to ``requests``). A stdlib
scraper lands zero records there. So this engine inverts the Berkeley model:

  1. **Curated seed layer (always on, offline-safe, stdlib only).** Each
     department config carries a hand-verified list of real professors
     (name, title, profile URL, research areas, optional public email). These
     normalize into ``faculty_research`` records unconditionally — no network,
     so the data exists even when the directory blocks scrapers.

  2. **Best-effort scrape layer (deep mode, opt-in per department).** If a
     department config supplies a ``scrape`` block (url + CSS selectors), deep
     mode fetches and parses it to *discover* additional faculty on top of the
     curated set. Lazy-imports requests/bs4; any failure (403, timeout, markup
     drift) degrades silently to the curated seeds. Schools whose directories
     aren't walled get breadth for free; walled schools omit ``scrape`` and
     ship the curated set.

Records match the exact schema the Berkeley faculty collectors emit
(``source_type="faculty_research"``, pi_name/contact_email, eligibility +
metadata dicts) so they pass the same data-quality gate. The engine reuses
``ucb_common``'s school-agnostic helpers (person-name guard, nav-furniture
strip, funding detection, skill inference) rather than duplicating them.

A school config (see ``schools/umich_faculty.py``) is a dict:

    {
      "school_slug": "umich",
      "source": "umich_faculty",            # single source, dept in `department`
      "organization": "University of Michigan",
      "location": "Ann Arbor, MI",
      "id_prefix": "umich",
      "audience": "unknown",                # faculty = per-prof openness
      "work_auth_notes": "...",
      "departments": [
        {
          "short": "CSE",
          "name": "Computer Science & Engineering",
          "majors": ["Computer Science", ...],
          "directory_url": "https://cse.umich.edu/people/faculty/",
          "faculty": [ faculty(...), ... ],
          # optional: "scrape": {"url": ..., "selectors": {...}}
        },
        ...
      ],
    }
"""

from __future__ import annotations

import hashlib
import html
import logging
import os
import re
import time
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, date, datetime
from functools import cache
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit

from backend.lib.contact_visibility import carries_contact_evidence, verified_send_target
from src.normalizers.deactivate_stale_faculty import (
    DUPLICATE_REASON,
    UNIT_LEDGER_VERSION,
    _name_words,
    _unit_id_of,
    canonical_listing_urls,
    canonical_profile_url,
    identity_key,
    listed_name_key,
    page_name_keys,
)
from src.normalizers.pitt_cs_appointments import reviewed_cs_appointment

from ..contact_instructions import (
    CAPTURE_KEY,
    SOURCE_KEY,
    _identity,
    _url,
    capture_failure,
    capture_from_html,
    capture_metadata,
    contact_instruction_pages,
    retained_sources,
    same_source_page,
)
from ..evidence import (
    DEPARTMENT_FIELD_METHOD,
    FACULTY_MAJOR_LABELS_MARKER,
    _faculty_not_accepting_undergraduates,
    faculty_positive_major_labels,
    inferred_method,
    is_deceased_listing,
    is_directory_discipline,
    is_inferred,
    is_known_unit_mailbox,
    is_listed_staff,
    is_not_a_person,
    is_professor_rank,
    is_research_clause_fragment,
    is_retired_title,
    is_trainee_title,
    legacy_file_roster,
    source_page_seen_at,
    stamp_inferred,
)
from .import_document import ImportDocumentError, parse_import_html
from .ucb_common import (
    _RETIRED_TITLE_RE,
    REFUSAL_REASONS,
    _fetch_failed,
    _is_person_name,
    _strip_nav_furniture,
    apply_record_contact_claim,
    challenge_headers,
    challenge_page,
    challenge_shell,
    clear_contact_claim,
    clear_contact_evidence,
    observe_fetch_failure,
    plain_request_refused,
    profile_page_matches_person,
    rate_limit_circuit_open,
    refusal_headers,
    refusal_on_record,
    remember_refusal,
    robots_disallowed,
    stamp_bound_directory_contact,
    unique_bound_contact,
    unique_bound_container_contact,
)

logger = logging.getLogger(__name__)

_DESC_CAP = 1500

# Per-profile research enrichment fetches every faculty member's own profile page
# (one HTTP request each), so it is gated behind an env flag: OFF in CI / the
# weekly field-enrichment pass (richer-dedup preserves those existing fields).
# Condition-source age is handled separately by faculty_condition_refresh at
# the normalized-corpus stage; complete fields do not bypass that bounded pass.
# Set OFE_ENRICH_PROFILES=1 to enable optional research/email/title enrichment.
_PROFILE_ENRICH = os.environ.get("OFE_ENRICH_PROFILES") == "1"


class SourceBudget:
    """State for one :func:`source_budget` window (see there for semantics)."""

    def __init__(self, deadline: float | None):
        self.deadline = deadline
        self.exhausted = False
        self.skipped_departments = 0


_NO_BUDGET = SourceBudget(None)
_ACTIVE_BUDGET = _NO_BUDGET


@contextmanager
def source_budget(seconds: float | None):
    """Bound one source's harvest to ``seconds`` of wall clock, cooperatively.

    refresh_all's run budget only stops STARTING sources — a source already
    mid-flight when the deadline passed still ran unbounded into the CI job's
    300-minute hard kill (ucsd's 4.5h on 2026-08-07), which dies mid-write and
    publishes nothing. Wrapping the fetch in this window makes the engine check
    the clock at its loop boundaries (departments, listing pages, profile
    hops) and return the partial harvest instead; overshoot past the deadline
    is at most one page fetch. ``None`` means no limit.

    The yielded budget's ``exhausted`` flag means data was actually truncated
    (a check fired), so the caller must report the source as partial — never
    "ok", or stale-retirement would treat the unvisited departments' absence
    as truth. A fetch that completes fully under an expired clock stays
    complete: no check fired, ``exhausted`` stays False.
    """
    global _ACTIVE_BUDGET
    budget = SourceBudget(
        time.monotonic() + seconds if seconds is not None else None
    )
    prev = _ACTIVE_BUDGET
    _ACTIVE_BUDGET = budget
    try:
        yield budget
    finally:
        _ACTIVE_BUDGET = prev


# The ids the corpus held when this refresh started, set by refresh_all around
# each source's fetch (``run_start_ids``): the school-wide dedup in
# _fetch_and_normalize keeps a stored person's row over one this run would mint.
_RUN_START_IDS: frozenset[str] = frozenset()


@contextmanager
def run_start_ids(ids: frozenset[str]):
    """Hand the fetches inside this window the corpus's run-start ids."""
    global _RUN_START_IDS
    prev, _RUN_START_IDS = _RUN_START_IDS, frozenset(ids)
    try:
        yield
    finally:
        _RUN_START_IDS = prev


# The (profile page, person) of each capture not marked failed that the corpus
# held when this refresh started, with the fields the person's row held then,
# set the same way (``run_start_profiles``): the monthly profile pass does not
# fetch such a page again for fields the row already holds.
_RUN_START_PROFILES: dict[tuple[str | None, str], frozenset[str]] = {}

# The keys _enrich_profile reads research with; keep the two in step.
_PROFILE_RESEARCH_KEYS = (
    "research_selector", "research_items_selector", "stated_research_items_selector",
    "research_topics_selector", "research_label_re", "research_html_re", "research_re",
    "cap_keywords", "digitalmeasures",
)


def captured_profile_pages(rows: list[dict]) -> dict[tuple[str | None, str], frozenset[str]]:
    """The (page, person) of each stored faculty row's page capture that is
    not marked failed, and which of "email" and "research" every row with
    that capture holds."""
    pages: dict[tuple[str | None, str], frozenset[str]] = {}
    for o in rows:
        if o.get("source_type") != "faculty_research":
            continue
        research = str((o.get("metadata") or {}).get("research_areas_raw") or "").strip()
        if not research and not is_inferred(o, "keywords"):
            research = o.get("keywords")
        held = frozenset(f for f, value in (("email", o.get("contact_email")), ("research", research)) if value)
        for page in contact_instruction_pages(o):
            if page["receipt"] and page["receipt"]["status"] != "failed":
                key = (_url(page["requested_source_url"]), _identity(page.get("identity_name")))
                pages[key] = pages.get(key, held) & held
    return pages


@contextmanager
def run_start_profiles(pages: dict[tuple[str | None, str], frozenset[str]]):
    """Hand the fetches inside this window the corpus's run-start captures."""
    global _RUN_START_PROFILES
    prev, _RUN_START_PROFILES = _RUN_START_PROFILES, dict(pages)
    try:
        yield
    finally:
        _RUN_START_PROFILES = prev


def _source_budget_spent(*, delay: float = 0.0) -> bool:
    budget = _ACTIVE_BUDGET
    if budget.deadline is None or time.monotonic() + delay < budget.deadline:
        return False
    if not budget.exhausted:
        budget.exhausted = True
        logger.warning(
            "faculty_graph: source wall-clock budget exhausted; "
            "returning a partial harvest"
        )
    return True


def faculty(
    name: str,
    *,
    title: str = "",
    url: str = "",
    email: str | None = None,
    research_areas: str = "",
    keywords: list[str] | None = None,
    department: str = "",
) -> dict:
    """Build one curated faculty spec.

    ``research_areas`` is free text (shown in the description + stored raw).
    ``keywords`` is the clean topical list that drives the title parenthetical
    and the matcher — keep it tidy (no page furniture / fragments) so it passes
    the faculty data-quality gate. If omitted it falls back to research_areas.
    ``department`` (usually empty) overrides the config department per-record —
    for a single college-wide directory that carries each person's home
    department in a card field (see ``department_field`` in ``_parse_cards``).
    """
    return {
        "name": name,
        "title": title,
        "url": url,
        "email": email,
        "research_areas": research_areas,
        "keywords": keywords or [],
        "department": department,
    }


def validate(school: dict, stored: frozenset[str] | None = None) -> list[str]:
    """Structural problems with a faculty school config (empty = healthy).

    ``stored`` is the school's stored ids (``_stored_id_tails``); with it a
    reviewed hold must name one of them."""
    errors: list[str] = []
    for field in ("school_slug", "source", "organization", "location", "id_prefix"):
        if not school.get(field):
            errors.append(f"missing {field}")
    seen_short: set[str] = set()
    walks: dict[tuple, list[dict]] = {}
    for dept in school.get("departments", []):
        short = dept.get("short")
        if not short:
            errors.append("department missing 'short'")
        elif short in seen_short:
            errors.append(f"duplicate department short {short!r}")
        seen_short.add(short)
        if not dept.get("name"):
            errors.append(f"{short}: missing department name")
        if not any(dept.get(k) for k in ("faculty", "scrape", "api", "ajax", "algolia", "faculty180", "cola", "json_dir", "coa_api", "poly_api", "krieger_table", "sitemap")):
            errors.append(f"{short}: no curated faculty, scrape, api, ajax, algolia, faculty180, cola, json_dir, coa_api, poly_api, krieger_table, or sitemap config")
        for person in dept.get("faculty", []):
            if not person.get("name"):
                errors.append(f"{short}: faculty entry missing name")
        attesting = dept.get("attesting_roster")
        if attesting is not None and not (
                isinstance(attesting, dict) and attesting.get("urls") and attesting.get("container")
                and attesting.get("edition") and (attesting.get("ladder_filter") or {}).get("require")):
            # Without the edition a list drawn up for another year would pass
            # for today's; without a rank gate its emeriti would be attested.
            errors.append(f"{short}: attesting_roster needs urls, container, edition and a ladder_filter with require")
        jd = dept.get("json_dir")
        if isinstance(jd, dict) and jd.get("render") and not isinstance(jd.get("attr_json"), dict):
            errors.append(f"{short}: json_dir render needs attr_json")
        if isinstance(jd, dict) and jd.get("file") and not _is_day(jd.get("harvested_on")):
            # No run reads these people's pages, so the day someone did is all
            # their rows can say about when they were verified.
            errors.append(f"{short}: json_dir file needs harvested_on, the day "
                          "(YYYY-MM-DD) the file was harvested")
        if isinstance(jd, dict) and jd.get("total_key"):
            # Only a paged walk reads the total; without a row key a repeated
            # row would pass for the one it displaced.
            if not jd.get("paginate"):
                errors.append(f"{short}: json_dir total_key needs paginate")
            if not jd.get("total_distinct_key"):
                errors.append(f"{short}: json_dir total_key needs total_distinct_key")
        # A hold the retirement pass cannot read, or on an id that is not a
        # row of this unit, holds nobody: the person it was written for would
        # be retired with no word of it (``_reviewed_hold``).
        holds = dept.get("absence_holds")
        if holds is not None and not isinstance(holds, dict):
            errors.append(f"{short}: absence_holds is not a mapping of id to hold")
        id_start = f"faculty-{school.get('id_prefix')}-"
        for rid, hold in holds.items() if isinstance(holds, dict) else ():
            if not isinstance(hold, dict):
                errors.append(f"{short}: the absence hold on {rid} is not a mapping")
                continue
            for key in ("evidence_url", "reviewed_on", "lapses_on"):
                if not (isinstance(hold.get(key), str) and hold[key]):
                    errors.append(f"{short}: the absence hold on {rid} lacks {key}")
                elif key != "evidence_url":
                    try:
                        date.fromisoformat(hold[key])
                    except ValueError:
                        errors.append(f"{short}: the absence hold on {rid} has {key} "
                                      f"{hold[key]!r}, which is not a date")
            if not str(rid).startswith(f"{id_start}{str(short).lower()}-") or (
                    stored is not None and rid[len(id_start):] not in stored):
                errors.append(f"{short}: an absence hold names {rid}, which is not a stored "
                              "id of this unit")
        for kind in ("json_dir", "scrape"):
            cfg = dept.get(kind)
            if isinstance(cfg, dict) and cfg.get("id_namespaces"):
                # A unit left out of its own list keeps no one; units that map names
                # differently would each keep a person, or none would.
                if short not in cfg["id_namespaces"]:
                    errors.append(f"{short}: {kind} id_namespaces leaves out {short}")
                walks.setdefault((kind, *cfg["id_namespaces"]), []).append(dept)
    for (kind, *shorts), depts in walks.items():
        if any((d.get("id_names") or {}) != (depts[0].get("id_names") or {}) for d in depts):
            errors.append(f"{', '.join(shorts)}: the units of one {kind} walk need "
                          "the same id_names")
    return errors


def _is_day(value: object) -> bool:
    if not isinstance(value, str) or len(value) != 10:
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


@cache
def file_roster_units() -> dict[str, dict[str, str]]:
    """``{source: {id prefix: harvested_on}}`` for every unit whose rows are
    read from a committed file (``json_dir.file``), from the school configs.

    A row's id is ``{prefix}-{8 hex}`` (``_id_tail``). Read from the configs
    so that a unit moved onto a file, or off one, needs no second list.
    """
    import importlib
    import pkgutil

    from . import schools

    units: dict[str, dict[str, str]] = {}
    for module in pkgutil.iter_modules(schools.__path__):
        if not module.name.endswith("_faculty"):
            continue
        school = importlib.import_module(f"{schools.__name__}.{module.name}").SCHOOL
        for dept in school.get("departments", []):
            roster = dept.get("json_dir") or {}
            if roster.get("file"):
                prefix = f"faculty-{school['id_prefix']}-{dept['short'].lower()}"
                units.setdefault(school["source"], {})[prefix] = roster["harvested_on"]
    return units


# ---------------------------------------------------------------------------
# Normalization (stdlib only)
# ---------------------------------------------------------------------------

# Bare single words that are directory/nav furniture, never a research area on
# their own — dropped from a curated keyword list. Deliberately narrow: broad-
# but-real fields ("design", "theory", "education") are NOT here, only tokens
# that carry zero topical meaning as a standalone tag chip.
_BARE_NAV_WORDS = frozenset({
    "research", "people", "overview", "directory", "news", "events",
    "resources", "resource",
})


# Prose-fragment lead-ins that scrape into a "research interest" list but are
# never a standalone topic ("with emphasis on…", "our lab studies…", "my
# research explores…", "in particular …"). Deliberately narrower than uiuc's
# _LEADING_NONTOPICAL_RE, which also rejects any "the …"/"in …" lead: a curated
# taxonomy legitimately holds determiner-led humanities areas ("the
# Enlightenment", "the Cold War", "in situ microscopy"), so only first-person /
# possessive / qualifier leads that can never name a research area are dropped.
_PROSE_FRAGMENT_LEAD_RE = re.compile(
    r"^(?:with|our|my|we|i|for example|in particular|in turn|in the|in a|in my)\b",
    re.IGNORECASE,
)

# An academic-unit name is never a research area — some directories fill the
# expertise field with the person's school/department affiliation instead
# ("USC Annenberg School for Communication and Journalism").
_UNIT_NAME_RE = re.compile(
    r"\b(?:school|college|department|institute|academy)s?\s+(?:of|for)\b",
    re.IGNORECASE,
)


# The label path takes an <a> list as a taxonomy of areas, and on a profile
# whose research paragraph is written as links that yields the link's own words.
# Case Western Cognitive Science ships "Click here to find recent papers" and
# "clicking here" as one professor's two research areas, and every gate below
# passes them: they are multi-word, not a venue, not a prose lead-in. A link
# telling the reader where to click is never a research area.
_LINK_CTA_RE = re.compile(
    r"\b(?:click(?:ing)?|tap)\s+here\b|\bhere\s+(?:to|for)\b"
    r"|^(?:read|see|view|find|visit|download|learn)\s+more\b",
    re.I,
)

# The heading a profile's list of papers starts under, stored as a keyword on
# 15 faculty rows at 9 schools on 2026-11-05, and the template email then said
# "your work on Selected Publications". The values those rows held, plus the two
# publication headings M163 added to uiuc's _AREA_STOP_HEADINGS that the junk
# gate's journal/proceedings rule does not already drop. Whole keyword only:
# "book history" is a topic, and "Patents" is an area of law at two schools.
_PUBLICATION_HEADINGS = frozenset({
    "publications", "selected publications", "select publications",
    "recent publications", "full publication list", "complete list of publications",
    "articles", "book chapters", "edited books", "books and selected articles",
    "books edited or co edited", "monographs", "preprints",
})


def is_publication_heading(keyword: str) -> bool:
    """Whether a keyword is only a publication-list heading, ignoring case and
    punctuation."""
    return " ".join(re.sub(r"[\W_]+", " ", (keyword or "").casefold()).split()) in _PUBLICATION_HEADINGS


# A profile's link labels, contact lines and education dates, read as research
# areas because they sit in the same block: "2017 BA" (UGA), "Kaun Lab Website"
# and "Google Scholar" (Brown), "Office: PAB 3-911" (UCLA). Where the label
# trails a real area ("Labor Economics Curriculum Vitae" at Utah, "Public
# Finance Personal Homepage Email" at NYU) only the label goes.
_PROFILE_LINK_TAIL_RE = re.compile(
    r"(?<!\S)(?:curriculum vitae|personal homepage email|personal (?:home ?page|web ?site|web ?page))$"
    r"|\(see [^()]*web ?(?:site|page)\)$"
    r"|\.\s(?:for more (?:information|details?)|[^.]*\blab(?:oratory)? web ?(?:site|page))$",
    re.IGNORECASE,
)
_PROFILE_LINK_RE = re.compile(
    r"\bweb ?(?:site|page)$|\bhome ?page$|^(?:please )?(?:visit|see)\b.*(?:\bweb ?(?:site|page)\b|www\.|https?:|\bmore\b)"
    r"|\bgoogle scholar\b|\bresearchgate|^orcid\b|\blinkedin$"
    r"|^more (?:news|information|details?)$|\bfor more (?:detailed )?information$",
    re.IGNORECASE,
)
_PROFILE_CONTACT_RE = re.compile(
    r"^(?:office|phone|telephone|tel|fax|e-?mail|room)(?:\s*:.*)?$|^office hours\b|^office of the chair$",
    re.IGNORECASE,
)
_YEAR = r"(?:19|20)\d\d"
# A span starts in a working life, so "1900-1945" stays a period of history.
_CAREER_YEAR = r"(?:19[6-9]|20\d)\d"
_PROFILE_DATE_RE = re.compile(
    rf"^{_YEAR}(?:\s*\([Ee]xpected\))?$"
    rf"|^{_CAREER_YEAR}\s*[-–]\s*(?:{_YEAR}|\d\d|[Pp]resent)$"
    rf"|^{_CAREER_YEAR}(?:\s*[-–]\s*(?:{_YEAR}|[Pp]resent))?:\s"
    rf"|^{_YEAR}\s+(?:A\.?B|B\.?[AS]|M\.?[AS]|LL\.?[BM]|BL|J\.?D|BEc|MPhil|MMgt|MALD|MBA|MFA|MGS|MSS|MSW|MEd|ACC"
    rf"|M\.?P\.?[AHP]|Master)\.?$"
    rf"|^{_YEAR}(?:\s*[-–]\s*{_YEAR})?\s+(?i:(?:bachelor|master|doctor)(?:[’']?s)? (?:of|degree)\b.*"
    rf"|graduate certificate|m[as] in .*)$"
)
# One named award or fellowship. "Literary awards" is a topic.
_PROFILE_AWARD_RE = re.compile(
    r"\b[Aa]ward$|\bFellowships?$|^(?i:honors and awards)$|^received\b.*\bawards$")


def without_profile_residue(keyword: str) -> str | None:
    """The keyword without a leading "Research:" or a trailing link label, or
    ``None`` when nothing but a link label, a contact line, an education date or
    an award is left."""
    kept = re.sub(r"^research:\s*", "", keyword.strip(), flags=re.IGNORECASE)
    topic = _PROFILE_LINK_TAIL_RE.sub("", kept)
    if topic != kept:
        kept = topic.strip(" .,;:-–—•*/|")
    if not kept or any(pattern.search(kept) for pattern in (
            _PROFILE_LINK_RE, _PROFILE_CONTACT_RE, _PROFILE_DATE_RE, _PROFILE_AWARD_RE)):
        return None
    return kept


def _hygiene_keyword(k: str) -> str | None:
    """Clean one keyword (curated or derived): strip wrapping quotes and edge
    punctuation, fold an internal comma to ' / ' (a comma would fragment the
    title parenthetical the DQ gate comma-splits), and drop it when it is page
    furniture, a publication venue, a room/contact residue, or a prose fragment.
    Returns the cleaned keyword or ``None`` to drop. Reuses uiuc's
    ``_is_junk_keyword`` as the shared junk gate so curated/taxonomy keywords are
    held to the same bar the derived fallback already enforces."""
    # A research block written as a bullet list flattens to "- Synthesis,
    # processing…", so the marker is edge punctuation like any other.
    c = (k or "").strip().strip("\"'“”‘’").strip(" .,;:-–—•*").strip()
    c = without_profile_residue(c)
    if not c:
        return None
    # A bare single nav word ("Research", "News") is zero-signal furniture and,
    # unlike the collector-time _clean_keywords path, can enter here via the
    # monthly profile-enrichment pass — which the corpus-wide hygiene must catch
    # so the DQ gate's no-bare-nav-keyword invariant holds on every refresh.
    if " " not in c and c.lower() in _BARE_NAV_WORDS:
        return None
    if _PROSE_FRAGMENT_LEAD_RE.match(c):
        return None
    # A comma-split of a prose "Research Interests" paragraph (UGA English's
    # narrative bios) strands continuation clauses led by a qualifier connective
    # ("especially as these areas intersect"). The derived-keyword path already
    # drops these; the hygiene path (curated/taxonomy/profile-enrich + the
    # corpus-wide re-clean) must enforce the SAME rule the DQ gate does, or a
    # fragment that entered via keywords survives the gate.
    if _FRAGMENT_LEADIN_RE.match(c):
        return None
    if _LINK_CTA_RE.search(c):
        return None
    if is_publication_heading(c):
        return None
    try:
        from .uiuc_faculty import _is_junk_keyword
    except Exception:  # noqa: BLE001
        def _is_junk_keyword(_k):  # pragma: no cover
            return False
    if _is_junk_keyword(c):
        return None
    if _UNIT_NAME_RE.search(c):
        return None
    return re.sub(r"\s*,\s*", " / ", c)


def _hygiene_keywords(kws: list[str]) -> list[str]:
    """Clean + de-dupe a keyword list order-preserving (case-insensitive).

    A semicolon inside a chip always delimits separate areas ("Classical
    Guitar; Composition / Theory & Analysis") — split before cleaning.
    """
    out: list[str] = []
    seen: set[str] = set()
    for k in (part for kw in kws or [] for part in (kw or "").split(";")):
        c = _hygiene_keyword(k)
        if c is None:
            continue
        low = c.lower()
        if low in seen:
            continue
        seen.add(low)
        out.append(c)
    return out


_RESEARCH_HALF_RE = re.compile(
    r"(?:Teaching\s*:.*?\W)?\bResearch\s*:\s*(.+?)(?:\W*\bTeaching\s*:.*)?", re.S)


def _research_text(person: dict) -> str:
    """The stated research areas without page furniture. Of a block that says
    "Research: ... Teaching: ...", in either order, only one half is research,
    unless the rest says that undergraduates are not taken."""
    text = _strip_nav_furniture(person.get("research_areas", ""))
    half = _RESEARCH_HALF_RE.fullmatch(text)
    if half and _faculty_not_accepting_undergraduates(text) == _faculty_not_accepting_undergraduates(half[1]):
        return half[1]
    return text


def _clean_keywords(person: dict) -> list[str]:
    """Curated keywords win; otherwise derive a couple from research areas.

    Curated lists are trusted (the config author keeps them clean); the derived
    fallback splits research_areas on separators and trims, so even a config
    that only fills research_areas yields something the title can show.
    """
    kws = [k.strip() for k in person.get("keywords", []) if k and k.strip()]
    if kws or person.get("_profile_list_keywords"):
        # Even a curated list can carry a bare nav-junk word ("Research",
        # "People") that scraped in alongside real areas — zero-signal noise as
        # a tag chip. Drop only these unambiguous non-areas; a broad-but-real
        # field ("Design", "Theory") is kept, and a multi-word phrase ("water
        # resources") is unaffected — only the standalone junk token is rejected.
        kws = [k for k in kws if " " in k or k.lower() not in _BARE_NAV_WORDS]
        # Hold curated/taxonomy keywords to the same hygiene the derived branch
        # applies: strip edge punctuation/quotes, fold an internal comma to
        # " / " (a comma breaks the title-parenthetical subset invariant), drop
        # page-furniture / venue / room / prose-fragment junk, and de-dupe
        # order-preserving. Previously only the derived fallback below cleaned,
        # so a curated list shipped its junk verbatim.
        return _hygiene_keywords(kws)[:8]
    raw = _research_text(person)
    if person.get("_research_areas_source_url"):
        # A lab card supplies one complete description. Splitting its prose
        # can turn a dependent clause into an unrelated matching keyword.
        return _hygiene_keywords([raw]) if 2 <= len(raw) <= 70 and len(raw.split()) <= 8 else []
    # Split on ; | • and , — directories delimit a research list with any of them
    # (Stanford Education uses " | " between areas; most use commas/semicolons).
    parts = [p.strip() for chunk in re.split(r"[;|•]", raw) for p in chunk.split(",")]
    # Oxford-comma tails ("X, Y, and Wireless power transfer") split into a
    # clause led by a connective — strip it so the real topic stands alone and
    # the keyword clears the DQ junk filter.
    parts = [re.sub(r"^(?:and|or|&)\s+", "", p, flags=re.I).strip() for p in parts]
    # Directories often prefix the research block with a section label
    # ("Research Interests: semantics, syntax") that splitting leaves stuck to
    # the first term — drop the label so the term stands alone.
    parts = [_RESEARCH_LABEL_RE.sub("", p).strip() for p in parts]
    # A comma-split of prose interests leaves continuation clauses ("history,
    # especially in India" -> "especially in India") — drop any part led by a
    # qualifier connective (it is a sub-clause, not a standalone research area).
    parts = [p for p in parts if not _FRAGMENT_LEADIN_RE.match(p)]
    # Trim stray edge punctuation a comma/semicolon split leaves ("...in STEM." ->
    # "STEM"), then drop a part with unbalanced parentheses — a "(species
    # interactions" tail left dangling when a parenthetical itself got comma-split.
    # Bullet markers count: a research block written as a list flattens to text
    # with them still attached ("- Synthesis, processing…").
    parts = [p.strip(" .,:;-–—•*\u200b\ufeff") for p in parts]
    parts = [p for p in parts if p.count("(") == p.count(")")]
    # A research-area keyword is a short noun phrase; a part that runs long or to
    # many words is a prose bio fragment (some directories put free text in the
    # interests field) — drop it rather than ship a sentence as a keyword. Also
    # honour the same junk definition the DQ gate enforces, so a derived keyword
    # never ships something the gate would reject.
    try:
        from .uiuc_faculty import _is_junk_keyword
    except Exception:  # noqa: BLE001
        def _is_junk_keyword(_k):  # pragma: no cover
            return False
    return list(dict.fromkeys(
        p for p in parts
        if 3 <= len(p) <= 60 and len(p.split()) <= 6 and not _is_junk_keyword(p)
        # Same bare nav-junk rule the curated branch enforces — a prose split
        # can strand a standalone "research"/"people" token too.
        and (" " in p or p.lower() not in _BARE_NAV_WORDS)
    ))[:8]


_RESEARCH_LABEL_RE = re.compile(
    r"^\s*(?:research\s+(?:interests?|areas?|focus|topics?)"
    r"|areas?\s+of\s+(?:interest|expertise|research|specialization|study)"
    r"|fields?\s+of\s+(?:interest|study|research)"
    r"|(?:research|current)\s+projects?|research\s+focus\s+areas?|specialt(?:y|ies)"
    r"|specializations?|expertise|interests?|keywords?|topics?)\s*[:：\-–—]\s*",
    re.I,
)

# A research-area keyword led by a qualifier connective is a prose continuation
# clause, not a standalone topic — the DQ gate rejects these, so we drop them at
# the source. (Mirrors test_faculty_keywords_have_no_fragment_leadins.)
_FRAGMENT_LEADIN_RE = re.compile(
    r"^(?:such as|particularly|especially|including|namely|in particular"
    r"|in general|e\.g\.?)\b", re.I)


_PRONOUN_RE = re.compile(
    r"\s*[-–—(]*\s*\b(?:she|he|they|ze|sie|xe|fae|per|ey)\b\s*[,/]\s*"
    r"\b(?:her|hers|him|his|them|theirs|hir|zir|xem|faer|per|em)\b\s*\)?\s*$",
    re.I,
)


def _strip_pronouns(name: str) -> str:
    """Drop a trailing pronoun clause some directories append to the name
    (e.g. "Laura E Frantz she,her" / "Jonika Hash - she, her" / "X (they/them)")."""
    return _PRONOUN_RE.sub("", name).strip()


# Post-nominal degree/credential suffixes some directories append (medical and
# professional schools especially): "Frank Alber, PhD" / "Jane Doe, MD, MPH".
_CREDENTIAL = (r"Ph\.?\s?D|M\.?\s?D|M\.?\s?S|M\.?\s?A|M\.?\s?P\.?H|D\.?\s?M\.?A"
               r"|M\.?\s?Eng|D\.?\s?M\.?\s?Sc|P\.?\s?E|P\.?\s?Eng"
               r"|Pharm\.?\s?D|Dr\.?\s?P\.?H|Sc\.?\s?D|D\.?\s?V\.?M|J\.?\s?D"
               r"|Ed\.?\s?D|D\.?\s?O|R\.?\s?N|D\.?\s?D\.?S|D\.?Phil|Psy\.?\s?D|FAIA")
# A trailing comma-run of post-nominals: each item is a known degree
# (case-insensitively) OR an all-caps professional fellowship/licensure acronym
# (FAACP, FAPhA, FAASLD, BCPS, LMSW, FAAN, …), optionally with a space-separated
# qualifier ("LEED AP", "LEED AP BD+C"). The acronym branch is case-SENSITIVE
# (≥2 leading capitals) so it never eats an ordinary name word.
_CREDENTIAL_RE = re.compile(
    r"(?:\s*,\s*(?:(?i:" + _CREDENTIAL + r")|[A-Z]{2,}[A-Za-z.()-]*"
    r"(?:\s+[A-Z0-9][A-Za-z0-9.+()-]*)*)\.?)+\s*$")

# Leading honorific some directories prepend ("Dr. Jane Doe", "Prof. John Roe").
_HONORIFIC_RE = re.compile(r"^(?:Dr|Prof|Professor|Mr|Ms|Mrs)\.?\s+", re.IGNORECASE)

# A trailing status parenthetical ("(on leave AY 26-27)", "(sabbatical)") is not
# part of the name — but a single-word nickname parenthetical ("(Steve)") IS a
# legitimate name form, so key strictly off status keywords, never all parens.
_STATUS_PAREN_RE = re.compile(
    r"\s*\((?=[^)]*\b(?:on leave|leave|sabbatical|retir|emerit|interim|acting|"
    r"deceased|visiting|adjunct)\b)[^)]*\)\s*$", re.IGNORECASE)


def _strip_credentials(name: str) -> str:
    """Drop trailing post-nominal degree/credential suffixes
    ("Jane Doe, PhD, MPH" / "Jamie Barner, Ph.D., FAACP, FAPhA"), a leading
    honorific ("Dr. Jane Doe"), and a trailing status parenthetical
    ("Åsa Rennermalm (on leave AY 26-27)"). A nickname parenthetical
    ("Xun (Steve) Jian") is a legitimate name form and is preserved."""
    name = _HONORIFIC_RE.sub("", name)
    name = _STATUS_PAREN_RE.sub("", name)
    return _CREDENTIAL_RE.sub("", name).strip()


# A name carrying a (birth–death) year range is an in-memoriam directory entry,
# not active faculty — drop it ("Alberto Apostolico (1948-2015)"). Matched on the
# name only: a year range in a research title/area is legitimate (a historian of
# a 1500-1600 figure), so this never keys off the description.
_IN_MEMORIAM_RE = re.compile(r"\(\s*\d{4}\s*[-–—]\s*\d{4}\s*\)")


def _clean_name(raw: str | None) -> str:
    """A spec's name as its record shows it and its id hashes it (the
    cleanup ``_normalize`` describes)."""
    name = _strip_credentials(_strip_pronouns(html.unescape((raw or "").strip())))
    return re.sub(r"[\s*†‡]+$", "", name)


def _id_tail(short: str, id_name: str) -> str:
    """A faculty id after its ``faculty-{id_prefix}-``: the unit, then a hash
    of the unit and the name."""
    return f"{short.lower()}-{hashlib.md5(f'{short}-{id_name}'.encode()).hexdigest()[:8]}"


def _normalize(school: dict, dept: dict, person: dict) -> dict | None:
    """Convert one faculty spec into the normalized opportunity schema."""
    # JSON/API feeds (e.g. Texas A&M) deliver HTML-entity-encoded names
    # ("Daniel A. Jim&eacute;nez", "Anxiao &quot;Andrew&quot; Jiang"); card
    # names are already unescaped upstream, but unescaping here is idempotent
    # and covers every ingest path.
    # Directory footnote markers ("David Barner*", "Jane Doe†" — accepting-
    # students / area-head legends) ride the name anchor on some listings; a
    # marked and unmarked crawl of the same person must hash to the same id.
    name = _clean_name(person.get("name"))
    if not _is_person_name(name) or is_not_a_person(name):
        return None
    if _IN_MEMORIAM_RE.search(name):
        return None  # "Name (1948-2015)" — an in-memoriam entry, not active faculty
    # Some directory cards prefix the rank with a scraped field label
    # ("Position title: Glynn LL Isaac Professor…", "Title: …"); strip it so the
    # label doesn't leak into the description ("Research opportunity with
    # Position title: … in the Department of Anthropology…").
    # The rank gets spliced into the generated prose, so it needs the same
    # entity decode the name above already gets — otherwise a student reads
    # "Research opportunity with Professor of Materials Science &amp; Engineering
    # ...". 245 records across 30+ schools were shipping raw entities.
    #
    # A missing rank stays missing (truthfulness W11): the historical
    # "Professor" fallback asserted an unverified rank on every row whose
    # directory stated none. title == "" means "the source stated no rank";
    # prose, the record title, and metadata.faculty_title all render
    # rank-neutrally for it.
    title = re.sub(r"^\s*(?:position\s+title|title)\s*:\s*", "",
                   html.unescape(person.get("title") or ""),
                   flags=re.IGNORECASE).strip()
    if _RETIRED_TITLE_RE.search(title):
        return None
    if (is_trainee_title(title)
            or is_listed_staff(f"faculty-{school['id_prefix']}-{dept['short'].lower()}", title)
            or is_retired_title(title)
            # The name as the card writes it: the cleanup above strips a
            # trailing "(deceased)".
            or is_deceased_listing(html.unescape(person.get("name") or ""), title)):
        # A graduate student, postdoc or office job, not a professor to ask, an
        # emeritus title in a spelling the line above does not read ("Professor
        # Emerit"), or someone the card says has died. The stored row is
        # retired by deactivate_trainee_faculty, deactivate_staff_faculty,
        # deactivate_retired_title_faculty or deactivate_deceased_faculty
        # before the unit ledgers count; a row stored under another title is
        # reported missed and holds its unit, as a card that turns emeritus
        # does.
        return None

    short = dept["short"]
    dept_name = dept["name"]
    # A college-wide directory can carry each person's home department in the
    # card (``department_field``); when present it overrides the config's
    # umbrella name. ``department_map`` optionally rewrites the raw field text
    # to a clean display name (and can drop a card by mapping it to "").
    card_dept = (person.get("department") or "").strip()
    if card_dept:
        dmap = dept.get("department_map")
        dept_name = dmap.get(card_dept, dept_name) if dmap else card_dept
    # Some authoritative feeds (e.g. UCSD Physics' profile API) carry no
    # per-person page; point at the directory the person is listed on rather
    # than ship a record with no destination (the integrity gate requires url).
    # Campus CMS feeds sometimes carry HTML whitespace outside the actual address.
    person_url = (person.get("url") or "").strip(" \t\r\n\f")
    profile_url = person_url or dept.get("directory_url", "")
    # Final lowercase guard on every record's email (covers non-scrape sources —
    # coa_api/poly_api/WP-meta/curated/json_dir — that don't pass through
    # _clean_email); a capitalized local part trips the DQ corrupted-email gate,
    # and a truncated feed value ("timo.sprekeler", no @) is not an address.
    email = ((person.get("email") or "").strip().lower() or None)
    if email and "@" not in email:
        email = None
    research_areas = _research_text(person)
    keywords = _clean_keywords(person)
    if is_directory_discipline(school["source"], dept_name, research_areas):
        research_areas = ""
    now = datetime.now(UTC).replace(tzinfo=None).isoformat()
    # A unit whose page now writes a stored person's name another way (a
    # dropped middle initial) maps today's name to the stored one in
    # ``id_names``, so the record keeps its id rather than being retired and
    # minted again.
    id_name = (dept.get("id_names") or {}).get(name, name)
    # A reviewed nickname belongs to this person only on their own profile.
    # The same spelling from a different directory card keeps its normal ID.
    if reviewed_names := dept.get("profile_id_names"):
        # Some universities identify the person only in a query parameter.
        # Try the complete reviewed URL before the path-based aliases.
        alias = reviewed_names.get(person_url) or reviewed_names.get(canonical_profile_url(person_url))
        if alias and name == alias[0]:
            id_name = alias[1]
    # A published historical alias and the live name can both own saved URLs.
    # Give a distinct same-name member their own ID only on an individual page
    # in this roster's profile directory and with an independent contact.
    owner = dept.get("reserved_profile_identity")
    if owner and name in owner["names"]:
        page = canonical_profile_url(person.get("url"))
        if page == owner["profile"] or email == owner["email"]:
            id_name = owner["name"]
        elif page and email and page.rpartition("/")[0] == owner["profile"].rpartition("/")[0]:
            id_name = f"{owner['name']}|{page}"
        else:
            return None
    opp_id = f"faculty-{school['id_prefix']}-{_id_tail(short, id_name)}"
    marker = dept.get("cross_listing_marker")
    listing = ""
    if marker and re.search(marker, name):
        # The directory's legend marks a person another department holds: the
        # record shows the name without the mark and names no department
        # rather than this one, only the page that lists them. The id keeps
        # the name as listed.
        name = re.sub(marker, "", name)
        dept_name = ""
        listing = f", listed on the {dept['name']}'s faculty page"

    # Rank-neutral prose when the source stated no rank or a non-professor
    # rank. Only a source-stated professor rank earns the honorific in the
    # display title; the profile summary never asserts a current opening.
    professor_rank = is_professor_rank(title)
    in_dept = f" in the {dept_name}" if dept_name else listing
    desc_parts = [
        f"Faculty research profile for {title + ' ' if title else ''}{name}{in_dept} "
        f"at {school['organization']}."
    ]
    if research_areas:
        desc_parts.append(f"Research areas: {research_areas[:200]}")
    desc_parts.append(
        "Contact this faculty member to ask whether undergraduate research "
        "opportunities are currently available."
    )
    description = " ".join(desc_parts)
    # Defensive second pass on the fully assembled description (mirrors
    # ucb_common.normalize_faculty): the DQ gate checks nav-furniture phrases in
    # description_clean, so stripping the final string makes a leak impossible
    # regardless of entry path — matters once a school enables the scrape layer.
    description = _strip_nav_furniture(description)

    research_summary = f" ({', '.join(keywords[:3])})" if keywords else ""
    # "Prof." is a rank claim, not decoration — earned only by a source-stated
    # professor rank (truthfulness W11). Unknown/non-professor ranks get the
    # bare name; the actual rank ships in metadata.faculty_title.
    honorific = "Prof. " if professor_rank else ""
    unit = f" — {short}" if dept_name else ""
    opp_title = f"{honorific}{name}{unit}{research_summary}"
    scope = person.get("_verification_scope")
    curated = scope == "curated"
    listed = person.get("_listing_seen_on_source") is True
    metadata = {
        "confidence_score": 0.7 if email else 0.5,
        # A seed's fields were read by no run. One from a committed file was
        # read the day that file was harvested.
        "last_verified": person.get("_harvested_on") if curated else now,
        "first_seen_at": now,
        "last_seen_at": now if not curated or listed else None,
        "is_active": True,
        "manually_reviewed": False,
        "notes": f"Curated from {dept_name or dept['name']} faculty directory ({school['organization']})",
        "faculty_title": title,
        "research_areas_raw": research_areas[:300] if research_areas else "",
        "curated": True,
        FACULTY_MAJOR_LABELS_MARKER: list(dept.get("majors") or []),
    }
    directory_rank = person.get("_directory_rank")
    if (directory_rank and directory_rank["title"] == title and directory_rank["name"] == name
            and directory_rank["profile"] == profile_url and directory_rank["source"] == dept.get("directory_url")):
        metadata["faculty_title_observation"] = {**directory_rank, "checked_on": now[:10]}
    if not research_areas and keywords and all(
        is_directory_discipline(school["source"], dept_name, k) for k in keywords
    ):
        stamp_inferred(metadata, "keywords", DEPARTMENT_FIELD_METHOD)
    # Additive provenance from the harvest path (fetch_and_normalize tags
    # curated-vs-discovered, _apply_profile_enrich upgrades to "profile" after
    # a successful individual-page fetch). Absent hints — every legacy record,
    # every path that doesn't tag — produce the exact historical metadata;
    # provenance never gates whether an email is kept.
    contact_sources = retained_sources(person.get("_contact_instruction_sources"))
    if "_contact_instruction_sources" in person:
        original_name = " ".join((person.get("name") or "").casefold().split())
        for source in contact_sources:
            if isinstance(source, dict) and isinstance(source.get("identity_name"), str):
                if " ".join(source["identity_name"].casefold().split()) == original_name:
                    # Follow this record's existing credential/pronoun cleanup,
                    # never rebind another person's retained snapshot.
                    source["identity_name"] = name
        metadata[SOURCE_KEY] = contact_sources
    capture = person.get("_contact_instruction_capture")
    if isinstance(capture, dict):
        capture = deepcopy(capture)
        if " ".join(str(capture.get("identity_name") or "").casefold().split()) == " ".join((person.get("name") or "").casefold().split()):
            capture["identity_name"] = name
        metadata[CAPTURE_KEY] = capture
    if (curated and listed) or (scope == "directory" and legacy_file_roster(school["source"], opp_id)):
        metadata["listing_seen_on_source"] = True
    if scope in ("curated", "directory", "profile"):
        metadata["verification_scope"] = scope
    if roster_url := person.get("_corroborating_roster_url"):
        # The reviewed person page states the rank. The current directory independently
        # confirms it, while student-facing faculty links must open the person's page.
        metadata["faculty_title_observation"] = {
            "name": name, "title": title, "source": profile_url, "profile": profile_url,
            "roster_url": roster_url, "checked_on": now[:10],
        }
    if person.get("_checked_research_index"):
        metadata["checked_research_index"] = person["_checked_research_index"]
    if research_areas and person.get("_research_areas_source_url"):
        metadata["research_areas_source_url"] = person["_research_areas_source_url"]
        metadata["research_areas_verified_at"] = person["_research_areas_observed_at"]
    email_source = person.get("_email_source")
    if email and isinstance(email_source, str) and email_source:
        metadata["email_source"] = email_source

    # The English roster always supplies Georgetown's citation. JSON rosters
    # such as MSU keep their enriched personal page when it was read directly.
    cite_directory = dept.get("cite_directory") or (
        scope == "directory" and (dept.get("json_dir") or {}).get("cite_directory")
    )
    record = {
        "id": opp_id,
        "source": school["source"],
        "source_url": dept["directory_url"] if cite_directory else profile_url,
        "source_type": "faculty_research",
        "title": opp_title,
        "organization": school["organization"],
        "department": dept_name,
        # No fabricated lab entity: a directory row is evidence of a person,
        # not of a named research group (truthfulness W11). A real lab name
        # only ever comes from source text; none is scraped here, so none is
        # asserted.
        "lab_or_program": "",
        "pi_name": name,
        "contact_email": email,
        "url": profile_url,
        "location": school["location"],
        # Affiliation locates the faculty member, not a confirmed student role.
        # Without opening/location evidence, the opportunity location is unknown.
        "on_campus": None,
        "remote_option": "unknown",
        "opportunity_type": "research",
        "paid": "unknown",
        "compensation_details": "",
        "deadline": None,
        # A missing opening deadline is not evidence of rolling recruitment.
        "is_rolling": False,
        "posted_date": None,
        "start_date": None,
        "duration": None,
        "eligibility": {
            # A directory profile states no recruiting-year preference.
            "preferred_year": ["unknown"],
            "min_gpa": None,
            "majors": [],
            # Research topics drive topical matching; they are not evidence of
            # skills a student must already have for an unconfirmed opening.
            "skills_required": [],
            "skills_preferred": [],
            "citizenship_required": None,
            "international_friendly": "unknown",
            # School-wide policy copy is viewer-relative guidance, not a fact
            # about this faculty member or an unconfirmed role.
            "work_auth_notes": "",
            "eligibility_text_raw": description[:500],
        },
        "application": {
            "contact_method": "email",
            "requires_resume": "unknown",
            "requires_cover_letter": "unknown",
            "requires_transcript": "unknown",
            "requires_recommendation": "unknown",
            "application_effort": "unknown",
            "application_url": None,
        },
        "description_raw": description,
        "description_clean": description[:_DESC_CAP],
        "keywords": keywords,
        "school": school["school_slug"],
        "audience": school.get("audience", "unknown"),
        "metadata": metadata,
    }
    claim = person.get("_contact_claim")
    if email and isinstance(claim, dict) and claim.get("contact_email") == email:
        apply_record_contact_claim(record, claim)
    return record


# ---------------------------------------------------------------------------
# Best-effort scrape layer (deep mode, lazy HTTP deps)
# ---------------------------------------------------------------------------

def _passes_ladder(title: str, lf: dict | None) -> bool:
    """Title-based ladder gate for static directories that mix ranks.

    Most non-UCB peer directories list emeriti / adjunct / teaching / research
    professors alongside ladder faculty. ``ladder_filter`` keeps only titles
    matching ``require`` (if given) and not matching ``drop`` — so a research-
    opportunity matcher surfaces PIs who actually take undergraduates.
    """
    if not lf:
        return True
    t = title or ""
    # An ABSENT rank passes (W11): pre-W11 these rows carried the "Professor"
    # default and passed `require`; now that a missing rank stays "" the
    # lenient absent-field-passes convention keeps them — dropping rank-less
    # rows is the explicit opt-in `field_filter.require_present`, not an
    # accident of the honorific fix.
    if not t:
        return not lf.get("require_present")
    if lf.get("require") and not re.search(lf["require"], t, re.I):
        return False
    return not (lf.get("drop") and re.search(lf["drop"], t, re.I))


def _card_section(card, heading: str) -> str:
    """Nearest preceding heading text for a card (its role group)."""
    h = card.find_previous(heading)
    return h.get_text(" ", strip=True) if h else ""


def _card_tab(card) -> str:
    """Text of the tab that names a card's panel (``aria-labelledby``)."""
    panel = card.find_parent(attrs={"role": "tabpanel", "aria-labelledby": True})
    tab = panel.find_previous(id=panel["aria-labelledby"]) if panel else None
    return tab.get_text(" ", strip=True) if tab else ""


def _passes_section(card, sf: dict | None) -> bool:
    """Section gate for single-page directories that group people by role heading.

    Some departments list Faculty, Teaching Faculty, Affiliate, and Emeritus on
    one page under sibling headings, with no per-card class or title that cleanly
    separates them (an Affiliate may carry a real "Professor, <other dept>"
    title). ``section_filter`` keeps only cards whose nearest preceding heading
    matches ``include`` (and not ``exclude``) — so a flat card selector can still
    land just the home-department ladder faculty. A tabbed directory keeps its
    tab buttons together above every panel, so with ``tabs`` the heading is the
    tab that names the card's panel.
    """
    if not sf:
        return True
    sec = _card_tab(card) if sf.get("tabs") else _card_section(card, sf.get("heading", "h2"))
    if sf.get("include") and not re.search(sf["include"], sec, re.I):
        return False
    return not (sf.get("exclude") and re.search(sf["exclude"], sec, re.I))


def _passes_field(card, ff: dict | None) -> bool:
    """Per-card gate on the text of an arbitrary field selector.

    Some flat directories list home-department ladder faculty and cross-listed
    affiliates (whose primary appointment is at another department or institution)
    in one undifferentiated card grid, with no role heading and a clean
    "Professor" title on everyone — so neither ``section_filter`` nor
    ``ladder_filter`` can separate them. But the card often carries a primary-
    department / affiliation field (e.g. UW Microbiology's per-card
    "Department" cell, "Microbiology" for home faculty vs "Harvard University" /
    "Department of Pediatrics" for affiliates). ``field_filter`` reads that field
    via ``selector`` and keeps only cards whose text matches ``include`` (and not
    ``exclude``). An absent/empty field counts as a match for ``include`` (the
    home-department default leaves the field blank), and never matches
    ``exclude``.
    """
    if not ff:
        return True
    el = card.select_one(ff["selector"]) if ff.get("selector") else None
    if ff.get("require_present") and (el is None or not el.get_text(strip=True)):
        # Mixed listings where only role-carrying cards are wanted: the lenient
        # absent-field-passes default would ship a role-less card (a student)
        # as a "Professor" — require the field to exist before gating on it.
        return False
    text = el.get_text(" ", strip=True) if el else ""
    if ff.get("include") and text and not re.search(ff["include"], text, re.I):
        return False
    return not (ff.get("exclude") and text and re.search(ff["exclude"], text, re.I))


# Address-shaped CMS template stubs that belong to no person.
_PLACEHOLDER_EMAIL = re.compile(
    r"^(?:firstname\.?lastname|first\.?last|firstinitiallastname|name|"
    r"yourname|your\.?email|email|username|user|someone|noreply|no-reply|"
    r"donotreply|do-not-reply|example|test|xxx+)@",
    re.I,
)


def _clean_email(raw: str) -> str | None:
    """Normalize a mailto/text email — hand-edited CMS anchors get creative.

    Handles percent-encoded display-name forms ("mailto:Jane%20Doe%20%3Cjd%40x
    .edu%3E"), trailing whitespace/nbsp, and "Name <addr>" text by extracting
    the first address-shaped token after URL-decoding.
    """
    raw = raw or ""
    # JS charcode obfuscation (legacy ASP directories, e.g. UVA Physics):
    # href="javascript:...String.fromCharCode(109,97,105,...)" encodes the real
    # "mailto:addr". Decode the code points first so the address-shape search
    # sees a clean string instead of the surrounding <a> markup.
    m_cc = re.search(r"fromCharCode\(([\d,\s]+)\)", raw)
    if m_cc:
        try:
            raw = "".join(chr(int(n)) for n in m_cc.group(1).split(",") if n.strip())
        except ValueError:
            pass
    # Strip zero-width / invisible formatting chars first: some CMSes (Utah's
    # Kahlert/CS people pages) splice a zero-width space into the mailto so a
    # scraper stops at the break — the address-shape regex would then bail and
    # leak the raw obfuscated string. These code points never appear in real
    # addresses, so dropping them is safe and canonicalizing.
    raw = re.sub("[\u200b\u200c\u200d\u2060\ufeff]", "", raw or "")
    addr = unquote(raw).replace("mailto:", "").split("?")[0].strip()
    if "@" not in addr:
        # Normalize written-out obfuscation ONLY when there's no literal @: a real
        # address never needs it, and the hyphen delimiter below would otherwise
        # split a hyphenated local part that contains "at". Handles spamspan
        # ("x [at] umass [dot] edu"), hand-quoted ('lane "at" cs.rochester.edu'),
        # and hyphen-wrapped ("aclassen-at-umich.edu") forms.
        addr = re.sub(r"\s*[\[(\"'-]\s*at\s*[\])\"'-]\s*", "@", addr, flags=re.I)
        addr = re.sub(r"\s*[\[(\"'-]\s*dot\s*[\])\"'-]\s*", ".", addr, flags=re.I)
        if "@" not in addr and re.search(r"\bat\b", addr, re.I) and re.search(r"\bdot\b", addr, re.I):
            # Bare prose obfuscation without brackets ("jcumming at andrew dot cmu
            # dot edu", sometimes letter-spaced) — CMU Math publishes these inside
            # mailto: hrefs. Collapse to an address only when the result is
            # exactly address-shaped, so real prose never converts.
            cand = re.sub(r"\s+at\s+", "@", addr, count=1, flags=re.I)
            cand = re.sub(r"\s+dot\s+", ".", cand, flags=re.I)
            cand = re.sub(r"\s+", "", cand)
            if re.fullmatch(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", cand):
                addr = cand
    m = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", addr)
    # An email MUST be address-shaped with a real dotted domain: a phone number
    # in the email column, an empty ``mailto:``, a residual JS/HTML blob, or a
    # domain-less token ("mtcraig@umich", "sy5jx@virginia") must yield None —
    # never a non-address string. (The charcode decode above turns UVA Physics'
    # JS-obfuscated mailto into a real address before this shape check.)
    result = m.group(0) if m else None
    # Repair a clipped .edu TLD: no legitimate US academic address ends in a bare
    # ".ed" final label ("premg@arizona.ed" is a source-side display truncation),
    # so restore the trailing 'u'. ".edu" never matches (it ends in 'u').
    if result:
        result = re.sub(r"\.ed$", ".edu", result, flags=re.I)
    # A CMS template stub is address-shaped but belongs to nobody: UKy Math
    # publishes the literal "firstname.lastname[AT]uky.edu", which the [AT]
    # de-obfuscation above happily turns into a "real" address. Shipping one
    # hands a student a guaranteed bounce that looks like a fabricated contact,
    # so reject the placeholder local parts outright.
    if result and _PLACEHOLDER_EMAIL.match(result):
        return None
    # Canonicalize to lowercase: some directories carry a display-cased address
    # ("Charles.gersbach@duke.edu"), and the DQ gate flags a capitalized local
    # part as a corruption pattern. Email local parts are effectively case-
    # insensitive, so lowercasing is safe and canonical.
    if is_known_unit_mailbox(result):
        return None
    return result.lower() if result else None


def _decode_cfemail(el) -> str | None:
    """Decode a Cloudflare email-protection payload on (or under) ``el``.

    Cloudflare's scrape-shield replaces published addresses with
    ``<a href="/cdn-cgi/l/email-protection#HEX"><span class="__cf_email__"
    data-cfemail="HEX">`` — the hex string XORs back to the address with its
    first byte as key. Shielded sites (all Caltech division sites) publish NO
    mailto anywhere, so without this decode their email coverage is zero.
    """
    payload = el.get("data-cfemail")
    if not payload:
        sub = el.select_one("[data-cfemail]") if hasattr(el, "select_one") else None
        if sub is not None:
            payload = sub.get("data-cfemail")
    if not payload and el.has_attr("href"):
        m = re.search(r"/cdn-cgi/l/email-protection#([0-9a-fA-F]+)", el["href"])
        if m:
            payload = m.group(1)
    if not payload:
        return None
    try:
        data = bytes.fromhex(payload)
        decoded = bytes(b ^ data[0] for b in data[1:]).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None
    return _clean_email(decoded)


def _decode_b64email(el) -> str | None:
    """Decode a base64 ``data-email`` payload on (or under) ``el``.

    MIT Math's directory hides addresses as ``<a class="email-hidden"
    data-email="BASE64">`` (decoded client-side); without this decode the
    whole department lands unemailed despite publishing every address.
    """
    payload = el.get("data-email")
    if not payload and hasattr(el, "select_one"):
        sub = el.select_one("[data-email]")
        if sub is not None:
            payload = sub.get("data-email")
    if not payload:
        return None
    import base64
    try:
        decoded = base64.b64decode(payload, validate=True).decode("utf-8")
    except Exception:  # noqa: BLE001
        return None
    return _clean_email(decoded) if "@" in decoded else None


def _decode_rot13email(el) -> str | None:
    """Decode a rot13 ``data-mail-to`` payload on (or under) ``el``.

    UMass Amherst's campus Drupal obfuscates every address as
    ``<a data-mail-to="nyunevev/ng/purz/qbg/hznff/qbg/rqh">`` — rot13 with
    ``/at/`` and ``/dot/`` separators (decoded client-side). Without this
    decode the whole campus lands unemailed despite publishing every address.
    """
    payload = el.get("data-mail-to")
    if not payload and hasattr(el, "select_one"):
        sub = el.select_one("[data-mail-to]")
        if sub is not None:
            payload = sub.get("data-mail-to")
    if not payload:
        return None
    import codecs
    decoded = codecs.decode(payload, "rot13").replace("/at/", "@").replace("/dot/", ".")
    return _clean_email(decoded) if "@" in decoded else None


def _decode_datacode_email(el) -> str | None:
    """Decode a hex-UTF16 ``data-code`` payload on (or under) ``el``.

    University of Miami's Cascade CMS renders every address as
    ``<a class="email-decode" data-code="HEX">`` where HEX is the address's
    UTF-16 big-endian code units (``00760078...`` -> "vx..."), decoded
    client-side. Without this decode Miami's A&S + Engineering department sites
    (a template shared campus-wide) land unemailed despite publishing every
    address.
    """
    payload = el.get("data-code")
    if not payload and hasattr(el, "select_one"):
        sub = el.select_one("[data-code]")
        if sub is not None:
            payload = sub.get("data-code")
    if not payload:
        return None
    hexstr = re.sub(r"[^0-9a-fA-F]", "", payload)
    if len(hexstr) < 8 or len(hexstr) % 4:
        return None
    try:
        decoded = bytes.fromhex(hexstr).decode("utf-16-be")
    except Exception:  # noqa: BLE001
        return None
    return _clean_email(decoded) if "@" in decoded else None
def _decode_reversed_email(el) -> str | None:
    """Decode a reversed ``data-user``/``data-domain`` cloak on (or under) ``el``.

    UGA's College of Education profile pages (people.coe.uga.edu) cloak every
    address as ``<span class="cloaked-e-mail" data-user="maharba.anna"
    data-domain="ude.agu">`` — both strings simply reversed and joined
    client-side. Without this decode the whole college lands unemailed.
    """
    sub = el
    if not el.get("data-user") and hasattr(el, "select_one"):
        sub = el.select_one("[data-user][data-domain]") or el
    user, domain = sub.get("data-user"), sub.get("data-domain")
    if not (user and domain):
        return None
    return _clean_email(f"{user[::-1]}@{domain[::-1]}")


def _email_from_el(e_el) -> str | None:
    """Address from a selected email element — cf-shield/base64/rot13/reversed decode, then mailto/text."""
    cf = _decode_cfemail(e_el)
    if cf:
        return cf
    b64 = _decode_b64email(e_el)
    if b64:
        return b64
    r13 = _decode_rot13email(e_el)
    if r13:
        return r13
    dc = _decode_datacode_email(e_el)
    if dc:
        return dc
    rev = _decode_reversed_email(e_el)
    if rev:
        return rev
    # Some roster links display the address but point to the current page.
    if e_el.get("href") == "#":
        return _clean_email(e_el.get_text(" ", strip=True))
    raw = e_el.get("href") if e_el.has_attr("href") else e_el.get_text(" ", strip=True)
    href_addr = _clean_email(raw)
    # A hand-maintained roster row whose mailto: was copy-pasted from the row
    # above links to the WRONG person while displaying the right address
    # (<a href="mailto:orlando.auciello@">kevin.brenner@</a> on UTD MSE, and the
    # same on UTD CS). Taking the href there hands a student a different
    # professor's address, and — because merge dedupes on email — silently
    # deleted the person the stale href pointed at (I-Ling Yen, a full CS
    # professor, vanished entirely). The visible text is what the page renders
    # for THIS row, so when both are addresses and they disagree, trust it.
    if href_addr and e_el.has_attr("href"):
        text_addr = _clean_email(e_el.get_text(" ", strip=True))
        if text_addr and text_addr.lower() != href_addr.lower():
            return text_addr
    return href_addr


# Roster coverage for the unit currently being parsed, or None when nobody is
# collecting it. A module global for the same reason _ACTIVE_BUDGET is one:
# _scrape_directory has a dozen return paths and threading an out-parameter
# through every one of them would be a bigger change than the thing it records.
#
# Coverage is what makes absence mean departure. If a roster row could not be
# turned into an identity, the people this unit holds must not be retired on
# the strength of "we did not see them" — we did see a row, and lost it.
_ACTIVE_COVERAGE: dict | None = None


def _new_coverage() -> dict:
    return {
        # Every profile-ish link in the fetched document, independent of the
        # card selector. Coverage counted from the selector can only say "every
        # row I matched, I parsed" — it is blind to a person the selector never
        # matched at all. Wellesley Chemistry showed why: 48 people links on the
        # page, a selector that matched 68 rows yielding 32 faculty, and two
        # professors proposed for retirement while listed on it.
        "_document_hrefs": set(),
        "raw_roster_rows": 0,
        "parsed_faculty_rows": 0,
        "classified_nonfaculty_rows": 0,
        "unparsed_rows": 0,
        "ambiguous_rows": 0,
        "duplicate_rows": 0,
        "identity_match_failures": 0,
        "parser_errors": 0,
        # Also counts roster pages the walk did not read (blocked, timed out,
        # rendered empty, served another page's cards, past the walk's cap):
        # the people listed on them were never seen.
        "partial_render_rows": 0,
    }


def _cover(bucket: str, n: int = 1) -> None:
    if _ACTIVE_COVERAGE is not None:
        _ACTIVE_COVERAGE[bucket] = _ACTIVE_COVERAGE.get(bucket, 0) + n


# The gates a card can be left out by, in the order a card meets them: of two
# cards for one person, the one that got further says more about them. The
# last three are the rank gate's: no title, a title that names none of the
# ranks the unit keeps, and a title with a word the unit drops.
_LEFT_OUT_GATES = ("unit", "section", "field", "link", "no_rank", "other_title", "excluded_rank")


def _ladder_miss(title: str, lf: dict | None) -> str:
    """Which of the rank gate's three labels a title it turned away gets. A
    title with a dropped word is ``excluded_rank`` whether or not it also
    names a kept rank: the word is what the unit excludes on."""
    if not (title or "").strip():
        return "no_rank"
    if lf and lf.get("drop") and re.search(lf["drop"], title, re.I):
        return "excluded_rank"
    return "other_title"


# In some weeks and on some cards a Drupal site writes its own links under an
# encoded index.php, twice over where it met that spelling before
# (/index%2Ephp/index%252Ephp/people/<slug>). The page is at the path without
# it; with it the site shows the same page, redirects there or answers 404. A
# plain /index.php/ is a real part of other sites' addresses and stays.
_ENCODED_INDEX = re.compile(r"(?i)(?:/index%(?:25)*2ephp)+(?=/)")


def _page_link(page_url: str, href: str) -> str:
    """The address a page links to, in the one spelling it is stored in."""
    return _ENCODED_INDEX.sub("", urljoin(page_url, href))


def _note_left_out(card, sel: dict, base_url: str, gate: str) -> None:
    """Remember the profile link of a card this unit leaves out, and the gate
    that left it out. finalize_unit_ledger reads them to say why a stored
    person the page still links was not observed. They authorise nothing.

    Only the link the row's own url would come from: a card's other links (an
    adviser, a lab page) are other people's. This is a record for the run
    summary, so a link that cannot be read is skipped and never raised."""
    if _ACTIVE_COVERAGE is None:
        return
    try:
        if ":self" in (sel.get("link"), None if sel.get("link") else sel.get("name")):
            link_el = card
        else:
            link_el = card.select_one(sel.get("link") or sel.get("name") or "")
        href = (link_el.get("href") or "").strip(" \t\r\n\f") if link_el is not None else ""
        if not href:
            return
        href = _page_link(base_url, href)
        if sel.get("link_sub"):
            href = re.sub(*sel["link_sub"], href)
    except Exception:  # noqa: BLE001
        return
    noted = _ACTIVE_COVERAGE.setdefault("_left_out", {})
    if _LEFT_OUT_GATES.index(gate) >= _LEFT_OUT_GATES.index(noted.get(href, gate)):
        noted[href] = gate


def _cover_listed(email: object, link: object, name: str) -> None:
    """Note a roster row's address, profile link and name as still listed, kept
    or dropped by the title gate (a json_dir walk with a stated total), or a
    rendered json_dir page's row that its title gates keep."""
    if _ACTIVE_COVERAGE is None:
        return
    _ACTIVE_COVERAGE.setdefault("_listed_rows", []).append((
        email.strip().lower() if isinstance(email, str) and "@" in email else None,
        link.strip() if isinstance(link, str) and link.strip() else None,
        name))
    shown = _ACTIVE_COVERAGE.setdefault("_page_people", set())
    if isinstance(email, str) and "@" in email:
        # The row is the card that carries the address.
        shown.update(("card", f"{email.strip().lower()} {word}")
                     for word in _name_words(name))
    if (person := listed_name_key(name)):
        shown.add(("name", person))


_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def _address_cards(carried: list) -> set[tuple[str, str]]:
    """``("card", "address word")`` for each word of the card that carries
    each address: the largest element around the address that holds no other
    address, read without its addresses. ``carried`` pairs each address with
    the element it was found in."""
    # The addresses under each element; two are enough to know it holds another.
    under: dict[int, set[str]] = {}
    for address, el in carried:
        for node in (el, *el.parents):
            held = under.setdefault(id(node), set())
            if address in held or len(held) > 1:
                break
            held.add(address)
    words: dict[int, set[str]] = {}
    shown: set[tuple[str, str]] = set()
    for address, el in carried:
        card = el
        while card.parent is not None and under[id(card.parent)] == {address}:
            card = card.parent
        if id(card) not in words:
            words[id(card)] = set(_name_words(
                _EMAIL_RE.sub(" ", card.get_text(" ", strip=True))))
        shown.update(("card", f"{address} {word}") for word in words[id(card)])
    return shown


def _page_people(soup) -> set[tuple[str, str]]:
    """Every address and name a fetched page shows, whatever its cards and
    title gates made of them: ``("card", "address word")`` for each address in
    its mailto links and text, beside each word of the card that carries it
    (``_address_cards``), ``("name", key)`` (``page_name_keys``) from each text
    and each short element's text (a name split over two spans). A name the
    page has commented out (``<!-- Jane Doe -->``) is not shown."""
    from bs4.element import PreformattedString  # noqa: PLC0415

    shown: set[tuple[str, str]] = set()
    carried: list = []
    for a in soup.select("a[href]"):
        href = a["href"].strip()
        if href[:7].lower() == "mailto:":
            address = unquote(href[7:]).split("?")[0].strip().lower()
            if "@" in address:
                carried.append((address, a))
    short: dict[int, str | None] = {}
    for text in soup.find_all(string=True):
        if isinstance(text, PreformattedString):
            continue
        if text.parent is None or text.parent.name in ("script", "style", "noscript"):
            continue
        if not text.strip():
            continue
        carried.extend((m.lower(), text.parent) for m in _EMAIL_RE.findall(text))
        shown.update(("name", k) for k in page_name_keys(text))
        # Up to three enclosing elements, while their text stays name-sized.
        for parent in list(text.parents)[:3]:
            key = id(parent)
            if key not in short:
                joined = parent.get_text(" ", strip=True)
                short[key] = joined if len(joined) <= 120 else None
                if short[key]:
                    shown.update(("name", k) for k in page_name_keys(short[key]))
            if short[key] is None:
                break
    shown.update(_address_cards(carried))
    return shown


def at_each_depth(compound: str, depths: int) -> list[str]:
    """``compound`` pinned to each nesting depth within its own kind, outermost first.

    From 3.0 soupsieve takes one step inside ``:has()``, so a card selector cannot
    say "the row whose own cell holds a mailto" as ``tr:has(> td > a[href^='mailto:'])``,
    and ``tr:has(a[href^='mailto:']:is(tr > td > *))`` also takes every row around
    that row. Two rows on one ancestor chain with equally many rows above them are
    the same row, so pinning both ends to one depth selects what the path did::

        ", ".join(f"{row}:has(a[href^='mailto:']:is({row} > td > *))"
                  for row in at_each_depth("tr", 6))

    An element with ``depths`` or more of its own kind above it is not selected.
    """
    return [compound + (f":is({(compound + ' ') * d}*)" if d else "")
            + f":not({(compound + ' ') * (d + 1)}*)" for d in range(depths)]


def _parse_cards(soup, sel: dict, base_url: str, ladder_filter: dict | None = None,
                 name_flip: bool = False, link_filter: str | None = None,
                 section_filter: dict | None = None,
                 field_filter: dict | None = None, *,
                 unit_filter: dict | None = None, contact_page_url: str | None = None) -> list[dict]:
    """Parse one rendered directory page into faculty specs via CSS selectors.

    Optional selectors beyond card/name/link/title: ``research`` (interests text)
    and ``email`` (a mailto) let rich cards (e.g. UW ECE) land keyworded, emailed
    faculty in one pass rather than name-only stubs. ``ladder_filter`` drops
    non-ladder ranks by title; ``name_flip`` un-inverts "Last, First" listings;
    ``link_filter`` keeps only cards whose profile href matches (e.g. "/Faculty/"
    on directories that list faculty and staff together); ``section_filter`` keeps
    only cards under a matching role heading (single-page role-grouped directories).
    ``department_field`` (a selector) reads each card's home department/school
    text into the spec's ``department`` so a single college-wide directory lands
    with per-record department attribution (see ``_normalize`` / OSU Liberal
    Arts) instead of one umbrella label.
    """
    people: list[dict] = []
    leadership = sel.get("leadership_title_re")
    # ``leadership_ranks`` names the ranks for a unit that has no card-level
    # gate because its gate runs after the profile pass (``rank_from_card``).
    rank_filter = ladder_filter or sel.get("leadership_ranks") or {}
    rank_patterns = [rank_filter[key] for key in ("require", "drop") if rank_filter.get(key)]
    academic_rank = re.compile("|".join(rank_patterns), re.I) if leadership and rank_patterns else None
    if _ACTIVE_COVERAGE is not None:
        try:
            link_sub = sel.get("link_sub")
            _ACTIVE_COVERAGE["_document_hrefs"].update(
                re.sub(*link_sub, href) if link_sub else href
                for href in (_page_link(base_url, a["href"]) for a in soup.select("a[href]"))
            )
            _ACTIVE_COVERAGE.setdefault("_page_people", set()).update(
                _page_people(soup))
        except Exception:  # noqa: BLE001 — diagnostics must never break a scrape
            _cover("parser_errors")
    cards = soup.select(sel.get("card", ""))
    if unit_filter and not cards:
        _cover("partial_render_rows")
    for card in cards:
        if unit_filter:
            field = card.select_one(unit_filter["selector"])
            if field is None or not field.get_text(strip=True):
                # An unscoped row on a shared campus page could belong to this unit.
                _cover("unparsed_rows")
                continue
            if not _passes_field(card, unit_filter):
                _note_left_out(card, sel, base_url, "unit")
                continue
        if not _passes_section(card, section_filter):
            # Out of this unit's scope entirely (another role heading) — not a
            # roster row we failed to read.
            _note_left_out(card, sel, base_url, "section")
            continue
        _cover("raw_roster_rows")
        if not _passes_field(card, field_filter):
            _cover("classified_nonfaculty_rows")
            _note_left_out(card, sel, base_url, "field")
            continue
        # ":self" = the card element itself is the name link (link-list
        # directories where each faculty is a bare <a>, no inner name node).
        if sel.get("name") == ":self":
            name_el = card
        else:
            name_el = card.select_one(sel["name"]) if sel.get("name") else None
        if not name_el:
            # A roster row whose name node the selector could not find. This
            # is parser loss, and it must block retirement for this unit.
            _cover("unparsed_rows")
            continue
        # Collapse internal whitespace runs — a name split across text nodes
        # by ``<br>``/nbsp (e.g. Purdue Chemistry's "Ryan&#160;\n Altman") comes
        # back from get_text with embedded newlines/double-spaces that would leak
        # into pi_name and trip the data-quality name checks.
        named = name_el
        if sel.get("name_drop"):
            # A badge inside the name node that is no part of the name (Penn
            # State Nursing prints the credentials in a span inside the link).
            named = deepcopy(name_el)
            for extra in named.select(sel["name_drop"]):
                extra.decompose()
        name = re.sub(r"\s+", " ", named.get_text(" ", strip=True)).strip()
        if sel.get("name_last"):
            # Directories that split the name across two cells (a first-name and
            # a last-name column, e.g. UCI Chemistry's Drupal table): the ``name``
            # selector holds the first name, ``name_last`` the surname.
            last_el = card.select_one(sel["name_last"])
            if last_el:
                name = f"{name} {last_el.get_text(' ', strip=True)}".strip()
        if sel.get("name_strip"):
            # Some directories prefix the name link with boilerplate ("Learn more
            # about <Name>"); strip it to recover the clean, properly-cased name.
            name = re.sub(sel["name_strip"], "", name).strip()
        if sel.get("name_title_case") and name.isupper():
            # SHOUTING rosters (UGA Pharmacy's "MICHAEL BARTLETT") — retitle only
            # all-caps names so mixed-case ones (McLean, DiMaggio) stay untouched.
            name = name.title()
        if name_flip:
            name = _flip_name(name)
        if is_not_a_person(name) and not name.endswith(":"):
            # An office or a link to a list, known for what it is: not a card
            # the parser failed to read, which would hold the unit. A heading
            # may stand in a person's own card, and is counted as loss below.
            _cover("classified_nonfaculty_rows")
            continue
        if sel.get("link") == ":self":
            link_el = card
        elif sel.get("link"):
            link_el = card.select_one(sel["link"])
        else:
            link_el = name_el
        href = (link_el.get("href") or "").strip(" \t\r\n\f") if link_el else ""
        if link_filter and not re.search(link_filter, href):
            _cover("classified_nonfaculty_rows")
            _note_left_out(card, sel, base_url, "link")
            continue
        # A card whose only anchor is a tel:/mailto:/javascript: link has no real
        # profile page — fall back to the directory URL rather than ship a phone
        # number as the record's url (one such tel: URL corrupted a UCI record and
        # crashed URL canonicalization corpus-wide).
        if re.match(r"(?i)\s*(tel|mailto|javascript|fax|sms):", href or ""):
            href = ""
        href = _page_link(base_url, href) if href else base_url
        if sel.get("link_sub"):
            # A listing that spells one profile's link two ways from week to
            # week (MIT Architecture) stores it one way: the link is how
            # another unit's card for the same person is left to this row.
            href = re.sub(*sel["link_sub"], href)
        href = (sel.get("reviewed_profile_links") or {}).get((href, name), href)
        if sel.get("link_strip_query") and "?" in href:
            # Listing hrefs that append navigation state (Caltech's ?back_url=…)
            # would make the same profile a distinct URL per listing page —
            # strip the query so cross-listing dedupe and the profile-enrich
            # pass see one canonical profile URL.
            href = href.split("?", 1)[0]
        title_el = card.select_one(sel["title"]) if sel.get("title") else None
        if title_el is None and sel.get("title_sibling"):
            # Definition-list directories (MIT Sloan's A-Z <dl>) keep the rank
            # in the card's FOLLOWING sibling (<dt>name</dt><dd>title</dd>) —
            # unreachable by a descendant selector from the card.
            title_el = card.find_next_sibling(sel["title_sibling"])
        title = title_el.get_text(" ", strip=True) if title_el else ""
        directory_rank = sel.get("directory_rank")
        if directory_rank:
            title = directory_rank(card)
            if title is None:
                _cover("partial_render_rows")
                continue
        elif not title and (review_rank := sel.get("review_profile_rank")):
            title = review_rank(card, name, href)
        # Some university directories list an administrative office before the
        # person's academic appointment. Keep the first academic/excluded rank
        # in source order so a later professorship cannot override an adjunct.
        if (academic_rank and re.search(leadership, title, re.I) and not academic_rank.search(title)
                and not is_trainee_title(title) and not is_retired_title(title)):
            for node in card.select(sel["title"])[1:]:
                rank = node.get_text(" ", strip=True)
                if academic_rank.search(rank) or is_trainee_title(rank) or is_retired_title(rank):
                    title = rank
                    break
        if sel.get("title_re"):
            # Hand-edited CMS cards sometimes keep the rank as loose text with no
            # stable element path (UCSD Communication/Urban Studies); a regex over
            # the card text extracts it where a CSS selector can't. Falls back to
            # the CSS/default title when the pattern doesn't match.
            m = re.search(sel["title_re"], card.get_text(" ", strip=True))
            if m:
                title = m.group(1).strip() or title
        if sel.get("title_strip_after"):
            # Some directories cram rank + office + phone into one cell; keep only
            # the text before the first contact marker (e.g. "Office"/"Phone").
            title = re.split(sel["title_strip_after"], title)[0].strip() or ""
        if sel.get("title_html_re"):
            # Ranks that live as bare text between markup with no element of
            # their own (UGA Law's "<a>Name</a><br>Title<br><a mailto>") need
            # the serialized card, like research_re — capture group 1, strip
            # tags, and unescape ("&amp;" would otherwise land in the title).
            m = re.search(sel["title_html_re"], str(card), re.I | re.S)
            if m:
                import html as _html
                t = re.sub(r"\s+", " ",
                           _html.unescape(_HTML_TAG_RE.sub(" ", m.group(1)))).strip()
                title = t or title
        if sel.get("title_unglue"):
            # A rank line run into the name with no space (Barnard's "Nadia Abu
            # El-HajProfessor of Anthropology") defeats every \b rank match.
            # Split before a capitalised rank word that directly follows a
            # lower-case letter; the part before is the card's name, so drop it.
            m = re.search(rf"(?<=[a-z])(?:{sel['title_unglue']})\b", title)
            if m:
                head, rank = title[:m.start()].strip(), title[m.start():]
                title = rank if head == name else f"{head} {rank}"
        if resolve_rank := sel.get("resolve_clipped_rank"):
            title = resolve_rank(name, href, title)
            if title is None:
                _cover("partial_render_rows")
                continue
        if not _passes_ladder(title, ladder_filter):
            # An explicit non-faculty classification (emeritus, visiting,
            # staff): the row WAS read, it just is not ladder faculty.
            _cover("classified_nonfaculty_rows")
            _note_left_out(card, sel, base_url, _ladder_miss(title, ladder_filter))
            continue
        research = ""
        keywords: list[str] = []
        if sel.get("research_items"):
            # Each research area is its own element (e.g. Stanford's taxonomy
            # links, UW's Drupal "Fields of Interest" rendered on the listing
            # card) — collect them as clean atomic keywords (deduped, junk-gated,
            # capped) rather than one flattened blob.
            keywords = _clean_selector_items(card, sel["research_items"])
        if sel.get("research"):
            r_el = card.select_one(sel["research"])
            research = r_el.get_text(" ", strip=True) if r_el else ""
        if not research and not keywords and sel.get("research_re"):
            # Some listing cards keep the research line as plain delimited text in
            # the card markup (no per-area element to select) — e.g. UCLA Physics'
            # "<h5>Name</h5><p>Title<br>High Energy, Astroparticle<br>Office:...".
            # A regex bounds just the research line; _clean_keywords splits it.
            m = re.search(sel["research_re"], str(card), re.I | re.S)
            if m:
                research = _research_html_text(m.group(1))
        if not research and not keywords and sel.get("research_re_text"):
            # Same idea but over the card's rendered TEXT — for patterns whose
            # character classes ([^.]) would trip on dots inside tag attributes
            # (UCSD Sociology's "…PhD Harvard 1984. <areas>." card prose).
            m = re.search(sel["research_re_text"], card.get_text(" ", strip=True), re.S)
            if m:
                research = re.sub(r"\s+", " ", m.group(1)).strip()
        email = None
        if sel.get("email"):
            e_el = card.select_one(sel["email"])
            if e_el is not None:
                email = _email_from_el(e_el)
        # A single college-wide directory that carries each person's home
        # department/school in a card field (OSU Liberal Arts' ``div.school``):
        # derive the per-record department from it so the whole college is one
        # scrape yet lands with real department attribution (falls back to the
        # config department name when the field is absent on a card).
        dept_override = ""
        if sel.get("department_field"):
            d_el = card.select_one(sel["department_field"])
            if d_el is not None:
                dept_override = re.sub(r"\s+", " ", d_el.get_text(" ", strip=True)).strip()
        if _is_person_name(name) and not is_not_a_person(name):
            _cover("parsed_faculty_rows")
            person = faculty(name, title=title, url=href, email=email, research_areas=research,
                             keywords=keywords, department=dept_override)
            if directory_rank and title and href != base_url:
                person["_directory_rank"] = {
                    "name": name, "title": title, "source": base_url, "profile": href,
                }
            if contact_config := sel.get("bound_contact"):
                # Require one named person and one consistent, school-owned address
                # in this card; a page-level or neighbouring address cannot bind.
                person["email"] = None
                if len(card.select(sel["name"])) == 1:
                    # Keep the reviewed directory identity local to one card.
                    # It must not carry into the next iteration or a profile scan.
                    contact_config = {**contact_config, "_directory_identity": (
                        name, href, contact_page_url or base_url, getattr(soup, "_ofe_final_url", None),
                    )}
                    address = unique_bound_container_contact(card, contact_config, nested_record_selector=sel["card"])
                    if stamp_bound_directory_contact(person, address, contact_config,
                                                     source_soup=soup, requested_url=contact_page_url or base_url):
                        person["email"] = address
            people.append(person)
        else:
            # A row that reached the name stage but does not read as a person
            # ("Faculty Directory", "TBD", a stray heading). Not classifiable
            # as non-faculty with confidence, so it counts as loss.
            _cover("unparsed_rows")
    return people


def _paginated_url(base: str, page: int, param: str, joined: bool = False) -> str:
    """Insert WordPress/Elementor ``/<param>/N/`` path pagination into a URL.

    Some list widgets (e.g. UW School of Social Work's Elementor directory)
    paginate via the *path* — ``/directory/page/2/?team_roles=professor`` — and
    ignore a ``?page=2`` query param (it just re-serves page 1). Splitting on the
    query string and rebuilding ``<path>/<param>/N/?<query>`` reaches later pages
    that the query-param paginator can't. ``joined`` writes the page as one
    segment, ``<path>/<param>N`` (Craft's ``/faculty/p2``).
    """
    head, sep, query = base.partition("?")
    head = head.rstrip("/")
    paged = f"{head}/{param}{page}" if joined else f"{head}/{param}/{page}/"
    return f"{paged}{sep}{query}" if query else paged


def _directory_root(url: str) -> tuple[str, str]:
    parts = urlsplit(url)
    return parts.netloc.lower(), parts.path.rstrip("/")


def _pager_pages(soup, page_url: str, roots: set[tuple[str, str]], param: str,
                 value_prefix: str = "", path_mode: bool = False, joined: bool = False) -> set[int]:
    """Page numbers this roster page's own pager links to.

    A link counts only when it points at the walk's own directory (a host and
    path in ``roots``: the configured URL, and where it redirects) and carries
    the walk's page parameter, so a news widget's pager on the same page
    promises nothing. The walk needs this to tell a page that failed from the
    end of the roster: ``fetch_soup`` returns None for the 404 past the last
    page and for a 403 or a timeout alike, and a blocked page can come back as
    the site with an empty list.
    """
    prefix = unquote(value_prefix)
    pages: set[int] = set()
    for a in soup.select("a[href]"):
        try:
            link = urlsplit(urljoin(page_url, a.get("href") or ""))
        except ValueError:  # "http://[bad" — not a pager link, and not a reason to drop the roster
            continue
        host, path = link.netloc.lower(), link.path.rstrip("/")
        if path_mode:
            head, _, n = path.rpartition("/")
            if joined:
                word, n = n[:len(param)], n[len(param):]
            else:
                head, _, word = head.rpartition("/")
            if word == param and n.isdigit() and (host, head) in roots:
                pages.add(int(n))
        elif (host, path) in roots:
            for value in parse_qs(link.query).get(param, []):
                n = value[len(prefix):] if value.startswith(prefix) else ""
                if n.isdigit():
                    pages.add(int(n))
    return pages


def _names_page(url: str, page: int, param: str, value_prefix: str = "", joined: bool = False) -> bool:
    """Whether ``url`` asks for roster page ``page``, as a path segment or a query value."""
    link = urlsplit(url)
    if re.search(rf"/{re.escape(param)}{'' if joined else '/'}{page}(?:/|$)", link.path):
        return True
    return f"{unquote(value_prefix)}{page}" in parse_qs(link.query).get(param, [])


def _card_print(card) -> str:
    """A roster card's text and links: equal on a page the site served twice."""
    hrefs = [card.get("href") or "", *(a.get("href") or "" for a in card.select("a[href]"))]
    return " ".join([*card.get_text(" ", strip=True).split(), *hrefs])


def _render_refusal(url: str, reason: str) -> None:
    logger.info("faculty_graph: %s is not rendered: %s", url, reason)
    _fetch_failed(reason)


def _render_refused(url: str) -> bool:
    """Whether the page is refused to a plain request, which ends the read
    before a browser is started (see ``plain_request_refused``)."""
    reason = plain_request_refused(url)
    if reason:
        _render_refusal(url, reason)
    return bool(reason)


def _navigation_refused(url: str, response) -> bool:
    """Whether the browser's own request for the page was refused. Remembered,
    so a caller that asks for the page again starts no second browser."""
    reason = refusal_headers(response.status, response.headers) if response is not None else None
    if reason:
        remember_refusal(url, reason, challenge=challenge_headers(response.headers))
        _render_refusal(url, reason)
    return bool(reason)


def _loaded_html(page) -> str | None:
    """What the page holds right after it loaded. None while it is navigating
    again (a redirect stub; the browser cannot read a page in that state)."""
    try:
        return page.content()
    except Exception:  # noqa: BLE001 — read again after the settle
        return None


def _challenge_shown(url: str, html: str | None, bounded: bool = False) -> bool:
    """Whether the page the browser holds is a challenge page (a few kilobytes;
    a longer document is not parsed for this). Remembered for the host."""
    if not html or len(html) > 65536:
        return False
    from bs4 import BeautifulSoup

    if not challenge_page(parse_import_html(html) if bounded else BeautifulSoup(html, "html.parser")):
        return False
    remember_refusal(url, "challenge_page", challenge=True)
    _render_refusal(url, "challenge_page")
    return True


def _render_soup(url: str, timeout_ms: int = 60000,
                 wait_until: str = "domcontentloaded", settle_ms: int = 3500,
                 expect_selector: str | None = None,
                 total_budget_s: float = 240.0, bounded: bool = False):
    """Fetch a URL through a headless-Chromium browser and return a BeautifulSoup.

    For pages rendered client-side: the cards exist only after JS runs. Opt-in
    per department via ``scrape["render"] = True``; a slow client-rendered
    roster whose cards land only after its XHRs finish can opt into
    ``scrape["render_wait"] = "networkidle"`` (UCI cs.ics.uci.edu).

    It is not a way past a site that refuses the request. A host that answers
    the plain request with a 403 or a challenge page is not rendered
    (``plain_request_refused``). A refusal of the browser's own request, or a
    challenge page in what it loaded, ends the read before the settle wait, and
    so does one that has taken the page's place by the end of it; none is
    retried. The caller's ``observe_fetch_failure`` receipt carries the site's
    answer.

    Playwright is imported lazily so the module still imports where Playwright/
    Chromium isn't installed; there it returns ``None`` and the caller degrades
    to the curated layer, exactly like an unreachable ``fetch_soup``.

    ``bounded`` parses the page within the import reader's limits; one past
    them raises ImportDocumentError at once, without rendering it again.
    """
    if robots_disallowed(url):
        logger.info("faculty_graph: %s is shut out by its host's robots.txt; not rendered", url)
        return None
    if _render_refused(url):
        return None
    try:
        from bs4 import BeautifulSoup
        from playwright.sync_api import sync_playwright

        from .ucb_common import HEADERS
    except ImportError:
        logger.warning(
            "faculty_graph: playwright not installed; render fetch skipped for %s "
            "(pip install playwright && python -m playwright install chromium)", url,
        )
        return None
    # Headless navigation is flaky (transient goto timeouts, slow card grids), so
    # retry up to three times, backing off the settle each round. A render
    # "succeeds" only when it yields a page that actually has the caller's
    # ``expect_selector`` cards — an un-hydrated grid forces another attempt
    # rather than returning empty. Per-URL wall-clock cap across ALL attempts:
    # attempt 1 always runs, retries only while budget remains.
    render_deadline = time.monotonic() + total_budget_s
    soup = None
    for attempt in (1, 2, 3):
        if attempt > 1 and time.monotonic() >= render_deadline:
            logger.warning(
                "faculty_graph: render budget (%.0fs) exhausted for %s after "
                "attempt %d; giving up", total_budget_s, url, attempt - 1,
            )
            break
        refused = False
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                try:
                    page = browser.new_context(user_agent=HEADERS["User-Agent"]).new_page()
                    response = page.goto(url, wait_until=wait_until, timeout=timeout_ms)
                    refused = _navigation_refused(url, response) or _challenge_shown(url, _loaded_html(page), bounded)
                    if not refused:
                        # Let client-side card grids settle.
                        page.wait_for_timeout(settle_ms)
                        # Block until the expected cards render; a timeout just
                        # falls through to the retry guard below.
                        if expect_selector:
                            try:
                                page.wait_for_selector(expect_selector, timeout=20000)
                            except Exception:  # noqa: BLE001 — handled by the retry guard
                                pass
                        html = page.content()
                        final_url = page.url
                        observed_at = datetime.now(UTC).isoformat()
                finally:
                    browser.close()
            if refused:
                return None
            cand = None
            if html:
                cand = parse_import_html(html) if bounded else BeautifulSoup(html, "html.parser")
            if cand is not None and challenge_page(cand):
                # It took the page's place during the settle.
                remember_refusal(url, "challenge_page", challenge=True)
                _render_refusal(url, "challenge_page")
                return None
            if cand is not None and (
                    not expect_selector or cand.select(expect_selector)):
                cand._ofe_fetch_metadata = {"requested_url": url, "final_url": final_url, "checked_at": observed_at}
                cand._ofe_requested_url, cand._ofe_final_url, cand._ofe_observed_at = url, final_url, observed_at
                soup = cand
                break
            logger.info("faculty_graph: render for %s unresolved (attempt %d: "
                        "no '%s' cards); retrying",
                        url, attempt, expect_selector or "?")
            settle_ms = min(settle_ms + 4000, 14000)
        except ImportDocumentError:
            raise
        except Exception as e:  # noqa: BLE001 — degrade to None like fetch_soup
            logger.warning("faculty_graph: render fetch failed for %s (attempt %d): %s",
                           url, attempt, e)
            if refused:
                # The browser failed to close after the site refused the page.
                return None
    return soup


def _render_paginated_soup(url: str, param: str = "page", max_pages: int = 12,
                          card_sel: str = "", timeout_ms: int = 60000,
                          next_sel: str = ""):
    """Walk a client-side hash-router directory in ONE render session.

    Some AEM "people" grids (Michigan LSA — Chemistry, Psychology, Statistics,
    MCDB) render ~12 cards per page and only advance when the URL fragment changes
    *in-page* (a hashchange event); a fresh load with ``#…page=N`` pre-set never
    bootstraps past page 1, so the normal fetch-per-URL paginator can't drive them.
    This loads the base once, then re-navigates the SAME page to ``#…&page=N`` for
    each page (a same-document navigation that fires the router), accumulating each
    page's ``card_sel`` outerHTML until a page surfaces nothing new or the cap is
    hit. Returns a soup of all pages' cards concatenated (parsed by the caller's
    normal selectors), or ``None`` where Playwright/Chromium is unavailable.

    Past the last page the grid is empty, and so is a page whose cards have not
    rendered yet. ``next_sel`` matches the roster's own "next page" control
    while it is active; when the page before an empty one offered a next page,
    or the cap stops a walk that still offers one, or an empty page comes before
    one with cards, the soup carries ``_ofe_truncated`` so the unit retires
    nobody that run. Without ``next_sel`` every walk counts as truncated.
    """
    if not card_sel or robots_disallowed(url) or _render_refused(url):
        return None
    try:
        from bs4 import BeautifulSoup
        from playwright.sync_api import sync_playwright

        from .ucb_common import HEADERS
    except ImportError:
        return None
    parts: list[str] = []
    truncated = missed = False
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_context(user_agent=HEADERS["User-Agent"]).new_page()
                seen: set[str] = set()

                def fresh_cards() -> list[str]:
                    cards = page.eval_on_selector_all(
                        card_sel, "els => els.map(e => e.outerHTML)")
                    return [c for c in cards if c not in seen]

                more = False
                for pg in range(1, max_pages + 1):
                    if _source_budget_spent():
                        break
                    target = url if pg == 1 else f"{url}#q=&alpha=&{param}={pg}"
                    response = page.goto(target, wait_until="domcontentloaded", timeout=timeout_ms)
                    if pg == 1 and (_navigation_refused(url, response) or _challenge_shown(url, _loaded_html(page))):
                        return None
                    page.wait_for_timeout(3500 if pg == 1 else 2500)
                    if pg == 1 and _challenge_shown(url, _loaded_html(page)):
                        # It took the page's place during the settle.
                        return None
                    fresh = fresh_cards()
                    if not fresh and more:
                        # The page before promised this one: give its grid one
                        # more settle before calling it unrendered.
                        page.wait_for_timeout(5000)
                        fresh = fresh_cards()
                    if pg > 1 and not fresh:
                        truncated = more
                        break
                    missed = missed or not fresh
                    seen.update(fresh)
                    parts.extend(fresh)
                    more = not next_sel or page.query_selector(next_sel) is not None
                else:
                    truncated = more
            finally:
                browser.close()
    except Exception as e:  # noqa: BLE001 — degrade to None like fetch_soup
        logger.warning("faculty_graph: paginated render failed for %s: %s", url, e)
        return None
    if not parts:
        return None
    soup = BeautifulSoup("<div>" + "".join(parts) + "</div>", "html.parser")
    soup._ofe_truncated = truncated or missed
    return soup


# Config keys whose addresses a unit read never asks for as its roster: the
# link shown with the unit, curated people, name pins and holds, the
# per-person profile pass and the attesting roster (each of their requests is
# checked on its own).
_NOT_ROSTER_KEYS = frozenset({"directory_url", "faculty", "id_names", "absence_holds",
                              "profile_id_names", "profile_enrich", "attesting_roster"})


class _RobotsShut(Exception):
    """An address its host's robots.txt shuts out: nothing was asked for."""


def _ask(method: str, url: str, **kwargs):
    """``requests.get`` / ``requests.post`` for the readers that call them
    themselves. No request starts for an address robots.txt shuts out, judged
    as it would go out (query parameters included); each caller already
    treats an exception here as a read that failed."""
    import requests

    asked = requests.Request(method.upper(), url, params=kwargs.get("params")).prepare().url
    if robots_disallowed(asked):
        raise _RobotsShut(asked)
    return getattr(requests, method)(url, **kwargs)


def _wp_feed_url(cfg: dict, page: int) -> str:
    """The address the WordPress reader asks for one page of a feed at."""
    return (f"{cfg['base'].rstrip('/')}/wp-json/wp/v2/{cfg['post_type']}"
            f"?per_page=100&page={page}{cfg.get('query', '')}")


def _robots_shut_roster(node: object) -> str | None:
    """An address in this unit's roster config that the host's robots.txt
    shuts out, if there is one: the unit is then not attempted."""
    if isinstance(node, dict):
        if node.get("type") == "wp" and isinstance(node.get("base"), str) and node.get("post_type"):
            # The WordPress reader builds its address from these fields.
            feed = _wp_feed_url(node, 1)
            if robots_disallowed(feed):
                return feed
        return next((hit for key, value in node.items() if key not in _NOT_ROSTER_KEYS
                     if (hit := _robots_shut_roster(value))), None)
    if isinstance(node, list | tuple | set | frozenset):
        return next((hit for value in node if (hit := _robots_shut_roster(value))), None)
    if isinstance(node, str) and re.fullmatch(r"https?://\S+", node) and robots_disallowed(node):
        return node
    return None


def _challenge_answer(soup, sel: dict) -> bool:
    """Whether the page handed back for a roster is the site's challenge: AWS
    WAF answers a plain request with one under a 202 and Anubis under a 200,
    which parse as a page with nobody on it. It is the site refusing the
    read. A served roster can carry a challenge platform's script, so a page
    showing cards is a roster, unless it has what only a challenge page has:
    a card selector as plain as ``p`` matches Anubis's own page."""
    return challenge_shell(soup) or (
        challenge_page(soup) and not (sel.get("card") and soup.select_one(sel["card"])))


def _scrape_directory(dept: dict, walks: dict | None = None,
                      held: frozenset[str] | None = None) -> list[dict]:
    """Best-effort parse of a department directory into faculty specs.

    Opt-in: only runs when the department config has a ``scrape`` block. Lazy-
    imports requests/bs4 and degrades to ``[]`` on any failure (a 403 bot wall,
    timeout, or markup drift) so deep mode never breaks the curated layer.

    ``scrape["render"] = True`` routes fetches through a headless browser
    (:func:`_render_soup`) instead of a plain request — for JS-rendered grids. A
    directory whose host refuses the plain request is not rendered. All the CSS
    selectors below work unchanged on the rendered HTML.

    When the directory paginates (``scrape["paginate"]``), follow ``?<param>=N``
    (``/<param>/N/`` with ``"mode": "path"``, ``/<param>N`` with ``"mode":
    "segment"``) until a page surfaces no new (name, url) pair or the page cap
    is hit — so a 100-professor school isn't truncated to its first page.

    ``scrape["id_namespaces"]`` lists the units that read one directory
    together (UF's College of the Arts schools, once one unit per page): each
    keeps the people whose id the corpus holds under it, wherever the directory
    lists them today, and a person held under none goes to the first.
    ``walks`` (one school run's) lets them read each page once, and ``held``
    is the school's stored ids, as for a ``json_dir`` walk.
    """
    cfg = dept.get("scrape")
    if not cfg:
        return []
    try:
        from .ucb_common import fetch_soup
    except Exception:  # noqa: BLE001
        return []
    if cfg.get("ajax_html"):
        # Drupal "Show more" tabs cap the static HTML at one page; the tab's
        # /ajax/show-more endpoint returns [{"data": "<cards html>"}] in one
        # call (Harvard HWP requires XHR headers + a Referer or Akamai 403s).
        try:
            from bs4 import BeautifulSoup

            from .ucb_common import HEADERS
            hdrs = {**HEADERS, "X-Requested-With": "XMLHttpRequest",
                    **cfg.get("ajax_headers", {})}
            resp = _ask("get", cfg["url"], headers=hdrs, timeout=30)
            resp.raise_for_status()
            payload = resp.json()
            html = "".join(part.get("data", "") for part in payload
                           if isinstance(part, dict))
            soup = BeautifulSoup(html, "html.parser")
            people = _parse_cards(soup, cfg.get("selectors", {}),
                                  dept.get("directory_url") or cfg["url"],
                                  cfg.get("ladder_filter"), cfg.get("name_flip", False),
                                  cfg.get("link_filter"), cfg.get("section_filter"),
                                  cfg.get("field_filter"))
            return _apply_profile_enrich(people, cfg.get("profile_enrich"))
        except Exception as e:  # noqa: BLE001
            logger.warning("faculty_graph: ajax_html fetch failed for %s: %s",
                           dept.get("short"), e)
            return []
    if cfg.get("render"):
        # A slow client-rendered roster can request networkidle (its cards land
        # only after late XHRs); default stays domcontentloaded for speed. A
        # longer ``render_settle`` gives a slow grid time to hydrate (several
        # were set to wait out a Cloudflare challenge; a challenged page is no
        # longer read) — and it must apply to the paginated follow-ups too,
        # not just the base page, or pages 2..N collect nothing.
        rw = cfg.get("render_wait", "domcontentloaded")
        _settle = cfg.get("render_settle", 3500)
        def fetch(u, _rw=rw, _s=_settle):
            return _render_soup(u, wait_until=_rw, settle_ms=_s)
    else:
        # Pass ua/insecure only when configured — tests (and older collectors)
        # stub fetch_soup with single-arg fakes.
        _cfg_ua = cfg.get("ua")
        _cfg_insecure = cfg.get("insecure", False)
        def fetch(u, _ua=_cfg_ua, _ins=_cfg_insecure):
            if _ins:
                return fetch_soup(u, ua=_ua, insecure=True)
            return fetch_soup(u, ua=_ua) if _ua else fetch_soup(u)
    if cfg.get("id_namespaces") and walks is not None:
        read_page = fetch

        def fetch(u):
            if u not in walks:
                walks[u] = read_page(u)
            return walks[u]
    if cfg.get("pre_delay"):
        # Space out listing hits against burst-rate WAFs (Penn Medicine's
        # Imperva front 403s after ~6 rapid requests) — a terminal 403 here
        # would silently drop the whole department for the run.
        time.sleep(cfg["pre_delay"])
    base = cfg["url"]
    sel = cfg.get("selectors", {})
    lf = cfg.get("ladder_filter")
    flip = cfg.get("name_flip", False)
    link_f = cfg.get("link_filter")
    sf = cfg.get("section_filter")
    ff = cfg.get("field_filter")
    pag = cfg.get("paginate")
    # What the site answered when it refused a render (see _render_soup).
    refusal: dict = {}
    if cfg.get("render") and pag and pag.get("mode") == "hash":
        # Client-side hash-router grids (AEM "Michigan LSA" people pages) render
        # only ~12 cards per page and advance solely on an in-page hashchange — a
        # fresh load with the fragment pre-set never bootstraps past page 1. Walk
        # every page inside one render session (below) instead of the fetch-per-URL
        # loop, which can't drive a same-document router.
        with observe_fetch_failure() as refusal:
            soup = _render_paginated_soup(base, pag.get("param", "page"),
                                          pag.get("max", 12), sel.get("card", ""),
                                          next_sel=pag.get("next", ""))
        if getattr(soup, "_ofe_truncated", False):
            # Same rule as the fetch-per-URL walk below: a roster page the walk
            # did not read withholds the unit's retirements for the run.
            _cover("partial_render_rows")
            logger.warning("faculty_graph: %s hash-router walk stopped before the "
                           "roster's last page; the unit retires nobody this run",
                           dept.get("short"))
    elif cfg.get("render"):
        # Wait for the card selector so a grid that has not hydrated is tried
        # again instead of parsed empty. A slow one can ask for a longer
        # initial settle (``render_settle``).
        with observe_fetch_failure() as refusal:
            soup = _render_soup(base, wait_until=rw, expect_selector=sel.get("card"),
                                settle_ms=cfg.get("render_settle", 3500))
    elif _ACTIVE_COVERAGE is not None:
        # Scope the receipt to the directory itself. A later profile read or
        # a transient failure followed by a successful retry cannot supply it.
        with observe_fetch_failure() as receipt:
            soup = fetch(base)
        if soup is None and receipt.get("reason"):
            _ACTIVE_COVERAGE["_directory_fetch_failure"] = receipt["reason"]
    else:
        soup = fetch(base)
    if soup is not None and _challenge_answer(soup, sel):
        logger.info("faculty_graph: %s directory %s answered with a challenge page", dept.get("short"), base)
        remember_refusal(base, "challenge_page", challenge=True)
        refusal["reason"] = "challenge_page"
        if _ACTIVE_COVERAGE is not None:
            _ACTIVE_COVERAGE["_directory_fetch_failure"] = "challenge_page"
        soup = None
    if soup is None:
        if cfg.get("render") and _ACTIVE_COVERAGE is not None:
            # The site's answer when it refused the page. Otherwise the renderer
            # returned no usable page and exposes no HTTP status, which is kept
            # distinct from both a 403 and a parsed empty page.
            _ACTIVE_COVERAGE["_directory_fetch_failure"] = refusal.get("reason") or "rendered_directory_unavailable"
        if alternate := cfg.get("supplemental_roster"):
            # This roster can attest to present appointments. The department's
            # own unread page still withholds authority to retire anyone absent.
            _cover("partial_render_rows")
            alternate_page = fetch(alternate["url"])
            if alternate_page is not None and _challenge_answer(alternate_page, alternate["selectors"]):
                logger.info("faculty_graph: %s supplemental roster %s answered with a challenge page",
                            dept.get("short"), alternate["url"])
                remember_refusal(alternate["url"], "challenge_page", challenge=True)
                alternate_page = None
            if alternate_page is not None:
                if _ACTIVE_COVERAGE is not None:
                    _ACTIVE_COVERAGE["supplemental_roster_url"] = alternate["url"]
                    if primary_failure := _ACTIVE_COVERAGE.get("_directory_fetch_failure"):
                        _ACTIVE_COVERAGE["primary_roster_failure"] = primary_failure
                try:
                    return _parse_cards(alternate_page, alternate["selectors"], alternate["url"], lf,
                                        link_filter=alternate["person_link"])
                except Exception as e:  # noqa: BLE001 — same fail-closed path as the primary parser
                    _cover("parser_errors")
                    logger.warning("faculty_graph: supplemental roster parse failed for %s: %s", dept.get("short"), e)
        logger.info("faculty_graph: directory unreachable for %s (curated only)", dept.get("short"))
        return []
    try:
        people = _parse_cards(soup, sel, base, lf, flip, link_f, sf, ff)
        if pag and pag.get("mode") != "hash":
            param = pag.get("param", "page")
            # "path" is /<param>/N/, "segment" is /<param>N.
            joined = pag.get("mode") == "segment"
            path_mode = joined or pag.get("mode") == "path"
            seen = {(p["name"], p["url"]) for p in people}
            # Drupal multi-view pagers prefix the page value ("?page=%2C3" —
            # SEAS's faculty view is the second view on the page).
            vpre = pag.get("value_prefix", "")
            # A page that fails to fetch, or renders before its XHR-fed cards
            # hydrate, is indistinguishable from the end of the directory — and
            # breaking on the first one silently drops every page after it.
            # Drexel's College of Engineering lost 25 of ~116 professors (the
            # whole Sh-Z tail) because page 16 of 21 came back slow. Retry a
            # failed fetch once, and require two barren pages in a row before
            # concluding the walk is actually over. Costs one extra request per
            # paginated department; buys back silently-missing faculty.
            #
            # The walk ending is not proof the roster ended, and the stale pass
            # retires whoever the unit no longer lists. So a page that was not
            # read withholds the unit's retirement authority for the run
            # (``partial_render_rows``) instead of retiring the people on it:
            #   * a render that came back None: the site refused the page (a
            #     401, a 403 or a challenge page), or it timed out or was an
            #     empty document after every retry;
            #   * a document with no text at all, or Cloudflare's shell;
            #   * a page that showed no new cards before a page that did;
            #   * a page that the roster's own pager links to (on the configured
            #     directory or where it redirects) and that showed no new cards.
            #     This is what tells a plain fetch's None for a 403 or a timeout
            #     from the 404 past the last page. A linked page past ``max``
            #     means the walk stopped short of the roster.
            # A page counts as showing cards only when some card is new: a page
            # that repeats cards already read is the site ignoring the page
            # parameter, or a cache answering with another page. Past the last
            # page some sites serve their last page again; nothing links it.
            # Others redirect: Texas A&M's Bush School sends the page after a
            # department's last one to the whole school's directory, whose
            # cards are other units' people and whose pager runs to page 30.
            # A plain fetch answered from a URL that no longer names the page
            # is not that page, so its cards and its pager are not read; a
            # challenge shell or an empty document there still counts as a
            # page that was not read. (A rendered page's URL is whatever the
            # site's script left in the address bar, and says nothing.)
            start, last = pag.get("start", 1), pag.get("max", 12)
            throttle = pag.get("throttle", 0)
            card_sel = sel.get("card", "")
            landed = getattr(soup, "_ofe_final_url", None) or base
            roots = {_directory_root(base), _directory_root(landed)}
            linked = _pager_pages(soup, landed, roots, param, vpre, path_mode, joined)
            shown = {_card_print(c) for c in soup.select(card_sel)}
            walked: list[int] = []
            read: set[int] = set()
            not_read: set[int] = set()
            barren = 0
            for pg in range(start, last + 1):
                if _source_budget_spent():
                    break
                next_url = _paginated_url(base, pg, param, joined) if path_mode else (
                    f"{base}{'&' if '?' in base else '?'}{param}={vpre}{pg}")
                if robots_disallowed(next_url):
                    # The host's robots.txt keeps this page from us, linked or
                    # not: whoever the roster lists past here was not read.
                    not_read.add(pg)
                    break
                s2 = None
                for _ in range(2):
                    if throttle:
                        # Delay only a request we can still make. The source
                        # clock may also expire while the process is asleep.
                        if rate_limit_circuit_open(next_url) or _source_budget_spent(delay=throttle):
                            not_read.add(pg)
                            break
                        time.sleep(throttle)
                        if _source_budget_spent():
                            not_read.add(pg)
                            break
                    s2 = fetch(next_url)
                    if s2:
                        break
                    # A final retry can open the circuit too. Attribute the
                    # failed read to this page, not an unattempted next one.
                    if throttle and rate_limit_circuit_open(next_url):
                        not_read.add(pg)
                        break
                if pg in not_read:
                    break
                walked.append(pg)
                answered_from = None if s2 is None or cfg.get("render") else getattr(s2, "_ofe_final_url", None)
                elsewhere = bool(answered_from) and not _names_page(answered_from, pg, param, vpre, joined)
                cards = [] if s2 is None or elsewhere else [_card_print(c) for c in s2.select(card_sel)]
                if not shown.issuperset(cards):
                    read.add(pg)
                    shown.update(cards)
                    linked |= _pager_pages(
                        s2, getattr(s2, "_ofe_final_url", None) or next_url,
                        roots, param, vpre, path_mode, joined)
                elif (s2 is None and cfg.get("render")) or (s2 is not None and (
                        challenge_page(s2) or not s2.get_text(strip=True))):
                    not_read.add(pg)
                fresh = [] if s2 is None or elsewhere else [
                    p for p in _parse_cards(s2, sel, base, lf, flip, link_f, sf, ff, contact_page_url=next_url)
                    if (p["name"], p["url"]) not in seen]
                if not fresh:
                    barren += 1
                    if barren >= 2:
                        break
                    continue
                barren = 0
                seen.update((p["name"], p["url"]) for p in fresh)
                people.extend(fresh)
            if start and read and not soup.select(card_sel):
                # The directory itself is the page before ``start``.
                not_read.add(start - 1)
            last_read = max(read, default=start - 1)
            not_read |= {pg for pg in walked if pg not in read and pg < last_read}
            not_read |= {pg for pg in linked if pg >= start and pg not in read}
            if not_read:
                _cover("partial_render_rows", len(not_read))
                logger.warning(
                    "faculty_graph: %s roster page(s) %s were not read; the unit "
                    "retires nobody this run", dept.get("short"), sorted(not_read))
        # A page that opens without a card was rebuilt, or lists nobody by
        # mistake: it says nothing of the people it held.
        if cfg.get("extra_urls") and not soup.select(sel.get("card", "")):
            _cover("partial_render_rows")
            logger.warning("faculty_graph: %s roster page %s was not read; the "
                           "unit retires nobody this run", dept.get("short"), base)
        for extra in cfg.get("extra_urls", []):
            _extra_url = extra["url"] if isinstance(extra, dict) else extra
            page_config = extra if isinstance(extra, dict) else {}
            # Sibling roster pages of the SAME department that share one theme —
            # rank-split med-school galleries, art-history + studio art, core +
            # teaching faculty — merged under this department's short/name (dedup
            # on name+url). Each hit is throttled like the base fetch so a
            # multi-page department stays under a burst-rate WAF's threshold.
            if _source_budget_spent():
                _cover("partial_render_rows")
                break
            if cfg.get("pre_delay"):
                time.sleep(cfg["pre_delay"])
            _es = fetch(_extra_url) or fetch(_extra_url)
            # The same address again is read for another block of the page,
            # which may be gone without anything being missed.
            if _es is None or challenge_page(_es) or (
                    _extra_url != base and not _es.select(page_config.get("selectors", sel).get("card", ""))):
                _cover("partial_render_rows")
                logger.warning("faculty_graph: %s roster page %s was not read; the "
                               "unit retires nobody this run", dept.get("short"), _extra_url)
                continue
            existing_people = {(p["name"], p["url"]): p for p in people}
            extra_people = _parse_cards(
                _es, page_config.get("selectors", sel), _extra_url, page_config.get("ladder_filter", lf),
                flip, link_f, page_config.get("section_filter", sf), ff, unit_filter=page_config.get("unit_filter"),
            )
            for person in extra_people:
                identity = person["name"], person["url"]
                prior = existing_people.get(identity)
                if page_config.get("cite_profile_rank") and person.get("title"):
                    cited_person = prior if prior is not None else person
                    cited_person["_corroborating_roster_url"] = _extra_url
                    cited_person["title"] = person["title"]
                if prior is None:
                    people.append(person)
                    existing_people[identity] = person
        if cfg.get("id_namespaces") and held is not None:
            # Another unit reading this directory keeps the rest.
            mine = [p for p in people
                    if _id_namespace(cfg["id_namespaces"], dept, p["name"], held) == dept.get("short")]
            _cover("classified_nonfaculty_rows", len(people) - len(mine))
            _cover("parsed_faculty_rows", len(mine) - len(people))
            people = mine
            if not {s.lower() for s in cfg["id_namespaces"]} & {t.rsplit("-", 1)[0] for t in held}:
                # As for a json_dir walk: with no stored id under any of the
                # units, a stored person cannot be told from a new one.
                _cover("identity_match_failures", len(people))
                logger.warning("faculty_graph: no stored id names a unit of %s's directory "
                               "(%s); the unit retires nobody this run",
                               dept.get("short"), ", ".join(cfg["id_namespaces"]))
        if (cfg.get("profile_enrich") or {}).get("known_only") and held is not None:
            short = dept.get("short") or ""
            # A unit the corpus holds no id under yet is read whole.
            first_read = not any(tail.startswith(f"{short.lower()}-") for tail in held)
            for p in people:
                clean = _clean_name(p["name"])
                p["_stored"] = first_read or _id_tail(short, (dept.get("id_names") or {}).get(clean, clean)) in held
        people = _apply_profile_enrich(people, cfg.get("profile_enrich"))
        if observe_roster := cfg.get("observe_roster"):
            observe_roster(soup)
    except Exception as e:  # noqa: BLE001
        logger.warning("faculty_graph: scrape parse failed for %s: %s", dept.get("short"), e)
        # Rows counted before the failure would read as a fully parsed roster.
        _cover("parser_errors")
        return []
    return people


# ---------------------------------------------------------------------------
# WordPress REST API source (deep mode, lazy HTTP deps)
# ---------------------------------------------------------------------------
#
# Many university department sites run WordPress and expose faculty as a custom
# post type over ``/wp-json/wp/v2/<rest_base>`` — clean structured JSON, far more
# reliable than CSS-scraping a JS-rendered card grid. A department config opts in
# with an ``api`` block instead of (or alongside) ``scrape``:
#
#     "api": {
#       "type": "wp",
#       "base": "https://www.chemistry.ucla.edu",
#       "post_type": "directory",                  # the rest_base
#       "category_include": {"directory-category": [88]},  # only Faculty term
#       "keyword_tax": ["specialties"],            # taxonomies → clean keywords
#       "keyword_drop": ["instructional"],         # non-research terms to omit
#       "name_flip": True,                         # "Last, First" → "First Last"
#       "profile_enrich": {                        # optional per-profile pass
#         "position_re": r"...Professor|Lecturer...",  # sets title (emeriti auto-drop)
#         "research_re": r"Primary Area:?\s*([...]{4,40}?)\s*(?:Home|Email|$)",
#         "research_label_re": r"^research interests?:?$",  # anchor on the LABEL
#         "require_professor": True,               # drop known non-professor ranks
#       },
#     }
#
# Taxonomy-derived keywords are controlled vocabulary (no nav-furniture junk),
# so the api source lands keyworded faculty without the fragility of per-profile
# free-text scraping. ``profile_enrich`` is the escape hatch for sites that keep
# rank/research only on the individual profile page.

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_BR_RE = re.compile(r"(?i)<br\s*/?>")
_NUMERIC_SUP_RE = re.compile(r"<sup>\s*([0-9+-]+)\s*</sup>", re.I)
_SUPERSCRIPT = str.maketrans("0123456789+-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻")

# A research-area taxonomy is usually short (a handful of controlled terms); cap
# the per-profile selector harvest so an over-broad selector that accidentally
# grabs a nav list or publication feed can't dump dozens of items per faculty.
_RESEARCH_ITEMS_CAP = 12


def _clean_selector_items(soup, selector: str) -> list[str]:
    """Harvest a profile's research areas from a CSS selector that yields one
    element per area (Drupal "Fields of Interest" taxonomy links and friends).

    Each element's text is an atomic keyword — unlike the labelled-text-block
    path, these must NOT be re-split on commas (a term like "Astrophysics,
    Cosmology & Gravitation" is one area). Returns a deduped, junk-filtered,
    capped list so the caller can set ``keywords`` directly (the curated path,
    which keeps each term whole). Defends against a slightly-imperfect selector
    by running every item through the same DQ junk gate the tests enforce.
    """
    try:
        from .uiuc_faculty import _is_junk_keyword
    except Exception:  # noqa: BLE001
        def _is_junk_keyword(_k):  # pragma: no cover
            return False
    out: list[str] = []
    seen: set[str] = set()
    for el in soup.select(selector):
        t = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip(" .,:;•·*–—-\t")
        if el.name == "li":
            t = re.sub(r"^\d{1,2}[.)]\s+", "", t)
        if not (t and 2 <= len(t) <= 70 and len(t.split()) <= 8):
            continue
        if _is_junk_keyword(t):
            continue
        low = t.lower()
        if low in seen:
            continue
        seen.add(low)
        out.append(t)
        if len(out) >= _RESEARCH_ITEMS_CAP:
            break
    return out


# The labels every one of the four recon schools used, and nothing looser. A
# bare "Expertise" or "Interests" also matches a JHU tab sitting next to a degree
# list, which is how an extractor starts inventing research areas out of CVs —
# schools that genuinely label the block that way opt in themselves.
RESEARCH_LABEL_RE = (
    r"^\s*(research\s+(interests?|areas?|focus|foci|topics?|specializations?)"
    r"|areas?\s+of\s+(expertise|research)"
    r"|scholarly\s+interests?)\s*[:：]?\s*$"
)

_LABEL_MAX_CHARS = 40
_LABEL_BLOCK_MAX_CHARS = 700
# A block that reads like a CV or a nav rail is not a research-areas block. Kept
# deliberately short: over-rejecting silently drops real areas, and every term
# still has to clear the DQ junk gate downstream.
_LABEL_REJECT_RE = re.compile(
    r"\b(ph\.?\s?d\.?|curriculum vitae|google scholar|office hours"
    r"|courses? taught)\b", re.I)
# On a tabbed or accordion profile the label is a tab header, so "the block that
# follows it" is the NEXT TAB'S HEADER — one bare word. Measured live: uconn BME
# yielded "Projects" four times, arizona "Teaching", uva "Education". A block
# that is nothing but a section word is a section word.
_LABEL_SECTION_WORDS = frozenset({
    "projects", "teaching", "education", "publications", "publication",
    "courses", "biography", "bio", "overview", "awards", "honors", "service",
    "news", "students", "contact", "cv", "grants", "funding", "background",
    "profile", "about", "resources", "links", "media", "affiliations",
})

# Words that only ever qualify a section heading. "Selected Publications" is
# the next heading down the page, not a research area — the single-word check
# let it through and it shipped as one professor's keyword at Arizona
# (1 of 4,032 values harvested 2026-08-14, but it scales with every school
# this pattern is pointed at next).
_LABEL_HEADING_QUALIFIERS = frozenset({
    "selected", "recent", "current", "featured", "representative", "key",
    "notable", "sample", "my", "and", "&",
})


def _is_section_heading(body: str) -> bool:
    """True when the block is the page's next heading rather than content.

    Bounded to four words so a real area list ("Algorithms, Cybersecurity,
    Privacy") can never be mistaken for one, and every word must be a section
    word or a qualifier — "Education Policy" stays content because "policy"
    is neither.
    """
    words = re.findall(r"[a-z]+", body.lower())
    if not words or len(words) > 4:
        return False
    return any(w in _LABEL_SECTION_WORDS for w in words) and all(
        w in _LABEL_SECTION_WORDS or w in _LABEL_HEADING_QUALIFIERS for w in words
    )


_NAV_ROLES = {"menu", "menuitem", "menubar", "navigation"}


def _in_navigation(el) -> bool:
    """Whether an element belongs to site chrome rather than to this person.

    A department's own nav bar can carry a "Research Areas" menu whose dropdown
    lists the department's areas — found live on every UVA Psychology profile,
    where it would have stamped the same six areas onto every professor in the
    department. A shared menu is the most dangerous false positive this
    extractor has: it is confident, uniform, and wrong.

    Kept to ``<nav>`` and the ARIA menu roles on purpose. A first attempt also
    rejected ``<header>`` and any nav-ish class name and took BU from 22% of
    profiles to 9%, because a person's own bio block sits under plenty of
    innocent wrappers. Over-rejecting here is invisible; this is the narrow
    version that removes the menus and nothing else.
    """
    for node in (el, *el.parents):
        if getattr(node, "name", None) == "nav":
            return True
        get = getattr(node, "get", None)
        if get is not None and str(get("role") or "").strip().lower() in _NAV_ROLES:
            return True
    return False


def _same_menu_list(label, block) -> bool:
    """Whether label and block are two entries of one menu rather than a
    heading and its content.

    ``_in_navigation`` is deliberately narrow — <nav> and the ARIA roles only,
    because an earlier version that also rejected nav-ish class names took bu
    from 22% of profiles to 9%. UDel's left rail escapes it: a plain
    ``div.leftNavigation > ul`` whose items are "Research Areas" and, next
    along, "Make a Gift". Three of nine departments would have published that
    phrase as a professor's research area, and it clears the DQ junk gate.

    The tell is structural, not a class name: in a real labelled section the
    content is never a sibling <li> of the label inside the same list. Reading
    the shape rather than the styling keeps the narrowness the docstring above
    argued for.
    """
    li = label if getattr(label, "name", None) == "li" else label.find_parent("li")
    if li is None or getattr(block, "name", None) != "li":
        return False
    return li.parent is not None and li.parent is block.parent


_INLINE_ITEM_MAX_CHARS = 90


def _inline_label_items(label) -> list[str]:
    """Areas that sit inside the label's own parent, split by <br>.

    ``<p><strong>Research Interests</strong><br>Optical Imaging<br>
    Microfabrication<br>Cell-ECM Interaction</p>`` is the shape 54 of Clemson
    Bioengineering's 67 profiles use, and Chemical Engineering and Industrial
    Engineering use it too. There is no block *after* the label to take — the
    areas are the label's own siblings — so the sibling walk below skips past
    the answer and reads whatever follows the paragraph instead.

    Stops at the first element sibling. Clemson IE closes the list with a link
    to the department's research page; that link is navigation, not an area,
    and stopping keeps it out without a special case for it.
    """
    items: list[str] = []
    for node in label.next_siblings:
        name = getattr(node, "name", None)
        if name is None:
            text = re.sub(r"\s+", " ", str(node)).strip(" \t\r\n;,")
            if text:
                items.append(text)
            continue
        if name != "br":
            break
    if not items or sum(len(i) for i in items) > _LABEL_BLOCK_MAX_CHARS:
        return []
    if any(len(i) > _INLINE_ITEM_MAX_CHARS for i in items):
        return []  # a prose paragraph that happens to open with the label
    if any(_LABEL_REJECT_RE.search(i) or _is_section_heading(i) for i in items):
        return []
    return items


_LABEL_SIBLING_LOOKAHEAD = 3


def _first_nonempty_sibling(el):
    """The next sibling that actually carries text, skipping empty spacers.

    Taking `find_next_sibling()` verbatim assumes the content sits immediately
    after the label. Cincinnati's research directory puts an empty <p> between
    them — the whole university on one shared template, 1,061 faculty — so the
    matcher read "" and gave up on every profile. Bounded rather than unbounded:
    three siblings is enough for a spacer or two and short enough that a label
    with no content under it cannot reach into the next section.
    """
    sib = el
    for _ in range(_LABEL_SIBLING_LOOKAHEAD):
        sib = sib.find_next_sibling()
        if sib is None:
            return None
        if sib.get_text(" ", strip=True):
            return sib
    return None


def _research_by_label(soup, pattern: str) -> tuple[list[str], str]:
    """Research areas found by their LABEL rather than by a container selector.

    Recon across 391 live profiles at bu / arizona / uconn / uva found no CSS
    container in common — every department runs its own theme, and the most
    frequent shape was a bare ``<p>`` after a heading, which is not a selector
    anyone can write. What they do share is the words: "Research Interests",
    "Research Areas", "Areas of Expertise". So anchor on the label element and
    take the block that follows it.

    Returns ``(items, prose)``: a list when the block is a real list (``li``/
    ``a`` elements, each an atomic area), prose otherwise for the caller's
    comma/semicolon splitter. Yield is roughly a third of profiles, which is the
    honest number — the rest keep research in free prose that no rule can bound.
    """
    try:
        label_re = re.compile(pattern, re.I)
    except re.error:
        return ([], "")
    for el in soup.find_all(True):
        if el.name in ("script", "style", "title"):
            continue
        text = el.get_text(" ", strip=True)
        if not text or len(text) > _LABEL_MAX_CHARS or not label_re.match(text):
            continue
        if _in_navigation(el):
            continue
        # The label has to BE a label. Without this, a wrapper whose whole text
        # happens to be "Research Interests" matches and its "next sibling" is
        # the following page section.
        if el.find(True) is not None and len(list(el.children)) > 2:
            continue
        inline = _inline_label_items(el)
        if inline:
            return (inline, "")
        block = _first_nonempty_sibling(el)
        if block is None and el.parent is not None:
            block = _first_nonempty_sibling(el.parent)
        if block is None:
            continue
        if _same_menu_list(el, block):
            continue
        body = re.sub(r"\s+", " ", block.get_text(" ", strip=True)).strip()
        if not (3 <= len(body) <= _LABEL_BLOCK_MAX_CHARS):
            continue
        if _LABEL_REJECT_RE.search(body):
            continue
        for sub in ("li", "a"):
            if len(block.find_all(sub)) < 2:
                continue
            items = _clean_selector_items(block, sub)
            if len(items) >= 2:
                return (items, "")
        if _is_section_heading(body):
            continue  # a later label on the same page may still be the real one
        return ([], body)
    return ([], "")


_HEADING_TAGS = ("h2", "h3", "h4", "h5", "h6")
_LINE_TAGS = ("li", "p", "div", "dd", "td", *_HEADING_TAGS)
# A line that goes on with the one before it, and one that begins a sentence.
_LINE_GOES_ON_RE = re.compile(
    r"(?:of|and|or|in(?!\s+(?:vivo|vitro|situ|silico)\b)|the|for|to|with|on|from|by|as|that|which)\s")
_SENTENCE_LINE_RE = re.compile(r"(?:I|We|My|Our)\s+[a-z]")


def _block_text(block) -> str:
    """A research block's text on one line. Bullets are kept apart, and so are
    lines when each is short enough to be a topic: run together, "Ecology
    Disease Ecology Conservation" is one keyword that names nothing. A heading
    is followed by a colon, by which its readers tell a label from a topic."""
    from bs4 import CData, NavigableString
    lines: list[list] = []  # [text, whether it is a bullet, whether it is a heading]
    line = None
    for node in block.descendants:
        if node.name == "br":
            line = None
        if node.name or type(node) not in (NavigableString, CData) or not node.strip():
            continue
        home = node.find_parent(_LINE_TAGS) or block
        raw = " ".join(node.split())
        text = raw.lstrip("• ")
        if home is not line or text != raw:
            lines.append(["", text != raw or "li" in (home.name, getattr(home.parent, "name", None)),
                          home.name in _HEADING_TAGS])
        lines[-1][0] = f"{lines[-1][0]} {text}".strip()
        line = home
    lines = [line for line in lines if line[0]]
    short = all(len(text) <= 70 for text, *_ in lines)
    out, bullet, heading, sentence = "", False, False, False
    for text, is_bullet, is_heading in lines:
        label = heading and not is_heading
        new = short and not sentence and not _LINE_GOES_ON_RE.match(text)
        if out and (new or label or bullet or is_bullet) and not out.endswith(":"):
            out = out.rstrip(" ;,.") + (":" if label else ";")
        out, bullet, heading = f"{out} {text}".strip(), is_bullet, is_heading
        begins = not is_heading and _SENTENCE_LINE_RE.match(text) is not None
        sentence = (sentence or begins) and not text.endswith((".", "!", "?", ":"))
    # A ";" in the middle of "not accepting / undergraduate students" hides it.
    flat = " ".join(text for text, *_ in lines)
    return flat if _faculty_not_accepting_undergraduates(flat) and not _faculty_not_accepting_undergraduates(out) else out


def _research_html_text(fragment: str) -> str:
    # The regex captured serialized markup. Keep line-break delimiters and
    # decode once after stripping tags, just as readers see the text.
    separated = _BR_RE.sub("; ", fragment)
    separated = _NUMERIC_SUP_RE.sub(lambda m: m[1].translate(_SUPERSCRIPT), separated)
    text = " ".join(html.unescape(_HTML_TAG_RE.sub(" ", separated)).split())
    # Some campus directories clip their excerpt inside a nonbreaking space.
    return re.sub(r",?&(?:n|nb|nbs|nbsp)\.{3}$", "...", text)


def _wp_text(raw: str) -> str:
    """Strip tags, decode HTML entities (WP returns "Theory &amp; Computation"),
    and collapse whitespace — so names/keywords clear the DQ junk filter."""
    import html
    return re.sub(r"\s+", " ", html.unescape(_HTML_TAG_RE.sub("", raw or ""))).strip()


def _acf_path(rec: dict, path: str):
    """Walk a dotted path into a WP record's ``acf`` block ("job_titles.0.position.title").

    Numeric segments index lists; any miss returns "" so a person whose ACF
    omits the field degrades to the config default instead of raising.
    """
    cur = rec.get("acf")
    for part in path.split("."):
        if isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except (ValueError, IndexError):
                return ""
        elif isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return ""
    return cur if isinstance(cur, str | int | float) else ""


_NAME_SUFFIX_RE = re.compile(r"^(jr|sr|ii|iii|iv|v)\.?$", re.I)


def _flip_name(name: str) -> str:
    """"Last, First M." → "First M. Last" (WP directory titles often invert).

    Handles a generational suffix listed as its own comma field
    ("Little, Jr., Arthur L." → "Arthur L. Little Jr.").
    """
    if name.count(",") == 1:
        last, first = (p.strip() for p in name.split(",", 1))
        if last and first:
            return f"{first} {last}"
    elif name.count(",") == 2:
        a, b, c = (p.strip() for p in name.split(","))
        if _NAME_SUFFIX_RE.match(b):  # "Last, Jr., First" → "First Last Jr."
            return f"{c} {a} {b}"
        if _NAME_SUFFIX_RE.match(c):  # "Last, First, Jr." → "First Last Jr."
            return f"{b} {a} {c}"
    return name


def _wp_get_json(url: str, ua: str | None = None):
    try:
        import requests
    except Exception:  # noqa: BLE001
        return None
    from .ucb_common import HEADERS
    if robots_disallowed(url):
        return None
    headers = {**HEADERS, "User-Agent": ua} if ua else HEADERS
    try:
        resp = requests.get(url, headers=headers, timeout=20)
        resp.raise_for_status()
        return resp.json()
    except Exception:  # noqa: BLE001 — degrade to None like fetch_soup
        return None


def _wp_term_map(base: str, tax: str, ua: str | None = None) -> dict[int, str]:
    """Resolve a WordPress taxonomy's term ids → display names."""
    out: dict[int, str] = {}
    for pg in range(1, 6):
        url = f"{base}/wp-json/wp/v2/{tax}?per_page=100&page={pg}"
        # ua only when configured — tests stub _wp_get_json single-arg.
        data = _wp_get_json(url, ua=ua) if ua else _wp_get_json(url)
        if not isinstance(data, list) or not data:
            break
        for term in data:
            if isinstance(term, dict) and "id" in term:
                out[term["id"]] = _wp_text(term.get("name", ""))
        if len(data) < 100:
            break
    return out


def _fetch_digitalmeasures_profile(url: str, dm: dict) -> tuple[str, str]:
    """Research-expertise text from a Digital Measures (Activity Insight) report.

    Many business schools (UT McCombs) render faculty profiles client-side from a
    public Digital Measures JSON report keyed by a campus username carried in the
    listing link (``?username=<u>``). We pull the report, find the configured
    heading ("Research Expertise"), and return both its values and the report's
    personal-details identity block. The caller must match that identity before
    accepting research text or advancing profile verification.
    """
    m = re.search(r"[?&]username=([A-Za-z0-9._-]+)", url)
    if not m:
        return ("", "")
    api = (f"https://profiles.digitalmeasures.com/clients/{dm['client']}"
           f"?reportId={dm['report']}&identifierKey=username"
           f"&identifierValue={m.group(1)}")
    try:

        from .ucb_common import HEADERS
        data = _ask("get", api, headers=HEADERS, timeout=20).json()
    except Exception:  # noqa: BLE001
        return ("", "")
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return ("", "")
    identity = ""
    identity_id = dm.get("identity_id", "personalDetails1")
    for item in items:
        if not isinstance(item, dict) or item.get("id") != identity_id:
            continue
        block = item.get("data")
        records = block.get("records") if isinstance(block, dict) else None
        if isinstance(records, list) and records and isinstance(records[0], dict):
            # The live McCombs report puts the primary person's name at the
            # start of the first personalDetails record, before the first <br>.
            # Do not concatenate later records or role/institution prose: a
            # wrong person's page can mention the expected name elsewhere.
            raw_identity = records[0].get("value", "")
            first_line = re.split(
                r"<br\s*/?>|[\r\n]+",
                raw_identity if isinstance(raw_identity, str) else "",
                maxsplit=1,
                flags=re.IGNORECASE,
            )[0]
            identity = re.sub(
                r"\s+",
                " ",
                html.unescape(_HTML_TAG_RE.sub(" ", first_line)),
            ).strip()
            identity = re.split(
                r"\s*[|—–]\s*|,\s*(?=(?:professor|assistant|associate|"
                r"lecturer|university|school|department)\b)",
                identity,
                maxsplit=1,
                flags=re.IGNORECASE,
            )[0].strip()
        break
    heading = dm.get("heading", "Research Expertise")
    research = ""
    for i, it in enumerate(items):
        head = it.get("heading") if isinstance(it, dict) else None
        hv = head.get("value") if isinstance(head, dict) else head
        if not (hv and heading in str(hv)):
            continue
        for j in range(i, min(i + 3, len(items))):
            blk = items[j].get("data") if isinstance(items[j], dict) else None
            recs = blk.get("records") if isinstance(blk, dict) else None
            if recs:
                vals = [_HTML_TAG_RE.sub("", r.get("value", ""))
                        for r in recs if isinstance(r, dict)]
                research = "; ".join(
                    v.strip() for v in vals if v and v.strip()
                )
        break
    return (research, identity)


def _fetch_digitalmeasures(url: str, dm: dict) -> str:
    """Compatibility wrapper returning only verified-later research text."""

    research, _identity = _fetch_digitalmeasures_profile(url, dm)
    return research


def _digitalmeasures_identity_matches(
    expected_name: str | None,
    identity_text: str,
) -> bool:
    expected = [
        token
        for token in re.findall(r"[a-z]+", (expected_name or "").lower())
        if len(token) > 1 and token not in _CREDENTIAL_TOKENS
    ]
    observed_ordered = [
        token
        for token in re.findall(r"[a-z]+", identity_text.lower())
        if len(token) > 1 and token not in _CREDENTIAL_TOKENS
    ]
    if len(expected) < 2 or not 2 <= len(observed_ordered) <= 4:
        return False
    return (
        expected[0] == observed_ordered[0]
        and expected[-1] == observed_ordered[-1]
    ) or (
        expected[0] == observed_ordered[-1]
        and expected[-1] == observed_ordered[0]
    )


# One school run's profile results, keyed by page, person and config, so a
# professor listed by several departments has their profile fetched once
# (Barnard lists some under three). Set only for the length of a
# fetch_and_normalize call; a module global for the reason _ACTIVE_COVERAGE is.
_PROFILE_MEMO: dict | None = None


def _apply_profile_enrich(people: list[dict], enr: dict | None) -> list[dict]:
    """Per-profile enrichment pass (gated): follow each faculty's own profile
    page to recover research areas / email / rank the directory listing omits.

    Only records still missing the wanted fields are fetched, so a listing that
    already carries them costs nothing extra. The monthly pass (a block without
    ``always`` that reads no title) also skips a person whose run-start row
    holds a capture of the page that is not marked failed and every field the
    block reads there, email and research (``run_start_profiles``): the merge
    keeps those. It keeps no title read off the page. ``always: True``
    bypasses the OFE_ENRICH_PROFILES env gate — for directories whose LISTING
    has no title/email at all (bare link-lists), the profile pass isn't
    optional depth, it's where the record's core fields live. ``url_template``
    builds the fetch URL from the person's email local-part instead of the
    stored url (roster APIs whose per-person endpoint is keyed by username,
    e.g. UCSD Physics ``/api/profile/<user>/<dept>``). ``ladder_recheck``
    re-gates on rank AFTER titles exist (the listing-time gate saw only the
    "Professor" default). ``render: True`` fetches each profile through the
    headless browser instead of a plain GET, for profile pages that need
    JavaScript. A profile whose host refuses the plain request is not read
    (Princeton dept subdomains, umich, where the key was set for the wall).
    ``profile_url_re`` refuses any target the pattern does not match, for
    rosters that link to professors' own websites rather than to the
    university's profile pages. ``rank_from_card: N`` (beside ``title_selector``
    and ``ladder_recheck``) is for a host that allows few requests: a profile
    is read for rank only where the card cannot settle it. A card whose own
    title passes the gate keeps that title, and its profile is read for the
    address and interests alone, at most once (never while the run-start
    corpus holds a capture of the page); a pass stops asking for these once N
    have loaded or N have failed to. A card whose title carries a word the gate
    drops is not read. A card with no rank on it is read; under
    ``known_only`` (a directory that lists staff and students too) only when
    the corpus holds the person's id (``_stored``, set by
    ``_scrape_directory``), so an office holder not yet stored is added only
    once a card states their rank.
    """
    if not enr or not (_PROFILE_ENRICH or enr.get("always")):
        return people
    import time
    throttle = enr.get("throttle", 0.0)
    tpl = enr.get("url_template")
    url_re = enr.get("profile_url_re")
    unread: set[int] = set()
    card_rank = enr.get("ladder_recheck") if enr.get("rank_from_card") else None
    settled: set[int] = set()
    catch_up = misses = 0
    if card_rank:
        settled = {id(p) for p in people if _passes_ladder(p.get("title") or "", card_rank)}
    # The reads that decide rank come first.
    for p in sorted(people, key=lambda p: id(p) in settled):
        if _source_budget_spent():
            # The un-enriched tail still ships as listing-level records; the
            # merge's richer-guard keeps previously committed profile fields.
            break
        if enr.get("listing_title_re") and not re.fullmatch(enr["listing_title_re"], p.get("title") or "", re.I):
            continue
        target = p.get("url") or ""
        if tpl:
            local = (p.get("email") or "").split("@")[0]
            if not local:
                continue
            target = tpl.format(email_local=local)
        if not target:
            continue
        if url_re and not re.match(url_re, target):
            # Not every "profile link" is a profile. 18 of 65 links in UConn
            # CSE's roster point at the professor's OWN site (derekaguiar.com,
            # a github.io page), and the identity gate cannot catch that — a
            # person's homepage obviously carries their name. Whatever such a
            # page says is that person's self-description on their own domain,
            # not the university's roster, and its markup is arbitrary. Scoping
            # the fetch is the only guard that holds.
            continue
        want_research = not p.get("research_areas") and not p.get("keywords")
        want_email = bool(enr.get("email_selector")) and not p.get("email")
        want_title = bool(enr.get("title_selector"))
        if not (want_research or want_email or want_title):
            continue
        # Only the monthly pass skips: an ``always`` block's page is where its
        # rows' core fields live, and the merge keeps no title read off a page
        # (one from title_selector, or from position_re with use_position_title).
        reads = {"email"} if want_email else set()
        if want_research and any(enr.get(k) for k in _PROFILE_RESEARCH_KEYS):
            reads.add("research")
        reads_title = want_title or bool(enr.get("use_position_title") and enr.get("position_re"))
        held = _RUN_START_PROFILES.get((_url(target), _identity(_clean_name(p.get("name")))))
        # Explicit personal research fields can change or disappear. Re-read
        # their source on its scheduled profile pass even when a value is held.
        checks_stated_research = bool(enr.get("stated_research_items_selector") and want_research)
        if not (enr.get("always") or reads_title or checks_stated_research) and held is not None and reads <= held:
            continue
        if id(p) in settled:
            if held is not None or enr["rank_from_card"] <= max(catch_up, misses):
                continue
        elif card_rank and (not p.get("_stored", True)
                            or (card_rank.get("drop") and re.search(card_rank["drop"], p.get("title") or "", re.I))):
            continue
        memo_key = (target, p.get("name"), repr(sorted(enr.items())))
        enrichment = _PROFILE_MEMO.get(memo_key) if _PROFILE_MEMO is not None else None
        requested = enrichment is None
        if requested:
            enrichment = _enrich_profile(
                target,
                enr,
                expected_name=p.get("name"),
            )
            if _PROFILE_MEMO is not None:
                _PROFILE_MEMO[memo_key] = enrichment
        pos, research, items, email, fetched = enrichment
        if not fetched:
            unread.add(id(p))
        if id(p) in settled:
            catch_up += bool(fetched)
            misses += not fetched
        capture = getattr(enrichment, "contact_instruction_capture", None)
        if isinstance(capture, dict):
            capture = deepcopy(capture)
            capture["record_source_url"] = p.get("url") or target
            p["_contact_instruction_capture"] = capture
            p.pop("_contact_instruction_sources", None)
            if capture.get("status") in {"captured", "empty"}:
                sources = retained_sources(getattr(enrichment, "contact_instruction_sources", []))
                for source in sources:
                    source["record_source_url"] = p.get("url") or target
                p["_contact_instruction_sources"] = sources
        if fetched:
            p["_verification_scope"] = "profile"
            if checks_stated_research:
                p["_checked_research_index"] = target
        if items and want_research:
            p["keywords"] = list(items)
        if research and want_research:
            p["research_areas"] = research
            if checks_stated_research:
                p["_research_areas_source_url"] = target
                p["_research_areas_observed_at"] = datetime.now(UTC).date().isoformat()
            if enr.get("research_selector_label"):
                # Keep only complete list items as chips, including an empty
                # set when every statement is too long for a chip.
                p["_profile_list_keywords"] = True
        if email and enr.get("email_drop") and re.search(enr["email_drop"], email, re.I):
            # A profile whose first mailto is a shared departmental inbox
            # (info@english.upenn.edu) must not become anyone's personal
            # address — one alias on 36 professors would also make the
            # school-wide email dedupe collapse them into one record.
            email = None
        if email and want_email:
            p["email"] = email
            p["_email_source"] = "profile_page"
        if pos and (enr.get("use_position_title") or enr.get("title_selector")) and id(p) not in settled:
            p["title"] = pos
        if throttle and requested:
            time.sleep(throttle)
    lr = enr.get("ladder_recheck")
    if lr:
        kept = []
        for p in people:
            title = p.get("title") or ""
            if _passes_ladder(title, lr):
                kept.append(p)
            elif (_ACTIVE_COVERAGE is not None and id(p) in unread
                  and not (lr.get("drop") and re.search(lr["drop"], title, re.I))):
                # Turned away for want of a rank while the profile that states
                # it did not load: not judged (see ``_unit_observation``). A
                # card whose own title carries a word the gate drops was, as
                # long as the profile's title repeats the card's line.
                _ACTIVE_COVERAGE.setdefault("_unread_profile_names", []).append(p.get("name"))
        people = kept
    return people


class _ProfileEnrichment(tuple):
    """Keep the historical five-item result while carrying verified HTML evidence."""

    def __new__(cls, values, contact_instruction_sources, contact_instruction_capture=None):
        result = super().__new__(cls, values)
        result.contact_instruction_sources = contact_instruction_sources
        result.contact_instruction_capture = contact_instruction_capture
        return result


def _enrich_profile(
    url: str,
    enrich: dict,
    *,
    expected_name: str | None = None,
) -> tuple[str, str, list[str], str | None, bool]:
    """Fetch one profile page; extract (position, research-text, research-items,
    email, fetch_succeeded).

    ``fetch_succeeded`` is provenance for the caller (was the person's own page
    actually reached?), never a gate: a failed fetch extracts nothing extra and
    the record ships with its listing fields exactly as before.

    ``research-items`` is a clean atomic keyword list from a CSS
    ``research_items_selector`` (taxonomy-links markup); ``research-text`` is a
    labelled HTML block to be comma/semicolon-split downstream. A config uses one
    or the other depending on how the site stores research areas.
    ``research_topics_selector`` names a block of topics that stands beside the
    prose: it gives the keywords when the page has no list, and the prose stays
    the text.
    """
    def result(values, capture=None, *, reason="fetch_failed", status="failed"):
        capture = capture or capture_failure(source_url=url, identity_name=expected_name, reason=reason, status=status)
        metadata = capture_metadata(capture)
        return _ProfileEnrichment(values, metadata.get(SOURCE_KEY, []), metadata[CAPTURE_KEY])

    if not url:
        return ("", "", [], None, False)
    dm = enrich.get("digitalmeasures")
    if dm:
        research, identity = _fetch_digitalmeasures_profile(url, dm)
        verified = bool(research) and _digitalmeasures_identity_matches(
            expected_name,
            identity,
        )
        return result(("", research if verified else "", [], None, verified), reason="non_html_source", status="unsupported")
    # The page's capture is kept, so it is parsed within the import reader's
    # limits; a profile past them fails alone, as an unreachable one does.
    if enrich.get("render"):
        # The per-profile fetch goes through the headless browser. It returns
        # None for a profile whose host refuses the plain request (Princeton
        # dept subdomains, umich) and where Playwright/Chromium is absent,
        # degrading exactly like an unreachable fetch_soup. ``render_wait``
        # mirrors the scrape block's knob: "networkidle" for a page whose
        # content lands after the "domcontentloaded" default has fired.
        try:
            soup = _render_soup(url, wait_until=enrich.get("render_wait", "domcontentloaded"), bounded=True)
        except ImportDocumentError as error:
            return result(("", "", [], None, False), reason=error.reason)
    else:
        try:
            from .ucb_common import fetch_soup
        except Exception:  # noqa: BLE001
            return result(("", "", [], None, False))
        _ua = enrich.get("ua")
        # Optional per-profile enrichment fetches one page PER faculty member —
        # thousands across an expanded multi-department school. Fail fast on
        # slow/dead hosts (8s, 1 retry) so a long tail of unreachable profiles
        # can't balloon the pass into hours; a missed email just ships "lite".
        _t = enrich.get("timeout", 8)
        _r = enrich.get("max_retries", 1)
        try:
            soup = (fetch_soup(url, ua=_ua, timeout=_t, max_retries=_r, bounded=True) if _ua
                    else fetch_soup(url, timeout=_t, max_retries=_r, bounded=True))
        except ImportDocumentError as error:
            return result(("", "", [], None, False), reason=error.reason)
    if soup is None:
        return result(("", "", [], None, False))
    if observe_profile := enrich.get("observe_profile"):
        observe_profile(soup, url, expected_name)
    body = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    pos = ""
    if enrich.get("title_selector"):
        # Directories whose LISTING carries no rank at all (a bare link-list,
        # e.g. UCSD Literature/Theatre) keep it on the profile page in a stable
        # element — a CSS selector beats a body-text regex there.
        t_el = soup.select_one(enrich["title_selector"])
        pos = t_el.get_text(" ", strip=True) if t_el else ""
        pos = pos.removeprefix(enrich.get("title_prefix", ""))
    if not pos and enrich.get("position_re"):
        m = re.search(enrich["position_re"], body, re.I)
        pos = m.group(0).strip() if m else ""
    email = None
    if contact_config := enrich.get("bound_contact"):
        from .ucb_common import unique_bound_container_contact

        fields = soup.select(enrich["email_selector"])
        if len(fields) == 1:
            email = unique_bound_container_contact(
                fields[0], contact_config, nested_record_selector=contact_config["nested_record_selector"],
            )
    elif enrich.get("email_selector"):
        e_el = soup.select_one(enrich["email_selector"])
        if e_el is not None:
            email = _email_from_el(e_el)
    items: list[str] = []
    kw = ""
    if stated_items := enrich.get("stated_research_items_selector"):
        # A named profile's explicit multi-value field supplies the complete
        # statement. The keyword cleaner may separately trim chips for display.
        statements = [el.get_text(" ", strip=True) for el in soup.select(stated_items)]
        kw = "; ".join(dict.fromkeys(text for text in statements if text))
        items = _clean_selector_items(soup, stated_items)
    elif enrich.get("research_items_selector"):
        items = _clean_selector_items(soup, enrich["research_items_selector"])
    if not items and enrich.get("research_topics_selector"):
        t_el = soup.select_one(enrich["research_topics_selector"])
        items = _clean_keywords({"research_areas": _block_text(t_el)}) if t_el is not None else []
    if enrich.get("research_selector"):
        # Profiles that keep research areas as a prose block in a stable
        # element (Caltech's div.field__research_summary) — a CSS selector
        # beats a serialized-HTML regex, which nested markup can truncate.
        selector = enrich["research_selector"]
        label = enrich.get("research_selector_label")
        if label:
            r_el = next((el for el in soup.select(selector)
                         if (heading := el.find_previous_sibling()) is not None
                         and heading.get_text(" ", strip=True).rstrip(":").casefold() == label.casefold()), None)
        else:
            r_el = soup.select_one(selector)
        if r_el is not None:
            if label and r_el.name in ("ul", "ol"):
                # Each bullet is a separate source statement, even when an
                # individual sentence is too long to use as a keyword chip.
                text = "; ".join(li.get_text(" ", strip=True) for li in r_el.find_all("li", recursive=False))
                items = _clean_selector_items(r_el, ":scope > li")
            else:
                text = _block_text(r_el)
            kw = re.sub(r"\s+", " ", text).strip()
            # The block often embeds its own heading ("Research Summary
            # Geochemical investigations…") — strip the label, keep the prose.
            kw = re.sub(r"^(?:(?:research\s+(?:summary|interests?|areas?|fields?)"
                        r"|(?:areas?|fields?)\s+of\s+(?:interest|expertise))\b"
                        r"(?!\s+(?:include|are|is|in|range|span)\b)\s*[:;]?|interests?\s*[:;])\s*",
                        "", kw, flags=re.I)
    if not items and not kw and enrich.get("research_label_re"):
        items, kw = _research_by_label(soup, enrich["research_label_re"])
    if not kw and enrich.get("research_html_re"):
        # Sites that keep research areas in a labelled HTML block (e.g. GT's
        # "<strong>Research Areas:</strong> A; B; C</p>") need the markup, not the
        # flattened text, to bound the capture — match on the serialized soup,
        # then strip tags so the raw labelled text lands in research_areas (the
        # derived-keyword path cleans + splits it through the same DQ gate).
        m = re.search(enrich["research_html_re"], str(soup), re.I | re.S)
        if m:
            kw = _research_html_text(m.group(1)).rstrip(".").strip()
    if not kw and enrich.get("research_re"):
        m = re.search(enrich["research_re"], body, re.I)
        if m:
            kw = m.group(1).strip()
    if not items and not kw and enrich.get("cap_keywords"):
        # Stanford's on-site dept profiles are prose, but each links to a central
        # CAP profile (profiles.stanford.edu/<id>) whose open JSON API exposes a
        # clean curated ``keywords`` field. Two-hop: page → CAP id → CAP JSON. Use
        # ``keywords`` only (researchInterestTopics/publicationTags are empty or
        # MeSH-noisy). Values are comma/newline-delimited → fold to the ;/,
        # separators _clean_keywords splits on.
        idm = re.search(r"profiles\.stanford\.edu/(\d+)", str(soup))
        if idm:
            cap = _wp_get_json(
                f"https://profiles.stanford.edu/proxy/api/cap/profiles/{idm.group(1)}")
            data = cap.get("data") if isinstance(cap, dict) else None
            vals = data.get("keywords") if isinstance(data, dict) else None
            if isinstance(vals, list):
                raw = "; ".join(v for v in vals if isinstance(v, str) and v.strip())
                kw = re.sub(r"[\r\n]+", "; ", raw).strip()
    # A parseable HTTP-200 response is not automatically a professor profile:
    # WAFs and bot challenges commonly return HTML with status 200. Require the
    # expected person's name in a profile-specific heading/title before
    # advancing verification_scope/last_verified or accepting extracted fields.
    try:
        from .ucb_common import (
            profile_page_is_denial,
            profile_page_matches_person,
        )
    except Exception:  # noqa: BLE001
        denial_page = False
        identity_verified = False
    else:
        denial_page = profile_page_is_denial(soup)
        identity_verified = profile_page_matches_person(
            soup,
            expected_name,
            identity_selectors=enrich.get("identity_selector"),
        )
    profile_verified = not denial_page and identity_verified
    if not profile_verified:
        # Identity failure invalidates the extracted fields too. Otherwise a
        # support address or generic page heading from a login/WAF response can
        # contaminate the professor record even if it no longer advances TTL.
        return result(("", "", [], None, False), reason="access_page" if denial_page else "identity_mismatch")
    observed = getattr(soup, "_ofe_fetch_metadata", None)
    if not isinstance(observed, dict):
        observed = {"requested_url": getattr(soup, "_ofe_requested_url", None),
                    "final_url": getattr(soup, "_ofe_final_url", None),
                    "checked_at": getattr(soup, "_ofe_observed_at", None)}
    if observed.get("requested_url") != url or not observed.get("checked_at") or not _url(observed.get("final_url")):
        return result((pos, kw, items, email, profile_verified), reason="fetch_metadata_missing")
    if not same_source_page(url, observed["final_url"]):
        return result((pos, kw, items, email, profile_verified), reason="redirect_mismatch")
    capture = capture_from_html(soup, source_url=observed["final_url"], requested_source_url=url,
                                record_source_url=url, identity_name=expected_name, checked_at=observed["checked_at"])
    return result((pos, kw, items, email, profile_verified), capture)


def capture_profile_condition_response(response, *, requested_url: str,
                                       record_source_url: str, expected_name: str) -> dict:
    """Parse one bounded, fetched response without research/email side effects.

    The condition refresher's safe transport owns request budgets and redirects.
    This pure adapter requires that actual page, fetch time and professor name
    remain bound before it can retain any condition source.
    """
    from .ucb_common import profile_page_is_denial

    final = getattr(response, "url", None)
    observed = getattr(response, "_ofe_checked_at", None)
    binding = dict(source_url=final if _url(final) else requested_url,
                   requested_source_url=requested_url, record_source_url=record_source_url,
                   identity_name=expected_name)
    try:
        stamp = datetime.fromisoformat(observed.replace("Z", "+00:00"))
        valid_stamp = stamp.tzinfo is not None and stamp <= datetime.now(UTC)
    except (AttributeError, TypeError, ValueError):
        valid_stamp = False
    if not _url(final) or not valid_stamp:
        return capture_failure(**binding, reason="fetch_metadata_missing")
    binding["checked_at"] = observed
    if not same_source_page(requested_url, final):
        return capture_failure(**binding, reason="redirect_mismatch")
    try:
        soup = parse_import_html(response.content)
        if profile_page_is_denial(soup):
            return capture_failure(**binding, reason="access_page")
        if not profile_page_matches_person(soup, expected_name):
            return capture_failure(**binding, reason="identity_mismatch")
        return capture_from_html(soup, **binding)
    except ImportDocumentError as error:
        return capture_failure(**binding, reason=error.reason)
    except Exception:  # noqa: BLE001
        return capture_failure(**binding, reason="parse_failed")


def _fetch_wp_api(dept: dict) -> list[dict]:
    """Best-effort WordPress-REST faculty fetch (opt-in via dept ``api`` block).

    Lazy-imports requests; any failure degrades to ``[]`` so deep mode never
    breaks the curated layer. Filters to faculty via ``category_include``,
    derives keywords from taxonomies, and (optionally) enriches per profile.
    """
    cfg = dept.get("api")
    if not cfg or cfg.get("type") != "wp":
        return []
    base = cfg["base"].rstrip("/")
    ua = cfg.get("ua")
    kw_taxes = cfg.get("keyword_tax", [])
    term_maps = {t: _wp_term_map(base, t, ua=ua) for t in kw_taxes}
    kw_drop = {k.lower() for k in cfg.get("keyword_drop", [])}
    cat_inc = cfg.get("category_include") or {}
    cat_exc = cfg.get("category_exclude") or {}
    name_flip = cfg.get("name_flip", False)
    default_title = cfg.get("title", "")
    enrich = cfg.get("profile_enrich")
    # Some person post types keep the rank + public email on the WP "meta box"
    # (e.g. UW COM's `person` type: meta_box.job_title / meta_box.email_address)
    # rather than in taxonomies — read them so faculty land titled + emailed.
    meta_title_field = cfg.get("meta_title_field")
    meta_email_field = cfg.get("meta_email_field")
    # A free-text field of the person's interests on the same block (UW's
    # `uw_staff`: research_interests), read as ``research_areas``.
    meta_research_field = cfg.get("meta_research_field")
    # Others keep them on the ACF block instead (UGA Terry's `directory` type:
    # acf.email plus acf.job_titles[0].position.title) — ``acf_fields`` maps
    # {"title"|"email": dotted path} into that nested structure.
    acf_fields = cfg.get("acf_fields") or {}

    records: list[dict] = []
    for pg in range(1, 13):
        if _source_budget_spent():
            break
        page_url = _wp_feed_url(cfg, pg)
        data = _wp_get_json(page_url, ua=ua) if ua else _wp_get_json(page_url)
        if not isinstance(data, list) or not data:
            break
        records.extend(data)
        if len(data) < 100:
            break

    if cfg.get("filter_records"):
        records = cfg["filter_records"](records)

    specs: list[dict] = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        if any(
            not (isinstance(rec.get(tax), list) and any(v in ids for v in rec[tax]))
            for tax, ids in cat_inc.items()
        ):
            continue
        # Exclude wins over include (a person double-tagged Faculty + Emeritus, or
        # Faculty + Affiliate-elsewhere, is dropped) — so the include set can be a
        # broad role union while exclude prunes the non-home-department ranks.
        if any(
            isinstance(rec.get(tax), list) and any(v in ids for v in rec[tax])
            for tax, ids in cat_exc.items()
        ):
            continue
        title_field = rec.get("title")
        name = _wp_text(
            title_field.get("rendered", "") if isinstance(title_field, dict) else title_field
        )
        if cfg.get("name_strip"):
            # Person post titles that append credentials ("Jane Doe, PhD, RN")
            # — strip so pi_name stays a clean person name.
            name = re.sub(cfg["name_strip"], "", name).strip()
        if name_flip:
            name = _flip_name(name)
        if not name:
            continue
        url = rec.get("link", "")
        keywords: list[str] = []
        for tax in kw_taxes:
            tmap = term_maps.get(tax, {})
            for tid in rec.get(tax, []) or []:
                nm = tmap.get(tid, "")
                if nm and nm.lower() not in kw_drop:
                    keywords.append(nm)
        title = default_title
        email = None
        meta = rec.get("meta_box") if isinstance(rec.get("meta_box"), dict) else {}
        if meta_title_field:
            mt = _wp_text(str(meta.get(meta_title_field, "") or ""))
            if mt:
                title = mt
        if meta_email_field:
            email = (str(meta.get(meta_email_field, "") or "").strip() or None)
        research = ""
        if meta_research_field and isinstance(meta.get(meta_research_field), str):
            # Tags are deleted without leaving a space, so the end of a
            # paragraph, list item or line first becomes a separator: two
            # statements must not come out as one word.
            research = _wp_text(re.sub(r"(?i)</(?:p|li|div)\s*>|<br\s*/?>", "; ",
                                       meta[meta_research_field])).strip("; ")
        if acf_fields.get("title"):
            at = _wp_text(str(_acf_path(rec, acf_fields["title"]) or ""))
            if at:
                title = at
        if acf_fields.get("email") and not email:
            email = (str(_acf_path(rec, acf_fields["email"]) or "").strip() or None)
        if not _passes_ladder(title, cfg.get("ladder_filter")):
            # Same title gate as the scrape path — REST role taxonomies are often
            # too coarse (UGA Terry tags lecturers `faculty` too).
            continue
        fetched = False
        email_from_profile = False
        contact_sources = []
        contact_capture = None
        if enrich:
            enrichment = _enrich_profile(
                url,
                enrich,
                expected_name=name,
            )
            pos, extra_kw, extra_items, extra_email, fetched = enrichment
            contact_capture = getattr(enrichment, "contact_instruction_capture", None)
            if isinstance(contact_capture, dict) and contact_capture.get("status") in {"captured", "empty"}:
                contact_sources = retained_sources(getattr(enrichment, "contact_instruction_sources", []))
            if pos:
                title = pos
            if enrich.get("require_professor") and pos and not re.search(r"profess", pos, re.I):
                continue
            if extra_items:
                keywords = extra_items + keywords
            elif extra_kw:
                keywords.insert(0, extra_kw)
            if extra_email and not email:
                email = extra_email
                email_from_profile = True
        spec = faculty(name, title=title, url=url, email=email, research_areas=research,
                       keywords=list(dict.fromkeys(keywords)))
        # A supplementary address is not an identity key. Keep it on
        # the source spec only until the whole school has been read.
        if backfill := cfg.get("email_backfill"):
            raw = meta.get(backfill["field"])
            if isinstance(raw, str) and raw.strip():
                spec["_wp_email_candidate"] = raw.strip().lower()
        if fetched:
            spec["_verification_scope"] = "profile"
        if isinstance(contact_capture, dict):
            spec["_contact_instruction_capture"] = deepcopy(contact_capture)
            if contact_capture.get("status") in {"captured", "empty"}:
                spec["_contact_instruction_sources"] = contact_sources
        if email_from_profile:
            spec["_email_source"] = "profile_page"
        specs.append(spec)
    return specs


# ---------------------------------------------------------------------------
# UCLA Samueli (seas-people) AJAX source (deep mode, lazy HTTP deps)
# ---------------------------------------------------------------------------
#
# UCLA's engineering school (Samueli) serves all seven departments' directories
# from one ``admin-ajax.php`` endpoint (the ``seas-people`` plugin), returning
# role-grouped HTML. The role grouping is the accuracy win: ladder faculty land
# in ``core / chair / vice-chair / ieo / in-residence`` containers, cleanly
# separated from ``emeriti / lecturer / adjunct / affiliate / joint``. A dept
# opts in with an ``ajax`` block:
#
#     "ajax": {
#       "type": "seas",
#       "department": "cs",                  # be|cbe|cee|cs|ece|mae|mse
#       "research_enrich": True,             # per-profile RESEARCH AND INTERESTS
#     }
#
# Per-profile enrich reads the "RESEARCH AND INTERESTS" toggle (clean one-line
# keyword phrases for most profs; prose lines are dropped) so CS/ECE/MAE faculty
# land keyworded, at UIUC parity.

_SEAS_ENDPOINT = "https://samueli.ucla.edu/wp-admin/admin-ajax.php"
_SEAS_ALL_ROLES = (
    "chair", "vice-chair", "ieo", "core", "in-residence",
    "joint", "affiliate", "adjunct", "emeriti", "lecturer",
)
_SEAS_LADDER_ROLES = frozenset({"chair", "vice-chair", "ieo", "core", "in-residence"})


def _seas_research_kw(soup) -> list[str]:
    """Extract clean research keywords from a Samueli profile's toggle.

    Each keyword is its own line; a prose paragraph (a sentence, not a topic) is
    dropped so only matchable topical phrases survive.
    """
    for toggle in soup.select(".et_pb_toggle"):
        head = toggle.select_one(".et_pb_toggle_title")
        if not head or "RESEARCH AND INTEREST" not in head.get_text(strip=True).upper():
            continue
        content = toggle.select_one(".et_pb_toggle_content")
        if not content:
            return []
        try:
            from .uiuc_faculty import _is_junk_keyword
        except Exception:  # noqa: BLE001
            def _is_junk_keyword(_k):  # pragma: no cover
                return False
        items: list[str] = []
        for el in content.find_all(["p", "li"]):
            for chunk in el.get_text("\n", strip=True).split("\n"):
                c = chunk.strip(" ,;")
                # Keep tidy topical phrases; drop prose sentences and any item the
                # DQ junk filter would reject (a leaked news/symposium title, a
                # "Using …" sentence fragment) so seas keywords clear the gate.
                # (Deliberately newline-only: many ECE/MAE/MSE toggles are prose,
                # and comma-splitting them shatters sentences into fragments —
                # better broad than fragments; those go to the LLM-prose pass.)
                if c and len(c.split()) <= 7 and c not in items and not _is_junk_keyword(c):
                    items.append(c)
        return items[:8]
    return []


def _fetch_seas_ajax(dept: dict) -> list[dict]:
    """Best-effort UCLA Samueli faculty fetch (opt-in via dept ``ajax`` block).

    Lazy-imports requests; degrades to ``[]`` on any failure. Keeps only ladder
    role containers; enriches research keywords per profile when requested.
    """
    cfg = dept.get("ajax")
    if not cfg or cfg.get("type") != "seas":
        return []
    try:

        from .ucb_common import HEADERS, fetch_soup
    except Exception:  # noqa: BLE001
        return []
    from bs4 import BeautifulSoup

    code = cfg["department"]
    category = ",".join(f"{role}-{code}" for role in _SEAS_ALL_ROLES)
    headers = {**HEADERS, "X-Requested-With": "XMLHttpRequest",
               "Referer": "https://samueli.ucla.edu/search-faculty/"}
    try:
        resp = _ask("post",
            _SEAS_ENDPOINT,
            headers=headers,
            data={"action": "load_seas_search_results", "category": category,
                  "search_key": "", "department": code},
            timeout=30,
        )
        resp.raise_for_status()
    except Exception:  # noqa: BLE001
        return []
    soup = BeautifulSoup(resp.text, "html.parser")
    enrich = cfg.get("research_enrich")

    specs: list[dict] = []
    seen_urls: set[str] = set()
    for container in soup.select(".seas-people-container"):
        classes = [c for c in container.get("class", []) if c != "seas-people-container"]
        role = classes[0].rsplit("-", 1)[0] if classes else ""
        if role not in _SEAS_LADDER_ROLES:
            continue
        for card in container.select(".card"):
            a = card.select_one(".people-title a")
            if not a:
                continue
            name = a.get_text(strip=True)
            url = a.get("href", "")
            if not _is_person_name(name) or (url and url in seen_urls):
                continue
            if url:
                seen_urls.add(url)
            ti = card.select_one(".card_description p i")
            title = ti.get_text(strip=True) if ti else ""
            mail = card.select_one("a.mailto-link, a[href^='mailto:']")
            email = None
            if mail and mail.has_attr("href"):
                email = mail["href"].replace("mailto:", "").split("?")[0].strip() or None
            keywords: list[str] = []
            if enrich and url:
                psoup = fetch_soup(url)
                if psoup is not None:
                    keywords = _seas_research_kw(psoup)
            specs.append(
                faculty(name, title=title, url=url, email=email, keywords=keywords)
            )
    return specs


_FUTUREVU_PATH = ("/wp-content/themes/anchordown-futurevu/library/remote/"
                  "peoplemanager-directory-remote-webcomm.php")


def _fetch_futurevu_ajax(dept: dict) -> list[dict]:
    """Vanderbilt FutureVU "People Directory" fetch (opt-in via dept ``ajax``
    block with ``type: "futurevu"``).

    The shared anchordown-futurevu widget client-side GETs a same-origin JSON
    endpoint returning ``{"data": [{full_name, titles, email, slug, ...}]}``.
    ``titles`` is HTML (``<br/>``-joined multi-line + entities); we decode it,
    take the first non-empty line as the rank, and ladder-filter on the whole
    thing. Degrades to ``[]`` on any failure so deep mode never breaks.
    """
    import html as _html

    cfg = dept.get("ajax")
    if not cfg or cfg.get("type") != "futurevu":
        return []
    try:

        from .ucb_common import HEADERS
    except Exception:  # noqa: BLE001
        return []
    host = cfg["host"].rstrip("/")
    params = {
        "option": "choose-department", "school": cfg["school"],
        "department": cfg.get("department", "all"), "group": cfg.get("group", "all"),
        "affiliated": cfg.get("affiliated", "primary"),
        "neighborhood": "none", "showdept": "true",
    }
    headers = {**HEADERS, "X-Requested-With": "XMLHttpRequest",
               "Referer": f"https://{host}/people/"}
    try:
        resp = _ask("get", f"https://{host}{_FUTUREVU_PATH}", headers=headers,
                            params=params, timeout=30)
        resp.raise_for_status()
        data = resp.json()
    except Exception:  # noqa: BLE001
        return []
    records = data.get("data", []) if isinstance(data, dict) else data
    if not isinstance(records, list):
        return []

    lf = cfg.get("ladder_filter") or {}
    req_re = re.compile(lf["require"], re.I) if lf.get("require") else None
    drop_re = re.compile(lf["drop"], re.I) if lf.get("drop") else None
    profile_base = cfg.get("profile_base", f"https://{host}/bio/")

    def _clean_titles(raw: str) -> str:
        txt = _html.unescape(re.sub(r"<br\s*/?>", "\n", raw or ""))
        lines = [ln.strip() for ln in re.split(r"[\n\r]+", txt) if ln.strip()]
        return lines[0] if lines else ""

    specs: list[dict] = []
    seen: set[str] = set()
    for rec in records:
        if not isinstance(rec, dict):
            continue
        name = (rec.get("full_name")
                or f"{rec.get('first_name', '')} {rec.get('last_name', '')}").strip()
        if not name or not _is_person_name(name):
            continue
        raw_titles = f"{rec.get('titles', '')} {rec.get('other_titles', '')}"
        if req_re and not req_re.search(raw_titles):
            continue
        if drop_re and drop_re.search(raw_titles):
            continue
        slug = (rec.get("slug") or "").strip()
        if slug and slug in seen:
            continue
        if slug:
            seen.add(slug)
        email = (rec.get("email") or "").strip() or None
        url = f"{profile_base}{slug}" if slug else ""
        specs.append(faculty(name, title=_clean_titles(rec.get("titles", "")) or "",
                             url=url, email=email))
    return specs


def _fetch_worx_ajax(dept: dict) -> list[dict]:
    """Yale SEAS "Worx" faculty-directory fetch (opt-in via dept ``ajax`` block
    with ``type: "worx"``).

    seas.yale.edu (concrete5, Worx theme) renders its faculty directory with a
    Vue block that POSTs form data to a ``load_faculty`` endpoint and paints the
    returned JSON — ``{"pages": {"letters": {"A": [{name, title, fullTitle,
    url}, ...], ...}}}``. Hitting the endpoint directly (department term id from
    the page's inline ``departmentsList``) is exact and complete, and one
    endpoint serves every SEAS department. Degrades to ``[]`` on any failure so
    deep mode never breaks the curated layer.
    """
    cfg = dept.get("ajax")
    if not cfg or cfg.get("type") != "worx":
        return []
    try:

        from .ucb_common import HEADERS
    except Exception:  # noqa: BLE001
        return []
    endpoint = cfg["endpoint"]
    try:
        resp = _ask("post",
            endpoint,
            data={"action": endpoint, "template": "full", "maxpages": "0",
                  "department": str(cfg.get("department", "")), "query": ""},
            headers={**HEADERS, "X-Requested-With": "XMLHttpRequest",
                     "Referer": cfg.get("referer", endpoint)},
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception:  # noqa: BLE001
        return []
    pages = data.get("pages") if isinstance(data, dict) else None
    if not isinstance(pages, dict):
        return []
    letters = pages.get("letters")
    groups = letters.values() if isinstance(letters, dict) else [pages.get("fullPages") or []]

    lf = cfg.get("ladder_filter") or {}
    req_re = re.compile(lf["require"], re.I) if lf.get("require") else None
    drop_re = re.compile(lf["drop"], re.I) if lf.get("drop") else None

    specs: list[dict] = []
    seen: set[str] = set()
    for group in groups:
        if not isinstance(group, list):
            continue
        for rec in group:
            if not isinstance(rec, dict):
                continue
            name = (rec.get("name") or "").strip()
            if not name or not _is_person_name(name):
                continue
            title = (rec.get("fullTitle") or rec.get("title") or "").strip() or ""
            if req_re and not req_re.search(title):
                continue
            if drop_re and drop_re.search(title):
                continue
            url = (rec.get("url") or "").strip()
            key = url.lower() or name.lower()
            if key in seen:
                continue
            seen.add(key)
            specs.append(faculty(name, title=title, url=url))
    return specs


# ---------------------------------------------------------------------------
# Algolia directory source (deep mode, lazy HTTP deps)
# ---------------------------------------------------------------------------
#
# Some directories are JS clients over a public Algolia search index (e.g. UT
# Austin's College of Natural Sciences ``directory_LIVE``). Hitting the index
# directly is exact and complete. A department opts in with an ``algolia`` block:
#
#     "algolia": {
#       "app_id": "R1M3WN6NBD",
#       "api_key": "<public search key>",
#       "index": "directory_LIVE",
#       "filters": 'department:"Physics" AND position_type:"1-Tenure-Track/Tenured Faculty"',
#       "drop_title_re": r"emerit",            # position_type keeps emeriti tagged TT
#     }

def _fetch_algolia(dept: dict) -> list[dict]:
    """Best-effort faculty fetch from a public Algolia index (opt-in via block)."""
    cfg = dept.get("algolia")
    if not cfg:
        return []
    url = f"https://{cfg['app_id'].lower()}-dsn.algolia.net/1/indexes/{cfg['index']}/query"
    headers = {
        "X-Algolia-Application-Id": cfg["app_id"],
        "X-Algolia-API-Key": cfg["api_key"],
        "Content-Type": "application/json",
    }
    try:
        resp = _ask("post",
            url, headers=headers,
            json={"query": "", "hitsPerPage": cfg.get("hits", 1000),
                  "filters": cfg.get("filters", "")},
            timeout=25,
        )
        resp.raise_for_status()
        hits = resp.json().get("hits", [])
    except Exception:  # noqa: BLE001
        return []
    drop_re = cfg.get("drop_title_re")
    specs: list[dict] = []
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        name = " ".join(
            str(hit.get(f, "")).strip()
            for f in cfg.get("name_fields", ["name_first", "name_last"])
        ).strip()
        if not _is_person_name(name):
            continue
        title = str(hit.get(cfg.get("title_field", "titles_general"), "") or "")
        if drop_re and re.search(drop_re, title, re.I):
            continue
        research_raw = hit.get(cfg.get("research_field", "areas_of_research"), "")
        research = ", ".join(research_raw) if isinstance(research_raw, list) else str(research_raw or "")
        email = (hit.get(cfg.get("email_field", "email")) or "").strip() or None
        url_v = (hit.get(cfg.get("url_field", "profile_link")) or "").strip()
        specs.append(faculty(name, title=title, url=url_v, email=email, research_areas=research))
    return specs


# ---------------------------------------------------------------------------
# UT Austin College of Liberal Arts JSON:API source (deep mode, lazy HTTP deps)
# ---------------------------------------------------------------------------
#
# Every Liberal Arts department's public faculty page is a Vue single-page app
# (a static scrape lands zero people) backed by one shared JSON:API at
# ``webeditor.la.utexas.edu/api/v2/persons``. A department opts in with a
# ``cola`` block; we query the persons endpoint filtered to the division (and an
# optional core-faculty ``categoryitem_id`` for interdisciplinary programs whose
# bare roster is mostly cross-listed affiliates), ladder-filter on the display
# title, and build a profile URL from the person's EID.
#
#     "cola": {
#         "base": "https://webeditor.la.utexas.edu/api/v2",
#         "division": "philosophy",
#         "role_name": "faculty",                     # optional, default "faculty"
#         "profile_base": "https://liberalarts.utexas.edu/philosophy/faculty",
#         "ladder_filter": {"require": "profess", "drop": "emerit|lecturer|..."},
#         "categoryitem_id": 2015,                    # optional core-faculty filter
#     }
def _fetch_cola(dept: dict) -> list[dict]:
    """Best-effort faculty fetch from the UT Liberal Arts JSON:API (opt-in)."""
    cfg = dept.get("cola")
    if not cfg:
        return []
    from .ucb_common import HEADERS
    base = cfg["base"].rstrip("/")
    params = {"filter[division]": cfg["division"],
              "filter[role_name]": cfg.get("role_name", "faculty")}
    if cfg.get("categoryitem_id"):
        params["filter[categoryitem]"] = cfg["categoryitem_id"]
    try:
        resp = _ask("get", f"{base}/persons", params=params,
                            headers=HEADERS, timeout=25)
        resp.raise_for_status()
        data = resp.json().get("data", [])
    except Exception:  # noqa: BLE001
        return []
    lf = cfg.get("ladder_filter") or {}
    require_re, drop_re = lf.get("require"), lf.get("drop")
    profile_base = (cfg.get("profile_base") or "").rstrip("/")
    specs: list[dict] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        attrs = item.get("attributes") or {}
        name = f"{(attrs.get('first') or '').strip()} {(attrs.get('last') or '').strip()}".strip()
        if not _is_person_name(name):
            continue
        title = (attrs.get("display_title") or "").strip() or ""
        if require_re and not re.search(require_re, title, re.I):
            continue
        if drop_re and re.search(drop_re, title, re.I):
            continue
        eid = (attrs.get("eid") or "").strip()
        url_v = f"{profile_base}/{eid}" if (profile_base and eid) else ""
        email = (attrs.get("email") or "").strip() or None
        research = (attrs.get("interests") or "").strip()
        specs.append(faculty(name, title=title, url=url_v, email=email, research_areas=research))
    return specs


# ---------------------------------------------------------------------------
# Generic JSON directory source (deep mode, lazy HTTP deps)
# ---------------------------------------------------------------------------
#
# Some directories ship the whole roster as one authoritative JSON file (a
# static-site export or a headless CMS feed). A department opts in with a
# ``json_dir`` block: fetch the array, keep records whose ``filter_field`` (a
# string or list) contains ``filter_value`` (the department's area) and whose
# optional ``status_field`` carries ``status_value`` (drops PhD students/staff),
# ladder-filter on the title, and map name/title/email/link by field name.
#
#     "json_dir": {
#         "url": "https://www.scheller.gatech.edu/directory/index.json",
#         "name_fields": ["firstName", "lastName"],   # joined + whitespace-collapsed
#         "filter_field": "academic", "filter_value": "Finance",
#         "status_field": "status", "status_value": "Faculty",  # optional
#         "ladder_filter": {"drop": "emerit|lecturer|of the practice"},
#     }
#
# ``records_key`` may be a dotted path when the list is nested ("data.results.profiles").
# ``total_key`` (paginated feeds) names where each page states the roster's size
# ("data.count") and ``total_distinct_key`` the row's own key ("slug"); only a
# walk that read exactly that many distinct rows reports roster coverage, so
# only such a unit can retire the people it no longer lists. A feed that
# reorders between page requests can serve one row twice and another never, at
# the same row count. Such a walk also records every row's address, profile
# link and name, whatever the title gate makes of the row, so the retirement
# pass keeps a stored person the directory still lists (see
# ``listed_identities``).
# ``report_page_failures`` records a terminal HTTP or payload failure separately
# from the count-based coverage signal. Existing ledgers retain their reason codes.
# ``id_namespaces`` (paginated feeds) lists the units that read one walk
# together, as UF's Apollo colleges do: each unit keeps the people whose id the
# corpus already holds under it, and a person it holds under none of them goes
# to the first. Ids then hold whatever page the feed puts a person on.
# ``require_title`` keeps a row with no title out (see _json_dir_records).
# Options for a shared cross-department roster feed (UChicago BSD / Chemistry):
#     "headers": {"Referer": "https://microbiology.uchicago.edu/"},  # same-origin gate
#     "filter_field": "department", "filter_index": 0,               # PRIMARY appt only
#     "filter_value": "Microbiology",
#     "research_field": "interests[]",                               # list -> keywords
#     "link_base": "https://chemistry.uchicago.edu",                 # join relative pathAlias
#     # or, when the microsite host isn't resolvable, pull a stable link from a list:
#     "link_list": {"field": "websites", "match_key": "name",
#                   "match_value": "Research Network Profile", "url_key": "url"},
# A page that carries its roster as JSON in an element attribute and is read
# through the browser (Colby's People Directory, an Inertia.js page; not read
# while its host refuses the plain request):
#     "url": "https://www.colby.edu/people/people-directory/",
#     "render": True, "attr_json": {"selector": "#app[data-page]", "attr": "data-page"},
#     "records_key": "props.people",
# The attribute parses whole or not at all, so such a unit reports roster
# coverage like a walk that matched its stated total. The units reading one
# page stand or fall together: they can retire a stored person none of them
# reads from it only when each read at least one faculty row, no row on the
# page was unreadable, and together they read at least 90% as many people as
# they hold active (deactivate_stale_faculty.finalize_unit_ledger). A stored
# person the page still lists under a title the unit's title gates keep is
# kept, whatever department the page gives them. A failed render, or a page
# whose JSON holds no list at ``records_key``, reads as zero rows and retires
# no one.
# ``ascii_apostrophe`` reads a name's typographic apostrophe as a plain one.
# A page a plain request reads, which carries its people in a Next.js flight
# payload (Penn State Smeal's directory): ``"flight_key": "people"`` names the
# list. Its units are weighed together like those of a rendered page.
# On either kind of page a field filter marked ``"rank": True`` is a title
# gate too: Smeal says Emeritus in a status field and leaves the title as it
# was, and a stored person the page lists so is not still listed.
# ``no_title`` (a pattern for the whole title) is what a feed prints for a
# person it states no title for; the person is kept with no rank.
def _dig(record: dict, path: str):
    """Read a field by name, or by dotted path for nested feeds.

    UCSD Biology keeps the rank at ``titleInfo.standardTitle``; a plain key
    (no dot) reads exactly like ``record.get(key)``, so flat configs are
    unaffected. Any missing/non-dict hop resolves to None.
    """
    cur = record
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def _fetch_json_dir(dept: dict, walks: dict | None = None,
                    held: frozenset[str] | None = None) -> list[dict]:
    """Best-effort faculty fetch from an authoritative JSON directory (opt-in).

    Field-name options (``name_fields``, ``title_field``, ``email_field``,
    ``link_field``, ``filter_field``, ``status_field``) accept dotted paths
    into nested objects.

    ``walks`` (one school run's) lets units that page the same ``total_key``
    feed share one walk of it (UF PHHP splits one college tree into three).
    ``held`` is the school's stored ids (``_stored_id_tails``), which split a
    walk between its ``id_namespaces`` units; without it no unit splits.
    """
    cfg = dept.get("json_dir")
    if not cfg:
        return []
    # A committed local JSON file (``file``) instead of a live endpoint: the
    # persistence layer for mega-directories that are too large / bot-walled to
    # re-render every refresh (JHU Bloomberg Public Health, School of Medicine,
    # NU Feinberg). A one-time local harvest writes the file; the refresh loads
    # it instantly with the same field-mapping. Path is repo-root-relative.
    if cfg.get("file"):
        import json as _json
        import os as _os
        here = _os.path.dirname(__file__)
        root = _os.path.abspath(_os.path.join(here, "..", ".."))
        fpath = cfg["file"] if _os.path.isabs(cfg["file"]) else _os.path.join(root, cfg["file"])
        try:
            with open(fpath, encoding="utf-8") as fh:
                recs = _json.load(fh)
        except Exception:  # noqa: BLE001
            logger.warning("faculty_graph: json_dir file unreadable for %s: %s",
                           dept.get("short"), cfg["file"])
            return []
        people = _json_dir_records(dept, cfg, recs)
        for person in people:
            person["_verification_scope"] = "curated"
            person["_harvested_on"] = cfg["harvested_on"]
        return people
    if cfg.get("render") or cfg.get("flight_key"):
        # One read serves every unit that reads the same page, and a failed
        # one is not retried per unit: 34 Colby departments share one page.
        # Its JSON parses whole or not at all, so its rows are the whole roster.
        attr = cfg.get("attr_json") or {}
        key = ("page", cfg["url"], attr.get("selector"), attr.get("attr"),
               cfg.get("records_key"), cfg.get("flight_key"))
        if walks is not None and key in walks:
            recs, failure = walks[key]
        else:
            if cfg.get("render"):
                with observe_fetch_failure() as refusal:
                    recs = _rendered_attr_json(cfg["url"], attr["selector"], attr["attr"], cfg.get("records_key"))
                failure = refusal.get("reason")
            else:
                recs, failure = _flight_json_rows(cfg["url"], cfg["flight_key"])
            if walks is not None:
                walks[key] = (recs, failure)
        if failure and _ACTIVE_COVERAGE is not None:
            _ACTIVE_COVERAGE["_directory_fetch_failure"] = failure
        # The units split the page between them, so a page that lost one
        # unit's people still reads whole to the others: the retirement pass
        # weighs their coverage together (finalize_unit_ledger).
        if _ACTIVE_COVERAGE is not None:
            _ACTIVE_COVERAGE["_shared_roster"] = cfg["url"]
        if recs is None:
            return []
        # A row no one can read could be any unit's, so it counts against each.
        readable = [x for x in recs
                    if isinstance(x, dict) and _is_person_name(_json_name(x, cfg))]
        if len(readable) < len(recs):
            _cover("raw_roster_rows", len(recs) - len(readable))
            _cover("unparsed_rows", len(recs) - len(readable))
        # A stored professor the page still lists under a title the unit's
        # title gates keep is not gone, whatever department the page now gives
        # them; one now listed as Emerita or visiting is.
        tf = cfg.get("title_field", "title")
        titled = {**cfg, "filter_field": None,
                  "field_filters": [ff for ff in cfg.get("field_filters", [])
                                    if ff.get("field") == tf or ff.get("rank")]}
        for spec in _json_dir_records(dept, titled, readable):
            _cover_listed(spec["email"], spec["url"], spec["name"])
        return _json_dir_records(dept, cfg, readable, roster=True)
    try:
        import requests
    except Exception:  # noqa: BLE001
        return []
    from .ucb_common import HEADERS
    # Some feeds gate on a same-origin Referer (UChicago's shared BSD roster
    # endpoint returns empty to a header-less request); merge any per-source
    # headers over the browser-like defaults.
    hdrs = {**HEADERS, **(cfg.get("headers") or {})}
    pag = cfg.get("paginate")
    if pag:
        total_key = cfg.get("total_key")
        # Units that split one stated-total feed between them read one walk of
        # it, so a single run sees the feed in a single order.
        shared = ((cfg["url"], repr(sorted(pag.items())), cfg.get("records_key"),
                   total_key, repr(sorted((cfg.get("headers") or {}).items())))
                  if total_key and walks is not None else None)
        if shared is not None and shared in walks:
            recs_all, stated, failure = walks[shared]
        else:
            recs_all, stated, failure = _walk_json_pages(cfg, pag, hdrs, requests)
            if shared is not None:
                walks[shared] = (recs_all, stated, failure)
        if failure and cfg.get("report_page_failures") and _ACTIVE_COVERAGE is not None:
            _ACTIVE_COVERAGE["_directory_fetch_failure"] = failure
        if total_key:
            _json_roster_unread(dept, stated, len(recs_all),
                                _distinct_rows(recs_all, cfg.get("total_distinct_key")))
        units = {s.lower() for s in cfg.get("id_namespaces") or ()}
        if held is not None and units and not units & {t.rsplit("-", 1)[0] for t in held}:
            # No stored id names a unit of this walk (the work file is missing or
            # holds none of them): every row goes to the first unit, and since a
            # stored person cannot be told from a new one, no unit retires anyone.
            _cover("identity_match_failures", len(recs_all))
            logger.warning("faculty_graph: no stored id names a unit of %s's walk "
                           "(%s); the unit retires nobody this run",
                           dept.get("short"), ", ".join(cfg["id_namespaces"]))
        return _json_dir_records(dept, cfg, recs_all, roster=bool(total_key), held=held)
    try:
        if str(cfg.get("method", "get")).lower() == "post":
            # Some campus HR feeds only answer form POSTs (UCSD's EAH directory
            # returns an empty body to a GET of the same URL).
            resp = _ask("post", cfg["url"], data=cfg.get("data"),
                                 headers=hdrs, timeout=25)
        else:
            resp = _ask("get", cfg["url"], headers=hdrs, timeout=25)
        resp.raise_for_status()
        recs = resp.json()
    except Exception:  # noqa: BLE001
        return []
    return _json_dir_records(dept, cfg, recs)


def _rendered_attr_json(url: str, selector: str, attr: str, records_key: str | None):
    """The rows at ``records_key`` of the JSON in ``attr`` of the first
    ``selector`` element of the rendered page.

    None when the render fails or the page no longer carries those rows as a list.
    """
    import json as _json

    soup = _render_soup(url, expect_selector=selector)
    el = soup.select_one(selector) if soup is not None else None
    try:
        data = _json.loads(el[attr]) if el is not None else None
    except (KeyError, TypeError, ValueError):
        data = None
    rows = _dig(data, records_key) if records_key else data
    if not isinstance(rows, list):
        logger.warning("faculty_graph: %s carries no %s list in %s[%s]",
                       url, records_key or "JSON", selector, attr)
        return None
    return rows


_FLIGHT_CHUNK_RE = re.compile(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)')


def _flight_json_rows(url: str, key: str) -> tuple[list | None, str | None]:
    """The list a Next.js page carries under ``key`` in its flight payload,
    and why the page was not read when it was not.

    Inline scripts push the payload as strings cut anywhere, so they are
    joined before the list is parsed. A field the server left out arrives as
    "$undefined" and is read as None. (None, None) for a page that was read
    and carries no such list, or one of whose pushed strings was not read.
    """
    import json as _json

    from .ucb_common import fetch_soup, observe_fetch_failure

    with observe_fetch_failure() as receipt:
        soup = fetch_soup(url)
    if soup is None:
        return None, receipt.get("reason") or "fetch_failed"
    opening = f'"{key}":['
    try:
        scripts = [script.string or "" for script in soup.find_all("script")]
        chunks = [chunk for text in scripts for chunk in _FLIGHT_CHUNK_RE.findall(text)]
        if len(chunks) != sum(text.count("self.__next_f.push([1,") for text in scripts):
            # A pushed string this reader cannot take apart. Without it the
            # list can still parse whole, short of the people in that string.
            raise ValueError("a pushed string was not read")
        payload = "".join(_json.loads(chunk) for chunk in chunks)
        rows, _ = _json.JSONDecoder().raw_decode(payload, payload.index(opening) + len(opening) - 1)
    except ValueError:
        logger.warning("faculty_graph: %s carries no %s list in its flight payload", url, key)
        return None, None

    def defined(value):
        if isinstance(value, dict):
            return {k: defined(v) for k, v in value.items()}
        if isinstance(value, list):
            return [defined(v) for v in value]
        return None if value == "$undefined" else value

    return defined(rows), None


def _walk_json_pages(cfg: dict, pag: dict, hdrs: dict, requests) -> tuple[list, list, str | None]:
    """Rows, stated totals and any terminal read failure on this directory walk.

    Paginated REST directory (MSU College of Natural Science:
    ``?page=1..pageCount``, 100 records/page). Follow pages until the feed's own
    ``count_key`` (pageCount; a dotted path for a nested count, UF Apollo's
    ``pagination.total_pages``) is reached, a page yields no records, or the
    ``max`` guard trips. Records accumulate across pages.
    """
    param = pag.get("param", "page")
    recs_all: list = []
    total_key = cfg.get("total_key")
    stated: list = []
    failure = None
    for page in range(pag.get("start", 1), pag.get("max", 50) + 1):
        sep = "&" if "?" in cfg["url"] else "?"
        if robots_disallowed(f"{cfg['url']}{sep}{param}={page}"):
            failure = "robots_disallowed"
            break
        try:
            resp = requests.get(f"{cfg['url']}{sep}{param}={page}",
                                headers=hdrs, timeout=25)
            resp.raise_for_status()
            data = resp.json()
        except requests.exceptions.HTTPError as exc:
            failure = f"http_{exc.response.status_code}" if exc.response is not None else "http_error"
            break
        except requests.exceptions.Timeout:
            failure = "timeout"
            break
        except ValueError:
            failure = "invalid_json"
            break
        except requests.exceptions.RequestException:
            failure = "connection_failed"
            break
        except Exception:  # noqa: BLE001 — retain any earlier successful pages
            failure = "directory_read_failed"
            break
        if total_key:
            stated.append(_dig(data, total_key) if isinstance(data, dict) else None)
        rk = cfg.get("records_key")
        if rk and (isinstance(data, dict) or cfg.get("report_page_failures")):
            page_recs = _dig(data, rk) if isinstance(data, dict) else None
        elif isinstance(data, dict):
            page_recs = next((v for v in data.values() if isinstance(v, list)), [])
        else:
            page_recs = data
        if not isinstance(page_recs, list):
            failure = "invalid_roster_rows"
            break
        if not page_recs:
            break
        recs_all.extend(page_recs)
        cnt = pag.get("count_key")
        count = _dig(data, cnt) if cnt and isinstance(data, dict) else None
        if isinstance(count, int) and count > 0 and page >= count:
            break
    return recs_all, stated, failure


def _distinct_rows(recs: list, key: str | None) -> int:
    """How many different rows a walk read, by the row's own ``key``.

    A row read twice counts once and a row without the key not at all, so a
    walk that served one row twice and skipped another falls short of the
    feed's stated total."""
    if not key:
        return 0
    return len({v for x in recs if isinstance(x, dict)
                and isinstance(v := _dig(x, key), str | int)
                and not isinstance(v, bool) and str(v).strip()})


def _json_roster_unread(dept: dict, stated: list, read: int, distinct: int) -> None:
    """Withhold the unit's retirements unless the walk read the whole roster.

    A page that failed to load, a page that came back empty early and a roster
    longer than ``max`` pages all end the walk the way the last page does; the
    total the feed states is what tells them apart. Pages that state different
    totals mean the roster changed mid-walk, so rows may have shifted between
    pages unread. The rows read and the ``distinct`` rows among them must both
    equal the total: a feed that reorders between page requests can repeat one
    row and skip another at the same row count, and a feed that ignores the page
    parameter serves the same rows again.
    """
    total = stated[0] if stated and all(t == stated[0] for t in stated) else None
    if isinstance(total, bool) or not isinstance(total, int):
        unread = 1
    else:
        unread = max(abs(total - read), abs(total - distinct))
    if unread:
        _cover("partial_render_rows", unread)
        logger.warning("faculty_graph: %s feed states %s rows and the walk read %d "
                       "(%d distinct); the unit retires nobody this run",
                       dept.get("short"), stated, read, distinct)


def _json_dir_records(dept: dict, cfg: dict, recs, *, roster: bool = False,
                      held: frozenset[str] | None = None) -> list[dict]:
    """Map a JSON directory payload (from a live endpoint or a committed file)
    into faculty specs, honouring the field-name / filter / title-map options.

    ``roster`` counts every row into the unit's roster coverage; only a live
    walk that matched the feed's stated total passes it (see ``total_key``),
    and a rendered page's attribute JSON, which parses whole or not at all
    (the units reading one such page are weighed together). ``held`` splits
    the rows between ``id_namespaces`` units (see ``_id_namespace``)."""
    def cover(bucket: str) -> None:
        if roster:
            _cover(bucket)

    if isinstance(recs, dict):
        recs = (_dig(recs, cfg["records_key"]) if cfg.get("records_key")
                else next((v for v in recs.values() if isinstance(v, list)), []))
    lf = cfg.get("ladder_filter") or {}
    require_re, drop_re = lf.get("require"), lf.get("drop")
    filt_field, filt_value = cfg.get("filter_field"), cfg.get("filter_value")
    filt_index = cfg.get("filter_index")
    status_field, status_value = cfg.get("status_field"), cfg.get("status_value")
    specs: list[dict] = []
    for x in recs:
        if not isinstance(x, dict):
            cover("raw_roster_rows")
            cover("unparsed_rows")
            continue
        if filt_field is not None:
            fv = _dig(x, filt_field)
            if filt_index is not None:
                # Match at a fixed list position instead of membership — a shared
                # roster feed lists every joint appointment in the record's
                # department array, so keying on department[0] (the PRIMARY
                # appointment) keeps a cross-listed professor in one home dept
                # only, not once per department they touch.
                fv = fv[filt_index] if isinstance(fv, list) and len(fv) > filt_index else None
                if fv != filt_value:
                    continue
            elif filt_value not in (fv if isinstance(fv, list) else [fv]):
                continue
        # Rows another department owns on a shared feed (above) are outside
        # this unit's roster; every row from here on is one of its rows.
        cover("raw_roster_rows")
        name = _json_name(x, cfg)
        if roster and not (cfg.get("render") or cfg.get("flight_key")):
            # (A page read whole lists its rows in _fetch_json_dir.)
            _cover_listed(_dig(x, cfg.get("email_field", "email")),
                          _dig(x, cfg["link_field"]) if cfg.get("link_field") else None,
                          name)
        if status_field is not None:
            sv = _dig(x, status_field)
            if status_value not in (sv if isinstance(sv, list) else [sv]):
                cover("classified_nonfaculty_rows")
                continue
        # Regex gates over arbitrary fields, for feeds that need more than the
        # single equality pair above (e.g. UCSD Math's HR feed: keep ladder
        # job codes AND employee_class "Academic: Faculty", drop Retired).
        if any(
            (ff.get("include") and not re.search(ff["include"], str(_dig(x, ff["field"]) or ""), re.I))
            or (ff.get("exclude") and re.search(ff["exclude"], str(_dig(x, ff["field"]) or ""), re.I))
            for ff in cfg.get("field_filters", [])
        ):
            cover("classified_nonfaculty_rows")
            continue
        if not _is_person_name(name):
            # A row that does not read as a person is loss, not a classification.
            cover("unparsed_rows")
            continue
        if (held is not None and cfg.get("id_namespaces")
                and _id_namespace(cfg["id_namespaces"], dept, name, held) != dept.get("short")):
            # Another unit reading this walk keeps this person.
            cover("classified_nonfaculty_rows")
            continue
        tfl = cfg.get("title_from_list")
        if tfl:
            # The rank lives inside a list of appointment objects, one per
            # organization a person is affiliated with (MSU's
            # ``organizationTitles: [{organizationId, title}, …]``). Pick the
            # entry whose ``match_field`` equals ``match_value`` (the queried
            # department's org id) so a joint appointee lands with THIS dept's
            # rank, not another org's. Falls back to the first entry's value,
            # then the default rank.
            lst = _dig(x, tfl["field"])
            lst = lst if isinstance(lst, list) else []
            title = next((str(e.get(tfl["value_field"], "")) for e in lst
                          if isinstance(e, dict) and e.get(tfl["match_field"]) == tfl["match_value"]), None)
            if not title:
                title = (str(lst[0].get(tfl["value_field"], "")) if lst and isinstance(lst[0], dict)
                         else "") or ""
        else:
            title = _dig(x, cfg.get("title_field", "title")) or ""
        # WordPress renders post fields as {"rendered": "..."}, and a person
        # CPT's post title is the person's NAME, not an academic rank. Without
        # an explicit title_field the bare dict used to str() straight into
        # user-facing prose ("Research opportunity with {'rendered': 'Taylor,
        # Brian'} Brian Taylor..."), so unwrap it only when the config actually
        # asked for that field and otherwise fall back to the default rank.
        if isinstance(title, dict):
            title = title.get("rendered", "") if "title_field" in cfg else ""
        if isinstance(title, list):
            title = ", ".join(str(t) for t in title)
        title = str(title).strip() or ""
        if "<" in title or "&" in title:
            # Some JSON feeds carry <br>-joined multi-role titles and HTML
            # entities (Rice MCLC / Art History / Sport Mgmt / EEPS) — flatten
            # the <br> breaks to "; ", strip any residual tags, unescape
            # entities, so raw markup never reaches the corpus.
            import html as _html
            title = _BR_RE.sub("; ", title)
            title = re.sub(r"\s+", " ", _html.unescape(_HTML_TAG_RE.sub("", title))).strip()
            title = re.sub(r"(?:\s*;\s*)+", "; ", title).strip(" ;") or ""
        if title and cfg.get("no_title") and re.fullmatch(cfg["no_title"], title, re.I):
            # The page's own stand-in for a person it states no title for.
            title = ""
        tm = cfg.get("title_map")
        if tm:
            # Feeds that carry a rank CODE, not a rank (HR job codes) — map it;
            # unmapped codes fall back to the map's "_default" (or "Professor").
            title = tm.get(title, tm.get("_default", ""))
        if cfg.get("require_title") and not title:
            # A feed that mixes staff and students with faculty cannot tell
            # whether a row with no title is faculty: not published, and it
            # keeps its unit from retiring anyone this run.
            cover("unparsed_rows")
            continue
        # An ABSENT rank passes the require/drop gates (W11): pre-W11 these
        # rows carried the "Professor" default and passed; a missing rank now
        # stays "" and the lenient absent-field-passes convention keeps the
        # row (mirrors _passes_ladder).
        if title:
            if require_re and not re.search(require_re, title, re.I):
                cover("classified_nonfaculty_rows")
                continue
            if drop_re and re.search(drop_re, title, re.I):
                cover("classified_nonfaculty_rows")
                continue
        email = str(_dig(x, cfg.get("email_field", "email")) or "").strip() or None
        ll = cfg.get("link_list")
        if ll:
            # The profile URL lives in a list of {name,url} objects (a feed's
            # "websites" array) rather than a scalar field — pick the entry whose
            # match_key equals match_value (e.g. the stable "Research Network
            # Profile" link, since the per-dept microsite host isn't resolvable).
            url_v = ""
            for item in (_dig(x, ll["field"]) or []):
                if isinstance(item, dict) and item.get(ll["match_key"]) == ll["match_value"]:
                    url_v = str(item.get(ll["url_key"], "") or "").strip()
                    break
        else:
            url_v = str(_dig(x, cfg.get("link_field", "link")) or "").strip()
        if url_v.startswith("//"):
            url_v = "https:" + url_v
        elif url_v.startswith("/") and cfg.get("link_base"):
            # A feed carrying a relative pathAlias (Chemistry: "/paul-alivisatos")
            # joins onto the department site host.
            url_v = cfg["link_base"].rstrip("/") + url_v
        elif (url_v and cfg.get("link_base")
              and not url_v.startswith(("http://", "https://"))):
            # A feed carrying a BARE-relative path with no leading slash
            # (TAMU Arts & Sciences: "mathematics/contact/profiles/foo.html")
            # urljoins onto the college base so the gated per-profile enrich pass
            # can actually fetch it — a schemeless path never resolves, which is
            # why A&S stayed research-blind while Engineering (absolute links)
            # populated. The "/"-prefixed and absolute forms are handled above.
            url_v = urljoin(cfg["link_base"].rstrip("/") + "/", url_v)
        elif url_v and not url_v.startswith(("http://", "https://")):
            # A schemeless value with no link_base (MSU NatSci fed the bare
            # numeric person id) is not a resolvable evidence link — storing
            # it fabricates a source_url that leads nowhere (truthfulness
            # W11; 395 corpus records). Drop it so _normalize falls back to
            # the department directory_url, which IS the observed source.
            url_v = ""
        if url_v and cfg.get("link_rewrite"):
            # UF Health's Apollo feeds link every profile on an internal
            # staging host; the public site serves the same slug. A link that
            # doesn't fit the pattern is dropped rather than kept unreachable.
            pattern, replacement = cfg["link_rewrite"]
            m = re.fullmatch(pattern, url_v)
            url_v = m.expand(replacement) if m else ""
        if not url_v and cfg.get("link_template"):
            url_v = _json_link_template(x, cfg["link_template"])
        research = ""
        keywords: list[str] = []
        for rf in ([cfg["research_field"]] if isinstance(cfg.get("research_field"), str)
                   else cfg.get("research_field") or []):
            # Rich feeds (UCSD Biology) carry per-person research data — no
            # profile scrape needed. A "[]" path segment fans out over a list
            # (profileInfo.sections[].title → one clean area tag per section)
            # and lands as keywords; a plain path is prose research_areas.
            # First populated field wins.
            if "[]" in rf:
                head, tail = rf.split("[]", 1)
                lst = _dig(x, head.strip("."))
                vals = [str(_dig(i, tail.strip(".")) if tail.strip(".") else i or "").strip()
                        for i in (lst if isinstance(lst, list) else [])
                        if isinstance(i, dict | str)]
                keywords = [v for v in vals if v]
                if keywords:
                    break
            else:
                research = str(_dig(x, rf) or "").strip()
                if research:
                    break
        department = ""
        if cfg.get("department_field"):
            department = _json_department(_dig(x, cfg["department_field"]),
                                          cfg.get("department_units"))
        cover("parsed_faculty_rows")
        specs.append(faculty(name, title=title, url=url_v, email=email,
                             research_areas=research, keywords=keywords,
                             department=department))
    return specs


def _json_name(record: dict, cfg: dict) -> str:
    """A json_dir row's name, its ``name_fields`` joined."""
    name = re.sub(r"\s+", " ", " ".join(
        str(_dig(record, f) or "").strip()
        for f in cfg.get("name_fields", ["firstName", "lastName"]))).strip()
    if cfg.get("ascii_apostrophe"):
        # Ids hash the name: a roster first stored with a typed "'" keeps
        # its ids when the feed later sends WordPress's &#8217; (Colby).
        name = html.unescape(name).replace("\u2019", "'")
    return name


def _id_namespace(shorts: list[str], dept: dict, name: str, held: frozenset[str]) -> str:
    """Which of the units splitting one walk keeps this person: the first
    under which the corpus holds their id, else the first."""
    clean = _clean_name(name)
    id_name = (dept.get("id_names") or {}).get(clean, clean)
    return next((s for s in shorts if _id_tail(s, id_name) in held), shorts[0])


def _stored_corpus() -> list[dict]:
    import json

    from .ucb_common import PROCESSED_FILE

    if not PROCESSED_FILE.exists():
        return []
    with PROCESSED_FILE.open("r", encoding="utf-8") as f:
        return json.load(f)


def _stored_id_tails(school: dict) -> frozenset[str]:
    """The school's faculty ids the corpus holds, active or retired, after
    their ``faculty-{id_prefix}-`` (see ``_id_tail``). A retired person listed
    again keeps their id."""
    corpus = _stored_corpus()
    prefix = f"faculty-{school['id_prefix']}-"
    return frozenset(i[len(prefix):] for o in corpus
                     if isinstance(i := o.get("id"), str) and i.startswith(prefix))


def _json_link_template(record: dict, template: str) -> str:
    """Fill ``{dotted.path}`` placeholders from a feed record.

    For feeds that carry a person's id but no absolute profile URL (UCR's
    ``netId``, ASU's ``eid``). Any empty placeholder yields ``""`` so the record
    falls back to the directory page instead of a URL shared by everyone
    missing that id.
    """
    missing = False

    def fill(m: re.Match) -> str:
        nonlocal missing
        value = _dig(record, m.group(1))
        text = "" if value is None else str(value).strip()
        if not text:
            missing = True
        return quote(text, safe="")

    url = re.sub(r"\{([^{}]+)\}", fill, template)
    return "" if missing else url


def _json_department(raw, units: dict | None) -> str:
    """A feed record's home department, or ``""`` for the config umbrella.

    Without ``units`` the field passes through. With them, the value must name
    one of the school's own departments (``names`` / ``aliases``) after the
    school ``prefix`` and an optional rank modifier (``strip``), followed by
    nothing or by what ``boundary`` allows (a division in parentheses, a second
    appointment, page text the harvest ran into). Anything else — another
    institution's appointment read off a biography, a centre, a fragment — is
    not evidence of a department here, so it returns ``""``.
    """
    text = re.sub(r"\s+", " ", str(raw or "")).strip()
    if units is None:
        return text
    prefix = units.get("prefix", "")
    if prefix:
        if not text.startswith(prefix):
            return ""
        text = text[len(prefix):]
    if units.get("strip"):
        text = re.sub(units["strip"], "", text, count=1)
    names = {n: n for n in units.get("names", ())}
    names.update(units.get("aliases", {}))
    boundary = re.compile(units.get("boundary", r"\s*$"))
    for name in sorted(names, key=len, reverse=True):
        if text.startswith(name) and boundary.match(text[len(name):]):
            return prefix + names[name]
    return ""


# ---------------------------------------------------------------------------
# Interfolio Faculty180 admin-ajax source (deep mode, lazy HTTP deps)
# ---------------------------------------------------------------------------
#
# Interfolio's Faculty180 product ships a WordPress plugin that renders a
# department's faculty directory client-side, fetching the people list as JSON
# from ``wp-admin/admin-ajax.php`` (action ``faculty_search_ajax``). The raw page
# is just a filter shell ("Search Please wait …"), so a static scrape lands zero
# people — but the AJAX call returns clean structured records (firstname,
# lastname, position/rank, email, slug). A department opts in with a
# ``faculty180`` block:
#
#     "faculty180": {
#       "base": "https://nursing.uw.edu",      # site root (admin-ajax under it)
#       "profile_base": "https://nursing.uw.edu/person/",  # {pid}-{slug} appended
#       "per_page": 100,
#       "ladder_filter": {"require": r"profess|lecturer",
#                         "drop": r"emerit|affiliate|postdoc|visiting|..."},
#     }
#
# The ranks the directory mixes (Affiliate / Clinical-Non-Salaried / Emeritus /
# Postdoctoral / Teaching Associate / Visiting) are filtered out by the
# title-based ``ladder_filter`` (same require/drop semantics as the scrape
# layer) so only current ladder + teaching + lecturer faculty land.

def _fetch_faculty180(dept: dict) -> list[dict]:
    """Best-effort faculty fetch from an Interfolio Faculty180 admin-ajax feed.

    Lazy-imports requests; degrades to ``[]`` on any failure. Paginates the
    ``faculty_search_ajax`` action until the page is short, de-dupes by ``pid``,
    and applies the title ``ladder_filter`` so non-ladder ranks are dropped.
    """
    cfg = dept.get("faculty180")
    if not cfg:
        return []
    from .ucb_common import HEADERS

    base = cfg["base"].rstrip("/")
    endpoint = f"{base}/wp-admin/admin-ajax.php"
    profile_base = cfg.get("profile_base", f"{base}/person/").rstrip("/") + "/"
    per_page = cfg.get("per_page", 100)
    lf = cfg.get("ladder_filter")
    headers = {**HEADERS, "X-Requested-With": "XMLHttpRequest",
               "Content-Type": "application/x-www-form-urlencoded"}

    specs: list[dict] = []
    seen_pids: set = set()
    for page in range(1, cfg.get("max_pages", 20) + 1):
        try:
            resp = _ask("post",
                endpoint,
                headers=headers,
                data={"action": "faculty_search_ajax", "searchpage": str(page),
                      "args[per_page]": str(per_page)},
                timeout=30,
            )
            resp.raise_for_status()
            users = resp.json().get("users", [])
        except Exception:  # noqa: BLE001
            break
        if not users:
            break
        fresh = 0
        for u in users:
            if not isinstance(u, dict):
                continue
            pid = u.get("pid")
            if pid in seen_pids:
                continue
            seen_pids.add(pid)
            fresh += 1
            # ``rank`` is the clean academic rank ("Associate Professor");
            # ``position`` carries payroll/admin cruft ("Physician Asst-Adv Rn
            # Pract<br />Teaching Professor", "Health Services Manager (E S 10)")
            # so the ladder filter — and the stored title — key on rank.
            title = (u.get("rank") or u.get("position") or "").strip()
            if not _passes_ladder(title, lf):
                continue
            name = " ".join(p for p in (u.get("firstname"), u.get("lastname")) if p).strip()
            if not _is_person_name(name):
                continue
            email = (u.get("email") or "").strip() or None
            slug = (u.get("slug") or "").strip()
            url = f"{profile_base}{pid}-{slug}/" if pid and slug else base
            specs.append(faculty(name, title=title, url=url, email=email))
        if len(users) < per_page or fresh == 0:
            break
    return specs


# ---------------------------------------------------------------------------
# Corpus-wide faculty hygiene (one-time cleanup + refresh-safe regression guard)
# ---------------------------------------------------------------------------

# A faculty title is "Research with Prof. <name> — <SHORT> (kw1, kw2, kw3)"; the
# parenthetical is a subset of the record's keywords (a DQ invariant). When the
# keyword list is cleaned/de-duped the parenthetical must be rebuilt from it. The
# short segment carries no "(", so the lazy group stops at the keyword paren.
_FAC_TITLE_PAREN_RE = re.compile(r"^(.+ — [^(]+?)(?: \(.+\))$")


def _is_active_faculty(o: dict) -> bool:
    return (o.get("source_type") == "faculty_research"
            and (o.get("metadata") or {}).get("is_active", True))


def clean_corpus_faculty_keywords(opps: list[dict]) -> int:
    """Apply keyword hygiene (edge-strip, comma-fold, junk/prose drop, order-
    preserving de-dupe) to every faculty record and rebuild the title
    parenthetical when the record has one. Idempotent, so it doubles as a
    refresh-safe guard against a future scrape reintroducing duplicate/junk
    keywords. Mutates ``opps`` in place; returns the count of records changed."""
    changed = 0
    for o in opps:
        if o.get("source_type") != "faculty_research":
            continue
        kws = o.get("keywords") or []
        new = _hygiene_keywords(kws)
        touched = False
        if new != kws:
            o["keywords"] = new
            touched = True
        title = o.get("title") or ""
        m = _FAC_TITLE_PAREN_RE.match(title)
        if m:
            rebuilt = m.group(1) + (f" ({', '.join(new[:3])})" if new else "")
            if rebuilt != title:
                o["title"] = rebuilt
                touched = True
        if touched:
            changed += 1
    return changed


def drop_non_topic_keywords(record: dict) -> dict:
    """Drop publication headings, fragments of relative clauses and profile
    link labels, contact lines and dates from legacy faculty keywords.

    Run at load, so rows stored before the hygiene dropped them are served
    without them until their school's next refresh rewrites them. The stored
    title's keyword parenthetical is left: the loader serves a faculty row's
    name as its title."""
    keywords = record.get("keywords")
    if record.get("source_type") == "faculty_research" and isinstance(keywords, list):
        kept: dict[object, object] = {}
        for k in keywords:
            if isinstance(k, str):
                k = without_profile_residue(k)
                if k is None or is_publication_heading(k) or is_research_clause_fragment(k):
                    continue
            # Taking the label off can leave an area the row already lists.
            kept.setdefault(k.casefold() if isinstance(k, str) else id(k), k)
        record["keywords"] = list(kept.values())
    return record


# Umbrella rosters that re-list people whose home is a more specific department
# (Georgia Tech's cc.gatech.edu "College of Computing" page lists everyone in the
# Schools of Interactive Computing / Computational Science & Engineering / CS).
# Keyed by school_slug -> the umbrella department names. Used ONLY for the
# no-email same-name collapse: a record under an umbrella dept that co-occurs
# with the same person under a specific dept is the redundant one.
_UMBRELLA_DEPTS: dict[str, frozenset[str]] = {
    "gatech": frozenset({"College of Computing"}),
}

# Schools whose medical faculty come from a harvested seed on another mail
# domain than the department rosters, keyed by school_slug -> the seed's
# department prefix. JHU's School of Medicine seed gives every professor an
# @jh.edu address and a Hopkins Medicine profile; the Whiting rosters publish
# @jhu.edu or @jhmi.edu and their own pages. A Biomedical Engineering professor
# with a SOM appointment therefore arrives twice, and no email, URL or name pass
# pairs the two. The seed names the appointment ("School of Medicine —
# Biomedical Engineering"): that department and the same name are the evidence.
# The name alone is not: SOM's John Miller (Medicine) and Whiting's John Miller
# (Applied Mathematics and Statistics) carry different JHED ids.
_MEDICAL_SEED_PREFIXES: dict[str, str] = {
    "jhu": "School of Medicine — ",
}


# "Scott L. Delp, Ph.D." must normalize equal to "Scott L. Delp" — credential
# suffixes made the same person on the same profile URL survive dedup twice.
_CREDENTIAL_TOKENS = frozenset({
    "ph", "phd", "dphil", "md", "dvm", "dds", "jd", "esq", "mba", "msc",
    "dr", "prof", "jr", "sr", "ii", "iii", "iv",
})


def _name_tokens(name: str) -> set[str]:
    """Lowercased alphabetic name tokens (length > 1 — drops middle initials;
    credential/honorific tokens excluded)."""
    return {
        t for t in re.findall(r"[a-z]+", (name or "").lower())
        if len(t) > 1 and t not in _CREDENTIAL_TOKENS
    }


def _norm_person_name(name: str) -> str:
    """Order-insensitive normalized full name ("Last, First" == "First Last")."""
    return " ".join(sorted(_name_tokens(name)))


def _norm_faculty_url(o: dict) -> str:
    """Trailing-slash- and case-insensitive profile URL — the identity a
    person's profile page carries across the two department directories that
    both link to it."""
    return (o.get("url") or o.get("source_url") or "").strip().rstrip("/").lower()


def _person_words(name: str) -> frozenset[str]:
    """``_name_tokens`` after decoding HTML entities and folding accents, so
    "Jos&eacute; Ib&aacute;&ntilde;ez" and "José Ibáñez" have the same words."""
    folded = unicodedata.normalize("NFKD", html.unescape(name or ""))
    return frozenset(_name_tokens("".join(c for c in folded if not unicodedata.combining(c))))


def _one_person(names: list) -> bool:
    """Whether these spellings name one person: one of them, of two words or
    more, has each of its words in every other ("Dana Ellis" and "Dana Ellis
    DNP" or "Dana R. Ellis", not "John Smith" and "John Doe")."""
    words = [_person_words(n) for n in names]
    core = frozenset.intersection(*words)
    return len(core) >= 2 and core in words


def _plain_words(text: object) -> list[str]:
    """The lowercase words of a department name or a title, "&" read as "and"."""
    return re.findall(r"[a-z0-9]+", str(text or "").replace("&", " and ").lower())


def _unit_name(department: object) -> str:
    """A department's own name, without the kind of unit, a donor's name or a
    bracketed college: "Walker Department of Mechanical Engineering" is
    "mechanical engineering"."""
    words = " ".join(_plain_words(re.sub(r"\([^)]*\)", " ", str(department or ""))))
    return re.sub(r"^.*?\b(?:department|school|college|division|program|institute) (?:of|for|in) (?:the )?",
                  "", words)


def _site_labels(host: str) -> set[str]:
    """A host's labels left of the school's own domain: "www.me.example.edu" is {"me"}."""
    return set(host.lower().split(".")[:-2]) - {"www"}


def _same_person_facts(a: dict, b: dict, lone_title: bool = False) -> list[str]:
    """The stored facts, beyond the name, that say two rows of one school
    under one person's name are that one person:

    * the same department;
    * the same title, when ``lone_title`` says nobody else at the school
      holds it (a named chair, not "Professor");
    * a title that names the other row's department and not its own
      ("Art History" does not name "Art");
    * an address on the host of the other row's site and not of its own;
    * a keyword in common, unless both lists are our inference: two lists
      built from one name search agree for two people of that name.

    The same bound publication author is not one: the binding is itself
    found by name and institution."""
    facts = []
    meta = {id(o): o.get("metadata") or {} for o in (a, b)}
    dept = {id(o): " ".join(_plain_words(o.get("department"))) for o in (a, b)}
    title = {id(o): " ".join(_plain_words(meta[id(o)].get("faculty_title"))) for o in (a, b)}
    host = {id(o): urlsplit(o.get("url") or o.get("source_url") or "").hostname or "" for o in (a, b)}
    if dept[id(a)] and dept[id(a)] == dept[id(b)]:
        facts.append("department")
    if lone_title and title[id(a)] and title[id(a)] == title[id(b)]:
        facts.append("lone_title")
    for x, y in ((a, b), (b, a)):
        unit = _unit_name(y.get("department"))
        if unit and f" {unit} " in f" {title[id(x)]} " and f" {unit} " not in f" {dept[id(x)]} ":
            facts.append("title_names_department")
        mail = _site_labels(_key_email(x).partition("@")[2])
        if mail & _site_labels(host[id(y)]) - _site_labels(host[id(x)]):
            facts.append("address_on_host")
    shared = {k.casefold() for k in a.get("keywords") or []} & {k.casefold() for k in b.get("keywords") or []}
    if shared and not (inferred_method(a, "keywords") and inferred_method(b, "keywords")):
        facts.append("keyword")
    return facts


def _one_person_pages(rows: list[dict], pages: frozenset[str]) -> frozenset[str]:
    """The pages among ``pages`` whose faculty rows all name one person. A
    directory page that several people's rows link is nobody's profile."""
    if not pages:
        return frozenset()
    names: dict[str, list] = defaultdict(list)
    for o in rows:
        if o.get("source_type") != "faculty_research":
            continue
        page = canonical_profile_url(o.get("url") or o.get("source_url"))
        if page in pages:
            names[page].append(o.get("pi_name"))
    return frozenset(page for page, ns in names.items() if _one_person(ns))


def _carry_sighting(survivor: dict, loser: dict,
                    person_pages: frozenset[str] = frozenset()) -> None:
    """Give the survivor the dropped row's newer sighting (the uiuc dedups' #815
    rule) when that sighting is the survivor's own: both rows come from one
    scrape unit under one person's name, or both link a page in
    ``person_pages``, profile pages this run observed as one person's identity.

    deactivate_stale_faculty runs before the collapse and keeps a row its own
    unit no longer lists only while its profile page is observed somewhere in
    the run, or while its date is inside the grace window. A sighting carried
    every week from another unit through a directory page or a page the run
    did not observe, or from another person on a shared inbox, would keep
    that row inside the window for ever."""
    page = canonical_profile_url(survivor.get("url") or survivor.get("source_url"))
    same_page = page in person_pages and page == canonical_profile_url(
        loser.get("url") or loser.get("source_url"))
    same_unit = all(survivor.get(k) == loser.get(k) for k in ("source", "department")) \
        and _unit_id_of(survivor) == _unit_id_of(loser) \
        and _one_person([survivor.get("pi_name"), loser.get("pi_name")])
    # A fallback can revisit the identical stored row for someone with a
    # mononym or initial (Wesleyan Music). Word count cannot establish that
    # identity, but its stable id, exact name, source URL and address agree.
    same_stored_identity = (
        bool(survivor.get("id") and survivor.get("pi_name") and survivor.get("source") and survivor.get("url"))
        and all(survivor.get(k) == loser.get(k) for k in ("id", "pi_name", "source", "url"))
        and bool(_key_email(survivor)) and _key_email(survivor) == _key_email(loser)
    )
    if same_page or same_unit or same_stored_identity:
        from .uiuc_faculty import _carry_newest_liveness
        _carry_newest_liveness(survivor, loser)


WP_BACKFILL_SOURCE = "wp_directory_backfill"


def _move_address(survivor: dict, loser: dict) -> None:
    """Give the survivor the dropped duplicate's address, without its proof."""
    # The supplementary card was checked for exactly one ID. Neither it
    # nor a blocked target may acquire an address through a weaker join.
    from .schools.utexas_faculty import uses_roster_backfill

    prior = survivor.get("metadata") or {}
    # On an unread unit, prepare_contact never had a chance to preserve
    # the review as a veto. Respect the original review directly.
    if (prior.get("wp_backfill_blocked")
            or (uses_roster_backfill(survivor) and (prior.get("manually_reviewed") or carries_contact_evidence(survivor)))
            or (loser.get("metadata") or {}).get("email_source") == WP_BACKFILL_SOURCE):
        return
    survivor["contact_email"] = loser["contact_email"]
    # This cross-record dedup is weaker than the stable-id carry path. Move
    # the address as legacy data, but never move a verified five-field claim
    # across records unless a future collector proves canonical identity.
    #
    # "As legacy data" is the whole intent, and an unconditional tombstone
    # did the opposite: it retired an address nobody had reviewed. Stamp
    # only when the DROPPED row actually carried evidence — that is the
    # claim which must not be laundered onto a record it never described.
    clear_contact_evidence(
        survivor, tombstone=carries_contact_evidence(loser),
    )
    src = (loser.get("metadata") or {}).get("email_source")
    if isinstance(src, str) and not src.startswith("bound_"):
        survivor.setdefault("metadata", {})["email_source"] = src


# Keywords a kept card took from the same person's other roster row: that
# row's page states them, the kept card's own page does not.
SAME_PERSON_KEYWORDS_METHOD = "derived:same_person_roster"


def _take_from_duplicate(survivor: dict, loser: dict) -> None:
    """Give a row kept for being published first what the dropped row knew
    and it does not, each with the stamp that says where it came from:

    * the address, when the dropped row's may be shown to a student and the
      kept row's may not, or is not a campus (.edu) one; the kept row's
      ``email_source`` described the address it loses and goes with it;
    * the keywords the kept row lacks, when its own are already our inference
      (they stay under that stamp) or it has none (they keep the dropped
      row's stamp, or get ``SAME_PERSON_KEYWORDS_METHOD``). Keywords read off
      the kept row's own page take nothing: one list has one stamp, and
      adding to it would show another page's words as this page's;
    * the major labels, which no surface shows as a page's words."""
    theirs = _key_email(loser)
    if verified_send_target(loser) and (
            not verified_send_target(survivor)
            or (theirs.endswith(".edu") and not _key_email(survivor).endswith(".edu"))):
        _move_address(survivor, loser)
    mine = list(survivor.get("keywords") or [])
    have = {k.casefold() for k in mine}
    extra = [k for k in dict.fromkeys(loser.get("keywords") or []) if k.casefold() not in have]
    stamp = inferred_method(survivor, "keywords")
    if extra and (stamp or not mine):
        survivor["keywords"] = mine + extra
        if not stamp:
            stamp_inferred(survivor.setdefault("metadata", {}), "keywords",
                           inferred_method(loser, "keywords") or SAME_PERSON_KEYWORDS_METHOD)
    labels = faculty_positive_major_labels(survivor)
    have = {label.casefold() for label in labels}
    labels += [label for label in faculty_positive_major_labels(loser) if label.casefold() not in have]
    survivor.setdefault("metadata", {})[FACULTY_MAJOR_LABELS_MARKER] = labels


def _merge_faculty_fields(survivor: dict, loser: dict,
                          person_pages: frozenset[str] = frozenset()) -> None:
    """Fill the survivor's missing contact fields (email / profile link) from the
    dropped duplicate, so collapsing never loses a usable address or URL.

    The survivor also takes the newer sighting when it is the survivor's own
    (``_carry_sighting``): it is the id published first, so an old row under
    a spelling the page no longer writes would otherwise keep its old
    ``last_seen_at`` after every refresh."""
    _carry_sighting(survivor, loser, person_pages)
    if (not (survivor.get("contact_email") or "").strip() and (loser.get("contact_email") or "").strip()
            and not is_known_unit_mailbox(loser["contact_email"])):
        _move_address(survivor, loser)
    for f in ("url", "source_url"):
        if not (survivor.get(f) or "").strip() and (loser.get(f) or "").strip():
            survivor[f] = loser[f]
    app, lapp = survivor.get("application"), loser.get("application")
    if isinstance(app, dict) and isinstance(lapp, dict):
        if not (app.get("application_url") or "").strip() and (lapp.get("application_url") or "").strip():
            app["application_url"] = lapp["application_url"]


def _reviewed_appointment(group: list[dict]) -> dict | None:
    """The row of ``group`` a reviewed decision keeps the person under, if any."""
    from src.normalizers.reviewed_faculty_profiles import reviewed_primary_appointment

    if appointment := reviewed_cs_appointment(group[0]):
        if all(reviewed_cs_appointment(row) == appointment for row in group):
            original = next((row for row in group if row.get("id") == appointment.published_id), None)
            if original is not None:
                return original
    return reviewed_primary_appointment(group)


def _pick_richer(group: list[dict], umbrella: frozenset[str]) -> dict:
    """Keep a verified primary appointment, otherwise the keyword-richest and most specific record."""
    from .uiuc_faculty import _faculty_is_richer

    reviewed = _reviewed_appointment(group)
    if reviewed is not None:
        return reviewed
    best = group[0]
    for o in group[1:]:
        if _faculty_is_richer(o, best):
            best = o
        elif not _faculty_is_richer(best, o) and (
            best.get("department") in umbrella and o.get("department") not in umbrella
        ):
            best = o
    return best


def duplicate_archive_stamps(rows: list[dict]) -> dict[str, dict]:
    """The ``deactivated_at`` and ``duplicate_of`` of each row the collapse
    keeps inactive as a duplicate, by id."""
    stamps = {}
    for o in rows:
        meta = o.get("metadata") or {}
        if meta.get("is_active") is False and meta.get("deactivation_reason") == DUPLICATE_REASON:
            stamps[o.get("id")] = {k: meta.get(k) for k in ("deactivated_at", "duplicate_of")}
    return stamps


def settle_dropped_rows(dropped: dict[int, tuple[dict, dict, str]],
                        published_ids: frozenset[str] = frozenset(),
                        today: date | None = None,
                        archived: dict[str, dict] | None = None) -> tuple[set[int], Counter, Counter]:
    """Delete each row a dedup dropped that this run minted, and keep each one
    whose id is in ``published_ids`` inactive with ``duplicate_of`` naming the
    row its drops end at. ``dropped`` maps ``id(row)`` to (row, the row it was
    dropped into, school); ``archived`` holds the run-start
    ``duplicate_archive_stamps``. Returns the ``id()`` of each row to delete,
    and the rows deleted and newly archived by school."""
    stamp = (today or date.today()).isoformat()
    archived = archived or {}
    remove: set[int] = set()
    removed_by_school: Counter = Counter()
    archived_by_school: Counter = Counter()
    for o, survivor, school in dropped.values():
        # A later pass can drop the row this one was dropped into.
        while id(survivor) in dropped:
            survivor = dropped[id(survivor)][1]
        if o.get("id") not in published_ids:
            remove.add(id(o))
            removed_by_school[school] += 1
            continue
        meta = o.setdefault("metadata", {})
        if meta.get("is_active") is not False:
            # A row archived before this run is active here when its unit lists
            # it again: the merge replaced its metadata, stamps included.
            before = archived.get(o.get("id")) or {}
            again = before.get("duplicate_of") == survivor.get("id")
            meta.update(is_active=False, deactivation_reason=DUPLICATE_REASON,
                        deactivated_at=before.get("deactivated_at") if again else stamp)
        else:
            again = meta.get("duplicate_of") == survivor.get("id")
        if not again:
            archived_by_school[school] += 1
        meta["duplicate_of"] = survivor.get("id")
    return remove, removed_by_school, archived_by_school


def collapse_same_person_faculty(opps: list[dict],
                                 person_pages: frozenset[str] = frozenset(),
                                 published_ids: frozenset[str] = frozenset(),
                                 today: date | None = None,
                                 archived: dict[str, dict] | None = None,
                                 unlisted_profile_ids: frozenset[str] = frozenset()) -> dict:
    """Collapse duplicate ACTIVE faculty for the same person at one school and
    prevent recreation on the next merge.

    The passes are school-scoped and conservative. In each the id published
    first is kept: a row the corpus held before this run over one the run
    minted, then the earlier ``first_seen_at`` day; of rows first seen on one
    day, the one its own roster listed most recently, then the richer one. A
    row the person is already kept under (``archived`` names it for another
    row of the group) stays the kept one while it is active. A reviewed
    appointment is kept before any of that (in the campus-login pass, among
    the rows those counts leave equal). A row kept over a richer one takes
    what that row knew and it does not (``_take_from_duplicate``).

    * **Same contact_email.** A cross-appointed professor listed under two
      departments (different profile URLs) shares one personal address. When the
      records also share a name token (the surname), they are one person: keep
      one record, merge the loser's email/link, delete the loser.
      When they do NOT share a name (a scraped department/advising inbox on two
      different people, e.g. two Law professors on one assistant's address), the
      email is a mis-scraped shared inbox — null it on both rather than merge,
      so a "Dear Prof. X" cold email can never reach the wrong person.

    * **Same campus login.** Two addresses with one mailbox name on two mail
      domains, under one person's name (``_one_person``), are one person when
      the mailbox name is an issued id (it holds a digit) or the rows share
      one more fact (``_same_person_facts``). The kept row takes what the
      other row knew and it does not (``_take_from_duplicate``), and the
      person's own page where it linked a page several people share.

    * **Same normalized name, both without email.** Only collapsed when one
      record sits under an umbrella roster of the other (``_UMBRELLA_DEPTS``);
      genuine joint appointments across two peer departments (Stanford Applied
      Physics + Physics) are left as two records.

    A kept row takes a dropped row's newer sighting only when it is its own
    (``_carry_sighting``). ``person_pages`` are the profile pages the refresh
    observed as a person's identity (``observed_profile_pages``); without them
    no sighting crosses units.

    A dropped row whose id is in ``published_ids`` (the corpus before this
    run merged anything) is kept inactive with ``duplicate_of`` naming the
    row the person is kept under once every pass has run, instead of being
    deleted: a student may have saved that id. Only a row this run minted is
    deleted. ``archived`` holds that corpus's ``duplicate_archive_stamps``:
    a unit listing an archived row again brings it back active from the
    merge, and archiving it again under the same kept row keeps its date.

    Mutates ``opps`` in place (nulls shared inboxes, archives published
    duplicates) and returns ``{"kept": [...], "removed_by_school": {...},
    "archived_by_school": {...}, "nulled_by_school": {...}}``;
    ``archived_by_school`` counts rows given a new pointer this run, not a
    row that already pointed at the same kept row."""
    pages = _one_person_pages(opps, frozenset(person_pages))
    active = [o for o in opps if _is_active_faculty(o)]
    # id(row) -> (row, the row it was dropped into, school), in drop order.
    dropped: dict[int, tuple[dict, dict, str]] = {}
    nulled_by_school: Counter = Counter()

    def merge_fields(survivor: dict, loser: dict, richer: dict | None = None) -> None:
        # Another department's read cannot renew a row whose own roster
        # demonstrably dropped it, even when both link the same personal page.
        allowed = frozenset() if survivor.get("id") in unlisted_profile_ids else pages
        _merge_faculty_fields(survivor, loser, allowed)
        # ``richer`` is the row the pass would keep for its content. A row kept
        # for its age instead takes what that content adds; a row kept on both
        # counts is merged exactly as before.
        if richer is not None and survivor is not richer:
            _take_from_duplicate(survivor, loser)

    def drop(survivor: dict, o: dict, school) -> None:
        dropped[id(o)] = (o, survivor, school)

    def day(o: dict, key: str) -> str:
        return str((o.get("metadata") or {}).get(key) or "")[:10]

    def age(o: dict) -> tuple:
        return o.get("id") not in published_ids, day(o, "first_seen_at") or "9"

    # The id published first keeps the person; it is not the keyword-richer
    # row, so a refresh never moves a saved professor to the id a second
    # roster minted later. Two rosters read in one run give their rows one
    # first day, and minutes do not make an id older: of those the row its
    # own roster listed most recently is kept, then the richer one. That
    # chooses a pair's kept row once. A roster that is not read in one run
    # leaves its rows their old day (and the stored shard keeps the raw
    # description only of a row listed in the run), so the other row would be
    # the most recently listed, or the richer, for that run and the person
    # would change id and change back: the row a stored pointer already
    # names stays kept.
    def listed_first(group: list[dict]) -> list[dict]:
        kept_before = {((archived or {}).get(o.get("id")) or {}).get("duplicate_of") for o in group} - {None}
        stored = [o for o in group if o.get("id") in kept_before] or group
        oldest = [o for o in stored if age(o) == min(map(age, stored))]
        latest = max(day(o, "last_seen_at") for o in oldest)
        return [o for o in oldest if day(o, "last_seen_at") == latest]

    def first_published(group: list[dict], richer: dict) -> dict:
        reviewed = _reviewed_appointment(group)
        if reviewed is not None:
            return reviewed
        tied = listed_first(group)
        return richer if any(o is richer for o in tied) else _pick_richer(tied, frozenset())

    # Pass 0 — same school + same profile URL + same name is ONE person,
    # regardless of email. A cross-listed professor emitted by two department
    # rosters (Cornell Physics + Applied & Engineering Physics) shares one
    # ``/<slug>`` profile URL; the email and name passes below both miss the
    # pair when the two rows carry different (or only one) scraped emails —
    # the email pass never groups them and the name pass skips any record that
    # has an email. Keying on the shared canonical URL + name is exactly the
    # data-quality invariant (no two faculty at one URL) and is conservative: a
    # genuine joint appointment across peer departments has a DIFFERENT profile
    # URL per department, so this only ever collapses true duplicates.
    # Pitt's faculty and college sites independently give 38 verified CS
    # appointments different profile links. Use the reviewed pairs only.
    by_url_name: dict[tuple, list[dict]] = defaultdict(list)
    for o in active:
        u = (o.get("url") or o.get("source_url") or "").strip().rstrip("/").lower()
        nn = _norm_person_name(o.get("pi_name"))
        if appointment := reviewed_cs_appointment(o):
            u, nn = appointment.college_url, _norm_person_name(appointment.college_name)
        if u and nn:
            by_url_name[(o.get("school"), u, nn)].append(o)
    for (school, _u, _nn), group in by_url_name.items():
        if len(group) < 2:
            continue
        richer = _pick_richer(group, frozenset())
        survivor = first_published(group, richer)
        for o in group:
            if o is survivor:
                continue
            merge_fields(survivor, o, richer)
            drop(survivor, o, school)

    # Same profile SLUG syndicated across two department sites (Caltech CMS +
    # EE both serve /people/<slug> for a cross-listed professor with the same
    # profile content — 15% of Caltech faculty duplicated this way). Runs over
    # ALL active records regardless of email state: one department's scrape
    # often captured the mailto while the other didn't, which is exactly the
    # pair every email-keyed pass misses. Distinct from a genuine joint
    # appointment with per-department profiles: those carry department-specific
    # research blurbs, so a row's keywords must be a subset of the richest
    # row's, which must have some (identical, or a syndicated stub) — shared
    # content is the evidence of syndication; two keyword-less stubs on
    # different hosts carry no evidence and stay.
    by_tail: dict[tuple[str, str, str], list[dict]] = defaultdict(list)
    for o in active:
        if id(o) in dropped:
            continue
        tail = _norm_faculty_url(o).rsplit("/", 1)[-1]
        nn = _norm_person_name(o.get("pi_name"))
        if tail and nn:
            by_tail[(o.get("school"), nn, tail)].append(o)
    for (school, _nn, _tail), tgroup in by_tail.items():
        if len(tgroup) < 2:
            continue
        richer = _pick_richer(tgroup, frozenset())
        rkw = {k.lower() for k in (richer.get("keywords") or [])}
        # Evidence gate: the RICHEST row must carry content and another row
        # must be a subset of it — identical keywords, a syndicated stub, or a
        # keyword-less stub (nothing department-specific to preserve). Two
        # keyword-less records on different hosts (Stanford ME + BioE
        # stubs) carry no evidence either way and stay.
        same = [o for o in tgroup
                if o is richer or (rkw and {k.lower() for k in (o.get("keywords") or [])} <= rkw)]
        if len(same) < 2:
            continue
        survivor = first_published(same, richer)
        for o in same:
            if o is survivor:
                continue
            merge_fields(survivor, o, richer)
            drop(survivor, o, school)

    by_email: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for o in active:
        if id(o) in dropped:
            continue
        em = (o.get("contact_email") or "").strip().lower()
        if em:
            by_email[(o.get("school"), em)].append(o)
    for (school, _em), group in by_email.items():
        if len(group) < 2:
            continue
        # Or a word in common once accents are folded: one directory writes
        # "Renée Dubé" and another "Renee Dube", and no plain-letter token of
        # the first is one of the second's.
        common = (set.intersection(*(_name_tokens(o.get("pi_name")) for o in group))
                  or frozenset.intersection(*(_person_words(o.get("pi_name")) for o in group)))
        if common:
            richer = _pick_richer(group, frozenset())
            survivor = first_published(group, richer)
            for o in group:
                if o is survivor:
                    continue
                merge_fields(survivor, o, richer)
                drop(survivor, o, school)
        else:
            for o in group:
                clear_contact_claim(o)
                nulled_by_school[school] += 1

    # A medical-seed record and a department roster record for one person
    # (``_MEDICAL_SEED_PREFIXES``): same name, and the seed's appointment is
    # the roster's department. The roster is the department's own page,
    # re-observed every run with the address it publishes, so of two ids
    # published together it keeps the person unless the seed record holds
    # more research keywords. The survivor also takes the other record's
    # major labels: the person is in both.
    from .uiuc_faculty import _faculty_specific_keywords
    seeds: dict[tuple, dict] = {}
    rosters: dict[tuple, dict] = {}
    for o in active:
        prefix = _MEDICAL_SEED_PREFIXES.get(o.get("school"))
        if not prefix or id(o) in dropped:
            continue
        dept = (o.get("department") or "").strip()
        nn = _norm_person_name(o.get("pi_name"))
        if dept.startswith(prefix):
            seeds[(o.get("school"), nn, dept[len(prefix):].casefold())] = o
        elif dept.startswith("Department of "):
            rosters[(o.get("school"), nn, dept[len("Department of "):].casefold())] = o
    for key, seed in seeds.items():
        roster = rosters.get(key)
        if roster is None:
            continue
        richer = roster
        if len(_faculty_specific_keywords(seed)) > len(_faculty_specific_keywords(roster)):
            richer = seed
        survivor = first_published([seed, roster], richer)
        loser = seed if survivor is roster else roster
        merge_fields(survivor, loser, richer)
        labels = list((survivor.get("metadata") or {}).get(FACULTY_MAJOR_LABELS_MARKER) or [])
        for label in (loser.get("metadata") or {}).get(FACULTY_MAJOR_LABELS_MARKER) or []:
            if label not in labels:
                labels.append(label)
        survivor.setdefault("metadata", {})[FACULTY_MAJOR_LABELS_MARKER] = labels
        drop(survivor, loser, key[0])

    # One campus login on two of the school's mail domains (x@jh.edu and
    # x@jhmi.edu, x@cs.<school>.edu and x@<school>.edu) under one person's
    # name. Neither half is evidence alone: two professors surnamed Wang hold
    # wang@cs and wang@math, and two people of one name hold different
    # logins. A login built from the name (jdoe, no digit) is no evidence
    # beyond the name either: two professors of one name hold it on two of a
    # university's mail systems, so such a pair also needs a stored fact in
    # common.
    def title_of(o: dict) -> tuple:
        return o.get("school"), tuple(_plain_words((o.get("metadata") or {}).get("faculty_title")))

    title_holders = Counter(title_of(o) for o in active)
    linked: dict[tuple, list] = defaultdict(list)
    for o in active:
        linked[(o.get("school"), _norm_faculty_url(o))].append(o.get("pi_name"))

    def own_page(o: dict) -> bool:
        return _one_person(linked[(o.get("school"), _norm_faculty_url(o))])

    by_login: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for o in active:
        if id(o) in dropped:
            continue
        login = _key_email(o).partition("@")[0]
        if login:
            by_login[(o.get("school"), login)].append(o)
    for (school, login), group in by_login.items():
        if len(group) < 2 or not _one_person([o.get("pi_name") for o in group]):
            continue
        survivor = _pick_richer(listed_first(group), frozenset())
        issued = any(c.isdigit() for c in login)
        held_here = Counter(title_of(o) for o in group)
        for o in group:
            if o is survivor:
                continue
            lone_title = title_holders[title_of(o)] == held_here[title_of(o)]
            if not issued and not _same_person_facts(survivor, o, lone_title):
                continue
            link = o.get("url") if own_page(o) and not own_page(survivor) else None
            merge_fields(survivor, o)
            _take_from_duplicate(survivor, o)
            # The person's own page instead of a page several people share.
            # Once both rows link one page under one spelling of the name,
            # the same-page pass above pairs them whenever the dropped row is
            # listed again: the link moves only if the row kept here is also
            # the one that pass would keep for its content.
            if link and (_norm_person_name(o.get("pi_name")) != _norm_person_name(survivor.get("pi_name"))
                         or _pick_richer([x for x in group if x is survivor or x is o], frozenset()) is survivor):
                survivor["url"] = link
            drop(survivor, o, school)

    by_name: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for o in active:
        if id(o) in dropped or (o.get("contact_email") or "").strip():
            continue
        nn = _norm_person_name(o.get("pi_name"))
        if nn:
            by_name[(o.get("school"), nn)].append(o)
    for (school, _nn), group in by_name.items():
        if len(group) < 2:
            continue
        # Same person (guaranteed same normalized name by the grouping above)
        # sharing ONE profile URL is a single profile linked from several
        # department directories — a UCLA Luskin professor cross-listed under
        # Public Policy + Urban Planning + Social Welfare, or a credential-suffix
        # name variant within one department. One profile URL ⟹ one person, so
        # collapse regardless of department: a genuine joint appointment across
        # peer departments has a DIFFERENT profile URL per department and is left
        # to the umbrella pass below. Keying by name+URL (not department) is what
        # the data-quality gate requires (no two faculty at one URL).
        by_url: dict[str, list[dict]] = defaultdict(list)
        for o in group:
            u = (o.get("url") or o.get("source_url") or "").strip().rstrip("/").lower()
            if u:
                by_url[u].append(o)
        for dgroup in by_url.values():
            if len(dgroup) < 2:
                continue
            richer = _pick_richer(dgroup, frozenset())
            survivor = first_published(dgroup, richer)
            for o in dgroup:
                if o is survivor:
                    continue
                merge_fields(survivor, o, richer)
                drop(survivor, o, school)
        group = [o for o in group if id(o) not in dropped]
        if len(group) < 2:
            continue
        umbrella = _UMBRELLA_DEPTS.get(school, frozenset())
        if not umbrella:
            continue
        umbrella_recs = [o for o in group if o.get("department") in umbrella]
        specific_recs = [o for o in group if o.get("department") not in umbrella]
        # Only the umbrella listing is redundant. Genuine joint appointments
        # across peer departments (Interactive Computing + City & Regional
        # Planning) both stay — the umbrella record and the richer specific
        # home record are one listing, under the id published first.
        if not umbrella_recs or not specific_recs:
            continue
        richer = _pick_richer(specific_recs, umbrella)
        same = [*umbrella_recs, richer]
        survivor = first_published(same, richer)
        for o in same:
            if o is survivor:
                continue
            merge_fields(survivor, o, richer)
            drop(survivor, o, school)

    # Drop inactive tombstones that duplicate a surviving ACTIVE record. The
    # passes above only dedupe active faculty, but the DQ gate counts inactive
    # ones too (a person "shown twice" is judged on the whole corpus). When a
    # partial re-scrape deactivates one department's listing while the same
    # professor stays active under another, the stale tombstone and the live
    # record collide on the gate's (school, email) / (school, url, name) keys.
    # The tombstone is superseded — the person is live elsewhere — so dropping
    # it never removes a shown record; a published one stays, pointing at it.
    kept_active = [o for o in active if id(o) not in dropped]
    live_email_keys = {
        (o.get("school"), (o.get("contact_email") or "").strip().lower()): o
        for o in kept_active if (o.get("contact_email") or "").strip()
    }
    live_url_name_keys = {
        (o.get("school"), _norm_faculty_url(o), _norm_person_name(o.get("pi_name"))): o
        for o in kept_active if _norm_faculty_url(o) and _norm_person_name(o.get("pi_name"))
    }
    # Rows the passes above dropped: one this run minted is deleted and a
    # published one is archived with a pointer of its own, so a row archived
    # under either (in an earlier run, or in this one by
    # deactivate_stale_faculty's ``archived_moved``) follows it to the row
    # that is kept. A saved id is followed through one pointer only.
    moved = {o.get("id"): o for o, _, _ in dropped.values()}
    for o in opps:
        if id(o) in dropped or _is_active_faculty(o) or o.get("source_type") != "faculty_research":
            continue
        school = o.get("school")
        em = (o.get("contact_email") or "").strip().lower()
        url, nn = _norm_faculty_url(o), _norm_person_name(o.get("pi_name"))
        by_email = live_email_keys.get((school, em)) if em else None
        by_url_name = live_url_name_keys.get((school, url, nn)) if url and nn else None
        if by_email is not None or by_url_name is not None:
            # A tombstone's sighting is still the person's, its retirement is
            # not; _carry_sighting refuses another person's row on a shared inbox.
            _carry_sighting(by_url_name or by_email, o, pages)
            drop(by_url_name or by_email, o, school)
        elif (o.get("metadata") or {}).get("duplicate_of") in moved:
            drop(moved[o["metadata"]["duplicate_of"]], o, school)

    remove, removed_by_school, archived_by_school = settle_dropped_rows(
        dropped, published_ids, today, archived)
    kept = [o for o in opps if id(o) not in remove]
    return {
        "kept": kept,
        "removed_by_school": dict(removed_by_school),
        "archived_by_school": dict(archived_by_school),
        "nulled_by_school": dict(nulled_by_school),
    }


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _key_email(rec: dict) -> str:
    return (rec.get("contact_email") or "").strip().lower()


def _key_url(rec: dict) -> str:
    return (rec.get("url") or "").strip().lower()


def _listing_urls(school: dict) -> set[str]:
    """Directory/listing URLs — shared by everyone in a department, so never a
    person de-dup key. A linkless card stores its department's listing URL (so
    the record still has a usable ``url``); the joint-appointment de-dup, which
    is meant to catch one person's *profile* URL appearing under two departments,
    must ignore these or it would collapse a whole linkless directory to one row.
    """
    urls: set[str] = set()
    for dept in school.get("departments", []):
        v = (dept.get("directory_url") or "").strip().lower()
        if v:
            urls.add(v)
        for block in ("scrape", "api", "ajax", "algolia", "faculty180", "cola", "json_dir"):
            cfg = dept.get(block)
            if isinstance(cfg, dict):
                if alternate := cfg.get("supplemental_roster"):
                    urls.add(alternate["url"].strip().lower())
                for page in cfg.get("extra_urls", []):
                    url = page["url"] if isinstance(page, dict) else page
                    urls.add(url.strip().lower())
                for k in ("url", "base"):
                    v = (cfg.get(k) or "").strip().lower()
                    if v:
                        urls.add(v)
    return urls


def _join_slug(url: str) -> str:
    """Last non-empty path segment of a profile URL, lowercased — the join key."""
    path = re.sub(r"[?#].*$", "", (url or "").strip().lower()).rstrip("/")
    return path.rsplit("/", 1)[-1] if "/" in path else path


def _join_lab_cards(cfg: dict, specs: list[dict]) -> None:
    """Read a lab description only from a card that links and names the same PI."""
    from .ucb_common import fetch_soup

    source = cfg["url"]
    soup = fetch_soup(source)
    if soup is None or getattr(soup, "_ofe_final_url", None) != source:
        return
    observed_at = getattr(soup, "_ofe_observed_at", None)
    if not observed_at:
        return
    descriptions: dict[tuple[str, str], set[str]] = defaultdict(set)
    for card in soup.select(cfg["lab_cards"]):
        persons = card.select(cfg["pi_link"])
        description = card.select_one(cfg["lab_description"])
        if len(persons) != 1 or description is None:
            continue
        target = _page_link(source, persons[0].get("href") or "")
        area = " ".join(description.stripped_strings)
        target_key = canonical_profile_url(target)
        name = _identity(persons[0].get_text(" ", strip=True))
        if (target_key and name and urlsplit(target).netloc == urlsplit(source).netloc
                and 0 < len(area) <= 300):
            descriptions[(target_key, name)].add(area)
    if not descriptions:
        return
    for person in specs:
        if person.get("research_areas") or person.get("keywords"):
            continue
        # A successfully read index that no longer binds this PI's summary
        # withdraws the previous index claim. A failed fetch carries no check.
        person["_checked_research_index"] = source
        key = (canonical_profile_url(person.get("url")), _identity(person.get("name")))
        areas = descriptions.get(key, set())
        if len(areas) == 1:
            person["research_areas"] = next(iter(areas))
            person["_research_areas_source_url"] = source
            person["_research_areas_observed_at"] = observed_at


def _apply_research_join(dept: dict, specs: list[dict]) -> None:
    """Fill research areas from one shared page keyed by each person's slug/name.

    Some departments keep research areas only on a single aggregator page (a
    "research interests" index, or the directory listing itself when the roster
    is fetched via API) rather than on each profile. A ``research_join`` block
    fetches that page once and maps key -> areas (accumulated across repeats — a
    person may appear under several headings), then fills ``research_areas`` for
    any matching spec that has none. One fetch per department: refresh-safe, no
    per-profile crawl. ``key`` is "slug" (matched against each spec's profile
    URL) or "name"; ``item_re`` needs named groups ``key`` and ``areas``.
    """
    import html as _html

    cfg = dept.get("research_join")
    if not cfg:
        return
    if cfg.get("bu_provost_homepage"):
        from .bu_questrom_research import read_research

        read_research(specs)
        return
    if "lab_cards" in cfg:
        _join_lab_cards(cfg, specs)
        return
    try:

        from .ucb_common import HEADERS
    except Exception:  # noqa: BLE001
        return
    key_kind = cfg.get("key", "slug")

    def _norm(raw: str) -> str:
        if key_kind == "email":
            # HR/export feeds keyed by work email — the one identifier both
            # sides carry verbatim (UCSD Math's export feed).
            return (raw or "").strip().lower()
        if key_kind != "name":
            return _join_slug(raw)
        # Order-insensitive name key: aggregators often list "Last, First"
        # while the roster spec holds "First Last" — sorting the tokens makes
        # both hash to the same key. Single-letter tokens (middle initials,
        # present on one side only) are dropped for the same reason.
        toks = [t for t in re.findall(r"[a-z]+", _html.unescape(raw or "").lower())
                if len(t) > 1]
        return "".join(sorted(toks))

    mapping: dict[str, list[str]] = {}
    url, next_re = cfg["url"], cfg.get("next_re")
    for _hop in range(cfg.get("max_pages", 12)):
        try:
            resp = _ask("get", url, headers=HEADERS, timeout=25)
            resp.raise_for_status()
            page = resp.text
        except Exception:  # noqa: BLE001
            break
        for m in re.finditer(cfg["item_re"], page, re.I | re.S):
            gd = m.groupdict()
            key = _norm(gd.get("key", ""))
            areas = _html.unescape(re.sub(
                r"\s+", " ", _HTML_TAG_RE.sub(" ", _BR_RE.sub("; ", gd.get("areas", "") or "")))).strip()
            if key and areas:
                mapping.setdefault(key, []).append(areas)
        # Paginated aggregators (Drupal JSON:API "links.next") expose the next
        # page's URL in the body; single-page joins simply have no next_re.
        if not next_re:
            break
        nm = re.search(next_re, page)
        if not nm:
            break
        url = (nm.group(1).encode().decode("unicode_escape")
               .replace("\\/", "/").replace("&amp;", "&"))
    if not mapping:
        return
    for sp in specs:
        if sp.get("research_areas") or sp.get("keywords"):
            continue
        raw = {"name": sp.get("name", ""), "email": sp.get("email", "")}.get(
            key_kind, sp.get("url", ""))
        key = _norm(raw)
        if key and key in mapping:
            sp["research_areas"] = "; ".join(mapping[key])


# ---------------------------------------------------------------------------
# Purdue College of Agriculture directory API (deep mode, lazy HTTP deps)
# ---------------------------------------------------------------------------
#
# Purdue's College of Agriculture serves every department's directory from one
# React SPA backed by a public POST endpoint that returns the whole college's
# roster as structured JSON. A department config opts in with a ``coa_api`` block:
#
#     "coa_api": {"dept_id": 10}          # department id from the ListDepartment API
#
# One POST returns all ~2100 CoA people; the roster is cached per organization
# (all nine departments share it) and filtered to the department's Faculty-
# classified members client-side — no server-side department filter exists. Names
# are pre-split (FirstName/LastName), the public email + rank ride each record, and
# the per-person profile page is ``ag.purdue.edu/directory/<alias>``. A ladder gate
# keeps professorial faculty (the "Faculty" classification also carries the odd
# extension/administrative title).

_COA_BASE = "https://ag.purdue.edu"
_COA_LADDER = {"require": r"\bprof",
               "drop": r"\bemerit|\badjunct|\bvisiting|\bcourtesy|\blecturer|\binstructor|\bpostdoc"}
_COA_ROSTER_CACHE: dict[str, list] = {}


def _coa_roster(org: str) -> list:
    """Fetch (and cache per org) the full College of Agriculture roster."""
    if org in _COA_ROSTER_CACHE:
        return _COA_ROSTER_CACHE[org]
    try:

        from .ucb_common import HEADERS
    except Exception:  # noqa: BLE001
        return []
    rows: list = []
    try:
        resp = _ask("post",
            f"{_COA_BASE}/api/pi/2021/api/Directory/ListStaffDirectory",
            # The API 500s on the default Accept: text/html — force JSON.
            headers={**HEADERS, "Content-Type": "application/x-www-form-urlencoded",
                     "Accept": "application/json"},
            data={"organization": org, "page": 1, "pageSize": 5000}, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, dict) and isinstance(data.get("Data"), list):
            rows = data["Data"]
    except Exception as e:  # noqa: BLE001 — degrade to [] like fetch_soup
        logger.warning("faculty_graph: CoA roster fetch failed for %s: %s", org, e)
    _COA_ROSTER_CACHE[org] = rows
    return rows


def _fetch_coa_api(dept: dict) -> list[dict]:
    """Best-effort Purdue College of Agriculture fetch (opt-in via ``coa_api``).

    Filters the cached college roster to this department's Faculty-classified
    members and lands them name + rank + public email + profile URL.
    """
    cfg = dept.get("coa_api")
    if not cfg:
        return []
    org = cfg.get("organization", "CoA")
    dept_id = cfg.get("dept_id")
    lf = cfg.get("ladder_filter", _COA_LADDER)
    specs: list[dict] = []
    for rec in _coa_roster(org):
        if not isinstance(rec, dict):
            continue
        # Keep only records with a Faculty-classified membership in this dept.
        if not any(isinstance(d, dict) and d.get("Id") == dept_id
                   and (d.get("ClassificationId") == 4
                        or d.get("classification") == "Faculty")
                   for d in (rec.get("DepartmentList") or [])):
            continue
        name = " ".join(p for p in ((rec.get("FirstName") or "").strip(),
                                     (rec.get("LastName") or "").strip()) if p)
        if not name:
            continue
        title = _wp_text(rec.get("Title") or "") or ""
        if not _passes_ladder(title, lf):
            continue
        alias = (rec.get("stralias") or "").strip()
        url = f"{_COA_BASE}/directory/{alias}" if alias else ""
        email = (rec.get("Email") or "").strip() or None
        specs.append(faculty(name, title=title, url=url, email=email))
    return specs


# ---------------------------------------------------------------------------
# Purdue Polytechnic Institute directory (Drupal JSON:API, deep mode)
# ---------------------------------------------------------------------------
#
# Purdue Polytechnic serves every school's directory from one Drupal JSON:API
# feed: ``node--directory`` (a department page) -> field_directory_section
# (paragraphs) -> field_person (``user--user`` entities) -> field_research_interests
# (taxonomy terms). A department config opts in with a ``poly_api`` block:
#
#     "poly_api": {"node_title": "SOET Directory"}
#
# One include-expanded request returns every school; the feed is cached and the
# target department located by its node title, then its people resolved through the
# relationship chain. Users carry display_name + field_job_title + public ``mail`` +
# a ``/profile`` path + research-interest terms, so records land emailed + titled +
# keyworded. A ladder gate keeps professorial faculty.

_POLY_BASE = "https://polytechnic.purdue.edu"
_POLY_URL = (_POLY_BASE + "/jsonapi/node/directory"
             "?include=field_directory_section.field_person,"
             "field_directory_section.field_person.field_research_interests")
_POLY_LADDER = {"require": r"\bprofessor\b",
                "drop": r"\bemerit|\badjunct|\bvisiting|\blecturer|\binstructor"}
_POLY_FEED_CACHE: dict = {}


def _poly_feed() -> dict:
    """Fetch (and cache) the Polytechnic JSON:API directory feed."""
    if "d" in _POLY_FEED_CACHE:
        return _POLY_FEED_CACHE["d"]
    data: dict = {}
    try:

        from .ucb_common import HEADERS
        resp = _ask("get", _POLY_URL, headers={**HEADERS, "Accept": "application/vnd.api+json"},
                            timeout=45)
        resp.raise_for_status()
        j = resp.json()
        if isinstance(j, dict):
            data = j
    except Exception as e:  # noqa: BLE001 — degrade to {} like fetch_soup
        logger.warning("faculty_graph: Polytechnic feed fetch failed: %s", e)
    _POLY_FEED_CACHE["d"] = data
    return data


def _fetch_poly_jsonapi(dept: dict) -> list[dict]:
    """Best-effort Purdue Polytechnic fetch (opt-in via ``poly_api``).

    Locates the department's ``node--directory`` by title and resolves its people
    through field_directory_section -> field_person, landing them name + rank +
    public email + profile URL + research-interest keywords.
    """
    cfg = dept.get("poly_api")
    if not cfg:
        return []
    feed = _poly_feed()
    data = feed.get("data") or []
    if not data:
        return []
    lut = {(o.get("type"), o.get("id")): o
           for o in (feed.get("included") or []) if isinstance(o, dict)}

    def rel(obj, field):
        r = (obj.get("relationships", {}).get(field, {}) or {}).get("data")
        return (r if isinstance(r, list) else [r]) if r else []

    node = next((n for n in data if isinstance(n, dict)
                 and n.get("attributes", {}).get("title") == cfg.get("node_title")), None)
    if node is None:
        return []
    lf = cfg.get("ladder_filter", _POLY_LADDER)
    specs: list[dict] = []
    seen: set = set()
    for sec in rel(node, "field_directory_section"):
        para = lut.get((sec.get("type"), sec.get("id")))
        if not para:
            continue
        for pu in rel(para, "field_person"):
            u = lut.get((pu.get("type"), pu.get("id")))
            if not u or u.get("id") in seen:
                continue
            seen.add(u.get("id"))
            a = u.get("attributes", {})
            name = (a.get("display_name")
                    or " ".join(p for p in ((a.get("field_first_name") or "").strip(),
                                            (a.get("field_last_name") or "").strip()) if p))
            if not name:
                continue
            title = _wp_text(a.get("field_job_title") or "") or ""
            if not _passes_ladder(title, lf):
                continue
            alias = (a.get("path") or {}).get("alias") or ""
            url = f"{_POLY_BASE}{alias}" if alias else ""
            email = (a.get("mail") or "").strip() or None
            kws: list[str] = []
            for t in rel(u, "field_research_interests"):
                term = lut.get((t.get("type"), t.get("id")))
                nm = term.get("attributes", {}).get("name") if term else None
                if nm:
                    kws.append(nm)
            specs.append(faculty(name, title=title, url=url, email=email,
                                 keywords=list(dict.fromkeys(kws))[:8]))
    return specs


# ---------------------------------------------------------------------------
# JHU Krieger central faculty directory (one TablePress table, deep mode)
# ---------------------------------------------------------------------------
#
# Johns Hopkins' Krieger School serves its entire faculty from ONE TablePress
# table (``#tablepress-54`` at krieger.jhu.edu/people/faculty-directory/) — four
# columns: Name ("Last, First"), Department, Title, Email (public mailto), ~836
# rows all emailed. DataTables detaches off-page rows from the DOM, so the
# generic render+_parse_cards path cannot read it; a headless Chromium session
# asks the DataTables JS API for all rows. A department config opts in with:
#
#     "krieger_table": {"department": "<exact Department-column string>",
#                       "ladder_filter": {"require": ..., "drop": ...}}
#
# The table is fetched ONCE per refresh (cached) and sliced for every KSAS dept.
# HEADLESS ONLY — never a visible/headful browser on a user machine.
#
# The browser is there for the table's JavaScript and for nothing else: a
# site that refuses the plain request (krieger.jhu.edu answers 403 with
# ``cf-mitigated: challenge``) is not read, as in ``_render_soup``, and
# neither is a page on which the browser itself is shown the challenge.

_KRIEGER_URL = "https://krieger.jhu.edu/people/faculty-directory/"
_KRIEGER_CACHE: dict = {}


def _krieger_rows() -> list:
    """Fetch (and cache) all Krieger directory rows via headless Chromium + the
    DataTables JS API. Each row is a list of 4 cell-HTML strings.

    No rows, and ``_KRIEGER_CACHE["failure"]`` says why, when the site refuses
    the plain request or the browser's own, when the browser is shown a
    challenge page, and when the browser itself fails before it has read the
    table.
    """
    if "rows" in _KRIEGER_CACHE:
        return _KRIEGER_CACHE["rows"]
    rows: list = []
    _KRIEGER_CACHE["rows"] = rows
    if robots_disallowed(_KRIEGER_URL):
        return rows
    with observe_fetch_failure() as refusal:
        if _render_refused(_KRIEGER_URL):
            _KRIEGER_CACHE["failure"] = refusal["reason"]
            return rows
    try:
        from playwright.sync_api import sync_playwright

        from .ucb_common import HEADERS
    except ImportError:
        _KRIEGER_CACHE["failure"] = "rendered_directory_unavailable"
        return rows
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)  # headless ONLY
            try:
                page = browser.new_context(user_agent=HEADERS["User-Agent"]).new_page()
                response = page.goto(_KRIEGER_URL, wait_until="domcontentloaded", timeout=60000)
                with observe_fetch_failure() as refusal:
                    if _navigation_refused(_KRIEGER_URL, response) or _challenge_shown(_KRIEGER_URL, _loaded_html(page)):
                        _KRIEGER_CACHE["failure"] = refusal["reason"]
                        return rows
                found = page.evaluate(
                    "() => (window.jQuery && jQuery('#tablepress-54').length)"
                    " ? jQuery('#tablepress-54').DataTable().rows().data().toArray() : []")
                if isinstance(found, list):
                    rows.extend(found)
            finally:
                browser.close()
    except Exception as e:  # noqa: BLE001 — never raise, like fetch_soup; keep what was read
        logger.warning("faculty_graph: Krieger directory fetch failed: %s", e)
        if not rows:
            # A challenge already recorded stays the reason when the browser
            # then fails to close.
            _KRIEGER_CACHE.setdefault("failure", "rendered_directory_unavailable")
    return rows


def _fetch_krieger_table(dept: dict) -> list[dict]:
    """Best-effort JHU Krieger fetch (opt-in via ``krieger_table``): filter the
    cached central table to this department and land name + rank + email."""
    cfg = dept.get("krieger_table")
    if not cfg:
        return []
    import html as _html
    want = cfg.get("department", "")
    lf = cfg.get("ladder_filter")

    def cell(h: str) -> str:
        return _html.unescape(_HTML_TAG_RE.sub(" ", h or "")).strip()

    specs: list[dict] = []
    rows = _krieger_rows()
    if not rows and _ACTIVE_COVERAGE is not None and (failure := _KRIEGER_CACHE.get("failure")):
        _ACTIVE_COVERAGE["_directory_fetch_failure"] = failure
    for row in rows:
        if not isinstance(row, list | tuple) or len(row) < 4:
            continue
        if cell(row[1]) != want:
            continue
        name = _flip_name(re.sub(r"\s+", " ", cell(row[0])))
        title = cell(row[2]) or ""
        if not _passes_ladder(title, lf):
            continue
        email = _clean_email(row[3] or "") or _clean_email(cell(row[3]))
        specs.append(faculty(name, title=title, url=_KRIEGER_URL, email=email))
    return specs


_SITEMAP_LOC_RE = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>", re.I)


def _sitemap_collect(cfg: dict) -> list[str]:
    """Gather page URLs from a division's sitemap(s), following nested indexes.

    Many modern faculty directories are JS/search grids with no scrapeable
    listing, but the site's sitemap enumerates every ``/faculty/<slug>`` profile
    page. This walks the configured sitemap URLs (or a ``sitemap_pages`` template
    for paginated sitemaps), following nested ``<loc>``-of-sitemaps one level, and
    returns the page URLs matching ``include`` (minus ``exclude``). ``render:
    True`` fetches the sitemap through the headless browser; one whose host
    refuses the plain request is not read.

    Divisions with no XML sitemap but a rendered "all faculty" listing instead set
    ``list_pages`` (or ``list_pages_template`` for pagination): each HTML page is
    fetched (``list_render`` toggles headless) and its ``<a href>`` profile links
    harvested through the same ``include``/``exclude`` filter.
    """
    render = cfg.get("render", False)

    def refused(reason: str | None) -> None:
        if reason and _ACTIVE_COVERAGE is not None:
            _ACTIVE_COVERAGE["_directory_fetch_failure"] = reason

    def fetch_xml(u: str) -> str:
        if render:
            with observe_fetch_failure() as refusal:
                s = _render_soup(u, wait_until="domcontentloaded", settle_ms=2500)
            refused(refusal.get("reason"))
            return str(s) if s is not None else ""
        try:
            from .ucb_common import fetch_soup
            s = fetch_soup(u)
            return str(s) if s is not None else ""
        except Exception:  # noqa: BLE001
            return ""

    maps = list(cfg.get("sitemaps", []))
    pages = cfg.get("sitemap_pages")
    if pages:
        tmpl, start, end = pages
        maps += [tmpl.format(n=n) for n in range(start, end + 1)]
    include = re.compile(cfg["include"], re.I) if cfg.get("include") else None
    exclude = re.compile(cfg["exclude"], re.I) if cfg.get("exclude") else None
    urls: list[str] = []
    # HTML listing pages: harvest <a href> profile links directly (for divisions
    # with no XML sitemap but a rendered "all faculty" page — NU Law, JHU Education).
    list_pages = cfg.get("list_pages", [])
    lp_pages = cfg.get("list_pages_template")
    if lp_pages:
        tmpl, start, end = lp_pages
        list_pages = list(list_pages) + [tmpl.format(n=n) for n in range(start, end + 1)]
    if list_pages:
        lp_render = cfg.get("list_render", render)
        for lp in list_pages:
            if lp_render:
                with observe_fetch_failure() as refusal:
                    s = _render_soup(lp, wait_until="domcontentloaded", settle_ms=cfg.get("list_settle", 5000))
                refused(refusal.get("reason"))
            else:
                try:
                    from .ucb_common import fetch_soup
                    s = fetch_soup(lp)
                except Exception:  # noqa: BLE001
                    s = None
            if s is None:
                continue
            for a in s.select("a[href]"):
                full = _page_link(lp, a.get("href", ""))
                full = full.split("#")[0]
                if include and not include.search(full):
                    continue
                if exclude and exclude.search(full):
                    continue
                urls.append(full)
    seen_maps: set[str] = set()
    queue = list(maps)
    while queue and len(seen_maps) < 60:
        m = queue.pop(0)
        if m in seen_maps:
            continue
        seen_maps.add(m)
        for loc in _SITEMAP_LOC_RE.findall(fetch_xml(m)):
            if loc.endswith((".xml", ".xml.gz")):
                # nested sitemap index — follow only obviously-relevant children
                if include and include.search(loc):
                    queue.append(loc)
                continue
            if include and not include.search(loc):
                continue
            if exclude and exclude.search(loc):
                continue
            urls.append(loc)
    # de-dupe, preserve order
    out, seen = [], set()
    for u in urls:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def _fetch_sitemap_directory(dept: dict) -> list[dict]:
    """Best-effort fetch (opt-in via ``sitemap``): enumerate profile URLs from the
    site's sitemap, then fetch each profile and extract name / rank / email.

    The escape hatch for JS/search-grid directories (Medill, JHU Carey) whose
    listing exposes no cards but whose sitemap lists every profile page. Each
    profile is fetched (curl, or headless when ``profile_render``) and parsed with
    the ``selectors`` block (``name`` / ``title`` / ``email``); ``ladder_filter``
    gates on the parsed rank. ``cap`` bounds the profile fetches (a safety valve
    for very large directories); when it truncates, the drop is logged.
    """
    cfg = dept.get("sitemap")
    if not cfg:
        return []
    try:
        from .ucb_common import fetch_soup
    except Exception:  # noqa: BLE001
        return []
    urls = _sitemap_collect(cfg)
    if not urls:
        logger.info("faculty_graph: sitemap yielded no profile URLs for %s", dept.get("short"))
        return []
    cap = cfg.get("cap")
    if cap and len(urls) > cap:
        logger.warning("faculty_graph: %s sitemap capped %d -> %d profiles (dropped %d)",
                        dept.get("short"), len(urls), cap, len(urls) - cap)
        urls = urls[:cap]
    sel = cfg.get("selectors", {})
    name_sel, title_sel, email_sel = sel.get("name"), sel.get("title"), sel.get("email")
    lf = cfg.get("ladder_filter")
    prof_render = cfg.get("profile_render", cfg.get("render", False))
    # A longer settle gives a slow profile time to hydrate. It was set for
    # publichealth.jhu.edu to wait out a challenge; a challenged page is no
    # longer read.
    settle = cfg.get("render_settle", 3500)
    import time
    throttle = cfg.get("throttle", 0.0)
    specs: list[dict] = []
    refused = None
    read = 0
    for u in urls:
        if _source_budget_spent():
            break
        if prof_render:
            with observe_fetch_failure() as refusal:
                soup = _render_soup(u, expect_selector=name_sel, settle_ms=settle)
            refused = refused or refusal.get("reason")
        else:
            soup = fetch_soup(u)
        if soup is None:
            continue
        read += 1
        n_el = soup.select_one(name_sel) if name_sel else None
        name = re.sub(r"\s+", " ", n_el.get_text(" ", strip=True)).strip() if n_el else ""
        if not name or not profile_page_matches_person(
            soup,
            name,
            identity_selectors=name_sel,
        ):
            continue
        title = ""
        if title_sel:
            t_el = soup.select_one(title_sel)
            if t_el and t_el.get_text(strip=True):
                title = t_el.get_text(" ", strip=True)
        if not _passes_ladder(title, lf):
            continue
        email = None
        if email_sel:
            e_el = soup.select_one(email_sel)
            if e_el is not None:
                raw = e_el.get("href") if e_el.has_attr("href") else e_el.get_text(" ", strip=True)
                email = _clean_email(raw)
        # The profile page is already fetched, so a research selector costs
        # nothing extra: ``research_items`` collects clean atomic chips (e.g.
        # Northwestern Law's "Areas of Expertise" <li> list), ``research`` reads
        # a single labelled block. Absent on a profile, both yield nothing.
        research, r_kws = "", []
        if sel.get("research_items"):
            r_kws = _clean_selector_items(soup, sel["research_items"])
        elif sel.get("research"):
            r_el = soup.select_one(sel["research"])
            research = r_el.get_text(" ", strip=True) if r_el else ""
        spec = faculty(name, title=title, url=u, email=email,
                       research_areas=research, keywords=r_kws)
        # Every sitemap record is parsed from the person's own fetched page.
        spec["_verification_scope"] = "profile"
        specs.append(spec)
        if throttle:
            time.sleep(throttle)
    if not read and refused and _ACTIVE_COVERAGE is not None:
        # The sitemap was served and no profile was: a failed read under the
        # site's answer, not a roster with nobody on it.
        _ACTIVE_COVERAGE["_directory_fetch_failure"] = refused
    return specs


# An attesting roster: another official list of a unit's faculty (a college
# catalogue's department page) that names people and carries no profile link
# or address. Read only when the unit's own read failed, it can say a stored
# person is still listed; it mints no row and retires nobody.
_EDITION_YEARS = re.compile(r"\b(20\d\d)\s*[-–—]\s*(20\d\d)\b")
# A bold line that is a group's heading rather than a person.
_ROSTER_HEADING_WORD = re.compile(
    r"\b(?:professors?|lecturers?|instructors?|faculty|emerit\w*|staff|fellows?|associates|scientists?"
    r"|researchers?|support|leave|memori\w*|adjuncts?|visiting|scholars?|affiliat\w*|postdoc\w*|members?)\b",
    re.IGNORECASE)
_ROSTER_BLOCKS = frozenset({"p", "li", "div", "ul", "ol", "section", "td", "tr", "table", "blockquote", "pre"})
_ROSTER_HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")


def _edition_in_force(label: str, today: date) -> str | None:
    """The academic year a catalogue states ("2026-2027") while it is the
    year in progress: 1 June of its first year to 31 August of its second.
    None for an edition not rolled over or yet to start, and for a page that
    states none: a list drawn up for another year says nothing about today."""
    found = _EDITION_YEARS.search(label or "")
    if not found:
        return None
    first, second = int(found[1]), int(found[2])
    if second != first + 1 or not date(first, 6, 1) <= today <= date(second, 8, 31):
        return None
    return f"{first}-{second}"


def _roster_lines(container, rules: bool = True) -> list[tuple[str, list[tuple[bool, str]]]]:
    """A hand-edited faculty list as lines: ``("head", ...)`` for a heading,
    else ``("line", [(bold, text), ...])`` for the text between two breaks
    (a ``<br>``, a newline inside ``<pre>``, or the edge of a paragraph, list
    item or block). With ``rules``, a rule (``<hr>``) between two lines is a
    heading below the tag headings that says nothing: what follows it is set
    apart, and it does not say as what. One that cuts a line is not read: the
    two halves can be a name and its own rank."""
    from bs4 import NavigableString, Tag

    lines: list[tuple[str, list[tuple[bool, str]]]] = []
    current: list[tuple[bool, str]] = []

    def flush() -> None:
        if any(text.strip() for _, text in current):
            lines.append(("line", [(bold, " ".join(text.split())) for bold, text in current if text.strip()]))
        current.clear()

    def walk(node, bold: bool, pre: bool = False) -> None:
        for child in node.children:
            if isinstance(child, NavigableString):
                if type(child) is NavigableString:
                    for n, piece in enumerate(str(child).split("\n") if pre else [str(child)]):
                        if n:
                            flush()
                        current.append((bold, piece))
            elif isinstance(child, Tag):
                if child.name in _ROSTER_HEADINGS:
                    flush()
                    lines.append(("head", [(False, child.name), (False, " ".join(child.get_text(" ").split()))]))
                elif child.name == "br":
                    flush()
                elif child.name == "hr":
                    if rules and not any(text.strip() for _, text in current):
                        flush()
                        lines.append(("head", [(False, "h7"), (False, "")]))
                elif child.name in _ROSTER_BLOCKS:
                    flush()
                    walk(child, bold, pre or child.name == "pre")
                    flush()
                elif child.name not in ("script", "style"):
                    walk(child, bold or child.name in ("strong", "b"), pre)

    walk(container, False)
    flush()
    return lines


def _roster_name(text: str) -> tuple[str, str]:
    """``(name, the rest)`` of a list line: "· Dana Ellis (on leave)",
    "Dana Ellis, Professor of Music", "Dana Ellis - Chair". A parenthesis is
    lifted out before the comma is looked for: "Dana Ellis (Music, History)"."""
    text = re.sub(r"^[\s\u00a0·•.*–—-]+", "", text)
    notes = " ".join(re.findall(r"\(([^)]*)\)", text))
    head, _, rest = re.sub(r"\([^)]*\)", " ", text).partition(",")
    head, _, suffix = head.partition(" - ")
    return _clean_name(" ".join(head.split())), " ".join(f"{notes} {suffix} {rest}".split())


def _listed_people(container, bold_names: bool = False) -> list[tuple[tuple[str, ...], str, str]]:
    """``(headings, name, rank text)`` for each person a faculty list names:
    the headings above them, outermost first (an empty heading tag is one, and
    says nothing). The layouts are hand-edited, so a line that does not read
    as a person is left out rather than guessed at. Where names are plain, a
    short one in plain text that carries a group word ("Emeriti", "Visiting
    Faculty") may be a group's label, so it is a heading that says nothing; a
    sentence is not one. A rank is read from the person's own line, or from
    the line after a bold name; a plain name with its rank on the next line (a
    layout neither catalogue uses) has that rank read as such a label.

    ``bold_names`` says the list prints each name in bold on a line of its
    own. Without it such a line is always a group's heading. With it each
    entry states its own title in plain text below the name, and a plain line
    cannot be told from one: none is read as a label, and no rule is read
    either, since one can stand between a name and its title."""
    people: list[tuple[tuple[str, ...], str, str]] = []
    heads: dict[str, str] = {}
    section: tuple[str, ...] = ()
    lines = _roster_lines(container, rules=not bold_names)
    i = 0
    while i < len(lines):
        kind, parts = lines[i]
        i += 1
        if kind == "head":
            level, text = parts[0][1], parts[1][1]
            heads = {k: v for k, v in heads.items() if k < level}
            heads[level] = text
            section = tuple(heads[k] for k in sorted(heads))
            continue
        bold = " ".join(text for is_bold, text in parts if is_bold)
        plain = " ".join(text for is_bold, text in parts if not is_bold)
        if bold and not plain and (not bold_names or _ROSTER_HEADING_WORD.search(bold)
                                   or not 2 <= len(_roster_name(bold)[0].split()) <= 6):
            # "Professors" in bold on a line of its own: a heading with no
            # tag. Where names are bold, one that carries a group word or is
            # too short or too long to be a name. It sits below the tag
            # headings, which still say what group its people are in.
            heads["h7"] = bold
            section = tuple(heads[k] for k in sorted(heads))
            continue
        if bold:
            # A bold name, its rank on the same line or the next.
            name, rest = _roster_name(bold)
            rank = f"{rest} {plain}".strip()
            if not plain and i < len(lines) and lines[i][0] == "line" and not any(b for b, _ in lines[i][1]):
                rank = f"{rest} {' '.join(text for _, text in lines[i][1])}".strip()
                i += 1
        else:
            name, rank = _roster_name(plain)
        if _is_person_name(name) and 2 <= len(name.split()) <= 6 and not _ROSTER_HEADING_WORD.search(name):
            people.append((section, name, rank))
        elif (not bold and not bold_names and _ROSTER_HEADING_WORD.search(plain)
              and len(plain.split()) <= 6 and not plain.endswith((".", "!", "?"))):
            # Its words are not trusted to name the group: the group above
            # has ended and none is stated.
            heads["h7"] = ""
            section = tuple(heads[k] for k in sorted(heads))
    return people


def _stored_active_rows(school: dict) -> dict[str, list[dict]]:
    """The school's active stored rows by unit (the id's unit, lowercase)."""
    prefix = f"faculty-{school['id_prefix']}-"
    by_unit: dict[str, list[dict]] = defaultdict(list)
    for row in _stored_corpus():
        row_id = row.get("id")
        if isinstance(row_id, str) and row_id.startswith(prefix) and _is_active_faculty(row):
            unit, _, digest = row_id[len(prefix):].rpartition("-")
            if unit and re.fullmatch(r"[0-9a-f]{8}", digest):
                by_unit[unit].append(row)
    return by_unit


def _attesting_now() -> datetime:
    """The moment an attesting roster is read (UTC, no zone): it decides which
    edition is the year in progress and dates the rows the list names."""
    return datetime.now(UTC).replace(tzinfo=None)


def _attesting_page(url: str):
    """One page of an attesting roster: a plain request, held to robots.txt."""
    from .ucb_common import fetch_soup

    return fetch_soup(url)


def _attested_rows(dept: dict, stored: list[dict]) -> list[dict]:
    """Copies of the unit's stored rows that its attesting roster names today,
    each with the day and the list that names it. Nothing else on a copy is
    changed here: the list states a name and a rank group, and the row's page,
    address and research were not read.

    A stored person is named when exactly one spelling the list places under
    its ladder is theirs (``_one_person``), it is no other stored person's as
    well, and no other spelling that fits them stands, on any of the list's
    pages, where the list states no group for it: below a heading that says
    nothing, or under a ladder heading with another heading between. Such a
    spelling names nobody itself; it only withholds. A page that does not
    state the academic year in progress names nobody."""
    cfg = dept["attesting_roster"]
    today = _attesting_now()
    ladder = cfg["ladder_filter"]
    listed: list[tuple[str, str, str]] = []
    read = None
    unplaced: dict = {}
    # ``throttle`` spaces the list's pages out: every unit of a school asks the same host.
    throttle = cfg.get("throttle", 0)
    for url in cfg["urls"]:
        # Before the run clock: a page that is not asked for costs it nothing.
        if refused := refusal_on_record(url):
            logger.info("faculty_graph: %s attesting roster %s is not asked for: %s is on record for this run",
                        dept.get("short"), url, refused)
            if _ACTIVE_COVERAGE is not None:
                _ACTIVE_COVERAGE["attesting_roster_refusal"] = refused
            continue
        if _source_budget_spent(delay=throttle):
            break
        if throttle:
            time.sleep(throttle)
        with observe_fetch_failure() as receipt:
            soup = _attesting_page(url)
        refused = receipt.get("reason") if soup is None and receipt.get("reason") in REFUSAL_REASONS else None
        if soup is None and refused is None and receipt.get("challenge"):
            # A challenge under another status (AWS WAF answers 405 with its header).
            refused = "challenge_page"
        label = soup.select_one(cfg["edition"]) if soup is not None else None
        if label is None and soup is not None and challenge_page(soup) and soup.select_one(cfg["container"]) is None:
            # A challenge page has neither the edition nor the list. A served
            # page can load a challenge platform's script and has them.
            refused = "challenge_page"
        if refused:
            # The list's host refusing the read. A challenge (a page, or the
            # header on a refused request) is its answer to every unit that
            # asks it. A bare 401 or 403 is at the second page that gets one,
            # whatever the host served in between: a list is not worth a
            # third refusal.
            logger.warning("faculty_graph: %s attesting roster %s was refused (%s); it names nobody this run",
                           dept.get("short"), url, refused)
            remember_refusal(url, refused, challenge=refused == "challenge_page" or bool(receipt.get("challenge")))
            if _ACTIVE_COVERAGE is not None:
                _ACTIVE_COVERAGE["attesting_roster_refusal"] = refused
            continue
        if soup is None:
            logger.info("faculty_graph: %s attesting roster %s was not read", dept.get("short"), url)
            continue
        edition = _edition_in_force(label.get_text(" ", strip=True) if label else "", today.date())
        container = soup.select_one(cfg["container"])
        if edition is None or container is None:
            logger.warning("faculty_graph: %s attesting roster %s %s; it names nobody this run", dept.get("short"),
                           url, "has no faculty list" if edition else "does not state the academic year in progress")
            continue
        read = read or url
        for headings, name, rank in _listed_people(container, cfg.get("bold_names", False)):
            # The group a person is in is the heading nearest above them or
            # their own rank text: one of the two has to state a ladder rank.
            # A dropped rank in any heading above them takes them out, and
            # below a heading that says nothing (an empty tag, a dash, a rule,
            # a group's label in plain text) at any level the group is not
            # stated at all.
            group = f"{headings[-1] if headings else ''} {rank}".strip()
            whole = f"{' / '.join(headings)} {rank}".strip()
            if not _passes_ladder(whole, {"drop": ladder.get("drop")}):
                continue
            unstated = any(not re.search(r"[^\W_]", heading) for heading in headings)
            if not unstated and group and _passes_ladder(group, ladder):
                listed.append((name, url, edition))
            elif unstated or (whole and _passes_ladder(whole, ladder)):
                unplaced[_person_words(name)] = name
    if read is None:
        return []
    if _ACTIVE_COVERAGE is not None:
        _ACTIVE_COVERAGE["supplemental_roster_url"] = read
        if primary_failure := _ACTIVE_COVERAGE.get("_directory_fetch_failure"):
            _ACTIVE_COVERAGE["primary_roster_failure"] = primary_failure
    for name, _, _ in listed:
        unplaced.pop(_person_words(name), None)
    if unplaced:
        # The list's layout may have changed: these people are not dated by it.
        logger.warning("faculty_graph: %s attesting roster lists %d people whose group is not stated (below an empty "
                       "heading, a rule or a group's label in plain text, or under a ladder heading with another heading "
                       "between); they are not named this run", dept.get("short"), len(unplaced))
        if _ACTIVE_COVERAGE is not None:
            _ACTIVE_COVERAGE["attesting_unplaced"] = len(unplaced)
    attested = []
    for row in stored:
        hits = [hit for hit in listed if _one_person([row.get("pi_name"), hit[0]])]
        if not hits or len({_person_words(name) for name, _, _ in hits}) != 1:
            continue
        if any(_one_person([row.get("pi_name"), name]) for name in unplaced.values()):
            # Another spelling that fits them stands where the list states no
            # group for it (below a heading that says nothing, or under a
            # ladder heading with another heading between): with both placed
            # neither would be named.
            continue
        if any(other is not row and _one_person([other.get("pi_name"), hits[0][0]]) for other in stored):
            continue
        name, url, edition = hits[0]
        copy = deepcopy(row)
        metadata = copy.setdefault("metadata", {})
        observation = {"name": name, "source": url, "edition": edition, "checked_on": today.date().isoformat()}
        # The day the row's own page was last read stays on record under the list's day.
        if page_seen := source_page_seen_at(row):
            observation["page_seen_at"] = page_seen
        metadata["last_seen_at"] = today.isoformat()
        metadata["listing_observation"] = observation
        attested.append(copy)
    logger.info("faculty_graph: %s attesting roster names %d of %d stored people (%d listed)",
                dept.get("short"), len(attested), len(stored), len({_person_words(n) for n, _, _ in listed}))
    return attested


# The scrape unit's collector version: config shape is what decides how a unit
# is fetched and parsed, so a change to it is a change to the observation.
COLLECTOR_NAME = "faculty_graph"


def _unit_collector_version(dept: dict) -> str:
    """Stable fingerprint of the fetch/parse configuration for one unit."""
    shape = sorted(k for k in dept
                   if k not in ("faculty", "name", "short", "majors"))
    digest = hashlib.md5(
        f"{UNIT_LEDGER_VERSION}|{'|'.join(shape)}".encode()).hexdigest()[:8]
    return f"{COLLECTOR_NAME}.{UNIT_LEDGER_VERSION}.{digest}"


def _unit_observation(school: dict, dept: dict, produced: list[dict],
                      started_at: str, *, fetch_status: str = "ok",
                      parse_status: str | None = None,
                      failure_reason: str | None = None,
                      coverage: dict | None = None,
                      listing_urls=None, read_not_emitted: list[dict] = ()) -> dict:
    """One unit's observation record for the per-unit collection ledger.

    Reports only what this collector can attest: the stable identities it
    resolved, how its roster rows were accounted for, when, and under which
    config. It does NOT decide completeness and never claims authority —
    ``retirement_authorized`` is left False for the consumer to compute, so a
    scraper can never authorise its own retirements.

    ``coverage`` is reported only by the families that can count their roster
    rows. Leaving it absent is deliberate and safe: the consumer treats
    unreported coverage as unknown, which authorises nothing.

    ``read_not_emitted`` are rows the unit read that the school-wide dedup
    left to another row: their ids and identities count as observed, but not
    toward ``observed_count`` or the parse status, which stay those of the
    rows emitted.
    """
    ids = [r["id"] for r in produced if r.get("id")]
    identities, unresolved = [], 0
    seen_identity = set()
    duplicates = 0
    # Config URLs are raw; a row's url is compared reduced. Reduce both alike.
    listing = canonical_listing_urls(listing_urls)
    for r in produced:
        key = identity_key(r, listing)
        if key is None:
            unresolved += 1
            continue
        if key in seen_identity:
            duplicates += 1
            continue
        seen_identity.add(key)
        identities.append(list(key))
    observed_ids = list(ids)
    for r in read_not_emitted:
        if r.get("id") and r["id"] not in observed_ids:
            observed_ids.append(r["id"])
        key = identity_key(r, listing)
        if key is not None and key not in seen_identity:
            seen_identity.add(key)
            identities.append(list(key))
    if parse_status is None:
        # A unit configured to produce rows that produced none is a failure,
        # not an empty department: fail closed and let the consumer preserve.
        parse_status = "ok" if ids else "zero_rows"
    cov = dict(coverage) if isinstance(coverage, dict) else None
    directory_failure = cov.pop("_directory_fetch_failure", None) if cov is not None else None
    if directory_failure and fetch_status == "ok":
        if parse_status == "zero_rows":
            fetch_status = "failed"
        elif (dept.get("json_dir") or {}).get("report_page_failures"):
            # An earlier page can supply real people even when the directory
            # never returned the remaining pages.
            fetch_status = "partial"
        elif cov.get("raw_roster_rows") and not cov.get("partial_render_rows"):
            # The rows counted are another reader's: the roster that failed
            # was not read, so nobody absent from them is retired.
            cov["partial_render_rows"] = 1
        if fetch_status != "ok":
            failure_reason = directory_failure
    document_identities: list = []
    left_out_identities: dict[str, set] = {}
    page_people: list | None = None
    listed_identities: list | None = None
    listed_rows = 0
    shared_roster = None
    if cov is not None:
        from src.normalizers.deactivate_stale_faculty import (  # noqa: PLC0415
            canonical_profile_url,
            listed_token,
        )
        seen_doc = set()
        for href in cov.pop("_document_hrefs", ()) or ():
            canon = canonical_profile_url(href)
            if canon and canon not in seen_doc:
                seen_doc.add(canon)
                document_identities.append(["url", canon])
        # A stored person whose card the roster shows and whose rank this run
        # could not read is neither observed nor gone. Counted as identity
        # loss, so the unit retires nobody on this read: the profile link the
        # page prints protects such a row only once a read has stored it. The
        # run-start ids do not say which rows are active, so a retired row's
        # card counts as well.
        prefix = f"faculty-{school.get('id_prefix')}-"
        unjudged = {prefix + _id_tail(str(dept.get("short") or ""), (dept.get("id_names") or {}).get(name, name))
                    for name in map(_clean_name, cov.pop("_unread_profile_names", ()))}
        unjudged = (unjudged & _RUN_START_IDS) - set(observed_ids)
        if unjudged:
            logger.warning("faculty_graph: %s lists %d stored person(s) whose profile did not load and "
                           "whose card states no rank (%s); the unit retires nobody this run",
                           dept.get("short"), len(unjudged), ", ".join(sorted(unjudged)))
        unresolved += len(unjudged)
        furthest: dict[str, str] = {}
        for href, gate in (cov.pop("_left_out", None) or {}).items():
            canon = canonical_profile_url(href)
            if canon and (_LEFT_OUT_GATES.index(gate)
                          >= _LEFT_OUT_GATES.index(furthest.get(canon, gate))):
                furthest[canon] = gate
        for canon, gate in furthest.items():
            left_out_identities.setdefault(gate, set()).add(canon)
        shared_roster = cov.pop("_shared_roster", None)
        shown = cov.pop("_page_people", None)
        if shown is not None:
            page_people = sorted({listed_token(kind, value) for kind, value in shown})
        listed = cov.pop("_listed_rows", None)
        if listed is not None:
            # A link that is a directory page is everyone's, not a person's.
            # An address is a person's only when one row carries it (a row
            # served twice is still one) and that row reads as a name; it then
            # counts together with the name, so a staff row on an office or
            # forwarded address keeps no one else.
            rows = set(listed)
            carriers = Counter(email for email, _, _ in rows if email)
            tokens = set()
            for email, link, name in rows:
                url = canonical_profile_url(link)
                if url and url not in listing:
                    tokens.add(listed_token("url", url))
                person = listed_name_key(name) if _is_person_name(name) else None
                if email and carriers[email] == 1 and person:
                    tokens.add(listed_token("email", f"{email} {person}"))
            listed_identities = sorted(tokens)
            listed_rows = len(listed)
    if cov is not None:
        # Identity loss is roster loss: a row we parsed but could not identify
        # cannot be told apart from a rename next run.
        cov["identity_match_failures"] = (
            cov.get("identity_match_failures", 0) + unresolved)
        cov["duplicate_rows"] = cov.get("duplicate_rows", 0) + duplicates
    observation = {
        "school": school.get("school_slug"),
        "source": school.get("source"),
        "unit_id": str(dept.get("short") or "").lower() or None,
        "unit_name": dept.get("name"),
        "unit_url": dept.get("directory_url") or dept.get("url"),
        "collector": COLLECTOR_NAME,
        "collector_version": _unit_collector_version(dept),
        "ledger_version": UNIT_LEDGER_VERSION,
        "observed_count": len(ids),
        "observed_entity_ids": observed_ids,
        "observed_identities": identities,
        # This unit's own listing pages, reduced: a row whose url is one of
        # them is judged by name and address (identity_key), here and at the
        # retirement pass alike.
        "listing_urls": sorted(canonical_listing_urls(_listing_urls(
            {"departments": [dept]}))),
        # What the PAGE contained, not what the selector matched. A baseline
        # identity present here but absent from observed_identities is parser
        # loss, and must block the unit rather than retire the person.
        "document_identities": document_identities,
        "roster_source_confirmed": bool(dept.get("directory_url")
                                        or dept.get("url")),
        "coverage": cov,
        "started_at": started_at,
        "completed_at": datetime.now(UTC).isoformat(),
        "fetch_status": fetch_status,
        "parse_status": parse_status,
        "validation_status": "ok",
        # Consumer-owned: needs the corpus baseline.
        "baseline_active_count": None,
        "completeness_status": "unknown",
        "retirement_authorized": False,
        "failure_reason": failure_reason,
    }
    if dept.get("roster_is_partial"):
        observation["roster_is_partial"] = True
    if dept.get("absence_holds"):
        observation["absence_holds"] = dept["absence_holds"]
    if directory_failure:
        observation["directory_fetch_failure"] = directory_failure
    if listed_identities is not None:
        # Every row a stated-total walk read, as run-keyed tokens for the
        # retirement pass. Most of these rows are staff and students the unit
        # does not publish, so refresh_all drops the tokens once the pass has
        # read them, and the committed summary keeps only the row count.
        observation["listed_identities"] = listed_identities
        observation["listed_rows"] = listed_rows
    if left_out_identities:
        # The profile links of cards a gate left out, by gate.
        # finalize_unit_ledger keeps those of stored people it finds missing;
        # refresh_all drops the rest before the summary is written.
        observation["left_out_identities"] = {
            gate: sorted(urls) for gate, urls in sorted(left_out_identities.items())}
    if shared_roster:
        # The page this unit shares with others (see finalize_unit_ledger).
        observation["shared_roster"] = shared_roster
    if page_people is not None:
        # Every address and name the page showed, as run-keyed tokens: a
        # list-page professor shown there is not retired
        # (deactivate_stale_faculty._shown_on_page). Dropped by refresh_all
        # with the listed tokens.
        observation["page_people"] = page_people
    return observation


def fetch_and_normalize(school: dict, deep: bool = False,
                        unit_ledger: dict | None = None) -> list[dict]:
    """Normalize a school's curated faculty (+ best-effort scrape in deep mode).

    Joint-appointment de-dup keys on contact_email and profile URL — the things
    a single person shares when listed under two departments — NOT on bare name.
    Two genuinely different professors can share a name (e.g. Michigan has two
    "Wei Lu", one in ECE doing memristors and one in ME doing batteries, with
    different emails); a name-based key would wrongly merge them.

    ``unit_ledger``, when supplied, is filled in place with one
    observation per department: the scrape unit is the config ``short``,
    which is also what every minted id carries, so the retirement
    boundary and the lineage on the row are the same thing by
    construction. Statuses here are deliberately coarse — any fetch or
    parse failure surfaces as zero rows, and a coarse status can only
    ever WITHHOLD retirement authority, never grant it.
    """
    global _PROFILE_MEMO
    outer, _PROFILE_MEMO = _PROFILE_MEMO, {}
    try:
        return _fetch_and_normalize(school, deep, unit_ledger)
    finally:
        _PROFILE_MEMO = outer


def _json_dir_for_unit(dept: dict, walks: dict, held: frozenset[str]) -> list[dict]:
    """Keep a local JSON roster distinguishable from the same family's online feeds."""
    people = _fetch_json_dir(dept, walks, held)
    if (dept.get("json_dir") or {}).get("file"):
        for person in people:
            person["_unit_snapshot"] = True
    return people


class _WpEmailBackfill:
    """Opt-in gap filling. A new address never chooses which roster emits a row."""

    def __init__(self):
        self.profiles: Counter = Counter()
        self.logins: Counter = Counter()
        self.ids: Counter = Counter()
        self.candidates: dict[str, str] = {}

    def observe(self, person: dict) -> None:
        # Include cards suppressed locally by URL, before even the ID is known.
        self.profiles[canonical_profile_url(person.get("url"))] += 1
        for key in ("email", "_wp_email_candidate"):
            value = person.get(key)
            if isinstance(value, str) and value.strip():
                self.logins[value.strip().lower().partition("@")[0]] += 1

    def consider(self, row: dict, person: dict, dept: dict) -> None:
        # A namesake can lose the in-pass dedup and another card then emit
        # under the same ID. Neither card may supply an address in that case.
        ident = row["id"]
        self.ids[ident] += 1
        if email := _key_email(row):
            # Reserve even a primary address added by profile enrichment.
            self.logins[email.partition("@")[0]] += 1
            return
        hint = person.get("_wp_email_candidate")
        if not hint or ident not in _RUN_START_IDS or not person.get("url"):
            return
        config = {**dept, **dept["api"]["email_backfill"]}
        if hint == _clean_email(hint) and hint == unique_bound_contact(hint, config):
            self.candidates[ident] = hint

    def apply(self, school: dict, emitted: list[dict], listing_urls: set[str]) -> None:
        if not self.candidates:
            return
        # Same-person collapse compares even the login across domains. Reserve
        # logins and profile URLs of unread and archived appointments as well.
        stored = {r["id"]: r for r in _stored_corpus()
                  if r.get("school") == school["school_slug"] and r.get("id")}
        occupied = Counter(_key_email(r).partition("@")[0] for r in stored.values())
        profiles = Counter(canonical_profile_url(r.get("url")) for r in stored.values())
        for row in emitted:
            ident = row["id"]
            email = self.candidates.get(ident)
            if not email or self.ids[ident] != 1 or row.get("contact_email") or carries_contact_evidence(row):
                continue
            old = stored.get(ident)
            prior = (old or {}).get("metadata") or {}
            if (not old or not _is_active_faculty(old)
                    or carries_contact_evidence(old) or prior.get("manually_reviewed") or prior.get("wp_backfill_blocked")
                    or old.get("pi_name") != row["pi_name"] or old.get("url") != row["url"]):
                continue
            # A previous supplement must pass every check again. Only its
            # own login reservation may be discounted, never a sibling's.
            renewing = bool(old.get("contact_email"))
            if renewing and (prior.get("email_source") != WP_BACKFILL_SOURCE or _key_email(old) != email):
                continue
            identity = identity_key(row, listing_urls)
            if not identity or identity[0] != "url":
                continue
            page, login = identity[1], email.partition("@")[0]
            if (profiles[page] == self.profiles[page] == 1 and occupied[login] == int(renewing)
                    and self.logins[login] == 1 and verified_send_target({**row, "contact_email": email})):
                row["contact_email"] = email
                row["metadata"]["email_source"] = WP_BACKFILL_SOURCE


def _fetch_and_normalize(school: dict, deep: bool, unit_ledger: dict | None) -> list[dict]:
    # A held id is checked against the work file only when it holds the school.
    stored = (_stored_id_tails(school) if deep and any(
        d.get("absence_holds") for d in school.get("departments", [])) else None)
    errors = validate(school, stored or None)
    if errors:
        raise ValueError(f"{school.get('school_slug')} faculty config invalid: " + "; ".join(errors))

    records: list[dict] = []
    # The emitted row holding each address and profile link, and each emitted
    # row's unit and keys; rows a stored person's row read later replaced.
    by_email: dict[str, dict] = {}
    by_url: dict[str, dict] = {}
    unit_of: dict[int, str] = {}
    keys_of: dict[int, tuple[str, str]] = {}
    displaced: set[int] = set()
    # Emitted copies of stored rows that an attesting roster named: not read.
    attested: set[int] = set()
    seen_ids: set[str] = set()
    listing_urls = _listing_urls(school)
    backfill = None
    if deep and _RUN_START_IDS and any((d.get("api") or {}).get("email_backfill")
                                      for d in school.get("departments", [])):
        backfill = _WpEmailBackfill()
    json_walks: dict = {}
    scrape_walks: dict = {}
    # The school's active stored rows by unit, read once if a unit needs them.
    stored_rows: dict[str, list[dict]] | None = None
    held = (_stored_id_tails(school) if deep and any(
        (d.get(kind) or {}).get("id_namespaces") or ((d.get(kind) or {}).get("profile_enrich") or {}).get("known_only")
        for d in school.get("departments", []) for kind in ("json_dir", "scrape"))
        else frozenset())
    for dept in school.get("departments", []):
        _unit_short = str(dept.get("short") or "").lower()
        _unit_started = datetime.now(UTC).isoformat()
        _mark = len(records)
        global _ACTIVE_COVERAGE
        _ACTIVE_COVERAGE = _new_coverage() if unit_ledger is not None else None
        if _source_budget_spent():
            # Skip-and-count (not break) so the caller's evidence shows how
            # much of the school the truncation cost.
            _ACTIVE_BUDGET.skipped_departments += 1
            if unit_ledger is not None and _unit_short:
                unit_ledger[_unit_short] = _unit_observation(
                    school, dept, [], _unit_started,
                    fetch_status="deferred", parse_status="deferred",
                    failure_reason="source_budget_spent",
                )
            continue
        if deep and (shut := _robots_shut_roster(dept)):
            # Not read, like a unit the run clock skipped: its stored rows
            # stay as they are and nobody is retired on this run's evidence.
            logger.info("faculty_graph: %s is not read: its host's robots.txt shuts out %s",
                        dept.get("short"), shut)
            if unit_ledger is not None and _unit_short:
                unit_ledger[_unit_short] = _unit_observation(
                    school, dept, [], _unit_started,
                    fetch_status="deferred", parse_status="deferred",
                    failure_reason="robots_disallowed",
                )
            _ACTIVE_COVERAGE = None
            continue
        # Copies, not the config dicts themselves: the provenance tag (and the
        # profile-enrich pass) mutate specs, and curated seeds are shared
        # module-level config.
        live_names_by_url = defaultdict(set)
        specs = [dict(person, _verification_scope="curated")
                 for person in dept.get("faculty", [])]
        if deep:
            seeds_by_url = defaultdict(list)
            for spec in specs:
                url = (spec.get("url") or "").strip().lower()
                if url and url not in listing_urls:
                    seeds_by_url[url].append(spec)
            seen_urls_local = set(seeds_by_url)
            # Only the units that split one directory take its walk: tests
            # (and older collectors) stub _scrape_directory with one argument.
            _scrape = dept.get("scrape") or {}
            scraped = (_scrape_directory(dept, scrape_walks, held)
                       if _scrape.get("id_namespaces") or (_scrape.get("profile_enrich") or {}).get("known_only")
                       else _scrape_directory(dept))
            for discovered in (scraped + _fetch_wp_api(dept)
                               + _fetch_seas_ajax(dept) + _fetch_futurevu_ajax(dept)
                               + _fetch_worx_ajax(dept)
                               + _fetch_algolia(dept)
                               + _fetch_faculty180(dept) + _fetch_cola(dept)
                               + _json_dir_for_unit(dept, json_walks, held)
                               + _fetch_coa_api(dept)
                               + _fetch_krieger_table(dept)
                               + _fetch_poly_jsonapi(dept)
                               + _fetch_sitemap_directory(dept)):
                discovered.setdefault("_verification_scope", "directory")
                key = (discovered.get("url") or "").strip().lower()
                if backfill:
                    backfill.observe(discovered)
                if unit_ledger is not None and not discovered.get("_unit_snapshot"):
                    discovered["_seen_on_unit_roster"] = True
                    if key and key not in listing_urls:
                        live_names_by_url[key].add(discovered.get("name"))
                if key and key not in listing_urls and key in seen_urls_local:
                    # Keep the seed's richer fields, but credit a listing only if
                    # the directory actually returned this person at this URL.
                    for seed in seeds_by_url.get(key, ()):
                        if (discovered["_verification_scope"] != "curated"
                                and _one_person([seed.get("name"), discovered.get("name")])):
                            seed["_listing_seen_on_source"] = True
                    continue
                if key and key not in listing_urls:
                    seen_urls_local.add(key)
                specs.append(discovered)
            _apply_research_join(dept, specs)
            # Dept-level profile_enrich serves the non-scrape sources too — a
            # json_dir roster (UCSD Physics) has no scrape block to hang the
            # pass on, but its people still have profile endpoints to follow.
            specs = _apply_profile_enrich(specs, dept.get("profile_enrich"))
            if (not specs and dept.get("attesting_roster") and _ACTIVE_COVERAGE is not None
                    and _ACTIVE_COVERAGE.get("_directory_fetch_failure")):
                # The unit's own read failed. Another official list can still
                # name its stored people, and that is no read of the unit: its
                # record stays the failed read, with a count of the rows named
                # beside it. A page that was read and lists nobody is not
                # this: its zero rows stay a zero.
                if stored_rows is None:
                    stored_rows = _stored_active_rows(school)
                specs = [{"name": row.get("pi_name"), "url": row.get("url"), "_attested_row": row}
                         for row in _attested_rows(dept, stored_rows.get(_unit_short, []))]
        # Rows this unit read that are left to another row with their address
        # or link: still observed by this unit (ids and identities only).
        read_not_emitted: list[dict] = []
        live_roster_ids: set[str] = set()
        retained_ids: set[str] = set()
        for person in specs:
            named = "_attested_row" in person
            rec = person["_attested_row"] if named else _normalize(school, dept, person)
            if rec is None:
                continue
            if unit_ledger is not None and not named:
                key = (person.get("url") or "").strip().lower()
                seen_here = person.get("_seen_on_unit_roster") or any(
                    _one_person([person.get("name"), name]) for name in live_names_by_url.get(key, ())
                )
                unit_ids = live_roster_ids if seen_here else retained_ids
                unit_ids.add(rec["id"])
            ek, uk = _key_email(rec), _key_url(rec)
            if backfill and not named:
                backfill.consider(rec, person, dept)
            if uk in listing_urls:
                uk = ""
            if rec["id"] in seen_ids:
                continue
            holders = {id(r): r for r in (by_email.get(ek) if ek else None,
                                       by_url.get(uk) if uk else None) if r is not None}
            if holders:
                stored = rec["id"] in _RUN_START_IDS
                holder_stored = any(r["id"] in _RUN_START_IDS for r in holders.values())
                # A named copy was not read: it gives way to any stored row,
                # and a stored row gives way only to one that was read.
                outranked = any(r["id"] in _RUN_START_IDS and (named or id(r) not in attested)
                                for r in holders.values())
                if not stored or outranked:
                    if holder_stored and not stored:
                        read_not_emitted.append(rec)
                    continue
                # A stored person's row, read on its own unit's page or named
                # by its unit's attesting roster, takes the place of the row
                # this run would mint for them from another, and of a named
                # copy.
                for r in holders.values():
                    displaced.add(id(r))
                    if unit_of[id(r)] == _unit_short:
                        read_not_emitted.append(r)
                    elif unit_ledger is not None and unit_of[id(r)] in unit_ledger and id(r) not in attested:
                        unit_ledger[unit_of[id(r)]]["observed_count"] -= 1
                    r_ek, r_uk = keys_of[id(r)]
                    if r_ek:
                        by_email[r_ek] = rec
                    if r_uk:
                        by_url[r_uk] = rec
            seen_ids.add(rec["id"])
            if ek:
                by_email[ek] = rec
            if uk:
                by_url[uk] = rec
            unit_of[id(rec)] = _unit_short
            keys_of[id(rec)] = (ek, uk)
            records.append(rec)
            if named:
                attested.add(id(rec))
        if unit_ledger is not None and _unit_short:
            unit_ledger[_unit_short] = _unit_observation(
                school, dept, [r for r in records[_mark:] if id(r) not in displaced and id(r) not in attested],
                _unit_started, coverage=_ACTIVE_COVERAGE, listing_urls=listing_urls,
                read_not_emitted=read_not_emitted,
            )
            # Count a person even when the school's cross-unit dedup assigns
            # their published row to a sibling. Keep emitted counts and the
            # retirement ledger's identity contract intact.
            unit_ledger[_unit_short]["live_roster_count"] = len(live_roster_ids)
            unit_ledger[_unit_short]["retained_only_count"] = len(retained_ids - live_roster_ids)
        _ACTIVE_COVERAGE = None
    emitted = [r for r in records if id(r) not in displaced]
    if unit_ledger is not None:
        # The named copies emitted, by unit: no part of what a unit observed,
        # and counted once the school's dedup has settled which are emitted.
        for unit, count in Counter(unit_of[id(r)] for r in emitted if id(r) in attested).items():
            unit_ledger[unit]["attested_count"] = count
    if backfill:
        backfill.apply(school, emitted, listing_urls)
    return emitted


def merge_into_processed(
        new_opps: list[dict], *, prepare_update: Callable[[dict, dict], None] | None = None,
        reconcile_snapshot: Callable[[dict, list[dict]], None] | None = None,
):
    """Upsert faculty records into processed/opportunities.json by id.

    School-scoped (unlike ucb_common.merge_into_processed, which is hard-wired
    to the ucb_ prefix): intra-batch dedup already happened in
    fetch_and_normalize, and ids are stable (dept+name hash), so a re-run
    upserts cleanly. We deliberately do NOT cross-dedup against other schools'
    faculty by name — two schools can have a professor with the same name.
    A source can use prepare_update(previous, incoming) to preserve an observed
    field when its own current read explicitly failed. reconcile_snapshot can
    review related stored IDs against the rows read together by that school.
    """
    import json

    from src.normalizers.reviewed_faculty_profiles import carry_forward_reviewed_appointment

    from .ucb_common import PROCESSED_FILE

    if not PROCESSED_FILE.exists() or not new_opps:
        return (0, 0)
    with PROCESSED_FILE.open("r", encoding="utf-8") as f:
        existing = json.load(f)
    index = {o.get("id"): o for o in existing if o.get("id")}
    added = updated = 0
    from .uiuc_faculty import _carry_forward_enrichment

    for opp in new_opps:
        if opp["id"] in index:
            cur = index[opp["id"]]
            if prepare_update is not None:
                prepare_update(cur, opp)
            opp["metadata"]["first_seen_at"] = cur.get(
                "metadata", {}).get("first_seen_at", opp["metadata"]["first_seen_at"])
            if (opp["metadata"].get("verification_scope") == "curated"
                    and (cur.get("metadata") or {}).get("verification_scope") in ("directory", "profile", "curated")):
                # A failed directory read can fall back to a seed with this
                # stable id. Keep any earlier genuine sighting of the person.
                _carry_sighting(opp, cur)
            # Don't let a broad/empty re-scrape clobber committed OpenAlex/LLM
            # enrichment on the same stable id.
            # The shared merge strips proof fields on changed addresses.
            # Keep this origin label only, never an identity or date claim.
            supplement = opp["metadata"].get("email_source") == WP_BACKFILL_SOURCE
            _carry_forward_enrichment(cur, opp)
            if supplement and opp.get("contact_email"):
                opp["metadata"]["email_source"] = WP_BACKFILL_SOURCE
            carry_forward_reviewed_appointment(cur, opp)
            cur.update(opp)
            updated += 1
        else:
            existing.append(opp)
            index[opp["id"]] = opp
            added += 1
    if reconcile_snapshot is not None:
        reconcile_snapshot(index, new_opps)
    with PROCESSED_FILE.open("w", encoding="utf-8") as f:
        json.dump(existing, f, indent=2, ensure_ascii=False, default=str)
    return (added, updated)


def source_breakdown(opps: list[dict]) -> dict:
    return {
        "total": len(opps),
        "by_department": dict(Counter(o.get("department") for o in opps)),
        "with_email": sum(1 for o in opps if o.get("contact_email")),
    }
