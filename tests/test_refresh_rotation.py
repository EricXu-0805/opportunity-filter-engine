"""Contracts for the canonical scheduled/manual refresh shard selection."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import refresh_rotation as rotation  # noqa: E402
from refresh_rotation import (  # noqa: E402
    ISOLATED_WEEKLY_SHARDS,
    NATIONAL_SHARD,
    WEEKLY_ROTATION,
    alert_decision,
    daily_national_sources,
    normalize_publication_unit,
    normalize_requested_shard,
    overlap_decision,
    registered_school_slugs,
    scheduled_shard,
    superseded_refresh_prs,
    target_shards,
    validate_rotation,
)

_REPO = Path(__file__).resolve().parents[1]
_SCRIPT = _REPO / "scripts" / "refresh_rotation.py"


def test_weekly_rotation_covers_every_registered_school_exactly_once():
    validate_rotation()
    scheduled = [
        slug
        for day in range(1, 7)
        for slug in WEEKLY_ROTATION[day]
    ]
    isolated = [
        slug
        for shards in ISOLATED_WEEKLY_SHARDS.values()
        for slug in shards
    ]
    combined = [*scheduled, *isolated]
    assert set(combined) == registered_school_slugs()
    assert len(combined) == len(set(combined))
    assert WEEKLY_ROTATION[7] == (NATIONAL_SHARD,)


def test_scheduled_shard_is_deterministic():
    assert scheduled_shard(2).startswith("ucb,mit,usc,umn")
    assert scheduled_shard(7) == NATIONAL_SHARD
    assert "ucd" not in scheduled_shard(6).split(",")
    with pytest.raises(ValueError, match="weekday"):
        scheduled_shard(8)
    # No isolated batch is registered on any day since UC Davis left the
    # supported set (src/school_scope.py) -- it was the only entry.
    for day in range(1, 8):
        with pytest.raises(ValueError, match="no isolated"):
            scheduled_shard(day, isolated=True)


@pytest.mark.parametrize(
    "payload",
    [
        "uw, national",
        "uw,national",
        "UW",
        "uw,uw",
        "uw;echo-pwned",
        "$(touch-pwned)",
        "not-a-real-school",
        "ucd,uw",
    ],
)
def test_manual_shard_rejects_injection_duplicates_and_unknowns(payload):
    with pytest.raises(ValueError):
        normalize_requested_shard(payload, allow_full=True)


def test_manual_shard_normalizes_only_valid_known_values():
    assert normalize_requested_shard("uw,wisc") == "uw,wisc"
    assert normalize_requested_shard("national") == "national"
    assert normalize_requested_shard("", allow_full=True) == ""


def test_publication_unit_accepts_only_bounded_canonical_units():
    monday = scheduled_shard(1)
    assert normalize_publication_unit(monday) == monday
    assert normalize_publication_unit("uw") == "uw"
    assert normalize_publication_unit("national") == "national"

    with pytest.raises(ValueError, match="explicit"):
        normalize_publication_unit("")
    with pytest.raises(ValueError, match="canonical"):
        normalize_publication_unit("uw,wisc")


def test_target_shards_are_bounded_to_the_authorized_selection():
    assert target_shards("uw,wisc") == ("uw", "wisc")
    assert target_shards("national") == ("national",)
    full = target_shards("")
    assert set(full) == {*registered_school_slugs(), NATIONAL_SHARD}
    assert len(full) == len(registered_school_slugs()) + 1


def test_every_scheduled_day_reads_the_internship_list_and_only_sunday_the_rest_of_national():
    """National.json had one day of the week, and the internship list closes
    listings every day: on 2026-11-20 main showed 5,133 internships open, read
    on 2026-11-01, and the list no longer held 1,546 of them (M193)."""
    from src.collectors.refresh_all import validate_shard_selection
    from src.collectors.refresh_contract import (
        NATIONAL_SOURCES,
        expected_sources,
        national_campus_sources,
    )

    national = NATIONAL_SOURCES | national_campus_sources()
    for day in range(1, 7):
        shard = scheduled_shard(day)
        daily = daily_national_sources(shard)
        assert daily == ("simplify_internships",), day
        # What the rotation names is what the refresh takes, and all it then reads of national.
        validate_shard_selection(set(shard.split(",")), national_sources=set(daily))
        read = expected_sources(set(shard.split(",")), national=False, deep=True, national_sources=set(daily))
        assert set(read) & national == {"simplify_internships"}, day
    # Sunday's run is the national shard's: it reads the list with every other national source.
    assert scheduled_shard(7) == NATIONAL_SHARD and daily_national_sources(NATIONAL_SHARD) == ()
    assert national <= set(expected_sources(None, national=True, deep=True))

    assert _cli("--day", "5", "--daily-sources").stdout == "simplify_internships\n"
    assert _cli("--day", "7", "--daily-sources").stdout == "\n"
    assert _cli("--schools", scheduled_shard(2), "--daily-sources").stdout == "simplify_internships\n"


def test_a_run_that_also_read_the_internship_list_is_authorized_for_national_json():
    assert target_shards("uw,wisc", ("simplify_internships",)) == ("uw", "wisc", "national")
    assert target_shards("national", ("simplify_internships",)) == ("national",)
    with pytest.raises(ValueError, match="not a national source a school shard can refresh"):
        target_shards("uw,wisc", ("nsf_reu",))

    out = _cli("--schools", "uw,wisc", "--allow-full", "--targets", "--national-sources", "simplify_internships")
    assert (out.returncode, out.stdout) == (0, "uw,wisc,national\n"), out.stderr
    assert _cli("--schools", "uw,wisc", "--allow-full", "--targets").stdout == "uw,wisc\n"
    assert _cli("--schools", "uw", "--allow-full", "--targets", "--national-sources", "nsf_reu").returncode != 0


class TestBrowserDetection:
    """The workflow installs Chromium only when the shard needs it. That list
    used to be a hardcoded alternation in refresh-data.yml missing 11
    render-mode schools; they collected anyway only because the install is
    per-RUN and every shard happened to contain a listed school. Nothing
    enforced that coincidence, and the failure it guards is silent:
    _render_soup lazy-imports Playwright and degrades to None, which is
    indistinguishable from an unreachable directory, while the source still
    reports "ok". Derived from the configs, it cannot drift."""

    def test_every_render_config_is_detected(self):
        import importlib
        import pkgutil

        import src.collectors.schools as schools_pkg
        from scripts.refresh_rotation import browser_schools

        detected = browser_schools()
        for module in pkgutil.iter_modules(schools_pkg.__path__):
            if not module.name.endswith("_faculty"):
                continue
            config = getattr(
                importlib.import_module(f"src.collectors.schools.{module.name}"),
                "SCHOOL", None,
            )
            if not isinstance(config, dict):
                continue
            renders = any(
                isinstance(block, dict)
                and (
                    block.get("render")
                    or (isinstance(block.get("profile_enrich"), dict)
                        and block["profile_enrich"].get("render"))
                )
                for dept in config.get("departments", [])
                for block in dept.values()
            )
            if renders:
                assert config["school_slug"] in detected, (
                    f"{config['school_slug']} renders but the workflow would "
                    "not install Chromium for its shard — its render "
                    "departments would silently collect nothing"
                )

    def test_every_campus_render_source_is_detected(self):
        """The campus half of the same guarantee.

        campus_graph configs carry ``sources``, not ``departments``, and live
        in ``<slug>.py`` rather than ``<slug>_faculty.py`` — so the scan above
        never saw them. uva is the case that proves it matters: its faculty
        config needs no browser, so nothing else would have put it in this set,
        and its Cloudflare-walled UGR hub would have crawled with a plain GET
        on every shard day and reported an unreachable page.
        """
        import importlib
        import pkgutil

        import src.collectors.schools as schools_pkg
        from scripts.refresh_rotation import browser_schools

        detected = browser_schools()
        for module in pkgutil.iter_modules(schools_pkg.__path__):
            if module.name.endswith("_faculty") or module.name.startswith("_"):
                continue
            config = getattr(
                importlib.import_module(f"src.collectors.schools.{module.name}"),
                "SCHOOL", None,
            )
            if not isinstance(config, dict):
                continue
            if any(isinstance(source, dict) and source.get("render")
                   for source in config.get("sources", [])):
                assert config["school_slug"] in detected, (
                    f"{config['school_slug']} has a render campus source but "
                    "the workflow would not install Chromium for its shard — "
                    "the crawl would degrade to None and read as unreachable"
                )

    def test_uva_needs_the_browser_for_its_campus_source_alone(self):
        # Named rather than left to the sweep above: uva is the school whose
        # ONLY render config is a campus source, so it is the one a regression
        # in the campus branch would drop out of the set.
        from scripts.refresh_rotation import browser_schools

        assert "uva" in browser_schools()

    @pytest.mark.parametrize("slug", ["uiuc", "ucsb"])
    def test_school_collectors_outside_the_config_engines_get_a_browser(self, slug):
        from scripts.refresh_rotation import browser_schools

        assert slug in browser_schools()

    def test_national_day_skips_the_browser_install(self):
        from scripts.refresh_rotation import shard_needs_browser

        assert shard_needs_browser("national") is False

    def test_a_render_source_open_to_every_school_needs_the_browser_on_the_national_day(
            self, monkeypatch):
        # refresh_all crawls it on the national shard's run, not on the school's.
        from scripts.refresh_rotation import shard_needs_browser
        from src.collectors.schools.stanford import SCHOOL as STANFORD

        [source] = [s for s in STANFORD["sources"] if s["emit"] == "open"]
        monkeypatch.setitem(source, "render", True)
        assert shard_needs_browser("national") is True

    def test_full_refresh_installs_the_browser(self):
        from scripts.refresh_rotation import shard_needs_browser

        assert shard_needs_browser("") is True

    def test_browserless_single_school_skips_the_install(self):
        from scripts.refresh_rotation import shard_needs_browser

        assert shard_needs_browser("wisc") is False


# --- Overlap between refresh runs -------------------------------------------
#
# Scheduled and manual refreshes sit in separate concurrency groups, so GitHub
# never keeps them apart. Only manual dispatches used to check: a scheduled run
# never looked for a manual one. On 2026-10-02 a cron that fired 5.5 h late ran
# for two hours beside a manual dispatch of the same shard.

MANUAL, SCHEDULED = "workflow_dispatch", "schedule"


def _runs(*runs):
    """A workflow-runs API payload: one (id, event[, status]) per run."""
    rows = [(*run, "in_progress")[:3] for run in runs]
    return {
        "total_count": len(rows),
        "workflow_runs": [
            {"id": run_id, "event": event, "status": status}
            for run_id, event, status in rows
        ],
    }


class TestOverlapDecision:
    def test_a_scheduled_run_cancels_the_manual_run_already_in_progress(self):
        # Manual first, then the schedule fires: production wins.
        decision = overlap_decision(SCHEDULED, 200, _runs((100, MANUAL), (200, SCHEDULED)))
        assert (decision.action, decision.cancel) == ("cancel", (100,))
        assert decision.level == "warning"
        assert "100" in decision.message

    def test_a_manual_run_defers_to_the_scheduled_run_already_in_progress(self):
        decision = overlap_decision(MANUAL, 300, _runs((200, SCHEDULED), (300, MANUAL)))
        assert (decision.action, decision.cancel) == ("defer", ())
        assert decision.level == "error"
        assert "200" in decision.message

    def test_several_runs_in_progress(self):
        scheduled = overlap_decision(
            SCHEDULED, 400, _runs((300, MANUAL), (100, MANUAL), (400, SCHEDULED)))
        assert (scheduled.action, scheduled.cancel) == ("cancel", (100, 300))

        manual = overlap_decision(MANUAL, 500, _runs((400, SCHEDULED), (300, MANUAL), (500, MANUAL)))
        assert (manual.action, manual.cancel) == ("defer", ())
        assert "300" in manual.message and "400" in manual.message

    def test_a_scheduled_run_never_cancels_another_scheduled_run(self):
        # The schedule's own concurrency group queues scheduled runs, so a
        # second one in progress means that group was bypassed. Killing the
        # other day's production run is not this guard's call.
        both = overlap_decision(SCHEDULED, 500, _runs((300, SCHEDULED), (400, MANUAL)))
        assert (both.action, both.cancel) == ("cancel", (400,))
        assert "300" in both.message

        alone = overlap_decision(SCHEDULED, 500, _runs((300, SCHEDULED)))
        assert (alone.action, alone.cancel, alone.level) == ("proceed", (), "warning")
        assert "300" in alone.message

    @pytest.mark.parametrize("payload", [
        pytest.param(None, id="request-failed"),
        pytest.param({"message": "Server Error", "status": "500"}, id="error-body"),
        pytest.param([], id="not-an-object"),
        pytest.param({"workflow_runs": [{"id": "100", "event": MANUAL, "status": "in_progress"}]},
                     id="string-id"),
        pytest.param({"workflow_runs": [{"id": 100, "status": "in_progress"}]}, id="no-event"),
    ])
    def test_a_failed_listing_defers_a_manual_run_and_lets_production_proceed(self, payload):
        manual = overlap_decision(MANUAL, 300, payload)
        assert (manual.action, manual.level) == ("defer", "error")

        scheduled = overlap_decision(SCHEDULED, 300, payload)
        assert (scheduled.action, scheduled.cancel, scheduled.level) == ("proceed", (), "warning")
        assert "could not" in scheduled.message.lower()

    def test_only_other_runs_in_progress_count(self):
        for event in (MANUAL, SCHEDULED):
            alone = overlap_decision(event, 300, _runs((300, event)))
            assert (alone.action, alone.cancel, alone.level) == ("proceed", (), "info")

            # A finished run, or one still waiting for a runner, does not hold
            # the corpus; a queued manual run checks for itself when it starts.
            idle = overlap_decision(
                event, 300, _runs((100, MANUAL, "completed"), (200, MANUAL, "queued"), (300, event)))
            assert (idle.action, idle.cancel) == ("proceed", ())

    def test_an_unknown_event_defers_like_a_manual_run(self):
        decision = overlap_decision("repository_dispatch", 300, _runs((200, SCHEDULED)))
        assert decision.action == "defer"
        assert overlap_decision(SCHEDULED, 300, _runs((200, "repository_dispatch"))).cancel == (200,)


class TestAlertDecision:
    """A run the overlap guard stood aside is not a failed refresh.

    The guard step fails a deferring manual run, and a scheduled run cancels a
    manual one; the alert step runs on failure() || cancelled(), so both sent
    "data refresh FAILED" while the refresh they yielded to was running.
    """

    def test_a_manual_run_that_deferred_to_a_refresh_in_progress_does_not_alert(self):
        decision = alert_decision(MANUAL, 300, "failure", "defer", _runs((200, SCHEDULED), (300, MANUAL)))
        assert decision.send is False
        assert "200" in decision.message

    def test_a_manual_run_a_scheduled_run_cancelled_does_not_alert(self):
        decision = alert_decision(MANUAL, 100, "cancelled", "proceed", _runs((100, MANUAL), (200, SCHEDULED)))
        assert decision.send is False
        assert "200" in decision.message
        # The guard may have been cancelled before it wrote its outcome.
        assert alert_decision(MANUAL, 100, "cancelled", "", _runs((200, SCHEDULED))).send is False

    def test_a_real_failure_of_a_manual_run_alerts(self):
        assert alert_decision(MANUAL, 300, "failure", "proceed", _runs((300, MANUAL))).send is True
        # A scheduled run in progress does not excuse a failure the guard did
        # not cause: only a cancellation is the guard's.
        assert alert_decision(MANUAL, 300, "failure", "proceed", _runs((200, SCHEDULED))).send is True

    def test_a_cancellation_that_is_not_the_guards_alerts(self):
        # timeout-minutes or a person: no scheduled run is there to have done it.
        assert alert_decision(MANUAL, 300, "cancelled", "proceed", _runs((300, MANUAL))).send is True
        assert alert_decision(MANUAL, 300, "cancelled", "proceed", _runs()).send is True

    def test_a_deferral_with_nothing_left_running_alerts(self):
        # The guard deferred blind (it could not list the runs) or the refresh
        # it yielded to has gone: the dispatch did not happen and nothing
        # else is refreshing, so the operator must re-dispatch.
        assert alert_decision(MANUAL, 300, "failure", "defer", _runs((300, MANUAL))).send is True

    def test_a_guard_that_could_not_decide_alerts(self):
        decision = alert_decision(MANUAL, 300, "failure", "undecided", _runs((200, SCHEDULED)))
        assert decision.send is True

    @pytest.mark.parametrize("payload", [None, {"message": "Server Error"}, []])
    def test_an_unanswered_listing_alerts(self, payload):
        assert alert_decision(MANUAL, 300, "failure", "defer", payload).send is True
        assert alert_decision(MANUAL, 300, "cancelled", "proceed", payload).send is True

    def test_a_scheduled_run_always_alerts(self):
        # Production is never deferred or cancelled by the guard.
        for status, outcome in (("failure", "proceed"), ("cancelled", "cancel"),
                                ("failure", "defer"), ("cancelled", "proceed")):
            decision = alert_decision(SCHEDULED, 200, status, outcome,
                                      _runs((100, MANUAL), (200, SCHEDULED), (300, SCHEDULED)))
            assert decision.send is True, (status, outcome)


def _cli(*args, stdin=""):
    return subprocess.run(
        [sys.executable, str(_SCRIPT), *args], input=stdin, capture_output=True, text=True, cwd=_REPO,
    )


class TestOverlapCli:
    def test_prints_the_action_and_annotates_the_reason(self, tmp_path):
        runs = tmp_path / "runs.json"
        runs.write_text(json.dumps(_runs((100, MANUAL), (101, MANUAL), (200, SCHEDULED))))

        out = _cli("--overlap", "--event", SCHEDULED, "--run-id", "200", "--runs", str(runs))
        assert out.returncode == 0, out.stderr
        assert out.stdout == "cancel 100 101\n"
        assert out.stderr.startswith("::warning::")

        out = _cli("--overlap", "--event", MANUAL, "--run-id", "300", "--runs", str(runs))
        assert (out.returncode, out.stdout) == (0, "defer\n")
        assert out.stderr.startswith("::error::")

    @pytest.mark.parametrize("contents", ["", "{not json", '{"message": "Bad credentials"}'])
    def test_an_empty_or_unreadable_listing_is_a_failed_request(self, tmp_path, contents):
        runs = tmp_path / "runs.json"
        runs.write_text(contents)
        scheduled = _cli("--overlap", "--event", SCHEDULED, "--run-id", "2", "--runs", str(runs))
        assert (scheduled.returncode, scheduled.stdout) == (0, "proceed\n")
        assert scheduled.stderr.startswith("::warning::")
        manual = _cli("--overlap", "--event", MANUAL, "--run-id", "2", "--runs", str(tmp_path / "absent.json"))
        assert (manual.returncode, manual.stdout) == (0, "defer\n")

    def test_runs_from_a_lone_copy_of_this_file(self, tmp_path):
        # The workflow asks before it checks the repository out: it fetches
        # this one file and runs it with the runner's own python3. Anything
        # this module imports from the repository at load time would crash it
        # there, and a crashed guard lets every scheduled run through.
        lone = tmp_path / "a" / "b" / "refresh_rotation.py"
        lone.parent.mkdir(parents=True)
        shutil.copy(_SCRIPT, lone)
        runs = tmp_path / "runs.json"
        runs.write_text(json.dumps(_runs((100, MANUAL))))
        out = subprocess.run(
            [sys.executable, "-I", str(lone), "--overlap", "--event", SCHEDULED,
             "--run-id", "200", "--runs", str(runs)],
            capture_output=True, text=True, cwd=tmp_path,
        )
        assert (out.returncode, out.stdout) == (0, "cancel 100\n"), out.stderr


class TestAlertCli:
    def test_prints_send_or_skip(self, tmp_path):
        runs = tmp_path / "runs.json"
        runs.write_text(json.dumps(_runs((200, SCHEDULED), (300, MANUAL))))
        args = ("--alert", "--event", MANUAL, "--run-id", "300", "--runs", str(runs))
        out = _cli(*args, "--job-status", "failure", "--guard", "defer")
        assert (out.returncode, out.stdout) == (0, "skip\n"), out.stderr
        assert "200" in out.stderr
        out = _cli(*args, "--job-status", "failure", "--guard", "proceed")
        assert (out.returncode, out.stdout) == (0, "send\n"), out.stderr

    def test_an_empty_or_unreadable_listing_sends(self, tmp_path):
        runs = tmp_path / "runs.json"
        runs.write_text("")
        for path in (runs, tmp_path / "absent.json"):
            out = _cli("--alert", "--event", MANUAL, "--run-id", "300", "--runs", str(path),
                       "--job-status", "failure", "--guard", "defer")
            assert (out.returncode, out.stdout) == (0, "send\n"), out.stderr

    def test_needs_the_job_status(self, tmp_path):
        out = _cli("--alert", "--event", MANUAL, "--run-id", "300", "--runs", str(tmp_path / "r.json"))
        assert out.returncode != 0


# --- Which group a scheduled run reads ---------------------------------------
#
# The group used to be the UTC weekday at the moment the run started. GitHub
# starts scheduled runs late, and later every week: the fire of Tuesday
# 2026-12-01 started on Wednesday at 02:01Z and read Wednesday's group, no run
# was created for the 12-02 fire, and Tuesday's fifteen schools went from
# 2026-11-24 to at least 2026-12-08 without a read. Saturday 2026-10-10 was
# lost the same way.


def _at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


# The ledger on main when that Wednesday run started (commit ca752f4da): each
# group read on its own weekday the week before.
_WEEK_OF_1123 = {
    1: _at("2026-11-30T22:38:22"), 2: _at("2026-11-24T20:18:52"), 3: _at("2026-11-25T20:27:30"),
    4: _at("2026-11-26T18:16:00"), 5: _at("2026-11-27T19:23:31"), 6: _at("2026-11-28T18:35:59"),
    7: _at("2026-11-29T15:35:01"),
}


class TestDueWeekday:
    def test_the_fire_that_started_a_day_late_and_the_ones_after_it(self):
        reads = dict(_WEEK_OF_1123)
        # Tuesday's fire, started Wednesday 02:01Z: the day's own group first.
        assert rotation.due_weekday(_at("2026-12-02T02:01:37"), reads) == 3
        reads[3] = _at("2026-12-02T05:09:06")
        # Any later start that Wednesday finds Wednesday read and Tuesday missed.
        for later in ("2026-12-02T06:07:00", "2026-12-02T14:21:00", "2026-12-02T23:59:59"):
            assert rotation.due_weekday(_at(later), reads) == 2, later
        reads[2] = _at("2026-12-02T18:40:00")
        assert rotation.due_weekday(_at("2026-12-02T23:59:59"), reads) is None
        assert rotation.due_weekday(_at("2026-12-03T06:57:24"), reads) == 4
        reads[4] = _at("2026-12-03T09:45:56")
        assert rotation.due_weekday(_at("2026-12-03T19:00:00"), reads) is None

    def test_with_nothing_missed_it_is_the_weekday_and_a_second_fire_reads_nothing(self):
        reads = dict(_WEEK_OF_1123)
        start = _at("2026-12-01T06:07:00")
        for offset in range(21):
            first = start + timedelta(days=offset)
            day = first.isoweekday()
            assert rotation.due_weekday(first, reads) == day
            reads[day] = first + timedelta(hours=4)
            assert rotation.due_weekday(first + timedelta(hours=12, minutes=20), reads) is None

    def test_a_read_early_in_the_day_still_counts_at_its_end(self):
        # Replaying the measured delays with a second fire a day: Thursday's
        # group published at 02:17Z and a fire started at 23:37Z, more than
        # twenty hours on and the same day.
        reads = {**_WEEK_OF_1123, 4: _at("2026-10-15T02:17:00")}
        for day in (1, 2, 3, 5, 6, 7):
            reads[day] = _at("2026-10-14T12:00:00")
        assert rotation.due_weekday(_at("2026-10-15T23:37:00"), reads) is None

    def test_a_group_read_the_day_before_its_weekday_is_still_read_on_it(self):
        # Thursday's group, caught up on Wednesday for the week it missed. The
        # day's own read is the run that carries the day: the internship list,
        # the deadline pass, the check-in. Counting Wednesday's read as
        # Thursday's left a Thursday on which both fires read nothing.
        reads = {day: _at("2026-09-09T12:00:00") for day in range(1, 8)}
        reads[4] = _at("2026-09-09T08:38:00")
        for thursday in ("2026-09-10T06:03:00", "2026-09-10T18:30:00"):
            assert rotation.due_weekday(_at(thursday), reads) == 4
        # Once read on its day it is not read again that day.
        assert rotation.due_weekday(_at("2026-09-10T18:30:00"), {**reads, 4: _at("2026-09-10T09:40:00")}) is None

    def test_until_todays_group_is_read_today_a_run_reads_it(self):
        """Whatever was read before today, a run starting today finds today's
        group owed until a run that reached main has read it today."""
        start = _at("2026-12-01T00:00:00")
        for hours in range(0, 24 * 14, 7):
            now = start + timedelta(hours=hours)
            midnight = now.replace(hour=0)
            for before in (timedelta(seconds=1), timedelta(hours=9), timedelta(days=3)):
                reads = dict.fromkeys(range(1, 8), midnight - before)
                assert rotation.due_weekday(now, reads) == now.isoweekday(), (now, before)
            assert rotation.due_weekday(now, dict.fromkeys(range(1, 8), midnight)) is None

    def test_owed_means_no_read_since_the_weekday_last_began(self):
        # Wednesday 2026-12-02: Wednesday's group counts from Wednesday 00:00,
        # Tuesday's from Tuesday 00:00, Thursday's from Thursday 11-26 00:00.
        fresh = {day: _at("2026-12-02T00:30:00") for day in range(1, 8)}
        now = _at("2026-12-02T12:00:00")
        assert rotation.due_weekday(now, fresh) is None
        for day, since in ((3, "2026-12-02T00:00:00"), (2, "2026-12-01T00:00:00"), (1, "2026-11-30T00:00:00"),
                           (7, "2026-11-29T00:00:00"), (6, "2026-11-28T00:00:00"), (5, "2026-11-27T00:00:00")):
            assert rotation.due_weekday(now, {**fresh, day: _at(since)}) is None, day
            assert rotation.due_weekday(now, {**fresh, day: _at(since) - timedelta(seconds=1)}) == day, day

    def test_a_group_whose_weekday_is_tomorrow_waits_for_it(self):
        # Thursday's group missed Thursday 2026-11-26. A spare run reads it on
        # any day but the Wednesday after: Thursday's first run reads it
        # whatever Wednesday did, so a read on Wednesday is a second scrape of
        # sixteen schools within a day.
        fresh = {day: _at("2026-12-02T00:30:00") for day in range(1, 8)}
        missed = {**fresh, 4: _at("2026-11-19T18:00:00")}
        assert rotation.due_weekday(_at("2026-12-02T18:27:00"), missed) is None
        assert rotation.due_weekday(_at("2026-12-03T06:07:00"), missed) == 4
        for spare in ("2026-11-27T18:27:00", "2026-11-28T18:27:00", "2026-11-29T18:27:00",
                      "2026-11-30T18:27:00", "2026-12-01T18:27:00"):
            now = _at(spare)
            read_today = {day: now.replace(hour=0) for day in range(1, 8)}
            assert rotation.due_weekday(now, {**read_today, 4: missed[4]}) == 4, spare

    def test_todays_group_goes_first_however_long_another_has_waited(self):
        # A group whose run keeps failing is the oldest at every start; it must
        # not take the day's own group's turn.
        reads = {**_WEEK_OF_1123, 2: _at("2026-10-06T16:15:00")}
        assert rotation.due_weekday(_at("2026-12-02T02:01:37"), reads) == 3
        assert rotation.due_weekday(_at("2026-12-02T02:01:37"), {**reads, 2: None}) == 3

    def test_one_group_that_missed_its_day_has_every_spare_run_until_it_is_read(self):
        reads = {**_WEEK_OF_1123, 3: _at("2026-12-02T05:09:06")}
        assert rotation.due_weekday(_at("2026-12-02T14:21:00"), reads) == 2
        # A group the ledger has never seen read has missed its day too.
        assert rotation.due_weekday(_at("2026-12-02T14:21:00"), {**reads, 2: _at("2026-12-01T09:00:00"),
                                                                  7: None}) == 7
        for day in ("2026-12-03", "2026-12-04", "2026-12-05", "2026-12-06"):
            now = _at(f"{day}T18:27:00")
            reads[now.isoweekday()] = now.replace(hour=9)
            assert rotation.due_weekday(now, reads) == 2, day

    @pytest.mark.parametrize("waiting, days", [
        ((1, 2), ("2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05")),
        ((1, 2, 3), ("2026-12-03", "2026-12-04", "2026-12-05")),
    ])
    def test_groups_that_missed_one_weekday_take_the_spare_runs_by_turns_one_day_each(self, waiting, days):
        """None of them is read in these days, as when each fails at every
        try: with n waiting, any n days in a row give each of them one."""
        monday = _at("2026-11-30T00:00:00")
        stale = {day: monday + timedelta(days=day - 1) - timedelta(days=7) for day in waiting}
        picks = []
        for day in days:
            now = _at(f"{day}T18:27:00")
            reads = {**dict.fromkeys(range(1, 8), now), **stale}
            picks.append(rotation.due_weekday(now, reads))
            # Every spare run of one day goes to the same group.
            assert rotation.due_weekday(now.replace(hour=23), reads) == picks[-1]
        for first in range(len(days) - len(waiting) + 1):
            assert sorted(picks[first:first + len(waiting)]) == sorted(waiting), picks

    def test_a_group_that_missed_more_has_its_weekday_and_the_spare_runs_of_one_day_a_week(self):
        """Monday's and Tuesday's groups have failed since October and every
        other group is read each morning. Each of the two has its own weekday
        and the spare runs of the third day after it, and they never share a
        day. At every spare run a failing group was read seven times a week."""
        picks = {}
        for offset in range(9):
            now = _at("2026-12-02T18:27:00") + timedelta(days=offset)
            reads = {**dict.fromkeys(range(1, 8), now.replace(hour=9)),
                     1: _at("2026-10-05T16:00:00"), 2: _at("2026-10-06T16:15:00")}
            picks[f"{now:%a %d}"] = rotation.due_weekday(now, reads)
            # Every spare run of one day goes to the same group.
            assert rotation.due_weekday(now.replace(hour=23), reads) == picks[f"{now:%a %d}"]
        assert picks == {"Wed 02": None, "Thu 03": 1, "Fri 04": 2, "Sat 05": None, "Sun 06": None,
                         "Mon 07": 1, "Tue 08": 2, "Wed 09": None, "Thu 10": 1}

    def test_a_group_that_missed_one_weekday_goes_before_one_that_missed_more(self):
        # Tuesday's group has not been read since October: two of its own days
        # and the spare runs between them is a group that fails, and it is the
        # one read longest ago at every start. Thursday's lost its fire once.
        reads = {**_WEEK_OF_1123, 2: _at("2026-10-06T16:15:00"), 3: _at("2026-12-02T09:00:00")}
        for day in ("2026-12-04", "2026-12-05", "2026-12-06", "2026-12-07", "2026-12-08"):
            now = _at(f"{day}T18:27:00")
            reads[now.isoweekday()] = now.replace(hour=9)
            assert rotation.due_weekday(now, reads) == 4, day
        reads[4] = _at("2026-12-08T21:30:00")
        assert rotation.due_weekday(_at("2026-12-08T23:00:00"), reads) is None  # Tuesday's was read today
        # With nobody ahead of it, Tuesday's group has the spare runs of its
        # third day, Friday, and of no other.
        late = {**reads, 2: _at("2026-10-06T16:15:00"), 3: _at("2026-12-09T09:00:00")}
        assert rotation.due_weekday(_at("2026-12-09T18:27:00"), late) is None
        late.update({4: _at("2026-12-10T09:00:00"), 5: _at("2026-12-11T09:00:00")})
        assert rotation.due_weekday(_at("2026-12-11T18:27:00"), late) == 2
        # A group never seen read has missed more than one.
        never = {**_WEEK_OF_1123, 2: None, 3: _at("2026-12-02T09:00:00"), 5: _at("2026-12-04T09:00:00")}
        assert rotation.due_weekday(_at("2026-12-04T18:27:00"), never) == 4

    def test_a_group_that_fails_at_every_try_does_not_keep_another_waiting_for_its_weekday(self):
        """Tuesday's group has failed since October; Thursday's lost both
        fires of 2026-12-03. Two fires a day, a run publishing three hours
        after it starts unless it read Tuesday's group."""
        reads = {**_WEEK_OF_1123, 2: _at("2026-10-06T16:15:00"), 3: _at("2026-12-02T09:00:00")}
        read = []
        for offset in range(7):
            for fire in ("06:07:00", "18:27:00"):
                now = _at(f"2026-12-04T{fire}") + timedelta(days=offset)
                day = rotation.due_weekday(now, reads)
                read.append((f"{now:%a %H}", day))
                if day not in (None, 2):
                    reads[day] = now + timedelta(hours=3)
        # No group but Tuesday's lost its own day's first run to it,
        assert [day for _, day in read[::2]] == [5, 6, 7, 1, 2, 3, 4]
        # Thursday's group was read the day after the one it missed. That
        # was Friday, the one day whose spare run the failing group may have,
        # so this week it had the two runs of its own day and no other.
        assert dict(read[1::2]) == {"Fri 18": 4, "Sat 18": None, "Sun 18": None, "Mon 18": None, "Tue 18": 2,
                                    "Wed 18": None, "Thu 18": None}

    def test_the_monday_after_the_national_run_failed_with_tuesdays_group_thirteen_days_old(self):
        # main on 2026-12-07 (def613143): the fire of Tuesday 12-01 read
        # Wednesday's group and Sunday's run failed at the data-quality gate.
        reads = {1: _at("2026-11-30T22:38:22"), 2: _at("2026-11-24T20:18:52"), 3: _at("2026-12-02T05:09:06"),
                 4: _at("2026-12-03T09:45:56"), 5: _at("2026-12-04T18:47:07"), 6: _at("2026-12-05T19:34:27"),
                 7: _at("2026-11-29T15:35:01")}
        assert rotation.due_weekday(_at("2026-12-07T09:00:00"), reads) == 1
        reads[1] = _at("2026-12-07T13:00:00")
        # Tuesday's group has its own day tomorrow; the spare run is Sunday's.
        assert rotation.due_weekday(_at("2026-12-07T18:27:00"), reads) == 7
        failed = dict(reads)
        reads[7] = _at("2026-12-07T19:30:00")
        assert rotation.due_weekday(_at("2026-12-08T06:07:00"), reads) == 2
        reads[2] = failed[2] = _at("2026-12-08T10:00:00")
        # Nothing is owed from Tuesday's first run on, the second day,
        assert rotation.due_weekday(_at("2026-12-08T18:27:00"), reads) is None
        # unless the national run failed again: then it is tried again.
        assert rotation.due_weekday(_at("2026-12-08T18:27:00"), failed) == 7

    def test_a_read_that_did_not_reach_main_leaves_the_group_owed(self):
        reads = dict(_WEEK_OF_1123)
        # Tuesday's run failed: the second fire of the day asks again.
        assert rotation.due_weekday(_at("2026-12-01T10:00:00"), reads) == 2
        assert rotation.due_weekday(_at("2026-12-01T22:30:00"), reads) == 2
        # Wednesday reads its own group, and then Tuesday's.
        assert rotation.due_weekday(_at("2026-12-02T10:00:00"), reads) == 3
        reads[3] = _at("2026-12-02T14:00:00")
        assert rotation.due_weekday(_at("2026-12-02T22:30:00"), reads) == 2
        # That run was cancelled, or stopped at a gate: Thursday asks again.
        assert rotation.due_weekday(_at("2026-12-03T06:07:00"), reads) == 4
        reads[4] = _at("2026-12-03T09:45:56")
        assert rotation.due_weekday(_at("2026-12-03T18:27:00"), reads) == 2

    def test_the_weekday_is_the_utc_one_whatever_offset_the_clock_carries(self):
        # 20:00 on Wednesday in Chicago is 02:00 on Thursday in UTC, and the
        # rotation's days are UTC days: Thursday's group, not Tuesday's as a
        # spare run of that Wednesday.
        reads = {**_WEEK_OF_1123, 3: _at("2026-12-02T09:00:00")}
        chicago = datetime.fromisoformat("2026-12-02T20:00:00-06:00")
        assert rotation.due_weekday(_at("2026-12-03T02:00:00"), reads) == 4
        assert rotation.due_weekday(chicago, reads) == 4

    def test_a_group_has_missed_more_from_the_second_weekday_it_missed(self):
        """Where the line runs between a group that lost its fire and one
        that fails. Thursday's missed 2026-12-03 and no other; Tuesday's was
        last read one second before the Tuesday two weeks back began, so it
        missed that one and the next."""
        def picks(tuesdays_read):
            found = []
            for day in ("2026-12-04", "2026-12-05", "2026-12-06"):
                now = _at(f"{day}T18:27:00")
                found.append(rotation.due_weekday(now, {**dict.fromkeys(range(1, 8), now.replace(hour=9)),
                                                        4: _at("2026-11-26T12:00:00"), 2: tuesdays_read}))
            return found

        assert picks(_at("2026-11-23T23:59:59")) == [4, 4, 4]
        # Read at that midnight it missed one weekday, like Thursday's, and they take turns.
        alike = picks(_at("2026-11-24T00:00:00"))
        assert sorted(alike[:2]) == sorted(alike[1:]) == [2, 4]

    def test_it_names_a_weekday_of_the_rotation_or_nothing(self):
        start = _at("2026-12-01T00:00:00")
        for hours in range(0, 24 * 15, 5):
            due = rotation.due_weekday(start + timedelta(hours=hours), _WEEK_OF_1123)
            assert due is None or due in WEEKLY_ROTATION
        assert not ISOLATED_WEEKLY_SHARDS


def _ledger(shards=None, sources=None, rosters=None):
    """``rosters``: when each school's faculty source was last attempted; as published unless given."""
    rosters = (shards or {}) if rosters is None else rosters
    return {
        "schema_version": 1,
        "shards": {school: {"last_publish_at": stamp} for school, stamp in (shards or {}).items()},
        "sources": {name: {"school": school, "last_attempt_at": stamp}
                    for name, (school, stamp) in {
                        **{f"{school}_faculty": (school, stamp) for school, stamp in rosters.items()},
                        **(sources or {})}.items()},
    }


def _ledger_read(reads, rosters=None):
    """A ledger in which each weekday's group was last read at ``reads[weekday]``."""
    shards = {school: reads[day].isoformat() for day in range(1, 7) if day in reads
              for school in WEEKLY_ROTATION[day]}
    sources = {"nsf_reu": ("national", reads[7].isoformat())} if 7 in reads else {}
    return _ledger(shards, sources, rosters)


class TestLastReads:
    _OLD, _NEW = "2026-11-23T21:29:11.000001+00:00", "2026-11-30T22:38:22.960477+00:00"

    def test_a_school_group_was_read_when_half_its_shards_were_last_published(self):
        monday = WEEKLY_ROTATION[1]
        reads = rotation.last_reads(_ledger({school: self._NEW for school in monday}))
        assert reads[1] == datetime.fromisoformat(self._NEW)
        assert reads[2] is None

    def test_a_withheld_school_does_not_make_its_group_look_unread(self):
        # 2026-11-30: uiuc withheld, the other twenty Monday schools published.
        # The oldest stamp would put Monday's group behind Tuesday's, unread
        # since 2026-11-24, at every spare fire for as long as uiuc is withheld.
        stamps = {school: self._NEW for school in WEEKLY_ROTATION[1]} | {"uiuc": self._OLD}
        assert rotation.last_reads(_ledger(stamps))[1] == datetime.fromisoformat(self._NEW)

    def test_one_school_dispatched_by_hand_does_not_make_its_group_look_read(self):
        # The newest stamp would: a dispatch of schools=uiuc on a Monday morning
        # would cost the other twenty that week's read.
        stamps = {school: self._OLD for school in WEEKLY_ROTATION[1]} | {"uiuc": self._NEW}
        assert rotation.last_reads(_ledger(stamps))[1] == datetime.fromisoformat(self._OLD)
        partial = {school: self._OLD for school in WEEKLY_ROTATION[1]}
        partial.update({school: self._NEW for school in WEEKLY_ROTATION[1][:10]})
        assert rotation.last_reads(_ledger(partial))[1] == datetime.fromisoformat(self._OLD)
        partial[WEEKLY_ROTATION[1][10]] = self._NEW  # eleven of twenty-one
        assert rotation.last_reads(_ledger(partial))[1] == datetime.fromisoformat(self._NEW)

    def test_a_school_the_ledger_has_no_stamp_for_counts_as_never_published(self):
        tuesday = WEEKLY_ROTATION[2]
        stamps = {school: self._NEW for school in tuesday[:7]}  # seven of fifteen
        assert rotation.last_reads(_ledger(stamps))[2] is None
        stamps[tuesday[7]] = "not a date"
        assert rotation.last_reads(_ledger(stamps))[2] is None
        stamps[tuesday[7]] = self._OLD
        assert rotation.last_reads(_ledger(stamps))[2] == datetime.fromisoformat(self._OLD)

    def test_the_national_group_is_read_when_its_sources_are_attempted_not_when_its_shard_publishes(self):
        # Every scheduled day reads the internship list and writes
        # national.json, so the shard's own stamp is fresh daily.
        sunday, daily = "2026-11-29T15:35:01.946046+00:00", "2026-12-03T09:42:27.696117+00:00"
        sources = {name: ("national", sunday) for name in ("nsf_reu", "uiuc_sro", "example_external_research")}
        sources["simplify_internships"] = ("national", daily)
        ledger = _ledger({"national": "2026-12-03T09:45:56.139685+00:00"}, sources)
        assert rotation.last_reads(ledger)[7] == datetime.fromisoformat(sunday)
        # A source of another shard is not counted, nor a row left by a source since removed.
        ledger["sources"]["uiuc_faculty"] = {"school": "uiuc", "last_attempt_at": daily}
        ledger["sources"]["retired_external_research"] = {"school": "national",
                                                          "last_attempt_at": "2026-07-31T06:59:41+00:00"}
        assert rotation.last_reads(ledger)[7] == datetime.fromisoformat(sunday)

    def test_a_national_run_whose_shard_was_withheld_is_still_the_national_read(self):
        """Its sources were attempted, and national.json kept what Saturday's
        run wrote for the internship list. A school is read only once its
        shard was published since; the national group is read, and waits a
        week, as it did before the ledger chose the day."""
        saturday, sunday = "2026-12-05T19:34:27.000001+00:00", "2026-12-06T04:20:00.000001+00:00"
        sources = {name: ("national", sunday) for name in ("nsf_reu", "uiuc_sro", "simplify_internships")}
        assert rotation.last_reads(_ledger({"national": saturday}, sources))[7] == datetime.fromisoformat(sunday)

    def test_the_sources_a_school_day_reads_stay_a_minority_of_the_national_runs(self):
        """What keeps the daily internship read from passing for the national
        run: the national group's read is the attempt at least half of the
        national rows share."""
        from src.collectors.refresh_contract import expected_sources, shard_of_source

        national = set(expected_sources(None, national=True, deep=True))
        assert {shard_of_source(name) for name in national} == {NATIONAL_SHARD}
        for day in range(1, 7):
            daily = set(daily_national_sources(scheduled_shard(day)))
            assert daily <= national and 2 * len(daily) < len(national), day

    def test_a_quick_run_of_national_or_of_everything_is_the_national_groups_read(self):
        """Not so for a school group. A run with deep=false is to read the
        national sources a deep one reads and stamps an attempt on each, and
        no ledger row tells the two apart: a quick dispatch that reaches main
        on a Sunday before the scheduled run takes that week's deep read
        (RUNBOOK.md section 2 says so, and must stop if this does)."""
        from src.collectors import source_health
        from src.collectors.refresh_contract import expected_sources, shard_of_source

        def stamp(ledger, sources, when):
            # As refresh_all folds each source a run was to read.
            for name in sources:
                source_health.record_attempt(ledger, source=name, school=shard_of_source(name),
                                             outcome=source_health.SUCCESS_NONZERO, emitted=1, baseline=1, now=when)

        sunday, quick = _at("2026-12-06T07:00:00"), _at("2026-12-13T01:10:00")
        for dispatched in (expected_sources(None, national=True, deep=False),    # schools=national
                           expected_sources(None, national=False, deep=False)):  # schools empty: everything
            ledger = source_health.empty_ledger()
            stamp(ledger, expected_sources(None, national=True, deep=True), sunday)
            assert rotation.last_reads(ledger)[7] == sunday
            stamp(ledger, dispatched, quick)
            assert rotation.last_reads(ledger)[7] == quick

    @pytest.mark.parametrize("ledger", [None, [], {}, {"shards": [], "sources": "x"},
                                        {"shards": {"uiuc": "x"}, "sources": {"nsf_reu": None}}])
    def test_a_ledger_that_cannot_be_read_has_seen_nothing(self, ledger):
        assert rotation.last_reads(ledger) == dict.fromkeys(range(1, 8))

    def test_a_school_was_read_when_its_roster_was_attempted_and_that_reached_main(self):
        """A shard is published by every run that writes it: a quick dispatch
        of the group, or of everything, reads no roster and stamps them all."""
        monday, old, new = WEEKLY_ROTATION[1], datetime.fromisoformat(self._OLD), datetime.fromisoformat(self._NEW)
        published = {school: self._NEW for school in monday}
        attempted = {school: "2026-11-30T22:33:10.000001+00:00" for school in monday}
        # The deep run: rosters attempted, then published four minutes on.
        assert rotation.last_reads(_ledger(published, rosters=attempted))[1] == datetime.fromisoformat(
            attempted["uiuc"])
        # Published since without a roster read: the read is still the old one.
        assert rotation.last_reads(_ledger(published, rosters={school: self._OLD for school in monday}))[1] == old
        assert rotation.last_reads(_ledger(published, rosters={}))[1] is None
        # A quick run does read the uiuc roster; one school is not its group.
        assert rotation.last_reads(_ledger(published, rosters={school: self._OLD for school in monday}
                                           | {"uiuc": self._NEW}))[1] == old
        # Attempted and withheld: what the run read did not reach main.
        withheld = {school: self._OLD for school in monday}
        assert rotation.last_reads(_ledger(withheld, rosters=published))[1] == old
        assert new > old

    def test_a_school_with_a_source_per_department_was_read_at_the_newest_of_them(self):
        tuesday = WEEKLY_ROTATION[2]
        ledger = _ledger({school: self._NEW for school in tuesday}, rosters={
            school: self._NEW for school in tuesday if school != "ucb"})
        ledger["sources"]["ucb_eecs_faculty"] = {"school": "ucb", "last_attempt_at": self._OLD}
        ledger["sources"]["ucb_physics_faculty"] = {"school": "ucb", "last_attempt_at": self._NEW}
        # Not a roster: the campus programs are read by quick runs too.
        ledger["sources"]["mit_external_research"] = {"school": "mit", "last_attempt_at": "2026-12-06T00:00:00+00:00"}
        reads = rotation.last_reads(ledger)
        assert reads[2] == datetime.fromisoformat(self._NEW)
        del ledger["sources"]["ucb_physics_faculty"]
        for school in tuesday[1:8]:
            ledger["sources"][f"{school}_faculty"]["last_attempt_at"] = self._OLD
        assert rotation.last_reads(ledger)[2] == datetime.fromisoformat(self._OLD)

    def test_the_rows_that_say_a_roster_was_read_are_the_ones_only_a_deep_run_writes(self):
        from src.collectors.refresh_contract import expected_sources, shard_of_source
        from src.normalizers.deactivate_stale_faculty import FACULTY_SOURCES

        assert all(name.endswith("_faculty") for name in FACULTY_SOURCES)
        for day in range(1, 7):
            for school in WEEKLY_ROTATION[day]:
                deep = {name for name in expected_sources({school}, national=False, deep=True)
                        if name.endswith("_faculty")}
                assert deep and deep <= FACULTY_SOURCES, school
                assert {shard_of_source(name) for name in deep} == {school}
                quick = {name for name in expected_sources({school}, national=False, deep=False)
                         if name.endswith("_faculty")}
                assert quick == ({"uiuc_faculty"} if school == "uiuc" else set()), school

    def test_the_committed_ledger_answers_for_every_group(self):
        ledger = json.loads((_REPO / "data/processed/source_health.json").read_text())
        reads = rotation.last_reads(ledger)
        assert set(reads) == set(WEEKLY_ROTATION) and all(reads.values())
        for day in range(1, 7):
            newest = max(ledger["shards"][school]["last_publish_at"] for school in WEEKLY_ROTATION[day]
                         if school in ledger["shards"])
            assert reads[day] <= datetime.fromisoformat(newest)

    def test_a_national_run_stamps_at_least_half_of_the_ledgers_national_rows(self):
        """Or the national group is owed at every spare run though read every
        Sunday: its read is the attempt half of the rows tagged national
        share, dead rows included, and through 2026-10-17 a national run
        stamped 3 of the 19.

        The committed ledger is rewritten by every data pull request, and no
        refresh can fail this: it adds a source row only through
        record_attempt(school=shard_of_source(name)) and deletes none, and the
        names that sends to national are the ones a national run reads, which
        is asserted first. What can fail it is a change that takes sources out
        of the national run and leaves their rows, or one that tags another
        run's source national, each in its own pull request, or a ledger
        edited by hand."""
        from src.collectors.refresh_contract import expected_sources, shard_of_source

        named = set(expected_sources(None, national=True, deep=True))
        any_run = expected_sources(None, national=False, deep=True)  # every school and national
        assert {name for name in any_run if shard_of_source(name) == NATIONAL_SHARD} == named
        ledger = json.loads((_REPO / "data/processed/source_health.json").read_text())
        rows = {name for name, row in ledger["sources"].items() if row.get("school") == NATIONAL_SHARD}
        assert 2 * len(rows & named) >= len(rows), (
            f"a national run stamps {len(rows & named)} of the {len(rows)} ledger rows tagged national; "
            f"it does not name {sorted(rows - named)}")


class TestDueCli:
    def _ledger_file(self, tmp_path, reads=_WEEK_OF_1123):
        path = tmp_path / "source_health.json"
        path.write_text(json.dumps(_ledger_read(reads)))
        return path

    def test_prints_the_weekday_to_read_or_none(self, tmp_path):
        ledger = self._ledger_file(tmp_path)
        out = _cli("--due", "--ledger", str(ledger), "--now", "2026-12-02T02:01:37Z")
        assert (out.returncode, out.stdout) == (0, "3\n"), out.stderr
        ledger = self._ledger_file(tmp_path, {**_WEEK_OF_1123, 3: _at("2026-12-02T05:09:06")})
        out = _cli("--due", "--ledger", str(ledger), "--now", "2026-12-02T14:21:00Z")
        assert (out.returncode, out.stdout) == (0, "2\n"), out.stderr
        # The log says why a group is read on a day that is not its own.
        assert "2026-11-24" in out.stderr and "ucb" in out.stderr
        ledger = self._ledger_file(tmp_path, {**_WEEK_OF_1123, 3: _at("2026-12-02T05:09:06"),
                                              2: _at("2026-12-02T18:40:00")})
        out = _cli("--due", "--ledger", str(ledger), "--now", "2026-12-02T23:00:00Z")
        assert (out.returncode, out.stdout) == (0, "none\n"), out.stderr

    def test_a_deep_dispatch_of_a_school_group_is_its_read_and_a_quick_one_or_one_school_is_not(self, tmp_path):
        # Wednesday 2026-12-02 after its own read: Tuesday's group waits.
        reads = {**_WEEK_OF_1123, 3: _at("2026-12-02T05:09:06")}
        before = {school: reads[day].isoformat() for day in range(1, 7) for school in WEEKLY_ROTATION[day]}
        path = tmp_path / "source_health.json"

        def due(dispatched, rosters):
            path.write_text(json.dumps(_ledger_read({**reads, **dispatched}, {**before, **rosters})))
            out = _cli("--due", "--ledger", str(path), "--now", "2026-12-02T23:00:00Z")
            assert out.returncode == 0, out.stderr
            return out.stdout.strip()

        dispatch = _at("2026-12-02T18:40:00")
        deep = {school: "2026-12-02T18:36:00+00:00" for school in WEEKLY_ROTATION[2]}
        assert due({}, {}) == "2"
        assert due({2: dispatch}, deep) == "none"
        # deep=false, the dispatch form's default: every shard of the group
        # is published again and no roster was read.
        assert due({2: dispatch}, {}) == "2"
        assert due({2: dispatch}, {"ucb": deep["ucb"]}) == "2"
        # The same on the group's own day: Tuesday's fires after a quick dispatch.
        path.write_text(json.dumps(_ledger_read({**_WEEK_OF_1123, 2: _at("2026-12-01T03:00:00")}, before)))
        assert _cli("--due", "--ledger", str(path), "--now", "2026-12-01T06:07:00Z").stdout == "2\n"
        path.write_text(json.dumps(_ledger_read({**_WEEK_OF_1123, 2: _at("2026-12-01T03:00:00")}, {
            **before, **{school: "2026-12-01T02:56:00+00:00" for school in WEEKLY_ROTATION[2]}})))
        assert _cli("--due", "--ledger", str(path), "--now", "2026-12-01T06:07:00Z").stdout == "none\n"

    def test_the_log_names_the_groups_it_leaves_for_a_later_run(self, tmp_path):
        # Monday 2026-12-07 as main stood: Sunday's run had failed and
        # Tuesday's group was last read on 2026-11-24.
        reads = {day: _at("2026-12-07T13:00:00") for day in range(1, 7)}
        reads.update({2: _at("2026-11-24T20:18:52"), 7: _at("2026-11-29T15:35:01")})
        out = _cli("--due", "--ledger", str(self._ledger_file(tmp_path, reads)), "--now", "2026-12-07T18:27:00Z")
        assert (out.returncode, out.stdout) == (0, "7\n"), out.stderr
        assert "Left for a later run: weekday 2 (last read 2026-11-24T20:18Z)" in out.stderr
        reads[7] = _at("2026-12-07T19:30:00")
        out = _cli("--due", "--ledger", str(self._ledger_file(tmp_path, reads)), "--now", "2026-12-07T22:00:00Z")
        assert (out.returncode, out.stdout) == (0, "none\n"), out.stderr
        assert "weekday 2 (last read 2026-11-24T20:18Z) has its own day tomorrow" in out.stderr
        assert "reads no roster" in out.stderr

    def test_without_now_it_asks_the_clock(self, tmp_path):
        # A minute ahead, so that midnight passing between this line and the
        # answer does not turn a read of today into one of yesterday.
        fresh = datetime.now(UTC) + timedelta(minutes=1)
        ledger = self._ledger_file(tmp_path, dict.fromkeys(range(1, 8), fresh))
        out = _cli("--due", "--ledger", str(ledger))
        assert (out.returncode, out.stdout) == (0, "none\n"), out.stderr

    def test_a_time_with_an_offset_is_the_utc_moment_it_names(self, tmp_path):
        """Every run stamps +00:00 and the workflow passes no --now; a ledger
        edited by hand, or a person asking, may not."""
        # 19:30 on Tuesday in Chicago is Wednesday in UTC: Wednesday's read.
        reads = {**dict.fromkeys(range(1, 8), _at("2026-12-01T12:00:00")),
                 3: datetime.fromisoformat("2026-12-01T19:30:00-06:00")}
        ledger = self._ledger_file(tmp_path, reads)
        assert rotation.last_reads(json.loads(ledger.read_text()))[3] == _at("2026-12-02T01:30:00")
        assert _cli("--due", "--ledger", str(ledger), "--now", "2026-12-02T08:00:00Z").stdout == "none\n"
        # And 20:00 on Wednesday there is Thursday.
        assert _cli("--due", "--ledger", str(ledger), "--now", "2026-12-02T20:00:00-06:00").stdout == "4\n"

    def test_a_read_stamped_later_than_the_clock_is_no_read(self, tmp_path):
        """A run stamps its read with its own clock, so a later one was put
        there by hand, and taken for a read it silences its group until that
        moment: with every stamp in June 2027 each fire ended green in the
        guard. Ten minutes are left for a runner whose clock differs."""
        now, june = _at("2026-12-04T18:27:00"), _at("2027-06-01T00:00:00")  # a Friday, every group read at 09:00

        def due(**stamped):
            reads = {**dict.fromkeys(range(1, 8), _at("2026-12-04T09:00:00")),
                     **{int(day[1:]): at for day, at in stamped.items()}}
            out = _cli("--due", "--ledger", str(self._ledger_file(tmp_path, reads)), "--now", "2026-12-04T18:27:00Z")
            assert out.returncode == 0, out.stderr
            return out.stdout, [line for line in out.stderr.splitlines() if line.startswith("::warning::")]

        assert due() == ("none\n", [])
        # Today's group: read today, and the log names the group and the stamp.
        answer, [warning] = due(d5=june)
        assert answer == "5\n" and "weekday 5 (stanford," in warning and "2027-06-01T00:00Z" in warning
        # Another day's: it has never been read, so it is owed.
        answer, [warning] = due(d2=june)
        assert answer == "2\n" and "weekday 2 (ucb," in warning and "2027-06-01T00:00Z" in warning
        answer, warnings = due(**{f"d{day}": june for day in range(1, 8)})
        assert answer == "5\n" and len(warnings) == 7
        assert due(d5=now + timedelta(minutes=10)) == ("none\n", [])
        assert due(d5=now + timedelta(minutes=11))[0] == "5\n"

    @pytest.mark.parametrize("contents", ["", "{not json", '{"message": "Not Found"}', None])
    def test_a_ledger_it_cannot_read_leaves_the_days_own_group(self, tmp_path, contents):
        ledger = tmp_path / "source_health.json"
        if contents is not None:
            ledger.write_text(contents)
        out = _cli("--due", "--ledger", str(ledger), "--now", "2026-12-02T02:01:37Z")
        assert (out.returncode, out.stdout) == (0, "3\n"), out.stderr
        assert out.stderr.startswith("::warning::")

    def test_needs_the_ledger_and_a_time_it_can_read(self, tmp_path):
        assert _cli("--due").returncode != 0
        out = _cli("--due", "--ledger", str(self._ledger_file(tmp_path)), "--now", "yesterday")
        assert (out.returncode != 0, out.stdout) == (True, "")

    def test_runs_from_a_lone_copy_of_this_file(self, tmp_path):
        # Asked in the overlap guard's step, before the checkout, like --overlap.
        lone = tmp_path / "a" / "refresh_rotation.py"
        lone.parent.mkdir()
        shutil.copy(_SCRIPT, lone)
        out = subprocess.run(
            [sys.executable, "-I", str(lone), "--due", "--ledger", str(self._ledger_file(tmp_path)),
             "--now", "2026-12-02T02:01:37Z"],
            capture_output=True, text=True, cwd=tmp_path,
        )
        assert (out.returncode, out.stdout) == (0, "3\n"), out.stderr


# #1174 as gh lists it: the Friday run's 15 school files and the five files
# every refresh rewrites. The Saturday run that closed it published 22 others.
_SHARED_FILES = (
    "data/processed/collector_status.json", "data/processed/collector_status_history.jsonl",
    "data/processed/professor_tracking.json", "data/processed/source_health.json",
    "frontend/src/lib/school-stats.json",
)
_FRIDAY = ("cincinnati", "clemson", "cmu", "columbia", "jhu", "miami", "northwestern", "princeton",
           "stanford", "ucf", "ucsc", "ucsd", "uf", "unl", "washu")
_SATURDAY = ("barnard", "bates", "brynmawr", "caltech", "casewestern", "colby", "colostate", "gatech",
             "lsu", "neu", "osu", "pomona", "sbu", "swarthmore", "uchicago", "uci", "ucsb", "umass",
             "umich", "upenn", "utdallas", "utk")
_FRIDAY_RUN, _SATURDAY_RUN, _NEXT_FRIDAY_RUN = 41057155449, 41199920663, 41500000000


def _data_pr(number, run_id, shards, *, changed=None, listed=None):
    """A data PR as gh pr list --json number,headRefName,files,changedFiles answers it."""
    paths = [*_SHARED_FILES, *(f"data/processed/shards/{shard}.json" for shard in shards)]
    files = [{"path": path, "additions": 1, "deletions": 1} for path in paths]
    return {"number": number, "headRefName": f"auto/refresh-data-{run_id}",
            "files": files[:listed], "changedFiles": len(files) if changed is None else changed}


class TestSupersededRefreshPrs:
    def test_only_older_runs_prs_are_superseded(self):
        prs = [
            {"number": 11, "headRefName": "auto/refresh-data-100"},
            {"number": 12, "headRefName": "auto/refresh-data-150-r2"},
            {"number": 13, "headRefName": "auto/refresh-data-200"},      # this run
            {"number": 14, "headRefName": "auto/refresh-data-300"},      # a newer run
            {"number": 15, "headRefName": "auto/refresh-data-300-r2"},
            {"number": 16, "headRefName": "auto/refresh-data-backfill"},  # not a run's
            {"number": 17, "headRefName": "auto/refresh-data-99x"},
            {"number": 18, "headRefName": "feature/auto/refresh-data-1"},
            {"number": 19, "headRefName": "fix/refresh-guards"},
        ]
        files = _data_pr(0, 0, _FRIDAY)["files"]
        prs = [{**pr, "files": files, "changedFiles": len(files)} for pr in prs]
        assert superseded_refresh_prs(prs, 200, set(_FRIDAY)) == [11, 12]

    def test_a_run_that_publishes_other_schools_keeps_an_older_pr(self):
        # 2026-10-31: the Saturday run closed #1174 because its run was older.
        pr = _data_pr(1174, _FRIDAY_RUN, _FRIDAY)
        assert superseded_refresh_prs([pr], _SATURDAY_RUN, set(_SATURDAY)) == []

    def test_a_run_that_publishes_every_shard_of_an_older_pr_closes_it(self):
        pr = _data_pr(1174, _FRIDAY_RUN, _FRIDAY)
        assert superseded_refresh_prs([pr], _NEXT_FRIDAY_RUN, set(_FRIDAY)) == [1174]
        assert superseded_refresh_prs([pr], _NEXT_FRIDAY_RUN, {*_FRIDAY, *_SATURDAY}) == [1174]

    def test_a_shard_this_run_withholds_keeps_it(self):
        pr = _data_pr(1174, _FRIDAY_RUN, _FRIDAY)
        assert superseded_refresh_prs([pr], _NEXT_FRIDAY_RUN, set(_FRIDAY) - {"cmu"}) == []

    @pytest.mark.parametrize("pr", [
        _data_pr(1174, _FRIDAY_RUN, _FRIDAY, changed=21),
        # gh lists at most 100 files (#1076: 151 changed, 100 listed), so a
        # full refresh's PR never shows them all.
        _data_pr(1174, _FRIDAY_RUN, [*_FRIDAY, *_SATURDAY, *(f"s{n}" for n in range(80))], listed=100),
        {key: value for key, value in _data_pr(1174, _FRIDAY_RUN, _FRIDAY).items() if key != "files"},
        {key: value for key, value in _data_pr(1174, _FRIDAY_RUN, _FRIDAY).items() if key != "changedFiles"},
    ], ids=["fewer-files-than-changed", "100-file-page", "no-file-list", "no-changed-count"])
    def test_an_incomplete_file_list_keeps_it(self, pr):
        published = {*_FRIDAY, *_SATURDAY, *(f"s{n}" for n in range(80))}
        assert superseded_refresh_prs([pr], _NEXT_FRIDAY_RUN, published) == []

    def test_a_file_entry_without_a_path_closes_nothing(self, tmp_path):
        # It could be a shard this run does not publish, so the whole list is refused.
        pr = _data_pr(1174, _FRIDAY_RUN, _FRIDAY)
        pr["files"][0] = {"additions": 1, "deletions": 1}
        record = tmp_path / "retained-shards"
        record.write_text("")
        out = _cli("--superseded-prs", "--run-id", str(_NEXT_FRIDAY_RUN), "--published", ",".join(_FRIDAY),
                   "--retained-file", str(record), stdin=json.dumps([pr]))
        assert (out.returncode != 0, out.stdout) == (True, "")

    def test_a_pr_that_changes_only_shared_files_is_closed(self):
        pr = _data_pr(1174, _FRIDAY_RUN, ())
        assert superseded_refresh_prs([pr], _SATURDAY_RUN, set(_SATURDAY)) == [1174]

    def test_any_other_file_under_the_shard_directory_keeps_it(self):
        pr = _data_pr(1174, _FRIDAY_RUN, ["cmu/extra", "cmu.json"])
        assert superseded_refresh_prs([pr], _NEXT_FRIDAY_RUN, set(_FRIDAY)) == []

    def test_a_day_that_read_only_the_internship_list_keeps_a_pr_of_the_national_shard(self):
        # Sunday's PR holds SRO, NSF REU and the open programs; Friday's run read one list.
        sunday = _data_pr(1190, _FRIDAY_RUN, ["national"])
        assert superseded_refresh_prs([sunday], _NEXT_FRIDAY_RUN, set(_FRIDAY), {"national"}) == []
        # The national shard's own next run does supersede it.
        assert superseded_refresh_prs([sunday], _NEXT_FRIDAY_RUN, {"national"}) == [1190]

    def test_a_later_run_of_the_same_day_closes_a_pr_that_also_holds_the_internship_list(self):
        last_friday = _data_pr(1174, _FRIDAY_RUN, [*_FRIDAY, "national"])
        assert superseded_refresh_prs([last_friday], _NEXT_FRIDAY_RUN, set(_FRIDAY), {"national"}) == [1174]
        # Not when this run withheld national, nor from another day's schools.
        assert superseded_refresh_prs([last_friday], _NEXT_FRIDAY_RUN, set(_FRIDAY)) == []
        assert superseded_refresh_prs([last_friday], _NEXT_FRIDAY_RUN, set(_SATURDAY), {"national"}) == []

    def test_cli_counts_national_as_published_in_part_when_the_run_read_national_sources(self, tmp_path):
        prs = json.dumps([_data_pr(7, 5, ["uw", "national"]), _data_pr(8, 5, ["national"]), _data_pr(9, 5, ["uw"])])
        record = tmp_path / "retained-shards"
        record.write_text("")
        args = ("--superseded-prs", "--run-id", "6", "--retained-file", str(record))
        out = _cli(*args, "--published", "uw,national", "--national-sources", "simplify_internships", stdin=prs)
        assert (out.returncode, out.stdout) == (0, "7\n9\n"), out.stderr
        # The verdict withheld national: only the PR of uw alone is superseded.
        out = _cli(*args, "--published", "uw", "--national-sources", "simplify_internships", stdin=prs)
        assert (out.returncode, out.stdout) == (0, "9\n"), out.stderr
        # Without the option national.json is published whole, as on the national shard's day.
        out = _cli(*args, "--published", "uw,national", stdin=prs)
        assert (out.returncode, out.stdout) == (0, "7\n8\n9\n"), out.stderr

    def test_cli_reads_gh_pr_list_output(self, tmp_path):
        prs = json.dumps([_data_pr(7, 5, ["uw", "wisc"]), _data_pr(8, 9, ["uw"]), _data_pr(9, 4, ["yale"])])
        record = tmp_path / "retained-shards"
        record.write_text("")
        out = _cli("--superseded-prs", "--run-id", "6", "--published", "uw,wisc", "--retained-file", str(record),
                   stdin=prs)
        assert (out.returncode, out.stdout) == (0, "7\n"), out.stderr
        assert _cli("--superseded-prs", "--run-id", "6", "--published", "uw", "--retained-file", str(record),
                    stdin="not json").returncode != 0
        # Without the shards it publishes, it cannot tell what this run supersedes.
        assert _cli("--superseded-prs", "--run-id", "6", "--retained-file", str(record), stdin=prs).returncode != 0

    def test_cli_leaves_out_the_shards_the_split_kept(self, tmp_path):
        # The shrink guard kept main's wisc.json and yale.json, so this run publishes only uw.
        prs = json.dumps([_data_pr(7, 5, ["uw", "wisc"]), _data_pr(8, 5, ["uw"]), _data_pr(9, 5, ["yale"])])
        record = tmp_path / "retained-shards"
        record.write_text("wisc,yale")
        args = ("--superseded-prs", "--run-id", "6", "--published", "uw,wisc,yale")
        out = _cli(*args, "--retained-file", str(record), stdin=prs)
        assert (out.returncode, out.stdout) == (0, "8\n"), out.stderr
        # Without the split's record it cannot tell what was kept, so it closes nothing.
        for missing in ((), ("--retained-file", str(tmp_path / "absent"))):
            out = _cli(*args, *missing, stdin=prs)
            assert (out.returncode != 0, out.stdout) == (True, "")


# --- The workflow steps themselves ------------------------------------------
#
# Each scenario runs the step's own script under bash -e, as the runner does,
# with a stand-in gh that answers from a fixed scenario and logs every call.

_FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
scenario = json.load(open(os.environ["FAKE_GH_SCENARIO"]))
log_path = os.environ["FAKE_GH_LOG"]
with open(log_path) as handle:
    earlier = [json.loads(line) for line in handle if line.strip()]
with open(log_path, "a") as handle:
    handle.write(json.dumps(args) + "\n")
if args[:2] == ["pr", "checks"]:
    # How many required checks are listed at each successive call (the last
    # count repeats). gh exits 8 while a listed check is pending, 1 with none.
    counts = scenario["required_listed"]
    listed = counts[min(sum(1 for call in earlier if call[:2] == ["pr", "checks"]), len(counts) - 1)]
    if not listed:
        sys.stderr.write("no required checks reported on the branch\n")
        sys.exit(1)
    print(listed)
    sys.exit(8)
if args[:2] == ["pr", "list"]:
    if scenario.get("pr_list_fails"):
        sys.exit(1)
    if scenario.get("pr_list_hangs"):
        import time
        time.sleep(scenario["pr_list_hangs"])
    # Open PRs unless --state says otherwise, as gh lists them.
    state = args[args.index("--state") + 1] if "--state" in args else "open"
    prs = [pr for pr in scenario["prs"] if state == "all" or pr.get("state", "OPEN").lower() == state]
    if "--json" in args:
        # Only the fields asked for, as gh answers.
        fields = args[args.index("--json") + 1].split(",")
        prs = [{key: pr[key] for key in fields if key in pr} for pr in prs]
    if "--jq" in args:
        import subprocess
        jq = subprocess.run(["jq", "-r", args[args.index("--jq") + 1]], input=json.dumps(prs),
                            capture_output=True, text=True)
        sys.stdout.write(jq.stdout)
        sys.exit(jq.returncode)
    json.dump(prs, sys.stdout)
    sys.exit(0)
if args[:2] == ["pr", "close"]:
    sys.exit(1 if scenario.get("pr_close_fails") else 0)
path = next(arg for arg in args if arg.startswith("repos/"))
if "/contents/scripts/refresh_rotation.py" in path:
    if scenario.get("fetch_fails"):
        print('{"message": "Not Found"}')
        sys.exit(1)
    sys.stdout.write(open(scenario["script"]).read())
elif "/contents/data/processed/source_health.json" in path:
    if scenario.get("ledger_fails"):
        print('{"message": "Not Found"}')
        sys.exit(1)
    json.dump(scenario.get("ledger", {"schema_version": 1, "shards": {}, "sources": {}}), sys.stdout)
elif "/actions/workflows/refresh-data.yml/runs" in path:
    if scenario.get("list_fails"):
        print('{"message": "Server Error"}')
        sys.exit(1)
    if scenario.get("list_hangs"):
        import time
        time.sleep(scenario["list_hangs"])
    json.dump(scenario["runs"], sys.stdout)
elif path.endswith("/cancel"):
    sys.exit(1 if scenario.get("cancel_fails") else 0)
else:
    run_id = path.rsplit("/", 1)[1]
    polls = sum(1 for call in earlier + [args] if call[:1] == ["api"] and call[-3:-2] == [path])
    after = scenario.get("completed_after", {}).get(run_id, 1)
    print("completed" if after is not None and polls >= after else "in_progress")
'''


_FAKE_CURL = f'''#!{sys.executable}
import json, os, sys
with open(os.environ["FAKE_GH_LOG"], "a") as handle:
    handle.write(json.dumps(["curl", *sys.argv[1:]]) + "\\n")
'''


def _workflow_step(name_fragment: str) -> dict:
    workflow = yaml.safe_load((_REPO / ".github/workflows/refresh-data.yml").read_text())
    steps = workflow["jobs"]["refresh"]["steps"]
    return next(step for step in steps if name_fragment in str(step.get("name", "")))


@pytest.fixture
def fake_gh(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in {
        "gh": _FAKE_GH,
        "sleep": '#!/bin/sh\necho "[\\"sleep\\", \\"$1\\"]" >> "$FAKE_GH_LOG"\n',
        "python3": f'#!/bin/sh\nexec "{sys.executable}" "$@"\n',
        "curl": _FAKE_CURL,
    }.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    log = tmp_path / "gh.log"
    log.write_text("")

    def run(script, scenario, cwd=tmp_path, **env):
        scenario_path = tmp_path / "scenario.json"
        scenario_path.write_text(json.dumps({"script": str(_SCRIPT), **scenario}))
        result = subprocess.run(
            ["bash", "-e", "-c", script], cwd=cwd, capture_output=True, text=True,
            env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "RUNNER_TEMP": str(tmp_path),
                 "GITHUB_OUTPUT": str(tmp_path / "github_output"),
                 "FAKE_GH_SCENARIO": str(scenario_path), "FAKE_GH_LOG": str(log),
                 "GH_TOKEN": "not-a-token", "REPO": "o/r", "REF": "main", **env},
        )
        calls = [json.loads(line) for line in log.read_text().splitlines() if line.strip()]
        return result, calls
    return run


def _cancels(calls):
    return [call[-1].split("/")[-2] for call in calls if call[:3] == ["api", "-X", "POST"]]


class TestOverlapStep:
    def test_the_guard_runs_first_for_every_event(self):
        workflow = yaml.safe_load((_REPO / ".github/workflows/refresh-data.yml").read_text())
        steps = workflow["jobs"]["refresh"]["steps"]
        guard = _workflow_step("Keep refresh runs from overlapping")
        # Before the checkout, so a deferral costs seconds; for both events,
        # so a scheduled run looks for a manual one too.
        assert steps.index(guard) == 0
        assert "if" not in guard
        # Cancelling another run needs the token's actions permission.
        assert workflow["jobs"]["refresh"]["permissions"].get("actions") == "write"

    def test_a_manual_run_defers_to_a_scheduled_one(self, fake_gh):
        result, calls = fake_gh(_workflow_step("overlapping")["run"],
                                {"runs": _runs((200, SCHEDULED), (300, MANUAL))},
                                EVENT=MANUAL, RUN_ID="300")
        assert result.returncode == 1
        assert "::error::" in result.stderr + result.stdout
        assert _cancels(calls) == []

    def test_a_scheduled_run_cancels_a_manual_one_and_waits_for_it_to_stop(self, fake_gh):
        result, calls = fake_gh(_workflow_step("overlapping")["run"],
                                {"runs": _runs((100, MANUAL), (101, MANUAL), (200, SCHEDULED)),
                                 "completed_after": {"100": 3, "101": 1}},
                                EVENT=SCHEDULED, RUN_ID="200")
        assert result.returncode == 0, result.stdout + result.stderr
        assert _cancels(calls) == ["100", "101"]
        polls = [call for call in calls if call[:1] == ["api"] and call[-1] == ".status"]
        # 101 stopped at once, 100 on its third look.
        assert [call[1] for call in polls] == ["repos/o/r/actions/runs/100", "repos/o/r/actions/runs/101",
                                                "repos/o/r/actions/runs/100", "repos/o/r/actions/runs/100"]
        # The step ends on the look that saw the last run stop.
        assert calls[-1] == ["api", "repos/o/r/actions/runs/100", "--jq", ".status"]

    def test_a_scheduled_run_proceeds_when_a_cancelled_run_will_not_stop(self, fake_gh):
        result, calls = fake_gh(_workflow_step("overlapping")["run"],
                                {"runs": _runs((100, MANUAL), (200, SCHEDULED)),
                                 "completed_after": {"100": None}, "cancel_fails": True},
                                EVENT=SCHEDULED, RUN_ID="200")
        assert result.returncode == 0
        assert result.stdout.count("::warning::") == 2
        sleeps = [call for call in calls if call[0] == "sleep"]
        assert len(sleeps) * int(sleeps[0][1]) == 300

    @pytest.mark.parametrize("failure", ["list_fails", "fetch_fails"])
    def test_a_failed_request_lets_production_through_and_defers_a_manual_run(self, fake_gh, failure):
        scenario = {"runs": _runs((100, MANUAL), (200, SCHEDULED)), failure: True}
        scheduled, calls = fake_gh(_workflow_step("overlapping")["run"], scenario,
                                   EVENT=SCHEDULED, RUN_ID="200")
        assert scheduled.returncode == 0
        assert "::warning::" in scheduled.stderr + scheduled.stdout
        assert _cancels(calls) == []

        manual, _ = fake_gh(_workflow_step("overlapping")["run"], scenario, EVENT=MANUAL, RUN_ID="300")
        assert manual.returncode == 1
        assert "::error::" in manual.stderr + manual.stdout

    def test_nothing_else_running_proceeds(self, fake_gh):
        for event in (MANUAL, SCHEDULED):
            result, calls = fake_gh(_workflow_step("overlapping")["run"], {"runs": _runs((200, event))},
                                    EVENT=event, RUN_ID="200")
            assert result.returncode == 0, result.stderr
            assert _cancels(calls) == []

    @pytest.mark.parametrize("event,scenario,outcome", [
        (MANUAL, {"runs": _runs((200, SCHEDULED), (300, MANUAL))}, "defer"),
        (MANUAL, {"runs": _runs((300, MANUAL))}, "proceed"),
        (SCHEDULED, {"runs": _runs((100, MANUAL), (300, SCHEDULED))}, "cancel"),
        (MANUAL, {"runs": _runs((300, MANUAL)), "fetch_fails": True}, "undecided"),
        (SCHEDULED, {"runs": _runs((300, SCHEDULED)), "fetch_fails": True}, "undecided"),
    ])
    def test_the_step_reports_its_outcome_for_the_alert(self, fake_gh, tmp_path, event, scenario, outcome):
        assert _workflow_step("overlapping")["id"] == "guard"
        before = datetime.now(UTC).isoweekday()
        fake_gh(_workflow_step("overlapping")["run"], scenario, EVENT=event, RUN_ID="300")
        # A scheduled run whose guard could ask writes the weekday it reads
        # first: today's, the stand-in ledger being empty. Nothing else.
        asked = event == SCHEDULED and not scenario.get("fetch_fails")
        assert (tmp_path / "github_output").read_text() in {
            f"due={day}\n" * asked + f"outcome={outcome}\n" for day in (before, datetime.now(UTC).isoweekday())}


def _outputs(tmp_path) -> dict:
    return dict(line.split("=", 1) for line in (tmp_path / "github_output").read_text().splitlines())


def _steps():
    workflow = yaml.safe_load((_REPO / ".github/workflows/refresh-data.yml").read_text())
    return workflow["jobs"]["refresh"]["steps"]


class TestAScheduledRunReadsWhatIsOwed:
    """The guard step asks due_weekday() of the ledger on main before anything
    else, and the run reads that weekday's group, or ends there."""

    _NOT_DUE = "steps.guard.outputs.due != 'none'"

    @staticmethod
    def _all_read(**ago):
        """Every group read just now, but the named weekdays that long ago.

        "Just now" is a minute ahead: a read of today must not become one of
        yesterday because midnight passed before the step asked.
        """
        now = datetime.now(UTC)
        reads = dict.fromkeys(range(1, 8), now + timedelta(minutes=1))
        reads.update({int(day[1:]): now - span for day, span in ago.items()})
        return _ledger_read(reads)

    def test_with_nothing_owed_the_run_ends_in_the_guard_and_cancels_no_manual_run(self, fake_gh, tmp_path):
        result, calls = fake_gh(_workflow_step("overlapping")["run"],
                                {"runs": _runs((100, MANUAL), (200, SCHEDULED)), "ledger": self._all_read()},
                                EVENT=SCHEDULED, RUN_ID="200")
        assert result.returncode == 0, result.stdout + result.stderr
        assert _outputs(tmp_path) == {"due": "none"}
        assert _cancels(calls) == []
        # It never got as far as listing the runs in progress.
        assert not any("actions/workflows" in arg for call in calls for arg in call)
        assert "::notice::Nothing is due" in result.stderr

    def test_the_guard_hands_on_the_weekday_whose_group_missed_its_day(self, fake_gh, tmp_path):
        today = datetime.now(UTC).isoweekday()
        missed = (today - 2) % 7 + 1  # yesterday's
        result, calls = fake_gh(
            _workflow_step("overlapping")["run"],
            {"runs": _runs((100, MANUAL), (200, SCHEDULED)), "ledger": self._all_read(**{f"d{missed}": timedelta(days=5)})},
            EVENT=SCHEDULED, RUN_ID="200")
        assert result.returncode == 0, result.stdout + result.stderr
        assert _outputs(tmp_path) == {"due": str(missed), "outcome": "cancel"}
        # A run with a group to read is production: it still cancels the manual one.
        assert _cancels(calls) == ["100"]

    def test_an_unread_day_is_the_days_own_group(self, fake_gh, tmp_path):
        before = datetime.now(UTC).isoweekday()
        result, _ = fake_gh(_workflow_step("overlapping")["run"], {"runs": _runs((200, SCHEDULED))},
                            EVENT=SCHEDULED, RUN_ID="200")
        assert result.returncode == 0, result.stdout + result.stderr
        outputs = _outputs(tmp_path)
        assert outputs["outcome"] == "proceed"
        assert int(outputs["due"]) in {before, datetime.now(UTC).isoweekday()}

    def test_the_ledger_is_read_on_the_runs_branch_as_it_is_now_and_before_any_run_is_listed(self, fake_gh):
        _, calls = fake_gh(_workflow_step("overlapping")["run"], {"runs": _runs((200, SCHEDULED))},
                           EVENT=SCHEDULED, RUN_ID="200", REF="main")
        paths = [next(arg for arg in call if arg.startswith("repos/")) for call in calls if call[:1] == ["api"]]
        assert paths == ["repos/o/r/contents/scripts/refresh_rotation.py?ref=main",
                         "repos/o/r/contents/data/processed/source_health.json?ref=main",
                         "repos/o/r/actions/workflows/refresh-data.yml/runs?status=in_progress&per_page=100"]

    def test_a_ledger_that_cannot_be_fetched_leaves_the_days_own_group(self, fake_gh, tmp_path):
        before = datetime.now(UTC).isoweekday()
        result, _ = fake_gh(_workflow_step("overlapping")["run"],
                            {"runs": _runs((200, SCHEDULED)), "ledger_fails": True},
                            EVENT=SCHEDULED, RUN_ID="200")
        assert result.returncode == 0, result.stdout + result.stderr
        assert int(_outputs(tmp_path)["due"]) in {before, datetime.now(UTC).isoweekday()}
        assert "::warning::Could not read the ledger" in result.stderr

    def test_a_ledger_stamped_in_the_future_does_not_end_the_run_in_the_guard(self, fake_gh, tmp_path):
        before = datetime.now(UTC).isoweekday()
        ahead = {f"d{day}": -timedelta(days=176) for day in range(1, 8)}
        result, _ = fake_gh(_workflow_step("overlapping")["run"],
                            {"runs": _runs((200, SCHEDULED)), "ledger": self._all_read(**ahead)},
                            EVENT=SCHEDULED, RUN_ID="200")
        assert result.returncode == 0, result.stdout + result.stderr
        outputs = _outputs(tmp_path)
        assert outputs.get("outcome") == "proceed"
        assert int(outputs["due"]) in {before, datetime.now(UTC).isoweekday()}
        assert result.stderr.count("::warning::") == 7

    def test_a_guard_that_cannot_answer_leaves_the_weekday_to_the_shard_step(self, fake_gh, tmp_path):
        # A copy of the script from before --due existed, on a branch dispatched by cron.
        old = tmp_path / "old_rotation.py"
        old.write_text("import sys\nif '--overlap' in sys.argv:\n    print('proceed')\nelse:\n    sys.exit(2)\n")
        result, _ = fake_gh(_workflow_step("overlapping")["run"],
                            {"runs": _runs((200, SCHEDULED)), "script": str(old)},
                            EVENT=SCHEDULED, RUN_ID="200")
        assert result.returncode == 0, result.stdout + result.stderr
        assert _outputs(tmp_path) == {"outcome": "proceed"}
        assert "::warning::Could not tell which group is due" in result.stdout

    def test_a_manual_run_is_not_asked(self, fake_gh, tmp_path):
        result, calls = fake_gh(_workflow_step("overlapping")["run"],
                                {"runs": _runs((300, MANUAL)), "ledger": self._all_read()},
                                EVENT=MANUAL, RUN_ID="300")
        assert result.returncode == 0, result.stdout + result.stderr
        assert _outputs(tmp_path) == {"outcome": "proceed"}
        assert not any("source_health.json" in arg for call in calls for arg in call)

    def test_every_later_step_but_the_alert_is_skipped_when_nothing_is_owed(self):
        """An empty shard means a full refresh to the steps below, so none of
        them may run on a scheduled run that was handed no group."""
        steps = _steps()
        assert "overlapping" in steps[0]["name"] and "Alert operator" in steps[-1]["name"]
        for step in steps[1:-1]:
            assert self._NOT_DUE in str(step.get("if", "")), step.get("name") or step.get("uses")
        # The conditions two of them already had still hold.
        assert _workflow_step("Monthly Illinois Experts")["if"] == (
            f"{self._NOT_DUE} && steps.mode.outputs.deep == 'true'")
        assert _workflow_step("merge once required checks pass")["if"] == (
            f"{self._NOT_DUE} && steps.changes.outputs.changed == 'true'")

    def test_a_run_with_nothing_owed_checks_in_nowhere_and_mails_no_one(self):
        # The check-in means data reached main, and the mail that a refresh failed.
        assert _workflow_step("dead man's switch")["if"] == self._NOT_DUE
        assert _workflow_step("Alert operator")["if"] == (
            "failure() || cancelled() || steps.publish.outputs.withheld != '' || steps.publish.outputs.unread != ''")

    def test_a_fire_created_while_another_runs_waits_and_then_asks_main_as_that_one_left_it(self):
        """The second fire of a day finds the day's group read only because it
        starts after the first has merged: scheduled runs queue in one
        concurrency group, never cancelling the one in progress, and the
        guard reads the ledger on the branch when its own job starts
        (test_the_ledger_is_read_on_the_runs_branch_as_it_is_now...)."""
        workflow = yaml.safe_load((_REPO / ".github/workflows/refresh-data.yml").read_text())
        assert workflow["concurrency"] == {"group": "refresh-data-${{ github.event_name }}",
                                           "cancel-in-progress": False}
        assert len(workflow[True]["schedule"]) == 2
        guard = _workflow_step("overlapping")
        assert guard["env"]["REF"] == "${{ github.ref_name }}"
        # Through the API, which answers for the branch's tip; not a file of
        # the checkout, which does not exist yet, nor a cached raw URL.
        assert "raw.githubusercontent" not in guard["run"]

    def test_only_the_shard_step_asks_the_calendar_for_the_weekday_and_only_without_an_answer(self):
        """Every later step names the group through steps.shard.outputs.shard:
        the refresh, the pull request and commit subject, the check-in and
        the alert. A second `date -u +%u` would name the day's group on a run
        that read another."""
        asked = [step.get("name") for step in _steps() if "+%u" in str(step.get("run", ""))]
        assert asked == ["Determine shard"]
        assert '--day "${DUE:-$(date -u +%u)}"' in _workflow_step("Determine shard")["run"]
        publish = str(_workflow_step("merge once required checks pass")["run"])
        assert 'SHARD="${{ steps.shard.outputs.shard }}"' in publish
        assert '--label --shard "$SHARD${DAILY:+ + $DAILY}"' in publish
        assert 'shard: ${SHARD:-full}' in publish


class TestTheCommitARunWorksFrom:
    """GitHub records a commit for a run when the run is created, and a run can
    wait hours before its job starts. On 2026-11-20 run 44706638096 waited 3.5
    hours behind another dispatch and worked from that commit: its data PR
    (#1208) carried 13 schools' counts and the source ledger from before
    #1207, which had merged 16 seconds before its job started."""

    @staticmethod
    def _steps():
        workflow = yaml.safe_load((_REPO / ".github/workflows/refresh-data.yml").read_text())
        return workflow["jobs"]["refresh"]["steps"]

    def test_the_checkout_takes_the_runs_branch_as_it_is_when_the_job_starts(self):
        [checkout] = [step for step in self._steps() if str(step.get("uses", "")).startswith("actions/checkout@")]
        # Given no ref, the action checks out the recorded commit (github.sha);
        # given a branch, it fetches the branch and checks out its tip. The
        # run's own branch, so a dispatch that tests a branch still runs it.
        assert checkout["with"].get("ref") == "${{ github.ref }}"

    @pytest.mark.parametrize("event, branch", [(MANUAL, "main"), (SCHEDULED, "main"), (MANUAL, "wip/a-branch")])
    def test_the_guard_reads_its_script_on_that_branch_too(self, fake_gh, event, branch):
        guard = _workflow_step("overlapping")
        # What GitHub hands a run that waited: sha is the commit it was queued on.
        github = {"event_name": event, "run_id": "300", "repository": "o/r", "token": "not-a-token",
                  "ref": f"refs/heads/{branch}", "ref_name": branch, "sha": "1" * 40}
        env = {name: re.sub(r"\$\{\{ github\.(\w+) \}\}", lambda found: github[found.group(1)], value)
               for name, value in guard["env"].items()}
        result, calls = fake_gh(guard["run"], {"runs": _runs((300, event))}, **env)
        assert result.returncode == 0, result.stdout + result.stderr
        reads = [call[-1] for call in calls if "/contents/" in call[-1]]
        # A scheduled run also reads the ledger there, to tell which group is owed.
        ledger = [f"repos/o/r/contents/data/processed/source_health.json?ref={branch}"] * (event == SCHEDULED)
        assert reads == [f"repos/o/r/contents/scripts/refresh_rotation.py?ref={branch}", *ledger]

    def test_no_step_names_the_commit_the_run_was_queued_on(self):
        """The checkout brings the code and the corpus, and no later step may go
        back to the recorded commit for either."""
        for step in self._steps():
            label = step.get("name") or step.get("uses")
            if str(step.get("uses", "")).startswith("actions/checkout@"):
                assert step["with"].get("ref") == "${{ github.ref }}", label
            # A shell comment may name it.
            said = json.dumps({**step, "run": re.sub(r"(?m)^\s*#.*$", "", str(step.get("run", "")))})
            for name in ("github.sha", "GITHUB_SHA", "github.workflow_sha", "GITHUB_WORKFLOW_SHA"):
                assert name not in said, f"{label}: {name}"


_SENDER = "JoinALab <alerts@example.com>"


def _alert_script(run_id: str) -> str:
    """The alert step's script with the expressions GitHub fills in filled in."""
    script = str(_workflow_step("Alert operator")["run"])
    script = re.sub(r"\$\{\{ vars\.RESEND_FROM_EMAIL \|\| '[^']*' \}\}", _SENDER, script)
    for expression, value in {"github.server_url": "https://github.com", "github.repository": "o/r",
                              "github.run_id": run_id}.items():
        script = script.replace("${{ " + expression + " }}", value)
    assert "${{" not in script
    # A listing that hangs is cut off sooner here than on the runner.
    return re.sub(r"\btimeout \d+ gh api ", "timeout 1 gh api ", script)


def _mails(calls):
    return [json.loads(call[call.index("-d") + 1]) for call in calls if call[0] == "curl"]


class TestAlertStep:
    """The alert step itself, as the runner runs it after a failure or a cancel."""

    def _run(self, fake_gh, tmp_path, *, event, run_id, status, guard, runs, guard_copy=True, withheld="",
             unread="", daily="", extra_env=None, **scenario):
        if guard_copy:
            shutil.copy(_SCRIPT, tmp_path / "refresh_rotation.py")
        step = _workflow_step("Alert operator")
        env = {"EVENT": event, "RUN_ID": run_id, "JOB_STATUS": status, "GUARD": guard, "WITHHELD": withheld,
               "UNREAD": unread, "DAILY": daily,
               "RESEND_API_KEY": "not-a-key", "OPERATOR_EMAIL": "operator@example.com", "SHARD": "uw"}
        assert set(step["env"]) <= {*env, "GH_TOKEN", "REPO"}
        result, calls = fake_gh(_alert_script(run_id), {"runs": runs, **scenario}, **env, **(extra_env or {}))
        assert result.returncode == 0, result.stdout + result.stderr
        self.calls = calls
        return result, _mails(calls)

    def test_still_runs_on_failure_and_on_cancel(self):
        condition = str(_workflow_step("Alert operator")["if"])
        assert "failure()" in condition and "cancelled()" in condition
        env = _workflow_step("Alert operator")["env"]
        assert env["GUARD"] == "${{ steps.guard.outputs.outcome }}"
        assert env["JOB_STATUS"] == "${{ job.status }}"

    def test_a_manual_run_that_deferred_to_a_scheduled_one_sends_no_mail(self, fake_gh, tmp_path):
        result, mails = self._run(fake_gh, tmp_path, event=MANUAL, run_id="300", status="failure",
                                  guard="defer", runs=_runs((200, SCHEDULED), (300, MANUAL)))
        assert mails == []
        assert "200" in result.stdout + result.stderr

    def test_a_manual_run_a_scheduled_run_cancelled_sends_no_mail(self, fake_gh, tmp_path):
        # The scheduled guard waits for this run to complete, so it is still
        # in progress while this step runs.
        _, mails = self._run(fake_gh, tmp_path, event=MANUAL, run_id="100", status="cancelled",
                             guard="proceed", runs=_runs((100, MANUAL), (200, SCHEDULED)))
        assert mails == []

    def test_a_real_failure_still_mails(self, fake_gh, tmp_path):
        _, mails = self._run(fake_gh, tmp_path, event=MANUAL, run_id="300", status="failure",
                             guard="proceed", runs=_runs((300, MANUAL)))
        (mail,) = mails
        assert mail["to"] == ["operator@example.com"] and mail["from"] == _SENDER
        assert "FAILED" in mail["subject"] and "uw" in mail["subject"]
        assert "https://github.com/o/r/actions/runs/300" in mail["text"]

    def test_a_cancel_that_is_not_the_guards_still_mails(self, fake_gh, tmp_path):
        _, mails = self._run(fake_gh, tmp_path, event=MANUAL, run_id="300", status="cancelled",
                             guard="proceed", runs=_runs((300, MANUAL)))
        assert len(mails) == 1

    @pytest.mark.parametrize("status", ["failure", "cancelled"])
    def test_a_scheduled_run_always_mails(self, fake_gh, tmp_path, status):
        _, mails = self._run(fake_gh, tmp_path, event=SCHEDULED, run_id="200", status=status,
                             guard="cancel", runs=_runs((100, MANUAL), (200, SCHEDULED)))
        assert len(mails) == 1
        # Nothing it could learn would stop the mail, so it asks nothing.
        assert [call for call in self.calls if call[0] != "curl"] == []

    def test_a_failed_listing_mails(self, fake_gh, tmp_path):
        _, mails = self._run(fake_gh, tmp_path, event=MANUAL, run_id="300", status="failure",
                             guard="defer", runs=_runs((200, SCHEDULED)), list_fails=True)
        assert len(mails) == 1

    def test_a_listing_that_hangs_is_cut_off_and_mails(self, fake_gh, tmp_path):
        # Answered in time, this listing would show the deferral and send nothing.
        _, mails = self._run(fake_gh, tmp_path, event=MANUAL, run_id="300", status="failure",
                             guard="defer", runs=_runs((200, SCHEDULED), (300, MANUAL)), list_hangs=20)
        assert len(mails) == 1

    def _without_python3(self, tmp_path) -> dict:
        """A PATH holding only what the step runs besides python3."""
        bin_dir = tmp_path / "no-python3"
        bin_dir.mkdir()
        for name in ("gh", "curl"):
            (bin_dir / name).symlink_to(tmp_path / "bin" / name)
        for name in ("bash", "timeout", "env"):
            (bin_dir / name).symlink_to(shutil.which(name))
        return {"PATH": str(bin_dir)}

    @pytest.mark.parametrize("event, status", [(SCHEDULED, "success"), (MANUAL, "failure")])
    def test_without_python3_a_fixed_short_mail_still_goes(self, fake_gh, tmp_path, event, status):
        result, mails = self._run(fake_gh, tmp_path, event=event, run_id="300", status=status, guard="defer",
                                  runs=_runs((200, SCHEDULED), (300, MANUAL)), withheld=self._WITHHELD,
                                  extra_env=self._without_python3(tmp_path))
        assert "python3" in result.stderr
        (mail,) = mails
        assert mail["to"] == ["operator@example.com"] and mail["from"] == _SENDER
        assert mail["subject"] == ("JoinALab: data refresh withheld schools (shard: uw)" if status == "success"
                                   else "JoinALab: data refresh FAILED (shard: uw)")
        assert mail["text"].startswith("This is the short form of the alert")
        assert mail["text"].endswith("\n\nShard: uw\nRun: https://github.com/o/r/actions/runs/300")

    # What the publish step writes when the verdict withheld a school (see
    # tests/test_publishable_shards.py); the reason quotes the source's error.
    _WITHHELD = ('Publishable (1): wisc\nWithheld (1), each keeping the data last committed for it:\n'
                 '- uw: source uw_faculty reported error: HTTP 500 "Service Unavailable" \\ retry')

    def test_runs_when_the_publish_step_withheld_a_school(self):
        step = _workflow_step("Alert operator")
        assert "steps.publish.outputs.withheld != ''" in str(step["if"])
        assert step["env"]["WITHHELD"] == "${{ steps.publish.outputs.withheld }}"

    def test_a_run_that_succeeded_but_withheld_a_school_mails_its_reasons(self, fake_gh, tmp_path):
        _, mails = self._run(fake_gh, tmp_path, event=SCHEDULED, run_id="200", status="success",
                             guard="proceed", runs=_runs((200, SCHEDULED)), withheld=self._WITHHELD)
        (mail,) = mails
        assert "FAILED" not in mail["subject"] and "withheld" in mail["subject"]
        assert mail["text"].endswith("\n\n" + self._WITHHELD)
        assert "https://github.com/o/r/actions/runs/200" in mail["text"]

    def test_a_failed_run_that_withheld_a_school_says_so_under_the_failure(self, fake_gh, tmp_path):
        _, mails = self._run(fake_gh, tmp_path, event=SCHEDULED, run_id="200", status="failure",
                             guard="proceed", runs=_runs((200, SCHEDULED)), withheld=self._WITHHELD)
        (mail,) = mails
        assert "FAILED" in mail["subject"]
        assert mail["text"].startswith("The scheduled data refresh failed.")
        assert mail["text"].endswith("\n" + self._WITHHELD)

    # What the publish step writes when a shard published without a department
    # or a national source that read nothing (see tests/test_publishable_shards.py).
    # Each withheld its shard until 2026-11-16 and was mailed as a withheld school.
    _UNREAD = ("Published without a fresh read (1), each keeping the rows it had:\n"
               "- uw: uw_faculty: Department of Tides: 0 records, previously 38")

    def test_runs_when_a_published_shard_went_without_a_source(self):
        step = _workflow_step("Alert operator")
        assert "steps.publish.outputs.unread != ''" in str(step["if"])
        assert step["env"]["UNREAD"] == "${{ steps.publish.outputs.unread }}"

    def test_a_run_that_published_without_reading_a_source_mails_which(self, fake_gh, tmp_path):
        _, mails = self._run(fake_gh, tmp_path, event=SCHEDULED, run_id="200", status="success",
                             guard="proceed", runs=_runs((200, SCHEDULED)), unread=self._UNREAD)
        (mail,) = mails
        assert mail["subject"] == "JoinALab: data refresh published without a full read of a source (shard: uw)"
        assert mail["text"].endswith("Run: https://github.com/o/r/actions/runs/200\n\n" + self._UNREAD)
        assert "withheld" not in mail["text"] and "failed" not in mail["text"]

    def test_a_run_that_withheld_a_school_adds_what_the_rest_went_without(self, fake_gh, tmp_path):
        _, mails = self._run(fake_gh, tmp_path, event=SCHEDULED, run_id="200", status="success", guard="proceed",
                             runs=_runs((200, SCHEDULED)), withheld=self._WITHHELD, unread=self._UNREAD)
        (mail,) = mails
        assert mail["subject"] == "JoinALab: data refresh withheld schools (shard: uw)"
        assert mail["text"].endswith("\n\n" + self._WITHHELD + "\n\n" + self._UNREAD)

    def test_a_failed_run_adds_what_its_verdict_left_unread(self, fake_gh, tmp_path):
        _, mails = self._run(fake_gh, tmp_path, event=SCHEDULED, run_id="200", status="failure",
                             guard="proceed", runs=_runs((200, SCHEDULED)), unread=self._UNREAD)
        (mail,) = mails
        assert mail["subject"] == "JoinALab: data refresh FAILED (shard: uw)"
        assert mail["text"].startswith("The scheduled data refresh failed.")
        assert mail["text"].endswith("\n\n" + self._UNREAD)

    def test_a_failure_without_withheld_schools_says_when_they_are_read_again(self, fake_gh, tmp_path):
        # It said the rotation retried them next week, which was so while a
        # run read the group of the weekday it started on.
        _, mails = self._run(fake_gh, tmp_path, event=SCHEDULED, run_id="200", status="failure",
                             guard="proceed", runs=_runs((200, SCHEDULED)))
        (mail,) = mails
        assert mail["subject"] == "JoinALab: data refresh FAILED (shard: uw)"
        assert mail["text"] == (
            "The scheduled data refresh failed.\n\nShard: uw\nRun: https://github.com/o/r/actions/runs/200\n\n"
            "The corpus has not been updated. Only this shard's schools missed their refresh; a later "
            "scheduled run that its own day's group does not need reads them again. Repeated failures mean "
            "the pipeline is dead — check the Data-quality gate step first (that is where the last 7-run "
            "outage lived).")

    # What the publish step writes when the internship list a school day also read came back empty.
    _UNREAD_LIST = ("Published without a fresh read (1), each keeping the rows it had:\n"
                    "- national: simplify_internships: 0 records, previously 5133")

    def test_a_day_that_also_read_the_internship_list_names_it_in_the_mails_it_already_sends(self, fake_gh, tmp_path):
        assert _workflow_step("Alert operator")["env"]["DAILY"] == "${{ steps.shard.outputs.daily }}"
        for status, unread, subject in [
            ("failure", "", "JoinALab: data refresh FAILED (shard: uw + simplify_internships)"),
            ("success", self._UNREAD_LIST,
             "JoinALab: data refresh published without a full read of a source (shard: uw + simplify_internships)"),
        ]:
            (tmp_path / "gh.log").write_text("")
            _, mails = self._run(fake_gh, tmp_path, event=SCHEDULED, run_id="200", status=status, guard="proceed",
                                 runs=_runs((200, SCHEDULED)), unread=unread, daily="simplify_internships")
            # One mail, of a kind the run already sent.
            (mail,) = mails
            assert mail["subject"] == subject
            assert "\n\nShard: uw + simplify_internships\nRun: " in mail["text"]
            assert mail["text"].endswith(unread or "(that is where the last 7-run outage lived).")

    def test_a_failed_day_does_not_say_the_internship_list_waits_a_week(self, fake_gh, tmp_path):
        # A school waits for a run its own day's group does not need; every scheduled day reads the list.
        _, mails = self._run(fake_gh, tmp_path, event=SCHEDULED, run_id="200", status="failure", guard="proceed",
                             runs=_runs((200, SCHEDULED)), daily="simplify_internships")
        (mail,) = mails
        assert ("Only this shard's schools missed their refresh; a later scheduled run that its own day's "
                "group does not need reads them again. The internship list was not updated either and is read "
                "again the next day. Repeated failures mean the pipeline is dead") in mail["text"]

    # What the publish step writes when that list came back under half the size of what is held open.
    _COLLAPSED_LIST = ("Published from a list under half the size of what is held open (1); "
                       "nothing was retired and the rows it listed were updated:\n"
                       "- national: simplify_internships: 2056 listed, 5133 held open")

    def test_an_internship_list_under_half_its_size_is_mailed_with_its_counts(self, fake_gh, tmp_path):
        # It published as an ordinary day and sent nothing: only the unread output starts this step.
        _, mails = self._run(fake_gh, tmp_path, event=SCHEDULED, run_id="200", status="success", guard="proceed",
                             runs=_runs((200, SCHEDULED)), unread=self._COLLAPSED_LIST, daily="simplify_internships")
        (mail,) = mails
        assert mail["subject"] == ("JoinALab: data refresh published without a full read of a source "
                                   "(shard: uw + simplify_internships)")
        # The mail's own sentences hold for a list read in part as for a source read not at all.
        assert mail["text"] == (
            "The data refresh finished and published its shard, but it read nothing, or only part of a list, "
            "for the sources or departments listed below. What it did not read keeps the rows it had, with the "
            "dates they carried, until a later refresh reads it.\n\nShard: uw + simplify_internships\n"
            "Run: https://github.com/o/r/actions/runs/200\n\n" + self._COLLAPSED_LIST)

    def test_without_the_guards_copy_it_mails(self, fake_gh, tmp_path):
        # The guard could not fetch its script, so it decided nothing.
        _, mails = self._run(fake_gh, tmp_path, event=MANUAL, run_id="300", status="failure",
                             guard="undecided", runs=_runs((200, SCHEDULED)), guard_copy=False)
        assert len(mails) == 1


def _stale_close_snippet(run_id: int = 200, timeout: int | None = None) -> str:
    """The close of earlier runs' PRs, under the publish step's shell options."""
    script = str(_workflow_step("merge once required checks pass")["run"])
    start = script.index("STALE=$(")
    end = script.index("done\n", start) + len("done\n")
    snippet = script[start:end].replace("${{ github.run_id }}", str(run_id))
    if timeout is not None:
        # A listing that hangs is cut off sooner here than on the runner.
        snippet, bounded = re.subn(r"\btimeout \d+ gh pr list ", f"timeout {timeout} gh pr list ", snippet)
        assert bounded == 1, "the listing has no timeout"
    return "set -euo pipefail\n" + snippet


class TestSupersededPrStep:
    @pytest.fixture(autouse=True)
    def _split_record(self, tmp_path):
        # What the split writes under $RUNNER_TEMP: the shards whose committed copy it kept.
        self.record = tmp_path / "retained-shards"
        self.record.write_text("")

    def _closed(self, fake_gh, prs, run_id, targets, authorized=None, timeout=None, daily="", **scenario):
        result, calls = fake_gh(_stale_close_snippet(run_id, timeout), {"prs": prs, **scenario}, cwd=_REPO,
                                AUTHORIZED=",".join(authorized or targets), TARGETS=",".join(targets), DAILY=daily)
        assert result.returncode == 0, result.stderr
        self.calls = calls
        self.warnings = [line for line in result.stdout.splitlines() if line.startswith("::warning::")]
        return [int(call[2]) for call in calls if call[:2] == ["pr", "close"]]

    def test_only_older_runs_prs_are_closed(self, fake_gh):
        prs = [_data_pr(11, 100, ["uw"]), _data_pr(12, 300, ["uw"]),
               {**_data_pr(13, 100, ["uw"]), "headRefName": "fix/other"}]
        assert self._closed(fake_gh, prs, 200, ["uw"]) == [11]

    def test_a_run_that_publishes_other_schools_keeps_an_older_pr(self, fake_gh):
        # 2026-10-31: the Saturday run closed #1174, the Friday run's 15 schools.
        prs = [_data_pr(1174, _FRIDAY_RUN, _FRIDAY)]
        assert self._closed(fake_gh, prs, _SATURDAY_RUN, _SATURDAY) == []

    def test_a_later_run_of_the_same_shards_closes_it(self, fake_gh):
        prs = [_data_pr(1174, _FRIDAY_RUN, _FRIDAY)]
        assert self._closed(fake_gh, prs, _NEXT_FRIDAY_RUN, _FRIDAY) == [1174]
        # Its branch goes with it, and a close that worked adds no warning.
        assert [call for call in self.calls if call[:2] == ["pr", "close"]] == [
            ["pr", "close", "1174", "--comment", "Superseded by a newer data-refresh run.", "--delete-branch"]]
        assert self.warnings == []

    def test_a_shard_withheld_in_this_run_keeps_it(self, fake_gh):
        # The run was authorized for all 15, but the release verdict withheld cmu.
        prs = [_data_pr(1174, _FRIDAY_RUN, _FRIDAY)]
        published = [shard for shard in _FRIDAY if shard != "cmu"]
        assert self._closed(fake_gh, prs, _NEXT_FRIDAY_RUN, published, authorized=_FRIDAY) == []

    def test_a_shard_the_split_kept_from_main_keeps_it(self, fake_gh):
        # $TARGETS names all 15, but the shrink guard kept main's cmu.json.
        self.record.write_text("cmu")
        prs = [_data_pr(1174, _FRIDAY_RUN, _FRIDAY)]
        assert self._closed(fake_gh, prs, _NEXT_FRIDAY_RUN, _FRIDAY) == []

    def test_a_day_that_also_read_the_internship_list_keeps_the_national_shards_own_pr(self, fake_gh, tmp_path):
        # #1190 holds Sunday's scrape of every national source; #1174 last Friday's schools and list.
        prs = [_data_pr(1190, _FRIDAY_RUN + 1, ["national"]), _data_pr(1174, _FRIDAY_RUN, [*_FRIDAY, "national"])]
        targets = [*_FRIDAY, "national"]
        assert self._closed(fake_gh, prs, _NEXT_FRIDAY_RUN, targets, daily="simplify_internships") == [1174]
        # Published whole, as on the national shard's own day, national.json supersedes both.
        (tmp_path / "gh.log").write_text("")
        assert self._closed(fake_gh, prs, _NEXT_FRIDAY_RUN, targets) == [1174, 1190]

    def test_an_incomplete_file_list_keeps_it(self, fake_gh):
        prs = [_data_pr(1174, _FRIDAY_RUN, _FRIDAY, changed=21)]
        assert self._closed(fake_gh, prs, _NEXT_FRIDAY_RUN, _FRIDAY) == []

    def test_a_pr_that_changes_only_shared_files_is_closed(self, fake_gh):
        prs = [_data_pr(1174, _FRIDAY_RUN, ())]
        assert self._closed(fake_gh, prs, _SATURDAY_RUN, _SATURDAY) == [1174]

    def test_only_open_prs_are_listed(self, fake_gh):
        prs = [_data_pr(1174, _FRIDAY_RUN, _FRIDAY), {**_data_pr(1100, _FRIDAY_RUN - 1, _FRIDAY), "state": "MERGED"}]
        assert self._closed(fake_gh, prs, _NEXT_FRIDAY_RUN, _FRIDAY) == [1174]
        [listing] = [call for call in self.calls if call[:2] == ["pr", "list"]]
        assert listing[listing.index("--state") + 1] == "open"

    def test_a_close_that_fails_stops_neither_the_others_nor_the_step(self, fake_gh):
        prs = [_data_pr(1174, _FRIDAY_RUN, _FRIDAY), _data_pr(1180, _FRIDAY_RUN + 1, _FRIDAY)]
        assert self._closed(fake_gh, prs, _NEXT_FRIDAY_RUN, _FRIDAY, pr_close_fails=True) == [1174, 1180]

    @pytest.mark.parametrize("failure", [{"pr_list_fails": True}, {"pr_list_hangs": 20, "timeout": 1}],
                             ids=["listing-fails", "listing-hangs"])
    def test_a_listing_that_fails_or_hangs_closes_nothing_and_says_so(self, fake_gh, failure):
        # Answered in time, this listing would close #1174.
        prs = [_data_pr(1174, _FRIDAY_RUN, _FRIDAY)]
        assert self._closed(fake_gh, prs, _NEXT_FRIDAY_RUN, _FRIDAY, **failure) == []
        assert self.warnings == ["::warning::The open data PRs could not be listed or read; "
                                 "no older data PR was closed this run."]

    def test_without_the_splits_record_nothing_is_closed(self, fake_gh):
        self.record.unlink()
        prs = [_data_pr(1174, _FRIDAY_RUN, _FRIDAY)]
        assert self._closed(fake_gh, prs, _NEXT_FRIDAY_RUN, _FRIDAY) == []
        assert len(self.warnings) == 1

    def test_the_close_runs_once_after_the_shards_this_run_publishes_are_known(self):
        script = str(_workflow_step("merge once required checks pass")["run"])
        close = script.index("STALE=$(")
        assert script.index("TARGETS=$(python3 scripts/publishable_shards.py") < close
        # After the rest of what this run commits is staged, so a run that fails
        # before its commit closes nothing.
        assert script.index("python3 scripts/gen_school_stats.py") < close
        assert script.index("git add data/processed/shards") < close
        # Still before the run can stop with nothing to ship, and before its own PR.
        assert close < script.index("if git diff --cached --quiet; then") < script.index("gh pr create")
        # Inside the attempt loop, on its first pass only, as it ran once before the loop.
        first_attempt = script.rindex('if [ "$ATTEMPT" -eq 1 ]; then', 0, close)
        assert "fi\n" not in script[first_attempt:close]

    def test_the_close_reads_the_record_this_attempts_split_writes(self):
        script = str(_workflow_step("merge once required checks pass")["run"])
        record = '--retained-file "$RUNNER_TEMP/retained-shards"'
        split = script.index(f'python3 scripts/shard_corpus.py split --only-shards "$TARGETS" {record} '
                             '${DAILY:+--national-sources "$DAILY"}\n')
        assert script.count(record) == 2
        assert split < script.index("STALE=$(") < script.rindex(record)


class TestTheInternshipListRidesEveryScheduledDay:
    """M193: the steps that decide a scheduled day also reads the internship
    list, and hand that to the refresh, the authorization and the split."""

    def _shard_step(self, fake_gh, tmp_path, *, event, weekday="", schools="", due=""):
        script = str(_workflow_step("Determine shard")["run"])
        for expression, value in {"github.event_name": event, "inputs.schools": schools,
                                  "steps.guard.outputs.due": due}.items():
            script = script.replace("${{ " + expression + " }}", value)
        assert "${{" not in script
        date = tmp_path / "bin" / "date"
        date.write_text(f"#!/bin/sh\necho {weekday}\n")
        date.chmod(0o755)
        (tmp_path / "github_output").write_text("")
        result, _ = fake_gh(script, {}, cwd=_REPO)
        assert result.returncode == 0, result.stderr
        return dict(line.split("=", 1) for line in (tmp_path / "github_output").read_text().splitlines())

    def test_a_scheduled_school_day_reads_it_and_sunday_and_a_dispatch_read_what_they_did(self, fake_gh, tmp_path):
        for day in range(1, 7):
            assert self._shard_step(fake_gh, tmp_path, event=SCHEDULED, weekday=str(day)) == {
                "shard": scheduled_shard(day), "daily": "simplify_internships"}
        assert self._shard_step(fake_gh, tmp_path, event=SCHEDULED, weekday="7") == {"shard": "national", "daily": ""}
        for schools in ("uw,wisc", "national", ""):
            assert self._shard_step(fake_gh, tmp_path, event=MANUAL, schools=schools) == {"shard": schools, "daily": ""}

    def test_a_scheduled_run_reads_the_weekday_the_guard_chose_whatever_the_day(self, fake_gh, tmp_path):
        # Wednesday 2026-12-02, after Wednesday's group had been read: Tuesday's.
        assert self._shard_step(fake_gh, tmp_path, event=SCHEDULED, weekday="3", due="2") == {
            "shard": scheduled_shard(2), "daily": "simplify_internships"}
        # The national group caught up on a Monday reads all of national, as on its own day.
        assert self._shard_step(fake_gh, tmp_path, event=SCHEDULED, weekday="1", due="7") == {
            "shard": "national", "daily": ""}
        # A dispatch reads what it names.
        assert self._shard_step(fake_gh, tmp_path, event=MANUAL, schools="uw,wisc", due="2") == {
            "shard": "uw,wisc", "daily": ""}

    def test_the_refresh_is_asked_for_it_beside_the_days_schools(self):
        script = str(_workflow_step("Run data refresh")["run"])
        head = script[:script.index('if [[ "${{ steps.mode.outputs.deep }}" == "true" ]]; then')]
        for shard, daily, args in [
            ("uw,wisc", "simplify_internships", "--schools uw,wisc --national-sources simplify_internships"),
            ("uw,wisc", "", "--schools uw,wisc"),
            ("national", "", "--national"),
            ("", "", ""),
        ]:
            filled = head.replace("${{ steps.shard.outputs.shard }}", shard).replace(
                "${{ steps.shard.outputs.daily }}", daily)
            assert "${{" not in filled
            result = subprocess.run(["bash", "-e", "-c", filled + 'printf %s "$ARGS"'], capture_output=True, text=True)
            assert (result.returncode, result.stdout) == (0, args), result.stderr
        # Both modes pass what was built.
        assert script.count("$ARGS\n") == 2

    @staticmethod
    def _python_calls(tmp_path, snippet, **env):
        """What a line of the publish step hands python3, word for word."""
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir(exist_ok=True)
        log = tmp_path / "python.log"
        log.write_text("")
        (bin_dir / "python3").write_text(
            f'#!{sys.executable}\nimport json, os, sys\n'
            'open(os.environ["CALLS"], "a").write(json.dumps(sys.argv[1:]) + "\\n")\n')
        (bin_dir / "python3").chmod(0o755)
        result = subprocess.run(
            ["bash", "-c", "set -euo pipefail\n" + snippet], capture_output=True, text=True,
            env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "CALLS": str(log),
                 "RUNNER_TEMP": str(tmp_path), **env})
        assert result.returncode == 0, result.stderr
        return [json.loads(line) for line in log.read_text().splitlines()]

    def test_the_publish_step_authorizes_national_and_splits_it_for_that_list_alone(self, tmp_path):
        script = str(_workflow_step("merge once required checks pass")["run"])
        assert 'DAILY="${{ steps.shard.outputs.daily }}"' in script
        start = script.index("AUTHORIZED=$(python3 scripts/refresh_rotation.py")
        authorize = script[start:script.index("\n", script.index("--targets", start))]
        split = next(line for line in script.splitlines() if "shard_corpus.py split" in line)
        retained = ["--retained-file", f"{tmp_path}/retained-shards"]

        ridden = {"SHARD": "uw,wisc", "TARGETS": "uw,wisc,national", "DAILY": "simplify_internships"}
        assert self._python_calls(tmp_path, authorize, **ridden) == [[
            "scripts/refresh_rotation.py", "--schools", "uw,wisc", "--allow-full", "--targets",
            "--national-sources", "simplify_internships"]]
        assert self._python_calls(tmp_path, split, **ridden) == [[
            "scripts/shard_corpus.py", "split", "--only-shards", "uw,wisc,national", *retained,
            "--national-sources", "simplify_internships"]]
        # Sunday and a dispatch: no such option, and no empty word in its place.
        for plain in ({"DAILY": ""}, {}):
            env = {"SHARD": "national", "TARGETS": "national", **plain}
            assert self._python_calls(tmp_path, authorize, **env) == [[
                "scripts/refresh_rotation.py", "--schools", "national", "--allow-full", "--targets"]]
            assert self._python_calls(tmp_path, split, **env) == [[
                "scripts/shard_corpus.py", "split", "--only-shards", "national", *retained]]

    def test_what_the_step_asks_for_is_what_the_rotation_authorizes(self):
        script = str(_workflow_step("merge once required checks pass")["run"])
        start = script.index("AUTHORIZED=$(python3 scripts/refresh_rotation.py")
        authorize = script[start:script.index("\n", script.index("--targets", start))]
        for daily, authorized in (("simplify_internships", "uw,wisc,national"), ("", "uw,wisc")):
            result = subprocess.run(
                ["bash", "-c", "set -euo pipefail\n" + authorize + '\nprintf %s "$AUTHORIZED"'], cwd=_REPO,
                capture_output=True, text=True, env={**os.environ, "SHARD": "uw,wisc", "DAILY": daily})
            assert (result.returncode, result.stdout) == (0, authorized), result.stderr


class TestBrowserInstallStep:
    """`playwright install --with-deps` runs apt-get. On 2026-11-11 the runner
    could not resolve the Ubuntu mirror, the one attempt failed after ten
    minutes, and the day's 26 schools were not refreshed."""

    _INSTALL = "python -m playwright install --with-deps chromium"

    def _run(self, tmp_path, failures):
        """The script between the pip install and the end of the needs-browser
        branch, with a python whose first ``failures`` calls fail."""
        script = str(_workflow_step("Run data refresh")["run"])
        install = script.split("pip install playwright\n", 1)[1].split("\n  fi\n", 1)[0]
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        log = tmp_path / "calls.log"
        log.write_text("")
        for name, body in {
            "python": 'echo "python $*" >> "$CALLS"\n[ "$(grep -c "^python " "$CALLS")" -gt "$FAILURES" ]\n',
            "sleep": 'echo "sleep $1" >> "$CALLS"\n',
        }.items():
            (bin_dir / name).write_text("#!/bin/sh\n" + body)
            (bin_dir / name).chmod(0o755)
        result = subprocess.run(
            ["bash", "-e", "-c", install], capture_output=True, text=True,
            env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}",
                 "CALLS": str(log), "FAILURES": str(failures)},
        )
        return result, log.read_text().splitlines()

    def test_an_install_that_works_runs_once(self, tmp_path):
        result, calls = self._run(tmp_path, failures=0)
        assert result.returncode == 0, result.stderr
        assert calls == [self._INSTALL]

    def test_two_failed_installs_wait_30_then_90_seconds_for_a_third(self, tmp_path):
        result, calls = self._run(tmp_path, failures=2)
        assert result.returncode == 0, result.stderr
        assert calls == [self._INSTALL, "sleep 30", self._INSTALL, "sleep 90", self._INSTALL]
        assert result.stdout.count("::warning::") == 2

    def test_a_third_failed_install_fails_the_step(self, tmp_path):
        result, calls = self._run(tmp_path, failures=3)
        assert result.returncode == 1
        assert calls == [self._INSTALL, "sleep 30", self._INSTALL, "sleep 90", self._INSTALL]
        assert "::error::" in result.stdout


class TestRequiredChecksRegister:
    """The data PR's required checks are listed only once CI's `decide` job has
    run. The step waits for all three, however long a runner takes to pick
    that job up, before it watches them."""

    @staticmethod
    def _wait():
        script = str(_workflow_step("merge once required checks pass")["run"])
        start = script.index("for i in $(seq 1 40); do")
        return 'BRANCH=auto/refresh-data-1\n' + script[start:script.index('gh pr checks "$BRANCH" --required --watch', start)]

    @pytest.mark.parametrize("listed, sleeps", [([3], 0), ([0, 0, 3], 2), ([0, 1, 1, 3], 3), ([0], 40)],
                             ids=["at-once", "after-decide", "one-at-a-time", "never"])
    def test_it_waits_until_all_three_are_listed(self, fake_gh, listed, sleeps):
        result, calls = fake_gh(self._wait(), {"required_listed": listed})
        assert result.returncode == 0, result.stderr
        assert [call for call in calls if call[0] == "sleep"] == [["sleep", "15"]] * sleeps
        assert result.stdout.count("waiting for required checks to register") == sleeps
