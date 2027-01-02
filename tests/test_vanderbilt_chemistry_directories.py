import json
from copy import deepcopy
from datetime import date

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools import vanderbilt_faculty
from src.evidence import NOT_A_PERSON_REASON

DIRECTORY = "https://as.vanderbilt.edu/chemistry/faculty/"
GROUPS = [
    ("faculty-vanderbilt-chem-b0f20085", "Primary Faculty Directory", "primary-faculty"),
    ("faculty-vanderbilt-chem-6968c3d1", "Teaching Faculty Directory", "teaching-faculty"),
]


def test_group_navigation_is_accounted_for_as_nonfaculty(monkeypatch):
    cards = [
        ("?group=primary-faculty", "Primary Faculty Directory"),
        (DIRECTORY + "?group=teaching-faculty", "Teaching Faculty Directory"),
        ("/chemistry/bio/example-professor?group=primary-faculty", "Example Professor"),
    ]
    html = '<table class="table-striped">' + "".join(
        f'<tr><td><strong><a href="{href}">{name}</a></strong></td></tr>' for href, name in cards
    ) + "</table>"
    chem = next(d["scrape"] for d in vanderbilt_faculty.SCHOOL["departments"] if d["short"] == "CHEM")
    ledger = faculty_graph._new_coverage()
    monkeypatch.setattr(faculty_graph, "_ACTIVE_COVERAGE", ledger)
    people = faculty_graph._parse_cards(
        BeautifulSoup(html, "html.parser"), chem["selectors"], DIRECTORY, link_filter=chem["link_filter"],
    )
    assert [person["name"] for person in people] == ["Example Professor"]
    assert ledger["classified_nonfaculty_rows"] == 2
    assert ledger["parsed_faculty_rows"] == 1 and ledger["unparsed_rows"] == 0


def test_a_refresh_retires_the_two_directory_links_once_and_keeps_their_ids(tmp_path, monkeypatch):
    records = []
    for record_id, label, group in GROUPS:
        url = DIRECTORY + "?group=" + group
        records.append({
            "id": record_id, "source": "vanderbilt_faculty", "school": "vanderbilt",
            "source_type": "campus_department", "opportunity_type": "research", "title": label, "pi_name": None,
            "source_url": url, "url": url, "application": {"contact_method": "website", "application_url": None},
            "metadata": {"is_active": True, "reference_only": True, "first_seen_at": "2026-07-13"},
        })
    real = {**deepcopy(records[0]), "id": "original-chemistry-id", "pi_name": "Example Professor",
            "source_type": "faculty_research", "url": DIRECTORY + "individual", "source_url": DIRECTORY + "individual",
            "metadata": {"is_active": True, "first_seen_at": "2026-07-13"}}
    records.append(real)
    path = tmp_path / "opportunities.json"
    path.write_text(json.dumps(records))
    monkeypatch.setattr(ucb_common, "PROCESSED_FILE", path)

    saved = []
    for _ in range(2):
        vanderbilt_faculty.merge_into_processed([deepcopy(real)])
        saved.append(json.loads(path.read_text()))
    for old, link in zip(records[:2], saved[0][:2], strict=True):
        stamps = {key: link["metadata"].pop(key) for key in ("is_active", "deactivated_at", "deactivation_reason")}
        assert stamps["is_active"] is False and stamps["deactivation_reason"] == NOT_A_PERSON_REASON
        assert date.fromisoformat(stamps["deactivated_at"])
        old["metadata"].pop("is_active")
        assert link == old
        link["metadata"].update(stamps)
    assert saved[1][:2] == saved[0][:2]
    assert saved[1][2]["id"] == real["id"] and saved[1][2]["metadata"]["is_active"] is True
