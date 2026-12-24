"""School-agnostic campus opportunity-graph engine.

Generalizes the Berkeley campus collector (``ucb_campus``) into a reusable engine
so each new school (the US-News Top-50 rollout) is just a small config module
under ``src/collectors/schools/`` — not a fresh copy of the engine.

A school config (see ``schools/princeton.py`` for the first one) is a dict:

    {
      "school_slug": "princeton",                 # frontend SCHOOLS slug
      "organization": "Princeton University",
      "location": "Princeton, NJ",
      # emit bucket -> (source value, school slug | None, audience). MUST match
      # school_audience.SOURCE_DEFAULTS or the data-quality gate fails.
      "emit": {
        "campus": ("princeton_research_programs", "princeton", "campus"),
        "open":   ("princeton_external_research", None,        "open"),
        "lab":    ("princeton_labs",              "princeton", "unknown"),
      },
      "sources": [ {source_name, source_type, emit, seeds, crawl, programs:[...]}, ... ],
    }

Each source's ``programs`` are curated seed specs built with ``program(...)``.
The seed layer is stdlib-only and offline-safe (records can be generated without
any network); the deep-mode BFS crawl lazy-imports requests/bs4 and refines
status + discovers extra postings. Publication is stricter than collection:
every configured seed page must load in deep mode, while failures on recursively
discovered pages are reported as degraded evidence.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import Counter, deque
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from src.contact_instructions import (
    _BLOCKED_PAGE_TITLE,
    capture_failure,
    capture_from_html,
    capture_metadata,
    same_source_page,
)
from src.normalizers import dsi_cohort, host_program_terms
from src.normalizers.ucb_dedup import dedupe_against_existing
from src.program_windows import apply_program_window

from .application_status import detect_application_status
from .atomic_json import atomic_write_json
from .import_document import ImportDocumentError, parse_import_html
from .ucb_common import _readable_excerpt, robots_disallowed

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
PROCESSED_FILE = PROJECT_ROOT / "data" / "processed" / "opportunities.json"

# --- Taxonomy (shared across all schools) ----------------------------------
ANNOUNCEMENT, PROGRAM, DEPARTMENT, CAREER, LAB = (
    "announcement", "program", "department", "career", "lab",
)
SOURCE_TYPES = frozenset({ANNOUNCEMENT, PROGRAM, DEPARTMENT, CAREER, LAB})
STATIC, RECURSIVE, RSS, SITEMAP = "static", "recursive", "rss", "sitemap"
CRAWL_STRATEGIES = frozenset({STATIC, RECURSIVE, RSS, SITEMAP})
DAILY, WEEKLY, MONTHLY, SEASONAL = "daily", "weekly", "monthly", "seasonal"
EMIT_BUCKETS = frozenset({"campus", "open", "lab"})

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
PRIORITY_KEYWORDS = (
    "undergraduate research", "summer research", "join our lab", "join the lab",
    "research assistant", "research opportunit", "research program",
    "research experience", "directed research", "independent study",
    "senior thesis", "design team", "internship", "fellowship", "scholarship",
    "reu", "apply", "recruiting", "open position", "open positions",
    "lab opening", "now hiring", "get involved", "work with us",
)
_GENERIC_ANCHOR = frozenset({
    "undergraduate research", "research", "research opportunities",
    "research opportunity", "summer research", "opportunities", "opportunity",
    "apply", "apply now", "apply here", "learn more", "read more", "more",
    "join our lab", "join the lab", "internships", "internship",
    "research assistant", "fellowships", "fellowship", "get involved",
    "for students", "prospective students", "current students",
})

_CRAWL_TIMEOUT = 20
_MAX_PAGES_PER_SOURCE = 25
_MAX_DISCOVERED_PER_SOURCE = 20
_DESC_CAP = 1500
_PAGE_DELAY = 0.0  # set per-call if needed
_NAV_TITLE_RE = re.compile(r"^(home|menu|skip to|search|login|apply now|contact|about)$", re.IGNORECASE)


def program(
    key: str, title: str, url: str, description: str, *,
    organization: str = "", department: str = "", lab_or_program: str = "",
    opportunity_type: str = "research", paid: str = "unknown", compensation: str = "",
    eligibility_majors: list[str] | None = None, preferred_year: list[str] | None = None,
    international_friendly: str = "unknown", deadline_note: str = "",
    work_auth_notes: str = "",
    keywords: list[str] | None = None, reference_only: bool = False, is_rolling: bool = True,
    placement_location: str = "",
) -> dict:
    """Build one curated opportunity spec (school-agnostic)."""
    return {
        "key": key, "title": title, "url": url, "description": description,
        "organization": organization, "department": department,
        "lab_or_program": lab_or_program, "opportunity_type": opportunity_type,
        "paid": paid, "compensation": compensation,
        "eligibility_majors": eligibility_majors or [],
        "preferred_year": preferred_year if preferred_year is not None else ["freshman", "sophomore", "junior", "senior"],
        "international_friendly": international_friendly, "deadline_note": deadline_note,
        "work_auth_notes": work_auth_notes,
        "keywords": keywords or [], "reference_only": reference_only, "is_rolling": is_rolling,
        "placement_location": placement_location,
    }


def emits_national(school: dict, source: dict) -> bool:
    """Whether ``source``'s emit bucket stamps no school.

    Its programs are open to students of every school, so its records publish
    in national.json rather than in the school's own shard.
    """
    return school["emit"][source["emit"]][1] is None


def national_source(school: dict) -> str | None:
    """The source this school's national.json records carry, or None.

    Only the national shard's refresh writes national.json, so that refresh
    collects these programs and reports them under this name, the way it
    reports uiuc_sro or nsf_reu. validate() allows one such source per school.
    """
    for source in school.get("sources", []):
        # An unmapped bucket is validate()'s to report, inside the fetch.
        bucket = school.get("emit", {}).get(source.get("emit"))
        if bucket and bucket[1] is None:
            return bucket[0]
    return None


def validate(school: dict) -> list[str]:
    """Structural problems with a school config (empty = healthy)."""
    errors: list[str] = []
    if not school.get("school_slug"):
        errors.append("missing school_slug")
    emit = school.get("emit", {})
    for bucket in emit:
        if bucket not in EMIT_BUCKETS:
            errors.append(f"bad emit bucket {bucket!r}")
    # national_source() names the one source a school's national.json rows carry.
    if len({value for value, slug, _audience in emit.values() if slug is None}) > 1:
        errors.append("more than one emit bucket stamps no school")
    seen_keys: set[str] = set()
    for s in school.get("sources", []):
        if s.get("source_type") not in SOURCE_TYPES:
            errors.append(f"{s.get('source_name')}: bad source_type {s.get('source_type')!r}")
        if s.get("emit") not in emit:
            errors.append(f"{s.get('source_name')}: emit {s.get('emit')!r} not in school's emit map")
        if s.get("crawl") not in CRAWL_STRATEGIES:
            errors.append(f"{s.get('source_name')}: bad crawl {s.get('crawl')!r}")
        if not s.get("seeds"):
            errors.append(f"{s.get('source_name')}: no seeds")
        for p in s.get("programs", []):
            if p["key"] in seen_keys:
                errors.append(f"duplicate program key {p['key']}")
            seen_keys.add(p["key"])
            if p.get("opportunity_type") not in {"research", "summer_program", "internship", "fellowship"}:
                errors.append(f"{p['key']}: bad opportunity_type {p.get('opportunity_type')!r}")
            # Mirror the corpus integrity tests' enum sets: a curated value
            # outside them only detonates at refresh time (the DQ gate rejects
            # the whole shard), so catch it here where PR CI validates configs.
            if p.get("international_friendly", "unknown") not in {"yes", "no", "unknown"}:
                errors.append(
                    f"{p['key']}: bad international_friendly "
                    f"{p.get('international_friendly')!r} (use yes/no/unknown)"
                )
            if p.get("paid", "unknown") not in {"yes", "no", "stipend", "unknown"}:
                errors.append(
                    f"{p['key']}: bad paid {p.get('paid')!r} (use yes/no/stipend/unknown)"
                )
            if type(p.get("is_rolling", True)) is not bool:
                errors.append(f"{p['key']}: is_rolling must be a boolean")
            if type(p.get("reference_only", False)) is not bool:
                errors.append(f"{p['key']}: reference_only must be a boolean")
    return errors


# --- Normalization (stdlib only) -------------------------------------------

def _hash_id(slug: str, source: str, key: str) -> str:
    return f"{slug}-" + hashlib.md5(f"{source}::{key}".encode()).hexdigest()[:12]


def _normalize_program(
    school: dict,
    source: dict,
    program_spec: dict,
    *,
    status: str = "unknown",
    extra_desc: str = "",
    seed_page_verified: bool = False,
) -> dict:
    src_value, school_slug, audience = school["emit"][source["emit"]]
    now = datetime.now(UTC).replace(tzinfo=None).isoformat()
    last_verified = now if seed_page_verified else None
    description = program_spec["description"]
    if extra_desc:
        description = f"{description}\n\nFrom the program page: {extra_desc}"
    description = description[:_DESC_CAP]
    title = program_spec["title"]
    # A directory, guide or invitation-only page stays readable, but an
    # application status read off it would describe some other program.
    reference_only = program_spec.get("reference_only") is True
    if reference_only:
        status = "unknown"
    if status == "open":
        title = f"{title} (applications open)"
    elif status == "closed":
        title = f"{title} (applications closed)"
    intl = program_spec.get("international_friendly", "unknown")
    keywords = list(dict.fromkeys(
        [k for k in program_spec.get("keywords", []) if k] + [source["source_type"]]
    ))
    placement = program_spec.get("placement_location")
    record = {
        "id": _hash_id(school["school_slug"], src_value, program_spec["key"]),
        "source": src_value,
        "source_type": f"campus_{source['source_type']}",
        "campus_source_type": source["source_type"],
        "source_url": program_spec["url"],
        "title": title,
        "organization": program_spec.get("organization") or school["organization"],
        "department": program_spec.get("department", ""),
        "lab_or_program": program_spec.get("lab_or_program", ""),
        "pi_name": None,
        "contact_email": None,
        "url": program_spec["url"],
        "location": placement or school["location"],
        # Derived from the emit bucket, not hardcoded: "open" rows are external
        # listings that merely surfaced on a campus page (school_slug None),
        # everything else is this school's own program. The blanket False dated
        # from the single-school era and made the field assert something untrue.
        "on_campus": school_slug is not None,
        "remote_option": "unknown",
        "opportunity_type": program_spec.get("opportunity_type", "research"),
        "paid": program_spec.get("paid", "unknown"),
        "compensation_details": program_spec.get("compensation", ""),
        "deadline": None,
        "is_rolling": program_spec.get("is_rolling", True),
        "posted_date": None,
        "start_date": None,
        "duration": None,
        "eligibility": {
            "preferred_year": program_spec.get("preferred_year", ["freshman", "sophomore", "junior", "senior"]),
            "min_gpa": None,
            "majors": program_spec.get("eligibility_majors", []),
            "skills_required": [],
            "skills_preferred": [],
            # Tri-state (truthfulness W11): an explicit "no" implies a
            # citizenship bar; an explicit "yes" implies none; unknown stays
            # None — never asserted False without evidence.
            "citizenship_required": True if intl == "no" else (False if intl == "yes" else None),
            "international_friendly": intl,
            "work_auth_notes": program_spec.get("work_auth_notes", ""),
            "eligibility_text_raw": (program_spec.get("deadline_note", "") or "")[:300],
        },
        "application": {
            "contact_method": "website",
            "requires_resume": "unknown",
            "requires_cover_letter": "unknown",
            "requires_transcript": "unknown",
            "requires_recommendation": "unknown",
            "application_effort": "medium",
            "application_url": None if reference_only else program_spec["url"],
        },
        "description": description,
        "description_raw": description,
        "description_clean": description[:_DESC_CAP],
        "keywords": keywords,
        "school": school_slug,
        "audience": audience,
        "metadata": {
            "confidence_score": 0.7,
            "last_verified": last_verified,
            "first_seen_at": now,
            "last_seen_at": now,
            "is_active": status != "closed",
            **({"reference_only": True} if reference_only else {}),
            "manually_reviewed": False,
            "notes": f"Auto-imported from {source['source_name']} ({source['source_type']})",
            "collector_key": program_spec["key"],
            "collector_source": source["source_name"],
            "collector_school": school["school_slug"],
            "shared_program_page": _ambiguous_program_url(school, program_spec["url"]),
            "status": status,
            "deadline_note": program_spec.get("deadline_note", ""),
            # This is deliberately separate from ``status``: a page can load
            # successfully without containing an explicit open/closed marker.
            # Merge uses it to avoid replacing a previously verified closed
            # state with an offline/quick-mode ``unknown + active`` default.
            "seed_page_verified": seed_page_verified,
        },
    }
    apply_program_window(record)
    host_program_terms.apply_terms(record)
    return record


def _normalize_discovered(school: dict, source: dict, title: str, url: str, snippet: str) -> dict:
    src_value, school_slug, audience = school["emit"][source["emit"]]
    now = datetime.now(UTC).replace(tzinfo=None).isoformat()
    desc = (snippet or title)[:_DESC_CAP]
    key = "disc-" + hashlib.md5(url.encode()).hexdigest()[:10]
    return {
        "id": _hash_id(school["school_slug"], src_value, key),
        "source": src_value,
        "source_type": f"campus_{source['source_type']}",
        "campus_source_type": source["source_type"],
        "source_url": url,
        "title": title[:200],
        "organization": school["organization"],
        "department": "",
        "lab_or_program": "",
        "pi_name": None,
        "contact_email": None,
        "url": url,
        "location": school["location"],
        "on_campus": school_slug is not None,
        "remote_option": "unknown",
        "opportunity_type": "research",
        "paid": "unknown",
        "compensation_details": "",
        "deadline": None,
        "is_rolling": True,
        "posted_date": None,
        "start_date": None,
        "duration": None,
        "eligibility": {
            "preferred_year": ["freshman", "sophomore", "junior", "senior"],
            "min_gpa": None, "majors": [], "skills_required": [], "skills_preferred": [],
            "citizenship_required": None, "international_friendly": "unknown",
            "work_auth_notes": "", "eligibility_text_raw": desc[:300],
        },
        "application": {
            "contact_method": "website", "requires_resume": "unknown",
            "requires_cover_letter": "unknown", "requires_transcript": "unknown",
            "requires_recommendation": "unknown", "application_effort": "medium",
            "application_url": url,
        },
        "description": desc,
        "description_raw": desc,
        "description_clean": desc[:_DESC_CAP],
        "keywords": [source["source_type"], "undergraduate research"],
        "school": school_slug,
        "audience": audience,
        "metadata": {
            "confidence_score": 0.4, "last_verified": None, "first_seen_at": now,
            "last_seen_at": now, "is_active": False, "manually_reviewed": False,
            "notes": f"Crawl-discovered from {source['source_name']}",
            "collector_source": source["source_name"],
            "collector_school": school["school_slug"], "discovered": True,
            "discovered_page_verified": False,
            "status": "unknown",
        },
    }


# --- Crawl layer (lazy HTTP deps) ------------------------------------------

class _CampusFetchError(Exception):
    """A fetch failure whose short reason can be published in a school report."""


def _fetch(url: str, *, render: bool = False):
    """Fetch one crawl page, optionally through headless Chromium.

    ``render`` is the escape hatch for sites behind Cloudflare's bot wall,
    which 403s a plain GET no matter what headers it carries. Eleven of the
    twelve incidents open on 2026-08-15 were this one wall: every failing seed
    for jhu, princeton, stanford and uva returned 403, three of them with
    ``cf-mitigated: challenge``. A Shanghai residential egress and a
    GitHub-hosted runner were blocked on the same URLs, so it is UA/TLS
    fingerprinting rather than IP reputation and no header or proxy answers it.

    A real browser does. Measured 2026-08-15 against all four walls through
    ``faculty_graph._render_soup``: every one returned its real page — "Home |
    Office of Citizen Scholar Development", "Undergraduate Research | Welcome
    to Bio-X", "Center for Career Development", "HOUR" — with no challenge
    shell. The renderer is faculty_graph's rather than a second copy, so its
    challenge detection and retry budget are shared.

    Playwright is imported lazily there. A missing browser or an unresolved
    render is recorded as render_unresolved. That is why
    ``scripts/refresh_rotation.browser_schools`` reads campus sources too — a
    render source in a shard whose install step skipped Chromium goes quiet
    with no signal, which is the failure the workflow's own comment describes.

    Either way the page is parsed within the import reader's limits, and one
    past them raises ImportDocumentError. Nothing is asked of an address its
    host's robots.txt shuts out.
    """
    if robots_disallowed(url):
        raise _CampusFetchError("robots_disallowed")
    if render:
        from .faculty_graph import _render_soup

        # 60s rather than the 240s faculty default: these are ordinary content
        # pages, not client-rendered card grids, and a source may walk up to
        # _MAX_PAGES_PER_SOURCE of them inside the refresh's 260-minute budget.
        # The four measured renders all returned well inside it.
        soup = _render_soup(url, total_budget_s=60.0, bounded=True)
        if soup is None:
            raise _CampusFetchError("render_unresolved")
        return soup
    try:
        import requests
    except Exception as e:  # noqa: BLE001
        logger.warning("campus_graph: HTTP deps unavailable (%s); seed-only", e)
        return None
    try:
        from .ucb_common import _ca_bundle

        resp = requests.get(
            url,
            timeout=_CRAWL_TIMEOUT,
            headers=HEADERS,
            verify=_ca_bundle(),
        )
        resp.raise_for_status()
        soup = parse_import_html(resp.content)
        soup._ofe_fetch_metadata = {
            "requested_url": url,
            "final_url": getattr(resp, "url", None),
            "checked_at": datetime.now(UTC).isoformat(),
        }
        return soup
    except ImportDocumentError:
        raise
    except requests.HTTPError as exc:
        if exc.response is not None:
            if exc.response.status_code in {404, 410}:
                if exc.response.headers.get("cf-mitigated", "").lower() == "challenge":
                    raise _CampusFetchError("access_page") from exc
                if not same_source_page(url, exc.response.url):
                    raise _CampusFetchError("redirect_mismatch") from exc
            raise _CampusFetchError(f"http_{exc.response.status_code}") from exc
        raise _CampusFetchError("fetch_failed") from exc
    except requests.Timeout as exc:
        raise _CampusFetchError("timeout") from exc
    except Exception as e:  # noqa: BLE001
        logger.warning("campus_graph: fetch failed for %s: %s", url, e)
        return None


def _detect_status(page_text: str) -> str:
    return detect_application_status(page_text)


def _looks_like_opportunity(text: str) -> bool:
    low = text.lower()
    return any(kw in low for kw in PRIORITY_KEYWORDS)


def _is_specific_opportunity(anchor: str) -> bool:
    a = anchor.strip().lower().rstrip(" »›>").strip()
    if a in _GENERIC_ANCHOR or len(anchor.strip()) < 12:
        return False
    return _looks_like_opportunity(anchor)


def _same_site(seed: str, candidate: str) -> bool:
    try:
        s, c = urlsplit(seed), urlsplit(candidate)
        sh = (s.hostname or "").lower()
        ch = (c.hostname or "").lower()
        # Force port parsing here so a malformed netloc — e.g. a phone number
        # scraped into an href ("host:(949) 824-1947") — is rejected at this gate
        # (returns False) rather than raising ``ValueError: Port could not be cast``
        # uncaught deeper in the fetch/normalize path and zeroing the whole source.
        _ = (s.port, c.port)
    except ValueError:
        return False
    if not ch:
        return False
    # same host, or shares the school's registrable domain (last two labels).
    sh_root = ".".join(sh.split(".")[-2:])
    return ch == sh or bool(sh_root and (ch == sh_root or ch.endswith(f".{sh_root}")))


_same_page_url = same_source_page


def _page_capture(soup, url: str) -> dict:
    observation = getattr(soup, "_ofe_fetch_metadata", None)
    if not isinstance(observation, dict) or not isinstance(observation.get("final_url"), str):
        return capture_failure(source_url=url, reason="fetch_metadata_missing")
    try:
        stamp = datetime.fromisoformat(observation.get("checked_at", "").replace("Z", "+00:00"))
        valid_time = stamp.tzinfo is not None and stamp <= datetime.now(UTC)
    except (AttributeError, TypeError, ValueError):
        valid_time = False
    if not valid_time or not same_source_page(url, observation.get("requested_url")):
        return capture_failure(source_url=url, reason="fetch_metadata_missing")
    final = observation["final_url"]
    binding = dict(source_url=final, record_source_url=url, checked_at=observation.get("checked_at"))
    if not _same_page_url(url, final):
        return capture_failure(**binding, reason="redirect_mismatch")
    return capture_from_html(soup, **binding)


def _ambiguous_program_url(school: dict, url: str) -> bool:
    keys = {spec["key"] for source in school.get("sources", []) for spec in source.get("programs", [])
            if _same_page_url(spec["url"], url) or _same_page_url(url, spec["url"])}
    return len(keys) > 1


def _dedupe_with_program_scope(records: list[dict], existing: list[dict]) -> tuple[list[dict], int]:
    # Distinct configured projects may intentionally share a funding/program
    # page. URL equality is not identity equality for these explicit records.
    protected = [row for row in records if row.get("metadata", {}).get("shared_program_page") is True
                 and row.get("metadata", {}).get("collector_key") and not row["metadata"].get("discovered")]
    protected_ids = {row["id"] for row in protected}
    ordinary = [row for row in records if row["id"] not in protected_ids]
    kept, dropped = dedupe_against_existing(ordinary, [*existing, *protected])
    return [*protected, *kept], dropped


def apply_condition_capture_updates(existing: list[dict], updates: list[dict] | None) -> int:
    """Apply only failed observations to exactly scoped existing records.

    Successful content travels with its own record, never a URL-wide update.
    This channel also reaches a previous discovery whose new page failed and
    therefore was correctly omitted from this crawl's publishable records.
    """
    from .uiuc_faculty import carry_forward_contact_instruction_sources

    changed = 0
    for update in updates or []:
        if not isinstance(update, dict):
            continue
        school, source, requested = (update.get(key) for key in ("school", "collector_source", "requested_url"))
        result = update.get("capture")
        if (not all(isinstance(value, str) and value for value in (school, source, requested))
                or not isinstance(result, dict) or not isinstance(result.get("status"), str)
                or result["status"] not in {"failed", "unsupported"}
                or not _same_page_url(requested, result.get("record_source_url"))):
            continue
        for record in existing:
            metadata = record.get("metadata", {})
            if (not isinstance(metadata, dict) or metadata.get("collector_source") != source
                    or (metadata.get("collector_school", record.get("school")) != school)
                    or not str(record.get("source_type", "")).startswith("campus_")
                    or not _same_page_url(requested, record.get("url"))):
                continue
            incoming = deepcopy(record)
            incoming["metadata"].update(capture_metadata(result))
            carry_forward_contact_instruction_sources(record, incoming)
            if incoming["metadata"] != record["metadata"]:
                record["metadata"] = incoming["metadata"]
                changed += 1
    return changed


def _observable_page(soup) -> bool:
    title = soup.find("title")
    if ((title is not None and _BLOCKED_PAGE_TITLE.fullmatch(title.get_text(" ", strip=True)))
            or soup.find("input", attrs={"type": re.compile("^password$", re.I)})):
        return False
    return any(text.strip() for text in soup.find_all(string=True)
               if text.parent is None or text.parent.name not in {"script", "style", "noscript", "template", "title"})


def _failed_load(soup, capture: dict) -> bool:
    """Whether a fetched page counts as not loaded: a redirect to another
    page, unbound fetch metadata, or a sign-in, block or invalid page.

    A page with no heading/paragraph/list DOM (link-card hubs, div-only CMS
    bodies) still loaded: its condition capture is unsupported, but its
    status and links remain observed. An empty body, a script shell or a
    body-less sign-in page shows nothing, and counting it as loaded would
    complete the crawl and retire every earlier discovery.
    """
    return (capture["status"] == "failed" or capture.get("reason") in {"access_page", "invalid_html"}
            or (capture.get("reason") == "no_supported_content" and not _observable_page(soup)))


def _crawl_source(school: dict, source: dict) -> tuple[dict, list[dict], dict]:
    status_by_url: dict[str, dict] = {}
    discovered: list[dict] = []
    seeds = list(dict.fromkeys(source.get("seeds", [])))
    seed_urls = set(seeds)
    depth_limit = source.get("crawl_depth", 1)
    recursive = source.get("crawl") == RECURSIVE
    render = bool(source.get("render"))
    visited: set[str] = set()
    queue: deque[tuple[str, int]] = deque((s, 0) for s in seeds)
    discovered_urls: set[str] = set()
    seed_page_errors: list[str] = []
    degraded_page_errors: list[str] = []
    discovery_truncated = False
    captures: dict[str, dict] = {}

    while queue and len(visited) < _MAX_PAGES_PER_SOURCE:
        url, depth = queue.popleft()
        if url in visited:
            continue
        visited.add(url)
        if url not in seed_urls and robots_disallowed(url):
            # A link the crawl found, on a page its host asks crawlers to
            # leave alone: not followed, and no failure of this source.
            continue
        reason = "fetch_failed"
        try:
            soup = _fetch(url, render=render)
        except ImportDocumentError as error:
            # The page alone fails; the rest of the source is still crawled.
            soup, reason = None, error.reason
        except _CampusFetchError as error:
            soup, reason = None, str(error)
            logger.warning("campus_graph: %s for %s", reason, url)
        if soup is None:
            captures[url] = capture_failure(source_url=url, reason=reason)
            if url in seed_urls:
                seed_page_errors.append(url)
            else:
                degraded_page_errors.append(url)
            continue
        capture = _page_capture(soup, url)
        if (_ambiguous_program_url(school, url) and capture["status"] != "failed"
                and capture.get("reason") not in {"access_page", "no_supported_content", "invalid_html"}):
            capture = capture_failure(source_url=capture["source_url"], record_source_url=url,
                                      checked_at=capture["attempted_at"], status="unsupported",
                                      reason="ambiguous_program_scope")
        captures[url] = capture
        if _failed_load(soup, capture):
            (seed_page_errors if url in seed_urls else degraded_page_errors).append(url)
            continue
        try:
            page_text = soup.get_text(" ", strip=True)
        except Exception as e:  # noqa: BLE001
            logger.warning("campus_graph: parse failed for %s: %s", url, e)
            captures[url] = capture_failure(source_url=url, reason="parse_failed")
            if url in seed_urls:
                seed_page_errors.append(url)
            else:
                degraded_page_errors.append(url)
            continue
        # Status reads the whole page; the excerpt uses chrome-excluded main
        # content so nav/menu furniture never lands in the shown description.
        status_by_url[url] = {"status": _detect_status(page_text), "excerpt": _readable_excerpt(soup)}
        if url == dsi_cohort.DSI_WINDOW.url and school["school_slug"] == "uchicago":
            status_by_url[url]["dsi_notice"] = dsi_cohort.read_notice(soup)
        if not recursive or depth >= depth_limit:
            continue
        scored: list[tuple[int, str, str]] = []
        for a in soup.find_all("a", href=True):
            href = urljoin(url, a["href"].split("#")[0])
            if not href.startswith("http") or not _same_site(url, href):
                continue
            anchor = a.get_text(" ", strip=True)
            if not anchor or _NAV_TITLE_RE.match(anchor):
                continue
            score = sum(1 for kw in PRIORITY_KEYWORDS if kw in (anchor.lower() + " " + href.lower()))
            if score:
                scored.append((score, href, anchor))
        scored.sort(key=lambda t: t[0], reverse=True)
        for _score, href, anchor in scored:
            if href in visited:
                continue
            queue.append((href, depth + 1))
            if href in discovered_urls or not _is_specific_opportunity(anchor):
                continue
            if len(discovered) < _MAX_DISCOVERED_PER_SOURCE:
                discovered_urls.add(href)
                discovered.append(_normalize_discovered(school, source, anchor, href, anchor))
            else:
                discovery_truncated = True
    # Anchors are candidates, not publication evidence. Only emit a discovered
    # record after its own page loaded; an unknown-status detail page stays
    # inactive until a later crawl sees an explicit open signal.
    verified_discovered: list[dict] = []
    verified_at = datetime.now(UTC).replace(tzinfo=None).isoformat()
    for record in discovered:
        observation = status_by_url.get(record["url"])
        if not isinstance(observation, dict):
            continue
        status = observation.get("status", "unknown")
        metadata = record["metadata"]
        metadata["discovered_page_verified"] = True
        metadata["status"] = status
        metadata["last_verified"] = verified_at
        metadata["is_active"] = status == "open"
        metadata.update(capture_metadata(captures[record["url"]]))
        verified_discovered.append(record)

    seed_pages_loaded = sum(url in status_by_url for url in seed_urls)
    queue_truncated = any(url not in visited for url, _depth in queue)
    return status_by_url, verified_discovered, {
        "condition_captures": captures,
        "condition_capture_counts": {status: sum(value["status"] == status for value in captures.values())
                                     for status in ("captured", "empty", "unsupported", "failed")},
        "condition_capture_updates": [
            {"school": school["school_slug"], "collector_source": source["source_name"],
             "requested_url": url, "capture": result}
            for url, result in captures.items() if result["status"] in {"failed", "unsupported"}
        ],
        "live_pages_attempted": len(visited),
        "live_pages_loaded": len(status_by_url),
        "seed_pages_expected": len(seed_urls),
        "seed_pages_loaded": seed_pages_loaded,
        "seed_pages_failed": len(seed_urls) - seed_pages_loaded,
        "seed_page_errors": seed_page_errors,
        "degraded_page_errors": degraded_page_errors,
        "crawl_complete": not (
            seed_page_errors
            or degraded_page_errors
            or queue_truncated
            or discovery_truncated
        ),
    }


# --- Public API -------------------------------------------------------------

def fetch_and_normalize_with_evidence(
    school: dict,
    deep: bool = False,
    national: bool | None = None,
) -> tuple[list[dict], dict]:
    errors = validate(school)
    if errors:
        raise ValueError(f"{school.get('school_slug')} config invalid: " + "; ".join(errors))
    # True collects only the sources whose records publish in national.json,
    # False only the school's own, None both. refresh_all runs each half on the
    # refresh that publishes it.
    sources = [
        source for source in school.get("sources", [])
        if national is None or emits_national(school, source) is national
    ]
    records: list[dict] = []
    evidence = {
        "deep": deep,
        "condition_capture_counts": {key: 0 for key in ("captured", "empty", "unsupported", "failed")},
        "condition_capture_complete": False,
        "condition_capture_updates": [],
        "condition_gaps_by_source": {},
        "program_page_checks": {},
        "reference_page_checks": {},
        "normalization_failed": 0,
        "crawl_sources_expected": len(sources) if deep else 0,
        "crawl_sources_loaded": 0,
        "live_pages_attempted": 0,
        "live_pages_loaded": 0,
        "seed_pages_expected": 0,
        "seed_pages_loaded": 0,
        "seed_pages_failed": 0,
        "seed_records": 0,
        "discovered_records": 0,
        "complete_recursive_sources": [],
        "crawl_errors": [],
        "degraded_page_errors": [],
    }
    for source in sources:
        status_by_url: dict[str, dict] = {}
        discovered: list[dict] = []
        captures: dict[str, dict] = {}
        missing_outcome = "not_attempted"
        if deep:
            try:
                status_by_url, discovered, crawl_evidence = _crawl_source(
                    school,
                    source,
                )
                captures = crawl_evidence["condition_captures"]
                gaps = Counter(c["reason"] for c in captures.values() if c["status"] in {"unsupported", "failed"})
                if gaps:
                    evidence["condition_gaps_by_source"][source["source_name"]] = dict(gaps)
                evidence["condition_capture_updates"].extend(crawl_evidence["condition_capture_updates"])
                for key, count in crawl_evidence["condition_capture_counts"].items():
                    evidence["condition_capture_counts"][key] += count
                evidence["live_pages_attempted"] += crawl_evidence[
                    "live_pages_attempted"
                ]
                evidence["live_pages_loaded"] += crawl_evidence[
                    "live_pages_loaded"
                ]
                evidence["seed_pages_expected"] += crawl_evidence[
                    "seed_pages_expected"
                ]
                evidence["seed_pages_loaded"] += crawl_evidence[
                    "seed_pages_loaded"
                ]
                evidence["seed_pages_failed"] += crawl_evidence[
                    "seed_pages_failed"
                ]
                evidence["crawl_errors"].extend(
                    f"{source['source_name']}: seed fetch failed: {url}"
                    for url in crawl_evidence["seed_page_errors"]
                )
                evidence["degraded_page_errors"].extend(
                    f"{source['source_name']}: discovered-page fetch failed: {url}"
                    for url in crawl_evidence["degraded_page_errors"]
                )
                if crawl_evidence["live_pages_loaded"] > 0:
                    evidence["crawl_sources_loaded"] += 1
                if (
                    source.get("crawl") == RECURSIVE
                    and crawl_evidence["crawl_complete"] is True
                ):
                    evidence["complete_recursive_sources"].append(
                        source["source_name"]
                    )
            except Exception as e:  # noqa: BLE001
                logger.warning("crawl failed for %s: %s", source["source_name"], e)
                missing_outcome = "unconfirmed"
                source_seed_count = len(set(source.get("seeds", [])))
                evidence["seed_pages_expected"] += source_seed_count
                evidence["seed_pages_failed"] += source_seed_count
                evidence["crawl_errors"].append(
                    f"{source['source_name']}: crawl failed"
                )
        # Each configured URL once per source and kind: a directory read in
        # full says nothing about whether its programs' own pages were read.
        for reference, field in ((False, "program_page_checks"), (True, "reference_page_checks")):
            for url in {spec["url"] for spec in source.get("programs", [])
                        if (spec.get("reference_only") is True) is reference}:
                outcome = captures[url]["status"] if url in captures else missing_outcome
                evidence[field][outcome] = evidence[field].get(outcome, 0) + 1
        for spec in source.get("programs", []):
            refine = status_by_url.get(spec["url"], {})
            try:
                record = _normalize_program(
                    school, source, spec,
                    status=refine.get("status", "unknown"),
                    extra_desc=refine.get("excerpt", ""),
                    seed_page_verified=spec["url"] in status_by_url,
                )
                dsi_cohort.apply_notice(record, refine.get("dsi_notice"))
                if spec["url"] in captures:
                    capture = captures[spec["url"]]
                    meta = record["metadata"]
                    meta.update(capture_metadata(capture))
                    # Only the individual configured project page can withdraw its
                    # application. A directory, shared page or failed redirect cannot.
                    if (capture.get("reason") in {"http_404", "http_410"}
                            and not (meta.get("reference_only") or meta["shared_program_page"])
                            and urlsplit(spec["url"]).path.strip("/")):
                        meta.update(status="unavailable", is_active=False, deactivation_reason=PROGRAM_PAGE_GONE,
                                    deactivated_at=capture["attempted_at"])
                        record["application"]["application_url"] = None
                records.append(record)
                evidence["seed_records"] += 1
            except Exception:  # noqa: BLE001
                evidence["normalization_failed"] += 1
                logger.warning("campus_graph: program normalization failed")
        records.extend(discovered)
        evidence["discovered_records"] += len(discovered)
    # The key of every program(...) entry in the sources this call collected,
    # whether or not its record normalized or survives the dedupe below: merge
    # retires a stored program row in the file those sources publish to once
    # its key is gone from them, so a key moved to the other file's sources
    # retires its old row on the run that publishes the old row. A config with
    # no program(...) entry at all proves nothing and lists None, which
    # retires nothing; one whose collected sources alone list none lists [].
    evidence["listed_program_keys"] = sorted({
        spec["key"] for source in sources for spec in source.get("programs", [])
    }) if any(source.get("programs") for source in school.get("sources", [])) else None
    # The same for the sources left to the other file's run: a closed row
    # there whose key they no longer list retires on that run, and until then
    # holds the program's last reading for merge.
    evidence["other_file_program_keys"] = sorted({
        spec["key"] for source in school.get("sources", []) if source not in sources
        for spec in source.get("programs", [])
    }) if any(source.get("programs") for source in school.get("sources", [])) else None
    counts = evidence["condition_capture_counts"]
    evidence["condition_capture_complete"] = bool(sum(counts.values()) and not counts["failed"] and not counts["unsupported"])
    records, dropped = _dedupe_with_program_scope(records, [])
    if dropped:
        logger.info("%s: dropped %d intra-batch duplicate(s)", school["school_slug"], dropped)
    return records, evidence


def fetch_and_normalize(school: dict, deep: bool = False) -> list[dict]:
    records, _evidence = fetch_and_normalize_with_evidence(school, deep=deep)
    return records


NO_LONGER_LISTED = "no_longer_listed"
PROGRAM_PAGE_GONE = "program_page_gone"


def _configured_program_row(opp: dict, school_slug: str) -> bool:
    """Whether ``opp`` is a stored row made from this school's program(...) entries.

    The id derives from (school slug, emitted source, program key), so it names
    the owner even for an "open" row, whose ``school`` is None, and for rows
    written before ``collector_school`` existed. Discoveries carry no
    ``collector_key``, so they never match.
    """
    metadata = opp.get("metadata")
    if not isinstance(metadata, dict):
        return False
    key, source = metadata.get("collector_key"), opp.get("source")
    return (
        isinstance(key, str) and bool(key)
        and isinstance(source, str) and bool(source)
        and opp.get("id") == _hash_id(school_slug, source, key)
    )


def _program_record(opp: dict) -> bool:
    """Whether ``opp`` was made from a program(...) entry, not discovered."""
    metadata = opp.get("metadata")
    return isinstance(metadata, dict) and bool(metadata.get("collector_key")) and not metadata.get("discovered")


def _retired_as_unlisted(opp: dict) -> bool:
    metadata = opp.get("metadata")
    return (
        isinstance(metadata, dict)
        and metadata.get("is_active") is False
        and metadata.get("deactivation_reason") == NO_LONGER_LISTED
    )


def _listing_applies(opp: dict) -> bool:
    """Whether the listing rule acts on a stored program row: an active one,
    or one inactive only because its page said applications are closed.

    A closed row it skipped kept its claim on its URL, so a program moved or
    renamed with that URL was dropped as the row's near-duplicate on every
    run, and never listed again even after its page reopened. A row inactive
    for any other reason (no_longer_listed, school_unsupported) is left as it
    is.
    """
    metadata = opp["metadata"]
    return (metadata.get("is_active") is not False
            or metadata.get("deactivation_reason") == PROGRAM_PAGE_GONE
            or (metadata.get("status") == "closed" and metadata.get("deactivation_reason") is None))


def _waiting_for_a_read(new_opps: list[dict], existing: list[dict], owned, published: set, other_file_keys) -> set:
    """The ids of incoming program records left out until a run reads their
    page, because a row that carries their program says the page was closed.

    A record waits when this run read nothing for it (a quick run, or its
    page failed to load), it is new or its own row retired as no longer
    listed, and a closed row that ``owned`` accepts shares its URL or title
    and either has the record's key, retired as no longer listed in a file
    this run publishes (``published`` holds the school value of those
    files), or sits in the other file under a key that file's sources no
    longer list (``other_file_keys``; None, not known, counts every key).
    That row holds the program's last reading after a rename or move with
    its URL, a rename back, or a move back; in the other file it retires only
    on that file's run, so it holds a program renamed and moved in one edit,
    or renamed and moved back, until then. A record on a page its config
    shares with another program (shared_program_page) waits too: it skips
    the near-duplicate filter because the page is not its identity, but what
    the page said still holds. The hold does not look at how old the closed
    reading is, so a program back to its own retired row waits behind a row
    on its page that retired closed (another program's on a shared page, or
    its own under a key it dropped) even after a later run read the page
    open, as a new record there does.
    """
    incoming_ids = {opp.get("id") for opp in new_opps}
    closed = [row for row in existing if isinstance(row.get("metadata"), dict)
              and row["metadata"].get("status") in {"closed", "unavailable"}
              and row.get("id") not in incoming_ids and owned(row)]
    if not closed:
        return set()
    stored = {row.get("id"): row for row in existing}
    waiting = set()
    for opp in new_opps:
        own = stored.get(opp.get("id"))
        if (not _program_record(opp) or opp["metadata"].get("seed_page_verified") is True
                or (own is not None and not _retired_as_unlisted(own))):
            continue
        claims = [row for row in closed if row["metadata"]["collector_key"] == opp["metadata"]["collector_key"]
                  or (row.get("school") in published and _retired_as_unlisted(row))
                  or (row.get("school") not in published
                      and (other_file_keys is None or row["metadata"]["collector_key"] not in other_file_keys))]
        if claims and dedupe_against_existing([opp], claims)[1]:
            waiting.add(opp["id"])
    return waiting


def merge_into_processed(
    new_opps: list[dict],
    *,
    complete_recursive_sources: set[str] | frozenset[str] = frozenset(),
    school_slug: str | None = None,
    condition_capture_updates: list[dict] | None = None,
    listed_program_keys: set[str] | frozenset[str] | None = None,
    national: bool | None = None,
    other_file_program_keys: set[str] | frozenset[str] | None = None,
) -> tuple[int, int]:
    """Upsert records and retire what this run proves is gone.

    Absence is authoritative only for source names whose complete deep crawl
    was explicitly supplied by ``fetch_and_normalize_with_evidence``. The
    default empty set preserves all old records, as do partial/failed crawls.

    ``listed_program_keys`` holds that evidence's key for every program(...)
    entry in the sources the fetch collected, and ``national`` repeats the
    fetch's argument: False for the sources that publish in the school's
    shard, True for those that publish in national.json, None for both. A
    stored program row of the school, active or closed by its page, in a file
    this run publishes, whose key is not listed for that file was dropped from
    it, and is retired as ``no_longer_listed``, never deleted; a closed row
    keeps its closure. An empty listing retires every such row; the None
    default retires nothing. A retired row whose program is listed again comes
    back as it was, closed if its page had closed it. A program moved between
    sources of one file (campus and lab) keeps its key but gets another id:
    its old row retires the same way, and its record replaces it.

    Each file is written only by its own scheduled run (refresh-data.yml
    splits --only-shards), so a program moved between the school's shard and
    national.json retires from the old file on that file's run. A record of
    it arriving in the new file while its old row is still active is held
    back, so the program is listed from its old row until that retires, then
    missing until the new file's next run, and never listed twice. The hold
    matches the key, so a program renamed in the same edit is not held. A
    closed old row is not listed and holds nothing back, but a record sharing
    its URL or title is dropped as its near-duplicate until it retires, and
    after that until a run loads the record's page. That wait also holds a
    record on a page its config shares with another program, and a program
    renamed back to a key, or moved back to a file, where its row retired.
    Only a closed row that has the record's key, retired in a file this run
    publishes, or sits in the other file under a key
    ``other_file_program_keys`` (the evidence's keys for the sources the
    fetch left to that file's run) no longer lists makes a record wait. Such
    a row in the other file retires only on that file's run, so a program
    renamed and moved in one edit, or back, waits until then too. The None
    default counts every key there.
    """

    if not PROCESSED_FILE.exists():
        return (0, 0)
    if any(
        not isinstance(source, str) or not source.strip()
        for source in complete_recursive_sources
    ):
        raise ValueError("complete recursive source names must be nonempty strings")
    if complete_recursive_sources and not school_slug:
        raise ValueError("school_slug is required for discovery retirement")
    if listed_program_keys is not None and not school_slug:
        raise ValueError("school_slug is required for program retirement")
    with PROCESSED_FILE.open("r", encoding="utf-8") as f:
        existing = json.load(f)
    apply_condition_capture_updates(existing, condition_capture_updates)
    observed_discovered_ids = {
        opp.get("id")
        for opp in new_opps
        if (
            opp.get("id")
            and opp.get("school") == school_slug
            and isinstance(opp.get("source_type"), str)
            and opp["source_type"].startswith("campus_")
            and isinstance(opp.get("metadata"), dict)
            and opp["metadata"].get("discovered") is True
            and opp["metadata"].get("collector_source")
            in complete_recursive_sources
        )
    }
    # The school value of the rows in the files this run publishes: an "open"
    # row (school None) lives in national.json, the school's other rows in
    # its own shard.
    published = {None, school_slug} if national is None else {None if national else school_slug}
    # Each incoming program record's id by its key and the school value of its file.
    arriving = {(opp["metadata"]["collector_key"], opp.get("school")): opp.get("id")
                for opp in new_opps if _program_record(opp)}
    retired_programs = 0
    held: set[tuple[str, str | None]] = set()
    if listed_program_keys is not None:
        deactivated_on = datetime.now(UTC).date().isoformat()
        for opp in existing:
            if not _configured_program_row(opp, school_slug) or not _listing_applies(opp):
                continue
            key = opp["metadata"]["collector_key"]
            # The program's record, had it moved to the other file.
            moved = (key, school_slug if opp.get("school") is None else None)
            if opp.get("school") not in published:
                # Another run writes this row's file, so retiring it here would
                # never publish. Its moved record waits for that run: held
                # while the row is listed, and while it is closed, dropped as
                # its near-duplicate if it shares the row's URL or title.
                if moved in arriving and opp["metadata"].get("is_active") is not False:
                    held.add(moved)
                continue
            # A key listed only because it moved to the other file, which the
            # same call collected, is not listed for this one. Nor is one that
            # moved between sources of this file (campus and lab): its record
            # has another id, and replaces this row as a renamed key's does.
            if key in listed_program_keys and moved not in arriving and arriving.get(
                    (key, opp.get("school")), opp.get("id")) == opp.get("id"):
                continue
            opp["metadata"]["is_active"] = False
            opp["metadata"]["deactivated_at"] = deactivated_on
            opp["metadata"]["deactivation_reason"] = NO_LONGER_LISTED
            retired_programs += 1
    if retired_programs:
        logger.info(
            "campus_graph: %s: retired %d program record(s) no longer in its config",
            school_slug,
            retired_programs,
        )
    if held:
        new_opps = [opp for opp in new_opps if not (
            _program_record(opp) and (opp["metadata"]["collector_key"], opp.get("school")) in held)]
        logger.info(
            "campus_graph: %s: held %d moved program record(s) until their old row retires",
            school_slug,
            len(held),
        )
    # This school's program rows retired as no longer listed keep no claim on
    # their URL or title against its incoming program(...) records: held
    # against them, a retired row would suppress whatever replaced it (a
    # renamed key), and the program would vanish instead of moving. Every
    # other row keeps its claim, and so do these against discoveries, which
    # find a page rather than a replacement, and a closed one against a record
    # whose page this run did not load.
    incoming_ids = {opp.get("id") for opp in new_opps}
    released = [
        row for row in existing
        if school_slug
        and row.get("id") not in incoming_ids
        and _retired_as_unlisted(row)
        and _configured_program_row(row, school_slug)
    ]
    released_ids = {row.get("id") for row in released}
    new_opps, dropped = _dedupe_with_program_scope(
        new_opps, [row for row in existing if row.get("id") not in released_ids])
    if released:
        # A discovery already stored is an upsert, never a near-duplicate.
        stored_ids = {row.get("id") for row in existing}
        found = [opp for opp in new_opps if not _program_record(opp) and opp.get("id") not in stored_ids]
        survivors, lost = dedupe_against_existing(found, released)
        lost_ids = {opp.get("id") for opp in found} - {opp.get("id") for opp in survivors}
        new_opps = [opp for opp in new_opps if opp.get("id") not in lost_ids]
        dropped += lost
    # A row retired while its page said closed, in a file this run publishes,
    # gives up its claim only to a record whose page this run loaded. A quick
    # run, or one whose page failed to load, read nothing: the record would
    # land listed, though the page last said closed. The first run that reads
    # it hands over. The same holds for a record coming back to its own
    # retired row, and a closed row in the other file holds either back under
    # its key or one that file no longer lists.
    waiting = _waiting_for_a_read(
        new_opps, existing, lambda row: bool(school_slug) and _configured_program_row(row, school_slug), published,
        other_file_program_keys)
    if waiting:
        new_opps = [opp for opp in new_opps if opp.get("id") not in waiting]
        dropped += len(waiting)
    if dropped:
        logger.info("campus_graph: suppressed %d near-duplicate(s) vs corpus", dropped)
    index = {o.get("id"): o for o in existing if o.get("id")}
    added = updated = 0
    for opp in new_opps:
        if opp["id"] in index:
            existing_opp = index[opp["id"]]
            opp["metadata"]["first_seen_at"] = existing_opp.get(
                "metadata", {}).get("first_seen_at", opp["metadata"]["first_seen_at"])
            existing_metadata = existing_opp.get("metadata", {})
            if _retired_as_unlisted(existing_opp):
                # Listed again, which disproves the absence that retired it.
                # Carry forward the state it was retired from: active, unless
                # its page had closed it. The retirement stamps leave with the
                # old metadata.
                existing_metadata = {
                    **existing_metadata, "is_active": existing_metadata.get("status") not in {"closed", "unavailable"}
                }
            unverified_seed = (
                not opp["metadata"].get("discovered")
                and opp["metadata"].get("seed_page_verified") is not True
            )
            same_page = _same_page_url(existing_opp.get("url"), opp.get("url"))
            if existing_metadata.get("reference_only") is True and unverified_seed:
                # A config edit alone does not make reference material an
                # application: that waits for a run that reads the page.
                opp["metadata"].update(reference_only=True, status="unknown")
                opp["application"]["application_url"] = None
            ambiguous_status = opp["metadata"].get("status") == "unknown"
            if unverified_seed or ambiguous_status:
                # A quick or failed fetch read nothing, so the row keeps what
                # the page last said.
                carried = ("status", "is_active")
                stored_status = existing_metadata.get("status")
                if opp["metadata"].get("reference_only") is True:
                    # The stored word and title read the page as a listing,
                    # which reference material is not.
                    carried = ()
                elif opp["metadata"].get("status") == "unavailable":
                    # A missing page supersedes a former "open", but does not
                    # replace an independent retirement with a recoverable one.
                    carried = ()
                    if (existing_metadata.get("is_active") is False
                            and existing_metadata.get("deactivation_reason") not in {None, PROGRAM_PAGE_GONE, NO_LONGER_LISTED}):
                        opp["metadata"].update({key: existing_metadata[key] for key in
                                                ("status", "deactivation_reason", "deactivated_at") if key in existing_metadata})
                elif unverified_seed and same_page and stored_status == "unavailable":
                    carried = ("status", "is_active")
                    opp["metadata"]["deactivation_reason"] = PROGRAM_PAGE_GONE
                    opp["application"]["application_url"] = None
                elif unverified_seed and stored_status == "unavailable":
                    # The 404 or 410 was the old address's answer. It does not
                    # retire the page the program moved to.
                    carried = ()
                elif unverified_seed and not same_page and stored_status == "open":
                    # The old page's "open" says nothing about the page the
                    # program moved to; only a stored retirement survives.
                    carried = ("is_active",) if existing_metadata.get("is_active") is False else ()
                elif not unverified_seed and stored_status in {"open", "closed", "unavailable"}:
                    # A page that loaded and no longer says applications are
                    # open, or closed, ends the stored word: it was the page's,
                    # and the page has stopped saying it. A closure's
                    # inactivity ends with it; an open row's inactivity is a
                    # retirement, and survives.
                    retired = stored_status == "open" and existing_metadata.get("is_active") is False
                    carried = ("is_active",) if retired else ()
                for key in carried:
                    if key in existing_metadata:
                        opp["metadata"][key] = existing_metadata[key]
                if unverified_seed and same_page:
                    if "last_verified" in existing_metadata:
                        opp["metadata"]["last_verified"] = existing_metadata[
                            "last_verified"
                        ]
                if "status" in carried and (
                    existing_metadata.get("status") in {"open", "closed"}
                    or existing_metadata.get("is_active") is False
                ):
                    opp["title"] = existing_opp.get("title", opp["title"])
            if (opp["metadata"].get("deactivation_reason") == PROGRAM_PAGE_GONE
                    and existing_metadata.get("deactivation_reason") == PROGRAM_PAGE_GONE
                    and existing_metadata.get("deactivated_at")):
                opp["metadata"]["deactivated_at"] = existing_metadata["deactivated_at"]
            from .uiuc_faculty import carry_forward_contact_instruction_sources

            dsi_cohort.retain_notice(existing_opp, opp)
            carry_forward_contact_instruction_sources(existing_opp, opp)
            existing_opp.update(opp)
            updated += 1
        else:
            existing.append(opp)
            index[opp["id"]] = opp
            added += 1
    retired = 0
    if complete_recursive_sources:
        deactivated_at = datetime.now(UTC).replace(tzinfo=None).isoformat()
        for opp in existing:
            metadata = opp.get("metadata")
            if (
                opp.get("id") in observed_discovered_ids
                or opp.get("school") != school_slug
                or not isinstance(opp.get("source_type"), str)
                or not opp["source_type"].startswith("campus_")
                or not isinstance(metadata, dict)
                or metadata.get("discovered") is not True
                or metadata.get("discovered_page_verified") is not True
                or metadata.get("collector_source")
                not in complete_recursive_sources
                or metadata.get("is_active") is False
            ):
                continue
            metadata["is_active"] = False
            metadata["status"] = "unknown"
            metadata["deactivated_at"] = deactivated_at
            metadata["deactivation_reason"] = (
                "absent_from_complete_recursive_crawl"
            )
            retired += 1
    if retired:
        logger.info(
            "campus_graph: retired %d absent verified discovery record(s)",
            retired,
        )
    atomic_write_json(PROCESSED_FILE, existing)
    return (added, updated)


def quarantine_unverified_discovered(
    opps: list[dict],
    *,
    collector_sources: set[str] | frozenset[str],
) -> int:
    """Hide legacy crawl discoveries that never proved their detail page.

    Older collector versions emitted a parent-page anchor as active and
    "verified" before loading the linked detail page. Preserve the row for
    audit/history, but do not keep showing it as a live opportunity.
    """

    quarantined = 0
    deactivated_at = datetime.now(UTC).replace(tzinfo=None).isoformat()
    for opp in opps:
        source_type = opp.get("source_type")
        metadata = opp.get("metadata")
        collector_source = (
            metadata.get("collector_source")
            if isinstance(metadata, dict)
            else None
        )
        if (
            not isinstance(source_type, str)
            or not source_type.startswith(("campus_", "ucb_"))
            or not isinstance(metadata, dict)
            or metadata.get("discovered") is not True
            # Recursive campus crawlers stamp their configured source. Other
            # collectors also use ``discovered`` for legitimate sitemap/API
            # records (notably UCSB URCA), so that generic flag is insufficient
            # authority for a corpus-wide migration.
            or not isinstance(collector_source, str)
            or not collector_source.strip()
            or collector_source not in collector_sources
            or metadata.get("urca_record_id") is not None
            or metadata.get("discovered_page_verified") is True
            or metadata.get("is_active") is False
        ):
            continue
        metadata["is_active"] = False
        metadata["deactivated_at"] = deactivated_at
        metadata["deactivation_reason"] = (
            "legacy_discovery_missing_detail_page_evidence"
        )
        metadata["quarantined_unverified_discovery"] = True
        quarantined += 1
    return quarantined


def source_breakdown(opps: list[dict]) -> dict:
    return {
        "total": len(opps),
        "by_source": dict(Counter(o.get("source") for o in opps)),
        "by_source_type": dict(Counter(o.get("campus_source_type") for o in opps)),
        "by_opportunity_type": dict(Counter(o.get("opportunity_type") for o in opps)),
        "discovered": sum(1 for o in opps if o.get("metadata", {}).get("discovered")),
    }
