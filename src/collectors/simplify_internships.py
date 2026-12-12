"""
Internship collector for the community-maintained SimplifyJobs listings.

SimplifyJobs/Summer2026-Internships publishes a machine-readable
``listings.json`` (.github/scripts/listings.json on the ``dev`` branch) that is
the canonical, openly-licensed national tech-internship board. It is a plain
GitHub raw fetch — no auth, no JS rendering — so unlike the Handshake collector
this runs fully autonomously.

We keep only listings that are ``active`` (currently open) AND ``is_visible``
(curated into the README table, i.e. maintainer-verified), which is a small,
high-quality slice (~1.4k) of the 17k-row file. Each listing carries a stable
UUID we reuse as the opportunity id so re-runs update in place rather than
duplicate.

The listing ``sponsorship`` enum maps directly onto this engine's
international/work-authorization model, which is the main reason this source is
a good fit for an opportunity matcher used by international students.

Usage:
    python -m src.collectors.simplify_internships            # fetch & preview
    python -m src.collectors.simplify_internships --save     # merge into processed
"""

import json
import logging
import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import requests

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"
PROCESSED_DIR.mkdir(parents=True, exist_ok=True)

# Summer2025 path 301-redirects to the current Summer2026 repo; both serve the
# identical file. The dev branch is this repo's default (listings live there).
LISTINGS_URL = (
    "https://raw.githubusercontent.com/SimplifyJobs/"
    "Summer2026-Internships/dev/.github/scripts/listings.json"
)
HEADERS = {"User-Agent": "OpportunityFilterEngine/1.0 (UIUC educational project)"}
WAYMO_BOARD = "https://boards-api.greenhouse.io/v1/boards/waymo/jobs"

# listings.json uses both canonical and legacy short-form category names; both
# alias onto the same keyword/major seeds so older rows normalize identically.
_CATEGORY_KEYWORDS: dict[str, list[str]] = {
    "Software Engineering": ["software engineering"],
    "Software": ["software engineering"],
    "Data Science, AI & Machine Learning": [
        "data science", "machine learning", "artificial intelligence",
    ],
    "AI/ML/Data": ["data science", "machine learning", "artificial intelligence"],
    "Hardware Engineering": ["hardware", "embedded systems"],
    "Hardware": ["hardware", "embedded systems"],
    "Quantitative Finance": ["quantitative finance"],
    "Quant": ["quantitative finance"],
    "Product Management": ["product management"],
    "Product": ["product management"],
}

_CATEGORY_MAJORS: dict[str, list[str]] = {
    "Software Engineering": ["Computer Science", "Computer Engineering"],
    "Software": ["Computer Science", "Computer Engineering"],
    "Data Science, AI & Machine Learning": [
        "Computer Science", "Statistics", "Data Science",
    ],
    "AI/ML/Data": ["Computer Science", "Statistics", "Data Science"],
    "Hardware Engineering": ["Electrical Engineering", "Computer Engineering"],
    "Hardware": ["Electrical Engineering", "Computer Engineering"],
    "Quantitative Finance": ["Mathematics", "Statistics", "Computer Science"],
    "Quant": ["Mathematics", "Statistics", "Computer Science"],
    "Product Management": ["Computer Science", "Business"],
    "Product": ["Computer Science", "Business"],
}

# The 4-value sponsorship enum -> (international_friendly, citizenship_required,
# work_auth_notes). "Does Not Offer Sponsorship" is "no" for full-time roles but
# CPT/OPT usually still covers internships, so we say so rather than hard-block.
# citizenship_required is tri-state (M03): only "Offers Sponsorship" says
# anything about it, and "Other"/"Does Not Offer" state no citizenship rule.
_SPONSORSHIP_MAP: dict[str, tuple[str, bool | None, str]] = {
    "Offers Sponsorship": (
        "yes", False, "Employer offers visa sponsorship.",
    ),
    "Does Not Offer Sponsorship": (
        "no", None,
        "Employer does not offer visa sponsorship; CPT/OPT may still apply "
        "for internships.",
    ),
    "U.S. Citizenship is Required": (
        "no", True, "U.S. citizenship is required.",
    ),
    "Other": ("unknown", None, ""),
}


def fetch_listings(url: str = LISTINGS_URL) -> list[dict]:
    """Fetch and parse the raw listings.json array (no auth)."""
    try:
        resp = requests.get(url, timeout=40, headers=HEADERS)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, list):
            logger.warning("Unexpected listings.json shape: %s", type(data))
            return []
        return data
    except Exception as e:
        logger.warning(f"Failed to fetch {url}: {e}")
        return []


def _format_location(locations: list[str]) -> tuple[str, str]:
    """Return (location_str, remote_option) from the locations array.

    A bare "USA"/"Remote" entry is the file's convention for a remote/nationwide
    posting; anything else is treated as an on-site city list.
    """
    locs = [x for x in (locations or []) if x]
    if not locs:
        return "Unknown", "unknown"
    remote_markers = {"usa", "remote", "united states"}
    is_remote = any(x.strip().lower() in remote_markers for x in locs)
    named = [x for x in locs if x.strip().lower() not in remote_markers]
    if named:
        location_str = ", ".join(named[:2])
        if len(named) > 2:
            location_str += f" (+{len(named) - 2} more)"
    else:
        location_str = "Remote"
    return location_str, ("remote" if is_remote and not named else "unknown")


def _epoch_to_iso(value) -> str | None:
    """Convert a Unix-epoch-seconds int to an ISO date, or None."""
    if not isinstance(value, int | float) or value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value, tz=UTC).date().isoformat()
    except (ValueError, OSError, OverflowError):
        return None


def _waymo_job_id(url: str) -> str | None:
    """Bind employer evidence to the same requisition as the application link."""
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    ids = parse_qs(parts.query).get("gh_jid", [])
    if (parts.scheme == "https" and parts.netloc == "careers.withwaymo.com"
            and parts.path.rstrip("/") == "/jobs" and len(ids) == 1 and ids[0].isdigit()):
        return ids[0]
    return None


def _waymo_titles() -> dict[str, str]:
    try:
        response = requests.get(WAYMO_BOARD, headers=HEADERS, timeout=25)
        response.raise_for_status()
        jobs = response.json()["jobs"]
        if not isinstance(jobs, list):
            raise ValueError("expected a list of jobs")
        titles = {}
        for job in jobs:
            if not isinstance(job, dict):
                continue
            job_id = str(job.get("id") or "")
            title = job.get("title")
            if (_waymo_job_id(job.get("absolute_url") or "") == job_id
                    and isinstance(title, str) and re.search(r"\bintern(?:ship)?\b", title, re.I)):
                titles[job_id] = title.strip()
        return titles
    except (requests.RequestException, KeyError, TypeError, ValueError) as error:
        logger.warning("Waymo job titles unavailable: %s", error)
        return {}


def _waymo_term_and_years(title: str) -> tuple[list[str], list[str]]:
    term = re.search(r"\b(20\d{2}) (Summer|Spring|Fall|Winter)\b", title, re.I)
    terms = [f"{term[2].title()} {term[1]}"] if term else []
    degrees = {"bs": "undergraduate", "ms": "masters", "mba": "masters", "phd": "phd"}
    years = []
    for part in title.lower().split(","):
        tokens = [token.strip() for token in part.split("/")]
        if all(token in degrees for token in tokens):
            years.extend(degrees[token] for token in tokens)
    return terms, list(dict.fromkeys(years))


# A listing title can name the degree level the internship is for ("... Intern
# - PhD", "BS/MS", "Graduate Student Intern"): the one class-year statement the
# feed carries. Read narrowly, because a wrong level turns away the students
# the listing is for. "New Grad", "Graduate Program" and "Postdoctoral" name no
# student level, and a bare "Graduate Intern" is as often a graduate scheme for
# people who hold a degree, which a title cannot tell apart. "MS" is a state,
# a product or a method as often as a degree, so it counts only beside another
# degree or as a whole " - MS" part, and "Masters" without the apostrophe only
# where the title uses it as a level.
_LEVELS = {
    "phd": "phd", "doctoral": "phd", "doctorate": "phd",
    "masters": "masters", "mba": "masters", "ms": "masters", "graduate": "graduate",
    "undergraduate": "undergraduate", "undergrad": "undergraduate", "bachelors": "undergraduate",
    "bs": "undergraduate",
}
_LEVEL_WORD = (r"(?:(?i:ph\.?\s?d|doctoral|doctorate|master['’]?s|mba|undergraduate|undergrad|graduate"
               r"|bachelor['’]?s)|M\.?S\.?|B\.?S\.?)")
# Degrees joined as alternatives: "BS/MS", "MS/PhD", "Undergraduate & Master's".
# A postdoc joined on after them ("MS/PhD/Postdoc") is no student level and
# takes none away.
_LEVEL_LIST_RE = re.compile(
    rf"(?<![\w/&-]){_LEVEL_WORD}(?:\s*(?:[/&]|\b(?:and|or)\b)\s*{_LEVEL_WORD})+"
    r"(?!\w|[/&](?!\s*(?i:post-?doc)))")
_NOT_A_STUDENT_LEVEL = "".join(rf"(?<!\b{word}[- ])" for word in ("pre", "post", "non", "new", "recent"))
# A funded place, a programme or an office named after a level ("PhD
# Studentship", "MBA Program Office", "Graduate Student Affairs") is not the
# level of the people the role is for.
_PROGRAM_OR_OFFICE = (r"\.?\s+(?:students?\s+)?(?:studentships?|scholarships?|positions?|program(?:me)?s?|careers?"
                      r"|admissions?|recruit\w*|office|outreach|services|affairs|coordinators?)\b")
_NOT_A_PROGRAM_OR_OFFICE = rf"(?!{_PROGRAM_OR_OFFICE})"
_TITLE_LEVEL_RES = tuple((level, re.compile(_NOT_A_STUDENT_LEVEL + pattern, flags)) for level, pattern, flags in (
    ("phd", r"\b(?:ph\.?\s?d|doctoral|doctorate)\b" + _NOT_A_PROGRAM_OR_OFFICE, re.I),
    ("masters", r"\b(?:master['’]s|mba)\b" + _NOT_A_PROGRAM_OR_OFFICE, re.I),
    ("masters", r"\bmasters\b" + _NOT_A_PROGRAM_OR_OFFICE
                + r"(?=\s*(?:$|[-–—:,)/]|(?:level|degree|students?|candidates?|interns?(?:hips?)?|co-?ops?)\b))", re.I),
    ("masters", r"(?:^|(?<=\s[-–—]\s)|(?<=\())M\.?S\b\.?(?=\s*(?:$|[):])|\s[-–—]\s)", 0),
    ("graduate", r"(?<!\bcollege )(?<!\buniversity )\bgraduate(?:[- ]level|\s+students?"
                 r"|\s+(?:research\s+|teaching\s+)?assistants?(?:hips?)?)\b" + _NOT_A_PROGRAM_OR_OFFICE, re.I),
    ("undergraduate", r"\b(?:undergrad(?:uate)?s?|bachelor['’]?s)\b", re.I),
))
# A degree the reader passed over ("BS, MS or PhD", "PhD/MS/BS/JD", "BA or
# MBA"): the title lists levels it cannot take whole, and the part it did
# read would leave out the undergraduates. Only MS joined on after another
# word is let pass: there it is a method or a name ("LC/MS", "PhD/MS&T").
_DEGREE_RE = re.compile(r"(?:(?<!\w)(?:B\.?S|B\.?A)|(?<![\w/&-])M\.?S)(?![A-Za-z0-9])")


def title_class_years(title: str, company: str) -> tuple[list[str], list[str]]:
    """(class years, the title's words for them) where a listing title names
    a graduate level; ([], []) where it names none or only undergraduates."""
    # A level word in the employer's own name says nothing about the role.
    title = re.sub(rf"(?<!\w){re.escape(company)}(?!\w)", " ", title, flags=re.I)
    found = {}
    for run in _LEVEL_LIST_RE.finditer(title):
        words = [(run.start() + word.start(), word[0]) for word in re.finditer(_LEVEL_WORD, run[0])]
        if re.match(_PROGRAM_OR_OFFICE, title[run.end():], re.I):
            # The whole list names the programme or office: none of it is read.
            found.update((start, None) for start, _ in words)
        # "MS/MS" is a method, not two degrees.
        elif len({word.lower() for _, word in words}) > 1:
            found.update((start, (_LEVELS[re.sub(r"[^a-z]", "", word.lower())], word)) for start, word in words)
    for level, pattern in _TITLE_LEVEL_RES:
        for match in pattern.finditer(title):
            found.setdefault(match.start(), (level, match[0]))
    if any(degree.start() not in found for degree in _DEGREE_RE.finditer(title)):
        return [], []
    read = [found[start] for start in sorted(found) if found[start]]
    years = list(dict.fromkeys(level for level, _ in read))
    if not set(years) - {"undergraduate"}:
        return [], []
    return years, list(dict.fromkeys(word for _, word in read))


def normalize_listing(raw: dict, *, employer_title: str | None = None) -> dict | None:
    """Normalize one listings.json row into the opportunity schema."""
    from src.normalizers.enricher import enrich_opportunity

    listing_id = str(raw.get("id") or "").strip()
    title = (raw.get("title") or "").strip()
    company = (raw.get("company_name") or "").strip().replace("&amp;", "&")
    apply_url = (raw.get("url") or "").strip()
    if not listing_id or not title or not company:
        return None

    opp_id = f"simplify-intern-{listing_id}"
    now = datetime.now(UTC).isoformat()

    location_str, remote_option = _format_location(raw.get("locations"))
    category = raw.get("category") or ""
    terms = [t for t in (raw.get("terms") or []) if t and t != "N/A"]
    # The aggregator has no class-year field. It cannot establish that
    # sophomores through seniors are eligible for a graduate internship; a
    # level the listing's own title names is stored as the title's words.
    waymo_id = _waymo_job_id(apply_url) if company.casefold() == "waymo" else None
    if waymo_id:
        title = employer_title or "Waymo internship"
        terms, preferred_year = _waymo_term_and_years(title)
        title_words = []
    else:
        preferred_year, title_words = title_class_years(title, company)
    keywords = _CATEGORY_KEYWORDS.get(category, [])
    majors = _CATEGORY_MAJORS.get(category, [])

    sponsorship = raw.get("sponsorship") or "Other"
    intl_friendly, citizenship_required, work_auth_notes = _SPONSORSHIP_MAP.get(
        sponsorship, _SPONSORSHIP_MAP["Other"]
    )

    term_str = ", ".join(terms)
    desc_parts = [f"{title} internship at {company}."]
    if category:
        desc_parts.append(f"Field: {category}.")
    if location_str and location_str != "Unknown":
        desc_parts.append(f"Location(s): {location_str}.")
    if term_str:
        desc_parts.append(f"Term(s): {term_str}.")
    if work_auth_notes:
        desc_parts.append(work_auth_notes)
    desc_parts.append("Apply via the company link.")
    description = " ".join(desc_parts)

    opp = {
        "id": opp_id,
        "source": "simplify_internships",
        "source_url": apply_url,
        "source_type": "internship",
        "title": title,
        "organization": company,
        "department": "",
        "lab_or_program": company,
        "pi_name": None,
        "contact_email": None,
        "url": apply_url,
        "location": location_str,
        "on_campus": False,
        "remote_option": remote_option,
        "opportunity_type": "internship",
        # DQ-3: these are curated corporate tech internships (Meta, Jane Street,
        # Northrop, ...) which are virtually all paid; the source listings carry
        # no comp field, so "stipend" is a far more accurate default than
        # "unknown" (which floored the paid upside subscore at 40 and suppressed
        # the "Includes stipend" reason chip). "stipend" rather than "yes" avoids
        # over-claiming "Paid opportunity" on the unpaid minority.
        "paid": "stipend",
        "compensation_details": "",
        "deadline": None,
        "posted_date": _epoch_to_iso(raw.get("date_posted")),
        "start_date": None,
        "duration": term_str,
        "eligibility": {
            "preferred_year": preferred_year,
            "min_gpa": None,
            "majors": majors,
            "skills_required": [],
            "skills_preferred": [],
            "citizenship_required": citizenship_required,
            "international_friendly": intl_friendly,
            "work_auth_notes": work_auth_notes,
            "eligibility_text_raw": description[:500],
        },
        "application": {
            "contact_method": "online",
            "requires_resume": "yes",
            "requires_cover_letter": "unknown",
            "requires_transcript": "unknown",
            "requires_recommendation": "unknown",
            "application_effort": "medium",
            "application_url": apply_url,
        },
        "description_raw": description,
        "description_clean": description[:1500],
        "keywords": keywords,
        # Internships accept applications on a rolling basis until filled and
        # carry no deadline in the source, so flag rolling to avoid a blank
        # timing block in the UI.
        "is_rolling": True,
        "metadata": {
            "confidence_score": 0.75,
            "last_verified": now,
            "first_seen_at": now,
            "last_seen_at": now,
            "is_active": True,
            "manually_reviewed": False,
            "notes": f"Imported from SimplifyJobs listings ({listing_id})",
            "simplify_id": listing_id,
            "simplify_category": category,
            "simplify_sponsorship": sponsorship,
        },
    }
    if title_words:
        opp["metadata"]["class_year_source"] = {"field": "title", "words": title_words}
    if waymo_id and employer_title:
        opp["metadata"]["employer_job"] = {
            "source_url": f"{WAYMO_BOARD}/{waymo_id}", "title": title, "checked_at": now,
        }
    return enrich_opportunity(opp)


def fetch_and_normalize(url: str = LISTINGS_URL) -> list[dict]:
    """Fetch listings, keep active+visible rows, and normalize them."""
    listings = fetch_listings(url)
    logger.info(f"Fetched {len(listings)} raw listings")

    opps = []
    seen_ids = set()
    waymo_titles = None
    for raw in listings:
        if not (raw.get("active") and raw.get("is_visible")):
            continue
        job_id = (_waymo_job_id(raw.get("url") or "")
                  if (raw.get("company_name") or "").strip().casefold() == "waymo" else None)
        if job_id and waymo_titles is None:
            waymo_titles = _waymo_titles()
        opp = normalize_listing(raw, employer_title=(waymo_titles or {}).get(job_id))
        if not opp or opp["id"] in seen_ids:
            continue
        seen_ids.add(opp["id"])
        opps.append(opp)

    logger.info(f"Normalized {len(opps)} active+visible internships")
    return opps


def merge_into_processed(new_opps: list[dict], filepath: str = None) -> tuple[int, int]:
    """Merge new internship opportunities into the processed data file."""
    filepath = filepath or str(PROCESSED_DIR / "opportunities.json")

    existing = []
    if Path(filepath).exists():
        with open(filepath, encoding="utf-8") as f:
            existing = json.load(f)

    index = {opp["id"]: opp for opp in existing}
    added, updated = 0, 0
    withheld = []

    for opp in new_opps:
        if (opp.get("organization", "").casefold() == "waymo"
                and _waymo_job_id(opp.get("source_url") or "")
                and not opp["metadata"].get("employer_job")):
            # Keep older verified rows unchanged on an unread board or a missing
            # requisition. The source ID still counts towards this run's active
            # set, and new unverifiable listings can be retried next refresh.
            withheld.append(opp["id"])
            continue
        if opp["id"] in index:
            opp["metadata"]["first_seen_at"] = index[opp["id"]].get(
                "metadata", {}
            ).get("first_seen_at", opp["metadata"]["first_seen_at"])
            index[opp["id"]] = opp
            updated += 1
        else:
            index[opp["id"]] = opp
            added += 1

    if withheld:
        logger.warning("Held %d Waymo internships without matching employer job evidence: %s",
                       len(withheld), ", ".join(withheld))
    all_opps = list(index.values())
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(all_opps, f, indent=2, ensure_ascii=False, default=str)

    return added, updated


def deactivate_stale(all_opps: list[dict], active_ids: set[str],
                     today: str | None = None) -> int:
    """Mark previously-collected SimplifyJobs internships that have fallen off
    the active+visible listing (closed/filled) as inactive.

    These records carry no deadline (is_rolling=True), so deactivate_past never
    catches them; this is the source-specific freshness pass. ``active_ids`` is
    the id set from the current fetch. Returns the number newly deactivated.

    No-op when ``active_ids`` is empty (a failed/empty fetch must never
    mass-deactivate the whole source).
    """
    if not active_ids:
        return 0
    stamp = today or datetime.now(UTC).replace(tzinfo=None).date().isoformat()
    count = 0
    for opp in all_opps:
        if opp.get("source") != "simplify_internships":
            continue
        if opp.get("id") in active_ids:
            continue
        meta = opp.setdefault("metadata", {})
        if meta.get("is_active") is False:
            continue
        meta["is_active"] = False
        meta["deactivated_at"] = stamp
        meta["deactivation_reason"] = "no_longer_listed"
        count += 1
    return count


if __name__ == "__main__":
    import argparse

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    parser = argparse.ArgumentParser(description="SimplifyJobs Internship Collector")
    parser.add_argument("--save", action="store_true",
                        help="Merge into processed/opportunities.json")
    args = parser.parse_args()

    opps = fetch_and_normalize()

    print(f"\nFetched {len(opps)} internships from SimplifyJobs")
    for o in opps[:8]:
        elig = o["eligibility"]
        print(f"\n  {o['title'][:65]}")
        print(f"    Employer: {o['organization']}")
        print(f"    Location: {o['location']}  ({o['remote_option']})")
        print(f"    Intl-friendly: {elig['international_friendly']}  "
              f"Citizenship req: {elig['citizenship_required']}")
        print(f"    Keywords: {', '.join(o.get('keywords', []))}")

    if args.save and opps:
        added, updated = merge_into_processed(opps)
        print(f"\nSaved: {added} new, {updated} updated")
    elif not args.save:
        print("\n(Use --save to merge into processed/opportunities.json)")
