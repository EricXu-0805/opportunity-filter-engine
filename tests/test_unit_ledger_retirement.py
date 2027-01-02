"""Retirement authority must come from per-unit proof, never from inference.

The defect these cover cost a release cycle: every school-wide faculty
collector reported one integer, `deactivate_stale_faculty` could not prove
absence inside any single department from it, and so preserved everything.
7,522 stale records accumulated that no refresh could re-observe and no pass
could retire. The fix is a per-unit collection ledger — and the whole value of
it is that it distinguishes "this professor is gone" from "this collector did
not see this professor". Each test below pins one half of that distinction.
"""
from __future__ import annotations

import copy
from datetime import date, timedelta

import pytest
import yaml

from src.normalizers.deactivate_stale_faculty import (
    DECEASED_REASON,
    GRACE_DAYS,
    LOW_READ_GRACE_DAYS,
    NOT_A_PERSON_REASON,
    RETIRED_TITLE_REASON,
    TRAINEE_REASON,
    deactivate_deceased_faculty,
    deactivate_not_a_person_faculty,
    deactivate_retired_title_faculty,
    deactivate_stale_faculty,
    deactivate_trainee_faculty,
    finalize_unit_ledger,
    identity_key,
    unit_retirement_authority,
)

TODAY = date(2026, 9, 11)
LONG_AGO = (TODAY - timedelta(days=GRACE_DAYS + 10)).isoformat()
RECENT = (TODAY - timedelta(days=1)).isoformat()
# Absent for longer than a unit waits whose read accounts for under half of its people.
LONGER_AGO = (TODAY - timedelta(days=LOW_READ_GRACE_DAYS + 10)).isoformat()


def profile_url(rid):
    """A stable per-person profile URL — the identity a rename cannot move."""
    return f"https://testu.edu/people/{rid}/index.html"


def ident(rid):
    return ("url", f"testu.edu/people/{rid}")


def rec(rid, *, seen=LONG_AGO, dept="Department of Biology",
        source="testu_faculty", active=True, school="testu", url=None):
    return {
        "id": rid,
        "source": source,
        "source_type": "faculty_research",
        "school": school,
        "department": dept,
        "url": url if url is not None else profile_url(rid),
        "metadata": {"is_active": active, "last_seen_at": seen},
    }


def coverage(parsed, *, nonfaculty=0, unparsed=0, ambiguous=0,
             identity_failures=0, duplicates=0, parser_errors=0,
             partial_render=0):
    """Roster coverage that accounts for every row the page showed."""
    return {
        "raw_roster_rows": parsed + nonfaculty + unparsed,
        "parsed_faculty_rows": parsed,
        "classified_nonfaculty_rows": nonfaculty,
        "unparsed_rows": unparsed,
        "ambiguous_rows": ambiguous,
        "duplicate_rows": duplicates,
        "identity_match_failures": identity_failures,
        "parser_errors": parser_errors,
        "partial_render_rows": partial_render,
    }


def observation(unit_id="bio", *, observed_ids=(), baseline=None,
                fetch="ok", parse="ok", validation="ok",
                completeness=None, authorized=None,
                name="Department of Biology", cov=None,
                roster_confirmed=True, identities=None):
    observed_ids = list(observed_ids)
    obs = {
        "school": "testu",
        "source": "testu_faculty",
        "unit_id": unit_id,
        "unit_name": name,
        "unit_url": "https://testu.edu/bio/people",
        "collector": "faculty_graph",
        "collector_version": "faculty_graph.1.deadbeef",
        "ledger_version": 1,
        "observed_count": len(observed_ids),
        "observed_entity_ids": observed_ids,
        "observed_identities": (list(identities) if identities is not None
                                else [list(ident(r)) for r in observed_ids]),
        "roster_source_confirmed": roster_confirmed,
        "coverage": cov if cov is not None else coverage(len(observed_ids)),
        "started_at": "2026-09-11T00:00:00+00:00",
        "completed_at": "2026-09-11T00:05:00+00:00",
        "fetch_status": fetch,
        "parse_status": parse,
        "validation_status": validation,
        "baseline_active_count": baseline,
        "completeness_status": completeness,
        "retirement_authorized": authorized,
        "failure_reason": None,
    }
    if completeness is None and authorized is None:
        obs["baseline_active_count"] = (baseline if baseline is not None
                                        else len(observed_ids))
        obs["completeness_status"] = "complete"
        obs["retirement_authorized"] = True
    return obs


@pytest.mark.parametrize(("live_fields", "reason"), [
    ({"live_roster_count": 1, "retained_only_count": 0}, "count_is_not_authority"),
    ({"live_roster_count": 0, "retained_only_count": 1}, "empty_roster"),
    ({"live_roster_count": True}, "empty_roster"),
    ({"live_roster_count": "1"}, "empty_roster"),
    ({}, "empty_roster"),
])
def test_uncounted_roster_distinguishes_live_people_from_retained_records(live_fields, reason):
    previous = rec("faculty-testu-bio-aaaa0001")
    current = rec("faculty-testu-bio-bbbb0002", seen=RECENT)
    entry = observation(observed_ids=[current["id"]], cov=coverage(0))
    entry.update(live_fields)
    units = finalize_unit_ledger({"bio": entry}, [previous, current], "testu_faculty")
    assert units["bio"]["failure_reason"] == reason
    assert not units["bio"]["retirement_authorized"]
    result = deactivate_stale_faculty([previous, current], {"testu_faculty": units}, today=TODAY)
    assert previous["metadata"]["is_active"]
    if reason == "count_is_not_authority":
        assert result["records_preserved_missing_lineage"] > 0
        assert result["records_preserved_failed_source"] == 0


def test_ucsc_directory_preserves_the_person_in_the_uid_query():
    endpoint = "https://campusdirectory.ucsc.edu/cd_detail"
    record = {"url": endpoint + "?ref=dept&uid=gomalley#bio"}
    assert identity_key(record) == ("url", "campusdirectory.ucsc.edu/cd_detail?uid=gomalley")
    assert identity_key(record) != identity_key({"url": endpoint + "?uid=gbhers"})
    assert identity_key({"url": endpoint + "?uid=abel.rod"}) == ("url", "campusdirectory.ucsc.edu/cd_detail?uid=abel.rod")
    for query in ("", "?uid=", "?uid=gomalley&uid=gbhers"):
        assert identity_key({"url": endpoint + query, "contact_email": "person@ucsc.edu"}) == (
            "email", "person@ucsc.edu")


def test_collapsed_ucsc_ledger_cannot_establish_absence():
    prior = observation(identities=[["url", "campusdirectory.ucsc.edu/cd_detail"]],
                        observed_ids=["faculty-ucsc-hist-7835742d"])
    assert unit_retirement_authority(prior, 29) == (False, "ambiguous_ucsc_directory_identity")


def test_known_partial_department_never_authorizes_departure():
    from src.collectors.faculty_graph import _unit_observation
    from src.collectors.schools.ucsc_faculty import SCHOOL

    for short in ("CS", "ANTH"):
        dept = next(d for d in SCHOOL["departments"] if d["short"] == short)
        present = rec(f"faculty-ucsc-{short.lower()}-00000001", seen=RECENT)
        missing = rec(f"faculty-ucsc-{short.lower()}-00000002", seen=LONG_AGO)
        for row in (present, missing):
            row["source"] = "ucsc_faculty"
        unit = _unit_observation(SCHOOL, dept, [present], "2026-11-25", coverage=coverage(1))
        ledger = {short.lower(): unit}
        finalize_unit_ledger(ledger, [present, missing], "ucsc_faculty")
        assert unit["observed_entity_ids"] == [present["id"]]
        assert unit["retirement_authorized"] is False
        assert unit["failure_reason"] == "known_partial_roster"
        assert unit_retirement_authority(unit, 2) == (False, "known_partial_roster")
        result = deactivate_stale_faculty([present, missing], {"ucsc_faculty": ledger}, today=TODAY)
        assert not result["newly_deactivated"]
        assert missing["metadata"]["is_active"]


def held_unit(hold):
    kept = rec("faculty-tu-bio-00000001", seen=RECENT)
    held = rec("faculty-tu-bio-00000002", seen=LONGER_AGO)
    gone = rec("faculty-tu-bio-00000003", seen=LONGER_AGO)
    entry = observation(observed_ids=[kept["id"]], baseline=3)
    entry["absence_holds"] = {held["id"]: hold}
    return [kept, held, gone], {"testu_faculty": {"bio": entry}}


def test_a_reviewed_hold_keeps_one_absent_id_until_it_lapses_and_the_unit_retires_the_rest():
    hold = {"evidence_url": "https://testu.example.edu/history/faculty/",
            "reviewed_on": TODAY.isoformat(), "lapses_on": (TODAY + timedelta(days=90)).isoformat()}
    opps, ledger = held_unit(hold)
    out = deactivate_stale_faculty(opps, ledger, today=TODAY + timedelta(days=89))
    assert [o["metadata"]["is_active"] for o in opps] == [True, True, False]
    assert out["newly_deactivated"] == 1
    assert out["reviewed_holds"] == [{"entity_id": "faculty-tu-bio-00000002", **hold}]
    assert [u["unit"] for u in out["units_authorized"]] == ["testu_faculty/bio"]

    opps, ledger = held_unit(hold)
    out = deactivate_stale_faculty(opps, ledger, today=TODAY + timedelta(days=90))
    assert [o["metadata"]["is_active"] for o in opps] == [True, False, False]
    assert out["reviewed_holds"] == []


@pytest.mark.parametrize("missing", ["evidence_url", "reviewed_on", "lapses_on"])
def test_a_hold_without_its_evidence_or_dates_holds_nobody(missing):
    hold = {"evidence_url": "https://testu.example.edu/history/faculty/",
            "reviewed_on": TODAY.isoformat(), "lapses_on": (TODAY + timedelta(days=90)).isoformat()}
    opps, ledger = held_unit({k: v for k, v in hold.items() if k != missing})
    out = deactivate_stale_faculty(opps, ledger, today=TODAY)
    assert [o["metadata"]["is_active"] for o in opps] == [True, False, False]
    assert out["reviewed_holds"] == []


def test_the_pass_reports_a_lapsed_hold_and_one_that_lapses_within_thirty_days():
    def hold(lapses_in_days):
        return {"evidence_url": "https://testu.example.edu/history/faculty/", "reviewed_on": "2026-06-01",
                "lapses_on": (TODAY + timedelta(days=lapses_in_days)).isoformat()}

    rows = [rec("faculty-tu-bio-00000001", seen=RECENT), *(rec(f"faculty-tu-bio-0000000{n}") for n in (2, 3, 4, 5))]
    entry = observation(observed_ids=[rows[0]["id"]], baseline=5)
    # Lapsed today, lapsing in 30 days, lapsing in 31, and one unreadable.
    entry["absence_holds"] = {rows[1]["id"]: hold(0), rows[2]["id"]: hold(30), rows[3]["id"]: hold(31),
                              rows[4]["id"]: {**hold(60), "lapses_on": "next spring"}}
    out = deactivate_stale_faculty(rows, {"testu_faculty": {"bio": entry}}, today=TODAY)
    assert [o["metadata"]["is_active"] for o in rows] == [True, False, True, True, False]
    assert out["reviewed_holds"] == [{"entity_id": rows[n]["id"], **hold(days)} for n, days in ((2, 30), (3, 31))]
    assert out["lapsed_holds"] == [{"entity_id": rows[1]["id"], "unit": "testu_faculty/bio", **hold(0)}]
    assert out["holds_lapsing_soon"] == [{"entity_id": rows[2]["id"], "unit": "testu_faculty/bio", **hold(30)}]


def test_a_list_where_the_holds_should_be_holds_nobody_and_does_not_stop_the_pass():
    opps, ledger = held_unit(None)
    ledger["testu_faculty"]["bio"]["absence_holds"] = ["faculty-tu-bio-00000002"]
    out = deactivate_stale_faculty(opps, ledger, today=TODAY)
    assert [o["metadata"]["is_active"] for o in opps] == [True, False, False]
    assert (out["reviewed_holds"], out["lapsed_holds"], out["holds_lapsing_soon"]) == ([], [], [])


def low_read_unit(present, absences):
    """A unit that read ``present`` people and holds others last seen
    ``absences`` days ago."""
    rows = [rec(f"faculty-tu-bio-1000000{n}", seen=RECENT) for n in range(present)]
    rows += [rec(f"faculty-tu-bio-2000000{n}", seen=(TODAY - timedelta(days=days)).isoformat())
             for n, days in enumerate(absences)]
    entry = observation(observed_ids=[r["id"] for r in rows[:present]], baseline=len(rows))
    return rows, {"testu_faculty": {"bio": entry}}


def test_a_unit_that_read_under_half_of_its_people_keeps_the_absent_for_eight_weeks():
    """One person read of five, every row resolved: a page that changed under
    the reader looks the same as a roster that shrank. The absent wait eight
    weeks, not two, and the pass names the unit."""
    rows, ledger = low_read_unit(1, [GRACE_DAYS + 1, LOW_READ_GRACE_DAYS - 1,
                                     LOW_READ_GRACE_DAYS, LOW_READ_GRACE_DAYS + 1])
    out = deactivate_stale_faculty(rows, ledger, today=TODAY)
    assert [o["metadata"]["is_active"] for o in rows] == [True, True, True, True, False]
    assert out["newly_deactivated"] == 1
    assert out["low_reads"] == [{"unit": "testu_faculty/bio", "observed_count": 1,
                                 "stored_count": 5, "absent_count": 4,
                                 "records_waiting": 3}]


@pytest.mark.parametrize(("present", "absent", "waits"), [
    (1, 2, True), (2, 3, True), (2, 2, False), (3, 3, False), (3, 1, False)])
def test_only_a_read_under_half_lengthens_the_wait(present, absent, waits):
    rows, ledger = low_read_unit(present, [GRACE_DAYS + 1] * absent)
    out = deactivate_stale_faculty(rows, ledger, today=TODAY)
    assert [o["metadata"]["is_active"] for o in rows[present:]] == [waits] * absent
    assert [low["records_waiting"] for low in out["low_reads"]] == ([absent] if waits else [])


def test_a_unit_on_a_shared_roster_is_weighed_with_its_group_not_alone():
    """Units reading one page are held to a share of it together
    (``SHARED_ROSTER_MIN_RATIO``); one of them reading few of its own is the
    page's split, not a short read."""
    rows, ledger = low_read_unit(1, [GRACE_DAYS + 1, GRACE_DAYS + 1])
    ledger["testu_faculty"]["bio"].update(
        shared_roster="https://testu.edu/people/", shared_roster_check={"withheld": None})
    out = deactivate_stale_faculty(rows, ledger, today=TODAY)
    assert [o["metadata"]["is_active"] for o in rows] == [True, False, False]
    assert out["low_reads"] == []


@pytest.mark.parametrize("unapplied", [{"dry_run": True}, {"held_sources": {"testu_faculty"}}])
def test_a_row_a_low_read_keeps_waiting_is_not_proposed(unapplied):
    """Neither a dry run nor a run that holds the source names it."""
    rows, ledger = low_read_unit(1, [GRACE_DAYS + 1, LOW_READ_GRACE_DAYS + 1])
    out = deactivate_stale_faculty(rows, ledger, today=TODAY, **unapplied)
    assert [p["entity_id"] for p in out["proposals"]] == [rows[2]["id"]]
    assert out["would_deactivate"] == [rows[2]["id"]]
    assert out["low_reads"][0]["records_waiting"] == 1
    assert all(o["metadata"]["is_active"] for o in rows)


def test_a_page_read_in_full_under_new_ids_is_a_low_read_of_the_people_held_before():
    """Every name respelt and every link moved: the unit reads as many rows as
    it held, all of them new, and none of the people it held. Weighed against
    the rows the corpus held active before the run, that is nobody read of
    four. Four people retired earlier and read again weigh the same way."""
    rows, ledger = low_read_unit(4, [GRACE_DAYS + 1] * 4)
    held_before = {r["id"] for r in rows[4:]}
    out = deactivate_stale_faculty(rows, ledger, today=TODAY, run_start_active_ids=held_before)
    assert all(o["metadata"]["is_active"] for o in rows)
    assert out["low_reads"] == [{"unit": "testu_faculty/bio", "observed_count": 4,
                                 "stored_count": 4, "absent_count": 4, "records_waiting": 4}]


def test_without_the_ids_active_before_the_run_every_row_counts_as_held_before_it():
    rows, ledger = low_read_unit(4, [GRACE_DAYS + 1] * 4)
    out = deactivate_stale_faculty(rows, ledger, today=TODAY)
    assert [o["metadata"]["is_active"] for o in rows] == [True] * 4 + [False] * 4
    assert out["low_reads"] == []


@pytest.mark.parametrize(("absent", "low"), [(2, False), (3, False), (4, True)])
def test_a_person_under_a_reviewed_hold_is_accounted_for(absent, low):
    """One read and one held of three or four is not a low read; one read and
    one held of five is, and the held row is still named as the hold."""
    hold = {"evidence_url": "https://testu.example.edu/history/faculty/",
            "reviewed_on": TODAY.isoformat(), "lapses_on": (TODAY + timedelta(days=90)).isoformat()}
    rows, ledger = low_read_unit(1, [GRACE_DAYS + 1] * absent)
    ledger["testu_faculty"]["bio"]["absence_holds"] = {rows[1]["id"]: hold}
    out = deactivate_stale_faculty(rows, ledger, today=TODAY)
    assert out["reviewed_holds"] == [{"entity_id": rows[1]["id"], **hold}]
    assert [o["metadata"]["is_active"] for o in rows[2:]] == [low] * (absent - 1)
    assert [(u["absent_count"], u["records_waiting"]) for u in out["low_reads"]] == (
        [(3, 3)] if low else [])


def test_a_person_another_unit_read_is_accounted_for():
    """A unit most of whose people another unit read this run lost nobody."""
    rows, ledger = low_read_unit(1, [GRACE_DAYS + 1] * 3)
    moved = rows[1:3]
    ledger["testu_faculty"]["chem"] = observation(
        "chem", name="Department of Chemistry", identities=[list(ident(r["id"])) for r in moved])
    out = deactivate_stale_faculty(rows, ledger, today=TODAY)
    assert [o["metadata"]["is_active"] for o in rows] == [True, True, True, False]
    assert out["records_preserved_moved_unit"] == 2
    assert out["low_reads"] == []


def never_retires(row, why):
    if why == "no identity":
        row["url"] = ""
    else:
        row["metadata"]["last_seen_at"] = None


@pytest.mark.parametrize("why", ["no identity", "no last-seen date"])
@pytest.mark.parametrize(("absent", "low"), [(2, False), (3, True)])
def test_a_row_that_can_never_retire_is_weighed_on_neither_side(why, absent, low):
    """It says nothing about what the read missed. One read and one absent
    beside it is half; one read and two absent beside it is a third."""
    rows, ledger = low_read_unit(1, [GRACE_DAYS + 1] * absent)
    never_retires(rows[1], why)
    out = deactivate_stale_faculty(rows, ledger, today=TODAY)
    assert [o["metadata"]["is_active"] for o in rows] == [True, True] + [low] * (absent - 1)
    assert [(u["stored_count"], u["absent_count"]) for u in out["low_reads"]] == (
        [(3, 2)] if low else [])


def test_a_unit_withheld_for_another_reason_is_not_reported_as_a_low_read():
    rows, ledger = low_read_unit(1, [GRACE_DAYS + 1, GRACE_DAYS + 1])
    ledger["testu_faculty"]["bio"]["coverage"] = coverage(1, unparsed=2)
    out = deactivate_stale_faculty(rows, ledger, today=TODAY)
    assert [u["unit"] for u in out["units_withheld"]] == ["testu_faculty/bio"]
    assert out["low_reads"] == []


def test_every_configured_hold_names_its_unit_its_evidence_and_a_lapse_within_six_months():
    import importlib
    import json
    import pkgutil
    from pathlib import Path

    import src.collectors.schools as schools
    from src.collectors import faculty_graph
    from src.collectors.faculty_graph import _unit_observation

    held = 0
    for module in pkgutil.iter_modules(schools.__path__):
        school = getattr(importlib.import_module(f"src.collectors.schools.{module.name}"), "SCHOOL", None)
        if any(dept.get("absence_holds") for dept in (school or {}).get("departments", [])):
            # Each held id is a row the committed corpus holds under that unit.
            shard = Path(__file__).parents[1] / "data/processed/shards" / f"{school['school_slug']}.json"
            prefix = f"faculty-{school['id_prefix']}-"
            stored = frozenset(row["id"][len(prefix):] for row in json.loads(shard.read_text(encoding="utf-8"))
                               if row["id"].startswith(prefix))
            assert faculty_graph.validate(school, stored) == []
        for dept in (school or {}).get("departments", []):
            holds = dept.get("absence_holds") or {}
            for rid, hold in holds.items():
                held += 1
                assert rid.startswith(f"faculty-{school['id_prefix']}-{dept['short'].lower()}-")
                assert hold["evidence_url"].startswith("https://")
                reviewed, lapses = (date.fromisoformat(hold[k]) for k in ("reviewed_on", "lapses_on"))
                assert timedelta(0) < lapses - reviewed <= timedelta(days=184)
            if holds:
                assert not dept.get("roster_is_partial")
                unit = _unit_observation(school, dept, [], "2026-11-27", coverage=coverage(0))
                assert unit["absence_holds"] == holds
    assert held


# 1. complete department scrape may authorize retirement
def test_complete_unit_scrape_authorizes_retirement():
    kept = [rec(f"faculty-tu-bio-{i:08x}", seen=RECENT) for i in range(19)]
    gone = rec("faculty-tu-bio-ffffffff", seen=LONG_AGO)
    opps = [*kept, gone]
    ledger = {"bio": observation(observed_ids=[o["id"] for o in kept],
                                 baseline=20)}
    out = deactivate_stale_faculty(opps, {"testu_faculty": ledger}, today=TODAY)
    assert out["newly_deactivated"] == 1
    assert out["records_retirement_authorized"] == 1
    assert gone["metadata"]["is_active"] is False
    assert out["units_authorized"][0]["reason"] == (
        "identity_complete_unit_observation")


# 2. partial department scrape cannot authorize retirement
def test_partial_unit_scrape_cannot_authorize():
    opps = [rec(f"faculty-tu-bio-{i:08x}", seen=LONG_AGO) for i in range(20)]
    # Ten rows read, ten rows the parser could not turn into a person.
    ledger = {"bio": observation(
        observed_ids=[o["id"] for o in opps[:10]],
        cov=coverage(10, unparsed=10))}
    ledger["bio"]["completeness_status"] = None
    ledger["bio"]["retirement_authorized"] = None
    finalize_unit_ledger(ledger, opps, "testu_faculty")
    assert ledger["bio"]["retirement_authorized"] is False
    out = deactivate_stale_faculty(opps, {"testu_faculty": ledger}, today=TODAY)
    assert out["newly_deactivated"] == 0
    assert out["records_preserved_partial"] == 20
    assert all(o["metadata"]["is_active"] for o in opps)


def test_suspicious_zero_cannot_authorize():
    opps = [rec(f"faculty-tu-bio-{i:08x}", seen=LONG_AGO) for i in range(5)]
    ledger = {"bio": observation(observed_ids=[], baseline=5,
                                 parse="suspicious_zero",
                                 completeness="unknown", authorized=False)}
    out = deactivate_stale_faculty(opps, {"testu_faculty": ledger}, today=TODAY)
    assert out["newly_deactivated"] == 0
    assert out["records_preserved_suspicious_zero"] == 5


# 4. a 404 source cannot authorize retirement
def test_http_404_cannot_authorize():
    opps = [rec(f"faculty-tu-bio-{i:08x}", seen=LONG_AGO) for i in range(5)]
    ledger = {"bio": observation(observed_ids=[], baseline=5,
                                 fetch="http_404", completeness="unknown",
                                 authorized=False)}
    out = deactivate_stale_faculty(opps, {"testu_faculty": ledger}, today=TODAY)
    assert out["newly_deactivated"] == 0
    assert out["records_preserved_failed_source"] == 5
    assert any("fetch_http_404" in w["reason"] for w in out["units_withheld"])


# 5. a 403 source cannot authorize retirement
def test_http_403_cannot_authorize():
    opps = [rec(f"faculty-tu-bio-{i:08x}", seen=LONG_AGO) for i in range(5)]
    ledger = {"bio": observation(observed_ids=[], baseline=5,
                                 fetch="http_403", completeness="unknown",
                                 authorized=False)}
    out = deactivate_stale_faculty(opps, {"testu_faculty": ledger}, today=TODAY)
    assert out["newly_deactivated"] == 0
    assert out["records_preserved_failed_source"] == 5


# 6. missing unit lineage cannot authorize retirement
def test_missing_unit_lineage_cannot_authorize():
    # An id that carries no parseable unit is never attached to one.
    opps = [rec("legacy-row-without-unit", seen=LONG_AGO)]
    ledger = {"bio": observation(observed_ids=["faculty-tu-bio-1"], baseline=1)}
    out = deactivate_stale_faculty(opps, {"testu_faculty": ledger}, today=TODAY)
    assert out["newly_deactivated"] == 0
    assert out["records_preserved_missing_lineage"] == 1
    assert opps[0]["metadata"]["is_active"] is True


# 7. a source-level school count alone cannot authorize department retirement
def test_school_wide_count_cannot_authorize_department_retirement():
    opps = [rec("faculty-tu-bio-aaaaaaa1", seen=LONG_AGO,
                dept="Department of Biology"),
            rec("faculty-tu-phy-aaaaaaa2", seen=LONG_AGO,
                dept="Department of Physics")]
    # The whole school scraped 2 of 2 — a perfect ratio that still proves
    # nothing about either department.
    out = deactivate_stale_faculty(opps, {"testu_faculty": 2}, today=TODAY)
    assert out["newly_deactivated"] == 0
    assert "testu_faculty" in out["skipped_missing_unit_ledger"]
    assert all(o["metadata"]["is_active"] for o in opps)


# 8. a departed professor absent from a complete unit scrape may be retired
def test_departed_professor_absent_from_complete_scrape_is_retired():
    kept = [rec(f"faculty-tu-bio-{i:08x}", seen=RECENT) for i in range(19)]
    departed = rec("faculty-tu-bio-deadbee1", seen=LONG_AGO)
    opps = [*kept, departed]
    ledger = {"bio": observation(observed_ids=[o["id"] for o in kept],
                                 baseline=20)}
    out = deactivate_stale_faculty(opps, {"testu_faculty": ledger}, today=TODAY)
    assert departed["metadata"]["is_active"] is False
    assert departed["metadata"]["deactivation_reason"] == (
        "absent_from_directory_rescrape")
    assert out["proposals"][0]["entity_id"] == "faculty-tu-bio-deadbee1"
    assert out["proposals"][0]["identity"] == list(ident("faculty-tu-bio-deadbee1"))


def test_professor_absent_because_collector_failed_is_preserved():
    opps = [rec(f"faculty-tu-bio-{i:08x}", seen=LONG_AGO) for i in range(20)]
    # Same population as test 8, but the unit's fetch failed. Identical
    # absence, opposite verdict — which is the whole point of the ledger.
    ledger = {"bio": observation(observed_ids=[], baseline=20,
                                 fetch="timeout", completeness="unknown",
                                 authorized=False)}
    out = deactivate_stale_faculty(opps, {"testu_faculty": ledger}, today=TODAY)
    assert out["newly_deactivated"] == 0
    assert all(o["metadata"]["is_active"] for o in opps)


# 10. a department move does not leave the professor inactive product-wide
def test_department_move_keeps_the_professor_active_somewhere():
    # The person left Biology and appears in Physics under a new unit id.
    # Retiring the Biology row is correct — they really are not in Biology —
    # but the professor must remain represented in the corpus.
    bio_rows = [rec(f"faculty-tu-bio-{i:08x}", seen=RECENT) for i in range(19)]
    moved_old = rec("faculty-tu-bio-99999999", seen=LONG_AGO)
    moved_new = rec("faculty-tu-phy-99999999", seen=RECENT,
                    dept="Department of Physics")
    opps = [*bio_rows, moved_old, moved_new]
    ledger = {
        "bio": observation(observed_ids=[r["id"] for r in bio_rows],
                           baseline=20),
        "phy": observation(unit_id="phy", name="Department of Physics",
                           observed_ids=[moved_new["id"]], baseline=1),
    }
    deactivate_stale_faculty(opps, {"testu_faculty": ledger}, today=TODAY)
    assert moved_old["metadata"]["is_active"] is False
    assert moved_new["metadata"]["is_active"] is True


# 11. repeated reconciliation is idempotent
def test_repeated_reconciliation_is_idempotent():
    opps = [rec(f"faculty-tu-bio-{i:08x}", seen=RECENT) for i in range(19)]
    opps.append(rec("faculty-tu-bio-cafebabe", seen=LONG_AGO))
    ledger = {"bio": observation(observed_ids=[o["id"] for o in opps[:19]],
                                 baseline=20)}
    first = deactivate_stale_faculty(opps, {"testu_faculty": ledger},
                                     today=TODAY)
    snapshot = copy.deepcopy(opps)
    second = deactivate_stale_faculty(opps, {"testu_faculty": ledger},
                                      today=TODAY)
    assert first["newly_deactivated"] == 1
    assert second["newly_deactivated"] == 0
    assert opps == snapshot


# 12. a dry run performs no mutations
def test_dry_run_mutates_nothing():
    opps = [rec(f"faculty-tu-bio-{i:08x}", seen=RECENT) for i in range(19)]
    opps.append(rec("faculty-tu-bio-0badf00d", seen=LONG_AGO))
    ledger = {"bio": observation(observed_ids=[o["id"] for o in opps[:19]],
                                 baseline=20)}
    before = copy.deepcopy(opps)
    out = deactivate_stale_faculty(opps, {"testu_faculty": ledger},
                                   today=TODAY, dry_run=True)
    assert out["dry_run"] is True
    assert out["newly_deactivated"] == 0
    assert out["records_retirement_authorized"] == 1
    assert out["would_deactivate"] == ["faculty-tu-bio-0badf00d"]
    assert opps == before


# 13. retirement does not rewrite historical last_seen_at
def test_retirement_preserves_last_seen_at():
    opps = [rec(f"faculty-tu-bio-{i:08x}", seen=RECENT) for i in range(19)]
    gone = rec("faculty-tu-bio-5ee40009", seen=LONG_AGO)
    opps.append(gone)
    ledger = {"bio": observation(observed_ids=[o["id"] for o in opps[:19]],
                                 baseline=20)}
    deactivate_stale_faculty(opps, {"testu_faculty": ledger}, today=TODAY)
    assert gone["metadata"]["last_seen_at"] == LONG_AGO
    assert gone["metadata"]["deactivated_at"] == TODAY.isoformat()


# 14. manual recovery cannot cancel a scheduled refresh via shared concurrency
def test_manual_dispatch_cannot_displace_scheduled_refresh():
    wf = yaml.safe_load(open(".github/workflows/refresh-data.yml"))
    group = wf["concurrency"]["group"]
    # GitHub keeps only ONE pending run per group, so a shared literal group
    # lets a manual dispatch cancel the queued daily refresh. The group must
    # vary by event.
    assert "github.event_name" in group, (
        "scheduled and manual runs must not share a pending concurrency slot")
    assert wf["concurrency"]["cancel-in-progress"] is False
    steps = wf["jobs"]["refresh"]["steps"]
    guard = next((s for s in steps if "overlapping" in (s.get("name") or "")),
                 None)
    assert guard is not None, "refresh runs need a mutual-exclusion guard"
    # Both events: a manual run defers, and a scheduled one cancels a manual
    # run in progress (tests/test_refresh_rotation.py runs both).
    assert "if" not in guard
    # The guard must run before anything mutates or costs a checkout.
    assert steps.index(guard) == 0


# --- the authority invariant itself ---------------------------------------

@pytest.mark.parametrize("kwargs,expected_reason", [
    ({"fetch": "http_404"}, "fetch_http_404"),
    ({"fetch": "http_403"}, "fetch_http_403"),
    ({"fetch": "timeout"}, "fetch_timeout"),
    ({"parse": "zero_rows"}, "parse_zero_rows"),
    ({"parse": "suspicious_zero"}, "parse_suspicious_zero"),
    ({"validation": "failed"}, "validation_failed"),
])
def test_every_failure_mode_fails_closed(kwargs, expected_reason):
    entry = observation(observed_ids=["a"], baseline=1, completeness="complete",
                        authorized=True, **kwargs)
    ok, reason = unit_retirement_authority(entry, 1)
    assert ok is False
    assert reason == expected_reason


def test_unknown_status_is_not_authority():
    entry = observation(observed_ids=["a"], baseline=1, completeness="complete",
                        authorized=True, fetch="something_new_and_unhandled")
    ok, _ = unit_retirement_authority(entry, 1)
    assert ok is False


def test_producer_cannot_authorise_itself_without_completeness():
    # The producer says "authorised", but a row was lost. The consumer refuses.
    entry = observation(observed_ids=["faculty-tu-bio-00000001"],
                        completeness="complete", authorized=True,
                        cov=coverage(1, unparsed=1))
    ok, reason = unit_retirement_authority(entry, 2)
    assert ok is False
    assert reason == "blocked_unparsed_rows"


def test_finalize_marks_complete_and_partial_units():
    opps = [rec(f"faculty-tu-bio-{i:08x}") for i in range(10)]
    opps += [rec(f"faculty-tu-phy-{i:08x}", dept="Department of Physics")
             for i in range(10)]
    ledger = {
        "bio": observation(observed_ids=[o["id"] for o in opps[:10]]),
        "phy": observation(unit_id="phy", observed_ids=[opps[10]["id"]],
                           cov=coverage(1, unparsed=9)),
    }
    for e in ledger.values():
        e["completeness_status"] = None
        e["retirement_authorized"] = None
        e["baseline_active_count"] = None
    finalize_unit_ledger(ledger, opps, "testu_faculty")
    assert ledger["bio"]["completeness_status"] == "complete"
    assert ledger["bio"]["retirement_authorized"] is True
    assert ledger["bio"]["matched_identity_count"] == 10
    assert ledger["phy"]["completeness_status"] == "partial"
    assert ledger["phy"]["retirement_authorized"] is False


def test_finalize_never_authorises_a_unit_with_no_baseline():
    ledger = {"bio": observation(observed_ids=["faculty-tu-bio-00000001"])}
    ledger["bio"]["completeness_status"] = None
    ledger["bio"]["retirement_authorized"] = None
    finalize_unit_ledger(ledger, [], "testu_faculty")
    # Nothing held for the unit: complete roster, but nothing to retire and no
    # lineage to measure against.
    assert ledger["bio"]["baseline_active_count"] == 0
    out = deactivate_stale_faculty([], {"testu_faculty": ledger}, today=TODAY)
    assert out["newly_deactivated"] == 0


def test_substitution_does_not_mask_a_departure():
    """A rename must not read as one departure plus one arrival.

    The Bowdoin EOS false positive in miniature: the directory changes how it
    writes a name, the minted id moves, and a count sees 6-of-6 while the
    person it lost is standing on the page. Identity is keyed on the profile
    URL, which a rename does not move.
    """
    kept = [rec(f"faculty-tu-bio-{i:08x}", seen=RECENT) for i in range(5)]
    renamed = rec("faculty-tu-bio-0000beef", seen=LONG_AGO)
    opps = [*kept, renamed]
    # The scrape re-minted her id, but her profile URL is unchanged.
    ledger = {"bio": observation(
        observed_ids=[*[r["id"] for r in kept], "faculty-tu-bio-newc0mer"],
        identities=[*[list(ident(r["id"])) for r in kept],
                    list(ident("faculty-tu-bio-0000beef"))])}
    ledger["bio"]["completeness_status"] = None
    ledger["bio"]["retirement_authorized"] = None
    finalize_unit_ledger(ledger, opps, "testu_faculty")

    assert ledger["bio"]["completeness_status"] == "complete"
    assert ledger["bio"]["matched_identity_count"] == 6
    out = deactivate_stale_faculty(opps, {"testu_faculty": ledger}, today=TODAY)
    assert out["newly_deactivated"] == 0
    assert renamed["metadata"]["is_active"] is True




def test_a_person_the_selector_never_matched_blocks_the_unit():
    """Coverage counted from matched rows is blind to a row never matched.

    Wellesley Chemistry, 2026-09-12: the card selector matched 68 rows and
    parsed 32 faculty, reporting unparsed_rows=0 — true, and misleading, since
    the page carried 48 people links. Two professors were proposed for
    retirement while their profile links sat in the document the collector had
    just fetched.

    The document identities are collected independently of the card selector,
    so a baseline identity still present on the page is parser loss and blocks
    the unit rather than retiring the person.
    """
    present = rec("faculty-tu-bio-11111111", seen=LONG_AGO)
    others = [rec(f"faculty-tu-bio-{i:08x}", seen=RECENT) for i in range(9)]
    opps = [present, *others]
    entry = observation(observed_ids=[o["id"] for o in others])
    # The selector matched only the nine it parsed — but the page links all ten.
    entry["document_identities"] = [list(ident(o["id"])) for o in opps]
    entry["completeness_status"] = None
    entry["retirement_authorized"] = None
    finalize_unit_ledger({"bio": entry}, opps, "testu_faculty")

    assert entry["coverage"]["identity_match_failures"] == 1
    assert entry["missed_present_identities"] == [
        "url/" + ident("faculty-tu-bio-11111111")[1]]
    assert entry["retirement_authorized"] is False

    out = deactivate_stale_faculty(opps, {"testu_faculty": {"bio": entry}},
                                   today=TODAY)
    assert out["newly_deactivated"] == 0
    assert present["metadata"]["is_active"] is True
    assert out["units_blocked_ambiguous_identity"] == 1


def test_the_ledger_says_which_gate_left_a_missed_person_out_and_still_blocks():
    """A record for the run summary: the gate that left out the card of each
    stored person the page still links. It lifts nothing."""
    emeritus = rec("faculty-tu-bio-11111111", seen=LONG_AGO)
    unmatched = rec("faculty-tu-bio-22222222", seen=LONG_AGO)
    others = [rec(f"faculty-tu-bio-{i:08x}", seen=RECENT) for i in range(9)]
    opps = [emeritus, unmatched, *others]
    entry = observation(observed_ids=[o["id"] for o in others])
    entry["document_identities"] = [list(ident(o["id"])) for o in opps]
    entry["left_out_identities"] = {
        "excluded_rank": [ident(emeritus["id"])[1], "testu.edu/people/never-stored"],
        "section": ["testu.edu/people/staff-member"],
    }
    entry["completeness_status"] = None
    entry["retirement_authorized"] = None
    finalize_unit_ledger({"bio": entry}, opps, "testu_faculty")

    assert entry["missed_left_out"] == {"excluded_rank": [ident(emeritus["id"])[1]]}
    assert entry["missed_present_count"] == 2
    assert "left_out_identities" not in entry
    assert entry["coverage"]["identity_match_failures"] == 2
    assert entry["retirement_authorized"] is False
    out = deactivate_stale_faculty(opps, {"testu_faculty": {"bio": entry}}, today=TODAY)
    assert out["newly_deactivated"] == 0
    assert emeritus["metadata"]["is_active"] is True


def test_a_missed_person_no_gate_left_out_is_counted_all_the_same():
    """A unit with no left-out card at all still says how many stored people
    its page links and it did not read, so a sum over units leaves none out."""
    unmatched = rec("faculty-tu-bio-22222222", seen=LONG_AGO)
    others = [rec(f"faculty-tu-bio-{i:08x}", seen=RECENT) for i in range(9)]
    opps = [unmatched, *others]
    entry = observation(observed_ids=[o["id"] for o in others])
    entry["document_identities"] = [list(ident(o["id"])) for o in opps]
    entry["completeness_status"] = None
    entry["retirement_authorized"] = None
    finalize_unit_ledger({"bio": entry}, opps, "testu_faculty")

    assert entry["missed_present_count"] == 1
    assert "missed_left_out" not in entry
    assert entry["retirement_authorized"] is False


def test_a_unit_that_missed_nobody_keeps_no_record_of_the_cards_it_left_out():
    others = [rec(f"faculty-tu-bio-{i:08x}", seen=RECENT) for i in range(9)]
    entry = observation(observed_ids=[o["id"] for o in others])
    entry["document_identities"] = [list(ident(o["id"])) for o in others]
    entry["left_out_identities"] = {"excluded_rank": ["testu.edu/people/never-stored"]}
    entry["completeness_status"] = None
    entry["retirement_authorized"] = None
    finalize_unit_ledger({"bio": entry}, others, "testu_faculty")

    assert "left_out_identities" not in entry
    assert "missed_left_out" not in entry
    assert "missed_present_count" not in entry
    assert entry["retirement_authorized"] is True


def test_a_departure_the_page_really_dropped_still_retires():
    """The cross-check must not become a blanket refusal."""
    gone = rec("faculty-tu-bio-22222222", seen=LONG_AGO)
    others = [rec(f"faculty-tu-bio-{i:08x}", seen=RECENT) for i in range(9)]
    opps = [gone, *others]
    entry = observation(observed_ids=[o["id"] for o in others])
    # The page no longer links her at all.
    entry["document_identities"] = [list(ident(o["id"])) for o in others]
    entry["completeness_status"] = None
    entry["retirement_authorized"] = None
    finalize_unit_ledger({"bio": entry}, opps, "testu_faculty")
    assert entry["coverage"]["identity_match_failures"] == 0
    assert entry["retirement_authorized"] is True
    out = deactivate_stale_faculty(opps, {"testu_faculty": {"bio": entry}},
                                   today=TODAY)
    assert out["newly_deactivated"] == 1
    assert gone["metadata"]["is_active"] is False


def test_a_trainee_row_retires_before_the_ledger_and_does_not_block_its_unit():
    """A graduate student the collector now drops is still linked on the page.

    Left active, that row is a baseline identity the page links and the scrape
    did not observe: parser loss, which blocks every retirement in the unit.
    Retired by title first, it leaves the baseline and the unit stays complete.
    """
    student = rec("faculty-tu-bio-33333333", seen=RECENT)
    student["metadata"]["faculty_title"] = "Graduate Student Advisor: Professor Doe"
    others = [rec(f"faculty-tu-bio-{i:08x}", seen=RECENT) for i in range(9)]
    opps = [student, *others]
    entry = observation(observed_ids=[o["id"] for o in others])
    entry["document_identities"] = [list(ident(o["id"])) for o in opps]
    entry["completeness_status"] = None
    entry["retirement_authorized"] = None

    out = deactivate_trainee_faculty(opps, today=TODAY)
    finalize_unit_ledger({"bio": entry}, opps, "testu_faculty")

    assert out == {"deactivated": 1, "by_school": {"testu": 1}, "held": {}}
    assert student["metadata"]["is_active"] is False
    assert student["metadata"]["deactivation_reason"] == TRAINEE_REASON
    assert student["metadata"]["deactivated_at"] == TODAY.isoformat()
    assert entry.get("missed_present_identities") == []
    assert entry["retirement_authorized"] is True


def test_the_trainee_pass_keeps_to_its_schools_and_leaves_held_ones_counted():
    def trainee(rid, school, title="Postdoctoral Scholar", active=True):
        r = rec(rid, school=school, active=active)
        r["metadata"]["faculty_title"] = title
        return r

    here = trainee("faculty-tu-bio-44444444", "testu")
    other_school = trainee("faculty-ou-bio-55555555", "otheru")
    held = trainee("faculty-hu-bio-66666666", "heldu")
    retired_before = trainee("faculty-tu-bio-77777777", "testu", active=False)
    retired_before["metadata"]["deactivation_reason"] = "absent_from_directory_rescrape"
    lecturer = trainee("faculty-tu-bio-88888888", "testu",
                       title="Postdoctoral Fellow and Lecturer")
    opps = [here, other_school, held, retired_before, lecturer]

    out = deactivate_trainee_faculty(
        opps, lambda school: school in {"testu", "heldu"}, held=frozenset({"heldu"}),
        today=TODAY)

    assert out == {"deactivated": 1, "by_school": {"testu": 1}, "held": {"heldu": 1}}
    assert here["metadata"]["is_active"] is False
    assert other_school["metadata"]["is_active"] is True
    assert held["metadata"]["is_active"] is True
    assert retired_before["metadata"]["deactivation_reason"] == "absent_from_directory_rescrape"
    assert lecturer["metadata"]["is_active"] is True
    assert deactivate_trainee_faculty(
        opps, lambda school: school in {"testu", "heldu"}, held=frozenset({"heldu"}),
        today=TODAY)["deactivated"] == 0


def test_a_row_that_says_the_person_has_died_retires_and_does_not_block_its_unit():
    """The collector drops an In Memoriam card the page still links, so the
    stored row must leave the baseline before the unit ledger counts it; it
    keeps its id and its address."""
    late = rec("faculty-tu-bio-99999999", seen=RECENT)
    late["metadata"]["faculty_title"] = "In Memoriam, Professor"
    late["contact_email"] = "roe@testu.edu"
    others = [rec(f"faculty-tu-bio-{i:08x}", seen=RECENT) for i in range(9)]
    opps = [late, *others]
    entry = observation(observed_ids=[o["id"] for o in others])
    entry["document_identities"] = [list(ident(o["id"])) for o in opps]
    entry["completeness_status"] = None
    entry["retirement_authorized"] = None

    out = deactivate_deceased_faculty(opps, today=TODAY)
    finalize_unit_ledger({"bio": entry}, opps, "testu_faculty")

    assert out == {"deactivated": 1, "by_school": {"testu": 1}, "held": {}}
    assert opps[0]["id"] == "faculty-tu-bio-99999999"
    assert late["metadata"]["is_active"] is False
    assert late["metadata"]["deactivation_reason"] == DECEASED_REASON == "listed_as_deceased"
    assert late["metadata"]["deactivated_at"] == TODAY.isoformat()
    assert late["contact_email"] == "roe@testu.edu"
    assert entry.get("missed_present_identities") == []
    assert entry["retirement_authorized"] is True


def test_the_deceased_pass_reads_name_and_title_and_leaves_held_schools_counted():
    def row(rid, school="testu", name="Jane Roe", title="Professor", active=True):
        r = rec(rid, school=school, active=active)
        r["pi_name"] = name
        r["metadata"]["faculty_title"] = title
        return r

    by_title = row("faculty-tu-bio-a0000001", title="Professor of History, Deceased")
    by_name = row("faculty-tu-bio-a0000002", name="Jane Roe (In Memoriam)")
    name_first = row("faculty-tu-bio-a0000003", name="In Memoriam: Jane Roe", title="")
    other_school = row("faculty-ou-bio-a0000004", school="otheru", title="In Memoriam, Professor")
    held = row("faculty-hu-bio-a0000005", school="heldu", name="In Memoriam — Jane Roe")
    retired_before = row("faculty-tu-bio-a0000006", title="In Memoriam, Professor", active=False)
    retired_before["metadata"]["deactivation_reason"] = "absent_from_directory_rescrape"
    chair = row("faculty-tu-bio-a0000007", title="Jane Roe Memorial Professor of History")
    no_title = row("faculty-tu-bio-a0000008", title=None)
    opps = [by_title, by_name, name_first, other_school, held, retired_before, chair, no_title]

    def run():
        return deactivate_deceased_faculty(
            opps, lambda school: school in {"testu", "heldu"}, held=frozenset({"heldu"}),
            today=TODAY)

    assert run() == {"deactivated": 3, "by_school": {"testu": 3}, "held": {"heldu": 1}}
    for retired in (by_title, by_name, name_first):
        assert retired["metadata"]["is_active"] is False
        assert retired["metadata"]["deactivation_reason"] == DECEASED_REASON
    for kept in (other_school, held, chair, no_title):
        assert kept["metadata"]["is_active"] is True
        assert "deactivation_reason" not in kept["metadata"]
    assert retired_before["metadata"]["deactivation_reason"] == "absent_from_directory_rescrape"
    assert run() == {"deactivated": 0, "by_school": {}, "held": {"heldu": 1}}
    assert len(opps) == 8


def test_a_row_stored_under_a_misspelt_emeritus_title_retires_and_does_not_block_its_unit():
    """The collector now drops a "Professor Emerit" card the page still links,
    so the row stored for it must leave the baseline before the unit ledger
    counts it; it keeps its id."""
    emerit = rec("faculty-tu-bio-b0000001", seen=RECENT)
    emerit["metadata"]["faculty_title"] = "Professor Emerit"
    others = [rec(f"faculty-tu-bio-{i:08x}", seen=RECENT) for i in range(9)]
    opps = [emerit, *others]
    entry = observation(observed_ids=[o["id"] for o in others])
    entry["document_identities"] = [list(ident(o["id"])) for o in opps]
    entry["completeness_status"] = None
    entry["retirement_authorized"] = None

    out = deactivate_retired_title_faculty(opps, today=TODAY)
    finalize_unit_ledger({"bio": entry}, opps, "testu_faculty")

    assert out == {"deactivated": 1, "by_school": {"testu": 1}, "held": {}}
    assert opps[0]["id"] == "faculty-tu-bio-b0000001"
    assert emerit["metadata"]["is_active"] is False
    assert emerit["metadata"]["deactivation_reason"] == RETIRED_TITLE_REASON == "retired_title"
    assert emerit["metadata"]["deactivated_at"] == TODAY.isoformat()
    assert entry.get("missed_present_identities") == []
    assert entry["retirement_authorized"] is True


def test_the_retired_title_pass_keeps_to_its_schools_and_leaves_held_ones_counted():
    def row(rid, school="testu", title="Professor Emerit", active=True):
        r = rec(rid, school=school, active=active)
        r["metadata"]["faculty_title"] = title
        return r

    emerit = row("faculty-tu-bio-b0000002")
    emertius = row("faculty-tu-bio-b0000003", title="Emertius, Professor of Chemistry")
    emeritus = row("faculty-tu-bio-b0000004", title="Professor Emeritus")
    other_school = row("faculty-ou-bio-b0000005", school="otheru")
    held = row("faculty-hu-bio-b0000006", school="heldu",
               title="Research Professor, Professor Emeritus")
    retired_before = row("faculty-tu-bio-b0000007", active=False)
    retired_before["metadata"]["deactivation_reason"] = "absent_from_directory_rescrape"
    emergency = row("faculty-tu-bio-b0000008", title="Professor of Emergency Medicine")
    abbreviated = row("faculty-tu-bio-b0000009", title="Professor of History Emer.")
    opps = [emerit, emertius, emeritus, other_school, held, retired_before, emergency, abbreviated]

    def run():
        return deactivate_retired_title_faculty(
            opps, lambda school: school in {"testu", "heldu"}, held=frozenset({"heldu"}),
            today=TODAY)

    assert run() == {"deactivated": 4, "by_school": {"testu": 4}, "held": {"heldu": 1}}
    for retired in (emerit, emertius, emeritus, abbreviated):
        assert retired["metadata"]["is_active"] is False
        assert retired["metadata"]["deactivation_reason"] == RETIRED_TITLE_REASON
    for kept in (other_school, held, emergency):
        assert kept["metadata"]["is_active"] is True
    assert retired_before["metadata"]["deactivation_reason"] == "absent_from_directory_rescrape"
    assert run() == {"deactivated": 0, "by_school": {}, "held": {"heldu": 1}}
    assert len(opps) == 8


def test_the_page_label_pass_retires_offices_and_directory_links_before_the_unit_ledger_counts():
    """The collectors leave an office's card out, so a row stored for one would
    read as a person the page links and the scrape missed."""
    labels = ["Fiscal Office", "Dean's Office", "Chemistry Directory", "Emeritus and Retired Faculty",
              "Example Music Library", "Technology Center", "Human Resources and Payroll",
              "Advancement and Outreach", "No Results for this filter set", "Proxy Error", "Research Scientist",
              "Error establishing a database connection", "Example load interactions:"]
    rows = [rec(f"faculty-tu-bio-c{i:07x}", seen=RECENT) for i in range(len(labels))]
    for row, label in zip(rows, labels, strict=True):
        row["pi_name"] = label
    people = [rec(f"faculty-tu-bio-d{i:07x}", seen=RECENT) for i in range(9)]
    for i, name in enumerate(["Jane Roe", "Office Roe", "Jane Library-Roe", "Directory Roe", "Jane Center"]):
        people[i]["pi_name"] = name
    elsewhere = rec("faculty-ou-bio-e0000001", school="otheru")
    elsewhere["pi_name"] = "Fiscal Office"
    opps = [*rows, *people, elsewhere]
    entry = observation(observed_ids=[o["id"] for o in people])
    entry["document_identities"] = [list(ident(o["id"])) for o in [*rows, *people]]
    entry["completeness_status"] = None
    entry["retirement_authorized"] = None

    def run():
        return deactivate_not_a_person_faculty(opps, lambda school: school == "testu", today=TODAY)

    assert run() == {"deactivated": len(labels), "by_school": {"testu": len(labels)}, "held": {}}
    finalize_unit_ledger({"bio": entry}, opps, "testu_faculty")
    for row in rows:
        assert row["metadata"]["is_active"] is False
        assert row["metadata"]["deactivation_reason"] == NOT_A_PERSON_REASON == "not_a_person"
        assert row["metadata"]["deactivated_at"] == TODAY.isoformat()
    assert all(row["metadata"]["is_active"] is True for row in [*people, elsewhere])
    assert entry.get("missed_present_identities") == []
    assert entry["retirement_authorized"] is True
    assert run()["deactivated"] == 0


def test_source_health_fixture_carries_no_calendar_dates():
    """A freshness fixture must age with the clock it is judged against.

    On 2026-09-12 three TestSourceHealthSurfaces assertions began failing
    without a line of code changing: their fixture hardcoded 2026-09-02, the
    warn bound is 10 days, and the "fresh" source quietly aged into "warn".
    Backend is a required check, so every nightly data-refresh PR was blocked
    from merging for the three days that followed — the corpus stopped
    updating because of a date literal in a test.
    """
    import re
    from pathlib import Path

    src = Path(__file__).with_name("test_backend_api.py").read_text()
    start = src.index("class TestSourceHealthSurfaces")
    block = src[start:src.index("\nclass ", start + 10)]
    literals = sorted(set(re.findall(r"\d{4}-\d{2}-\d{2}T[\d:.+\-]*", block)))
    assert literals == [], (
        "absolute timestamps in a freshness fixture become a time bomb; "
        f"use a relative age instead: {literals}")
