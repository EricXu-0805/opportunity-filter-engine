import hashlib
import json
import logging
import re
from collections import Counter
from collections.abc import Collection
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import urlsplit

import requests

from src.evidence import is_inferred
from src.normalizers import host_program_terms
from src.normalizers.deactivate_stale_faculty import DUPLICATE_REASON
from src.program_windows import apply_program_window

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"

NSF_API = "https://api.nsf.gov/services/v1/awards.json"
FIELDS = (
    "id,title,piFirstName,piLastName,piEmail,"
    "abstractText,startDate,expDate,"
    "awardeeName,awardeeCity,awardeeStateCode,perfCity,perfStateCode,"
    "fundProgramName,program,dirAbbr,divAbbr"
)
PAGE_SIZE = 100
# NSF lists awards newest first and orders one day's awards afresh on every
# request, so a pass over the pages can repeat one award and miss another.
READ_PASSES = 4

# The field of the directorate or division that pays for a Site. The others
# (education, social sciences, international programs) pay for many fields; so
# does GEO, and what its Sites on the sky work in is told apart below.
_DIVISION_MAJORS = {
    "BIO": ["Biology"],
    "CISE": ["CS"],
    "ENG": ["Engineering"],
    "GEO": ["Earth Sciences"],
    "AST": ["Astronomy", "Physics"],
    "CHE": ["Chemistry"],
    "MMS": ["Mathematics"],
    "MRS": ["Materials Science"],
    "PHY": ["Physics"],
}
# The fields a Site works in beside it, by words its title says or two
# sentences of its abstract do: an abstract also mentions social events,
# course materials and networking, and one such word gave a physics Site
# Sociology, Materials Science and CS.
_FIELD_WORDS = [(re.compile(words, re.IGNORECASE), majors) for words, majors in (
    (r"computer scien|high[- ]performance computing|quantum comput|cyber-?\s?(?:secur|physical)"
     r"|software (?:engineer|develop|depend|secur)|machine learning|deep learning|artificial intelligence"
     r"|data science", ["CS"]),
    (r"bioinformatic", ["CS"]),
    (r"data science|statistics\b|statistician", ["STAT"]),
    (r"electrical (?:(?:and|&) computer )?engineer|(?:micro|nano)electronic|electronic (?:device|circuit|design)"
     r"|semiconductor|photonic|integrated circuit|wireless|power grid", ["ECE"]),
    (r"physics|\bquantum (?:information|mechanics|material|device|optic|simulat|hardware|technolog|scien|and photonic)",
     ["Physics"]),
    (r"chemistry|(?<!geo)chemical (?!(?:and bio\w+ )?engineer)", ["Chemistry"]),
    (r"chemical (?:and bio\w+ )?engineer|catalysis", ["Chemical Engineering"]),
    (r"biology|biological (?:scien|system|process|mechanism|station|research)|\bmicrob|microbiolog|genom|\bspecies"
     r"|\b(?:marine|aquatic) (?:and \w+ )?(?:scien|ecosystem|life|organism|process|system)", ["Biology"]),
    (r"biomedical|bioengineering|biomechanic|tissue engineering|biomaterial|biophotonic|biosens|medical device"
     r"|rehabilitation engineer", ["Bioengineering"]),
    (r"(?:innovative|novel|new|advanced|functional|sustainable) materials"
     r"|materials (?:science|research|engineering|chemistry)|nanomaterial|nanotechnology|nanoscale|polymer"
     r"|ceramic|metallurg",
     ["Materials Science"]),
    (r"mathematic(?!s (?:teacher|and science instruction))", ["Mathematics"]),
    (r"environmental engineer|water quality|water resources|wastewater|pollut", ["Environmental Engineering"]),
    (r"astronom|astrophysic|\bsolar (?:physic|and space|and helio)|heliophysic|heliospher"
     r"|space (?:weather|physic|scien)|\blunar\b", ["Astronomy", "Physics"]),
    (r"neurosci|neurobiolog", ["Neuroscience"]),
    (r"psycholog|\bcognit(?:ive|ion)\b", ["Psychology"]),
    (r"sociolog|social scientist", ["Sociology"]),
    (r"economics", ["Economics"]),
    (r"anthropolog|archaeolog", ["Anthropology"]),
    (r"linguist", ["Linguistics"]),
    (r"ecolog|(?<!learning )(?<!enabled )ecosystem|\bforest|wildlife", ["Natural Resources", "Biology"]),
    (r"\bocean", ["Earth Sciences"]),
    (r"geolog|geoscien|geophysic|\bearth (?:and \w+ )?scien|paleon|seism", ["Earth Sciences", "Geology"]),
    (r"atmospheric|meteorolog|climatolog|climate (?:scien|dynamic|model|variab|system|and space)"
     r"|(?<!extreme )(?<!space )\bweather\b",
     ["Atmospheric Sciences"]),
    (r"mechanical engineer|(?:additive(?:ly)?|intelligent|smart|sustainable|nano) ?manufactur|propulsion"
     r"|aerospace (?:engineer|system|vehicle|structure)|unmanned (?:aer|vehicle)|rocket|hypersonic", ["Mechanical Engineering"]),
    (r"civil (?:(?:and|&) environmental )?engineer|structural engineer|transportation (?:engineer|infrastructure|system)"
     r"|resilien\w+ (?:of )?infrastructure|infrastructure resilien|natural hazards? engineer|built environment"
     r"|sustainable construction", ["Civil Engineering"]),
    (r"industrial (?:and \w+ )?engineer|operations (?:research|engineer)", ["Industrial Engineering"]),
    (r"agronom|agricultural (?:engineer|scien|production)|sustainable agriculture|\bcrops?\b"
     r"|\bplant (?:scien|patholog|breed|biolog|genom|health|chemical|disease)", ["Crop Sciences"]),
)]
# Words that say a field in a title only: abstracts use them of everything.
_TITLE_FIELD_WORDS = [(re.compile(words, re.IGNORECASE), majors) for words, majors in (
    (r"\bmaterials?\b", ["Materials Science"]),
    (r"manufactur|aerospace", ["Mechanical Engineering"]),
    (r"robot", ["CS", "ECE", "Mechanical Engineering"]),
)]
_SKY = re.compile(r"solar|heliospher|\bspace\b|\blunar\b|weather|meteorolog|atmospher|climate|astrophysic",
                  re.IGNORECASE)
_EARTH = re.compile(r"\bocean|geolog|geoscien|geophysic|\bearth\b|paleon|seism|\bwater\b|\bsoil", re.IGNORECASE)
# What an abstract says of other fields: the NSF programs that share the cost,
# and the workshops beside the research.
_COFUNDING = re.compile(r"\b(?:jointly|co-?)\s?funded\b|\bfunds provided\b|\bfunded by\b", re.IGNORECASE)
_SIDE_EVENT = re.compile(
    r"\b(?:workshops?|tutorials?|boot ?camps?|courses?) (?:in|on|introducing|that introduces) [^.;]*", re.IGNORECASE)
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


# The award record states no application date. Of the 87 REU programs other
# sources hold with a stated one (2027-01-01; 79 from UIUC's list of outside
# programs), February 1 is the commonest day, three in ten close earlier and
# nine in ten by March 1. The record carries it as an estimate, and the site
# tells the student to check.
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
    """The fields a Site works in: the one NSF pays for it under, then the ones
    its title or two sentences of its abstract name, the most often named first
    when there are more than six."""
    sentences = [_SIDE_EVENT.sub("", sentence) for sentence in dict.fromkeys(_SENTENCE_BREAK.split(abstract))
                 if not _COFUNDING.search(sentence)]
    paid_under = [major for division in divisions for major in _DIVISION_MAJORS.get(division, ())]
    if paid_under == ["Earth Sciences"] and _SKY.search(title) and not any(map(_EARTH.search, [title, *sentences])):
        paid_under = []
    weight: Counter[str] = Counter()
    for words, majors in _FIELD_WORDS:
        said = sum(bool(words.search(sentence)) for sentence in sentences)
        if said > 1 or words.search(title):
            weight |= Counter(dict.fromkeys(majors, said + 1))
    for words, majors in _TITLE_FIELD_WORDS:
        if words.search(title):
            weight |= Counter(dict.fromkeys(majors, 2))
    named = dict.fromkeys([*paid_under, *(major for major, _ in weight.most_common())])
    return sorted(list(named)[:_MAX_MAJORS]) or ["STEM"]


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


# "networks" stands here with the word that makes it a topic: on half of the
# Sites that say it, it is the professional network a student leaves with.
KEYWORD_BANK = [
    "machine learning", "deep learning", "computer vision", "robotics",
    "natural language processing", "data science", "cybersecurity",
    "quantum", "nanotechnology", "materials science", "renewable energy",
    "neuroscience", "genomics", "bioinformatics", "ecology",
    "climate", "sustainability", "astrophysics", "chemistry",
    "signal processing", "embedded systems", "neural networks", "sensor networks",
    "wireless networks", "computer networks", "communication networks", "complex networks",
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


def fetch_reu_awards(today: date) -> tuple[list[dict], str | None]:
    """The awards NSF files as REU Sites that still pay for a summer to come,
    and what is missing when that is not all of them.

    Asked for the words "REU Site" alone, NSF answers with thousands of awards,
    and the 500 newest of them held 140 of the 458 running Sites (2027-01-01).
    """
    awards: dict[str, dict] = {}
    total = 0
    failure = ""
    for _ in range(READ_PASSES):
        offset = 0
        try:
            while offset == 0 or offset < total:
                resp = requests.get(NSF_API, timeout=60, params={
                    "ProgRefCode": _REU_SITE_CODE, "expDateStart": f"07/31/{_upcoming_summer(today)}",
                    "printFields": FIELDS, "offset": offset, "rpp": PAGE_SIZE})
                resp.raise_for_status()
                page = resp.json()["response"]
                # The largest total of the read: a page with no awards says 0.
                total = max(total, page["metadata"]["totalCount"])
                awards.update((award["id"], award) for award in page["award"])
                offset += PAGE_SIZE
        except Exception as e:
            failure = f"; a page at offset {offset} failed: {e}"
            logger.error(f"NSF API error after {len(awards)} of {total} REU Site awards: {e}")
            continue
        if total and len(awards) >= total:
            break
    logger.info(f"Read {len(awards)} of {total} awards NSF files as REU Sites")
    if total and len(awards) >= total:
        return list(awards.values()), None
    return list(awards.values()), f"read {len(awards)} of the {total or 'unknown number of'} awards NSF lists{failure}"


# NSF's own reference code, "REU SITE-Res Exp for Ugrd Site". Every Site has
# it, and so has a research center or grant that hosts students on the side.
_REU_SITE_CODE = "9250"
# The program element. Not necessary: directorates fund Sites under their own
# too (physics, astronomy, chemistry, EWFD). Sufficient only alone: NSF also
# lists it on research grants it pays a share of.
_REU_SITES_PROGRAM = "UNDERGRAD SITES"
_SITE_TITLE = re.compile(r"\bREU\b(?:\s*/\s*RET\b)?\)?[\s:–-]*Sites?\b", re.IGNORECASE)
_REU_TITLE = re.compile(r"\bREU\b|\bResearch Experiences? for Undergraduates\b", re.IGNORECASE)
# A meeting of the people who run Sites, or a Site for teachers alone; one for
# students and teachers ("REU/RET Site") is a student's program too.
_NOT_A_PROGRAM_TITLE = re.compile(
    r"^(?:Collaborative Research:\s*)?(?:conference|workshop|travel|RET\s+Site)\b"
    r"|\b(?:PI|investigator)s?\b[^:]*\bmeeting\b", re.IGNORECASE)
# The words NSF files a Site under, before its name or after it.
_FILING_WORDS = re.compile(
    r"^(?:(?:Collaborative Research|Research Infrastructure|Renewal)\s*:\s*"
    r"|(?:DoD ASSURE-|(?:NSF|Multisite)\s+)?REU(?:\s*/\s*RET)?(?:[\s-]*Sites?\b)?(?:\s+Renewal\b)?(?![@\w)])[\s:,–-]+)+"
    r"(?-i:in\s+(?=[A-Z]))?|\s+-\s+Site$", re.IGNORECASE)
# A Site that runs through the academic year and names no summer, except to say
# a "traditional summer" is what it is not.
_ALL_YEAR = re.compile(r"\b(?:year|semester)[-\s]?long\b|\bweeks of the academic year\b", re.IGNORECASE)
_SUMMER = re.compile(r"(?<!traditional )\bsummers?\b", re.IGNORECASE)


def _runs_in_summer(award: dict) -> bool:
    text = " ".join(f"{award.get('title')} {award.get('abstractText')}".split())
    return bool(_SUMMER.search(text)) or not _ALL_YEAR.search(text)


# A Site that takes, or mainly takes, community college students or those of
# one region. No audience value names either, and "open" reads "Open to all".
# A Site that looks for such students first ("with a special focus on") is open.
_COUNT = r"(?:\d+|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty)"
_COMMUNITY_COLLEGE_TITLE = re.compile(r"\bfor community college (?:students|undergraduates)\b", re.IGNORECASE)
_COMMUNITY_COLLEGE_GROUP = re.compile(
    rf"\b{_COUNT} (?:community(?: or junior)?|two-year) college students\b"
    rf"|\b{_COUNT} students,? (?:recruited|selected) from (?:two-year )?community colleges\b"
    r"|\b(?:principally be recruited|primarily) from community colleges\b", re.IGNORECASE)
_ONE_REGION = re.compile(
    r"\b(?:[Ss]tudents|[Pp]articipants|undergraduates)\b.*\b(?:nearby institutions|the local area"
    r"|(?:institutions|colleges|universities)(?: \(\w+\))?(?: with [\w ]+?)?"
    r" in (?:the )?(?:state of )?(?!United\b)[A-Z][a-z]+)")
_LOOKED_FOR_FIRST = re.compile(r"\b(?:special|particular|a) focus|encourag|exclusively|national|especially", re.IGNORECASE)


def _takes_some_students_only(award: dict) -> bool:
    title, text = str(award.get("title")), " ".join(str(award.get("abstractText")).split())
    if _COMMUNITY_COLLEGE_TITLE.search(title) or _COMMUNITY_COLLEGE_GROUP.search(text):
        return True
    return any(_ONE_REGION.search(sentence) and not _LOOKED_FOR_FIRST.search(sentence)
               for sentence in _SENTENCE_BREAK.split(text))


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


# What an abstract says of the program itself. A term it does not state stays
# unknown: what most Sites do is not this one's term.
_WEEKS = re.compile(
    r"(?<![\w.–-])(?<!\bto )(?<!\bor )(\d{1,2}(?:\.5)?|seven|eight|nine|ten|eleven|twelve)( and a half)?"
    r"[\s\u2010-\u2015-]*(?:(?:full|consecutive|intensive|summer)\s+)?weeks?\b", re.IGNORECASE)
_IN_WORDS = {"seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}
_ONLINE = re.compile(r"\bonline research experiences?\b|\b(?:purely|entirely|fully) online\b", re.IGNORECASE)
_LETTERS = re.compile(r"\bletters? of (?:recommendation|reference)\b|\breference letters\b", re.IGNORECASE)
_ADDRESS = re.compile(r"(?<![\w@.-])(?:https?://|www\.|(?:[\w-]+\.)+(?:edu|org|com)/)[^\s<>()\"]+", re.IGNORECASE)
# Where every Site's applications are kept; one Site's page there is its own.
_NSF_PORTAL = re.compile(r"\bnsf\.gov(?!/award/\d+/opportunity/)|\bnsfetap\b", re.IGNORECASE)
_CLASS_YEARS = ("freshman", "sophomore", "junior", "senior")
_YEAR = r"(?:freshm[ae]n|sophomores?|juniors?|seniors?|(?:first|second|third|fourth)(?:[- ]years?|-)?)"
_YEARS = rf"{_YEAR}(?:(?:, (?:and |or )?| and | or )(?:rising )?{_YEAR})*"
# A list of years, where it is students it counts: not "senior researchers",
# a "junior college" or "the first year".
_YEARS_ADMITTED = re.compile(
    rf"\b(?:high school )?(?:rising {_YEARS}\b|{_YEARS} (?:undergraduate )?(?:students|undergraduates)\b"
    rf"|(?:{_YEARS}(?:,? and | or ))?(?:freshmen|sophomores|juniors|seniors)\b"
    r"|(?:freshman|sophomore|junior)(?: and | or )(?:sophomore|junior|senior) years?\b)", re.IGNORECASE)
_YEAR_NAME = re.compile(r"(rising)|(freshm|first)|(sophomore|second)|(junior|third)|(senior|fourth)", re.IGNORECASE)


def _stated_length(abstract: str) -> str | None:
    """The longest stretch of seven to thirteen weeks: a shorter one is a part
    of the program, a boot camp or the weeks in the field."""
    lengths = [float(_IN_WORDS.get(number.lower()) or number) + (0.5 if half else 0)
               for number, half in _WEEKS.findall(abstract)]
    longest = max((weeks for weeks in lengths if 7 <= weeks <= 13), default=None)
    return f"{longest:g} weeks" if longest else None


def _stated_years(abstract: str) -> list[str]:
    """The class years a Site names, as the year a student is in now: a rising
    junior is a sophomore. What lies between two it names is included."""
    named = []
    for admitted in _YEARS_ADMITTED.findall(abstract):
        if admitted.lower().startswith("high school"):
            continue
        rising = 0
        for year in _YEAR_NAME.finditer(admitted):
            if year.lastindex == 1:
                rising = 1
            else:
                named.append(max(year.lastindex - 2 - rising, 0))
    return list(_CLASS_YEARS[min(named):max(named) + 1]) if named else []


# Where the students work, by award number, when the abstract names another
# place than the town NSF has on file, which is nearly always the grant
# holder's. Read by hand for every Site listed on 2027-01-02.
_HELD_AT = {
    "2244212": "Greenland and Athens, WV",
    "2244285": "St. Petersburg, FL",
    "2244453": "Riviera Maya, Mexico",
    "2349023": "La Serena, Chile",
    "2349110": "Socorro, NM; Green Bank, WV; Charlottesville, VA",
    "2349136": "Anacortes, WA",
    "2349462": "Pembroke, VA",
    "2431725": "Indianapolis, IN",
    "2447443": "Front Royal, VA",
    "2546381": "Friday Harbor, WA",
    "2547056": "Paris, France",
    "2547893": "Hickory Corners, MI",
    "2547923": "Nakuru, Kenya",
}


def _own_page(abstract: str) -> str | None:
    """The last address the abstract gives: the first can be that of past projects."""
    pages = [address.rstrip(".,;:") for address in _ADDRESS.findall(abstract) if not _NSF_PORTAL.search(address)]
    if not pages:
        return None
    return pages[-1] if pages[-1].lower().startswith("http") else f"https://{pages[-1]}"


def normalize_award(award: dict, today: date | None = None) -> dict:
    title = award.get("title", "").strip()
    pi_first = award.get("piFirstName", "")
    pi_last = award.get("piLastName", "")
    pi_name = f"{pi_first} {pi_last}".strip()
    pi_email = award.get("piEmail", "")
    abstract = award.get("abstractText", "")
    school = award.get("awardeeName", "")
    # The place of performance, which is not always where the grant is kept.
    place = "perf" if award.get("perfCity") else "awardee"
    city, state = award.get(f"{place}City", ""), award.get(f"{place}StateCode", "")
    program = award.get("fundProgramName", "")
    start = award.get("startDate", "")
    end = award.get("expDate", "")
    nsf_id = award.get("id", "")

    # NSF writes some cities with their state ("WASHINGTON DC").
    location = _HELD_AT.get(nsf_id) or (
        f"{city.removesuffix(f' {state}')}, {state}" if city and state else state or "")
    url = f"https://www.nsf.gov/awardsearch/showAward?AWD_ID={nsf_id}" if nsf_id else ""

    opp_id = f"nsf-reu-{nsf_id}" if nsf_id else f"nsf-reu-{hashlib.md5(title.encode()).hexdigest()[:8]}"
    now = datetime.now(UTC).replace(tzinfo=None).isoformat()

    skills = _extract_skills_from_abstract(abstract)
    said = " ".join(abstract.split())
    topic_text = without_nsf_priority_sentences(said)
    majors = _infer_majors(title, topic_text, award.get("dirAbbr", ""), award.get("divAbbr", ""))
    intl = _detect_international(abstract)
    keywords = _extract_keywords(title, topic_text)

    clean_title = _FILING_WORDS.sub("", title).strip()

    begins, ends = _award_date(start), _award_date(end)
    summer = _next_funded_summer(begins, ends, today or date.today()) if begins and ends else None
    estimated_deadline = _TYPICAL_DEADLINE.format(year=summer) if summer else None
    length, years = _stated_length(said), _stated_years(said)
    online = bool(_ONLINE.search(said))
    papers = " ".join(sentence for sentence in _SENTENCE_BREAK.split(said) if _LETTERS.search(sentence))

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
        "on_campus": not online if nsf_id not in _HELD_AT else None,
        "remote_option": "remote" if online else "no",
        "opportunity_type": "summer_program",
        "paid": "yes",
        "compensation_details": "NSF-funded stipend",
        "deadline": estimated_deadline,
        "deadline_is_estimate": bool(estimated_deadline),
        # The award's own dates are not the program's: not the day it was
        # posted, nor the day a summer's group begins.
        "posted_date": None,
        "start_date": None,
        "duration": length or "Summer",
        "eligibility": {
            "preferred_year": years,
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
            "requires_resume": "yes" if re.search(r"\bCV\b|\br[eé]sum[eé]", papers) else "unknown",
            "requires_cover_letter": "unknown",
            "requires_transcript": "yes" if "transcript" in papers else "unknown",
            "requires_recommendation": "yes" if papers else "unknown",
            "application_effort": "medium",
            "application_url": _own_page(said) or url,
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
            # off a program page. The rules read them in the abstract's words.
            "inferred_fields": {
                k: v for k, v in {
                    "deadline": "estimate:typical_reu_deadline" if estimated_deadline else None,
                    "duration": "rule:stated_weeks" if length else None,
                    "remote_option": "rule:stated_online" if online else None,
                    "eligibility.preferred_year": "rule:stated_class_years" if years else None,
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


def _program_name(opp: dict) -> str:
    return _FILING_WORDS.sub("", opp["title"])[:60].strip().lower()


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
        name = _program_name(opp)
        programs[name] = min(programs.get(name, opp), opp, key=standing)
    return list(programs.values())


def fetch_and_normalize_with_evidence(today: date | None = None) -> tuple[list[dict], dict]:
    """The running Sites, whether NSF's list of them was read whole, and the
    ids of the awards it holds that are not shown."""
    today = today or date.today()
    raw, missing = fetch_reu_awards(today)
    list_errors = [missing] if missing else []
    reu_only = [a for a in raw if _is_reu_site(a) and _runs_in_summer(a) and not _takes_some_students_only(a)]
    logger.info(f"Filtered to {len(reu_only)} summer REU Site awards open to students everywhere")

    normalized, unread = [], []
    for a in reu_only:
        try:
            row = normalize_award(a, today)
            if not (_award_date(a.get("startDate")) and _award_date(a.get("expDate"))):
                raise ValueError("no start or end date")
        except Exception as e:
            logger.error(f"Failed to normalize NSF award {a.get('id')}: {e}")
            unread.append(f"{a.get('id')} ({e})")
            continue
        if row["deadline"]:
            normalized.append(row)
    if unread:
        list_errors.append(f"{len(unread)} awards could not be read: {', '.join(unread[:5])}")

    before = len(normalized)
    normalized = _dedup_collaborative(normalized)
    if before != len(normalized):
        logger.info(f"Deduped collaborative entries: {before} → {len(normalized)}")

    shown = {row["id"] for row in normalized}
    left_out = sorted(ident for ident in (f"nsf-reu-{a['id']}" for a in raw) if ident not in shown)
    return normalized, {"awards_read": len(raw), "list_complete": not list_errors, "list_errors": list_errors,
                        "left_out": left_out}


def deactivate_unlisted(all_opps: list[dict], listed_ids: set[str], left_out: Collection[str] = (),
                        today: date | None = None) -> tuple[int, int]:
    """Retire the stored rows a complete read no longer lists: the award has
    paid for its last summer or was ended early, another award now stands for
    the program, or it is no summer Site open to students everywhere.

    Returns how many were retired and how many were held. An answer can be
    short and say it is whole. So an award that the read does not hold at all
    while it still pays for the coming summer stays until a read on a later
    day lacks it too, and when more than a few are missing nothing is retired.
    """
    today = today or date.today()
    active = [opp for opp in all_opps if opp.get("source") == "nsf_reu"
              and (opp.get("metadata") or {}).get("is_active") is not False]
    gone = [opp for opp in active if opp["id"] not in listed_ids]
    last_day = date(_upcoming_summer(today), 7, 31)
    missing = [opp for opp in gone if opp["id"] not in left_out
               and (_award_date(opp["metadata"].get("nsf_end_date")) or date.min) >= last_day]
    if len(missing) > max(5, len(active) // 10):
        return 0, len(gone)
    # A row that is read again loses the mark (merge_into_processed).
    waiting = {opp["id"] for opp in missing
               if opp["metadata"].setdefault("missing_since", today.isoformat()) == today.isoformat()}
    for opp in gone:
        if opp["id"] not in waiting:
            opp["metadata"].update(is_active=False, deactivated_at=today.isoformat(),
                                   deactivation_reason="no_longer_listed")
    return len(gone) - len(waiting), 0


# UIUC's list of outside programs and the rows typed in by hand hold some of
# these Sites with the day the program itself names. A student sees such a
# program once, under that day: the row from NSF stands aside, also when the
# day has gone by, or a closed program would come back under our estimate.
_DIRECTORY_HOST = "researchops.web.illinois.edu"
_SHARED_HOSTS = frozenset({"", "nsf.gov", "gmail.com", "google.com", "outlook.com", "yahoo.com"})
_REU_ADDRESS = re.compile(r"(?<![a-z])reu|reu(?![a-z])", re.IGNORECASE)
_ASIDE = frozenset({"is_active", "deactivated_at", "deactivation_reason", "duplicate_of"})
# What many programs are called says nothing of which one it is.
_COMMON_WORDS = frozenset("""
    and for from into its our the their toward using via with within
    reu nsf ret research researcher experience undergraduate summer program site
    internship intern fellowship fellow scholar student training opportunity opportunitie
    institute school college university center centre department national american foundation
    facility technology technologie field laboratory lab science scientific engineering
    collaborative collaboration interdisciplinary multidisciplinary surf surp sure stem
""".split())


def _owner(host: str) -> str:
    return ".".join(host.lower().partition(":")[0].split(".")[-2:])


def _address(url: str | None) -> str:
    return re.sub(r"^(?:https?://)?(?:www\.)?|/$", "", (url or "").lower())


def _telling_words(text: str) -> set[str]:
    """Its words without case and plural, the common ones left out. A word with
    two capitals in a mixed-case text is a name ("SynBREU") and stays as it is."""
    found = set()
    for word in re.findall(r"[^\W\d_]{3,}", text.lower() if text.isupper() else text):
        plain = word.lower().rstrip("s")
        if plain not in _COMMON_WORDS:
            found.add(word if sum(map(str.isupper, word)) > 1 else plain)
    return found


def _word_for_word(text: str) -> str:
    words = re.findall(r"[^\W\d_]+", text)
    return " ".join(["", *(re.sub(r"(?:ships?|s)$", "", word) for word in words), ""])


class _Site:
    """What a row from NSF can be told by in another source's words."""

    def __init__(self, row: dict):
        self.row = row
        self.mail = (row.get("contact_email") or "").lower()
        mail_host = self.mail.rpartition("@")[2]
        self.owner = _owner(mail_host)
        application_url = (row.get("application") or {}).get("application_url")
        self.page = _address(application_url) if application_url != row.get("url") else ""
        self.organization = (row.get("organization") or "").lower()
        # The host's own names say where a program is, not which one.
        names = [self.organization, (row.get("location") or "").split(",")[0], *mail_host.split(".")[:-1]]
        self.host_names = re.compile("|".join(rf"\b{re.escape(name)}\b" for name in names if name) or "(?!)", re.IGNORECASE)
        # A stored row has no description_raw where it equals description_clean.
        about = f"{row['title']}. {row.get('description_raw') or row.get('description_clean') or ''}"
        self.title_words = _telling_words(self.host_names.sub(" ", row["title"]))
        self.words = _telling_words(about)
        self.text = _word_for_word(about)


def _sites_described(other: dict, sites: list[_Site]) -> list[_Site]:
    """The Sites another source's row is about, by the first of these that finds one:
    the same address or contact; its name word for word in the Site's text;
    titles that say the same; an REU at the Site's host whose every telling word
    the Site's text has."""
    title = other.get("title") or ""
    application_url = (other.get("application") or {}).get("application_url") or ""
    mail = (other.get("contact_email") or "").lower()
    found = [site for site in sites
             if (mail and site.mail == mail) or (site.page and site.page == _address(application_url))]
    if found:
        return found

    hosts = {urlsplit(url).netloc for url in (application_url, other.get("url") or "")} - {_DIRECTORY_HOST}
    owners = {_owner(host) for host in (*hosts, mail.rpartition("@")[2])} - _SHARED_HOSTS
    at_host = [site for site in sites if site.owner in owners]
    name = re.sub(r"\([^)]*\)", " ", title)
    for site in at_host:
        spoken = _word_for_word(site.host_names.sub(" ", name))
        if len(spoken.split()) > 2 and spoken in site.text:
            found.append(site)
    if found:
        return found

    titled_reu = bool(_REU_TITLE.search(title))
    is_reu = titled_reu or bool(_REU_ADDRESS.search(f"{application_url} {mail}"))
    about = " ".join(other.get(key) or "" for key in (
        "organization", "title", "description_raw", "description_clean")).lower()
    for site in sites:
        words = _telling_words(site.host_names.sub(" ", title))
        shared = words & site.title_words
        if not shared or shared not in (words, site.title_words):
            continue
        if site.owner in owners:
            same = (len(shared) > 1 or words == site.title_words or (is_reu and shared == words)
                    or not all(map(str.islower, shared)))
        else:
            same = len(shared) >= (2 if site.organization and site.organization in about else 4)
        if same:
            found.append(site)
    if found or not is_reu:
        return found

    for site in at_host:
        words = (_telling_words(site.host_names.sub(" ", name))
                 or _telling_words(site.host_names.sub(" ", other.get("organization") or "")))
        if words and all(
            (titled_reu and word in site.words)
            or (len(word) > 4 and any(word[:5] == ours[:5] for ours in site.title_words)) for word in words
        ):
            found.append(site)
    return found


def _stated_summer(opp: dict) -> int | None:
    """The summer a row's application day is for, when the row states one."""
    day = re.match(r"(\d{4})-(\d{2})-\d{2}", opp.get("deadline") or "")
    if not day or opp.get("deadline_is_estimate") or is_inferred(opp, "deadline"):
        return None
    return int(day[1]) + (int(day[2]) >= 8)


def yield_to_stated_dates(all_opps: list[dict], read_ids: set[str], today: date | None = None) -> int:
    """Show a program once, under the day another source states for the summer
    we only estimate. Returns how many rows from NSF stand aside.

    One of ``read_ids``, the rows this run read, comes back when the other row
    is gone or withdrawn. It does not when that row has moved on to the next
    season: the day it named has passed.
    """
    day = (today or date.today()).isoformat()
    rows = {opp["id"]: opp for opp in all_opps}
    sites = [_Site(opp) for opp in all_opps if opp.get("source") == "nsf_reu"]

    def active(opp: dict) -> bool:
        return (opp.get("metadata") or {}).get("is_active") is not False

    def aside(opp: dict) -> bool:
        return opp["metadata"].get("deactivation_reason") == DUPLICATE_REASON and not active(opp)

    def summer_estimated(opp: dict) -> int | None:
        return int(opp["deadline"][:4]) if opp.get("deadline") and opp.get("deadline_is_estimate") else None

    stated: dict[str, list[dict]] = {}
    for other in all_opps:
        summer = _stated_summer(other) if other.get("source") != "nsf_reu" else None
        if summer is None or not (active(other) or other["deadline"] < day):
            continue
        # A Site that has ended takes the match it has; it is not passed on.
        running = [site.row for site in _sites_described(other, sites)
                   if active(site.row) or (aside(site.row) and summer_estimated(site.row) == summer)]
        if len(running) == 1 and summer_estimated(running[0]) == summer:
            stated.setdefault(running[0]["id"], []).append(other)

    for row in (site.row for site in sites):
        metadata = row["metadata"]
        if row["id"] in stated:
            shown = min(stated[row["id"]], key=lambda opp: (not active(opp), opp["id"]))["id"]
            if not aside(row) or metadata.get("duplicate_of") != shown:
                metadata.update(is_active=False, deactivated_at=day, deactivation_reason=DUPLICATE_REASON,
                                duplicate_of=shown)
        elif aside(row) and row["id"] in read_ids:
            other = rows.get(metadata["duplicate_of"])
            if other is None or _stated_summer(other) == summer_estimated(row):
                metadata["is_active"] = True
                for key in _ASIDE - {"is_active"}:
                    metadata.pop(key, None)
    return sum(aside(site.row) for site in sites)


def merge_into_processed(new_opps: list[dict], filepath: str = None, *, complete: bool = True) -> tuple[int, int]:
    filepath = filepath or str(PROCESSED_DIR / "opportunities.json")

    existing = []
    if Path(filepath).exists():
        with open(filepath, encoding="utf-8") as f:
            existing = json.load(f)

    index = {opp["id"]: opp for opp in existing}
    added, updated = 0, 0

    if not complete:
        # A read cut short can hold one award of a program whose row is
        # another award's, on a page that was not read.
        held = {_program_name(opp): opp["id"] for opp in existing if opp.get("source") == "nsf_reu"
                and (opp["metadata"].get("is_active") is not False
                     or opp["metadata"].get("deactivation_reason") == DUPLICATE_REASON)}
        new_opps = [opp for opp in new_opps if held.get(_program_name(opp), opp["id"]) == opp["id"]]

    for opp in new_opps:
        if opp["id"] in index:
            stored = index[opp["id"]].get("metadata", {})
            opp["metadata"]["first_seen_at"] = stored.get("first_seen_at", opp["metadata"]["first_seen_at"])
            # Aside for the summer of this estimate (yield_to_stated_dates).
            if (stored.get("deactivation_reason") == DUPLICATE_REASON
                    and index[opp["id"]].get("deadline") == opp["deadline"]):
                opp["metadata"].update({key: stored[key] for key in _ASIDE if key in stored})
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
        added, updated = merge_into_processed(opps, complete=evidence["list_complete"])
        print(f"\nSaved: {added} new, {updated} updated")
    else:
        print("\n(Use --save to merge into processed/opportunities.json)")
