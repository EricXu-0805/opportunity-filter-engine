import json
import subprocess
from datetime import UTC, datetime, timedelta

import pytest

from src.collectors import faculty_graph as fg
from src.collectors import source_health as sh


def test_department_report_counts_only_current_roster_reads(tmp_path, monkeypatch):
    def person(name):
        return fg.faculty(name, title="Professor", url="https://example.edu/" + name.split()[0])

    saved, shared, fresh = map(person, ("Ada Example", "Cora Example", "Bob Example"))
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps([{"name": "Dana Example", "title": "Professor"}]))
    school = {
        "school_slug": "njit", "source": "njit_faculty", "id_prefix": "test",
        "organization": "Example University", "location": "Example",
        "departments": [
            {"short": "mix", "name": "Mixed", "majors": [], "faculty": [saved, shared]},
            {"short": "file", "name": "Frozen", "majors": [], "json_dir": {
                "file": str(path), "harvested_on": "2026-07-10",
                "name_fields": ["name"], "title_field": "title",
            }},
            {"short": "live", "name": "Live", "majors": [], "faculty": [shared]},
        ],
    }
    def directory(dept):
        if dept["short"] == "mix":
            return [dict(shared), dict(fresh)]
        if dept["short"] == "live":
            return [dict(shared)]
        return []

    def enrich(people, config):
        # Reading an individual's biography doesn't read a department listing.
        for spec in people:
            spec["_verification_scope"] = "profile"
        return people

    monkeypatch.setattr(fg, "_scrape_directory", directory)
    monkeypatch.setattr(fg, "_apply_profile_enrich", enrich)
    ledger = {}
    fg.fetch_and_normalize(school, deep=True, unit_ledger=ledger)
    assert {unit: (entry["live_roster_count"], entry["retained_only_count"])
            for unit, entry in ledger.items()} == {"mix": (2, 1), "file": (0, 1), "live": (1, 0)}
    # The last department read Cora too, but the existing cross-unit dedup
    # assigned the emitted row to the first department.
    assert ledger["live"]["observed_count"] == 0


def test_retained_entries_report_a_gap_until_a_real_read_clears_it():
    source, dept = "njit_faculty", "math"
    date = datetime(2026, 11, 25, tzinfo=UTC)
    health = sh.empty_ledger()
    sh.record_attempt(health, source=source, school="njit", outcome=sh.SUCCESS_NONZERO,
                      emitted=5, baseline=5, now=date)
    entry = {"source": source, "unit_id": dept, "baseline_active_count": 5,
             "observed_count": 5, "observed_entity_ids": ["faculty-id"], "fetch_status": "ok",
             "parse_status": "ok", "validation_status": "ok",
             "missed_present_identities": [], "coverage": {"parsed_faculty_rows": 0}}
    report = {source: {"status": "ok", "stale_unit_ledger": {dept: entry}}}

    def status():
        sh.record_faculty_unit_checks(health, report, date)
        return sh.public_school_freshness(health, date, {source})["njit"]["status"]

    entry.update(live_roster_count=4, retained_only_count=1)
    assert status() == sh.PUBLIC_PARTLY_UNCHECKED
    entry.update(live_roster_count=0, retained_only_count=5)
    assert status() == sh.PUBLIC_PARTLY_UNCHECKED
    # Old summaries with only emitted rows have no evidence to clear this.
    del entry["live_roster_count"], entry["retained_only_count"]
    assert status() == sh.PUBLIC_PARTLY_UNCHECKED
    entry.update(live_roster_count=5, retained_only_count=0)
    del entry["missed_present_identities"]
    entry.update(baseline_identity_count=5, matched_identity_count=4)
    assert status() == sh.PUBLIC_PARTLY_UNCHECKED
    entry.update(matched_identity_count=5)
    assert status() == sh.PUBLIC_CURRENT


SOURCE = "example_faculty"
MONDAY = datetime(2026, 11, 2, 18, tzinfo=UTC)


def _rows(unit, count, seen, source=SOURCE):
    """Active rows of one unit, all last sighted at ``seen``."""
    prefix = source.removesuffix("_faculty")
    return [{"id": f"faculty-{prefix}-{unit}-{n:08x}", "source": source,
             "metadata": {"is_active": True, "first_seen_at": "2026-07-01T09:00:00",
                          **({"last_seen_at": seen.isoformat()} if seen else {})}}
            for n in range(count)]


def _entry(*, live=0, raw=0, fetch="ok", reason=None):
    return {"fetch_status": fetch, "failure_reason": reason, "live_roster_count": live,
            "coverage": {"raw_roster_rows": raw}}


def _health(monkeypatch, *sources):
    sources = sources or (SOURCE,)
    monkeypatch.setattr(sh, "faculty_source_names", lambda: frozenset(sources))
    monkeypatch.setattr(fg, "file_roster_units", lambda: {})
    health = sh.empty_ledger()
    for source in sources:
        health["sources"][source] = {"school": source.removesuffix("_faculty")}
    return health


def _run(health, when, units, rows, source=SOURCE, status="ok"):
    sh.record_faculty_unit_reads(
        health, {source: {"status": status, "fetched": 1, "stale_unit_ledger": units}}, rows, when)


def _listed(health, now):
    return {f"{u['school']}/{u['unit']}": u for u in sh.unread_faculty_units(health, now)["units"]}


def test_rows_a_course_catalogue_dates_do_not_take_their_refused_unit_off_the_list(monkeypatch):
    # The catalogue names eleven of the twelve every week and dates their rows. Their department's page is still refused.
    health = _health(monkeypatch)
    week = [MONDAY + timedelta(days=7 * n) for n in range(3)]
    refused = {"chem": _entry(fetch="failed", reason="http_403")}

    def named(when):
        rows = _rows("chem", 11, when) + _rows("chem", 12, week[0])[11:]
        for row in rows[:11]:
            row["metadata"]["listing_observation"] = {"checked_on": when.date().isoformat(), "page_seen_at": week[0].isoformat()}
        return rows

    _run(health, week[1], refused, named(week[1]))
    _run(health, week[2], refused, named(week[2]))
    assert _listed(health, week[2]) == {"example/chem": {
        "school": "example", "source": SOURCE, "unit": "chem", "active_rows": 12,
        "last_seen_at": week[0].isoformat(), "days": 14, "runs": 2, "since": week[1].isoformat(),
        "reason": "fetch_failed", "detail": "http_403"}}


def test_a_unit_is_listed_after_two_runs_that_read_nobody_and_dropped_when_read_again(monkeypatch):
    health = _health(monkeypatch)
    week = [MONDAY + timedelta(days=7 * n) for n in range(5)]
    read = {"math": _entry(live=30, raw=31), "chem": _entry(live=12, raw=12)}
    _run(health, week[0], read, _rows("math", 30, week[0]) + _rows("chem", 12, week[0]))
    assert _listed(health, week[0]) == {}

    # Chemistry's page stops answering; mathematics is read every week.
    refused = {"math": _entry(live=30, raw=31), "chem": _entry(fetch="failed", reason="http_403")}
    _run(health, week[1], refused, _rows("math", 30, week[1]) + _rows("chem", 12, week[0]))
    assert _listed(health, week[1]) == {}
    _run(health, week[2], refused, _rows("math", 30, week[2]) + _rows("chem", 12, week[0]))
    assert _listed(health, week[2]) == {"example/chem": {
        "school": "example", "source": SOURCE, "unit": "chem", "active_rows": 12,
        "last_seen_at": week[0].isoformat(), "days": 14, "runs": 2, "since": week[1].isoformat(),
        "reason": "fetch_failed", "detail": "http_403"}}
    _run(health, week[3], refused, _rows("math", 30, week[3]) + _rows("chem", 12, week[0]))
    assert _listed(health, week[3])["example/chem"]["runs"] == 3

    _run(health, week[4], read, _rows("math", 30, week[4]) + _rows("chem", 12, week[4]))
    assert _listed(health, week[4]) == {}
    assert health["sources"][SOURCE]["faculty_unit_reads"] == {
        "active_rows": 42, "counted_at": week[4].isoformat(), "runs": 5, "unread": {}}


def test_a_run_that_did_not_happen_advances_no_counter(monkeypatch):
    health = _health(monkeypatch, SOURCE, "sample_faculty")
    week = [MONDAY + timedelta(days=7 * n) for n in range(4)]
    empty = {"chem": _entry()}
    rows = _rows("chem", 12, week[0] - timedelta(days=7))
    _run(health, week[0], empty, rows)
    before = json.dumps(health["sources"][SOURCE])
    # Another school's day, then a run that failed and one the clock cut short.
    _run(health, week[1], {"bio": _entry(live=5, raw=5)},
         _rows("bio", 5, week[1], "sample_faculty"), source="sample_faculty")
    assert _listed(health, week[1]) == {}
    for status in ("error", "deferred_deadline", "partial_deadline"):
        _run(health, week[2], empty, rows, status=status)
    assert json.dumps(health["sources"][SOURCE]) == before
    _run(health, week[3], empty, rows)
    assert _listed(health, week[3])["example/chem"]["runs"] == 2


def test_two_runs_of_a_school_on_one_day_count_once(monkeypatch):
    health = _health(monkeypatch)
    empty = {"chem": _entry()}
    rows = _rows("chem", 12, MONDAY - timedelta(days=40))
    _run(health, MONDAY, empty, rows)
    # Run again by hand three hours later.
    _run(health, MONDAY + timedelta(hours=3), empty, rows)
    assert health["sources"][SOURCE]["faculty_unit_reads"]["unread"]["chem"]["runs"] == 1
    assert health["sources"][SOURCE]["faculty_unit_reads"]["runs"] == 1
    assert _listed(health, MONDAY) == {}
    _run(health, MONDAY + timedelta(days=7), empty, rows)
    refused = {"chem": _entry(fetch="failed", reason="http_403")}
    _run(health, MONDAY + timedelta(days=7, hours=2), refused, rows)
    listed = _listed(health, MONDAY + timedelta(days=7))["example/chem"]
    assert (listed["runs"], listed["since"], listed["reason"]) == (2, MONDAY.isoformat(), "fetch_failed")
    _run(health, MONDAY + timedelta(days=14), refused, rows)
    assert _listed(health, MONDAY + timedelta(days=14))["example/chem"]["runs"] == 3


def test_a_unit_with_no_active_rows_is_not_listed(monkeypatch):
    health = _health(monkeypatch)
    empty = {"chem": _entry(), "phys": _entry()}
    retired = _rows("phys", 3, MONDAY - timedelta(days=30))
    for row in retired:
        row["metadata"]["is_active"] = False
    for n in range(3):
        _run(health, MONDAY + timedelta(days=7 * n), empty, retired)
    assert _listed(health, MONDAY + timedelta(days=14)) == {}
    assert health["sources"][SOURCE]["faculty_unit_reads"] == {
        "active_rows": 0, "counted_at": (MONDAY + timedelta(days=14)).isoformat(), "runs": 3,
        "unread": {}}
    # Counted, and holding nobody: none of nothing is unread, which is not "not counted".
    summary = sh.unread_faculty_units(health, MONDAY + timedelta(days=14))
    assert (summary["active_row_count"], summary["share"]) == (0, 0.0)


def test_a_sighting_since_the_streak_began_starts_the_count_again(monkeypatch):
    health = _health(monkeypatch)
    week = [MONDAY + timedelta(days=7 * n) for n in range(4)]
    empty = {"chem": _entry()}
    old = week[0] - timedelta(days=40)
    _run(health, week[0], empty, _rows("chem", 12, old))
    _run(health, week[1], empty, _rows("chem", 12, old))
    assert _listed(health, week[1])["example/chem"]["runs"] == 2
    # Read by hand between two runs: the scheduled run still reads nobody.
    by_hand = week[1] + timedelta(days=3)
    _run(health, week[2], empty, _rows("chem", 12, by_hand))
    assert _listed(health, week[2]) == {}
    _run(health, week[3], empty, _rows("chem", 12, by_hand))
    assert _listed(health, week[3])["example/chem"] == {
        "school": "example", "source": SOURCE, "unit": "chem", "active_rows": 12,
        "last_seen_at": by_hand.isoformat(), "days": 11, "runs": 2, "since": week[2].isoformat(),
        "reason": "no_cards", "detail": None}
    # Rows sighted on the day of the run were read that day, whatever the unit's own page gave.
    _run(health, week[3] + timedelta(days=7), empty, _rows("chem", 12, week[3] + timedelta(days=7)))
    assert health["sources"][SOURCE]["faculty_unit_reads"]["unread"] == {}


def test_a_few_rows_sighted_elsewhere_do_not_hide_a_roster_that_reads_nobody(monkeypatch):
    """Three of a department's thirty people are also listed, and sighted, by
    another unit. The department's own page reads nobody for weeks."""
    health = _health(monkeypatch)
    week = [MONDAY + timedelta(days=7 * n) for n in range(6)]
    empty = {"chem": _entry()}
    old = week[0] - timedelta(days=40)

    def roster(sighted, when):
        rows = _rows("chem", 30, old)
        for row in rows[:sighted]:
            row["metadata"]["last_seen_at"] = when.isoformat()
        return rows

    # Sighted on the day of the run itself, then between two runs.
    _run(health, week[0], empty, roster(3, week[0]))
    _run(health, week[1], empty, roster(3, week[1]))
    assert _listed(health, week[1])["example/chem"] == {
        "school": "example", "source": SOURCE, "unit": "chem", "active_rows": 30,
        "last_seen_at": old.isoformat(), "days": 47, "runs": 2, "since": week[0].isoformat(),
        "reason": "no_cards", "detail": None}
    _run(health, week[2], empty, roster(3, week[1] + timedelta(days=3)))
    listed = _listed(health, week[2])["example/chem"]
    assert (listed["runs"], listed["last_seen_at"]) == (3, old.isoformat())
    # One row short of half is still not a read of the roster.
    _run(health, week[3], empty, roster(14, week[3]))
    listed = _listed(health, week[3])["example/chem"]
    assert (listed["active_rows"], listed["runs"], listed["last_seen_at"]) == (30, 4, old.isoformat())

    # Half of the roster read by hand between two runs starts the count again;
    by_hand = week[3] + timedelta(days=3)
    _run(health, week[4], empty, roster(15, by_hand))
    assert _listed(health, week[4]) == {}
    assert health["sources"][SOURCE]["faculty_unit_reads"]["unread"]["chem"] == {
        "active_rows": 30, "last_seen_at": by_hand.isoformat(), "reason": "no_cards", "detail": None,
        "runs": 1, "since": week[4].isoformat()}
    # and half of it sighted on the day of a run was read that day.
    _run(health, week[5], empty, roster(15, week[5]))
    assert health["sources"][SOURCE]["faculty_unit_reads"]["unread"] == {}


def test_each_unread_unit_carries_the_ledgers_reason(monkeypatch):
    health = _health(monkeypatch, SOURCE, "single_faculty", "uiuc_faculty")
    old = MONDAY - timedelta(days=20)
    units = {
        "refused": _entry(fetch="failed", reason="http_403"),
        "nocards": _entry(),
        "dropped": _entry(raw=17),
        "later": {"fetch_status": "deferred", "failure_reason": "source_budget_spent"},
        # A summary from before live_roster_count: emitted rows may be a read.
        "legacy": {"fetch_status": "ok", "observed_count": 9, "coverage": {"raw_roster_rows": 0}},
        "legacyzero": {"fetch_status": "ok", "observed_count": 0, "observed_entity_ids": [],
                       "coverage": {"raw_roster_rows": 0}},
        # Its people were read here and published under their home departments.
        "legacyshared": {"fetch_status": "ok", "observed_count": 0,
                         "coverage": {"raw_roster_rows": 7, "parsed_faculty_rows": 6}},
    }
    rows = [row for unit in (*units, "noreader") for row in _rows(unit, 4, old)]
    campus = [{"id": f"faculty-anth-{n:08x}", "source": "uiuc_faculty", "department": dept,
               "metadata": {"is_active": True, "last_seen_at": old.isoformat()}}
              for dept in ("Anthropology", "Communication", "Physics", "Unlisted") for n in range(3)]
    reports = {
        SOURCE: {"status": "ok", "fetched": 9, "stale_unit_ledger": units},
        # One department per source and no unit ledger: the source's own zero.
        "single_faculty": {"status": "suspicious_zero", "fetched": 0},
        "uiuc_faculty": {"status": "ok", "fetched": 3, "stale_unit_ledger": {"Physics": 3},
                         "empty_departments": ["Anthropology", "Communication"],
                         "empty_departments_refused": ["Communication"]},
    }
    rows += _rows("only", 6, old, "single_faculty") + campus
    for n in range(2):
        sh.record_faculty_unit_reads(health, reports, rows, MONDAY + timedelta(days=7 * n))
    listed = _listed(health, MONDAY + timedelta(days=7))
    assert {name: (u["reason"], u["detail"]) for name, u in listed.items()} == {
        "example/refused": ("fetch_failed", "http_403"),
        "example/nocards": ("no_cards", None),
        "example/dropped": ("none_kept", None),
        "example/later": ("not_attempted", "source_budget_spent"),
        # Whether its page was fetched went unrecorded then.
        "example/legacyzero": ("no_rows", None),
        "example/noreader": ("not_attempted", None),
        "single/only": ("no_rows", None),
        "uiuc/Anthropology": ("no_rows", None),
        "uiuc/Communication": ("fetch_failed", "http_403"),
    }


@pytest.mark.parametrize("deep, named", [
    (True, {"uiuc/Labor": ("no_rows", None), "uiuc/Media": ("fetch_failed", "challenge_page")}),
    # A quick run reads the declared departments alone.
    (False, {}),
])
def test_an_illinois_unit_no_list_declares_is_missing_from_a_deep_run(monkeypatch, deep, named):
    """Labor and the three Media units read nobody in late December 2026 and no
    report said so: the run names the declared departments that came back empty."""
    health = _health(monkeypatch, "uiuc_faculty")
    old = MONDAY - timedelta(days=20)
    rows = [{"id": f"faculty-x-{n:08x}", "source": "uiuc_faculty", "department": dept,
             "metadata": {"is_active": True, "last_seen_at": old.isoformat()}}
            for dept in ("Labor", "Media", "Law") for n in range(3)]
    # Law was read before its site began to refuse.
    report = {"status": "ok", "fetched": 3, "stale_unit_ledger": {"Law": 3}, "enriched": deep,
              "refused_units": {"Media": "challenge_page", "Law": "challenge_page"} if deep else {}}
    for n in range(2):
        sh.record_faculty_unit_reads(health, {"uiuc_faculty": report}, rows, MONDAY + timedelta(days=7 * n))
    listed = _listed(health, MONDAY + timedelta(days=7))
    assert {name: (u["reason"], u["detail"]) for name, u in listed.items()} == named


def test_a_quick_illinois_run_leaves_the_count_of_the_units_it_does_not_read(monkeypatch):
    """It reads the declared departments alone, so it neither counts against
    the others nor starts their count again between two weekly runs."""
    health = _health(monkeypatch, "uiuc_faculty")
    rows = [{"id": f"faculty-x-{n:08x}", "source": "uiuc_faculty", "department": "Labor",
             "metadata": {"is_active": True, "last_seen_at": (MONDAY - timedelta(days=20)).isoformat()}} for n in range(3)]
    deep = {"status": "ok", "fetched": 3, "stale_unit_ledger": {"Math": 3}, "enriched": True}

    def unread(report, day):
        sh.record_faculty_unit_reads(health, {"uiuc_faculty": report}, rows, MONDAY + timedelta(days=day))
        return health["sources"]["uiuc_faculty"]["faculty_unit_reads"]["unread"]

    first = unread(deep, 0)["Labor"]
    assert first["runs"] == 1
    assert unread({**deep, "enriched": False}, 3) == {"Labor": first}
    second = unread(deep, 7)["Labor"]
    assert (second["runs"], second["since"]) == (2, first["since"])
    assert unread({**deep, "stale_unit_ledger": {"Math": 3, "Labor": 3}}, 14) == {}
    assert unread({**deep, "enriched": False}, 17) == {}


def test_file_rosters_are_reported_as_not_rereadable_and_never_as_unread(monkeypatch):
    health = _health(monkeypatch)
    monkeypatch.setattr(fg, "file_roster_units", lambda: {SOURCE: {"faculty-example-med": "2026-07-10"}})
    units = {"med": _entry(), "chem": _entry()}
    rows = _rows("med", 40, None) + _rows("chem", 10, MONDAY - timedelta(days=20))
    for n in range(3):
        _run(health, MONDAY + timedelta(days=7 * n), units, rows)
    summary = sh.unread_faculty_units(health, MONDAY + timedelta(days=14))
    assert [u["unit"] for u in summary["units"]] == ["chem"]
    assert summary["not_rereadable"] == [{"school": "example", "source": SOURCE, "unit": "med",
                                          "active_rows": 40, "harvested_on": "2026-07-10"}]
    assert (summary["unit_count"], summary["row_count"], summary["active_row_count"]) == (1, 10, 50)
    assert summary["share"] == 0.2
    # Every row the school can re-read is unread: the file's forty are not among them.
    assert summary["by_school"] == {"example": {"active_row_count": 10, "row_count": 10}}
    assert sh.unread_total_line(summary) == (
        "total: 1 units, 10 rows, 20.0% of 50 active faculty rows (40 of the 50 not re-readable)")


def test_a_source_is_counted_once_two_of_its_runs_were(monkeypatch):
    """One run can list nobody, so a source with one is not yet among the
    counted: its rows are in no share, and "0 units" of it is no all clear."""
    health = _health(monkeypatch)
    rows = _rows("chem", 10, MONDAY - timedelta(days=30))
    _run(health, MONDAY, {"chem": _entry()}, rows)
    # Run again by hand the same day: still one run.
    _run(health, MONDAY + timedelta(hours=3), {"chem": _entry()}, rows)
    summary = sh.unread_faculty_units(health, MONDAY)
    assert health["sources"][SOURCE]["faculty_unit_reads"]["runs"] == 1
    assert (summary["counted_source_count"], summary["faculty_source_count"]) == (0, 1)
    assert summary["uncounted_sources"] == [SOURCE]
    assert (summary["active_row_count"], summary["share"], summary["by_school"]) == (None, None, {})
    assert sh.unread_total_line(summary) == "total: 0 units, 0 rows, counted 0 of 1 faculty sources"

    _run(health, MONDAY + timedelta(days=7), {"chem": _entry()}, rows)
    summary = sh.unread_faculty_units(health, MONDAY + timedelta(days=7))
    assert health["sources"][SOURCE]["faculty_unit_reads"]["runs"] == 2
    assert (summary["counted_source_count"], summary["uncounted_sources"]) == (1, [])
    assert (summary["active_row_count"], summary["share"]) == (10, 1.0)


def test_counts_that_begin_again_everywhere_say_nothing_until_the_second_run(monkeypatch):
    """A ledger written over by a refresh that began before the counts did
    loses every block. The run after it leaves each source one run and every
    unit at one: no list, and no share of zero either."""
    health = _health(monkeypatch, SOURCE, "sample_faculty")
    week = [MONDAY + timedelta(days=7 * n) for n in range(4)]
    chem, bio = _rows("chem", 10, MONDAY - timedelta(days=30)), _rows("bio", 7, MONDAY - timedelta(days=30),
                                                                      "sample_faculty")

    def run(when):
        _run(health, when, {"chem": _entry()}, chem)
        _run(health, when, {"bio": _entry()}, bio, source="sample_faculty")

    run(week[0])
    run(week[1])
    assert sh.unread_faculty_units(health, week[1])["share"] == 1.0
    for row in health["sources"].values():
        del row["faculty_unit_reads"]
    run(week[2])
    summary = sh.unread_faculty_units(health, week[2])
    assert (summary["counted_source_count"], summary["faculty_source_count"]) == (0, 2)
    assert (summary["unit_count"], summary["active_row_count"], summary["share"]) == (0, None, None)
    run(week[3])
    summary = sh.unread_faculty_units(health, week[3])
    assert (summary["counted_source_count"], summary["unit_count"], summary["share"]) == (2, 2, 1.0)


def test_counts_on_some_faculty_sources_only_are_said_to_cover_those(monkeypatch):
    """Nothing can be listed for a source without two counted runs, and its
    rows are in no share: a seed a refresh overwrote, or one that was never run."""
    health = _health(monkeypatch, SOURCE, "sample_faculty", "new_faculty")
    week = [MONDAY + timedelta(days=7 * n) for n in range(5)]
    rows = _rows("chem", 10, MONDAY - timedelta(days=30))
    for when in week[:2]:
        _run(health, when, {"chem": _entry()}, rows)
    summary = sh.unread_faculty_units(health, week[1])
    assert (summary["counted_source_count"], summary["faculty_source_count"]) == (1, 3)
    assert summary["uncounted_sources"] == ["new_faculty", "sample_faculty"]
    assert sh.unread_total_line(summary) == (
        "total: 1 units, 10 rows, 100.0% of 10 active faculty rows, counted 1 of 3 faculty sources")

    # A school added since, whose first run fails entirely, is in the ledger without counts,
    # and one run of another counts its rows into nothing yet.
    bio = _rows("bio", 5, week[2], "sample_faculty")
    _run(health, week[2], {"bio": _entry(live=5, raw=5)}, bio, source="sample_faculty")
    _run(health, week[2], {}, [], source="new_faculty", status="error")
    summary = sh.unread_faculty_units(health, week[2])
    assert (summary["counted_source_count"], summary["faculty_source_count"]) == (1, 3)
    assert sh.unread_total_line(summary) == (
        "total: 1 units, 10 rows, 100.0% of 10 active faculty rows, counted 1 of 3 faculty sources")
    _run(health, week[3], {"bio": _entry(live=5, raw=5)}, bio, source="sample_faculty")
    art = _rows("art", 4, week[3], "new_faculty")
    _run(health, week[3], {"art": _entry(live=4, raw=4)}, art, source="new_faculty")
    summary = sh.unread_faculty_units(health, week[3])
    assert (summary["counted_source_count"], summary["uncounted_sources"]) == (2, ["new_faculty"])
    assert sh.unread_total_line(summary) == (
        "total: 1 units, 10 rows, 66.7% of 15 active faculty rows, counted 2 of 3 faculty sources")
    _run(health, week[4], {"art": _entry(live=4, raw=4)}, art, source="new_faculty")
    summary = sh.unread_faculty_units(health, week[4])
    assert (summary["counted_source_count"], summary["faculty_source_count"]) == (3, 3)
    assert sh.unread_total_line(summary) == "total: 1 units, 10 rows, 52.6% of 19 active faculty rows"

    # A source since taken off the list keeps its counts, and stands in for no faculty source.
    health["sources"]["later_faculty"] = {"school": "later"}
    monkeypatch.setattr(sh, "faculty_source_names", lambda: frozenset({SOURCE, "sample_faculty", "later_faculty"}))
    summary = sh.unread_faculty_units(health, week[4])
    assert (summary["counted_source_count"], summary["faculty_source_count"]) == (2, 3)
    assert summary["uncounted_sources"] == ["later_faculty"]


def test_the_report_lists_unread_units_worst_first_with_totals_and_reasons(monkeypatch, tmp_path, capsys):
    from scripts import source_freshness_report as cli

    health = _health(monkeypatch, SOURCE, "sample_faculty")
    monkeypatch.setattr(fg, "file_roster_units", lambda: {SOURCE: {"faculty-example-med": "2026-07-10"}})
    now = datetime.now(UTC)
    runs = [now - timedelta(days=8), now - timedelta(days=1)]
    units = {"big": _entry(), "old": _entry(fetch="failed", reason="http_403"),
             "small": _entry(fetch="failed", reason="http_404"), "read": _entry(live=50, raw=50),
             "once": _entry(live=5, raw=5), "med": _entry()}
    rows = (_rows("big", 100, now - timedelta(days=20)) + _rows("old", 30, now - timedelta(days=90))
            + _rows("small", 3, now - timedelta(days=20)) + _rows("med", 60, None))
    for n, when in enumerate(runs):
        if n:
            units["once"] = _entry()
        _run(health, when, units, rows + _rows("read", 50, when) + _rows("once", 5, runs[0]))
        _run(health, when, {"bio": _entry(raw=8)}, _rows("bio", 7, now - timedelta(days=30), "sample_faculty"),
             source="sample_faculty")
    path = tmp_path / "source_health.json"
    sh.save_ledger(health, path)
    monkeypatch.setattr(sh, "LEDGER_FILE", path)
    assert cli.main(["report"]) == 0
    out = [" ".join(line.split()) for line in capsys.readouterr().out.splitlines()]
    start = next(n for n, line in enumerate(out) if line.startswith("faculty units that read nobody"))
    seen = {d: (now - timedelta(days=d)).date().isoformat() for d in (20, 30, 90)}
    # 30 rows x 90 days outranks 100 x 20; a unit that read nobody once is not here.
    assert out[start + 1:start + 5] == [
        f"example/old rows= 30 last_seen={seen[90]} days= 90 runs= 2: fetch failed (http_403)",
        f"example/big rows= 100 last_seen={seen[20]} days= 20 runs= 2: 0 cards, no fetch failure recorded",
        f"sample/bio rows= 7 last_seen={seen[30]} days= 30 runs= 2: cards read, none kept",
        f"example/small rows= 3 last_seen={seen[20]} days= 20 runs= 2: fetch failed (http_404)",
    ]
    assert out[start + 5:] == [
        "total: 4 units, 140 rows, 54.9% of 255 active faculty rows (60 of the 255 not re-readable)",
        "fetch failed 2 units 33 rows worst: example/old rows= 30 days= 90",
        "0 cards, no fetch failure recorded 1 units 100 rows worst: example/big rows= 100 days= 20",
        "cards read, none kept 1 units 7 rows worst: sample/bio rows= 7 days= 30",
        "not re-readable (rows from a committed file, no page read): 1 units, 60 rows",
        "example/med rows= 60 harvested=2026-07-10",
    ]


def test_a_ledger_without_counts_prints_no_list_of_unread_units(monkeypatch, tmp_path, capsys):
    """Until a source has been counted there is no list to print, and "0
    units, 0 rows" alone would read as every roster having been read: the
    line says how many sources are counted, which is where the incident
    sends the operator while it is held."""
    from scripts import source_freshness_report as cli

    health = _health(monkeypatch)
    assert sh.unread_faculty_units(health, MONDAY)["active_row_count"] is None
    path = tmp_path / "source_health.json"
    sh.save_ledger(health, path)
    monkeypatch.setattr(sh, "LEDGER_FILE", path)
    assert cli.main(["report"]) == 0
    out = capsys.readouterr().out
    assert "corpus source freshness" in out and "school_count" in out
    assert "read nobody" not in out
    assert [line.strip() for line in out.splitlines() if "total:" in line] == [
        "faculty units: total: 0 units, 0 rows, counted 0 of 1 faculty sources"]

    # A ledger that holds no faculty source has nothing to count, and says nothing.
    monkeypatch.setattr(sh, "faculty_source_names", lambda: frozenset())
    assert cli.main(["report"]) == 0
    assert "total:" not in capsys.readouterr().out


def test_seeding_replays_saved_reports_oldest_first_over_the_rows_held_today(monkeypatch):
    from scripts import source_freshness_report as cli

    health = _health(monkeypatch)
    week = [MONDAY + timedelta(days=7 * n) for n in range(5)]
    # Counts already in the ledger are not counted on from.
    health["sources"][SOURCE]["faculty_unit_reads"] = {"active_rows": 1, "runs": 9, "unread": {
        "gone": {"runs": 9}, "phys": {"runs": 9, "since": (week[0] - timedelta(days=21)).isoformat()}}}

    def report(when, units, status="ok"):
        return {"source_health": {"generated_at": when.isoformat()},
                "sources": {SOURCE: {"status": status, "fetched": 1, "stale_unit_ledger": units}}}

    read, empty = _entry(live=8, raw=8), _entry()
    reports = [
        report(week[0], {"chem": read, "phys": empty}),
        report(week[1], {"chem": empty, "phys": empty}),
        # The same run committed twice, and one whose source was cut short.
        report(week[1], {"chem": empty, "phys": empty}),
        report(week[2], {}, status="partial_deadline"),
        # Before the unit ledger existed the summary carried a timestamp only.
        {"timestamp": "2026-11-23T06:00:00", "sources": {
            SOURCE: {"status": "ok", "fetched": 1, "stale_unit_ledger": {"chem": empty, "phys": empty}}}},
    ]
    # Seeds added by hand in the third week: nobody ever sighted them.
    seeds = _rows("new", 5, None)
    for row in seeds:
        row["metadata"]["first_seen_at"] = (week[2] + timedelta(days=1)).isoformat()
    shards = {"example": _rows("chem", 8, week[0]) + _rows("phys", 6, week[0] - timedelta(days=50)) + seeds,
              "national": [{"id": "listing-1", "source": "example_listings", "metadata": {}}]}
    assert cli.seed_unit_reads(health, reports, shards) == 3
    assert health["sources"][SOURCE]["faculty_unit_reads"] == {
        "active_rows": 19, "counted_at": "2026-11-23T06:00:00+00:00", "runs": 3, "unread": {
        "chem": {"active_rows": 8, "last_seen_at": week[0].isoformat(), "reason": "no_cards", "detail": None,
                 "runs": 2, "since": week[1].isoformat()},
        "phys": {"active_rows": 6, "last_seen_at": (week[0] - timedelta(days=50)).isoformat(),
                 "reason": "no_cards", "detail": None, "runs": 3, "since": week[0].isoformat()},
        "new": {"active_rows": 5, "last_seen_at": None, "reason": "not_attempted", "detail": None,
                "runs": 1, "since": "2026-11-23T06:00:00+00:00"},
    }}
    once = json.dumps(health)
    assert cli.seed_unit_reads(health, reports, shards) == 3
    assert json.dumps(health) == once


def test_seeding_gives_rows_only_a_course_catalogue_dated_from_the_day_they_were_stored(monkeypatch):
    # Stored in the third week and named by the catalogue in the fourth: no run ever read their page.
    from scripts import source_freshness_report as cli

    health = _health(monkeypatch)
    week = [MONDAY + timedelta(days=7 * n) for n in range(4)]
    refused = {"chem": _entry(fetch="failed", reason="http_403")}
    reports = [{"source_health": {"generated_at": when.isoformat()},
                "sources": {SOURCE: {"status": "ok", "fetched": 1, "stale_unit_ledger": refused}}} for when in week]
    rows = _rows("chem", 4, week[3])
    for row in rows:
        row["metadata"]["first_seen_at"] = (week[2] + timedelta(days=1)).isoformat()
        row["metadata"]["listing_observation"] = {"checked_on": week[3].date().isoformat()}
    assert cli.seed_unit_reads(health, reports, {"example": rows}) == 4
    assert health["sources"][SOURCE]["faculty_unit_reads"]["unread"] == {"chem": {
        "active_rows": 4, "last_seen_at": None, "reason": "fetch_failed", "detail": "http_403",
        "runs": 1, "since": week[3].isoformat()}}


def _seedable(monkeypatch, tmp_path):
    """The seed command pointed at a repository of its own: two committed
    reports in which chemistry reads nobody, twelve stored rows, and a ledger
    file with two faculty sources and no counts."""
    from scripts import source_freshness_report as cli

    health = _health(monkeypatch, SOURCE, "sample_faculty")
    repo = tmp_path / "repo"
    status = repo / "data" / "processed" / "collector_status.json"
    status.parent.mkdir(parents=True)

    def git(*args):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.name", "Seed Test")
    git("config", "user.email", "seed@example.invalid")
    for n in range(2):
        status.write_text(json.dumps({
            "source_health": {"generated_at": (MONDAY + timedelta(days=7 * n)).isoformat()},
            "sources": {SOURCE: {"status": "ok", "fetched": 1, "stale_unit_ledger": {"chem": _entry()}}}}))
        git("add", "data")
        git("commit", "-qm", f"run {n}")
    shards = tmp_path / "shards"
    shards.mkdir()
    (shards / "example.json").write_text(json.dumps(_rows("chem", 12, MONDAY - timedelta(days=40))))
    monkeypatch.setattr(cli, "SHARDS_DIR", shards)
    monkeypatch.setattr(cli, "PROJECT_ROOT", repo)
    path = tmp_path / "source_health.json"
    sh.save_ledger(health, path)
    monkeypatch.setattr(sh, "LEDGER_FILE", path)
    return cli, health, repo, path


def test_a_dry_run_of_the_seed_prints_the_list_and_writes_nothing(monkeypatch, tmp_path, capsys):
    cli, _, _, path = _seedable(monkeypatch, tmp_path)
    before = path.read_bytes()
    assert cli.main(["seed-unit-reads", "--dry-run"]) == 0
    out = [" ".join(line.split()) for line in capsys.readouterr().out.splitlines()]
    assert out[0] == "seed-unit-reads --dry-run: replayed 2 source run(s); would record:"
    (listed,) = (line for line in out if line.startswith("example/"))
    assert listed.startswith("example/chem rows= 12 last_seen=2026-09-23 ")
    assert listed.endswith(" runs= 2: 0 cards, no fetch failure recorded")
    assert "total: 1 units, 12 rows, 100.0% of 12 active faculty rows, counted 1 of 2 faculty sources" in out
    assert path.read_bytes() == before
    assert cli.main(["seed-unit-reads"]) == 0
    assert capsys.readouterr().out == "seed-unit-reads: replayed 2 source run(s) into source_health.json\n"
    assert path.read_bytes() != before


def test_seeding_refuses_a_shallow_clone_and_a_replay_that_counts_fewer_sources(monkeypatch, tmp_path, capsys):
    cli, health, repo, path = _seedable(monkeypatch, tmp_path)

    def refused(root, sentence):
        before = path.read_bytes()
        monkeypatch.setattr(cli, "PROJECT_ROOT", root)
        for argv in (["seed-unit-reads"], ["seed-unit-reads", "--dry-run"]):
            assert cli.main(argv) == 1
            assert capsys.readouterr().err == f"seed-unit-reads: nothing written: {sentence}\n"
            assert path.read_bytes() == before

    # One clone holds the newest report only.
    shallow = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", repo.as_uri(), str(shallow)],
                   check=True, capture_output=True)
    refused(shallow, "this is a shallow clone, and the counts are rebuilt from every committed "
                     "collector_status.json")

    # The whole history counts one source where the ledger has counts for two.
    for source in (SOURCE, "sample_faculty"):
        health["sources"][source]["faculty_unit_reads"] = {"active_rows": 1, "runs": 2, "unread": {}}
    sh.save_ledger(health, path)
    refused(repo, "the replay counts 1 faculty sources and the ledger it would replace has "
                  "counts for 2")

    del health["sources"]["sample_faculty"]["faculty_unit_reads"]
    sh.save_ledger(health, path)
    assert cli.main(["seed-unit-reads"]) == 0
    assert sh.load_ledger(path)["sources"][SOURCE]["faculty_unit_reads"]["unread"]["chem"]["runs"] == 2
