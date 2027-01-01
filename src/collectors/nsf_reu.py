import hashlib
import json
import logging
import re
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path

import requests

from src.normalizers import host_program_terms
from src.program_windows import apply_program_window

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"

NSF_API = "https://api.nsf.gov/services/v1/awards.json"
FIELDS = (
    "id,title,piFirstName,piLastName,piEmail,"
    "abstractText,startDate,expDate,"
    "awardeeName,awardeeCity,awardeeStateCode,"
    "fundProgramName,program,dirAbbr,divAbbr"
)
PAGE_SIZE = 100
# NSF lists awards newest first and orders one day's awards afresh on every
# request, so a pass over the pages can repeat one award and miss another.
READ_PASSES = 4

# The directorate or division that pays for a Site names its field; the others
# (international programs, education, social sciences) pay for many fields.
_DIVISION_MAJORS = {
    "BIO": ["Biology"],
    "CISE": ["CS"],
    "ENG": ["Engineering"],
    "GEO": ["Earth Sciences", "Geology"],
    "AST": ["Astronomy", "Physics"],
    "CHE": ["Chemistry"],
    "MMS": ["Mathematics"],
    "MRS": ["Materials Science"],
    "PHY": ["Physics"],
}
# The fields a Site works in beside it, by words its title says once or its
# abstract more than once: an abstract also mentions social events, course
# materials and networking, and one such word gave a physics Site Sociology,
# Materials Science and CS.
_FIELD_WORDS = [(re.compile(words, re.IGNORECASE), majors) for words, majors in (
    (r"computer science|cyber-?\s?(?:secur|physical)|software|machine learning|artificial intelligence"
     r"|data science", ["CS"]),
    (r"data science|statistic", ["STAT"]),
    (r"robot", ["CS", "ECE", "Mechanical Engineering"]),
    (r"electrical engineering|electronic|semiconductor|photonic|circuits|wireless|power grid", ["ECE"]),
    (r"physics|\bquantum", ["Physics"]),
    (r"chemistry|chemical", ["Chemistry"]),
    (r"chemical engineering|catalysis", ["Chemical Engineering"]),
    (r"biolog|microb|genom|\bspecies", ["Biology"]),
    (r"biomedical|bioengineering|biomechanic|tissue engineering|biomaterial", ["Bioengineering"]),
    (r"materials (?:science|research|engineering|chemistry)|nanomaterial|nanotechnology|nanoscale|polymer"
     r"|ceramic|metallurg",
     ["Materials Science"]),
    (r"mathematic", ["Mathematics"]),
    (r"environmental|water quality|water resources|pollut", ["Environmental Engineering"]),
    (r"astronom|astrophysic", ["Astronomy", "Physics"]),
    (r"neurosci|neurobiolog", ["Neuroscience"]),
    (r"psycholog|cognitive|cognition", ["Psychology"]),
    (r"sociolog|social scien", ["Sociology"]),
    (r"economics", ["Economics"]),
    (r"anthropolog|archaeolog", ["Anthropology"]),
    (r"linguist", ["Linguistics"]),
    (r"ecolog|ecosystem|forest|wildlife", ["Natural Resources", "Biology"]),
    (r"\bocean|geolog|geoscien|geophysic|earth science|paleon|seism", ["Earth Sciences", "Geology"]),
    (r"atmospher|meteorolog|climate", ["Atmospheric Sciences"]),
    (r"mechanical engineering|manufacturing|propulsion|aerospace", ["Mechanical Engineering"]),
    (r"civil engineering|structural engineering|transportation", ["Civil Engineering"]),
    (r"agricultur|crop|plant science", ["Crop Sciences"]),
)]
_MAX_MAJORS = 6


def _award_date(value: str) -> date | None:
    try:
        return datetime.strptime(value or "", "%m/%d/%Y").date()
    except ValueError:
        return None


def _upcoming_summer(today: date) -> int:
    """The summer students can still apply for; on June 1 it is the next one."""
    return today.year + (today.month >= 6)


def _next_funded_summer(start: date, end: date, today: date) -> int | None:
    """The next summer an award pays for, or None when its last one is over.

    An award runs for several years and a Site admits a new group every summer
    of it. One that starts after July pays for the following summer first.
    """
    year = max(_upcoming_summer(today), start.year + (start.month >= 8))
    return year if end >= date(year, 7, 31) else None


# The award record states no application date. Of the 87 REU programs in the
# corpus whose own page states one (2027-01-01), February 1 is the median and
# the commonest; a third close earlier and nine in ten by March 1. The record
# carries it as an estimate, and the site tells the student to check.
_TYPICAL_DEADLINE = "{year}-02-01"


# A skill must appear as a standalone token — not flanked by a letter or the
# tech punctuation +/# (rejects "Java" inside "JavaScript"). Single-letter
# languages (C, R) are excluded entirely: prose abstracts can't reliably
# signal them even boundary-matched, and substring matching once tagged 549
# records with skills_required=["C", "R"].
_SKILL_BOUNDARY = r"[A-Za-z+#]"


def _extract_skills_from_abstract(abstract: str) -> list[str]:
    known = [
        "Python", "Java", "C++", "MATLAB", "SQL",
        "PyTorch", "TensorFlow", "machine learning", "deep learning",
        "data analysis", "Linux", "Git", "Docker",
        "JavaScript", "React", "GIS",
    ]
    return [
        s for s in known
        if re.search(
            rf"(?<!{_SKILL_BOUNDARY}){re.escape(s)}(?!{_SKILL_BOUNDARY})",
            abstract,
            re.IGNORECASE,
        )
    ]


def _infer_majors(title: str, abstract: str, *divisions: str) -> list[str]:
    """The fields a Site works in, the one NSF pays for it under first."""
    weight = Counter({major: len(abstract) for division in divisions for major in _DIVISION_MAJORS.get(division, ())})
    for words, majors in _FIELD_WORDS:
        said = len(words.findall(abstract))
        if said > 1 or words.search(title):
            weight.update(dict.fromkeys(majors, said + 1))
    return sorted(major for major, _ in weight.most_common(_MAX_MAJORS)) or ["STEM"]


def _detect_international(abstract: str) -> str:
    lower = abstract.lower()
    if any(kw in lower for kw in [
        "international students welcome", "international students are eligible",
        "international students are encouraged", "open to international",
        "regardless of citizenship", "all students regardless",
    ]):
        return "yes"
    # NSF REU Site participation is limited to US citizens/nationals/permanent
    # residents by the REU solicitation itself (NSF 22-601 §V) — a program-
    # family policy, not a per-page observation; normalize_award stamps the
    # derivation and cites it in work_auth_notes.
    return "no"


KEYWORD_BANK = [
    "machine learning", "deep learning", "computer vision", "robotics",
    "natural language processing", "data science", "cybersecurity",
    "quantum", "nanotechnology", "materials science", "renewable energy",
    "neuroscience", "genomics", "bioinformatics", "ecology",
    "climate", "sustainability", "astrophysics", "chemistry",
    "signal processing", "embedded systems", "networks",
    "artificial intelligence", "internet of things", "blockchain",
    "autonomous", "biomedical", "drug discovery", "proteomics",
    "remote sensing", "geophysics", "hydrology", "marine biology",
    "organic chemistry", "polymer", "semiconductor", "photonics",
    "fluid dynamics", "thermodynamics", "structural engineering",
    "epidemiology", "public health", "cognitive science",
    "human-computer interaction", "software engineering",
    "parallel computing", "high performance computing",
    "graph theory", "optimization", "stochastic",
]


def _extract_keywords(title: str, abstract: str) -> list[str]:
    combined = (title + " " + abstract).lower()
    return [kw for kw in KEYWORD_BANK if kw in combined][:8]


# Abstracts say which of NSF's own priority areas an award is aligned with
# ("The training students will receive is aligned with NSF priorities in
# Artificial Intelligence and Biotechnology."). That names NSF's programme
# areas, not the site's research: on the 2026-11-16 corpus it was the only
# place the tagged topic stood on 22 rows, and it gave 11 of them CS or ECE as
# a major. So the topic and major scans leave out every abstract sentence that
# names NSF together with the word "priority" or "priorities" (M184).
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+")
_NSF_NAME = re.compile(r"\bNSF\b|National Science Foundation")
_PRIORITY_WORD = re.compile(r"\bpriorit(?:y|ies)\b", re.IGNORECASE)


def without_nsf_priority_sentences(text: str) -> str:
    return " ".join(
        sentence for sentence in _SENTENCE_BREAK.split(text)
        if not (_NSF_NAME.search(sentence) and _PRIORITY_WORD.search(sentence))
    )


def fetch_reu_awards(today: date) -> tuple[list[dict], bool]:
    """The awards NSF files as REU Sites that still pay for a summer to come,
    and whether that is all of them.

    Asked for the words "REU Site" alone, NSF answers with thousands of awards,
    and the 500 newest of them held 152 of the 431 running Sites (2027-01-01).
    """
    awards: dict[str, dict] = {}
    total = None
    try:
        for _ in range(READ_PASSES):
            offset = 0
            while total is None or offset < total:
                resp = requests.get(NSF_API, timeout=60, params={
                    "ProgRefCode": _REU_SITE_CODE, "expDateStart": f"07/31/{_upcoming_summer(today)}",
                    "printFields": FIELDS, "offset": offset, "rpp": PAGE_SIZE})
                resp.raise_for_status()
                page = resp.json()["response"]
                total = page["metadata"]["totalCount"]
                awards.update((award["id"], award) for award in page["award"])
                offset += PAGE_SIZE
            if len(awards) >= total:
                break
    except Exception as e:
        logger.error(f"NSF API error after {len(awards)} of {total} REU Site awards: {e}")
        return list(awards.values()), False
    logger.info(f"Read {len(awards)} of {total} awards NSF files as REU Sites")
    return list(awards.values()), len(awards) >= total


# NSF's own reference code, "REU SITE-Res Exp for Ugrd Site". Every Site has
# it, and so has a research center or grant that hosts students on the side.
_REU_SITE_CODE = "9250"
# The program element. Not necessary: directorates fund Sites under their own
# too (physics, astronomy, chemistry, EWFD). Sufficient only alone: NSF also
# lists it on research grants it pays a share of.
_REU_SITES_PROGRAM = "UNDERGRAD SITES"
_SITE_TITLE = re.compile(r"\bREU\b(?:\s*/\s*RET\b)?\)?[\s:–-]*Sites?\b", re.IGNORECASE)
_REU_TITLE = re.compile(r"\bREU\b|\bResearch Experiences? for Undergraduates\b", re.IGNORECASE)
_NOT_A_PROGRAM_TITLE = re.compile(r"^(?:conference|workshop|RET\s+Site)\b", re.IGNORECASE)
_TITLE_PREFIX = re.compile(
    r"^(?:(?:Collaborative Research|Research Infrastructure):\s*|DoD ASSURE-|NSF\s+)?"
    r"REU(?:\s*/\s*RET)?(?:[\s-]*Sites?)?(?:\s+Renewal)?\s*:\s*", re.IGNORECASE)


def _is_reu_site(award: dict) -> bool:
    """Only an award that is itself an REU Site.

    Most awards that mention a Site are not one: EPSCoR fellows, MCA, EAGER,
    conferences and workshops, CAREER awards with an REU supplement, RET Sites
    (teachers, not undergraduates), research centers. NSF titles nearly every
    genuine Site "REU Site: …" ("REU-Site:", "REU/RET Site:"). The rest carry
    the Sites program element alone, or say REU in the title and are filed
    under that element or under undergraduate education — those are the
    signals, and nothing else is one. The ``"reu:" in title`` clause this
    replaces was meant for the same thing and admitted anything NSF had
    prefixed "REU:", which is how a $20,000 conference grant — "Conference:
    Workshop on Breakthrough Research in Intracortical Dynamics…", award
    2624028 — shipped as a paid summer position with an Apply now button
    (production, 2026-08-31). Everything a match here implies — the stipend,
    the summer duration, the citizenship rule, the estimated deadline — is the
    REU Site solicitation's, so a record that is not a Site gets every one of
    them wrong.
    """
    title = award.get("title", "")
    element = award.get("fundProgramName", "").upper()
    if _NOT_A_PROGRAM_TITLE.search(title):
        return False
    if _SITE_TITLE.search(title):
        return True
    of_sites_program = _REU_SITES_PROGRAM in element
    if of_sites_program and "," not in element:
        return True
    return bool(_REU_TITLE.search(title)) and (
        of_sites_program or "UNDERGRADUATE EDUCATION" in award.get("program", "").upper())


def normalize_award(award: dict, today: date | None = None) -> dict:
    title = award.get("title", "").strip()
    pi_first = award.get("piFirstName", "")
    pi_last = award.get("piLastName", "")
    pi_name = f"{pi_first} {pi_last}".strip()
    pi_email = award.get("piEmail", "")
    abstract = award.get("abstractText", "")
    school = award.get("awardeeName", "")
    city = award.get("awardeeCity", "")
    state = award.get("awardeeStateCode", "")
    program = award.get("fundProgramName", "")
    start = award.get("startDate", "")
    end = award.get("expDate", "")
    nsf_id = award.get("id", "")

    location = f"{city}, {state}" if city and state else state or ""
    url = f"https://www.nsf.gov/awardsearch/showAward?AWD_ID={nsf_id}" if nsf_id else ""

    opp_id = f"nsf-reu-{nsf_id}" if nsf_id else f"nsf-reu-{hashlib.md5(title.encode()).hexdigest()[:8]}"
    now = datetime.now(UTC).replace(tzinfo=None).isoformat()

    skills = _extract_skills_from_abstract(abstract)
    topic_text = without_nsf_priority_sentences(abstract)
    majors = _infer_majors(title, topic_text, award.get("dirAbbr", ""), award.get("divAbbr", ""))
    intl = _detect_international(abstract)
    keywords = _extract_keywords(title, topic_text)

    clean_title = _TITLE_PREFIX.sub("", title).strip()

    begins, ends = _award_date(start), _award_date(end)
    summer = _next_funded_summer(begins, ends, today or date.today()) if begins and ends else None
    estimated_deadline = _TYPICAL_DEADLINE.format(year=summer) if summer else None

    record = {
        "id": opp_id,
        "source": "nsf_reu",
        "source_url": url,
        "source_type": "summer_program",
        "title": clean_title if clean_title.upper().startswith("REU") else f"REU: {clean_title}",
        "organization": school,
        "department": program,
        "lab_or_program": clean_title,
        "pi_name": pi_name or None,
        "contact_email": pi_email or None,
        "url": url,
        "location": location,
        "on_campus": True,
        "remote_option": "no",
        "opportunity_type": "summer_program",
        "paid": "yes",
        "compensation_details": "NSF-funded stipend (typically $6,000-$7,000 for 10 weeks)",
        "deadline": estimated_deadline,
        "deadline_is_estimate": bool(estimated_deadline),
        # The award's own dates are not the program's: not the day it was
        # posted, nor the day a summer's group begins.
        "posted_date": None,
        "start_date": None,
        "duration": "Summer (8-10 weeks)",
        "eligibility": {
            "preferred_year": ["freshman", "sophomore", "junior"],
            "min_gpa": None,
            "majors": majors,
            "skills_required": skills[:3],
            "skills_preferred": skills[3:],
            # True only from the REU-solicitation citizenship policy ("no");
            # otherwise explicit unknown, never an optimistic False (W11).
            "citizenship_required": True if intl == "no" else None,
            "international_friendly": intl,
            "work_auth_notes": (
                "NSF REU solicitation limits participation to US citizens, "
                "nationals, or permanent residents — verify on the program page."
                if intl == "no" else ""),
            "eligibility_text_raw": abstract[:500],
        },
        "application": {
            "contact_method": "online",
            "requires_resume": "yes",
            "requires_cover_letter": "unknown",
            "requires_transcript": "unknown",
            "requires_recommendation": "yes",
            "application_effort": "medium",
            "application_url": url,
        },
        "description_raw": abstract,
        "description_clean": abstract[:1500],
        "keywords": keywords,
        "metadata": {
            "confidence_score": 0.95,
            "last_verified": now,
            "first_seen_at": now,
            "last_seen_at": now,
            "is_active": True,
            "manually_reviewed": False,
            "notes": f"Auto-imported from NSF Awards API (Award #{nsf_id})",
            "nsf_award_id": nsf_id,
            "nsf_award_start_date": begins.isoformat() if begins else None,
            "nsf_end_date": end,
            # Stated-vs-derived at rest (truthfulness W11): these fields are
            # derived from the award record / the REU solicitation, not read
            # off a program page.
            "inferred_fields": {
                k: v for k, v in {
                    "deadline": "estimate:typical_reu_deadline" if estimated_deadline else None,
                    "eligibility.international_friendly":
                        "policy:nsf_reu_solicitation" if intl == "no" else None,
                    "eligibility.citizenship_required":
                        "policy:nsf_reu_solicitation" if intl == "no" else None,
                    "eligibility.majors": "rule:keyword_bank",
                    "paid": "policy:nsf_reu_solicitation",
                }.items() if v
            },
        },
    }
    apply_program_window(record)
    host_program_terms.apply_terms(record)
    return record


def _dedup_collaborative(opps: list[dict]) -> list[dict]:
    """One row per program. A collaborative Site is one award per university,
    and a renewal runs beside the award it follows. The award that ends last
    stands for the program, then the fullest abstract, then the lowest number:
    NSF's order changes between reads, and the row's id must not."""
    def standing(opp: dict) -> tuple:
        ends = _award_date(opp["metadata"]["nsf_end_date"]) or date.min
        return -ends.toordinal(), -len(opp["description_raw"]), opp["id"]

    programs: dict[str, dict] = {}
    for opp in opps:
        base = re.sub(r"^REU:\s*", "", opp["title"])
        base = re.sub(r"Collaborative Research:\s*", "", base)[:60].strip().lower()
        programs[base] = min(programs.get(base, opp), opp, key=standing)
    return list(programs.values())


def fetch_and_normalize_with_evidence(today: date | None = None) -> tuple[list[dict], dict]:
    """The running Sites, and whether NSF's list of them was read whole."""
    today = today or date.today()
    raw, complete = fetch_reu_awards(today)
    reu_only = [a for a in raw if _is_reu_site(a)]
    logger.info(f"Filtered to {len(reu_only)} REU Site awards (excluded supplements)")

    normalized = []
    for a in reu_only:
        try:
            row = normalize_award(a, today)
        except Exception as e:
            logger.error(f"Failed to normalize NSF award {a.get('id')}: {e}")
            complete = False
            continue
        if row["deadline"]:
            normalized.append(row)

    before = len(normalized)
    normalized = _dedup_collaborative(normalized)
    if before != len(normalized):
        logger.info(f"Deduped collaborative entries: {before} → {len(normalized)}")

    return normalized, {"awards_read": len(raw), "list_complete": complete}


def deactivate_unlisted(all_opps: list[dict], listed_ids: set[str], today: date | None = None) -> int:
    """Retire the stored Sites a complete read no longer lists: the award has
    paid for its last summer, or NSF ended it early."""
    count = 0
    for opp in all_opps:
        metadata = opp.get("metadata") or {}
        if opp.get("source") == "nsf_reu" and opp["id"] not in listed_ids and metadata.get("is_active") is not False:
            metadata.update(is_active=False, deactivated_at=(today or date.today()).isoformat(),
                            deactivation_reason="no_longer_listed")
            count += 1
    return count


def merge_into_processed(new_opps: list[dict], filepath: str = None) -> tuple[int, int]:
    filepath = filepath or str(PROCESSED_DIR / "opportunities.json")

    existing = []
    if Path(filepath).exists():
        with open(filepath, encoding="utf-8") as f:
            existing = json.load(f)

    index = {opp["id"]: opp for opp in existing}
    added, updated = 0, 0

    for opp in new_opps:
        if opp["id"] in index:
            opp["metadata"]["first_seen_at"] = index[opp["id"]].get("metadata", {}).get(
                "first_seen_at", opp["metadata"]["first_seen_at"]
            )
            index[opp["id"]] = opp
            updated += 1
        else:
            index[opp["id"]] = opp
            added += 1

    all_opps = list(index.values())
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(all_opps, f, indent=2, ensure_ascii=False, default=str)

    return added, updated


if __name__ == "__main__":
    import argparse

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    parser = argparse.ArgumentParser(description="NSF REU Site Collector")
    parser.add_argument("--save", action="store_true")
    args = parser.parse_args()

    opps, evidence = fetch_and_normalize_with_evidence()
    print(f"\nFetched {len(opps)} REU Site opportunities {evidence}")

    for o in opps[:5]:
        print(f"\n  {o['title'][:65]}")
        print(f"    PI: {o.get('pi_name','')} ({o.get('contact_email','')})")
        print(f"    School: {o['organization']}")
        print(f"    Majors: {', '.join(o['eligibility']['majors'])}")
        print(f"    Skills: {', '.join(o['eligibility']['skills_required'])}")
        print(f"    Intl: {o['eligibility']['international_friendly']}")

    if args.save:
        added, updated = merge_into_processed(opps)
        print(f"\nSaved: {added} new, {updated} updated")
    else:
        print("\n(Use --save to merge into processed/opportunities.json)")
