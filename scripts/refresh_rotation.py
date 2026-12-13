#!/usr/bin/env python3
"""Canonical weekly refresh rotation and manual-shard validation.

The workflow delegates all shard selection to this module so collector
registration and the weekly schedule cannot silently drift apart. It also
decides which weekday's group a scheduled run reads, whether a refresh run may
start beside another one, and whether a run that one of those decisions
stopped mails the operator.

The workflow runs ``--due`` and ``--overlap`` before it checks the repository
out, from a copy of this file alone, and ``--alert`` from the same copy, so
nothing here imports from the repository at load time.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

NATIONAL_SHARD = "national"
_SLUG_RE = re.compile(r"[a-z0-9-]{1,64}")

# Balanced by the committed per-school record counts as of 2026-07-31. Keep
# this explicit and reviewable; validate_rotation() proves it covers every
# registered school exactly once.
WEEKLY_ROTATION: dict[int, tuple[str, ...]] = {
    1: (
        "uiuc", "rutgers", "ncsu", "asu", "ucr", "uiowa", "iastate",
        "buffalo", "fsu", "bc", "emory", "tufts", "stevens", "middlebury",
        "carleton", "amherst", "grinnell", "hamilton", "davidson",
        "macalester", "cmc",
    ),
    2: (
        "ucb", "mit", "usc", "umn", "tamu", "psu", "msu", "utah", "uconn",
        "usf", "georgetown", "nyu", "uva", "njit", "wpi",
    ),
    3: (
        "uw", "wisc", "purdue", "duke", "dartmouth", "harvard", "rochester",
        "yale", "umd", "bu", "rpi", "indiana", "drexel", "uky", "lehigh",
        "wesleyan", "unc", "colgate", "smith", "wellesley", "vassar",
        "bowdoin", "wlu", "coloradocollege", "kenyon", "haverford",
    ),
    4: (
        "utexas", "ucla", "boulder", "cornell", "brown", "rice",
        "vanderbilt", "nd", "vt", "arizona", "pitt", "houston", "udel",
        "uga", "oregonstate", "syracuse",
    ),
    5: (
        "stanford", "ucsd", "princeton", "jhu", "northwestern", "columbia",
        "uf", "washu", "ucsc", "cmu", "ucf", "miami", "clemson",
        "cincinnati", "unl",
    ),
    6: (
        "gatech", "uchicago", "uci", "ucsb", "umich", "upenn", "caltech",
        "osu", "umass", "neu", "sbu", "casewestern", "colostate", "utk",
        "lsu", "utdallas", "pomona", "colby", "swarthmore",
        "barnard", "bates", "brynmawr",
    ),
    7: (NATIONAL_SHARD,),
}

# Isolated batches exist for collectors whose runtime and failure profile differ
# materially from the rest of their day's shard; they stay serialized with the
# primary rotation because collector_status is a global CAS input.
#
# Empty since 2026-09-06: UC Davis was the only entry, and it left the
# supported set (src/school_scope.py). Scheduling it would now fail
# validate_rotation() below, which is the intended coupling — a school the
# product does not offer must not be scraped on a timer.
ISOLATED_WEEKLY_SHARDS: dict[int, tuple[str, ...]] = {}


def registered_school_slugs() -> frozenset[str]:
    """Schools the rotation is expected to schedule.

    Excludes the unsupported set, and validate_rotation() below pins the two
    together: dropping a school from the product without dropping it from the
    rotation fails loudly here rather than leaving a shard that scrapes a
    school nobody is served.
    """
    from src.normalizers.school_audience import SOURCE_DEFAULTS
    from src.school_scope import is_supported

    return frozenset(
        school for school, _ in SOURCE_DEFAULTS.values()
        if school and is_supported(school)
    )


def validate_rotation() -> None:
    """Raise when the rotation is not an exact partition of registrations."""

    if set(WEEKLY_ROTATION) != set(range(1, 8)):
        raise ValueError("weekly rotation must define UTC weekdays 1 through 7")
    if WEEKLY_ROTATION[7] != (NATIONAL_SHARD,):
        raise ValueError("UTC day 7 must be the national-only shard")

    primary = [
        slug
        for day in range(1, 7)
        for slug in WEEKLY_ROTATION[day]
    ]
    isolated = [
        slug
        for day in sorted(ISOLATED_WEEKLY_SHARDS)
        for slug in ISOLATED_WEEKLY_SHARDS[day]
    ]
    scheduled = [*primary, *isolated]
    duplicates = sorted({slug for slug in scheduled if scheduled.count(slug) > 1})
    if duplicates:
        raise ValueError(f"school slugs scheduled more than once: {duplicates}")

    registered = registered_school_slugs()
    missing = sorted(registered - set(scheduled))
    unknown = sorted(set(scheduled) - registered)
    if missing or unknown:
        raise ValueError(
            f"rotation does not match collector registrations; "
            f"missing={missing}, unknown={unknown}"
        )


def scheduled_shard(utc_weekday: int, *, isolated: bool = False) -> str:
    validate_rotation()
    rotation = ISOLATED_WEEKLY_SHARDS if isolated else WEEKLY_ROTATION
    try:
        return ",".join(rotation[utc_weekday])
    except KeyError as exc:
        if isolated:
            raise ValueError(
                "no isolated refresh batch is registered for that UTC weekday"
            ) from exc
        raise ValueError("UTC weekday must be an integer from 1 through 7") from exc


def _stamp(value) -> datetime | None:
    """A ledger timestamp in UTC; None when it is not one."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _rows(section) -> dict:
    return section if isinstance(section, dict) else {}


def last_reads(ledger) -> dict[int, datetime | None]:
    """When each weekday's group was last read by a run whose data reached main.

    ``ledger`` is data/processed/source_health.json as committed. A school
    was read when its roster was last attempted, or when its shard was last
    published if that is older: the attempt says a deep run read it, the
    publish that what the run read reached main. The publish stamp alone
    would not do. Every run that writes a shard stamps it, and a dispatch
    with deep=false, the form's default, reads no roster. The rosters are the
    school's ``*_faculty`` source rows, which only a deep run attempts (uiuc's
    excepted, one school); a school with a source per department was read at
    the newest of them.

    A school group's read is the moment at or after which at least half of
    its schools were read. Not the oldest: uiuc was withheld on three Mondays
    of seven (2026-10-19, 11-09, 11-30), and each time Monday's group would
    have been the one read longest ago for as long as that lasted. Not the
    newest: one school dispatched by hand would pass for its group. A run cut
    at its time budget stamps an attempt on the schools it did not reach and
    publishes them with the rows they had, so it is the group's read.

    National.json is written on every scheduled day, for the internship list,
    so its publish stamp is new daily. Only the national group's own run
    attempts the other national sources: its read is the attempt at least
    half of the ledger's national source rows share, whatever came of each
    (on 2026-12-03 eleven of those sixteen had not succeeded since August).
    """
    shards = _rows(ledger.get("shards")) if isinstance(ledger, dict) else {}
    sources = _rows(ledger.get("sources")) if isinstance(ledger, dict) else {}
    national, rosters = [], {}
    for name, row in sources.items():
        school = row.get("school") if isinstance(row, dict) else None
        if not isinstance(school, str):
            continue
        attempt = _stamp(row.get("last_attempt_at"))
        if school == NATIONAL_SHARD:
            national.append(attempt)
        elif attempt is not None and name.endswith("_faculty"):
            rosters[school] = max(attempt, rosters.get(school, attempt))
    reads: dict[int, datetime | None] = {}
    for day, group in WEEKLY_ROTATION.items():
        if group == (NATIONAL_SHARD,):
            stamps = national
        else:
            stamps = []
            for school in group:
                published = _stamp(_rows(shards.get(school)).get("last_publish_at"))
                stamps.append(min(published, rosters[school]) if published and school in rosters else None)
        known = sorted((stamp for stamp in stamps if stamp is not None), reverse=True)
        half = (len(stamps) + 1) // 2
        reads[day] = known[half - 1] if half and len(known) >= half else None
    return reads


def _owed(now: datetime, last_read: dict[int, datetime | None], *, weeks: int = 1) -> list[int]:
    """Weekdays whose group has no read since its weekday last began, ``weeks`` weeks running."""
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return [
        day for day in WEEKLY_ROTATION
        if last_read.get(day) is None
        or last_read[day] < midnight - timedelta(days=(now.isoweekday() - day) % 7 + 7 * (weeks - 1))
    ]


# A group that has missed two of its weekdays is tried on its own weekday
# and, of the spare runs, only on those of the third day after it. At every
# spare run it was read seven times a week for as long as it failed, 15 to 26
# universities and a mail each time. Midway between two of its own weekdays,
# so a repair is picked up within four days; a fixed distance, so two such
# groups never share a day.
_SPARE_DAY_OF_A_FAILING_GROUP = 3


def _waiting(now: datetime, last_read: dict[int, datetime | None]) -> list[int]:
    """The owed weekdays a spare run may read, the one whose turn it is first."""
    today = now.isoweekday()
    line = sorted(
        (day for day in _owed(now, last_read) if (day - today) % 7 > 1),
        key=lambda day: (last_read.get(day) is not None, last_read.get(day) or now, day),
    )
    failing = set(_owed(now, last_read, weeks=2))
    line = [day for day in line if day not in failing] or [
        day for day in line if (today - day) % 7 == _SPARE_DAY_OF_A_FAILING_GROUP
    ]
    turn = now.toordinal() % len(line) if line else 0
    return line[turn:] + line[:turn]


def due_weekday(now: datetime, last_read: dict[int, datetime | None]) -> int | None:
    """The weekday whose group a scheduled run starting at ``now`` reads, or None.

    The group used to be the UTC weekday of the start. GitHub starts scheduled
    runs hours late and drops some: the fire of Tuesday 2026-12-01 started on
    Wednesday at 02:01Z and read Wednesday's group, the next fire never ran,
    and Tuesday's fifteen schools were left two weeks between reads.

    ``last_read`` is last_reads(). A group is owed when it has not been read
    since 00:00 UTC of the last day that was its weekday, today included. The
    run reads today's group if that is owed, so a group whose runs keep
    failing never takes another group's day; else a group that waits, owed
    because its weekday passed without a run that reached main; else nothing.

    Whole days, not hours before ``now``: a group published at 02:00 has been
    read when a late fire starts at 23:30 the same day. A read on the eve of
    its weekday is not that weekday's: the day's own run also carries the
    internship list, the deadline pass and the check-in, so a day's fires read
    nothing only after a read of that day's group reached main that day. So a
    group whose weekday is tomorrow does not wait: a read today would be
    repeated by tomorrow's first run.

    Of the groups that wait, those that missed one weekday go before those
    that missed more, and groups alike take the spare runs by turns, one UTC
    day each. The one read longest ago every time would be the group that
    fails at each try, at every spare run, with a group that only lost its
    fire waiting behind it for its own weekday. A group that two of its own
    days and the spare runs between them could not read is that group: it
    keeps its weekday, and of the spare runs it has those of one day a week
    (_SPARE_DAY_OF_A_FAILING_GROUP).
    """
    now = now.astimezone(UTC)
    if now.isoweekday() in _owed(now, last_read):
        return now.isoweekday()
    waiting = _waiting(now, last_read)
    return waiting[0] if waiting else None


def normalize_requested_shard(raw: str, *, allow_full: bool = False) -> str:
    """Validate an untrusted workflow_dispatch value and return it unchanged."""
    from src.school_scope import is_supported

    if raw == "":
        if allow_full:
            return ""
        raise ValueError("an explicit school shard or national is required")
    if raw != raw.strip() or not re.fullmatch(
        r"[a-z0-9-]+(?:,[a-z0-9-]+)*", raw
    ):
        raise ValueError(
            "schools must be lowercase comma-separated school slugs, or national"
        )
    if raw == NATIONAL_SHARD:
        return raw

    slugs = raw.split(",")
    if NATIONAL_SHARD in slugs:
        raise ValueError("national cannot be combined with school slugs")
    if len(slugs) != len(set(slugs)):
        raise ValueError("school shard contains duplicate slugs")
    unsupported = sorted(slug for slug in slugs if not is_supported(slug))
    if unsupported:
        raise ValueError(
            f"school(s) no longer supported by this product: {unsupported} "
            "(see src/school_scope.py)"
        )
    invalid = sorted(slug for slug in slugs if _SLUG_RE.fullmatch(slug) is None)
    unknown = sorted(set(slugs) - registered_school_slugs())
    if invalid or unknown:
        raise ValueError(f"invalid or unknown school slugs: {invalid or unknown}")
    return ",".join(slugs)


def normalize_publication_unit(raw: str) -> str:
    """Validate one canonical unit that automation may publish or replay."""

    normalized = normalize_requested_shard(raw, allow_full=False)
    canonical_units = {
        ",".join(WEEKLY_ROTATION[day])
        for day in range(1, 8)
    } | {
        ",".join(shard)
        for shard in ISOLATED_WEEKLY_SHARDS.values()
    }
    if normalized in canonical_units or "," not in normalized:
        return normalized
    raise ValueError(
        "manual refresh must select national, one school, or one canonical "
        "scheduled shard"
    )


# The UIUC faculty collector and UCSB URCA recruiting directory use Chromium
# outside the faculty_graph/campus_graph configuration engines.
_BROWSER_SCHOOLS_OUTSIDE_ENGINE = frozenset({"uiuc", "ucsb"})


def _config_needs_browser(school: dict) -> bool:
    for dept in school.get("departments", []):
        for block in ("scrape", "api", "ajax", "json_dir", "sitemap"):
            cfg = dept.get(block)
            if not isinstance(cfg, dict):
                continue
            if cfg.get("render"):
                return True
            enrich = cfg.get("profile_enrich")
            if isinstance(enrich, dict) and enrich.get("render"):
                return True
    # campus_graph configs carry `sources`, not `departments`, and a source
    # behind Cloudflare needs Chromium for exactly the same reason a
    # client-rendered roster does. Missing this half would reproduce the
    # hardcoded-alternation bug one file over: the crawl degrades to None,
    # which reads as an unreachable page, and the source still reports ok.
    for source in school.get("sources", []):
        if isinstance(source, dict) and source.get("render"):
            return True
    return False


def _national_source_renders(school: dict) -> bool:
    """Whether a render campus source of ``school`` publishes in national.json.

    refresh_all crawls such a source on the national shard's run, not on the
    school's, so that run is the one that needs Chromium for it.
    """
    emit = school.get("emit") or {}
    for source in school.get("sources", []):
        bucket = emit.get(source.get("emit")) if isinstance(source, dict) else None
        if bucket and bucket[1] is None and source.get("render"):
            return True
    return False


def browser_schools() -> frozenset[str]:
    """Slugs whose collectors need headless Chromium, derived from the configs.

    ``national`` is among them when a campus source the national shard crawls
    renders (_national_source_renders).

    The workflow used to carry this as a hardcoded alternation, and 11
    render-mode schools (asu, brown, casewestern, colostate, drexel, indiana,
    lsu, rpi, uky, unl, utdallas) were missing from it. They collected anyway,
    but only by luck: the install is per-RUN, and every shard happened to
    contain at least one listed school. Nothing enforced that. A school moving
    days, or an edit to the shard table, and those departments go quiet with
    no signal — ``_render_soup`` lazy-imports Playwright and degrades to None
    when it is absent, which looks identical to an unreachable directory, and
    the source still reports "ok" on whatever its other departments returned.
    """
    import importlib
    import pkgutil

    import src.collectors.schools as schools_pkg

    needed = set(_BROWSER_SCHOOLS_OUTSIDE_ENGINE)
    for module in pkgutil.iter_modules(schools_pkg.__path__):
        # Both halves of a school: `<slug>_faculty` (faculty_graph departments)
        # and `<slug>` (campus_graph sources). Scanning only the first left
        # every Cloudflare-walled campus source without a Chromium install.
        if module.name.startswith("_"):
            continue
        try:
            loaded = importlib.import_module(
                f"src.collectors.schools.{module.name}"
            )
        except Exception:  # noqa: BLE001 — a broken config must not break scheduling
            continue
        config = getattr(loaded, "SCHOOL", None)
        if isinstance(config, dict) and _config_needs_browser(config):
            slug = config.get("school_slug")
            if slug:
                needed.add(slug)
        if isinstance(config, dict) and _national_source_renders(config):
            needed.add(NATIONAL_SHARD)
    return frozenset(needed)


def shard_needs_browser(shard: str) -> bool:
    """True when any school this run will scrape needs headless Chromium."""

    normalized = normalize_requested_shard(shard, allow_full=True)
    if normalized == NATIONAL_SHARD:
        return NATIONAL_SHARD in browser_schools()
    if normalized == "":
        return True
    return bool(set(normalized.split(",")) & browser_schools())


def daily_national_sources(shard: str) -> tuple[str, ...]:
    """The national sources a scheduled run of ``shard`` reads beside it.

    The internship list closes listings every day and national.json has one
    day of the week, so by Saturday a tenth of the internships shown as open
    were closed. Every scheduled day reads that one list (the owner's choice,
    2026-11-20). The national shard's own run reads every national source, so
    it adds none.
    """
    from src.collectors.refresh_contract import DAILY_NATIONAL_SOURCES

    if normalize_requested_shard(shard) == NATIONAL_SHARD:
        return ()
    return tuple(sorted(DAILY_NATIONAL_SOURCES))


def target_shards(shard: str, national_sources: tuple[str, ...] = ()) -> tuple[str, ...]:
    """Return the exact committed shard names a run is authorized to replace.

    ``national_sources`` are the national sources a school shard's run also
    read. Their rows publish in national.json, so that shard is authorized
    too, for those rows alone (shard_corpus.py split --national-sources).
    """
    if national_sources:
        from src.collectors.refresh_contract import DAILY_NATIONAL_SOURCES

        unknown = sorted(set(national_sources) - DAILY_NATIONAL_SOURCES)
        if unknown:
            raise ValueError(f"not a national source a school shard can refresh: {unknown}")
    normalized = normalize_requested_shard(shard, allow_full=True)
    if normalized == "":
        return tuple(sorted((*registered_school_slugs(), NATIONAL_SHARD)))
    if normalized == NATIONAL_SHARD:
        return (NATIONAL_SHARD,)
    if national_sources:
        return (*normalized.split(","), NATIONAL_SHARD)
    return tuple(normalized.split(","))


# Scheduled and manual refreshes sit in separate concurrency groups (see
# refresh-data.yml), so GitHub does not keep them apart; the workflow's first
# step asks overlap_decision() instead. Production wins: a scheduled run
# cancels a manual one already in progress, and a manual run defers to any.
PRODUCTION_EVENT = "schedule"
_REFRESH_BRANCH = re.compile(r"auto/refresh-data-([0-9]+)(?:-r[0-9]+)?")
_SHARD_DIR = "data/processed/shards/"


@dataclass(frozen=True)
class OverlapDecision:
    action: str  # "proceed", "defer" or "cancel"
    cancel: tuple[int, ...] = ()
    level: str = "info"  # how the workflow reports message: info, warning or error
    message: str = ""


def _runs_in_progress(payload) -> list[tuple[int, str]] | None:
    """(id, event) of each in-progress run in a workflow-runs API response.

    None when the payload is not one: a failed request leaves nothing to read,
    or an error body.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("workflow_runs"), list):
        return None
    runs = set()
    for run in payload["workflow_runs"]:
        if not isinstance(run, dict):
            return None
        run_id, event, status = run.get("id"), run.get("event"), run.get("status")
        if type(run_id) is not int or not isinstance(event, str) or not isinstance(status, str):
            return None
        # A queued run has not started; it asks for itself when it does.
        if status == "in_progress":
            runs.add((run_id, event))
    return sorted(runs)


def overlap_decision(event_name: str, run_id: int, payload) -> OverlapDecision:
    """Whether refresh run ``run_id`` may start beside the runs in ``payload``.

    ``payload`` is the response of the workflow's runs?status=in_progress
    request, or None when that request failed. Two refreshes must not mutate
    the corpus at once, and a scheduled run's daily shard must not wait on a
    manual recovery: a scheduled run cancels every other in-progress run that
    is not scheduled, and a manual run defers to any. A failed request defers a
    manual run and lets a scheduled one through, as a broken API should not
    cost a day of the rotation.
    """
    runs = _runs_in_progress(payload)
    production = event_name == PRODUCTION_EVENT
    if runs is None:
        if production:
            return OverlapDecision(
                "proceed", level="warning",
                message="Could not list the refresh runs in progress; the scheduled "
                        "refresh proceeds without checking for a manual one.",
            )
        return OverlapDecision(
            "defer", level="error",
            message="Could not list the refresh runs in progress, so this manual "
                    "dispatch cannot tell that none is running. Re-dispatch it.",
        )
    others = [(other, event) for other, event in runs if other != run_id]
    if not others:
        return OverlapDecision("proceed", message="No other refresh in progress; proceeding.")
    if not production:
        ids = ", ".join(str(other) for other, _ in others)
        return OverlapDecision(
            "defer", level="error",
            message=f"A refresh run is already in progress ({ids}). This manual dispatch "
                    "is deferring rather than racing the corpus; re-dispatch once it finishes.",
        )
    manual = tuple(other for other, event in others if event != PRODUCTION_EVENT)
    scheduled = ", ".join(str(other) for other, event in others if event == PRODUCTION_EVENT)
    # The schedule's own concurrency group queues scheduled runs, so another
    # one in progress bypassed that group. It is left running.
    beside = (f"Scheduled run(s) {scheduled} are in progress outside their "
              "concurrency group and are left running.") if scheduled else ""
    if manual:
        ids = ", ".join(str(other) for other in manual)
        return OverlapDecision(
            "cancel", cancel=manual, level="warning",
            message=f"Production wins: cancelling manual refresh run(s) {ids} before "
                    f"this scheduled refresh starts. {beside}".rstrip(),
        )
    return OverlapDecision("proceed", level="warning", message=beside)


@dataclass(frozen=True)
class AlertDecision:
    send: bool
    message: str = ""


def alert_decision(event_name: str, run_id: int, job_status: str, guard_outcome: str,
                   payload) -> AlertDecision:
    """Whether refresh run ``run_id``, which failed or was cancelled, mails the operator.

    The overlap guard stops a manual run on purpose two ways: the run defers
    to a refresh in progress (its guard step reports ``defer`` and fails the
    job), or a scheduled run's guard cancels it. Neither run failed, and the
    refresh it stood aside for is running, so the "data refresh FAILED" mail
    was false. ``payload`` is the in-progress listing taken when the alert
    step runs: it must still show that other refresh, or the alert is sent,
    as it is for a scheduled run, a guard that could not decide, and anything
    the listing cannot answer.
    """
    if event_name == PRODUCTION_EVENT:
        return AlertDecision(True)
    runs = _runs_in_progress(payload)
    if runs is None:
        return AlertDecision(True, "Could not list the refresh runs in progress; alerting.")
    others = [(other, event) for other, event in runs if other != run_id]
    if guard_outcome == "defer" and others:
        ids = ", ".join(str(other) for other, _ in others)
        return AlertDecision(False, f"This manual run deferred to refresh run(s) {ids} in "
                                    "progress; that is not a failed refresh, so no alert.")
    scheduled = [other for other, event in others if event == PRODUCTION_EVENT]
    if job_status == "cancelled" and scheduled:
        ids = ", ".join(str(other) for other in scheduled)
        return AlertDecision(False, f"Scheduled refresh run(s) {ids} cancelled this manual "
                                    "run as the overlap guard does; no alert.")
    return AlertDecision(True)


def superseded_refresh_prs(prs: list, run_id: int, published: set[str],
                           partly: set[str] | frozenset[str] = frozenset()) -> list[int]:
    """Open data-refresh PRs from runs older than ``run_id`` that this run supersedes.

    ``prs`` is ``gh pr list --json number,headRefName,files,changedFiles``
    output and ``published`` the shards this run publishes. A refresh closes
    these before opening its own PR. It used to close every open
    auto/refresh-data-* PR, newer runs' included; a branch names the run that
    opened it, and a run's id grows with the time it was created.

    Comparing run ids was safe only while every run rewrote every school's
    shard. --only-shards (#722) broke that premise: a run writes only the
    shards it publishes, and on 2026-10-31 a run that published 22 schools
    closed #1174, which held 15 other schools' scrape. So a PR closes only
    when every shard file it changes is one of ``published``; the shared
    ledgers do not count. A PR whose file list is incomplete stays open: gh
    lists at most 100 files, and an unlisted one could be a shard.

    ``partly`` names the shards this run publishes for some of their sources
    only: national.json, on a day whose run read the internship list beside
    its schools. That does not supersede a PR holding the national shard's own
    scrape, so such a shard counts only for a PR that also changes a shard in
    ``published``, as an earlier day's run of the same schools does.
    """
    if not isinstance(prs, list):
        raise ValueError("expected a list of pull requests")
    replaced = {f"{_SHARD_DIR}{shard}.json" for shard in published}
    in_part = {f"{_SHARD_DIR}{shard}.json" for shard in partly}
    stale = []
    for pr in prs:
        match = _REFRESH_BRANCH.fullmatch(str(pr.get("headRefName", "")))
        if not match or int(match.group(1)) >= run_id:
            continue
        files = pr.get("files")
        if not isinstance(files, list) or pr.get("changedFiles") != len(files):
            continue
        shards = [entry["path"] for entry in files if entry["path"].startswith(_SHARD_DIR)]
        if all(path in replaced or path in in_part for path in shards) and (
                not shards or any(path in replaced for path in shards)):
            stale.append(int(pr["number"]))
    return sorted(stale)


def _annotate(level: str, message: str) -> None:
    """Print message to stderr, as a workflow annotation when it is one."""
    if level in ("notice", "warning", "error"):
        message = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        message = f"::{level}::{message}"
    print(message, file=sys.stderr)


def _overlap_cli(event_name: str, run_id: int, runs_path: str) -> int:
    try:
        payload = json.loads(Path(runs_path).read_text())
    except (OSError, ValueError):
        payload = None
    decision = overlap_decision(event_name, run_id, payload)
    if decision.message:
        _annotate(decision.level, decision.message)
    print(" ".join([decision.action, *(str(other) for other in decision.cancel)]))
    return 0


def _alert_cli(event_name: str, run_id: int, job_status: str, guard_outcome: str,
               runs_path: str) -> int:
    try:
        payload = json.loads(Path(runs_path).read_text())
    except (OSError, ValueError):
        payload = None
    decision = alert_decision(event_name, run_id, job_status, guard_outcome, payload)
    if decision.message:
        _annotate("info", decision.message)
    print("send" if decision.send else "skip")
    return 0


def _due_cli(ledger_path: str, now: datetime) -> int:
    try:
        ledger = json.loads(Path(ledger_path).read_text())
    except (OSError, ValueError):
        ledger = None
    if not isinstance(ledger, dict) or not isinstance(ledger.get("shards"), dict):
        _annotate("warning", "Could not read the ledger of what has been published, so this "
                             "scheduled run cannot tell what was read: it reads today's group.")
        ledger = None
    reads = last_reads(ledger)
    now = now.astimezone(UTC)
    for weekday, read in reads.items():
        # A run stamps its read with its own clock. A later stamp was put in
        # the ledger by hand, and as a read it would silence the group until
        # that moment; ten minutes are left for a runner whose clock differs.
        if read is not None and read > now + timedelta(minutes=10):
            _annotate("warning", f"The ledger dates the last read of weekday {weekday} "
                                 f"({','.join(WEEKLY_ROTATION[weekday])}) at {read:%Y-%m-%dT%H:%MZ}, which is "
                                 "later than now. That is no read: the group counts as never read.")
            reads[weekday] = None
    day = due_weekday(now, reads)

    def read_at(weekday: int) -> str:
        return f"{reads[weekday]:%Y-%m-%dT%H:%MZ}" if reads[weekday] else "never"

    today = now.isoweekday()
    later = ", ".join(f"{other} (last read {read_at(other)})"
                      for other in _owed(now, reads) if other not in (day, today))
    if day is None:
        _annotate("notice", f"Nothing is due: today's group was last read {read_at(today)} and "
                            + (f"weekday {later} has its own day tomorrow. " if later
                               else "no group has missed its weekday. ")
                            + "This run reads no roster and opens no pull request.")
    elif day == today:
        _annotate("info", f"Reading today's group, weekday {day} ({','.join(WEEKLY_ROTATION[day])}): "
                          f"last read {read_at(day)}.")
    else:
        _annotate("notice", f"Today's group was last read {read_at(today)}. Reading weekday {day} "
                            f"({','.join(WEEKLY_ROTATION[day])}) in its place: last read "
                            f"{read_at(day)}, and its weekday passed without a run that reached main."
                            + (f" Left for a later run: weekday {later}." if later else ""))
    print(day if day is not None else "none")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--day", type=int, help="UTC weekday (1=Monday, 7=Sunday)")
    group.add_argument("--schools", help="Untrusted manual shard input")
    group.add_argument(
        "--due",
        action="store_true",
        help="Print the UTC weekday whose group a scheduled run starting now reads, or none (needs --ledger)",
    )
    group.add_argument(
        "--overlap",
        action="store_true",
        help="Print proceed, defer or 'cancel <run ids>' for this run (needs --event, --run-id, --runs)",
    )
    group.add_argument(
        "--alert",
        action="store_true",
        help="Print send or skip: does this failed or cancelled run mail the operator "
             "(needs --event, --run-id, --job-status, --guard, --runs)",
    )
    group.add_argument(
        "--superseded-prs",
        action="store_true",
        help="Print the open refresh PRs older runs left whose shards this run publishes, "
             "from gh pr list JSON on stdin (needs --run-id, --published and --retained-file)",
    )
    parser.add_argument(
        "--national-sources",
        help="Comma-separated national sources a school shard's run also read. With --targets, "
             "national is authorized too; with --superseded-prs, national counts as published "
             "for those sources only",
    )
    parser.add_argument(
        "--ledger",
        help="File holding data/processed/source_health.json as main has it; empty or unreadable "
             "means nothing is known to have been read",
    )
    parser.add_argument("--now", help="With --due, the start time to answer for instead of the clock (ISO 8601)")
    parser.add_argument("--event", help="This run's github.event_name")
    parser.add_argument("--run-id", type=int, help="This run's github.run_id")
    parser.add_argument(
        "--runs",
        help="File holding the in-progress workflow-runs API response; empty or unreadable means the request failed",
    )
    parser.add_argument("--job-status", help="This run's job.status: success, failure or cancelled")
    parser.add_argument("--guard", help="The overlap guard step's outcome output; empty when it wrote none")
    parser.add_argument("--published", help="Comma-separated shards this run publishes")
    parser.add_argument(
        "--retained-file",
        help="File holding the comma-separated shards whose committed copy the split kept (shrink guard)",
    )
    parser.add_argument(
        "--allow-full",
        action="store_true",
        help="Allow an empty manual value to mean a full refresh",
    )
    parser.add_argument(
        "--targets",
        action="store_true",
        help="Print the authorized committed shard names",
    )
    parser.add_argument(
        "--isolated",
        action="store_true",
        help="Select the isolated batch registered for --day",
    )
    parser.add_argument(
        "--needs-browser",
        action="store_true",
        help="Print true/false: does the selected shard need headless Chromium",
    )
    parser.add_argument(
        "--publication-unit",
        action="store_true",
        help="Require a bounded canonical publication unit for --schools",
    )
    parser.add_argument(
        "--daily-sources",
        action="store_true",
        help="Print the national sources a scheduled run of the selected shard also reads",
    )
    args = parser.parse_args()

    if args.due:
        now = datetime.now(UTC) if args.now is None else _stamp(args.now)
        if args.ledger is None or now is None:
            parser.error("--due needs --ledger, and --now must be an ISO 8601 time")
        return _due_cli(args.ledger, now)
    if args.overlap:
        if not args.event or args.run_id is None or args.runs is None:
            parser.error("--overlap needs --event, --run-id and --runs")
        return _overlap_cli(args.event, args.run_id, args.runs)
    if args.alert:
        if not args.event or args.run_id is None or args.runs is None or args.job_status is None:
            parser.error("--alert needs --event, --run-id, --job-status and --runs")
        return _alert_cli(args.event, args.run_id, args.job_status, args.guard or "", args.runs)
    if args.superseded_prs:
        if args.run_id is None or args.published is None or args.retained_file is None:
            parser.error("--superseded-prs needs --run-id, --published and --retained-file")
        try:
            kept = set(Path(args.retained_file).read_text(encoding="utf-8").strip().split(","))
        except OSError as exc:
            parser.error(f"unreadable list of retained shards: {exc}")
        # A shard the split kept from main is not published, though $TARGETS names it.
        published = {shard for shard in args.published.split(",") if shard} - kept
        partly = {NATIONAL_SHARD} & published if args.national_sources else set()
        try:
            stale = superseded_refresh_prs(
                json.load(sys.stdin), args.run_id, published - partly, partly)
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            parser.error(f"unreadable pull request list: {exc}")
        for number in stale:
            print(number)
        return 0

    try:
        if args.day is not None:
            shard = scheduled_shard(args.day, isolated=args.isolated)
        else:
            if args.isolated:
                raise ValueError("--isolated requires --day")
            if args.publication_unit:
                if args.allow_full:
                    raise ValueError(
                        "--publication-unit cannot be combined with --allow-full"
                    )
                shard = normalize_publication_unit(args.schools or "")
            else:
                shard = normalize_requested_shard(
                    args.schools or "",
                    allow_full=args.allow_full,
                )
        if args.needs_browser:
            print("true" if shard_needs_browser(shard) else "false")
        elif args.daily_sources:
            print(",".join(daily_national_sources(shard)))
        elif args.targets:
            sources = tuple(s for s in (args.national_sources or "").split(",") if s)
            print(",".join(target_shards(shard, sources)))
        else:
            print(shard)
    except ValueError as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
