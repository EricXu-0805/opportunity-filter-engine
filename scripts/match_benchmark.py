#!/usr/bin/env python3
"""M76 matching-quality benchmark: foundation CLI.

This milestone implements ONLY the offline foundation. It makes no network or API
request, generates no sample and no label, and never changes matcher behaviour.

    python scripts/match_benchmark.py profiles          # validate the 12 + 4 synthetic profiles
    python scripts/match_benchmark.py manifest --as-of 2026-10-14 [--no-shards] [--allow-env]
    python scripts/match_benchmark.py guard             # private-data safeguards (repo side)
    python scripts/match_benchmark.py dry-run           # synthetic-fixture annotation pipeline, no network
    python scripts/match_benchmark.py pilot-plan        # pilot slots, call counts, cost projection
    python scripts/match_benchmark.py templates         # write the public header-only sheet templates
    python scripts/match_benchmark.py init-private      # create the pair-id secret in $M76_PRIVATE_DIR

Offline PX1-PX3 pilot (local data and local matcher only; no network, no API, no spend):

    python scripts/match_benchmark.py pilot-preflight --as-of 2026-11-18   # checks and a dry freeze; writes nothing
    python scripts/match_benchmark.py pilot-run --as-of 2026-11-18         # freeze, rank, export Top 20, blind sheets
    python scripts/match_benchmark.py pilot-verify --run-dir <run dir>     # rebuild in memory, compare hashes

NOT implemented yet (later milestones): formal sample, validate-labels, score,
agreement, report. See docs/m76/EVALUATION_PROTOCOL.md.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from src.benchmarks.m76 import (
    pilot_px,  # noqa: E402
    sheets,  # noqa: E402
)
from src.benchmarks.m76 import profiles as profiles_mod  # noqa: E402
from src.benchmarks.m76.annotator import DryRunAnnotator, annotate_packet  # noqa: E402
from src.benchmarks.m76.clock import ClockError  # noqa: E402
from src.benchmarks.m76.fixtures import FIXTURE_FETCHED_AT, fixture_cases, fixture_responses  # noqa: E402
from src.benchmarks.m76.manifest import ManifestError, build_manifest  # noqa: E402
from src.benchmarks.m76.netguard import no_network  # noqa: E402
from src.benchmarks.m76.pairing import ensure_pair_secret  # noqa: E402
from src.benchmarks.m76.pilot import CONSTRUCTED, call_counts, pilot_cost_projection, pilot_slots  # noqa: E402
from src.benchmarks.m76.private_guard import PRIVATE_ENV, PrivateDirError, audit, resolve_private_dir  # noqa: E402
from src.benchmarks.m76.spend import PRICES, PRICES_AS_OF  # noqa: E402
from src.benchmarks.m76.validators import triage_reasons  # noqa: E402

TEMPLATE_DIR = PROJECT_ROOT / "docs" / "m76" / "templates"


def configured_private_dir() -> str | None:
    """The one read of M76_PRIVATE_DIR. It lives here, not in src/, because the variable is local
    evaluation configuration, not deployed configuration (see private_guard's docstring)."""
    return os.environ.get(PRIVATE_ENV)


def cmd_profiles(_: argparse.Namespace) -> int:
    failed = False
    for label, path, composition, thresholds in (
        ("benchmark (12)", profiles_mod.PROFILES_PATH, True, None),
        ("pilot (4)", profiles_mod.PILOT_PROFILES_PATH, False, profiles_mod.PILOT_MIN_MATCH_THRESHOLDS),
    ):
        entries = profiles_mod.load_profile_file(path)
        problems = profiles_mod.validate_entries(entries, min_match_thresholds=thresholds)
        if composition:
            problems += profiles_mod.validate_benchmark_set(entries)
        status = "OK" if not problems else "FAIL"
        print(f"{label}: {len(entries)} profiles, {status}")
        for problem in problems:
            print(f"  - {problem}")
        failed = failed or bool(problems)
    return 1 if failed else 0


def cmd_manifest(args: argparse.Namespace) -> int:
    try:
        as_of = dt.date.fromisoformat(args.as_of)
        manifest = build_manifest(as_of=as_of, shards_dir=None if args.no_shards else profiles_mod.SHARDS_DIR, allow_env=args.allow_env)
    except (ManifestError, ValueError) as exc:
        print(f"manifest refused: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(manifest, indent=2, sort_keys=True))
    return 0


def cmd_guard(_: argparse.Namespace) -> int:
    report = audit()
    for name, items in report.items():
        print(f"{name}: {'none' if not items else items}")
    try:
        path = resolve_private_dir(configured_private_dir())
        print(f"{PRIVATE_ENV}: {path} (outside the repo, user-only)")
    except PrivateDirError as exc:
        print(f"{PRIVATE_ENV}: NOT READY - {exc}")
    return 1 if any(v for k, v in report.items() if k != "skipped_evicted_files") else 0


def cmd_dry_run(_: argparse.Namespace) -> int:
    print("SYNTHETIC FIXTURES ONLY - these are not benchmark labels and never touch a real pair.\n")
    annotator = DryRunAnnotator(fixture_responses())
    mismatches = 0
    with no_network():
        for case in fixture_cases():
            record = annotate_packet(annotator, case.packet, pass_name=case.pass_name, as_of=dt.date(2026, 1, 2))
            codes = {p.code for p in record.problems}
            ok = record.state == case.expected_state and case.expected_codes <= codes and not record.official
            mismatches += not ok
            triage = triage_reasons(record.response, record.state, record.pass_name)
            print(f"{'ok  ' if ok else 'FAIL'} {case.pair_id:30s} {record.state:11s} problems={sorted(codes) or '-'} triage={triage or '-'}")
    print(f"\nfixtures: {len(fixture_cases())}, mismatches: {mismatches}, fetched_at (fixture): {FIXTURE_FETCHED_AT}")
    print("network attempts: none (checked by no_network)")
    return 1 if mismatches else 0


def cmd_pilot_plan(args: argparse.Namespace) -> int:
    print("Pilot slots (24 pairs + 2 controls). Nothing has been selected or run.\n")
    for slot in pilot_slots():
        print(f"  {slot.slot_id:14s} {slot.kind:11s} {slot.profile_id or '-':4s} repeat={'Y' if slot.repeat else '-'}  {slot.intent}")
    print(f"\ncall counts: {json.dumps(call_counts(), sort_keys=True)}")
    print(f"constructed cases needing owner curation or a fetch: "
          f"{[c[0] for c in CONSTRUCTED if c[3] in ('owner_curated', 'needs_fetch')]}")
    print(f"\nPrices as of {PRICES_AS_OF}; known models: {sorted(PRICES)}")
    projection = pilot_cost_projection(
        args.model, max_tokens=args.max_tokens, page_tokens=args.page_tokens, expected_output_tokens=args.expected_output_tokens
    )
    print(json.dumps(projection, indent=2, sort_keys=True))
    print("\nThese are ASSUMPTION-BASED estimates; measured tokens replace them after the pilot. No API call was made.")
    return 0


def cmd_templates(args: argparse.Namespace) -> int:
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    sheets.write_public_template(out / "blind_sheet_template.csv", sheets.RELEVANCE_SHEET_COLUMNS)
    sheets.write_public_template(out / "source_sheet_template.csv", sheets.SOURCE_SHEET_COLUMNS)
    print(f"wrote header-only templates to {out}")
    return 0


def cmd_init_private(_: argparse.Namespace) -> int:
    try:
        ensure_pair_secret(configured_private_dir())
    except PrivateDirError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    print("pair-id secret is present in the private directory (contents not printed)")
    return 0


PILOT_ERRORS = (pilot_px.PilotError, PrivateDirError, ManifestError, ClockError)


def _pilot_as_of(value: str) -> dt.date:
    as_of = dt.date.fromisoformat(value)
    if as_of > dt.date.today():
        raise pilot_px.PilotError(f"--as-of {as_of} is in the future")
    return as_of


def _profile_ids(value: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in value.split(",") if part.strip())


def _print_freeze(frozen: dict) -> None:
    m = frozen["manifest"]
    shards = m["inputs"]["shards"] or {}
    print(f"  as_of (frozen date):   {m['as_of']}")
    print(f"  code:                  {m['code']['git_sha']} ({m['code']['branch']}, dirty={m['code']['dirty']})")
    code = frozen["uncommitted_output_code"]
    print(f"  uncommitted M76 code:  {code['files']} files (sha256 {code['sha256'][:16]}...)")
    print(f"  matcher_version:       {m['matcher']['matcher_version']}")
    print(f"  corpus shards:         {shards.get('file_count')} files, sha256 {shards.get('sha256')}")
    print(f"  pilot profiles sha256: {m['inputs']['profiles_sha256']}")
    print(f"  OFE_* overrides:       {m['environment']['ofe_overrides'] or 'none'}; python {m['environment']['python']}")
    print(f"  release flags:         {json.dumps(m['release_scope'], sort_keys=True)}")
    print(f"  freeze sha256:         {pilot_px.digest(frozen)}")


def cmd_pilot_preflight(args: argparse.Namespace) -> int:
    """Everything pilot-run checks, plus a freeze built twice. Loads no corpus, ranks nothing, writes nothing."""
    ok = True
    private_dir = configured_private_dir()
    try:
        print(f"{PRIVATE_ENV}: {resolve_private_dir(private_dir)} (outside the repo, user-only)")
        pilot_px.read_secret(private_dir)
        print("pair-id secret: present (contents not printed)")
    except PILOT_ERRORS as exc:
        print(f"private directory: NOT READY - {exc}")
        ok = False
    try:
        as_of = _pilot_as_of(args.as_of)
        entries = pilot_px.select_profiles(_profile_ids(args.profiles), allow_unreviewed=True)
        for entry in entries:
            print(f"profile {entry['profile_id']}: valid, authored_by={entry.get('authored_by')}, "
                  f"human_review={entry.get('human_review')}")
        pending = [e["profile_id"] for e in entries if e.get("human_review") != "approved"]
        if pending and not args.allow_unreviewed_profiles:
            print(f"pilot-run would refuse: {pending} not reviewed (review them, or pass --allow-unreviewed-profiles)")
            ok = False
        first = pilot_px.freeze(as_of, entries, unreviewed_allowed=args.allow_unreviewed_profiles)
        second = pilot_px.freeze(as_of, entries, unreviewed_allowed=args.allow_unreviewed_profiles)
        print("freeze (built twice):")
        _print_freeze(first)
        same = pilot_px.digest(first) == pilot_px.digest(second)
        print(f"  reproducible:          {'yes' if same else 'NO'}")
        ok = ok and same
    except (*PILOT_ERRORS, ValueError) as exc:
        print(f"refused: {exc}")
        ok = False
    print("\nREADY for pilot-run" if ok else "\nNOT READY")
    return 0 if ok else 1


def cmd_pilot_run(args: argparse.Namespace) -> int:
    try:
        run_dir, manifest = pilot_px.run_pilot(
            _pilot_as_of(args.as_of), configured_private_dir(), profile_ids=_profile_ids(args.profiles),
            allow_unreviewed=args.allow_unreviewed_profiles,
        )
    except (*PILOT_ERRORS, ValueError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    counts = manifest["counts"]
    print(f"run directory: {run_dir}")
    print(f"rows: {counts['relevance_rows']} relevance ({counts['rows_per_profile']}), {counts['source_rows']} source")
    print(f"freeze sha256: {manifest['freeze_sha256']}\nranking sha256: {manifest['ranking_sha256']}")
    for name, meta in manifest["outputs"].items():
        print(f"  {name}: sha256 {meta['sha256'][:16]}... ({meta['bytes']} bytes)")
    print("Ranks, scores and reasons are only in key/ (sealed). Label annotation_sheet.csv before opening it.")
    return 0


def cmd_pilot_verify(args: argparse.Namespace) -> int:
    try:
        checks = pilot_px.verify_run(Path(args.run_dir), configured_private_dir())
    except (*PILOT_ERRORS, ValueError, OSError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    for name, same in checks.items():
        print(f"  {name}: {'reproduced' if same else 'DIFFERS'}")
    return 0 if all(checks.values()) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("profiles").set_defaults(func=cmd_profiles)
    m = sub.add_parser("manifest")
    m.add_argument("--as-of", required=True, help="evaluation date, YYYY-MM-DD")
    m.add_argument("--no-shards", action="store_true", help="skip the (slow) shard digest")
    m.add_argument("--allow-env", action="store_true", help="record OFE_* overrides instead of refusing")
    m.set_defaults(func=cmd_manifest)
    sub.add_parser("guard").set_defaults(func=cmd_guard)
    sub.add_parser("dry-run").set_defaults(func=cmd_dry_run)
    p = sub.add_parser("pilot-plan")
    p.add_argument("--model", default="claude-opus-5-5")
    p.add_argument("--max-tokens", type=int, default=12_000)
    p.add_argument("--page-tokens", type=int, default=8_000)
    p.add_argument("--expected-output-tokens", type=int, default=6_000)
    p.set_defaults(func=cmd_pilot_plan)
    t = sub.add_parser("templates")
    t.add_argument("--out-dir", default=str(TEMPLATE_DIR))
    t.set_defaults(func=cmd_templates)
    sub.add_parser("init-private").set_defaults(func=cmd_init_private)
    for name, func in (("pilot-preflight", cmd_pilot_preflight), ("pilot-run", cmd_pilot_run)):
        q = sub.add_parser(name)
        q.add_argument("--as-of", required=True, help="frozen evaluation date, YYYY-MM-DD")
        q.add_argument("--profiles", default=",".join(pilot_px.DEFAULT_PROFILE_IDS))
        q.add_argument("--allow-unreviewed-profiles", action="store_true",
                       help="run with profiles whose human_review is not 'approved' (recorded in the manifest)")
        q.set_defaults(func=func)
    v = sub.add_parser("pilot-verify")
    v.add_argument("--run-dir", required=True)
    v.set_defaults(func=cmd_pilot_verify)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
