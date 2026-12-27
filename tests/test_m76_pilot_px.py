"""M76 offline PX1-PX3 pilot: freeze, local served Top-k, blind sheets, manifest, verification.

Synthetic corpus only; the real corpus is never loaded here.
"""
import csv
import datetime as dt
import hashlib
import io
import json
import socket
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.benchmarks.m76 import clock
from src.benchmarks.m76 import pilot_px as X
from src.benchmarks.m76.netguard import NetworkAttempted
from src.benchmarks.m76.packets import FORBIDDEN_TOKENS, scan_payload
from src.benchmarks.m76.pairing import SECRET_FILE, ensure_pair_secret
from src.benchmarks.m76.sheets import (
    ANNOTATION_LABEL_COLUMNS,
    ANNOTATION_SHEET_COLUMNS,
    LABEL_COLUMNS,
    RELEVANCE_SHEET_COLUMNS,
    SOURCE_SHEET_COLUMNS,
)

AS_OF = dt.date(2026, 11, 18)
TOP_K = 8
TOPICS = {
    "uiuc": ["machine learning", "embedded systems", "computer architecture", "robotics", "databases"],
    "ucb": ["ecology", "animal behavior", "climate change", "genomics", "neuroscience"],
    "uw": ["nutrition", "food security", "health policy", "epidemiology", "global health"],
}


def _opp(school, i, **overrides):
    topic = TOPICS[school][i % 5]
    return {
        "id": f"syn-{school}-{i:02d}", "source_type": "campus_program", "school": school,
        "title": f"{topic.title()} research {i}", "opportunity_type": "research", "keywords": [topic],
        "description_clean": f"Undergraduate research on {topic}.", "paid": "yes", "on_campus": True,
        "eligibility": {"preferred_year": ["sophomore", "junior"], "majors": [], "skills_required": [],
                        "international_friendly": "yes"},
        "application": {"contact_method": "portal", "application_effort": "medium",
                        "application_url": f"https://example.edu/{school}/{i}"},
        "source_url": f"https://example.edu/{school}/{i}", "metadata": {"is_active": True}, **overrides,
    }


def _corpus():
    return [_opp(school, i) for school in TOPICS for i in range(30)]


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def scratch_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "README.md").write_text("x\n")
    _git(repo, "add", "README.md")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "init")
    return repo


@pytest.fixture
def private_dir(tmp_path):
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    d.chmod(0o700)
    ensure_pair_secret(str(d))
    return str(d)


@pytest.fixture
def freeze_kwargs(scratch_repo, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    return {"repo_root": scratch_repo, "data_dir": data, "shards_dir": None, "env": {}}


def _run(private_dir, freeze_kwargs, corpus=None, **kwargs):
    return X.run_pilot(
        AS_OF, private_dir, allow_unreviewed=True, top_k=TOP_K,
        corpus_loader=lambda: corpus if corpus is not None else _corpus(), freeze_kwargs=freeze_kwargs, **kwargs,
    )


# --- profiles -----------------------------------------------------------------------------------

def test_only_pilot_profiles_are_accepted_never_formal_or_holdout():
    assert [e["profile_id"] for e in X.select_profiles(allow_unreviewed=True)] == ["PX1", "PX2", "PX3"]
    for bad in (["P01"], ["P03"], ["P08", "P11"], ["PX1", "P02"], ["PX9"], [], ["PX1", "PX1"]):
        with pytest.raises(X.PilotError):
            X.select_profiles(bad, allow_unreviewed=True)


def test_unreviewed_profiles_are_refused_unless_explicitly_recorded(freeze_kwargs, tmp_path):
    from src.benchmarks.m76.profiles import PILOT_PROFILES_PATH

    assert [e["profile_id"] for e in X.select_profiles()] == ["PX1", "PX2", "PX3"]  # approved 2026-11-19
    data = json.loads(PILOT_PROFILES_PATH.read_text())
    for entry in data["profiles"]:
        entry["human_review"] = "pending"
    pending = tmp_path / "pilot_profiles.json"
    pending.write_text(json.dumps(data))
    with pytest.raises(X.PilotError, match="human_review"):
        X.select_profiles(pilot_path=pending)
    entries = X.select_profiles(allow_unreviewed=True, pilot_path=pending)
    frozen = X.freeze(AS_OF, entries, unreviewed_allowed=True, **freeze_kwargs)
    assert frozen["unreviewed_allowed"] is True
    assert frozen["profiles_review"] == {"PX1": "pending", "PX2": "pending", "PX3": "pending"}


def test_the_freeze_records_the_settings_the_pilot_actually_uses(freeze_kwargs):
    frozen = X.freeze(AS_OF, X.select_profiles(), unreviewed_allowed=False, **freeze_kwargs)
    settings = frozen["manifest"]["run_settings"]
    assert settings["min_match_threshold"] == {"PX1": 25, "PX2": 25, "PX3": 25}
    assert settings["ranking_entry_point"] == "src.matcher.ranker.rank_visible_universe"
    assert settings["responsiveness"] is None and settings["llm_rerank"] is False
    assert frozen["profiles_review"] == {"PX1": "approved", "PX2": "approved", "PX3": "approved"}


# --- freeze -------------------------------------------------------------------------------------

def test_tooling_paths_are_tolerated_and_everything_else_is_not():
    tooling = [".gitignore", "docs/m76/PROJECT_LOG.md", "scripts/match_benchmark.py",
               "src/benchmarks/m76/pilot_px.py", "tests/test_m76_pilot_px.py"]
    assert X.outside_tooling(tooling) == []
    other = ["src/matcher/ranker.py", "src/evidence.py", "backend/routes/matches.py",
             "data/processed/shards/uiuc.json", "requirements.txt", "docs/m76x.md", "a/.gitignore"]
    assert X.outside_tooling(tooling + other) == sorted(other)


def test_freeze_refuses_changed_ranking_code_and_an_assembled_corpus(freeze_kwargs, scratch_repo):
    entries = X.select_profiles(allow_unreviewed=True)
    (scratch_repo / "docs" / "m76").mkdir(parents=True)
    (scratch_repo / "docs" / "m76" / "note.md").write_text("tooling\n")
    X.freeze(AS_OF, entries, unreviewed_allowed=True, **freeze_kwargs)  # tooling change: allowed, digested
    (scratch_repo / "src").mkdir()
    (scratch_repo / "src" / "evidence.py").write_text("changed\n")
    with pytest.raises(X.PilotError, match="outside the M76 tooling"):
        X.freeze(AS_OF, entries, unreviewed_allowed=True, **freeze_kwargs)
    (scratch_repo / "src" / "evidence.py").unlink()
    (freeze_kwargs["data_dir"] / "opportunities.json").write_text("[]")
    with pytest.raises(X.PilotError, match="opportunities.json"):
        X.freeze(AS_OF, entries, unreviewed_allowed=True, **freeze_kwargs)


def test_freeze_is_reproducible_and_pins_date_code_and_tooling(freeze_kwargs, scratch_repo):
    entries = X.select_profiles(allow_unreviewed=True)
    (scratch_repo / "docs" / "m76").mkdir(parents=True)  # like the real tree: uncommitted M76 files exist
    (scratch_repo / "docs" / "m76" / "PROJECT_LOG.md").write_text("log\n")
    a = X.freeze(AS_OF, entries, unreviewed_allowed=True, **freeze_kwargs)
    assert X.digest(a) == X.digest(X.freeze(AS_OF, entries, unreviewed_allowed=True, **freeze_kwargs))
    assert a["manifest"]["as_of"] == AS_OF.isoformat() and a["top_k"] == X.TOP_K
    assert a["responsiveness"] is None and a["llm_rerank"] is False
    assert X.digest(a) != X.digest(X.freeze(dt.date(2026, 11, 17), entries, unreviewed_allowed=True, **freeze_kwargs))
    # Docs and tests may change after a run without making it look unreproducible ...
    (scratch_repo / "docs" / "m76" / "PROJECT_LOG.md").write_text("results recorded later\n")
    (scratch_repo / "tests").mkdir()
    (scratch_repo / "tests" / "test_m76_new.py").write_text("x = 1\n")
    assert X.digest(a) == X.digest(X.freeze(AS_OF, entries, unreviewed_allowed=True, **freeze_kwargs))
    # ... but a change to the code that produces the outputs is part of the freeze.
    (scratch_repo / "src" / "benchmarks").mkdir(parents=True)
    (scratch_repo / "src" / "benchmarks" / "extra.py").write_text("x = 1\n")
    changed = X.freeze(AS_OF, entries, unreviewed_allowed=True, **freeze_kwargs)
    assert X.digest(a) != X.digest(changed) and changed["uncommitted_output_code"]["files"] == 1
    with pytest.raises(Exception, match="OFE_"):
        X.freeze(AS_OF, entries, unreviewed_allowed=True, **{**freeze_kwargs, "env": {"OFE_W_ELIG": "0.9"}})


# --- ranking ------------------------------------------------------------------------------------

def test_export_is_exactly_the_production_served_order():
    from src.matcher.ranker import rank_visible_universe

    entries = X.select_profiles(allow_unreviewed=True)
    corpus = _corpus()
    ranking, records = X.compute_ranking(entries, AS_OF, top_k=TOP_K, corpus_loader=lambda: corpus)
    with clock.frozen_evaluation_date(AS_OF):
        universe = X.release_universe(corpus)
        for entry in entries:
            served = rank_visible_universe(X.production_profile(entry), universe, responsiveness=None).visible
            rows = ranking[entry["profile_id"]]["rows"]
            assert [r["opportunity_id"] for r in rows] == [r.opportunity_id for r in served[:TOP_K]]
            assert [r["served_rank"] for r in rows] == list(range(1, TOP_K + 1))
            assert all(records[r["opportunity_id"]]["school"] == entry["request"]["home_school"] for r in rows)


def _job_channel(channel, number):
    """One employer posting as the internship feed lists it under one of its two channels."""
    url = f"https://rbc.wd3.myworkdayjobs.com/{channel}/job/Toronto/Analyst-Intern_R-0000195404"
    return {
        "id": f"simplify-intern-{number}", "source": "simplify_internships", "source_type": "internship",
        "organization": "Royal Bank of Canada", "title": "Food security health policy nutrition analyst intern",
        "opportunity_type": "internship", "location": "Toronto", "posted_date": "2026-11-01", "url": url,
        "source_url": url, "keywords": ["nutrition", "food security", "health policy"], "paid": "yes",
        "description_clean": "Internship on nutrition and food security policy.",
        "eligibility": {"preferred_year": [], "majors": [], "international_friendly": "yes"},
        "application": {"contact_method": "website", "application_effort": "medium", "application_url": url},
        "metadata": {"is_active": True, "simplify_id": str(number)},
    }


def test_a_second_channel_of_one_job_is_left_out_as_the_route_leaves_it_out():

    from backend.routes import matches
    from src.matcher.ranker import rank_visible_universe

    pair = [_job_channel("rbcglobal1", 1), _job_channel("RBCEARLYTALENT1", 2)]
    corpus = [_opp("uw", i) for i in range(6)] + pair
    entries = X.select_profiles(["PX3"])
    ranking, _ = X.compute_ranking(entries, AS_OF, top_k=20, corpus_loader=lambda: corpus)
    with clock.frozen_evaluation_date(AS_OF):
        universe = X.release_universe(corpus)
        visible = rank_visible_universe(X.production_profile(entries[0]), universe, responsiveness=None).visible
        ids = {r.opportunity_id for r in visible}
        assert {r["id"] for r in pair} <= ids  # both are ranked; the page shows one
        rows = {r["id"]: matches._view_row_from_card(r, record=r) for r in universe if r["id"] in ids}
        route = matches._MatchSnapshot.duplicate_program_indices.func(SimpleNamespace(
            visible=visible, view_rows=rows, listing_aliases=matches._snapshot_rbc_aliases(rows)))
    expected = [r.opportunity_id for i, r in enumerate(visible) if i not in route]
    assert len(route) == 1
    assert [r["opportunity_id"] for r in ranking["PX3"]["rows"]] == expected
    assert ranking["PX3"]["hidden_duplicates"] == 1 and ranking["PX3"]["visible_total"] == len(expected)


def test_the_ranking_follows_the_frozen_date():
    entries = X.select_profiles(["PX1"], allow_unreviewed=True)
    corpus = [_opp("uiuc", i) for i in range(30)]
    corpus[2] = _opp("uiuc", 2, deadline="2026-06-01")  # a top-ranked row with a stated deadline
    early, _ = X.compute_ranking(entries, dt.date(2026, 5, 1), top_k=30, corpus_loader=lambda: corpus)
    late, _ = X.compute_ranking(entries, dt.date(2026, 7, 1), top_k=30, corpus_loader=lambda: corpus)
    assert "syn-uiuc-02" in {r["opportunity_id"] for r in early["PX1"]["rows"]}
    assert "syn-uiuc-02" not in {r["opportunity_id"] for r in late["PX1"]["rows"]}


def test_ranking_runs_with_the_network_blocked():
    def loader():
        socket.create_connection(("example.invalid", 443))

    with pytest.raises(NetworkAttempted):
        X.compute_ranking(X.select_profiles(["PX1"], allow_unreviewed=True), AS_OF, corpus_loader=loader)


# --- run outputs --------------------------------------------------------------------------------

def _rows(path):
    return list(csv.DictReader(io.StringIO(Path(path).read_text(encoding="utf-8"))))


def test_a_run_writes_blind_sheets_a_sealed_key_and_a_manifest(private_dir, freeze_kwargs):
    run_dir, manifest = _run(private_dir, freeze_kwargs)
    assert run_dir.parent == Path(private_dir).resolve() / X.RUN_ROOT
    assert sorted(p.name for p in run_dir.parent.iterdir()) == [run_dir.name]  # no staging left behind
    for path in [p for p in run_dir.rglob("*") if p.is_file()]:
        assert oct(path.stat().st_mode & 0o777) == "0o600", path
    for path in [run_dir, run_dir / "key", run_dir.parent]:
        assert oct(path.stat().st_mode & 0o777) == "0o700", path
    for name, meta in manifest["outputs"].items():
        assert hashlib.sha256((run_dir / name).read_bytes()).hexdigest() == meta["sha256"]

    key = json.loads((run_dir / X.KEY_FILE).read_text())["data"]
    relevance = _rows(run_dir / X.RELEVANCE_SHEET)
    source = _rows(run_dir / X.SOURCE_SHEET)
    assert list(relevance[0]) == list(RELEVANCE_SHEET_COLUMNS) and list(source[0]) == list(SOURCE_SHEET_COLUMNS)
    assert len(relevance) == 3 * TOP_K == len(key["rows"]) == manifest["counts"]["relevance_rows"]
    assert len(source) == len({r["opportunity_id"] for r in key["rows"]})
    assert {r["pair_id"] for r in relevance} == {r["pair_id"] for r in key["rows"]}
    assert all(row[c] == "" for row in relevance for c in LABEL_COLUMNS)
    assert [r["pair_id"] for r in relevance] != [r["pair_id"] for r in key["rows"]]  # shuffled, not in rank order

    # The sheets carry no matcher output in any form.
    sheet_text = (run_dir / X.RELEVANCE_SHEET).read_text() + (run_dir / X.SOURCE_SHEET).read_text()
    assert all(scan_payload(row) == [] for row in relevance + source)
    assert not any(token in sheet_text.lower() for token in FORBIDDEN_TOKENS)
    assert not any(word in sheet_text.lower() for word in ("served_rank", "bucket", "final_score"))
    assert not any(r["opportunity_id"] in sheet_text for r in key["rows"])

    # The manifest names no opportunity, pair, rank or score.
    manifest_text = (run_dir / X.MANIFEST_FILE).read_text()
    assert not any(r["opportunity_id"] in manifest_text or r["pair_id"] in manifest_text for r in key["rows"])
    assert not any(word in manifest_text for word in ('"final_score"', '"bucket"', '"served_rank"'))
    assert manifest["baseline_name"].startswith("Local frozen-ranking at SHA ")
    assert "sealed" in (run_dir / X.README_FILE).read_text().lower()


def test_the_annotation_sheet_has_ids_and_links_but_no_matcher_output(private_dir, freeze_kwargs):
    run_dir, manifest = _run(private_dir, freeze_kwargs)
    text = (run_dir / X.ANNOTATION_SHEET).read_text(encoding="utf-8")
    assert text.startswith("\ufeff")
    rows = list(csv.DictReader(io.StringIO(text[1:])))
    key = {r["pair_id"]: r for r in json.loads((run_dir / X.KEY_FILE).read_text())["data"]["rows"]}
    assert tuple(rows[0]) == ANNOTATION_SHEET_COLUMNS and len(rows) == len(key)
    assert all(r["opportunity_id"] == key[r["pair_id"]]["opportunity_id"] for r in rows)
    assert all(r["opp_source_url"].startswith("https://") and r["displayed_description"] for r in rows)
    assert all(r[c] == "" for r in rows for c in ANNOTATION_LABEL_COLUMNS)
    assert [r["pair_id"] for r in rows] == [r["pair_id"] for r in _rows(run_dir / X.RELEVANCE_SHEET)]
    assert all(scan_payload({k: v for k, v in r.items() if k != "opportunity_id"}) == [] for r in rows)
    reasons = {line for r in key.values() for f in ("reasons_fit", "reasons_gap", "next_steps") for line in r[f]}
    assert reasons and not any(line in text for line in reasons)
    assert "pilot-run --as-of 2026-11-18" in manifest["commands"]["run"]


def test_the_sealed_reasons_file_lists_the_served_order_with_redacted_reasons(private_dir, freeze_kwargs):
    run_dir, _ = _run(private_dir, freeze_kwargs)
    text = (run_dir / X.REASONS_FILE).read_text()
    key = json.loads((run_dir / X.KEY_FILE).read_text())["data"]["rows"]
    positions = [text.index(f"`{r['opportunity_id']}`") for r in key]
    assert positions == sorted(positions)
    assert all(line in text for r in key for line in r["reasons_fit"])
    result = SimpleNamespace(reasons_fit=["Write to test.person@example.edu"], reasons_gap=[], next_steps=[])
    assert "test.person@example.edu" not in str(X.served_reasons(result))


def test_a_run_never_overwrites_and_refuses_a_leftover_staging_directory(private_dir, freeze_kwargs):
    run_dir, _ = _run(private_dir, freeze_kwargs)
    before = {p: p.read_bytes() for p in run_dir.rglob("*") if p.is_file()}
    with pytest.raises(X.PilotError, match="already exists"):
        _run(private_dir, freeze_kwargs)
    assert before == {p: p.read_bytes() for p in run_dir.rglob("*") if p.is_file()}
    run_dir.rename(run_dir.parent / f".staging-{run_dir.name}")
    with pytest.raises(X.PilotError, match="already exists"):
        _run(private_dir, freeze_kwargs)


def test_a_run_needs_the_existing_secret_and_never_creates_one(tmp_path, freeze_kwargs):
    empty = tmp_path / "empty"
    empty.mkdir(mode=0o700)
    empty.chmod(0o700)
    with pytest.raises(X.PilotError, match="init-private"):
        _run(str(empty), freeze_kwargs)
    assert not (empty / SECRET_FILE).exists()
    with pytest.raises(X.PrivateDirError):
        _run(None, freeze_kwargs)


def test_verify_reproduces_a_run_without_reading_its_sheets(private_dir, freeze_kwargs):
    run_dir, manifest = _run(private_dir, freeze_kwargs)
    for name in X.OUTPUT_FILES:
        (run_dir / name).chmod(0)  # a filled-in sheet is never opened
    checks = X.verify_run(run_dir, private_dir, corpus_loader=_corpus, freeze_kwargs=freeze_kwargs)
    assert checks and all(checks.values()), checks
    assert set(checks) == {"freeze", "ranking", *manifest["outputs"]}

    changed = [{**record, "title": record["title"] + " (renamed upstream)"} for record in _corpus()]
    drift = X.verify_run(run_dir, private_dir, corpus_loader=lambda: changed, freeze_kwargs=freeze_kwargs)
    assert drift["freeze"] is True and not all(drift.values())


def test_verify_refuses_a_directory_outside_the_private_run_root(tmp_path, private_dir, freeze_kwargs):
    with pytest.raises(X.PrivateDirError):
        X.verify_run(tmp_path, private_dir, corpus_loader=_corpus, freeze_kwargs=freeze_kwargs)
