"""Three-layer matching engine. Scores opportunities against a student profile.

Tunable scoring knobs live in `src/matcher/config.py` (importable as
constants here). Hardcoded taxonomies (MAJOR_GROUPS, RELATED_MAJORS,
SKILL_SYNONYMS, SKILL_IMPLIES) still live in this file because they're
data, not policy — moving them to YAML is a separate refactor.
"""

import gc
import math
import re
import threading
import unicodedata
from collections import Counter, OrderedDict, defaultdict
from collections.abc import Callable, Iterable, Sequence
from contextlib import contextmanager
from copy import copy
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from itertools import pairwise

from backend.lib.contact_visibility import send_target_strength
from backend.lib.opportunity_detail import (
    SIMPLIFY_NO_SPONSORSHIP_LABEL,
    SIMPLIFY_NO_SPONSORSHIP_NOTE,
    class_years_are_template,
    simplify_no_sponsorship_only,
    skills_basis,
    stated_pi_name,
)

from ..evidence import (
    CONFIGURED_PROGRAM_METHOD,
    FACT_UNSTATED,
    KEYWORDS_FROM_SOURCE,
    collector_constant_keywords,
    configured_fact,
    configured_value_unstated,
    faculty_contact_claims_unverified,
    faculty_positive_major_labels,
    faculty_profile_summary_fields,
    faculty_safe_eligibility,
    faculty_safe_lab_or_program,
    faculty_summary_inferred_keywords,
    inferred_method,
    is_all_majors_answer,
    is_inferred,
    is_professor_rank,
    is_read_off_the_page,
    keywords_are_source_labels,
    keywords_are_source_topics,
    target_truth,
)
from ..normalizers import bu_stars
from ..normalizers.school_audience import SOURCE_DEFAULTS
from ..student_evidence import courses_counted_as_taken
from .config import (
    BUCKET_THRESHOLDS,
    COLLEGE_AFFINITY_MAX,
    COURSEWORK_FOCUS_BONUS,
    COURSEWORK_MAX_FROM_COUNT,
    COURSEWORK_PER_COURSE,
    COURSEWORK_RELEVANCE_BONUS,
    COURSEWORK_UNKNOWN,
    DEADLINE_PASSED_PENALTY,
    ELIG_MAJOR_WEIGHT,
    EMPTY_INTEREST_MAJOR_BONUS,
    EXPLORE_MAJOR_MISMATCH_FLOOR,
    EXPLORE_READINESS_DROP,
    GRAD_LEVEL_PENALTY,
    HIGH_PRIORITY_TARGET_COUNT,
    HOME_SCHOOL_AFFINITY_MAX,
    IMPLICIT_MAJOR_KEYWORD_CEILING,
    IMPLICIT_MAJOR_PER_HIT,
    INTEREST_BONUS_CAP,
    INTEREST_BONUS_PER_HIT,
    INTL_NO_SPONSORSHIP_INTERNSHIP_SCORE,
    INTL_UNKNOWN_INTERNSHIP_SCORE,
    INTL_UNKNOWN_SCORE,
    OWN_MAJOR_BONUS,
    OWN_MAJOR_TEXT_SIM,
    PROFICIENCY_WEIGHTS,
    PROGRAM_MAJOR_SIM,
    PROGRAM_TOPIC_SIM,
    RESEARCH_ROWS_PER_OTHER,
    RESPONSIVENESS_BONUS,
    RESPONSIVENESS_MIN_N,
    SEASONAL_BOOST_ENABLED,
    SEASONAL_BOOST_FACTOR,
    SEASONAL_BOOST_MONTHS,
    SEMANTIC_RERANK_FALLBACK_CAP,
    SIMILARITY_SCALE_TFIDF,
    STRETCH_BLEND,
    STRETCH_MIDPOINT,
    STRETCH_SIGMOID_K,
    TOPIC_MISMATCH_PENALTY,
    TOPIC_UNKNOWN_PENALTY,
    WEIGHTS_DEFAULT,
)
from .experience_fit import confirmed_methods, experience_for_target, target_methods

# Every school slug the platform collects for. All are R1s, so records hosted
# at any of them share one brand score — ranking registered schools against
# each other (the old caltech/mit/... list) is not the product's job.
REGISTERED_SCHOOLS = frozenset(s for s, _ in SOURCE_DEFAULTS.values() if s)

# External prestige brands (labs/agencies/schools we don't collect for),
# word-bounded so "mit" can't match Smithsonian/Smiths/Smith+Nephew.
_PRESTIGE_ORG_RE = re.compile(r"\b(?:caltech|mit|stanford|cmu|berkeley|nasa|doe)\b")


def _contact_checked_at(today: date) -> datetime:
    """When ranking judges a contact stamp's age: the end of the server's day.

    The reveal flow checks the 60-day verification window at the moment of
    each request. A ranking must not: the evidence rank a stamp earns breaks
    score ties and is part of the result-set id, and production runs more than
    one API worker. Ranked at the moment, one profile's list split in two
    whenever a stamp expired between two workers' rankings on the same day,
    and each worker refused the other's cursors (the committed corpus has 388
    UCB stamps expiring on 2026-11-28 between 06:12 and 07:02 UTC). Judged
    at the end of the day, a stamp can move a ranking only when the day turns,
    which is when every stored snapshot is re-ranked anyway.

    The end, not the start: a stamp that expires at any moment of a day
    counts as expired for all of it, so ranking never prefers an address the
    reveal flow would refuse later that day. The check's other edge, which
    refuses a stamp dated after the moment it is judged at, is looser here: a
    stamp dated later today passes. Stamps are written before the corpus is
    published, so none lies ahead of the moment it is served.
    """
    tomorrow = today + timedelta(days=1)
    # Local midnight, as date.today() is the local date.
    return datetime(tomorrow.year, tomorrow.month, tomorrow.day).astimezone(UTC)


def _is_actionable(opportunity: dict, now: datetime | None = None) -> bool:
    """The student can act on this result. An email-outreach posting
    (contact_method='email' — every faculty record) is actionable only with an
    actual address: faculty collectors stamp the PROFILE url into
    application_url, so that field proves nothing for them. For real
    application flows (website/form) the URL is the action.

    The email bar is the SAME authoritative predicate the reveal/send flow
    uses (backend.lib.contact_visibility.verified_send_target): non-
    synthesized source AND exact identity-bound evidence AND exact verified
    email AND a safe, matching source URL AND a fresh timestamp. A record the
    product would refuse to reveal must never win a ranking tie as
    "actionable" — imported directly rather than re-approximated here, so the
    two bars can never drift apart again. Freshness is judged at the end of
    the server's day (_contact_checked_at), never more kindly than the reveal
    flow judges it at any moment of that day."""
    return _evidence_rank(opportunity, now) > 0


def _evidence_rank(opportunity: dict, now: datetime | None = None) -> int:
    """Tie-break ladder: 2 fully-bound email > 1 legacy email or a real
    application URL > 0 dead end. Fully-proven evidence outranks the W7a
    legacy pass-through in a tie (the truthfulness contract), while a
    legacy address still outranks a record the student cannot act on at
    all. A stamp's age is judged at the end of the server's day, as in
    _is_actionable."""
    strength = send_target_strength(
        opportunity, now=now or _contact_checked_at(date.today())
    )
    return _action_evidence_rank(opportunity, strength)


def _action_evidence_rank(opportunity: dict, send_strength: int) -> int:
    if send_strength:
        return send_strength
    app = opportunity.get("application") or {}
    if app.get("contact_method") == "email":
        return 0
    return 1 if app.get("application_url") else 0


@dataclass
class MatchResult:
    opportunity_id: str
    eligibility_score: float
    readiness_score: float
    upside_score: float
    final_score: float
    bucket: str  # "high_priority" | "good_match" | "reach" | "low_fit"
    reasons_fit: list[str]
    reasons_gap: list[str]
    next_steps: list[str]
    # True when the opportunity's keywords topically match the student's stated
    # interests OR their major-derived field — used for the "N strong matches in
    # your field" count so a thin field isn't padded by generic high-quality opps.
    field_relevant: bool = False
    # The student can act on this result (a direct email or an application URL).
    # Scores round to 0.1 and keyword-thin schools produce 8-way tie walls, so
    # within a tie the actionable result must outrank the dead-end one — the
    # audit found #1 matches with no email while equal-scored peers had one.
    actionable: bool = True
    # Tie-break evidence ladder (see _evidence_rank): 2 bound email, 1 legacy
    # email / application URL, 0 dead end.
    evidence_rank: int = 1
    # Whether the row names a topic of its own, not only its field. The second
    # tie-break: a student who typed nothing sees their department's professors
    # in one wall of equal scores, and can read about these.
    names_topic: bool = False
    # A research row's text similarity to the student's words, which its score
    # has read already. It settles a tie: the score stops counting at two or
    # three topics in common, so a page with one and a page with five can score
    # the same.
    text_sim: float = 0.0
    # How close a professor's department is to the student's major, as
    # _major_tie counts it. The next tie-break: a field and its neighbours are
    # one group and score the same.
    major_tie: float = 0
    # Canonical unknown semantics: the inputs whose missing/unknown state left
    # this decision less certain (dotted "profile.*" / "opportunity.*" names).
    # Unknown NEVER silently becomes eligible/ineligible — each listed field was
    # scored with its documented neutral policy (see docs/matching_logic.md),
    # and this list is the machine-readable trace of that.
    unknowns: list[str] = field(default_factory=list)
    # The record's normalised opportunity type, the same key the type filter
    # reads. Buckets are cut per type (see _assign_buckets).
    opportunity_type: str = ""
    # A professor of another school and another field whose page has none of the
    # student's words: the last Reach rows of a list over every school, scored
    # only when one is shown (rank_visible_universe).
    unscored: bool = False
    experience_basis: dict | None = None
    # The row carries TOPIC_MISMATCH_GAP and nothing else it says of its areas
    # meets the student's either (_area_may_match). The results view may leave
    # such a professor out; the score does not read it.
    off_topic: bool = False
    # Whether the row is about what the student named, or about their major when
    # they named nothing. None where that is not asked or cannot be said: an
    # explorer, a major whose topics nothing here knows, an internship, a
    # professor below the Good floor.
    on_topic: bool | None = None
    # A summer program's similarity to the student's topics, the order programs
    # are listed in (_stream_key). 0.0 on every other type.
    topic_sim: float = 0.0
    # The professor the row is about, as school and name; "" for any other row.
    # A research row without one is a project posting or an office's page, and
    # is read as a program is, by its text.
    professor: str = ""
    # A professor listed for the student's major, since what the student typed
    # meets too few (_list_own_major): how close, as _major_tie counts it. One
    # of another department, or of the rest of the major's group, who has a word
    # in common counts 1.5, as a department with a joint name does; one of
    # another department whose name alone has the word, 0.5.
    own_major: float = 0
    # A professor whose page has what the student typed only in part, or in
    # pieces: "signal processing" and "neural engineering" for "neural signal
    # processing". Those with one area that holds all of it are listed first.
    part_topic: bool = False
    # Where the small model placed this research row among those it was shown
    # (with_model_order). None on every other row.
    model_place: int | None = None


def canonical_sort_key(r: "MatchResult"):
    """The order of rows by what each scores: score desc, then actionable-first,
    then the text closest to the student's words, then the department closest to
    their major, then the rows that name a topic, then id — a total order (ids
    are unique), so equal-score bands can never reorder between requests or
    paginate inconsistently. Labels are cut on it; a list is shown in
    served_order. A bare `final_score` sort silently drops the tie-break
    contract. A page without a topic is close to the text by our own sentence
    about it ("research", "computer science")."""
    turns = RESEARCH_ROWS_PER_OTHER > 0
    return (
        -r.final_score, -r.evidence_rank,
        turns and r.names_topic and -r.text_sim, turns and -r.major_tie, turns and not r.names_topic, r.opportunity_id,
    )


_BUCKET_ORDER = {"high_priority": 0, "good_match": 1, "reach": 2, "low_fit": 3}


def _stream_key(r: "MatchResult"):
    """The order the rows of one type are taken in: canonical_sort_key, except
    that a summer program goes by how close it is to the student's topics (its
    score says how well its terms fit, and most programs fit everyone's), a
    professor the small model placed goes by that place, before the rest, one
    whose page has only a part of what the student typed comes after those
    with all of it, one listed for the student's major after both, the closest
    department first and then those who name a topic, and one the results view
    may leave out after all of them."""
    placed = (1, 0) if r.model_place is None else (0, r.model_place)
    for_major = (r.own_major > 0, -r.own_major, r.own_major > 0 and not r.names_topic)
    in_part = r.part_topic and not r.own_major
    return (r.off_topic, *placed, *for_major, in_part, -r.topic_sim, *canonical_sort_key(r))


def _about_something_else(r: "MatchResult") -> bool:
    """A program, a posting or an office's page off the student's topic. A
    professor off it is left out of the view instead (off_topic)."""
    return r.on_topic is False and not r.professor


def _take_turns(
    rows: "Iterable[MatchResult]", people: set[str],
) -> "tuple[list[MatchResult], list[MatchResult]]":
    """RESEARCH_ROWS_PER_OTHER research rows, then one row of each other type,
    until none is left; a type that runs out leaves its turns to the rest.
    Second, the rows that take no turn: those _about_something_else, and
    another department's row of a professor in ``people``, to which this adds
    those it lists.

    The types score on different scales. A program's page states its terms and
    a professor's does not, so in one score order half of a student's first 20
    rows were programs, many of them about something else."""
    if RESEARCH_ROWS_PER_OTHER <= 0:
        return sorted(rows, key=canonical_sort_key), []
    listed: Counter[str] = Counter()
    places, waiting = [], []
    for row in sorted(rows, key=_stream_key):
        if row.professor in people or _about_something_else(row):
            waiting.append(row)
            continue
        if row.professor:
            people.add(row.professor)
        kind = row.opportunity_type
        per_turn = RESEARCH_ROWS_PER_OTHER if kind == "research" else 1
        places.append((listed[kind] // per_turn, kind != "research", row))
        listed[kind] += 1
    places.sort(key=lambda place: place[:2])
    return [row for _, _, row in places], waiting


def served_order(results: "Iterable[MatchResult]") -> "list[MatchResult]":
    """The order a selection is listed in once its labels are assigned: High
    Priority, then Good Match, then Reach, the types taking turns inside each
    (_take_turns) before the rows that take none; then the unscored rows as
    they come, and the rows no label shows in canonical_sort_key order."""
    bands: dict[str, list[MatchResult]] = {label: [] for label in _BUCKET_ORDER}
    unscored: list[MatchResult] = []
    for row in results:
        (unscored if row.unscored else bands[row.bucket]).append(row)
    unlabelled = sorted(bands.pop("low_fit"), key=canonical_sort_key)
    people: set[str] = set()
    return [
        row for band in bands.values() for part in _take_turns(band, people) for row in part
    ] + unscored + unlabelled


def with_model_order(visible: "list[MatchResult]", order: "Sequence[str]") -> "list[MatchResult]":
    """``visible`` with the professors in ``order`` (ids, best first) leading
    its research rows and holding the High Priority places research takes. A
    professor who held one and is not in ``order`` becomes a Good Match, as
    does a row of another type whose turn no longer comes. Scores stay the
    rules', and a changed row is a copy: another snapshot can hold the first.

    A placed professor loses the line that their area looks different: the
    rules compared words, the model read the page's topics and papers."""
    place = {opportunity_id: n for n, opportunity_id in enumerate(order)}
    rows = [
        replace(
            row, model_place=place[row.opportunity_id], off_topic=False, on_topic=True,
            reasons_gap=[line for line in row.reasons_gap if line != TOPIC_MISMATCH_GAP],
        )
        if row.opportunity_id in place else row
        for row in visible
    ]
    nominees = [
        row for row in rows
        if row.model_place is not None or (row.bucket == "high_priority" and row.opportunity_type != "research")
    ]
    shortlist = {row.opportunity_id for row in _take_turns(nominees, set())[0][:HIGH_PRIORITY_TARGET_COUNT]}
    return served_order(
        replace(row, bucket="high_priority" if row.opportunity_id in shortlist else "good_match")
        if row.model_place is not None or row.bucket == "high_priority" else row
        for row in rows
    )


# --- Field matching utilities ---

MAJOR_GROUPS = {
    "ECE": {"ECE", "Electrical Engineering", "Computer Engineering", "Electrical & Computer Engineering",
            "Electrical and Computer Engineering", "Neural Engineering"},
    "CS": {"CS", "Computer Science", "Mathematics & Computer Science",
           "Statistics & Computer Science",
           "Computer Science + Advertising", "Computer Science + Animal Sciences",
           "Computer Science + Anthropology", "Computer Science + Astronomy",
           "Computer Science + Bioengineering", "Computer Science + Chemistry",
           "Computer Science + Crop Sciences", "Computer Science + Economics",
           "Computer Science + Education", "Computer Science + Geography & GIS",
           "Computer Science + Linguistics", "Computer Science + Music",
           "Computer Science + Philosophy", "Computer Science + Physics"},
    "STAT": {"STAT", "Statistics", "Statistical Science", "Data Science", "Statistics & Computer Science",
             "Actuarial Science", "Econometrics & Quantitative Economics"},
    "IS": {"IS", "Information Sciences", "iSchool", "Information Sciences + Data Science", "Information Systems"},
    "MATH": {"MATH", "Mathematics", "Mathematical Sciences", "Applied Math", "Applied Mathematics",
             "Mathematics & Computer Science"},
    "PHYS": {"Physics", "PHYS", "Applied Physics", "Engineering Physics", "Astrophysics", "Astronomy"},
    "CHEME": {"Chemical Engineering", "Chemical & Biomolecular Engineering", "Biochemistry"},
    "BIOE": {"Bioengineering", "BioE", "Biomedical Engineering"},
    "MECHSE": {"MechSE", "Mechanical Engineering", "Engineering Mechanics"},
    "CEE": {"CEE", "Civil Engineering", "Civil & Environmental Engineering", "Environmental Engineering"},
    "MSE": {"MatSE", "Materials Science", "Materials Science & Engineering", "Materials Engineering"},
    "AE": {"Aerospace Engineering", "AE", "Aeronautical Engineering", "Aeronautics & Astronautics",
           "Aeronautical & Astronautical Engineering"},
    "IE": {"Industrial Engineering", "Industrial & Enterprise Systems Engineering", "ISE", "Operations Management"},
    "NPRE": {"NPRE", "Nuclear Engineering", "Nuclear, Plasma & Radiological Engineering"},
    "CHEM": {"Chemistry", "CHEM"},
    "BIO": {"Biology", "Biological Sciences", "Integrative Biology", "Molecular & Cellular Biology", "MCB",
            "Plant Biotechnology", "Animal Sciences", "Neuroscience", "Brain & Cognitive Science"},
    "VET": {"Veterinary Medicine", "VET", "Pre-Veterinary Medicine", "Veterinary Sciences"},
    "ECON": {"Economics", "ECON", "Agricultural & Consumer Economics", "Finance"},
    "PSYCH": {"Psychology", "PSYCH", "Psychological Sciences", "Psychological & Brain Sciences"},
    "ACCY": {"Accountancy", "ACCY", "Accountancy + Data Science", "Accounting"},
    "ATMS": {"Atmospheric Sciences", "ATMS", "Earth, Society & Environmental Sustainability", "Geology",
             "Geological Sciences", "Geosciences"},
    "ANTH": {"Anthropology", "ANTH"},
    "SOC": {"Sociology", "SOC", "Social Work"},
    "POLS": {"Political Science", "POLS", "Politics", "Global Studies", "Latin American Studies"},
    "COMM": {"Communication", "COMM", "Communication Studies", "Journalism", "Advertising", "Media & Cinema Studies",
             "Sports Media"},
    "LING": {"Linguistics", "LING", "Applied Linguistics", "TESOL",
             "Second Language Acquisition & Teacher Education", "SLATE"},
    "AGE": {"Agricultural & Biological Engineering", "ABE", "Agronomy", "Crop Sciences",
            "Natural Resources & Environmental Sciences"},
    "SPAN": {"Spanish", "SPAN", "Spanish, Italian & Portuguese", "SIP",
             "Hispanic Studies", "Latin American & Caribbean Studies"},
    "FREN": {"French", "FREN", "French Studies", "French & Francophone Studies"},
    "GERM": {"German", "GERM", "German Studies", "Germanics", "Germanic Languages & Literatures"},
    "EALC": {"East Asian Languages & Cultures", "EALC", "Japanese", "Chinese", "Korean"},
    "SLAV": {"Slavic Languages & Literatures", "SLAV", "Russian"},
    "CWL": {"Comparative & World Literature", "CWL", "Comparative Literature"},
    "ENGL": {"English", "ENGL", "English Literature", "Creative Writing", "Rhetoric & Composition"},
    "HIST": {"History", "HIST", "Medieval Studies"},
    "PHIL": {"Philosophy", "PHIL"},
    "REL": {"Religion", "REL", "Religious Studies"},
    "CLASS": {"Classics", "CLASS", "Classical Studies", "Classical Civilization"},
    "ART": {"Art", "Studio Art", "Fine Arts"},
    "ARTH": {"Art History", "ARTH"},
    "MUS": {"Music", "MUS", "Music Composition", "Music Education"},
    "THEA": {"Theatre", "Theater", "Theatre Arts", "Theater Arts", "Drama"},
    "CINE": {"Film", "Cinema", "Film Studies", "Cinema Studies", "Film & Media Studies", "Cinema & Media Studies"},
    "ITAL": {"Italian", "Italian Studies"},
    "JOUR": {"Journalism", "JOUR"},
    "ADV": {"Advertising", "ADV"},
    "GEOG": {"Geography", "GEOG", "Geography & GIS"},
    "GWS": {"Gender & Women's Studies", "GWS"},
    "AFRO": {"African American Studies", "AFRO"},
    "AAS": {"Asian American Studies", "AAS"},
    "LAS": {"Latina/Latino Studies", "LAS"},
    "URB": {"Urban & Regional Planning", "URB"},
}

RELATED_MAJORS = {
    "CS": ["ECE", "IS", "STAT", "MATH", "BIOE"],
    "ECE": ["CS", "PHYS", "MATH", "MECHSE", "MSE"],
    "STAT": ["CS", "IS", "MATH", "ECON"],
    "IS": ["CS", "STAT", "COMM"],
    "MATH": ["CS", "STAT", "PHYS", "ECON"],
    "PHYS": ["ECE", "MATH", "CHEME", "AE", "NPRE", "ATMS"],
    "CHEME": ["CHEM", "BIOE", "MSE", "PHYS"],
    "BIOE": ["CS", "CHEME", "BIO", "ECE"],
    "MECHSE": ["AE", "CEE", "MSE", "ECE"],
    "CEE": ["MECHSE", "ATMS", "AGE"],
    "MSE": ["CHEME", "MECHSE", "PHYS"],
    "AE": ["MECHSE", "PHYS", "ECE"],
    "IE": ["STAT", "CS", "ECON"],
    "CHEM": ["CHEME", "BIO", "PHYS"],
    "BIO": ["CHEM", "BIOE", "PSYCH", "AGE", "VET"],
    "VET": ["BIO", "AGE", "CHEM"],
    "ECON": ["STAT", "MATH", "ACCY", "IE"],
    "PSYCH": ["BIO", "SOC", "LING"],
    "ACCY": ["ECON", "IS"],
    "AGE": ["CEE", "BIO", "CHEM"],
    "COMM": ["IS", "SOC", "POLS", "JOUR", "ADV"],
    "SPAN": ["LING", "FREN", "CWL", "LAS", "ANTH", "HIST"],
    "FREN": ["LING", "SPAN", "CWL", "HIST"],
    "GERM": ["LING", "CWL", "HIST", "PHIL"],
    "EALC": ["LING", "CWL", "HIST", "ANTH"],
    "SLAV": ["LING", "CWL", "HIST"],
    "CWL": ["ENGL", "LING", "SPAN", "FREN", "GERM", "EALC", "SLAV", "PHIL"],
    "ENGL": ["CWL", "LING", "JOUR", "COMM", "PHIL", "HIST"],
    "HIST": ["POLS", "ANTH", "SOC", "CLASS", "PHIL", "REL"],
    "PHIL": ["ENGL", "HIST", "REL", "CLASS", "POLS", "CWL"],
    "REL": ["PHIL", "HIST", "CLASS", "ANTH"],
    "CLASS": ["HIST", "LING", "PHIL", "ARTH"],
    "LING": ["CS", "PSYCH", "SPAN", "FREN", "GERM", "EALC", "SLAV", "CWL", "ENGL"],
    "ART": ["ARTH", "CINE", "COMM"],
    "ARTH": ["ART", "HIST", "CLASS"],
    "MUS": ["ART", "COMM"],
    "JOUR": ["COMM", "ENGL", "POLS", "ADV"],
    "ADV": ["COMM", "JOUR", "PSYCH"],
    "GEOG": ["ATMS", "URB", "CEE", "ANTH"],
    "GWS": ["SOC", "PSYCH", "ANTH", "HIST"],
    "AFRO": ["HIST", "ANTH", "SOC", "POLS"],
    "AAS": ["HIST", "ANTH", "SOC", "EALC"],
    "LAS": ["HIST", "ANTH", "SPAN", "POLS"],
    "URB": ["CEE", "GEOG", "SOC", "POLS"],
    "POLS": ["ECON", "HIST", "SOC", "COMM"],
    "SOC": ["PSYCH", "ANTH", "POLS", "COMM", "GWS"],
    "ANTH": ["SOC", "HIST", "LING", "PSYCH"],
}


# Flattened alias→group lookup (first group wins, matching the original
# iteration order over MAJOR_GROUPS) — rebuilding the upper-cased alias sets on
# every call was ~16% of a warm rank_all.
_MAJOR_ALIAS_LOOKUP: dict[str, str] = {}
for _group, _aliases in MAJOR_GROUPS.items():
    for _alias in _aliases:
        _MAJOR_ALIAS_LOOKUP.setdefault(_alias.upper(), _group)


# Spellings that mean the same field. The taxonomy writes "Materials Science &
# Engineering"; 25 school catalogs offer "Materials Science and Engineering"
# and 433 faculty records carry that spelling, and an exact uppercase lookup
# missed every one. It matters more than a cosmetic miss, because
# MAJOR_TOPIC_KEYWORDS and RELATED_MAJORS are BOTH keyed on the result — so an
# unrecognized major gets no topic steer AND no related-field fallback, which
# is the one case the fallback exists for. 52.8% of the 5,024 entries the
# product's own dropdowns offer resolved to nothing.
_MAJOR_LEAD_IN_RE = re.compile(
    r"^(?:the\s+)?(?:department|school|division|college|program)\s+(?:of|in)\s+", re.IGNORECASE
)


def _major_lookup_keys(major_upper: str) -> list[str]:
    """The spellings of ``major_upper`` worth trying, most literal first."""
    keys = [major_upper]
    stripped = _MAJOR_LEAD_IN_RE.sub("", major_upper).strip()
    for base in ([stripped] if stripped != major_upper else []) + [major_upper]:
        for swapped in (base.replace(" AND ", " & "), base.replace(" & ", " AND ")):
            keys.append(swapped)
            words = swapped.split()
            # A trailing plural on the LAST word only, in both directions: the
            # taxonomy says "Animal Sciences" and the catalogs offer "Animal
            # Science". Never folded mid-phrase, so "Sciences and Engineering"
            # keeps its first word.
            if words and len(words[-1]) > 3:
                last = words[-1]
                folded = last[:-1] if last.endswith("S") else last + "S"
                keys.append(" ".join(words[:-1] + [folded]))
    return keys


@lru_cache(maxsize=4096)
def _normalize_major(major: str) -> str:
    major_upper = major.upper().strip()
    exact = _MAJOR_ALIAS_LOOKUP.get(major_upper)
    if exact is not None:
        return exact
    for key in _major_lookup_keys(major_upper):
        group = _MAJOR_ALIAS_LOOKUP.get(key)
        if group is not None:
            return group
    return major_upper


# "Business: Finance, Investment, and Banking", "Philosophy-Neuroscience-Psychology",
# and the em dash of "Mathematics\u2014Computer Science".
_MAJOR_JOIN_RE = re.compile("[,+/&():\u2013\u2014-]|\\bAND\\b|\\bWITH\\b")
_NAME_MARKS_RE = re.compile("[,/:\u2013\u2014-]")
# One in fifteen departments is named after someone: "Elmore Family School of
# Electrical & Computer Engineering", "D'Amore-McKim School of Business". Not
# "Architecture (College of Environmental Design)", which names its college.
_NAMED_LEAD_IN_RE = re.compile(
    r"^(?:[^(/:,\u2013\u2014]{1,60}?\s)?(?:department|school|division|college|program)\s+(?:of|in|for)\s+(?:the\s+)?",
    re.IGNORECASE,
)
# No field by themselves at the end of a joint name: "Optical Sciences and
# Engineering", "Construction Science and Management", "Languages and Literature".
_SHARED_NOUNS = frozenset({
    "SCIENCE", "SCIENCES", "ENGINEERING", "TECHNOLOGY", "MANAGEMENT", "POLICY", "LITERATURE", "LITERATURES",
})
_NAME_TAIL_RE = re.compile(r"(?:\s(?:DEPARTMENT|PROGRAM))?(?:\s\([^()]*\))?$")
# "School of Medicine \u2014 Neurology", "Daniels School of Business - Finance".
_SCHOOL_BEFORE_RE = re.compile(r"^.*?\s[\u2014-]\s")


@lru_cache(maxsize=16384)
def _plain_name(name: str, lead_in: re.Pattern[str] = _MAJOR_LEAD_IN_RE) -> str:
    return " ".join(_NAME_MARKS_RE.sub(" ", lead_in.sub("", name).upper().replace("&", " AND ")).split())


@lru_cache(maxsize=16384)
def _major_name(major: str) -> str:
    """A major or a department by its name alone: "Department of Earth,
    Atmospheric & Planetary Sciences" is the major "Earth, Atmospheric, and
    Planetary Sciences", and "Nursing (BSN)" is "Nursing"."""
    return _NAME_TAIL_RE.sub("", _plain_name(major, _NAMED_LEAD_IN_RE))


@lru_cache(maxsize=16384)
def _joined_names(major: str) -> frozenset[str]:
    """The name of a major or a department and of each field it joins: "Dance"
    is one of "Department of Theatre and Dance", "Marketing" of "Business:
    Marketing"."""
    parts = map(_major_name, _MAJOR_JOIN_RE.split(_NAMED_LEAD_IN_RE.sub("", major).upper()))
    return frozenset((_major_name(major), *(part for part in parts if part and part not in _SHARED_NOUNS)))


def _department_name(opportunity: dict) -> str:
    """The department's own name, without the school's where that stands before
    it: a professor of "School of Music, Theatre and Dance \u2014 Music" is none
    of theatre."""
    return _SCHOOL_BEFORE_RE.sub("", str(opportunity.get("department") or ""))


@lru_cache(maxsize=4096)
def _major_fields(major: str) -> tuple[str, ...]:
    """The groups a student's major counts as. A name the table does not have
    also counts as each field it joins: Berkeley's "Electrical Engineering and
    Computer Sciences", "Statistics and Machine Learning", "Physics with
    Specialization in Astrophysics", "Computer Science: Computer Game Design".
    One it has keeps the group it is filed under: with "Accountancy + Data
    Science" split, the first 20 rows of a student who typed nothing held no
    accountant."""
    name = " ".join(major.upper().split())
    group = _normalize_major(name)
    if group != name:
        return (group,)
    # One word by itself only as the table has it: the "Arts" of "Arts and
    # Sciences" are not its "Art".
    joined = (
        _normalize_major(part) if " " in part else _MAJOR_ALIAS_LOOKUP.get(part)
        for part in map(str.strip, _MAJOR_JOIN_RE.split(name))
    )
    return tuple(dict.fromkeys((group, *(part for part in joined if part in MAJOR_GROUPS))))


_STEM_MAJORS = frozenset({
    "CS", "ECE", "STAT", "IS", "MATH", "PHYS", "CHEME", "BIOE", "MECHSE",
    "CEE", "MSE", "AE", "IE", "NPRE", "CHEM", "BIO", "VET", "ATMS", "AGE",
})
_HUMANITIES_MAJORS = frozenset({
    "SPAN", "ENGL", "LING", "HIST", "PHIL", "REL", "CLASS", "FREN", "GERM",
    "EALC", "SLAV", "SAME", "CWL", "TESOL", "ART", "ARTH", "MUS", "DANC",
    "THEA", "CINE", "COMM", "JOUR", "ADV",
})
_SOCIAL_SCIENCE_MAJORS = frozenset({
    "PSYCH", "SOC", "ANTH", "POLS", "ECON", "GEOG", "GWS", "AFRO", "AAS",
    "LAS", "URB",
})

# Major → field-typical research keywords. Keyed by the normalized major group
# (`_normalize_major` output). Every token here is verified to exist in the
# corpus keyword vocabulary so the bridge actually has inventory to surface — a
# token with zero corpus presence would be dead weight. Groups with no corpus
# inventory (most humanities) are intentionally omitted: they fall back through
# RELATED_MAJORS, and if that is also empty the student simply gets no implicit
# steer (pure generic quality, unchanged). This is data, not policy.
MAJOR_TOPIC_KEYWORDS: dict[str, list[str]] = {
    "CS": ["machine learning", "artificial intelligence", "software engineering", "data science",
           "computer vision", "natural language processing", "algorithms", "robotics", "deep learning",
           "distributed systems", "cybersecurity", "human-computer interaction"],
    "ECE": ["embedded systems", "hardware", "signal processing", "circuits", "integrated circuits",
            "control systems", "photonics", "power systems", "semiconductor", "networks", "robotics"],
    "STAT": ["statistics", "data science", "machine learning", "optimization", "quantitative finance",
             "causal inference"],
    "IS": ["information science", "data science", "machine learning", "human-computer interaction"],
    "MATH": ["mathematics", "optimization", "statistics", "machine learning", "algorithms"],
    "PHYS": ["physics", "condensed matter physics", "quantum", "photonics", "nanotechnology",
             "astrophysics", "applied physics", "astronomy"],
    "CHEME": ["chemistry", "materials science", "catalysis", "polymer", "drug discovery"],
    "BIOE": ["bioengineering", "computational biology", "neuroscience", "bioinformatics", "biomedical"],
    "MECHSE": ["robotics", "materials science", "control systems"],
    "CEE": ["civil engineering", "environmental sciences", "transportation", "structural engineering",
            "sustainability", "renewable energy"],
    "MSE": ["materials science", "nanotechnology", "condensed matter physics", "polymer", "semiconductor"],
    "AE": ["autonomous systems", "robotics", "control systems"],
    "IE": ["optimization", "operations research", "statistics"],
    "NPRE": ["renewable energy", "materials science", "physics"],
    "CHEM": ["chemistry", "organic chemistry", "physical chemistry", "materials science", "catalysis",
             "spectroscopy", "drug discovery"],
    "BIO": ["integrative biology", "molecular biology", "computational biology", "neuroscience",
            "genomics", "ecology", "bioinformatics", "animal sciences"],
    "VET": ["animal sciences", "integrative biology", "molecular biology", "neuroscience", "genomics",
            "ecology"],
    "ECON": ["economics", "quantitative finance", "statistics", "optimization"],
    "ACCY": ["accounting", "quantitative finance", "economics"],
    "PSYCH": ["psychology", "neuroscience"],
    "ATMS": ["climate", "atmospheric sciences", "remote sensing", "environmental sciences", "geology"],
    "AGE": ["crop sciences", "food science", "animal sciences", "ecology", "sustainability"],
    "LING": ["linguistics", "natural language processing"],
    # "political science" by itself met every summer program that says "science".
    "POLS": ["political science", "public policy", "international relations", "political economy",
             "comparative politics", "american politics"],
    "ANTH": ["anthropology"],
    "COMM": ["communication", "communications"],
    "HIST": ["history"],
}

# College → opportunity-`department` substring stems. Opportunities carry no
# usable `college` field (only 26 records), but ~54% carry a free-text
# `department`, so the student's college becomes a signal via stem matching.
# Stems are lowercase and chosen to match the real corpus department strings
# (e.g. "engineering" matches both "Electrical & Computer Engineering" and UCB's
# "Electrical Engineering and Computer Sciences" — sidestepping wording drift).
# Keyed by the frontend college display string (frontend/src/lib/colleges.ts).
COLLEGE_DEPARTMENT_SIGNALS: dict[str, list[str]] = {
    "Grainger College of Engineering": [
        "engineering", "computer scien", "computing", "siebel", "electrical",
        "mechanical", "aerospace", "bioengineering", "materials", "nuclear",
    ],
    "Liberal Arts & Sciences (LAS)": [
        "physics", "chemistr", "statistic", "mathematic", "molecular & cellular",
        "integrative biology", "psycholog", "econom", "linguistic", "english",
        "histor", "philosoph", "political science", "anthropolog", "sociolog",
        "astronom", "atmospheric", "earth science", "communication",
    ],
    "College of ACES": [
        "crop science", "animal science", "food science", "natural resources",
        "agricultur", "nutrition",
    ],
    "College of Veterinary Medicine": [
        "animal science", "molecular & cellular", "integrative biology",
        "pathobiolog", "comparative bio", "veterinary",
    ],
    "School of Information Sciences (iSchool)": ["information science"],
    "Gies College of Business": ["econom", "business", "finance", "accountan"],
    "College of Fine & Applied Arts": [
        "music", "art", "architecture", "theatre", "dance", "landscape", "urban",
    ],
    "College of Media": ["journalism", "advertising", "media"],
    "College of Education": ["education", "curriculum"],
    "College of Applied Health Sciences": [
        "kinesiology", "health", "speech", "recreation",
    ],
    "School of Social Work": ["social work"],
}

# The colleges every other school catalog offers (frontend/src/lib/catalogs/*.ts)
# get their stems from the fields their departments cover. Each stem below is
# matched like the UIUC ones and reaches at least one of the 2,268 distinct
# department strings on the committed corpus. Stems that reached another field's
# departments were dropped or narrowed: "family" is in five engineering
# departments' donor names, "labor" is inside "laboratory", "language" reached
# CMU's Language Technologies Institute, "international" and "global" reached
# 247 faculty in language and literature departments, and "management" reached
# 571 outside business schools, mostly in environmental science, recreation,
# hospitality, construction and industrial engineering departments. The same
# held for words a science shares with engineering: "environment" reached 2,222
# faculty in civil, chemical and environmental engineering, "biolog" 702 in
# chemical and biological engineering, "construction" 289 in civil engineering.
# "ecology" reached the 85 faculty of human ecology and "patholog" the 232 of
# plant pathology. An engineering department an agriculture college shares
# (biological systems engineering at Nebraska, Virginia Tech and Wisconsin,
# biological and environmental engineering at Cornell) is named outright.
_ECOLOGY = (
    "ecology and", "ecology &", "ecology, evolution", "& ecology", "of ecology",
    "wildlife ecology", "applied ecology", "community ecology",
)
_BIOLOGY = ("biology", "biological scien")
_OCEAN = ("oceanograph", "oceanic", "oceans", "ocean scien", "ocean and")
_FIELD_DEPARTMENT_STEMS: dict[str, tuple[str, ...]] = {
    "engineering": (
        "engineering", "computer scien", "computing", "electrical", "mechanical", "aerospace",
        "materials", "nuclear", "robotic",
    ),
    "computing": (
        "computer scien", "computing", "informatics", "information scien", "data scien",
        "cybersecurity", "software",
    ),
    "data_science": ("data scien", "statistic", "computer scien", "computing", "informatics"),
    "information": ("information", "informatics", "library"),
    "natural_sciences": (
        "physics", "chemistr", *_BIOLOGY, "mathematic", "statistic", "astronom", "neuroscien",
        "geolog", "geoscien", "earth", "atmospheric", *_OCEAN, "planetary", "genetic", *_ECOLOGY,
        "life scien", "biosci", "molecular sci",
    ),
    "life_sciences": (
        *_BIOLOGY, "genetic", "neuroscien", "physiolog", "life scien", "biosci", *_ECOLOGY,
        "biochemistr", "biophysic", "molecular sci",
    ),
    "chemistry": ("chemistr", "chemical"),
    "social_sciences": (
        "econom", "psycholog", "sociolog", "anthropolog", "politic", "government", "linguistic",
        "geograph", "international relations", "international affairs", "international studies",
        "international politics", "international and", "cognitive scien", "communication",
        "criminolog", "brain",
    ),
    "humanities": (
        "english", "histor", "philosoph", "literatur", "languages", "language and literature",
        "language, culture", "classic", "religio", "theolog", "writing", "rhetoric", "humanities",
        "linguistic", "french", "spanish", "german", "italian", "romance", "slavic", "hispanic",
        "portuguese", "east asian", "near eastern", "middle east", "africana", "african american",
        "american studies", "judaic", "jewish", "cultures",
    ),
    "arts": (
        "art", "music", "theatre", "theater", "dance", "film", "cinema", "drama", "visual",
        "performing",
    ),
    "music": ("music",),
    "theater_film": (
        "theatre", "theater", "film", "cinema", "television", "drama", "dance", "performing",
    ),
    "dance": ("dance",),
    "business": (
        "business", "econom", "finance", "accountan", "accounting", "school of management",
        "college of management", "department of management", "management department",
        "management and organization", "operations management", "risk management",
        "management information", "information management", "international management",
        "marketing", "commerce", "entrepreneur", "supply chain", "real estate", "insurance",
    ),
    "education": ("education", "curriculum", "teaching"),
    "human_development": (
        "human development", "family stud", "family scien", "family and consumer",
        "family dynamics", "human ecology", "consumer", "nutrition", "child",
    ),
    "nursing": ("nursing",),
    "public_health": (
        "public health", "epidemiolog", "biostatistic", "global health", "environmental health",
        "health policy", "population health", "health behavior", "health promotion",
    ),
    "health_sciences": (
        "health", "kinesiolog", "rehabilitation", "nutrition", "exercise", "speech", "hearing",
        "communication disorders", "communication sciences", "physical therapy",
        "occupational therapy", "recreation",
    ),
    "medicine": (
        "medicine", "medical", "department of pathology", "physiolog", "pharmacolog",
        "immunolog", "surgery", "biomedical",
    ),
    "pharmacy": ("pharmac",),
    "dentistry": ("dental",),
    "veterinary": ("veterinary", "animal", "pathobiolog", "comparative bio"),
    "agriculture": (
        "agricultur", "crop", "animal", "food", "plant", "soil", "horticultur", "agronom",
        "entomolog", "forestry", "natural resources", "nutrition", "dairy", "poultry", "wildlife",
        "fisheries", "biological systems engineering", "biological & environmental engineering",
    ),
    "environment": (
        "environmental scien", "environmental stud", "environmental affairs",
        "environmental conservation", "environmental policy", "environmental social",
        "environmental analysis", "environmental biolog", "environmental toxicolog",
        "the environment", "earth", "geolog", "geoscien", "geograph", "atmospheric", *_OCEAN,
        "marine", "climate", "sustainability", "sustainable biomaterials",
        "sustainable development", *_ECOLOGY, "planetary", "forest", "natural resources",
        "wildlife", "fisheries", "meteorolog",
    ),
    "architecture_planning": (
        "architecture", "planning", "urban studies", "urban planning", "landscape", "design",
        "construction science", "construction management", "school of construction",
        "building construction", "preservation", "real estate",
    ),
    "communication_media": (
        "journalism", "advertising", "media", "communication", "public relations", "broadcast",
        "film", "television",
    ),
    "social_work": ("social work", "social welfare"),
    "law": ("law", "legal"),
    "public_policy": (
        "policy", "public affairs", "public administration", "public service", "government",
        "politic", "international relations", "international affairs", "international studies",
        "international politics", "international and", "global affairs", "global studies",
        "global policy", "global development", "global integrative", "diplomacy",
        "foreign service",
    ),
    "labor_relations": (
        "labor relations", "labor and employment", "employment relations", "human resource",
    ),
    "hospitality": ("hospitality", "tourism"),
    "criminology": ("criminolog", "criminal justice", "forensic"),
    "gerontology": ("gerontolog", "longevity"),
    "textiles": ("textile", "apparel", "fashion"),
}

# An arts-and-sciences college is the umbrella over these. Engineering, medicine,
# business and the professional schools are the colleges it is not.
_ARTS_AND_SCIENCES = ("arts", "humanities", "natural_sciences", "social_sciences")

# Each catalog college outside UIUC, by the fields of the majors its catalog lists.
# Keyed by name and never by home school: the names repeat ("College of
# Engineering" is a college at 30 schools), and a JHU engineer browsing other
# schools is still an engineer. A name UIUC shares ("College of Education",
# "School of Social Work", "College of Veterinary Medicine") is not listed here,
# so it keeps the stems chosen for UIUC above. Seven catalog colleges are not
# listed either, because their majors share no field (continuing studies,
# interdisciplinary programs): any stems there would only favour whatever field
# they happened to name.
_COLLEGE_FIELDS: dict[str, tuple[str, ...]] = {
    "A. James Clark School of Engineering": ("engineering",),
    "Alfred Lerner College of Business & Economics": ("business",),
    "Annenberg School for Communication and Journalism": ("communication_media",),
    "Arts": ("arts",),
    "Arts & Humanities Collegiate Division": ("arts", "humanities"),
    "Arts & Sciences": _ARTS_AND_SCIENCES,
    "Arts Division": ("arts",),
    "Arts and Humanities": ("arts", "humanities"),
    "Baskin School of Engineering": ("engineering",),
    "Bellini College of Artificial Intelligence, Cybersecurity and Computing": ("computing",),
    "Bienen School of Music": ("music",),
    "Biological Sciences Collegiate Division": ("life_sciences",),
    "Blair School of Music": ("music",),
    "Bloomberg School of Public Health": ("public_health",),
    "Bourns College of Engineering": ("engineering",),
    "Bouvé College of Health Sciences": ("health_sciences", "nursing", "pharmacy"),
    "Bowers College of Computing and Information Science": (
        "computing", "information", "data_science",
    ),
    "Brooks School of Public Policy": ("public_policy",),
    "Bush School of Government and Public Service": ("public_policy",),
    "C.T. Bauer College of Business": ("business",),
    "Carey Business School": ("business",),
    "Carl H. Lindner College of Business": ("business",),
    "Carlson School of Management (CSOM)": ("business", "labor_relations"),
    "Carroll School of Management": ("business",),
    "Case School of Engineering": ("engineering",),
    "Charles V. Schaefer, Jr. School of Engineering and Science": (
        "engineering", "natural_sciences",
    ),
    "Charlie Dunlop School of Biological Sciences": ("life_sciences",),
    "Claire Trevor School of the Arts": ("arts",),
    "Cockrell School of Engineering": ("engineering",),
    "College of Agricultural Sciences": ("agriculture",),
    "College of Agricultural Sciences and Natural Resources": ("agriculture", "environment"),
    "College of Agricultural and Environmental Sciences": ("agriculture", "environment"),
    "College of Agricultural and Life Sciences": ("agriculture", "life_sciences"),
    "College of Agriculture": ("agriculture",),
    "College of Agriculture & Life Sciences": ("agriculture", "life_sciences", "environment"),
    "College of Agriculture & Natural Resources": ("agriculture", "environment"),
    "College of Agriculture and Life Sciences": ("agriculture", "life_sciences"),
    "College of Agriculture and Natural Resources": ("agriculture", "environment"),
    "College of Agriculture, Food and Environment": ("agriculture", "environment"),
    "College of Agriculture, Forestry and Life Sciences": (
        "agriculture", "life_sciences", "environment",
    ),
    "College of Agriculture, Health and Natural Resources": (
        "agriculture", "environment", "health_sciences",
    ),
    "College of Agriculture, Life and Environmental Sciences": (
        "agriculture", "life_sciences", "environment",
    ),
    "College of Architecture & Design": ("architecture_planning",),
    "College of Architecture, Art, and Planning": ("architecture_planning", "arts"),
    "College of Architecture, Arts and Humanities": ("architecture_planning", "arts", "humanities"),
    "College of Architecture, Arts, and Design": ("architecture_planning", "arts"),
    "College of Architecture, Planning and Landscape Architecture": ("architecture_planning",),
    "College of Art & Design": ("arts", "architecture_planning"),
    "College of Arts & Sciences": _ARTS_AND_SCIENCES,
    "College of Arts and Architecture": ("arts", "architecture_planning"),
    "College of Arts and Humanities": ("arts", "humanities"),
    "College of Arts and Letters": ("arts", "humanities", "social_sciences"),
    "College of Arts and Science": _ARTS_AND_SCIENCES,
    "College of Arts and Sciences": _ARTS_AND_SCIENCES,
    "College of Arts, Media and Design": ("arts", "communication_media", "architecture_planning"),
    "College of Behavioral and Community Sciences": (
        "social_sciences", "social_work", "criminology", "health_sciences",
    ),
    "College of Behavioral and Social Sciences": ("social_sciences", "criminology"),
    "College of Behavioral, Social and Health Sciences": (
        "social_sciences", "health_sciences", "nursing",
    ),
    "College of Biological Sciences": ("life_sciences",),
    "College of Biological Sciences (CBS)": ("life_sciences",),
    "College of Built Environments": ("architecture_planning",),
    "College of Business": ("business",),
    "College of Business Administration": ("business",),
    "College of Chemistry": ("chemistry",),
    "College of Communication": ("communication_media",),
    "College of Communication & Information": ("communication_media", "information"),
    "College of Communication Arts and Sciences": ("communication_media",),
    "College of Communication and Information": ("communication_media", "information"),
    "College of Communication, Media, Design and Information": (
        "communication_media", "information", "architecture_planning",
    ),
    "College of Computer, Mathematical, and Natural Sciences": ("computing", "natural_sciences"),
    "College of Computing": ("computing",),
    "College of Computing & Informatics": ("computing", "information"),
    "College of Computing, Data Science, and Society": ("computing", "data_science"),
    "College of Creative Studies": ("natural_sciences", "arts", "humanities"),
    "College of Criminology and Criminal Justice": ("criminology",),
    "College of Dentistry": ("dentistry",),
    "College of Design": ("arts", "architecture_planning"),
    "College of Design (CDes)": ("arts", "architecture_planning", "textiles"),
    "College of Design, Architecture, Art, and Planning": ("arts", "architecture_planning"),
    "College of Design, Construction and Planning / Rinker School": ("architecture_planning",),
    "College of Earth and Mineral Sciences": ("environment", "engineering"),
    "College of Earth, Ocean and Environment": ("environment",),
    "College of Earth, Ocean, and Atmospheric Sciences": ("environment",),
    "College of Education & Human Development (CEHD)": (
        "education", "human_development", "health_sciences",
    ),
    "College of Education and Human Ecology": ("education", "human_development"),
    "College of Education, Criminal Justice, and Human Services": ("education", "criminology"),
    "College of Education, Health & Human Sciences": (
        "education", "health_sciences", "human_development",
    ),
    "College of Education, Health, and Human Sciences": (
        "education", "health_sciences", "human_development",
    ),
    "College of Emerging and Collaborative Studies": ("data_science",),
    "College of Engineering": ("engineering",),
    "College of Engineering and Applied Science": ("engineering",),
    "College of Engineering and Applied Sciences": ("engineering",),
    "College of Engineering and Computer Science": ("engineering", "computing"),
    "College of Engineering, Computing and Applied Sciences": ("engineering", "computing"),
    "College of Environment and Design": ("architecture_planning", "environment"),
    "College of Environmental Design": ("architecture_planning",),
    "College of Family and Consumer Sciences": ("human_development", "textiles"),
    "College of Fine Arts": ("arts",),
    "College of Food, Agricultural & Natural Resource Sciences (CFANS)": (
        "agriculture", "environment",
    ),
    "College of Food, Agricultural, and Environmental Sciences": ("agriculture", "environment"),
    "College of Global Futures": ("environment",),
    "College of Health": ("public_health",),
    "College of Health Professions and Sciences": ("health_sciences",),
    "College of Health Sciences": ("health_sciences", "nursing"),
    "College of Health Solutions": ("health_sciences", "public_health"),
    "College of Health and Human Development": (
        "health_sciences", "human_development", "hospitality",
    ),
    "College of Health and Human Performance": ("health_sciences", "hospitality"),
    "College of Health and Human Sciences": ("health_sciences", "human_development"),
    "College of Human Ecology": ("human_development", "public_health", "textiles"),
    "College of Humanities": ("humanities",),
    "College of Humanities & Fine Arts": ("humanities", "arts"),
    "College of Humanities & Social Sciences": ("humanities", "social_sciences"),
    "College of Humanities and Social Sciences": ("humanities", "social_sciences"),
    "College of Humanities, Arts, and Social Sciences": ("humanities", "arts", "social_sciences"),
    "College of Information": ("information",),
    "College of Information Science": ("information", "data_science"),
    "College of Information Sciences and Technology": ("information", "computing"),
    "College of Journalism and Communications": ("communication_media",),
    "College of Journalism and Mass Communications": ("communication_media",),
    "College of Letters & Science": _ARTS_AND_SCIENCES,
    "College of Letters and Science": _ARTS_AND_SCIENCES,
    "College of Liberal Arts": ("humanities", "social_sciences", "arts"),
    "College of Liberal Arts (CLA)": ("humanities", "social_sciences", "arts"),
    "College of Liberal Arts and Human Sciences": (
        "humanities", "social_sciences", "human_development",
    ),
    "College of Liberal Arts and Sciences": _ARTS_AND_SCIENCES,
    "College of Liberal Arts and Social Sciences": ("humanities", "social_sciences"),
    "College of Literature, Science, and the Arts (LSA)": _ARTS_AND_SCIENCES,
    "College of Medicine": ("medicine", "life_sciences"),
    "College of Medicine — School of Health and Rehabilitation Sciences": (
        "medicine", "health_sciences",
    ),
    "College of Music": ("music",),
    "College of Natural Resources": ("environment",),
    "College of Natural Resources and Environment": ("environment",),
    "College of Natural Science": ("natural_sciences",),
    "College of Natural Sciences": ("natural_sciences", "computing"),
    "College of Natural Sciences and Mathematics": ("natural_sciences", "computing"),
    "College of Natural and Agricultural Sciences": ("natural_sciences", "agriculture"),
    "College of Nursing": ("nursing",),
    "College of Nursing and Health Professions": ("nursing", "health_sciences"),
    "College of Pharmacy": ("pharmacy",),
    "College of Public Health": ("public_health",),
    "College of Public Health and Health Professions": ("public_health", "health_sciences"),
    "College of Science": ("natural_sciences",),
    "College of Science & Engineering (CSE)": ("engineering", "natural_sciences"),
    "College of Sciences": ("natural_sciences",),
    "College of Social & Behavioral Sciences": ("social_sciences",),
    "College of Social Science": ("social_sciences", "criminology"),
    "College of Social Sciences and Humanities": ("social_sciences", "humanities"),
    "College of Social Sciences and Public Policy": ("social_sciences", "public_policy"),
    "College of Social Work": ("social_work",),
    "College of Social and Behavioral Science": ("social_sciences",),
    "College of Social and Behavioral Sciences": ("social_sciences", "humanities"),
    "College of the Arts": ("arts",),
    "College of the Coast & Environment": ("environment",),
    "College of the Environment": ("environment",),
    "College of the Liberal Arts": ("humanities", "social_sciences"),
    "Columbia College": _ARTS_AND_SCIENCES,
    "Connell School of Nursing": ("nursing",),
    "Cullen College of Engineering": ("engineering",),
    "D'Amore-McKim School of Business": ("business",),
    "Daniel J. Evans School of Public Policy & Governance": ("public_policy",),
    "David Eccles School of Business": ("business",),
    "Dietrich College of Humanities and Social Sciences": (
        "humanities", "social_sciences", "data_science",
    ),
    "Division of Arts": ("arts",),
    "Division of Arts and Humanities": ("arts", "humanities"),
    "Division of Biology and Biological Engineering": ("life_sciences",),
    "Division of Chemistry and Chemical Engineering": ("chemistry",),
    "Division of Engineering and Applied Science": ("engineering",),
    "Division of Geological and Planetary Sciences": ("environment",),
    "Division of Humanities": ("humanities",),
    "Division of Interdisciplinary Studies": ("humanities",),
    "Division of Natural Sciences and Engineering": ("natural_sciences", "engineering"),
    "Division of Natural Sciences and Mathematics": ("natural_sciences",),
    "Division of Physics, Mathematics and Astronomy": ("natural_sciences",),
    "Division of Science and Mathematics": ("natural_sciences",),
    "Division of Social Sciences": ("social_sciences",),
    "Division of the Arts": ("arts",),
    "Division of the Humanities and Social Sciences": ("humanities", "social_sciences"),
    "Donald Bren School of Information and Computer Sciences": ("computing", "information"),
    "Donald P. Bellisario College of Communications": ("communication_media",),
    "Dornsife College of Letters, Arts and Sciences": _ARTS_AND_SCIENCES,
    "E. J. Ourso College of Business": ("business",),
    "Eastman School of Music": ("music",),
    "Eberly College of Science": ("natural_sciences",),
    "Edson College of Nursing and Health Innovation": ("nursing", "health_sciences"),
    "Edward J. Bloustein School of Planning and Public Policy": (
        "architecture_planning", "public_policy", "public_health",
    ),
    "Elaine Marieb College of Nursing": ("nursing",),
    "Eli Broad College of Business": ("business",),
    "Eller College of Management": ("business",),
    "Emory College of Arts and Sciences": _ARTS_AND_SCIENCES,
    "Erik Jonsson School of Engineering and Computer Science": ("engineering", "computing"),
    "Ernest Mario School of Pharmacy": ("pharmacy",),
    "FAMU-FSU College of Engineering": ("engineering",),
    "Faculty of Computing & Data Sciences": ("computing", "data_science"),
    "Fielding School of Public Health": ("public_health",),
    "Fine Arts": ("arts",),
    "Fisher College of Business": ("business",),
    "Ford School of Public Policy": ("public_policy",),
    "Frances Payne Bolton School of Nursing": ("nursing",),
    "Frank Batten School of Leadership and Public Policy": ("public_policy",),
    "Franklin College of Arts and Sciences": _ARTS_AND_SCIENCES,
    "Frost School of Music": ("music",),
    "Fu Foundation School of Engineering and Applied Science": ("engineering",),
    "Gatton College of Business and Economics": ("business",),
    "George R. Brown School of Engineering and Computing": ("engineering", "computing"),
    "Gerald D. Hines College of Architecture and Design": ("architecture_planning",),
    "Goizueta Business School": ("business",),
    "Grady College of Journalism and Mass Communication": ("communication_media",),
    "Haas School of Business": ("business",),
    "Hajim School of Engineering & Applied Sciences": ("engineering",),
    "Halıcıoğlu Data Science Institute": ("data_science",),
    "Harry W. Bass Jr. School of Arts, Humanities, and Technology": ("arts", "humanities"),
    "Haslam College of Business": ("business",),
    "Heavener School of Business / Fisher School of Accounting": ("business",),
    "Herb Alpert School of Music": ("music",),
    "Herberger Institute for Design and the Arts": ("arts", "architecture_planning"),
    "Herbert College of Agriculture": ("agriculture",),
    "Herbert Wertheim College of Engineering": ("engineering",),
    "Herbert Wertheim School of Public Health": ("public_health",),
    "Hillier College of Architecture and Design": ("architecture_planning",),
    "Hixson-Lied College of Fine and Performing Arts": ("arts",),
    "Humanities": ("humanities",),
    "Humanities and Arts": ("humanities", "arts"),
    "Information School": ("information",),
    "Ira A. Fulton Schools of Engineering": ("engineering",),
    "Irma Lerma Rangel College of Pharmacy": ("pharmacy",),
    "Isenberg School of Management": ("business", "hospitality"),
    "Ivan Allen College of Liberal Arts": ("humanities", "social_sciences", "public_policy"),
    "Ivy College of Business": ("business",),
    "Jackson School of Geosciences": ("environment",),
    "Jacobs School of Engineering": ("engineering",),
    "Jacobs School of Music": ("music",),
    "Joe C. Wen School of Nursing": ("nursing",),
    "Joe C. Wen School of Population and Public Health": ("public_health",),
    "John A. Paulson School of Engineering and Applied Sciences": ("engineering",),
    "John Glenn College of Public Affairs": ("public_policy",),
    "Jordan Hu College of Science and Liberal Arts": _ARTS_AND_SCIENCES,
    "Kathrine G. McGovern College of the Arts": ("arts",),
    "Kaufman School of Dance": ("dance",),
    "Kelley School of Business": ("business",),
    "Kenneth P. Dietrich School of Arts and Sciences": _ARTS_AND_SCIENCES,
    "Keough School of Global Affairs": ("public_policy",),
    "Khoury College of Computer Sciences": ("computing",),
    "Krieger School of Arts and Sciences": _ARTS_AND_SCIENCES,
    "Lally School of Management": ("business",),
    "LeBow College of Business": ("business",),
    "Leeds School of Business": ("business",),
    "Leonard Davis School of Gerontology": ("gerontology", "human_development"),
    "Leonard N. Stern School of Business": ("business",),
    "Life & Medical Sciences": ("life_sciences", "medicine"),
    "Luddy School of Informatics, Computing, and Engineering": (
        "computing", "information", "engineering",
    ),
    "Luskin School of Public Affairs": ("public_policy",),
    "Lynch School of Education and Human Development": ("education", "human_development"),
    "Lyndon B. Johnson School of Public Affairs": ("public_policy",),
    "Mann School of Pharmacy and Pharmaceutical Sciences": ("pharmacy",),
    "Manning College of Information & Computer Sciences": ("computing", "information"),
    "Manship School of Mass Communication": ("communication_media",),
    "Marsal Family School of Education": ("education",),
    "Marshall School of Business": ("business",),
    "Martin J. Whitman School of Management": ("business",),
    "Martin Tuchman School of Management": ("business",),
    "Mary Frances Early College of Education": ("education", "health_sciences"),
    "Mary Lou Fulton Teachers College": ("education",),
    "Mason Gross School of the Arts": ("arts",),
    "Mathematics and Natural Sciences": ("natural_sciences",),
    "Maxwell School of Citizenship and Public Affairs": ("public_policy", "social_sciences"),
    "Mays Business School": ("business",),
    "McCormick School of Engineering and Applied Science": ("engineering",),
    "McDonough School of Business": ("business",),
    "McIntire School of Commerce": ("business",),
    "McKelvey School of Engineering": ("engineering",),
    "Medill School of Journalism": ("communication_media",),
    "Mel and Enid Zuckerman College of Public Health": ("public_health",),
    "Mellon College of Science": ("natural_sciences",),
    "Mendoza College of Business": ("business",),
    "Miami Herbert Business School": ("business",),
    "Michael G. Foster School of Business": ("business",),
    "Mitchell E. Daniels, Jr. School of Business": ("business",),
    "Moody College of Communication": ("communication_media",),
    "Morrissey College of Arts and Sciences": _ARTS_AND_SCIENCES,
    "Muma College of Business": ("business",),
    "Natalie L. Haslam College of Music": ("music",),
    "Natural Sciences": ("natural_sciences",),
    "Natural Sciences & Mathematics": ("natural_sciences",),
    "Natural Sciences and Mathematics": ("natural_sciences",),
    "Naveen Jindal School of Management": ("business",),
    "Neag School of Education": ("education",),
    "Nell Hodgson Woodruff School of Nursing": ("nursing",),
    "Newark College of Engineering": ("engineering",),
    "O'Neill School of Public and Environmental Affairs": ("public_policy", "environment"),
    "Odum School of Ecology": ("environment",),
    "Olin Business School": ("business",),
    "P.C. Rossin College of Engineering and Applied Science": ("engineering",),
    "Pamplin College of Business": ("business",),
    "Pardee School of Global Studies": ("public_policy",),
    "Peabody College of Education and Human Development": ("education", "human_development"),
    "Peabody Institute": ("music",),
    "Philip Merrill College of Journalism": ("communication_media",),
    "Physical Sciences": ("natural_sciences",),
    "Physical Sciences Collegiate Division": ("natural_sciences", "computing"),
    "Physical and Biological Sciences": ("natural_sciences",),
    "Poole College of Management": ("business",),
    "Pratt School of Engineering": ("engineering",),
    "Price School of Public Policy": ("public_policy", "architecture_planning"),
    "Pritzker School of Law": ("law",),
    "Purdue Polytechnic Institute": ("engineering", "computing"),
    "Questrom School of Business": ("business",),
    "Rausser College of Natural Resources": ("environment", "life_sciences"),
    "Red McCombs School of Business": ("business",),
    "Riccio College of Engineering": ("engineering",),
    "Robert H. Smith School of Business": ("business",),
    "Robert Mehrabian College of Engineering": ("engineering",),
    "Rosen College of Hospitality Management": ("hospitality",),
    "Rosenstiel School of Marine, Atmospheric, and Earth Science": ("environment",),
    "Roski School of Art and Design": ("arts",),
    "Ross School of Business": ("business",),
    "Rutgers Business School-Newark and New Brunswick": ("business",),
    "S.I. Newhouse School of Public Communications": ("communication_media",),
    "SC Johnson College of Business": ("business", "hospitality"),
    "Sam Fox School of Design & Visual Arts": ("arts", "architecture_planning"),
    "Samueli School of Engineering": ("engineering",),
    "Sargent College of Health & Rehabilitation Sciences": ("health_sciences",),
    "Scheller College of Business": ("business",),
    "School of Architecture": ("architecture_planning",),
    "School of Architecture and Planning": ("architecture_planning",),
    "School of Architecture, Planning and Preservation": ("architecture_planning",),
    "School of Arts & Sciences": _ARTS_AND_SCIENCES,
    "School of Arts and Humanities": ("arts", "humanities"),
    "School of Arts and Sciences": _ARTS_AND_SCIENCES,
    "School of Behavioral and Brain Sciences": ("social_sciences", "health_sciences"),
    "School of Biological Sciences": ("life_sciences",),
    "School of Business": ("business",),
    "School of Cinematic Arts": ("theater_film",),
    "School of Civic Leadership": ("public_policy",),
    "School of Communication": ("communication_media", "theater_film"),
    "School of Communication and Information": ("communication_media", "information"),
    "School of Communication and Journalism": ("communication_media",),
    "School of Computer Science": ("computing",),
    "School of Computing and Information": ("computing", "information"),
    "School of Data Science": ("data_science",),
    "School of Dentistry": ("dentistry",),
    "School of Dramatic Arts": ("theater_film",),
    "School of Economic, Political and Policy Sciences": (
        "social_sciences", "public_policy", "criminology",
    ),
    "School of Education": ("education",),
    "School of Education and Human Development": (
        "education", "human_development", "health_sciences",
    ),
    "School of Education and Information Studies": ("education", "information"),
    "School of Education and Social Policy": ("education", "human_development", "public_policy"),
    "School of Engineering": ("engineering",),
    "School of Engineering and Applied Science": ("engineering",),
    "School of Engineering and Applied Sciences": ("engineering",),
    "School of Environmental and Biological Sciences": (
        "environment", "life_sciences", "agriculture",
    ),
    "School of Fine Arts": ("arts",),
    "School of General Studies": _ARTS_AND_SCIENCES,
    "School of Health": ("public_health", "health_sciences"),
    "School of Health Professions": ("health_sciences",),
    "School of Health and Rehabilitation Sciences": ("health_sciences",),
    "School of Hospitality Administration": ("hospitality",),
    "School of Human Ecology": ("human_development", "textiles"),
    "School of Humanities": ("humanities",),
    "School of Humanities and Sciences": _ARTS_AND_SCIENCES,
    "School of Humanities, Arts, and Social Sciences": ("humanities", "arts", "social_sciences"),
    "School of Industrial and Labor Relations": ("labor_relations",),
    "School of Information": ("information",),
    "School of Kinesiology": ("health_sciences",),
    "School of Management": ("business",),
    "School of Management and Labor Relations": ("labor_relations", "business"),
    "School of Marine and Atmospheric Sciences": ("environment",),
    "School of Medicine": ("medicine",),
    "School of Music, Theatre & Dance (SMTD)": ("music", "theater_film"),
    "School of Natural Resources and Environment": ("environment",),
    "School of Natural Sciences and Mathematics": ("natural_sciences",),
    "School of Nursing": ("nursing",),
    "School of Nursing and Health Studies": ("nursing", "health_sciences"),
    "School of Performance, Visualization and Fine Arts": ("arts",),
    "School of Pharmacy": ("pharmacy",),
    "School of Pharmacy & Pharmaceutical Sciences": ("pharmacy",),
    "School of Physical Sciences": ("natural_sciences",),
    "School of Public Health": ("public_health",),
    "School of Public Health & Health Sciences": ("public_health", "health_sciences"),
    "School of Public Health and Health Professions": ("public_health", "health_sciences"),
    "School of Public Health-Bloomington": ("public_health", "health_sciences"),
    "School of Public Policy": ("public_policy",),
    "School of Public and International Affairs": ("public_policy",),
    "School of Science": ("natural_sciences",),
    "School of Social Ecology": ("social_sciences", "criminology", "architecture_planning"),
    "School of Social Sciences": ("social_sciences",),
    "School of Social Welfare": ("social_work",),
    "School of Systems and Enterprises": ("engineering",),
    "School of Theater, Film and Television": ("theater_film",),
    "School of Veterinary Medicine and Biomedical Sciences": ("veterinary", "medicine"),
    "School of the Arts and Architecture": ("arts", "architecture_planning"),
    "School of the Museum of Fine Arts": ("arts",),
    "Schwarzman College of Computing": ("computing", "data_science"),
    "Science and Mathematics": ("natural_sciences",),
    "Sciences": ("natural_sciences",),
    "Sciences and Mathematics": ("natural_sciences",),
    "Scripps Institution of Oceanography": ("environment",),
    "Shepherd School of Music": ("music",),
    "Simon Business School": ("business",),
    "Sloan School of Management": ("business",),
    "Smeal College of Business": ("business",),
    "Social Sciences": ("social_sciences",),
    "Social Sciences Collegiate Division": ("social_sciences",),
    "Social and Behavioral Sciences": ("social_sciences",),
    "Stamps School of Art & Design": ("arts",),
    "Stanford Doerr School of Sustainability": ("environment",),
    "Steinhardt School of Culture, Education, and Human Development": (
        "education", "human_development",
    ),
    "Steve Hicks School of Social Work": ("social_work",),
    "Stockbridge School of Agriculture": ("agriculture",),
    "Sue & Bill Gross School of Nursing": ("nursing",),
    "Swanson School of Engineering": ("engineering",),
    "Tandon School of Engineering": ("engineering",),
    "Taubman College of Architecture & Urban Planning": ("architecture_planning",),
    "Tepper School of Business": ("business",),
    "Terry College of Business": ("business",),
    "Thayer School of Engineering": ("engineering",),
    "The Business School": ("business",),
    "The College of Liberal Arts and Sciences": _ARTS_AND_SCIENCES,
    "The Global School": ("public_policy",),
    "The Henry Samueli School of Engineering": ("engineering",),
    "The John and Marcia Price College of Engineering": ("engineering",),
    "The Media School": ("communication_media",),
    "The Paul Merage School of Business": ("business",),
    "The Wharton School": ("business",),
    "Thornton School of Music": ("music",),
    "Tickle College of Engineering": ("engineering",),
    "Tippie College of Business": ("business",),
    "Trinity College of Arts and Sciences": _ARTS_AND_SCIENCES,
    "University Studies": ("humanities",),
    "Virani Undergraduate School of Business": ("business",),
    "Viterbi School of Engineering": ("engineering",),
    "W. P. Carey School of Business": ("business",),
    "Walsh School of Foreign Service": ("public_policy",),
    "Walter Cronkite School of Journalism and Mass Communication": ("communication_media",),
    "Walter Scott, Jr. College of Engineering": ("engineering",),
    "Warnell School of Forestry and Natural Resources": ("environment",),
    "Warner College of Natural Resources": ("environment",),
    "Watts College of Public Service and Community Solutions": (
        "public_policy", "social_work", "criminology", "architecture_planning",
    ),
    "Weatherhead School of Management": ("business",),
    "Weinberg College of Arts and Sciences": _ARTS_AND_SCIENCES,
    "Westphal College of Media Arts & Design": ("arts", "communication_media"),
    "Wheelock College of Education & Human Development": ("education", "human_development"),
    "Whiting School of Engineering": ("engineering",),
    "Wiess School of Natural Sciences": ("natural_sciences",),
    "Wilbur O. and Ann Powers College of Business": ("business",),
    "Williams School of Commerce, Economics, and Politics": ("business", "social_sciences"),
    "Wilson College of Textiles": ("textiles",),
    "Ying Wu College of Computing": ("computing", "information"),
}

COLLEGE_DEPARTMENT_SIGNALS.update(
    (college, sorted({stem for field in fields for stem in _FIELD_DEPARTMENT_STEMS[field]}))
    for college, fields in _COLLEGE_FIELDS.items()
)


# What a major without topics of its own borrows of a related one, where that is
# less than all: with "public policy" and "international relations" borrowed,
# the political scientists of a school were High Priority for its students of
# philosophy and of Latin American studies, before their own professors.
_LENT_TOPICS = {"POLS": ["political science"]}


def _profile_implicit_keywords(profile: dict) -> set[str]:
    """Field-typical keywords derived from the student's major (+ secondary
    interests) — the implicit steer for students who haven't written explicit
    research interests. Reuses `_normalize_major` and falls back through
    `RELATED_MAJORS` so an unmapped major still gets *some* field signal."""
    majors = [profile.get("major", "")] + list(profile.get("secondary_interests", []) or [])
    out: set[str] = set()
    for m in majors:
        if not m:
            continue
        for group in _major_fields(m):
            direct = MAJOR_TOPIC_KEYWORDS.get(group)
            if direct:
                out.update(direct)
            else:
                for rel in RELATED_MAJORS.get(group, []):
                    out.update(_LENT_TOPICS.get(rel) or MAJOR_TOPIC_KEYWORDS.get(rel, []))
    return {k.lower() for k in out}


def _implicit_steer(profile: dict) -> set[str]:
    """The major-derived steer exactly as rank_all gates it: applied ONLY when
    the student gave no explicit interests — with a stated interest, the
    implicit major keywords would compete with and dilute it (e.g. a vet major
    + "computer vision" interest must still surface CV work, not biology). So
    "explicit interests LEAD, major DRIVES the rest" holds by construction.
    Shared by rank_all and rank_opportunity's default path so a single-record
    caller (the explain endpoint) scores identically to the list."""
    return set() if _names_a_topic(profile) else _profile_implicit_keywords(profile)


def _student_course_sets(profile: dict) -> tuple[frozenset[str], frozenset[str]]:
    """The courses counted as taken (every course but a planned one, M13) and their words.

    One profile's answer for every opportunity: rank_all reads it once per
    request, as it does the skill map, and passes it down.
    """
    return _course_sets(tuple(courses_counted_as_taken(profile)))


def _coursework_focus_bonus(
    profile: dict,
    opportunity: dict,
    course_sets: tuple[frozenset[str], frozenset[str]] | None = None,
) -> float:
    """Additive lift (0..COURSEWORK_FOCUS_BONUS) for coursework that names this
    professor's field, growing across the right half of the search-focus slider.

    The slider's right-hand label says "Coursework". It used to deliver that by
    raising the readiness layer's weight — but coursework is one fifth of that
    layer, and for a faculty record the other four fifths (resume, experience,
    willingness to cold-email, application effort) are properties of the student
    and identical against every professor in the list. Measured over three
    personas the layer's spread was 0.23-0.88 points against 5.3-15.2 for
    eligibility and upside, and dropping it outright left 21 to 25 of the visible
    top 25 unmoved. So the old right-hand end took ordering power away from
    interest matching and handed it to a constant.

    Zero at and below the midpoint, so the default and interests-led halves of
    the slider score exactly as before.
    """
    sw = max(0, min(100, profile.get("search_weight", 50) or 0))
    if sw <= 50:
        return 0.0
    courses, tokens = course_sets if course_sets is not None else _student_course_sets(profile)
    if not courses:
        return 0.0
    relevance = _coursework_relevance(opportunity, tokens)
    if relevance <= 0.0:
        return 0.0
    return COURSEWORK_FOCUS_BONUS * ((sw - 50) / 50.0) * (relevance / COURSEWORK_RELEVANCE_BONUS)


def _college_affinity(profile: dict, opportunity: dict) -> float:
    """Additive bonus (0..COLLEGE_AFFINITY_MAX) when the opportunity's department
    matches the student's college. Missing department → 0.0 (never a penalty),
    so the ~46% of records without a department degrade gracefully. The
    department of the student's own major is in their college whether or not
    the college's word list names it: the lists leave out 262 of 2,192, among
    them computer science at Purdue, Wisconsin and Cornell, and lifted the
    other departments past it."""
    college = (profile.get("college") or "").strip()
    if college not in COLLEGE_DEPARTMENT_SIGNALS:
        return 0.0
    st = _opp_static(opportunity)
    if not st.dept_lower:
        return 0.0
    own = _major_name(_department_name(opportunity)) == _major_name(str(profile.get("major") or ""))
    return COLLEGE_AFFINITY_MAX if own or _college_names_department(college, st.dept_lower) else 0.0


@lru_cache(maxsize=8192)
def _college_names_department(college: str, dept_lower: str) -> bool:
    """Whether one of the college's stems names this department.

    Cached per pair because a ranking asks it of every row while the corpus has
    2,268 distinct department strings, and a catalog college carries up to 87
    stems: one pass over the 142,861-row corpus for "College of Arts and
    Sciences" took 1.6 s uncached and 0.04 s cached. Only known college names
    reach the cache, since the college is free text on the request.

    A one-word stem has to name a word of the department, not merely appear
    inside one. "art" is inside "department": matching it as a substring gave
    a Fine & Applied Arts student the affinity bonus on 86,425 of the 129,328
    faculty records - two thirds of the corpus, headed by mathematics, English
    and psychology. Multi-word stems ("political science") are specific enough
    that plain containment cannot collide.
    """
    words = frozenset(_COURSE_WORD_RE.findall(dept_lower))
    return any(
        (stem in dept_lower) if " " in stem else _names_a_field(stem, words)
        for stem in COLLEGE_DEPARTMENT_SIGNALS[college]
    )


def _home_school_affinity(profile: dict, opportunity: dict) -> float:
    """Additive bonus (0..HOME_SCHOOL_AFFINITY_MAX) for the student's own
    school when cross-school discovery is on — the home school wins ties
    without outranking a clearly better topical match elsewhere. 0.0 when the
    toggle is off (the visible pool is already home-heavy) or the profile has
    no home school."""
    if not profile.get("include_cross_school"):
        return 0.0
    home = str(profile.get("home_school") or "").strip().lower()
    if not home:
        return 0.0
    return HOME_SCHOOL_AFFINITY_MAX if opportunity.get("school") == home else 0.0


def _responsiveness_bonus(
    opportunity: dict, responsiveness: dict[str, dict] | None
) -> float:
    """Additive bonus (0..3) when aggregated internal signals show students
    recently got replies here: >= RESPONSIVENESS_MIN_N distinct devices made
    contact and >= 1 reached got-reply/interviewing. Tunable via
    OFE_RESPONSIVENESS_BONUS (0 disables); clamped so it can only break ties."""
    if not responsiveness or RESPONSIVENESS_BONUS <= 0:
        return 0.0
    sig = responsiveness.get(opportunity.get("id", ""))
    if not sig:
        return 0.0
    if sig.get("contacted_n", 0) < RESPONSIVENESS_MIN_N or sig.get("replied_n", 0) < 1:
        return 0.0
    return min(RESPONSIVENESS_BONUS, 3.0)


NO_MAJOR_REQUIREMENT = 30.0


def _major_match_score(
    student_majors: list[str],
    required_majors: list[str],
    exploring: bool = False,
    label_only: bool = False,
) -> float:
    """Score the student's major against the opportunity's.

    ``label_only`` says the ``majors`` list NAMES something rather than
    REQUIRING it — see the caller. A match still earns credit either way; a
    mismatch cannot cost anything, because there is nothing to have missed.
    """
    if not required_majors:
        return NO_MAJOR_REQUIREMENT  # No requirement = open, but no signal of good fit

    s_normalized = {group for m in student_majors for group in _major_fields(m)}
    r_normalized = {_normalize_major(m) for m in required_majors}

    if s_normalized & r_normalized:
        return 100.0

    for sm in s_normalized:
        related = RELATED_MAJORS.get(sm, [])
        if any(r in r_normalized for r in related):
            return 70.0

    # A department label the student does not share is not a failed
    # requirement. Score it exactly like a posting that names no major at all —
    # which is what a directory scrape in fact does.
    if label_only:
        return NO_MAJOR_REQUIREMENT

    # An explorer hasn't picked a field, so a "wrong" major is breadth, not a
    # poor fit — lift both mismatch tiers to a single floor so other-domain
    # opportunities aren't buried below same-domain ones.
    if exploring:
        return EXPLORE_MAJOR_MISMATCH_FLOOR

    # Cross-domain mismatch (humanities student ↔ STEM-only opp) is worse
    # than same-domain mismatch (CS ↔ ECE w/o related edge). Penalize harder
    # so a Spanish major doesn't get the same 15 points for a CS-only lab
    # as a CS major gets for a MechSE-only lab.
    def _domain(m: str) -> str:
        if m in _STEM_MAJORS: return "stem"
        if m in _HUMANITIES_MAJORS: return "hum"
        if m in _SOCIAL_SCIENCE_MAJORS: return "soc"
        return "other"

    s_domains = {_domain(m) for m in s_normalized}
    r_domains = {_domain(m) for m in r_normalized}
    # An unrecognised name is UNKNOWN, not a conflict. The three lists name 53
    # majors between them; the corpus carries 1,305 distinct strings in this
    # field across 186,044 records, so "other" is the ordinary case rather than
    # the edge. Reading it as a clash charged every student the cross-domain
    # penalty for Immunology, Cell Biology, Epidemiology, Physiology,
    # Biostatistics — and told a Bioengineering student they conflict with Cell
    # Biology. Unknown falls back to the same-domain tier.
    if "other" in s_domains or "other" in r_domains:
        return 15.0
    if s_domains and r_domains and not (s_domains & r_domains):
        return 8.0

    return 15.0


_STOP_WORDS = frozenset({
    "the", "a", "an", "and", "or", "but", "in", "on", "at", "to", "for",
    "of", "with", "by", "from", "as", "is", "was", "are", "were", "be",
    "been", "being", "have", "has", "had", "do", "does", "did", "will",
    "would", "could", "should", "may", "might", "can", "shall", "this",
    "that", "these", "those", "it", "its", "they", "their", "them", "we",
    "our", "you", "your", "i", "me", "my", "he", "she", "his", "her",
    "not", "no", "all", "each", "every", "both", "few", "more", "most",
    "other", "some", "such", "than", "too", "very", "also", "about",
    "into", "through", "during", "before", "after", "above", "below",
    "between", "under", "over", "out", "up", "down", "off", "then",
    "so", "if", "when", "where", "how", "what", "which", "who", "whom",
    "while", "just", "only", "even", "here", "there", "much", "many",
    "well", "use", "used", "using", "work", "working", "new",
    "including", "include", "includes", "provide", "provides",
    "students", "student", "program", "research", "university",
    "opportunity", "opportunities", "experience", "summer",
})


def _tokenize(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z]{2,}", text.lower()) if w not in _STOP_WORDS]


def _text_similarity(text_a: str, text_b: str) -> float:
    """Corpus-fitted TF-IDF similarity for the upside base layer. Deliberately
    TF-IDF (not embeddings) so the per-pair path is identical to rank_all's
    batched pass and to the list view — embeddings are reserved for the bounded
    semantic_rerank slice, never the always-on whole-corpus base score."""
    try:
        from .embeddings import semantic_similarity_batch
        return semantic_similarity_batch(text_a, [text_b], allow_embeddings=False)[0]
    except ImportError:
        return _token_cosine_similarity(text_a, text_b)
    except (ValueError, RuntimeError):
        return _token_cosine_similarity(text_a, text_b)


def _similarity_corpus(opportunity: dict) -> str:
    """The opportunity-side text the upside layer compares against the student's
    research interests. Shared by score_upside (per-pair) and rank_all (batched)
    so both feed byte-identical input to the similarity backend — and therefore
    produce identical scores."""
    opp_kw_list = [k.lower() for k in opportunity.get("keywords", [])]
    specific_kw = list(dict.fromkeys(kw for kw in opp_kw_list if kw not in _GENERIC_KEYWORDS))
    opp_desc = (opportunity.get("description_raw") or opportunity.get("description_clean") or "").lower()
    # The professor's own stated research areas — often the only topical signal
    # for faculty whose keywords never got past the generic department template.
    # Kept resident by the loader (backend/data_loader._sanitize_opportunity)
    # and included in the TF-IDF fit corpus so these terms aren't dropped OOV.
    research_areas_raw = ((opportunity.get("metadata") or {}).get("research_areas_raw") or "").lower()
    return " ".join(filter(None, [
        opportunity.get("title", ""),
        opportunity.get("lab_or_program", ""),
        " ".join(specific_kw),
        research_areas_raw,
        # Where the description said them before it left them out (M154).
        faculty_summary_inferred_keywords(opportunity).lower(),
        opp_desc,
    ]))


def _token_cosine_similarity(text_a: str, text_b: str) -> float:
    tokens_a = _tokenize(text_a)
    tokens_b = _tokenize(text_b)
    if not tokens_a or not tokens_b:
        return 0.0

    all_tokens = set(tokens_a) | set(tokens_b)
    count_a = Counter(tokens_a)
    count_b = Counter(tokens_b)

    dot = sum(count_a.get(t, 0) * count_b.get(t, 0) for t in all_tokens)
    mag_a = math.sqrt(sum(v * v for v in count_a.values()))
    mag_b = math.sqrt(sum(v * v for v in count_b.values()))

    if mag_a == 0 or mag_b == 0:
        return 0.0
    return dot / (mag_a * mag_b)


def _empty_interest_major_bonus(
    profile: dict, opportunity: dict, interests: "_ProfileInterests | None" = None
) -> float:
    """With no stated interests, the major is the only topical signal — yet
    major-DIRECT matches trailed off-field national programs (a CogSci
    freshman's own CogSci faculty sat at #12-15 under a radio-astronomy REU,
    2026-07 audit). Additive lift for opportunities that explicitly want the
    student's major, and for the professors of its department, gated to the
    empty-interest case: once interests exist, the interest bonus takes over
    and this stays out of the way. A row that names the major itself gets
    OWN_MAJOR_BONUS more than one that names its group: finance and economics
    are one group, and a finance student was shown economists first. The
    department of the major's own name gets it twice: other departments list
    the major among their fields, and Chicago's astronomers stood before its
    physicists for a student of physics. That department alone gets it from a
    student who typed the major's name."""
    if interests is None:
        interests = _ProfileInterests(profile)
    if interests.stated and not interests.only_major:
        return 0.0
    tie = _major_tie(profile, opportunity)
    if not tie or interests.only_major and tie < 3:
        return 0.0
    return EMPTY_INTEREST_MAJOR_BONUS + (tie - 1) * OWN_MAJOR_BONUS


def _field_labels(opportunity: dict) -> list[str]:
    """The majors of a professor's own department. Two medical schools file
    every department under the ten of the school, and "School of Medicine \u2014
    Surgery" is not the field of a neuroscience student: of ten, the ones the
    department's own name has, or the school's first."""
    labels = faculty_positive_major_labels(opportunity)
    department = _department_name(opportunity)
    if len(labels) < 8 or department == opportunity.get("department"):
        return labels
    names = _joined_names(department)
    return [label for label in labels if _major_name(label) in names] or labels[:1]


@lru_cache(maxsize=1024)
def _student_names(majors: tuple[str, ...]) -> tuple[frozenset[str], frozenset[str]]:
    """The names of the student's majors, and of each field those join."""
    return frozenset(map(_major_name, majors)), frozenset().union(*map(_joined_names, majors))


def _major_tie(profile: dict, opportunity: dict, narrow: bool = False) -> float:
    """How closely the row is the student's own major's: 3 for a professor of
    the department of that name, 2 for a row that names the major, 1.5 where one
    of the two names joins the other to something else, 1 for one that names its
    group, 0 for none. A department's own name is read for the fields it joins,
    its labels are not: one label stands on every professor of a college, and
    "Fiber Science & Apparel Design" made Cornell's nutritionists those of a
    student of fiber science."""
    student_majors = [m for m in (profile.get("major", ""), *(profile.get("secondary_interests") or ())) if m]
    if not student_majors:
        return 0
    own, joined = _student_names(tuple(student_majors))
    fields: frozenset[str] = frozenset()
    if faculty_contact_claims_unverified(opportunity):
        department = _department_name(opportunity)
        if _major_name(department) in own:
            return 3
        majors = [*(_field_labels if narrow else faculty_positive_major_labels)(opportunity), department]
        fields = _joined_names(department)
    else:
        majors = (opportunity.get("eligibility") or {}).get("majors") or []
    names = set(map(_major_name, majors))
    if not own.isdisjoint(names):
        return 2
    if not joined.isdisjoint(names) or not own.isdisjoint(fields):
        return 1.5
    return int(_major_match_score(student_majors, majors) >= 100.0)


def _interest_bonus(
    profile: dict, opportunity: dict, interests: "_ProfileInterests | None" = None
) -> float:
    """Bonus up to +8 points when stated research_interests_text
    tokens show strong literal overlap with opportunity title+keywords.

    Rewards users who write specific interests (e.g. "language study")
    by surfacing postings whose title/keywords contain those tokens,
    even when the eligibility/major score is weak. Capped at +8 so it
    refines ordering without overriding hard eligibility signals.
    """
    if interests is None:
        interests = _ProfileInterests(profile)
    tokens = interests.bonus_tokens
    if not tokens:
        return 0.0

    signal_text = _opp_static(opportunity).signal_text
    if not signal_text:
        return 0.0

    # signal_text is space-padded normalized words; requiring the space before
    # each token = word-boundary at the hit's start. Prefix matches stay
    # ("gene" still hits "genetics"), mid-word ones don't ("gene" no longer
    # hits "eugene" — name-luck put a political scientist in a premed's top-8).
    # A two-letter token is an initialism and hits a whole word only: "ai"
    # begins "air", "aircraft" and "aid".
    if len(tokens) <= 64:
        hits = sum(1 for t in tokens if (f" {t} " if len(t) == 2 else f" {t}") in signal_text)
    else:
        # The same count from the row's side, whose cost follows the row's
        # words rather than the text's: a token (letters only) hits exactly
        # when it begins one of the row's single-space-separated words.
        hits = len(tokens & {
            w[:i] for w in signal_text.split() for i in range(min(3, len(w)), len(w) + 1)
        })
    if hits == 0:
        return 0.0
    return min(INTEREST_BONUS_CAP, hits * INTEREST_BONUS_PER_HIT)


_GENERIC_INTEREST_WORDS = frozenset({
    "research", "study", "studies", "interested", "interest", "learning",
    "field", "work", "general", "related", "area", "topic", "stuff",
    "things", "various", "different", "many", "some",
    # What a student writes who has not decided: "not sure yet", "still
    # exploring", "I don't know", "open to anything", "N/A".
    "sure", "unsure", "yet", "still", "maybe", "know", "idea", "ideas", "idk",
    "don", "haven", "decide", "decided", "determined", "undecided", "undeclared",
    "explore", "exploring", "exploratory", "open", "any", "anything",
    "everything", "nothing", "something", "whatever", "none", "na", "tbd",
    "preference", "specific", "clue", "help", "want", "like", "look", "looking",
    "find", "fit", "fits", "learn", "lab", "major", "undergraduate", "first", "year",
    "am", "get", "gain", "love", "enjoy", "passionate", "just", "around", "browsing", "options",
})


# Initialisms students type into the interests box. Most pages write the words,
# so the letters alone met few rows or none. "AI" is not here: _ai_word and
# _SAME_TERM make it one term with "artificial intelligence".
_INTEREST_INITIALISMS = {
    "ml": "machine learning", "nlp": "natural language processing",
    "llm": "large language models", "llms": "large language models",
    "hci": "human-computer interaction", "vr": "virtual reality",
    "iot": "internet of things", "bci": "brain-computer interfaces",
    "gis": "geographic information systems",
    "cv": "computer vision", "cs": "computer science", "rl": "reinforcement learning",
    "dl": "deep learning", "hpc": "high performance computing", "xr": "extended reality",
    "cfd": "computational fluid dynamics", "uav": "unmanned aerial vehicles",
    "uavs": "unmanned aerial vehicles", "gnc": "guidance, navigation, control systems",
    "ptsd": "posttraumatic stress disorder, trauma", "adhd": "attention deficit hyperactivity disorder",
}
# These mean something else in other fields: CV is cardiovascular in medicine
# and cyclic voltammetry in chemistry, CS a conditioned stimulus, DL a mixture
# of isomers, HPC the hippocampus, XR a slow-release tablet.
_COMPUTING_INITIALISMS = frozenset({"cv", "cs", "rl", "dl", "hpc", "xr"})
_COMPUTING_MAJORS = frozenset({"CS", "ECE", "IS", "MATH", "STAT", "MECHSE", "AE", "IE"})
_COMPUTING_MAJOR_RE = re.compile(
    r"comput|data|robot|software|informatics|artificial intelligence|industrial (?:and|&) systems|cyber|information tech",
    re.IGNORECASE,
)
# ASCII edges, so that "ML" is read between Chinese characters. "Cs-137" is
# cesium, an "RL circuit" a resistor and an inductor, and "my CV" a resume.
_INITIALISM_RE = re.compile(
    r"(?<![a-z0-9_])(?:ar|(?<!my )cv|rl(?!\s+circuit)|"
    + "|".join(letters for letters in _INTEREST_INITIALISMS if letters not in ("cv", "rl"))
    + r")(?![a-z0-9_]|-\d)"
)
_VR_RE = re.compile(r"(?<![a-z0-9_])[vx]r(?![a-z0-9_])")
_MATH_RE = re.compile(r"(?<![a-z0-9_])maths?(?![a-z0-9_])")
_COMPUTING_WORD_RE = re.compile(
    rf"(?<![a-z0-9_])(?:{'|'.join(_INTEREST_INITIALISMS)}|ai|artificial intelligence|machine learning"
    r"|deep learning|reinforcement learning|neural networks?|language models?|natural language"
    r"|computer (?:vision|science|graphics|architecture)|computing|software|programming|algorithms?|robot\w*"
    r"|data (?:science|mining)|image processing|cyber\w*)(?![a-z0-9_])"
)


def _spell_out(text: str, computing: bool = True) -> str:
    """``text`` (lowercase) with "math" and the initialisms it uses written out,
    those of _COMPUTING_INITIALISMS only for a student who means computing.
    "AR" is one only in a text that says "VR" or "XR" too: alone it can be a
    receptor. In "nonlinear programming (NLP)" the student has said what the
    letters are."""
    text = _MATH_RE.sub("mathematics", text)
    ar = "augmented reality" if _VR_RE.search(text) else "ar"

    def words(match: "re.Match[str]") -> str:
        letters = match.group()
        if letters == "ar":
            return ar
        if letters in _COMPUTING_INITIALISMS and not computing:
            return letters
        start, end = match.span()
        defined = text[max(0, start - 1):start] == "(" and text[end:end + 1] == ")"
        return letters if defined else _INTEREST_INITIALISMS[letters]

    return _INITIALISM_RE.sub(words, text)


def _means_computing(profile: dict, said: str) -> bool:
    """Whether "CV" in ``said`` is computer vision: the student's major is a
    computing, mathematics or machine-building one, or the text holds another
    computing word."""
    majors = [str(major) for major in (profile.get("major"), *(profile.get("secondary_interests") or ())) if major]
    if any(_COMPUTING_MAJOR_RE.search(major) or not _COMPUTING_MAJORS.isdisjoint(_major_fields(major)) for major in majors):
        return True
    terms = set(_COMPUTING_WORD_RE.findall(said))
    return len(terms) > 1 or bool(terms - _COMPUTING_INITIALISMS)


def _typed(profile: dict) -> str:
    """The interests box, the chosen fields and the topics the small model
    added to them (backend.lib.match_ai) as one lowercase text."""
    return ", ".join((
        str(profile.get("research_interests_text") or "").strip(), *map(str, profile.get("desired_fields") or ()),
        *(profile.get("added_topics") or ()),
    )).lower()


def _said(profile: dict) -> str:
    """What was typed, its initialisms written out."""
    typed = _typed(profile)
    return _spell_out(typed, _means_computing(profile, typed))


def _telling_words(text: str) -> set[str]:
    return set(_tokenize(text)) - _GENERIC_INTEREST_WORDS


def _names_a_topic(profile: dict) -> bool:
    """Whether the interests box or a chosen field has a word a page can be
    compared with. "Not sure yet" and "something in science" have none, and in
    another script nothing here can read one: the major is the better guess."""
    said = _said(profile)
    return bool(_telling_words(said) - {"science", "sciences"} or _low_signal_pairs(said))


# What a short form of a major's name leaves out: "psych", "chem", "materials".
_FIELD_NOUNS = frozenset({"science", "sciences", "engineering"})


def _says_only_the_major(profile: dict) -> bool:
    """Whether what the student typed is the major's own name, whole or cut
    short ("econ", "chem eng"). It is looked for as any topic is, since a
    school can file the field under another name (artificial intelligence at
    Carnegie Mellon), and the department of that name counts beside it, since
    most of its pages list narrower areas."""
    typed, major = _telling_words(_said(profile)), _telling_words(str(profile.get("major") or ""))
    if typed == major:
        return True
    begins = {word: {name for name in major if len(word) > 2 and name.startswith(word)} for word in typed}
    return all(begins.values()) and set().union(*begins.values()) >= major - _FIELD_NOUNS


def _major_topics(profile: dict) -> tuple[str, bool]:
    """What a summer program's text is compared with when the student named no
    topic: the topics of their major (and second field), True; or, where the
    table has none, the major's own name, False. A program that does not print
    "Theatre" is not thereby about something else."""
    majors = [str(major) for major in (profile.get("major"), *(profile.get("secondary_interests") or ())) if major]
    topics = dict.fromkeys(
        topic for major in majors for group in _major_fields(major) for topic in MAJOR_TOPIC_KEYWORDS.get(group, ())
    )
    if topics:
        return ", ".join(topics), True
    named = (major.lower() for major in majors if any(w not in _GENERIC_INTEREST_WORDS for w in _tokenize(major)))
    return ", ".join(named), False


SKILL_SYNONYMS: dict[str, set[str]] = {
    "machine learning":  {"ml", "machine learning", "machine-learning"},
    "deep learning":     {"dl", "deep learning", "deep-learning", "neural networks", "neural network", "nn"},
    "natural language processing": {"nlp", "natural language processing", "text mining"},
    "large language models": {"llm", "llms", "large language model", "large language models"},
    "computer vision":   {"cv", "computer vision", "image processing", "image recognition"},
    "data science":      {"data science", "data analysis", "data analytics"},
    "human-computer interaction": {"hci", "human-computer interaction", "human computer interaction"},
    "geographic information systems": {"gis", "geographic information system", "geographic information systems"},
    "internet of things": {"iot", "internet of things"},
    "high performance computing": {"hpc", "high performance computing", "high-performance computing"},
    "python":            {"python", "python3"},
    "javascript":        {"javascript", "js"},
    "typescript":        {"typescript", "ts"},
    "c++":               {"c++", "cpp"},
    "c#":                {"c#", "csharp", "c sharp"},
    "pytorch":           {"pytorch", "torch"},
    "tensorflow":        {"tensorflow", "tf"},
    "scikit-learn":      {"scikit-learn", "sklearn", "scikit learn"},
    "react":             {"react", "reactjs", "react.js"},
    "next.js":           {"next.js", "nextjs", "next"},
    "node.js":           {"node.js", "nodejs", "node"},
    "sql":               {"sql", "mysql", "postgresql", "postgres", "sqlite"},
    "nosql":             {"nosql", "mongodb", "mongo", "dynamodb", "redis"},
    "aws":               {"aws", "amazon web services"},
    "gcp":               {"gcp", "google cloud", "google cloud platform"},
    "docker":            {"docker", "containerization"},
    "kubernetes":        {"kubernetes", "k8s"},
    "linux":             {"linux", "unix", "bash", "shell"},
    "r":                 {"r", "r language", "rstudio"},
    "matlab":            {"matlab"},
    "statistics":        {"statistics", "statistical analysis", "stat", "stats"},
}

SKILL_IMPLIES: dict[str, list[str]] = {
    "pytorch":       ["deep learning", "machine learning", "python"],
    "tensorflow":    ["deep learning", "machine learning", "python"],
    "scikit-learn":  ["machine learning", "python"],
    "opencv":        ["computer vision", "python"],
    "keras":         ["deep learning", "python"],
    "huggingface":   ["natural language processing", "deep learning", "python"],
    "pandas":        ["data science", "python"],
    "numpy":         ["python"],
    "react":         ["javascript"],
    "next.js":       ["react", "javascript"],
    "flask":         ["python"],
    "django":        ["python"],
    "fastapi":       ["python"],
    "express":       ["javascript", "node.js"],
}


def _build_synonym_lookup() -> dict[str, str]:
    lookup: dict[str, str] = {}
    for canonical, aliases in SKILL_SYNONYMS.items():
        for alias in aliases:
            lookup[alias] = canonical
    return lookup

_SYNONYM_LOOKUP = _build_synonym_lookup()


def _canonicalize_skill(name: str) -> str:
    return _SYNONYM_LOOKUP.get(name.lower().strip(), name.lower().strip())


def _parse_skills(student_skills: list) -> dict[str, float]:
    result: dict[str, float] = {}
    for s in student_skills:
        if isinstance(s, dict):
            name = s.get("name", "").lower().strip()
            level = s.get("level", "experienced")
            weight = PROFICIENCY_WEIGHTS.get(level, 0.75)
        elif isinstance(s, str):
            name = s.lower().strip()
            weight = 1.0
        else:
            name = getattr(s, "name", "").lower().strip()
            level = getattr(s, "level", "experienced")
            weight = PROFICIENCY_WEIGHTS.get(level, 0.75)

        canonical = _canonicalize_skill(name)
        result[canonical] = max(result.get(canonical, 0), weight)
        result[name] = max(result.get(name, 0), weight)

        for implied in SKILL_IMPLIES.get(canonical, []):
            impl_canon = _canonicalize_skill(implied)
            result[impl_canon] = max(result.get(impl_canon, 0), weight * 0.6)

    return result


def _skill_overlap_score(
    student_skills: list,
    required_skills: list[str],
    skill_map: dict[str, float] | None = None,
) -> float:
    if not required_skills:
        return 35.0

    # skill_map is the caller-precomputed _parse_skills(student_skills); rank_all
    # passes it so the (identical) profile skills are parsed once, not per opp.
    skill_weights = skill_map if skill_map is not None else _parse_skills(student_skills)

    total_weight = 0.0
    for r in required_skills:
        canon = _canonicalize_skill(r)
        w = skill_weights.get(canon, 0.0)
        if w == 0.0:
            w = skill_weights.get(r.lower().strip(), 0.0)
        total_weight += w

    max_possible = len(required_skills) * 1.0
    ratio = total_weight / max_possible if max_possible > 0 else 0.0
    if ratio <= 0.0:
        return 10.0
    return min(100.0, ratio * 100)


_COURSE_WORD_RE = re.compile(r"[a-z0-9]+")
# Connectives carry no field information, and a student who types a course as a
# sentence ("Introduction to Biology") would otherwise match every keyword that
# happens to contain "to".
_COURSE_STOPWORDS = frozenset({
    "a", "an", "and", "as", "at", "by", "for", "from", "in", "into", "is", "it",
    "its", "of", "on", "or", "the", "to", "with",
})
# Below this a token is an initialism, not a morpheme.
_FIELD_STEM_MIN = 4


def _names_a_field(token: str, words: frozenset[str]) -> bool:
    """True when ``token`` names the field that ``words`` describe.

    Substring matching over raw strings let a short token count wherever its
    letters turned up: "CS" sits inside economics, genomics, statistics and
    American politics, and "art" sits inside "department". A token means
    something as a word, or as the stem inside a longer one when it is long
    enough to be a morpheme ("chemistr" -> biochemistry, "physics" ->
    astrophysics). It means nothing as a run of letters through the middle of
    an unrelated word.
    """
    if token in words:
        return True
    return len(token) >= _FIELD_STEM_MIN and any(token in w for w in words)


def _course_touches(course_tokens: frozenset[str], signal_words: frozenset[str]) -> bool:
    """True when a student's coursework plausibly names the field of a keyword.

    18,765 faculty records - 14.5% of the corpus - scored as coursework-relevant
    for a student whose courses were CS 3500 and MATH 2270, and the ones the old
    substring rule ranked highest were the wrong ones.
    """
    return any(_names_a_field(word, signal_words) for word in course_tokens)


def _coursework_score(
    student_courses: set[str] | frozenset[str],
    opportunity: dict,
    course_tokens: frozenset[str] | None = None,
) -> float:
    """Score coursework on count + relevance to the opportunity.

    Count alone caps at COURSEWORK_MAX_FROM_COUNT (70) so a student who
    listed 7 generic courses doesn't get a perfect score; relevant courses
    (course code prefix matches an opportunity keyword/skill, e.g. CS473
    → 'cs' tag, or BIOL420 → biology lab) earn an additional bonus on top.

    ``course_tokens`` is the caller-precomputed token set for
    ``student_courses`` (score_readiness derives both from one cached pass);
    None means build it here.
    """
    if not student_courses:
        return COURSEWORK_UNKNOWN

    # Floored at the unknown value, because that value is a neutral prior for a
    # student who told us nothing — not a score they earned. Without the floor a
    # student who typed one course scored 12 and one who typed two scored 24,
    # both below the 30 handed to a student who left the field blank: answering
    # the question honestly cost you up to 18 points of readiness. Information
    # may move a student up from the prior or leave them level. Never down.
    count_score = min(
        COURSEWORK_MAX_FROM_COUNT,
        max(COURSEWORK_UNKNOWN, len(student_courses) * COURSEWORK_PER_COURSE),
    )

    if course_tokens is None:
        course_tokens = _course_tokens(set(student_courses))

    return min(100.0, count_score + _coursework_relevance(opportunity, course_tokens))


def _coursework_relevance(opportunity: dict, course_tokens: frozenset[str]) -> float:
    """The part of the coursework score that is about THIS opportunity (0..bonus).

    The count component is a property of the student — the same number against
    every professor in a list — so anything that wants coursework to order a
    list has to read this half on its own.
    """
    signals = _opp_static(opportunity).course_signals
    if not signals or not course_tokens:
        return 0.0
    overlap = sum(1 for sig_words in signals if _course_touches(course_tokens, sig_words))
    return min(COURSEWORK_RELEVANCE_BONUS, overlap * 10.0)


_UNDERGRAD_ORDER = ["freshman", "sophomore", "junior", "senior"]


def _is_grad_year(y: str) -> bool:
    """True for a graduate-level year term — the student's own year or a program's
    audience. Guards the "undergraduate" substring trap (it contains "graduate")."""
    y = y.lower().strip()
    if "undergrad" in y:
        return False
    return any(t in y for t in ("phd", "ph.d", "doctoral", "doctorate", "master", "graduate")) \
        or y in {"grad", "ms", "msc"}


def _year_match_score(student_year: str, preferred_years: list[str]) -> float:
    if not preferred_years or "unknown" in [p.lower() for p in preferred_years]:
        return 40.0  # Unknown year pref = can't tell if it fits

    sy = student_year.lower().strip()
    if not sy or sy == "unknown":
        # Unknown STUDENT year gets the same neutral treatment as an unknown
        # opportunity-side preference. It previously fell through to the hard
        # 0.0 — since ~96% of the corpus lists all four undergrad years, a
        # profile with no year was silently scored near-ineligible against
        # essentially everything (unknown → ineligible is exactly the silent
        # conversion the canonical policy forbids).
        return 40.0
    prefs = [p.lower().strip() for p in preferred_years]

    if sy in prefs:
        return 100.0

    # A grad student fits any grad-level opening; an undergraduate-only program is
    # a hard mismatch (a PhD can't take an REU), not "one year off".
    if _is_grad_year(sy):
        return 100.0 if any(_is_grad_year(p) for p in prefs) else 0.0

    # Undergraduate student. A program open generically to "undergraduates" fits
    # any class year; a grad-only program does not; otherwise reward one year off.
    if any("undergrad" in p for p in prefs):
        return 100.0
    if all(_is_grad_year(p) for p in prefs):
        return 0.0
    try:
        s_idx = _UNDERGRAD_ORDER.index(sy)
        for p in prefs:
            if p in _UNDERGRAD_ORDER and abs(s_idx - _UNDERGRAD_ORDER.index(p)) == 1:
                return 50.0
    except ValueError:
        pass

    return 0.0


def _normalize_type_key(value: str) -> str:
    """Canonicalise an opportunity-type string to the form used in the
    affinity dict below: lowercase + spaces collapsed to underscores.

    R69-D: callers that don't come through the home form (share URLs,
    admin debug injection, future API integrations, prefill drift from
    a different vocabulary) can pass values like 'Research' or
    'Summer program'. The affinity dict only has 'research' /
    'summer_program' keys, so any case/format drift previously made
    the function silently return the 30.0 fallback and the matcher
    appended a false 'not your primary target type' concern. Normalising
    on entry keeps the function robust to any caller without forcing
    every upstream to remember the wire format.
    """
    return value.strip().lower().replace(" ", "_").replace("-", "_")


def opportunity_type_key(opp: dict) -> str:
    """The key hard_exclusion compares with the selected seeking types. The
    public counts read a record's type through this too, so they count a record
    exactly when some seeking type can return it."""
    return _normalize_type_key(opp.get("opportunity_type") or "")


def _type_preference_score(seeking_types: list[str], opp_type: str) -> float:
    """Score how well the opportunity type matches user preferences.

    Inputs are normalised via ``_normalize_type_key`` so callers don't
    need to know the canonical form (see R69-D commit for the audit
    trail). Returns 60.0 (neutral) when no preference is stated, 100.0
    on exact match, an affinity score (50-70) for related types, and
    30.0 for unrelated types.
    """
    if not seeking_types:
        return 60.0  # No preference stated
    normalised_seeking = {_normalize_type_key(s) for s in seeking_types if s and s.strip()}
    normalised_opp = _normalize_type_key(opp_type)
    if not normalised_seeking:
        return 60.0
    if normalised_opp in normalised_seeking:
        return 100.0
    type_affinity = {
        ("research", "summer_program"): 70.0,
        ("summer_program", "research"): 70.0,
        ("internship", "summer_program"): 60.0,
        ("summer_program", "internship"): 60.0,
        ("research", "internship"): 50.0,
        ("internship", "research"): 50.0,
    }
    # These are equally selected preferences, not an ordered priority list.
    # The strongest applicable affinity must survive chip reordering/duplicates.
    return max(type_affinity.get((st, normalised_opp), 30.0) for st in normalised_seeking)


# --- Scoring layers ---

def _bounded_skill_labels(value) -> list[str]:
    """Accept only a bounded structured signal; never tokenize arbitrary metadata."""
    if (not isinstance(value, list) or len(value) > 512
            or any(not isinstance(item, str) or not item.strip() or len(item) > 100 for item in value)):
        return []
    return list(dict.fromkeys(item.strip() for item in value))


def _mentioned_skill_labels(opportunity: dict) -> list[str]:
    if faculty_contact_claims_unverified(opportunity) or not is_inferred(opportunity, "metadata.skill_mentions"):
        return []
    metadata = opportunity.get("metadata") or {}
    return _bounded_skill_labels(metadata.get("skill_mentions"))


# Ends every gap line built from a configured value the page text the row
# carries does not state (see score_eligibility).
_NOT_ON_PAGE = " — not confirmed on the program page"
# Ends a line built from a value our pipeline read off the page text. A scan
# can miss a sentence, so it says "not confirmed", not "not stated".
_OUR_READING = ", by our reading of the page — not confirmed on the program page"
# Ends a restriction one part of which our config supplied and one part of
# which we read off the page.
_OUR_LISTING_AND_READING = ", per our listing and our reading of the page — not confirmed on the program page"
# Ends "Matches your interests: …" for the chips the row's own words do not
# name when its topics are ours (see _OppStatic.topics_ours). Each of them
# matched a keyword of ours, so the line says how we matched. It says nothing
# of what the page lacks: a page can name a topic in words no test here reads
# ("Hardware Engineer" for hardware engineering).
_OUR_TOPICS = " — based on topics we inferred"
# What an interest line says of the chips the student typed or chose, and of
# the topics the small model added.
_THEIR_INTERESTS = "Matches your interests: "
_ADDED_INTERESTS = "Matches topics AI added to your interests: "
_ADDED_ALIGN = "Topics AI added to your interests align"


def _intl_terms_basis(opportunity: dict, fields: tuple[str, ...]) -> str | None:
    """Whose the intl answer or citizenship rule in ``fields`` is: None when
    the program states it (or a funding program's policy does), "configured"
    when every one is a program spec's value from our config, "read" when we
    read every one off the page, "mixed" when some are each — the wire's
    `international_attribution` / `citizenship_attribution` rule, so the
    sentence and the badge agree."""
    paths = [f"eligibility.{field}" for field in fields]
    if not paths or not all(is_read_off_the_page(opportunity, path) for path in paths):
        return None
    configured = [inferred_method(opportunity, path) == CONFIGURED_PROGRAM_METHOD for path in paths]
    if all(configured):
        return "configured"
    return "mixed" if any(configured) else "read"


# The reason a Simplify listing labelled "Does Not Offer Sponsorship" gets
# (M110) is that label as our collector states it, which the detail page shows
# as the source's, not the employer page's words.
_SIMPLIFY_NO_SPONSORSHIP_REASON = SIMPLIFY_NO_SPONSORSHIP_NOTE.split(";", 1)[0]
# The gap line such a listing gets in an international student's results
# (M121): the listing's label in quotes, then what we add, marked as ours.
_SIMPLIFY_NO_SPONSORSHIP_GAP = (
    f'Listing says: "{SIMPLIFY_NO_SPONSORSHIP_LABEL}" '
    "(our note: CPT/OPT may still apply for internships; check with the employer)"
)

# The class years the year layer scores a Simplify listing against when its
# row stores none: ours, not the employer's (see `score_eligibility`).
_SIMPLIFY_ASSUMED_YEARS = ("sophomore", "junior", "senior")


def citizenship_restriction_reason(opportunity: dict) -> str:
    """The reason line for an intl "no" or a citizenship rule, said as whose
    the restriction is (M96). A Simplify listing our collector labels "Does
    Not Offer Sponsorship" says that label as the collector states it (M110).

    Shared with the explain route, whose line for a record it excluded from an
    international student's results must not state as the program's a
    restriction this one hedges.
    """
    elig = faculty_safe_eligibility(opportunity)
    restricted_by = tuple(
        field for field, restricts in (
            ("international_friendly", elig.get("international_friendly", "unknown") == "no"),
            ("citizenship_required", elig.get("citizenship_required") is True),
        ) if restricts
    )
    basis = _intl_terms_basis(opportunity, restricted_by)
    if basis == "configured":
        return f"Our listing says this requires US citizenship or permanent residency{_NOT_ON_PAGE}"
    if basis == "read":
        return f"May require US citizenship or permanent residency{_OUR_READING}"
    if basis == "mixed":
        return f"May require US citizenship or permanent residency{_OUR_LISTING_AND_READING}"
    if (restricted_by == ("international_friendly",) and opportunity.get("source") == "simplify_internships"
            and elig.get("work_auth_notes") == SIMPLIFY_NO_SPONSORSHIP_NOTE):
        return _SIMPLIFY_NO_SPONSORSHIP_REASON
    return "Requires US citizenship or permanent residency"


def score_eligibility(
    profile: dict,
    opportunity: dict,
    skill_map: dict[str, float] | None = None,
) -> tuple[float, list[str], list[str]]:
    """Score eligibility (0-100). Returns (score, fit_reasons, gap_reasons).

    ``skill_map`` is the precomputed _parse_skills(profile hard_skills); rank_all
    passes it so the profile's skills are parsed once per request, not per opp.
    """
    is_faculty_contact = faculty_contact_claims_unverified(opportunity)
    elig = faculty_safe_eligibility(opportunity)
    reasons_fit = []
    reasons_gap = []
    # Year and major concerns from our own listing, added after the other
    # lines at the end. Collected by kind, not by wording: a restriction we
    # supplied also starts "Our listing …" and must keep its place.
    listing_gaps: list[str] = []

    # Year match (30% weight)
    student_year = (profile.get("year") or "").strip()
    # A class-year list the tagger derived is not a targeting claim, and this
    # layer is 30% of the eligibility score. The tagger read "graduating HIGH
    # SCHOOL seniors" out of one program's own sentence and wrote ['senior'];
    # the majors layer sixty lines below already refuses to grade against a
    # derived list (#862), and preferred_year is stamped by the same tagger in
    # the same call. Passing [] falls through to the neutral 40 that
    # _year_match_score already returns for an unknown year.
    stated_years = (
        [] if is_inferred(opportunity, "eligibility.preferred_year")
        else (elig.get("preferred_year") or [])
    )
    # Simplify's feed has no class-year field, so its rows store none (rows
    # retired before 2026-11-26 store the list below, which the collector then
    # wrote on every row). Sophomore to senior is our assumption for an
    # internship posting: it keeps the configured ranking weights, but never
    # becomes an employer eligibility statement. No line names it, and the
    # class years stay among the row's unknowns (`_decision_unknowns`).
    simplify = opportunity.get("source") == "simplify_internships"
    year_score = _year_match_score(
        student_year,
        _SIMPLIFY_ASSUMED_YEARS if simplify and not elig.get("preferred_year") else stated_years,
    )
    pref_years = [] if simplify and class_years_are_template(stated_years) else stated_years
    # A campus program spec's class years, like its majors below, are our
    # configuration unless the page text the row carries states them: they
    # still score as stated, but are not called the program's terms.
    years_are_configured = bool(stated_years) and configured_value_unstated(opportunity, "class_year")
    # A graduate student gets the year credit on any graduate-level list, but
    # only a list naming their own level, or graduate students generally, says
    # they are accepted: "PhD" does not say master's students.
    own_level_named = not _is_grad_year(student_year) or bool(
        {student_year.lower(), "graduate", "grad"} & {p.lower().strip() for p in pref_years})
    if year_score >= 80 and pref_years and (years_are_configured or own_level_named):
        reasons_fit.append(
            f"Your class year ({student_year}) may fit this program" if years_are_configured
            else f"Accepts {student_year} students"
        )
    elif not student_year or student_year.lower() == "unknown":
        # Neutral 40 (see _year_match_score) — the gap names the actual
        # problem (missing profile data) instead of fabricating a targeting
        # mismatch from a list the student may perfectly fit.
        reasons_gap.append("Add your class year to confirm year eligibility")
    elif year_score < 50:
        # "unknown" names no year: a faculty row's ["unknown"] says nothing
        # about who the opening is for.
        named_years = [p for p in pref_years if p and p.lower() != "unknown"]
        if _is_grad_year(student_year) and named_years and not any(
            _is_grad_year(p) for p in named_years
        ):
            if not years_are_configured:
                reasons_gap.append("For undergraduates — not a graduate-level opening")
            elif configured_fact(opportunity, "class_year").state == FACT_UNSTATED:
                listing_gaps.append(f"Our listing suggests this is for undergraduates{_NOT_ON_PAGE}")
        else:
            if named_years and not years_are_configured:
                reasons_gap.append(f"Typically targets {', '.join(named_years)}")
            elif named_years and configured_fact(opportunity, "class_year").state == FACT_UNSTATED:
                # The owner (2026-10-10): configured years the page text does
                # not state are still a concern, said as ours. Years that text
                # contradicts are for a person to read (`scripts/configured_facts_report.py`
                # lists them), not a shortfall to put to the student.
                listing_gaps.append(f"Our listing suggests {', '.join(named_years)} students{_NOT_ON_PAGE}")

    # Major match (20% weight)
    #
    # On a faculty record `majors` is the DEPARTMENT the professor sits in,
    # copied straight from config (faculty_graph writes
    # `"majors": dept.get("majors", [])`) — a label, never a requirement anyone
    # stated. Grading a mismatch against it invented a constraint the source
    # does not carry, and an expensive one: 80-85% of the 128,449 faculty
    # records missed any given student's major, each losing 20.4 eligibility
    # points, which is 9.2 of final score against a top-100 spread of about 14.
    # Working in another department is the ordinary shape of undergraduate
    # research, not a disqualification.
    #
    # This is the same call `enrich_opportunity` already makes one field over,
    # for the same reason: it refuses to infer skills_required for faculty
    # because a cold-email research contact must not be "routing a
    # research-curious student's match through a skills mismatch they never
    # should have been graded on."
    major_is_label = opportunity.get("source_type") == "faculty_research"
    major_is_inferred = is_inferred(opportunity, "eligibility.majors")
    # Same for a campus program spec's majors (see the class years above).
    major_is_configured = not major_is_inferred and configured_value_unstated(opportunity, "majors")
    major_labels = (
        faculty_positive_major_labels(opportunity)
        if major_is_label
        else (elig.get("majors") or [])
    )
    student_majors = [profile.get("major", "")] + (profile.get("secondary_interests") or [])
    major_score = _major_match_score(
        student_majors,
        major_labels,
        exploring=bool(profile.get("exploring")),
        label_only=major_is_label or major_is_inferred,
    )
    # A list that welcomes every major is a full fit for every student, as a
    # direct match is: a campus program spec writes ["all"] for "open to every
    # major", and beside majors it names (Duke's ["all", "ethics", "philosophy",
    # "public policy"]) "all" still welcomes the rest. It used to score as a
    # mismatch — 15 for a History student, below the 30 of a list naming no
    # major. A department label and a list we derived name no one's answer, so
    # they keep their scores.
    open_to_every_major = (
        major_score < 100
        and not (major_is_label or major_is_inferred)
        and any(is_all_majors_answer([major]) for major in major_labels)
    )
    if open_to_every_major:
        major_score = 100.0
    # Simplify derives majors from its listing category. They can explain
    # subject relevance, but cannot establish employer preferences.
    display_as_inferred = major_is_inferred or simplify
    if major_is_label and major_score >= 100:
        reasons_fit.append("This faculty member's department aligns with your major")
    elif major_is_label and major_score >= 70:
        reasons_fit.append("This faculty member's department is related to your major")
    elif display_as_inferred and major_score >= 100:
        reasons_fit.append("Your major may fit this field")
    elif display_as_inferred and major_score >= 70:
        reasons_fit.append("Your major may be related to this field")
    elif (open_to_every_major and major_is_configured
          and configured_fact(opportunity, "majors").state == FACT_UNSTATED):
        # Said as ours where the page text says nothing of it. A list holding
        # the all-majors answer is contradicted only where the page welcomes
        # every major (that is what contradicts the majors named beside it),
        # so that page gets the plain line below too.
        reasons_fit.append(f"Our listing says this is open to all majors{_NOT_ON_PAGE}")
    elif open_to_every_major:
        reasons_fit.append("Open to all majors")
    elif major_is_configured and major_score >= 100:
        reasons_fit.append(f"Your major ({profile.get('major', '')}) may fit this program")
    elif major_is_configured and major_score >= 70:
        reasons_fit.append(f"Your major ({profile.get('major', '')}) may be related to this program")
    elif major_score >= 100:
        reasons_fit.append(f"Your major ({profile.get('major', '')}) is a direct match")
    elif major_score >= 70:
        reasons_fit.append(f"Your major ({profile.get('major', '')}) is closely related to requirements")
    elif (
        major_score < 50
        and elig.get("majors")
        and not major_is_label
        and not display_as_inferred
    ):
        # Only a REAL preference list earns a gap: an open posting (majors=[])
        # scores 30 too, and previously emitted the nonsensical gap "Prefers ".
        # A department label earns none either — "Prefers Bioengineering" put a
        # preference in a professor's mouth that no page of theirs states.
        #
        # Nor does a list we derived. uiuc_sro maps a coarse research-area
        # label to a fixed bank of majors — _research_area_to_majors, whose own
        # docstring says "approximate" — so a UW-Madison biology program filed
        # under "Medicine & Health" came out preferring ECE, Physics and CS,
        # and told a biology student so.
        if not major_is_configured:
            reasons_gap.append(f"Prefers {', '.join(elig.get('majors', []))}")
        elif configured_fact(opportunity, "majors").state == FACT_UNSTATED:
            # Said as ours, like the class years above.
            listing_gaps.append(f"Our listing suggests {', '.join(elig['majors'])} majors{_NOT_ON_PAGE}")

    intl_score = 100.0
    if profile.get("international_student"):
        friendly = elig.get("international_friendly", "unknown")
        # Honor an explicit citizenship_required flag even when the tagger never
        # reconciled international_friendly (it can stay 'unknown') — otherwise a
        # US-only posting shows an F-1 student a clean ~60 "verify" match instead
        # of a restricted one. Same restriction the 'no' branch applies; matters
        # as domestic / US-only sources enter the corpus.
        if simplify_no_sponsorship_only(opportunity, elig):
            intl_score = INTL_NO_SPONSORSHIP_INTERNSHIP_SCORE
            reasons_gap.append(_SIMPLIFY_NO_SPONSORSHIP_GAP)
        elif friendly == "no" or elig.get("citizenship_required") is True:
            intl_score = 0.0
            # The score is the record's either way; the sentence says whose
            # restriction it is when we, not the program, supplied it (M96).
            reasons_gap.append(citizenship_restriction_reason(opportunity))
        elif friendly == "unknown":
            # DQ-6: "unknown" covers 37% of the corpus (mostly internships whose
            # source sponsorship field was blank). For internships specifically,
            # a flat deterrent over-discourages the primary audience — most allow
            # CPT/OPT — so both the score and the message stay verify-don't-rule-out.
            if opportunity.get("opportunity_type") == "internship":
                intl_score = INTL_UNKNOWN_INTERNSHIP_SCORE
                reasons_gap.append(
                    "International eligibility unclear — many internships qualify "
                    "for CPT/OPT; confirm with the employer"
                )
            else:
                intl_score = INTL_UNKNOWN_SCORE
                reasons_gap.append(
                    "International eligibility is not stated — confirm when "
                    "contacting the faculty member"
                    if is_faculty_contact
                    else "International eligibility unclear — verify before applying"
                )
        else:
            basis = _intl_terms_basis(opportunity, ("international_friendly",))
            reasons_fit.append(
                f"Our listing says this is open to international students{_NOT_ON_PAGE}"
                if basis == "configured"
                else f"Open to international students{_OUR_READING}"
                if basis == "read"
                else "Open to international students"
            )

    # Skill overlap (15% weight). Evidence-backed rolling postings such as SRO
    # entries may omit fixed requirements because they adapt to the applicant.
    # A faculty directory contact is not a rolling posting and cannot earn this
    # boost merely because an old collector stamped is_rolling=True.
    required_skills_list = _bounded_skill_labels(elig.get("skills_required"))
    requirements_are_ours = skills_basis(opportunity, "eligibility.skills_required") is not None
    stated_required_skills = [] if requirements_are_ours else required_skills_list
    # An SRO row whose deadline is the database's "Anticipated" date was
    # rolling only because that date did not parse. It keeps this boost until
    # the owner decides whether an estimated deadline should: dropping it
    # costs those rows about 2 points.
    sro_estimate = opportunity.get("source") == "uiuc_sro" and opportunity.get("deadline_is_estimate") is True
    if (
        not stated_required_skills
        and (opportunity.get("is_rolling") or sro_estimate)
        and not faculty_contact_claims_unverified(opportunity)
    ):
        skill_score = 60.0
    else:
        skill_score = _skill_overlap_score(
            profile.get("hard_skills", []),
            stated_required_skills,
            skill_map=skill_map,
        )
    # Optional/derived labels can indicate relevance, but a missing one must
    # never score below a record with unknown requirements. Optional matches
    # cannot compensate for a separately stated hard requirement either.
    preferred_skills = _bounded_skill_labels(elig.get("skills_preferred"))
    mentioned_skills = _mentioned_skill_labels(opportunity)
    if not stated_required_skills:
        soft_skills = list(dict.fromkeys(
            (required_skills_list if requirements_are_ours else []) + preferred_skills + mentioned_skills
        ))
        skill_score = max(skill_score, _skill_overlap_score(profile.get("hard_skills", []), soft_skills, skill_map=skill_map))
    student_skill_map = skill_map if skill_map is not None else _parse_skills(profile.get("hard_skills", []))
    required_raw = required_skills_list
    matched_skills = []
    missing_skills = []
    for r in required_raw:
        canon = _canonicalize_skill(r)
        if canon in student_skill_map or r.lower().strip() in student_skill_map:
            matched_skills.append(r)
        else:
            missing_skills.append(r)

    # Whether the requirement list is the program's or ours. 2,767 of the 6,349
    # records carrying required skills — 43.6% — were written by the LLM tagger
    # from page prose that never listed any: a wet-lab biology REU "requires"
    # Python, an undergraduate research consortium "requires" Git. The stamp
    # has been in the data since #826 and nothing in the matcher has ever read
    # it, so those inventions came back to the student as fact, and as a
    # shortfall: "Missing skills: Stata" on a program whose own page lists only
    # timing and a deadline.
    #
    # An unstamped list is ours too outside hand-curated rows (M22), by the
    # rule the detail facts and the wire's skills_attribution use: NSF REU
    # lists are a keyword bank run over the award abstract, campus program
    # lists a scan of prose (99 of the 131 actionable rows with a required
    # list on 2026-10-17, among them "Python, MATLAB" on Caltech's Amgen
    # Scholars biology program).
    #
    # Their overlap remains a positive signal, but a missing inferred skill
    # cannot reduce eligibility or be described as a program requirement.

    if matched_skills:
        skill_detail_parts = []
        raw_skills = profile.get("hard_skills", [])
        level_map = {}
        for s in raw_skills:
            if isinstance(s, dict):
                level_map[s.get("name", "").lower()] = s.get("level", "beginner")
            elif hasattr(s, "name"):
                level_map[getattr(s, "name", "").lower()] = getattr(s, "level", "beginner")

        for r in matched_skills:
            lvl = level_map.get(r.lower(), level_map.get(_canonicalize_skill(r), ""))
            if lvl == "expert":
                skill_detail_parts.append(f"{r} (expert)")
            elif lvl == "experienced":
                skill_detail_parts.append(f"{r} (experienced)")
            else:
                skill_detail_parts.append(r)

        expert_count = sum(1 for r in matched_skills if level_map.get(r.lower(), level_map.get(_canonicalize_skill(r), "")) in ("expert", "experienced"))
        if expert_count >= 2 and skill_score >= 70:
            label = "Strong tech stack fit"
        elif skill_score >= 70:
            label = "Tech stack overlap"
        else:
            label = "Partial skill match"
        if requirements_are_ours:
            reasons_fit.append(f"{label}: {', '.join(skill_detail_parts)}")
        else:
            reasons_fit.append(f"{label}: {', '.join(skill_detail_parts)} — {len(matched_skills)}/{len(required_raw)} required")
    if missing_skills and not requirements_are_ours:
        reasons_gap.append(f"Missing skills: {', '.join(missing_skills)}")

    if not stated_required_skills:
        already_shown = {_canonicalize_skill(skill) for skill in matched_skills}
        for labels, label in (
            (preferred_skills, "Skills mentioned in the description"
             if skills_basis(opportunity, "eligibility.skills_preferred") is not None else "Preferred skill overlap"),
            (mentioned_skills, "Skills mentioned in the description"),
        ):
            matches = [skill for skill in labels if _canonicalize_skill(skill) in student_skill_map
                       and _canonicalize_skill(skill) not in already_shown]
            if matches:
                reasons_fit.append(f"{label}: {', '.join(matches)}")
                already_shown.update(_canonicalize_skill(skill) for skill in matches)

    # Type preference match (15% weight)
    type_score = _type_preference_score(
        profile.get("seeking_type", []),
        opportunity.get("opportunity_type", "")
    )
    _otype_label = opportunity.get("opportunity_type", "").replace("_", " ")
    if type_score >= 80:
        reasons_fit.append(f"Matches your interest in {_otype_label}")
    elif type_score < 50:
        reasons_gap.append(f"This is a {_otype_label} — not your primary target type")

    # Major is the product's core differentiator, so it carries more of the
    # eligibility layer than the original 0.20 (which was too weak to reorder — an
    # exact major match moved final score only ~9%). ELIG_MAJOR_WEIGHT (default
    # 0.24) is moderate on purpose: strong enough to steer, not so strong it
    # OVERRIDES an explicit stated interest. The remaining weight keeps the
    # original year:intl:skill:type = 30:20:15:15 proportion so the layer sums to
    # 1.0. Deliberately NOT a second raw multiplier (the RANK-3 regression) —
    # major fit still lives in exactly one place.
    mw = ELIG_MAJOR_WEIGHT
    rem = 1.0 - mw
    total = (
        rem * 0.375 * year_score
        + mw * major_score
        + rem * 0.25 * intl_score
        + rem * 0.1875 * skill_score
        + rem * 0.1875 * type_score
    )
    # A year or major concern from our own listing goes after the other lines
    # here (citizenship, however it is worded, skills, type). The ranker then
    # adds its own eligibility lines (topic, dates, graduate level), and
    # readiness and upside follow: the compare view, the local summary and the
    # AI prompt read only the first two or three.
    reasons_gap.extend(listing_gaps)
    return total, reasons_fit, reasons_gap


def score_readiness(
    profile: dict,
    opportunity: dict,
    course_sets: tuple[frozenset[str], frozenset[str]] | None = None,
    experience_basis: dict | None = None,
) -> tuple[float, list[str], list[str]]:
    """Score readiness (0-100). ``course_sets`` is ``_student_course_sets(profile)``, read once by rank_all."""
    is_faculty_contact = faculty_contact_claims_unverified(opportunity)
    app = {} if is_faculty_contact else (opportunity.get("application") or {})
    reasons_fit = []
    reasons_gap = []

    # Resume (25%)
    resume_score = 100.0 if profile.get("resume_ready") else 30.0
    if not profile.get("resume_ready"):
        if app.get("requires_resume") != "yes":
            resume_score = 60.0
        elif opportunity.get("source") != "simplify_internships":
            reasons_gap.append("Resume required — prepare one before applying")

    # Experience (20%)
    exp_map = {"strong": 100, "some": 70, "beginner": 40, "none": 20}
    exp_score = exp_map.get(profile.get("experience_level", "none"), 20)
    if exp_score >= 70:
        reasons_fit.append(
            "Your experience can support a thoughtful faculty outreach"
            if is_faculty_contact
            else "Your experience level is competitive"
        )
    elif exp_score <= 30 and not bu_stars.checked_window(opportunity):
        reasons_gap.append(
            "Your experience signal is limited — ask what preparation would help"
            if is_faculty_contact
            else "Limited prior experience — position may be competitive"
        )

    if experience_basis:
        # One bounded target-specific increment, independent of overlapping terms
        # or repeated résumé entries. It does not affect eligibility or skill levels.
        exp_score = min(100.0, exp_score + 20.0)
        reason = ("Confirmed work used a method named by this listing: " if experience_basis["target_source"] == "stated_requirement"
                  else "Confirmed work used a method named in the source's research topics: ")
        reasons_fit.append(reason + experience_basis["method"])

    # M13: a planned course is not preparation the student has; in-progress
    # and unmarked courses count as every named course did before statuses
    # existed.
    student_courses, course_tokens = course_sets if course_sets is not None else _student_course_sets(profile)
    course_score = _coursework_score(student_courses, opportunity, course_tokens=course_tokens)

    # Cold email (15%)
    email_score = 100.0 if profile.get("can_cold_email") else 40.0
    if profile.get("can_cold_email"):
        reasons_fit.append("You're comfortable with direct outreach")

    # Application effort vs readiness (20%)
    effort = app.get("application_effort", "medium")
    effort_map = {"low": 90, "medium": 60, "high": 30}
    effort_score = effort_map.get(effort, 60)
    if effort == "low":
        reasons_fit.append("Low application effort — quick to apply")
    elif effort == "high":
        reasons_gap.append("High application effort — plan time for materials")

    total = 0.25 * resume_score + 0.20 * exp_score + 0.20 * course_score + \
            0.15 * email_score + 0.20 * effort_score
    return total, reasons_fit, reasons_gap


_MENTOR_KEYWORDS = ("mentor", "training", "learn", "guided", "supervision", "teach", "onboard")
_PATHWAY_KEYWORDS = ("publication", "paper", "co-author", "return", "continue", "conference", "thesis")
# The ones the line of that score names. A program that "continues to foster"
# and asks for a "research paper" mentions none of them.
_PATHWAY_NAMED = frozenset({"publication", "co-author", "conference", "thesis"})

# These are stems, so a suffix must still count ("mentored", "teaching",
# "publications" are all the signal). What must not count is the stem buried
# inside an unrelated word: "synthesis" was scoring as thesis on 399 of the 453
# records that matched it, and "newspaper" as paper. Anchoring the left side
# only keeps every inflection and drops every embedding.
_UPSIDE_STEM_RES = {
    stem: re.compile(rf"(?<!\w){re.escape(stem)}")
    for stem in _MENTOR_KEYWORDS + _PATHWAY_KEYWORDS
}

# "machine learning" is what a lab studies, not an offer to teach the student
# anything. It was the only "learn" token in 1,160 records, each of which drew a
# mentorship point for naming its own research topic.
_ML_TOPIC_RE = re.compile(
    r"(?:machine|deep|reinforcement|statistical|transfer|federated|supervised"
    r"|unsupervised|representation|self-?supervised|contrastive|adversarial"
    r"|continual|meta)[\s-]+learning"
)


def score_upside(
    profile: dict,
    opportunity: dict,
    precomputed_sim: float | None = None,
    implicit_keywords: set[str] | None = None,
    desired_overlap: set[str] | None = None,
    interests: "_ProfileInterests | None" = None,
    typed_sim: float | None = None,
) -> tuple[float, list[str], list[str]]:
    """Score upside (0-100). ``precomputed_sim`` lets rank_all supply a batched
    research-interest similarity (identical to the per-pair value) instead of
    recomputing it here per opportunity. ``implicit_keywords`` is the student's
    major-derived field steer (see ``_profile_implicit_keywords``).
    ``desired_overlap`` is the caller-precomputed chip overlap (rank_opportunity
    computes it once for both this layer and field_relevant); None means
    compute it here. ``interests`` is the profile's _ProfileInterests; None
    prepares it here."""
    if interests is None:
        interests = _ProfileInterests(profile)
    st = _opp_static(opportunity)
    is_faculty_contact = faculty_contact_claims_unverified(opportunity)
    reasons_fit = []
    reasons_gap = []

    # Paid (20%)
    # Canonical unknown policy: null, empty, missing key, and unrecognized
    # enum all collapse to "unknown" → 40. (Previously an explicit null scored
    # 50 while a missing key scored 40 — the same unknown fact, two scores.)
    paid_map = {"yes": 100, "stipend": 80, "unknown": 40, "no": 25}
    paid_value = "unknown" if is_faculty_contact else (opportunity.get("paid") or "unknown")
    paid_score = paid_map.get(paid_value, 40)
    # The score is the record's pay value either way; the SENTENCE is a claim
    # about the program's terms, and 220 records carry a value _detect_paid_
    # from_text read off prose — one of them says only "in many cases, funding
    # or a stipend". An NSF Site keeps the sentence: `policy:` names a
    # published requirement of the funding program, not a reading of its page.
    if paid_score >= 70 and not is_read_off_the_page(opportunity, "paid"):
        reasons_fit.append("Paid opportunity" if paid_score == 100 else "Includes stipend")

    # First-experience friendly (25%). Class-year eligibility is not evidence
    # that a posting welcomes applicants without prior research experience;
    # only the dedicated explicit field may earn this claim.
    first_exp_score = 40.0  # Default: no signal of freshman-friendliness
    if st.first_exp:
        first_exp_score = 100.0
        reasons_fit.append("Explicitly welcomes first-time researchers")

    # On-campus convenience (10%). This is a location signal, never a work-
    # authorization conclusion: employment/funding rules depend on the actual
    # arrangement and cannot be inferred from the campus alone.
    on_campus = None if is_faculty_contact else opportunity.get("on_campus")
    campus_score = 80.0 if on_campus else 50.0
    if on_campus is True:
        opp_school = opportunity.get("school")
        home_school = profile.get("home_school")
        if opp_school and home_school and opp_school == home_school:
            campus_score = 90.0
            reasons_fit.append("At your university")

    # Brand/prestige (15%)
    brand_score = st.brand_score
    if st.brand_reason:
        reasons_fit.append(st.brand_reason)

    mentor_score = st.mentor_score
    pathway_score = st.pathway_score
    if st.pathway_reason and not faculty_contact_claims_unverified(opportunity):
        reasons_fit.append("Its description mentions publications, conferences or a thesis")

    keyword_score = 25.0
    opp_keywords = st.kw_set
    # (line, the chips it names): the chips the row's own words name, then
    # the ones that rest only on keywords that are ours (M155).
    interest_lines: list[tuple[str, list[str]]] = []
    added_lines: list[tuple[str, list[str]]] = []
    interest_overlap: set[str] = set()
    if opp_keywords:
        interest_overlap = (
            desired_overlap if desired_overlap is not None
            else interests.chips.overlap(st.ov_kws)
        )
        if interest_overlap:
            keyword_score = min(100.0, 50.0 + len(interest_overlap) * 25)
            # A passage (see _TERM_MAX) counts toward the score, but no line names it.
            terms = sorted(t for t in interest_overlap if len(t) <= _TERM_MAX)
            hedged = {
                t for t in terms
                if st.topics_ours and not any(_named_re(t).search(text) for text in st.own_words)
            }
            for lead, lines, said in (
                (_THEIR_INTERESTS, interest_lines, [t for t in terms if t not in interests.added]),
                (_ADDED_INTERESTS, added_lines, [t for t in terms if t in interests.added]),
            ):
                for named, ending in (
                    ([t for t in said if t not in hedged], ""), ([t for t in said if t in hedged], _OUR_TOPICS),
                ):
                    if named:
                        named = named[:_LINE_TERMS]
                        lines.append((f"{lead}{', '.join(named)}{ending}", named))
            reasons_fit.extend(line for line, _ in interest_lines)

    # Implicit major→topic steer: lifts the 25.0 baseline tier for a student who
    # gave no explicit interests, so changing major actually reorders results.
    # CAPPED at IMPLICIT_MAJOR_KEYWORD_CEILING (below the good_match bucket floor)
    # and max()-folded, so it never raises an opportunity above a real explicit
    # interest match. Silent — explicit/structural signals carry the headline.
    # A row that names only its field ("economics") says no more than the
    # department label _empty_interest_major_bonus has already counted.
    if implicit_keywords and opp_keywords and st.topic_has_specific:
        imp_hits = len(opp_keywords & implicit_keywords)
        if imp_hits:
            keyword_score = max(
                keyword_score,
                min(IMPLICIT_MAJOR_KEYWORD_CEILING, 25.0 + imp_hits * IMPLICIT_MAJOR_PER_HIT),
            )

    research_text = interests.research_text

    specific_kw = st.specific_kw
    lab_label = st.lab_label

    if research_text and (st.has_desc or specific_kw):
        # Both the batched (rank_all) and per-pair sims are corpus-fitted TF-IDF,
        # so the same scale applies either way and the two paths score identically.
        sim = (
            precomputed_sim if precomputed_sim is not None
            else _text_similarity(interests.query_text, _similarity_corpus(opportunity))
        )
        keyword_score = max(keyword_score, min(100.0, 15.0 + sim * SIMILARITY_SCALE_TFIDF))
        # The lines below name display_kw as the row's work. On a row whose
        # keywords are ours (the detail page's rule), those are a category we
        # mapped or a tag we typed, so no line is written and the interest
        # lines carry the match (M171); nor on a row whose keywords are a
        # feed's category labels, which name no work (M174). Stamped keywords
        # never reach display_kw and keep the "topics we inferred" line.
        if sim > 0.15 and not ((st.topics_ours or st.kw_labels) and st.display_kw):
            pre_sim_len = len(reasons_fit)
            # Display only genuine research areas — drop role/format tokens so a
            # job title never reads as a topic ("...work on CV, research assistant").
            display_kw = st.display_kw
            work = ", ".join(display_kw[:3])
            # Name the interest terms that actually overlap the lab's areas rather
            # than echoing a mid-word slice of the student's free-text interests.
            overlap = [kw for kw in display_kw if interests.in_research_text[kw]]
            interest_phrase = ", ".join(overlap[:3])
            if display_kw and lab_label:
                reasons_fit.append(
                    f"Your interest in {interest_phrase} closely matches {lab_label}'s work on {work}"
                    if interest_phrase
                    # No literal overlap: the similarity is between the student's
                    # prose and the lab's description, and the words in `work`
                    # are the lab's, not the student's. A tester whose profile
                    # said "machine learning, artificial intelligence" was told
                    # their interests aligned closely with a professor's work
                    # on security — the one area they had not mentioned. State
                    # what the lab works on; do not put the alignment in the
                    # student's mouth.
                    else f"{lab_label} also works on {work}"
                )
            elif display_kw:
                reasons_fit.append(
                    f"Your interest in {interest_phrase} closely matches their work on {work}"
                    if interest_phrase
                    else f"They also work on {work}"
                )
            elif lab_label and (
                st.kw_inferred
                or not is_faculty_contact
                # A faculty row's description is ours, written from its fields
                # (neutralize_unverified_faculty_claims). Unless it names
                # research areas of the row's own, the similarity compared
                # that template, and nothing the professor wrote gives them a
                # focus area (M169).
                or faculty_profile_summary_fields(opportunity)["research_areas"] is not None
            ):
                # The similarity is to the student's stated interests, which
                # are never their background or experience (M13). When
                # display_kw is empty because the keywords are inferred (a
                # department's field, OpenAlex topics), the similarity rests
                # on those, not on a focus area the row states (M155).
                lead = _ADDED_ALIGN if typed_sim is not None and typed_sim <= 0.15 else "Your research interests align"
                reasons_fit.append(
                    f"{lead} with topics we inferred for {lab_label}"
                    if st.kw_inferred
                    else f"{lead} with {lab_label}'s focus area"
                )
            # If the similarity reason re-mentions every keyword from the bare
            # "Matches your interests" reason, that earlier reason is pure
            # repetition — drop it. Partial or disjoint coverage keeps both,
            # since the bare reason still names keywords the similarity reason
            # doesn't. A line with no display_kw names no topic, so a chip that
            # is only inside its wording ("cs" in "topics") is no repetition;
            # nor is one inside another word ("ai" in "aircraft").
            if interest_lines and display_kw and len(reasons_fit) > pre_sim_len:
                for line, terms in interest_lines:
                    if all(_repeat_re(kw).search(reasons_fit[-1]) for kw in terms):
                        reasons_fit.remove(line)
    reasons_fit.extend(line for line, _ in added_lines)

    has_skill_signal = st.has_skill_signal
    if opportunity.get("source_type") == "faculty_research":
        # Faculty postings (uiuc_faculty + ucb_*_faculty — source_type
        # 'faculty_research' is carried by exactly the faculty collectors) have
        # template-generated descriptions, so the mentor / pathway keyword scans
        # are a flat constant across ~all of them and don't differentiate labs
        # (C4). Redirect their combined weight into keyword_score
        # (research-interest similarity) so faculty are ranked by topical fit
        # instead of a shared constant. Other layers (paid/first-exp/
        # campus/brand) keep their weights.
        if has_skill_signal:
            total = 0.15 * paid_score + 0.15 * first_exp_score + 0.10 * campus_score + \
                    0.10 * brand_score + 0.50 * keyword_score
        else:
            total = 0.10 * paid_score + 0.10 * first_exp_score + 0.10 * campus_score + \
                    0.10 * brand_score + 0.60 * keyword_score
    elif has_skill_signal:
        total = 0.15 * paid_score + 0.15 * first_exp_score + 0.10 * campus_score + \
                0.10 * brand_score + 0.15 * mentor_score + 0.15 * pathway_score + 0.20 * keyword_score
    else:
        total = 0.10 * paid_score + 0.10 * first_exp_score + 0.10 * campus_score + \
                0.10 * brand_score + 0.15 * mentor_score + 0.10 * pathway_score + 0.35 * keyword_score
    return total, reasons_fit, reasons_gap


def _stretch_score(raw: float) -> float:
    """Widen the score distribution so matches spread out visibly.

    The weighted-sum raw score tends to cluster in 45-75 because every
    sub-score has a ~40 default floor for unknowns. We mostly preserve
    raw, but apply a gentle sigmoid pull (strong at the extremes, weak
    in the middle) plus a subtract-midpoint amplification so signal
    differences in the 70-90 zone aren't compressed. Knobs in config.py.
    """
    x = max(0.0, min(100.0, raw))
    sig = 1.0 / (1.0 + math.exp(-STRETCH_SIGMOID_K * (x - STRETCH_MIDPOINT)))
    stretched = sig * 100.0
    blended = (1.0 - STRETCH_BLEND) * x + STRETCH_BLEND * stretched
    return max(0.0, min(100.0, blended))


def _compute_weights(search_weight: int, exploring: bool = False) -> dict[str, float]:
    """Blend scoring weights based on the search_weight slider (0-100).

    0   = pure research interests  → boost upside (keyword/interest matching)
    50  = balanced (default)
    100 = pure resume/experience   → boost readiness (skills, resume, coursework)
    """
    sw = max(0, min(100, search_weight))
    t = sw / 100.0

    # The layer weights are deliberately left alone. Readiness barely varies
    # BETWEEN two faculty records (spread 0.23-0.88 against 5.3-15.2 for the
    # other two layers), which is why the slider needed a coursework term of its
    # own — but it does separate faculty records from programs, because a
    # program states an application effort and a professor does not. Moving its
    # weight to eligibility on the right half was measured and reverted: it sent
    # the first professor a UIUC ECE student sees from rank 42 to rank 256, and
    # left zero faculty in the top 100. Programs carry filled-in eligibility;
    # professors do not, so eligibility weight buys programs.
    elig = WEIGHTS_DEFAULT.eligibility - 0.05 * abs(t - 0.5) * 2
    readiness = (WEIGHTS_DEFAULT.readiness - 0.10) + 0.20 * t
    upside = 1.0 - elig - readiness
    weights = {"eligibility": elig, "readiness": readiness, "upside": max(0.05, upside)}

    if exploring:
        # De-emphasize readiness (resume/skills): an explorer is early-stage and
        # shouldn't rank primarily on application-readiness. Move the freed weight
        # to eligibility + upside (fit + intrinsic appeal). Bounded so readiness
        # never drops below 0.05.
        drop = min(EXPLORE_READINESS_DROP, weights["readiness"] - 0.05)
        if drop > 0:
            weights["readiness"] -= drop
            weights["eligibility"] += drop * 0.5
            weights["upside"] += drop * 0.5

    return weights


_GENERIC_KEYWORDS = frozenset({
    "undergraduate", "research", "summer", "program", "internship",
    "opportunity", "assistant", "student", "uiuc", "illinois",
    "computer science", "artificial intelligence", "machine learning",
    "engineering", "science", "technology", "department",
})

# Tokens too broad to carry topic alignment ON THEIR OWN. A single shared
# "science"/"computer"/"data" token between a CompE/ML student and a
# "computational social science" lab is corpus noise, not a topical match — it
# floated humanities/soc-sci labs into good_match (RANK-9 false promote). A
# multi-word real area still aligns on its distinctive token ("computer VISION",
# "MACHINE learning"); only the lone broad token is suppressed. Deliberately
# curated (NOT derived from _GENERIC_KEYWORDS, which contains the real areas
# "machine learning"/"artificial intelligence" that MUST stay alignable).
_LOW_SIGNAL_ALIGN_TOKENS: frozenset[str] = frozenset({
    "science", "sciences", "scientific", "computer", "computers",
    "computational", "data", "social", "technology", "technologies",
    "engineering", "information", "systems", "system", "studies", "applied",
    "general", "theory", "analysis", "methods", "design", "development",
    "advanced", "modern", "interdisciplinary", "quantitative",
})


# Role / format / process tokens that describe the POSTING, not the lab's
# research area. They are multi-word (so they slip past the single-token
# _GENERIC_KEYWORDS) and would otherwise surface as a fake topical area in
# headlines/reasons (e.g. "...work on computer vision, research assistant, deep
# learning"). Filtered in the DISPLAY paths ONLY — never in
# _extract_specific_keywords, which also feeds _topic_alignment_penalty;
# stripping there would flip a role-only admin row's deserved mismatch penalty
# (0.80) to a neutral 1.0 "unknown" and promote it.
_ROLE_PROCESS_TOKENS = frozenset({
    "undergraduate research", "research assistant", "summer research",
    "research experience", "research opportunity", "reu", "fellowship",
    "paid", "our", "portal", "interest", "interests", "research interest", "research interests",
})


def _topical_keywords(keywords: list[str]) -> list[str]:
    """Drop role/format tokens for display — keep only genuine research areas."""
    return [kw for kw in keywords if kw.lower() not in _ROLE_PROCESS_TOKENS]


def _desired_field_overlap(desired: set[str], opp_keywords: list[str]) -> set[str]:
    """Which of the student's desired-field chips align with an opportunity's
    keywords. Exact set intersection (the prior logic) is 100% blind to the
    OpenAlex enrichment: a 'machine learning' chip never matched an enriched
    keyword 'multimodal machine learning', so every enriched faculty was denied
    the strong interest bonus and the 'Matches your interests' reason. This
    mirrors _topic_alignment_penalty's containment matching so credit and
    demotion are symmetric: exact/canonical equality always counts, and bounded
    (len>=4, word-boundary) bidirectional containment adds the long-phrase
    matches. A low-signal single-token chip ('data', 'systems') only counts on
    exact equality, so it can't blanket-match via containment. Returns the CHIP
    labels (what the student asked for) for the reason text.

    A ranking matches through _ProfileInterests, which finds a keyword inside
    a chip with _kw_word_re; here _word_re finds it, as it finds a chip inside
    a keyword."""
    if not desired or not opp_keywords:
        return set()
    return _ChipMatch(desired, _word_re).overlap(
        [k.lower().strip() for k in opp_keywords if k and k.strip()]
    )


_NO_CHIPS: frozenset[str] = frozenset()
# A chip of this many words or more is a sentence ("i want to study how neural
# circuits encode memory"), and one word of it is not what it is about: a
# keyword found inside it matches only when the keyword has two words or more
# (checklist M174).
_SENTENCE_WORDS = 6


def _word_count(term: str) -> int:
    """How many words ``term`` has, split on spaces and hyphens as _TERM_GAP
    splits them ("end-to-end" has three); a piece with no letter or digit is
    no word."""
    return sum(1 for word in re.split(_TERM_GAP, term.translate(_GAP_FOLD)) if any(ch.isalnum() for ch in word))


# Words that stand for another subject in their other number when they are
# typed alone: a linguist's "language" is not "programming languages", and
# "securities" are not food security. "Stem cell" is "stem cells", and who
# types "languages" or "cells" also means what pages call language or cell.
_TWO_SUBJECTS = frozenset({
    "language", "security", "securities", "structure", "structures", "communication", "film", "game", "games",
    "cell", "space",
})


class _ChipMatch:
    """_desired_field_overlap's test, one keyword at a time.

    Whether a chip aligns depends only on the chip and each keyword, so one
    ranking decides each distinct keyword once and a row takes the union over
    its keywords. A term becomes a pattern only once it is a plain substring,
    which every match of the pattern is: a chip longer than every keyword is
    never compiled. ``reverse_re`` builds the pattern for a keyword found
    inside a chip, which says nothing for the chips in ``whole``: "memory" is
    not the topic "hippocampal memory" that the small model added.
    """

    __slots__ = ("_labels", "_canonical", "_forward", "_reverse", "_sentences", "_reverse_re", "_decided")

    def __init__(
        self, desired: set[str], reverse_re: Callable[[str], "re.Pattern[str]"], computing: bool = True,
        whole: frozenset[str] = frozenset(),
    ) -> None:
        # Stripped chip -> the chips as the student wrote them, which the
        # reason text names. One with an initialism is looked for as its words
        # too: "CV" finds the keyword "computer vision".
        labels: dict[str, set[str]] = {}
        for d in desired:
            dl = d.lower().strip()
            if dl:
                labels.setdefault(dl, set()).add(d)
                labels.setdefault(_spell_out(dl, computing), set()).add(d)
        # "Lasers" finds "laser physics", and "compiler" finds "compilers".
        for dl in tuple(labels):
            head, _, last = dl.rpartition(" ")
            for form in _number_forms(last):
                if head or _LOW_SIGNAL_ALIGN_TOKENS.isdisjoint((dl, form)) and dl not in _TWO_SUBJECTS:
                    labels.setdefault(f"{head} {form}".lstrip(), set()).update(labels[dl])
        canonical: dict[str, list[str]] = {}
        for dl in labels:
            canonical.setdefault(_canonicalize_skill(dl), []).append(dl)
        # A bare low-signal token ("data", "systems") matches only exactly —
        # never by containment, which would float it in on any "data
        # visualization"/"distributed systems" keyword.
        contained = [dl for dl in labels if " " in dl or dl not in _LOW_SIGNAL_ALIGN_TOKENS]
        self._labels = labels
        self._canonical = canonical
        self._forward = sorted((dl for dl in contained if len(dl) >= 4), key=len)
        self._reverse = sorted((dl for dl in contained if not labels[dl] <= whole), key=len, reverse=True)
        self._sentences = frozenset(dl for dl in contained if _word_count(dl) >= _SENTENCE_WORDS)
        self._reverse_re = reverse_re
        self._decided: dict[str, frozenset[str]] = {}

    def overlap(self, keywords: list[str] | tuple[str, ...]) -> set[str]:
        """The chips aligned with any of ``keywords`` (lower-cased, stripped, non-empty)."""
        matched: set[str] = set()
        if not self._labels:
            return matched
        decided = self._decided
        for k in keywords:
            chips = decided.get(k)
            if chips is None:
                chips = decided[k] = self._keyword_chips(k)
            matched |= chips
        return matched

    def _keyword_chips(self, k: str) -> frozenset[str]:
        # Equal canonical forms, which equal terms have, or a chip whose
        # canonical form is the keyword itself.
        canonical = self._canonical
        terms = set(canonical.get(_canonicalize_skill(k), ()))
        terms.update(canonical.get(k, ()))
        for dl in self._forward:
            if len(dl) > len(k):
                break
            if dl not in terms and dl in k and _word_re(dl).search(k):
                terms.add(dl)
        # Reverse containment (opp keyword inside the chip) needs the SAME
        # low-signal guard as the chip side above: without it a faculty whose
        # only keyword is a broad department token ("engineering", "science",
        # "systems") word-matches inside a specific chip ("chemical engineering",
        # "computer science") and blanket-credits it into the strong-interest
        # tier. A distinctive keyword ("physics" ⊂ "quantum physics") still
        # counts — only lone broad tokens are suppressed.
        if len(k) >= 4 and (" " in k or k not in _LOW_SIGNAL_ALIGN_TOKENS):
            for dl in self._reverse:
                if len(dl) < len(k):
                    break
                # The keyword's words are counted only once a sentence holds
                # it: counting them for every keyword slowed each ranking.
                if (
                    dl not in terms
                    and k in dl
                    and (dl not in self._sentences or _word_count(k) >= 2)
                    and self._reverse_re(k).search(dl)
                ):
                    terms.add(dl)
        if not terms:
            return _NO_CHIPS
        return frozenset(chip for dl in terms for chip in self._labels[dl])


def _extract_specific_keywords(opportunity: dict) -> list[str]:
    keywords = opportunity.get("keywords", [])
    return [kw for kw in keywords if kw.lower() not in _GENERIC_KEYWORDS]


def _extract_research_focus_from_desc(desc: str) -> str:
    if not desc or len(desc) < 30:
        return ""
    noise_prefixes = (
        "research opportunity with",
        "seeking undergraduate",
        "looking for",
        "we are",
        "this position",
        "contact the professor",
        "the program",
        "this program",
        "apply",
    )
    noise_content = ("$", "stipend", "housing", "travel", "compensation", "salary")
    for sentence in desc.split("."):
        s = sentence.strip()
        if len(s) < 15:
            continue
        s_lower = s.lower()
        if any(s_lower.startswith(p) for p in noise_prefixes):
            continue
        if any(n in s_lower for n in noise_content):
            continue
        if len(s) <= 100:
            return s
        # Trim to the last space inside the budget: a hard slice handed the
        # card half a word ("...at Northwestern Uni").
        cut = s[:100].rsplit(" ", 1)[0].rstrip(" ,;:-")
        return cut or s[:100]
    return ""


def _summarize_research(opportunity: dict) -> str:
    pi = stated_pi_name(opportunity)
    metadata = opportunity.get("metadata") or {}
    stated_rank = metadata.get("faculty_title") or opportunity.get("faculty_title") or ""
    # "Prof." is an academic-rank claim, not a generic synonym for anyone in
    # a faculty directory. Keep the person's name useful in the explanation,
    # but earn the honorific from a source-stated professor rank.
    pi_label = f"Prof. {pi}" if pi and is_professor_rank(stated_rank) else pi
    lab = faculty_safe_lab_or_program(opportunity)
    dept = opportunity.get("department", "")
    # NOT for a faculty record: neutralize_unverified_faculty_claims overwrites
    # both description fields on every one of them with prose this product
    # generates, so mining it quotes our own filler back to the student under
    # the professor's name. 67,083 records led "Why it fits" with exactly that.
    desc = (
        ""
        if faculty_contact_claims_unverified(opportunity)
        else (opportunity.get("description_raw") or opportunity.get("description_clean") or "")
    )

    # Areas we matched from an OpenAlex author record (surname + institution)
    # are evidence of a topic, not a statement by this person about their own
    # work — and this sentence puts them right after their name. The sibling
    # consumers already refuse the same data: cold_email._stated_keywords
    # returns [] for a stamped record, and public_projection publishes
    # keywords_attribution so the detail page can caveat the chips. Fall
    # through to the lab and description branches, which are read off the
    # professor's own page.
    specific_kw = (
        [] if is_inferred(opportunity, "keywords")
        else _topical_keywords(_extract_specific_keywords(opportunity))
    )
    # Every branch that has specific_kw lists them as the row's own focus.
    # Unstamped keywords can still be ours: a listing's tags are, but for the
    # SRO's (the detail page's rule). Such a listing has no headline at all
    # (M171, M183): with no topical tag left it fell through to the program's
    # name or the description's first sentence cut at 100 characters, on live
    # rows a directory's name, a page title, NSF's award boilerplate or our own
    # template. A faculty row's stamped keywords fall through as above.
    if not (faculty_contact_claims_unverified(opportunity) or keywords_are_source_topics(opportunity)):
        return ""
    desc_focus = _extract_research_focus_from_desc(desc)

    lab_has_pi = pi and pi.split()[-1].lower() in lab.lower()

    if pi and lab and specific_kw:
        prefix = lab if lab_has_pi else f"{pi_label}'s {lab}"
        return f"{prefix} — {', '.join(specific_kw[:3])}"
    if pi and specific_kw:
        return f"{pi_label} ({dept or 'UIUC'}) — {', '.join(specific_kw[:3])}"
    if pi and lab:
        prefix = lab if lab_has_pi else f"{pi_label}'s {lab}"
        if desc_focus:
            return f"{prefix}: {desc_focus}"
        return f"{prefix} ({dept})" if dept and dept not in prefix else prefix
    if pi and desc_focus:
        return f"{pi_label}: {desc_focus}"
    if lab and specific_kw:
        return f"{lab} — {', '.join(specific_kw[:3])}"
    if lab:
        return lab
    if specific_kw:
        return ", ".join(specific_kw[:3])
    if desc_focus:
        return desc_focus
    return ""


# Graduate-level role markers. \bgraduate\b cannot match inside
# "undergraduate" (no word boundary before the 'g'), and \bph\.?\s?d\b cannot
# match inside "UR2PhD" (preceded by a digit), so undergrad-facing listings are
# not falsely flagged. Title markers are unambiguous role names; description
# markers require an explicit standing phrase so an undergrad-prep course that
# merely mentions "PhD applications" is not penalized.
_GRAD_TITLE_RE = re.compile(
    r"\bph\.?\s?d\b|\bdoctoral\b|\bdoctorate\b|\bpost-?doc|"
    r"\bgraduate\s+(?:students?|research\s+assistants?|researchers?|interns?)\b|"
    r"\bgrad\s+students?\b|"
    # DQ-5: master's / MBA role titles are grad-level for an undergrad audience.
    # Require the possessive/plural ("master's", "masters") so a trade title like
    # "Master Electrician" is not flagged; \bmba\b is unambiguous. We deliberately
    # do NOT flag bare "graduate <engineer/developer/...>" — those are often
    # entry-level "graduate scheme" titles for new bachelor's grads.
    r"\bmaster'?s\b|\bmba\b",
    re.IGNORECASE,
)
_GRAD_DESC_RE = re.compile(
    r"\b(?:ph\.?\s?d|doctoral|doctorate)\s+(?:student|candidate|program)\b|"
    r"\bpursuing\s+(?:a\s+|an\s+|their\s+)?(?:ph\.?\s?d|doctoral|doctorate|master)|"
    r"\bgraduate\s+students?\s+only\b|"
    r"\bmust\s+be\s+(?:a\s+|currently\s+)?(?:ph\.?\s?d|doctoral|graduate)\s+"
    r"(?:student|candidate)\b|"
    r"\b(?:ms|m\.s\.)\s*/\s*ph\.?\s?d\b",
    re.IGNORECASE,
)
# A mentor's degree and a student's plans for future study do not establish
# current standing. Check each match independently for a separate requirement.
_GRAD_INTENT_OR_MENTOR = re.compile(
    r"\b(?:consider(?:ing)?\s+|interest(?:ed)?\s+in\s+|apply(?:ing)?\s+to\s+(?:an?\s+)?|"
    r"work(?:ing)?\s+(?:closely\s+)?with\s+(?:an?\s+)?)$",
    re.IGNORECASE,
)


_GRADUATE_YEARS = frozenset({
    "graduate", "grad", "masters", "master", "phd", "ph.d", "doctoral", "postdoc",
})


def _requires_graduate_standing(opportunity: dict) -> bool:
    if faculty_contact_claims_unverified(opportunity):
        return False
    title = str(opportunity.get("title", ""))
    # BU's STaRS summer training teaches undergraduates how to apply to doctoral
    # programs. The reviewed undergraduate audience takes precedence over prose.
    if bu_stars.checked_window(opportunity):
        return False
    if _GRAD_TITLE_RE.search(title):
        return True
    desc = str(opportunity.get("description_clean") or opportunity.get("description_raw") or "")
    return any(
        not _GRAD_INTENT_OR_MENTOR.search(desc, max(0, match.start() - 64), match.start())
        for match in _GRAD_DESC_RE.finditer(desc)
    )


def _is_undergrad(profile: dict) -> bool:
    return str(profile.get("year", "")).strip().lower() not in _GRADUATE_YEARS


# Broad department fields (a faculty row's keyword[0] after the keyword-pollution
# fix). They name a department, not an individual's research area, so they are
# treated as "no specific area" rather than a topic to align against — otherwise
# a cleaned "physics" row would read as a topic mismatch instead of unknown.
_BROAD_FIELDS = frozenset({
    "computer science", "physics", "chemistry", "mathematics", "biology",
    "molecular biology", "integrative biology", "psychology", "economics",
    "statistics", "information science", "linguistics", "communication",
    "english", "political science", "anthropology", "sociology", "history",
    "philosophy", "geology", "astronomy", "atmospheric sciences",
    "civil engineering", "mechanical engineering", "electrical engineering",
    "chemical engineering", "aerospace", "nuclear engineering",
    "industrial engineering", "bioengineering", "materials science",
    "animal sciences", "crop sciences", "food science", "environmental sciences",
    "natural resources",
})


# The one line that tells a student a row's area is not theirs.
TOPIC_MISMATCH_GAP = "Research area looks different from your stated interests"

_IES_TOPICS = frozenset({"batterie", "galaxie", "injurie", "documentarie"})

# The plurals of three-letter words that are folded too. Folding them all would
# make "aids" "aid", "news" "new", and "hyperbolic conservation laws" "law".
_SHORT_PLURALS = frozenset({
    "ants", "bats", "bees", "bcis", "cats", "cows", "dams", "dogs", "dots", "gels", "gpus", "ions", "jets", "llms",
    "ngos", "oils", "pdes", "rnas", "uavs", "wars",
})
_SAME_WORD = {"literary": "literature", "warfare": "war"}


def _stem_align_token(t: str) -> str:
    """Fold a word to its family for alignment comparisons so "robotics" meets
    "robotic manipulation" (2026-07 audit: morphology mismatches re-inverted
    the topic penalty — the only robotics-keyworded ME prof was demoted while
    keywordless REUs escaped).

    Plurals, and the endings that turn a field's noun into its adjective:
    "robot perception" did not meet "robotics", "genome organization" did not
    meet "genomics", "electrochemistry" did not meet "electrochemical",
    "adolescents" did not meet "adolescence", "literary" did not meet
    "literature", a student who typed "war" did not meet "world wars", and
    "batteries" folded to "batterie", which is not "battery". Only the plurals
    in _IES_TOPICS are folded that way: "communities", "families" and "cities"
    are everyday words in a student's text, and "securities" is not
    "security". "chemical" alone stays apart from "chemistry", as in "chemical
    dependency"."""
    if t in _SHORT_PLURALS or len(t) > 4 and t.endswith("s") and not t.endswith("ss"):
        t = t[:-1]
    if t in _IES_TOPICS:
        t = t[:-2] + "y"
    if len(t) >= 7:
        if t.endswith("otic"):
            return t[:-2]
        if t.endswith("omic"):
            return t[:-2] + "e"
    if t.endswith("chemical") and t != "chemical":
        return t[:-8] + "chemistry"
    if t.endswith("scent"):
        return t[:-1] + "ce"
    return _SAME_WORD.get(t, t)


def _topic_alignment_penalty(
    profile: dict, opportunity: dict, interests: "_ProfileInterests | None" = None
) -> float:
    """Demote research postings whose area contradicts a student's stated
    interests. Returns a multiplier in (0, 1].

    Only research postings are judged, and only when the student named at least
    two specific interest tokens (otherwise there is nothing to align against,
    so the multiplier is a no-op 1.0). A posting's curated keywords, minus broad
    department fields, are the topic signal:

      - a keyword aligns with the interest               -> aligned (1.0)
      - the posting has specific keywords, none align    -> mismatch penalty
      - the posting has no specific keywords (unknown)   -> TOPIC_UNKNOWN_PENALTY
        (defaults to 1.0: an unenriched lab is a data gap, not a poor fit)

    Alignment matches on exact token equality, canonical-form equality (so the
    acronym "nlp"/"ml"/"cv" the student typed lines up with a full-phrase
    keyword and vice-versa), or a len>=4 substring containment (which avoids the
    "computer" / "computers and education" false positive per-token matching had).
    """
    if opportunity.get("opportunity_type", "") != "research":
        return 1.0

    # An explorer should see other research areas, not be steered off them — a
    # topic "mismatch" is exactly the breadth they're looking for, so no penalty.
    if profile.get("exploring"):
        return 1.0

    if interests is None:
        interests = _ProfileInterests(profile)
    interest_tokens, interest_canon = interests.topic_tokens, interests.topic_canon
    if interests.topics_named < 2:
        return 1.0

    st = _opp_static(opportunity)
    if not st.topic_has_specific:
        return TOPIC_UNKNOWN_PENALTY

    # Align over the FULL keyword list (minus broad department fields), not just
    # `specific`: a curated keyword like "machine learning"/"artificial
    # intelligence" is dropped from `specific` as a corpus-broad area, but when
    # it IS the student's stated interest it is a true alignment, not a data gap.
    # Without this, an ML/NLP/LLM lab whose only "specific" keyword was "natural
    # language processing" got the mismatch penalty for an ML student whose best
    # signal ("machine learning") had been stripped (RANK-9 false demote). The
    # `specific` gate above still decides whether the lab has ANY topic signal at
    # all, so this does not start penalizing broad-field-only labs.
    interest_stems = interests.topic_stems
    in_interest = interests.in_topic_text
    for kw, canon, keyword_stems in st.topic_candidates:
        # Whole-token / canonical equality aligns regardless of length, so a
        # short acronym keyword ("nlp") or a short canonicalized interest still
        # matches. The len>=4 gate is kept only for loose substring containment,
        # which guards "computer" from matching inside "computers and education".
        exact = (
            kw in interest_tokens
            or canon in interest_canon
            or canon in interest_tokens
        )
        substring = (len(kw) >= 4 and in_interest[kw]) or (
            canon != kw and len(canon) >= 4 and in_interest[canon]
        )
        # Token overlap must share a MEANINGFUL (non-broad, non-filler) token.
        # The prior check fired on any shared non-stopword token, so a lone
        # "science"/"computer"/"data" floated a "computational social science"
        # lab in for a CompE/ML profile (RANK-9 false promote). A genuinely
        # off-topic lab (zero shared meaningful token) still gets the mismatch
        # penalty, and a student who typed the exact broad phrase still aligns
        # via the `substring` check above.
        if exact or substring or (keyword_stems & interest_stems):
            return 1.0
    return TOPIC_MISMATCH_PENALTY


def _area_may_match(opportunity: dict, interests: "_ProfileInterests", whole: bool = False) -> bool:
    """Whether any topic word of the row's keywords, its department or the area
    list on its page meets the student's text or chosen fields, or any pair of
    words that names a field only together ("information theory", "data
    science"). With ``whole``, one thing the student listed has to be there
    with both its words, or its only one: "reproductive biology" is not met by
    "forest biology".

    Looser than _topic_alignment_penalty on purpose, and never part of the
    score. A professor scored too low is still on the list; one left out of it
    is not seen, and rows' keywords can be a poor cut of the page ("Flickr30K"
    for one whose page says Artificial Intelligence).
    """
    said = [str(keyword) for keyword in opportunity.get("keywords") or ()]
    if not is_inferred(opportunity, "metadata.research_areas_raw"):
        said.append(str((opportunity.get("metadata") or {}).get("research_areas_raw") or ""))
    if interests.broad_stems:
        return not interests.broad_stems.isdisjoint(map(_stem_align_token, _tokenize(", ".join(said))))
    # The marks of a department's name go: "Electrical, Computer, and Systems
    # Engineering" is a department of computer systems.
    text = ", ".join((*said, _plain_name(str(opportunity.get("department") or "")))).lower()
    if interests.area_pairs and _low_signal_pairs(text) & interests.area_pairs:
        return True
    stems = _topic_word_stems(text)
    if whole:
        return any(len(item & stems) >= min(len(item), 2) for item in interests.area_items)
    return bool(stems & interests.area_stems)


def _page_areas(opportunity: dict) -> list[str]:
    """The row's keywords and the areas its page lists, one by one."""
    said = [str(keyword) for keyword in opportunity.get("keywords") or ()]
    if not is_inferred(opportunity, "metadata.research_areas_raw"):
        said.extend(_AREA_BREAK_RE.split(str((opportunity.get("metadata") or {}).get("research_areas_raw") or "")))
    return [area.lower() for area in said]


def _area_names_it(opportunity: dict, interests: "_ProfileInterests") -> bool:
    """Whether one area the page lists has every word of one thing the student
    typed or chose."""
    areas = _page_areas(opportunity)
    return not interests.area_pairs.isdisjoint(_low_signal_pairs("\n".join(areas))) or any(
        item <= stems for stems in map(_topic_word_stems, areas) for item in interests.area_items
    )


def _all_stems(text: str) -> frozenset[str]:
    return frozenset(map(_stem_align_token, _tokenize(text))) | _ai_word(text)


def _added_topics_named(opportunity: dict, interests: "_ProfileInterests") -> int:
    """How many of the topics the model added one area of the page has whole."""
    if not interests.added_items and not interests.added_pairs:
        return 0
    areas = _page_areas(opportunity)
    stems = [_all_stems(area) for area in areas]
    return len(interests.added_pairs & _low_signal_pairs("\n".join(areas))) + sum(
        any(item <= said for said in stems) for item in interests.added_items
    )


def _judged_by_text(opportunity: dict) -> bool:
    """A summer program, and a research row that is no professor. Most project
    postings carry "undergraduate research" for their only keyword, and say
    what they are about in the title and the text."""
    kind = opportunity_type_key(opportunity)
    return kind == "summer_program" or kind == "research" and not faculty_contact_claims_unverified(opportunity)


def _open_to_every_major(opportunity: dict) -> bool:
    majors = (opportunity.get("eligibility") or {}).get("majors") or []
    return [str(major).strip().lower() for major in majors] == ["all"]


def _program_already_started(opportunity: dict) -> bool:
    """True when the record carries a parseable ISO start_date strictly before today.

    Only consulted when there is no stated deadline to judge by. An NSF row's
    start_date is the day its award began, and an award pays for several
    summers: read as the program's, it took 155 of the 159 open sites off the
    list (2027-01-01) in the winter their students apply.
    """
    if opportunity.get("source") == "nsf_reu":
        return False
    start = opportunity.get("start_date")
    if not isinstance(start, str) or len(start) < 10:
        return False
    try:
        return date.fromisoformat(start[:10]) < date.today()
    except ValueError:
        return False


# The days after a deadline that is only an estimate on which it counts as gone
# by. Four weeks after the day we write for an NSF site, nine in ten of the REU
# programs with a stated date have closed; after half a year the next round is
# the nearer one.
_ESTIMATE_GONE_BY = range(28, 181)


def _estimated_deadline_gone_by(opportunity: dict) -> bool:
    if opportunity.get("deadline_is_estimate") is not True or opportunity.get("is_rolling"):
        return False
    try:
        day = date.fromisoformat(str(opportunity.get("deadline"))[:10])
    except ValueError:
        return False
    return (date.today() - day).days in _ESTIMATE_GONE_BY


def _stated_deadline_date(opportunity: dict) -> date | None:
    """Only an unestimated, non-inferred listing date can drive urgency.

    A derived date may remain useful source context, but cannot establish that
    an application window is open or has passed. Share this guard across score,
    reasons, next steps and seasonal lift so they do not contradict one another.
    """
    if (
        faculty_contact_claims_unverified(opportunity)
        or opportunity.get("deadline_is_estimate")
        or is_inferred(opportunity, "deadline")
    ):
        return None
    deadline = opportunity.get("deadline")
    if not isinstance(deadline, str):
        return None
    try:
        return date.fromisoformat(deadline[:10])
    except ValueError:
        return None


def _seasonal_multiplier(opportunity: dict, today=None) -> float:
    """Return a >=1.0 lift for summer-research postings during the apply-for-
    summer window (Feb-Jul by default). Gated to opportunity_type
    'summer_program' so a non-seasonal posting's score is never perturbed.

    ``today`` is injectable for deterministic tests; defaults to the wall clock.
    """
    if not SEASONAL_BOOST_ENABLED:
        return 1.0
    if opportunity.get("opportunity_type") != "summer_program":
        return 1.0
    from datetime import date
    if today is None:
        today = date.today()
    # Only a verifiably-open application window earns the lift. 279 dateless
    # summer records (closed 2026 cycles that can never expire) monopolized
    # July top-15s through this multiplier — a record with no future deadline
    # gets a neutral 1.0, not a boost (2026-07 audit).
    dl = _stated_deadline_date(opportunity)
    if dl is None or dl < today:
        return 1.0
    if today.month in SEASONAL_BOOST_MONTHS:
        return SEASONAL_BOOST_FACTOR
    return 1.0


# --- Corpus precompute ---
#
# Everything below hoists per-record work that is PROFILE-INDEPENDENT (keyword
# normalization, description keyword scans, static regex results, parsed
# deadlines) out of the per-request scoring loop. `register_corpus` is called
# by the backend data loader whenever the corpus (re)loads; invalidation is
# by list identity — a reload builds a new list, so stale statics can never
# be served. Records are treated as immutable between reloads (they are:
# nothing mutates them after _sanitize_opportunity). Unregistered dicts
# (unit tests, ad-hoc callers) are computed fresh per call and never cached,
# so behavior — including mutation between calls — is unchanged for them.

@dataclass(slots=True)
class _OppStatic:
    kw_lower: tuple[str, ...]
    kw_set: frozenset[str]
    specific_kw: tuple[str, ...]
    display_kw: tuple[str, ...]
    kw_inferred: bool
    # The detail page shows these keywords as ours, not the source's words.
    topics_ours: bool
    # The keywords are a feed's category labels (keywords_are_source_labels).
    kw_labels: bool
    # When topics_ours: the row's own words (see _own_words); else ().
    own_words: tuple[str, ...]
    experience_terms: tuple[tuple[str, str], ...] | None
    ov_kws: tuple[str, ...]
    course_signals: tuple[frozenset[str], ...]
    first_exp: bool
    brand_score: float
    brand_reason: str | None
    mentor_score: float
    pathway_score: float
    pathway_reason: bool
    has_desc: bool
    has_skill_signal: bool
    lab_label: str
    signal_text: str
    dept_lower: str
    topic_candidates: tuple[tuple[str, str, frozenset[str]], ...]
    topic_has_specific: bool
    requires_grad: bool
    research_summary: str
    deadline_date: date | None


def _cut_name(text: str, name: str) -> str:
    """``re.sub(re.escape(name), " ", text, flags=re.IGNORECASE)``, without a pattern per name.

    Records carry tens of thousands of names, so that pattern missed re's
    cache and was compiled again for every record of every ranking. For ASCII
    text and an ASCII name a case-insensitive match is a match of the
    lowercased strings (every other case fold re knows involves a non-ASCII
    character), and lowercasing ASCII moves no position, so str.find finds the
    same cuts. Anything else takes re's own path.
    """
    if not (
        isinstance(text, str) and isinstance(name, str) and name
        and text.isascii() and name.isascii()
    ):
        return re.sub(re.escape(name), " ", text, flags=re.IGNORECASE)
    folded, needle = text.lower(), name.lower()
    start = folded.find(needle)
    if start < 0:
        return text
    pieces: list[str] = []
    end = 0
    while start >= 0:
        pieces.append(text[end:start])
        pieces.append(" ")
        end = start + len(needle)
        start = folded.find(needle, end)
    pieces.append(text[end:])
    return "".join(pieces)


def _own_words(opp: dict, pi_name: str) -> tuple[str, ...]:
    """A row's title and the research text the detail page shows as the
    source's (``_research_content`` in backend/lib/opportunity_detail.py, which
    reads the same placeholders as absent), lower-cased and kept apart so that
    no term runs from one into the other. Uncapped: the detail page trims the
    text for display, and their page states all of it. A faculty row's title
    is the professor's name (src/evidence.py), which names no topic."""
    def text(value: object) -> str:
        value = value.strip() if isinstance(value, str) else ""
        return "" if value.lower() in {"unknown", "n/a", "none", "null"} else value

    stated = text((opp.get("metadata") or {}).get("research_areas_raw"))
    if not stated:
        areas = opp.get("research_areas")
        stated = text(areas) if isinstance(areas, str) else ", ".join(
            t for t in map(text, areas if isinstance(areas, list) else []) if t)
    title = text(opp.get("title"))
    if title.casefold() == pi_name.casefold():
        title = ""
    return tuple(t.lower().translate(_GAP_FOLD) for t in (title, stated) if t)


# Each group spells one term, short and in full. Narrower than SKILL_SYNONYMS
# and SEARCH_ALIASES on purpose: "neural networks" is not deep learning, "data
# analytics" is not data science, and "me" and "os" are ordinary words.
_SAME_TERM_GROUPS = (
    ("ml", "machine learning"),
    ("ai", "artificial intelligence"),
    ("dl", "deep learning"),
    ("cv", "computer vision"),
    ("nlp", "natural language processing"),
    ("llm", "llms", "large language model", "large language models"),
    ("hci", "human computer interaction"),
    ("rl", "reinforcement learning"),
    ("cs", "computer science"),
)
_SAME_TERM = {spelling: group for group in _SAME_TERM_GROUPS for spelling in group}
# Spaces, hyphens and dashes up to the en dash between a term's words, on one
# line: "human-computer interaction". An em dash or a line break ends a phrase
# ("Summer Data — Science Outreach" does not name data science). The texts
# and terms are folded first (tab and Unicode spaces to " ", Unicode hyphens
# and the en dash to "-"), so each gap compiles to a two-character class.
_GAP_FOLD = str.maketrans(
    "\t\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000"
    "\u2010\u2011\u2012\u2013",
    " " * 17 + "-" * 4,
)
_TERM_GAP = r"[ \-]+"
# _named_re and _repeat_re keep one pattern per chip, and a chip is user input
# of up to 60,000 characters (backend/schemas.py). A chip of more than
# _TERM_MAX characters is a passage, not a topic: it still counts toward the
# score, but no line names it, so neither pattern is made for it. Today's
# longest keyword is 231 characters. The row's words never name a chip of
# more than _TERM_WORDS words either, counted after splitting on spaces and
# hyphens ("end-to-end" is three); each word adds a gap to its pattern. A
# kept pattern is then at most about 7 KB.
_TERM_MAX = 300
_TERM_WORDS = 20
# An interest line names at most _LINE_TERMS of the chips it matched, the
# first in alphabetical order: a card has room for a few, and the score
# already counts every one. The repeat test reads the chips the line names.
_LINE_TERMS = 8


def _number_forms(word: str) -> set[str]:
    """``word`` with its regular English plural or singular, among forms of
    four letters or more: "compilers" meets "compiler" and "library"
    "libraries", but "news" never meets "new" and "ml" never "mls". A word
    ending -ic or -ics keeps its one form, since "genetic" is not a singular
    of "genetics"; so "clinic" does not meet "clinics" either."""
    if len(word) < 4:
        return {word}
    if word.endswith("ies"):
        forms = {word, word[:-3] + "y"}
    elif word.endswith("es"):
        forms = {word, word[:-1], word[:-2]}
    elif word.endswith(("us", "is", "ic", "ics")):
        return {word}
    elif word.endswith("s") and not word.endswith("ss"):
        forms = {word, word[:-1]}
    elif word.endswith("y") and word[-2] not in "aeiou":
        forms = {word, word[:-1] + "ies"}
    else:
        forms = {word, word + "s", word + "es"}
    return {form for form in forms if len(form) >= 4}


@lru_cache(maxsize=4096)
def _named_re(term: str) -> "re.Pattern[str]":
    """A lower-cased text names ``term``: in any spelling of its
    _SAME_TERM_GROUPS group, singular or plural, with spaces, hyphens or
    dashes between its words, and as whole words (see _word_re). Never for a
    term of more than _TERM_WORDS words. Bounded LRU because the terms are
    user input."""
    words = [word for word in re.split(_TERM_GAP, term.translate(_GAP_FOLD)) if word]
    if not words or len(words) > _TERM_WORDS:
        return re.compile(r"(?!)")
    key = " ".join(words)
    alternatives = []
    for spelling in _SAME_TERM.get(key, (key,)):
        *head, last = spelling.split(" ")
        left = r"(?<!\w)" if spelling[:1].isalnum() or spelling[:1] == "_" else ""
        forms = "|".join(
            re.escape(form) + (r"(?!\w)" if form[-1:].isalnum() or form[-1:] == "_" else "")
            for form in sorted(_number_forms(last), key=len, reverse=True)
        )
        alternatives.append(left + "".join(re.escape(word) + _TERM_GAP for word in head) + f"(?:{forms})")
    return re.compile("|".join(alternatives))


@lru_cache(maxsize=4096)
def _repeat_re(term: str) -> "re.Pattern[str]":
    """``term`` as written and as whole words, or with a plural ending: a line
    with "large language models" repeats the chip "large language model", and
    "aircraft" does not repeat "ai". Bounded LRU because the terms are user
    input."""
    word_end = term[-1:].isalnum() or term[-1:] == "_"
    left = r"(?<!\w)" if term[:1].isalnum() or term[:1] == "_" else ""
    plural, right = (r"(?:e?s)?", r"(?!\w)") if word_end else ("", "")
    return re.compile(left + re.escape(term) + plural + right)


@lru_cache(maxsize=4096)
def _course_signal_words(label: str) -> frozenset[str]:
    return frozenset(_COURSE_WORD_RE.findall(label))


# "AI" and "artificial intelligence" are one term (owner's decision,
# 2026-12-30). A text that spells it out also carries the word "ai", so either
# spelling meets the other by one shared word. "artificial" and "intelligence"
# are not added for a student who writes "AI": alone they meet "artificial
# organs" and "business intelligence".
_AI_SPELLED_RE = re.compile(r"\bartificial[\s\-]+intelligence\b|\ba\.i\.?(?!\w)")
_AI_WORD_RE = re.compile(r"(?<![a-z0-9_])ai(?![a-z0-9_])")
# "Artificial insemination (AI)" has said what the letters are.
_OTHER_AI_RE = re.compile(r"\b(?!artificial[\s\-]+intelligence\b)(a\w*[\s\-]+i\w*)\s*\(ai\)")


def _ai_word(text: str) -> frozenset[str]:
    return frozenset({"ai"}) if _AI_SPELLED_RE.search(text) else frozenset()


def _topic_word_stems(text: str) -> frozenset[str]:
    return frozenset(
        _stem_align_token(token) for token in _tokenize(text)
        if token not in _GENERIC_INTEREST_WORDS and token not in _LOW_SIGNAL_ALIGN_TOKENS
    ) | _ai_word(text)


# The share of the corpus from which a word says little by itself: "disease",
# "network", "cell" and "model" are over it, "translation" and "migration" are
# not.
_MANY_PAGES = 0.006


def _one_word_names(names: Iterable[str]) -> frozenset[str]:
    return frozenset().union(*(stems for name in names if len(stems := _all_stems(_major_name(name))) == 1))


# "Epidemiology" and "history" say a field by themselves, however many pages
# have the word: the one-word names of majors, and of the departments of the
# loaded corpus.
_MAJOR_WORDS = _one_word_names(name for names in MAJOR_GROUPS.values() for name in names)
_field_words = _MAJOR_WORDS
# Few pages have these, and they name no topic by themselves: "user studies"
# and "user research" had met a marketing professor's "user behaviour".
_NO_TOPIC_ALONE = frozenset(map(_stem_align_token, (
    "consolidation", "evaluation", "experiment", "game", "instrumental", "passive", "pathogenesis", "replication",
    "spatial", "sustainable", "user",
)))


def _says_little_alone(word: str) -> bool:
    from . import embeddings as _emb
    fitted, stem = _emb._tfidf_vectorizer, _stem_align_token(word)
    if stem in _NO_TOPIC_ALONE:
        return True
    if fitted is None or stem in _field_words:
        return False
    at = (fitted.vocabulary_.get(form) for form in {word, stem, f"{stem}s"})
    return sum(math.exp(1 - fitted.idf_[i]) for i in at if i is not None) > _MANY_PAGES


# "learning" is generic beside "interested in", and half of "learning theory".
_PAIR_TOKENS = (_LOW_SIGNAL_ALIGN_TOKENS - _GENERIC_INTEREST_WORDS) | {"learning"}

# Where one thing a student listed ends and the next begins.
_LIST_ITEM_RE = re.compile("[,;.\n\uff0c\u3001\uff1b\u3002]|\\band\\b")
# Where one area on a professor's page ends and the next begins.
_AREA_BREAK_RE = re.compile("[,;\n|\u2022\u00b7]")
# The words every summer program's page prints. "Stress in college students"
# met an archaeology field school on two of them.
_PROGRAM_PAGE_WORDS_RE = re.compile(
    r"(?<![a-z0-9])(?:students?|undergraduates?|graduate|college|universit(?:y|ies)|school|programs?|summer"
    r"|experiences?|opportunit(?:y|ies)|professors?|labs?|hands?|people|careers?|years?|things|want|like|love"
    r"|enjoy|helps?|would|work|working|build|building|design|designed|better|apply|understand|get|go|need|am"
    r")(?![a-z0-9])"
)


def _low_signal_pairs(text: str) -> frozenset[tuple[str, str]]:
    """Two words in a row that _topic_word_stems drops one by one, skipping
    "and", "of" and their like between them."""
    pairs: set[tuple[str, str]] = set()
    for part in re.split(r"[,;.:\n]", text):
        words = [_stem_align_token(word) if word in _PAIR_TOKENS else "" for word in _tokenize(part)]
        pairs.update(pair for pair in pairwise(words) if all(pair))
    return frozenset(pairs)


@lru_cache(maxsize=4096)
def _topic_candidate(keyword: str) -> tuple[str, str, frozenset[str]]:
    """Corpus labels repeat across records. Only the label determines this match input."""
    return keyword, _canonicalize_skill(keyword), _topic_word_stems(keyword)


def _target_experience_terms(opp: dict) -> tuple[tuple[str, str], ...]:
    """Read stated methods only when a student has confirmed experience to match."""
    required = ()
    if not faculty_contact_claims_unverified(opp) and skills_basis(opp, "eligibility.skills_required") is None:
        required = faculty_safe_eligibility(opp).get("skills_required")
    research = [
        (opp.get("metadata") or {}).get("research_areas_raw")
        if not is_inferred(opp, "metadata.research_areas_raw") else ""
    ]
    if opp.get("source") in KEYWORDS_FROM_SOURCE and keywords_are_source_topics(opp):
        research.extend(opp.get("keywords") or ())
    return target_methods(required, research)


def _build_opp_static(opp: dict) -> _OppStatic:
    is_faculty_contact = faculty_contact_claims_unverified(opp)
    keywords = opp.get("keywords", []) or []
    kw_lower = tuple(k.lower() for k in keywords)
    kw_set = frozenset(kw_lower)
    specific_kw = tuple(dict.fromkeys(kw for kw in kw_lower if kw not in _GENERIC_KEYWORDS))
    # display_kw is prose only ("...'s work on X", "They also work on X"), so
    # emptying it for guessed areas drops the authorship claim while leaving
    # specific_kw — which gates and feeds the similarity score — untouched.
    kw_inferred = is_inferred(opp, "keywords")
    display_kw = (
        () if kw_inferred
        else tuple(kw for kw in specific_kw if kw not in _ROLE_PROCESS_TOKENS)
    )
    kw_labels = keywords_are_source_labels(opp)
    topics_ours = not (keywords_are_source_topics(opp) or kw_labels)

    # The interest match's view of the keywords (stripped, non-empty), less
    # those the collector writes on every row it emits (M174).
    constants = collector_constant_keywords(opp)
    ov_kws = tuple(
        kw for kw in (k.lower().strip() for k in keywords if k and k.strip()) if kw not in constants
    )

    dept_lower = (opp.get("department") or "").lower()
    elig = faculty_safe_eligibility(opp)
    # One word-set per keyword / required skill: the count of distinct signals a
    # student touches is what earns the relevance bonus, so they stay separate.
    course_signals = tuple(dict.fromkeys(
        ws for ws in (
            _course_signal_words(sig.lower())
            for sig in list(keywords) + list(elig.get("skills_required", []) or [])
            if isinstance(sig, str)
        ) if ws
    ))

    brand_score, brand_reason = 60.0, None
    org = (opp.get("organization") or "").lower()
    if opp.get("school") in REGISTERED_SCHOOLS:
        brand_score = 90.0
        brand_reason = (
            "Faculty profile from a major research university"
            if is_faculty_contact
            else "Major research university — strong resume builder"
        )
    elif _PRESTIGE_ORG_RE.search(org):
        brand_score = 95.0
        brand_reason = (
            "Faculty profile from a recognized research institution"
            if is_faculty_contact
            else "Prestigious institution — strong resume builder"
        )

    mentor_hits, pathway_hits, pathway_named, requires_grad, topic_has_specific, research_summary, signal_text = (
        _static_text(opp)
    )

    lab = faculty_safe_lab_or_program(opp)
    clean_pi = stated_pi_name(opp)
    stated_rank = (
        (opp.get("metadata") or {}).get("faculty_title")
        or opp.get("faculty_title")
        or ""
    )
    lab_label = lab or opp.get("department", "")
    if clean_pi:
        lab_label = (
            f"Prof. {clean_pi}"
            if not is_faculty_contact or is_professor_rank(stated_rank)
            else clean_pi
        )

    deadline_date = _stated_deadline_date(opp)

    return _OppStatic(
        kw_lower=kw_lower,
        kw_set=kw_set,
        specific_kw=specific_kw,
        display_kw=display_kw,
        kw_inferred=kw_inferred,
        topics_ours=topics_ours,
        kw_labels=kw_labels,
        own_words=_own_words(opp, clean_pi) if topics_ours else (),
        experience_terms=None,
        ov_kws=ov_kws,
        course_signals=course_signals,
        first_exp=(
            not is_faculty_contact
            and elig.get("first_time_researchers") is True
        ),
        brand_score=brand_score,
        brand_reason=brand_reason,
        mentor_score=35.0 + min(55.0, mentor_hits * 20.0),
        pathway_score=40.0 + min(55.0, pathway_hits * 18.0),
        pathway_reason=not is_faculty_contact and pathway_hits >= 2 and pathway_named,
        has_desc=bool(opp.get("description_raw") or opp.get("description_clean") or ""),
        has_skill_signal=not is_faculty_contact and bool(elig.get("skills_required")),
        lab_label=lab_label,
        signal_text=signal_text,
        dept_lower=dept_lower,
        topic_candidates=tuple(_topic_candidate(kw) for kw in kw_lower if kw not in _BROAD_FIELDS),
        topic_has_specific=topic_has_specific,
        requires_grad=requires_grad,
        research_summary=research_summary,
        deadline_date=deadline_date,
    )


def _build_static_text(opp: dict) -> tuple[int, int, bool, bool, bool, str, str]:
    """The parts of a record's static read off its free text.

    (mentor hits, pathway hits, pathway_named, requires_grad,
    topic_has_specific, research_summary, signal_text): two small counts, three
    flags and two short strings, which take most of a static build's time and
    little of its room.
    """
    is_faculty_contact = faculty_contact_claims_unverified(opp)
    # description_clean too: 7,537 of 8,361 listing records (90.1%) keep their
    # prose there, and every other description reader in this file already
    # falls back. Without it mentor and pathway — a quarter to a third of the
    # upside layer for a listing — were the constants 35.0 and 40.0, and the
    # publications line could never be produced.
    desc = (opp.get("description_raw") or opp.get("description_clean") or "").lower()
    # Every match of these patterns contains a fixed word (the stem, or
    # "learning"), so a description without the word cannot match. Testing for
    # it first skips scans that walked every position of the description,
    # more than half of each static build, and changes no answer.
    stem_scan = _ML_TOPIC_RE.sub(" ", desc) if "learning" in desc else desc
    mentor_hits = sum(
        1 for k in _MENTOR_KEYWORDS if k in stem_scan and _UPSIDE_STEM_RES[k].search(stem_scan)
    )
    pathway = [k for k in _PATHWAY_KEYWORDS if k in stem_scan and _UPSIDE_STEM_RES[k].search(stem_scan)]

    # Interest-bonus haystack. Two guards against name-luck ranking (a
    # cancer-immunology student's "gene/genomics" tokens put Gene Fridman and
    # THREE Eugenes in her top-15): the professor's name is cut out of the
    # title/lab text, and the text is normalized to space-padded words so the
    # bonus can require a word boundary at the start of each hit.
    keywords = opp.get("keywords", []) or []
    pi_name = stated_pi_name(opp)
    signal_parts = [opp.get("title", ""), " ".join(keywords), faculty_safe_lab_or_program(opp) or ""]
    if pi_name:
        signal_parts = [_cut_name(part, pi_name) for part in signal_parts]
    signal_joined = re.sub(r"[^a-z0-9]+", " ", " ".join(signal_parts).lower()).strip()

    return (
        mentor_hits,
        len(pathway),
        not _PATHWAY_NAMED.isdisjoint(pathway),
        False if is_faculty_contact else _requires_graduate_standing(opp),
        any(k.lower() not in _BROAD_FIELDS for k in _extract_specific_keywords(opp)),
        _summarize_research(opp),
        f" {signal_joined} " if signal_joined else "",
    )


def _static_text(opp: dict) -> tuple[int, int, bool, bool, str, str]:
    """_build_static_text, kept for every record of the registered corpus.

    The whole static stays behind a small LRU (528 MB for the 137k records a
    cross-school ranking scores, measured 2026-10-18), so a cross-school
    ranking rebuilt every record's static and these scans with it. This part
    keeps for the corpus generation in about 47 MB. Each entry holds its
    record, so a reused object id can never read another record's entry.
    """
    row = _corpus_rows.get(id(opp))
    cache = _static_texts
    if row is not None and row < len(cache):
        entry = cache[row]
        if entry is not None and entry[0] is opp:
            return entry[1]
    derived = _build_static_text(opp)
    if row is not None and row < len(cache):
        cache[row] = (opp, derived)
    return derived


def prepare_static_texts(opportunities: list[dict]) -> None:
    """Prepare text features and daily contact strength for the registered corpus.

    The API calls this at startup for the records a ranking scores. The first
    cross-school ranking can reuse these features for about 137k records.
    Rankings derive any missing features and recheck contact strength when
    the evaluation date changes.
    """
    with corpus_generation_lock:
        checked_at = _contact_checked_at(date.today())
        for opp in opportunities:
            _static_text(opp)
            _ranking_contact_strength(opp, checked_at)


_STATIC_CACHE_MAX = 8192
_SIMILARITY_CHUNK_SIZE = 1024

_corpus_ref: list[dict] | None = None
# Object identity -> row in the registered TF-IDF matrix.  Release/profile
# filters return new lists containing the SAME opportunity dicts, so an
# identity map lets those exact survivors reuse the full-corpus matrix without
# rebuilding 130k corpus strings on every request.
_corpus_rows: dict[int, int] = {}
_static_cache: "OrderedDict[int, _OppStatic]" = OrderedDict()
# Corpus row -> (record, _build_static_text(record)); see _static_text.
_static_texts: list[tuple[dict, tuple] | None] = []
_sim_matrix = None
# One byte per registered row: zero is unknown, one through three encode the
# ranking strength at one snapshot evaluation time. Address revelation always
# reads the current source evidence independently.
_rank_contact_cache: tuple[list[dict], datetime, bytearray] | None = None
# A hot corpus reload must never swap the TF-IDF vectorizer/matrix or static
# identity map halfway through one score traversal. data_loader acquires this
# same re-entrant lock around fit+register; public single-record scoring and
# the full iterator acquire it while reading the generation.
corpus_generation_lock = threading.RLock()


def _ranking_contact_strength(opp: dict, checked_at: datetime) -> int:
    """Reuse a ranking-only result for the same immutable corpus and evaluation time."""
    global _rank_contact_cache
    corpus = _corpus_ref
    row = _corpus_rows.get(id(opp))
    if corpus is None or row is None or row >= len(corpus) or corpus[row] is not opp:
        return send_target_strength(opp, now=checked_at)
    cache = _rank_contact_cache
    if cache is None or cache[0] is not corpus or cache[1] != checked_at:
        cache = _rank_contact_cache = (corpus, checked_at, bytearray(len(corpus)))
    strengths = cache[2]
    stored = strengths[row]
    if stored:
        return stored - 1
    value = send_target_strength(opp, now=checked_at)
    strengths[row] = value + 1
    return value


def _opp_static(opp: dict) -> _OppStatic:
    object_id = id(opp)
    st = _static_cache.get(object_id)
    if st is not None:
        _static_cache.move_to_end(object_id)
        return st
    st = _build_opp_static(opp)
    if object_id in _corpus_rows and _STATIC_CACHE_MAX > 0:
        _static_cache[object_id] = st
        _static_cache.move_to_end(object_id)
        while len(_static_cache) > _STATIC_CACHE_MAX:
            _static_cache.popitem(last=False)
    return st


def register_corpus(opportunities: list[dict]) -> None:
    """Bind the ranker's per-record precompute to a loaded corpus. Idempotent
    per list object; call again with the freshly-loaded list on reload. The
    per-record statics build lazily on first use (no reload-time transient);
    the TF-IDF row matrix builds eagerly in bounded chunks."""
    with corpus_generation_lock:
        _register_corpus_unlocked(opportunities)


def registered_corpus_identity() -> int | None:
    """Identity of the corpus backing the current TF-IDF/static generation."""
    with corpus_generation_lock:
        return id(_corpus_ref) if _corpus_ref is not None else None


def registered_corpus_identity_nowait() -> int | None:
    """Best-effort identity probe that never waits behind an active scorer.

    ``_corpus_ref`` is published only after the replacement matrix/maps are
    complete. A mismatch is therefore a reason to enter the locked register
    path; a match lets cache-hit requests avoid blocking the async event loop.
    The worker still performs the authoritative locked generation check.
    """
    return id(_corpus_ref) if _corpus_ref is not None else None


def _register_corpus_unlocked(opportunities: list[dict]) -> None:
    global _corpus_ref, _corpus_rows, _static_cache, _static_texts, _sim_matrix
    global _rank_contact_cache, _field_words
    if opportunities is _corpus_ref:
        return
    # Build every potentially failing replacement before publishing any
    # generation global. A matrix allocation/transform failure must leave the
    # previous corpus rows, matrix and caches usable.
    replacement_rows = {id(o): i for i, o in enumerate(opportunities)}
    replacement_matrix = _build_sim_matrix(opportunities)
    _field_words = _MAJOR_WORDS | _one_word_names({str(o.get("department") or "") for o in opportunities})
    _corpus_rows = replacement_rows
    _rank_contact_cache = None
    _static_cache = OrderedDict()
    _static_texts = [None] * len(opportunities)
    _sim_matrix = replacement_matrix
    _corpus_ref = opportunities
    _kw_word_res.clear()


def _build_sim_matrix(opportunities: list[dict]):
    try:
        from scipy.sparse import vstack

        from . import embeddings as _emb
    except ImportError:
        return None
    if not _emb._tfidf_fitted or _emb._tfidf_vectorizer is None or not opportunities:
        return None
    chunk = 4096
    blocks = [
        _emb._tfidf_vectorizer.transform(
            [_similarity_corpus(o) for o in opportunities[i:i + chunk]]
        )
        for i in range(0, len(opportunities), chunk)
    ]
    return vstack(blocks, format="csr")


def _corpus_sims_precomputed(
    research_text: str,
    opportunities: list[dict],
    interests: "_ProfileInterests | None" = None,
) -> list[float] | None:
    """``interests``, when given, is the profile this text is from: its query
    vector is made once and kept for the ranking's later chunks."""
    if _sim_matrix is None:
        return None
    rows: list[int] = []
    for opportunity in opportunities:
        row = _corpus_rows.get(id(opportunity))
        if row is None:
            return None
        rows.append(row)
    from sklearn.metrics.pairwise import cosine_similarity

    from . import embeddings as _emb
    q = interests.tfidf_queries.get(research_text) if interests is not None else None
    if q is None:
        q = _emb._tfidf_vectorizer.transform([research_text])
        if interests is not None:
            interests.tfidf_queries[research_text] = q
    sims = cosine_similarity(q, _sim_matrix[rows])[0]
    return [float(max(0.0, s)) for s in sims]


@lru_cache(maxsize=4096)
def _word_re(term: str) -> "re.Pattern[str]":
    """Whole-term containment pattern for user-supplied terms (interest chips,
    search queries). Bounded LRU because the terms are user input.

    NOT `\b...\b`. `\b` is a boundary between a word character and a non-word
    one, so `\bc\\+\\+\b` can never match: the character after the `+` would
    have to be a word character for the trailing `\b` to fire, and then the
    `+` would not be the term's end. Every term whose first or last character
    is punctuation matched nothing — c++, c#, f#, .net — including on text
    reading "C++ Developer Intern".

    Asserting "not adjacent to a word character" only at the ends that ARE
    word characters is exactly equivalent to `\b...\b` for an alphanumeric
    term, and correct for the rest.
    """
    escaped = re.escape(term)
    left = r"(?<!\w)" if term[:1].isalnum() or term[:1] == "_" else ""
    right = r"(?!\w)" if term[-1:].isalnum() or term[-1:] == "_" else ""
    return re.compile(rf"{left}{escaped}{right}")


SEARCH_ALIASES: dict[str, tuple[str, ...]] = {
    "ml": ("machine learning",),
    "ai": ("artificial intelligence",),
    "nlp": ("natural language processing",),
    "cv": ("computer vision",),
    "dl": ("deep learning",),
    "hci": ("human computer interaction", "human-computer interaction"),
    "rl": ("reinforcement learning",),
    "ds": ("data science",),
    "se": ("software engineering",),
    "pl": ("programming languages",),
    "os": ("operating systems",),
    "db": ("database",),
    "ece": ("electrical", "computer engineering"),
    "cs": ("computer science",),
    "ee": ("electrical engineering",),
    "me": ("mechanical engineering",),
    "ce": ("civil engineering",),
    "cheme": ("chemical engineering",),
    "matsci": ("materials science",),
    "neuro": ("neuroscience",),
    "bioinfo": ("bioinformatics",),
}


def expand_search_aliases(query: str) -> list[str]:
    """Every term a search for ``query`` should match.

    Shared so the emailed digest cannot narrow what the site showed.
    The results page tells the student "(also matching: machine
    learning)"; the saved-search cron used the bare token, and a saved
    "nlp" matched 37 records by mail against 324 on the site.
    """
    query_lower = query.lower()
    terms = [query_lower]
    terms.extend(SEARCH_ALIASES.get(query_lower, ()))
    tokens = query_lower.split()
    for abbreviation, expansions in SEARCH_ALIASES.items():
        if abbreviation == query_lower or abbreviation not in tokens:
            continue
        pattern = re.compile(rf"\b{re.escape(abbreviation)}\b")
        terms.extend(pattern.sub(expansion, query_lower) for expansion in expansions)
    return terms


def _accent_folds() -> dict[int, str | None]:
    """Each accented Latin letter to its base letter, and each combining mark
    to nothing, for str.translate."""
    folds: dict[int, str | None] = dict.fromkeys(range(0x0300, 0x0370))
    for code in (*range(0x00C0, 0x0250), *range(0x1E00, 0x1F00)):
        letter = chr(code)
        base = "".join(c for c in unicodedata.normalize("NFD", letter) if not unicodedata.combining(c))
        if base != letter:
            folds[code] = base
    return folds


_ACCENT_FOLDS = _accent_folds()
# Many descriptions hold an em dash or a curly quote and no accent; "not
# ASCII" alone would send each of them through the table.
_ACCENTED_RE = re.compile("[\u00c0-\u024f\u0300-\u036f\u1e00-\u1eff]")


def search_texts(text: str) -> tuple[str, str]:
    """``text`` folded (lowercase, no diacritics) and as stored (lowercase),
    the one string twice when folding changes nothing.

    Folded, a stored "José" answers a typed "jose", and the other way round.
    It is done letter by letter, so text that held a string still holds it,
    but not always as a word of its own: where "Gökçe" is stored as letters
    each followed by its mark, "go" ends at a mark, and folded it is the
    start of "gokce". A search that reads both forms loses no row to the
    folding.
    """
    stored = text.lower()
    if stored.isascii() or not _ACCENTED_RE.search(stored):
        return stored, stored
    return stored.translate(_ACCENT_FOLDS), stored


def fold_search_text(text: str) -> str:
    return search_texts(text)[0]


_NAME_PREFIXES = frozenset({"prof", "professor", "dr"})


def search_title_words(term: str) -> tuple[list[str], list[str]]:
    """The words of ``term`` that a title may hold in any order, and the same
    without a leading "Prof." or "Dr." (empty when there is none).

    A directory stores "Sarita V Adve" and a student types "Sarita Adve",
    "Adve, Sarita" or "Prof. Adve": the whole string is in no field, so the
    whole-string match found nothing for 804 of 2,959 UIUC professors asked
    for by first and last name. Read against the title only: the same words
    scattered over a description are not a name. The second list is for a
    person's row: on a program "research professor" is not "research".

    A word typed twice is in the list twice: "Wei Wei" asks for two.
    """
    words = [word.rstrip(".;:") for word in re.split(r"[\s,\-]+", term)]
    words = [word for word in words if word]
    start = 0
    while start < len(words) and words[start] in _NAME_PREFIXES:
        start += 1
    return words, words[start:] if 0 < start < len(words) else []


# A web address in a description: a URL with a scheme or www., or a bare
# domain (illinois.edu, go.illinois.edu/FGSRP) whose last label is a common
# web suffix written in lower case. Measured 2026-10-17 on the served corpus,
# a looser "any dotted word" rule also took degrees (M.Phil, D.Sc), ASP.NET,
# C.elegans and sentences missing a space (biology.The), which a student reads.
_WEB_ADDRESS_RE = re.compile(
    r"(?i:https?://|www\.)\S+"
    r"|(?<![\w@.-])(?:[A-Za-z0-9-]+\.)+"
    r"(?:com|org|net|edu|gov|mil|int|info|io|ai|co|us|uk|ca|de|cn|me|ly|gl|gle|tv|dev|app)"
    r"(?![\w-])(?:/\S*)?"
)
_WEB_ADDRESS_HINT_RE = re.compile(r"://|(?i:www)\.|\.[a-z]{2,4}(?![\w-])")


def without_web_addresses(text: str) -> str:
    """``text`` with its web addresses blanked, for the results search (M104).

    The card does not show a description's homepage or short link, so a
    search for "illinois.edu" matched rows for no reason the student could
    see. The results page and the saved-search digest both read this.
    """
    if not _WEB_ADDRESS_HINT_RE.search(text):
        return text
    return _WEB_ADDRESS_RE.sub(" ", text)


# Corpus-side intern table for keyword containment patterns — bounded by the
# corpus keyword vocabulary, reset on corpus registration so it can't grow
# across reloads.
_kw_word_res: dict[str, "re.Pattern[str]"] = {}


def _kw_word_re(term: str) -> "re.Pattern[str]":
    pat = _kw_word_res.get(term)
    if pat is None:
        pat = re.compile(rf"\b{re.escape(term)}\b")
        _kw_word_res[term] = pat
    return pat


def _interest_bonus_tokens(interests: str) -> frozenset[str]:
    """Tokens from the free-text interests that may earn the literal-overlap
    bonus. Filters the low-signal align set as well as generic words: a lone
    "systems"/"data"/"computational" token ("AI systems" → "systems") otherwise
    prefix-hits half the corpus ("type systems", "data and information
    systems") and inflated topically-unrelated faculty into an ML student's
    top-10 (2026-07 dogfood: a data-systems-only professor at 96.9). The
    canonical desired-field path still credits real multi-word areas.

    Fallback (adversarial-review HIGH): when EVERY token is low-signal
    ("data science", "information theory"), the broad tokens ARE that
    student's topic — wiping the bonus dropped all on-topic results out of a
    data-science persona's top-25 on the real corpus. The filter applies only when a distinctive token survives to
    carry the signal."""
    tokens = frozenset(
        t for t in _tokenize(interests) if t not in _GENERIC_INTEREST_WORDS
    )
    specific = frozenset(t for t in tokens if t not in _LOW_SIGNAL_ALIGN_TOKENS)
    return specific or tokens


def _topic_interest_sets(interest: str) -> tuple[frozenset[str], frozenset[str]]:
    """(tokens, canonicalized tokens) for _topic_alignment_penalty. Canonicalize
    the interest tokens too (not just the keyword) so a student who types an
    acronym ("ml", "nlp", "cv") aligns with a posting keyword stored as the
    full phrase, and vice-versa — without this the student's best topical
    match got the MISMATCH penalty (RANK-2)."""
    tokens = frozenset(t for t in _tokenize(interest) if t not in _GENERIC_INTEREST_WORDS)
    return tokens, frozenset(_canonicalize_skill(t) for t in tokens)


class _InText(dict):
    """``phrase in text``, remembered per phrase: a ranking tests the same
    keywords against the same research text on many rows."""

    __slots__ = ("text",)

    def __init__(self, text: str) -> None:
        super().__init__()
        self.text = text

    def __missing__(self, phrase: str) -> bool:
        found = self[phrase] = phrase in self.text
        return found


class _NamedInterestText(dict[str, bool]):
    """Cache which displayed topics a student's own interest text can support."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.text = text
        self.parts = [part for part in re.split(r"[,;，；、\n]+", text) if part.strip()]
        # A bullet mark, list number, bracket or conjunction before an item
        # and the punctuation after it are how the list was typed, not part
        # of the interest: "- robotics", "1. robotics", "and robotics",
        # "(robotics)", "robotics!". No pattern here can backtrack: the text
        # is the student's, up to 60,000 characters.
        whole = {
            " ".join(re.sub(r"^(?:[\s\-–—*•·●○■▪◦‣(\[（【]+|\d+[.)]|(?:and|or)\s|&)+", "", part, flags=re.I).split())
            .rstrip(" .。!！?？:：)]）】").casefold()
            for part in self.parts
        }
        # "robotics and optics", "robotics & optics" and "AI/ML" are two
        # interests in one item, but only when each side is a single word:
        # "neural circuits and systems" does not make "systems" one.
        for item in tuple(whole):
            pieces = re.split(r" and | & | ?/ ?", item)
            if len(pieces) > 1 and all(piece and " " not in piece for piece in pieces):
                whole.update(pieces)
        self.whole = frozenset(whole)

    def __missing__(self, phrase: str) -> bool:
        term = phrase.strip().lower()
        found = False
        if term and term in self.text:
            if _word_count(term) >= 2:
                pattern = _word_re(term)
                found = any(pattern.search(part) for part in self.parts)
            else:
                # One word is the student's interest only as a whole list item:
                # "circuits" inside "neural circuits" is half of another topic.
                found = term.casefold() in self.whole
        self[phrase] = found
        return found


class _ProfileInterests:
    """What interest matching reads from the profile alone, in the forms the
    per-row code compares, prepared once per ranking instead of on every
    scored row (rank_all passes one down; a single-record call makes its own).
    """

    __slots__ = (
        "stated", "only_major", "desired", "chips", "research_text", "query_text", "program_text", "topics_known",
        "in_research_text", "bonus_tokens", "topic_tokens", "topic_canon", "topics_named", "topic_stems",
        "area_stems", "area_pairs", "area_items", "broad_stems", "in_topic_text", "tfidf_queries",
        "confirmed_methods", "added", "added_items", "added_pairs", "own_field", "typed_query", "typed_program_text",
    )

    def __init__(self, profile: dict) -> None:
        self.confirmed_methods = confirmed_methods(profile.get("match_experiences"))
        self.added = frozenset(profile.get("added_topics") or ())
        computing = _means_computing(profile, _typed(profile))
        # Nothing below reads a text that names no topic.
        self.stated = _names_a_topic(profile)
        self.only_major = self.stated and _says_only_the_major(profile)
        chosen = {str(f).lower() for f in (*(profile.get("desired_fields") or ()), *self.added)}
        # "C++" has no word a topic is read from, but a listing can be tagged
        # with it.
        if not self.stated and any(map(_tokenize, chosen)):
            chosen = set()
        self.desired = {_spell_out(f, computing) for f in chosen} if self.stated else set()
        self.chips = _ChipMatch(chosen, _kw_word_re, computing, self.added)
        topic_text = ", ".join((
            str(profile.get("research_interests_text") or "").strip(), *(profile.get("added_topics") or ()),
        )).lower() if self.stated else ""
        topic_text = _MATH_RE.sub("mathematics", _OTHER_AI_RE.sub(r"\1", topic_text))
        # As written, then what its initialisms stand for: some pages say "GIS".
        spelled_out = _spell_out(topic_text, computing)
        topic_text = ", ".join(filter(None, (topic_text, *(
            words for words in dict.fromkeys((*_INTEREST_INITIALISMS.values(), "augmented reality"))
            if words in spelled_out and words not in topic_text
        ))))
        self.research_text = topic_text
        # What a row's text is compared with. Pages write "artificial
        # intelligence" where a student writes "AI".
        self.query_text = topic_text if "artificial intelligence" in topic_text else _AI_WORD_RE.sub(
            "ai artificial intelligence", topic_text)
        self.in_research_text = _NamedInterestText(self.research_text)
        self.bonus_tokens = _interest_bonus_tokens(topic_text)
        self.topic_tokens, self.topic_canon = _topic_interest_sets(topic_text)
        # Stemmed comparison folds singular/plural topic variants (#443); the
        # keyword side is pre-stemmed into topic_candidates at corpus load.
        self.topic_stems = frozenset(
            _stem_align_token(t) for t in self.topic_tokens - _LOW_SIGNAL_ALIGN_TOKENS
        ) | _ai_word(topic_text)
        self.area_stems = self.topic_stems.union(*(_topic_word_stems(field) for field in self.desired))
        self.area_pairs = _low_signal_pairs("\n".join((topic_text, *self.desired)))
        self.area_items = frozenset(
            stems for item in (*_LIST_ITEM_RE.split(topic_text), *self.desired) if (stems := _topic_word_stems(item))
        )
        # "systems" or "theory" by itself is looked for as typed, and says
        # which systems only beside the major.
        broad = self.stated and not self.area_stems and not self.area_pairs
        self.broad_stems = frozenset(
            map(_stem_align_token, set(_tokenize(_typed(profile))) - _GENERIC_INTEREST_WORDS) if broad else ()
        )
        # "ml, machine learning" is one topic.
        self.topics_named = 0 if broad or self.only_major else len(
            self.topic_tokens - {letters for letters, words in _INTEREST_INITIALISMS.items() if words in topic_text}
        )
        # What a summer program's text is compared with, and whether a program
        # far from it is about something else. A program's page is about
        # "students", "college" and "experience" whatever its field.
        typed = self.query_text or ", ".join(sorted(self.desired))
        topical = _PROGRAM_PAGE_WORDS_RE.sub(" ", typed)
        self.program_text, self.topics_known = topical if _tokenize(topical) else typed, True
        if broad or not self.program_text:
            topics, self.topics_known = _major_topics(profile)
            self.program_text = ", ".join(filter(None, (self.program_text, topics)))
        self.in_topic_text = _InText(topic_text)
        # Without the topics the model added: what "your interests" may be said
        # of, and what a program on the typed topic is close to, which twenty
        # phrases beside it thin out.
        self.typed_query, self.typed_program_text = self.query_text, self.program_text
        # The TF-IDF vectors of query_text and program_text, made by the first
        # chunk that needs them.
        self.tfidf_queries: dict[str, object] = {}
        self.added_items: tuple[frozenset[str], ...] = ()
        self.added_pairs: frozenset[tuple[str, str]] = frozenset()
        self.own_field: _ProfileInterests | None = None
        if self.added:
            self._keep_added_topics_whole({**profile, "added_topics": ()}, tuple(profile["added_topics"]))

    def _keep_added_topics_whole(self, typed: dict, added: tuple[str, ...]) -> None:
        """Read word by word, the phrases for "hippocampus" found an architect
        of spatial design through "spatial memory". Outside the student's own
        major a phrase counts where one area of the page has all its words, and
        a word of it alone only if the student typed it or another phrase has it
        too. ``own_field`` reads every word, for the rows of the major. Where
        the rules cannot read what was typed (Chinese) the phrases are all there
        is, and count as typed."""
        plain = _ProfileInterests(typed)
        self.in_research_text = plain.in_research_text
        if not plain.stated:
            return
        self.typed_query = plain.query_text
        # A longer text has words of its own that any program's page prints.
        if len(plain.topic_stems) <= 4:
            self.typed_program_text = plain.program_text
        self.own_field = copy(self)
        self.topics_named = plain.topics_named
        times = Counter(stem for topic in added for stem in {_stem_align_token(word) for word in _tokenize(topic)})
        shared = dict.fromkeys(
            word for topic in added for word in _tokenize(topic)
            if times[_stem_align_token(word)] > 1 and not _says_little_alone(word)
        )
        words = _ProfileInterests({
            **typed, "research_interests_text": f"{typed.get('research_interests_text') or ''}, {' '.join(shared)}",
        }) if shared else plain
        for name in ("bonus_tokens", "topic_tokens", "topic_canon", "topic_stems", "area_stems"):
            setattr(self, name, getattr(words, name))
        for name in ("in_topic_text", "area_items", "area_pairs", "broad_stems"):
            setattr(self, name, getattr(plain, name))
        items = []
        for topic in added:
            stems = _topic_word_stems(topic)
            several = len(re.findall("[a-z]+", topic.lower())) > 1
            if len(stems) == 1 and (
                not stems <= words.topic_stems or any(stems < item for item in plain.area_items)
                or several and stems <= plain.topic_stems
            ):
                # "Machine learning" is not "machine" alone, nor is "open source
                # development" "source" for who typed "open source software",
                # nor "student stress" the "stress" that was typed: the page
                # has that by itself. "Difference-in-differences" is one word,
                # which any "sex differences" has.
                stems = _all_stems(topic)
                if len(stems) == 1 and several:
                    continue
            if stems:
                items.append(stems)
        self.added_items = tuple(items)
        self.added_pairs = _low_signal_pairs("\n".join(added))


@lru_cache(maxsize=512)
def _course_sets(courses: tuple[str, ...]) -> tuple[frozenset[str], frozenset[str]]:
    upper = frozenset(c.upper().strip() for c in courses)
    return upper, _course_tokens(upper)


def _course_tokens(courses: frozenset[str] | set[str]) -> frozenset[str]:
    """The words a student's course list contributes to relevance matching.

    Both the words of the course title and the letters of its code ("CS 225"
    -> {"cs", "225"}), because a code prefix is how a course names its field.
    """
    tokens: set[str] = set()
    for c in courses:
        for word in _COURSE_WORD_RE.findall(c.lower()):
            if len(word) >= 2 and word not in _COURSE_STOPWORDS:
                tokens.add(word)
    return frozenset(tokens)


# Fixed phrasings all come from this module, so prefix matching is stable; an
# unrecognized reason lands mid-pack (tier 4) rather than misfiling.
_REASON_TIERS: tuple[tuple[int, tuple[str, ...]], ...] = (
    # 0 — student-specific topical tie: the reason that answers "why THIS one".
    (0, ("Your interest in ", "Your research interests align", _THEIR_INTERESTS, _ADDED_INTERESTS, _ADDED_ALIGN)),
    # 2 — concrete skill fit.
    (2, ("Strong tech stack fit", "Tech stack overlap", "Partial skill match")),
    # 3 — genuine differentiators of the posting itself.
    (3, ("Explicitly welcomes first-time researchers",
         "Its description mentions publications", "Deadline in ", "Summer research — in season")),
    # 5 — nice-to-know attributes.
    (5, ("Paid opportunity", "Includes stipend", "At your university")),
    # 6 — boilerplate that is true of half the results page. The brand lines
    # are school-constant (every registered-school result gets one), so they
    # must not occupy a top-3 card slot when specific reasons are scarce.
    (6, ("Accepts ", "Your class year (", "Your major (", "Open to all majors",
         "Our listing says this is open to all majors", "Open to international students",
         "Our listing says this is open to international students",
         "Your experience level is competitive",
         "You're comfortable with direct outreach", "Low application effort",
         "Matches your interest in ", "Major research university",
         "Prestigious institution")),
)


def _reason_priority(reason: str) -> int:
    """Display tier for a fit reason — lower shows first. See _REASON_TIERS;
    tier 1 is reserved for the research-summary headline rank_opportunity
    inserts positionally."""
    for tier, prefixes in _REASON_TIERS:
        if reason.startswith(prefixes):
            return tier
    return 4


_DATED_FIT_REASON_PREFIXES = ("Deadline in ", "Summer research — in season")


def is_dated_fit_reason(reason: str) -> bool:
    """Whether a fit reason states where the server's calendar stands.

    "Deadline in N days — apply soon" counts down at the server's midnight,
    and the in-season line comes and goes with the month and the deadline,
    while the rest of the row can stay exactly as it was. Every other fit
    reason follows from the profile, the record and the corpus alone. Match's
    search leaves these two out, so what it selects cannot move under a cursor
    whose result-set id still holds (backend.routes.matches._result_set_id).
    """
    return reason.startswith(_DATED_FIT_REASON_PREFIXES)


def searched_fit_reason(reason: str) -> str:
    """What Match's search reads of a fit reason: of a line that names topics
    the topics alone, or "AI" would find every professor whose line begins
    "Matches topics AI added to your interests"."""
    if reason.startswith(_ADDED_ALIGN):
        return ""
    return reason.removeprefix(_ADDED_INTERESTS).removeprefix(_THEIR_INTERESTS)


def _rank_opportunity_unlocked(
    profile: dict,
    opportunity: dict,
    weights: dict[str, float] | None = None,
    precomputed_eligibility: tuple[float, list[str], list[str]] | None = None,
    precomputed_sim: float | None = None,
    today=None,
    implicit_keywords: set[str] | None = None,
    responsiveness: dict[str, dict] | None = None,
    contact_checked_at: datetime | None = None,
    course_sets: tuple[frozenset[str], frozenset[str]] | None = None,
    interests: "_ProfileInterests | None" = None,
    topic_sim: float | None = None,
    typed_sim: float | None = None,
) -> MatchResult:
    st = _opp_static(opportunity)

    # Defaults derive from the profile exactly as rank_all does, so a
    # single-opportunity caller (the explain endpoint) scores identically to
    # the list path: same slider/exploring weights, same major-derived
    # implicit steer. rank_all still passes both explicitly (hoisted once per
    # request), so the list path is unchanged.
    if weights is None:
        weights = _compute_weights(
            profile.get("search_weight", 50), exploring=bool(profile.get("exploring"))
        )
    if implicit_keywords is None:
        implicit_keywords = _implicit_steer(profile)
    if contact_checked_at is None:
        contact_checked_at = _contact_checked_at(date.today())
    if course_sets is None:
        course_sets = _student_course_sets(profile)
    if interests is None:
        interests = _ProfileInterests(profile)

    if interests.own_field is not None and typed_sim is None:
        typed_sim = _text_similarity(interests.typed_query, _similarity_corpus(opportunity))
    added_named = _added_topics_named(opportunity, interests)
    listed = interests
    if interests.own_field is not None:
        if _major_tie(profile, opportunity, narrow=True):
            interests = interests.own_field
        elif not added_named and faculty_contact_claims_unverified(opportunity):
            # A professor whose page names none of the added topics is not
            # close to them for a few of their words.
            precomputed_sim = typed_sim
    desired_overlap = interests.chips.overlap(st.ov_kws)

    if precomputed_eligibility is not None:
        elig_score, elig_fit, elig_gap = precomputed_eligibility
    else:
        elig_score, elig_fit, elig_gap = score_eligibility(profile, opportunity)
    experience_basis = None
    if interests.confirmed_methods:
        if st.experience_terms is None:
            st.experience_terms = _target_experience_terms(opportunity)
        experience_basis = experience_for_target(interests.confirmed_methods, st.experience_terms)
    ready_score, ready_fit, ready_gap = score_readiness(profile, opportunity, course_sets, experience_basis)
    up_score, up_fit, up_gap = score_upside(
        profile, opportunity,
        precomputed_sim=precomputed_sim,
        implicit_keywords=implicit_keywords,
        desired_overlap=desired_overlap,
        interests=interests,
        typed_sim=typed_sim,
    )

    w = weights
    raw = (
        w["eligibility"] * elig_score +
        w["readiness"] * ready_score +
        w["upside"] * up_score
    )

    interest_bonus = min(
        INTEREST_BONUS_CAP, _interest_bonus(profile, opportunity, interests) + added_named * INTEREST_BONUS_PER_HIT,
    )
    major_bonus = _empty_interest_major_bonus(profile, opportunity, interests)
    college_bonus = _college_affinity(profile, opportunity)
    home_bonus = _home_school_affinity(profile, opportunity)
    resp_bonus = _responsiveness_bonus(opportunity, responsiveness)
    course_bonus = _coursework_focus_bonus(profile, opportunity, course_sets)
    raw = min(100.0, raw + interest_bonus + major_bonus + college_bonus + home_bonus
              + resp_bonus + course_bonus)

    # RANK-3: major fit is already weighted inside score_eligibility (0.20 of the
    # eligibility layer). A separate raw multiplier here double-counted the same
    # signal, deflating mismatches far below the documented weight. Dogfooding
    # confirmed the eligibility term alone keeps a cross-domain mismatch (e.g. a
    # Spanish major vs a CS-only lab) firmly in low_fit, so the multiplier is
    # removed and major fit lives in exactly one place.
    # All confidence-reducing penalties (topic mismatch, passed deadline,
    # grad-level reach) are applied AFTER the stretch transform so each is a
    # clean multiplicative haircut on the final score. Previously the topic
    # penalty multiplied the pre-stretch `raw` while deadline/grad multiplied
    # the post-stretch score — an asymmetry that made the topic penalty's
    # effective magnitude depend non-linearly on where a posting sat on the
    # sigmoid. Now the order is uniform.
    final = _stretch_score(raw)

    off_topic = mismatch = False
    topic_penalty = 1.0 if added_named else _topic_alignment_penalty(profile, opportunity, interests)
    if topic_penalty < 1.0:
        final *= topic_penalty
        if topic_penalty <= TOPIC_MISMATCH_PENALTY:
            mismatch = True
            elig_gap.append(TOPIC_MISMATCH_GAP)
            off_topic = not _area_may_match(opportunity, interests)

    if st.deadline_date is not None:
        days_left = (st.deadline_date - date.today()).days
        if days_left < 0:
            final *= DEADLINE_PASSED_PENALTY
            elig_gap.append("Deadline has passed — verify if still accepting applications")
        elif days_left <= 7:
            elig_fit.append(f"Deadline in {days_left} days — apply soon")
    elif _program_already_started(opportunity):
        # An estimated deadline cannot claim urgency, and _stated_deadline_date
        # rightly returns None for it. A program's own start date is a stated
        # field, not the estimate: a cycle that has started is over.
        final *= DEADLINE_PASSED_PENALTY
        elig_gap.append("This program's start date has passed — check whether a new cycle is open")
    elif _estimated_deadline_gone_by(opportunity):
        final *= DEADLINE_PASSED_PENALTY
        elig_gap.append("Its estimated deadline has passed — verify if still accepting applications")

    if _is_undergrad(profile) and st.requires_grad:
        final *= GRAD_LEVEL_PENALTY
        elig_gap.append("Targets graduate / PhD students — a reach for undergraduates")

    # Seasonal boost: a summer-research posting is most actionable in the
    # spring-into-summer apply window. Multiplicative lift, capped at 100, so it
    # nudges ordering without overriding hard eligibility signals.
    seasonal = _seasonal_multiplier(opportunity, today=today)
    if seasonal > 1.0:
        final = min(100.0, final * seasonal)
        elig_fit.append("Summer research — in season; applications are typically active now")

    bucket = "low_fit"
    for threshold, label in BUCKET_THRESHOLDS:
        if final >= float(threshold):
            bucket = label
            break

    kind = _normalize_type_key(opportunity.get("opportunity_type") or "")
    by_text = _judged_by_text(opportunity)
    if by_text and topic_sim is None:
        topic_sim = max(
            _text_similarity(text, _similarity_corpus(opportunity)) if text else 0.0
            for text in {interests.program_text, interests.typed_program_text}
        )
    on_topic = None
    if RESEARCH_ROWS_PER_OTHER > 0 and interests.program_text and not profile.get("exploring"):
        near = by_text and topic_sim >= (PROGRAM_TOPIC_SIM if interests.stated else PROGRAM_MAJOR_SIM)
        if near:
            on_topic = True
            if mismatch:
                # Its keywords name another area; its title and text do not.
                off_topic = False
                elig_gap.remove(TOPIC_MISMATCH_GAP)
        elif kind == "summer_program":
            on_topic = None if not interests.topics_known and _open_to_every_major(opportunity) else False
        elif kind == "research" and (by_text or round(final, 1) >= float(BUCKET_THRESHOLDS[1][0])):
            if interests.stated:
                # Below the High floor one word in common is not enough.
                whole = round(final, 1) < float(BUCKET_THRESHOLDS[0][0])
                on_topic = not mismatch and (
                    bool(desired_overlap or added_named) or _area_may_match(opportunity, interests, whole)
                )
            if not interests.stated or interests.only_major and not on_topic:
                on_topic = major_bonus > 0 or bool(st.kw_set & implicit_keywords)

    professor = (
        f"{opportunity.get('school')} {stated_pi_name(opportunity) or opportunity.get('id')}"
        if faculty_contact_claims_unverified(opportunity) else ""
    )
    part_topic = bool(
        professor and on_topic is not None and interests.stated
        and (listed.area_items or listed.area_pairs or listed.added_items)
    ) and not (on_topic and (added_named or _area_names_it(opportunity, listed)))

    # Specific-first ordering: the old elig+ready+up concatenation buried the
    # reasons that actually differentiate THIS opportunity (topical ties, skill
    # fit — generated last, in the upside layer) beneath boilerplate every card
    # shares ("Accepts sophomore students", "major is a direct match"), so the
    # visible top-3 were near-identical across the whole results page
    # (2026-07 dogfood). Stable sort: within a tier, original order holds.
    all_fit = sorted(elig_fit + ready_fit + up_fit, key=_reason_priority)
    all_gap = elig_gap + ready_gap + up_gap
    if faculty_contact_claims_unverified(opportunity):
        all_gap.append(
            "Faculty availability and eligibility are not confirmed — verify when you contact them"
        )

    research_summary = st.research_summary
    if research_summary:
        pi = stated_pi_name(opportunity)
        # The lab's focus-areas headline reads as context, not personal fit —
        # it slots AFTER a student-specific topical tie when one exists.
        at = 1 if all_fit and _reason_priority(all_fit[0]) == 0 else 0
        # Not between the lines that name the interests it matches (M155).
        while at and at < len(all_fit) and all_fit[at].startswith((_THEIR_INTERESTS, _ADDED_INTERESTS)):
            at += 1
        if pi and pi in research_summary:
            all_fit.insert(at, research_summary)
        elif opportunity.get("opportunity_type") == "research":
            all_fit.insert(at, f"This lab focuses on {research_summary}")
        # Non-research postings (internships, summer programs) have no "lab" —
        # the "This lab focuses on …" framing is a category error there, and the
        # keyword/interest reasons already convey relevance, so skip it.

    send_strength = _ranking_contact_strength(opportunity, contact_checked_at)
    evidence_rank = _action_evidence_rank(opportunity, send_strength)
    next_steps = _generate_next_steps(profile, opportunity, all_gap, has_send_target=bool(send_strength))

    # Field-relevant = the opportunity topically matches the student's stated
    # interests OR their major-derived field. Drives the "N strong matches in
    # your field" count so a thin field isn't padded with generic high-quality opps.
    field_relevant = bool(desired_overlap)
    if not field_relevant and implicit_keywords:
        field_relevant = bool(st.kw_set & implicit_keywords)
    if not field_relevant and precomputed_sim is not None and precomputed_sim > 0.15:
        field_relevant = True

    result = MatchResult(
        opportunity_id=opportunity.get("id", ""),
        eligibility_score=round(elig_score, 1),
        readiness_score=round(ready_score, 1),
        experience_basis=experience_basis,
        upside_score=round(up_score, 1),
        final_score=round(final, 1),
        bucket=bucket,
        reasons_fit=all_fit,
        reasons_gap=all_gap,
        next_steps=next_steps,
        field_relevant=field_relevant,
        actionable=bool(evidence_rank),
        evidence_rank=evidence_rank,
        names_topic=st.topic_has_specific,
        text_sim=round(precomputed_sim or 0.0, 3) if kind == "research" else 0.0,
        major_tie=_major_tie(profile, opportunity) if professor else 0,
        unknowns=_decision_unknowns(profile, opportunity),
        opportunity_type=kind,
        off_topic=off_topic,
        on_topic=on_topic,
        topic_sim=round(topic_sim or 0.0, 4) if kind == "summer_program" else 0.0,
        professor=professor,
        part_topic=part_topic,
    )
    if bucket in ("high_priority", "good_match") and _about_something_else(result):
        result.bucket = "reach"
    elif bucket == "high_priority" and not _shortlistable(result):
        result.bucket = "good_match"
    return result


def rank_opportunity(
    profile: dict,
    opportunity: dict,
    weights: dict[str, float] | None = None,
    precomputed_eligibility: tuple[float, list[str], list[str]] | None = None,
    precomputed_sim: float | None = None,
    today=None,
    implicit_keywords: set[str] | None = None,
    responsiveness: dict[str, dict] | None = None,
) -> MatchResult:
    """Score one record against one immutable registered corpus generation."""
    with corpus_generation_lock:
        return _rank_opportunity_unlocked(
            profile,
            opportunity,
            weights,
            precomputed_eligibility,
            precomputed_sim,
            today,
            implicit_keywords,
            responsiveness,
        )


def _decision_unknowns(profile: dict, opportunity: dict) -> list[str]:
    """The decision-relevant inputs whose missing/unknown state made this
    result less certain — the machine-readable trace of the canonical unknown
    policy. Collector defaults used for ranking can still leave the
    employer's actual criteria unknown. Surfaces may render
    these as "verify"-style hints but must not reinterpret them."""
    unknowns: list[str] = []
    is_faculty_contact = faculty_contact_claims_unverified(opportunity)
    elig = faculty_safe_eligibility(opportunity)

    student_year = (profile.get("year") or "").strip().lower()
    if not student_year or student_year == "unknown":
        unknowns.append("profile.year")  # scored neutral 40, see _year_match_score
    if not (profile.get("major") or "").strip():
        unknowns.append("profile.major")

    pref_years = elig.get("preferred_year") or []
    simplify = opportunity.get("source") == "simplify_internships"
    if (not pref_years or any((p or "").lower() == "unknown" for p in pref_years)
            or (simplify and class_years_are_template(pref_years))):
        unknowns.append("opportunity.preferred_year")
    if ((simplify or not elig.get("majors") or is_inferred(opportunity, "eligibility.majors"))
            and not bu_stars.checked_window(opportunity)):
        unknowns.append("opportunity.majors")
    if simplify and (opportunity.get("application") or {}).get("requires_resume") == "yes":
        unknowns.append("opportunity.resume_required")
    if profile.get("international_student") and (
        elig.get("international_friendly", "unknown") or "unknown"
    ) == "unknown" and elig.get("citizenship_required") is not True:
        # verify-don't-rule-out: INTL_UNKNOWN_*_SCORE, never a hard exclusion
        unknowns.append("opportunity.international_friendly")
    paid = "unknown" if is_faculty_contact else (opportunity.get("paid") or "unknown")
    if paid not in ("yes", "stipend", "no"):
        unknowns.append("opportunity.paid")  # scored 40
    effort = (
        None
        if is_faculty_contact
        else (opportunity.get("application") or {}).get("application_effort")
    )
    if effort not in {"low", "medium", "high"}:
        unknowns.append("opportunity.application_effort")
    on_campus = None if is_faculty_contact else opportunity.get("on_campus")
    if on_campus is not True and on_campus is not False:
        unknowns.append("opportunity.on_campus")
    if _opp_static(opportunity).deadline_date is None:
        unknowns.append("opportunity.deadline")  # no penalty, no seasonal boost
    if elig.get("min_gpa") is not None and str(elig.get("min_gpa")).strip():
        # The corpus records GPA floors but the product never collects the
        # student's GPA, so it is NOT evaluated (documented policy) — surfaced
        # here so a GPA requirement is never mistaken for "checked and passed".
        unknowns.append("profile.gpa")
    return unknowns


def _generate_next_steps(
    profile: dict,
    opportunity: dict,
    gaps: list[str],
    *,
    has_send_target: bool,
) -> list[str]:
    """Generate actionable next steps based on gaps."""
    steps = []
    is_faculty_contact = opportunity.get("source_type") == "faculty_research"
    raw_app = opportunity.get("application") or {}
    app = {} if is_faculty_contact else raw_app

    # Deadline urgency
    if _opp_static(opportunity).deadline_date is not None:
        steps.append(f"Apply before deadline: {opportunity['deadline']}")
    elif not is_faculty_contact and opportunity.get("deadline"):
        steps.append("Verify the application deadline on the source page")

    # Resume
    if (not profile.get("resume_ready") and app.get("requires_resume") == "yes"
            and opportunity.get("source") != "simplify_internships"):
        steps.append("Prepare a research-focused resume")

    # Cold email. Faculty outreach is a distinct action from an application
    # method: a directory record's application.contact_method is deliberately
    # neutralized. A verified target can still produce a send-ready next step;
    # otherwise the honest action is to verify a channel on the profile.
    if is_faculty_contact and profile.get("can_cold_email"):
        if has_send_target:
            steps.append("Send a brief cold email to the PI expressing interest")
        else:
            steps.append("Open the faculty profile and verify a contact channel")
    elif raw_app.get("contact_method") == "email" and profile.get("can_cold_email"):
        steps.append("Send a brief cold email to the PI expressing interest")

    # Default
    if not steps:
        if is_faculty_contact:
            steps.append(
                "Review the faculty profile and ask whether current research "
                "opportunities are available"
            )
        else:
            steps.append("Review the posting and prepare your application materials")

    return steps


def _profile_query_text(profile: dict) -> str:
    parts: list[str] = []
    interests = profile.get("research_interests_text") or profile.get("research_interests", "")
    if interests:
        parts.append(str(interests))
    major = profile.get("major", "")
    if major:
        parts.append(f"major: {major}")
    for s in profile.get("hard_skills", []) or []:
        if isinstance(s, dict) and s.get("name"):
            parts.append(s["name"])
        elif isinstance(s, str):
            parts.append(s)
    for kw in profile.get("secondary_interests", []) or []:
        parts.append(str(kw))
    return " ".join(parts).strip()


def _opportunity_query_text(opp: dict) -> str:
    parts = [
        opp.get("title", ""),
        opp.get("lab_or_program", "") or "",
        " ".join(opp.get("keywords", []) or []),
        opp.get("description_clean") or opp.get("description_raw") or "",
    ]
    return " ".join(p for p in parts if p)


def _bucket_thresholds(
    result_count: int,
    score_at_descending_index,
) -> tuple[float, float, float]:
    """Return the exact high/good/reach cutoffs for a ranked score universe.

    ``score_at_descending_index`` deliberately abstracts the backing storage:
    the legacy list path reads a sorted ``MatchResult`` list, while the
    low-memory route path reads a score histogram.  Keeping the percentile and
    top-N formula here prevents those two exact representations from drifting.
    """
    floor_high = float(BUCKET_THRESHOLDS[0][0])
    floor_good = float(BUCKET_THRESHOLDS[1][0])
    floor_reach = float(BUCKET_THRESHOLDS[2][0])
    if result_count >= 10:
        p70 = score_at_descending_index(max(0, (result_count * 3) // 10))
        p40 = score_at_descending_index(max(0, (result_count * 6) // 10))
        k = min(max(0, HIGH_PRIORITY_TARGET_COUNT - 1), result_count - 1)
        high = max(floor_high, score_at_descending_index(k))
        # A small universe can put its p70/p40 scores above the Nth score.
        # Lower bands may meet, but must never require a higher score than
        # the band above them. Ties outside the strict shortlist fall through.
        # When a percentile would meet or exceed the band above it, the
        # percentile is not informative in this universe; fall back to that
        # band's flat floor rather than collapsing the band to nothing. In a
        # universe of 21 the 21st result then lands in good_match, not low_fit.
        good = min(high, max(floor_good, p70)) if p70 < high else min(high, floor_good)
        reach = min(good, max(floor_reach, p40)) if p40 < good else min(good, floor_reach)
        return high, good, reach
    return floor_high, floor_good, floor_reach


def _histogram_thresholds(score_counts: Counter[float]) -> tuple[float, float, float]:
    """``_bucket_thresholds`` read from a score histogram."""
    descending_bands = sorted(score_counts.items(), reverse=True)

    def score_at(index: int) -> float:
        seen = 0
        for score, count in descending_bands:
            seen += count
            if index < seen:
                return score
        raise IndexError(index)

    return _bucket_thresholds(sum(score_counts.values()), score_at)


def _shortlistable(result: MatchResult) -> bool:
    """Whether a row may hold a High Priority place at all: it is not off the
    student's topic (``on_topic``), and a summer program is something to act
    on first only while its record has a confirmed closing date (owner's
    decision, 2026-12-30). An estimate or an empty date leaves the row a Good
    Match at best. Internships, fellowships and research listings carry almost
    no dates in this corpus, so the date rule is not read on them."""
    return result.on_topic is not False and (
        result.opportunity_type != "summer_program" or "opportunity.deadline" not in result.unknowns
    )


def _assign_type_bands(
    results: list[MatchResult],
    thresholds_by_type: dict[str, tuple[float, float, float]],
) -> None:
    """Label results against their own type's cutoffs.

    Cutoffs come from each type's own scores, so ticking another type can no
    longer move a row in or out of view, or between Good Match and Reach: a
    shared p40 did both (F2, 2026-09-30). What a selection shares is the High
    Priority shortlist: the first HIGH_PRIORITY_TARGET_COUNT of the nominees
    when the types take turns (_take_turns). Each type nominates the rows it
    would shortlist alone, its ``_shortlistable`` rows that clear the type's
    Good cutoff and, outside research, the absolute High floor too. A
    professor's page states no terms, so a professor who works on exactly what
    the student typed can score in the 60s, where a program open to the
    student's year and major scores in the 70s.

    A program about the student's topic answers to the absolute floors alone.
    The percentile cutoffs keep the many programs that fit everyone's terms
    from filling a label, and hid a chemistry REU from a chemistry student. A
    program about something else is a Reach row at most, however well its terms
    fit: as Good Matches they were all that a student of painting saw first.

    ``results`` may leave out rows below the absolute Reach floor, which can
    hold no label.
    """
    floors = floor_high, _, _ = tuple(float(threshold) for threshold, _ in BUCKET_THRESHOLDS[:3])
    nominees: list[MatchResult] = []
    for result in results:
        on_topic_program = result.on_topic and result.opportunity_type == "summer_program"
        _, good, reach = floors if on_topic_program else thresholds_by_type[result.opportunity_type]
        if result.final_score >= good and not _about_something_else(result):
            result.bucket = "good_match"
        elif result.final_score >= reach:
            result.bucket = "reach"
        else:
            result.bucket = "low_fit"
        taking_turns = result.opportunity_type == "research" and RESEARCH_ROWS_PER_OTHER > 0
        floor = good if taking_turns else max(floor_high, good)
        if result.final_score >= floor and _shortlistable(result):
            nominees.append(result)
    shortlist, _ = _take_turns(nominees, set())
    for result in shortlist[:HIGH_PRIORITY_TARGET_COUNT]:
        result.bucket = "high_priority"


def _assign_buckets(results: list[MatchResult]) -> None:
    """Assign each result's bucket from its current final_score. Expects results
    sorted by canonical_sort_key. Each opportunity type is banded on its own
    scores: the strict top-N cap + percentile banding for a type with >=10
    results, the flat BUCKET_THRESHOLDS floors below that. Mutates in place.
    Shared by rank_all and semantic_rerank so a re-blended score never keeps a
    stale bucket label."""
    scores_by_type: defaultdict[str, list[float]] = defaultdict(list)
    for result in results:
        scores_by_type[result.opportunity_type].append(result.final_score)
    _assign_type_bands(
        results,
        {
            kind: _bucket_thresholds(len(scores), scores.__getitem__)
            for kind, scores in scores_by_type.items()
        },
    )


def semantic_rerank(
    profile: dict,
    results: list[MatchResult],
    opportunities_by_id: dict[str, dict],
    top_k: int = 200,
    semantic_weight: float = 0.5,
) -> list[MatchResult]:
    """Re-rank the top ``top_k`` results using semantic similarity.

    Blend: ``final = (1 - w) * rule_score + w * semantic_score * 100``
    where w = semantic_weight (default 0.5). Only the top slice is
    re-scored to bound embedding cost; the tail keeps its rule score.

    Falls back gracefully to TF-IDF (corpus-fitted) when no OpenAI key
    is available, so this function never raises on missing deps.

    Mutates ``results`` in place AND returns the re-sorted list.
    """
    if not results or top_k <= 0 or semantic_weight <= 0:
        return results

    try:
        from .embeddings import _has_embedding_provider, semantic_similarity_batch
    except ImportError:
        return results

    query = _profile_query_text(profile)
    if not query:
        return results

    slice_end = min(top_k, len(results))
    top_slice = results[:slice_end]

    candidate_texts: list[str] = []
    for r in top_slice:
        opp = opportunities_by_id.get(r.opportunity_id)
        candidate_texts.append(_opportunity_query_text(opp) if opp else "")

    sims = semantic_similarity_batch(query, candidate_texts)

    # When falling back to TF-IDF (no embedding provider), the similarity
    # signal is noisier — it matches generic corpus keywords like "REU" or
    # "undergraduate" and can demote truly relevant labs. Cap the blend weight
    # so rule-based signal dominates. With a provider (OpenAI/Gemini/OpenRouter)
    # the rerank uses real embeddings → full weight applies.
    has_api = _has_embedding_provider()
    effective_weight = semantic_weight if has_api else min(semantic_weight, SEMANTIC_RERANK_FALLBACK_CAP)

    w = max(0.0, min(1.0, effective_weight))
    for r, sim in zip(top_slice, sims, strict=False):
        rule = r.final_score
        blended = (1.0 - w) * rule + w * float(sim) * 100.0
        r.final_score = round(max(0.0, min(100.0, blended)), 1)

    # Deterministic tie-break: scores round to 0.1, so equal-score bands
    # (17-way ties were observed) otherwise reorder whenever corpus file
    # order shifts between refreshes. Within a tie, results the student can
    # act on (email / application URL) come first — the audit found dead-end
    # #1 matches while equal-scored contactable peers sat below them.
    results.sort(key=canonical_sort_key)
    # Buckets were assigned on the pre-blend scores; recompute them so the labels
    # and per-bucket counts match the re-ranked order (semantic=true used to
    # return stale buckets).
    _assign_buckets(results)
    results[:] = served_order(results)
    return results


def _diversity_group(opp: dict) -> tuple[str, str]:
    """Coarse (type, area) key for explore-mode de-clustering. The area is the
    posting's first distinctive keyword, falling back to its department, so two
    NLP labs share a group but an NLP lab and a robotics lab do not."""
    otype = opp.get("opportunity_type") or "other"
    area = ""
    for kw in _extract_specific_keywords(opp):
        kl = kw.lower()
        if kl not in _BROAD_FIELDS:
            area = kl
            break
    if not area:
        area = (opp.get("department") or "").lower().strip()
    return (otype, area)


def _round_robin_by_group(
    items: list[MatchResult], key_of: dict[str, tuple[str, str]]
) -> list[MatchResult]:
    """Interleave items across diversity groups, preserving each group's internal
    (score) order. Groups lead in order of their best member, so the strongest
    cluster still comes first but no single cluster monopolizes the top rows."""
    groups: dict[tuple[str, str], list[MatchResult]] = {}
    order: list[tuple[str, str]] = []
    for it in items:
        k = key_of.get(it.opportunity_id, ("other", ""))
        if k not in groups:
            groups[k] = []
            order.append(k)
        groups[k].append(it)

    if len(order) < 2:
        return items

    out: list[MatchResult] = []
    while len(out) < len(items):
        for k in order:
            bucket = groups[k]
            if bucket:
                out.append(bucket.pop(0))
    return out


def _diversify_explore(
    results: list[MatchResult],
    opportunities_by_id: dict[str, dict],
    *,
    universe_count: int | None = None,
) -> list[MatchResult]:
    """Reorder WITHIN each actionable band (high_priority / good_match / reach)
    so an explorer sees breadth across research areas / opportunity types instead
    of one cluster. Within-bucket only: bucket membership (hence the quality
    floor) is untouched, and the low_fit tail keeps pure score order."""
    # The compact public-universe path drops low-fit objects before calling
    # this helper. Its enable/disable guard must still see the complete scored
    # universe or a 4-total/3-visible edge would diverge from rank_all.
    if (len(results) if universe_count is None else universe_count) < 4:
        return results

    key_of = {
        r.opportunity_id: _diversity_group(opportunities_by_id[r.opportunity_id])
        for r in results
        if r.opportunity_id in opportunities_by_id
    }

    by_bucket: dict[str, list[MatchResult]] = {}
    order: list[str] = []
    for r in results:
        if r.bucket not in by_bucket:
            by_bucket[r.bucket] = []
            order.append(r.bucket)
        by_bucket[r.bucket].append(r)

    for b in ("high_priority", "good_match", "reach"):
        if len(by_bucket.get(b, [])) > 2:
            by_bucket[b] = _round_robin_by_group(by_bucket[b], key_of)

    out: list[MatchResult] = []
    for b in order:
        out.extend(by_bucket[b])
    return out


@dataclass(slots=True)
class _FilterCtx:
    """Per-request context for the hard eligibility filters — hoisted once so
    rank_all and the single-record path (explain) apply IDENTICAL rules."""
    home_school: str
    hide_cross_school: bool
    exclude_citizenship_restricted: bool
    international_student: bool
    seeking: set[str]


def _filter_context(profile: dict) -> _FilterCtx:
    home_school_raw = str(profile.get("home_school") or "").strip().lower()
    # Cross-school resources are opt-in (Eric, 2026-07: 正常肯定还是会优先本学校的科研).
    # Without a home_school there is no "cross-school" to hide, so such
    # profiles keep the pre-toggle behavior.
    return _FilterCtx(
        home_school=home_school_raw or "uiuc",
        hide_cross_school=not profile.get("include_cross_school") and bool(home_school_raw),
        exclude_citizenship_restricted=(profile.get("preferences") or {}).get(
            "exclude_citizenship_restricted", True
        ),
        international_student=bool(profile.get("international_student")),
        seeking={
            _normalize_type_key(s) for s in (profile.get("seeking_type") or []) if s and s.strip()
        },
    )


def _outside_home_scope(opp: dict, home_school: str) -> bool:
    school = opp.get("school")
    return school is not None and school != home_school and opp.get("opportunity_type") != "summer_program"


def hard_exclusion(opp: dict, ctx: _FilterCtx) -> str | None:
    """THE hard eligibility filter: the single reason-coded implementation of
    every rule that drops a record from a profile's result universe. rank_all
    and the explain endpoint both consume this, so "in your results" can never
    mean different things on different surfaces. Returns a stable reason code,
    or None when the record stays."""
    # Target truth stays the FIRST branch, where the bare is_active check used
    # to live. Order is load-bearing: placed after the school-scope rules below,
    # a closed Berkeley listing would be reported to a non-Berkeley student as
    # "another school's campus posting" — true, but not the reason it is dead.
    # `target_truth` still answers "inactive" for a plain deactivated record, so
    # no existing exclusion changes its code.
    target = target_truth(opp)
    if not target.actionable:
        return target.reason_code

    # Multi-university scope (PR #187 Phase 1): another school's campus-only
    # posting is not actionable for this user, so it always drops. The rest of
    # another school's records ('open'/'unknown') are opt-in via
    # include_cross_school — except summer programs, which recruit nationally
    # regardless of host (Eric: 暑期科研肯定是无所谓的). A national record
    # (school=None) is campus-only when its host is no school here (Cal-Bridge
    # and the California State Universities), so it drops for everyone.
    is_faculty_contact = faculty_contact_claims_unverified(opp)
    opp_school = opp.get("school")
    if opp_school != ctx.home_school:
        if not is_faculty_contact and opp.get("audience") == "campus":
            return "other_school_campus"
        if ctx.hide_cross_school and _outside_home_scope(opp, ctx.home_school):
            return "cross_school_hidden"

    if ctx.international_student:
        elig = faculty_safe_eligibility(opp)
        restricted = elig.get("international_friendly") == "no" or elig.get("citizenship_required") is True
        if restricted and not simplify_no_sponsorship_only(opp, elig):
            if ctx.exclude_citizenship_restricted:
                return "citizenship_restricted"

    opp_type = opportunity_type_key(opp)
    # Type selection defines the result universe, independently of major fit.
    # Missing/unknown record types cannot establish membership in that set.
    if ctx.seeking and opp_type not in ctx.seeking:
        return "seeking_type_mismatch"

    return None


def _chunk_similarities(
    research_text: str,
    opportunities: list[dict],
    interests: "_ProfileInterests | None" = None,
) -> list[float | None]:
    """Exact corpus-fitted TF-IDF similarities for one bounded candidate chunk.

    The fitted vectorizer still represents the complete corpus.  Filtering only
    chooses which already-fitted rows to compare with the query; it never
    refits IDF on a profile-specific subset.  If the corpus precompute is not
    registered (unit/ad-hoc callers), the same vectorizer transforms this
    bounded set directly.  ``None`` preserves rank_opportunity's existing
    per-pair fallback when TF-IDF is unavailable or a batch fails.
    """
    if not research_text or not opportunities:
        return [None] * len(opportunities)
    try:
        import src.matcher.embeddings as _emb

        if not _emb._tfidf_fitted:
            return [None] * len(opportunities)
        sims = _corpus_sims_precomputed(research_text, opportunities, interests)
        if sims is None:
            sims = _emb.semantic_similarity_batch(
                research_text,
                [_similarity_corpus(o) for o in opportunities],
                allow_embeddings=False,
            )
        return [float(s) for s in sims]
    except Exception:
        return [None] * len(opportunities)


# The text every professor comes with has them: "Faculty research profile for …
# Contact this faculty member to ask whether undergraduate research
# opportunities are currently available."
_ON_EVERY_PAGE = frozenset(map(_stem_align_token, (
    "faculty", "profile", "department", "contact", "member", "ask", "whether", "currently", "available",
)))


class _WordsInCommon:
    """Whether a page has a word the interests are looked for by, or all the
    words of a phrase that counts whole. A quick test before the page is
    scored: it looks for the letters a word family begins with, so it may say
    yes to a page that has only a lookalike ("handbook" for "hand")."""

    __slots__ = ("alone", "short", "together")

    def __init__(self, interests: "_ProfileInterests") -> None:
        text = interests.query_text
        initialisms = {letters for letters, meaning in _INTEREST_INITIALISMS.items() if meaning in text}
        if "artificial intelligence" in text:
            initialisms.add("ai")
        alone = {
            *interests.area_stems, *interests.topic_stems, *interests.broad_stems, *initialisms,
            *map(_stem_align_token, interests.bonus_tokens),
        } - _ON_EVERY_PAGE
        self.alone = tuple({_beginning(word) for word in alone if len(word) > 3})
        # A short word is looked for as it is written, in each of its forms.
        self.short = tuple(
            form for word in alone if len(word) <= 3
            for form in (word, word + "s", *(other for other, same in _SAME_WORD.items() if same == word))
            if form == word or _stem_align_token(form) == word
        )
        together = {*map(frozenset, interests.area_pairs | interests.added_pairs), *interests.added_items}
        # Of "AI" the query text says what it stands for.
        if "artificial intelligence" in text:
            together.add(frozenset({"artificial", "intelligence"}))
        self.together = tuple(tuple(map(_beginning, words)) for words in together)

    def __call__(self, text: str) -> bool:
        for beginning in self.alone:
            if beginning in text:
                return True
        return (
            any(word in text and _between_letters_re(word).search(text) for word in self.short)
            or "ai" in self.short and bool(_ai_word(text))
            or any(all(beginning in text for beginning in words) for words in self.together)
        )


def _beginning(stem: str) -> str:
    return stem[:max(4, min(6, len(stem) - 2))]


@lru_cache(maxsize=4096)
def _between_letters_re(word: str) -> "re.Pattern[str]":
    """A word with no letter beside it. A digit may stand there: the scoring
    reads "20th" as the word "th"."""
    return re.compile(rf"(?<![^\W\d]){re.escape(word)}(?![^\W\d])")


def _nothing_in_common(
    profile: dict, interests: "_ProfileInterests", major_keywords: set[str],
) -> "Callable[[dict], bool]":
    """Whether a professor is not of the student's major or a related one, and
    has no word or topic of what the student typed on the page either."""
    majors = [profile.get("major", ""), *(profile.get("secondary_interests") or ())]
    typed = _WordsInCommon(interests) if interests.stated else None
    of_the_major: dict[tuple, bool] = {}

    def nothing(opportunity: dict) -> bool:
        # One answer for a department: 130,000 professors are in 2,500 of them.
        unit = (opportunity.get("department"), *faculty_positive_major_labels(opportunity))
        own = of_the_major.get(unit)
        if own is None:
            own = of_the_major[unit] = (
                _major_tie(profile, opportunity) > 0
                or _major_match_score(majors, faculty_positive_major_labels(opportunity), label_only=True) >= 70
            )
        if own:
            return False
        keywords = [word for keyword in opportunity.get("keywords") or () if (word := str(keyword).lower().strip())]
        if typed is None:
            # What was typed may be no topic to the rules and yet be one a page
            # lists: "well-being", "K-12".
            return major_keywords.isdisjoint(keywords) and not interests.chips.overlap(keywords)
        # The similarity text leaves the common keywords out. A topic also
        # meets its other names: "CV" a page's "computer vision".
        return not typed(
            " ".join((*keywords, _similarity_corpus(opportunity), str(opportunity.get("department") or ""))).lower()
        ) and not interests.chips.overlap(keywords)

    return nothing


def _iter_scored_results_unlocked(
    profile: dict,
    opportunities: list[dict],
    responsiveness: dict[str, dict] | None = None,
    score_everyone: bool = True,
):
    """Yield every canonical result while bounding per-request transients.

    Hard exclusions run before TF-IDF. Survivors are scored in small chunks,
    so a 130k corpus never materializes 130k similarity strings, floats, or a
    second full lookup map for one request. We deliberately do not pre-prune
    from a partial layer score: interest, school, responsiveness and seasonal
    bonuses are applied later, so only the fully-computed final score may be
    compared with the profile's minimum threshold.

    Without ``score_everyone`` a professor of another school who has
    ``_nothing_in_common`` with the student is yielded ``unscored``. In 38
    lists over every school they were 61 to 99 of 100 professors. Scored, all
    but 1,329 of those 3.9 million rows were Reach or below. Those had been
    Good Match by one word of a phrase ("systems", for "autonomous systems")
    or by the whole text: none was on the topic, and the first of them stood
    at place 1,272.
    """
    search_weight = profile.get("search_weight", 50)
    exploring = bool(profile.get("exploring"))
    weights = _compute_weights(search_weight, exploring=exploring)
    ctx = _filter_context(profile)
    profile_skill_map = _parse_skills(profile.get("hard_skills", []))
    implicit_kw = _implicit_steer(profile)
    course_sets = _student_course_sets(profile)
    interests = _ProfileInterests(profile)
    min_threshold = (profile.get("preferences") or {}).get("min_match_threshold", 0)
    contact_checked_at = _contact_checked_at(date.today())
    pending: list[tuple[dict, tuple[float, list[str], list[str]]]] = []

    def flush_pending():
        chunk_opportunities = [opp for opp, _ in pending]
        full, typed = (interests.own_field or interests).query_text, interests.typed_query
        sims = _chunk_similarities(full, chunk_opportunities, interests)
        typed_sims = sims if typed == full else _chunk_similarities(typed, chunk_opportunities, interests)
        programs = [opp for opp in chunk_opportunities if _judged_by_text(opp)]
        near = [
            _chunk_similarities(text, programs, interests)
            for text in {interests.program_text, interests.typed_program_text}
        ]
        by_program = {id(opp): None if None in sims else max(sims) for opp, *sims in zip(programs, *near, strict=True)}
        topic_sims = [by_program.get(id(opp)) for opp in chunk_opportunities]
        for (opp, elig_triple), sim, typed_sim, topic_sim in zip(pending, sims, typed_sims, topic_sims, strict=True):
            # The public wrapper acquires ``corpus_generation_lock`` for
            # standalone callers. This complete traversal already holds that
            # re-entrant lock, so call the implementation directly instead of
            # reacquiring it once per corpus row.
            result = _rank_opportunity_unlocked(
                profile,
                opp,
                weights,
                precomputed_eligibility=elig_triple,
                precomputed_sim=sim,
                implicit_keywords=implicit_kw,
                responsiveness=responsiveness,
                contact_checked_at=contact_checked_at,
                course_sets=course_sets,
                interests=interests,
                topic_sim=topic_sim,
                typed_sim=typed_sim,
            )
            if result.final_score >= min_threshold:
                yield result

    # Ranking only needs survivors. A home-only request can discard these rows
    # before reading their contact and lifecycle evidence; an individual
    # explanation still runs hard_exclusion in its original reason order.
    candidates = opportunities
    if ctx.hide_cross_school:
        candidates = (opp for opp in opportunities if not _outside_home_scope(opp, ctx.home_school))
    nothing_in_common = None
    # Above the 25 every profile comes with, a row has to show its score. Who
    # named neither a topic nor a major has nothing in common with anyone.
    if not (
        score_everyone or ctx.hide_cross_school or exploring or min_threshold > 25
        or not (interests.stated or _major_topics(profile)[0])
    ):
        nothing_in_common = _nothing_in_common(profile, interests, implicit_kw)
    for opp in candidates:
        if hard_exclusion(opp, ctx) is not None:
            continue
        if (
            nothing_in_common is not None and opp.get("school") != ctx.home_school
            and faculty_contact_claims_unverified(opp) and nothing_in_common(opp)
        ):
            yield MatchResult(
                opportunity_id=opp.get("id", ""), eligibility_score=0.0, readiness_score=0.0, upside_score=0.0,
                final_score=0.0, bucket="reach", reasons_fit=[], reasons_gap=[], next_steps=[],
                opportunity_type="research", unscored=True, off_topic=True,
            )
            continue

        elig_triple = score_eligibility(profile, opp, skill_map=profile_skill_map)
        pending.append((opp, elig_triple))
        if len(pending) >= _SIMILARITY_CHUNK_SIZE:
            yield from flush_pending()
            pending.clear()
    if pending:
        yield from flush_pending()


def _iter_scored_results(
    profile: dict,
    opportunities: list[dict],
    responsiveness: dict[str, dict] | None = None,
    score_everyone: bool = True,
):
    """Yield one complete score traversal from a single corpus generation."""
    with corpus_generation_lock:
        yield from _iter_scored_results_unlocked(
            profile,
            opportunities,
            responsiveness,
            score_everyone,
        )


_collector_pause_lock = threading.Lock()
_collector_pause_depth = 0
_collector_resume = False


@contextmanager
def _collector_paused():
    """Hold off the cyclic garbage collector for one full score traversal.

    A cross-school traversal allocates and keeps tens of thousands of results,
    so the collector ran about 2,000 young and a dozen full collections during
    it, each full one walking every result kept so far: 3 to 4 s of a 12 s
    ranking. The results and statics form no reference cycles, so reference
    counting frees what the traversal drops either way, and the collector
    resumes, with its thresholds unchanged, when the last concurrent traversal
    ends. Scores cannot change: the collector never touches a live object.
    """
    global _collector_pause_depth, _collector_resume
    with _collector_pause_lock:
        if _collector_pause_depth == 0:
            _collector_resume = gc.isenabled()
            gc.disable()
        _collector_pause_depth += 1
    try:
        yield
    finally:
        with _collector_pause_lock:
            _collector_pause_depth -= 1
            if _collector_pause_depth == 0 and _collector_resume:
                gc.enable()


def score_unscored(
    profile: dict, opportunities: list[dict], responsiveness: dict[str, dict] | None = None,
) -> list[MatchResult]:
    """Rows rank_visible_universe left ``unscored``, scored to be shown: the
    Reach rows they were listed as, whatever they score. A list may hold those
    for citizens only too (_rank_citizens_only)."""
    listed = {"min_match_threshold": 0, "exclude_citizenship_restricted": False}
    profile = {**profile, "preferences": {**(profile.get("preferences") or {}), **listed}}
    rows = list(_iter_scored_results(profile, opportunities, responsiveness))
    for row in rows:
        row.bucket = "reach"
    return rows


def _opportunity_lookup_for_results(
    opportunities: list[dict],
    results: list[MatchResult],
) -> dict[str, dict]:
    result_ids = {result.opportunity_id for result in results}
    return {
        opportunity["id"]: opportunity
        for opportunity in opportunities
        if opportunity.get("id") in result_ids
    }


def _list_own_major(
    profile: dict,
    opportunities: list[dict],
    responsiveness: dict[str, dict] | None,
    results: list[MatchResult],
) -> None:
    """When High Priority and Good Match hold too few rows about what the
    student typed to fill the research places of the first
    HIGH_PRIORITY_TARGET_COUNT, make the professors of the student's major a
    Good Match too, after those (_stream_key). Programs about other things had
    those places. Labels only; adds the rows that scored below the Reach floor
    where ``results`` left them out.

    Those of other departments who scored a Good Match on a word in common wait
    between the student's own department and the rest of its group: chemists
    with "chemical biology" stood before the biologists for "marine biology".
    One shared word of several says little: read by a small model, 11 of 100
    such professors were on the topic and 62 in another field altogether (577
    in 129 lists), against 12 and 13 of the student's own department (1,712).
    Nothing measured told the 11 from the 62: not the similarity, nor how many
    of the typed words, how rare or which ones.

    Where no professor is in a department of the major's own name or lists the
    major, they stand first. Of 4,920 pairs of school and major 331 are so,
    such as biology at Michigan State, whose department is "Integrative
    Biology"."""
    ctx = _filter_context(profile)
    if (
        RESEARCH_ROWS_PER_OTHER <= 0 or profile.get("exploring") or not _names_a_topic(profile)
        or (ctx.seeking and "research" not in ctx.seeking)
    ):
        return
    met = {
        r.opportunity_id for r in results
        if r.opportunity_type == "research" and r.bucket in ("high_priority", "good_match")
        and not r.off_topic and (r.on_topic or r.professor and r.names_topic and r.text_sim >= OWN_MAJOR_TEXT_SIM)
    }
    if len(met) * (RESEARCH_ROWS_PER_OTHER + 1) >= HIGH_PRIORITY_TARGET_COUNT * RESEARCH_ROWS_PER_OTHER:
        return
    have = {r.opportunity_id for r in results}
    if left_out := [
        opp for opp in opportunities
        if opp.get("id") not in have and faculty_contact_claims_unverified(opp)
        and not (ctx.hide_cross_school and _outside_home_scope(opp, ctx.home_school))
        and _major_tie(profile, opp)
    ]:
        results.extend(_iter_scored_results(profile, left_out, responsiveness))
    for r in results:
        if r.opportunity_id in met:
            continue
        shares_a_word = r.professor and r.bucket == "good_match" and not r.off_topic and (not r.major_tie or r.text_sim > 0)
        if r.major_tie > 1 or r.major_tie and not (shares_a_word and r.names_topic):
            r.bucket, r.off_topic, r.own_major = "good_match", False, r.major_tie
        elif shares_a_word:
            r.own_major = 1.5 if r.names_topic else 0.5


def rank_all(
    profile: dict,
    opportunities: list[dict],
    responsiveness: dict[str, dict] | None = None,
) -> list[MatchResult]:
    """Rank all opportunities for a profile, listed in served_order."""
    with _collector_paused():
        results = list(_iter_scored_results(profile, opportunities, responsiveness))

    # Deterministic tie-break: scores round to 0.1, so equal-score bands
    # (17-way ties were observed) otherwise reorder whenever corpus file
    # order shifts between refreshes. Within a tie, results the student can
    # act on (email / application URL) come first — the audit found dead-end
    # #1 matches while equal-scored contactable peers sat below them.
    results.sort(key=canonical_sort_key)
    _assign_buckets(results)
    _list_own_major(profile, opportunities, responsiveness, results)
    results = served_order(results)

    if profile.get("exploring"):
        opportunities_by_id = _opportunity_lookup_for_results(opportunities, results)
        results = _diversify_explore(results, opportunities_by_id)

    return results


@dataclass(slots=True)
class RankedMatchUniverse:
    """Exact public Match universe without retaining low-fit result objects."""

    visible: list[MatchResult]
    buckets: dict[str, int]
    field_relevant_count: int


def rank_visible_universe(
    profile: dict,
    opportunities: list[dict],
    responsiveness: dict[str, dict] | None = None,
) -> RankedMatchUniverse:
    """Return the exact non-low-fit universe with bounded result retention.

    Every survivor of the canonical hard/minimum filters is still scored,
    except the professors of other schools who have nothing in common with the
    student (``MatchResult.unscored``): they follow the Reach rows and count
    as the lowest scores.  One compact histogram per opportunity type retains
    the complete score distribution its percentile bands need, while full
    ``MatchResult`` objects below the absolute Reach floor are released
    immediately.  Because every type's effective Reach threshold is at least
    that floor, no discarded object could become visible.
    """
    floor_reach = float(BUCKET_THRESHOLDS[2][0])
    score_counts: defaultdict[str, Counter[float]] = defaultdict(Counter)
    retained: list[MatchResult] = []
    unscored: list[MatchResult] = []

    with _collector_paused():
        for result in _iter_scored_results(profile, opportunities, responsiveness, score_everyone=False):
            score_counts[result.opportunity_type][result.final_score] += 1
            if result.unscored:
                unscored.append(result)
            elif result.final_score >= floor_reach:
                retained.append(result)

    result_count = sum(sum(counts.values()) for counts in score_counts.values())
    buckets = {"high_priority": 0, "good_match": 0, "reach": 0, "low_fit": 0}
    _assign_type_bands(
        retained,
        {kind: _histogram_thresholds(counts) for kind, counts in score_counts.items()},
    )
    _list_own_major(profile, opportunities, responsiveness, retained)
    retained.extend(unscored)
    for result in retained:
        buckets[result.bucket] += 1

    # Everything not retained was strictly below the absolute Reach floor and
    # therefore low_fit under every percentile distribution.
    buckets["low_fit"] += result_count - len(retained)
    visible = served_order(result for result in retained if result.bucket != "low_fit")

    if profile.get("exploring"):
        opportunity_lookup = _opportunity_lookup_for_results(opportunities, visible)
        visible = _diversify_explore(
            visible,
            opportunity_lookup,
            universe_count=result_count,
        )

    return RankedMatchUniverse(
        visible=visible,
        buckets=buckets,
        field_relevant_count=sum(1 for result in visible if result.field_relevant),
    )
