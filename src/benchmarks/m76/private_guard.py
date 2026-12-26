"""Keeps M76 labels, evidence and keys out of the public repository.

Labels, evidence snapshots, the pair list and key, rater identities and the
pair-id secret live in a private directory OUTSIDE the repository, named by the
``M76_PRIVATE_DIR`` environment variable. Nothing in this package writes them
anywhere else: every writer goes through ``private_path`` / ``write_private_*``,
which refuse a location inside the repo.

This module never reads the environment itself. The CLI
(``scripts/match_benchmark.py``) reads ``M76_PRIVATE_DIR`` and passes the value
in as ``private_dir``; an unset value (``None`` or blank) is refused, never
defaulted. Keeping the read out of ``src/`` keeps a local-only evaluation
variable out of the deployed code's environment inventory (``docs/RELEASE.md``
§6, enforced by ``tests/test_release_gate.py``).

Defence in depth: ``.gitignore`` rules, a filename deny-list checked against
tracked and untracked-but-not-ignored files, and a canary string embedded in
every private JSON file that a content scan looks for in tracked files.
"""
from __future__ import annotations

import csv
import json
import os
import re
import stat
import subprocess
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from os import PathLike
from pathlib import Path

from .fsutil import is_dataless

REPO_ROOT = Path(__file__).resolve().parents[3]

PRIVATE_ENV = "M76_PRIVATE_DIR"
CANARY = "M76_PRIVATE_CANARY_DO_NOT_COMMIT"

# Repo-relative paths that must never be tracked (or sit untracked and un-ignored).
_PRIVATE_NAMES = (
    r"labels?|annotations?|evidence[-_]snapshots?|page[-_]snapshots?|pair[-_]?list|pair[-_]?key|"
    r"annotation[-_]key|rater[-_]?roster|pair[-_]?id[-_]?secret"
)
FORBIDDEN_PATH_PATTERNS = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        # private directories
        r"(^|/)m76[-_]private(/|$)",
        r"(^|/)data/benchmarks/",
        r"(^|/)(evidence|page)[-_]snapshots?/",
        r"\.m76private$",
        # data-like files whose NAME says they hold labels, evidence, keys or rater identities
        rf"(^|/)[^/]*({_PRIVATE_NAMES})[^/]*\.(csv|tsv|xlsx|xls|jsonl|ndjson|parquet|key)$",
        # json/txt are common elsewhere, so only the names that are unambiguously M76-private
        r"(^|/)[^/]*(annotation[-_]key|pair[-_]?list|pair[-_]?key|rater[-_]?roster|pair[-_]?id[-_]?secret|"
        r"evidence[-_]snapshots?|page[-_]snapshots?)[^/]*\.(json|txt)$",
        r"(^|/)m76[^/]*(labels?|annotations?)[^/]*\.(json|txt)$",
    )
)
# Legitimate public files that would otherwise match a pattern above.
ALLOWED_PUBLIC_PATHS = frozenset(
    {
        "docs/m76/templates/blind_sheet_template.csv",
        "docs/m76/templates/source_sheet_template.csv",
    }
)

# Paths git must report as ignored (checked with ``git check-ignore``).
MUST_BE_IGNORED_SAMPLES = (
    "m76-private/labels.csv",
    "m76_private/anything.json",
    "data/benchmarks/m76/labels.jsonl",
    "pilot.m76private",
)


class PrivateDirError(RuntimeError):
    pass


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
    except ValueError:
        return False
    return True


PrivateDir = str | PathLike[str] | None


def resolve_private_dir(private_dir: PrivateDir, repo_root: Path = REPO_ROOT) -> Path:
    """The private directory, validated: set, absolute, existing, outside the repo, user-only.

    ``private_dir`` is the configured value of ``M76_PRIVATE_DIR`` as the caller read it.
    """
    if isinstance(private_dir, Mapping):
        raise TypeError("pass the configured private directory, not an environment mapping")
    raw = "" if private_dir is None else os.fspath(private_dir).strip()
    if not raw:
        raise PrivateDirError(f"{PRIVATE_ENV} is not set; refusing to read or write private M76 data")
    path = Path(raw)
    if not path.is_absolute():
        raise PrivateDirError(f"{PRIVATE_ENV} must be an absolute path")
    if not path.is_dir():
        raise PrivateDirError(f"{PRIVATE_ENV} does not exist or is not a directory: {path}")
    if _inside(path, repo_root):
        raise PrivateDirError(f"{PRIVATE_ENV} must be OUTSIDE the repository ({repo_root})")
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        raise PrivateDirError(f"{path} is readable by group/others (mode {oct(mode)}); run: chmod 700 {path}")
    return path.resolve()


def private_path(name: str, private_dir: PrivateDir, repo_root: Path = REPO_ROOT) -> Path:
    """A path under the private directory; ``name`` may not escape it."""
    base = resolve_private_dir(private_dir, repo_root)
    target = (base / name).resolve()
    if not _inside(target, base):
        raise PrivateDirError(f"{name!r} escapes the private directory")
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def _atomic_write(path: Path, data: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(data)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def private_json_text(payload: Mapping | Sequence) -> str:
    """The exact text ``write_private_json`` stores: the payload wrapped with the canary."""
    body = {"_private_canary": CANARY, "data": payload}
    return json.dumps(body, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def write_private_json(name: str, payload: Mapping | Sequence, private_dir: PrivateDir) -> Path:
    path = private_path(name, private_dir)
    _atomic_write(path, private_json_text(payload))
    return path


def write_private_text(name: str, text: str, private_dir: PrivateDir) -> Path:
    """Atomic, mode-0600 write of already-serialised text under the private directory."""
    path = private_path(name, private_dir)
    _atomic_write(path, text)
    return path


def append_private_jsonl(name: str, record: Mapping, private_dir: PrivateDir) -> Path:
    path = private_path(name, private_dir)
    line = json.dumps({"_private_canary": CANARY, **record}, ensure_ascii=False, sort_keys=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    os.chmod(path, 0o600)
    return path


def write_private_csv(name: str, columns: Sequence[str], rows: Iterable[Mapping], private_dir: PrivateDir) -> Path:
    path = private_path(name, private_dir)
    lines: list[str] = []

    class _Sink:
        def write(self, text: str) -> int:
            lines.append(text)
            return len(text)

    writer = csv.DictWriter(_Sink(), fieldnames=list(columns), extrasaction="raise", lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    _atomic_write(path, "".join(lines))
    return path


def _git(repo_root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo_root), *args], capture_output=True, text=True, check=False
    )
    if result.returncode not in (0, 1):
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def forbidden_path(rel: str) -> bool:
    rel = rel.replace("\\", "/")
    if rel in ALLOWED_PUBLIC_PATHS:
        return False
    return any(p.search(rel) for p in FORBIDDEN_PATH_PATTERNS)


def repo_forbidden_files(repo_root: Path = REPO_ROOT) -> list[str]:
    """Tracked files, plus untracked files git would add, whose names are forbidden."""
    tracked = _git(repo_root, "ls-files").splitlines()
    untracked = _git(repo_root, "ls-files", "--others", "--exclude-standard").splitlines()
    return sorted(p for p in {*tracked, *untracked} if forbidden_path(p))


_CANARY_SKIP_PREFIXES = ("data/", "frontend/")
_CANARY_SKIP_FILES = frozenset({"src/benchmarks/m76/private_guard.py", "tests/test_m76_private_guard.py"})
_CANARY_MAX_BYTES = 5_000_000


def repo_files_with_canary(repo_root: Path = REPO_ROOT) -> tuple[list[str], list[str]]:
    """(files containing the canary, files skipped because they are evicted placeholders).

    Tracked or addable files outside data/ and frontend/. A plain read over
    ``git ls-files`` rather than ``git grep``: in a partial clone ``git grep`` can
    stall on network blob fetches, and this guard must not. Evicted (dataless)
    files are skipped, not read, because reading one can block indefinitely; a
    private file this package wrote is always local, so skipping cannot hide one.
    """
    tracked = _git(repo_root, "ls-files").splitlines()
    untracked = _git(repo_root, "ls-files", "--others", "--exclude-standard").splitlines()
    needle = CANARY.encode()
    hits: list[str] = []
    skipped: list[str] = []
    for rel in sorted({*tracked, *untracked}):
        if rel.startswith(_CANARY_SKIP_PREFIXES) or rel in _CANARY_SKIP_FILES:
            continue
        path = repo_root / rel
        try:
            if not path.is_file() or path.stat().st_size > _CANARY_MAX_BYTES:
                continue
            if is_dataless(path):
                skipped.append(rel)
                continue
            if needle in path.read_bytes():
                hits.append(rel)
        except OSError:
            continue
    return hits, skipped


def gitignore_gaps(repo_root: Path = REPO_ROOT) -> list[str]:
    """Sample private paths that git does NOT ignore."""
    gaps = []
    for sample in MUST_BE_IGNORED_SAMPLES:
        result = subprocess.run(
            ["git", "-C", str(repo_root), "check-ignore", "-q", sample], capture_output=True, check=False
        )
        if result.returncode != 0:
            gaps.append(sample)
    return gaps


def audit(repo_root: Path = REPO_ROOT) -> dict[str, list[str]]:
    """All repository-side safeguards in one call. Every list except ``skipped_evicted_files`` must be empty."""
    hits, skipped = repo_files_with_canary(repo_root)
    return {
        "forbidden_files": repo_forbidden_files(repo_root),
        "files_with_canary": hits,
        "gitignore_gaps": gitignore_gaps(repo_root),
        "skipped_evicted_files": skipped,
    }
