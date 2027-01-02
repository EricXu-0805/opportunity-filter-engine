"""
PI / Contact Email enricher.

Revisits SRO detail pages and UIUC department directories to fill in
pi_name and contact_email for existing opportunities.

Usage:
    python -m src.collectors.pi_enricher              # dry run
    python -m src.collectors.pi_enricher --save       # write to opportunities.json
"""

import json
import logging
import re
import time
from datetime import date
from http import HTTPStatus
from pathlib import Path
from typing import Literal

import requests
from bs4 import BeautifulSoup

from src.evidence import stamp_inferred
from src.normalizers.reviewed_faculty_profiles import reviewed_memorial
from src.normalizers.school_audience import SOURCE_DEFAULTS

from .atomic_json import atomic_write_json
from .contact_pages import ambiguous_contact_pages, contact_page, is_faculty_row, uses_law_contact_block
from .ucb_common import (
    _ca_bundle,
    _is_person_name,
    challenged,
    note_challenge,
    note_rejected_certificate,
    robots_disallowed,
    skip_rejected_certificate,
    stated_crawl_delay,
)
from .uiuc_faculty import IN_MEMORIAM_REASON

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
PROCESSED_FILE = PROJECT_ROOT / "data" / "processed" / "opportunities.json"

HEADERS = {"User-Agent": "OpportunityFilterEngine/1.0 (educational project)"}
DELAY = 2

# These two profile directories refused every read in their November refreshes.
# A single restricted profile does not establish that the whole directory is closed.
_REFUSAL_LIMITED_DIRECTORIES = {
    "colby_faculty": "https://www.colby.edu/people/people-directory",
    "haverford_faculty": "https://www.haverford.edu/users",
}

# school slug -> its institutional email/URL domains. Email recovery only ever
# accepts an address on the record's OWN school's domain (wrong-person guard:
# a personal Gmail or another university's address on the page is never a safe
# "Dear Prof. X" target), and the scrape gate only follows URLs on those
# domains (+ nsf.gov). Schools slugs match schools.ts / school_audience.
SCHOOL_EMAIL_DOMAINS: dict[str, tuple[str, ...]] = {
    "uiuc": ("illinois.edu",),
    "ucb": ("berkeley.edu",),
    "uw": ("washington.edu", "uw.edu"),
    "ucla": ("ucla.edu",),
    "utexas": ("utexas.edu",),
    "stanford": ("stanford.edu",),
    "gatech": ("gatech.edu",),
    "wisc": ("wisc.edu",),
    "umich": ("umich.edu",),
    "princeton": ("princeton.edu",),
    "ucsd": ("ucsd.edu",),
    "uchicago": ("uchicago.edu",),
    "ucd": ("ucdavis.edu",),
    "uci": ("uci.edu",),
    "ucsb": ("ucsb.edu",),
    "boulder": ("colorado.edu",),
    "purdue": ("purdue.edu",),
    "duke": ("duke.edu",),
    "jhu": ("jhu.edu", "jh.edu", "jhmi.edu"),
    "northwestern": ("northwestern.edu", "u.northwestern.edu"),
    "upenn": ("upenn.edu",),
    "caltech": ("caltech.edu",),
    # LAC ranks 11-25 (2026-07-23)
    "grinnell": ("grinnell.edu",),
    "colby": ("colby.edu",),
    "hamilton": ("hamilton.edu",),
    "vassar": ("vassar.edu",),
    "smith": ("smith.edu",),
    "wlu": ("wlu.edu",),
    "colgate": ("colgate.edu",),
    "wesleyan": ("wesleyan.edu",),
    "haverford": ("haverford.edu",),
    "bates": ("bates.edu",),
    "barnard": ("barnard.edu",),
    "coloradocollege": ("coloradocollege.edu",),
    "macalester": ("macalester.edu",),
    "kenyon": ("kenyon.edu",),
    "brynmawr": ("brynmawr.edu",),
    # Top-10 liberal arts colleges (2026-07-21)
    "amherst": ("amherst.edu",),
    "swarthmore": ("swarthmore.edu",),
    "pomona": ("pomona.edu",),
    "wellesley": ("wellesley.edu",),
    "bowdoin": ("bowdoin.edu",),
    "carleton": ("carleton.edu",),
    "cmc": ("claremontmckenna.edu", "cmc.edu"),
    "middlebury": ("middlebury.edu",),
    "davidson": ("davidson.edu",),
    # Wave-3 batch 1 (2026-07-20)
    "bc": ("bc.edu",),
    "emory": ("emory.edu",),
    "georgetown": ("georgetown.edu", "cs.georgetown.edu", "ir.cs.georgetown.edu"),
    "nyu": ("nyu.edu", "cns.nyu.edu"),
    "tufts": ("tufts.edu",),
    "uva": ("virginia.edu",),
    "cornell": ("cornell.edu",),
    "rice": ("rice.edu",),
    "vanderbilt": ("vanderbilt.edu",),
    "brown": ("brown.edu",),
    "dartmouth": ("dartmouth.edu",),
    "columbia": ("columbia.edu", "cumc.columbia.edu"),
    "mit": ("mit.edu",),
    "harvard": ("harvard.edu", "fas.harvard.edu", "seas.harvard.edu"),
    "yale": ("yale.edu",),
    "cmu": ("cmu.edu", "andrew.cmu.edu", "cs.cmu.edu"),
    "usc": ("usc.edu", "marshall.usc.edu", "cinema.usc.edu"),
    "umn": ("umn.edu",),
    "osu": ("osu.edu",),
    "nd": ("nd.edu",),
    "rochester": ("rochester.edu", "ur.rochester.edu", "cs.rochester.edu",
                  "urmc.rochester.edu", "simon.rochester.edu", "esm.rochester.edu"),
    "uf": ("ufl.edu", "ece.ufl.edu", "mse.ufl.edu", "che.ufl.edu", "bme.ufl.edu",
           "ise.ufl.edu", "coe.ufl.edu", "warrington.ufl.edu"),
    "umass": ("umass.edu", "cs.umass.edu", "chem.umass.edu", "bio.umass.edu",
              "eco.umass.edu", "ecs.umass.edu", "engin.umass.edu"),
    "vt": ("vt.edu",),
    "tamu": ("tamu.edu", "ag.tamu.edu", "cvm.tamu.edu", "stat.tamu.edu",
             "bio.tamu.edu", "chem.tamu.edu", "physics.tamu.edu", "cse.tamu.edu",
             "civil.tamu.edu", "math.tamu.edu", "geos.tamu.edu"),
    "umd": ("umd.edu",),
    "neu": ("northeastern.edu", "ccs.neu.edu"),
    "sbu": ("stonybrook.edu", "cs.stonybrook.edu", "math.stonybrook.edu"),
    "bu": ("bu.edu",),
    "washu": ("wustl.edu", "washu.edu", "email.wustl.edu"),
    "rutgers": ("rutgers.edu", "physics.rutgers.edu", "stat.rutgers.edu",
                "chem.rutgers.edu", "soe.rutgers.edu", "sebs.rutgers.edu",
                "marine.rutgers.edu", "business.rutgers.edu"),
    # The joint UNC/NC State BME department legitimately carries unc.edu addresses.
    "ncsu": ("ncsu.edu", "unc.edu"),
    "psu": ("psu.edu",),
    # Wave-2 batch 2.
    "ucsc": ("ucsc.edu",),
    "arizona": ("arizona.edu", "cs.arizona.edu"),
    "ucr": ("ucr.edu",),
    "asu": ("asu.edu",),
    "pitt": ("pitt.edu",),
    "msu": ("msu.edu",),
    # Wave-4 batch 1.
    "buffalo": ("buffalo.edu",),
    "fsu": ("fsu.edu", "eng.famu.fsu.edu", "math.fsu.edu", "chem.fsu.edu"),
    "usf": ("usf.edu",),
    "utk": ("utk.edu", "vols.utk.edu"),
    "clemson": ("clemson.edu", "g.clemson.edu"),
    "colostate": ("colostate.edu",),
    "oregonstate": ("oregonstate.edu",),
    # Wave-5 batch 1.
    "stevens": ("stevens.edu",),
    "njit": ("njit.edu",),
    "wpi": ("wpi.edu",),
    "uky": ("uky.edu",),
    "lehigh": ("lehigh.edu",),
    "syracuse": ("syr.edu", "syracuse.edu"),
    "cincinnati": ("uc.edu",),
    "unl": ("unl.edu",),
    "unc": ("unc.edu", "email.unc.edu", "med.unc.edu"),
    "lsu": ("lsu.edu",),
    "utdallas": ("utdallas.edu",),
    "drexel": ("drexel.edu",),
    # Wave-3 batch 1.
    "casewestern": ("case.edu",),
    "houston": ("uh.edu", "cs.uh.edu", "central.uh.edu"),
    "iastate": ("iastate.edu",),
    "indiana": ("indiana.edu", "iu.edu"),
    "miami": ("miami.edu",),
    "rpi": ("rpi.edu",),
    "ucf": ("ucf.edu",),
    "uconn": ("uconn.edu",),
    "udel": ("udel.edu",),
    "uiowa": ("uiowa.edu",),
    "utah": ("utah.edu", "cs.utah.edu", "math.utah.edu"),
    "uga": ("uga.edu",),
}
# National records (school=None: SRO catalog, NSF REU, …) keep the historical
# UIUC-only recovery scope.
_DEFAULT_DOMAINS = ("illinois.edu",)


def _school_domains(opp: dict) -> tuple[str, ...]:
    """The record's own school's email/URL domains. Falls back from the stamped
    ``school`` field to the source registry (fresh records are stamped by
    apply_school_audience only AFTER this enricher runs in refresh_all)."""
    school = opp.get("school") or SOURCE_DEFAULTS.get(opp.get("source") or "", (None, ""))[0]
    return SCHOOL_EMAIL_DOMAINS.get(school, _DEFAULT_DOMAINS)


def _email_re(domains: tuple[str, ...]) -> re.Pattern:
    """Matches an address on one of ``domains`` incl. subdomains
    (jdoe@austin.utexas.edu), never a lookalike (myillinois.edu)."""
    alts = "|".join(re.escape(d) for d in domains)
    return re.compile(rf"[a-zA-Z0-9_.+-]+@(?:[a-zA-Z0-9-]+\.)*(?:{alts})\b")

# R70-B: emails extracted from BeautifulSoup whose local-part is the result
# of adjacent HTML-element concatenation (e.g. "265-4317nslack@illinois.edu"
# from `<strong>265-4317</strong><a>nslack@..</a>`) are garbage. Reject them
# so the regex extractor doesn't pollute contact_email.
#
# Two patterns observed across the 9 polluted manual records:
#   * Phone number prefix in local part: ``\d{3,4}-\d{3,4}`` anywhere.
#   * Capitalized label mashed into a lowercase address with no underscore
#     or further capital separator (e.g.
#     "Communicationsgrainger-marcom@illinois.edu"). The "no further capital"
#     constraint preserves legitimate CamelCase like
#     ``OluwatosinPopoola@uni.com`` and underscore-separated
#     ``Firstname_Lastname@uni.edu``.
_PHONE_IN_LOCAL = re.compile(r"^[^@]*\d{3,4}-\d{3,4}")
_CAPS_MASHED_LOCAL = re.compile(r"^[A-Z][a-z]+[^A-Z_@]{12,}@")


def _is_likely_real_email(email: str) -> bool:
    """Return True if the address doesn't look like a get_text() concat artifact.

    Conservative: only rejects clear corruption patterns we observed.
    Legitimate academic formats like ``Firstname_Lastname@uni.edu`` are kept.
    """
    if not email or "@" not in email:
        return False
    if _PHONE_IN_LOCAL.match(email):
        return False
    if _CAPS_MASHED_LOCAL.match(email):
        return False
    return True


def _contact_probe_phase() -> int:
    # Each school runs weekly. Sample a different quarter of a refused
    # directory each week, so even a single recovered profile gets a read.
    return ((date.today().toordinal() - 1) // 7) % 4


def _fetch_soup(url: str) -> BeautifulSoup | Literal[HTTPStatus.FORBIDDEN] | None:
    try:
        resp = requests.get(
            url, timeout=12, headers=HEADERS, verify=_ca_bundle()
        )
        if note_challenge("contact", resp):
            logger.warning(f"Failed to fetch {url}: {resp.status_code}, a bot challenge")
            return HTTPStatus.FORBIDDEN if resp.status_code == 403 else None
        resp.raise_for_status()
        return BeautifulSoup(resp.text, "html.parser")
    except Exception as e:
        note_rejected_certificate(url, e)
        logger.warning(f"Failed to fetch {url}: {e}")
        if isinstance(e, requests.HTTPError) and e.response is not None and e.response.status_code == 403:
            return HTTPStatus.FORBIDDEN
        return None


def _extract_contact_from_sro(soup: BeautifulSoup, domains: tuple[str, ...] = _DEFAULT_DOMAINS) -> dict:
    result = {}

    contact_div = soup.select_one("div.field--name-field-contact-email-s-")
    if not contact_div:
        for div in soup.select("div.field"):
            label = div.select_one(".field__label")
            if label and "contact" in label.get_text(strip=True).lower():
                contact_div = div
                break

    refused = False
    # "Contact Email(s)": each address is its own item.
    for item in contact_div.select(".field__item") if contact_div else ():
        # An address the field links with mailto cannot have a neighbouring
        # element glued onto it, so it is kept, in lower case: typed with a
        # capital ("Avery.sampleton@") it has the shape _CAPS_MASHED_LOCAL
        # and the data-quality gate reject, which stopped a national refresh.
        # One the gate rejects in lower case too is not stored.
        link = item.select_one("a[href^='mailto:']")
        linked = (link["href"][len("mailto:"):].split("?")[0].strip() if link else "").lower()
        if (re.fullmatch(r"[a-z0-9_.+-]+@[a-z0-9.-]+\.[a-z]{2,}", linked)
                and _is_likely_real_email(linked)):
            result["contact_email"] = linked
            break
        email_text = item.get_text(" ", strip=True)
        named = re.findall(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", email_text)
        emails = [e for e in named if _is_likely_real_email(e)]
        if emails:
            result["contact_email"] = emails[0]
            break
        # The field named someone and the address was refused: the next
        # address on the page is another person's.
        refused = refused or bool(named or linked)

    mentor_div = None
    for div in soup.select("div.field"):
        label = div.select_one(".field__label")
        if label:
            lt = label.get_text(strip=True).lower()
            if any(kw in lt for kw in ["mentor", "faculty", "pi", "advisor",
                                        "supervisor", "professor", "director"]):
                mentor_div = div
                break

    if mentor_div:
        item = mentor_div.select_one(".field__item")
        if item:
            name = item.get_text(strip=True)
            name = re.sub(r"(?i)^(dr\.?|prof\.?|professor)\s*", "", name).strip()
            if name and len(name) < 60 and "@" not in name:
                result["pi_name"] = name

    if "contact_email" not in result and not refused:
        # R70-B: separator=" " prevents adjacent HTML elements from concatenating
        # into a single token. Without it, `<strong>265-4317</strong><a>nslack@..</a>`
        # collapses to "265-4317nslack@.." and the regex extracts a corrupted address.
        full_text = soup.get_text(separator=" ", strip=True)
        emails = _email_re(domains).findall(full_text)
        filtered = [e for e in emails if e != "ugresearch@illinois.edu" and _is_likely_real_email(e)]
        if filtered:
            result["contact_email"] = filtered[0]

    return result


def _infer_pi_from_lab(lab_name: str) -> str | None:
    patterns = [
        r"(?:Prof(?:essor)?\.?\s+)([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})\s+(?:Lab|Group|Research Group|Laboratory)",
        r"([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\s+(?:Lab|Group|Research Group|Laboratory)\b",
        r"([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)'s\s+(?:Lab|Group|Research)",
    ]
    generic = {"research", "computing", "computer", "advanced", "applied",
               "center", "institute", "systems", "data", "machine",
               "science", "undergraduate", "engineering", "physics",
               "chemistry", "biology", "summer", "program", "national",
               "photonic", "cognitive", "language", "quantum", "medical",
               "visual", "autonomous", "intelligent", "computational",
               "parallel", "distributed", "interactive", "information",
               "social", "natural", "human", "signal", "control", "power",
               "digital", "analog", "wireless", "optical", "network"}
    for p in patterns:
        m = re.search(p, lab_name)
        if m:
            candidate = m.group(1).strip()
            words = candidate.lower().split()
            if all(w not in generic for w in words) and len(candidate) > 2:
                return candidate
    return None


NOISE_EMAILS = {
    "ugresearch@illinois.edu", "webmaster@illinois.edu",
    "admissions@illinois.edu", "registrar@illinois.edu",
    "engineering@illinois.edu", "grainger@illinois.edu",
}


def _extract_contact_from_generic_page(soup: BeautifulSoup, domains: tuple[str, ...] = _DEFAULT_DOMAINS) -> dict:
    result = {}
    # R70-B: separator=" " prevents adjacent HTML elements from concatenating
    # into a single token. Without it the regex picks up phone+name+email
    # mashed together as one "email".
    text = soup.get_text(separator=" ", strip=True)

    school_emails = _email_re(domains).findall(text)
    personal = [
        e for e in school_emails
        if e not in NOISE_EMAILS and _is_likely_real_email(e)
    ]
    if personal:
        result["contact_email"] = personal[0]

    if "contact_email" not in result:
        for tag in soup.select("a[href^='mailto:']"):
            href = tag.get("href", "")
            email = href.replace("mailto:", "").split("?")[0].strip()
            if (
                email
                and "@" in email
                and email not in NOISE_EMAILS
                and _is_likely_real_email(email)
            ):
                result["contact_email"] = email
                break

    for el in soup.select("h2, h3, h4, .field__label, dt, strong, b"):
        label = el.get_text(strip=True).lower()
        if any(kw in label for kw in ["contact", "advisor", "mentor",
                                       "faculty", "pi", "director", "coordinator"]):
            sibling = el.find_next_sibling()
            if sibling:
                stext = sibling.get_text(strip=True)
                se = re.findall(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", stext)
                if se and _is_likely_real_email(se[0]):
                    result.setdefault("contact_email", se[0])
                name_part = re.sub(r"[^a-zA-Z\s.'-]", "", stext).strip()
                if (name_part and 3 < len(name_part) < 50
                        and "@" not in name_part and name_part[0].isupper()):
                    result.setdefault("pi_name", name_part.split("\n")[0].strip())

    return result


def _is_ucb_program_record(opp: dict) -> bool:
    """True for a UC Berkeley program/project/lab posting — a ``ucb_*`` record
    that is NOT an individual faculty directory profile (``source_type`` other
    than ``faculty_research``): URAP projects (``ucb_urap_projects``), research
    programs, external-research links, lab-recruiting pages (``ucb_campus``).

    These apply through a website portal (``contact_method="website"``,
    ``application_url`` = the portal) and deliberately carry ``pi_name=None`` /
    ``contact_email=None``: there is no single "Dear Prof. X" cold-email target.
    Scraping their berkeley.edu page grabs whatever address is on it — the
    supervising professor's PERSONAL email (which then collides with that same
    professor's own faculty record) or a shared department admin inbox (surf@,
    cdssinfo@, mcbuao@, ccinternships@) reused across many postings. Either way
    it trips the ucb_* no-shared-email data-quality gate
    (test_no_ucb_joint_appointment_duplicates) and is the wrong contact for a
    portal application, so the enricher must leave these records untouched."""
    return (opp.get("source") or "").startswith("ucb_") \
        and opp.get("source_type") != "faculty_research"


def enrich_opportunities(opps: list[dict], save: bool = False,
                         max_scrapes: int | None = None,
                         deadline: float | None = None, *, limit: int | None = None) -> dict:
    """``deadline`` is a ``time.monotonic()`` instant after which no page is
    fetched; the pages it leaves wait for the next run, like ``max_scrapes``."""
    from .schools.utexas_faculty import uses_roster_backfill

    # A CLI limit bounds work, never the page ownership check or the file saved.
    ambiguous = ambiguous_contact_pages(opps)
    targets = opps if limit is None else opps[:limit]
    stats = {"total": len(targets), "skipped_roster_backfill": 0, "already_has_email": 0, "enriched": 0,
             "skipped_shared_page": 0,
             "scraped": 0, "inferred_pi": 0, "failed": 0, "skipped_budget": 0,
             "skipped_deadline": 0, "skipped_program": 0, "skipped_tombstoned": 0,
             "skipped_certificate": 0, "skipped_crawl_delay": 0, "skipped_forbidden": 0, "skipped_in_memoriam": 0,
             "skipped_inactive": 0, "skipped_robots": 0}
    refused_profiles = {directory: set() for directory in _REFUSAL_LIMITED_DIRECTORIES.values()}
    positions = dict.fromkeys(refused_profiles, 0)
    probe_phase = _contact_probe_phase()

    for i, opp in enumerate(targets):
        if opp.get("contact_email"):
            stats["already_has_email"] += 1
            continue
        # UC Berkeley program/project/lab postings have no per-person cold-email
        # target (see _is_ucb_program_record). Leave contact_email/pi_name as the
        # collector set them (None) instead of scraping an arbitrary berkeley.edu
        # address off their page — that address collides with the supervising
        # professor's faculty record / other postings and fails the ucb_* dedup
        # gate, and is the wrong contact for a portal application anyway.
        if _is_ucb_program_record(opp):
            stats["skipped_program"] += 1
            continue
        # An internship listing is a company's job posting: it has no PI and
        # no person to write to. Its "lab" is the company, and the lab-title
        # rule below took the word before "Group" in it for a surname. Only
        # the national day's pool holds these rows and every read of the list
        # resets them, so the value came back each Sunday.
        if opp.get("source") == "simplify_internships":
            stats["skipped_program"] += 1
            continue
        # A hand-exported snapshot row states its own contact route, including
        # "write to the students named above" with no single address; its
        # listing page would only yield whatever address that page shows.
        if isinstance((opp.get("metadata") or {}).get("source_snapshot"), dict):
            stats["skipped_program"] += 1
            continue
        # ``identity_bound: False`` is the tombstone for an address that was
        # reviewed and rejected (clear_contact_claim nulls it). Scraping the
        # page again would put an address back beside the tombstone, which
        # test_no_record_holds_an_address_and_a_tombstone refuses on the data PR.
        if (opp.get("metadata") or {}).get("identity_bound") is False:
            stats["skipped_tombstoned"] += 1
            continue
        # A first address anywhere on a profile cannot resolve a conflicting
        # login or overturn the roster's identity and review checks.
        if uses_roster_backfill(opp) or uses_law_contact_block(opp):
            stats["skipped_roster_backfill"] += 1
            continue
        # A professor the directory lists under "In Memoriam" is never a
        # contact: the merge drops the address, and the profile page still
        # shows it, so scraping it would put it back after every refresh.
        if (opp.get("metadata") or {}).get("deactivation_reason") == IN_MEMORIAM_REASON or reviewed_memorial(opp):
            stats["skipped_in_memoriam"] += 1
            continue
        # A row shown as no longer active is offered to no student, and its
        # page would take a slot of the scrape budget on every run.
        if (opp.get("metadata") or {}).get("is_active") is False:
            stats["skipped_inactive"] += 1
            continue
        # A row kept as reference material (a guide or a directory page) names
        # no one to write to: the address on its page is the office that
        # publishes it, and its title is not a lab's.
        if (opp.get("metadata") or {}).get("reference_only") is True:
            stats["skipped_program"] += 1
            continue

        enriched = False
        url = opp.get("url") or ""
        if url and is_faculty_row(opp) and contact_page(url) in ambiguous:
            stats["skipped_shared_page"] += 1
            continue
        domains = _school_domains(opp)
        if opp.get("source") == "uiuc_sro" and url.startswith("https://researchops"):
            scrapeable, extract = True, _extract_contact_from_sro
        else:
            scrapeable = bool(url) and (any(d in url for d in domains) or "nsf.gov" in url)
            extract = _extract_contact_from_generic_page

        directory = _REFUSAL_LIMITED_DIRECTORIES.get(opp.get("source"))
        limited = False
        if directory:
            parent, _, profile = url.partition("?")[0].partition("#")[0].rstrip("/").rpartition("/")
            limited = bool(profile and parent == directory)
        if limited:
            position = positions[directory]
            positions[directory] += 1
        if scrapeable and robots_disallowed(url):
            # The host's robots.txt shuts the page out: nobody reads it.
            stats["skipped_robots"] += 1
        elif scrapeable and stated_crawl_delay(url):
            # The host's robots.txt asks for a longer pause than DELAY: the
            # unit that lists the page reads it, at the host's own pace.
            stats["skipped_crawl_delay"] += 1
        elif scrapeable and (len(refused_profiles[directory]) >= 3 and position % 4 != probe_phase
                             if limited else challenged("contact", url)):
            stats["skipped_forbidden"] += 1
        elif scrapeable and max_scrapes is not None and stats["scraped"] >= max_scrapes:
            stats["skipped_budget"] += 1
        elif scrapeable and deadline is not None and time.monotonic() >= deadline:
            stats["skipped_deadline"] += 1
        elif scrapeable and skip_rejected_certificate(url):
            # Rejected again on every page of that host, after a handshake
            # and DELAY, and it would spend a scrape-budget slot each time.
            stats["skipped_certificate"] += 1
        elif scrapeable:
            soup = _fetch_soup(url)
            stats["scraped"] += 1
            if limited:
                if soup is HTTPStatus.FORBIDDEN:
                    refused_profiles[directory].add(profile)
                    if len(refused_profiles[directory]) == 3:
                        logger.warning("Sampling a rotating quarter of %s after three distinct refused profiles", directory)
                else:
                    refused_profiles[directory].clear()
            if isinstance(soup, BeautifulSoup):
                info = extract(soup, domains)
                if info.get("contact_email"):
                    opp["contact_email"] = info["contact_email"]
                    # W11: this address was found by scanning the posting page
                    # (first school-domain hit / heading sibling), not read off
                    # the person's own profile — a weaker binding than
                    # "profile_page". The stamp records that; it does NOT put
                    # the address behind the synthesized-provenance bar
                    # (the page is still official source text).
                    opp.setdefault("metadata", {})["email_source"] = "page_scan"
                    enriched = True
                # Guard with _is_person_name: a scraped/derived "name" that is
                # really an institution/place ("Berkeley", "UC Berkeley") must
                # never become a pi_name — two such records collide on the
                # ucb_* joint-appointment data-quality gate and block the refresh.
                if info.get("pi_name") and not opp.get("pi_name") and _is_person_name(info["pi_name"]):
                    opp["pi_name"] = info["pi_name"]
                    if extract is _extract_contact_from_generic_page:
                        # The text after any heading that mentions "contact",
                        # "faculty" or "pi" ("Opportunities", "Pitch"): a scan,
                        # and on program pages a heading or a menu, not a PI.
                        stamp_inferred(opp.setdefault("metadata", {}), "pi_name", "rule:page_scan_name")
            time.sleep(DELAY)

        if not opp.get("pi_name"):
            lab = opp.get("lab_or_program", "")
            pi = _infer_pi_from_lab(lab)
            # e.g. "Berkeley Lab SULI" -> "Berkeley"; reject institution/place names.
            if pi and _is_person_name(pi):
                opp["pi_name"] = pi
                # W11: a surname derived from the lab title is an inference
                # about an identity field — stamp it so "Dear Prof. Smith"
                # generators and audits can see it was never read off a page.
                stamp_inferred(opp.setdefault("metadata", {}), "pi_name", "rule:lab_title_surname")
                stats["inferred_pi"] += 1

        if enriched:
            stats["enriched"] += 1
        elif not opp.get("contact_email"):
            stats["failed"] += 1

        if (i + 1) % 20 == 0:
            logger.info(f"Progress: {i+1}/{len(targets)} processed, {stats['enriched']} enriched")

    if save:
        atomic_write_json(PROCESSED_FILE, opps)
        logger.info(f"Saved {len(opps)} opportunities to {PROCESSED_FILE}")

    return stats


def _cli(argv: list[str] | None = None) -> None:
    import argparse

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    parser = argparse.ArgumentParser(description="Enrich opportunities with PI/contact info")
    parser.add_argument("--save", action="store_true", help="Write enriched data back to file")
    parser.add_argument("--limit", type=int, default=None, help="Max opportunities to process")
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 0:
        parser.error("--limit must be non-negative")

    with open(PROCESSED_FILE, encoding="utf-8") as f:
        opps = json.load(f)

    stats = enrich_opportunities(opps, save=args.save, limit=args.limit)

    print(f"\n{'='*50}")
    print("PI ENRICHER RESULTS")
    print(f"{'='*50}")
    print(f"Total opportunities:   {stats['total']}")
    print(f"Already had email:     {stats['already_has_email']}")
    print(f"Shared pages skipped:  {stats['skipped_shared_page']}")
    print(f"Pages scraped:         {stats['scraped']}")
    print(f"Successfully enriched: {stats['enriched']}")
    print(f"PI inferred from lab:  {stats['inferred_pi']}")
    print(f"No contact found:      {stats['failed']}")
    if not args.save:
        print("\n(Use --save to write enriched data back to file)")


if __name__ == "__main__":
    _cli()
