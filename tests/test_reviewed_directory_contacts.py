"""Protect saved IDs from old directory headings and cross-card addresses."""
from copy import deepcopy
from datetime import date

import pytest
from bs4 import BeautifulSoup

from backend.data_loader import _sanitize_opportunity
from backend.lib.contact_visibility import contact_email_status, verified_send_target
from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.casewestern_faculty import SCHOOL
from src.normalizers.reviewed_faculty_profiles import apply_reviewed_faculty_profiles

CLASSICS = "https://classics.case.edu/people/"
ROSTER = "https://publichealth.uci.edu/about/our-faculty/"
PROFILE = "https://publichealth.uci.edu/faculty/jan-d-hirsch-bs-pharm-phd/"
CASES = [
    ("faculty-casewestern-clsc-3c4b57e5", "Cooperating Faculty", CLASSICS, "sample@case.edu"),
    ("faculty-casewestern-clsc-f0229346", "Adjunct Faculty", CLASSICS, "sample@case.edu"),
    ("faculty-uci-pubhlth-651c620a", "Jan D. Hirsch", ROSTER, "malbia@hs.uci.edu"),
    ("faculty-uci-pubhlth-b4ab017b", "Jan D. Hirsch, BS Pharm", PROFILE, "phuao@uci.edu"),
]


def record(ident, name, url, email):
    school = ident.split("-")[1]
    metadata = {"is_active": True, "email_source": "page_scan", "first_seen_at": "2026-07-28"}
    if name == "Adjunct Faculty":
        metadata.update(is_active=False, deactivation_reason="duplicate_of_live_record",
                        duplicate_of=CASES[0][0], deactivated_at="2026-12-19")
    return {"id": ident, "school": school, "source": school + "_faculty", "source_type": "faculty_research",
            "url": url, "source_url": url, "contact_email": email, "pi_name": name, "metadata": metadata}


@pytest.mark.parametrize("case", CASES)
def test_reviewed_bad_contact_is_unavailable_on_load_and_refresh(case):
    original = record(*case)
    for live in (True, False):
        row = deepcopy(original)
        if live:
            _sanitize_opportunity(row)
        else:
            assert apply_reviewed_faculty_profiles([row], today=date(2026, 12, 21)) == 1
        assert row["id"] == case[0]
        assert row["contact_email"] is None and not verified_send_target(row)
        assert contact_email_status(row, authenticated=True)[0] == "unavailable"
        meta = row["metadata"]
        assert meta["identity_bound"] is False and "email_source" not in meta
        assert meta["is_active"] is (case[2] != CLASSICS)
        if not live:  # The serving projection drops pipeline timestamps.
            assert meta["first_seen_at"] == "2026-07-28"
        if case[2] == CLASSICS:
            assert meta["deactivation_reason"] == "profile_identity_mismatch"
            assert "duplicate_of" not in meta
            if not live and case[1] == "Adjunct Faculty":
                assert meta["deactivated_at"] == "2026-12-19"
        before = deepcopy(row)
        assert apply_reviewed_faculty_profiles([row], today=date(2026, 12, 22)) == 0
        assert before == row


def test_directory_review_respects_school_and_updated_identity_or_address():
    rows = [record(*case) for case in CASES]
    rows += [{**rows[0], "pi_name": "Jamie Example"}, {**rows[0], "url": "https://case.edu/other"},
             {**rows[2], "contact_email": "example@uci.edu"}, {**rows[2], "id": "faculty-uci-pharm-04b7dd6e"}]
    rows = [deepcopy(row) for row in rows]
    before = deepcopy(rows)
    assert apply_reviewed_faculty_profiles(rows, lambda s: s == "uci", today=date(2026, 12, 21)) == 2
    assert rows[:2] == before[:2] and rows[4:] == before[4:]
    assert apply_reviewed_faculty_profiles(rows[4:], today=date(2026, 12, 21)) == 0
    assert rows[4:] == before[4:]


def test_classics_column_headings_are_not_faculty(monkeypatch):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "CLSC")
    page = BeautifulSoup("""
      <div class="entry-content">
       <div class="vc_row"><div class="wpb_column"><h3>Adjunct Faculty</h3></div></div>
       <div class="vc_row"><div class="wpb_column">Jamie Example</div>
          <div class="wpb_column">Adjunct Professor</div></div>
       <div class="vc_row"><div class="wpb_column"><h3>Cooperating Faculty</h3></div></div>
      </div>""", "html.parser")
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda *_a, **_kw: page)
    assert [p["name"] for p in faculty_graph._scrape_directory(dept)] == ["Jamie Example"]
    assert dept["roster_is_partial"]
