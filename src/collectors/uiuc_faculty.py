"""
Collector for UIUC Faculty Research Opportunities.

Scrapes faculty directories from key STEM departments to create
cold-email research opportunity entries. Each faculty member with
research interests becomes a potential undergrad research opportunity.

Targets: CS, ECE, Physics, Chemistry, BioE, MechSE, MatSE, CEE, STAT, Math, iSchool

Usage:
    python -m src.collectors.uiuc_faculty              # fetch & preview
    python -m src.collectors.uiuc_faculty --save       # merge into processed data
    python -m src.collectors.uiuc_faculty --dept cs    # single department
"""

import hashlib
import importlib
import json
import logging
import pkgutil
import re
import time
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import UTC, date, datetime
from functools import cache
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup, NavigableString

from backend.lib.contact_visibility import (
    canonical_profile_evidence_url,
    carries_contact_evidence,
)

from ..evidence import (
    DEPARTMENT_FIELD_METHOD,
    FACULTY_MAJOR_LABELS_MARKER,
    UNIT_MAILBOX_LOCALPARTS,
    dept_name_stems,
    faculty_verification_scope,
    inferred_method,
    is_directory_discipline,
    is_known_unit_mailbox,
    is_research_clause_fragment,
    record_kind,
    source_last_seen_at,
    source_page_seen_at,
    source_verified_at,
    stamp_inferred,
)
from .atomic_json import atomic_write_json
from .faculty_graph import DUPLICATE_REASON, settle_dropped_rows
from .ucb_common import (
    _RETIRED_TITLE_RE,
    KEYWORD_BANK,
    apply_record_contact_claim,
    challenged,
    clear_contact_claim,
    clear_contact_evidence,
    note_challenge,
    record_contact_claim,
    robots_disallowed,
)

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"
PROCESSED_DIR.mkdir(parents=True, exist_ok=True)

HEADERS = {"User-Agent": "OpportunityFilterEngine/1.0 (UIUC educational project)"}
DELAY = 1.5

DEPARTMENTS = {
    "neuroscience": {
        "name": "Neuroscience Program",
        "short": "Neuroscience",
        "url": "https://neuroscience.illinois.edu/people/faculty",
        "base": "https://neuroscience.illinois.edu",
        "majors": ["Neuroscience", "Neural Engineering", "Molecular & Cellular Biology",
                    "Psychology", "Bioengineering"],
        "keywords": ["neuroscience", "neural circuits", "brain", "cognition",
                      "neurobiology", "behavior", "systems neuroscience"],
        # Interdisciplinary program: most faculty are home-deptted elsewhere (ECE,
        # MCB, Psych...). _dedup_program_affiliations keeps only the genuinely-new
        # faculty as program records and tags the rest's home record with
        # ``affiliation_keyword`` instead of creating a duplicate person.
        "program": True,
        "affiliation_keyword": "neuroscience",
    },
    "cs": {
        "name": "Siebel School of Computing and Data Science",
        "short": "CS",
        "url": "https://cs.illinois.edu/about/people/all-faculty/department-faculty",
        "base": "https://cs.illinois.edu",
        "majors": ["CS", "Computer Engineering", "Data Science",
                    "Mathematics & Computer Science", "Statistics & Computer Science"],
        "keywords": ["computer science", "artificial intelligence", "machine learning",
                      "data science", "software engineering", "algorithms"],
    },
    "ece": {
        "name": "Electrical & Computer Engineering",
        "short": "ECE",
        "url": "https://ece.illinois.edu/about/directory/faculty-dept",
        "base": "https://ece.illinois.edu",
        "majors": ["ECE", "Electrical Engineering", "Computer Engineering"],
        "keywords": ["electrical engineering", "computer engineering", "circuits",
                      "signal processing", "communications", "power systems"],
    },
    "physics": {
        "name": "Department of Physics",
        "short": "Physics",
        "url": "https://physics.illinois.edu/people/directory/faculty",
        "base": "https://physics.illinois.edu",
        "majors": ["Physics", "Engineering Physics", "Astrophysics"],
        "keywords": ["physics", "quantum", "condensed matter", "astrophysics",
                      "particle physics", "optics"],
    },
    "chemistry": {
        "name": "Department of Chemistry",
        "short": "Chemistry",
        "url": "https://chemistry.illinois.edu/directory/faculty",
        "base": "https://chemistry.illinois.edu",
        "majors": ["Chemistry", "Chemical Engineering", "Biochemistry"],
        "keywords": ["chemistry", "organic chemistry", "biochemistry",
                      "materials chemistry", "catalysis"],
    },
    "mechse": {
        "name": "Mechanical Science & Engineering",
        "short": "MechSE",
        "url": "https://mechse.illinois.edu/people/faculty",
        "base": "https://mechse.illinois.edu",
        "majors": ["Mechanical Engineering", "Engineering Mechanics"],
        "keywords": ["mechanical engineering", "robotics", "fluid dynamics",
                      "thermodynamics", "manufacturing"],
    },
    "bioe": {
        "name": "Bioengineering",
        "short": "BioE",
        "url": "https://bioengineering.illinois.edu/people/faculty",
        "base": "https://bioengineering.illinois.edu",
        "majors": ["Bioengineering", "Biomedical Engineering"],
        "keywords": ["bioengineering", "biomedical", "bioinformatics",
                      "medical imaging", "tissue engineering"],
    },
    "matse": {
        "name": "Materials Science & Engineering",
        "short": "MatSE",
        # /directory/faculty 301-redirects to a content-less /people hub (→ 0 scraped,
        # a silent failure caught 2026-06-26). The live faculty list moved to /people/faculty.
        "url": "https://matse.illinois.edu/people/faculty",
        "base": "https://matse.illinois.edu",
        "majors": ["Materials Science", "Materials Science & Engineering"],
        "keywords": ["materials science", "nanotechnology", "polymers",
                      "ceramics", "semiconductor"],
    },
    "stat": {
        "name": "Department of Statistics",
        "short": "STAT",
        "url": "https://stat.illinois.edu/directory/faculty",
        "base": "https://stat.illinois.edu",
        "majors": ["Statistics", "Data Science", "Actuarial Science"],
        "keywords": ["statistics", "data science", "machine learning",
                      "probability", "statistical learning"],
    },
    "math": {
        "name": "Department of Mathematics",
        "short": "Math",
        "url": "https://math.illinois.edu/directory/faculty",
        "base": "https://math.illinois.edu",
        "majors": ["Mathematics", "Applied Mathematics",
                    "Mathematics & Computer Science"],
        "keywords": ["mathematics", "algebra", "analysis", "topology",
                      "combinatorics", "number theory"],
    },
    "ischool": {
        "name": "School of Information Sciences",
        "short": "iSchool",
        "url": "https://ischool.illinois.edu/people/faculty",
        "base": "https://ischool.illinois.edu",
        "majors": ["Information Sciences", "Data Science"],
        "keywords": ["information science", "data science", "HCI",
                      "information retrieval", "social computing"],
    },
    "aero": {
        "name": "Aerospace Engineering",
        "short": "AE",
        "url": "https://aerospace.illinois.edu/directory/faculty",
        "base": "https://aerospace.illinois.edu",
        "majors": ["Aerospace Engineering"],
        "keywords": ["aerospace", "aerodynamics", "propulsion", "astronautics",
                      "flight dynamics", "spacecraft"],
    },
    "cee": {
        "name": "Civil & Environmental Engineering",
        "short": "CEE",
        "url": "https://cee.illinois.edu/directory/faculty",
        "base": "https://cee.illinois.edu",
        "majors": ["Civil Engineering", "Environmental Engineering"],
        "keywords": ["civil engineering", "structural engineering",
                      "environmental engineering", "geotechnical",
                      "transportation", "water resources"],
    },
    "npre": {
        "name": "Nuclear, Plasma & Radiological Engineering",
        "short": "NPRE",
        "url": "https://npre.illinois.edu/people/faculty",
        "base": "https://npre.illinois.edu",
        "majors": ["Nuclear Engineering",
                    "Nuclear, Plasma, and Radiological Engineering"],
        "keywords": ["nuclear engineering", "plasma", "radiological", "fusion",
                      "reactor", "radiation"],
    },
    "chbe": {
        "name": "Chemical & Biomolecular Engineering",
        "short": "ChBE",
        "url": "https://chbe.illinois.edu/people/faculty",
        "base": "https://chbe.illinois.edu",
        "majors": ["Chemical Engineering",
                    "Chemical & Biomolecular Engineering"],
        "keywords": ["chemical engineering", "biomolecular", "catalysis",
                      "reaction engineering", "thermodynamics", "separations"],
    },
    "ise": {
        "name": "Industrial & Enterprise Systems Engineering",
        "short": "ISE",
        "url": "https://ise.illinois.edu/directory/faculty",
        "base": "https://ise.illinois.edu",
        "majors": ["Industrial Engineering", "Systems Engineering",
                    "Industrial & Enterprise Systems Engineering"],
        "keywords": ["industrial engineering", "operations research",
                      "optimization", "systems engineering", "manufacturing",
                      "logistics"],
    },
    "astro": {
        "name": "Department of Astronomy",
        "short": "Astronomy",
        "url": "https://astro.illinois.edu/people/faculty",
        "base": "https://astro.illinois.edu",
        "majors": ["Astronomy", "Astrophysics"],
        "keywords": ["astronomy", "astrophysics", "cosmology", "galaxies",
                      "exoplanets", "observational astronomy"],
    },
    "mcb": {
        "name": "School of Molecular & Cellular Biology",
        "short": "MCB",
        "url": "https://mcb.illinois.edu/directory/faculty",
        "base": "https://mcb.illinois.edu",
        "majors": ["Molecular & Cellular Biology", "Biochemistry", "Biology"],
        "keywords": ["molecular biology", "cell biology", "biochemistry",
                      "genetics", "neuroscience", "microbiology"],
    },
    "psych": {
        "name": "Department of Psychology",
        "short": "Psychology",
        "url": "https://psychology.illinois.edu/people/faculty",
        "base": "https://psychology.illinois.edu",
        "majors": ["Psychology"],
        "keywords": ["psychology", "cognitive science", "behavioral",
                      "neuroscience", "social psychology", "developmental"],
    },
    "ib": {
        "name": "School of Integrative Biology",
        "short": "IB",
        "url": "https://sib.illinois.edu/directory/faculty",
        "base": "https://sib.illinois.edu",
        "majors": ["Integrative Biology", "Biology",
                    "Ecology, Evolution & Conservation"],
        "keywords": ["integrative biology", "ecology", "evolution",
                      "physiology", "organismal biology", "conservation"],
    },
    "econ": {
        "name": "Department of Economics",
        "short": "Economics",
        "url": "https://economics.illinois.edu/directory/faculty",
        "base": "https://economics.illinois.edu",
        "majors": ["Economics"],
        "keywords": ["economics", "econometrics", "microeconomics",
                      "macroeconomics", "labor economics",
                      "industrial organization"],
    },
    "linguistics": {
        "name": "Department of Linguistics",
        "short": "Linguistics",
        "url": "https://linguistics.illinois.edu/directory/faculty",
        "base": "https://linguistics.illinois.edu",
        "majors": ["Linguistics"],
        "keywords": ["linguistics", "phonology", "syntax", "semantics",
                      "sociolinguistics", "computational linguistics"],
    },
    "comm": {
        "name": "Department of Communication",
        "short": "Communication",
        "url": "https://communication.illinois.edu/directory/faculty",
        "base": "https://communication.illinois.edu",
        "majors": ["Communication"],
        "keywords": ["communication", "media", "interpersonal communication",
                      "political communication", "health communication",
                      "rhetoric"],
    },
    "anthro": {
        "name": "Department of Anthropology",
        "short": "Anthropology",
        "url": "https://anthro.illinois.edu/directory/faculty",
        "base": "https://anthro.illinois.edu",
        # This emeritus card omits the surname. Its personal page links his
        # university CV, /sites/default/files/cv/p-garber_CV.pdf, with his full name.
        "reviewed_card_names": {
            ("https://anthro.illinois.edu/directory/profile/p-garber", "Paul A"): "Paul A Garber",
        },
        "majors": ["Anthropology"],
        "keywords": ["anthropology", "archaeology", "biological anthropology",
                      "cultural anthropology", "linguistic anthropology"],
    },
    "atmos": {
        # The department renamed itself and moved to climas.illinois.edu;
        # atmos.illinois.edu and geology.illinois.edu now only 302 there, from a
        # shared host whose certificate lapsed before the 2026-10-12 refresh and
        # whose InCommon chain ends at an emSign root that certifi 2026.10.18
        # dropped (10-19 refresh). Either way the list fetch failed and the unit
        # read zero rows. "short" stays: it is hashed into every record id.
        "name": "Department of Climate, Meteorology & Atmospheric Sciences",
        "short": "Atmos",
        "url": "https://climas.illinois.edu/directory/faculty",
        "base": "https://climas.illinois.edu",
        "majors": ["Atmospheric Sciences"],
        "keywords": ["atmospheric sciences", "meteorology", "climate",
                      "weather", "atmospheric dynamics", "remote sensing"],
    },
    "soc": {
        "name": "Department of Sociology",
        "short": "Sociology",
        "url": "https://sociology.illinois.edu/directory/faculty",
        "base": "https://sociology.illinois.edu",
        "majors": ["Sociology"],
        "keywords": ["sociology", "social inequality", "demography",
                      "social networks", "race and ethnicity",
                      "social movements"],
    },
    "geology": {
        # Moved to esec.illinois.edu; the old host fails the same way as atmos.
        "name": "Department of Earth Science & Environmental Change",
        "short": "Geology",
        "url": "https://esec.illinois.edu/directory/faculty",
        "base": "https://esec.illinois.edu",
        "majors": ["Geology", "Earth Science"],
        "keywords": ["geology", "earth science", "geochemistry", "geophysics",
                      "paleontology", "environmental change"],
    },
    "polisci": {
        "name": "Department of Political Science",
        "short": "PoliSci",
        "url": "https://pol.illinois.edu/directory/faculty",
        "base": "https://pol.illinois.edu",
        "majors": ["Political Science"],
        "keywords": ["political science", "american politics",
                      "comparative politics", "international relations",
                      "political theory", "public policy"],
    },
    "english": {
        "name": "Department of English",
        "short": "English",
        "url": "https://english.illinois.edu/directory/faculty",
        "base": "https://english.illinois.edu",
        "majors": ["English", "Creative Writing"],
        "keywords": ["english", "literature", "creative writing", "rhetoric",
                      "literary criticism", "writing studies"],
    },
    "philosophy": {
        "name": "Department of Philosophy",
        "short": "Philosophy",
        "url": "https://philosophy.illinois.edu/directory/faculty",
        "base": "https://philosophy.illinois.edu",
        "majors": ["Philosophy"],
        "keywords": ["philosophy", "ethics", "epistemology", "metaphysics",
                      "logic", "philosophy of science"],
    },
    "history": {
        "name": "Department of History",
        "short": "History",
        "url": "https://history.illinois.edu/directory/faculty",
        "base": "https://history.illinois.edu",
        "majors": ["History"],
        "keywords": ["history", "american history", "european history",
                      "world history", "social history", "cultural history"],
    },
}


# URLs answered 401 or 403, or challenged, since the last fetch_and_normalize
# began, with the refusal. The host turned the request away; that says nothing
# about the page's layout.
_REFUSED_URLS: dict[str, str] = {}


def _fetch_soup(url: str, ca_bundle: str | None = None) -> BeautifulSoup | None:
    """Fetch a URL and return parsed BeautifulSoup, or None on failure.

    ``ca_bundle`` names the CA file the server's certificate is verified
    against in place of the default one; verification is on either way.
    Nothing is asked of an address its host's robots.txt shuts out, nor of a
    host that has challenged this reader three times in a row. A challenge can
    come with a 202 and an empty page, which read as a directory that lists
    nobody."""
    if robots_disallowed(url):
        return None
    cause: object = "its site has challenged three pages in a row"
    refused = challenged("illinois", url)
    if refused is None:
        try:
            resp = requests.get(url, timeout=20, headers=HEADERS, verify=ca_bundle)
            refused = note_challenge("illinois", resp)
            if refused is None:
                resp.raise_for_status()
                return BeautifulSoup(resp.text, "html.parser")
            cause = f"{resp.status_code}, a bot challenge"
        except Exception as e:
            cause = e
            status = getattr(getattr(e, "response", None), "status_code", None)
            refused = f"http_{status}" if status in (401, 403) else None
    if refused:
        _REFUSED_URLS[url] = refused
    logger.warning(f"Failed to fetch {url}: {cause}")
    return None


def _extract_emails_from_text(text: str) -> list[str]:
    """Extract email addresses from text."""
    return re.findall(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", text)


def _clean_name(name: str) -> str:
    """Clean a faculty name string."""
    name = re.sub(r"(?i)^(dr\.?|prof\.?|professor)\s+", "", name).strip()
    name = re.sub(r"\s*\(.*?\)\s*", " ", name).strip()
    name = re.sub(r",?\s*(Ph\.?D\.?|M\.?D\.?|Jr\.?|Sr\.?|III|II)$", "", name).strip()
    return re.sub(r"\s{2,}", " ", name)


NOISE_EMAILS = {
    "webmaster@illinois.edu", "admissions@illinois.edu",
    "registrar@illinois.edu", "engineering@illinois.edu",
    "grainger@illinois.edu", "ugresearch@illinois.edu",
    "admin@siebelschool.illinois.edu",
}

# Directory pages group people under section headings ("Postdocs", "Affiliates
# and Adjuncts", …) that the generic card scraper picks up as if they were
# faculty. Matched against the WHOLE normalized name (not as a substring) so a
# real surname like "Fellows" is never clipped.
_NON_PERSON_LABELS: frozenset[str] = frozenset({
    "faculty", "staff", "administration", "emeritus", "emeriti",
    "emeritus faculty", "emeriti faculty", "affiliate faculty",
    "affiliated faculty", "adjunct faculty", "affiliates and adjuncts",
    "adjuncts and affiliates", "affiliates", "adjuncts", "lecturers",
    "instructors", "research staff", "postdoc", "postdocs",
    "postdoctoral researchers", "postdoctoral associates", "graduate student",
    "graduate students", "doctoral student", "doctoral students",
    "masters students", "master s students", "undergraduate students",
    "students", "alumni", "advisors", "directory",
    # Administrative / office aliases that surface as a directory "person"
    # with a shared mailbox (e.g. an IB "Human Resources" las-HR alias).
    "human resources", "business office", "main office", "department office",
    "graduate office", "student services", "advising", "front desk",
    "reception", "facilities", "it support", "help desk", "general inquiries",
    "office", "contact", "information", "committee", "committees", "people",
    "person", "overview", "news", "events",
    # Role-combo and job-market section headings seen in humanities/social
    # science directories (still whole-name matches, never substrings).
    "diversity and inclusion", "diversity equity and inclusion",
    "grads on the market", "graduate students on the market",
    "students on the market", "job market candidates", "job market",
    "instructors and lecturers", "lecturers and instructors",
    "postdocs and lecturers", "adjuncts and lecturers",
    # Dept-specific section/award/program headings scraped as a "person" (found
    # by the re-enrich audit). Whole-name matches only — never clip a real name.
    "awards", "honors awards", "honors and awards", "diversity",
    "diversity inclusivity", "diversity and inclusivity", "adjuncts affiliates",
    "affiliates adjuncts", "linguistics awards", "matesl awards", "tesl history",
    "student ambassadors", "undergraduate student ambassadors", "zjui",
})


# Institution-page / memorial labels scraped as a "person" in variable forms a
# whole-name set can't enumerate ("Beckman Institute profile", "Neuroscience
# Profile", "Beckman Profile Page", "Dean's Cabinet", "In Memoriam"). None of
# these words appears in a real personal name, so a word-boundary match is safe.
_NON_PERSON_NAME_RE = re.compile(r"\b(?:profile|in\s+memoriam|cabinet)\b", re.IGNORECASE)


def _is_section_label(name: str) -> bool:
    if re.sub(r"[^a-z]+", " ", name.lower()).strip() in _NON_PERSON_LABELS:
        return True
    return bool(_NON_PERSON_NAME_RE.search(name or ""))


# Card "names" that are a unit, an office or a heading rather than a person:
# these words, singular or plural, whole or run together ("facultystaff"). As
# substrings they dropped real surnames that contain "school" or "staff".
_NON_PERSON_CARD_NAME_RE = re.compile(
    r"\b(?:facult(?:y|ies)|staffs?|emerit(?:us|a|i|ae)|offices?|departments?|"
    r"schools?|colleges?|director(?:y|ies)|centers?)+\b",
    re.IGNORECASE,
)
# A card's text runs adjacent elements together ("Faculty<br>Directory" reads
# "FacultyDirectory"); a lower-to-upper case change marks where a word ended.
_CAMEL_JOIN_RE = re.compile(r"(?<=[a-z])(?=[A-Z])")

# DirectoryCore list pages group their cards under section headings ("Faculty",
# "Affiliate Faculty", "Emeritus Faculty", "In Memoriam"). A card under an
# In Memoriam heading is someone the unit remembers, never a contact.
_IN_MEMORIAM_RE = re.compile(r"\bin\s+memoriam\b", re.IGNORECASE)
IN_MEMORIAM_REASON = "listed_in_memoriam"
_SECTION_HEADING_TAGS = ("h1", "h2", "h3", "h4", "h5", "h6")
# Emeritus and retired faculty are not listed, as at every other school: the
# engine's retired-title rule, plus the plural some headings use ("Emeriti
# Faculty"), read on a card's title and on its section heading. Not someone
# the directory lists as still running a lab ("Emeritus Faculty with active
# research labs"), nor someone it lists with a current role.
_EMERITI_RE = re.compile(r"\bemerit(?:i|ae)\b", re.IGNORECASE)
_ACTIVE_LAB_RE = re.compile(r"\bactive\s+(?:research\s+)?lab(?:s|oratory|oratories)?\b", re.IGNORECASE)
EMERITUS_REASON = "listed_as_emeritus"
_EMERITUS_WORD_RE = re.compile(r"\b(?:emerit(?:us|a|i|ae)|retired)\b", re.IGNORECASE)
_RANK_RE = re.compile(
    r"\b(?:professor|prof|lecturer|instructor|director|dean|chair|head|scientist|researcher|fellow|scholar"
    r"|(?:affiliate|adjunct|clinical|research|teaching|visiting)\s+faculty|chancellor|provost|president"
    r"|curator|librarian)\b", re.IGNORECASE)
_ROLE_SPLIT_RE = re.compile(r"[,;/|]")
# Marks a row listed this run with a current role while merge_into_processed
# dedups, holding that card's title and section; never written.
_LISTED_CURRENT = "_listed_current"
_LAW_ASSISTANT_EMAILS = "_law_assistant_emails"


def _says_emeritus(text: str | None) -> bool:
    return bool(_RETIRED_TITLE_RE.search(text or "") or _EMERITI_RE.search(text or ""))


def _title_is_emeritus(title: str | None) -> bool:
    """Every rank the title holds is emeritus or retired ("Professor Emeritus",
    "<named chair> Professor Emeritus", "Retired"). A current rank beside one
    is a current role ("Research Professor, Professor Emeritus", "Dean Emeritus
    and Professor of Finance"): an emeritus word belongs to the rank nearest it
    between commas, semicolons or slashes."""
    return _says_emeritus(title) and all(_title_roles(title))


def _title_states_current_rank(title: str | None) -> bool:
    """The title holds a rank no emeritus word belongs to ("Associate
    Professor", "Emeritus Professor and <named> Director")."""
    return not all(_title_roles(title))


def _title_roles(title: str | None) -> list[bool]:
    """One entry per role the title states, True when emeritus or retired."""
    roles: list[bool] = []
    for part in _ROLE_SPLIT_RE.split(title or ""):
        ranks = list(_RANK_RE.finditer(part))
        words = list(_EMERITUS_WORD_RE.finditer(part))
        if not ranks:
            # "Professor of Viola, Retired": the word qualifies the role before it.
            if words and roles:
                roles[-1] = True
            elif words:
                roles.append(True)
            continue
        emeritus = [False] * len(ranks)
        for w in words:
            emeritus[min(range(len(ranks)), key=lambda i: min(abs(w.start() - ranks[i].end()),
                                                              abs(ranks[i].start() - w.end())))] = True
        roles.extend(emeritus)
    return roles


def _directory_role_title(el) -> str | None:
    """An Engineering directory's div.title when it states a rank or
    appointment: in Physics's research-area sections the same field names a
    subarea ("High Energy Theory"), which is no title."""
    text = _title_lines(el)
    return text if _RANK_RE.search(text) else None


def _title_lines(el) -> str:
    """The title text of ``el``. Each of its lines (a <p> or <br>; an inline
    tag breaks none) is a title of its own, so two read "Professor; <named>
    Faculty Scholar", not as one title that reads like a name."""
    lines: list[str] = []
    line_of = None
    breaks = 0
    for node in el.descendants if el else ():
        if node.name == "br":
            breaks += 1
        elif type(node) is NavigableString:
            line = (id(node.find_parent("p")), breaks)
            if line != line_of:
                lines.append("")
                line_of = line
            lines[-1] += node
    return "; ".join(filter(None, (" ".join(line.split()) for line in lines)))


def _listed_with_active_lab(metadata: dict) -> bool:
    return bool(_ACTIVE_LAB_RE.search(metadata.get("directory_section") or "")
                or _ACTIVE_LAB_RE.search(metadata.get("faculty_title") or ""))


def _card_sections(content, cards) -> dict[int, str | None]:
    """The section heading each card sits under, keyed by ``id(card)``: the
    nearest heading of any level before it on the page that is not inside a
    card (a card's own name heading is not a section), so a lower-level
    heading after "In Memoriam" starts a section of its own. None when no
    heading precedes the card."""
    card_ids = {id(c) for c in cards}
    in_cards = {id(h) for c in cards for h in c.find_all(_SECTION_HEADING_TAGS)}
    sections: dict[int, str | None] = {}
    current = None
    for el in content.find_all(True):
        if id(el) in card_ids:
            sections[id(el)] = current
        elif el.name in _SECTION_HEADING_TAGS and id(el) not in in_cards:
            text = " ".join(el.get_text(" ", strip=True).split())
            if text:
                current = text
    return sections


def _get_main_content(soup: BeautifulSoup) -> BeautifulSoup:
    """Extract the main content area, stripping header/nav/footer noise."""
    for selector in ["main", "#content", "div.main-content", "div#page-content",
                      "div.region-content", "article"]:
        el = soup.select_one(selector)
        if el:
            return el
    for tag in soup.select("header, nav, footer, #mainnav, div.navbar"):
        tag.decompose()
    return soup


def _scrape_grainger_faculty_list(dept_config: dict) -> list[dict]:
    """Scrape a Grainger-style faculty directory. Returns [{name, email, url, title, ...}]."""
    url = dept_config["url"]
    base = dept_config["base"]
    dept_name = dept_config["short"]
    logger.info(f"Scraping {dept_name} faculty from {url}")

    soup = _fetch_soup(url)
    if not soup:
        return []

    # Read before _get_main_content, which can strip the site header.
    menu_areas = _site_menu_areas(soup)
    content = _get_main_content(soup)
    faculty = []

    cards = content.select(
        "div.directory-item, "
        "div.person-item, "
        "div.faculty-item, "
        "div.views-row, "
        "article.node--type-person, "
        "article.profile-card, "
        "div.person-card, "
        "li.person, "
        "div.card"
    )

    if not cards:
        cards = _find_faculty_links(content, base)

    sections = _card_sections(content, cards)
    for card in cards:
        person = _parse_faculty_card(card, base, dept_name)
        if person:
            person["directory_section"] = sections.get(id(card))
            faculty.append(person)

    # Read only off a page whose other cards sit under other headings: when
    # most of a page falls under an In Memoriam heading, that heading is not
    # this list's (a memorial block above it), so no one is retired by it.
    memorial = [p for p in faculty if _IN_MEMORIAM_RE.search(p["directory_section"] or "")]
    if memorial and 2 * len(memorial) < len(faculty):
        # Every card of the person, so a second card under another heading
        # (Emeritus Faculty) never gives the row back, whichever comes last.
        remembered = {p["name"] for p in memorial}
        for person in faculty:
            if person["name"] in remembered:
                person["in_memoriam"] = True
    elif memorial:
        logger.warning(
            f"  {dept_name}: {len(memorial)} of {len(faculty)} cards under an "
            "In Memoriam heading; not read as a memorial section"
        )
    # The same guard for an Emeritus/Emeriti/Retired heading. One person listed
    # under several headings is one row: an active-lab heading or title keeps
    # all their cards listed; a card under an emeritus heading is retired by it
    # unless the person is listed with a current role too (merge_into_processed).
    lab = {p["name"] for p in faculty
           if _ACTIVE_LAB_RE.search(p["directory_section"] or "") or _ACTIVE_LAB_RE.search(p.get("title") or "")}
    emeriti = [p for p in faculty if _says_emeritus(p["directory_section"]) and p["name"] not in lab]
    if emeriti and 2 * len(emeriti) >= len(faculty):
        logger.warning(
            f"  {dept_name}: {len(emeriti)} of {len(faculty)} cards under an "
            "emeritus heading; not read as an emeritus section"
        )
        emeriti = []
    for person in faculty:
        if person["name"] in lab:
            person["active_lab"] = True
    for person in emeriti:
        person["emeritus"] = True

    if not faculty:
        faculty = _broad_faculty_extraction(content, base, dept_name)
        for person in faculty:
            person["directory_section"] = None

    if menu_areas:
        for person in faculty:
            person["site_menu_areas"] = menu_areas

    logger.info(f"  Found {len(faculty)} faculty in {dept_name}")
    return faculty


def _find_faculty_links(soup: BeautifulSoup, base_url: str) -> list:
    """Find faculty profile links as a fallback strategy."""
    results = []
    for link in soup.select("a[href]"):
        href = link.get("href", "")
        text = link.get_text(strip=True)
        if not text or len(text) < 3 or len(text) > 80:
            continue
        if any(skip in text.lower() for skip in [
            "home", "about", "research", "news", "contact", "back",
            "next", "previous", "search", "login", "menu", "view all"
        ]):
            continue
        if re.search(r"/(people|directory|faculty|profile)/", href):
            results.append(link)
    return results


def _parse_faculty_card(element, base_url: str, dept: str) -> dict | None:
    """Parse a single faculty card/row into a dict."""
    result = {"department": dept}

    name_el = element.select_one(
        "h2 a, h3 a, h4 a, "
        "a.directory-item__name, "
        "span.field-content a, "
        "a.person-name, "
        "strong a, "
        "div.card-title a, "
        "a[href*='/people/'], a[href*='/directory/'], a[href*='/profile/']"
    )
    if not name_el:
        if element.name == "a":
            name_el = element
        else:
            return None

    name = name_el.get_text(strip=True)
    name = _clean_name(name)
    if not name or len(name) < 3 or len(name) > 60:
        return None
    if _NON_PERSON_CARD_NAME_RE.search(_CAMEL_JOIN_RE.sub(" ", name)):
        return None

    result["name"] = name

    href = name_el.get("href", "")
    result["url"] = urljoin(base_url, href) if href else ""

    email_el = element.select_one("a[href^='mailto:']")
    if email_el:
        email = email_el.get("href", "").replace("mailto:", "").split("?")[0].strip()
        if email and email not in NOISE_EMAILS:
            result["email"] = email

    if "email" not in result:
        card_text = element.get_text()
        valid = [e for e in _extract_emails_from_text(card_text) if e not in NOISE_EMAILS]
        if valid:
            result["email"] = valid[0]

    # DirectoryCore cards mark the appointment title "field-name-field-dircore-
    # appt-title"; the class this selector used to name appears on no card, so
    # every person on those directories fell to the "Professor" default.
    title_el = element.select_one(
        "div.directory-item__title, "
        "span.person-title, "
        "div.field-name-field-title, "
        "div.field-name-field-dircore-appt-title .field__item, "
        "p.card-text, "
        "div.views-field-field-title span"
    )
    if title_el:
        result["title"] = title_el.get_text(strip=True)
    elif element.name == "a":
        # Engineering directory cards (div.item.person: Physics, CEE, ...) match
        # no card selector and are read link by link; the title sits beside the link.
        # A card with a netid is the directory's own record of the person, whose
        # div.title is their title even when it names no rank ("Department
        # Affiliate"); a research-area card's (no netid) may name a subarea.
        card = element.find_parent("div", class_="person")
        title = None
        if card is not None:
            title_div = card.select_one("div.title:not(.groups)")
            title = _title_lines(title_div) if card.get("data-netid") else _directory_role_title(title_div)
        teaser = element.find_parent("div", class_="profile-teaser")
        if teaser is not None:
            # iSchool's teaser states the title under the name link.
            title = _title_lines(teaser.select_one("div.profile-teaser__title"))
        if title:
            result["title"] = title

    research_el = element.select_one(
        "div.research-areas, "
        "span.research-interests, "
        "div.field-name-field-research-interests"
    )
    if research_el:
        result["research_areas"] = research_el.get_text(strip=True)

    return result


def _broad_faculty_extraction(soup: BeautifulSoup, base_url: str, dept: str) -> list[dict]:
    """Broad extraction: find all links that look like they point to faculty profiles."""
    faculty = []
    seen_names = set()

    for link in soup.select("a[href]"):
        href = link.get("href", "")
        text = link.get_text(strip=True)

        if not text or len(text) < 4 or len(text) > 60:
            continue

        words = text.split()
        if len(words) < 2 or len(words) > 5:
            continue
        if not all(w[0].isupper() for w in words if len(w) > 1):
            continue

        if any(skip in text.lower() for skip in [
            "university", "illinois", "college", "department", "school",
            "engineering", "research", "learn more", "view all", "read more",
            "news", "events", "contact", "about"
        ]):
            continue

        name = _clean_name(text)
        if name in seen_names:
            continue
        seen_names.add(name)

        full_url = urljoin(base_url, href)
        faculty.append({
            "name": name,
            "url": full_url,
            "department": dept,
        })

    return faculty


def _enrich_faculty_from_profile(person: dict) -> dict:
    """Fetch a faculty member's profile page to extract email, research areas, etc."""
    url = person.get("url", "")
    if not url:
        return person

    soup = _fetch_soup(url)
    if not soup:
        return person

    if "email" not in person:
        # The address in this person's OWN role card, before any page-order
        # scan. The shared Illinois college template opens with a sidebar of
        # college staff — an alumni-relations coordinator, a director of
        # advancement — so "first mailto that isn't known noise" bound one
        # staffer's inbox to every professor in the department. The
        # shared-inbox pass then correctly nulled it, which is why ECE, Civil
        # and NPRE are the only UIUC departments a student cannot email.
        # Where a role card exists on other UIUC sites (Physics, MechSE,
        # Bioengineering) it agrees with the address already stored, so this
        # only changes the departments the sidebar was shadowing.
        own = soup.select_one("div.role .email a[href^='mailto:']")
        if own is not None:
            email = own.get("href", "").replace("mailto:", "").split("?")[0].strip()
            if email and email not in NOISE_EMAILS and "@" in email:
                person["email"] = email

    if "email" not in person:
        for mailto in soup.select("a[href^='mailto:']"):
            email = mailto.get("href", "").replace("mailto:", "").split("?")[0].strip()
            if email and email not in NOISE_EMAILS and "@" in email:
                person["email"] = email
                break

    if "email" not in person:
        page_text = soup.get_text()
        emails = [e for e in _extract_emails_from_text(page_text)
                  if e not in NOISE_EMAILS and "illinois.edu" in e]
        if emails:
            person["email"] = emails[0]

    if "research_areas" not in person:
        areas = _research_areas_from_soup(soup)
        if areas:
            person["research_areas"] = areas

    if "research_areas" not in person:
        areas = _primary_research_area(soup)
        if areas:
            person["research_areas"] = areas
            person["research_areas_as_written"] = True

    if "research_areas" not in person:
        meta = soup.select_one("meta[name='description']")
        if meta and len(meta.get("content", "")) > 20:
            person["research_description"] = meta["content"][:300]

    if "title" not in person:
        # A DirectoryCore profile states its title in the field its list cards
        # use; an emeritus title read here retires the row (normalize_faculty).
        for selector in [
            "div.field--name-field-title",
            "span.person-title",
            "div.person-position",
            "h2.subtitle",
            "div.field-name-field-dircore-appt-title .field__item",
        ]:
            el = soup.select_one(selector)
            if el:
                person["title"] = el.get_text(strip=True)
                break
        else:
            # An Engineering directory profile states it in its role card.
            title = _directory_role_title(soup.select_one("div.role div.title"))
            if title:
                person["title"] = title

    return person


_PAGE_NOISE = re.compile(
    r"(award|fellow|committee|ranked|excellent|teacher|chair|director|"
    r"member|subcommittee|advisory|incomplete list|associate in|pc member|"
    r"best paper|nomination|distinguished|present\)|2[0-9]{3})",
    re.IGNORECASE,
)


def _scrape_individual_page_keywords(url: str) -> list[str]:
    if robots_disallowed(url):
        return []
    try:
        resp = requests.get(url, headers=HEADERS, timeout=8)
        resp.raise_for_status()
        html = resp.text
    except requests.exceptions.SSLError:
        # A few departmental vhosts ship broken cert chains; retry unverified
        # (same fallback pattern as uiuc_our_rss) rather than silently losing
        # their research keywords, and warn so the cert rot stays visible.
        logger.warning("SSL verification failed for %s — retrying unverified", url)
        try:
            resp = requests.get(url, headers=HEADERS, timeout=8, verify=False)
            resp.raise_for_status()
            html = resp.text
        except requests.RequestException:
            return []
    except requests.RequestException:
        return []

    topics = set()
    for pattern in [
        r"(?:Research\s+(?:Interests?|Areas?|Focus))[\s:]*</(?:h[2-6]|strong|b|dt|p)>\s*(.{10,800}?)(?:<(?:h[2-6]|div\s+class=\"field)|$)",
    ]:
        for m in re.finditer(pattern, html, re.IGNORECASE | re.DOTALL):
            block = re.sub(r"<[^>]+>", "|", m.group(1))
            for chunk in block.split("|"):
                chunk = re.sub(r"\s+", " ", chunk).strip()
                if 8 < len(chunk) < 80 and not _PAGE_NOISE.search(chunk):
                    topics.add(chunk.lower())

    main = re.search(r"<main[^>]*>(.*?)</main>", html, re.DOTALL | re.IGNORECASE)
    if main:
        for li in re.finditer(r"<li[^>]*>\s*([^<]{8,80})\s*</li>", main.group(1)):
            text = li.group(1).strip()
            if 8 < len(text) < 80 and not _PAGE_NOISE.search(text):
                topics.add(text.lower())

    return list(topics)[:5]


def _extract_research_keywords(person: dict, dept_config: dict) -> list[str]:
    # Not the title: it names a post, and since directory cards' titles are
    # read, "Professor, Evolution, Ecology, and Behavior" would tag a whole
    # unit "ecology" and skip each person's profile-page topics.
    text = " ".join([
        person.get("research_areas", ""),
        person.get("research_description", ""),
    ]).lower()

    KEYWORD_BANK = [
        "machine learning", "deep learning", "computer vision", "robotics",
        "natural language processing", "data science", "cybersecurity",
        "quantum", "nanotechnology", "materials science", "renewable energy",
        "neuroscience", "genomics", "bioinformatics", "ecology",
        "artificial intelligence", "internet of things",
        "biomedical", "drug discovery", "proteomics",
        "remote sensing", "signal processing", "embedded systems",
        "human-computer interaction", "software engineering",
        "parallel computing", "high performance computing",
        "optimization", "control systems", "power systems",
        "photonics", "optics", "electromagnetics", "circuits",
        "climate", "sustainability", "fluid dynamics",
        "algorithms", "databases", "networking", "security",
        "programming languages", "compilers", "operating systems",
        "computational biology", "medical imaging",
        "autonomous systems", "reinforcement learning",
        "graph neural networks", "large language models",
    ]

    found = [kw for kw in KEYWORD_BANK if kw in text]

    if not found:
        profile_url = person.get("url", "")
        if profile_url:
            scraped = _scrape_individual_page_keywords(profile_url)
            if scraped:
                return scraped

    if not found:
        # No per-professor research signal: fall back to the department's broad
        # field only (keywords[0]), never its specific subfields. The old [:3]
        # slice injected hot areas like "machine learning"/"quantum" onto every
        # un-enriched professor, falsely matching them to students who named
        # those interests. One generic field is honest; specific claims we
        # cannot verify are not.
        found = dept_config.get("keywords", [])[:1]

    return found[:8]


def normalize_faculty(
    person: dict, dept_config: dict, keywords: list[str] | None = None
) -> dict | None:
    """Convert a scraped faculty entry into the normalized opportunity schema.

    ``keywords`` lets a caller supply already-extracted research areas (e.g. the
    JSON-directory collector, which gets structured keywords straight from the
    campus API). When None, fall back to the HTML scraping path's bank match +
    per-profile fetch."""
    name = person.get("name", "")
    if not name or len(name) < 3:
        return None
    if _is_section_label(name):
        return None

    email = person.get("email", "")
    if is_known_unit_mailbox(email):
        email = ""
    elif not email and not dept_config.get("profile_contact_only") and person.get("url", ""):
        netid_match = re.search(r"/([a-z][a-z0-9]{1,10})/?$", person.get("url", ""))
        if netid_match:
            email = f"{netid_match.group(1)}@illinois.edu"
    in_memoriam = bool(person.get("in_memoriam"))
    if in_memoriam:
        email = ""
    dept_short = dept_config["short"]
    dept_name = dept_config["name"]
    profile_url = person.get("url", "")
    name = dept_config.get("reviewed_card_names", {}).get((profile_url, name), name)
    # A card (or profile) that states no title gets none, never a default rank:
    # "" is what every consumer reads as an unknown rank.
    title = person.get("title") or ""
    research_areas = person.get("research_areas", "")
    section = person.get("directory_section") or ""
    # An emeritus heading retires a card whose own title states no current
    # rank (none at all, or only emeritus ones).
    emeritus = (not in_memoriam
                and bool(_title_is_emeritus(title)
                         or (person.get("emeritus") and not _title_states_current_rank(person.get("title"))))
                and not (person.get("active_lab") or _ACTIVE_LAB_RE.search(section)
                         or _ACTIVE_LAB_RE.search(title or "")))

    # A unit that now reads a stored person's name another way maps it to the
    # stored one in ``id_names``, as faculty_graph does, so the row keeps its id.
    id_name = (dept_config.get("id_names") or {}).get(name, name)
    name_hash = hashlib.md5(f"{dept_short}-{id_name}".encode()).hexdigest()[:8]
    opp_id = f"faculty-{dept_short.lower()}-{name_hash}"

    now = datetime.now(UTC).replace(tzinfo=None).isoformat()
    if keywords is None:
        keywords = _extract_research_keywords(person, dept_config)

    desc_parts = [
        f"Faculty research profile for {title + ' ' if title else ''}{name} in the {dept_name} at UIUC.",
    ]
    # Text a read stored as the page writes it is not trimmed again: the trim
    # rewrites an item that holds commas.
    as_written = bool(person.get("research_areas_as_written"))
    if research_areas:
        desc_parts.append(
            f"Research areas: {research_areas if as_written else _trim_research_areas(research_areas, 200)}")
    desc_parts.append(
        "Contact this faculty member to ask whether undergraduate research "
        "opportunities are currently available."
    )
    description = " ".join(desc_parts)

    research_summary = ""
    if keywords:
        research_summary = f" ({', '.join(keywords[:3])})"
    opp_title = f"Prof. {name} — {dept_short}{research_summary}"

    opp = {
        "id": opp_id,
        "source": "uiuc_faculty",
        "source_url": profile_url,
        "source_type": "faculty_research",
        "title": opp_title,
        "organization": "University of Illinois Urbana-Champaign",
        "department": dept_name,
        "lab_or_program": "",
        "pi_name": name,
        "contact_email": email or None,
        "url": profile_url,
        "location": "Urbana-Champaign, IL",
        "on_campus": None,
        "remote_option": "unknown",
        "opportunity_type": "research",
        "paid": "unknown",
        "compensation_details": "",
        "deadline": None,
        "is_rolling": False,
        "posted_date": None,
        "start_date": None,
        "duration": None,
        "eligibility": {
            "preferred_year": ["unknown"],
            "min_gpa": None,
            "majors": [],
            # Faculty are cold-email research contacts, not postings — never
            # infer skills from their research prose (a topology professor whose
            # page says "finite element" would become FEA-required, defeating
            # the ranker's neutral skill score). The corpus DQ gate enforces
            # this; the two downstream skill-writers (llm_tagger / enricher)
            # already skip source_type=="faculty_research", so the collector
            # must not seed skills at the source either.
            "skills_required": [],
            "skills_preferred": [],
            "citizenship_required": None,
            "international_friendly": "unknown",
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
        "description_clean": description[:1500],
        "keywords": keywords,
        "metadata": {
            "confidence_score": 0.7 if email else 0.5,
            "last_verified": now,
            "first_seen_at": now,
            "last_seen_at": now,
            "is_active": True,
            "manually_reviewed": False,
            "notes": f"Auto-imported from {dept_name} faculty directory",
            "faculty_title": title,
            "research_areas_raw": (research_areas if as_written else _trim_research_areas(research_areas))
            if research_areas else "",
            FACULTY_MAJOR_LABELS_MARKER: list(dept_config.get("majors") or []),
        },
    }
    metadata = opp["metadata"]
    if "directory_section" in person:
        metadata["directory_section"] = person["directory_section"]
    if in_memoriam:
        # Stated by the page that was read: the card sits under its
        # In Memoriam heading. The stored row is retired by this one.
        metadata["is_active"] = False
        metadata["deactivated_at"] = now[:10]
        metadata["deactivation_reason"] = IN_MEMORIAM_REASON
    elif emeritus:
        # Stated by the card's heading or title. The address stays on the row:
        # the person is alive and it is theirs, and an inactive row is never
        # offered as a contact (contact_visibility).
        metadata["is_active"] = False
        metadata["deactivated_at"] = now[:10]
        metadata["deactivation_reason"] = EMERITUS_REASON
    return opp


def fetch_department(dept_key: str, enrich: bool = True) -> list[dict]:
    """Fetch and normalize faculty from a single department."""
    if dept_key not in DEPARTMENTS:
        logger.error(f"Unknown department: {dept_key}")
        return []

    config = DEPARTMENTS[dept_key]
    raw_faculty = _scrape_grainger_faculty_list(config)

    if enrich and raw_faculty:
        logger.info(f"  Enriching {len(raw_faculty)} {config['short']} profiles...")
        for i, person in enumerate(raw_faculty):
            if "email" not in person or "research_areas" not in person:
                person = _enrich_faculty_from_profile(person)
                raw_faculty[i] = person
                if i < len(raw_faculty) - 1:
                    time.sleep(DELAY)
            if (i + 1) % 10 == 0:
                logger.info(f"    Enriched {i+1}/{len(raw_faculty)}")

    normalized = []
    for person in raw_faculty:
        opp = normalize_faculty(person, config)
        if opp:
            if person.get("site_menu_areas"):
                opp["metadata"][_SITE_MENU_AREAS] = person["site_menu_areas"]
            normalized.append(opp)

    return normalized


_PROGRAM_DEPT_NAMES: dict[str, dict] = {
    cfg["name"]: cfg for cfg in DEPARTMENTS.values() if cfg.get("program")
}


def _dedup_program_affiliations(opps: list[dict]) -> list[dict]:
    """Collapse interdisciplinary-program faculty who already exist under a home
    department. A program (e.g. Neuroscience) cross-lists faculty whose home dept
    is ECE/MCB/Psych/...; rather than emit a duplicate person record, tag the home
    record's keywords with the program's ``affiliation_keyword`` and drop the
    program copy. Faculty with no home-dept match in this batch are genuinely new
    and kept as program records. Matched by contact_email. The home record keeps
    the status its own department's page gives it: a program's listing never
    lifts a professor that page lists as emeritus."""
    if not _PROGRAM_DEPT_NAMES:
        return opps

    home_by_email: dict[str, dict] = {}
    for opp in opps:
        if opp.get("department") in _PROGRAM_DEPT_NAMES:
            continue
        email = (opp.get("contact_email") or "").lower()
        if email:
            home_by_email.setdefault(email, opp)

    kept: list[dict] = []
    tagged = dropped = 0
    for opp in opps:
        if opp.get("department") in _PROGRAM_DEPT_NAMES:
            email = (opp.get("contact_email") or "").lower()
            home = home_by_email.get(email) if email else None
            if home is not None:
                kw = _PROGRAM_DEPT_NAMES[opp["department"]]["affiliation_keyword"]
                kws = home.setdefault("keywords", [])
                if kw not in kws:
                    kws.append(kw)
                tagged += 1
                dropped += 1
                continue
        kept.append(opp)
    if tagged or dropped:
        logger.info(
            f"Program dedup: tagged {tagged} home record(s) with a program "
            f"affiliation, dropped {dropped} duplicate program record(s)"
        )
    return kept


def fetch_and_normalize(departments: list[str] = None,
                        enrich: bool = True) -> list[dict]:
    """Fetch faculty from multiple departments and return normalized records."""
    if departments is None:
        departments = list(DEPARTMENTS.keys())

    _REFUSED_URLS.clear()
    all_opps = []
    for dept_key in departments:
        try:
            dept_opps = fetch_department(dept_key, enrich=enrich)
            all_opps.extend(dept_opps)
            logger.info(f"  {DEPARTMENTS[dept_key]['short']}: {len(dept_opps)} opportunities")
        except Exception as e:
            logger.error(f"Failed to collect {dept_key}: {e}")

    all_opps = _dedup_program_affiliations(all_opps)
    logger.info(f"Total faculty opportunities: {len(all_opps)}")
    return all_opps


def missing_departments(opps: list[dict], departments: list[str] = None) -> list[str]:
    """Declared departments that produced ZERO records — a silent-scrape failure.

    A directory whose URL rots yields no records while the run still "succeeds":
    MatSE's ``/directory/faculty`` began 301-redirecting to a content-less hub in
    2026-06 and scraped 0 unnoticed. Comparing the declared DEPARTMENTS set against
    the departments actually present in ``opps`` surfaces that class of failure so
    the refresh can flag it instead of silently shrinking coverage. Returns the
    human-readable ``DEPARTMENTS[key]['name']`` of each empty department.
    """
    keys = departments if departments is not None else list(DEPARTMENTS.keys())
    present = {o.get("department") for o in opps}
    return [DEPARTMENTS[k]["name"] for k in keys if DEPARTMENTS[k]["name"] not in present]


def refused_departments() -> list[str]:
    """Declared departments whose directory URL was answered 403 since the
    last ``fetch_and_normalize`` began (``DEPARTMENTS[key]['name']`` of each)."""
    return [cfg["name"] for cfg in DEPARTMENTS.values() if _REFUSED_URLS.get(cfg["url"]) == "http_403"]


# Faculty profiles are sometimes scraped under two spellings of one person at
# the same profile URL — a fuller name ("Geoffrey Lindsay Herman" vs "Geoffrey
# Herman") or a nickname ("James N. Eckstein" vs "Jim Eckstein"). Because the
# record id hashes the name, each spelling becomes a separate row and the
# professor surfaces twice in matches. The helpers below collapse uiuc_faculty
# records that share a profile URL AND the same last name. source_url here is a
# per-person profile page, so the last-name guard only blocks the unlikely case
# of two distinct same-surname professors sharing one URL; differing surnames
# (or differing URLs) are never merged.
_NAME_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}

# Academic credentials scraped onto the end of a name ("Robin R Samplewood Phd").
# They are not part of the name, leak into the title, and "phd" trips the
# grad-level penalty regex — so strip a trailing credential token.
# Tokens that cannot be a surname, so they are safe to strip wherever they sit.
_NAME_CREDENTIALS = {
    "phd", "ph.d", "phd(c)", "md", "m.d", "dsc", "d.sc", "scd", "sc.d", "dphil",
    "edd", "ed.d", "dvm", "aud", "au.d", "psyd", "psy.d", "drph", "dr.p.h",
    "mph", "mba", "dds", "pharmd", "clinscd", "drmedsc", "facnm", "ccc-a",
    "ccc-slp", "f-aaa", "faia", "fasme", "facs", "facp", "lcsw", "rdn",
    "m.pharm", "m.ed", "r.ph", "cnm", "crna", "aprn", "dnp", "msn", "bsn", "fnp",
}
# These ARE common surnames — Ma, Ng, Ho — so they may only be stripped when a
# comma introduces them ("Morgan Exampleby, MS" yes; "Example Ma" never). Without
# the split, 123 professors lost their surname.
_COMMA_ONLY_CREDENTIALS = {"ma", "ms", "msc", "m.sc", "mfa", "mpa", "rn", "np", "pa", "pe", "od", "esq"}
_NAME_PRONOUNS_RE = re.compile(
    r"\s*[\(\[]?\s*\b(?:she|he|they|ze|xe)\s*/\s*[\w/]+\s*[\)\]]?", re.IGNORECASE
)
_NAME_TRAILING_JUNK_RE = re.compile(r"[\s\u00bb\u203a\u25ca\u2022|]+$")


def clean_pi_name(name: str) -> str:
    """A person's name as a letter would address them.

    Strips appended pronouns, scraped trailing glyphs, and academic credentials
    — repeatedly, because a directory writes "Elise N. Samplewood PhD CNM FACNM".
    Never reduces a name below two tokens and never removes a generational
    suffix: "Jr" is part of someone's name, not a credential.
    """
    cleaned = _NAME_PRONOUNS_RE.sub("", name or "").strip()
    cleaned = _NAME_TRAILING_JUNK_RE.sub("", cleaned).strip()
    while True:
        match = re.search(r"(,\s*|\s+)([A-Za-z.\-()]{1,10})\.?\s*$", cleaned)
        if not match:
            break
        token = match.group(2).lower().strip(".")
        comma_introduced = "," in match.group(1)
        if token not in _NAME_CREDENTIALS and not (
            comma_introduced and token in _COMMA_ONLY_CREDENTIALS
        ):
            break
        candidate = cleaned[: match.start()].rstrip(" ,").strip()
        if len(candidate.split()) < 2:
            break
        cleaned = candidate
    return re.sub(r"\s{2,}", " ", cleaned).strip(" ,")


def _strip_pi_name_credentials(opps: list[dict]) -> int:
    """Apply ``clean_pi_name`` to every faculty record. Mutates in place;
    returns the count changed. Run before the title/description rebuild so the
    cleaned name flows into both.

    Gated on _is_faculty_record, not on source == 'uiuc_faculty': the rule is
    school-agnostic and the gate meant 509 of the 513 affected professors —
    every one outside UIUC — kept "Dear Professor <name>, PhD, AuD".
    """
    changed = 0
    for opp in opps:
        if not _is_faculty_record(opp):
            continue
        original = (opp.get("pi_name") or "").strip()
        name = clean_pi_name(original)
        if name and name != original:
            opp["pi_name"] = name
            changed += 1
    return changed


def _drop_nonperson_faculty(opps: list[dict]) -> tuple[list[dict], int]:
    """Remove faculty records whose pi_name is a directory section / award /
    program heading scraped as a person ("Awards", "TESL History", "ZJUI", …).
    Returns (kept, dropped_count); non-faculty rows always pass through."""
    kept, dropped = [], 0
    for opp in opps:
        if opp.get("source") == "uiuc_faculty" and _is_section_label(opp.get("pi_name") or ""):
            dropped += 1
            continue
        kept.append(opp)
    return kept, dropped


def _faculty_name_key(opp: dict) -> tuple[str, str] | None:
    """Return (source_url, last_name) identifying a professor, or None when the
    record is not faculty or lacks the URL/two-token name needed to dedup
    safely (None means the row always passes through untouched)."""
    if opp.get("source") != "uiuc_faculty":
        return None
    url = (opp.get("source_url") or "").strip()
    name = (opp.get("pi_name") or "").strip()
    if not url or not name:
        return None
    tokens = [t for t in name.replace(",", " ").split() if t]
    # Drop generational suffixes so "Brian DeSample Jr." keys the same as "Brian DeSample".
    while tokens and tokens[-1].lower().strip(".") in _NAME_SUFFIXES:
        tokens.pop()
    if len(tokens) < 2:
        return None
    return (url, tokens[-1].lower())


def _archived_duplicate(opp: dict) -> bool:
    """A row kept inactive because it duplicates a live one (``duplicate_of``)."""
    meta = opp.get("metadata") or {}
    return meta.get("is_active") is False and meta.get("deactivation_reason") == DUPLICATE_REASON


def _keys_with_a_live_row(opps: list[dict], key_of) -> set:
    """The dedup keys some row shown as live holds: a row archived as a
    duplicate is never kept in their groups."""
    return {key for opp in opps if (key := key_of(opp)) is not None
            and (opp.get("metadata") or {}).get("is_active") is not False}


def _faculty_is_richer(a: dict, b: dict) -> bool:
    """True if faculty record ``a`` is more complete than ``b``. A record with
    more *specific* research keywords wins first: a cross-appointed professor's
    home-department record (real areas) must beat a cross-listing that carries
    only the broad field — a Carle/Law cross-listing must never overwrite an
    MCB/Philosophy record's genomics/constitutional-law keywords. Ties fall to
    the fuller name (more of the person's full name), then longer description."""
    ak, bk = len(_faculty_specific_keywords(a)), len(_faculty_specific_keywords(b))
    if ak != bk:
        return ak > bk
    an, bn = len(a.get("pi_name") or ""), len(b.get("pi_name") or "")
    if an != bn:
        return an > bn
    ad = len(a.get("description") or a.get("description_raw") or "")
    bd = len(b.get("description") or b.get("description_raw") or "")
    return ad > bd


# The durable enrichment fact is the research-topic list.  Title/description
# are display projections rebuilt from those facts and must come from the new,
# availability-neutral writer; carrying old prose would resurrect legacy
# "Research opportunity" / "positions in their lab" claims every refresh.
_ENRICHMENT_CARRY_FIELDS = ("keywords",)


# Departmental/role boxes — a real contact for a program record, never a
# person's address. Only consulted for records that name a person.
_ROLE_MAILBOX = re.compile(
    r"^(?:\w*webmanager|\w*webmaster|info|contact|no-?reply|donotreply|office|"
    r"admin|administrator|help|support|inquiries|reception|frontdesk)@",
    re.I,
)


def _stable_contact_identity_matches(
    existing: dict,
    incoming: dict,
    claim: dict,
) -> bool:
    """Require an explicit stable identity before carrying verified proof."""

    existing_id = existing.get("id")
    incoming_id = incoming.get("id")
    if (
        not isinstance(existing_id, str)
        or not existing_id
        or existing_id != incoming_id
    ):
        return False

    def normalized(value: object) -> str:
        if not isinstance(value, str):
            return ""
        return " ".join(
            unicodedata.normalize("NFKC", value).casefold().split()
        )

    for field in ("pi_name", "source", "organization"):
        left = normalized(existing.get(field))
        right = normalized(incoming.get(field))
        if not left or left != right:
            return False

    def profile_identity(record: dict) -> tuple[str, int, str, str] | None:
        application = record.get("application")
        # A generic application/contact page is not a person identifier.
        # Require at least one primary profile projection; application_url may
        # only corroborate that identity.
        if not record.get("url") and not record.get("source_url"):
            return None
        candidates = [
            record.get("url"),
            record.get("source_url"),
            application.get("application_url")
            if isinstance(application, dict)
            else None,
        ]
        present = [candidate for candidate in candidates if candidate]
        if not present:
            return None
        canonical = [
            canonical_profile_evidence_url(candidate) for candidate in present
        ]
        first = canonical[0]
        if (
            first is None
            or any(candidate is None or candidate != first for candidate in canonical)
        ):
            return None
        return first

    existing_profile = profile_identity(existing)
    incoming_profile = profile_identity(incoming)
    if existing_profile is None or existing_profile != incoming_profile:
        return False

    metadata = claim.get("metadata")
    source = metadata.get("email_source") if isinstance(metadata, dict) else None
    if isinstance(source, str) and source.startswith("bound_profile_"):
        evidence_url = canonical_profile_evidence_url(
            metadata.get("contact_source_url")
        )
        # Mirror the runtime profile gate: both authoritative projections must
        # be present before profile-bound proof can survive a refresh.
        if (
            evidence_url is None
            or not existing.get("url")
            or not existing.get("source_url")
            or not incoming.get("url")
            or not incoming.get("source_url")
            or evidence_url != existing_profile
        ):
            return False
    return True



# Archived, not rejected: the roster stopped listing the person. Every other
# reason is a finding about the person or the page (a name that does not
# match, a profile taken down, a title), or a duplicate, whose proof is the
# kept row's (``_carry_forward_enrichment``).
_ARCHIVED_REASONS = frozenset({"absent_from_directory_rescrape"})


def _stored_contact_claim(existing: dict) -> dict | None:
    """The stored row's claim, judged as proof and not as a send target.

    ``verified_send_target`` refuses a deactivated row: nobody is sent to one.
    The proof of a row retired because its roster stopped listing the person
    is no weaker for that, and no other row holds it."""
    metadata = existing.get("metadata")
    if (isinstance(metadata, dict) and metadata.get("is_active") is False
            and metadata.get("deactivation_reason") in _ARCHIVED_REASONS):
        existing = {**existing, "metadata": {**metadata, "is_active": True}}
    return record_contact_claim(existing)


def carry_forward_contact_instruction_sources(existing: dict, incoming: dict) -> None:
    """Preserve and update independently bound page observations."""
    from ..contact_instructions import merge_contact_instruction_sources

    merge_contact_instruction_sources(existing, incoming)


# Header-menu entries of the CLIMAS and ESEC sites. Before the research-area
# marker scan skipped link text, it stored the entries after the "Research
# Areas" link as the research areas of 27 CLIMAS and 10 ESEC rows (and the
# same "Undergraduate Research" on 15 Communication rows). Such a value is no
# one's statement, so it is never carried onto a fresh row.
_SITE_MENU_LABELS = frozenset({
    "research equipment", "undergraduate research", "labs & facilities",
    "field research", "related research programs", "colloquium",
    "directions to the department & colloquia",
})


def _is_site_menu_text(text: str) -> bool:
    items = [i.strip().lower() for i in (text or "").split(",") if i.strip()]
    return bool(items) and all(i in _SITE_MENU_LABELS for i in items)


# Metadata key, never written: the unit's _site_menu_areas, read off its list
# page this run and taken out of its stored rows by merge_into_processed.
_SITE_MENU_AREAS = "_site_menu_areas"


def _drop_site_menu_areas(record: dict, menu_areas: list[str] | None) -> None:
    """Take the site menu out of a stored row's research areas.

    A stored research_areas_raw holding every entry of one of the menu's runs
    (two or more) was read off the menu, not the person: those entries go and
    the person's own items stay; an emptied value takes its observed-at stamp
    with it. Keywords that are only the menu's words go too, back to the
    department's broad field. A person's own list of a few of the department's
    areas never holds a whole run, so it is kept."""
    md = record.get("metadata") or {}
    raw = md.get("research_areas_raw")
    if not menu_areas or not isinstance(raw, str):
        return
    items = [i.strip() for i in raw.split(",") if i.strip()]
    present = {i.lower() for i in items}
    menu: set[str] = set()
    for run in menu_areas:
        entries = {i.strip().lower() for i in run.split(",") if i.strip()}
        if len(entries) >= 2 and entries <= present:
            menu |= entries
    if not menu:
        return
    kept = [i for i in items if i.lower() not in menu]
    md["research_areas_raw"] = ", ".join(kept)
    if not kept:
        md.pop("research_areas_verified_at", None)
    menu_text = "\n".join(menu)
    specific = _faculty_specific_keywords(record)
    if specific and all(k.lower() in menu_text for k in specific):
        broad = _dept_broad_field(record.get("department", ""))
        record["keywords"] = [broad] if broad else []


def _carry_forward_enrichment(existing: dict, incoming: dict) -> None:
    """When a re-scrape upserts over a committed record by stable id, keep the
    committed record's enrichment if it is keyword-richer than the fresh scrape:
    copy the carry fields onto ``incoming`` so BOTH merge styles preserve them —
    ``existing.update(incoming)`` (faculty_graph) leaves them unchanged, and
    ``index[id] = incoming`` (uiuc_faculty full-replace) keeps them. Every other
    (volatile/factual) field still comes from the fresh scrape. No-op when the
    fresh scrape is at least as rich, so a professor who added research areas to
    their page still wins. This is the same-id guard the row-dedup
    ``_faculty_is_richer`` never covered (it only collapses duplicate rows).

    ``metadata.recent_works`` (OpenAlex publication titles) is carried
    UNCONDITIONALLY when the fresh scrape lacks it: no directory scrape ever
    produces it, so even a keyword-richer re-scrape must not wipe it — and the
    merge paths replace ``metadata`` wholesale (``cur.update(opp)`` /
    full-replace), which would otherwise drop it silently."""
    carry_forward_contact_instruction_sources(existing, incoming)
    # A directly read, specific profile topic outranks even a longer list of
    # inferred topics. A listing-only refresh still retains the inference.
    replaced_inference = (
        inferred_method(existing, "keywords") is not None
        and (incoming.get("metadata") or {}).get("verification_scope") == "profile"
        and inferred_method(incoming, "keywords") is None
        and bool(_faculty_specific_keywords(incoming))
    )
    prior_metadata = existing.get("metadata") or {}
    incoming_metadata = incoming.get("metadata") or {}
    old_index = prior_metadata.get("research_areas_source_url")
    withdrawn_index = bool(old_index) and (
        existing.get("pi_name") != incoming.get("pi_name")
        or canonical_profile_evidence_url(existing.get("url")) != canonical_profile_evidence_url(incoming.get("url"))
        or (incoming_metadata.get("checked_research_index") == old_index
            and not incoming_metadata.get("research_areas_source_url"))
    )
    changed_index = (old_index and incoming_metadata.get("research_areas_source_url") == old_index
                     and incoming_metadata.get("research_areas_raw") != prior_metadata.get("research_areas_raw"))
    carry_keywords = True
    if withdrawn_index or changed_index:
        from .faculty_graph import _clean_keywords

        # Preserve unrelated enrichment when an index statement changes or goes.
        index_keywords = _clean_keywords({"research_areas": prior_metadata.get("research_areas_raw") or "",
                                          "_research_areas_source_url": old_index})
        carry_keywords = bool(inferred_method(existing, "keywords") or existing.get("keywords") != index_keywords)
    if carry_keywords and not replaced_inference and _faculty_is_richer(existing, incoming):
        for f in _ENRICHMENT_CARRY_FIELDS:
            if f in existing:
                incoming[f] = existing[f]
                # The inference stamp describes exactly this value, so it
                # travels with it — and only with it, like
                # publication_attribution_status travels with recent_works.
                # Carrying the keywords while dropping the stamp is not a
                # smaller loss than dropping both: it silently promotes a
                # topic we guessed into a topic the professor stated, and
                # every consumer downstream reads the absence of a stamp as
                # "stated". The 2026-08-29 refresh did exactly that to 2,829
                # OpenAlex-derived records.
                method = inferred_method(existing, f)
                if method:
                    stamp_inferred(incoming.setdefault("metadata", {}), f, method)
    incoming_metadata = incoming.get("metadata") or {}
    if "research_snapshot" in prior_metadata and "research_snapshot" not in incoming_metadata:
        # A new snapshot is bound to its actual person, institution and source.
        # Preserve its original time, including a stale snapshot for display;
        # never relabel it onto an explicitly changed/revoked author or works.
        from copy import deepcopy

        from ..research_context import validate_research_snapshot

        if "recent_works" not in incoming_metadata:
            authority_fields = ("publication_attribution_status", "publication_author_id", "works_gate",
                                "publication_institution_id")
            candidate_metadata = {**{k: prior_metadata[k] for k in authority_fields if k in prior_metadata},
                                  **incoming_metadata}
            candidate = {**incoming, "metadata": candidate_metadata}
            snapshot = validate_research_snapshot(prior_metadata["research_snapshot"], candidate)
            if snapshot is not None and validate_research_snapshot(prior_metadata["research_snapshot"], existing) is not None:
                md = incoming.setdefault("metadata", {})
                for key in authority_fields:
                    if key in candidate_metadata:
                        md[key] = candidate_metadata[key]
                md["research_snapshot"] = snapshot
                md["recent_works"] = [{"title": work["title"], "year": work["year"]} for work in snapshot["works"]]
                if "research_refresh" not in md and type(prior_metadata.get("research_refresh")) is dict:
                    md["research_refresh"] = deepcopy(prior_metadata["research_refresh"])
    # An applied official-website lab source (scripts/lab_candidate.py) is never
    # produced by a directory scrape, so the wholesale metadata replace would
    # erase it. The refresh record carries unconditionally: it holds any
    # identity revocation. The snapshot carries only while it is still bound to
    # the incoming identity; a carried revocation keeps withholding it from use.
    incoming_metadata = incoming.get("metadata") or {}
    if not {"lab_snapshot", "lab_refresh"} & set(incoming_metadata):
        from copy import deepcopy

        from ..lab_context import validate_lab_snapshot

        if type(prior_metadata.get("lab_refresh")) is dict:
            incoming.setdefault("metadata", {})["lab_refresh"] = deepcopy(prior_metadata["lab_refresh"])
        if "lab_snapshot" in prior_metadata:
            probe = {**incoming, "metadata": {k: v for k, v in incoming_metadata.items() if k != "lab_refresh"}}
            if validate_lab_snapshot(prior_metadata["lab_snapshot"], probe) is not None:
                incoming.setdefault("metadata", {})["lab_snapshot"] = deepcopy(prior_metadata["lab_snapshot"])
    works = prior_metadata.get("recent_works")
    if "research_snapshot" not in prior_metadata and works and not (incoming.get("metadata") or {}).get("recent_works"):
        md = incoming.setdefault("metadata", {})
        md["recent_works"] = works
        # Everything that describes exactly these works travels with them —
        # and ONLY with them: when the works aren't carried, none of it is
        # either (it would then describe works it never saw). The status says
        # whether they may be cited, the author id says whose they are, and
        # works_gate says which gate chose them. Dropping works_gate on a
        # re-scrape silently ages a current record back to the oldest gate,
        # which puts it back in the re-harvest queue and makes the version
        # stamp mean nothing a week after it is written. publication_remediation
        # says which gate's trust in them was withdrawn, and when; the
        # 2026-10-02 refresh kept the pending status of all 5 withdrawn
        # professors it re-scraped and dropped that trail.
        prior = (existing.get("metadata") or {})
        for f in ("publication_attribution_status", "publication_author_id",
                  "works_gate", "publication_remediation"):
            if prior.get(f) is not None:
                md[f] = prior[f]
    # A remediation verdict that left the record nothing citable (ambiguous,
    # removed, unknown, needs_review) describes the ABSENCE of works, so there
    # are none for it to travel with and the carry above never runs. It carries
    # while it still describes the incoming record: one with no works and no
    # remediation block of its own. A block without a verdict is a withdrawal
    # and stays with the works it withdrew.
    verdict = prior_metadata.get("publication_remediation")
    incoming_metadata = incoming.get("metadata") or {}
    if (
        isinstance(verdict, dict)
        and verdict.get("disposition")
        and not incoming_metadata.get("recent_works")
        and "publication_remediation" not in incoming_metadata
    ):
        incoming.setdefault("metadata", {})["publication_remediation"] = verdict

    # research_areas_raw is carried the same unconditional way, and for the
    # same reason: a listing-only re-scrape never reaches the detail page that
    # states them, so it emits nothing — and `cur.update(opp)` replaces
    # `metadata` wholesale. The 2026-08-20 refresh erased 2,716 of 5,012
    # committed statements that way (brown and boulder to zero, rice 555 -> 1)
    # before this guard existed. The prose is the only input to
    # `faculty_availability_status` and the grounding cold email quotes, so
    # losing it costs a truth signal, not just display text. A scrape that DID
    # reach the page still wins, including a professor who deleted theirs.
    # A text that is only the department's field, beside keywords that are
    # ours too (the field, our tags, or a stamp), is the collector's fallback
    # and goes (M154); beside topics the page is taken to state it stays, or
    # the description would say those as research areas in its place.
    # A WIGG directory row (AHS, Education, Social Work) gets none: what its
    # rows held was the directory's keyword list (M166).
    # Imported here: that module imports this one.
    from .uiuc_json_faculty import WIGG_ID_PREFIXES

    areas = (existing.get("metadata") or {}).get("research_areas_raw")
    if (
        isinstance(areas, str)
        and areas.strip()
        and not withdrawn_index
        and not _is_site_menu_text(areas)
        and not _is_fallback_research_text(areas, existing)
        and not (incoming.get("source") == "uiuc_faculty"
                 and str(incoming.get("id") or "").startswith(WIGG_ID_PREFIXES))
        and not str((incoming.get("metadata") or {}).get("research_areas_raw") or "").strip()
    ):
        md = incoming.setdefault("metadata", {})
        md["research_areas_raw"] = areas
        if prior_metadata.get("research_areas_source_url"):
            md["research_areas_source_url"] = prior_metadata["research_areas_source_url"]
        # Stamped with when the statement was actually observed, never with this
        # refresh's time: an availability claim derived from carried prose must
        # not be presentable as verified today.
        observed = prior_metadata.get("research_areas_verified_at") or source_verified_at(existing)
        if isinstance(observed, str) and observed.strip():
            md["research_areas_verified_at"] = observed

    # contact_email is carried the same unconditional way: for schools whose
    # listings never expose emails (e.g. CU Experts), the address exists ONLY
    # because a gated per-profile pass once found it — a listing-only refresh
    # emits None and would silently wipe every one of them. A fresh scrape
    # that actually carries an email still wins (professor changed address).
    email = existing.get("contact_email")
    # ...with one exception: a role mailbox is not a person's address, and the
    # unconditional carry makes a bad one IMMORTAL — every later harvest emits
    # None for that person and this line re-installs the stale value, so no
    # scrape fix can ever dislodge it (UKy shipped a faculty member with the
    # college's ciwebmanager@ box). Let those decay instead of resurrecting them.
    if email and incoming.get("pi_name") and (_ROLE_MAILBOX.match(email) or is_known_unit_mailbox(email)):
        email = None
    # Nor onto a card read under its directory's In Memoriam heading.
    if (incoming.get("metadata") or {}).get("deactivation_reason") == IN_MEMORIAM_REASON:
        email = None
    incoming_email = incoming.get("contact_email")
    same_email = bool(
        email
        and isinstance(incoming_email, str)
        and incoming_email.strip().casefold() == email.strip().casefold()
    )
    # A row archived as the duplicate of a live one is read again whenever its
    # unit lists the person. Its address is carried: it is what the
    # same-person passes know the person by (taken away, 821 of the 1,004
    # such rows came back as a second live row, 2026-12-12). Its proof is
    # not, and its being unproven here is no rejection to stamp on the card:
    # the person's proof is the kept row's, and a tombstone beside the
    # carried address stopped a refresh (2026-12-09).
    rejectable = carries_contact_evidence(existing) and not _archived_duplicate(existing)
    if email and (not incoming_email or same_email):
        if not incoming_email:
            incoming["contact_email"] = email
        incoming_claim = record_contact_claim(incoming)
        # A verified address and all five evidence fields are one claim. Carry
        # the original bundle only for the exact same stable-id email and never
        # refresh its observation time. Expired/partial evidence is not carried.
        # When this scrape independently produced a complete fresh claim for
        # the same address, it is stronger and keeps its newer observation.
        if incoming_claim is None:
            trusted_claim = _stored_contact_claim(existing)
            if (
                trusted_claim is not None
                and _stable_contact_identity_matches(
                    existing,
                    incoming,
                    trusted_claim,
                )
            ):
                apply_record_contact_claim(incoming, trusted_claim)
            else:
                # Only a record that WAS stamped can be rejected. When the
                # committed row carried nothing either, this scrape reviewed
                # nothing, and a tombstone here would retire a reachable
                # address on the strength of a page we simply did not read.
                clear_contact_evidence(incoming, tombstone=rejectable)
                # Preserve legacy provenance with a legacy address, but never
                # launder an incomplete bound_* tuple into a trusted source.
                src = (existing.get("metadata") or {}).get("email_source")
                if isinstance(src, str) and not src.startswith("bound_"):
                    incoming.setdefault("metadata", {})["email_source"] = src
    elif incoming_email:
        # A genuinely new email wins, but an old or partial proof tuple must not
        # remain attached to it. A fresh collector-produced tuple has already
        # been validated on ``incoming`` and is preserved.
        if record_contact_claim(incoming) is None:
            # Same asymmetry: proof that described the OLD address must not
            # follow the new one, but a professor changing address on a row
            # nobody ever stamped is not a rejection of anything.
            #
            # A committed row with NO address is the third case, and neither
            # answer fits it: a verdict needs an address to have been about.
            # ``clear_contact_claim`` nulls the address in the same breath as
            # it stamps, so the tombstone on an address-less row describes one
            # that is already gone — and where the row never held an address
            # at all, the stamp is residue from the 2026-08-17 mass-tombstoning
            # rather than a review. Either way, restamping it onto a freshly
            # harvested address applies a verdict about one address to a
            # different one, which is the 104,528-address failure mode arriving
            # one weekly refresh at a time.
            clear_contact_evidence(
                incoming,
                tombstone=bool((existing.get("contact_email") or "").strip()) and rejectable,
            )


def _clock(raw) -> datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        seen = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return seen if seen.tzinfo is None else seen.astimezone(UTC).replace(tzinfo=None)


def _observed_at(record: dict) -> datetime | None:
    return _clock(source_last_seen_at(record))


def _keep_page_sighting(row: dict, page: str | None) -> None:
    """After a carry, on a row a list dated (a course catalogue naming the
    person): ``page``, the newest read of the person's own page on either
    row, stays on record under the list's day. A page read on that day or
    later dates the row itself, and the list is left behind."""
    meta = row.get("metadata") or {}
    observation, seen = meta.get("listing_observation"), meta.get("last_seen_at")
    if not (page and isinstance(observation, dict) and isinstance(seen, str)
            and observation.get("checked_on") == seen[:10]):
        return
    if _clock(page).date().isoformat() >= observation["checked_on"]:
        meta["last_seen_at"] = page
        del meta["listing_observation"]
    else:
        meta["listing_observation"] = {**observation, "page_seen_at": page}


def _lift_emeritus(metadata: dict) -> None:
    metadata["is_active"] = True
    metadata.pop("deactivated_at", None)
    metadata.pop("deactivation_reason", None)
    metadata.pop("duplicate_of", None)


def _current_role(opp: dict) -> dict:
    """The title and section of a card listed with a current role, and the
    profile URL the card is for."""
    metadata = opp.get("metadata") or {}
    role = {"source_url": opp.get("source_url"), "faculty_title": metadata.get("faculty_title")}
    if "directory_section" in metadata:
        role["directory_section"] = metadata["directory_section"]
    return role


def _show_current_role(opp: dict, current: dict | None) -> None:
    """A listed row whose title is the emeritus card's (all its ranks emeritus)
    shows the title and section of the card listing the person this run (a
    current role, or an active lab) when that card is for the row's own profile
    URL: a title read for another profile is never shown under this row's source."""
    metadata = opp.get("metadata") or {}
    if (current and metadata.get("is_active") is not False
            and current["source_url"] == opp.get("source_url")
            and _title_is_emeritus(metadata.get("faculty_title"))):
        metadata.pop("directory_section", None)
        metadata.update({k: v for k, v in current.items() if k != "source_url"})


def _retire_in_memoriam(survivor: dict, dropped_metadata: dict) -> None:
    """Retire ``survivor`` with the In Memoriam card folded into it; a row
    already retired as In Memoriam keeps the day it was first read."""
    meta = survivor.setdefault("metadata", {})
    if not (meta.get("deactivation_reason") == IN_MEMORIAM_REASON and meta.get("deactivated_at")):
        meta["deactivated_at"] = dropped_metadata.get("deactivated_at")
    meta["is_active"] = False
    meta["deactivation_reason"] = IN_MEMORIAM_REASON
    clear_contact_evidence(survivor, tombstone=carries_contact_evidence(survivor))
    survivor["contact_email"] = None


def _carry_newest_liveness(survivor: dict, dropped: dict) -> None:
    """Move the newest proof of life onto the row that survives dedup.

    Dedup keeps the research-richer row and discards the rest, so a professor
    whose fresh directory row loses on richness would keep the kept row's older
    ``last_seen_at`` — and deactivate_stale_faculty reads exactly that field to
    decide who has vanished from their directory. Being seen this run is an
    observation about the person, not a property of the better-written row.
    """
    mark = (dropped.get("metadata") or {}).get(_LISTED_CURRENT)
    own = (survivor.get("metadata") or {}).get(_LISTED_CURRENT)
    if mark and not (own and not _title_is_emeritus(own.get("faculty_title"))):
        # Whichever row was read first: a current role this run keeps the
        # person listed, with that card's title (merge_into_processed).
        survivor.setdefault("metadata", {})[_LISTED_CURRENT] = mark
    if ((dropped.get("metadata") or {}).get("deactivation_reason") == IN_MEMORIAM_REASON
            and (survivor.get("metadata") or {}).get("deactivation_reason") == EMERITUS_REASON):
        # In Memoriam outranks an emeritus listing whichever was read last.
        _retire_in_memoriam(survivor, dropped["metadata"])
    if ((dropped.get("metadata") or {}).get("deactivation_reason") == EMERITUS_REASON
            and survivor.get("department") in _PROGRAM_DEPT_NAMES
            and (survivor.get("metadata") or {}).get("is_active") is not False):
        # A program's card never keeps listed a professor their own department
        # lists as emeritus, whichever was read last.
        survivor.setdefault("metadata", {}).update(is_active=False, deactivation_reason=EMERITUS_REASON,
                                                   deactivated_at=dropped["metadata"].get("deactivated_at"))
    newer = _observed_at(dropped)
    if newer is None:
        return
    pages = [raw for raw in (source_page_seen_at(survivor), source_page_seen_at(dropped)) if _clock(raw)]
    page = max(pages, key=_clock, default=None)
    current = _observed_at(survivor)
    if current is not None and current >= newer:
        _keep_page_sighting(survivor, page)
        return
    meta = survivor.setdefault("metadata", {})
    meta["last_seen_at"] = dropped["metadata"]["last_seen_at"]
    # The list that named the person that day goes with the day, or stays behind.
    meta.pop("listing_observation", None)
    if "listing_observation" in dropped["metadata"]:
        meta["listing_observation"] = dropped["metadata"]["listing_observation"]
    _keep_page_sighting(survivor, page)
    if faculty_verification_scope(survivor) == "curated":
        meta["verification_scope"] = "curated"
        meta["listing_seen_on_source"] = True
    if ("directory_section" in dropped["metadata"]
            and (dropped.get("source_url") or "") == (survivor.get("source_url") or "")):
        # The same directory card, so the section it was read under this run.
        meta["directory_section"] = dropped["metadata"]["directory_section"]
    if (survivor.get("source") == dropped.get("source") == "uiuc_faculty"
            and (dropped.get("source_url") or "") == (survivor.get("source_url") or "")
            and (dropped["metadata"].get("faculty_title") or not own)):
        # And the title that card states this run, none when it states none: a
        # stored title (the old "Professor" default among them) never outlives
        # it. A card of this run stating none leaves another card's title.
        meta["faculty_title"] = dropped["metadata"].get("faculty_title") or ""
    if dropped["metadata"].get("deactivation_reason") == IN_MEMORIAM_REASON:
        # The same person's newer card sits under the directory's In Memoriam
        # heading, so the surviving row is retired with it and loses its address.
        _retire_in_memoriam(survivor, dropped["metadata"])
    elif dropped["metadata"].get("deactivation_reason") == EMERITUS_REASON:
        # Listed as emeritus: retired with it, address kept, first date kept.
        # Not a row listed with an active lab, nor one retired as In Memoriam.
        if meta.get("deactivation_reason") != IN_MEMORIAM_REASON and not (
                meta.get("is_active") is not False and _listed_with_active_lab(meta)):
            if not (meta.get("deactivation_reason") == EMERITUS_REASON and meta.get("deactivated_at")):
                meta["deactivated_at"] = dropped["metadata"].get("deactivated_at")
            meta["is_active"] = False
            meta["deactivation_reason"] = EMERITUS_REASON
    elif (dropped.get("metadata") or {}).get("is_active") is not False and not (
            meta.get("deactivation_reason") == EMERITUS_REASON
            and (dropped.get("source_url") or "") != (survivor.get("source_url") or "")
            and not _listed_with_active_lab(dropped["metadata"])):
        # Observed after the retirement that removed it: absence is disproven,
        # so the retirement stamp goes with the timestamp it contradicted, and
        # the duplicate_of an archived duplicate carries goes with it. An
        # emeritus listing is lifted only by the same card or an active lab.
        meta["is_active"] = True
        meta.pop("deactivated_at", None)
        meta.pop("deactivation_reason", None)
        meta.pop("duplicate_of", None)


def _dedup_decredentialed_faculty(opps: list[dict], dropped: dict | None = None) -> tuple[list[dict], int]:
    """Drop faculty rows that duplicate another row at the same school and URL
    under the same full name, keeping the richer one, never a row archived as a
    duplicate beside a live one. ``dropped``, when given, records each row
    dropped for ``faculty_graph.settle_dropped_rows``.

    This runs after ``_strip_pi_name_credentials``, which is what exposes them:
    UCLA listed one professor twice, the two rows distinguishable only by a "PhD"
    suffix until the suffix came off. The key is the *full* name deliberately.
    ``_dedup_faculty_records`` keys on the surname alone, which is safe only for
    uiuc_faculty because that collector gives every professor their own
    source_url; most collectors point a whole department at one listing page,
    where 230 of 231 surname collisions measured were different people.
    """
    def _is_better_copy(a: dict, b: dict) -> bool:
        # Same person, so keep the copy a student can actually write to. Only
        # then fall back to the shared richness order.
        ae, be = bool(a.get("contact_email")), bool(b.get("contact_email"))
        if ae != be:
            return ae
        return _faculty_is_richer(a, b)

    def key_of(opp: dict) -> tuple | None:
        url = (opp.get("source_url") or "").strip()
        name = " ".join((opp.get("pi_name") or "").split()).lower()
        if not _is_faculty_record(opp) or not url or not name:
            return None
        return (opp.get("school"), url, name)

    live = _keys_with_a_live_row(opps, key_of)
    best: dict[tuple, int] = {}
    for i, opp in enumerate(opps):
        key = key_of(opp)
        if key is None or (key in live and _archived_duplicate(opp)):
            continue
        if key not in best or _is_better_copy(opp, opps[best[key]]):
            best[key] = i

    def keep(i: int, opp: dict) -> bool:
        key = key_of(opp)
        return key is None or best[key] == i

    for i, opp in enumerate(opps):
        if not keep(i, opp):
            survivor = opps[best[key_of(opp)]]
            _carry_newest_liveness(survivor, opp)
            if dropped is not None:
                dropped[id(opp)] = (opp, survivor, opp.get("school"))
    kept = [opp for i, opp in enumerate(opps) if keep(i, opp)]
    return kept, len(opps) - len(kept)


def _dedup_faculty_records(opps: list[dict], dropped: dict | None = None) -> list[dict]:
    """Collapse same-professor duplicate faculty rows (same profile URL + last
    name), keeping the richer record at its original position, never a row
    archived as a duplicate beside a live one. Non-faculty rows and records
    without a safe key always pass through untouched. Survivors keep their
    original order so a re-write only removes the duplicate rows. ``dropped``,
    when given, records each row dropped for ``faculty_graph.settle_dropped_rows``."""
    live = _keys_with_a_live_row(opps, _faculty_name_key)
    best_idx: dict[tuple[str, str], int] = {}
    for i, opp in enumerate(opps):
        key = _faculty_name_key(opp)
        if key is None or (key in live and _archived_duplicate(opp)):
            continue
        if key not in best_idx or _faculty_is_richer(opp, opps[best_idx[key]]):
            best_idx[key] = i
    for i, opp in enumerate(opps):
        key = _faculty_name_key(opp)
        if key is not None and best_idx[key] != i:
            _carry_newest_liveness(opps[best_idx[key]], opp)
            if dropped is not None:
                dropped[id(opp)] = (opp, opps[best_idx[key]], opp.get("school"))
    return [
        opp
        for i, opp in enumerate(opps)
        if (key := _faculty_name_key(opp)) is None or best_idx[key] == i
    ]


# A department-wide "Research Areas" navigation block scraped into individual
# profile pages produces byte-identical multi-keyword sets across same-department
# peers (DQ-1) — e.g. 74 CS professors all tagged the same 5 areas regardless of
# what they actually do. This is worse than the honest broad-field fallback
# because it presents specific-looking but false matches. Real per-professor
# research is diverse, so a 2+ keyword set shared by more than this many peers in
# one department is treated as a scrape artifact and demoted to the broad field.
_SHARED_KEYWORD_POLLUTION_THRESHOLD = 5

# Broad field for departments absent from DEPARTMENTS (the JS-rendered ACES
# collector and the JSON/HTML-directory colleges). Keyed on the record's
# `department`. "Carle Illinois College of Medicine" MUST be mapped: its derived
# fallback ("carle illinois college of medicine") contains "college" and so is
# rejected as junk page-furniture, which would corrupt any demoted Carle record.
_DEPT_BROAD_FIELDS = {
    "Department of Animal Sciences": "animal sciences",
    "Department of Crop Sciences": "crop sciences",
    "Food Science & Human Nutrition": "food science",
    "Natural Resources & Environmental Sciences": "environmental sciences",
    "Carle Illinois College of Medicine": "biomedical sciences",
}


def _dept_broad_field(department: str) -> str:
    """The honest broad field for a department: its DEPARTMENTS keyword[0] when
    known, an explicit mapping otherwise, falling back to the department name
    with a leading 'Department/School/College of' stripped."""
    for cfg in DEPARTMENTS.values():
        if cfg.get("name") == department:
            kws = cfg.get("keywords", [])
            return kws[0] if kws else ""
    if department in _DEPT_BROAD_FIELDS:
        return _DEPT_BROAD_FIELDS[department]
    name = re.sub(
        r"^(?:the\s+)?(?:department|school|college)\s+of\s+",
        "", department.strip(), flags=re.IGNORECASE,
    )
    return name.replace(" & ", " and ").strip().lower()


@cache
def _collector_department_fields() -> dict[tuple[str, str], frozenset[str]]:
    """(source, department) -> the keywords its collector writes for a profile
    that states no research: a department config's first keyword (UIUC
    DEPARTMENTS and ACES, each Berkeley config), the whole keyword list of the
    HTML-directory units (Carle, Law, LER, and FAA, Media and VetMed, each
    college's units together), and Gies's broad fields. Read off the configs,
    so a unit added later is covered."""
    # Imported here: these modules import this one.
    from . import uiuc_html_faculty, uiuc_js_faculty, uiuc_json_faculty

    fields: dict[tuple[str, str], set[str]] = defaultdict(set)
    for cfg in (*DEPARTMENTS.values(), *uiuc_js_faculty.JS_DEPARTMENTS.values()):
        fields["uiuc_faculty", cfg["name"]].update(cfg.get("keywords", [])[:1])
    for cfg in (uiuc_html_faculty.CARLE_CFG, uiuc_html_faculty.LAW_CFG, uiuc_html_faculty.LER_CFG):
        fields["uiuc_faculty", cfg["name"]].update(cfg["keywords"])
    # One college's units share their words: a person two of them list keeps
    # one row, under either unit, sometimes with the other's fallback.
    gies = (*uiuc_json_faculty._GIES_DEPTS.values(), uiuc_json_faculty._GIES_FALLBACK)
    for units in ([(cfg["name"], cfg["keywords"]) for cfg in uiuc_html_faculty.FAA_UNITS],
                  [(cfg["name"], cfg["keywords"]) for cfg in uiuc_html_faculty.MEDIA_UNITS],
                  [(cfg["name"], cfg["keywords"]) for cfg in uiuc_html_faculty.VETMED_UNITS],
                  [(department, [broad]) for department, broad, _majors in gies]):
        words = {word for _name, keywords in units for word in keywords}
        for name, _keywords in units:
            fields["uiuc_faculty", name].update(words)
    for info in pkgutil.iter_modules([str(Path(__file__).parent)]):
        if re.fullmatch(r"ucb_\w+_faculty", info.name):
            module = importlib.import_module(f"{__package__}.{info.name}")
            for cfg in vars(module).values():
                if isinstance(cfg, dict) and isinstance(cfg.get("source"), str) and cfg.get("name"):
                    fields[cfg["source"], cfg["name"]].update(cfg.get("keywords", [])[:1])
    return {key: frozenset(words) for key, words in fields.items()}


@cache
def _department_field_words(source: str, department: str) -> frozenset[str]:
    words = set(_collector_department_fields().get((source, department), ()))
    broad = _dept_broad_field(department)
    if broad:
        words.add(broad)
    for word in list(words):
        if "," in word or ";" in word or " / " in word:
            words.update(filter(None, map(_clean_research_phrase, _split_research_phrases(word))))
    return frozenset(words)


@cache
def _department_tag_words(source: str, department: str) -> frozenset[str]:
    """Words we add to a faculty row's keywords that are no unit's fallback:
    the tag a program's listing puts on its member's home UIUC row
    (`_dedup_program_affiliations`), and what the Berkeley keyword bank reads
    off the unit's name in a title ("Professor of City & Regional Planning"),
    matched the way that collector matches it."""
    if source == "uiuc_faculty":
        return frozenset(cfg["affiliation_keyword"] for cfg in _PROGRAM_DEPT_NAMES.values())
    if source.startswith("ucb_"):
        name = department.lower()
        return frozenset(kw for kw in KEYWORD_BANK if kw in name)
    return frozenset()


def department_field_words(record: dict) -> frozenset[str]:
    """The words written as a faculty row's keywords when its profile states no
    research: its collector's fallback (`_collector_department_fields`) and the
    broad field `_dept_broad_field` derives, which the refresh-time keyword
    passes write for any school, with the parts the compound split leaves."""
    return _department_field_words(str(record.get("source") or ""), str(record.get("department") or ""))


def stamp_department_field_keywords(record: dict) -> dict:
    """Stamp a faculty row's keywords as ours when every one is a department
    field word (`department_field_words`) or one of our tags, in place; return
    record.

    Also remove known affiliation labels stored as research statements by
    directory templates, including their observation date. Preserve existing
    keyword attribution if an enrichment supplied topics independently.
    Run at load, like
    `stamp_collector_templates`, from the row as it stands, so no merge or carry
    has to keep a stored stamp in step with the keywords. Idempotent, and never
    overrides an existing stamp."""
    if record_kind(record) != "faculty_contact":
        return record
    metadata = record.get("metadata")
    if isinstance(metadata, dict) and is_directory_discipline(
        record.get("source"), record.get("department"), metadata.get("research_areas_raw")
    ):
        metadata["research_areas_raw"] = ""
        metadata.pop("research_areas_verified_at", None)
    if inferred_method(record, "keywords") is not None:
        return record
    if _keywords_are_department_field(record):
        metadata = record.setdefault("metadata", {})
        if isinstance(metadata, dict):
            stamp_inferred(metadata, "keywords", DEPARTMENT_FIELD_METHOD)
    return record


def _keywords_are_department_field(record: dict) -> bool:
    keywords = record.get("keywords")
    if not isinstance(keywords, list) or not keywords or not all(isinstance(k, str) for k in keywords):
        return False
    if not (record.get("metadata") or {}).get("research_areas_raw") and all(
        is_directory_discipline(record.get("source"), record.get("department"), k) for k in keywords
    ):
        return True
    words = department_field_words(record)
    if all(k in words for k in keywords):
        return True
    tags = _department_tag_words(str(record.get("source") or ""), str(record.get("department") or ""))
    # A tag word the profile's own research text holds may be what the keyword
    # bank read there: "neuroscience" is also the UIUC bank's reading of
    # "Cognitive Neuroscience".
    research = str((record.get("metadata") or {}).get("research_areas_raw") or "").lower()
    return all(k in words or (k in tags and k not in research) for k in keywords)


def _is_department_field_text(text: str, record: dict) -> bool:
    """Whether stored research text is only department field words: what the
    HTML and JSON directory collectors wrote there, joined by "; ", for a
    profile that stated no research, before 2026-10."""
    entries = [entry.strip() for entry in text.split(";") if entry.strip()]
    return bool(entries) and set(entries) <= department_field_words(record)


def _is_fallback_research_text(text: str, record: dict) -> bool:
    """Department field text beside keywords that are ours too."""
    if is_directory_discipline(record.get("source"), record.get("department"), text):
        return True
    return _is_department_field_text(text, record) and (
        _keywords_are_department_field(record) or inferred_method(record, "keywords") is not None)


def _demote_shared_keyword_pollution(opps: list[dict]) -> int:
    """Demote department-block keyword pollution to the broad field (DQ-1).

    Groups uiuc_faculty rows by (department, sorted keywords) for rows with 2+
    keywords; any group larger than the threshold is a shared nav-block artifact,
    so each member's keywords are replaced with the department's broad field.
    Mutates ``opps`` in place; returns the number of records demoted."""
    groups: dict[tuple[str, tuple[str, ...]], list[dict]] = defaultdict(list)
    for opp in opps:
        if opp.get("source") != "uiuc_faculty":
            continue
        kws = tuple(sorted((k or "").lower() for k in (opp.get("keywords") or [])))
        if len(kws) >= 2:
            groups[(opp.get("department", ""), kws)].append(opp)

    demoted = 0
    for (department, _kws), members in groups.items():
        if len(members) <= _SHARED_KEYWORD_POLLUTION_THRESHOLD:
            continue
        broad = _dept_broad_field(department)
        for opp in members:
            opp["keywords"] = [broad] if broad else []
            demoted += 1
    return demoted


def enforce_final_shared_keyword_invariant(opps: list[dict]) -> dict[str, int]:
    """Re-apply DQ-1 after every corpus-wide keyword transformation.

    ``_run_faculty_dq`` cleans a freshly scraped UIUC batch, but the later
    corpus-wide faculty hygiene pass can normalize previously distinct keyword
    strings into one identical department-wide set. This final fixed-point
    guard runs after that pass, demotes any newly-collided sets, and rebuilds
    the user-facing title/description from the honest broad field.
    """

    demoted = _demote_shared_keyword_pollution(opps)
    retitled = _rebuild_faculty_title_and_desc(opps) if demoted else 0
    return {
        "shared_keyword_demoted": demoted,
        "retitled": retitled,
    }


# DQ-2: recover real per-professor keywords from research_areas_raw for faculty
# stuck on the broad-field fallback. The text is already stored (no re-scrape);
# the fixed KEYWORD_BANK simply never matched niche areas ("nanophotonics",
# "dependent type theory", "structural health monitoring"). We parse the
# comma/line-delimited phrases and keep only clean, dept-unique topical ones.

# A phrase shared by more than this many same-department peers is a "Research
# Areas" navigation block (DQ-1), not personal research — drop it.
_SHARED_PHRASE_NAV_THRESHOLD = 3

# Page-furniture / non-topical labels that show up in scraped research-area text.
_RESEARCH_AREA_NAV_NOISE = re.compile(
    r"\bnews\b|research area|book|monograph|selected article|articles? in|\bjournal|"
    r"conference proceeding|linkedin|website|\bgroup\b|laborator|\blab\b|"
    r"master of|bachelor|\bphd\b|post-?doc|doctoral|usmle|step 1|review method|curriculum|teaching|"
    r"biography|publication|award|honor|wiki|original edition|focuses on|"
    r"in particular|crowd-?sourc|\bcontri|\bestab|^education|education$|"
    r"our research|spec lab|click here|\bcv\b|\bsee\b|emphasis|"
    # directory "Programs / Resources / Facilities / Centers" nav blocks that a
    # profile without a labelled research section leaks into the scraped areas
    # (e.g. "Student Resources", "Career Services", "Blackwell Summer Scholars
    # Program", "Research Facilities"). Targeted so real areas survive — no bare
    # "program" (keeps "program analysis/synthesis") or "resources" (keeps
    # "water resources").
    r"\bfacilities\b|\bscholars?\b|student resources|career services|"
    r"student research experience|interdisciplinary research|research cent|"
    r"research programs?|related research|field research|colloqui|"
    # a publication list's publishers scraped as areas ("Springer, Plenum")
    r"\bspringer\b|\belsevier\b|\bwiley\b|\bplenum\b|academic press|university press|mit press|"
    r"twitter|facebook|instagram|youtube|bluesky|mastodon|\barticles?\b",
    re.IGNORECASE,
)
# "CS 591", "ECE 220" — a dept code + number. Exempt "ieee" so an IEEE
# standard/protocol research area ("IEEE 802.11", "IEEE 754") isn't mistaken
# for a course listing (IEEE is a standards body, never a course department).
_COURSE_CODE_RE = re.compile(r"\b(?!ieee\b)[A-Za-z]{2,4}\s?\d{3}\b", re.IGNORECASE)
# Phrases opening with a conjunction/preposition/pronoun are sentence fragments,
# not topics (e.g. "and freight applications", "including best practices").
_LEADING_NONTOPICAL_RE = re.compile(
    r"^(?:and|or|including|with|the|our|some|in|of|for|to|a|an|my|we|is|are|"
    r"that|this|by|emphasis|from|through|using|via|towards?|based on|"
    r"how|what|why|where|when|which|who|supporting|focusing)\b",
    re.IGNORECASE,
)
_RESEARCH_FUNCTION_WORDS = frozenset({
    "the", "of", "and", "to", "for", "with", "in", "on", "a", "an", "my", "i",
    "we", "is", "are", "through", "at", "that", "this", "by", "including",
})
_GENERIC_SINGLE_WORDS = frozenset({
    "education", "learning", "teaching", "solution", "solutions", "design",
    "analysis", "modeling", "modelling", "research", "science", "methods",
    "applications", "systems", "theory", "technology", "development",
    "management", "computation", "function", "structure", "government", "governments",
    "background", "planning",
    # standalone nav words that are real research terms only in a multi-word
    # phrase ("water resources"); reject them only when they stand alone.
    "resources", "resource", "people", "overview", "directory", "news", "events",
})


# Page furniture / directory nav / job titles that scrape as topic-shaped phrases
# but are never a research area (surfaced by the re-enrich validation: "edit your
# profile", "courses taught", "people", "faculty", "resources", "undergraduate
# research", job titles, university/institute names, section headers, …).
_PAGE_FURNITURE_RE = re.compile(
    r"edit your profile|courses?\s+taught|"
    r"\b(?:professor|lecturer|instructor|provost|dean|director)\b|"
    r"\b(?:people|faculty|staff|administration|colloqui\w*|committees?|"
    r"ambassadors?|majors|alumni|directory|overview)\b|"
    r"(?:under)?graduate\s+students?|undergraduate\s+research|"
    r"research\s+(?:labs?|centers?|equipment|topics?|interests?|areas?|staff|highlights?|description)|"
    r"about the department|department\s+(?:affairs|news|calendar)|campus affiliation|"
    r"programs?\s+and\s+courses|student services|business office|human resources|"
    r"faculty\s*&?\s*staff|\buniversit\w+\b|\binstitute\b|disease research interests|"
    r"\bconferences?\b|\bcalendar\b|external\s+links?|\bmathscinet\b|upcoming\b|"
    r"\blectures?\b|\badjuncts?\b|\baffiliates?\b|\bseminars?\b|\bworkshops?\b|"
    r"symposi\w*|introduction to\b|"
    r"\bcollege\b|\bpolytechnic\b|\bacademy\b|universidad\w*|"
    r"\b(?:virginia|georgia|texas|michigan|louisiana)\s+tech\b|\bcaltech\b",
    re.IGNORECASE,
)

# Scraped CV / education-history residue (degree lines, award/date stamps) that
# scrapes as a topic-shaped phrase but is never a research area. _COURSE_CODE_RE
# covers course listings; these cover the bio/CV section.
_CV_DEGREE_RE = re.compile(
    r"\b[bms]\.\s?(?:a|s|d|sc|m)\b|\bph\.?\s?d\b|\bphd\b|\bsc\.?d\b|\bd\.?phil\b",
    re.IGNORECASE,
)
_CV_DATE_RE = re.compile(
    r"\(\s*(?:19|20)\d{2}|"
    r"\b(?:january|february|march|april|may|june|july|august|september|october|"
    r"november|december)\s+\d{4}\b|"
    r"^\S+\s+(?:19|20)\d{2}$",
    re.IGNORECASE,
)

# Mid-word cuts left by the scraped-text length cap (e.g. "columbia uni",
# "traffic fl", "communication conc") — a denylist so real trailing acronyms
# (mri, ism, ii, erp, ai, ml) are never mistaken for truncations.
_TRUNCATION_STUBS = frozenset({
    "uni", "univ", "universi", "cam", "conc", "int", "fl", "pr", "introductio",
})

# Editorial / leadership service titles ("associate editor", "editorial board",
# company "co-founder", "board member") scrape from a faculty bio's service
# section as topic-shaped phrases but are never a research area. Matches the
# "<role> editor" form and the composite "<journal> ...: associate editor".
# "editing" (gene/genome/video) is intentionally not matched — it is not "editor".
_SERVICE_ROLE_RE = re.compile(
    r"\b(?:associate|senior|managing|guest|handling|deputy|area|founding|section|chief|co)\s+editor\b|"
    r"\beditor[\s-]*in[\s-]*chief\b|"
    r"\beditorial\s+board\b|"
    r"\bco-?founder\b|"
    r"\bboard member\b",
    re.IGNORECASE,
)

# Faculty-directory contact-block residue: a personal email, an office phone, or
# an office room/building address scraped as a "research keyword" by a per-dept
# template that grabbed the contact panel (the UIUC Physics directory leaked all
# three). Never a research area. The room rule requires a leading 2-4-digit room
# number AND a building-type word, so dimensional areas ("2d materials",
# "3d printing") and lab-method areas ("laboratory automation") are never caught.
_CONTACT_INFO_RE = re.compile(
    r"[^\s@]+@[^\s@]+\.[a-z]{2,}"                       # email: asample@illinois.edu
    r"|\(?\d{3}\)?[\s.\-]?\d{3}[\s.\-]?\d{4}"           # phone: (217) 333-4363
    r"|^\d{2,4}[a-z]?\s+.*\b(?:laborator(?:y|ies)|hall|building|annex)\b",  # 237b loomis laboratory
    re.IGNORECASE,
)

# Journal / publication-venue names and editorial-service lines that an
# enrichment pass sometimes scraped as a "research area" ("ieee transactions on
# image processing", "acta astronautica", "science advances", "reviewer for
# 'physical review letters'"). A venue is where the work appears, not the topic —
# and it surfaces verbatim in the card title. Deliberately specific (real
# journal grammar) so it never touches topical keywords: word-tested against the
# full corpus, it flags 10 venue keywords and 0 research areas.
_JOURNAL_VENUE_RE = re.compile(
    # IEEE only as a publication venue ("IEEE Transactions/Access/Spectrum/…"),
    # NOT bare "ieee" — that ate protocol/standard research areas like
    # "IEEE 802.11 wireless networks" and "IEEE standards".
    r"\bieee\s+(?:transactions|access|journal|spectrum|proceedings|communications|magazine|letters)\b"
    r"|\btransactions on\b"
    r"|\bacta\s+\w+"
    r"|\barxiv\b"
    r"|\bscience advances\b"
    r"|\breviewer for\b"
    r"|\b(?:physical review|physics|chemistry|automation|applied physics)\s+letters\b"
    r"|\bnature[\s\-](?:communications|human|methods|physics|materials|genetics|medicine|reviews|biotechnology)",
    re.IGNORECASE,
)


def _is_junk_keyword(k: str) -> bool:
    """True for a keyword that is page furniture, a course listing, a
    dangling/truncated fragment, or a sentence fragment — none of which are
    research areas."""
    kl = k.lower().strip()
    if is_research_clause_fragment(kl):
        return True
    if _PAGE_FURNITURE_RE.search(kl):
        return True
    if _SERVICE_ROLE_RE.search(kl):
        return True
    if _CONTACT_INFO_RE.search(kl):  # email / office phone / room-address residue
        return True
    if "?" in kl:  # scraped research-question heading ("how does a tissue sense damage?")
        return True
    if _COURSE_CODE_RE.search(kl):  # scraped course listings ("cs 591 sn - ...")
        return True
    if re.search(r"&[a-z]{2,}", kl):  # HTML-entity residue ("agents &amp", "se&nbsp")
        return True
    if re.search(r"\b(?:journal|proceedings)\b", kl):  # publication venue, not a topic
        return True
    if _JOURNAL_VENUE_RE.search(kl):  # a journal name / editorial-service line, not a topic
        return True
    if re.match(r"^(?:and|or|but|to)\b", kl):  # tail of a comma/sentence-split clause
        return True
    if "\t" in kl:  # scraped CV-table residue (degree<TAB>field<TAB>school<TAB>year)
        return True
    if _CV_DEGREE_RE.search(kl) or re.match(r"^(?:ba|bs|ma)\b", kl):  # degree/CV line
        return True
    if _CV_DATE_RE.search(kl):  # award year, month-year, or bare "<token> <year>"
        return True
    words = kl.split()
    if words and (words[-1] in _RESEARCH_FUNCTION_WORDS or words[-1] in _TRUNCATION_STUBS):
        return True
    if re.match(r"^(?:i|we|working|using|derived|assembling)\b", kl):
        return True
    if re.search(r"\b(?:has|have|had|done|exactly)\b", kl):
        return True
    return False


def _split_research_phrases(text: str) -> list[str]:
    # comma / newline / semicolon, plus a spaced slash ("programming languages /
    # formal methods / software engineering") — an in-word slash ("airport/highway")
    # is left intact so it is never fragmented.
    return [p.strip() for p in re.split(r"[,\n;]|\s+/\s+", text) if p.strip()]


def _clean_research_phrase(phrase: str) -> str | None:
    """Normalize one scraped phrase into a clean topical keyword, or None when it
    is navigation furniture, a sentence fragment, a course code, or too generic."""
    p = re.sub(r"\s*\([^)]*\)", "", phrase).strip().strip(".;:,").strip()
    if "(" in p or ")" in p or _COURSE_CODE_RE.search(p):
        return None
    if " - " in p or re.search(r"\d{4,}", p):  # a breadcrumb, an article number
        return None
    if not re.match(r"^[A-Za-z][A-Za-z0-9 &/\-]+$", p):
        return None
    words = p.split()
    if not (1 <= len(words) <= 5) or not (4 <= len(p) <= 46):
        return None
    if _RESEARCH_AREA_NAV_NOISE.search(p) or _LEADING_NONTOPICAL_RE.match(p):
        return None
    if _is_junk_keyword(p):
        return None
    if sum(1 for w in words if w.lower() in _RESEARCH_FUNCTION_WORDS) >= 2:
        return None
    if len(words) == 1 and (p.lower() in _GENERIC_SINGLE_WORDS or len(p) < 6):
        return None
    return p.lower()


# What a profile's sidebar leaves in research_areas_raw once the nav block is
# gone: the unit's own name, the person's title, a co-author's surname, a
# dangling adjective. Names are recognised from the school's own roster — every
# token of a one- or two-word phrase is a token of some UIUC faculty pi_name
# (other schools' rosters carry junk names like "J Example Motor Neuroscience").
_ORG_NAME_RE = re.compile(
    r"^(?:department|school|college|institute|center|centre|division|office|university) of\b"
    r"|\buniver\w*|\b(?:building|hall)$"
)
_JOB_TITLE_RE = re.compile(
    r"\b(?:professor|scientist|lecturer|director|chair|fellow|dean|head|instructor"
    r"|coordinator|advisor|lead|emerit[ua]s?)$"
)


def _is_sidebar_residue(phrase: str, faculty_name_tokens: set[str]) -> bool:
    words = phrase.split()
    if _ORG_NAME_RE.match(phrase) or _ORG_NAME_RE.search(phrase) or _JOB_TITLE_RE.search(phrase):
        return True
    # "RM Espinosa-Marzal, X Zhang": initials dropped, surnames split on the hyphen
    surnames = [t for t in re.split(r"\W+", phrase) if len(t) >= 3]
    if len(words) <= 2 and surnames and all(t in faculty_name_tokens for t in surnames):
        return True
    if _KEYWORD_FRAGMENT_PREFIX_RE.match(phrase):
        return True
    return len(words) == 1 and phrase.endswith(("able", "ous", "al", "ive", "ic"))


def _derive_keywords_from_raw(opps: list[dict]) -> int:
    """Enrich broad-field-only faculty with real keywords parsed from their stored
    research_areas_raw text (DQ-2). Mutates ``opps`` in place; returns the count
    of records enriched. Skips dept-shared (nav-block) phrases to avoid
    re-introducing DQ-1 pollution, and self-name tokens to avoid collaborator
    surnames leaking in as topics."""
    fac = [o for o in opps if o.get("source") == "uiuc_faculty"]
    faculty_name_tokens = {
        t for o in fac for t in re.split(r"\W+", (o.get("pi_name") or "").lower())
        if len(t) >= 3
    }
    # Another unit's umbrella ("mechanical engineering" on a Communication page)
    # is the honest broad field of that unit, never a stated area of this person.
    umbrellas = {_dept_broad_field(o.get("department", "")) for o in fac} | {
        re.sub(r"^(?:the\s+)?(?:department|school|college)\s+of\s+", "",
               o.get("department", ""), flags=re.IGNORECASE).replace(" & ", " and ").lower()
        for o in fac
    }

    dept_phrase_counts: dict[str, Counter] = defaultdict(Counter)
    for o in fac:
        raw_text = (o.get("metadata") or {}).get("research_areas_raw") or ""
        for p in _split_research_phrases(raw_text):
            dept_phrase_counts[o.get("department", "")][p.lower()] += 1

    enriched = 0
    for o in fac:
        broad = _dept_broad_field(o.get("department", ""))
        kws = [k.lower() for k in (o.get("keywords") or [])]

        raw_text = (o.get("metadata") or {}).get("research_areas_raw") or ""
        if not raw_text.strip():
            continue
        parts = _split_research_phrases(raw_text)
        if len(raw_text) >= 250 and parts:
            # The old 300-char cap cut the last phrase mid-word ("x-ray crystall")
            # and the boundary-aware trim that replaced it kept the cut fragment.
            parts = parts[:-1]

        name_tokens = {t.lower() for t in re.split(r"\W+", o.get("pi_name") or "") if t}
        counts = dept_phrase_counts[o.get("department", "")]
        derived: list[str] = []
        for p in parts:
            if counts[p.lower()] > _SHARED_PHRASE_NAV_THRESHOLD:
                continue
            cleaned = _clean_research_phrase(p)
            if not cleaned or cleaned == broad or cleaned in derived:
                continue
            if cleaned in name_tokens:  # a collaborator/self surname, not a topic
                continue
            if cleaned in umbrellas or _is_sidebar_residue(cleaned, faculty_name_tokens):
                continue
            derived.append(cleaned)
            if len(derived) >= 4:
                break
        # The stated areas the row lacked go in front; everything it already
        # carried stays (a bank substring like "security" is weaker than the
        # stated list but not wrong), minus the broad field once anything
        # specific exists. Eight is the cap and the room comes out of the new
        # phrases, never out of what the row had.
        carried = [k for k in (o.get("keywords") or []) if k.lower() != broad]
        fresh = [k for k in derived if k not in kws][:max(0, 8 - len(carried))]
        if fresh:
            o["keywords"] = fresh + carried
            enriched += 1
    return enriched


# Non-topical lead-ins that prefix a genuine topic inside a scraped phrase
# ("such as speech", "particularly using liquid lithium"). The topic after the
# lead-in is real, so strip the lead-in rather than drop the whole keyword.
_KEYWORD_FRAGMENT_PREFIX_RE = re.compile(
    r"^(?:such as|particularly using|particularly|especially|including|namely|e\.g\.?)"
    r"\s+(?:the\s+)?",
    re.IGNORECASE,
)


def _is_faculty_record(opp: dict) -> bool:
    """Any school's faculty record (uiuc_faculty, uw_faculty, ucb_*_faculty, …) —
    every faculty collector emits source_type='faculty_research'. The junk-keyword
    and shared-inbox patterns are school-agnostic, so the hygiene passes below
    gate on this instead of source == 'uiuc_faculty'."""
    return opp.get("source_type") == "faculty_research"


def _strip_furniture_keywords(opps: list[dict]) -> int:
    """Drop junk faculty keywords corpus-wide (every school's faculty) — page
    furniture ('undergraduate research', 'tondeur lectures', job titles),
    dangling/truncated fragments ('molecular mechanisms of', 'columbia uni'), and
    sentence fragments — via _is_junk_keyword, restoring the broad field if a
    record is left empty. Genuine areas like 'water resources' or 'machine
    teaching' are preserved. Returns count changed."""
    changed = 0
    for o in opps:
        if not _is_faculty_record(o):
            continue
        kws = o.get("keywords") or []
        kept = [k for k in kws if not _is_junk_keyword(k)]
        if kept != kws:
            if not kept:
                broad = _dept_broad_field(o.get("department", ""))
                kept = [broad] if broad else []
            o["keywords"] = kept
            changed += 1
    return changed


def _split_compound_keywords(opps: list[dict]) -> int:
    """Atomize comma/semicolon-joined faculty keywords (a single scraped string
    like "compilers, architecture, and parallel computing") into clean individual
    areas via _clean_research_phrase. A keyword carrying internal commas fragments
    the rebuilt title parenthetical — which the DQ guard comma-splits — into tokens
    that are no longer verbatim members of the keyword set. Mutates in place;
    returns the count changed. Already-atomic keywords are left untouched."""
    changed = 0
    for o in opps:
        if o.get("source") != "uiuc_faculty":
            continue
        kws = o.get("keywords") or []
        new: list[str] = []
        for k in kws:
            if "," in k or ";" in k or " / " in k:
                for part in _split_research_phrases(k):
                    cleaned = _clean_research_phrase(part)
                    if cleaned and cleaned not in new:
                        new.append(cleaned)
            elif k not in new:
                new.append(k)
        if new != kws:
            if not new:
                broad = _dept_broad_field(o.get("department", ""))
                new = [broad] if broad else []
            o["keywords"] = new
            changed += 1
    return changed


def _strip_fragment_keywords(opps: list[dict]) -> int:
    """Strip non-topical lead-ins from faculty keywords so 'such as speech' becomes
    'speech' and 'particularly using liquid lithium' becomes 'liquid lithium'.
    Mutates ``opps`` in place; returns the count of keywords rewritten."""
    changed = 0
    for o in opps:
        if o.get("source") != "uiuc_faculty":
            continue
        kws = o.get("keywords") or []
        new: list[str] = []
        for k in kws:
            stripped = _KEYWORD_FRAGMENT_PREFIX_RE.sub("", k).strip()
            if stripped and stripped != k:
                changed += 1
                k = stripped
            if k.lower() not in {x.lower() for x in new}:
                new.append(k)
        if new != kws:
            o["keywords"] = new
    return changed


# DQ-4: a professor with a joint appointment appears in two department
# directories, each giving a DIFFERENT profile URL — so the URL+name dedup above
# never collapses them and the same person surfaces twice (and could be cold-
# emailed twice). They do, however, share one contact_email. Keying on
# (email, first_token, last_token) collapses the joint appointments. The FIRST
# name must match too: a shared department/admin email (e.g. "nslack@illinois.edu"
# attached to a dozen ECE professors) must never merge distinct people who happen
# to share a surname — only true name-variants of one person (one professor in
# CS & BioE; Pamela / Pamela P. Exampleton) collapse.
def _faculty_email_key(opp: dict) -> tuple[str, str, str] | None:
    if opp.get("source") != "uiuc_faculty":
        return None
    email = (opp.get("contact_email") or "").strip().lower()
    name = (opp.get("pi_name") or "").strip()
    if not email or not name:
        return None
    tokens = [t for t in name.replace(",", " ").split() if t]
    while tokens and tokens[-1].lower().strip(".") in _NAME_SUFFIXES:
        tokens.pop()
    if len(tokens) < 2:
        return None
    return (email, tokens[0].lower().strip("."), tokens[-1].lower())


def _dedup_faculty_by_email(opps: list[dict], dropped: dict | None = None) -> list[dict]:
    """Collapse same-professor faculty rows that share a contact_email + last
    name across departments (different profile URLs), keeping the richer record
    at its original position, never a row archived as a duplicate beside a live
    one. Rows without a safe email key pass through. ``dropped``, when given,
    records each row dropped for ``faculty_graph.settle_dropped_rows``."""
    live = _keys_with_a_live_row(opps, _faculty_email_key)
    best_idx: dict[tuple[str, str, str], int] = {}
    for i, opp in enumerate(opps):
        key = _faculty_email_key(opp)
        if key is None or (key in live and _archived_duplicate(opp)):
            continue
        if key not in best_idx or _faculty_is_richer(opp, opps[best_idx[key]]):
            best_idx[key] = i
    for i, opp in enumerate(opps):
        key = _faculty_email_key(opp)
        if key is not None and best_idx[key] != i:
            _carry_newest_liveness(opps[best_idx[key]], opp)
            if dropped is not None:
                dropped[id(opp)] = (opp, opps[best_idx[key]], opp.get("school"))
    return [
        opp
        for i, opp in enumerate(opps)
        if (key := _faculty_email_key(opp)) is None or best_idx[key] == i
    ]


# An email attached to this many *distinct* professors is a department/advising
# inbox scraped in place of a personal address, not one person's contact (e.g.
# one advising address on 123 profs, nslack@illinois.edu on 116). Counting
# distinct names — not rows — keeps a real professor's joint-appointment rows
# (one name, one shared personal email) from being mistaken for an admin inbox.
_SHARED_ADMIN_EMAIL_THRESHOLD = 3


def _null_shared_admin_emails(opps: list[dict]) -> int:
    """Null contact_email when it is shared by many distinct professors — a
    scraped department/advising inbox, not a personal address. A 'Dear Professor
    X' cold email sent to a shared coordinator inbox misfires; an empty recipient
    (the modal then disables send) is safer than a confidently wrong one. Covers
    every school's faculty (emails are domain-unique, so cross-school counting
    never conflates). Only rows shown as live count, and only they are nulled:
    a row kept inactive so a saved id still resolves keeps its address and its
    own spelling of the name, which would otherwise count as another professor.
    Mutates ``opps`` in place; returns the count nulled."""
    live = [opp for opp in opps
            if _is_faculty_record(opp) and (opp.get("metadata") or {}).get("is_active") is not False]
    names_by_email: dict[str, set[str]] = defaultdict(set)
    for opp in live:
        email = (opp.get("contact_email") or "").strip().lower()
        if email:
            names_by_email[email].add((opp.get("pi_name") or "").strip().lower())

    shared = {
        email for email, names in names_by_email.items()
        if len(names) >= _SHARED_ADMIN_EMAIL_THRESHOLD
    }
    nulled = 0
    for opp in live:
        if (opp.get("contact_email") or "").strip().lower() in shared:
            clear_contact_claim(opp)
            nulled += 1
    return nulled


# The unit-mailbox predicate is shared with the serve-time reveal bar
# (backend.lib.contact_visibility) via src.evidence so the collector nulling
# pass and the reveal gate cannot drift (W12). Distinct from
# _null_shared_admin_emails, which is frequency-based — these are
# single-record unit inboxes it never sees.
_UNIT_MAILBOX_LOCALPARTS = UNIT_MAILBOX_LOCALPARTS
_dept_name_stems = dept_name_stems


def _null_unit_inbox_emails(opps: list[dict]) -> int:
    """Null contact_email when its local-part is a department/unit/role mailbox
    rather than a personal address. The match is exact (local-part in the generic
    set or equal to a department-name word), never a substring, so a personal
    username is never clipped. Covers every school's faculty. Mutates ``opps``
    in place; returns the count nulled."""
    nulled = 0
    for opp in opps:
        if not _is_faculty_record(opp):
            continue
        email = opp.get("contact_email") or ""
        if "@" not in email:
            continue
        local = re.sub(r"[^a-z]", "", email.split("@")[0].lower())
        if not local:
            continue
        if (is_known_unit_mailbox(email) or local in _UNIT_MAILBOX_LOCALPARTS
                or local in _dept_name_stems(opp.get("department", ""))):
            clear_contact_claim(opp)
            nulled += 1
    return nulled


# Faculty whose directory listing scraped a DIFFERENT person's email — the
# local-part is recognizably another individual's surname/given name, not a
# vowel-stripped/initials/vanity form of THIS professor's (verified 2026-06-27
# by a two-pass LLM name↔local-part check; only the unambiguous "clearly someone
# else" cases are listed, never an initials/vanity/goes-by address). A
# "Dear Prof. X" cold email to it reaches the wrong person, so null it on every
# merge — a re-scrape would otherwise re-introduce the wrong address. Keyed by
# the stable faculty id (md5 of dept+short-name), so it survives re-scrapes.
_WRONG_PERSON_EMAIL_IDS: frozenset[str] = frozenset({
    "faculty-linguistics-fe67198e",   # ← tschopp2@
    "faculty-linguistics-9676e2bd",   # ← willia67@
    "faculty-fshn-0d0e4ecc",          # ← burkhalt@
    "faculty-ib-d6462bdc",            # ← vanlaarh@
    "faculty-ansc-e70a3671",          # ← salbert2@
    "faculty-communication-06a2e092", # ← lgrill@
    "faculty-fshn-7ea288d3",          # ← monaco@
})


def _null_wrong_person_emails(opps: list[dict]) -> int:
    """Null contact_email for faculty whose listing scraped a different person's
    address (curated _WRONG_PERSON_EMAIL_IDS). Mutates in place; returns count."""
    nulled = 0
    for opp in opps:
        if (opp.get("source") == "uiuc_faculty"
                and opp.get("id") in _WRONG_PERSON_EMAIL_IDS
                and opp.get("contact_email")):
            clear_contact_claim(opp)
            nulled += 1
    return nulled


def _title_dept_short(opp: dict) -> str:
    """The short department label embedded in a faculty title
    ("Ada Lovelace — CS (areas)") → "CS". Empty when absent."""
    title = opp.get("title") or ""
    m = re.search(r" — (.+)$", title)
    if not m:
        return ""
    return m.group(1).split(" (", 1)[0].strip()


def _faculty_specific_keywords(opp: dict) -> list[str]:
    """Cleaned keywords minus the department broad field and generic single
    words — the genuinely topical areas safe to show in a title/description."""
    broad = _dept_broad_field(opp.get("department", "")).lower()
    out: list[str] = []
    for k in opp.get("keywords") or []:
        kl = (k or "").strip().lower()
        if not kl or kl == broad or kl in _GENERIC_SINGLE_WORDS:
            continue
        out.append(k.strip())
    return list(dict.fromkeys(out))


def _rebuild_faculty_title_and_desc(opps: list[dict]) -> int:
    """Rebuild uiuc_faculty title + description from the final cleaned keywords,
    dropping the scraped department 'Research Areas' nav-menu the earlier keyword
    cleaning left frozen in those fields (D1/D2). A title like "CS (bioinformatics,
    artificial intelligence, parallel computing)" on a professor whose cleaned
    keywords are just ["computer science"] is a false-precise label, and the menu
    also leaked verbatim into description_clean (and from there into match
    reasons). Name only genuine specific areas, else just the department. Mutates
    in place; returns the count of records changed."""
    changed = 0
    for o in opps:
        if o.get("source") != "uiuc_faculty":
            continue
        name = (o.get("pi_name") or "").strip()
        if not name:
            continue
        # Keywords we inferred (Illinois Experts concepts, M161) are not areas
        # the profile states, and this text says them as if it did.
        specific = [] if inferred_method(o, "keywords") else _faculty_specific_keywords(o)
        dept_short = _title_dept_short(o)
        summary = f" ({', '.join(specific[:3])})" if specific else ""
        new_title = (
            f"{name} — {dept_short}{summary}"
            if dept_short else f"{name}{summary}"
        )

        dept_name = o.get("department", "")
        parts = [
            f"Faculty research profile for {name} in the {dept_name} at UIUC."
            if dept_name else f"Faculty research profile for {name} at UIUC."
        ]
        if specific:
            parts.append(f"Research areas: {', '.join(specific)}.")
        parts.append(
            "Contact this faculty member to ask whether undergraduate research "
            "opportunities are currently available."
        )
        new_desc = " ".join(parts)

        if (o.get("title") != new_title
                or o.get("description_raw") != new_desc
                or o.get("description_clean") != new_desc[:1500]):
            changed += 1
        o["title"] = new_title
        o["description_raw"] = new_desc
        o["description_clean"] = new_desc[:1500]
        elig = o.get("eligibility")
        if isinstance(elig, dict) and "eligibility_text_raw" in elig:
            elig["eligibility_text_raw"] = new_desc[:500]
    return changed


# ── Re-enrichment: recover specific research keywords for broad-only faculty by
#    re-scraping each professor's individual profile page (hybrid heuristic→LLM) ──

_RESEARCH_SELECTORS = [
    "div.field--name-field-research-interests",
    "div.field--name-field-research-areas",
    "div.research-interests",
    "div.research-areas",
    "section.research",
    "#research",
    # Illinois DirectoryCore profiles (CLIMAS, ESEC and the other
    # /directory/profile/ sites): the person's own interests, then the areas
    # they picked from the site's list.
    "div.field-name-field-dircore-rinterests",
    "div.field-name-field-dircore-research-areas",
]


# Section titles that follow a faculty page's research text. The marker path
# below takes the eight lines after "Research Interests", and on Siebel School
# pages those lines run straight into the next sections. Text of the shape
# "Research Areas, Scientific Computing, Recent Courses Taught, CS 457 ROB
# (CS 457 Q2, CS 45" (a synthetic example: section titles around an area
# label, then a course list cut mid-token by the 300-character cap) was
# stored as a CS professor's research areas and rendered on their page under
# "Research areas:". Measured: 404 of 2,817 UIUC records carried a section
# title in the field and 759 ended mid-token.
_AREA_LABEL_HEADINGS = frozenset({
    "research areas", "research interests", "research focus", "research area",
    "research description", "research topics", "research statement",
    "primary research area", "primary research areas", "research", ":", "-",
})
_AREA_STOP_HEADINGS = (
    "recent courses taught", "courses taught", "teaching honors", "teaching",
    "education", "publications", "selected publications", "chapters in books",
    "awards", "honors", "biography", "bio", "office hours", "contact",
    "list of teachers ranked as excellent", "related news", "news", "in the news",
    "recent news", "media", "press",
    # site navigation that the broad selectors on other UIUC department pages
    # sweep up after the research text: 134 raws carried "Faculty", 126
    # "Resources", 112 "People", 93 "Edit Your Profile"
    "faculty", "resources", "people", "staff", "administration & staff",
    "graduate students", "edit your profile", "selected articles in journals",
    "additional campus affiliations", "books authored or co-authored",
    "books authored", "affiliations", "courses", "service", "grants",
    # The rest of a Grainger profile's publication list, as the stored pages
    # carried it on 2026-11-02: what followed these headings was co-authors,
    # titles and venues, shown as the professor's research areas, and the
    # co-authors became keywords (M163).
    "articles in conference proceedings", "books edited or co-edited",
    "monographs", "journal editorships", "patents",
)


def _trim_research_areas(text: str, cap: int = 300, strip_conjunctions: bool = True) -> str:
    """The research text alone, whole items only, never longer than ``cap``.

    Section titles are page chrome, not areas: a bare "Research Areas" item is
    dropped and everything from a courses/teaching/education/publications
    title onward is cut. The cap then lands on an item boundary — a 300th
    character inside "CS 412" left "CS 41" on the page.

    ``strip_conjunctions=False`` leaves an item its own leading "and": what
    _primary_research_area stores, since one area can hold commas ("Atomic,
    Molecular, and Optical Physics"). Titles are dropped and cut the same.
    """
    items = [i.strip() for i in (text or "").split(",")]
    kept: list[str] = []
    for item in items:
        # "signal processing, and acoustics" splits into "and acoustics": the
        # Oxford comma is the source page's, not a research area of its own.
        # 31 raws each carried "and acoustics" and "and remote sensing".
        bare = re.sub(r"^(?:and|or|&)\s+", "", item, flags=re.IGNORECASE).strip()
        if strip_conjunctions:
            item = bare
        low = bare.lower()
        if not bare or low in _AREA_LABEL_HEADINGS:
            continue
        if low in _AREA_STOP_HEADINGS or any(
            low.startswith(h + " ") or low.startswith(h + ":") or low.startswith(h + " (")
            for h in _AREA_STOP_HEADINGS
        ):
            break
        kept.append(item)
    out = ", ".join(kept)
    if len(out) <= cap:
        return out
    cut = out.rfind(", ", 0, cap)
    if cut <= 0:
        cut = out.rfind(" ", 0, cap)
    return out[:cut].rstrip(" ,") if cut > 0 else out[:cap]


def _links_elsewhere(string) -> bool:
    a = string.find_parent("a")
    href = (a.get("href") or "").strip() if a else ""
    return bool(href) and not re.match(r"#[\w-]", href)


def _research_areas_from_soup(soup) -> str:
    """Comma-separated research-area text from a labelled section or a 'Research
    Interests/Areas/Focus' text marker. Returns '' when none is present. (Prose
    bios are handled separately by _bio_text_from_soup, for the LLM path.)"""
    for sel in _RESEARCH_SELECTORS:
        el = soup.select_one(sel)
        if el:
            txt = el.get_text(separator=", ", strip=True)
            if len(txt) > 20:
                return _trim_research_areas(txt)
    strings = list(soup.strings)
    page_text = "\n".join(strings)
    # A marker inside a link to another page is a menu entry, not a section
    # title: the DirectoryCore site header links "Research Areas", and the
    # lines after it are the rest of the menu ("Research Equipment,
    # Undergraduate Research"), which was stored as the research areas of 37
    # CLIMAS and ESEC rows. A heading's own anchor (<a name>) or an accordion's
    # in-page link (#id) is still a title. The search runs on a copy with those
    # link texts blanked, so offsets still match.
    marker_text = "\n".join(" " * len(s) if _links_elsewhere(s) else s for s in strings)
    for marker in ("Research Interests", "Research Areas", "Research Focus"):
        idx = marker_text.find(marker)
        if idx != -1:
            lines = _lines_after(page_text, idx + len(marker))
            if lines:
                return _trim_research_areas(", ".join(lines))
    return ""


def _primary_research_area(soup, cap: int = 200) -> str:
    """The items of the element right after a profile's first 'Primary Research
    Area' <h2>, as the page writes them, joined by ', '.

    A Physics profile names the person's area there, in its role block. Only
    that list: the block goes on with the title, email and office, which a
    marker read would take too. _trim_research_areas is not applied, since it
    rewrites an item that holds commas ("Area One, Area Two, and Area Three"
    loses its "and"); an item that would pass ``cap`` (the description's) is
    dropped with the rest, never cut. A run of whitespace inside an item is
    read as one space, as a browser shows it. A list whose items hold items
    of their own yields nothing: read whole, an item would be stored together
    with its sub-items, a phrase the page never writes, and each sub-item
    again."""
    heading = next((h for h in soup.find_all("h2") if h.get_text(strip=True) == "Primary Research Area"), None)
    block = heading.find_next_sibling() if heading else None
    items = block.find_all("li") if block else []
    if any(li.find("li") is not None for li in items):
        return ""
    kept: list[str] = []
    for li in items:
        item = " ".join(li.get_text(" ", strip=True).split())
        if not item:
            continue
        if len(", ".join([*kept, item])) > cap:
            break
        kept.append(item)
    return ", ".join(kept)


def _lines_after(page_text: str, end: int) -> list[str]:
    """The lines the marker read takes after a marker: the first eight non-empty
    ones in the next 400 characters. _site_menu_areas reads a menu this same
    way, so a menu stored by the old read matches it entry for entry."""
    return [ln.strip() for ln in page_text[end:end + 400].split("\n") if ln.strip()][:8]


def _site_menu_areas(soup) -> list[str]:
    """What the site's own menu lists after each of its research links, read the
    way _research_areas_from_soup reads the lines after a marker. Before that
    read skipped link text it stored these entries as the areas of people whose
    profile states none: Economics' "Once Research Secured, Research Workshops,
    Undergraduate Research" on 54 rows, the Siebel School's whole "Research
    Areas" menu on 71, and the same in ten more units."""
    strings = list(soup.strings)
    page_text = "\n".join(strings)
    found: list[str] = []
    start = 0
    for s in strings:
        if _links_elsewhere(s):
            for marker in ("Research Interests", "Research Areas", "Research Focus"):
                at = s.find(marker)
                if at != -1:
                    end = start + at + len(marker)
                    areas = _trim_research_areas(", ".join(_lines_after(page_text, end)))
                    if areas and areas not in found:
                        found.append(areas)
        start += len(s) + 1
    return found


def _bio_text_from_soup(soup) -> str:
    """Longest substantial bio paragraph (prose) for the LLM to mine when no
    labelled research section exists. Returns '' when nothing usable."""
    main = soup.select_one("main") or soup
    paras = [p.get_text(" ", strip=True) for p in main.select("p")]
    paras = [p for p in paras if len(p) > 80]
    return max(paras, key=len)[:1200] if paras else ""


def _keywords_from_research_areas(areas: str, broad: str, pi_name: str) -> list[str]:
    """Heuristic keywords from comma-separated research-area text — same per-record
    cleaning as _derive_keywords_from_raw (drops nav noise, the broad field, and
    self-name tokens)."""
    name_tokens = {t.lower() for t in re.split(r"\W+", pi_name or "") if t}
    out: list[str] = []
    for p in _split_research_phrases(areas):
        c = _clean_research_phrase(p)
        if not c or c == broad or c in out or c in name_tokens:
            continue
        out.append(c)
        if len(out) >= 5:
            break
    return out


# Phrases the model emits when a profile has NO genuine personal research text —
# fragments of the dictionary definition of "research", administrative duties, or
# a bare department/field umbrella. They pass the token-grounding gate (the words
# ARE on the page) but carry zero matching signal, so deny them outright.
_LLM_GENERIC_NOISE = frozenset({
    "research", "research interests", "research areas", "research focus",
    "research enterprise", "systematic investigation", "materials and sources",
    "new conclusions", "establish facts", "new knowledge", "body of knowledge",
    "scholarship", "teaching", "student success", "student success initiatives",
    "human potential", "mathematics", "accounting",
})


def _llm_research_keywords(research_text: str, page_text: str) -> list[str]:
    """Ask the configured LLM (Gemini via backend.lib.llm) for research-area
    keywords, then keep ONLY those whose content tokens all appear in the page
    text — an anti-fabrication gate so the model can never invent areas. A
    generic-noise denylist drops grounded-but-empty phrases (course titles,
    admin duties, dictionary-of-"research" fragments). Returns [] when no
    provider is configured, the call fails, or nothing genuine survives — the
    model is told to abstain (output nothing) when the text has no real personal
    research, so "" → broad is the correct outcome for thin/admin/course pages."""
    if not research_text.strip():
        return []
    try:
        from backend.lib.llm import chat_completion
    except ImportError:
        return []
    system = (
        "You extract a single professor's OWN research areas from their faculty "
        "profile text, for a tool that matches students to professors by research "
        "topic. Output ONLY a comma-separated list of 2-6 short noun phrases (2-5 "
        "words each) naming that professor's genuine research or scholarly topics, "
        "drawn solely from the text.\n"
        "STRICT EXCLUSIONS — never output any of these:\n"
        "- course titles or subjects the person teaches\n"
        "- titles of theses or dissertations by students they advise\n"
        "- administrative or leadership duties (e.g. 'student success', 'research enterprise')\n"
        "- generic descriptions of what research/scholarship is (e.g. 'systematic investigation')\n"
        "- the department's name, or a list of the whole department's subfields rather than this person's own work\n"
        "- degrees, job titles, awards, committees, or people's names\n"
        "If the text does not actually describe THIS person's own research, output nothing at all."
    )
    out = chat_completion(
        [{"role": "system", "content": system},
         {"role": "user", "content": research_text[:1500]}],
        max_tokens=120, temperature=0.0,
    )
    if not out:
        return []
    ground = page_text.lower()
    kws: list[str] = []
    for raw in re.split(r"[,\n;]", out):
        c = _clean_research_phrase(raw)
        if not c or c in kws or c in _LLM_GENERIC_NOISE or "student success" in c:
            continue
        tokens = [t for t in re.split(r"\W+", c) if len(t) > 2 and t not in _RESEARCH_FUNCTION_WORDS]
        if tokens and all(t in ground for t in tokens):
            kws.append(c)
        if len(kws) >= 6:
            break
    return kws


def _reenrich_broad_only_faculty(
    opps: list[dict],
    *,
    sample: int | None = None,
    depts: list[str] | None = None,
    use_llm: bool = True,
    dry_run: bool = False,
) -> tuple[int, int, list[tuple]]:
    """Re-scrape broad-only faculty profile pages and recover specific research
    keywords (heuristic first, LLM fallback when it yields < 2). Mutates ``opps``
    in place unless ``dry_run``. Returns (enriched, attempted, change_samples)
    where change_samples is a list of (pi_name, dept, before_kws, after_kws, areas)."""
    targets = []
    for o in opps:
        if o.get("source") != "uiuc_faculty":
            continue
        dept = o.get("department", "")
        if depts and dept not in depts:
            continue
        if _is_section_label(o.get("pi_name") or ""):
            continue  # non-person record (purged separately) — never enrich it
        broad = _dept_broad_field(dept)
        kws = [k.lower() for k in (o.get("keywords") or [])]
        if kws not in ([], [broad] if broad else ["__never__"]):
            continue
        targets.append(o)
    if sample is not None:
        # Stratify across departments (round-robin) so a validation sample spans
        # depts rather than clustering in whichever dept sorts first.
        buckets: dict[str, list] = defaultdict(list)
        for o in targets:
            buckets[o.get("department", "")].append(o)
        pools = [iter(v) for v in buckets.values()]
        ordered: list[dict] = []
        progressed = True
        while len(ordered) < sample and progressed:
            progressed = False
            for it in pools:
                nxt = next(it, None)
                if nxt is not None:
                    ordered.append(nxt)
                    progressed = True
                    if len(ordered) >= sample:
                        break
        targets = ordered

    enriched = 0
    changes: list[tuple] = []
    for o in targets:
        url = o.get("url") or o.get("source_url")
        if not url:
            continue
        soup = _fetch_soup(url)
        time.sleep(DELAY)
        if not soup:
            continue
        broad = _dept_broad_field(o.get("department", ""))
        areas = _research_areas_from_soup(soup)
        kws = _keywords_from_research_areas(areas, broad, o.get("pi_name", ""))
        if len(kws) < 2 and use_llm:
            source = areas or _bio_text_from_soup(soup)
            llm_kws = _llm_research_keywords(source, soup.get_text(" "))
            if len(llm_kws) > len(kws):
                kws = llm_kws
                if not areas:
                    areas = ", ".join(llm_kws)
        # The LLM path doesn't know the dept broad field; drop it here so a
        # generic "economics"/"physics" never lands as a "specific" keyword.
        kws = [k for k in kws if k and k != broad]
        if not kws:
            continue
        enriched += 1
        if dry_run:
            changes.append((o.get("pi_name"), o.get("department"),
                            list(o.get("keywords") or []), kws, (areas or "")[:120]))
        else:
            o["keywords"] = kws
            if areas:
                o.setdefault("metadata", {})["research_areas_raw"] = _trim_research_areas(areas)
    return enriched, len(targets), changes


def _run_faculty_dq(opps: list[dict]) -> None:
    """Canonical faculty data-quality cleaning sequence, shared by
    merge_into_processed and the --reenrich CLI so the two paths can never drift.
    The routine merge previously skipped furniture-stripping and keyword
    atomization, letting every fresh scrape re-introduce the course-listing /
    compound-keyword / shared-inbox pollution the one-off migration had scrubbed.
    Operates in place; logs each step that changes anything."""
    nulled = _null_shared_admin_emails(opps)
    if nulled:
        logger.info(f"Nulled {nulled} faculty contact email(s) that were shared department/admin inboxes")
    unit_nulled = _null_unit_inbox_emails(opps)
    if unit_nulled:
        logger.info(f"Nulled {unit_nulled} faculty contact email(s) that were department/unit mailboxes")
    wrong_person = _null_wrong_person_emails(opps)
    if wrong_person:
        logger.info(f"Nulled {wrong_person} faculty contact email(s) that belonged to a different person")
    demoted = _demote_shared_keyword_pollution(opps)
    if demoted:
        logger.info(f"Demoted {demoted} faculty record(s) with shared department-block keywords to the broad field")
    enriched = _derive_keywords_from_raw(opps)
    if enriched:
        logger.info(f"Enriched {enriched} faculty record(s) with keywords derived from research_areas_raw")
    split = _split_compound_keywords(opps)
    if split:
        logger.info(f"Atomized comma-joined compound keywords in {split} faculty record(s)")
    furniture = _strip_furniture_keywords(opps)
    if furniture:
        logger.info(f"Stripped page-furniture/course-code/truncated keyword(s) from {furniture} faculty record(s)")
    stripped_frags = _strip_fragment_keywords(opps)
    if stripped_frags:
        logger.info(f"Stripped non-topical lead-in from {stripped_frags} faculty keyword(s)")
    decredentialed = _strip_pi_name_credentials(opps)
    if decredentialed:
        logger.info(f"Stripped academic-credential suffix from {decredentialed} faculty pi_name(s)")
    retitled = _rebuild_faculty_title_and_desc(opps)
    if retitled:
        logger.info(f"Rebuilt {retitled} faculty title/description(s) from cleaned keywords (dropped nav-menu pollution)")


def merge_into_processed(new_opps: list[dict], filepath: str = None,
                         published_ids: frozenset[str] = frozenset(),
                         today: date | None = None,
                         archived: dict[str, dict] | None = None) -> tuple[int, int]:
    """Merge new faculty opportunities into the processed data file.

    A row the dedups drop whose id is in ``published_ids`` (the corpus before
    the run merged anything) is kept inactive naming the row kept, as the
    same-person collapse keeps one (``faculty_graph.settle_dropped_rows``, with
    ``today`` and the run-start ``archived`` stamps); only a row this run minted
    is deleted."""
    filepath = filepath or str(PROCESSED_DIR / "opportunities.json")

    existing = []
    if Path(filepath).exists():
        with open(filepath, encoding="utf-8") as f:
            existing = json.load(f)

    from src.normalizers.reviewed_faculty_profiles import (
        apply_reviewed_faculty_profile,
        carry_forward_reviewed_appointment,
    )

    index = {opp["id"]: opp for opp in existing}
    # Each unit's site menu (read off its list page this run) comes out of its
    # stored rows before anything is carried from them; this run's own reads
    # are left as read.
    menus: dict[str, list[str]] = defaultdict(list)
    for opp in new_opps:
        for run in (opp.get("metadata") or {}).pop(_SITE_MENU_AREAS, None) or []:
            unit = opp["id"].rsplit("-", 1)[0]
            if run not in menus[unit]:
                menus[unit].append(run)
    for opp in existing:
        _drop_site_menu_areas(opp, menus.get(opp["id"].rsplit("-", 1)[0]))
        # Corrections still apply when the roster was empty or its links unusable.
        if opp.get("source") == "uiuc_faculty" and opp.get("department") == "College of Law":
            apply_reviewed_faculty_profile(opp, today=today)
    added, updated = 0, 0
    # The day each stored row was first retired as emeritus, kept below when
    # it is still retired after the dedups (its own card or one folded into it).
    emeritus_since: dict[str, str] = {}
    # A person listed this run with a current role stays listed through every
    # dedup below, whichever of their cards it keeps and in whatever order the
    # departments were read; an emeritus card alone does not retire them. A
    # program's card (a DEPARTMENTS unit with "program": True, e.g. Neuroscience)
    # is no such listing: the person's own department page decides.
    listed_current = {opp["id"]: _current_role(opp) for opp in new_opps
                      if (opp.get("metadata") or {}).get("is_active") is not False
                      and opp.get("department") not in _PROGRAM_DEPT_NAMES}
    read_this_run: set[str] = set()

    for opp in new_opps:
        law = opp.get("source") == "uiuc_faculty" and opp.get("department") == "College of Law"
        assistants = (opp.get("metadata") or {}).pop(_LAW_ASSISTANT_EMAILS, ())
        if (opp["id"] in read_this_run
                and (opp.get("metadata") or {}).get("deactivation_reason") == EMERITUS_REASON
                and (index[opp["id"]].get("metadata") or {}).get("is_active") is not False):
            # The page lists the person again under an emeritus heading: the row
            # stays the card with their current role, its title and section,
            # with whatever richer research the other card holds.
            _carry_forward_enrichment(opp, index[opp["id"]])
            continue
        again = opp["id"] in read_this_run
        read_this_run.add(opp["id"])
        if opp["id"] in index:
            cur = index[opp["id"]]
            earlier = cur.get("metadata") or {}
            if (again and not opp["metadata"].get("faculty_title") and earlier.get("is_active") is not False
                    and earlier.get("faculty_title") and not _title_is_emeritus(earlier["faculty_title"])):
                # The page lists the person again on a card that states no title
                # (a research-area section): the title their other card states stays.
                opp["metadata"]["faculty_title"] = earlier["faculty_title"]
            opp["metadata"]["first_seen_at"] = cur.get(
                "metadata", {}
            ).get("first_seen_at", opp["metadata"]["first_seen_at"])
            prior = cur.get("metadata") or {}
            if (opp["metadata"].get("deactivation_reason") == IN_MEMORIAM_REASON
                    and prior.get("deactivation_reason") == IN_MEMORIAM_REASON
                    and prior.get("deactivated_at")):
                opp["metadata"]["deactivated_at"] = prior["deactivated_at"]
            if prior.get("deactivation_reason") == EMERITUS_REASON and prior.get("deactivated_at"):
                # The stored row comes first; a page listing the person twice
                # brings this run's card again.
                emeritus_since.setdefault(opp["id"], prior["deactivated_at"])
            # Don't let a broad/empty re-scrape clobber committed OpenAlex/LLM
            # enrichment on the same stable id.
            # A name-based ID is not proof that a different profile owns the old email.
            if law and cur.get("url") != opp.get("url"):
                cur = {**cur, "contact_email": None}
            _carry_forward_enrichment(cur, opp)
            if law:
                carry_forward_reviewed_appointment(cur, opp)
            updated += 1
        else:
            added += 1
        if law:
            if (opp.get("contact_email") or "").strip().casefold() in assistants:
                clear_contact_claim(opp)
            apply_reviewed_faculty_profile(opp, today=today)
        index[opp["id"]] = opp

    all_opps = list(index.values())
    for opp_id, role in listed_current.items():
        index[opp_id].setdefault("metadata", {})[_LISTED_CURRENT] = role

    all_opps, dropped_nonperson = _drop_nonperson_faculty(all_opps)
    if dropped_nonperson:
        logger.info(f"Dropped {dropped_nonperson} non-person faculty record(s) (section/award/program headings)")

    rows = all_opps
    dropped: dict[int, tuple[dict, dict, str]] = {}
    before = len(all_opps)
    all_opps = _dedup_faculty_records(all_opps, dropped)
    removed = before - len(all_opps)
    if removed:
        logger.info(f"Dropped {removed} duplicate faculty record(s) sharing a profile URL")

    before_email = len(all_opps)
    all_opps = _dedup_faculty_by_email(all_opps, dropped)
    removed_email = before_email - len(all_opps)
    if removed_email:
        logger.info(f"Dropped {removed_email} cross-department duplicate faculty record(s) sharing a contact email")

    _run_faculty_dq(all_opps)
    # A published duplicate stays in the file, so it is cleaned too, but apart:
    # it is still marked live here, and beside the live rows its spelling would
    # count as another professor on their address.
    _run_faculty_dq([o for o in rows if id(o) in dropped and o.get("id") in published_ids])
    all_opps, dropped_decred = _dedup_decredentialed_faculty(all_opps, dropped)
    if dropped_decred:
        logger.info(f"Dropped {dropped_decred} faculty record(s) duplicated under one name after credential stripping")
    for opp in all_opps:
        md = opp.get("metadata") or {}
        current = md.pop(_LISTED_CURRENT, None)
        if current and md.get("deactivation_reason") == EMERITUS_REASON:
            _lift_emeritus(md)
        # Listed, here or by its own card in a dedup: never shown only as emeritus.
        _show_current_role(opp, current)
        if md.get("deactivation_reason") == EMERITUS_REASON and opp["id"] in emeritus_since:
            md["deactivated_at"] = min(md.get("deactivated_at") or "9999", emeritus_since[opp["id"]])
    for opp in new_opps:
        (opp.get("metadata") or {}).pop(_LISTED_CURRENT, None)
    remove, deleted, newly_archived = settle_dropped_rows(dropped, published_ids, today, archived)
    if dropped:
        logger.info(f"Faculty dedups: {sum(deleted.values())} duplicate(s) deleted, "
                    f"{sum(newly_archived.values())} published duplicate(s) newly archived")
    all_opps = [o for o in rows if id(o) not in remove]
    for opp in all_opps:
        # The mark is this run's; an archived duplicate must not carry it into a later merge.
        (opp.get("metadata") or {}).pop(_LISTED_CURRENT, None)

    atomic_write_json(filepath, all_opps)

    return added, updated


def deactivate_unlisted_emeritus(all_opps: list[dict], read_departments: Iterable[str],
                                 today: date | None = None) -> dict:
    """Retire, in place, active UIUC faculty rows whose stored title is all
    emeritus or retired (``_title_is_emeritus``) and names no active lab, when
    this run read a roster of the row's own department and no roster has
    listed the row for more than PROFILE_GONE_AFTER_DAYS.

    normalize_faculty applies that rule to a card it reads. A person whose
    card left every roster is not read again, so a title stored before the
    rule existed was never judged by it. A row listed within the window is
    the merge's: it read the card, and knows whether another department lists
    the person with a current role. A retired row keeps its id and address,
    and the merge decides again when a roster lists the person.
    """
    today = today or date.today()
    read = set(read_departments)
    retired = []
    for opp in all_opps:
        meta = opp.get("metadata") or {}
        if (opp.get("source") != "uiuc_faculty" or meta.get("is_active") is False
                or opp.get("department") not in read):
            continue
        seen = _observed_at(opp)
        if (seen is None or (today - seen.date()).days <= PROFILE_GONE_AFTER_DAYS
                or not _title_is_emeritus(meta.get("faculty_title")) or _listed_with_active_lab(meta)):
            continue
        meta.update(is_active=False, deactivated_at=today.isoformat(), deactivation_reason=EMERITUS_REASON)
        retired.append(opp["id"])
    return {"deactivated": len(retired), "deactivated_ids": retired}


PROFILE_GONE_REASON = "profile_page_gone"
PROFILE_GONE_AFTER_DAYS = 14
# The most profile pages one run asks for, and the longest it keeps asking. The
# 367 active rows no roster had read since 2026-10-26 take about three minutes.
PROFILE_PROBE_CAP = 400
PROFILE_PROBE_SECONDS = 300


# Grainger's directory answers 200 for a person it does not have, with the page
# a made-up address gets: no name in the <h1>, and none before the unit in the
# <title> (" | Materials Science & Engineering | Illinois"). Not an HTTP status.
# Animal Sciences serves the same page for people it still lists, so the page
# alone proves nothing (_confirmed_nameless).
NAMELESS_PROFILE = -1
NAMELESS_CONFIRM_SECONDS = 180
_NAMELESS_TITLE_RE = re.compile(r"<title>\s*\|[^<|]+\|\s*Illinois\s*</title>")
_TITLE_RE = re.compile(r"<title>([^<]*)</title>")
_H1_RE = re.compile(r"<h1\b[^>]*>((?:(?!<h1\b).)*?)</h1>", re.DOTALL | re.IGNORECASE)


def _is_nameless_profile(page: str) -> bool:
    if not _NAMELESS_TITLE_RE.search(page):
        return False
    headings = _H1_RE.findall(page)
    return bool(headings) and not any(h.strip() for h in headings)


def profile_page_answer(url: str) -> tuple[int, str, str]:
    """The status a GET of ``url`` ends on, redirects followed, the address
    that gave it, and the page's title and heading, asked for as the collector
    asks for a page. A 200 that names nobody is NAMELESS_PROFILE."""
    resp = requests.get(url, headers=HEADERS, timeout=10)
    if resp.status_code != 200:
        return resp.status_code, resp.url, ""
    page = resp.text
    if _is_nameless_profile(page):
        return NAMELESS_PROFILE, resp.url, ""
    return 200, resp.url, " ".join([*_TITLE_RE.findall(page)[:1], *_H1_RE.findall(page)])


def _confirmed_nameless(host: str, rows: list[dict], active: list[dict], carried: Counter,
                        ask, pause, out_of_time) -> list[dict]:
    """Those of ``rows`` (all on ``host``) whose page still names nobody once
    the host is seen to name one of the three people a roster listed most
    recently: three, because the latest may have left since. Each page is asked
    for again after that, so an outage that ends meanwhile retires nobody."""
    listed = sorted(((seen, opp["id"], opp["source_url"], page, opp.get("pi_name") or "") for opp in active
                     if (page := canonical_profile_evidence_url(opp.get("source_url"))) is not None
                     and page[0] == host and carried[page] == 1
                     and (seen := _observed_at(opp)) is not None
                     and not robots_disallowed(opp["source_url"])), reverse=True)

    def answer(url: str) -> tuple:
        pause()
        try:
            return ask(url)
        except Exception:  # noqa: BLE001
            return None, url, ""

    def named(url: str, page: tuple, name: str) -> bool:
        status, answered, shown = answer(url)
        surname = re.findall(r"\w+", name.casefold())[-1:]
        return (status == 200 and canonical_profile_evidence_url(answered) == page
                and bool(surname) and surname[0] in re.findall(r"\w+", shown.casefold()))

    if not any(named(url, page, name) for _, _, url, page, name in listed[:3] if not out_of_time()):
        return []
    return [opp for opp in rows if not out_of_time() and answer(opp["source_url"])[0] == NAMELESS_PROFILE]


def deactivate_gone_profiles(all_opps: list[dict], today: date | None = None, ask=None,
                             clock=time.monotonic, sleep=time.sleep,
                             unread_departments: Iterable[str] = ()) -> dict:
    """Retire, in place, active UIUC faculty rows no roster has listed for more
    than PROFILE_GONE_AFTER_DAYS whose own profile page answers 404 or 410, or
    answers without naming anyone (NAMELESS_PROFILE).

    Absence alone retires no UIUC row (refresh_all holds uiuc_faculty out of
    deactivate_stale_faculty), so a row whose page was taken down stayed listed.
    Each such row's page is asked for once, oldest sighting first, DELAY apart
    per host, for at most PROFILE_PROBE_CAP rows and PROFILE_PROBE_SECONDS a
    run; with more rows than the cap, the run starts at a different one each
    day. Anything but a 404 or 410 from the page itself keeps the row, counted
    in ``kept`` under its reason: another status, a failed request, a redirect
    to another address, a URL that is no one person's page (none, or one
    another row carries, whatever its source or state), a row the run did not
    get to. A row of one of ``unread_departments``, those whose list page read
    empty in this run, is kept without its page being asked for: a list nobody
    could read says nothing about who is on it. A nameless page counts only
    when ``_confirmed_nameless`` finds the same host still naming someone a
    roster listed recently, within NAMELESS_CONFIRM_SECONDS. A retired row keeps its id,
    and the merge puts it back live when a roster lists it again.
    """
    ask = ask or profile_page_answer
    today = today or date.today()
    active = [opp for opp in all_opps if opp.get("source") == "uiuc_faculty"
              and (opp.get("metadata") or {}).get("is_active") is not False]
    carried = Counter(canonical_profile_evidence_url(opp.get("source_url")) for opp in all_opps)
    stale = sorted(((seen, opp["id"], opp) for opp in active if (seen := _observed_at(opp)) is not None
                    and (today - seen.date()).days > PROFILE_GONE_AFTER_DAYS), key=lambda row: row[:2])
    unread = set(unread_departments)
    kept: Counter = Counter()
    own_page: list[tuple[dict, tuple]] = []
    for _, _, opp in stale:
        page = canonical_profile_evidence_url(opp.get("source_url"))
        if opp.get("department") in unread:
            kept["department_unread"] += 1
        elif page is None or carried[page] > 1:
            kept["no_profile_url"] += 1
        elif robots_disallowed(opp.get("source_url")):
            # Not asked for, so nothing says the page is gone.
            kept["robots_disallowed"] += 1
        else:
            own_page.append((opp, page))
    if len(own_page) > PROFILE_PROBE_CAP:
        # Rows that can never be retired (a page that still answers, a host
        # that refuses the request) stay unlisted and are asked about again on
        # every run. Always asked first, they would fill the cap in time and
        # no later row would be asked about at all.
        start = int(hashlib.sha256(today.isoformat().encode()).hexdigest(), 16) % len(own_page)
        own_page = own_page[start:] + own_page[:start]
        kept["over_probe_cap"] = len(own_page) - PROFILE_PROBE_CAP
    queues: dict[str, list[tuple[dict, tuple]]] = {}
    for opp, page in own_page[:PROFILE_PROBE_CAP]:
        queues.setdefault(page[0], []).append((opp, page))
    queued = min(len(own_page), PROFILE_PROBE_CAP)
    started = clock()
    ready: dict[str, float] = {}
    probed = 0
    gone: list[dict] = []
    nameless: dict[str, list[dict]] = {}
    while queues:
        if clock() - started >= PROFILE_PROBE_SECONDS:
            kept["out_of_time"] += queued - probed
            break
        # The host whose turn comes first; one not yet asked can be asked now.
        host = min(queues, key=lambda name: ready.get(name, started))
        wait = ready.get(host, started) - clock()
        if wait > 0:
            sleep(wait)
        opp, page = queues[host].pop(0)
        if not queues[host]:
            del queues[host]
        probed += 1
        try:
            status, answered, _ = ask(opp["source_url"])
        except Exception as exc:  # noqa: BLE001
            # Outside the collector's error handling: a failed request proves nothing.
            kept["certificate_error" if isinstance(exc, requests.exceptions.SSLError)
                 else "timeout" if isinstance(exc, requests.exceptions.Timeout)
                 else "connection_error" if isinstance(exc, requests.exceptions.ConnectionError)
                 else "request_failed"] += 1
        else:
            if canonical_profile_evidence_url(answered) != page:
                kept["redirected"] += 1
            elif status in (404, 410):
                gone.append(opp)
            elif status == NAMELESS_PROFILE:
                nameless.setdefault(host, []).append(opp)
            else:
                kept[f"http_{status}"] += 1
        ready[host] = clock() + DELAY
    confirming = clock()
    for host, rows in nameless.items():
        confirmed = _confirmed_nameless(host, rows, active, carried, ask, lambda: sleep(DELAY),
                                        lambda: clock() - confirming >= NAMELESS_CONFIRM_SECONDS)
        gone.extend(confirmed)
        if len(confirmed) < len(rows):
            kept["nameless_unconfirmed"] += len(rows) - len(confirmed)
    for opp in gone:
        opp["metadata"].update(is_active=False, deactivated_at=today.isoformat(),
                               deactivation_reason=PROFILE_GONE_REASON)
    return {"candidates": len(stale), "probed": probed, "deactivated": len(gone),
            "deactivated_ids": [opp["id"] for opp in gone], "kept": dict(sorted(kept.items()))}


if __name__ == "__main__":
    import argparse

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    parser = argparse.ArgumentParser(description="UIUC Faculty Research Collector")
    parser.add_argument("--save", action="store_true",
                        help="Merge into processed/opportunities.json")
    parser.add_argument("--dept", type=str, default=None,
                        help=f"Single department: {', '.join(DEPARTMENTS.keys())}")
    parser.add_argument("--no-enrich", action="store_true",
                        help="Skip profile page enrichment (faster but less data)")
    parser.add_argument("--list-depts", action="store_true",
                        help="List available departments and exit")
    parser.add_argument("--reenrich", action="store_true",
                        help="Re-scrape broad-only faculty profile pages to recover specific keywords")
    parser.add_argument("--sample", type=int, default=None,
                        help="With --reenrich: cap to the first N broad-only faculty (validation)")
    parser.add_argument("--no-llm", action="store_true",
                        help="With --reenrich: heuristic extraction only, skip the Gemini fallback")
    parser.add_argument("--dry-run", action="store_true",
                        help="With --reenrich: report recovered keywords without writing")
    args = parser.parse_args()

    if args.list_depts:
        print("\nAvailable departments:")
        for key, cfg in DEPARTMENTS.items():
            print(f"  {key:12s} — {cfg['name']}")
            print(f"  {'':12s}   {cfg['url']}")
        exit(0)

    if args.reenrich:
        from collections import Counter as _Counter
        path = str(PROCESSED_DIR / "opportunities.json")
        with open(path, encoding="utf-8") as f:
            corpus = json.load(f)
        dept_filter = None
        if args.dept:
            cfg = DEPARTMENTS.get(args.dept)
            dept_filter = [cfg["name"]] if cfg else [args.dept]
        enriched, attempted, changes = _reenrich_broad_only_faculty(
            corpus, sample=args.sample, depts=dept_filter,
            use_llm=not args.no_llm, dry_run=args.dry_run,
        )
        if args.dry_run:
            print(f"\nDry run: recovered keywords for {enriched}/{attempted} broad-only faculty")
            print("\nPer-department recovered:")
            for dept, n in _Counter(c[1] for c in changes).most_common():
                print(f"  {n:4d}  {dept}")
            print("\nSamples (before -> after):")
            for pi, dept, before, after, areas in changes[:30]:
                print(f"  {pi} [{dept}]: {before} -> {after}")
                print(f"      areas: {areas}")
        else:
            corpus, dropped = _drop_nonperson_faculty(corpus)
            _run_faculty_dq(corpus)
            corpus, dropped_decred = _dedup_decredentialed_faculty(corpus)
            if dropped_decred:
                logger.info(f"Removed {dropped_decred} faculty record(s) duplicated under one name after credential stripping")
            atomic_write_json(path, corpus)
            print(f"\nRe-enriched {enriched}/{attempted} broad-only faculty; "
                  f"purged {dropped} non-person record(s); wrote {path}")
        exit(0)

    depts = [args.dept] if args.dept else None
    opps = fetch_and_normalize(departments=depts, enrich=not args.no_enrich)

    print(f"\nFetched {len(opps)} faculty research opportunities")

    for o in opps[:8]:
        email_str = o.get("contact_email") or "no email"
        print(f"\n  {o['title'][:70]}")
        print(f"    PI: {o.get('pi_name', '')} ({email_str})")
        print(f"    Dept: {o['department']}")
        print(f"    Keywords: {', '.join(o.get('keywords', []))}")
        print(f"    Skills: {', '.join(o['eligibility']['skills_required'])}")

    if args.save:
        added, updated = merge_into_processed(opps)
        print(f"\nSaved: {added} new, {updated} updated")
    else:
        print("\n(Use --save to merge into processed/opportunities.json)")
