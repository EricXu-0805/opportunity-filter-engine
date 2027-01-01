"""A program two lists hold is listed once, and stays listed when one of them drops it."""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import date
from pathlib import Path

import pytest

from src.collectors import campus_graph
from src.collectors.schools import SCHOOL_CONFIGS
from src.evidence import record_kind
from src.normalizers import duplicate_programs as dup
from src.parsers.llm_tagger import rule_based_tag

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
    rows[2]["metadata"].update(is_active=False, deactivation_reason="deadline_passed")
    assert dup.hide(rows, since, date(2027, 1, 16)) == 1
    assert _stamps(rows[0]) == {**_hidden("2027-01-09"), "duplicate_of": CAMPUS}
    assert rows[1] == _row(CAMPUS)


@pytest.mark.parametrize("rows", [
    [_row(CAMPUS), _row(DIRECTORY, is_active=False, deactivation_reason="no_longer_listed")],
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


def test_no_program_gives_way_to_a_row_the_site_does_not_show():
    """A row without a source type is never shown, and a fellowship only once the release opens them."""
    ids = {*REVIEWED, *REVIEWED.values()}
    files = {"national", *(oid.split("-")[0] for oid in ids)}
    rows = {row["id"]: row for path in dup.DEFAULT_SHARDS_DIR.glob("*.json") if path.stem in files
            for row in json.loads(path.read_bytes()) if row.get("id") in ids}
    assert set(rows) == ids
    shown = {oid for oid, row in rows.items()
             if record_kind(row) == "listing" and row["opportunity_type"] != "fellowship"}
    assert [gives_way for gives_way, stays in REVIEWED.items() if gives_way in shown and stays not in shown] == []


def test_a_configured_program_says_who_may_apply_as_the_directory_row_it_replaces_did():
    configured = {row["id"]: row for school in SCHOOL_CONFIGS for source in school["sources"]
                  for row in (campus_graph._normalize_program(school, source, spec)
                              for spec in source.get("programs", []))}
    stay = {stays for gives_way, stays in REVIEWED.items() if gives_way.startswith("sro-") and stays in configured}
    assert len(stay) == 5
    assert [oid for oid in sorted(stay) if not configured[oid]["eligibility"]["work_auth_notes"]] == []
    # And no class year guessed from its text replaces the ones it states.
    years = {oid: configured[oid]["eligibility"]["preferred_year"] for oid in stay}
    assert {oid: rule_based_tag(configured[oid]).get("preferred_year", years[oid]) for oid in stay} == years
