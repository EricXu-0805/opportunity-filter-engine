"""When each scheduled workflow starts, and why it is not on the hour.

GitHub's documentation for the `schedule` event names the start of every hour
as its high-load time: runs queued then are delayed first, and under enough
load some are dropped. Every cron here used to start at :00. Since
2026-10-02 the 23:00 reminders run has started between 01:38 and 02:48 UTC
the next day (backend/routes/push.py, _reminder_day), and #1045 had to make
the reminder day independent of the start time.

Moving the minute must not move anything else: each job keeps its hour, its
days and its place in the order, and the two gaps the comments give a reason
for (the scan five hours behind the refresh, saved searches thirty minutes
behind reminders) stay what they were.

Its own file rather than a class in test_ops_plumbing.py, for the same reason
as test_refresh_alerting.py: other branches edit TestWorkflowWiring.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

_WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"

# Hour, day-of-month, month and day-of-week of every fire of every scheduled
# workflow, as they were on the hour. Only the minute may differ.
_KEPT = {
    # Two fires a day since GitHub began starting runs hours late and dropping
    # some: the second reads what the first left owed (due_weekday in
    # scripts/refresh_rotation.py; RUNBOOK.md section 2 has how often).
    "refresh-data.yml": ("6 * * *", "18 * * *"),
    "ops-scan.yml": ("11 * * *",),
    "campus-seed-health.yml": ("12 * * 0",),
    # Daily since GitHub began starting runs hours late and dropping some: its
    # check is still weekly (scripts/snapshot_reminder.py).
    "snapshot-reminder.yml": ("13 * * *",),
    "daily-reminders.yml": ("23 * * *",),
    "saved-searches-refresh.yml": ("23 * * *",),
}


def _crons() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for path in sorted(_WORKFLOWS.glob("*.yml")):
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        # PyYAML resolves the bare key `on` to the boolean True.
        triggers = doc.get("on") or doc.get(True) or {}
        if isinstance(triggers, dict) and "schedule" in triggers:
            found[path.name] = [entry["cron"] for entry in triggers["schedule"]]
    return found


def _minutes_after_midnight(name: str, fire: int = 0) -> int:
    """When fire number ``fire`` of the workflow starts; it must have that many and no more."""
    crons = _crons()[name]
    assert len(crons) == len(_KEPT[name]), name
    minute, hour = crons[fire].split()[:2]
    return int(hour) * 60 + int(minute)


def test_the_inventory_is_every_scheduled_workflow():
    """A new scheduled workflow has to be added here, and so be given a
    minute, rather than slip past the checks below."""
    assert set(_crons()) == set(_KEPT)


@pytest.mark.parametrize("name", sorted(_KEPT))
def test_no_scheduled_workflow_starts_on_the_hour(name):
    for cron in _crons()[name]:
        minute = cron.split()[0]
        assert minute.isdigit(), f"{name}: minute {minute!r} must be one fixed minute"
        assert int(minute) != 0, f"{name}: '{cron}' starts at the top of the hour"


@pytest.mark.parametrize("name", sorted(_KEPT))
def test_each_workflow_keeps_its_fires_their_hours_and_days(name):
    assert tuple(cron.split(maxsplit=1)[1] for cron in _crons()[name]) == _KEPT[name], name


def test_no_two_workflows_share_a_minute():
    minutes = [cron.split()[0] for crons in _crons().values() for cron in crons]
    assert len(minutes) == len(set(minutes)), sorted(minutes)


def test_the_scan_still_starts_at_least_five_hours_after_the_refresh():
    """ops-scan reads the artifact the refresh publishes. 11:00 against 06:00
    was the floor measured on 2026-08-14 (ops-scan.yml); a later refresh
    minute must not eat into it."""
    gap = _minutes_after_midnight("ops-scan.yml") - _minutes_after_midnight("refresh-data.yml")
    assert gap >= 5 * 60, gap


def test_the_refresh_has_a_second_fire_about_twelve_hours_after_the_first():
    """A fire GitHub drops, or starts a day late, used to cost that weekday's
    schools their read: no run was created for the fire of 2026-12-02, and
    the one before it started on the wrong day. The second fire reads what
    the first left owed, so it has to be far enough from it to be dropped or
    delayed separately, and on the same day."""
    first = _minutes_after_midnight("refresh-data.yml", 0)
    second = _minutes_after_midnight("refresh-data.yml", 1)
    assert 11 * 60 <= second - first <= 13 * 60, (first, second)


def test_the_scan_is_at_least_five_hours_from_the_second_fire_too():
    """The second fire starts after that day's scan, so what it publishes is
    read by the next day's: the same floor, counted across midnight."""
    scan = _minutes_after_midnight("ops-scan.yml")
    second = _minutes_after_midnight("refresh-data.yml", 1)
    assert second > scan
    assert scan + 24 * 60 - second >= 5 * 60


def test_saved_searches_stay_thirty_minutes_after_reminders():
    """So a student due both is not notified twice at once."""
    gap = (_minutes_after_midnight("saved-searches-refresh.yml")
           - _minutes_after_midnight("daily-reminders.yml"))
    assert gap == 30, gap


_CRON_LINE = re.compile(r"-\s*cron:\s*'(\d+) (\d+) [^']*'\s*#\s*(.*)")
_CLOCK = re.compile(r"\b(\d{1,2}):(\d{2})\s*UTC\b")


@pytest.mark.parametrize("name", sorted(_KEPT))
def test_the_comment_beside_a_cron_states_its_time(name):
    """Two of these comments carried a UTC time and a US conversion. A moved
    minute must not leave them describing the old one."""
    text = (_WORKFLOWS / name).read_text(encoding="utf-8")
    for minute, hour, comment in _CRON_LINE.findall(text):
        for stated_hour, stated_minute in _CLOCK.findall(comment):
            assert (int(stated_hour), int(stated_minute)) == (int(hour), int(minute)), (
                f"{name}: the comment says {stated_hour}:{stated_minute} UTC, "
                f"the cron runs at {hour}:{int(minute):02d}")
