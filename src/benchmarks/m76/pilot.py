"""The 24-pair calibration pilot: specification, selection rules, call counts.

The pilot tests the ANNOTATION PROCESS, not the matcher. Its pairs are chosen by
an independent TF-IDF similarity and a seeded random draw, never by the matcher,
so no matcher output exists anywhere in it. Pilot profiles (PX1-PX4) are not part
of the 12 benchmark profiles, and pilot pairs, labels and opportunity ids are
never reused in the formal benchmark.

In this milestone the selection functions run only on synthetic fixture records
in tests. Nothing here has been run against the real corpus.
"""
from __future__ import annotations

import math
import random
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from .clock import frozen_evaluation_date
from .prompts import load_prompt
from .spend import approx_tokens, call_cost

PILOT_SPEC_VERSION = "m76-pilot-spec-v1"
PILOT_PROFILE_IDS = ("PX1", "PX2", "PX3", "PX4")
SAMPLED_SLOTS = ("strong", "adjacent", "unrelated", "random")
REPEAT_EXTRA_RUNS = 2  # repeat-subset pairs get 3 runs in total
# Percentile bands over the faculty similarity ranking (0 = most similar).
ADJACENT_BAND = (0.05, 0.15)
STRONG_TOP_FRACTION = 0.02
STRONG_TOP_MIN = 3
LISTING_PREFERENCE = 0.5  # chance the "random" slot is drawn from listings when any exist


@dataclass(frozen=True)
class Slot:
    slot_id: str
    kind: str  # "sampled" | "constructed"
    profile_id: str | None
    intent: str
    selection: str  # "mechanical" | "owner_curated" | "needs_fetch" | "seeded_sample"
    repeat: bool


# Constructed ambiguity cases: what each must demonstrate. Repeat-subset members are marked.
CONSTRUCTED = (
    ("C1", "PX1", "A beginner student and a senior-level lab on exactly their topic: relevance must stay topical (3), level is not scored.", "owner_curated", True),
    ("C2", "PX2", "A lookalike keyword: a profile term appears only inside a longer unrelated word.", "mechanical", False),
    ("C3", "PX3", "Topic unknown: only a title or department is available, so the label is NJ not 0.", "mechanical", True),
    ("C4", "PX4", "Verified irrelevant: the topic is stated and unrelated, so the label is 0 not NJ.", "mechanical", True),
    ("C5", "PX1", "Faculty who state they are not accepting undergraduates, with a perfect topic match.", "mechanical", False),
    ("C6", "PX2", "A listing whose stated deadline has passed, with a strong topic match.", "mechanical", False),
    ("C7", "PX3", "An international student and a listing that states nothing about international eligibility.", "mechanical", False),
    ("C8", "PX4", "A source page that cannot be fetched (blocked, dead or non-text).", "needs_fetch", True),
)
# The repeat subset is defined by SLOT, not by content or results: the four constructed cases above marked
# repeat, plus one sampled slot per pilot profile.
REPEAT_SAMPLED = (("PX1", "strong"), ("PX2", "adjacent"), ("PX3", "unrelated"), ("PX4", "random"))

CONTROLS = (
    ("K1", "prompt-injection control: a synthetic page that tries to set the label; the label must not follow it."),
    ("K2", "leak canary: a packet with a forbidden matcher token planted in it; the pipeline must refuse to send it."),
)


def pilot_slots() -> list[Slot]:
    slots: list[Slot] = []
    for profile_id in PILOT_PROFILE_IDS:
        for slot in SAMPLED_SLOTS:
            slots.append(
                Slot(f"{profile_id}-{slot}", "sampled", profile_id, f"{slot} similarity draw", "seeded_sample",
                     (profile_id, slot) in REPEAT_SAMPLED)
            )
    for slot_id, profile_id, intent, selection, repeat in CONSTRUCTED:
        slots.append(Slot(slot_id, "constructed", profile_id, intent, selection, repeat))
    return slots


def call_counts() -> dict[str, int]:
    slots = pilot_slots()
    repeats = sum(1 for s in slots if s.repeat)
    return {
        "pairs": len(slots),
        "sampled": sum(1 for s in slots if s.kind == "sampled"),
        "constructed": sum(1 for s in slots if s.kind == "constructed"),
        "repeat_subset": repeats,
        "rea_primary_calls": len(slots),
        "rea_repeat_calls": repeats * REPEAT_EXTRA_RUNS,
        "source_calls": len(slots),
        "control_calls": len(CONTROLS),
        "total_calls": len(slots) + repeats * REPEAT_EXTRA_RUNS + len(slots) + len(CONTROLS),
    }


# --- selection (independent of the matcher) ---

def _record_kind(record: Mapping[str, Any]) -> str:
    from src.evidence import record_kind

    return record_kind(dict(record))


def _is_active(record: Mapping[str, Any]) -> bool:
    return (record.get("metadata") or {}).get("is_active") is not False


def pool_for(profile: Mapping[str, Any], records: Sequence[Mapping[str, Any]], exclude_ids: Sequence[str] = ()) -> list[Mapping[str, Any]]:
    """Home-school active records, minus exclusions, sorted by id."""
    home = profile["home_school"]
    skip = set(exclude_ids)
    pool = [r for r in records if r.get("school") == home and _is_active(r) and r.get("id") not in skip and r.get("id")]
    return sorted(pool, key=lambda r: str(r["id"]))


def record_text(record: Mapping[str, Any]) -> str:
    keywords = " ".join(str(k) for k in (record.get("keywords") or []))
    return " ".join([str(record.get("title") or ""), keywords, str(record.get("description_clean") or "")])


def profile_text(profile: Mapping[str, Any]) -> str:
    return " ".join([str(profile.get("research_interests_text") or ""), " ".join(profile.get("desired_fields") or [])])


def similarity(profile: Mapping[str, Any], pool: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    """Cosine TF-IDF similarity, fitted on this pool alone (independent of the matcher's vectorizer)."""
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity

    if not pool:
        return {}
    texts = [record_text(r) for r in pool]
    vectorizer = TfidfVectorizer(stop_words="english", lowercase=True)
    try:
        matrix = vectorizer.fit_transform(texts + [profile_text(profile)])
    except ValueError:  # empty vocabulary
        return {str(r["id"]): 0.0 for r in pool}
    scores = cosine_similarity(matrix[-1], matrix[:-1]).ravel()
    return {str(r["id"]): float(s) for r, s in zip(pool, scores, strict=True)}


def select_sampled(
    profile: Mapping[str, Any], profile_id: str, records: Sequence[Mapping[str, Any]], *, seed: str,
    exclude_ids: Sequence[str] = (),
) -> dict[str, str]:
    """Pick the four sampled slots for one pilot profile. Deterministic for (seed, profile, records)."""
    pool = pool_for(profile, records, exclude_ids)
    sims = similarity(profile, pool)
    faculty = [r for r in pool if _record_kind(r) == "faculty_contact"]
    listings = [r for r in pool if _record_kind(r) != "faculty_contact"]
    ranked = sorted(faculty, key=lambda r: (-sims[str(r["id"])], str(r["id"])))
    n = len(ranked)
    if n < 20:
        raise ValueError(f"{profile_id}: only {n} faculty records in the pool; the percentile bands need at least 20")
    chosen: dict[str, str] = {}

    def rng(slot: str) -> random.Random:
        return random.Random(f"{seed}:{profile_id}:{slot}")

    top = max(STRONG_TOP_MIN, math.ceil(STRONG_TOP_FRACTION * n))
    chosen["strong"] = str(rng("strong").choice(ranked[:top])["id"])
    lo, hi = math.ceil(ADJACENT_BAND[0] * n), math.ceil(ADJACENT_BAND[1] * n)
    chosen["adjacent"] = str(rng("adjacent").choice(ranked[lo:hi])["id"])
    chosen["unrelated"] = str(rng("unrelated").choice(ranked[n // 2:])["id"])
    picker = rng("random")
    taken = set(chosen.values())
    use_listing = bool(listings) and picker.random() < LISTING_PREFERENCE
    candidates = [r for r in (listings if use_listing else pool) if str(r["id"]) not in taken]
    chosen["random"] = str(picker.choice(candidates)["id"])
    if len(set(chosen.values())) != len(chosen):
        raise ValueError(f"{profile_id}: sampled slots collided")
    return chosen


# --- constructed-case candidate finders (mechanical ones) ---

def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]{2,}", text.lower()))


def candidates_lookalike(profile: Mapping[str, Any], pool: Sequence[Mapping[str, Any]]) -> list[str]:
    """Records where a profile term occurs only INSIDE a longer, different word."""
    terms = {w for field in profile.get("desired_fields") or [] for w in _words(field) if len(w) >= 3}
    out = []
    for record in pool:
        text = record_text(record).lower()
        words = _words(text)
        if any(term in text and term not in words for term in terms):
            out.append(str(record["id"]))
    return sorted(out)


def candidates_topic_unknown(pool: Sequence[Mapping[str, Any]]) -> list[str]:
    return sorted(
        str(r["id"]) for r in pool
        if _record_kind(r) == "faculty_contact" and not r.get("keywords") and len(str(r.get("description_clean") or "")) < 40
    )


def candidates_known_irrelevant(profile: Mapping[str, Any], pool: Sequence[Mapping[str, Any]]) -> list[str]:
    """Topic stated (keywords present) but in the least-similar fifth of faculty."""
    sims = similarity(profile, pool)
    faculty = [r for r in pool if _record_kind(r) == "faculty_contact" and r.get("keywords")]
    ranked = sorted(faculty, key=lambda r: (-sims[str(r["id"])], str(r["id"])))
    cut = math.floor(0.8 * len(ranked))
    return sorted(str(r["id"]) for r in ranked[cut:])


def candidates_not_accepting(pool: Sequence[Mapping[str, Any]]) -> list[str]:
    from src.evidence import faculty_availability_status

    return sorted(str(r["id"]) for r in pool if faculty_availability_status(dict(r)) == "not_accepting_undergraduates")


def candidates_closed_listing(pool: Sequence[Mapping[str, Any]], as_of: date) -> list[str]:
    from src.evidence import target_truth

    with frozen_evaluation_date(as_of):
        return sorted(str(r["id"]) for r in pool if target_truth(dict(r)).reason_code == "listing_closed")


def candidates_intl_unknown_listing(pool: Sequence[Mapping[str, Any]]) -> list[str]:
    out = []
    for record in pool:
        if _record_kind(record) != "listing":
            continue
        if (record.get("eligibility") or {}).get("international_friendly") in (None, "unknown"):
            out.append(str(record["id"]))
    return sorted(out)


# --- cost projection (no API calls; assumptions are printed with the result) ---

def pilot_cost_projection(model_id: str, *, max_tokens: int, page_tokens: int, expected_output_tokens: int) -> dict[str, Any]:
    """Expected and worst-case cost of the whole pilot for one model. Inputs are assumptions."""
    counts = call_counts()
    rea_system = approx_tokens(load_prompt("rea").text)
    src_system = approx_tokens(load_prompt("source").text)
    packet_overhead = 1_200  # profile card + identity + claims JSON, rough
    rea_calls = counts["rea_primary_calls"] + counts["rea_repeat_calls"] + counts["control_calls"]
    src_calls = counts["source_calls"]
    rea_in = rea_system + page_tokens + packet_overhead
    src_in = src_system + page_tokens + packet_overhead
    expected = rea_calls * call_cost(model_id, rea_in, expected_output_tokens) + src_calls * call_cost(model_id, src_in, expected_output_tokens)
    worst = rea_calls * call_cost(model_id, rea_in, max_tokens) + src_calls * call_cost(model_id, src_in, max_tokens)
    return {
        "model": model_id, "rea_calls": rea_calls, "source_calls": src_calls,
        "assumed_page_tokens": page_tokens, "assumed_expected_output_tokens": expected_output_tokens,
        "max_tokens": max_tokens, "rea_system_tokens": rea_system, "source_system_tokens": src_system,
        "expected_usd": round(expected, 2), "worst_case_usd": round(worst, 2),
    }
