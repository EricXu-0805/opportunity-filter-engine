"""Directory rows whose terms were read on the program's own pages on 2026-12-29.

Each row is built by the directory collector from the field values the
directory showed that day, so the corrections are tested where a refresh
produces the row and not on a stored copy. Two more rows had pages that
refused every read: they keep the directory's own values. Five rows differ
from their program page in the date alone.
"""

import copy
import json
from datetime import UTC, date, datetime

import pytest

from backend.data_loader import _sanitize_opportunity
from backend.lib.email_target_conditions import build_target_conditions
from backend.lib.opportunity_detail import build_detail_fields
from backend.lib.public_projection import project_public_opportunity_payload
from src import evidence
from src.collectors.base import RawOpportunity
from src.collectors.uiuc_sro import merge_into_processed, raw_to_normalized
from src.evidence import is_actionable_target, target_truth
from src.matcher import ranker
from src.normalizers import host_program_terms, reviewed_program_terms
from src.normalizers.deactivate_stale_faculty import DUPLICATE_REASON
from src.parsers.llm_tagger import apply_updates, needs_tagging, rule_based_tag
from src.program_windows import apply_program_window, reviewed_program_cutoff, reviewed_window

SRO = "https://researchops.web.illinois.edu/opportunity/"
RISS, TAMUSA, UCSD, MSRP, SRP, EQUITECH = (
    "sro-4aedf110", "sro-ba9f844f", "sro-a1fe1780", "sro-2d9de5f4", "sro-21b46758", "sro-5ff7bc35")
MSRP_MANUAL = "ext-mit-msrp"
REUSE, MASS_MEDIA, HCII, CCAS, WAKE, ENTRY_POINT, DREU, SURGE, SRAII = (
    "sro-26a1762d", "sro-4ed95428", "sro-96965113", "sro-7b7d80d3", "sro-aa125d06", "sro-fe57ca6e",
    "sro-cfebd508", "sro-f4c60360", "sro-4588fefd")
SURI, UCONN_HEALTH, UTSW = "sro-60b27da7", "sro-95040d5a", "sro-ad27144a"
READ_AGAIN = (SURI, UCONN_HEALTH, UTSW)   # read on 2026-12-30
CARDIOSURF = "sro-03a3a507"
# Listed for a program its school's own row no longer names: only the class years or the topics were read for them.
STANFORD_SURF, RISE, UCLA_AMGEN, GT_SURE, COLORADO, BUFFALO = (
    "sro-8afbafc6", "sro-d1d96bb4", "sro-f218f6ee", "sro-dd9ba875", "sro-823b57f5", "sro-856440de")
YEARS_OR_TOPICS = (STANFORD_SURF, RISE, UCLA_AMGEN, GT_SURE, COLORADO, BUFFALO)
READ_ON = {**dict.fromkeys(READ_AGAIN, date(2026, 12, 30)),
           **dict.fromkeys((CARDIOSURF, *YEARS_OR_TOPICS), date(2027, 1, 1))}
# Their program pages refused every read on 2026-12-29, so no review covers them.
JHU_SIP, MICHIGAN_CANCER = "sro-5f5d94ab", "sro-8f3e8a46"
CITIZENS_ONLY = "US Citizen, National, or Permanent Resident required"
NO_REQUIREMENT = "No Citizenship Requirements"
REUSE_PAGE = "https://www.cmu.edu/scs/s3d/reuse/index.html"
HCII_PAGE = "https://hcii.cmu.edu/summer-research-program"
CCAS_PAGE = "https://ccas.nd.edu/outreach/surf-program/"
WAKE_PAGE = ("https://school.wakehealth.edu/departments/biomedical-engineering/center-for-injury-biomechanics/"
             "summer-research-opportunities")
MASS_MEDIA_PAGE = "https://www.aaas.org/programs/mass-media-fellowship"
ENTRY_POINT_PAGE = "https://www.aaas.org/programs/entry-point"
DREU_PAGE = "https://cra.org/cra-wp/dreu/"
SURGE_PAGE = "https://genetics.tamu.edu/summer-undergraduate-research-program/"
SRAII_PAGE = "https://reu.ant.isi.edu/index.html"
SURI_PAGE = "https://www.houstonmethodist.org/academic-institute/education/research/summer-internship-program/suri/"
UCONN_HEALTH_PAGE = "https://health.uconn.edu/graduate-school/academics/programs/summer/"
UTSW_PAGE = "https://gsbs.utsouthwestern.edu/research-opportunities/surf/"
CARDIOSURF_PAGE = "https://fbri.vtc.vt.edu/education/undergraduate-research/cardiosurf"
STANFORD_SURF_PAGE = "https://engineering.stanford.edu/SURF"
RISE_PAGE = "https://aresty.rutgers.edu/programs-funding/the-research-intensive-summer-experience"
UCLA_AMGEN_PAGE = "https://sciences.ugresearch.ucla.edu/programs-and-scholarships/amgen-scholars/"
GT_SURE_PAGE = "https://sure.gatech.edu/about-sure"
COLORADO_PAGE = "https://www.bmb.colostate.edu/reu-program-description/"
# slug, title, link to opportunity, deadline, anticipated deadline?, citizenship requirement, timing, duration
DIRECTORY = {
    RISS: ("carnegie-mellon-robotics-institute-summer-scholars-riss",
           "Carnegie Mellon Robotics Institute Summer Scholars (RISS)", "https://riss.ri.cmu.edu/apply/",
           "1/20/27", "No", CITIZENS_ONLY, "Summer", "11 weeks"),
    TAMUSA: ("inspire-tamusa-ecology-restoration-reu", "INSPIRE @ TAMUSA - Ecology Restoration REU",
             "https://www.tamusa.edu/student-research/reu-inspire/index.html",
             "1/8/27", "No", NO_REQUIREMENT, "Summer", "14 weeks"),
    UCSD: ("uc-san-diego-healths-summer-internship-program", "UC San Diego Health's Summer Internship Program",
           "https://dbmi.ucsd.edu/education/internships/index.html",
           "2/7/28", "Yes", NO_REQUIREMENT, "Spring", "7 weeks"),
    MSRP: ("mit-summer-research-program-msrp", "The MIT Summer Research Program (MSRP)",
           "https://oge.mit.edu/msrp/msrp-overview/", "1/19/27", "No", CITIZENS_ONLY, "Summer", "10 weeks"),
    SRP: ("illinois-computer-science-summer-research-program-srp",
          "Illinois Computer Science Summer Research Program (SRP)",
          "https://cs.illinois.edu/research/undergraduate-research/srp",
          "Rolling", "No", NO_REQUIREMENT, "Spring", "10 weeks"),
    EQUITECH: ("equitech-scholars-program", "Equitech Scholars Program",
               "https://www.equitechfutures.com/programs/esp", "4/1/27", "Yes", NO_REQUIREMENT, "Summer", "8 weeks"),
    REUSE: ("research-experiences-undergraduates-software-engineering-reuse",
            "Research Experiences for Undergraduates in Software Engineering (REUSE)", REUSE_PAGE,
            "1/28/27", "No", CITIZENS_ONLY, "Summer", "10 weeks"),
    MASS_MEDIA: ("mass-media-science-engineering-fellowship-through-aaas",
                 "Mass Media Science & Engineering Fellowship through AAAS", MASS_MEDIA_PAGE,
                 "1/4/27", "No", CITIZENS_ONLY, "Summer", "10 weeks"),
    HCII: ("human-computer-interaction-institute-hcii-summer-undergraduate-research-program",
           "Human-Computer Interaction Institute (HCII) Summer Undergraduate Research Program", HCII_PAGE,
           "1/20/27", "No", NO_REQUIREMENT, "Summer", "10 weeks"),
    CCAS: ("center-computer-assisted-synthesis-c-cas-summer-undergraduate-research-fellowship-surf",
           "Center for Computer Assisted Synthesis (C-CAS) Summer Undergraduate Research Fellowship (SURF)",
           CCAS_PAGE, "1/29/27", "No", NO_REQUIREMENT, "Summer", "10 weeks"),
    WAKE: ("biomedical-engineering-and-informatics-summer-research-internship-program-bme-reu",
           "Biomedical Engineering and Informatics Summer Research Internship Program (BME-REU)", WAKE_PAGE,
           "1/29/27", "No", NO_REQUIREMENT, "Summer", "10 weeks"),
    ENTRY_POINT: ("entry-point-program-students-disabilities", "Entry Point! Program for Students with Disabilities",
                  ENTRY_POINT_PAGE, "2/12/27", "No", NO_REQUIREMENT, "Summer", "10 weeks"),
    DREU: ("distributed-research-experiences-undergraduates-dreu",
           "Distributed Research Experiences for Undergraduates (DREU)", DREU_PAGE,
           "3/1/27", "No", NO_REQUIREMENT, "Summer", "10 weeks"),
    SURGE: ("summer-undergraduate-research-genetics-and-genomics-surge-texas-am-university",
            "Summer Undergraduate Research in Genetics and Genomics (SURGe) at Texas A&M University", SURGE_PAGE,
            "2/5/27", "No", NO_REQUIREMENT, "Summer", "10 weeks"),
    SRAII: ("safe-and-reliable-ai-and-internet-sraii-reu", "Safe and Reliable AI and the Internet (SRAII) REU",
            SRAII_PAGE, "1/18/27", "No", CITIZENS_ONLY, "Summer", "10 weeks"),
    SURI: ("houston-methodist-summer-undergraduate-research-internship-suri",
           "Houston Methodist Summer Undergraduate Research Internship (SURI)", SURI_PAGE,
           "1/29/27", "No", CITIZENS_ONLY, "Summer", "10 weeks"),
    UCONN_HEALTH: ("undergraduate-summer-research-internship-program-biological-and-biomedical-sciences",
                   "Undergraduate Summer Research Internship Program in Biological and Biomedical Sciences",
                   UCONN_HEALTH_PAGE, "2/1/27", "No", CITIZENS_ONLY, "Summer", "10 weeks"),
    UTSW: ("ut-southwestern-summer-undergraduate-research-fellowship-surf",
           "UT Southwestern Summer Undergraduate Research Fellowship (SURF)", UTSW_PAGE,
           "2/1/27", "No", CITIZENS_ONLY, "Summer", "10 weeks"),
    CARDIOSURF: ("cardiosurf-virginia-tech", "CardioSURF at Virginia tech", CARDIOSURF_PAGE + ".html",
                 "2/14/27", "No", NO_REQUIREMENT, "Summer", "10 weeks"),
    STANFORD_SURF: ("stanford-engineering-summer-undergraduate-research-fellowship-surf",
                    "Stanford Engineering Summer Undergraduate Research Fellowship (SURF)",
                    "https://engineering.stanford.edu/students-academics/equity-and-inclusion-initiatives/"
                    "prospective-graduate-programs/summer", "2/1/27", "No", NO_REQUIREMENT, "Summer", "8 weeks"),
    RISE: ("research-intensive-summer-experience-rise-rutgers",
           "Research Intensive Summer Experience (RISE) at Rutgers", "https://www.rise.rutgers.edu",
           "2/15/27", "No", CITIZENS_ONLY, "Summer", "10 weeks"),
    UCLA_AMGEN: ("amgen-scholars-program-science-and-biotechnology",
                 "Amgen Scholars Program in Science and Biotechnology", UCLA_AMGEN_PAGE,
                 "2/1/27", "No", CITIZENS_ONLY, "Summer", "10 weeks"),
    GT_SURE: ("georgia-tech-summer-undergraduate-research-engineering-sure",
              "Georgia Tech Summer Undergraduate Research in Engineering (SURE)", GT_SURE_PAGE,
              "2/15/27", "No", CITIZENS_ONLY, "Summer", "10 weeks"),
    COLORADO: ("colorado-state-university-molecular-bioscience-reu",
               "Colorado State University Molecular Bioscience REU", COLORADO_PAGE,
               "2/1/27", "No", CITIZENS_ONLY, "Summer", "10 weeks"),
    BUFFALO: ("university-buffalo-biological-sciences-reu", "University of Buffalo Biological Sciences REU",
              "https://arts-sciences.buffalo.edu/biological-sciences/undergraduate/experiential-learning/"
              "summer-research.html", "2/15/27", "No", CITIZENS_ONLY, "Summer", "8 weeks"),
}
# The directory's broad areas of those rows.
AREAS = {
    STANFORD_SURF: "Natural Sciences, Science & Technology",
    RISE: "Natural Sciences, Science & Technology, Social Sciences & Behavior",
    UCLA_AMGEN: "Medicine & Health, Natural Sciences, Science & Technology",
    GT_SURE: "Science & Technology",
    COLORADO: "Medicine & Health, Science & Technology, Social Sciences & Behavior",
    BUFFALO: "Natural Sciences, Science & Technology",
}
UNREAD = {
    JHU_SIP: ("johns-hopkins-summer-internship-program-sip", "Johns Hopkins Summer Internship Program (SIP)",
              "https://www.hopkinsmedicine.org/som/pathway/sip.html", "2/1/27", "No", NO_REQUIREMENT,
              "Summer", "10 weeks"),
    MICHIGAN_CANCER: (
        "cancer-research-summer-internship-program", "Cancer Research Summer Internship Program",
        "https://medschool.umich.edu/interdisciplinary-programs/cancer-biology-graduate-program/"
        "cancer-research-summer-internship-program", "1/25/27", "No", NO_REQUIREMENT, "Summer", "10 weeks"),
}
# The directory's own description, where it names citizens beside "No Citizenship Requirements".
DESCRIPTION = {
    HCII: "You are currently an undergraduate student at an institution of higher education in the United States "
          "(or you are a U.S. Citizen, U.S. National, or U.S. Permanent Resident and currently enrolled as an "
          "undergraduate student at an institution of higher education outside the United States).",
    CCAS: "In order to be eligible for this program, students must either be a current US citizen/permanent "
          "resident, or must be studying at a US-based institution.",
    WAKE: "Open to U.S. citizens, nationals, permanent residents, or international students with a valid J-1 or "
          "F-1 visa currently studying in the U.S.",
    ENTRY_POINT: "Must be living in the United States and legally authorized to work in the United States.",
    DREU: "International students are welcome to apply; however, because most program funding is restricted to "
          "U.S. citizens and permanent residents, participation for non-U.S. students will be limited.",
    SURGE: "Due to funding requirements, U.S. citizens and permanent residents receive preference.",
    JHU_SIP: "Some SIP divisions require applicants to be a US citizen or permanent resident; visit program "
             "website for more information.",
    MICHIGAN_CANCER: "Applicants must be U.S. citizens, permanent residents, or currently enrolled as a full-time "
                     "undergraduate student within the U.S. and have, or be able to obtain, a visa that allows "
                     "you to work in the U.S. and/or a valid EAD card",
}
TAGGED = (HCII, CCAS, WAKE, ENTRY_POINT, DREU, SURGE, JHU_SIP, MICHIGAN_CANCER)
WITHDRAWN = {UCSD: ("program_not_offered", "2028-02-07"), EQUITECH: ("program_replaced", "2027-04-01")}
RISS_CLOSES = "Applications close at 3:00 p.m. on January 20, 2027. The program page gives no time zone."
SRAII_EXPECTED = "The program page expects applications to be due Monday, January 25, 2027."


@pytest.fixture(autouse=True)
def _on_the_day_after_the_pages_were_read(monkeypatch):
    # The earliest deadline still ahead is 2027-01-04; the rows are described while they are open.
    monkeypatch.setattr(evidence, "_today", lambda: date(2026, 12, 30))

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 30, tzinfo=UTC).astimezone(tz)

    # A row with a closing hour is closed by the instant, which the day above does not set.
    monkeypatch.setattr(evidence, "datetime", Clock)


def _directory_row(oid: str, deep: bool = True, cell: bool = True, **changed) -> dict:
    """The row the collector builds from the directory's detail page, or from its list alone.

    `cell=False` is a list row whose deadline cell is empty.
    """
    slug, title, link, deadline, anticipated, citizenship, timing, length = (DIRECTORY | UNREAD)[oid]
    if deep:
        extra = {"deep_scraped": True, "program_url": link, "deadline_raw": deadline,
                 "deadline_anticipated": anticipated, "citizenship": citizenship, "timing": timing,
                 "duration": length, **changed}
    else:
        extra = {"timing": timing,
                 "deadline_raw": ("Anticipated " if anticipated == "Yes" else "") + deadline if cell else ""}
    extra.setdefault("research_area", AREAS.get(oid, ""))
    return raw_to_normalized(RawOpportunity(
        "uiuc_sro", "https://researchops.web.illinois.edu/?page=1", title,
        DESCRIPTION.get(oid, "Students work with faculty mentors over the summer."), SRO + slug, extra_fields=extra))


def _as_the_tagger_left_it(row: dict) -> dict:
    """The restriction a refresh used to write over the unknown the collector stores for these rows."""
    assert _terms(row)[:2] == ("unknown", None) and row["eligibility"]["work_auth_notes"] == NO_REQUIREMENT
    row["eligibility"].update(international_friendly="no", citizenship_required=True)
    row["metadata"].setdefault("inferred_fields", {}).update({
        "eligibility.international_friendly": "rule:llm_tagger", "eligibility.citizenship_required": "rule:llm_tagger"})
    return row


def _manual_msrp() -> dict:
    return {
        "id": MSRP_MANUAL, "source": "manual", "source_type": "manual", "source_url": "https://oge.mit.edu/msrp/",
        "url": "https://oge.mit.edu/msrp/", "title": "MIT Summer Research Program (MSRP)", "organization": "MIT",
        "opportunity_type": "summer_program", "deadline": None, "is_rolling": True, "duration": "9 weeks",
        "eligibility": {"citizenship_required": False, "international_friendly": "yes",
                        "work_auth_notes": "F-1/J-1 visa holders at US institutions eligible"},
        "application": {"application_url": "https://oge.mit.edu/msrp/"},
        "metadata": {"is_active": True, "manually_reviewed": True, "last_verified": "2026-03-24T05:50:23.427592"},
    }


def _stored_before_the_review(monkeypatch) -> list[dict]:
    """The reviewed rows as a store written before the reviews hold them."""
    with monkeypatch.context() as patch:
        patch.setattr(reviewed_program_terms, "REVIEWS", {})
        rows = [_directory_row(oid) for oid in DIRECTORY]
    assert rows[0]["eligibility"]["work_auth_notes"] == CITIZENS_ONLY
    for row in rows:
        if row["id"] in TAGGED:
            _as_the_tagger_left_it(row)
    return [*rows, _manual_msrp()]


def _international_student():
    return ranker._filter_context({"home_school": "uiuc", "international_student": True, "preferences": {}})


def _terms(row: dict) -> tuple:
    eligibility = row["eligibility"]
    return (eligibility["international_friendly"], eligibility["citizenship_required"], row["deadline"],
            row["metadata"]["is_active"])


AFTER = {
    RISS: ("yes", False, "2027-01-20", True),
    TAMUSA: ("no", True, "2027-01-08", True),
    UCSD: ("yes", False, None, False),
    MSRP: ("yes", False, "2027-01-19", True),
    SRP: ("unknown", None, None, True),
    EQUITECH: ("yes", False, None, False),
    REUSE: ("yes", False, "2027-01-28", True),
    MASS_MEDIA: ("yes", False, "2027-01-04", True),
    HCII: ("yes", False, "2027-01-20", True),
    CCAS: ("yes", False, "2027-01-29", True),
    WAKE: ("yes", False, "2027-01-29", True),
    ENTRY_POINT: ("yes", False, "2027-02-12", True),
    DREU: ("no", True, "2027-03-01", True),
    SURGE: ("no", True, "2027-02-05", True),
    SRAII: ("no", True, "2027-01-25", True),
    SURI: ("yes", False, "2027-01-29", True),
    UCONN_HEALTH: ("yes", False, "2027-02-01", True),
    UTSW: ("yes", False, "2027-02-01", True),
    CARDIOSURF: ("yes", False, "2027-02-14", True),
    STANFORD_SURF: ("yes", False, "2027-02-01", True),
    RISE: ("no", True, "2027-02-15", True),
    UCLA_AMGEN: ("no", True, "2027-02-01", True),
    GT_SURE: ("no", True, "2027-02-15", True),
    COLORADO: ("no", True, "2027-02-01", True),
    BUFFALO: ("no", True, "2027-02-15", True),
}
ANSWERED = tuple(oid for oid in DIRECTORY if oid not in (*WITHDRAWN, SRAII, *YEARS_OR_TOPICS))
CLASS_YEARS = {
    STANFORD_SURF: ["sophomore", "junior"],
    RISE: ["sophomore", "junior", "senior"],
    UCLA_AMGEN: ["sophomore", "junior", "senior"],
    GT_SURE: ["sophomore", "junior"],
}
TOPICS = {
    COLORADO: ["biochemistry", "molecular biology", "protein structure", "gene expression", "molecular neurobiology",
               "cancer biology", "plant biology", "embryonic development", "diabetes", "cytoskeleton", "virology"],
    BUFFALO: ["biology", "genomics", "evolution", "gene expression", "neuronal physiology"],
}


@pytest.mark.parametrize("oid", DIRECTORY)
def test_a_deep_read_of_the_directory_yields_the_reviewed_terms(oid):
    assert _terms(_directory_row(oid)) == AFTER[oid]


def test_the_reviewed_international_answers_carry_the_conditions_the_pages_state():
    riss, tamusa, msrp, srp = (_directory_row(oid) for oid in (RISS, TAMUSA, MSRP, SRP))
    assert "CPT eligible" in riss["eligibility"]["work_auth_notes"]
    assert "Pre-completion OPT is not accepted" in riss["eligibility"]["work_auth_notes"]
    assert tamusa["eligibility"]["work_auth_notes"] == "U.S. citizen or permanent resident"
    assert "CPT or OPT approval by May 15, 2027" in msrp["eligibility"]["work_auth_notes"]
    assert msrp["eligibility"]["min_gpa"] == 3.5
    assert srp["eligibility"]["work_auth_notes"] == ""
    for row, directory in ((riss, CITIZENS_ONLY), (tamusa, NO_REQUIREMENT), (msrp, CITIZENS_ONLY),
                           (srp, NO_REQUIREMENT)):
        assert row["metadata"]["superseded_work_auth_notes"] == {
            "value": directory, "source_url": row["url"], "basis": "directory"}


def test_the_riss_row_says_the_hour_its_applications_close():
    riss = _directory_row(RISS)
    assert riss["deadline"] == "2027-01-20" and riss["metadata"]["deadline_note"] == RISS_CLOSES
    timing = build_detail_fields(project_public_opportunity_payload(copy.deepcopy(riss), riss), riss)["fields"][
        "timing"]
    assert timing["explicit"]["application_window"] == RISS_CLOSES
    assert "rolling" not in timing["explicit"] and "rolling" not in timing["inferred"]


def test_the_illinois_summer_program_is_a_summer_program_with_no_stated_deadline():
    srp = _directory_row(SRP)
    assert srp["duration"] == "Summer (June 1 to July 30, 2027)"
    assert srp["deadline"] is None and srp["is_rolling"] is True
    assert "deadline_note" not in srp["metadata"]
    assert is_actionable_target(srp)
    assert ranker.hard_exclusion(srp, _international_student()) is None


def test_an_international_student_is_offered_the_programs_that_take_them_and_not_the_one_that_does_not():
    student = _international_student()
    for oid in ANSWERED:
        expected = "citizenship_restricted" if AFTER[oid][0] == "no" else None
        assert ranker.hard_exclusion(_directory_row(oid), student) == expected, oid
    assert [oid for oid in ANSWERED if AFTER[oid][0] == "no"] == [TAMUSA, DREU, SURGE]


@pytest.mark.parametrize("oid", WITHDRAWN)
def test_a_program_that_is_not_running_is_withdrawn_without_the_directorys_anticipated_date(oid):
    reason, anticipated = WITHDRAWN[oid]
    row = _directory_row(oid)
    assert row["deadline"] is None and row["deadline_is_estimate"] is False and row["is_rolling"] is False
    assert "deadline_note" not in row["metadata"]
    assert row["metadata"]["deactivation_reason"] == reason
    assert row["metadata"]["deactivated_at"] == "2026-12-29"
    assert row["metadata"]["superseded_directory_deadline"] == {
        "date": anticipated, "anticipated": True, "source_url": row["url"]}
    assert not is_actionable_target(row)
    assert ranker.hard_exclusion(row, _international_student()) == "inactive"


def test_one_msrp_row_is_offered_and_it_carries_the_stated_deadline(monkeypatch):
    stored = {row["id"]: row for row in _stored_before_the_review(monkeypatch)}
    directory, manual = (_sanitize_opportunity(stored[oid]) for oid in (MSRP, MSRP_MANUAL))
    assert [row["id"] for row in (directory, manual) if is_actionable_target(row)] == [MSRP]
    assert _terms(directory) == ("yes", False, "2027-01-19", True)
    assert manual["metadata"]["duplicate_of"] == MSRP
    assert manual["metadata"]["deactivation_reason"] == DUPLICATE_REASON
    assert manual["metadata"]["deactivated_at"] == "2026-12-29"
    assert manual["deadline"] is None and manual["is_rolling"] is False


def test_a_store_written_before_the_review_loads_with_the_reviewed_terms(monkeypatch):
    stored = _stored_before_the_review(monkeypatch)
    assert _terms(stored[0]) == ("no", True, "2027-01-20", True)
    assert stored[2]["deadline"] == "2028-02-07" and stored[2]["metadata"]["is_active"] is True
    assert {row["id"]: _terms(row)[:2] for row in stored if row["id"] in TAGGED} == dict.fromkeys(
        TAGGED[:6], ("no", True))
    student = _international_student()
    hidden = [row["id"] for row in stored if ranker.hard_exclusion(row, student) == "citizenship_restricted"]
    assert hidden == [RISS, MSRP, REUSE, MASS_MEDIA, HCII, CCAS, WAKE, ENTRY_POINT, DREU, SURGE, SRAII, *READ_AGAIN,
                      RISE, UCLA_AMGEN, GT_SURE, COLORADO, BUFFALO]
    loaded = [_sanitize_opportunity(copy.deepcopy(row)) for row in stored]
    assert {row["id"]: _terms(row) for row in loaded[:-1]} == AFTER
    assert [_sanitize_opportunity(copy.deepcopy(row)) for row in loaded] == loaded
    for row in loaded[:-1]:
        stamps = row["metadata"].get("inferred_fields") or {}
        assert not {"eligibility.international_friendly", "eligibility.citizenship_required"} & set(stamps)


def test_deep_and_list_only_refreshes_keep_the_reviewed_terms(tmp_path, monkeypatch):
    store = tmp_path / "opportunities.json"
    store.write_text(json.dumps(_stored_before_the_review(monkeypatch)), encoding="utf-8")

    def merged(rows):
        merge_into_processed(rows, str(store))
        return {row["id"]: row for row in json.loads(store.read_text(encoding="utf-8"))}

    for deep, cell in ((True, True), (False, True), (False, False)):
        after = merged([_directory_row(oid, deep=deep, cell=cell) for oid in DIRECTORY])
        assert {oid: _terms(after[oid]) for oid in DIRECTORY} == AFTER, (deep, cell)
        assert after[RISS]["metadata"]["deadline_note"] == RISS_CLOSES
        assert after[SRP]["duration"] == "Summer (June 1 to July 30, 2027)"
        assert "deadline_note" not in after[SRP]["metadata"]
        assert after[MSRP]["eligibility"]["min_gpa"] == 3.5
        for oid in ANSWERED:
            assert after[oid]["metadata"]["superseded_work_auth_notes"] == {
                "value": DIRECTORY[oid][5], "source_url": after[oid]["url"], "basis": "directory"}, (oid, deep, cell)
            stamps = after[oid]["metadata"].get("inferred_fields") or {}
            assert "eligibility.international_friendly" not in stamps, (oid, deep, cell)
        assert after[SRAII]["deadline_is_estimate"] is True and after[SRAII]["is_rolling"] is False
        assert after[SRAII]["metadata"]["deadline_note"] == SRAII_EXPECTED
        for oid, (reason, _) in WITHDRAWN.items():
            assert after[oid]["metadata"]["deactivation_reason"] == reason
            assert after[oid]["metadata"]["deactivated_at"] == "2026-12-29"
            assert "deadline_note" not in after[oid]["metadata"]
        assert {oid: after[oid]["eligibility"]["preferred_year"] for oid in CLASS_YEARS} == CLASS_YEARS
        assert {oid: after[oid]["keywords"] for oid in TOPICS} == {
            oid: [*AREAS[oid].split(", "), *topics] for oid, topics in TOPICS.items()}
    # The directory collector does not write the hand-entered row.
    assert after[MSRP_MANUAL] == _manual_msrp()


@pytest.mark.parametrize("oid", [RISS, MSRP])
@pytest.mark.parametrize("cell", [True, False])
def test_a_list_only_refresh_does_not_bring_the_replaced_directory_wording_back_as_evidence(
        oid, cell, tmp_path, monkeypatch):
    store = tmp_path / "opportunities.json"
    stored = _directory_row(oid)
    # The directory page as the last deep read retained it for the email evidence list.
    stored["metadata"]["contact_instruction_sources"] = [{
        "source_url": stored["url"], "record_source_url": stored["url"],
        "checked_at": "2026-12-20T12:00:00+00:00",
        "sections": [{"heading": "Deadline", "text": DIRECTORY[oid][3]},
                     {"heading": "Citizenship Requirement", "text": CITIZENS_ONLY}],
    }]
    store.write_text(json.dumps([stored]), encoding="utf-8")

    def evidence_quotes(row):
        conditions = build_target_conditions(_sanitize_opportunity(copy.deepcopy(row)),
                                             now=datetime(2026, 12, 30, 12, tzinfo=UTC))["conditions"]
        return [source["quote"] for condition in conditions for source in condition["sources"]]

    assert evidence_quotes(stored) == [DIRECTORY[oid][3]]
    for _ in range(2):
        merge_into_processed([_directory_row(oid, deep=False, cell=cell)], str(store))
        [row] = json.loads(store.read_text(encoding="utf-8"))
        assert row["eligibility"]["international_friendly"] == "yes"
        assert evidence_quotes(row) == [DIRECTORY[oid][3]]


@pytest.mark.parametrize(("oid", "changed", "directory_terms"), [
    (RISS, {"deadline_raw": "1/19/28"}, ("no", True, "2028-01-19", True)),
    (RISS, {"program_url": "https://example.edu/another-program"}, ("no", True, "2027-01-20", True)),
    (TAMUSA, {"deadline_raw": "1/7/28"}, ("yes", False, "2028-01-07", True)),
    (UCSD, {"deadline_anticipated": "No"}, ("yes", False, "2028-02-07", True)),
    (UCSD, {"deadline_raw": "2/9/28"}, ("yes", False, "2028-02-09", True)),
    (EQUITECH, {"program_url": "https://www.equitechfutures.com/programs/efi"}, ("yes", False, "2027-04-01", True)),
    (SRP, {"deadline_raw": "2/1/27"}, ("yes", False, "2027-02-01", True)),
    # The directory no longer gives the date the withdrawal was read against.
    (UCSD, {"deadline_raw": "Rolling"}, ("yes", False, None, True)),
    (EQUITECH, {"deadline_raw": ""}, ("yes", False, None, True)),
    (REUSE, {"deadline_raw": "1/27/28"}, ("no", True, "2028-01-27", True)),
    (MASS_MEDIA, {"program_url": "https://www.aaas.org/programs/another-fellowship"},
     ("no", True, "2027-01-04", True)),
    # The directory's field and its description dispute these, which the collector stores as unknown.
    (HCII, {"deadline_raw": "1/19/28"}, ("unknown", None, "2028-01-19", True)),
    (CCAS, {"program_url": "https://ccas.nd.edu/outreach/another-program/"}, ("unknown", None, "2027-01-29", True)),
    (WAKE, {"deadline_raw": "1/28/28"}, ("unknown", None, "2028-01-28", True)),
    (ENTRY_POINT, {"deadline_raw": "2/11/28"}, ("unknown", None, "2028-02-11", True)),
    (DREU, {"deadline_raw": "3/1/28"}, ("unknown", None, "2028-03-01", True)),
    (SURGE, {"program_url": "https://genetics.tamu.edu/another-program/"}, ("unknown", None, "2027-02-05", True)),
    (SRAII, {"deadline_raw": "1/17/28"}, ("no", True, "2028-01-17", True)),
    (SRAII, {"program_url": "https://reu.ant.isi.edu/another/index.html"}, ("no", True, "2027-01-18", True)),
    # The directory gives the expected day as a date of its own.
    (SRAII, {"deadline_raw": "1/25/27"}, ("no", True, "2027-01-25", True)),
    (SURI, {"deadline_raw": "1/28/28"}, ("no", True, "2028-01-28", True)),
    (UCONN_HEALTH, {"program_url": "https://health.uconn.edu/another-program/"}, ("no", True, "2027-02-01", True)),
    (UTSW, {"deadline_raw": "2/1/28"}, ("no", True, "2028-02-01", True)),
    (CARDIOSURF, {"deadline_raw": "2/13/28"}, ("yes", False, "2028-02-13", True)),
    (STANFORD_SURF, {"deadline_raw": "2/1/28"}, ("yes", False, "2028-02-01", True)),
    (RISE, {"program_url": "https://www.rise.rutgers.edu/another"}, ("no", True, "2027-02-15", True)),
    (UCLA_AMGEN, {"deadline_raw": "2/1/28"}, ("no", True, "2028-02-01", True)),
    (GT_SURE, {"deadline_raw": "2/15/28"}, ("no", True, "2028-02-15", True)),
    (COLORADO, {"deadline_raw": "2/1/28"}, ("no", True, "2028-02-01", True)),
    (BUFFALO, {"deadline_raw": "2/15/28"}, ("no", True, "2028-02-15", True)),
])
def test_a_later_cohort_or_a_changed_listing_keeps_the_directorys_own_values(oid, changed, directory_terms):
    row = _directory_row(oid, **changed)
    assert _terms(row) == directory_terms
    assert reviewed_program_terms.reviewed(row) is None
    assert "superseded_work_auth_notes" not in row["metadata"]
    assert "superseded_directory_deadline" not in row["metadata"]
    assert row["metadata"].get("deadline_note") not in (RISS_CLOSES, SRAII_EXPECTED)
    assert row["eligibility"]["preferred_year"] == ["freshman", "sophomore", "junior", "senior"]
    assert row["keywords"] == [area for area in AREAS.get(oid, "").split(", ") if area]
    for field in ("international_students", "citizenship", "work_authorization_notes", "min_gpa", "duration",
                  "application_window", "class_year", "research_areas"):
        assert host_program_terms.quote(row, field) is None


@pytest.mark.parametrize("oid", WITHDRAWN)
def test_a_withdrawn_program_is_listed_again_once_the_directory_drops_its_date(oid, tmp_path, monkeypatch):
    store = tmp_path / "opportunities.json"
    store.write_text(json.dumps(_stored_before_the_review(monkeypatch)), encoding="utf-8")

    def merged(row):
        merge_into_processed([row], str(store))
        return next(row for row in json.loads(store.read_text(encoding="utf-8")) if row["id"] == oid)

    withdrawn = merged(_directory_row(oid))
    assert withdrawn["metadata"]["is_active"] is False and withdrawn["is_rolling"] is False
    # An empty list cell proves nothing about the date; a detail page that says Rolling does.
    assert merged(_directory_row(oid, deep=False, cell=False))["metadata"]["is_active"] is False
    relisted = merged(_directory_row(oid, deadline_raw="Rolling"))
    assert relisted["metadata"]["is_active"] is True and "deactivation_reason" not in relisted["metadata"]
    assert relisted["deadline"] is None and relisted["is_rolling"] is True
    assert merged(_directory_row(oid, deep=False, cell=False))["metadata"]["is_active"] is True


def test_the_rule_tagger_does_not_answer_what_the_program_page_leaves_unstated():
    srp = _directory_row(SRP)
    if needs_tagging(srp):
        apply_updates(srp, rule_based_tag(srp))
    assert _terms(srp) == AFTER[SRP]
    stamps = srp["metadata"].get("inferred_fields") or {}
    assert "eligibility.international_friendly" not in stamps
    assert "eligibility.citizenship_required" not in stamps


def _refresh_tags(row: dict) -> dict:
    """The tagging step of a refresh, as `refresh_all` runs it on every row."""
    if needs_tagging(row):
        apply_updates(row, rule_based_tag(row))
    return row


@pytest.mark.parametrize("oid", UNREAD)
def test_a_refresh_leaves_unknown_what_the_directory_field_and_its_description_dispute(oid):
    row = _refresh_tags(_directory_row(oid))
    assert _terms(row)[:2] == ("unknown", None)
    assert row["eligibility"]["work_auth_notes"] == NO_REQUIREMENT
    stamps = row["metadata"].get("inferred_fields") or {}
    assert not {"eligibility.international_friendly", "eligibility.citizenship_required"} & set(stamps)
    assert ranker.hard_exclusion(row, _international_student()) is None
    # A model's answer is refused as well.
    assert not apply_updates(row, {"international_friendly": "no", "citizenship_required": True},
                             method="llm:llm_tagger")
    assert _terms(row)[:2] == ("unknown", None)


@pytest.mark.parametrize("oid", [HCII, CCAS, WAKE, ENTRY_POINT, DREU, SURGE])
def test_a_refresh_leaves_a_disputed_row_unknown_once_its_review_no_longer_covers_it(oid):
    row = _refresh_tags(_directory_row(oid, deadline_raw="1/15/28"))
    assert reviewed_program_terms.reviewed(row) is None
    assert _terms(row) == ("unknown", None, "2028-01-15", True)
    assert ranker.hard_exclusion(row, _international_student()) is None


def test_a_refresh_still_reads_a_restriction_where_no_directory_field_denies_it():
    words = DESCRIPTION[MICHIGAN_CANCER]
    posting = {"source": "manual", "source_type": "summer_program", "opportunity_type": "summer_program",
               "title": "Cancer Research Summer Internship Program", "description_raw": words, "paid": "unknown",
               "eligibility": {"international_friendly": "unknown", "work_auth_notes": NO_REQUIREMENT,
                               "skills_required": [], "skills_preferred": [], "preferred_year": []},
               "metadata": {}}
    assert _terms({**_refresh_tags(posting), "deadline": None, "metadata": {"is_active": True}})[:2] == ("no", True)
    # The directory's list page shows no citizenship field, and the collector scans the description itself.
    listed = _directory_row(MICHIGAN_CANCER, deep=False)
    assert _terms(listed)[:2] == ("no", True) and listed["eligibility"]["work_auth_notes"] == ""
    assert listed["metadata"]["inferred_fields"]["eligibility.international_friendly"] == "rule:sro_citizenship_keywords"


@pytest.mark.parametrize("oid", UNREAD)
def test_a_stored_restriction_the_tagger_wrote_over_the_directory_field_loads_as_unknown(oid, tmp_path):
    stored = _as_the_tagger_left_it(_directory_row(oid))
    student = _international_student()
    assert ranker.hard_exclusion(stored, student) == "citizenship_restricted"
    loaded = _sanitize_opportunity(copy.deepcopy(stored))
    assert _terms(loaded) == ("unknown", None, stored["deadline"], True)
    assert loaded["eligibility"]["work_auth_notes"] == NO_REQUIREMENT
    assert "inferred_fields" not in loaded["metadata"] or not loaded["metadata"]["inferred_fields"]
    assert "superseded_work_auth_notes" not in loaded["metadata"]
    assert ranker.hard_exclusion(loaded, student) is None
    assert _sanitize_opportunity(copy.deepcopy(loaded)) == loaded
    # The card shows neither answer; the directory's wording stays on the detail page as the directory's.
    card = project_public_opportunity_payload(copy.deepcopy(loaded), loaded)
    assert card["eligibility"]["international_friendly"] == "unknown"
    assert "international_attribution" not in card and "citizenship_attribution" not in card
    eligibility = build_detail_fields(card, loaded)["fields"]["eligibility"]
    assert {"international_students", "citizenship"} <= set(eligibility["unknown"])
    assert eligibility["explicit"]["work_authorization_notes"] == NO_REQUIREMENT
    # A refresh that reads the list alone carries the stored answer onto the fresh row.
    store = tmp_path / "opportunities.json"
    for deep, cell in ((False, True), (False, False), (True, True)):
        store.write_text(json.dumps([stored]), encoding="utf-8")
        merge_into_processed([_directory_row(oid, deep=deep, cell=cell)], str(store))
        [merged] = json.loads(store.read_text(encoding="utf-8"))
        assert _terms(_refresh_tags(merged)) == ("unknown", None, stored["deadline"], True), (deep, cell)


def test_a_restriction_the_directory_field_states_or_another_reading_produced_is_left_alone():
    restricted = _directory_row(JHU_SIP, citizenship=CITIZENS_ONLY)
    assert _terms(_sanitize_opportunity(copy.deepcopy(restricted)))[:2] == ("no", True)
    welcomed = _directory_row(JHU_SIP)
    welcomed["eligibility"].update(international_friendly="yes")
    welcomed["metadata"]["inferred_fields"] = {"eligibility.international_friendly": "llm:llm_tagger"}
    assert _sanitize_opportunity(copy.deepcopy(welcomed))["eligibility"]["international_friendly"] == "yes"
    award = {**_as_the_tagger_left_it(_directory_row(JHU_SIP)), "source": "nsf_reu"}
    assert _terms(_sanitize_opportunity(copy.deepcopy(award)))[:2] == ("no", True)


def test_every_review_names_the_program_page_its_words_and_the_day():
    assert set(reviewed_program_terms.REVIEWS) == {*DIRECTORY, MSRP_MANUAL}
    for oid, review in reviewed_program_terms.REVIEWS.items():
        assert review.checked_on == READ_ON.get(oid, date(2026, 12, 29)), oid
        stated = [fact[1] for fact in (review.duration, review.min_gpa, review.deadline_note, review.class_years)
                  if fact]
        if review.topics:
            # Buffalo's program page refuses to be read: its topics are in the directory's own description.
            assert (review.topics[1].page == review.url) == (oid == BUFFALO), oid
            if oid != BUFFALO:
                stated.append(review.topics[1])
        if review.withdrawn:
            stated.append(review.withdrawn.stated)
        pages = [fact.page for fact in stated] + ([review.international.page] if review.international else [])
        assert pages or oid == BUFFALO, oid
        assert all(page.startswith("https://") and "researchops.web.illinois.edu" not in page for page in pages), oid
        assert all(fact.quote.strip() for fact in stated), oid
        # An answer other than "unknown" is one the page gives in words.
        if review.international and review.international.answer != "unknown":
            assert review.international.quote, oid
        # The wording a correction replaced is the directory's citizenship field, word for word.
        if review.international:
            assert review.international.listed == DIRECTORY[oid][5], oid


@pytest.mark.parametrize(("oid", "field", "page", "words"), [
    (RISS, "international_students", "https://riss.ri.cmu.edu/faq/", "International undergraduate students"),
    (RISS, "work_authorization_notes", "https://riss.ri.cmu.edu/faq/", "Pre-completion OPT is NOT an option."),
    (RISS, "application_window", "https://riss.ri.cmu.edu/apply/", "through January 20 at 3:00 p.m."),
    (TAMUSA, "international_students", "https://www.tamusa.edu/student-research/reu-inspire/application.html",
     "A US Citizen of permanent resident"),
    (TAMUSA, "citizenship", "https://www.tamusa.edu/student-research/reu-inspire/application.html",
     "A US Citizen of permanent resident"),
    (MSRP, "international_students", "https://oge.mit.edu/msrp/application/", "international student"),
    (MSRP, "work_authorization_notes", "https://oge.mit.edu/msrp/application/", "CPT or OPT approval by May 15, 2027"),
    (MSRP, "min_gpa", "https://oge.mit.edu/msrp/application/", "minimum 3.5"),
    (SRP, "duration", "https://siebelschool.illinois.edu/research/undergraduate-research/srp",
     "June 1 to July 30, 2027"),
    (REUSE, "international_students", REUSE_PAGE, "you will need to apply for CPT or OPT at your home institution"),
    (REUSE, "work_authorization_notes", REUSE_PAGE, "an institution of higher education in the United States"),
    (MASS_MEDIA, "international_students", MASS_MEDIA_PAGE,
     "open to international students who are already studying in the United States"),
    (MASS_MEDIA, "work_authorization_notes", MASS_MEDIA_PAGE,
     "visas that allow them to receive payment for work during the summer"),
    (HCII, "international_students", HCII_PAGE, "you will need to apply for CPT or OPT at your home institution"),
    (HCII, "work_authorization_notes", HCII_PAGE + "/application", "priority is given to US citizens and residents"),
    (CCAS, "international_students", CCAS_PAGE, "studetns must either be a current US citizen/permanent resident"),
    (WAKE, "international_students", WAKE_PAGE, "under a J-1 or F-1 visa"),
    (WAKE, "work_authorization_notes", WAKE_PAGE, "Limited spots are available for international students"),
    (ENTRY_POINT, "international_students", ENTRY_POINT_PAGE + "/apply",
     "legally authorized to work in the United States"),
    (DREU, "international_students", DREU_PAGE, "U.S. citizens, permanent residents, and nationals."),
    (DREU, "citizenship", DREU_PAGE, "U.S. citizens, permanent residents, and nationals."),
    (SURGE, "citizenship", SURGE_PAGE, "Applicants must be U.S. citizens, U.S. nationals, or permanent residents"),
    (SRAII, "application_window", SRAII_PAGE, "Applications due: expected Monday, January 25, 2027"),
    (SURI, "min_gpa", SURI_PAGE, "Minimum 3.5 GPA"),
    (SURI, "international_students", SURI_PAGE, "already hold a legal visa status (F-1, J-1, EADs)"),
    (UCONN_HEALTH, "international_students", UCONN_HEALTH_PAGE, "international students on F-1 student visas"),
    (UCONN_HEALTH, "work_authorization_notes", UCONN_HEALTH_PAGE, "Curricular Practical Training (CPT)"),
    (UTSW, "international_students", UTSW_PAGE, "U.S. citizens or possess an F1 visa"),
    (CARDIOSURF, "international_students", CARDIOSURF_PAGE + "/application.html", "United States visa holder"),
    (CARDIOSURF, "min_gpa", CARDIOSURF_PAGE + "/application.html", "GPA of at least 3.0"),
    (STANFORD_SURF, "class_year", STANFORD_SURF_PAGE, "rising junior or non-graduating senior"),
    (RISE, "class_year", RISE_PAGE, "sophomores, juniors, or non-graduating seniors"),
    (RISE, "min_gpa", RISE_PAGE, "GPA ≥ 3.0"),
    (UCLA_AMGEN, "class_year", UCLA_AMGEN_PAGE, "Juniors and non-graduating Seniors"),
    (GT_SURE, "class_year", GT_SURE_PAGE, "Rising juniors and rising seniors"),
    (COLORADO, "research_areas", COLORADO_PAGE, "molecular neurobiology"),
    (BUFFALO, "research_areas", SRO + "university-buffalo-biological-sciences-reu", "Genome structure, evolution"),
])
def test_a_corrected_fact_is_shown_with_the_program_page_that_states_it(oid, field, page, words):
    row = _directory_row(oid)
    quote = host_program_terms.quote(row, field)
    read_on = READ_ON.get(oid, date(2026, 12, 29)).isoformat()
    assert quote["source_url"] == page and quote["observed_at"] == read_on and words in quote["text"]
    public = project_public_opportunity_payload(copy.deepcopy(row), row)
    facets = build_detail_fields(public, row)["fields"]
    assert any(cited == quote for facet in facets.values() for cited in facet["quotes"].values())


@pytest.mark.parametrize("oid", CLASS_YEARS)
def test_a_freshman_is_not_told_that_a_program_for_later_years_takes_freshmen(oid, monkeypatch):
    """The directory has no class-year field, so its collector stores all four years."""
    profile = {"home_school": "uiuc", "year": "freshman", "major": "Chemistry", "college": "",
               "research_interests_text": "chemistry", "desired_fields": ["chemistry"], "hard_skills": [],
               "coursework": [], "experience_level": "beginner", "seeking_type": ["summer_program", "research"]}

    def told(row):
        [result] = ranker.rank_all(profile, [_sanitize_opportunity(copy.deepcopy(row))])
        return [reason for reason in result.reasons_fit if "freshm" in reason.lower()]

    row = _directory_row(oid)
    assert row["eligibility"]["preferred_year"] == CLASS_YEARS[oid] and not told(row)
    with monkeypatch.context() as patch:
        patch.setattr(reviewed_program_terms, "REVIEWS", {})
        assert told(_directory_row(oid))
    # A stored year list the tagger guessed from the description is replaced, its stamp with it.
    guessed = _directory_row(oid)
    guessed["eligibility"]["preferred_year"] = ["freshman"]
    guessed["metadata"]["inferred_fields"] = {"eligibility.preferred_year": "rule:llm_tagger"}
    loaded = _sanitize_opportunity(guessed)
    assert loaded["eligibility"]["preferred_year"] == CLASS_YEARS[oid]
    assert "eligibility.preferred_year" not in (loaded["metadata"].get("inferred_fields") or {})


def test_the_topics_a_program_page_names_join_the_directorys_broad_areas_once():
    for oid, topics in TOPICS.items():
        row = _directory_row(oid)
        assert row["keywords"] == [*AREAS[oid].split(", "), *topics]
        assert _sanitize_opportunity(copy.deepcopy(row))["keywords"] == row["keywords"]
        # Without them the row no longer shows what the page's words stand behind.
        assert host_program_terms.quote({**row, "keywords": AREAS[oid].split(", ")}, "research_areas") is None


def test_the_page_that_names_no_nationality_gives_no_international_citation():
    srp = _directory_row(SRP)
    for field in ("international_students", "citizenship", "work_authorization_notes"):
        assert host_program_terms.quote(srp, field) is None
    eligibility = build_detail_fields(project_public_opportunity_payload(copy.deepcopy(srp), srp), srp)["fields"][
        "eligibility"]
    assert not {"international_students", "citizenship", "work_authorization_notes"} & {
        *eligibility["explicit"], *eligibility["inferred"]}


def test_the_reviewed_answer_is_not_labelled_as_our_inference_on_a_card():
    for oid in ANSWERED:
        if oid == SRP:
            continue
        row = _directory_row(oid)
        card = project_public_opportunity_payload(copy.deepcopy(row), row)
        assert card["eligibility"]["international_friendly"] == AFTER[oid][0]
        assert card.get("international_attribution") != "inferred", oid
        assert card.get("citizenship_attribution") != "inferred", oid


def test_the_newly_reviewed_answers_carry_the_conditions_the_pages_state():
    notes = {oid: _directory_row(oid)["eligibility"]["work_auth_notes"] for oid in ANSWERED}
    for oid in (REUSE, HCII):
        assert "enrolled at a U.S. institution" in notes[oid] and "CPT or OPT" in notes[oid]
    assert "Priority is given to U.S. citizens and residents" in notes[HCII] and "Priority" not in notes[REUSE]
    assert "visa allows them to be paid for work during the summer" in notes[MASS_MEDIA]
    assert "already studying in the United States" in notes[MASS_MEDIA]
    assert "or be studying at a U.S.-based institution" in notes[CCAS]
    assert "J-1 or F-1 visa" in notes[WAKE] and "Places for international students are limited" in notes[WAKE]
    assert notes[ENTRY_POINT] == (
        "Applicants must be living in the United States and legally authorized to work in the United States.")
    assert notes[DREU] == "U.S. citizen, permanent resident or national"
    assert notes[SURGE] == "U.S. citizen, U.S. national or permanent resident"
    assert "foreign nationals who already hold a legal visa status (F-1, J-1, EAD)" in notes[SURI]
    assert "F-1 students enrolled at a U.S. college need CPT authorization" in notes[UCONN_HEALTH]
    assert notes[UTSW] == "Applicants must be U.S. citizens or hold an F-1 visa."
    assert "U.S. visa holders authorized to work full-time" in notes[CARDIOSURF]
    # The six the tagger had restricted no longer contradict the directory field they were stored beside.
    for oid in TAGGED[:6]:
        assert notes[oid] != NO_REQUIREMENT, oid


def test_the_sraii_row_carries_the_day_its_page_expects_as_an_estimate(monkeypatch):
    row = _directory_row(SRAII)
    assert (row["deadline"], row["deadline_is_estimate"], row["is_rolling"]) == ("2027-01-25", True, False)
    assert row["metadata"]["deadline_note"] == SRAII_EXPECTED
    assert row["metadata"]["superseded_directory_deadline"] == {
        "date": "2027-01-18", "anticipated": False, "source_url": row["url"]}
    timing = build_detail_fields(project_public_opportunity_payload(copy.deepcopy(row), row), row)["fields"]["timing"]
    assert timing["inferred"]["deadline"] == {"value": "2027-01-25", "basis": "estimate"}
    assert timing["explicit"]["application_window"] == SRAII_EXPECTED
    assert timing["quotes"]["application_window"] == {
        "text": "Applications due: expected Monday, January 25, 2027", "source_url": SRAII_PAGE,
        "observed_at": "2026-12-29"}
    assert "rolling" not in timing["explicit"] and "rolling" not in timing["inferred"]
    # The directory's own date would have closed the row two days after 2027-01-18.
    monkeypatch.setattr(evidence, "_today", lambda: date(2027, 1, 21))
    with monkeypatch.context() as patch:
        patch.setattr(reviewed_program_terms, "REVIEWS", {})
        assert target_truth(_directory_row(SRAII)).reason_code == "listing_closed"
    assert is_actionable_target(row)
    # The directory comes to mark the same day as anticipated: the page's words still describe it.
    anticipated = _directory_row(SRAII, deadline_raw="1/25/27", deadline_anticipated="Yes")
    assert anticipated["metadata"]["deadline_note"] == SRAII_EXPECTED
    assert "superseded_directory_deadline" not in anticipated["metadata"]
    # The directory states that day as its own date: the row is no longer an estimate.
    stated = _directory_row(SRAII, deadline_raw="1/25/27")
    assert (stated["deadline"], stated["deadline_is_estimate"]) == ("2027-01-25", False)
    assert "deadline_note" not in stated["metadata"]


WAVE, PRITZKER, STOWERS, QSURE, BRI_SURE = (
    "sro-2dc0f649", "sro-77a8cb9c", "sro-02cfe029", "sro-e8d10e51", "sro-207838fe")
# slug, title, organization, link, the directory's date, anticipated, the page's date, the page, its words
DATED = {
    WAVE: ("caltech-wave-fellows-program", "Caltech WAVE Fellows Program", "Caltech",
           "https://sfp.caltech.edu/undergraduate-research/programs/wavefellows", "1/9/27", "No", "2027-01-08",
           "https://sfp.caltech.edu/undergraduate-research/programs/wavefellows/application_information",
           "Applications are due on or before January 8."),
    PRITZKER: ("pritzker-school-molecular-engineering-reu", "Pritzker School of Molecular Engineering REU",
               "University of Chicago",
               "https://pme.uchicago.edu/educational-outreach/research-experiences-undergraduates",
               "1/15/27", "No", "2027-02-15",
               "https://pme.uchicago.edu/academics/stem-education-community-outreach/"
               "summer-research-experiences-programs/research",
               "complete the online application by February 15, 2027"),
    STOWERS: ("stowers-summer-scholars-program", "Stowers Summer Scholars Program", "Stowers Graduate School",
              "https://www.stowers.org/gradschool/summer-scholars", "1/17/27", "No", "2027-01-16",
              "https://www.stowers.org/gradschool/summer-scholars",
              "The final deadline for all completed applications is 11:59 pm (Eastern Time) on January 16, 2027."),
    QSURE: ("quantitative-sciences-undergraduate-research-experience-qsure",
            "Quantitative Sciences Undergraduate Research Experience (QSURE)",
            "Memorial Sloan Kettering Cancer Center",
            "https://www.mskcc.org/departments/epidemiology-biostatistics/educational-opportunities/"
            "quantitative-sciences-summer-undergraduate-research-experience-qsure"
            "?trk=feed-detail_main-feed-card-text", "1/18/27", "No", "2027-01-19",
            "https://www.mskcc.org/departments/epidemiology-biostatistics/educational-opportunities/"
            "quantitative-sciences-summer-undergraduate-research-experience-qsure",
            "Applications will close at 8:00 a.m. (Eastern time) on Tuesday, January 19th."),
    BRI_SURE: ("brain-research-institute-summer-undergraduate-research-experience-bri-sure",
               "Brain Research Institute Summer Undergraduate Research Experience (BRI-SURE)",
               "University of California, Los Angeles",
               "https://bri.ucla.edu/outreach/undergraduate-summer-research-programs/bri-sure/",
               "12/4/27", "Yes", "2026-12-04",
               "https://bri.ucla.edu/outreach/undergraduate-summer-research-programs/bri-sure/",
               "Applications are due by December 04, 2026, at 11:59 PM PST."),
}


def _iso(written: str) -> str:
    month, day, year = written.split("/")
    return f"20{year}-{int(month):02d}-{int(day):02d}"


def _dated_row(oid: str, deep: bool = True, cell: bool = True, **changed) -> dict:
    """As `_directory_row`, for a row whose page differs in the date. The list shows no sponsor or link."""
    slug, title, organization, link, deadline, anticipated = DATED[oid][:6]
    organization = changed.pop("organization", organization)
    deadline, anticipated = changed.pop("deadline_raw", deadline), changed.pop("deadline_anticipated", anticipated)
    if deep:
        extra = {"deep_scraped": True, "program_url": link, "deadline_raw": deadline,
                 "deadline_anticipated": anticipated, "citizenship": NO_REQUIREMENT, "timing": "Summer",
                 "duration": "10 weeks", **changed}
    else:
        organization = ""
        extra = {"timing": "Summer",
                 "deadline_raw": ("Anticipated " if anticipated == "Yes" else "") + deadline if cell else ""}
    return raw_to_normalized(RawOpportunity(
        "uiuc_sro", "https://researchops.web.illinois.edu/?page=2", title,
        "Students work with faculty mentors over the summer.", SRO + slug, organization=organization,
        extra_fields=extra))


def _stored_with_the_directorys_date(oid: str, monkeypatch) -> dict:
    from src import program_windows

    with monkeypatch.context() as patch:
        patch.setattr(program_windows, "_AGGREGATOR_WINDOWS", {})
        row = _dated_row(oid)
    assert (row["deadline"], row["deadline_is_estimate"]) == (_iso(DATED[oid][4]), DATED[oid][5] == "Yes")
    return row


@pytest.mark.parametrize("oid", DATED)
def test_a_directory_row_carries_the_date_its_program_page_states(oid):
    directory_date, anticipated, page_date, page, words = DATED[oid][4:]
    row = _dated_row(oid)
    assert (row["deadline"], row["deadline_is_estimate"], row["is_rolling"]) == (page_date, False, False)
    assert row["metadata"]["superseded_directory_deadline"] == {
        "date": _iso(directory_date), "anticipated": anticipated == "Yes", "source_url": row["url"]}
    assert "deadline_note" not in row["metadata"]
    assert row["application"]["application_url"] == DATED[oid][3]
    timing = build_detail_fields(project_public_opportunity_payload(copy.deepcopy(row), row), row)["fields"]["timing"]
    assert timing["explicit"]["deadline"] == page_date and "deadline" not in timing["inferred"]
    assert timing["quotes"]["deadline"] == {"text": words, "source_url": page, "observed_at": "2026-12-29"}
    again = copy.deepcopy(row)
    apply_program_window(again)
    assert again == row


@pytest.mark.parametrize("oid", DATED)
def test_a_stored_directory_date_gives_way_to_the_pages_when_loaded_and_on_any_refresh(oid, tmp_path, monkeypatch):
    directory_date, anticipated, page_date = DATED[oid][4:7]
    stored = _stored_with_the_directorys_date(oid, monkeypatch)
    marker = {"date": _iso(directory_date), "anticipated": anticipated == "Yes", "source_url": stored["url"]}
    loaded = _sanitize_opportunity(copy.deepcopy(stored))
    assert (loaded["deadline"], loaded["deadline_is_estimate"], loaded["is_rolling"]) == (page_date, False, False)
    assert loaded["metadata"]["superseded_directory_deadline"] == marker
    assert _terms(loaded)[:2] == _terms(stored)[:2] and loaded["application"] == stored["application"]
    assert _sanitize_opportunity(copy.deepcopy(loaded)) == loaded
    store = tmp_path / "opportunities.json"
    for before in (stored, loaded):
        for deep, cell in ((True, True), (False, True), (False, False)):
            store.write_text(json.dumps([before]), encoding="utf-8")
            merge_into_processed([_dated_row(oid, deep=deep, cell=cell)], str(store))
            [merged] = json.loads(store.read_text(encoding="utf-8"))
            assert (merged["deadline"], merged["deadline_is_estimate"], merged["is_rolling"]) == (
                page_date, False, False), (deep, cell)
            assert merged["metadata"]["superseded_directory_deadline"] == marker, (deep, cell)
            assert "deadline_note" not in merged["metadata"], (deep, cell)
            assert merged["organization"] == DATED[oid][2], (deep, cell)


@pytest.mark.parametrize("oid", DATED)
def test_a_later_cohort_another_link_or_another_sponsor_keeps_the_directorys_date(oid, tmp_path):
    directory_date, anticipated, page_date = DATED[oid][4:7]
    month, day, year = directory_date.split("/")
    later = f"{month}/{day}/{int(year) + 1}"
    for changed, deadline in (
        ({"deadline_raw": later}, _iso(later)),
        ({"program_url": "https://www.example.edu/another-program"}, _iso(directory_date)),
        ({"organization": "Another sponsor"}, _iso(directory_date)),
    ):
        row = _dated_row(oid, **changed)
        assert reviewed_window(row) is None and reviewed_program_cutoff(row) is None, changed
        assert (row["deadline"], row["deadline_is_estimate"]) == (deadline, anticipated == "Yes"), changed
        assert "superseded_directory_deadline" not in row["metadata"], changed
        quotes = build_detail_fields(copy.deepcopy(row), row)["fields"]["timing"]["quotes"]
        assert "deadline" not in quotes, changed
    # The list alone shows the later cohort's date over the stored correction.
    store = tmp_path / "opportunities.json"
    store.write_text(json.dumps([_dated_row(oid)]), encoding="utf-8")
    merge_into_processed([_dated_row(oid, deep=False, deadline_raw=later)], str(store))
    [merged] = json.loads(store.read_text(encoding="utf-8"))
    assert reviewed_window(merged) is None
    assert (merged["deadline"], merged["deadline_is_estimate"]) == (_iso(later), anticipated == "Yes")
    assert "superseded_directory_deadline" not in merged["metadata"]


def test_a_directory_date_covered_only_as_anticipated_is_kept_once_the_directory_states_it():
    stated = _dated_row(BRI_SURE, deadline_anticipated="No")
    assert reviewed_window(stated) is None
    assert (stated["deadline"], stated["deadline_is_estimate"]) == ("2027-12-04", False)
    # The directory comes to give the page's own date: nothing is superseded.
    agreed = _dated_row(WAVE, deadline_raw="1/8/27")
    assert agreed["deadline"] == "2027-01-08" and "superseded_directory_deadline" not in agreed["metadata"]


def test_the_page_dates_decide_when_each_row_stops_being_offered(monkeypatch):
    rows = {oid: _dated_row(oid) for oid in DATED}
    stored = {oid: _stored_with_the_directorys_date(oid, monkeypatch) for oid in DATED}
    # The 2027 summer's applications were due on 2026-12-04; the directory anticipates 2027-12-04.
    assert is_actionable_target(stored[BRI_SURE])
    closed = target_truth(rows[BRI_SURE])
    assert (closed.actionable, closed.reason_code, closed.evidence_value) == (False, "listing_closed", "2026-12-04")
    assert all(is_actionable_target(rows[oid]) for oid in (WAVE, PRITZKER, STOWERS, QSURE))
    # A date without an hour closes once it has ended everywhere, two UTC days later.
    monkeypatch.setattr(evidence, "_today", lambda: date(2027, 1, 10))
    assert is_actionable_target(stored[WAVE]) and not is_actionable_target(rows[WAVE])
    monkeypatch.setattr(evidence, "_today", lambda: date(2027, 1, 18))
    assert is_actionable_target(stored[STOWERS]) and not is_actionable_target(rows[STOWERS])
    assert not is_actionable_target(stored[PRITZKER]) and is_actionable_target(rows[PRITZKER])
    monkeypatch.setattr(evidence, "_today", lambda: date(2027, 2, 16))
    assert is_actionable_target(rows[PRITZKER])
    monkeypatch.setattr(evidence, "_today", lambda: date(2027, 2, 17))
    assert not is_actionable_target(rows[PRITZKER])


def test_qsure_closes_at_the_hour_its_page_states(monkeypatch):
    row = _dated_row(QSURE)
    cutoff = datetime(2027, 1, 19, 13, 0, tzinfo=UTC)
    assert reviewed_program_cutoff(row) == cutoff
    assert reviewed_program_cutoff(row).isoformat() == "2027-01-19T08:00:00-05:00"
    moment = cutoff.replace(hour=12, minute=59, second=59)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz)

    monkeypatch.setattr(evidence, "datetime", Clock)
    # The directory's 2027-01-18 would have been offered through 2027-01-19, anywhere on Earth.
    monkeypatch.setattr(evidence, "_today", lambda: moment.date())
    assert target_truth(row).actionable and is_actionable_target(_stored_with_the_directorys_date(QSURE, monkeypatch))
    moment = cutoff
    truth = target_truth(row)
    assert (truth.actionable, truth.reason_code) == (False, "listing_closed")
    assert datetime.fromisoformat(truth.expires_at) == cutoff
    assert is_actionable_target(_stored_with_the_directorys_date(QSURE, monkeypatch))
    # Stowers gives an hour on its closing day too. It is offered by the date, which ends later.
    assert reviewed_program_cutoff(_dated_row(STOWERS)) is None
