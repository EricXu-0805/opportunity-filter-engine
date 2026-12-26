"""Reproducibility manifest for a benchmark run.

Records everything a rerun needs to reproduce the ranking: code version, frozen
evaluation date, matcher version and every knob that feeds it, the release flags,
a content digest of every corpus shard (production's own ``corpus_version`` is a
file timestamp and cannot pin a benchmark), the profile file hash, package
versions, and the run settings.

The manifest is PUBLIC-SAFE: it holds hashes and counts only, never a pair list,
label, seed or opportunity id. ``manifest_sha256`` covers everything except
``generated_at``, so two builds with the same inputs give the same hash.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import hmac
import json
import os
import platform
import subprocess
from collections.abc import Mapping
from importlib import metadata
from pathlib import Path
from typing import Any

from . import PROTOCOL_VERSION, RUBRIC_VERSION, SCHEMA_VERSION
from .fsutil import is_dataless
from .profiles import PROFILES_PATH, SHARDS_DIR

REPO_ROOT = Path(__file__).resolve().parents[3]
MANIFEST_VERSION = "m76-manifest-v1"
TRACKED_PACKAGES = ("scikit-learn", "numpy", "scipy", "pydantic", "fastapi")

# Fixed run settings the benchmark imposes; recorded so a drift is visible.
RUN_SETTINGS = {
    "responsiveness": None,
    "min_match_threshold": 0,
    "llm_rerank": False,
    "ranking_entry_point": "src.matcher.ranker.rank_all",
}

_PUBLIC_TOP_LEVEL = frozenset(
    {
        "manifest_version", "protocol_version", "rubric_version", "annotation_schema_version", "as_of", "code",
        "matcher", "release_scope", "environment", "inputs", "run_settings", "seed_commitment", "generated_at",
        "manifest_sha256",
    }
)


class ManifestError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def shard_digest(shards_dir: Path = SHARDS_DIR) -> dict[str, Any]:
    """Content digest over every shard: sha256 of sorted ``name:sha256`` lines."""
    files = sorted(Path(shards_dir).glob("*.json"))
    evicted = [p.name for p in files if is_dataless(p)]
    if evicted:
        raise ManifestError(
            f"{len(evicted)} shard file(s) are evicted iCloud placeholders and cannot be read reliably "
            f"({evicted[:3]}...). Move the repository out of an iCloud-synced folder or download them first."
        )
    lines = [f"{p.name}:{sha256_file(p)}" for p in files]
    combined = hashlib.sha256("\n".join(lines).encode()).hexdigest()
    return {"file_count": len(files), "sha256": combined}


def _git(repo_root: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(repo_root), *args], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise ManifestError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def git_state(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    status = _git(repo_root, "status", "--porcelain")
    return {
        "git_sha": _git(repo_root, "rev-parse", "HEAD"),
        "branch": _git(repo_root, "rev-parse", "--abbrev-ref", "HEAD"),
        "dirty": bool(status),
    }


def ofe_environment(env: Mapping[str, str]) -> dict[str, str]:
    return {k: v for k, v in sorted(env.items()) if k.startswith("OFE_")}


def package_versions() -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for name in TRACKED_PACKAGES:
        try:
            out[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            out[name] = None
    return out


def seed_commitment(seed: str, secret: str) -> str:
    """HMAC commitment to a private seed: lets a later reveal be checked without publishing it."""
    return hmac.new(secret.encode(), seed.encode(), hashlib.sha256).hexdigest()


def canonical_json(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def assert_public_safe(manifest: Mapping[str, Any]) -> None:
    extra = set(manifest) - _PUBLIC_TOP_LEVEL
    if extra:
        raise ManifestError(f"manifest has non-public top-level keys: {sorted(extra)}")
    text = canonical_json(manifest).lower()
    for forbidden in ('"seed"', '"pair_id"', '"labels"', '"opportunity_id"'):
        if forbidden in text:
            raise ManifestError(f"manifest contains forbidden field {forbidden}")


def build_manifest(
    *,
    as_of: _dt.date,
    repo_root: Path = REPO_ROOT,
    profiles_path: Path = PROFILES_PATH,
    shards_dir: Path | None = SHARDS_DIR,
    env: Mapping[str, str] | None = None,
    allow_env: bool = False,
    seed_commit: str | None = None,
    generated_at: str | None = None,
    run_settings: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the manifest. ``shards_dir=None`` skips the (slow) shard digest, for tests.

    ``run_settings`` defaults to the formal ``RUN_SETTINGS``; a run that ranks differently (the offline
    pilot) passes what it actually uses, so the record never claims settings that were not applied.
    """
    environ = os.environ if env is None else env
    overrides = ofe_environment(environ)
    if overrides and not allow_env:
        raise ManifestError(
            "OFE_* environment variables are set and would change the matcher: "
            f"{sorted(overrides)}. Unset them, or pass --allow-env to record them deliberately."
        )
    from backend.lib.release_scope import RELEASE_SCOPE
    from src.matcher import config

    manifest: dict[str, Any] = {
        "manifest_version": MANIFEST_VERSION,
        "protocol_version": PROTOCOL_VERSION,
        "rubric_version": RUBRIC_VERSION,
        "annotation_schema_version": SCHEMA_VERSION,
        "as_of": as_of.isoformat(),
        "code": git_state(repo_root),
        "matcher": {
            "matcher_version": config.MATCHER_VERSION,
            "weights": list(
                (config.WEIGHTS_DEFAULT.eligibility, config.WEIGHTS_DEFAULT.readiness, config.WEIGHTS_DEFAULT.upside)
            ),
            "bucket_thresholds": [list(t) for t in config.BUCKET_THRESHOLDS],
            "high_priority_target_count": config.HIGH_PRIORITY_TARGET_COUNT,
        },
        "release_scope": dict(sorted(RELEASE_SCOPE.items())),
        "environment": {
            "python": platform.python_version(),
            "packages": package_versions(),
            "ofe_overrides": overrides,
        },
        "inputs": {
            "profiles_sha256": sha256_file(Path(profiles_path)),
            "shards": shard_digest(shards_dir) if shards_dir is not None else None,
        },
        "run_settings": dict(RUN_SETTINGS if run_settings is None else run_settings),
        "seed_commitment": seed_commit,
    }
    manifest["manifest_sha256"] = hashlib.sha256(canonical_json(manifest).encode()).hexdigest()
    manifest["generated_at"] = generated_at or _dt.datetime.now(_dt.UTC).replace(microsecond=0).isoformat()
    assert_public_safe(manifest)
    return manifest


def require_clean_tree(manifest: Mapping[str, Any]) -> None:
    """A freeze must be made from a committed tree; a dirty one cannot be reproduced."""
    if manifest["code"]["dirty"]:
        raise ManifestError("working tree is dirty; commit or stash before a formal freeze")
