"""A program two lists hold is listed once, and stays listed when one of them drops it."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from datetime import date
from pathlib import Path

import pytest

from src.collectors import campus_graph
from src.collectors.schools import SCHOOL_CONFIGS
from src.evidence import record_kind
from src.normalizers import duplicate_programs as dup
from src.normalizers.school_audience import apply_school_audience
from src.parsers.llm_tagger import rule_based_tag
from src.program_windows import WINDOWS

REVIEWED = dict(dup.GIVES_WAY)
CAMPUS, DIRECTORY = "campus-row", "directory-row"
TODAY = date(2027, 1, 9)


@pytest.fixture(autouse=True)
def one_pair(monkeypatch):
    monkeypatch.setattr(dup, "GIVES_WAY", {CAMPUS: DIRECTORY})


def _row(oid, deadline=None, **metadata):
    return {"id": oid, "deadline": deadline, "is_rolling": deadline is None,
            "metadata": {"is_active": True, **metadata}}


def _stamps(row):
    keys = ("is_active", "deactivated_at", "deactivation_reason", "duplicate_of")
    return {key: row["metadata"][key] for key in keys if key in row["metadata"]}


def _hidden(day):
    return {"is_active": False, "deactivated_at": day, "deactivation_reason": dup.REASON, "duplicate_of": DIRECTORY}


def test_a_row_gives_way_while_the_other_is_listed():
    rows = [_row(CAMPUS), _row(DIRECTORY), _row("another-program")]
    before = deepcopy(rows)
    assert dup.hide(rows, {}, TODAY) == 1
    assert _stamps(rows[0]) == _hidden("2027-01-09")
    assert rows[1:] == before[1:]
    # A later refresh lists it for its collectors, then hides it under the same day.
    since = dup.show_again(rows)
    assert rows == before and since == {CAMPUS: "2027-01-09"}
    dup.hide(rows, since, date(2027, 1, 16))
    assert _stamps(rows[0]) == _hidden("2027-01-09")


def test_without_the_row_that_stays_the_first_of_the_others_is_listed(monkeypatch):
    monkeypatch.setattr(dup, "GIVES_WAY", {CAMPUS: DIRECTORY, "second-row": DIRECTORY})
    rows = [_row("second-row"), _row(CAMPUS), _row(DIRECTORY)]
    assert dup.hide(rows, {}, TODAY) == 2
    assert _stamps(rows[0]) == _stamps(rows[1]) == _hidden("2027-01-09")
    since = dup.show_again(rows)
    rows[2]["metadata"].update(is_active=False, deactivation_reason="no_longer_listed")
    assert dup.hide(rows, since, date(2027, 1, 16)) == 1
    assert _stamps(rows[0]) == {**_hidden("2027-01-09"), "duplicate_of": CAMPUS}
    assert rows[1] == _row(CAMPUS)


def _closed(deadline="2027-02-01"):
    return _row(DIRECTORY, deadline, is_active=False, deactivated_at="2027-02-02", deactivation_reason="deadline_passed")


@pytest.mark.parametrize(("deadline", "day", "listed"), [
    ("2027-02-01", "2027-02-02", False), ("2027-02-01", "2027-07-31", False), ("2027-02-01", "2027-08-01", True),
    ("2026-11-20", "2027-02-02", False), ("2026-11-20", "2027-08-01", True),
])
def test_a_program_that_closed_does_not_come_back_as_a_row_without_a_date(deadline, day, listed):
    """Listed again the day after the deadline, it would be mailed to every
    saved search it matches as a new program. By August the summer is over."""
    rows = [_row(CAMPUS), _closed(deadline)]
    dup.hide(rows, {CAMPUS: "2027-01-09"}, date.fromisoformat(day))
    assert _stamps(rows[0]) == ({"is_active": True} if listed else _hidden("2027-01-09"))
    assert rows[1] == _closed(deadline)


@pytest.mark.parametrize(("day", "hidden"), [("2027-02-01", 0), ("2027-02-02", 1), ("2027-08-01", 0)])
def test_a_program_its_school_keeps_off_without_a_reason_is_closed_from_its_date_on(day, hidden):
    """A campus refresh after the deadline keeps the row off and drops the reason."""
    rows = [_row(CAMPUS), _row(DIRECTORY, "2027-02-01", is_active=False)]
    assert dup.hide(rows, {}, date.fromisoformat(day)) == hidden


def test_a_listed_row_past_an_estimated_date_is_not_closed():
    """Nothing is retired on a date the system guessed."""
    rows = [_row(CAMPUS), {**_row(DIRECTORY, "2027-02-01"), "deadline_is_estimate": True}]
    dup.hide(rows, {}, date(2027, 2, 2))
    assert [_stamps(row) for row in rows] == [_hidden("2027-02-02"), {"is_active": True}]


@pytest.mark.parametrize("estimate", [False, True])
def test_a_row_with_a_date_of_its_own_ahead_is_listed_when_the_other_closed(monkeypatch, estimate):
    monkeypatch.setattr(dup, "GIVES_WAY", {CAMPUS: DIRECTORY, "second-row": DIRECTORY})
    extended = {**_row("second-row", "2027-02-20"), "deadline_is_estimate": estimate}
    rows = [_row(CAMPUS), deepcopy(extended), _closed()]
    assert dup.hide(rows, {}, date(2027, 2, 10)) == (2 if estimate else 1)
    assert _stamps(rows[0]) == {**_hidden("2027-02-10"), "duplicate_of": DIRECTORY if estimate else "second-row"}
    assert (rows[1] == extended) is not estimate


def test_a_program_that_takes_applications_after_its_date_comes_back(monkeypatch):
    """Purdue's SURF: "Priority Deadline January 15, 2027 (rolling after)"."""
    monkeypatch.setattr(dup, "GIVES_WAY", REVIEWED)
    first, second, directory = "purdue-89b8aa8ebe96", "purdue-7dc8e5d17382", "sro-ecf4a6c1"
    rows = [_row(second), _row(first), {**_closed("2027-01-15"), "id": directory}]
    dup.hide(rows, {}, date(2027, 1, 16))
    assert rows[1] == _row(first) and rows[0]["metadata"]["duplicate_of"] == first
    assert dup.OPEN_AFTER_THE_DATE <= set(REVIEWED.values())


@pytest.mark.parametrize("rows", [
    [_row(CAMPUS), _row(DIRECTORY, "2027-01-08", is_active=False, deactivation_reason="no_longer_listed")],
    [_row(CAMPUS)],
    [_row(CAMPUS, is_active=False, status="closed"), _row(DIRECTORY)],
], ids=["the other is retired", "the other is missing", "closed by its own page"])
def test_nothing_else_is_hidden(rows):
    before = deepcopy(rows)
    assert dup.hide(rows, {}, TODAY) == 0 and dup.show_again(rows) == {}
    assert rows == before


def test_a_pair_taken_out_of_the_table_is_listed_again(monkeypatch):
    rows = [_row(CAMPUS), _row(DIRECTORY)]
    before = deepcopy(rows)
    dup.hide(rows, {}, TODAY)
    monkeypatch.setattr(dup, "GIVES_WAY", {})
    dup.hide(rows, dup.show_again(rows), TODAY)
    assert rows == before


def _shards(tmp_path, **schools):
    for name, rows in schools.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(rows, separators=(",", ":")), encoding="utf-8")
    return tmp_path


def _bytes(folder):
    return {path.name: path.read_bytes() for path in folder.iterdir()}


def test_the_shards_follow_a_row_that_left_in_another_file(tmp_path):
    hidden = _row(CAMPUS, is_active=False, deactivated_at="2027-01-01", deactivation_reason=dup.REASON,
                  duplicate_of=DIRECTORY)
    shards = _shards(tmp_path, campus=[hidden, _row("neighbour")], national=[_row(DIRECTORY)], other=[_row("x")])
    before = _bytes(shards)
    assert dup.settle_shards(shards, TODAY, save=True) == [] and _bytes(shards) == before

    _shards(tmp_path, national=[_row(DIRECTORY, is_active=False, deactivation_reason="no_longer_listed")])
    before = _bytes(shards)
    assert dup.settle_shards(shards, TODAY) == [CAMPUS] and _bytes(shards) == before
    assert dup.settle_shards(shards, TODAY, save=True) == [CAMPUS]
    after = _bytes(shards)
    assert {name for name in before if after[name] != before[name]} == {"campus.json"}
    assert json.loads(after["campus.json"]) == [_row(CAMPUS), _row("neighbour")]
    assert after["campus.json"].startswith(b'[{"id":"')   # minified, as the split writes it

    _shards(tmp_path, national=[_row(DIRECTORY)])
    assert dup.settle_shards(shards, TODAY, save=True) == [CAMPUS]
    assert _stamps(json.loads((shards / "campus.json").read_text(encoding="utf-8"))[0]) == _hidden("2027-01-09")


def test_the_shards_keep_a_closed_program_off(tmp_path):
    hidden = _row(CAMPUS, is_active=False, deactivated_at="2027-01-01", deactivation_reason=dup.REASON,
                  duplicate_of=DIRECTORY)
    shards = _shards(tmp_path, campus=[hidden], national=[_closed()])
    before = _bytes(shards)
    assert dup.settle_shards(shards, date(2027, 2, 2), save=True) == [] and _bytes(shards) == before
    assert dup.settle_shards(shards, date(2027, 8, 1), save=True) == [CAMPUS]
    assert json.loads((shards / "campus.json").read_text(encoding="utf-8")) == [_row(CAMPUS)]


def test_an_id_that_left_its_list_is_named():
    """The directory's id follows a program's title, so a renamed program comes
    back under an id the table does not know, and is listed twice."""
    assert dup.left_their_list([_row(CAMPUS), _row(DIRECTORY)]) == []
    assert dup.left_their_list([_row(CAMPUS), _closed()]) == []
    dropped = _row(DIRECTORY, is_active=False, deactivation_reason="no_longer_listed")
    assert dup.left_their_list([_row(CAMPUS), dropped, _row("renamed-program")]) == [DIRECTORY]
    assert dup.left_their_list([_row(DIRECTORY)]) == [CAMPUS]


def test_a_row_that_comes_back_past_its_own_deadline_stays_off(tmp_path):
    hidden = _row(CAMPUS, "2027-01-08", is_active=False, deactivated_at="2027-01-01",
                  deactivation_reason=dup.REASON, duplicate_of=DIRECTORY)
    passed = _row(DIRECTORY, "2027-01-08", is_active=False, deactivation_reason="deadline_passed")
    shards = _shards(tmp_path, campus=[hidden], national=[passed])
    dup.settle_shards(shards, TODAY, save=True)
    [row] = json.loads((shards / "campus.json").read_text(encoding="utf-8"))
    assert _stamps(row) == {"is_active": False, "deactivated_at": "2027-01-09",
                            "deactivation_reason": "deadline_passed"}


def test_every_refresh_settles_the_shards_it_did_not_write():
    workflow = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "refresh-data.yml").read_text(
        encoding="utf-8")
    steps = ["shard_corpus.py split --only-shards", "deactivate_past --shards --save",
             "duplicate_programs --save", "shard_corpus.py assemble --force"]
    places = [workflow.find(step) for step in steps]
    assert -1 not in places and places == sorted(places)


def test_each_row_that_stays_gives_way_to_no_other():
    assert not set(REVIEWED) & set(REVIEWED.values())
    # An NSF award yields by its own rule.
    assert not [oid for oid in (*REVIEWED, *REVIEWED.values()) if oid.startswith("nsf-reu-")]


def _is_second_row(row):
    return (row.get("metadata") or {}).get("deactivation_reason") == dup.REASON


@pytest.fixture(scope="module")
def stored():
    """The committed rows the table names, and every row stored as a second one."""
    ids = {*REVIEWED, *REVIEWED.values()}
    files = {"national", *(oid.split("-")[0] for oid in ids)}
    texts = {path.stem: path.read_bytes() for path in dup.DEFAULT_SHARDS_DIR.glob("*.json")}
    rows = {row["id"]: row for stem, text in texts.items() if stem in files or dup.REASON.encode() in text
            for row in json.loads(text) if row.get("id") in ids or _is_second_row(row)}
    assert ids <= set(rows)
    return rows


@pytest.fixture(scope="module")
def configured():
    """Every program of the schools' lists, as a refresh writes it."""
    rows = [campus_graph._normalize_program(school, source, spec) for school in SCHOOL_CONFIGS
            for source in school["sources"] for spec in source.get("programs", [])]
    apply_school_audience(rows)
    return {row["id"]: row for row in rows}


def test_every_second_row_that_is_stored_has_its_line(stored):
    """To list a row again, take its line out and settle the files:
    python3 -m src.normalizers.duplicate_programs --save"""
    assert {oid for oid, row in stored.items() if _is_second_row(row)} - set(REVIEWED) == set()


def test_no_program_gives_way_to_a_row_the_site_does_not_show(stored):
    """A row without a source type is never shown, and a fellowship only once the release opens them."""
    shown = {oid for oid, row in stored.items()
             if record_kind(row) == "listing" and row["opportunity_type"] != "fellowship"}
    assert [gives_way for gives_way, stays in REVIEWED.items() if gives_way in shown and stays not in shown] == []


_ANY_PROGRAM = set("summer undergraduate undergraduates research program programs experience experiences reu surf "
                   "fellowship internship internships university science sciences for and the with".split())


def test_both_rows_of_a_pair_are_named_for_one_program(stored):
    """A line with the wrong id hides a program behind another one. A directory
    row's name is read from the page address its id is made from, which no
    later read can change."""
    def words(oid):
        name = stored[oid]["url"].rsplit("/", 1)[-1] if oid.startswith("sro-") else stored[oid]["title"]
        return set(re.findall(r"[a-z0-9]{3,}", name.lower())) - _ANY_PROGRAM
    assert [pair for pair in REVIEWED.items() if not words(pair[0]) & words(pair[1])] == []


def test_a_directory_row_gives_way_only_to_a_row_that_states_a_date_too(configured):
    """The directory dates the programs it lists, and of two rows the one with a stated date stays."""
    assert [(gives_way, stays) for gives_way, stays in REVIEWED.items()
            if gives_way.startswith("sro-") and not stays.startswith("sro-")
            and not configured.get(stays, {}).get("deadline") and ("manual", stays) not in WINDOWS] == []


def test_a_configured_program_is_shown_to_everyone_the_directory_row_it_replaces_was(configured):
    """A directory row is for students of every school. Another school's row
    reaches them as a summer program that is not kept to its own campus."""
    stay = {stays for gives_way, stays in REVIEWED.items() if gives_way.startswith("sro-") and stays in configured}
    assert [(oid, configured[oid]["audience"], configured[oid]["opportunity_type"]) for oid in sorted(stay)
            if configured[oid]["audience"] not in ("open", "unknown")
            or configured[oid]["opportunity_type"] != "summer_program"] == []


def test_a_configured_program_says_who_may_apply_as_the_directory_row_it_replaces_did(configured):
    stay = {stays for gives_way, stays in REVIEWED.items() if gives_way.startswith("sro-") and stays in configured}
    assert len(stay) == 10
    assert [oid for oid in sorted(stay) if not configured[oid]["eligibility"]["work_auth_notes"]] == []
    # And no class year guessed from its text replaces the ones it states.
    years = {oid: configured[oid]["eligibility"]["preferred_year"] for oid in stay}
    assert {oid: rule_based_tag(configured[oid]).get("preferred_year", years[oid]) for oid in stay} == years
