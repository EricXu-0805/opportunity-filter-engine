"""Synthetic student profiles for M76: loading and validation.

``ProfileRequest`` accepts any string for ``year``, ``experience_level``, skill
level and ``college``, and silently drops keys it does not declare. The matcher
then falls back to defaults for unrecognised values (an unknown experience level
scores as "none", an unknown college earns no affinity). A profile that
validates but is half ignored would quietly weaken the benchmark, so validation
here also checks the vocabulary the matcher actually reads.

Profile text is authored before any ranked output is seen and is never edited
afterwards; ``authored_by`` / ``human_review`` record who wrote it.
"""
from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent / "data"
PROFILES_PATH = DATA_DIR / "profiles.json"
PILOT_PROFILES_PATH = DATA_DIR / "pilot_profiles.json"
SHARDS_DIR = Path(__file__).resolve().parents[3] / "data" / "processed" / "shards"

YEARS = ("freshman", "sophomore", "junior", "senior")
EXPERIENCE_LEVELS = ("strong", "some", "beginner", "none")
SEEKING_TYPES = ("research", "summer_program", "internship")
AUTHORED_BY = ("claude_draft", "emily_rewrite", "emily_original")
HUMAN_REVIEW = ("pending", "approved")

# The formal benchmark ranks with threshold 0 so that low-ranked strata exist to sample (protocol section 6).
FORMAL_MIN_MATCH_THRESHOLD = 0
# What production serves: the frontend sends no ``preferences``, so POST /matches applies this default
# (``backend.routes.matches._normalized_profile``; a test pins the two together).
PRODUCTION_DEFAULT_MIN_MATCH_THRESHOLD = 25
# Pilot profiles, one value each. PX1-PX3 feed the offline served-Top-20 pilot and mirror production
# (PROJECT_LOG D-047); PX4 is not in that pilot and keeps the formal value.
PILOT_MIN_MATCH_THRESHOLDS = {
    "PX1": PRODUCTION_DEFAULT_MIN_MATCH_THRESHOLD,
    "PX2": PRODUCTION_DEFAULT_MIN_MATCH_THRESHOLD,
    "PX3": PRODUCTION_DEFAULT_MIN_MATCH_THRESHOLD,
    "PX4": FORMAL_MIN_MATCH_THRESHOLD,
}

# Fields of the benchmark set as a whole (official scope: 10-12 profiles).
EXPECTED_BENCHMARK = {
    "count": 12,
    "international": 5,
    "exploring": 1,
    "cross_school": 1,
    "beginner": 5,
    "holdout": {"P03", "P08", "P11"},
    "groups": {"cs_ece_ds": 5, "biology": 2, "public_health": 2, "psychology": 1, "humanities": 2},
    "sparse": {"P02", "P12"},
}


def load_profile_file(path: Path = PROFILES_PATH) -> list[dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return list(data["profiles"])


def to_ranker_profile(entry: dict[str, Any]) -> dict[str, Any]:
    """Exactly what the API hands the ranker for this request body."""
    from backend.schemas import ProfileRequest

    return ProfileRequest(**entry["request"]).model_dump()


def _matcher_vocabulary() -> dict[str, Any]:
    from src.matcher.config import PROFICIENCY_WEIGHTS
    from src.matcher.ranker import COLLEGE_DEPARTMENT_SIGNALS

    return {"skill_levels": set(PROFICIENCY_WEIGHTS), "colleges": set(COLLEGE_DEPARTMENT_SIGNALS)}


def shard_slugs(shards_dir: Path = SHARDS_DIR) -> set[str]:
    return {p.stem for p in Path(shards_dir).glob("*.json")}


def validate_entry(
    entry: dict[str, Any],
    *,
    slugs: set[str],
    skill_levels: set[str],
    colleges: set[str],
    min_match_threshold: float = FORMAL_MIN_MATCH_THRESHOLD,
) -> list[str]:
    """Every problem with one profile entry; empty means valid.

    ``min_match_threshold`` is the value this entry must carry: the formal 0 unless a caller passes a
    pilot profile's own value from ``PILOT_MIN_MATCH_THRESHOLDS``.
    """
    from backend.schemas import ProfileRequest

    problems: list[str] = []
    pid = entry.get("profile_id", "?")
    request = entry.get("request")
    if not isinstance(request, dict):
        return [f"{pid}: request missing"]
    declared = set(ProfileRequest.model_fields)
    for key in request:
        if key not in declared:
            problems.append(f"{pid}: key {key!r} is not a ProfileRequest field and would be silently dropped")
    try:
        model = ProfileRequest(**request)
    except Exception as exc:
        return problems + [f"{pid}: ProfileRequest rejected the profile: {exc}"]
    dumped = model.model_dump()

    for key, value in request.items():
        if key in ("hard_skills", "preferences") or key not in dumped:
            continue
        if dumped[key] != value:
            problems.append(f"{pid}: {key} changed during validation ({value!r} -> {dumped[key]!r})")
    if [(s["name"], s["level"]) for s in dumped["hard_skills"]] != [
        (s["name"], s["level"]) for s in request.get("hard_skills", [])
    ]:
        problems.append(f"{pid}: hard_skills changed during validation")
    prefs = dumped.get("preferences") or {}
    if prefs.get("min_match_threshold") != min_match_threshold:
        if min_match_threshold == FORMAL_MIN_MATCH_THRESHOLD:
            problems.append(f"{pid}: preferences.min_match_threshold must be 0 so low-ranked strata exist")
        else:
            problems.append(
                f"{pid}: preferences.min_match_threshold must be {min_match_threshold} "
                "(the production /matches default this pilot profile mirrors)"
            )
    if prefs.get("exclude_citizenship_restricted") is not True:
        problems.append(f"{pid}: preferences.exclude_citizenship_restricted must be true (the shipped default)")

    if request.get("name") != f"m76-{pid}":
        problems.append(f"{pid}: name must be 'm76-{pid}'")
    if request.get("year") not in YEARS:
        problems.append(f"{pid}: year {request.get('year')!r} not in {YEARS}")
    if request.get("experience_level") not in EXPERIENCE_LEVELS:
        problems.append(f"{pid}: experience_level {request.get('experience_level')!r} not in {EXPERIENCE_LEVELS}")
    seeking = request.get("seeking_type") or []
    if not seeking or any(s not in SEEKING_TYPES for s in seeking):
        problems.append(f"{pid}: seeking_type {seeking!r} must be a non-empty subset of {SEEKING_TYPES}")
    if request.get("home_school") not in slugs:
        problems.append(f"{pid}: home_school {request.get('home_school')!r} has no corpus shard")
    college = request.get("college", "")
    if college and college not in colleges:
        problems.append(f"{pid}: college {college!r} is not a key the matcher recognises")
    for skill in request.get("hard_skills", []):
        if isinstance(skill, dict) and skill.get("level") not in skill_levels:
            problems.append(f"{pid}: skill level {skill.get('level')!r} not in {sorted(skill_levels)}")
    if not request.get("research_interests_text", "").strip():
        problems.append(f"{pid}: research_interests_text is empty")
    if not request.get("desired_fields"):
        problems.append(f"{pid}: desired_fields is empty")
    if request.get("search_weight") != 50:
        problems.append(f"{pid}: search_weight must be 50 (the shipped default)")
    if entry.get("authored_by") not in AUTHORED_BY:
        problems.append(f"{pid}: authored_by {entry.get('authored_by')!r} not in {AUTHORED_BY}")
    if entry.get("human_review") not in HUMAN_REVIEW:
        problems.append(f"{pid}: human_review {entry.get('human_review')!r} not in {HUMAN_REVIEW}")
    return problems


def validate_entries(
    entries: Iterable[dict[str, Any]],
    *,
    shards_dir: Path = SHARDS_DIR,
    min_match_thresholds: Mapping[str, float] | None = None,
) -> list[str]:
    """Every problem in a profile set. Without ``min_match_thresholds`` every entry must carry the formal 0;
    with it (pilot profiles only), each entry must carry its own listed value and must be listed."""
    vocab = _matcher_vocabulary()
    slugs = shard_slugs(shards_dir)
    problems: list[str] = []
    seen: set[str] = set()
    for entry in entries:
        pid = entry.get("profile_id")
        if pid in seen:
            problems.append(f"duplicate profile_id {pid}")
        seen.add(pid)
        threshold = FORMAL_MIN_MATCH_THRESHOLD
        if min_match_thresholds is not None:
            if pid not in min_match_thresholds:
                problems.append(f"{pid}: no min_match_threshold is defined for this pilot profile")
                continue
            threshold = min_match_thresholds[pid]
        problems.extend(
            validate_entry(
                entry, slugs=slugs, skill_levels=vocab["skill_levels"], colleges=vocab["colleges"],
                min_match_threshold=threshold,
            )
        )
    return problems


def validate_benchmark_set(entries: list[dict[str, Any]], expected: dict[str, Any] = EXPECTED_BENCHMARK) -> list[str]:
    """Composition checks for the 12-profile benchmark set (official scope: 10-12)."""
    problems: list[str] = []
    reqs = {e["profile_id"]: e["request"] for e in entries}
    if len(entries) != expected["count"]:
        problems.append(f"expected {expected['count']} profiles, found {len(entries)}")
    checks = {
        "international": sum(1 for r in reqs.values() if r.get("international_student")),
        "exploring": sum(1 for r in reqs.values() if r.get("exploring")),
        "cross_school": sum(1 for r in reqs.values() if r.get("include_cross_school")),
        "beginner": sum(1 for r in reqs.values() if r.get("experience_level") == "beginner"),
    }
    for key, actual in checks.items():
        if actual != expected[key]:
            problems.append(f"expected {expected[key]} {key} profiles, found {actual}")
    holdout = {e["profile_id"] for e in entries if e.get("holdout")}
    if holdout != expected["holdout"]:
        problems.append(f"holdout profiles {sorted(holdout)} != {sorted(expected['holdout'])}")
    groups = dict(Counter(e["group"] for e in entries))
    if groups != expected["groups"]:
        problems.append(f"group counts {groups} != {expected['groups']}")
    sparse = {e["profile_id"] for e in entries if e.get("text_tier") == "sparse"}
    if sparse != expected["sparse"]:
        problems.append(f"sparse-text profiles {sorted(sparse)} != {sorted(expected['sparse'])}")
    years = {r.get("year") for r in reqs.values()}
    if years != set(YEARS):
        problems.append(f"class years covered {sorted(years)} != {list(YEARS)}")
    return problems
