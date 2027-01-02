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
A row given the date its program page calls expected stays covered while it
carries that date as an estimate.

The directory has no field for class years (its collector stores all four) and
names a program's subject by broad areas only. Where the program's own row at
its school gives way to the directory's (duplicate_programs), the class years
and topics that row had are read here instead.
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
    notes_page: str | None = None    # where `notes_quote` was read, when not `page`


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
    class_years: tuple | None = None     # (the years a student applies in, Stated)
    topics: tuple | None = None      # (keywords added to the directory's areas, Stated)
    deadline_note: tuple | None = None   # (metadata.deadline_note, Stated)
    expected_deadline: str | None = None   # the date the page behind `deadline_note` calls expected
    drop_deadline_note: bool = False
    withdrawn: Withdrawn | None = None


_READ = date(2026, 12, 29)
_MSRP = "https://oge.mit.edu/msrp/application/"
_SRP = "https://siebelschool.illinois.edu/research/undergraduate-research/srp"
_UCSD = "https://dbmi.ucsd.edu/education/internships/index.html"
_CITIZENS_ONLY = "US Citizen, National, or Permanent Resident required"
_NO_REQUIREMENT = "No Citizenship Requirements"
_REUSE = "https://www.cmu.edu/scs/s3d/reuse/index.html"
_HCII = "https://hcii.cmu.edu/summer-research-program"
_CCAS = "https://ccas.nd.edu/outreach/surf-program/"
_WAKE = (
    "https://school.wakehealth.edu/departments/biomedical-engineering/center-for-injury-biomechanics/"
    "summer-research-opportunities"
)
_MASS_MEDIA = "https://www.aaas.org/programs/mass-media-fellowship"
_ENTRY_POINT = "https://www.aaas.org/programs/entry-point"
_DREU = "https://cra.org/cra-wp/dreu/"
_SURGE = "https://genetics.tamu.edu/summer-undergraduate-research-program/"
_SRAII = "https://reu.ant.isi.edu/index.html"
_READ_AGAIN = date(2026, 12, 30)
_SURI = "https://www.houstonmethodist.org/academic-institute/education/research/summer-internship-program/suri/"
_UCONN_HEALTH = "https://health.uconn.edu/graduate-school/academics/programs/summer/"
_UTSW = "https://gsbs.utsouthwestern.edu/research-opportunities/surf/"
_CARDIOSURF = "https://fbri.vtc.vt.edu/education/undergraduate-research/cardiosurf"
_NEW_YEAR = date(2027, 1, 1)
_RISE = "https://aresty.rutgers.edu/programs-funding/the-research-intensive-summer-experience"
_UCLA_AMGEN = "https://sciences.ugresearch.ucla.edu/programs-and-scholarships/amgen-scholars/"
_GT_SURE = "https://sure.gatech.edu/about-sure"
_COLORADO = "https://www.bmb.colostate.edu/reu-program-description/"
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
    # The directory's citizenship field says citizens, nationals or permanent
    # residents only.
    "sro-26a1762d": Review(
        "uiuc_sro", _SRO + "research-experiences-undergraduates-software-engineering-reuse", _READ,
        ("2027-01-28",), (_REUSE,),
        international=International(
            "yes",
            "Undergraduates enrolled at a U.S. institution may apply. Students on a student visa need CPT or "
            "OPT from their home institution before the program starts.",
            _REUSE,
            "If you are on a student visa and you are accepted to REUSE, you will need to apply for CPT or OPT "
            "at your home institution before the program starts.",
            "You are currently an undergraduate student at an institution of higher education in the United States",
            listed=_CITIZENS_ONLY,
        ),
    ),
    "sro-4ed95428": Review(
        "uiuc_sro", _SRO + "mass-media-science-engineering-fellowship-through-aaas", _READ,
        ("2027-01-04",), (_MASS_MEDIA,),
        international=International(
            "yes",
            "International students already studying in the United States may apply if their visa allows "
            "them to be paid for work during the summer.",
            _MASS_MEDIA,
            "open to international students who are already studying in the United States and who hold visas "
            "that allow them to receive payment for work during the summer.",
            listed=_CITIZENS_ONLY,
        ),
    ),
    # The directory says no citizenship requirement beside a description that
    # names citizens, and the six rows below were stored as restricted.
    "sro-96965113": Review(
        "uiuc_sro", _SRO + "human-computer-interaction-institute-hcii-summer-undergraduate-research-program",
        _READ, ("2027-01-20",), (_HCII,),
        international=International(
            "yes",
            "Undergraduates enrolled at a U.S. institution may apply. Students on a student visa need CPT or "
            "OPT from their home institution before the program starts. Priority is given to U.S. citizens "
            "and residents.",
            _HCII,
            "If you are on a student visa and you are accepted to the HCII REU program, you will need to apply "
            "for CPT or OPT at your home institution before the program starts.",
            "Applications from all undergraduate majors and countries are welcome, however due to the nature "
            "of our funding, priority is given to US citizens and residents.",
            listed=_NO_REQUIREMENT, notes_page=_HCII + "/application",
        ),
    ),
    # The quote keeps the page's own "studetns".
    "sro-7b7d80d3": Review(
        "uiuc_sro",
        _SRO + "center-computer-assisted-synthesis-c-cas-summer-undergraduate-research-fellowship-surf",
        _READ, ("2027-01-29",), (_CCAS,),
        international=International(
            "yes",
            "Applicants must be a U.S. citizen or permanent resident, or be studying at a U.S.-based "
            "institution.",
            _CCAS,
            "studetns must either be a current US citizen/permanent resident, or must be studying at a "
            "US-based institution.",
            listed=_NO_REQUIREMENT,
        ),
    ),
    "sro-aa125d06": Review(
        "uiuc_sro",
        _SRO + "biomedical-engineering-and-informatics-summer-research-internship-program-bme-reu",
        _READ, ("2027-01-29",), (_WAKE,),
        international=International(
            "yes",
            "International students attending a U.S. institution on a J-1 or F-1 visa may apply. Places for "
            "international students are limited.",
            _WAKE,
            "international students attending a U.S. institution under a J-1 or F-1 visa",
            "Limited spots are available for international students due to grant eligibility.",
            listed=_NO_REQUIREMENT,
        ),
    ),
    # The page names neither citizenship nor international students.
    "sro-fe57ca6e": Review(
        "uiuc_sro", _SRO + "entry-point-program-students-disabilities", _READ, ("2027-02-12",), (_ENTRY_POINT,),
        international=International(
            "yes",
            "Applicants must be living in the United States and legally authorized to work in the United States.",
            _ENTRY_POINT + "/apply",
            "Must be living in the United States and legally authorized to work in the United States.",
            listed=_NO_REQUIREMENT,
        ),
    ),
    "sro-cfebd508": Review(
        "uiuc_sro", _SRO + "distributed-research-experiences-undergraduates-dreu", _READ, ("2027-03-01",), (_DREU,),
        international=International(
            "no", "U.S. citizen, permanent resident or national", _DREU,
            "U.S. citizens, permanent residents, and nationals.", listed=_NO_REQUIREMENT,
        ),
    ),
    "sro-f4c60360": Review(
        "uiuc_sro", _SRO + "summer-undergraduate-research-genetics-and-genomics-surge-texas-am-university",
        _READ, ("2027-02-05",), (_SURGE,),
        international=International(
            "no", "U.S. citizen, U.S. national or permanent resident", _SURGE,
            "Applicants must be U.S. citizens, U.S. nationals, or permanent residents of the United States.",
            listed=_NO_REQUIREMENT,
        ),
    ),
    # The directory gives 2027-01-18 as a stated date.
    "sro-4588fefd": Review(
        "uiuc_sro", _SRO + "safe-and-reliable-ai-and-internet-sraii-reu", _READ, ("2027-01-18",), (_SRAII,),
        deadline_note=(
            "The program page expects applications to be due Monday, January 25, 2027.",
            Stated(_SRAII, "Applications due: expected Monday, January 25, 2027"),
        ),
        expected_deadline="2027-01-25",
    ),
    # The directory limits the three below to citizens and permanent residents.
    "sro-60b27da7": Review(
        "uiuc_sro", _SRO + "houston-methodist-summer-undergraduate-research-internship-suri", _READ_AGAIN,
        ("2027-01-29",), (_SURI,),
        international=International(
            "yes",
            "U.S. citizens, permanent residents, and foreign nationals who already hold a legal visa status "
            "(F-1, J-1, EAD) may apply.",
            _SURI,
            "Only US citizens, legal permanent residents, and Foreign Nationals who already hold a legal visa "
            "status (F-1, J-1, EADs) are eligible to apply to any of the internship programs",
            listed=_CITIZENS_ONLY,
        ),
        min_gpa=(3.5, Stated(_SURI, "Minimum 3.5 GPA")),
    ),
    "sro-95040d5a": Review(
        "uiuc_sro",
        _SRO + "undergraduate-summer-research-internship-program-biological-and-biomedical-sciences",
        _READ_AGAIN, ("2027-02-01",), (_UCONN_HEALTH,),
        international=International(
            "yes",
            "U.S. citizens, permanent residents, and international students on an F-1 visa may apply. F-1 "
            "students enrolled at a U.S. college need CPT authorization from it.",
            _UCONN_HEALTH,
            "Only U.S. citizens, permanent residents, and international students on F-1 student visas are "
            "eligible to apply.",
            "International students holding an F-1 student visa and currently enrolled as undergraduates at a "
            "U.S. college or university must obtain Curricular Practical Training (CPT) authorization from "
            "their institution.",
            listed=_CITIZENS_ONLY,
        ),
    ),
    # The page names citizens and F-1 students, and does not mention permanent residents.
    "sro-ad27144a": Review(
        "uiuc_sro", _SRO + "ut-southwestern-summer-undergraduate-research-fellowship-surf", _READ_AGAIN,
        ("2027-02-01",), (_UTSW,),
        international=International(
            "yes", "Applicants must be U.S. citizens or hold an F-1 visa.", _UTSW,
            "Applicants must also be U.S. citizens or possess an F1 visa.", listed=_CITIZENS_ONLY,
        ),
    ),
    # The directory lists this program twice and gives a different citizenship field each time.
    "sro-03a3a507": Review(
        "uiuc_sro", _SRO + "cardiosurf-virginia-tech", _NEW_YEAR, ("2027-02-14",), (_CARDIOSURF + ".html",),
        international=International(
            "yes",
            "U.S. citizens, permanent residents, and U.S. visa holders authorized to work full-time (40 hours a "
            "week) may apply.",
            _CARDIOSURF + "/application.html",
            "Must be a United States citizen, United States permanent resident, or United States visa holder "
            "with authorization to work full-time at 40 hours per week",
            listed=_NO_REQUIREMENT,
        ),
        min_gpa=(3.0, Stated(_CARDIOSURF + "/application.html", "Must possess a cumulative GPA of at least 3.0")),
    ),
    # A rising junior applies as a sophomore.
    "sro-8afbafc6": Review(
        "uiuc_sro", _SRO + "stanford-engineering-summer-undergraduate-research-fellowship-surf", _NEW_YEAR,
        ("2027-02-01",),
        ("https://engineering.stanford.edu/students-academics/equity-and-inclusion-initiatives/"
         "prospective-graduate-programs/summer",),
        class_years=(("sophomore", "junior"), Stated(
            "https://engineering.stanford.edu/SURF",
            "Be a rising junior or non-graduating senior who has completed sophomore year of undergraduate study")),
    ),
    "sro-d1d96bb4": Review(
        "uiuc_sro", _SRO + "research-intensive-summer-experience-rise-rutgers", _NEW_YEAR, ("2027-02-15",),
        ("https://www.rise.rutgers.edu",),
        min_gpa=(3.0, Stated(_RISE, "For sophomores, juniors, or non-graduating seniors; GPA \u2265 3.0.")),
        class_years=(("sophomore", "junior", "senior"), Stated(
            _RISE, "For sophomores, juniors, or non-graduating seniors; GPA \u2265 3.0.")),
    ),
    "sro-f218f6ee": Review(
        "uiuc_sro", _SRO + "amgen-scholars-program-science-and-biotechnology", _NEW_YEAR, ("2027-02-01",),
        (_UCLA_AMGEN,),
        class_years=(("sophomore", "junior", "senior"), Stated(
            _UCLA_AMGEN,
            "Sophomores (with 4 quarters or 3 semesters of college experience), Juniors and non-graduating Seniors "
            "(who are returning in the fall to continue their undergraduate experience).")),
    ),
    # The quote keeps the page's own "college of university".
    "sro-dd9ba875": Review(
        "uiuc_sro", _SRO + "georgia-tech-summer-undergraduate-research-engineering-sure", _NEW_YEAR,
        ("2027-02-15",), (_GT_SURE,),
        class_years=(("sophomore", "junior"), Stated(
            _GT_SURE,
            "Rising juniors and rising seniors from any U.S. based college of university (who will not have "
            "graduated by May 2027)")),
    ),
    "sro-823b57f5": Review(
        "uiuc_sro", _SRO + "colorado-state-university-molecular-bioscience-reu", _NEW_YEAR, ("2027-02-01",),
        (_COLORADO,),
        topics=(
            ("biochemistry", "molecular biology", "protein structure", "gene expression", "molecular neurobiology",
             "cancer biology", "plant biology", "embryonic development", "diabetes", "cytoskeleton", "virology"),
            Stated(_COLORADO,
                   "research projects in biochemistry and molecular biology for ten weeks each summer. This program "
                   "allows students to participate in active research in a wide range of areas, including protein "
                   "structure and function, transcriptional mechanisms, molecular neurobiology, regulation of gene "
                   "expression in a chromatin context, cancer biology, plant biology, embryonic development, "
                   "diabetes, cytoskeleton dynamics, and virology."),
        ),
    ),
    # The program page refused to be read. These are the words of the directory's own description.
    "sro-856440de": Review(
        "uiuc_sro", _SRO + "university-buffalo-biological-sciences-reu", _NEW_YEAR, ("2027-02-15",),
        ("https://arts-sciences.buffalo.edu/biological-sciences/undergraduate/experiential-learning/"
         "summer-research.html",),
        topics=(
            ("biology", "genomics", "evolution", "gene expression", "neuronal physiology"),
            Stated(_SRO + "university-buffalo-biological-sciences-reu",
                   "The program takes place in the Department of Biological Sciences at the University at Buffalo. "
                   "It is an 8-week summer program in which students work alongside a faculty mentor on a research "
                   "project from one of four research themes: Genome structure, evolution and expression. Neuronal "
                   "physiology in health and disease."),
        ),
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
    elif deadline and deadline == review.expected_deadline and record.get("deadline_is_estimate") is True:
        pass  # likewise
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
    if review.class_years and isinstance(eligibility, dict):
        eligibility["preferred_year"] = list(review.class_years[0])
        if isinstance(metadata.get("inferred_fields"), dict):
            metadata["inferred_fields"].pop("eligibility.preferred_year", None)
    if review.topics:
        record["keywords"] = list(dict.fromkeys([*(record.get("keywords") or []), *review.topics[0]]))
    if review.duration:
        record["duration"] = review.duration[0]
    if review.expected_deadline:
        if record.get("deadline") != review.expected_deadline:
            metadata["superseded_directory_deadline"] = {
                "date": record["deadline"], "anticipated": record.get("deadline_is_estimate") is True,
                "source_url": record["url"],
            }
        record.update(deadline=review.expected_deadline, deadline_is_estimate=True, is_rolling=False)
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
        stated = Stated(answer.page, answer.quote)
        if field == "work_authorization_notes" and answer.notes_quote:
            stated = Stated(answer.notes_page or answer.page, answer.notes_quote)
        stated = stated if carried else None
    elif field == "min_gpa" and review.min_gpa and eligibility.get("min_gpa") == review.min_gpa[0]:
        stated = review.min_gpa[1]
    elif (field == "class_year" and review.class_years
            and eligibility.get("preferred_year") == list(review.class_years[0])):
        stated = review.class_years[1]
    elif field == "research_areas" and review.topics and set(review.topics[0]) <= set(record.get("keywords") or []):
        stated = review.topics[1]
    elif field == "duration" and review.duration and record.get("duration") == review.duration[0]:
        stated = review.duration[1]
    elif field == "application_window" and review.deadline_note:
        metadata = record.get("metadata")
        if isinstance(metadata, dict) and metadata.get("deadline_note") == review.deadline_note[0]:
            stated = review.deadline_note[1]
    if stated is None:
        return None
    return {"text": stated.quote, "source_url": stated.page, "observed_at": review.checked_on.isoformat()}
