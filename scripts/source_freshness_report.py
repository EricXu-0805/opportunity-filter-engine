#!/usr/bin/env python3
"""Corpus freshness, per department source and per school.

``report``    print the acceptance figures (school counts by state, stale and
              failed shard counts) from data/processed/source_health.json,
              then each school's public status, unread faculty units and
              re-observed share of its faculty rows, then every faculty unit
              that read nobody in two or more consecutive runs, worst first.

``bootstrap`` seed that ledger from the committed shards for sources it has
              never recorded. The ledger only starts filling on the next
              refresh run, and each run touches one day's shard, so without
              this a corpus-wide answer would take a full rotation to exist
              and would report every unvisited school as never-successful.

``backfill-units`` replay saved collector_status.json files to recover known
              gaps inside faculty sources. Only reports from the recorded
              source attempt apply. No collection or publication takes place.

``seed-unit-reads`` rebuild, from every collector_status.json this repository
              has committed, how many consecutive runs each faculty unit has
              read nobody, so the report need not wait two runs of each
              school to list one. ``--dry-run`` prints the list and writes
              nothing. Nothing is written from a shallow clone, which holds
              only some of those files, or when fewer sources would carry
              counts than the ledger has.

The bootstrap derives ``last_success_at`` from the newest ``last_seen_at``
among a source's ACTIVE records: the timestamp a real harvest stamped on the
records it saw. That is evidence, not a guess — and it is exactly the
evidence that shows UC Berkeley's linguistics department last worked on
2026-07-21. It never overwrites a row a refresh run already wrote, and it
never invents a success for a source with no records at all.

Usage:
    python3 scripts/source_freshness_report.py report
    python3 scripts/source_freshness_report.py report --json
    python3 scripts/source_freshness_report.py bootstrap [--dry-run]
    python3 scripts/source_freshness_report.py backfill-units STATUS [STATUS ...] [--dry-run]
    python3 scripts/source_freshness_report.py seed-unit-reads [--dry-run]
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from src.collectors import source_health  # noqa: E402
from src.collectors.refresh_contract import (  # noqa: E402
    record_source_aliases,
    shard_of_source,
)
from src.evidence import source_page_seen_at  # noqa: E402

SHARDS_DIR = PROJECT_ROOT / "data" / "processed" / "shards"


def _shard_records() -> dict[str, list[dict]]:
    """{shard slug: records} straight from the committed shards."""
    out: dict[str, list[dict]] = {}
    for path in sorted(glob.glob(str(SHARDS_DIR / "*.json"))):
        slug = os.path.basename(path)[:-5]
        try:
            with open(path, encoding="utf-8") as handle:
                records = json.load(handle)
        except (OSError, ValueError) as exc:
            print(f"warning: {slug}.json unreadable ({exc})", file=sys.stderr)
            continue
        if isinstance(records, list):
            out[slug] = records
    return out


def _parse(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def observed_sources(shards: dict[str, list[dict]]) -> dict[str, dict]:
    """Per-source evidence from the corpus: active count + newest sighting.

    Keyed by source. ``school`` prefers the source registry (the authority a
    release verdict uses) and falls back to the shard the records live in, so
    a source whose registry entry carries no school is still attributed to the
    shard file it actually publishes into.
    """
    aliases = record_source_aliases()
    observed: dict[str, dict] = {}
    for slug, records in shards.items():
        for record in records:
            source = record.get("source")
            if not isinstance(source, str) or not source:
                continue
            # A campus crawl stamps its records "<slug>_research_programs" but
            # reports to the run summary as "campus_graph:<slug>". The ledger
            # is keyed by the summary name, so seed under that name or the
            # bootstrap and the refresh runs would write two disjoint rows for
            # one producer.
            source = aliases.get(source, source)
            if (record.get("metadata") or {}).get("is_active") is False:
                continue
            row = observed.setdefault(
                source,
                {"active": 0, "newest_seen": None,
                 "school": shard_of_source(source) or slug},
            )
            row["active"] += 1
            seen = _parse(source_page_seen_at(record))
            if seen is not None and (
                row["newest_seen"] is None or seen > row["newest_seen"]
            ):
                row["newest_seen"] = seen
    return observed


def bootstrap(ledger: dict, shards: dict[str, list[dict]]) -> list[str]:
    """Seed never-recorded source rows from the corpus. Returns seeded names.

    Only fills gaps: a source already in the ledger keeps whatever a refresh
    run recorded, because a run's own observation always outranks an
    inference from stored records.
    """
    existing = ledger.setdefault("sources", {})
    seeded: list[str] = []
    for source, row in sorted(observed_sources(shards).items()):
        if source in existing:
            continue
        if row["newest_seen"] is None:
            # No record carries a parseable sighting, so there is no evidence
            # of a successful harvest to record. Left absent rather than
            # stamped with now().
            continue
        existing[source] = {
            "school": row["school"],
            "last_attempt_at": row["newest_seen"].isoformat(),
            "last_success_at": row["newest_seen"].isoformat(),
            "status": source_health.SUCCESS_NONZERO,
            "current_count": row["active"],
            "last_good_count": row["active"],
            "baseline_count": row["active"],
            "consecutive_failures": 0,
            "failure_reason": None,
            "bootstrapped_from": "corpus_last_seen_at",
        }
        seeded.append(source)
    return seeded


STATUS_FILE = "data/processed/collector_status.json"


def _committed_reports():
    """Every refresh summary this repository has committed, oldest first."""
    git = ["git", "-C", str(PROJECT_ROOT)]
    log = subprocess.run([*git, "log", "--reverse", "--format=%H", "--", STATUS_FILE],
                         capture_output=True, text=True, check=True)
    for commit in log.stdout.split():
        shown = subprocess.run([*git, "show", f"{commit}:{STATUS_FILE}"], capture_output=True)
        try:
            summary = json.loads(shown.stdout) if shown.returncode == 0 else None
        except ValueError:
            continue
        if isinstance(summary, dict):
            yield summary


def seed_unit_reads(ledger: dict, reports, shards: dict[str, list[dict]]) -> int:
    """Rebuild ``faculty_unit_reads`` by replaying ``reports``, oldest first.
    Returns the source runs folded.

    Each report goes through the function a refresh calls, so a count is what
    that run would have left. The rows are today's, not that run's: a row with
    a source sighting is always given, because a sighting on or after the day
    of a run already keeps that run from counting; a row without one is given
    only to runs from the day it was first stored, so a unit of rows nobody
    ever sighted is not counted back to before it existed. A count can start
    no earlier than the first report that carries the unit's ledger.
    """
    faculty = source_health.faculty_source_names()
    rows: dict[str, list[tuple]] = {}
    for records in shards.values():
        for record in records:
            if record.get("source") in faculty:
                first = _parse((record.get("metadata") or {}).get("first_seen_at"))
                rows.setdefault(record["source"], []).append(
                    (None if source_page_seen_at(record) else first, record))
    for row in ledger["sources"].values():
        if isinstance(row, dict):
            row.pop("faculty_unit_reads", None)
    folded = 0
    latest = None
    for summary in reports:
        sources = summary.get("sources")
        health = summary.get("source_health")
        when = (_parse(health.get("generated_at")) if isinstance(health, dict) else None) \
            or _parse(summary.get("timestamp"))
        if not isinstance(sources, dict) or when is None or (latest is not None and when <= latest):
            continue
        latest = when
        then = [record for source in faculty.intersection(sources)
                for first, record in rows.get(source, ())
                if first is None or first.date() <= when.date()]
        folded += source_health.record_faculty_unit_reads(ledger, sources, then, when)
    return folded


def _print_unread_units(unread: dict) -> None:
    if unread["active_row_count"] is None:
        if unread["faculty_source_count"]:
            # No list yet, and where a held incident sends the operator.
            print()
            print("  faculty units: " + source_health.unread_total_line(unread))
        return
    print()
    print(f"  faculty units that read nobody in {source_health.UNREAD_UNIT_MIN_RUNS} or more "
          "consecutive runs of their school, by active rows x days since the last sighting from "
          "before those runs ('-' there is none; runs count from the first run that carried the "
          "unit's ledger):")
    for unit in unread["units"]:
        print("    " + source_health.unread_unit_line(unit))
    print("  " + source_health.unread_total_line(unread))
    for group in unread["by_reason"].values():
        worst = group["worst"]
        days = "-" if worst["days"] is None else worst["days"]
        print(f"    {source_health.unread_unit_reason({**worst, 'detail': None}):34} "
              f"{group['unit_count']:4} units {group['row_count']:6} rows  "
              f"worst: {worst['school']}/{worst['unit']} rows={worst['active_rows']:5} days={days:>4}")
    files = unread["not_rereadable"]
    if files:
        print(f"  not re-readable (rows from a committed file, no page read): {len(files)} units, "
              f"{sum(unit['active_rows'] for unit in files)} rows")
        for unit in files:
            print(f"    {unit['school'] + '/' + unit['unit']:<24} rows={unit['active_rows']:5} "
                  f"harvested={unit['harvested_on']}")


def _print_report(report: dict, schools: list[dict], unread: dict) -> None:
    print("corpus source freshness")
    print(f"  generated_at                     {report['generated_at']}")
    print(f"  warn / stale bounds (days)       {report['warn_days']:g} / "
          f"{report['stale_days']:g}")
    print()
    print(f"  school_count                     {report['school_count']}")
    print(f"  fully_fresh_school_count         "
          f"{report['fully_fresh_school_count']}")
    print(f"  partially_degraded_school_count  "
          f"{report['partially_degraded_school_count']}")
    print(f"  fully_stale_school_count         "
          f"{report['fully_stale_school_count']}")
    print(f"  stale_shard_count                {report['stale_shard_count']}")
    print(f"  failed_shard_count               {report['failed_shard_count']}")
    print(f"  degraded_shard_count             "
          f"{report['degraded_shard_count']}")
    print(f"  total_shard_count                {report['total_shard_count']}")
    if report["fully_stale_schools"]:
        print()
        print("  FULLY STALE: " + ", ".join(report["fully_stale_schools"]))
    if schools:
        # Every school, with the status the public endpoint serves for it: a
        # school that status qualifies is not among the fully fresh above.
        print()
        print("  schools (public status; sources; faculty units with active rows "
              "unread; faculty rows re-observed of active, '-' until counted):")
        for school in schools:
            age = school["oldest_stale_age_days"]
            active = school["faculty_active_row_count"]
            seen = school["faculty_reobserved_row_count"]
            share = f"{'-':>5}" if active is None else f"{seen:5}/{active:5}" + (
                f" {100 * seen / active:5.1f}%" if active else "")
            print(f"    {school['school']:16} public={school['public_status']:16} "
                  f"fresh={school['fresh_shard_count']:3} "
                  f"warn={school['warn_shard_count']:3} "
                  f"stale={school['stale_shard_count']:3} "
                  f"failed={school['failed_shard_count']:3} "
                  f"of {school['total_shard_count']:3}  "
                  f"unread_units={school['unchecked_faculty_unit_count']:3}  "
                  f"reobserved={share}"
                  + (f"  oldest_stale={age:.0f}d" if isinstance(age, float) else ""))
    _print_unread_units(unread)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    report_parser = sub.add_parser("report")
    report_parser.add_argument("--json", action="store_true")
    report_parser.add_argument(
        "--fail-on-fully-stale",
        action="store_true",
        help="exit 1 when any school is fully stale (production gate)",
    )

    boot_parser = sub.add_parser("bootstrap")
    boot_parser.add_argument("--dry-run", action="store_true")

    unit_parser = sub.add_parser("backfill-units")
    unit_parser.add_argument("reports", type=Path, nargs="+")
    unit_parser.add_argument("--ledger", type=Path, default=source_health.LEDGER_FILE)
    unit_parser.add_argument("--dry-run", action="store_true")
    seed_parser = sub.add_parser("seed-unit-reads")
    seed_parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "backfill-units":
        ledger = source_health.load_ledger(args.ledger)
        if not ledger["sources"]:
            parser.error(f"{args.ledger}: no recorded source attempts in a readable ledger")
        changed = 0
        for path in args.reports:
            try:
                summary = json.loads(path.read_text(encoding="utf-8"))
                generated = datetime.fromisoformat(summary["source_health"]["generated_at"])
                if generated.tzinfo is None or not isinstance(summary["sources"], dict):
                    raise ValueError("expected a timezone-aware refresh timestamp and source reports")
                changed += source_health.record_faculty_unit_checks(ledger, summary["sources"], generated)
            except (OSError, ValueError, TypeError, KeyError) as exc:
                parser.error(f"{path}: {exc}")
        if changed and not args.dry_run:
            source_health.save_ledger(ledger, args.ledger)
        print(f"{changed} source(s) with changed faculty unit evidence"
              + (" (dry run)" if args.dry_run else ""))
        return 0

    ledger = source_health.load_ledger()

    if args.command == "bootstrap":
        seeded = bootstrap(ledger, _shard_records())
        if args.dry_run:
            print(f"bootstrap --dry-run: would seed {len(seeded)} source(s)")
        else:
            source_health.save_ledger(ledger)
            print(f"bootstrap: seeded {len(seeded)} source(s) into "
                  f"{source_health.LEDGER_FILE.name}")
        return 0

    now = datetime.now(UTC)
    if args.command == "seed-unit-reads":
        shallow = subprocess.run(
            ["git", "-C", str(PROJECT_ROOT), "rev-parse", "--is-shallow-repository"],
            capture_output=True, text=True, check=True).stdout.strip() == "true"
        had = source_health.unread_faculty_units(ledger, now)["counted_source_count"]
        folded = 0 if shallow else seed_unit_reads(ledger, _committed_reports(), _shard_records())
        has = source_health.unread_faculty_units(ledger, now)["counted_source_count"]
        if shallow or has < had:
            # Either way the ledger would say less than it does, and a total
            # over fewer sources reads as rosters having been read.
            print("seed-unit-reads: nothing written: " + (
                "this is a shallow clone, and the counts are rebuilt from every committed "
                "collector_status.json" if shallow else
                f"the replay counts {has} faculty sources and the ledger it would replace has "
                f"counts for {had}"), file=sys.stderr)
            return 1
        if args.dry_run:
            print(f"seed-unit-reads --dry-run: replayed {folded} source run(s); would record:")
            _print_unread_units(source_health.unread_faculty_units(ledger, now))
        else:
            source_health.save_ledger(ledger)
            print(f"seed-unit-reads: replayed {folded} source run(s) into "
                  f"{source_health.LEDGER_FILE.name}")
        return 0

    report = source_health.corpus_report(ledger, now)
    schools = source_health.school_rows(ledger, now)
    unread = source_health.unread_faculty_units(ledger, now)
    if args.json:
        print(json.dumps({"report": report, "schools": schools, "unread_units": unread}, indent=2))
    else:
        _print_report(report, schools, unread)
    if args.fail_on_fully_stale and report["fully_stale_school_count"]:
        print(
            "::error::fully_stale_school_count is "
            f"{report['fully_stale_school_count']} "
            f"({', '.join(report['fully_stale_schools'])})",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
