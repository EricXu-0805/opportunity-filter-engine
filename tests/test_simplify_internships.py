"""Deterministic guards for the simplify_internships collector. No network: the
listings.json fetch is mocked, so these exercise the active+visible filter, the
sponsorship -> work-authorization mapping, location/remote handling, epoch date
conversion and the opportunity-schema invariants the data-quality suite enforces.
"""

from __future__ import annotations

import json

import pytest

from src.collectors import simplify_internships as si
from src.collectors.simplify_internships import (
    _epoch_to_iso,
    _format_location,
    deactivate_stale,
    fetch_and_normalize,
    normalize_listing,
)

# A representative slice: an active+visible SWE role, an active+visible quant
# role requiring citizenship, an inactive row, a non-visible row, and a row
# missing required fields. Only the first two survive the filter.
FAKE_LISTINGS = [
    {
        "id": "9ca3adc3-491e-4dcb-9890-f84b262fb60f",
        "company_name": "Amazon",
        "title": "Software Development Engineer Internship",
        "url": "https://www.amazon.jobs/en/jobs/3101249",
        "locations": ["Seattle, WA", "USA"],
        "active": True,
        "is_visible": True,
        "date_posted": 1759741194,
        "sponsorship": "Offers Sponsorship",
        "terms": ["Summer 2026"],
        "category": "Software Engineering",
    },
    {
        "id": "11111111-2222-3333-4444-555555555555",
        "company_name": "Citadel",
        "title": "Quant Research Intern",
        "url": "https://citadel.com/careers/123",
        "locations": ["New York, NY"],
        "active": True,
        "is_visible": True,
        "date_posted": 1759000000,
        "sponsorship": "U.S. Citizenship is Required",
        "terms": ["Summer 2026", "N/A"],
        "category": "Quant",
    },
    {  # inactive -> filtered out
        "id": "dead0000-0000-0000-0000-000000000000",
        "company_name": "ClosedCo",
        "title": "Expired Intern",
        "url": "https://x.com",
        "locations": ["Remote"],
        "active": False,
        "is_visible": True,
        "sponsorship": "Other",
        "category": "Software",
    },
    {  # not visible -> filtered out
        "id": "hide0000-0000-0000-0000-000000000000",
        "company_name": "HiddenCo",
        "title": "Hidden Intern",
        "url": "https://y.com",
        "locations": ["Austin, TX"],
        "active": True,
        "is_visible": False,
        "sponsorship": "Other",
        "category": "Hardware",
    },
    {  # missing title -> dropped by normalize
        "id": "miss0000-0000-0000-0000-000000000000",
        "company_name": "NoTitleCo",
        "title": "",
        "url": "https://z.com",
        "locations": ["USA"],
        "active": True,
        "is_visible": True,
        "sponsorship": "Other",
        "category": "Other",
    },
]


def test_filter_keeps_only_active_and_visible(monkeypatch):
    monkeypatch.setattr(si, "fetch_listings", lambda url=si.LISTINGS_URL: FAKE_LISTINGS)
    opps = fetch_and_normalize()
    titles = {o["title"] for o in opps}

    assert titles == {
        "Software Development Engineer Internship", "Quant Research Intern",
    }
    assert all(o["opportunity_type"] == "internship" for o in opps)
    assert all(o["source"] == "simplify_internships" for o in opps)


def test_stable_id_from_listing_uuid(monkeypatch):
    monkeypatch.setattr(si, "fetch_listings", lambda url=si.LISTINGS_URL: FAKE_LISTINGS)
    opps = {o["organization"]: o for o in fetch_and_normalize()}
    assert opps["Amazon"]["id"] == "simplify-intern-9ca3adc3-491e-4dcb-9890-f84b262fb60f"


def test_escaped_employer_renders_as_text_and_preserves_listing_identity():
    raw = {**FAKE_LISTINGS[0], "company_name": "General Intuition &amp; Medal"}
    first = normalize_listing(raw)
    second = normalize_listing({**raw, "company_name": "General Intuition & Medal"})
    assert first["organization"] == first["lab_or_program"] == "General Intuition & Medal"
    assert "General Intuition & Medal" in first["description_clean"]
    assert first["id"] == second["id"]


def test_sponsorship_maps_to_work_authorization():
    offers = normalize_listing(FAKE_LISTINGS[0])["eligibility"]
    assert offers["international_friendly"] == "yes"
    assert offers["citizenship_required"] is False

    citizen = normalize_listing(FAKE_LISTINGS[1])["eligibility"]
    assert citizen["international_friendly"] == "no"
    assert citizen["citizenship_required"] is True
    assert "citizenship" in citizen["work_auth_notes"].lower()


def test_category_seeds_keywords_and_majors():
    amazon = normalize_listing(FAKE_LISTINGS[0])
    assert "software engineering" in amazon["keywords"]
    assert "Computer Science" in amazon["eligibility"]["majors"]


def test_paid_defaults_to_stipend():
    # DQ-3: curated corporate internships are virtually all paid; "stipend" is a
    # far more accurate source default than "unknown" (which floored the paid
    # upside subscore and hid the "Includes stipend" chip).
    assert normalize_listing(FAKE_LISTINGS[0])["paid"] == "stipend"


def test_na_term_is_stripped_from_duration():
    citadel = normalize_listing(FAKE_LISTINGS[1])
    assert citadel["duration"] == "Summer 2026"  # the "N/A" term is dropped


def test_remote_and_named_location_handling():
    # A bare USA marker beside a named city is on-site at the named city.
    loc, remote = _format_location(["Seattle, WA", "USA"])
    assert loc == "Seattle, WA" and remote == "unknown"
    # Bare remote markers only -> Remote.
    loc, remote = _format_location(["USA"])
    assert loc == "Remote" and remote == "remote"
    loc, remote = _format_location([])
    assert loc == "Unknown" and remote == "unknown"


def test_epoch_to_iso_roundtrip():
    assert _epoch_to_iso(1759741194) == "2025-10-06"
    assert _epoch_to_iso(0) is None
    assert _epoch_to_iso(None) is None
    assert _epoch_to_iso("not-an-int") is None


def test_normalized_record_honors_data_quality_contract(monkeypatch):
    monkeypatch.setattr(si, "fetch_listings", lambda url=si.LISTINGS_URL: FAKE_LISTINGS)
    for o in fetch_and_normalize():
        assert "description_clean" in o
        assert len(o["description_clean"]) <= 1500
        assert o["deadline"] is None and o["is_rolling"] is True
        assert o["contact_email"] is None
        assert o["metadata"]["is_active"] is True


def test_missing_required_fields_returns_none():
    assert normalize_listing({"id": "x", "title": "", "company_name": "Y"}) is None
    assert normalize_listing({"id": "", "title": "T", "company_name": "Y"}) is None


def test_company_internship_without_a_degree_requirement_has_no_claimed_class_years():
    assert normalize_listing(FAKE_LISTINGS[0])["eligibility"]["preferred_year"] == []


def _titled(title, company="Example Robotics"):
    return normalize_listing(dict(FAKE_LISTINGS[0], id="0f1e2d3c-0000-4000-8000-000000000002",
                                  company_name=company, title=title, url="https://jobs.example.com/apply/2"))


@pytest.mark.parametrize("title,years,words", [
    ("Quantitative Research Intern - PhD: Summer 2027", ["phd"], ["PhD"]),
    ("Ph.D. Intern - Design Automation", ["phd"], ["Ph.D"]),
    ("Doctoral Research Intern", ["phd"], ["Doctoral"]),
    ("Controls Researcher Intern - Trading Team PhD/Postdoc", ["phd"], ["PhD"]),
    ("Systematic Trading Intern - Master's: Summer 2027", ["masters"], ["Master's"]),
    ("Analog Design Intern Co-op - Master’s", ["masters"], ["Master’s"]),
    ("Machine Learning Engineer Intern - Masters", ["masters"], ["Masters"]),
    ("Design Verification Masters Level Intern", ["masters"], ["Masters"]),
    ("Product Management MBA Intern", ["masters"], ["MBA"]),
    ("Firmware Engineer Intern - MS - Summer 2027", ["masters"], ["MS"]),
    ("Design for Test Intern - MS", ["masters"], ["MS"]),
    ("Design Verification Engineer Intern - MS/PhD", ["masters", "phd"], ["MS", "PhD"]),
    ("PhD / Master's Resident - Nanodevice Measurement", ["phd", "masters"], ["PhD", "Master's"]),
    # A postdoc beside the degrees is no student level, and takes none away.
    ("Research Intern - MS/PhD/Postdoc", ["masters", "phd"], ["MS", "PhD"]),
    # "MS" that belongs to a longer word, a method or a name beside a degree
    # is not a second degree.
    ("Database Kernel Intern - DBMS/PhD", ["phd"], ["PhD"]),
    ("Propulsion Research Intern - PhD/MSFC", ["phd"], ["PhD"]),
    ("Proteomics Intern - LC/MS/PhD", ["phd"], ["PhD"]),
    ("Simulation Research Intern - PhD/MS&T", ["phd"], ["PhD"]),
    ("Design Engineer Intern - Graduate-Level - Summer 2027", ["graduate"], ["Graduate-Level"]),
    ("Graduate Research Assistant - Health Services", ["graduate"], ["Graduate Research Assistant"]),
    ("Data Science Graduate Student Intern", ["graduate"], ["Graduate Student"]),
    # A title that also names undergraduates keeps them in.
    ("Validation Engineer Intern Co-op - BS/MS", ["undergraduate", "masters"], ["BS", "MS"]),
    ("Research Intern - BS/MS/PhD", ["undergraduate", "masters", "phd"], ["BS", "MS", "PhD"]),
    ("Investment Engineering Intern - Undergraduate & Master's", ["undergraduate", "masters"],
     ["Undergraduate", "Master's"]),
    ("Platform Intern - Bachelor's or Master's", ["undergraduate", "masters"], ["Bachelor's", "Master's"]),
    ("Undergraduate / Graduate Security Research Intern", ["undergraduate", "graduate"],
     ["Undergraduate", "Graduate"]),
    ("PhD Intern - Undergraduate Curriculum Research", ["phd", "undergraduate"], ["PhD", "Undergraduate"]),
])
def test_a_title_naming_a_graduate_level_is_stored_as_the_class_years(title, years, words):
    row = _titled(title)
    assert row["eligibility"]["preferred_year"] == years
    # Which words of the title the list was read from.
    assert row["metadata"]["class_year_source"] == {"field": "title", "words": words}
    assert row["title"] == title and row["id"] == "simplify-intern-0f1e2d3c-0000-4000-8000-000000000002"
    assert all(word in title for word in words)


@pytest.mark.parametrize("title", [
    "Software Engineering Intern",
    # A job for people who have graduated is not one for graduate students.
    "New MBA Graduate Rotation Analyst",
    "Recent PhD Graduate - Research Scientist",
    "Research Scientist Intern (Non-PhD)",
    "AI Developer Co-op - Graduate Program",
    "Software Engineer Graduate Apprentice",
    "Graduate Quantitative Trader Intern",
    "Graduate Engineer Intern - Electronics",
    "University Graduate Intern - Cloud",
    "Post Graduate Research Assistant - Data",
    "Postgraduate Research Assistant - Photonics",
    "Postdoctoral Fellow in Machine Learning",
    "Post-Doctoral Research Intern",
    "Pre-Doctoral Research Intern",
    # "Graduate Intern" is as often a graduate scheme for people who hold a
    # degree as an internship for graduate students; the title cannot tell.
    "Technical Graduate Intern",
    "Clinical Analytics Graduate Intern",
    "Graduate Intern - Power Systems",
    "Graduate Internship Programme - Dublin",
    "Summer Graduate Internship - London",
    # A funded place, a programme or an office named after a level is not
    # the level of the people the role is for.
    "PhD Studentship: Robot Learning",
    "PhD Scholarship - Battery Materials",
    "PhD Position in Machine Learning",
    "PhD Program Coordinator Intern",
    "Ph.D. Program Coordinator Intern",
    "Doctoral Programs Office Assistant",
    "Master's Program Marketing Intern",
    "Master's Programme Ambassador Intern",
    "MBA Program Office Intern",
    "MBA Career Services Intern",
    "MBA Office Operations Intern",
    "MBA Coordinator Intern",
    "PhD Student Services Intern",
    "Masters Student Affairs Intern",
    "Graduate Student Affairs Intern",
    "Graduate Student Services Assistant",
    "Undergraduate & Graduate Admissions Intern",
    "Master's & PhD Admissions Intern",
    # An undergraduate level alone leaves the row as it was.
    "Avionics Software Intern - Undergraduate",
    "Undergrad Software Engineer Intern",
    "Analog Design Engineer Intern - Bachelors",
    "Undergraduate Research Assistant - Programming",
    "Data Science Undergraduate Student Intern",
    # "Masters" and "Master" that are not the degree.
    "Master Data Intern - Service & Support",
    "Toastmasters Intern - Communications",
    "Digital Intern - Masters Tournament Operations",
    # "MS" that is not the degree.
    "Software Intern - Jackson, MS",
    "MS Office Automation Intern",
    "LC-MS Data Analysis Intern",
    "LC/MS/MS Method Development Intern",
    "MS/MS Proteomics Software Intern",
    "MS&T Simulation Intern",
    "Pre-MBA/MS Finance Intern",
    # Other words that only look like a level.
    "UR2PhD Mentor Intern",
    "MBA Admissions Office Intern",
    "PhD Recruiting Coordinator Intern",
    "PhD Outreach Intern",
])
def test_a_title_naming_no_graduate_student_level_stores_no_class_years(title):
    row = _titled(title)
    assert row["eligibility"]["preferred_year"] == []
    assert "class_year_source" not in row["metadata"]


@pytest.mark.parametrize("title", [
    # The comma or the fourth degree keeps the reader from taking the list whole,
    # and the part it could read leaves out the undergraduates the title names.
    "Hardware Intern - BS, MS or PhD",
    "Software Intern (BS, MS, PhD)",
    "Research Intern - BS/MS/PhD/JD",
    "Analytics Intern - B.S., M.S. or Ph.D.",
    "Finance Intern (BA or MBA)",
    # The same lists with the bachelor's degree last, after a slash.
    "Research Intern - PhD/MS/BS/JD",
    "Research Intern (PhD/MS/BA)",
    "Finance Intern - MBA/BA",
])
def test_a_degree_list_the_reader_cannot_take_whole_stores_no_class_years(title):
    row = _titled(title)
    assert row["eligibility"]["preferred_year"] == []
    assert "class_year_source" not in row["metadata"]


@pytest.mark.parametrize("company,title,years", [
    ("Harbor Masters", "Harbor Masters Intern - Dock Operations", []),
    ("Masters Marine Group", "Masters Marine Group Summer Intern - Masters", ["masters"]),
    ("Example PhD Posters", "Print Operations Intern - Example PhD Posters", []),
    ("Example MBA Ventures", "Example MBA Ventures Analyst Intern", []),
])
def test_a_level_word_inside_the_company_name_is_not_read(company, title, years):
    assert _titled(title, company=company)["eligibility"]["preferred_year"] == years


def test_waymo_matches_the_application_requisition_and_holds_unverified_rows(monkeypatch, tmp_path):
    raw = dict(FAKE_LISTINGS[0], id="sample", company_name="Waymo", title="Multiple Teams",
               url="https://careers.withwaymo.com/jobs?gh_jid=8265173", terms=["Summer 2026"])
    other = dict(raw, id="different", url="https://careers.withwaymo.com/jobs?gh_jid=123")
    title = "2027 Summer Intern, PhD, Research, World Modeling Evaluation"
    requests_made = []

    class Board:
        def raise_for_status(self):
            pass

        def json(self):
            return {"jobs": [
                {"id": 8265173, "title": title, "absolute_url": raw["url"]},
                {"id": 123, "title": "Unrelated intern", "absolute_url": raw["url"]},
                {"id": 4, "title": "Malformed intern", "absolute_url": "https://[invalid"},
            ]}

    def board(url, **kwargs):
        requests_made.append(url)
        return Board()

    monkeypatch.setattr(si, "fetch_listings", lambda url: [raw, other, FAKE_LISTINGS[0]])
    monkeypatch.setattr(si.requests, "get", board)
    rows = fetch_and_normalize()
    assert requests_made == [si.WAYMO_BOARD]
    assert rows[0]["id"] == "simplify-intern-sample"
    assert rows[0]["title"] == title and rows[0]["duration"] == "Summer 2027"
    assert rows[0]["eligibility"]["preferred_year"] == ["phd"]
    assert rows[0]["metadata"]["employer_job"]["source_url"].endswith("/8265173")
    assert "Summer 2026" not in rows[0]["description_clean"]
    assert rows[1]["eligibility"]["preferred_year"] == []

    target = tmp_path / "corpus.json"
    assert si.merge_into_processed(rows, str(target)) == (2, 0)
    stored = json.loads(target.read_text())
    assert [r["id"] for r in stored] == [rows[0]["id"], rows[2]["id"]]
    def board_failed(url, **kwargs):
        raise si.requests.Timeout("test timeout")

    monkeypatch.setattr(si.requests, "get", board_failed)
    retry = fetch_and_normalize()
    assert si.merge_into_processed(retry, str(target)) == (0, 1)
    assert json.loads(target.read_text())[0] == stored[0]


def test_waymo_degree_options_and_unstated_dates():
    assert si._waymo_term_and_years("Intern, BS/MS/PhD, Software") == (
        [], ["undergraduate", "masters", "phd"],
    )
    assert si._waymo_term_and_years("2027 Summer Intern, Research, MS/PhD, Simulation") == (
        ["Summer 2027"], ["masters", "phd"],
    )
    assert si._waymo_term_and_years("Summer Intern, Software") == ([], [])


def _stale_dataset():
    return [
        {"id": "simplify-intern-aaa", "source": "simplify_internships",
         "metadata": {"is_active": True}},
        {"id": "simplify-intern-bbb", "source": "simplify_internships",
         "metadata": {"is_active": True}},
        {"id": "faculty-cs-123", "source": "uiuc_faculty",
         "metadata": {"is_active": True}},
    ]


def test_deactivate_stale_marks_delisted_inactive():
    data = _stale_dataset()
    n = deactivate_stale(data, {"simplify-intern-aaa"}, today="2026-06-03")
    assert n == 1
    by_id = {o["id"]: o for o in data}
    assert by_id["simplify-intern-aaa"]["metadata"]["is_active"] is True
    bbb = by_id["simplify-intern-bbb"]["metadata"]
    assert bbb["is_active"] is False
    assert bbb["deactivated_at"] == "2026-06-03"
    assert bbb["deactivation_reason"] == "no_longer_listed"
    assert by_id["faculty-cs-123"]["metadata"]["is_active"] is True


def test_deactivate_stale_empty_active_ids_is_noop():
    data = _stale_dataset()
    assert deactivate_stale(data, set()) == 0
    assert all(o["metadata"]["is_active"] is True for o in data)


def test_deactivate_stale_is_idempotent():
    data = _stale_dataset()
    deactivate_stale(data, {"simplify-intern-aaa"}, today="2026-06-03")
    n2 = deactivate_stale(data, {"simplify-intern-aaa"}, today="2026-07-01")
    assert n2 == 0
    bbb = {o["id"]: o for o in data}["simplify-intern-bbb"]["metadata"]
    assert bbb["deactivated_at"] == "2026-06-03"
