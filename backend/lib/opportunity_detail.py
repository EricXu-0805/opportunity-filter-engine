"""Per-field detail truth for one opportunity (M03).

The detail page answers ten questions about a record — school, department,
professor or lab, research content, eligibility, required skills, timing,
funding, location and application method. Before this module each answer was
whatever value happened to sit in the flat record, and the flat record cannot
tell three very different states apart:

* **source** — a collector read the value off the page it links to;
* **inferred** — we produced it: a keyword scan, a model, a program policy, an
  estimate, or a constant the collector writes on every record it emits;
* **unknown** — nobody said.

The third state is the one the flat record loses most often. A collector that
writes ``citizenship_required: False`` on every row turns "the page said
nothing" into "no citizenship requirement", and a UI then tells an
international student they may apply. So this module does not trust a value
because it is present. Every facet is classified by an explicit rule — an
inference stamp (``src.evidence.stamp_inferred``), or a collector template
registered below — and anything no rule vouches for is ``unknown``.

Two invariants the tests hold this module to:

1. **Values are read from the public projection, never from the canonical
   record.** ``project_public_opportunity_payload`` has already stripped offer
   terms from unverified kinds, neutralized faculty-directory templates and
   cleared the application URL on historical targets. Reading the canonical
   record here would quietly re-publish all of it. The canonical record is
   consulted only for *how* a value was produced (stamps, collector name).
2. **Nothing collapses.** unknown is never rendered as false, unpaid, not
   eligible, or "no deadline". An absent deadline is ``unknown``; an unknown
   pay value is ``unknown``; ``citizenship_required: False`` counts as a
   stated "not required" only when the same record states that international
   students are welcome.

The wire shape is deliberately boring so a client cannot misread it::

    "detail_fields": {
      "version": "m03-v2",
      "fields": {
        "<field>": {
          "state": "source" | "inferred" | "unknown",
          "explicit": {"<facet>": <value>, ...},
          "inferred": {"<facet>": {"value": <value>, "basis": "<basis>", "source_name"?: str,
                                   "evidence"?: {"source_url": str | null, "reviewed_on": str}}, ...},
          "unknown": ["<facet>", ...],
          "quotes": {"<facet>": {"text": str, "source_url": str | null, "observed_at": str | null}, ...},
          "provenance": {"source_url": str | null, "observed_at": str | null}
        }
      }
    }

``explicit`` / ``inferred`` are the ``<field>_explicit`` / ``<field>_inferred``
split the M03 brief asks for (``eligibility.explicit`` is eligibility_explicit,
``research_content.inferred.research_areas`` is research_areas_inferred). A
facet may sit in ``explicit`` and ``inferred`` at once (a professor's stated
research text beside topic tags we derived); it is in ``unknown`` only when it
is in neither. ``quotes`` holds the page's own sentence for an ``explicit``
facet that was checked against page text, with where and when it was read: a
campus program's configured value, shown as the page's only where the page
text its row carries states it (`src.evidence.configured_fact`). ``evidence``
is where and when one of us read about a value we typed in ourselves (a
faculty rank from the reviewed-profile table): never the source of its words.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date
from urllib.parse import urlsplit

# Module import, not a name import: the public projector imports this module
# for `paid_basis`/`location_basis`/`keywords_basis`/`skills_basis`, and a name
# import would fail on whichever side of that cycle loads second.
from backend.lib import public_projection
from src.collectors.bu_questrom_research import is_reviewed_home
from src.collectors.simplify_internships import _SPONSORSHIP_MAP as _SIMPLIFY_SPONSORSHIP_MAP
from src.collectors.simplify_internships import title_class_years as simplify_title_class_years
from src.evidence import (
    CAMPUS_PROGRAM_SUFFIXES,
    CONFIGURED_PROGRAM_METHOD,
    FACT_STATED,
    SRO_NOTE_WINDOW_RE,
    campus_constant_keywords,
    configured_fact,
    configured_value_unstated,
    inferred_method,
    is_configured_program,
    is_read_off_the_page,
    is_retired_title,
    keywords_are_source_labels,
    keywords_are_source_topics,
    record_kind,
    source_last_seen_at,
)
from src.normalizers import bu_stars, fodommat, host_program_terms
from src.normalizers.reviewed_faculty_profiles import REVIEWS
from src.normalizers.school_audience import reviewed_program_audience
from src.program_windows import reviewed_window

# v2 adds the `configured` basis. A v1 client would read that basis as
# unrecognised and show the facet as unknown; on a version it does not know it
# falls back to the legacy sections, which already name a configured list.
DETAIL_FIELDS_VERSION = "m03-v2"

DETAIL_FIELD_NAMES = (
    "school",
    "department",
    "professor_or_lab",
    "research_content",
    "eligibility",
    "required_skills",
    "timing",
    "funding",
    "location",
    "application_method",
)

# Every facet each field can report, in display order. A facet missing from a
# record is reported under `unknown` — the list is what makes "not provided"
# a statement rather than an absence the UI has to notice.
FIELD_FACETS: dict[str, tuple[str, ...]] = {
    "school": ("institution",),
    "department": ("department",),
    "professor_or_lab": ("principal_investigator", "faculty_rank", "lab_or_program"),
    "research_content": ("research_areas",),
    "eligibility": (
        "class_year",
        "majors",
        "min_gpa",
        "international_students",
        "citizenship",
        "work_authorization_notes",
    ),
    # `required` is only ever a source-backed facet. An inferred skill list is
    # reported as `mentioned`, never as `required`: a skill our tagger read out
    # of prose is not a hard requirement of the program, and naming the facet
    # `required` would make it one for every consumer of the wire.
    "required_skills": ("required", "preferred", "mentioned"),
    "timing": ("deadline", "rolling", "application_window", "start_date", "duration", "posted_date"),
    "funding": ("paid", "compensation"),
    "location": ("location", "remote_option"),
    "application_method": ("application_url", "contact_method", "requirements", "effort"),
}

# Public names for how an inferred value was produced. Collector method names
# ("rule:federal_org", "llm:bio_extraction") stay server-side, exactly as the
# target-truth evidence keys do: a client that branched on them would be
# coupled to one collector's implementation.
BASIS_TEXT_SCAN = "text_scan"             # keyword/regex read of page prose
BASIS_MODEL = "model_extraction"          # LLM read of page prose
BASIS_ENRICHMENT = "external_enrichment"  # matched third-party record (OpenAlex)
BASIS_ESTIMATE = "estimate"               # computed from another date/value
BASIS_PROGRAM_POLICY = "program_policy"   # a published rule of the funding program
BASIS_COLLECTOR_DEFAULT = "collector_default"  # a constant the collector writes on every row
BASIS_CONFIGURED = "configured"           # this record's own value, typed into our config
BASIS_DERIVED = "derived_from_source"     # restated from a different source fact
BASIS_SYSTEM_TAG = "system_tag"           # a tag or category-map value we assign

_STAMP_PREFIX_BASIS = {
    "rule": BASIS_TEXT_SCAN,
    "llm": BASIS_MODEL,
    "derived": BASIS_ENRICHMENT,
    "estimate": BASIS_ESTIMATE,
    "policy": BASIS_PROGRAM_POLICY,
    "default": BASIS_COLLECTOR_DEFAULT,
    "tag": BASIS_SYSTEM_TAG,
}

STATE_SOURCE = "source"
STATE_INFERRED = "inferred"
STATE_UNKNOWN = "unknown"

# ---------------------------------------------------------------------------
# Collector template registry
# ---------------------------------------------------------------------------
# Values a collector writes as a constant rather than reading them off the
# page. Each entry was read out of the collector's own record builder; the
# comment names the line of reasoning, not just the file. Registered here so a
# legacy record degrades at serve time without a re-scrape, and so the
# backfill report can count what still carries one.

# Sources whose `location` is read off the posting itself. Every other
# collector writes its host school's city — `faculty_graph`, `campus_graph`,
# `ucb_common`, `ucb_campus`, `ucsb_urca_projects`, `uiuc_faculty` — which is
# where the institution is, not where the work happens. A remote internship
# posted by a Berkeley lab is not in Berkeley.
_LOCATION_FROM_POSTING = frozenset({"simplify_internships", "handshake", "manual", "uiuc_sro"})
# Collectors that parse a location when the page has one and fall back to the
# campus otherwise. Only the fallback value is the template.
_LOCATION_CAMPUS_FALLBACK = {
    "ucb_urap_projects": "Berkeley, CA",
    "uiuc_our_rss": "Champaign, IL",
}
# NSF REU records carry the city the award record names as the place of the
# work. That is a reading of the award record, not a statement on a posting.
_LOCATION_FROM_AWARD = frozenset({"nsf_reu"})
# Remote/on-site status parsed from the posting.
_REMOTE_FROM_POSTING = frozenset({"simplify_internships", "handshake", "manual"})

# Class-year lists written as defaults. The four-year list is what every
# program collector writes when the page names no year ("open to
# undergraduates" is not a class-year restriction, and it is not a statement
# that all four are welcome either). The three-year lists are the Simplify /
# Handshake / UCB-campus template and the one NSF REU rows were written with
# until 2027-01; those rows now name only the years the abstract does.
_TEMPLATE_CLASS_YEARS = frozenset({
    ("freshman", "junior", "senior", "sophomore"),
    ("junior", "senior", "sophomore"),
    ("freshman", "junior", "sophomore"),
})

# Paid values a collector hard-codes. Simplify writes "stipend" on every
# corporate internship because its source feed has no compensation field (the
# DQ-3 comment in the collector says as much); NSF REU writes "yes" because the
# REU solicitation mandates a stipend. Both are reasonable expectations and
# both are ours, not the posting's.
_PAID_TEMPLATES = {
    "simplify_internships": ("stipend", BASIS_COLLECTOR_DEFAULT),
    "nsf_reu": ("yes", BASIS_PROGRAM_POLICY),
}
# Compensation prose a collector writes as a constant.
_COMPENSATION_TEMPLATES = {
    "nsf_reu": BASIS_PROGRAM_POLICY,  # "NSF-funded stipend"
}
# Timing constants. "Summer" on an NSF record is the solicitation's; a number of
# weeks is the abstract's and carries its stamp. Rows NSF stopped listing before
# 2027-01 still hold the AWARD start date and a fixed "Summer (8-10 weeks)".
_START_DATE_TEMPLATES = {"nsf_reu": BASIS_ESTIMATE}
_DURATION_TEMPLATES = {"nsf_reu": BASIS_PROGRAM_POLICY}
_REMOTE_TEMPLATES = {"nsf_reu": BASIS_PROGRAM_POLICY}  # "no": an REU Site is in person unless its abstract says online

# International-student answers restated from a different source fact.
# Simplify states a SPONSORSHIP status; "Does Not Offer Sponsorship" became
# international_friendly="no" even though CPT/OPT still apply to internships.
# NSF REU writes "no" from the solicitation's citizenship rule.
_INTL_TEMPLATES = {
    "simplify_internships": BASIS_DERIVED,
    "nsf_reu": BASIS_PROGRAM_POLICY,
    # Restated from the SRO page's own "Citizenship Requirement" field.
    "uiuc_sro": BASIS_DERIVED,
}
_CITIZENSHIP_TEMPLATES = {"nsf_reu": BASIS_PROGRAM_POLICY}

# The sentence our Simplify collector writes for the listing label "Does Not
# Offer Sponsorship": an intl "no" with no citizenship rule (M110).
SIMPLIFY_NO_SPONSORSHIP_LABEL = "Does Not Offer Sponsorship"
SIMPLIFY_NO_SPONSORSHIP_NOTE = _SIMPLIFY_SPONSORSHIP_MAP[SIMPLIFY_NO_SPONSORSHIP_LABEL][2]


def simplify_no_sponsorship_only(opportunity: dict, elig: dict) -> bool:
    """A Simplify listing whose one restriction is its label "Does Not Offer
    Sponsorship": the intl "no" our collector wrote for that label, with no
    citizenship rule and no intl answer we configured or read off a page.

    One rule for two readers (M121): the ranker lists such a listing for an
    international student rather than excluding it, and the public projector
    marks it `international_basis: "no_sponsorship"` so the card's badge says
    the label rather than "US Only".
    """
    return (
        elig.get("international_friendly", "unknown") == "no"
        and elig.get("citizenship_required") is not True
        and opportunity.get("source") == "simplify_internships"
        and elig.get("work_auth_notes") == SIMPLIFY_NO_SPONSORSHIP_NOTE
        and (opportunity.get("metadata") or {}).get("simplify_sponsorship") == SIMPLIFY_NO_SPONSORSHIP_LABEL
        and not is_read_off_the_page(opportunity, "eligibility.international_friendly")
    )
# Collectors that read citizenship off a labelled field, so a False is the
# page's "No Citizenship Requirements" rather than a template.
_CITIZENSHIP_FROM_FIELD = frozenset({"uiuc_sro"})

# The SRO database states each record on its own detail page; the record's
# `source_url` is the paginated list it was found on, which moves as rows are
# added and states none of the eligibility, pay or timing fields.
_DETAIL_PAGE_SOURCES = frozenset({"uiuc_sro"})
# Collectors that write a listing's topics and majors through a map keyed on
# the source's category (Simplify's "Software Engineering" becomes Computer
# Science, Data Science, …): our tags, not words on the posting.
_CATEGORY_MAP_SOURCES = frozenset({"simplify_internships"})

# Sources whose eligibility lists (majors, skills) a person typed in from one
# posting: manual rows. Every other collector fills them from a keyword bank
# or a category map. Campus program specs (campus_graph, ucb_campus) were
# treated as curated until a 2026-10-09 check of 31 live program pages found
# none of 12 configured major lists on the page: they are configuration
# (`is_configured_program`), reported as `configured`.
_CURATED_SOURCES = frozenset({"manual"})

# Application requirement flags are only ever typed by a person for manual
# rows. Simplify writes requires_resume="yes" on every record; an NSF record
# says "yes" only where the abstract asks for the paper.
_REQUIREMENT_EXPLICIT_SOURCES = frozenset({"manual"})
_REQUIREMENT_FIELDS = (
    ("requires_resume", "resume"),
    ("requires_cover_letter", "cover_letter"),
    ("requires_transcript", "transcript"),
    ("requires_recommendation", "recommendation"),
)

# NSF records put the NSF program element ("REU Sites") in `department`. It is
# the funding program, not an academic department.
_DEPARTMENT_NOT_A_DEPARTMENT = frozenset({"nsf_reu"})

_ROLLING_NOTE_RE = re.compile(r"\brolling\b", re.IGNORECASE)
_ISO_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")
_MAX_TEXT = 600
_MAX_LIST = 20


def note_says_rolling(note: object) -> bool:
    """Whether a deadline note says applications are rolling."""
    return isinstance(note, str) and bool(_ROLLING_NOTE_RE.search(note))


def _is_curated_source(source: str) -> bool:
    return source in _CURATED_SOURCES


def _configured(canonical: dict, facet: str) -> tuple[str | None, dict | None]:
    """(basis, quote) for a value a campus program spec wrote.

    No basis and the page's own sentence, with where and when it was read,
    when the page text the row carries states the value
    (`src.evidence.configured_fact`); `configured` when it does not, or says
    otherwise: that program's own entry in our config, not a constant on every
    row of its source. (None, None) on any other row.
    """
    if not is_configured_program(canonical):
        return None, None
    fact = configured_fact(canonical, facet)
    if fact.state != FACT_STATED or not fact.quote:
        return BASIS_CONFIGURED, None
    return None, {
        "text": fact.quote,
        "source_url": public_projection.safe_public_http_url(fact.source_url),
        "observed_at": _date(fact.observed_at),
    }


def _stamped_or_configured(canonical: dict, path: str, facet: str) -> tuple[str | None, dict | None]:
    """(basis, quote) for a major or class-year list: an inference stamp on
    ``path`` wins over the configuration.

    An unstamped list a program spec carries is `configured`, the basis the
    projector publishes as majors_basis / preferred_year_basis.
    """
    stamped = _basis_for(canonical, path)
    if stamped is not None:
        return stamped, None
    quote = fodommat.host_quote(canonical, path.removeprefix("eligibility."))
    return (None, quote) if quote is not None else _configured(canonical, facet)


def class_years_are_template(years: object) -> bool:
    """Whether a class-year list is one of the defaults collectors write."""
    values = [y.lower() for y in _str_list(years)]
    return tuple(sorted(y for y in values if y != "unknown")) in _TEMPLATE_CLASS_YEARS


def pi_name_basis(canonical: dict) -> str | None:
    """Why a record's pi_name is not a name read off its page, or None.

    Shared with the public projector, which removes any pi_name that has one.
    """
    stamped = _basis_for(canonical, "pi_name")
    if stamped is not None:
        return stamped
    # campus_graph and ucb_campus write pi_name None on every row, configured
    # or discovered; a name there was scraped later by pi_enricher's page
    # scan — 19 of 19 on the 2026-10-09 corpus are headings or navigation
    # ("Team ProjectsGroup Conference Travel").
    if str(canonical.get("source") or "").endswith(CAMPUS_PROGRAM_SUFFIXES) and canonical.get("pi_name"):
        return BASIS_TEXT_SCAN
    # An internship listing is a company's posting and has no PI: the
    # collector writes None. A name there is the word before "Group" or "Lab"
    # in the company, which the contact pass wrote until 2026-11-21 — with no
    # stamp on 47 listings retired that June to August. One Handshake
    # internship posting carries the same; a research job posted there can
    # name a real PI and is left alone.
    internship_posting = canonical.get("source") == "simplify_internships" or (
        canonical.get("source") == "handshake" and canonical.get("source_type") == "internship")
    if internship_posting and canonical.get("pi_name"):
        return BASIS_TEXT_SCAN
    return None


def stated_pi_name(record: dict) -> str:
    """The name that a match or draft may use for a person."""
    name = record.get("pi_name")
    if not isinstance(name, str):
        return ""
    name = name.strip()
    if name.lower() in {"learn more", "none", "n/a", "and robotics", "unknown", ""}:
        return ""
    return name if pi_name_basis(record) is None else ""


# ---------------------------------------------------------------------------
# Value hygiene
# ---------------------------------------------------------------------------

def _text(value: object) -> str | None:
    """A trimmed, capped string, or None for anything empty or non-string.

    ``"unknown"`` is the corpus's own spelling of unknown and is treated as
    absent: it must land in the unknown bucket, not be displayed as a value.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or text.lower() in {"unknown", "n/a", "none", "null"}:
        return None
    return text[:_MAX_TEXT]


def _str_list(value: object) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list | tuple):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in value:
        text = _text(item)
        if text is None:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(text[:120])
        if len(out) >= _MAX_LIST:
            break
    return out


def _date(value: object) -> str | None:
    text = _text(value)
    if text is None or not _ISO_PREFIX_RE.match(text):
        return None
    return text[:32]


def _basis_for(canonical: dict, path: str) -> str | None:
    """The public basis of an inference stamp on ``path``, or None if unstamped."""
    method = inferred_method(canonical, path)
    if method is None:
        return None
    if method == CONFIGURED_PROGRAM_METHOD:
        # The load-time stamp on a program spec's pay, intl answer or
        # citizenship rule its page does not state: that program's own config
        # (`_configured`), not a constant on every row of the source.
        return BASIS_CONFIGURED
    prefix = method.split(":", 1)[0]
    # An unrecognised prefix is still an inference: it must never read as
    # source-backed just because this table has not heard of it yet.
    return _STAMP_PREFIX_BASIS.get(prefix, BASIS_TEXT_SCAN)


# ---------------------------------------------------------------------------
# Field builder
# ---------------------------------------------------------------------------

class _Field:
    """Accumulates one field's facets into the source / inferred buckets."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.explicit: dict[str, object] = {}
        self.inferred: dict[str, dict] = {}
        self.quotes: dict[str, dict] = {}

    def source(self, facet: str, value: object, quote: dict | None = None) -> None:
        if value in (None, "", [], {}):
            return
        self.explicit[facet] = value
        if quote:
            self.quotes[facet] = quote

    def infer(self, facet: str, value: object, basis: str) -> None:
        if value in (None, "", [], {}):
            return
        self.inferred[facet] = {"value": value, "basis": basis}

    def put(self, facet: str, value: object, basis: str | None, quote: dict | None = None) -> None:
        """Source when no basis vouches for an inference, inferred otherwise."""
        if basis is None:
            self.source(facet, value, quote)
        else:
            self.infer(facet, value, basis)

    def build(self, provenance: dict) -> dict:
        standard_facets = FIELD_FACETS[self.name]
        # Some hosts publish additional requirements. They have no unknown
        # placeholder on unrelated programs.
        facets = (*standard_facets, *(key for key in self.explicit if key not in standard_facets))
        explicit = {f: self.explicit[f] for f in facets if f in self.explicit}
        # A facet may carry both: the page's research text AND topic tags we
        # derived from a matched publication record are two different claims,
        # and keeping both is the point of the split. Unknown means neither.
        inferred = {f: self.inferred[f] for f in facets if f in self.inferred}
        unknown = [f for f in facets if f not in explicit and f not in inferred]
        if explicit:
            state = STATE_SOURCE
        elif inferred:
            state = STATE_INFERRED
        else:
            state = STATE_UNKNOWN
        return {
            "state": state,
            "explicit": explicit,
            "inferred": inferred,
            "unknown": unknown,
            "quotes": {f: self.quotes[f] for f in explicit if f in self.quotes},
            "provenance": provenance,
        }


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _school(payload: dict) -> _Field:
    field = _Field("school")
    field.source("institution", _text(payload.get("organization")))
    return field


def _department(payload: dict, canonical: dict, source: str) -> _Field:
    field = _Field("department")
    if source in _DEPARTMENT_NOT_A_DEPARTMENT:
        return field
    department = _text(payload.get("department"))
    if canonical.get("ucb_source_type") and _dict(canonical.get("metadata")).get("discovered"):
        # ucb_campus gives a discovered page its source's first program's
        # department: an astronomy jobs page reads "Chemistry".
        field.infer("department", department, BASIS_COLLECTOR_DEFAULT)
    else:
        field.source("department", department)
    return field


def _faculty_role_quote(payload: dict, receipt: dict, value: str | None) -> dict | None:
    name = _text(payload.get("pi_name"))
    if not value or not name or receipt.get("name") != name or receipt.get("title") != value:
        return None
    profile = public_projection.safe_public_http_url(payload.get("url"))
    source = public_projection.safe_public_http_url(receipt.get("source"))
    if not profile or not source or receipt.get("profile") != profile:
        return None
    if urlsplit(profile).netloc.casefold() != urlsplit(source).netloc.casefold():
        return None
    try:
        checked = date.fromisoformat(receipt["checked_on"])
    except (KeyError, ValueError, TypeError):
        return None
    return {"text": value, "source_url": source, "observed_at": checked.isoformat()}


def historical_faculty_appointment(payload: dict, canonical: dict) -> dict | None:
    """Surface a cited former appointment without publishing the rest of the old offer."""
    metadata = _dict(canonical.get("metadata"))
    rank = _text(_dict(payload.get("metadata")).get("faculty_title"))
    if (canonical.get("source_type") != "faculty_research" or metadata.get("is_active") is not False
            or metadata.get("deactivation_reason") not in ("retired_title", "listed_as_retired", "listed_as_emeritus")
            or not is_retired_title(rank) or not _text(payload.get("pi_name"))):
        return None
    quote = _faculty_role_quote(payload, _dict(metadata.get("faculty_title_observation")), rank)
    return {"title": rank, "source_url": quote["source_url"]} if quote else None


def _professor_or_lab(payload: dict, canonical: dict) -> _Field:
    field = _Field("professor_or_lab")
    # The projector removes a derived pi_name outright (every derived name on
    # the corpus is an institution or a noun), so a pi_name that survives the
    # projection is one a collector read as a person.
    if pi_name_basis(canonical) is None:
        field.source("principal_investigator", _text(payload.get("pi_name")))
    rank = _text(_dict(payload.get("metadata")).get("faculty_title"))
    meta = _dict(canonical.get("metadata"))
    quote = _faculty_role_quote(payload, _dict(meta.get("faculty_title_observation")), rank)
    review = REVIEWS.get(canonical.get("id"))
    if quote or not rank or not review or review.title != rank:
        field.source("faculty_rank", rank, quote)
    elif review.title_quote and rank in review.title_quote.text:
        # A rank the reviewed-profile table typed in, which the page words
        # copied into its entry hold.
        field.source("faculty_rank", rank, {
            "text": review.title_quote.text,
            "source_url": public_projection.safe_public_http_url(review.title_quote.source_url),
            "observed_at": review.title_quote.read_on.isoformat(),
        })
    else:
        # Typed in with no page words to show for it: our entry, with the page
        # the reviewer read as where we read about it, not as its source.
        field.infer("faculty_rank", rank, BASIS_CONFIGURED)
        field.inferred["faculty_rank"]["evidence"] = {
            "source_url": public_projection.safe_public_http_url(review.roster_url),
            "reviewed_on": review.reviewed_on.isoformat(),
        }
    section = _text(_dict(payload.get("metadata")).get("directory_section"))
    section_quote = _faculty_role_quote(payload, _dict(meta.get("faculty_directory_section_observation")), section)
    if section_quote:
        field.source("faculty_directory_section", section, section_quote)
    lab = _text(payload.get("lab_or_program"))
    # Simplify and Handshake copy the employer into lab_or_program. A company
    # is not a lab, and repeating the organization here says nothing new.
    if lab and lab.casefold() != (_text(payload.get("organization")) or "").casefold():
        field.source("lab_or_program", lab)
    return field


def keywords_basis(canonical: dict) -> str | None:
    """Why a record's keywords are not the page's own topics, or None when they are.

    Shared with the public projector, so ``keywords_attribution`` and the
    detail facts' topic row cannot disagree.
    """
    stamped = _basis_for(canonical, "keywords")
    # The source's own topics (`src.evidence.keywords_are_source_topics`, the
    # rule the cold-email paths share): an unstamped faculty row or the SRO;
    # or the labels a feed put on its post (`keywords_are_source_labels`).
    if stamped is not None or keywords_are_source_topics(canonical) or keywords_are_source_labels(canonical):
        return stamped
    source = str(canonical.get("source") or "")
    # Listing keywords are ours on every other collector: Simplify expands
    # its category through a map, campus program specs and manual rows carry
    # tags a person typed (neither read off a page), NSF and the normalizer
    # run a keyword bank over the text.
    if source in _CATEGORY_MAP_SOURCES or _is_curated_source(source) or is_configured_program(canonical):
        return BASIS_SYSTEM_TAG
    return BASIS_TEXT_SCAN


def majors_basis(canonical: dict) -> tuple[str | None, dict | None]:
    """(basis, quote) for a record's major list: why it is not the posting's,
    or None and the page's sentence when it is.

    Shared with the public projector, so ``majors_attribution`` and the detail
    facts' majors row cannot disagree. An inference stamp wins; a program
    spec's unstamped list is `configured` unless its page text states it.
    """
    host_quote = host_program_terms.quote(canonical, "majors")
    if host_quote:
        return None, host_quote
    basis, quote = _stamped_or_configured(canonical, "eligibility.majors", "majors")
    if basis is not None or quote is not None:
        return basis, quote
    source = str(canonical.get("source") or "")
    if _is_curated_source(source):
        return None, None
    if source in _CATEGORY_MAP_SOURCES:
        return BASIS_SYSTEM_TAG, None
    # Every other collector fills majors from a keyword bank or tagger read
    # of prose, stamped or not.
    return BASIS_TEXT_SCAN, None


def skills_basis(canonical: dict, path: str) -> str | None:
    """Why the skill list at ``path`` is not the posting's, or None when it is.

    Shared with the public projector, so ``skills_attribution`` and the
    detail facts' skills row cannot disagree.
    """
    stamped = _basis_for(canonical, path)
    if stamped is None and fodommat.host_quote(canonical, path.removeprefix("eligibility.")):
        return None
    if stamped is None and not _is_curated_source(str(canonical.get("source") or "")):
        # Outside hand-curated rows every skill list is a keyword-bank or
        # tagger read of prose, stamped or not (the tagger's pre-stamp runs
        # left ~2,400 unstamped lists on the internship corpus alone).
        return BASIS_TEXT_SCAN
    return stamped


def _stated_research_text(payload: dict) -> str | None:
    stated = _text(_dict(payload.get("metadata")).get("research_areas_raw"))
    if stated is None:
        areas = payload.get("research_areas")
        stated = _text(areas) if isinstance(areas, str) else (", ".join(_str_list(areas)) or None)
    return stated


_RESEARCH_TEXT_PARTS = re.compile(r"[,;/|&\n•·]|\band\b", re.IGNORECASE)


def research_text_is_generic(payload: dict, canonical: dict) -> bool:
    """Whether a professor's page states only broad fields ("Mathematics").

    True only when every part of the page's own research text is on one of the
    ranker's broad-word lists. Topics we inferred do not count either way.
    """
    if canonical.get("source_type") != "faculty_research":
        return False
    # Imported here: the ranker imports this module at load time.
    from src.matcher.ranker import _BROAD_FIELDS, _GENERIC_KEYWORDS

    parts = [" ".join(part.split()).strip(" .:").casefold()
             for part in _RESEARCH_TEXT_PARTS.split(_stated_research_text(payload) or "")]
    # "Research" by itself is a heading the scrape kept, not a field.
    parts = [part for part in parts if part and part != "research"]
    return bool(parts) and all(part in _BROAD_FIELDS or part in _GENERIC_KEYWORDS for part in parts)


def _research_content(payload: dict, canonical: dict) -> _Field:
    field = _Field("research_content")
    stated = _stated_research_text(payload)
    constants = campus_constant_keywords(canonical)
    keywords = [k for k in _str_list(payload.get("keywords")) if k.casefold() not in constants]
    keyword_basis = keywords_basis(canonical)
    if stated:
        field.source("research_areas", stated)
    elif keywords and keyword_basis is None and not keywords_are_source_labels(canonical):
        # Faculty keywords are curated off the profile or split from the
        # scraped research text — the page's own words. A feed's category
        # labels are its words too, but name no research area.
        field.source("research_areas", keywords, host_program_terms.quote(canonical, "research_areas"))
    if keywords and keyword_basis is not None:
        field.infer("research_areas", keywords, keyword_basis)
        # These collectors retain the method, but no external-topic URL or
        # observation date. Do not substitute the faculty profile's evidence
        # (or the separate publication-enrichment record) for the topics'.
        source_name = {
            "derived:openalex_topics": "OpenAlex",
            "derived:illinois_experts_concepts": "Illinois Experts",
        }.get(inferred_method(canonical, "keywords"))
        if source_name:
            field.inferred["research_areas"]["source_name"] = source_name
    return field


def _eligibility(payload: dict, canonical: dict, source: str) -> _Field:
    field = _Field("eligibility")
    elig = _dict(payload.get("eligibility"))

    years = [y.lower() for y in _str_list(elig.get("preferred_year"))]
    years = [y for y in years if y != "unknown"]
    if years:
        basis, quote = _stamped_or_configured(canonical, "eligibility.preferred_year", "class_year")
        host_quote = host_program_terms.quote(canonical, "class_year")
        if host_quote:
            basis, quote = None, host_quote
        title = _text(payload.get("title"))
        read_from_title = _dict(_dict(canonical.get("metadata")).get("class_year_source"))
        if (basis is None and quote is None and title and source == "simplify_internships"
                and read_from_title.get("field") == "title"
                and simplify_title_class_years(title, str(payload.get("organization") or ""))
                == (years, read_from_title.get("words"))):
            # The level the listing's title names, while the title still gives
            # exactly this list. No link of its own: the title is the
            # listing's, and no employer page was read for it.
            quote = {"text": title, "source_url": None,
                     "observed_at": _date(canonical["metadata"].get("last_verified"))}
        stamped = _basis_for(canonical, "eligibility.preferred_year") is not None
        if not stamped and quote is None and tuple(sorted(years)) in _TEMPLATE_CLASS_YEARS:
            pass  # a default list, and no page text names it: no class-year statement. Unknown.
        else:
            field.put("class_year", years, basis, quote)

    majors = _str_list(elig.get("majors"))
    if majors:
        basis, quote = majors_basis(canonical)
        field.put("majors", majors, basis, quote)

    gpa = elig.get("min_gpa")
    if isinstance(gpa, int | float) and not isinstance(gpa, bool) and 0 < gpa <= 5:
        host_quote = host_program_terms.quote(canonical, "min_gpa")
        if host_quote:
            field.source("min_gpa", float(gpa), host_quote)
        else:
            basis, quote = _configured(canonical, "min_gpa")
            field.put("min_gpa", float(gpa), basis, quote)

    intl = _text(elig.get("international_friendly"))
    intl_explicit = False
    intl_quote = None
    if intl in {"yes", "no"}:
        basis = _basis_for(canonical, "eligibility.international_friendly") or _INTL_TEMPLATES.get(source)
        reviewed = reviewed_program_audience(canonical)
        domestic_only = reviewed.domestic_only if reviewed is not None else None
        host_quote = host_program_terms.quote(canonical, "international_students")
        if host_quote:
            basis, intl_quote = None, host_quote
        elif basis is None and domestic_only is not None and intl == "no":
            intl_quote = {"text": domestic_only.quote,
                          "source_url": public_projection.safe_public_http_url(domestic_only.page),
                          "observed_at": domestic_only.read_on.isoformat()}
        elif basis is None:
            basis, intl_quote = _configured(canonical, "international_students")
        field.put("international_students", intl, basis, intl_quote)
        intl_explicit = basis is None

    citizenship = elig.get("citizenship_required")
    citizenship_basis = _basis_for(canonical, "eligibility.citizenship_required")
    if citizenship is True:
        basis, quote = citizenship_basis or _CITIZENSHIP_TEMPLATES.get(source), None
        host_quote = host_program_terms.quote(canonical, "citizenship")
        if host_quote:
            basis, quote = None, host_quote
        elif basis is None:
            basis, quote = _configured(canonical, "citizenship")
        field.put("citizenship", "required", basis, quote)
    elif citizenship is False and citizenship_basis is None and (
        (intl_explicit and intl == "yes") or source in _CITIZENSHIP_FROM_FIELD
    ):
        # "Not required" is a positive claim. The evidence for it is a stated
        # welcome to international students or a citizenship field that says
        # so; a bare False is the template most collectors write when the
        # page is silent.
        field.source("citizenship", "not_required", intl_quote)

    notes = _text(elig.get("work_auth_notes"))
    # SRO notes written before the collector read the field are keyword
    # windows (`SRO_NOTE_WINDOW_RE`), not a statement.
    if not (source == "uiuc_sro" and notes and SRO_NOTE_WINDOW_RE.search(notes)):
        field.source("work_authorization_notes", notes, host_program_terms.quote(canonical, "work_authorization_notes"))
    for facet, value, citation in bu_stars.detail_facts(canonical, "eligibility"):
        field.source(facet, value, citation)
    return field


def _required_skills(payload: dict, canonical: dict) -> _Field:
    field = _Field("required_skills")
    elig = _dict(payload.get("eligibility"))
    required = _str_list(elig.get("skills_required"))
    preferred = _str_list(elig.get("skills_preferred"))
    required_basis = skills_basis(canonical, "eligibility.skills_required")
    preferred_basis = skills_basis(canonical, "eligibility.skills_preferred")
    if required and required_basis is None:
        field.source("required", required, fodommat.host_quote(canonical, "skills_required"))
    if preferred and preferred_basis is None:
        field.source("preferred", preferred)
    mentioned: list[str] = []
    basis: str | None = None
    for skills, skill_basis in ((required, required_basis), (preferred, preferred_basis)):
        if skills and skill_basis is not None:
            basis = basis or skill_basis
            for skill in skills:
                if skill.casefold() not in {m.casefold() for m in mentioned}:
                    mentioned.append(skill)
    if mentioned and basis is not None:
        field.infer("mentioned", mentioned[:_MAX_LIST], basis)
    return field


def _timing(payload: dict, canonical: dict, source: str) -> _Field:
    field = _Field("timing")
    deadline = _date(payload.get("deadline"))
    if deadline:
        basis = _basis_for(canonical, "deadline")
        if basis is None and payload.get("deadline_is_estimate") is True:
            basis = BASIS_ESTIMATE
        window = reviewed_window(canonical)
        quote = None
        if window is not None and deadline == window.closes_on.isoformat():
            quote = {"text": window.closes_quote, "source_url": public_projection.safe_public_http_url(window.page),
                     "observed_at": window.reviewed_on.isoformat()}
        if source == "ucb_urap_projects":
            notice = _dict(_dict(canonical.get("metadata")).get("urap_window"))
            excerpt = _text(notice.get("deadline_quote"))
            if (excerpt and (_date(notice.get("deadline_at")) or "")[:10] == deadline
                    and notice.get("source_url") == canonical.get("source_url")):
                quote = {"text": excerpt, "source_url": public_projection.safe_public_http_url(notice["source_url"]),
                         "observed_at": _text(notice.get("observed_at"))}
        field.put("deadline", deadline, basis, quote)
    note = _text(_dict(payload.get("metadata")).get("deadline_note"))
    if note:
        configured, quote = _configured(canonical, "application_window")
        quote = quote or host_program_terms.quote(canonical, "application_window")
        field.put("application_window", note, configured, quote)
        # Rolling is claimed only on a source note that says so. `is_rolling`
        # is a collector default (True on every Simplify and campus-graph row,
        # False on every faculty row) and decides nothing either way.
        if _ROLLING_NOTE_RE.search(note):
            field.put("rolling", True, configured, quote)
    start = _date(payload.get("start_date"))
    if start:
        field.put("start_date", start, _START_DATE_TEMPLATES.get(source))
    duration = _text(payload.get("duration"))
    if duration:
        quote = host_program_terms.quote(canonical, "duration")
        basis = None if quote else _basis_for(canonical, "duration") or _DURATION_TEMPLATES.get(source)
        field.put("duration", duration, basis, quote)
    field.source("posted_date", _date(payload.get("posted_date")))
    return field


def _funding(payload: dict, canonical: dict, source: str) -> _Field:
    field = _Field("funding")
    paid = _text(payload.get("paid"))
    if paid in {"yes", "stipend", "no"}:
        basis, quote = paid_basis(canonical, paid), None
        quote = host_program_terms.quote(canonical, "paid")
        if basis is None and quote is None:
            basis, quote = _configured(canonical, "paid")
        field.put("paid", paid, basis, quote)
    compensation = _text(payload.get("compensation_details"))
    if compensation:
        basis, quote = _COMPENSATION_TEMPLATES.get(source), None
        host_quote = host_program_terms.quote(canonical, "compensation")
        if host_quote:
            basis, quote = None, host_quote
        elif basis is None:
            basis, quote = _configured(canonical, "compensation")
        field.put("compensation", compensation, basis, quote)
    return field


def pay_is_inferred(canonical: dict, paid: object) -> bool:
    """Whether a pay value can only be displayed as an inference."""
    return paid in ("yes", "stipend", "no") and (
        is_read_off_the_page(canonical, "paid")
        or paid_basis(canonical, paid) not in (None, BASIS_PROGRAM_POLICY)
    )


def paid_basis(canonical: dict, paid: object) -> str | None:
    """Why ``paid`` is not source-backed, or None when it is.

    Shared with the public projector so the header badge and the detail facts
    cannot disagree about whether a pay value is the posting's or ours.
    """
    if paid == "yes" and host_program_terms.quote(canonical, "paid"):
        return None
    stamped = _basis_for(canonical, "paid")
    if stamped is not None:
        return stamped
    template = _PAID_TEMPLATES.get(str(canonical.get("source") or ""))
    if template is not None and paid == template[0]:
        return template[1]
    return BASIS_CONFIGURED if configured_value_unstated(canonical, "paid") else None


def location_basis(canonical: dict, location: object) -> str | None:
    """How a non-empty ``location`` was produced, or None when the posting stated it.

    ``"institution"`` means the collector wrote its host school's city. The
    detail model reports that as unknown — the school's location is not the
    opportunity's — and the projector publishes it as ``location_attribution``
    so the header and cards stop printing it as where the work happens.
    """
    source = str(canonical.get("source") or "")
    if source in _LOCATION_FROM_POSTING:
        return None
    fallback = _LOCATION_CAMPUS_FALLBACK.get(source)
    if fallback is not None:
        return "institution" if location == fallback else None
    if source in _LOCATION_FROM_AWARD:
        return BASIS_DERIVED
    return "institution"


def _location(payload: dict, canonical: dict, source: str) -> _Field:
    field = _Field("location")
    location = _text(payload.get("location"))
    if location:
        basis = location_basis(canonical, location)
        if basis != "institution":
            field.put("location", location, basis, host_program_terms.quote(canonical, "location"))
    remote = _text(payload.get("remote_option"))
    if remote in {"remote", "hybrid", "no"}:
        quote = host_program_terms.quote(canonical, "remote_option")
        if quote or source in _REMOTE_FROM_POSTING:
            field.source("remote_option", remote, quote)
        elif source in _REMOTE_TEMPLATES:
            field.infer("remote_option", remote, _basis_for(canonical, "remote_option") or _REMOTE_TEMPLATES[source])
    return field


def _application_method(payload: dict, canonical: dict, source: str) -> _Field:
    field = _Field("application_method")
    app = _dict(payload.get("application"))
    # Already cleared by the projector on anything non-actionable, and run
    # through the public URL boundary.
    field.source("application_url", public_projection.safe_public_http_url(app.get("application_url")))
    contact = _text(app.get("contact_method"))
    if contact:
        # No collector reads a contact method off the page; each writes its
        # own constant ("online", "website") describing where its URL points.
        field.infer("contact_method", contact, BASIS_COLLECTOR_DEFAULT)
    requirements: list[str] = []
    for key, label in _REQUIREMENT_FIELDS:
        if _text(app.get(key)) == "yes":
            requirements.append(label)
    if requirements and source in _REQUIREMENT_EXPLICIT_SOURCES:
        field.source("requirements", requirements)
    quote = bu_stars.quote(canonical, "requirements")
    if quote and "recommendation" in requirements:
        field.source("requirements", ["three_recommendations"], quote)
    for facet, value, citation in bu_stars.detail_facts(canonical, "application_method"):
        field.source(facet, value, citation)
    effort = _text(app.get("application_effort"))
    # "medium" is the default every collector and the normalizer write. Any
    # other value was computed from the requirement flags above.
    if effort in {"low", "high"}:
        field.infer("effort", effort, BASIS_ESTIMATE)
    return field


def _provenance(payload: dict, source: str, *, observed_key: str | None = None) -> dict:
    """Where a field's value was read, and when we last saw it there.

    ``observed_at`` prefers a field-specific stamp, then the truth envelope's
    ``verified_at`` — the last time the collector loaded the page and checked
    it. Not ``last_seen_at``: that is the last run that listed the record,
    whether or not its page loaded (`last_seen_listed` below). Never
    synthesized: absent everywhere means null.
    """
    metadata = _dict(payload.get("metadata"))
    truth = _dict(payload.get("target_truth"))
    observed = None
    if observed_key:
        observed = _date(metadata.get(observed_key))
    observed = observed or _date(truth.get("verified_at"))
    first, second = ("url", "source_url") if source in _DETAIL_PAGE_SOURCES else ("source_url", "url")
    return {
        "source_url": public_projection.safe_public_http_url(payload.get(first))
        or public_projection.safe_public_http_url(payload.get(second)),
        "observed_at": observed,
    }


def last_seen_listed(canonical: dict) -> str | None:
    """The day a faculty row's person was last seen listed, or None.

    A duplicate merge carries a newer ``last_seen_at`` to the row it keeps and
    leaves ``last_verified`` alone, because that row's fields were read on the
    older day. The page footer says the first; the facts keep the second.
    None on every other kind of row, and wherever the stamp is unreadable.
    """
    if record_kind(canonical) != "faculty_contact":
        return None
    seen = _date(source_last_seen_at(canonical))
    return seen[:10] if seen else None


def last_seen_listed_in(canonical: dict) -> str | None:
    """The course catalogue edition ("2026-2027") that named the person on the
    footer's day, when that sighting is a catalogue's and not the
    department's own page. A catalogue is drawn up once a year, so the page
    says which one. None for every other sighting."""
    seen = last_seen_listed(canonical)
    metadata = canonical.get("metadata")
    observation = metadata.get("listing_observation") if isinstance(metadata, dict) else None
    if not seen or not isinstance(observation, dict) or observation.get("checked_on") != seen:
        return None
    edition = observation.get("edition")
    return edition if isinstance(edition, str) and re.fullmatch(r"20\d\d-20\d\d", edition) else None


# Bases no reading of the page produced: a value the collector or our config
# writes itself (a tag, a category-map entry), or one a funding program's
# rules fix. A field holding only these was not observed anywhere, whenever
# its page was last loaded.
_UNOBSERVED_BASES = frozenset({BASIS_COLLECTOR_DEFAULT, BASIS_CONFIGURED, BASIS_PROGRAM_POLICY, BASIS_SYSTEM_TAG})


def _field_provenance(name: str, built: dict, provenance: dict) -> dict:
    inferred = built["inferred"]
    # Research topics from a matched external record: the profile page is not
    # their source. Other fields keep their page's provenance.
    if (name == "research_content" and not built["explicit"] and inferred
            and all(v["basis"] == BASIS_ENRICHMENT for v in inferred.values())):
        return {"source_url": None, "observed_at": None}
    if not built["explicit"] and inferred and all(v["basis"] in _UNOBSERVED_BASES for v in inferred.values()):
        return {**provenance, "observed_at": None}
    return provenance


def build_detail_fields(payload: dict, canonical: dict) -> dict:
    """The M03 detail envelope for one public payload.

    ``payload`` must already have passed ``project_public_opportunity_payload``
    (values are read from it); ``canonical`` is the corpus record it was
    projected from (consulted only for stamps and the collector name). Pure and
    copy-safe: neither argument is mutated.
    """
    if not isinstance(payload, dict) or not isinstance(canonical, dict):
        raise TypeError("detail fields need a payload dict and its canonical record")
    source = str(canonical.get("source") or "")
    base = _provenance(payload, source)
    research_provenance = _provenance(payload, source, observed_key="research_areas_verified_at")
    metadata = _dict(canonical.get("metadata"))
    research_source = public_projection.safe_public_http_url(metadata.get("research_areas_source_url"))
    profile_source = base.get("source_url")
    if (research_source and profile_source and _text(metadata.get("research_areas_raw"))
            and (urlsplit(research_source).netloc == urlsplit(profile_source).netloc
                 or is_reviewed_home(canonical, profile_source, research_source))):
        research_provenance["source_url"] = research_source
    fields = (
        _school(payload),
        _department(payload, canonical, source),
        _professor_or_lab(payload, canonical),
        _research_content(payload, canonical),
        _eligibility(payload, canonical, source),
        _required_skills(payload, canonical),
        _timing(payload, canonical, source),
        _funding(payload, canonical, source),
        _location(payload, canonical, source),
        _application_method(payload, canonical, source),
    )
    built = {f.name: f.build(research_provenance if f.name == "research_content" else base) for f in fields}
    for name, field in built.items():
        field["provenance"] = _field_provenance(name, field, field["provenance"])
    return {"version": DETAIL_FIELDS_VERSION, "fields": built}


def unknown_facets(detail_fields: dict) -> Iterable[str]:
    """Dotted ``field.facet`` names reported unknown — for audits and backfill counts."""
    for name, field in (detail_fields.get("fields") or {}).items():
        for facet in field.get("unknown") or ():
            yield f"{name}.{facet}"
