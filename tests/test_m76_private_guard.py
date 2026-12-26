"""M76: labels, evidence and keys cannot be written into, or committed from, the public repository."""
import json
import os
import subprocess
from pathlib import Path

import pytest

from src.benchmarks.m76 import private_guard as G
from src.benchmarks.m76.pairing import SECRET_FILE, ensure_pair_secret, make_pair_id


@pytest.fixture
def private_env(tmp_path):
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    d.chmod(0o700)
    return str(d)


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def scratch_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    return repo


# --- the private directory ---

def test_unset_relative_missing_and_inside_repo_are_refused(tmp_path):
    with pytest.raises(G.PrivateDirError, match="not set"):
        G.resolve_private_dir(None)
    with pytest.raises(G.PrivateDirError, match="not set"):
        G.resolve_private_dir("   ")
    with pytest.raises(G.PrivateDirError, match="absolute"):
        G.resolve_private_dir("relative/dir")
    with pytest.raises(G.PrivateDirError, match="does not exist"):
        G.resolve_private_dir(str(tmp_path / "missing"))
    inside = tmp_path / "repo" / "private"
    inside.mkdir(parents=True, mode=0o700)
    with pytest.raises(G.PrivateDirError, match="OUTSIDE"):
        G.resolve_private_dir(inside, repo_root=tmp_path / "repo")


def test_the_real_repo_root_is_refused():
    with pytest.raises(G.PrivateDirError, match="OUTSIDE"):
        G.resolve_private_dir(str(G.REPO_ROOT / "docs"))


def test_group_or_world_readable_directories_are_refused(tmp_path):
    d = tmp_path / "open"
    d.mkdir()
    d.chmod(0o755)
    with pytest.raises(G.PrivateDirError, match="chmod 700"):
        G.resolve_private_dir(str(d))


def test_paths_cannot_escape_the_private_directory(private_env):
    with pytest.raises(G.PrivateDirError, match="escapes"):
        G.private_path("../outside.json", private_env)
    assert G.private_path("sub/ok.json", private_env).parent.is_dir()


def test_private_writers_set_mode_and_canary(private_env):
    path = G.write_private_json("labels/pilot.json", {"x": 1}, private_env)
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    body = json.loads(path.read_text())
    assert body["_private_canary"] == G.CANARY and body["data"] == {"x": 1}
    jl = G.append_private_jsonl("labels/run.jsonl", {"pair": "a"}, private_env)
    G.append_private_jsonl("labels/run.jsonl", {"pair": "b"}, private_env)
    lines = jl.read_text().splitlines()
    assert len(lines) == 2 and all(G.CANARY in line for line in lines)
    csv_path = G.write_private_csv("sheet.csv", ["a", "b"], [{"a": "1", "b": "2"}], private_env)
    assert csv_path.read_text() == "a,b\n1,2\n"
    assert oct(csv_path.stat().st_mode & 0o777) == "0o600"
    with pytest.raises(ValueError):
        G.write_private_csv("bad.csv", ["a"], [{"a": "1", "zzz": "2"}], private_env)


def test_writers_refuse_when_no_private_directory_is_configured():
    for call in (
        lambda: G.write_private_json("x.json", {}, None),
        lambda: G.append_private_jsonl("x.jsonl", {}, None),
        lambda: G.write_private_csv("x.csv", ["a"], [], None),
        lambda: G.write_private_text("x.txt", "x", None),
    ):
        with pytest.raises(G.PrivateDirError):
            call()


def test_the_environment_is_never_read_or_accepted(tmp_path, monkeypatch, private_env):
    # The value comes only from the caller: a set M76_PRIVATE_DIR is not a fallback for a missing
    # argument, and an environment mapping is refused rather than searched.
    monkeypatch.setenv(G.PRIVATE_ENV, private_env)
    with pytest.raises(G.PrivateDirError, match="not set"):
        G.resolve_private_dir(None)
    with pytest.raises(TypeError, match="environment mapping"):
        G.resolve_private_dir(os.environ)
    with pytest.raises(TypeError, match="environment mapping"):
        G.private_path("x.json", {G.PRIVATE_ENV: private_env})
    assert G.resolve_private_dir(Path(private_env)) == Path(private_env).resolve()


def test_no_named_environment_read_anywhere_in_the_benchmark_package():
    # The release-gate inventory (tests/test_release_gate.py) counts a read as environ[...],
    # environ.get/setdefault/pop(...) or getenv(...) in backend/ and src/. M76 keeps none there, so
    # M76_PRIVATE_DIR stays out of the deployed inventory. (manifest.py enumerating OFE_* keys to
    # refuse overrides is not a named read and is deliberately allowed.)
    import ast

    def is_environ(node):
        return (isinstance(node, ast.Attribute) and node.attr == "environ") or (
            isinstance(node, ast.Name) and node.id == "environ"
        )

    offenders = []
    for path in sorted((G.REPO_ROOT / "src" / "benchmarks").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            read = (isinstance(node, ast.Subscript) and is_environ(node.value)) or (
                isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and (
                    (node.func.attr in ("get", "setdefault", "pop") and is_environ(node.func.value))
                    or node.func.attr == "getenv"
                )
            ) or (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getenv")
            if read:
                offenders.append(f"{path.relative_to(G.REPO_ROOT)}:{node.lineno}")
    assert offenders == []


def test_text_writer_is_private_atomic_and_matches_the_json_serialiser(private_env):
    path = G.write_private_text("sub/out.json", G.private_json_text({"k": 1}), private_env)
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert path.read_text() == G.private_json_text({"k": 1})
    assert json.loads(path.read_text()) == {"_private_canary": G.CANARY, "data": {"k": 1}}
    with pytest.raises(G.PrivateDirError, match="escapes"):
        G.write_private_text("../escape.txt", "x", private_env)


def test_pair_id_secret_is_private_stable_and_opaque(private_env):
    secret = ensure_pair_secret(private_env)
    assert len(secret) >= 16 and ensure_pair_secret(private_env) == secret
    assert oct((Path(private_env) / SECRET_FILE).stat().st_mode & 0o777) == "0o600"
    pid = make_pair_id(secret, "P01", "faculty-cs-123")
    assert pid == make_pair_id(secret, "P01", "faculty-cs-123")
    assert len(pid) == 16 and all(c in "0123456789abcdef" for c in pid)
    assert pid != make_pair_id(secret, "P02", "faculty-cs-123")
    assert pid != make_pair_id(b"another-secret-value", "P01", "faculty-cs-123")
    assert "P01" not in pid and "faculty" not in pid
    with pytest.raises(ValueError):
        make_pair_id(b"short", "P01", "x")


# --- the repository side ---

@pytest.mark.parametrize(
    "rel, forbidden",
    [
        ("labels.csv", True), ("pilot_labels_v1.xlsx", True), ("annotations_p1.jsonl", True),
        ("evidence_snapshots/a.json", True), ("evidence-snapshots.json", True), ("page_snapshots.csv", True),
        ("pair_list.csv", True), ("annotation_key.json", True), ("rater_roster.txt", True),
        ("pair_id_secret.key", True), ("m76-private/anything.txt", True), ("x/m76_private/y", True),
        ("run.m76private", True), ("data/benchmarks/m76/anything.json", True),
        ("docs/m76/templates/blind_sheet_template.csv", False),
        ("docs/m76/templates/source_sheet_template.csv", False),
        ("src/benchmarks/m76/data/profiles.json", False), ("src/benchmarks/m76/annotation_schema.py", False),
        ("frontend/src/i18n/labels.json", False), ("docs/m76/PROJECT_LOG.md", False), ("tests/test_m76_private_guard.py", False),
        ("docs/m76/RESULTS.md", False), ("data/processed/shards/uiuc.json", False),
    ],
)
def test_filename_deny_list(rel, forbidden):
    assert G.forbidden_path(rel) is forbidden


def test_a_label_file_is_caught_whether_tracked_or_merely_untracked(scratch_repo):
    (scratch_repo / "ok.txt").write_text("fine")
    (scratch_repo / "labels_pilot.csv").write_text("a,b\n")
    assert G.repo_forbidden_files(scratch_repo) == ["labels_pilot.csv"]  # untracked, not ignored
    _git(scratch_repo, "add", "-A")
    assert G.repo_forbidden_files(scratch_repo) == ["labels_pilot.csv"]  # tracked


def test_an_ignored_private_path_is_not_reported_but_ignore_gaps_are(scratch_repo):
    assert set(G.gitignore_gaps(scratch_repo)) == set(G.MUST_BE_IGNORED_SAMPLES)
    (scratch_repo / ".gitignore").write_text("/m76-private/\n/m76_private/\n/data/benchmarks/\n*.m76private\n")
    assert G.gitignore_gaps(scratch_repo) == []


def test_the_canary_is_found_in_a_stray_copy_of_a_private_file(scratch_repo, private_env):
    private = G.write_private_json("evidence.json", {"quote": "x"}, private_env)
    (scratch_repo / "notes.json").write_text(private.read_text())
    (scratch_repo / "clean.json").write_text("{}")
    hits, skipped = G.repo_files_with_canary(scratch_repo)
    assert hits == ["notes.json"] and skipped == []


def test_evicted_files_are_skipped_not_read(scratch_repo, monkeypatch):
    (scratch_repo / "placeholder.txt").write_text("x")
    monkeypatch.setattr(G, "is_dataless", lambda p: True)
    original = Path.read_bytes
    calls = []
    monkeypatch.setattr(Path, "read_bytes", lambda self: calls.append(self) or original(self))
    hits, skipped = G.repo_files_with_canary(scratch_repo)
    assert hits == [] and skipped == ["placeholder.txt"] and calls == []


def test_the_real_repository_is_clean():
    report = G.audit()
    assert report["forbidden_files"] == []
    assert report["files_with_canary"] == []
    assert report["gitignore_gaps"] == []


def test_the_real_gitignore_rules_cover_every_sample():
    assert G.gitignore_gaps() == []
    assert os.path.exists(G.REPO_ROOT / ".gitignore")
