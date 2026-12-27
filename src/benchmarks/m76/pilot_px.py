"""The offline PX1-PX3 pilot: a frozen local ranking, its served Top 20, and blind human sheets.

Owner decisions of 2026-11-19 (PROJECT_LOG D-043): the owner annotates first; no AI labels, API key,
spend, page fetching or production call; local repository data and the local matcher only; the
frozen evaluation date; PX1-PX3 kept apart from the 12 formal profiles and the sealed holdout.

Unlike the 24-pair annotation-process pilot (EVALUATION_PROTOCOL.md section 15, which runs no
ranker), this pilot exports matcher output on purpose: the first ``top_k`` rows of the served order,
built the way ``POST /matches`` builds them. The corpus comes from ``backend.data_loader`` (the
committed shards), the universe is ``actionable_opportunities(release_visible_opportunities(...))``,
the profile goes through the route's own ``_normalized_profile``, and the ranking is
``rank_visible_universe`` with no professor-signal map (the release keeps ``professor_signals`` off).
The route then leaves out a directory copy of a program it already lists and the second channel of
one job posting; the same helpers are applied here, so the Top 20 is the first page a student sees.
Nothing here changes ranking logic or weights.

A run writes, under ``<private dir>/pilot-px/<run id>/`` (staged, then renamed, so a failed run
leaves no partial directory, and an existing run is never overwritten):

* ``README.txt``: the annotator's instructions;
* ``blind_relevance_sheet.csv``: one row per (profile, opportunity), shuffled across profiles, with
  the M76 relevance/eligibility/actionability columns and no rank, score, bucket or reason;
* ``blind_source_sheet.csv``: one row per unique opportunity with its displayed claims;
* ``annotation_sheet.csv``: the owner's single working sheet (PROJECT_LOG D-051): the same pairs in
  the same shuffled order, with the opportunity id, source link, displayed claims and blank labels;
* ``key/ranked_top20.json``: SEALED. Served rank, bucket, score and reasons per pair id;
* ``key/served_top20_reasons.md``: SEALED. The same Top 20 per profile, readable, with match reasons;
* ``run_manifest.json``: the freeze (code, matcher version, shard digest, evaluation date, profile
  hash) and the sha256 of every output. It carries no opportunity id, rank or score.

``verify_run`` rebuilds every output in memory and compares hashes with the manifest. It never
reads the files on disk, so a filled-in sheet is never opened.
"""
from __future__ import annotations

import csv
import datetime as _dt
import hashlib
import hmac
import io
import json
import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .clock import frozen_evaluation_date
from .manifest import RUN_SETTINGS, build_manifest, canonical_json, seed_commitment, sha256_file
from .netguard import no_network
from .packets import build_claims, build_identity, build_profile_card
from .pairing import SECRET_FILE, make_pair_id
from .pilot import PILOT_PROFILE_IDS
from .private_guard import PrivateDir, PrivateDirError, private_json_text, private_path, write_private_text
from .profiles import (
    PILOT_MIN_MATCH_THRESHOLDS,
    PILOT_PROFILES_PATH,
    PROFILES_PATH,
    SHARDS_DIR,
    load_profile_file,
    validate_entries,
)
from .sheets import (
    ANNOTATION_ALLOWED_VALUES,
    ANNOTATION_SHEET_COLUMNS,
    RELEVANCE_SHEET_COLUMNS,
    SOURCE_SHEET_COLUMNS,
    annotation_row_from,
    blind_rows,
    relevance_row_from,
    source_row_from,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
DATA_DIR = REPO_ROOT / "data" / "processed"

PILOT_PX_VERSION = "m76-pilot-px-v3"
DEFAULT_PROFILE_IDS = ("PX1", "PX2", "PX3")
TOP_K = 20
RUN_ROOT = "pilot-px"
README_FILE = "README.txt"
RELEVANCE_SHEET = "blind_relevance_sheet.csv"
SOURCE_SHEET = "blind_source_sheet.csv"
ANNOTATION_SHEET = "annotation_sheet.csv"
KEY_FILE = "key/ranked_top20.json"
REASONS_FILE = "key/served_top20_reasons.md"
MANIFEST_FILE = "run_manifest.json"
OUTPUT_FILES = (README_FILE, ANNOTATION_SHEET, RELEVANCE_SHEET, SOURCE_SHEET, KEY_FILE, REASONS_FILE)

# Uncommitted paths a run tolerates: the M76 tooling. Any other change (ranker, evidence layer,
# backend, data) means the ranking would not be the ranking at the recorded SHA, so the freeze
# refuses. Of the tolerated paths, only the code that produces the outputs is digested into the
# freeze; docs, tests and .gitignore can change later without making a run look unreproducible.
TOOLING_PATHS = (".gitignore", "docs/m76/", "scripts/match_benchmark.py", "src/benchmarks/", "tests/test_m76_")
OUTPUT_CODE_PATHS = ("scripts/match_benchmark.py", "src/benchmarks/")


class PilotError(RuntimeError):
    pass


# --- profiles -----------------------------------------------------------------------------------

def select_profiles(
    profile_ids: Sequence[str] = DEFAULT_PROFILE_IDS,
    *,
    allow_unreviewed: bool = False,
    pilot_path: Path = PILOT_PROFILES_PATH,
    benchmark_path: Path = PROFILES_PATH,
    shards_dir: Path = SHARDS_DIR,
) -> list[dict[str, Any]]:
    """The pilot profile entries, refusing anything that is not a pilot profile."""
    ids = tuple(profile_ids)
    if not ids or len(set(ids)) != len(ids):
        raise PilotError(f"profile ids must be distinct and non-empty: {list(ids)}")
    not_pilot = [i for i in ids if i not in PILOT_PROFILE_IDS]
    if not_pilot:
        raise PilotError(f"only pilot profiles {list(PILOT_PROFILE_IDS)} may run here, not {not_pilot}")
    formal = load_profile_file(benchmark_path)
    clash = set(ids) & {e["profile_id"] for e in formal}
    if clash:
        raise PilotError(f"{sorted(clash)} also appear among the formal benchmark profiles")
    by_id = {e["profile_id"]: e for e in load_profile_file(pilot_path)}
    missing = [i for i in ids if i not in by_id]
    if missing:
        raise PilotError(f"{missing} are not in {pilot_path.name}")
    chosen = [by_id[i] for i in ids]
    if any(e.get("holdout") for e in chosen):
        raise PilotError("a holdout profile cannot be used in a pilot")
    formal_names = {e["request"].get("name") for e in formal}
    if any(e["request"].get("name") in formal_names for e in chosen):
        raise PilotError("a pilot profile shares a request name with a formal profile")
    problems = validate_entries(chosen, shards_dir=shards_dir, min_match_thresholds=PILOT_MIN_MATCH_THRESHOLDS)
    if problems:
        raise PilotError("pilot profiles do not validate: " + "; ".join(problems))
    pending = [e["profile_id"] for e in chosen if e.get("human_review") != "approved"]
    if pending and not allow_unreviewed:
        raise PilotError(
            f"profiles {pending} have human_review != 'approved'. Review them first (profile text is frozen "
            "before any ranked output is seen), or pass --allow-unreviewed-profiles to record that they were not"
        )
    return chosen


# --- freeze -------------------------------------------------------------------------------------

def _git(repo_root: Path, *args: str) -> bytes:
    result = subprocess.run(["git", "-C", str(repo_root), *args], capture_output=True, check=False)
    if result.returncode != 0:
        raise PilotError(f"git {' '.join(args)} failed: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def outside_tooling(paths: Sequence[str]) -> list[str]:
    return sorted(p for p in paths if not (p == ".gitignore" or p.startswith(TOOLING_PATHS[1:])))


def worktree_state(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """Uncommitted changes: which fall outside the M76 tooling, and a digest of the output-producing code."""
    raw = _git(repo_root, "status", "--porcelain=v1", "-z", "--untracked-files=all").split(b"\0")
    entries: list[tuple[str, str]] = []
    index = 0
    while index < len(raw):
        item = raw[index].decode()
        index += 1
        if not item:
            continue
        status, path = item[:2], item[3:]
        if status[0] in "RC":  # a rename or copy carries its source path as the next entry
            index += 1
        entries.append((status, path))
    lines = []
    for status, path in sorted(entries, key=lambda e: e[1]):
        if not path.startswith(OUTPUT_CODE_PATHS):
            continue
        full = repo_root / path
        digest = sha256_file(full) if full.is_file() else "absent"
        lines.append(f"{status} {path} {digest}")
    return {
        "changed_paths": len(entries),
        "outside_tooling": outside_tooling([p for _, p in entries]),
        "output_code_files": len(lines),
        "output_code_sha256": hashlib.sha256("\n".join(lines).encode()).hexdigest(),
    }


def freeze(
    as_of: _dt.date,
    entries: Sequence[Mapping[str, Any]],
    *,
    unreviewed_allowed: bool,
    top_k: int = TOP_K,
    repo_root: Path = REPO_ROOT,
    data_dir: Path = DATA_DIR,
    pilot_path: Path = PILOT_PROFILES_PATH,
    shards_dir: Path | None = SHARDS_DIR,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Everything the ranking depends on, refusing a state that the record could not reproduce."""
    if (data_dir / "opportunities.json").exists():
        raise PilotError(
            f"{data_dir / 'opportunities.json'} exists; the loader would prefer it to the shards the freeze digests. "
            "Move it aside first"
        )
    tree = worktree_state(repo_root)
    if tree["outside_tooling"]:
        raise PilotError(f"uncommitted changes outside the M76 tooling: {tree['outside_tooling']}")
    manifest = build_manifest(
        as_of=as_of, repo_root=repo_root, profiles_path=pilot_path, shards_dir=shards_dir, env=env,
        generated_at="excluded-from-hash", run_settings=pilot_run_settings(entries),
    )
    manifest.pop("generated_at")
    return {
        "pilot_version": PILOT_PX_VERSION,
        "manifest": manifest,
        "uncommitted_output_code": {"files": tree["output_code_files"], "sha256": tree["output_code_sha256"]},
        "corpus_source": "backend.data_loader <- data/processed/shards",
        "profile_ids": [e["profile_id"] for e in entries],
        "profiles_review": {e["profile_id"]: e.get("human_review") for e in entries},
        "profiles_authored_by": {e["profile_id"]: e.get("authored_by") for e in entries},
        "unreviewed_allowed": bool(unreviewed_allowed),
        "top_k": top_k,
        "responsiveness": None,
        "llm_rerank": False,
    }


def pilot_run_settings(entries: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The manifest's run settings as this pilot actually ranks: each profile's own threshold and the
    served-order entry point, not the formal defaults."""
    return {
        **RUN_SETTINGS,
        "min_match_threshold": {
            e["profile_id"]: e["request"]["preferences"]["min_match_threshold"] for e in entries
        },
        "ranking_entry_point": "src.matcher.ranker.rank_visible_universe",
        "profile_normalization": "backend.routes.matches._normalized_profile",
        "served_view": "backend.routes.matches duplicate program and job-channel rows left out",
        "universe": "actionable_opportunities(release_visible_opportunities(corpus))",
    }


def digest(payload: Any) -> str:
    return hashlib.sha256(canonical_json(payload).encode()).hexdigest()


# --- ranking ------------------------------------------------------------------------------------

def load_corpus() -> list[dict]:
    """The corpus exactly as the API loads it (canonicalised, TF-IDF fitted and registered)."""
    from backend import data_loader

    corpus = data_loader.load_opportunities()
    if not corpus:
        raise PilotError("the corpus loaded empty; refusing to rank")
    return corpus


def production_profile(entry: Mapping[str, Any]) -> dict:
    """The profile dict the /matches route hands the ranker for this request body."""
    from backend.routes.matches import _normalized_profile
    from backend.schemas import ProfileRequest

    return _normalized_profile(ProfileRequest(**entry["request"]))


def release_universe(corpus: list[dict]) -> list[dict]:
    """What a ranking scores: the route's ``_release_universe`` filters, without its cache."""
    from backend.lib.release_scope import release_visible_opportunities
    from backend.lib.target_actionability import actionable_opportunities

    return actionable_opportunities(release_visible_opportunities(corpus))


def hidden_duplicates(visible_ids: set[str], universe: Sequence[Mapping[str, Any]]) -> set[str]:
    """Visible ids the route leaves off the default page, by the route's own helpers
    (``_MatchSnapshot.duplicate_program_indices``)."""
    from backend.routes.matches import _snapshot_program_pairs, _snapshot_rbc_aliases

    rows = {r["id"]: SimpleNamespace(record=r, source=r.get("source")) for r in universe if r.get("id") in visible_ids}
    hidden = {oid for pair in _snapshot_program_pairs(rows) for oid in pair.directory_ids}
    hidden.update(_snapshot_rbc_aliases(rows))
    return hidden & visible_ids


def served_reasons(result: Any) -> dict[str, list[str]]:
    """The reason lines as the route serves them: addresses redacted, URLs sanitised."""
    from backend.routes.matches import _public_match_payload

    return _public_match_payload({
        "reasons_fit": list(result.reasons_fit), "reasons_gap": list(result.reasons_gap),
        "next_steps": list(result.next_steps),
    })


def _served_top(entries: Sequence[Mapping[str, Any]], universe: list[dict], top_k: int) -> dict[str, Any]:
    from src.matcher.ranker import rank_visible_universe

    out: dict[str, Any] = {}
    for entry in entries:
        ranked = rank_visible_universe(production_profile(entry), universe, responsiveness=None)
        hidden = hidden_duplicates({r.opportunity_id for r in ranked.visible}, universe)
        served = [r for r in ranked.visible if r.opportunity_id not in hidden]
        rows = [
            {
                "served_rank": rank, "opportunity_id": r.opportunity_id, "bucket": r.bucket,
                "final_score": r.final_score, "evidence_rank": r.evidence_rank,
                "opportunity_type": r.opportunity_type, **served_reasons(r),
            }
            for rank, r in enumerate(served[:top_k], start=1)
        ]
        out[entry["profile_id"]] = {
            "rows": rows, "visible_total": len(served), "hidden_duplicates": len(hidden),
            "buckets": dict(ranked.buckets),
        }
    return out


def compute_ranking(
    entries: Sequence[Mapping[str, Any]],
    as_of: _dt.date,
    *,
    top_k: int = TOP_K,
    corpus_loader: Callable[[], list[dict]] = load_corpus,
) -> tuple[dict[str, Any], dict[str, dict]]:
    """(ranking, records by id for the exported rows), under the frozen date with the network blocked.

    The corpus is loaded inside the same block, and the ranking is computed twice; a difference
    between the two stops the run.
    """
    with frozen_evaluation_date(as_of), no_network():
        corpus = corpus_loader()
        universe = release_universe(corpus)
        first = _served_top(entries, universe, top_k)
        second = _served_top(entries, universe, top_k)
    if digest(first) != digest(second):
        raise PilotError("two rankings of the same frozen inputs differ; refusing to export")
    wanted = {row["opportunity_id"] for p in first.values() for row in p["rows"]}
    records: dict[str, dict] = {}
    for record in corpus:  # the last record carrying an id wins, as in the route's view rows
        if record.get("id") in wanted:
            records[record["id"]] = record
    missing = wanted - set(records)
    if missing:
        raise PilotError(f"{len(missing)} ranked ids have no corpus record")
    for profile in first.values():
        profile["universe_size"] = len(universe)
    return first, records


# --- outputs ------------------------------------------------------------------------------------

def _csv_text(columns: Sequence[str], rows: Sequence[Mapping[str, str]]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(columns), extrasaction="raise", lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buffer.getvalue()


def _record_sha256(record: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(record, sort_keys=True, default=str, ensure_ascii=False).encode()).hexdigest()


def _vocabulary() -> str:
    names = ("nj_reason", "availability", "site_agreement", "eligibility", "eligibility_reasons", "opportunity_kind",
             "rel_basis", "source_status")
    return "\n".join(f"       {n}: {', '.join(v for v in ANNOTATION_ALLOWED_VALUES[n] if v)}" for n in names)


def _reasons_text(run_id: str, as_of: _dt.date, entries: Sequence[Mapping[str, Any]], ranking: Mapping[str, Any],
                  records: Mapping[str, dict]) -> str:
    """SEALED. Each profile's served Top k in page order, with the card title and the served reasons."""
    from backend.routes.matches import _match_card

    lines = [f"# Served Top 20 with match reasons - run {run_id}", "",
             "SEALED: reading this before labelling ends the blinding.",
             f"Evaluation date {as_of.isoformat()}. Local frozen ranking, not a production capture.", ""]
    for entry in entries:
        data = ranking[entry["profile_id"]]
        lines += [f"## {entry['profile_id']}", "", f"{data['visible_total']} matches on the page; first {len(data['rows'])}:", ""]
        for row in data["rows"]:
            record = records[row["opportunity_id"]]
            lines += [f"### {row['served_rank']}. {_match_card(record).get('title') or ''}", "",
                      f"- Bucket: {row['bucket']} (score {row['final_score']})",
                      f"- Opportunity ID: `{row['opportunity_id']}`",
                      f"- Source: {build_identity(record).source_url or 'none'}"]
            for label, field in (("Why it fits", "reasons_fit"), ("Gaps", "reasons_gap"), ("Next steps", "next_steps")):
                lines += [f"- {label}:", *(f"  - {text}" for text in row[field] or ["none given"])]
            lines.append("")
    return "\n".join(lines) + "\n"


def _readme(run_id: str, as_of: _dt.date, counts: Mapping[str, int]) -> str:
    return f"""M76 offline pilot (PX1-PX3) - run {run_id}
Evaluation date (frozen): {as_of.isoformat()}. Local matcher and local repository data only.

Files
  annotation_sheet.csv       {counts['relevance_rows']} rows, one per (profile, opportunity). THE SHEET TO FILL IN.
  blind_relevance_sheet.csv  The same rows in the formal M76 columns. Reference; no need to fill in twice.
  blind_source_sheet.csv     {counts['source_rows']} rows, one per unique opportunity, for a claim-by-claim check. Optional.
  key/                       SEALED. Served Top 20 with rank, bucket, score and match reasons. Opening it
                             before every row is labelled ends the blinding.
  run_manifest.json          Inputs and output hashes. Holds no ranks, scores or opportunity ids.

How to label
  1. Work on a copy (for example labels/annotation_v1.csv); leave the generated files unchanged.
  2. Rows are shuffled across profiles; row order carries no information.
  3. fit_0_3 is topical alignment only (docs/m76/EVALUATION_PROTOCOL.md section 9), never experience,
     class year or eligibility:
       3 = a stated interest at the specific topic level   2 = closely related topic or method
       1 = same broad discipline only                      0 = topic seen, no meaningful link
       NJ = the topic cannot be established; give nj_reason
     Fill opp_topic_summary for every 0-3.
  4. Use these values exactly:
{_vocabulary()}
     site_agreement compares the displayed_* columns with the official page; say what differs in
     site_discrepancy.
  5. Open opp_source_url yourself. Record page_accessed_at and source_status, and paste evidence_quote
     verbatim from that page. No page text was fetched for this pilot, so quotes cannot be machine-checked.
  6. Record time_spent_s and domain_familiarity (1-5) for every row.
"""


def build_outputs(
    entries: Sequence[Mapping[str, Any]],
    ranking: Mapping[str, Any],
    records: Mapping[str, dict],
    *,
    secret: bytes,
    run_id: str,
    as_of: _dt.date,
) -> tuple[dict[str, str], dict[str, Any]]:
    """(file name -> exact text, public counts). Deterministic for the same inputs and secret."""
    shuffle_seed = hmac.new(secret, f"m76-pilot-px-shuffle:{run_id}".encode(), hashlib.sha256).hexdigest()
    relevance, key_rows, annotation = [], [], []
    pairs_by_opportunity: dict[str, list[str]] = {}
    for entry in entries:
        profile_id = entry["profile_id"]
        card = build_profile_card(entry["request"])
        for row in ranking[profile_id]["rows"]:
            record = records[row["opportunity_id"]]
            pair_id = make_pair_id(secret, profile_id, row["opportunity_id"])
            identity = build_identity(record)
            relevance.append(relevance_row_from(pair_id, card, identity))
            annotation.append((row["opportunity_id"], annotation_row_from(relevance[-1], identity, build_claims(record))))
            key_rows.append({**row, "pair_id": pair_id, "profile_id": profile_id, "record_sha256": _record_sha256(record)})
            pairs_by_opportunity.setdefault(row["opportunity_id"], []).append(pair_id)
    source = [
        source_row_from(min(pairs), build_identity(records[oid]), build_claims(records[oid]))
        for oid, pairs in sorted(pairs_by_opportunity.items())
    ]
    counts = {
        "profiles": len(entries),
        "relevance_rows": len(relevance),
        "source_rows": len(source),
        "rows_per_profile": {e["profile_id"]: len(ranking[e["profile_id"]]["rows"]) for e in entries},
    }
    key = {
        "sealed": "Open only after every row of both sheets is labelled.",
        "run_id": run_id,
        "rows": key_rows,
        "per_profile": {
            pid: {k: v for k, v in data.items() if k != "rows"} for pid, data in sorted(ranking.items())
        },
    }
    # The id is joined after the leak scan and the shuffle, which both see the row without it.
    ids = {row["pair_id"]: oid for oid, row in annotation}
    sheet = [{**row, "opportunity_id": ids[row["pair_id"]]}
             for row in blind_rows([row for _, row in annotation], shuffle_seed=f"{shuffle_seed}:relevance")]
    texts = {
        README_FILE: _readme(run_id, as_of, counts),
        ANNOTATION_SHEET: "\ufeff" + _csv_text(ANNOTATION_SHEET_COLUMNS, sheet),  # the BOM makes Excel read UTF-8
        RELEVANCE_SHEET: _csv_text(RELEVANCE_SHEET_COLUMNS, blind_rows(relevance, shuffle_seed=f"{shuffle_seed}:relevance")),
        SOURCE_SHEET: _csv_text(SOURCE_SHEET_COLUMNS, blind_rows(source, shuffle_seed=f"{shuffle_seed}:source")),
        KEY_FILE: private_json_text(key),
        REASONS_FILE: _reasons_text(run_id, as_of, entries, ranking, records),
    }
    counts["shuffle_seed_commitment"] = seed_commitment(shuffle_seed, secret.hex())
    return texts, counts


def run_manifest(frozen: Mapping[str, Any], ranking: Mapping[str, Any], texts: Mapping[str, str],
                 counts: Mapping[str, Any], run_id: str) -> dict[str, Any]:
    as_of = frozen["manifest"]["as_of"]
    body = {
        "run_id": run_id,
        "commands": {
            "run": f"python scripts/match_benchmark.py pilot-run --as-of {as_of} --profiles {','.join(frozen['profile_ids'])}"
                   + (" --allow-unreviewed-profiles" if frozen["unreviewed_allowed"] else ""),
            "verify": f"python scripts/match_benchmark.py pilot-verify --run-dir $M76_PRIVATE_DIR/{RUN_ROOT}/{run_id}",
        },
        "freeze": dict(frozen),
        "freeze_sha256": digest(frozen),
        "ranking_sha256": digest(ranking),
        "determinism": {"in_process_rankings": 2, "identical": True},
        "counts": dict(counts),
        "outputs": {
            name: {"sha256": hashlib.sha256(text.encode()).hexdigest(), "bytes": len(text.encode())}
            for name, text in sorted(texts.items())
        },
        "baseline_name": f"Local frozen-ranking at SHA {frozen['manifest']['code']['git_sha']}",
        "not_production_equivalent_until": "production SHA, served matcher_version, release flags, OFE_* environment "
                                           "and corpus digest are verified to match (EVALUATION_PROTOCOL section 4)",
    }
    body["run_manifest_sha256"] = digest(body)
    return body


def run_id_for(frozen: Mapping[str, Any]) -> str:
    manifest = frozen["manifest"]
    return f"{manifest['as_of']}_{manifest['code']['git_sha'][:8]}_{digest(frozen)[:8]}"


# --- run and verify ------------------------------------------------------------------------------

def read_secret(private_dir: PrivateDir) -> bytes:
    """The existing pair-id secret. Never created here: init-private does that, once."""
    path = private_path(SECRET_FILE, private_dir)
    if not path.is_file():
        raise PilotError("no pair-id secret; run `match_benchmark.py init-private` first")
    data = path.read_bytes()
    if len(data) < 16:
        raise PilotError("the pair-id secret is too short")
    return data


def run_pilot(
    as_of: _dt.date,
    private_dir: PrivateDir,
    *,
    profile_ids: Sequence[str] = DEFAULT_PROFILE_IDS,
    allow_unreviewed: bool = False,
    top_k: int = TOP_K,
    corpus_loader: Callable[[], list[dict]] = load_corpus,
    freeze_kwargs: Mapping[str, Any] | None = None,
    profile_kwargs: Mapping[str, Any] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Freeze, rank, export. Returns (run directory, manifest). Refuses to overwrite anything."""
    secret = read_secret(private_dir)
    entries = select_profiles(profile_ids, allow_unreviewed=allow_unreviewed, **(profile_kwargs or {}))
    frozen = freeze(as_of, entries, unreviewed_allowed=allow_unreviewed, top_k=top_k, **(freeze_kwargs or {}))
    run_id = run_id_for(frozen)
    root = private_path(RUN_ROOT, private_dir)
    root.mkdir(mode=0o700, exist_ok=True)
    root.chmod(0o700)
    final, staging = root / run_id, root / f".staging-{run_id}"
    if final.exists() or staging.exists():
        raise PilotError(f"{final if final.exists() else staging} already exists; refusing to overwrite it")
    if digest(frozen) != digest(freeze(as_of, entries, unreviewed_allowed=allow_unreviewed, top_k=top_k,
                                       **(freeze_kwargs or {}))):
        raise PilotError("two freezes of the same inputs differ")
    ranking, records = compute_ranking(entries, as_of, top_k=top_k, corpus_loader=corpus_loader)
    texts, counts = build_outputs(entries, ranking, records, secret=secret, run_id=run_id, as_of=as_of)
    manifest = run_manifest(frozen, ranking, texts, counts, run_id)
    staging.mkdir(mode=0o700)
    for name, text in {**texts, MANIFEST_FILE: json.dumps(manifest, indent=2, sort_keys=True) + "\n"}.items():
        path = write_private_text(f"{RUN_ROOT}/{staging.name}/{name}", text, private_dir)
        path.parent.chmod(0o700)
    for name, meta in manifest["outputs"].items():
        if sha256_file(staging / name) != meta["sha256"]:
            raise PilotError(f"{name} does not match its recorded hash after writing")
    os.rename(staging, final)
    return final, manifest


def verify_run(
    run_dir: Path,
    private_dir: PrivateDir,
    *,
    corpus_loader: Callable[[], list[dict]] = load_corpus,
    freeze_kwargs: Mapping[str, Any] | None = None,
    profile_kwargs: Mapping[str, Any] | None = None,
) -> dict[str, bool]:
    """Rebuild a run in memory and compare it with its manifest. Reads only the manifest from disk."""
    base = private_path(RUN_ROOT, private_dir)
    run_dir = Path(run_dir).resolve()
    if run_dir.parent != base:
        raise PrivateDirError(f"{run_dir} is not a run directory under {base}")
    recorded = json.loads((run_dir / MANIFEST_FILE).read_text(encoding="utf-8"))
    old = recorded["freeze"]
    as_of = _dt.date.fromisoformat(old["manifest"]["as_of"])
    entries = select_profiles(old["profile_ids"], allow_unreviewed=old["unreviewed_allowed"], **(profile_kwargs or {}))
    frozen = freeze(as_of, entries, unreviewed_allowed=old["unreviewed_allowed"], top_k=old["top_k"],
                    **(freeze_kwargs or {}))
    checks = {"freeze": digest(frozen) == recorded["freeze_sha256"]}
    ranking, records = compute_ranking(entries, as_of, top_k=old["top_k"], corpus_loader=corpus_loader)
    checks["ranking"] = digest(ranking) == recorded["ranking_sha256"]
    texts, _ = build_outputs(entries, ranking, records, secret=read_secret(private_dir), run_id=recorded["run_id"],
                             as_of=as_of)
    for name, meta in recorded["outputs"].items():
        checks[name] = name in texts and hashlib.sha256(texts[name].encode()).hexdigest() == meta["sha256"]
    return checks
