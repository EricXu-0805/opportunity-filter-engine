"""Per-source publication health — the shard-level freshness ledger.

Publication used to be judged per RUN, so on 2026-08-08 one broken UCSB
sitemap withheld fifteen unrelated schools' fresh data. #8 fixed that by
attributing each release reason to the shard file it describes. This module
fixes the same mistake one level down.

A shard file is per school, but a school is collected by MANY independent
department sources — UC Berkeley has 54 ``ucb_*_faculty`` collectors. The
release contract mapped every one of them onto the single ``ucb`` unit, so a
zero-emitting department set ``by_unit["ucb"].ready = False`` and the whole
school went unpublished. ``ucb_ling_faculty`` did exactly that: its department
moved host and template, the parser silently matched nothing, and 3,106 UC
Berkeley records froze at 2026-07-21 for 44 days while runs on 08-18 and 08-25
collected healthy data for the other 53 departments and threw it away.

The invariant this module exists to hold:

    one department failing degrades that department
    one department failing does NOT veto its school

Three questions had no answer anywhere in the pipeline, and each is answered
here:

1. **Is this zero real?** ``fetch_soup`` returns None on a 403 bot wall and
   ``_scrape_directory`` degrades to ``[]``, so "the department is behind a
   WAF" and "the department has no faculty" produced byte-identical summaries:
   ``{"fetched": 0, "status": "ok"}``. :func:`classify` separates them using
   the one piece of evidence that cannot be faked by pipeline execution — the
   records the corpus already holds for that source.

2. **When did this source last actually work?** Only per-record
   ``last_seen_at`` and one corpus-wide timestamp existed. A school publishing
   today said nothing about which of its departments contributed, so a
   permanently broken department was invisible behind its fresh siblings.
   :func:`update_ledger` keeps ``last_attempt_at``, ``last_success_at`` and
   ``last_publish_at`` strictly separate, and NEVER advances
   ``last_success_at`` for an attempt that did not succeed.

3. **Is this school stale, or just one of its departments?**
   :func:`school_rows` summarizes shard health instead of collapsing it to a
   boolean, so partial degradation is representable and ``fully_stale`` means
   what it says: no eligible source in the school has fresh trusted data.

The ledger is data/processed/source_health.json, committed with the shards it
describes so it survives a clean deploy exactly as collector_status.json does.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ..evidence import source_page_seen_at

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
LEDGER_FILE = PROJECT_ROOT / "data" / "processed" / "source_health.json"

LEDGER_NAME = "source_health.json"


def ledger_path_for(processed_dir: Path) -> Path:
    """The ledger belonging to a given data/processed directory.

    Every writer derives its path from the processed directory it is already
    working in, rather than from the module-level default. Without this a
    test that points refresh_all or shard_corpus at a tmp directory still
    wrote the REAL committed ledger - which is not a hypothetical: it
    happened, and rewrote 58 UC Berkeley source rows with fixture values
    before this existed.
    """
    return Path(processed_dir) / LEDGER_NAME

SCHEMA_VERSION = 1

# --- zero-output vocabulary -------------------------------------------------
# The four outcomes a source run can have. "ok" was all three of the last
# three, which is precisely why a broken collector could look healthy.
SUCCESS_NONZERO = "success_nonzero"
VALID_ZERO = "valid_zero"
SUSPICIOUS_ZERO = "suspicious_zero"
FAILED = "failed"

#: Outcomes that mean this run produced trustworthy output for the source.
HEALTHY_OUTCOMES = frozenset({SUCCESS_NONZERO, VALID_ZERO})
#: Outcomes that must never advance ``last_success_at``.
DEGRADED_OUTCOMES = frozenset({SUSPICIOUS_ZERO, FAILED})

# --- how stale is "stale" --------------------------------------------------
# Each shard is scraped once a week (scripts/refresh_rotation.py owns the
# day->schools table), so a healthy source's last success is 0-9 days old —
# the whole committed corpus sits in that band apart from the four frozen
# shards this work fixes. The boundaries are therefore counted in MISSED
# WEEKLY SLOTS, not in the corpus-wide 72/96 HOURS that
# backend/lib/corpus_freshness.py uses: applying an hours-scale bound per
# shard would mark every correctly-refreshed school stale six days out of
# seven.
#
#   warn  > 10 days — missed its weekly slot once
#   stale > 17 days — missed two, and past deactivate_stale_faculty's
#                     14-day GRACE_DAYS, so its records are now being
#                     retired for absence. That is real product impact,
#                     which is the honest place to draw "stale".
_DEFAULT_WARN_DAYS = 10.0
_DEFAULT_STALE_DAYS = 17.0


def _days_from_env(var: str, default: float) -> float:
    """A positive float from ``var``, or ``default`` when unset/unusable.

    Never returns 0 or a negative: a typo must not silently mark every source
    stale, nor (with a negative stale bound) mark none of them stale.
    """
    raw = os.environ.get(var)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = 0.0
    if value <= 0:
        logger.warning("Ignoring invalid %s=%r; using %g days", var, raw, default)
        return default
    return value


def staleness_thresholds() -> tuple[float, float]:
    """``(warn_days, stale_days)``, re-read from the environment per call.

    ``warn`` is clamped to ``stale`` because the reverse ordering is
    incoherent: a source past the stale bound but short of a larger warn
    bound would be reported fresh by the same call that considers it stale.
    """
    warn = _days_from_env("OFE_SOURCE_WARN_DAYS", _DEFAULT_WARN_DAYS)
    stale = _days_from_env("OFE_SOURCE_STALE_DAYS", _DEFAULT_STALE_DAYS)
    return min(warn, stale), stale


def classify(
    *,
    emitted: object,
    baseline: int,
    errored: bool = False,
    allow_confirmed_empty: bool = False,
) -> str:
    """Which of the four outcomes this source run had.

    ``baseline`` is how many ACTIVE records the corpus already holds for the
    source. It is the evidence that separates a legitimate empty from a
    broken collector, and it cannot be manufactured by running the pipeline:
    a source that has produced records before has to keep producing them or
    explain itself.

    ``allow_confirmed_empty`` is the explicit declaration that emitting
    nothing is expected behaviour for this source (a seasonal project
    listing outside its application window). It is never inferred — an
    undeclared source that has held records and now emits none is
    ``suspicious_zero``, which is the whole point.

    An unusable ``emitted`` (None, bool, negative, non-int) is ``FAILED``:
    a source that cannot say how much it produced has not demonstrated it
    produced anything.
    """
    if errored:
        return FAILED
    if isinstance(emitted, bool) or not isinstance(emitted, int) or emitted < 0:
        return FAILED
    if emitted > 0:
        return SUCCESS_NONZERO
    if allow_confirmed_empty:
        return VALID_ZERO
    if baseline > 0:
        # Historically populated and suddenly empty: suspicious until a human
        # or a later successful run says otherwise. Never resolved by
        # redefinition.
        return SUSPICIOUS_ZERO
    # Never produced a record and does not claim empty is expected. Not
    # "fine" — a registered mandatory producer that has never produced is
    # degraded (ucd_faculty, walled off by Cloudflare, is the live example).
    return SUSPICIOUS_ZERO



def collection_evidence_issues(info: dict) -> tuple[list[str], list[str]]:
    """Return incomplete observations and malformed evidence separately.

    Optional receipts keep legacy collectors compatible. Once a receipt family
    is present, its counts must reconcile. A supported empty page is a success;
    no attempted condition capture does not claim a condition check.
    """
    incomplete: list[str] = []
    invalid: list[str] = []
    def integer(value: object) -> bool:
        return type(value) is int and value >= 0

    for prefix in ("list_pages", "detail_pages"):
        keys = [prefix + suffix for suffix in ("_attempted", "_loaded", "_failed")]
        if not any(key in info for key in keys):
            continue
        values = [info.get(key) for key in keys]
        if not all(integer(value) for value in values) or values[0] != values[1] + values[2]:
            invalid.append(prefix + "_counts_invalid")
            continue
        if values[2]:
            incomplete.append(prefix + "_failed")
        if prefix == "list_pages":
            complete = info.get("list_complete")
            if type(complete) is not bool or (complete and (values[1] == 0 or values[2] != 0)):
                invalid.append("list_completeness_invalid")
            elif not complete:
                incomplete.append("list_incomplete")
    if "condition_capture_counts" in info or "condition_capture_complete" in info:
        counts = info.get("condition_capture_counts")
        names = {"captured", "empty", "unsupported", "failed"}
        if not isinstance(counts, dict) or set(counts) != names or not all(integer(v) for v in counts.values()):
            invalid.append("condition_capture_counts_invalid")
        else:
            total = sum(counts.values())
            expected = total > 0 and counts["unsupported"] == counts["failed"] == 0
            if type(info.get("condition_capture_complete")) is not bool or info["condition_capture_complete"] != expected:
                invalid.append("condition_capture_completeness_invalid")
            if "detail_pages_attempted" in info and total != info["detail_pages_attempted"]:
                invalid.append("condition_capture_attempts_mismatch")
            for outcome in ("unsupported", "failed"):
                if counts[outcome]:
                    incomplete.append("condition_capture_" + outcome)
    for attempted_key, loaded_key in (("live_pages_attempted", "live_pages_loaded"),
                                      ("crawl_sources_expected", "crawl_sources_loaded")):
        if attempted_key not in info and loaded_key not in info:
            continue
        attempted, loaded = info.get(attempted_key), info.get(loaded_key)
        if not integer(attempted) or not integer(loaded) or loaded > attempted:
            invalid.append(attempted_key + "_invalid")
        elif loaded < attempted:
            incomplete.append(loaded_key + "_incomplete")
    for key in ("seed_pages_failed", "normalization_failed"):
        if key in info:
            if not integer(info[key]):
                invalid.append(key + "_invalid")
            elif info[key]:
                incomplete.append(key)
    for key in ("crawl_errors", "degraded_page_errors", "list_errors", "detail_errors"):
        if key in info:
            if not isinstance(info[key], list):
                invalid.append(key + "_invalid")
            elif info[key]:
                incomplete.append(key)
    return incomplete, invalid

def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _parse(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def empty_ledger() -> dict:
    return {"schema_version": SCHEMA_VERSION, "sources": {}, "shards": {}}


def load_ledger(path: Path | None = None) -> dict:
    """Read the ledger, or an empty one when absent/unreadable/foreign.

    A ledger written by a future schema is NOT merged into: guessing at its
    shape could overwrite a real ``last_success_at`` with a fabricated one,
    and the whole point of this file is that those timestamps are earned.
    """
    target = path if path is not None else LEDGER_FILE
    try:
        with target.open(encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return empty_ledger()
    if not isinstance(payload, dict):
        return empty_ledger()
    if payload.get("schema_version") != SCHEMA_VERSION:
        logger.warning(
            "source_health: ignoring ledger with schema_version=%r (expected %d)",
            payload.get("schema_version"), SCHEMA_VERSION,
        )
        return empty_ledger()
    sources = payload.get("sources")
    shards = payload.get("shards")
    return {
        "schema_version": SCHEMA_VERSION,
        "sources": sources if isinstance(sources, dict) else {},
        "shards": shards if isinstance(shards, dict) else {},
    }


def save_ledger(ledger: dict, path: Path | None = None) -> None:
    from .atomic_json import atomic_write_json

    target = path if path is not None else LEDGER_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(target, ledger, sort_keys=True, indent=2)


def _last_nonzero_at(row: dict) -> str | None:
    """When the source last emitted records in a healthy run; None if unknown.

    A row recorded before the field existed lacks it. If that row's latest
    outcome was a nonzero success, its ``last_success_at`` was stamped by that
    same run, so it is the answer; any other such row cannot know.
    """
    if "last_nonzero_at" in row:
        return row["last_nonzero_at"]
    return row.get("last_success_at") if row.get("status") == SUCCESS_NONZERO else None


def record_attempt(
    ledger: dict,
    *,
    source: str,
    school: str | None,
    outcome: str,
    emitted: int | None,
    baseline: int,
    now: datetime,
    failure_reason: str | None = None,
) -> dict:
    """Fold one source run into the ledger (in place) and return its row.

    The timestamp discipline this function exists to enforce:

    * ``last_attempt_at`` — always advances. The run happened.
    * ``last_success_at`` — advances ONLY for a healthy outcome. This is the
      field every staleness answer is computed from, so an attempt that
      failed must not refresh it. Doing so is how a permanently broken
      source hides: it is attempted weekly forever.
    * ``last_nonzero_at`` — advances only for a healthy run that emitted
      records. A declared-empty success moves ``last_success_at`` and leaves
      this alone, so a source that keeps succeeding with nothing stays
      visible.
    * ``last_good_count`` — the last count actually achieved, kept across
      failures so a suspicious zero can be reported against what it lost.

    ``consecutive_failures`` counts degraded runs since the last healthy one,
    so repeated failure stays visible instead of looking like one bad day.
    """
    row = ledger.setdefault("sources", {}).setdefault(source, {})
    row["last_nonzero_at"] = _last_nonzero_at(row)
    row["school"] = school
    row["last_attempt_at"] = _iso(now)
    # Counted against the attempt before this one (record_faculty_sightings).
    row.pop("faculty_sightings", None)
    row["status"] = outcome
    row["current_count"] = emitted if isinstance(emitted, int) and not isinstance(
        emitted, bool
    ) else None
    row["baseline_count"] = baseline

    if outcome in HEALTHY_OUTCOMES:
        row["last_success_at"] = _iso(now)
        row["consecutive_failures"] = 0
        row["failure_reason"] = None
        if isinstance(emitted, int) and not isinstance(emitted, bool):
            row["last_good_count"] = emitted
            if emitted > 0:
                row["last_nonzero_at"] = _iso(now)
    else:
        row["consecutive_failures"] = int(row.get("consecutive_failures") or 0) + 1
        row["failure_reason"] = failure_reason
        # last_success_at / last_good_count are deliberately untouched.
        if row.get("last_good_count") is None and baseline > 0:
            # First recorded failure for a source the corpus already holds
            # records for: seed the last-known-good from those records so the
            # regression is reportable even without a prior healthy run in
            # the ledger.
            row["last_good_count"] = baseline
    return row


def record_publish(
    ledger: dict, *, shards: dict[str, int], now: datetime,
) -> None:
    """Stamp ``last_publish_at`` for the shard files a run actually wrote.

    Publishing is per SHARD; succeeding is per SOURCE. Conflating them is the
    stale-source masking bug: "UCB published today" must not become "every UCB
    department succeeded today". This function therefore writes only into the
    ``shards`` section and never touches a source row.
    """
    section = ledger.setdefault("shards", {})
    for shard, count in shards.items():
        row = section.setdefault(shard, {})
        row["last_publish_at"] = _iso(now)
        if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
            row["last_publish_record_count"] = count


def _age_days(value: object, now: datetime) -> float | None:
    parsed = _parse(value)
    if parsed is None:
        return None
    return (now - parsed).total_seconds() / 86400.0


def freshness_of(row: dict, now: datetime) -> str:
    """``fresh`` / ``warn`` / ``stale`` / ``unknown`` for one source row.

    ``unknown`` (no parseable ``last_success_at``) is NEVER reported as
    fresh — a source that cannot prove it ever succeeded is not fresh, and
    counting it as such is how a zero denominator turns a gate vacuously
    green.
    """
    warn_days, stale_days = staleness_thresholds()
    age = _age_days(row.get("last_success_at"), now)
    if age is None:
        return "unknown"
    if age > stale_days:
        return "stale"
    if age > warn_days:
        return "warn"
    return "fresh"


def monitored_source_names() -> frozenset[str] | None:
    """The sources a weekly clock may judge, or None when unknowable.

    Delegated to refresh_contract.monitored_sources() so the monitoring
    definition of "required producer" is the SAME one publication uses. The
    import is local because refresh_contract is a heavier module that pulls
    every school config; source_health is imported by low-level callers that
    must not pay for it.

    ``None`` means the answer is unavailable, and callers then treat every
    row as eligible: under-reporting staleness would be the more dangerous
    failure.
    """
    try:
        from .refresh_contract import monitored_sources
    except Exception as exc:  # noqa: BLE001
        logger.warning("source_health: monitored source set unavailable: %s", exc)
        return None
    return monitored_sources()


def faculty_source_names() -> frozenset[str]:
    """The faculty collectors, from the one list refresh_all and retirement share."""
    from src.normalizers.deactivate_stale_faculty import FACULTY_SOURCES

    return FACULTY_SOURCES


def _delivers_faculty(row: dict) -> bool:
    """A faculty source not yet stale whose latest run did not come back empty.

    A zero-row attempt keeps the source's last success, so for up to the
    stale bound it still reads fresh while its school's roster has stopped
    being observed. Only a counted zero says that. An attempt with no count
    was deferred by the run clock before it started, or raised before it
    counted anything; it says nothing about the roster, so the last success
    alone decides, as it does for the records that success last saw.
    """
    return (row["freshness"] in {"fresh", "warn"}
            and _count(row["current_record_count"]) != 0)



def source_rows(
    ledger: dict,
    now: datetime | None = None,
    eligible: frozenset[str] | set[str] | None = None,
) -> list[dict]:
    """Per-source monitoring rows, sorted by school then source.

    One row per department/source shard, carrying exactly what an operator
    needs to act without re-reading the corpus: what it holds now, what it
    last held, when it last worked, and why it stopped.
    """
    now = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    shards = ledger.get("shards") or {}
    eligible = monitored_source_names() if eligible is None else eligible
    rows: list[dict] = []
    for source, row in (ledger.get("sources") or {}).items():
        if not isinstance(row, dict):
            continue
        school = row.get("school")
        shard_row = shards.get(school) if isinstance(school, str) else None
        shard_row = shard_row if isinstance(shard_row, dict) else {}
        rows.append({
            "school": school,
            "source": source,
            "last_attempt_at": row.get("last_attempt_at"),
            "last_success_at": row.get("last_success_at"),
            "last_nonzero_at": _last_nonzero_at(row),
            "last_publish_at": shard_row.get("last_publish_at"),
            "current_record_count": row.get("current_count"),
            "last_good_record_count": row.get("last_good_count"),
            "baseline_record_count": row.get("baseline_count"),
            "freshness_age_days": _round(_age_days(row.get("last_success_at"), now)),
            "freshness": freshness_of(row, now),
            "status": row.get("status"),
            "failure_reason": row.get("failure_reason"),
            "consecutive_failures": int(row.get("consecutive_failures") or 0),
            # Whether a weekly clock may judge this source at all. False for
            # data the corpus carries but no scheduled run reproduces, such as
            # the ``manual`` seeds. Shown, never counted as stale.
            "eligible": eligible is None or source in eligible,
        })
    rows.sort(key=lambda r: (r["school"] or "", r["source"]))
    return rows


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 2)


def _count(value: object) -> int | None:
    """A usable record count, or None for a missing or malformed one."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _faculty_unit_checks(source: str, info: dict) -> tuple[set[str], set[str]]:
    """Resolved department keys and those still carrying unread active rows."""
    units = info.get("stale_unit_ledger")
    if not isinstance(units, dict):
        return set(), set()
    resolved: set[str] = set()
    unchecked: set[str] = set()
    if source == "uiuc_faculty":
        # UIUC reports counts by department name and, separately, the
        # pre-merge active baseline for each empty static directory.
        resolved = {unit for unit, n in units.items() if (_count(n) or 0) > 0}
        baselines = info.get("empty_department_baselines")
        empty = info.get("empty_departments")
        if isinstance(baselines, dict) and isinstance(empty, list):
            for unit in empty:
                if not isinstance(unit, str):
                    continue
                baseline = _count(baselines.get(unit))
                if baseline == 0:
                    resolved.add(unit)
                elif baseline:
                    unchecked.add(unit)
        return resolved, unchecked

    for unit, entry in units.items():
        if not isinstance(entry, dict) or entry.get("unit_id") != unit:
            continue
        if entry.get("source") != source:
            continue
        baseline = _count(entry.get("baseline_active_count"))
        fetch = entry.get("fetch_status")
        parsed = entry.get("parse_status")
        validation = entry.get("validation_status")
        missed = entry.get("missed_present_identities")
        # The finalizer intersects identities on the page with stored active
        # identities and removes those actually parsed. A positive sibling
        # count cannot vouch for a person demonstrably missed in this unit.
        if baseline and isinstance(missed, list) and any(isinstance(key, str) and key for key in missed):
            unchecked.add(unit)
            continue
        if fetch != "ok" or validation != "ok" or parsed not in ("ok", "zero_rows"):
            # Older summaries may omit fields. Only a reported unsuccessful
            # stage establishes a new gap. Missing evidence cannot clear one.
            if baseline and any(
                isinstance(value, str) and value and value not in healthy
                for value, healthy in ((fetch, ("ok",)), (validation, ("ok",)), (parsed, ("ok", "zero_rows")))
            ):
                unchecked.add(unit)
            continue
        all_matched = (baseline is not None
                       and _count(entry.get("baseline_identity_count")) == baseline
                       and _count(entry.get("matched_identity_count")) == baseline)
        # Successfully parsing some cards cannot settle the missing people if
        # other cards/pages were unread, or the source itself omits faculty.
        coverage = entry.get("coverage")
        loss_counters = ("unparsed_rows", "ambiguous_rows", "identity_match_failures",
                         "parser_errors", "partial_render_rows")
        read_loss = entry.get("roster_is_partial") is True or (
            isinstance(coverage, dict)
            and any((_count(coverage.get(key)) or 0) > 0 for key in loss_counters)
        )
        if read_loss and baseline != 0 and not all_matched:
            if baseline is not None:
                unchecked.add(unit)
            continue
        identities_checked = missed == [] or entry.get("completeness_status") == "complete"
        if "live_roster_count" in entry or "retained_only_count" in entry:
            live_count = _count(entry.get("live_roster_count"))
            retained_count = _count(entry.get("retained_only_count"))
            if live_count is None or retained_count is None:
                continue
            if retained_count or (baseline and live_count == 0):
                unchecked.add(unit)
            elif baseline == 0 or (live_count and (identities_checked or all_matched)):
                resolved.add(unit)
            continue
        count = _count(entry.get("observed_count"))
        # A person read in this unit can be emitted by a sibling after
        # cross-department deduplication. The collector keeps their id here.
        ids = entry.get("observed_entity_ids")
        parsed_rows = _count(coverage.get("parsed_faculty_rows")) if isinstance(coverage, dict) else None
        has_people = (count or 0) > 0 or (isinstance(ids, list) and bool(ids))
        # Configured faculty seeds can also emit records and ids when the
        # directory was unread. Only a positive roster read resolves a gap.
        if baseline == 0 or (has_people and parsed_rows and identities_checked):
            resolved.add(unit)
        elif parsed == "zero_rows" and count == 0 and not has_people and baseline:
            unchecked.add(unit)
    return resolved, unchecked


def _unchecked_unit_keys(row: dict) -> set[str]:
    units = row.get("unchecked_faculty_units")
    if not isinstance(units, list):
        return set()
    return {unit for unit in units if isinstance(unit, str) and unit}


def record_faculty_unit_checks(ledger: dict, sources: dict, attempted_at: datetime) -> int:
    """Fold a finalized refresh summary into the matching source attempts.

    A different shard, an older report, or a missing unit cannot clear a
    known gap. A successful department read or a confirmed zero active
    baseline can.
    """
    changed = 0
    for source in faculty_source_names().intersection(sources):
        row = ledger["sources"].get(source)
        info = sources[source]
        if not isinstance(row, dict) or not isinstance(info, dict):
            continue
        if (_parse(row.get("last_attempt_at")) != attempted_at
                or row.get("status") != SUCCESS_NONZERO or info.get("status") != "ok"):
            continue
        resolved, unchecked = _faculty_unit_checks(source, info)
        previous = _unchecked_unit_keys(row)
        remaining = (previous - resolved) | unchecked
        if remaining != previous:
            if remaining:
                row["unchecked_faculty_units"] = sorted(remaining)
            else:
                row.pop("unchecked_faculty_units", None)
            changed += 1
    return changed


def record_faculty_sightings(ledger: dict, opps: list[dict], attempted_at: datetime) -> int:
    """Count each attempted faculty source's active rows and those re-observed.

    A row is re-observed when a source sighting dates it on one of the 14 UTC
    days that end with the day of the attempt (the retirement grace window):
    on a weekly schedule, by that run or the one before it. A row with no
    sighting is not. The sighting is a read of the source's own page: a row
    another list dated since (a course catalogue naming the person) counts by
    the page sighting it carried before. Whole days, because the window's far
    edge is the run two weeks earlier: measured from this attempt's own time
    of day, that run's rows would count on a week this run started earlier
    than it did and not on a week it started later, and runs start hours apart.

    The counts describe the rows the run publishes, so ``opps`` is the corpus
    after its retirement passes. Only sources attempted at ``attempted_at``
    are counted, and :func:`record_attempt` drops the counts at the next one.
    """
    from src.normalizers.deactivate_stale_faculty import GRACE_DAYS

    first_day = attempted_at.astimezone(UTC).date() - timedelta(days=GRACE_DAYS - 1)
    counts = {
        source: {"active": 0, "reobserved": 0}
        for source in faculty_source_names()
        if isinstance(row := ledger["sources"].get(source), dict)
        and _parse(row.get("last_attempt_at")) == attempted_at
    }
    for opp in opps:
        count = counts.get(opp.get("source"))
        if count is None or (opp.get("metadata") or {}).get("is_active") is False:
            continue
        count["active"] += 1
        seen = _parse(source_page_seen_at(opp))
        if seen is not None and seen.astimezone(UTC).date() >= first_day:
            count["reobserved"] += 1
    for source, count in counts.items():
        ledger["sources"][source]["faculty_sightings"] = count
    return len(counts)


def _faculty_sightings(row: object) -> tuple[int, int] | None:
    """``(active, reobserved)`` as recorded for a source's latest attempt."""
    stored = row.get("faculty_sightings") if isinstance(row, dict) else None
    if not isinstance(stored, dict):
        return None
    active, reobserved = _count(stored.get("active")), _count(stored.get("reobserved"))
    if active is None or reobserved is None or reobserved > active:
        return None
    return active, reobserved


# --- faculty units a run read nobody for ------------------------------------
# Why a unit read nobody, as its ledger entry for the run states it.
UNIT_FETCH_FAILED = "fetch_failed"
UNIT_NO_CARDS = "no_cards"
UNIT_NONE_KEPT = "none_kept"
UNIT_NOT_ATTEMPTED = "not_attempted"
UNIT_NO_ROWS = "no_rows"
#: The run read no list this unit could be on, which is no answer.
UNIT_NOT_IN_RUN = "not_in_run"

#: A unit is reported once this many consecutive runs of its source read nobody.
UNREAD_UNIT_MIN_RUNS = 2


def _unit_reads(source: str, info: dict) -> tuple[dict, tuple | None] | None:
    """What one source report says each of its units read.

    ``(units, other)``: a unit maps to None when the run read people for it
    and to ``(reason, detail)`` when it read nobody; ``other`` is the same
    answer for a unit the report does not name. None when the report says
    nothing of units: a source that failed, was deferred or was cut short by
    the run clock carries no unit ledger, and such a run counts for no one.
    """
    if info.get("status") not in ("ok", SUSPICIOUS_ZERO):
        return None
    ledger = info.get("stale_unit_ledger")
    if not isinstance(ledger, dict):
        # One department per source (the ucb_* collectors): its own count.
        fetched = _count(info.get("fetched"))
        return None if fetched is None else ({}, None if fetched else (UNIT_NO_ROWS, None))
    if source == "uiuc_faculty":
        # Counts by department name; an empty department is only named, and
        # one whose directory answered 403 is named as that. Only the declared
        # departments are: one of another list (Labor, Media, Law) is missing
        # from the counts of a deep run that read nobody for it.
        named = info.get("refused_units")
        units: dict = {unit: (UNIT_FETCH_FAILED, reason)
                       for unit, reason in (named if isinstance(named, dict) else {}).items()}
        units.update({unit: None for unit, n in ledger.items() if (_count(n) or 0) > 0})
        empty = info.get("empty_departments")
        refused = info.get("empty_departments_refused")
        refused = refused if isinstance(refused, list) else ()
        units.update({unit: (UNIT_FETCH_FAILED, "http_403") if unit in refused else (UNIT_NO_ROWS, None)
                      for unit in (empty if isinstance(empty, list) else ()) if isinstance(unit, str)})
        return units, (UNIT_NO_ROWS if info.get("enriched") is True else UNIT_NOT_IN_RUN, None)
    units = {}
    for unit, entry in ledger.items():
        if not isinstance(entry, dict):
            continue
        fetch, reason = entry.get("fetch_status"), entry.get("failure_reason")
        coverage = entry.get("coverage")
        coverage = coverage if isinstance(coverage, dict) else {}
        if "live_roster_count" in entry:
            read = (_count(entry["live_roster_count"]) or 0) > 0
        else:
            # A summary from before the live count: rows emitted may be config
            # seeds or people read, so only a unit that parsed no card and
            # emitted nothing is known to have read nobody.
            read = ((_count(entry.get("observed_count")) or 0) > 0 or bool(entry.get("observed_entity_ids"))
                    or (_count(coverage.get("parsed_faculty_rows")) or 0) > 0)
        if read:
            units[unit] = None
        elif fetch == "deferred":
            units[unit] = (UNIT_NOT_ATTEMPTED, reason)
        elif fetch != "ok":
            units[unit] = (UNIT_FETCH_FAILED, reason)
        elif (_count(coverage.get("raw_roster_rows")) or 0) > 0:
            units[unit] = (UNIT_NONE_KEPT, None)
        elif "live_roster_count" in entry:
            units[unit] = (UNIT_NO_CARDS, None)
        else:
            # That summary said "ok" of a refused fetch too.
            units[unit] = (UNIT_NO_ROWS, None)
    return units, (UNIT_NOT_ATTEMPTED, None)


def record_faculty_unit_reads(ledger: dict, sources: dict, opps: list[dict], attempted_at: datetime) -> int:
    """Carry, per faculty source, the units that hold active rows and read nobody.

    ``faculty_unit_reads`` on a source row is ``active_rows`` (the source's
    active rows in ``opps``), ``counted_at`` (the run that last counted),
    ``runs`` (how many runs counted since the row last had no counts),
    ``unread`` and ``file_rosters``. An ``unread`` unit has its active rows,
    the ledger's reason for this run (:func:`_unit_reads`), ``runs``: how
    many consecutive runs of the source, the first of them at ``since``, read
    nobody for it, and the newest source sighting its rows carry from before
    that count began. A sighting here is a read of the source's own page: a
    row another list dated since (a course catalogue naming the person) has
    the page sighting it carried before. A unit the run read has no entry,
    nor has one without active rows, nor one half or more of whose rows carry a sighting from the
    day of the run. Half or more of them sighted on or after the day the count
    began starts it again: someone read the unit between two runs. Fewer are
    people another unit lists too, and they neither hide a roster that reads
    nobody nor restart its count. A unit whose rows come from a committed file
    has no page to read and is kept apart, with the day of the harvest.

    Only a source whose report speaks of units changes. One outside the
    day's shard, or whose run failed or was deferred, keeps what it had. A
    second run of a source on one UTC day adds no run to a count.
    """
    from src.normalizers.deactivate_stale_faculty import _unit_id_of, _unit_of

    from .faculty_graph import file_roster_units

    reads = {}
    for source in faculty_source_names().intersection(sources):
        answer = _unit_reads(source, sources[source]) if isinstance(sources[source], dict) else None
        if answer is not None and isinstance(ledger["sources"].get(source), dict):
            reads[source] = answer
    files = file_roster_units()
    totals = dict.fromkeys(reads, 0)
    stats: dict[str, dict[str, list]] = {source: {} for source in reads}
    for opp in opps:
        source = opp.get("source")
        if source not in reads or (opp.get("metadata") or {}).get("is_active") is False:
            continue
        totals[source] += 1
        unit = _unit_of(opp) if source == "uiuc_faculty" else _unit_id_of(opp)
        if not unit:
            continue
        stat = stats[source].setdefault(unit, [0, [], None])
        stat[0] += 1
        seen = _parse(source_page_seen_at(opp))
        if seen is not None:
            stat[1].append(seen.astimezone(UTC))
        stat[2] = stat[2] or files.get(source, {}).get(str(opp.get("id")).rpartition("-")[0])

    day = attempted_at.astimezone(UTC).date()
    for source, (units, other) in reads.items():
        row = ledger["sources"][source]
        previous = row.get("faculty_unit_reads")
        counted = _parse(previous.get("counted_at")) if isinstance(previous, dict) else None
        again = counted is not None and counted.astimezone(UTC).date() == day
        runs = (_count(previous.get("runs")) or 0) if isinstance(previous, dict) else 0
        previous = previous.get("unread") if isinstance(previous, dict) else None
        previous = previous if isinstance(previous, dict) else {}
        unread: dict[str, dict] = {}
        file_rosters: dict[str, dict] = {}
        for unit, (active, sightings, harvested) in sorted(stats[source].items()):
            if harvested:
                file_rosters[unit] = {"active_rows": active, "harvested_on": harvested}
                continue
            answer = units.get(unit, other)
            if answer is None or 2 * sum(seen.date() >= day for seen in sightings) >= active:
                continue
            before = previous.get(unit)
            if answer[0] == UNIT_NOT_IN_RUN:
                if before is not None:
                    unread[unit] = before
                continue
            since = _parse(before.get("since")) if isinstance(before, dict) else None
            began = since.astimezone(UTC).date() if since is not None else day
            carried = since is not None and 2 * sum(seen.date() >= began for seen in sightings) < active
            earlier = [seen for seen in sightings if seen.date() < (began if carried else day)]
            unread[unit] = {
                "active_rows": active,
                "last_seen_at": _iso(max(earlier)) if earlier else None,
                "reason": answer[0],
                "detail": answer[1],
                "runs": (_count(before.get("runs")) or 0) + (0 if again else 1) if carried else 1,
                "since": before["since"] if carried else _iso(attempted_at),
            }
        row["faculty_unit_reads"] = {
            "active_rows": totals[source], "counted_at": _iso(attempted_at),
            "runs": max(1, runs + (0 if again else 1)), "unread": unread}
        if file_rosters:
            row["faculty_unit_reads"]["file_rosters"] = file_rosters
    return len(reads)


def unread_faculty_units(ledger: dict, now: datetime | None = None) -> dict:
    """The units :func:`record_faculty_unit_reads` carries that read nobody in
    ``UNREAD_UNIT_MIN_RUNS`` or more consecutive runs, worst first.

    Worst is active rows times ``days`` since the unit's newest sighting
    from before its count began; a unit with no such sighting has no ``days``
    and is ranked by the days since the count began. ``share`` is the listed
    rows over ``active_row_count``, every counted source's active faculty
    rows; both None until a source has been counted. ``by_reason`` keeps, per
    reason, its units, its rows and its worst unit; ``by_school`` each counted
    school's active faculty rows a refresh can re-read and how many of them
    are in a listed unit. ``not_rereadable`` are the units read from a
    committed file, which are not among the unread: their rows are in
    ``active_row_count`` and in no school's.

    A source is counted once ``UNREAD_UNIT_MIN_RUNS`` of its runs were: with
    fewer no unit of it can be listed, whatever it read, so its rows are in
    no share and no school's. ``counted_source_count`` of the ledger's
    ``faculty_source_count`` faculty sources are counted and
    ``uncounted_sources`` names the rest: a total without them is no all
    clear.
    """
    now = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    units: list[dict] = []
    not_rereadable: list[dict] = []
    by_school: dict = {}
    active = 0
    counted = False
    faculty = faculty_source_names()
    sources = with_counts = 0
    uncounted: list[str] = []
    for source, row in sorted((ledger.get("sources") or {}).items()):
        block = row.get("faculty_unit_reads") if isinstance(row, dict) else None
        sources += source in faculty
        if not isinstance(block, dict) or (_count(block.get("runs")) or 0) < UNREAD_UNIT_MIN_RUNS:
            if source in faculty:
                uncounted.append(source)
            continue
        with_counts += source in faculty
        counted = True
        active += _count(block.get("active_rows")) or 0
        where = {"school": row.get("school"), "source": source}
        school = by_school.setdefault(row.get("school"), {"active_row_count": 0, "row_count": 0})
        school["active_row_count"] += _count(block.get("active_rows")) or 0
        for unit, entry in (block.get("unread") or {}).items():
            if not isinstance(entry, dict) or (_count(entry.get("runs")) or 0) < UNREAD_UNIT_MIN_RUNS:
                continue
            seen = _parse(entry.get("last_seen_at"))
            units.append({
                **where, "unit": unit, "active_rows": _count(entry.get("active_rows")) or 0,
                "last_seen_at": entry.get("last_seen_at"),
                "days": (now.date() - seen.astimezone(UTC).date()).days if seen is not None else None,
                "runs": entry["runs"], "since": entry.get("since"),
                "reason": entry.get("reason"), "detail": entry.get("detail"),
            })
        for unit, entry in (block.get("file_rosters") or {}).items():
            if isinstance(entry, dict):
                not_rereadable.append({**where, "unit": unit,
                                       "active_rows": _count(entry.get("active_rows")) or 0,
                                       "harvested_on": entry.get("harvested_on")})
                school["active_row_count"] -= not_rereadable[-1]["active_rows"]

    def weight(unit: dict) -> int:
        days = unit["days"]
        if days is None:
            since = _parse(unit["since"])
            days = (now.date() - since.astimezone(UTC).date()).days if since is not None else 0
        return unit["active_rows"] * days

    units.sort(key=lambda u: (-weight(u), str(u["school"]), u["unit"]))
    not_rereadable.sort(key=lambda u: (-u["active_rows"], str(u["school"]), u["unit"]))
    by_reason: dict[str, dict] = {}
    for unit in units:
        reason = by_reason.setdefault(unit["reason"], {"unit_count": 0, "row_count": 0, "worst": unit})
        reason["unit_count"] += 1
        reason["row_count"] += unit["active_rows"]
        by_school[unit["school"]]["row_count"] += unit["active_rows"]
    rows = sum(unit["active_rows"] for unit in units)
    return {
        "units": units,
        "unit_count": len(units),
        "row_count": rows,
        "active_row_count": active if counted else None,
        "share": (rows / active if active else 0.0) if counted else None,
        "by_reason": by_reason,
        "by_school": by_school,
        "not_rereadable": not_rereadable,
        "counted_source_count": with_counts,
        "faculty_source_count": sources,
        "uncounted_sources": uncounted,
    }


_UNIT_REASON_TEXT = {
    UNIT_FETCH_FAILED: "fetch failed",
    UNIT_NO_CARDS: "0 cards, no fetch failure recorded",
    UNIT_NONE_KEPT: "cards read, none kept",
    UNIT_NOT_ATTEMPTED: "not attempted",
    UNIT_NO_ROWS: "0 rows, cause not recorded",
}


def unread_unit_reason(unit: dict) -> str:
    """The reason of one :func:`unread_faculty_units` unit, in words."""
    text = _UNIT_REASON_TEXT.get(unit["reason"], str(unit["reason"]))
    return f"{text} ({unit['detail']})" if unit.get("detail") else text


def unread_coverage(unread: dict) -> str:
    """How far :func:`unread_faculty_units` was counted, said only when some
    faculty source is not counted yet: a total of the rest is no all clear."""
    counted, sources = unread["counted_source_count"], unread["faculty_source_count"]
    return f", counted {counted} of {sources} faculty sources" if counted < sources else ""


def unread_total_line(unread: dict) -> str:
    """The totals of :func:`unread_faculty_units`, as the operator reads them."""
    share = (f", {unread['share']:.1%} of {unread['active_row_count']} active faculty rows"
             if unread["share"] is not None else "")
    files = sum(unit["active_rows"] for unit in unread["not_rereadable"])
    if share and files:
        # Of the active rows, none of them among the listed ones.
        share += f" ({files} of the {unread['active_row_count']} not re-readable)"
    return (f"total: {unread['unit_count']} units, {unread['row_count']} rows{share}"
            f"{unread_coverage(unread)}")


def unread_unit_line(unit: dict) -> str:
    """One :func:`unread_faculty_units` unit as the operator reads it."""
    days = "-" if unit["days"] is None else unit["days"]
    return (f"{unit['school'] + '/' + unit['unit']:<24} rows={unit['active_rows']:5} "
            f"last_seen={(unit['last_seen_at'] or '-')[:10]:10} days={days:>4} "
            f"runs={unit['runs']:3}: {unread_unit_reason(unit)}")


def school_rows(
    ledger: dict,
    now: datetime | None = None,
    eligible: frozenset[str] | set[str] | None = None,
) -> list[dict]:
    """Per-school aggregate rows: shard health, not one school-wide boolean.

    ``fully_stale`` is true only when NO eligible source in the school has
    fresh trusted data — the condition the product actually cares about. One
    stale department among fresh siblings is ``partially_degraded``, which is
    publishable under the partial-degradation policy; it is not, and must not
    be reported as, a dead school.

    The converse guard matters as much: a school is fully stale when every
    source is stale even if the shard file was rewritten today, because a
    rewrite that carried only retained records forward is not a refresh.

    The national shard is judged without the sources every scheduled day
    reads (``DAILY_NATIONAL_SOURCES``, the internship list): fresh each day,
    one would keep the shard out of ``fully_stale`` while the weekly national
    run and all it reads had stopped. Its counts still include them, and a
    shard holding no other source is judged by what it has.

    ``no_fresh_faculty`` is the same question asked of the school's faculty
    sources (:func:`faculty_source_names`) alone: true when it has at least
    one and every one is stale or emitted zero rows on its latest attempt.
    An attempt that reported no count (deferred, or raised first) is judged
    by its last success alone. A fresh campus-program or listing source
    keeps a school out of ``fully_stale`` but cannot stand in for its
    professors: Barnard and Swarthmore had 4% of their records fresh, all
    campus programs, after every faculty roster parsed zero rows for weeks.

    ``last_successful_school_activity`` is the NEWEST success over the
    school's eligible sources, so on its own it overstates freshness: one
    working source hides every dead sibling. ``oldest_success_at`` is the
    other end - the oldest ``last_success_at`` among those sources - and is
    None when any of them has never succeeded (no parseable
    ``last_success_at``); ``never_succeeded_shard_count`` says how many.

    Coverage change, over the same eligible sources:

    * ``coverage_current_count`` - sum of each source's ``current_count``,
      what its latest attempt emitted; an attempt with no usable count
      (None) adds 0.
    * ``coverage_last_good_count`` - for a source whose latest attempt was
      healthy, that attempt's own count (the same number it adds to the
      current count); otherwise its ``last_good_count``, what its last
      healthy attempt emitted, and where none is recorded its
      ``baseline_count`` (the active records the corpus held for it at its
      latest attempt), else 0.
    * ``coverage_delta`` - current minus last good. A source whose latest
      attempt was healthy adds 0 whatever its recorded counts say, so a
      negative delta is the records the school's degraded sources no longer
      confirm.

    ``faculty_active_row_count`` and ``faculty_reobserved_row_count`` sum what
    :func:`record_faculty_sightings` counted for the school's faculty
    sources. Both are None until every one of them has a count for its latest
    attempt: part of a school's rows cannot speak for the rest.

    ``unchecked_faculty_unit_count`` is how many faculty units with active
    rows still lack a read (:func:`record_faculty_unit_checks`), and
    ``public_status`` is what a public page says of the school
    (:func:`public_school_freshness`). ``state`` is ``fully_fresh`` only
    where that status is ``current``: a school qualified to students is not
    reported whole to the operator. ``fully_stale`` and ``no_fresh_faculty``,
    which the release gate reads, do not look at either.
    """
    from .refresh_contract import DAILY_NATIONAL_SOURCES, NATIONAL_SHARD

    now = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    shards = ledger.get("shards") or {}
    sources = ledger.get("sources") or {}
    faculty = faculty_source_names()
    by_school: dict[str, list[dict]] = {}
    for row in source_rows(ledger, now, eligible):
        school = row["school"]
        if not isinstance(school, str) or not school:
            continue
        if not row["eligible"]:
            # Carried, not scheduled. Judging it on the weekly clock would
            # report a healthy school permanently degraded.
            continue
        by_school.setdefault(school, []).append(row)

    out: list[dict] = []
    for school, rows in sorted(by_school.items()):
        fresh = sum(1 for r in rows if r["freshness"] == "fresh")
        warn = sum(1 for r in rows if r["freshness"] == "warn")
        stale = sum(1 for r in rows if r["freshness"] in {"stale", "unknown"})
        failed = sum(1 for r in rows if r["status"] == FAILED)
        degraded = sum(1 for r in rows if r["status"] in DEGRADED_OUTCOMES)
        ages = [
            r["freshness_age_days"]
            for r in rows
            if r["freshness"] in {"stale", "unknown"}
            and r["freshness_age_days"] is not None
        ]
        successes = [
            _parse(r["last_success_at"]) for r in rows if r["last_success_at"]
        ]
        successes = [s for s in successes if s is not None]
        never_succeeded = len(rows) - len(successes)
        faculty_rows = [r for r in rows if r["source"] in faculty]
        fresh_faculty = sum(1 for r in faculty_rows if _delivers_faculty(r))
        sightings = [_faculty_sightings(sources.get(r["source"])) for r in faculty_rows]
        counted = bool(sightings) and None not in sightings
        # A source read every day does not vouch for the weekly national run.
        judged = rows
        if school == NATIONAL_SHARD:
            judged = [r for r in rows if r["source"] not in DAILY_NATIONAL_SOURCES] or rows
        fully_stale = not any(r["freshness"] in {"fresh", "warn"} for r in judged)
        coverage_current = 0
        coverage_last_good = 0
        for r in rows:
            current = _count(r["current_record_count"]) or 0
            if r["status"] in HEALTHY_OUTCOMES:
                # What a healthy attempt emitted is its own last good count.
                good = current
            else:
                good = _count(r["last_good_record_count"])
                if good is None:
                    good = _count(r["baseline_record_count"]) or 0
            coverage_current += current
            coverage_last_good += good
        shard_row = shards.get(school)
        shard_row = shard_row if isinstance(shard_row, dict) else {}
        row = {
            "school": school,
            "fresh_shard_count": fresh,
            "warn_shard_count": warn,
            "stale_shard_count": stale,
            "failed_shard_count": failed,
            "degraded_shard_count": degraded,
            "total_shard_count": len(rows),
            "oldest_stale_age_days": max(ages) if ages else None,
            "last_successful_school_activity": (
                _iso(max(successes)) if successes else None
            ),
            "oldest_success_at": (
                _iso(min(successes)) if successes and not never_succeeded else None
            ),
            "never_succeeded_shard_count": never_succeeded,
            "coverage_current_count": coverage_current,
            "coverage_last_good_count": coverage_last_good,
            "coverage_delta": coverage_current - coverage_last_good,
            "last_publish_at": shard_row.get("last_publish_at"),
            # No fresh source anywhere in the school. Note this is computed
            # from earned per-source successes, never from the publish
            # timestamp, so republishing retained data cannot clear it.
            "fully_stale": fully_stale,
            "faculty_shard_count": len(faculty_rows),
            "fresh_faculty_shard_count": fresh_faculty,
            "no_fresh_faculty": bool(faculty_rows) and fresh_faculty == 0,
            "faculty_active_row_count": (
                sum(active for active, _ in sightings) if counted else None
            ),
            "faculty_reobserved_row_count": (
                sum(reobserved for _, reobserved in sightings) if counted else None
            ),
            "unchecked_faculty_unit_count": sum(
                len(_unchecked_unit_keys(sources[r["source"]])) for r in rows
            ),
        }
        row["public_status"] = _public_status(row)
        row["state"] = (
            "fully_stale" if fully_stale
            else "fully_fresh" if row["public_status"] == PUBLIC_CURRENT
            else "partially_degraded"
        )
        out.append(row)
    return out


def corpus_report(
    ledger: dict,
    now: datetime | None = None,
    eligible: frozenset[str] | set[str] | None = None,
) -> dict:
    """Corpus-wide freshness roll-up — the production acceptance numbers."""
    schools = school_rows(ledger, now, eligible)
    return {
        "generated_at": _iso(
            now.astimezone(UTC) if now is not None else datetime.now(UTC)
        ),
        "school_count": len(schools),
        "fully_fresh_school_count": sum(
            1 for s in schools if s["state"] == "fully_fresh"
        ),
        "partially_degraded_school_count": sum(
            1 for s in schools if s["state"] == "partially_degraded"
        ),
        "fully_stale_school_count": sum(1 for s in schools if s["fully_stale"]),
        "fully_stale_schools": sorted(
            s["school"] for s in schools if s["fully_stale"]
        ),
        "no_fresh_faculty_school_count": sum(
            1 for s in schools if s["no_fresh_faculty"]
        ),
        "no_fresh_faculty_schools": sorted(
            s["school"] for s in schools if s["no_fresh_faculty"]
        ),
        "stale_shard_count": sum(s["stale_shard_count"] for s in schools),
        "failed_shard_count": sum(s["failed_shard_count"] for s in schools),
        "degraded_shard_count": sum(s["degraded_shard_count"] for s in schools),
        "total_shard_count": sum(s["total_shard_count"] for s in schools),
        "warn_days": staleness_thresholds()[0],
        "stale_days": staleness_thresholds()[1],
    }


# --- what a public page may say about a school ------------------------------
PUBLIC_CURRENT = "current"
PUBLIC_PARTLY_UNCHECKED = "partly_unchecked"
PUBLIC_STALE = "stale"


def _public_status(row: dict, *, judge_sightings: bool = True) -> str:
    """The status of one :func:`school_rows` row, as
    :func:`public_school_freshness` defines the three."""
    active, reobserved = row["faculty_active_row_count"], row["faculty_reobserved_row_count"]
    mostly_unread = judge_sightings and active is not None and reobserved * 2 < active
    if row["fully_stale"] or row["no_fresh_faculty"] or mostly_unread:
        return PUBLIC_STALE
    if row["stale_shard_count"] or row["degraded_shard_count"] or row["unchecked_faculty_unit_count"]:
        return PUBLIC_PARTLY_UNCHECKED
    return PUBLIC_CURRENT


def public_school_freshness(
    ledger: dict,
    now: datetime,
    eligible: frozenset[str] | set[str],
    *,
    judge_sightings: bool = True,
) -> dict[str, dict]:
    """``{school: {"last_checked_at", "status"}}`` for the public pages.

    ``last_checked_at`` is the newest ``last_success_at`` among the school's
    monitored sources: the last time any of its pages was read successfully.
    It does not say every record was re-verified then, which is what
    ``status`` qualifies:

    * ``stale`` - the release gate's rule, ``fully_stale`` or
      ``no_fresh_faculty``; or the school's faculty sources re-observed under
      half of its active faculty rows in the 14 days up to their latest
      attempt (:func:`record_faculty_sightings`). A school with no such count
      yet is judged without it.
    * ``partly_unchecked`` - at least one monitored source is stale or
      degraded, or a faculty directory with active rows still lacks a read.
    * ``current`` - otherwise.

    ``judge_sightings=False`` leaves the count out: the statuses as
    ``school-freshness-v1`` defined them.

    A school with no monitored source is absent (ucd, whose collectors are
    declared unsupported), and so is the national shard, which is the open
    pool rather than a school. ``eligible`` is required: with the monitored
    set unknown, carried data would be judged on the weekly clock, and a
    public page should then say nothing instead.

    Nothing about an individual source leaves this function.
    """
    from .refresh_contract import NATIONAL_SHARD

    out: dict[str, dict] = {}
    for row in school_rows(ledger, now, eligible):
        if row["school"] == NATIONAL_SHARD:
            continue
        checked = _parse(row["last_successful_school_activity"])
        out[row["school"]] = {
            # Whole seconds: the form every browser's Date parser accepts.
            "last_checked_at": (
                checked.isoformat(timespec="seconds") if checked else None
            ),
            "status": (row["public_status"] if judge_sightings
                       else _public_status(row, judge_sightings=False)),
        }
    return out


def next_freshness_change(
    ledger: dict,
    now: datetime,
    eligible: frozenset[str] | set[str],
) -> datetime | None:
    """The first warn or stale bound of a monitored source at or after
    ``now``: the label changes just past it. None when none will without a
    new run.

    Freshness is an age, so an answer computed from this ledger stays true
    only until a source crosses the warn or stale bound. A cache keyed on the
    ledger file alone would keep calling a school current after its sources
    went stale with no run to rewrite the file, which is exactly when the
    answer matters. A bound equal to ``now`` counts: the source still has its
    old label then and a new one a moment later.
    """
    warn_days, stale_days = staleness_thresholds()
    bounds = []
    for source, row in (ledger.get("sources") or {}).items():
        if source not in eligible or not isinstance(row, dict):
            continue
        success = _parse(row.get("last_success_at"))
        if success is None:
            continue
        for days in (warn_days, stale_days):
            bound = success + timedelta(days=days)
            if bound >= now:
                bounds.append(bound)
    return min(bounds) if bounds else None


def active_baselines(opps: list[dict[str, Any]]) -> dict[str, int]:
    """Active record count per source — the baseline :func:`classify` needs.

    Counted from the corpus rather than from a stored number so it cannot
    drift away from the records it claims to describe. Inactive rows are
    excluded: a source whose records were all retired has no live output to
    lose, and counting retired rows would keep it permanently suspicious.
    """
    counts: dict[str, int] = {}
    for opp in opps:
        source = opp.get("source")
        if not isinstance(source, str) or not source:
            continue
        if (opp.get("metadata") or {}).get("is_active") is False:
            continue
        counts[source] = counts.get(source, 0) + 1
    return counts
