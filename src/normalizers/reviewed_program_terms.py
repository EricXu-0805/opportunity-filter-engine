"""Terms of listed programs read on the program's own pages.

A review covers one stored row (id, source, URL) while that row carries the
application link and the deadline it had on the day the pages were read. A
later cohort, a changed link or a date the listing no longer marks as
anticipated is not covered, and the row keeps the listing's own values. Every
corrected value names the page it was read on, the page's words and the day.

A withdrawn row is stored without its date. It stays covered while it is
dateless and not rolling, which is how this module leaves it and how a refresh
that read no deadline carries it. The directory collector marks every dateless
row it reads as rolling, so a listing that drops the date is not covered.
Standard library only.
"""
from dataclasses import dataclass
from datetime import date

# Same value as src.normalizers.deactivate_stale_faculty.DUPLICATE_REASON.
DUPLICATE_REASON = "duplicate_of_live_record"
_SRO = "https://researchops.web.illinois.edu/opportunity/"


@dataclass(frozen=True)
class Stated:
    page: str
    quote: str


@dataclass(frozen=True)
class International:
    answer: str                # eligibility.international_friendly
    notes: str                 # eligibility.work_auth_notes
    page: str
    quote: str | None = None   # None: the page says nothing about nationality
    notes_quote: str | None = None   # the words behind the notes, when not `quote`
    listed: str = ""           # the directory's citizenship field as the stored row held it that day


@dataclass(frozen=True)
class Withdrawn:
    reason: str                # metadata.deactivation_reason
    stated: Stated
    duplicate_of: str | None = None


@dataclass(frozen=True)
class Review:
    source: str
    url: str
    checked_on: date
    deadlines: tuple                 # the row's deadline as the listing gave it
    links: tuple = ()                # the listing's application link; () for a row without a listing
    anticipated: bool = False        # the listing marked that deadline as anticipated
    international: International | None = None
    duration: tuple | None = None    # (value, Stated)
    min_gpa: tuple | None = None     # (value, Stated)
    deadline_note: tuple | None = None   # (metadata.deadline_note, Stated)
    drop_deadline_note: bool = False
    withdrawn: Withdrawn | None = None


_READ = date(2026, 12, 29)
_MSRP = "https://oge.mit.edu/msrp/application/"
_SRP = "https://siebelschool.illinois.edu/research/undergraduate-research/srp"
_UCSD = "https://dbmi.ucsd.edu/education/internships/index.html"
_CITIZENS_ONLY = "US Citizen, National, or Permanent Resident required"
_NO_REQUIREMENT = "No Citizenship Requirements"
REVIEWS = {
    # The directory's citizenship field says citizens, nationals or permanent
    # residents only. The program's FAQ lists international undergraduates.
    "sro-4aedf110": Review(
        "uiuc_sro", _SRO + "carnegie-mellon-robotics-institute-summer-scholars-riss", _READ, ("2027-01-20",),
        ("https://riss.ri.cmu.edu/apply/",),
        international=International(
            "yes",
            "International undergraduates enrolled full-time at a U.S. institution may apply and must be "
            "CPT eligible. Pre-completion OPT is not accepted.",
            "https://riss.ri.cmu.edu/faq/",
            "International undergraduate students enrolled full-time at institutions physically located in "
            "one of the 50 U.S. states",
            "(i.e., per the time of this web publishing, applicants must be CPT eligible per US immigration "
            "regulations) and financial support requirements. Pre-completion OPT is NOT an option.",
            listed=_CITIZENS_ONLY,
        ),
        # The directory gives the day only.
        deadline_note=(
            "Applications close at 3:00 p.m. on January 20, 2027. The program page gives no time zone.",
            Stated("https://riss.ri.cmu.edu/apply/",
                   "2027 applications will be accepted through January 20 at 3:00 p.m."),
        ),
    ),
    # The directory says no citizenship requirement. The quote keeps the page's own "of".
    "sro-ba9f844f": Review(
        "uiuc_sro", _SRO + "inspire-tamusa-ecology-restoration-reu", _READ, ("2027-01-08",),
        ("https://www.tamusa.edu/student-research/reu-inspire/index.html",),
        international=International(
            "no", "U.S. citizen or permanent resident",
            "https://www.tamusa.edu/student-research/reu-inspire/application.html",
            "A US Citizen of permanent resident", listed=_NO_REQUIREMENT,
        ),
    ),
    # The directory's 2028 date is its own anticipated one.
    "sro-a1fe1780": Review(
        "uiuc_sro", _SRO + "uc-san-diego-healths-summer-internship-program", _READ, ("2028-02-07",),
        (_UCSD,), anticipated=True,
        withdrawn=Withdrawn("program_not_offered", Stated(
            _UCSD, "we will not be offering our annual summer internship program in 2027")),
    ),
    "sro-2d9de5f4": Review(
        "uiuc_sro", _SRO + "mit-summer-research-program-msrp", _READ, ("2027-01-19",),
        ("https://oge.mit.edu/msrp/msrp-overview/",),
        international=International(
            "yes",
            "International students with appropriate visa and work authorization are eligible. "
            "F-1 students need CPT or OPT approval by May 15, 2027.",
            _MSRP, "international student with appropriate visa and work authorizations",
            "You must have CPT or OPT approval by May 15, 2027.", listed=_CITIZENS_ONLY,
        ),
        min_gpa=(3.5, Stated(_MSRP, "Have a minimum 3.5 overall or major GPA (on a 4.0 scale).")),
    ),
    # A hand-entered row for the same program, stored as rolling with no deadline.
    "ext-mit-msrp": Review(
        "manual", "https://oge.mit.edu/msrp/", _READ, (None,),
        withdrawn=Withdrawn(DUPLICATE_REASON, Stated(
            _MSRP, "Application Deadline: Tuesday, January 19, 2027 at 11:59 PM ET"), "sro-2d9de5f4"),
    ),
    # The directory says Spring, 10 weeks, rolling and no citizenship
    # requirement. The program page gives the dates below and names neither a
    # deadline nor nationality.
    "sro-21b46758": Review(
        "uiuc_sro", _SRO + "illinois-computer-science-summer-research-program-srp", _READ, (None,),
        ("https://cs.illinois.edu/research/undergraduate-research/srp",),
        international=International("unknown", "", _SRP, listed=_NO_REQUIREMENT),
        duration=("Summer (June 1 to July 30, 2027)",
                  Stated(_SRP, "The SRP will take place from June 1 to July 30, 2027.")),
        drop_deadline_note=True,
    ),
    # The directory's link now leads to an online course that opens applications
    # in February 2027 and names no deadline. The directory's date is anticipated.
    "sro-5ff7bc35": Review(
        "uiuc_sro", _SRO + "equitech-scholars-program", _READ, ("2027-04-01",),
        ("https://www.equitechfutures.com/programs/esp",), anticipated=True,
        withdrawn=Withdrawn("program_replaced", Stated(
            "https://www.equitechfutures.com/programs/efi", "Global, cohort-based online learning")),
    ),
}
IDS = tuple(REVIEWS)


def reviewed(record: dict) -> Review | None:
    review = REVIEWS.get(record.get("id"))
    if review is None or record.get("source") != review.source or record.get("url") != review.url:
        return None
    deadline = record.get("deadline")
    if review.withdrawn and deadline is None and record.get("is_rolling") is False:
        pass  # the row as this review leaves it
    elif deadline not in review.deadlines or (review.anticipated and record.get("deadline_is_estimate") is not True):
        return None
    application = record.get("application")
    if review.links and (not isinstance(application, dict) or application.get("application_url") not in review.links):
        return None
    return review


def apply_terms(record: dict) -> None:
    review = reviewed(record)
    if review is None:
        return
    metadata = record["metadata"]
    eligibility = record.get("eligibility")
    if review.international and isinstance(eligibility, dict):
        answer = review.international
        previous = eligibility.get("work_auth_notes")
        # A list-only merge hands this row the corrected notes without the
        # record of the wording they replaced.
        fresh = bool(previous) and previous != answer.notes
        if fresh or "superseded_work_auth_notes" not in metadata:
            metadata["superseded_work_auth_notes"] = {
                "value": previous if fresh else answer.listed, "source_url": record["url"], "basis": "directory"}
        eligibility.update(
            international_friendly=answer.answer,
            citizenship_required={"yes": False, "no": True}.get(answer.answer),
            work_auth_notes=answer.notes,
        )
        stamps = metadata.get("inferred_fields")
        if isinstance(stamps, dict):
            for key in ("international_friendly", "citizenship_required"):
                stamps.pop("eligibility." + key, None)
    if review.min_gpa and isinstance(eligibility, dict):
        eligibility["min_gpa"] = review.min_gpa[0]
    if review.duration:
        record["duration"] = review.duration[0]
    if review.drop_deadline_note:
        metadata.pop("deadline_note", None)
    if review.deadline_note:
        metadata["deadline_note"] = review.deadline_note[0]
    if review.withdrawn:
        if record.get("deadline"):
            metadata["superseded_directory_deadline"] = {
                "date": record["deadline"], "anticipated": record.get("deadline_is_estimate") is True,
                "source_url": record["url"],
            }
        # The detail page shows a stored deadline on a withdrawn row too.
        record.update(deadline=None, deadline_is_estimate=False, is_rolling=False)
        metadata.pop("deadline_note", None)
        metadata.update(is_active=False, deactivation_reason=review.withdrawn.reason,
                        deactivated_at=review.checked_on.isoformat())
        if review.withdrawn.duplicate_of:
            metadata["duplicate_of"] = review.withdrawn.duplicate_of


def quote(record: dict, field: str) -> dict | None:
    """The page words behind a corrected value the row still carries."""
    review = reviewed(record)
    if review is None:
        return None
    eligibility = record.get("eligibility")
    if not isinstance(eligibility, dict):
        eligibility = {}
    stated = None
    answer = review.international
    if answer and answer.quote and field in ("international_students", "citizenship", "work_authorization_notes"):
        carried = {
            "international_students": eligibility.get("international_friendly") == answer.answer,
            "citizenship": answer.answer == "no" and eligibility.get("citizenship_required") is True,
            "work_authorization_notes": eligibility.get("work_auth_notes") == answer.notes,
        }[field]
        words = answer.notes_quote if field == "work_authorization_notes" and answer.notes_quote else answer.quote
        stated = Stated(answer.page, words) if carried else None
    elif field == "min_gpa" and review.min_gpa and eligibility.get("min_gpa") == review.min_gpa[0]:
        stated = review.min_gpa[1]
    elif field == "duration" and review.duration and record.get("duration") == review.duration[0]:
        stated = review.duration[1]
    elif field == "application_window" and review.deadline_note:
        metadata = record.get("metadata")
        if isinstance(metadata, dict) and metadata.get("deadline_note") == review.deadline_note[0]:
            stated = review.deadline_note[1]
    if stated is None:
        return None
    return {"text": stated.quote, "source_url": stated.page, "observed_at": review.checked_on.isoformat()}
