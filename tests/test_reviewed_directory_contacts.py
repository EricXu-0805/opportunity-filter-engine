"""Protect saved IDs from old directory headings and cross-card addresses."""
import json
from copy import deepcopy
from datetime import date
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from backend.data_loader import _sanitize_opportunity
from backend.lib.contact_visibility import contact_email_status, verified_send_target
from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.casewestern_faculty import SCHOOL
from src.collectors.uiuc_faculty import DEPARTMENTS, merge_into_processed, normalize_faculty
from src.normalizers.reviewed_faculty_profiles import (
    DEPARTED_REASON,
    DEPARTURES,
    EMERITUS_CHAIRS,
    apply_reviewed_faculty_profiles,
)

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


# --- A professor the school's directory still lists, whose own page says they
# left. The roster's card puts the row back live on every refresh; the review
# retires it again. ---

DEPARTED = "faculty-cs-bbc2c2c8"
_RETIRED = {"is_active": False, "deactivated_at": "2026-12-29", "deactivation_reason": DEPARTED_REASON}


def _listed_card() -> dict:
    """The row the UIUC collector builds from the directory card that still lists the person."""
    row = normalize_faculty(
        {"name": DEPARTURES[DEPARTED][1], "title": "Professor", "email": "person1@illinois.edu",
         "url": "https://cs.illinois.edu/about/people/department-faculty/lavalle"},
        DEPARTMENTS["cs"], keywords=["robotics"])
    assert row["id"] == DEPARTED and row["metadata"]["is_active"] is True and "school" not in row
    return row


def _state(row: dict) -> dict:
    return {key: row["metadata"].get(key) for key in _RETIRED}


def test_a_reviewed_departure_is_not_offered_on_load_or_after_a_refresh():
    stored = {**_listed_card(), "school": "uiuc", "audience": "unknown"}
    loaded = _sanitize_opportunity(deepcopy(stored))
    assert _state(loaded) == _RETIRED
    assert not verified_send_target(loaded)
    # The row a UIUC merge leaves has no school yet.
    for row in (_listed_card(), stored):
        assert apply_reviewed_faculty_profiles([row], lambda school: school == "uiuc", today=date(2026, 12, 29)) == 1
        assert _state(row) == _RETIRED
        # The address is the person's own and stays on the row, as on an emeritus one.
        assert row["contact_email"] == "person1@illinois.edu" and not verified_send_target(row)
        before = deepcopy(row)
        assert apply_reviewed_faculty_profiles([row], today=date(2027, 1, 5)) == 0
        assert before == row


def test_the_rosters_card_puts_the_row_back_and_the_review_retires_it_again(tmp_path):
    stored = {**_listed_card(), "school": "uiuc"}
    stored["metadata"].update(_RETIRED, last_seen_at="2026-12-28T16:30:10")
    store = tmp_path / "uiuc.json"
    store.write_text(json.dumps([stored]), encoding="utf-8")
    merge_into_processed([_listed_card()], str(store))
    rows = json.loads(store.read_text(encoding="utf-8"))
    # What the next refresh's merge does with a card the roster still lists.
    assert [(row["id"], row["metadata"]["is_active"]) for row in rows] == [(DEPARTED, True)]
    assert apply_reviewed_faculty_profiles(rows, lambda school: school == "uiuc", today=date(2027, 1, 5)) == 1
    assert _state(rows[0]) == _RETIRED


def test_a_departure_review_is_for_the_named_person_at_that_school_from_the_day_it_was_read():
    rows = [_listed_card(), {**_listed_card(), "pi_name": "Jamie Example"},
            {**_listed_card(), "id": "faculty-cs-0000aaaa"}, {**_listed_card(), "source": "testu_faculty"},
            {**_listed_card(), "source_type": "campus_department"}]
    before = deepcopy(rows)
    assert apply_reviewed_faculty_profiles(rows, today=date(2026, 12, 28)) == 0
    assert apply_reviewed_faculty_profiles(rows, lambda school: school == "ucsc", today=date(2026, 12, 29)) == 0
    assert rows == before
    assert apply_reviewed_faculty_profiles(rows, today=date(2026, 12, 29)) == 1
    assert rows[1:] == before[1:]


def test_a_departure_holds_while_another_departments_roster_lists_the_person_as_current():
    """Chemistry lists him as emeritus and Bioengineering as Professor, which keeps the merged row live."""
    ident = "faculty-chemistry-6076d2c3"
    _, name, quote = DEPARTURES[ident]
    row = normalize_faculty(
        {"name": name, "title": "Professor", "email": "person2@illinois.edu",
         "url": "https://chemistry.illinois.edu/directory/profile/yi-lu"},
        DEPARTMENTS["chemistry"], keywords=["nanotechnology"])
    assert row["id"] == ident and row["metadata"]["is_active"] is True
    before = deepcopy(row)
    assert apply_reviewed_faculty_profiles([row], today=date(2026, 12, 28)) == 0 and row == before
    retired = {"is_active": False, "deactivated_at": "2026-12-29", "deactivation_reason": DEPARTED_REASON}
    assert apply_reviewed_faculty_profiles([row], lambda school: school == "uiuc", today=quote.read_on) == 1
    assert _state(row) == retired and row["contact_email"] == "person2@illinois.edu"
    loaded = _sanitize_opportunity({**before, "school": "uiuc", "audience": "unknown"})
    assert _state(loaded) == retired and not verified_send_target(loaded)


def test_every_departure_names_the_page_its_words_and_the_day():
    for ident, (school, name, quote) in DEPARTURES.items():
        assert ident.startswith("faculty-") and school and name
        assert quote.source_url.startswith("https://") and quote.text.strip() and isinstance(quote.read_on, date)


# --- A named chair whose page gives an emeritus title and no current role. ---

_CHAIR_UNITS = {"faculty-chbe-61b22662": "chbe", "faculty-chbe-65f0ba46": "chbe",
                "faculty-economics-87548e05": "econ"}


def _chair_card(ident: str, title: str | None = None) -> dict:
    _, name, quote = EMERITUS_CHAIRS[ident]
    row = normalize_faculty(
        {"name": name, "title": title or quote.text, "email": "person3@illinois.edu", "url": quote.source_url},
        DEPARTMENTS[_CHAIR_UNITS[ident]], keywords=["electrochemistry"])
    assert row["id"] == ident
    return row


@pytest.mark.parametrize("ident", _CHAIR_UNITS)
def test_an_emeritus_chair_the_roster_lists_again_is_retired_on_load_and_after_each_refresh(ident):
    row = _chair_card(ident)
    assert row["metadata"]["is_active"] is True
    retired = {"is_active": False, "deactivated_at": "2026-12-30", "deactivation_reason": "retired_title"}
    loaded = _sanitize_opportunity({**deepcopy(row), "school": "uiuc", "audience": "unknown"})
    assert _state(loaded) == retired and not verified_send_target(loaded)
    before = deepcopy(row)
    assert apply_reviewed_faculty_profiles([row], today=date(2026, 12, 29)) == 0 and row == before
    assert apply_reviewed_faculty_profiles([row], lambda school: school == "ucsc", today=date(2026, 12, 30)) == 0
    assert apply_reviewed_faculty_profiles([row], lambda school: school == "uiuc", today=date(2027, 1, 5)) == 1
    assert _state(row) == retired and row["contact_email"] == "person3@illinois.edu"
    assert apply_reviewed_faculty_profiles([row], today=date(2027, 1, 12)) == 0


@pytest.mark.parametrize("title", ["Research Professor; Leiby S. Hall Endowed Chair and Professor Emeritus",
                                   "Leiby S. Hall Endowed Chair", "Professor"])
def test_an_emeritus_chair_review_ends_when_the_card_gives_another_title(title):
    row = _chair_card("faculty-economics-87548e05", title)
    before = deepcopy(row)
    assert apply_reviewed_faculty_profiles([row], today=date(2027, 1, 5)) == 0 and row == before


def _stored_chairs() -> dict[str, dict]:
    rows = {row["id"]: row for row in json.loads(
        (Path(__file__).parents[1] / "data/processed/shards/uiuc.json").read_text(encoding="utf-8"))
        if row["id"] in EMERITUS_CHAIRS}
    assert set(rows) == set(EMERITUS_CHAIRS)
    return rows


@pytest.mark.parametrize("ident", EMERITUS_CHAIRS)
def test_a_stored_emeritus_chair_is_withdrawn_and_stays_so_when_listed_again(ident):
    row = _stored_chairs()[ident]
    _, name, quote = EMERITUS_CHAIRS[ident]
    retired = {"is_active": False, "deactivated_at": "2026-12-30", "deactivation_reason": "retired_title"}
    assert row["pi_name"] == name and _state(row) == retired and "duplicate_of" not in row["metadata"]
    assert not verified_send_target(_sanitize_opportunity(deepcopy(row)))
    relisted = deepcopy(row)
    relisted["metadata"].update(is_active=True)
    for key in ("deactivated_at", "deactivation_reason"):
        del relisted["metadata"][key]
    assert apply_reviewed_faculty_profiles([relisted], today=date(2027, 1, 5)) == 1
    assert relisted == row


def test_two_withdrawn_rows_of_one_person_do_not_name_each_other_as_the_live_one():
    row = _stored_chairs()["faculty-law-a3cb8403"]
    pointing = deepcopy(row)
    pointing["metadata"].update(deactivated_at="2026-11-23", deactivation_reason="duplicate_of_live_record",
                                duplicate_of="faculty-media-d68c97bf")
    assert apply_reviewed_faculty_profiles([pointing], today=date(2027, 1, 5)) == 1 and pointing == row
    other = deepcopy(pointing)
    other["metadata"].update(deactivation_reason="duplicate_of_live_record", duplicate_of="faculty-law-00000000")
    before = deepcopy(other)
    assert apply_reviewed_faculty_profiles([other], today=date(2027, 1, 5)) == 0 and other == before
