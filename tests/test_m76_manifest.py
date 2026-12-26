"""M76: the reproducibility manifest is deterministic, public-safe and refuses unreproducible conditions."""
import datetime as dt
import json

import pytest

from src.benchmarks.m76 import manifest as M
from src.matcher import config

AS_OF = dt.date(2026, 10, 14)


@pytest.fixture
def shards(tmp_path):
    d = tmp_path / "shards"
    d.mkdir()
    (d / "alpha.json").write_text('[{"id": "a"}]', encoding="utf-8")
    (d / "beta.json").write_text('[{"id": "b"}]', encoding="utf-8")
    return d


def _build(shards, **kw):
    kw.setdefault("env", {})
    kw.setdefault("generated_at", "2026-10-14T00:00:00+00:00")
    return M.build_manifest(as_of=AS_OF, shards_dir=shards, **kw)


def test_same_inputs_give_the_same_hash_regardless_of_generation_time(shards):
    a = _build(shards, generated_at="2026-10-14T00:00:00+00:00")
    b = _build(shards, generated_at="2031-01-01T09:09:09+00:00")
    assert a["manifest_sha256"] == b["manifest_sha256"]
    assert a["generated_at"] != b["generated_at"]


def test_hash_covers_the_inputs_that_decide_a_ranking(shards):
    base = _build(shards)["manifest_sha256"]
    assert M.build_manifest(as_of=dt.date(2026, 10, 15), shards_dir=shards, env={})["manifest_sha256"] != base
    (shards / "beta.json").write_text('[{"id": "changed"}]', encoding="utf-8")
    assert _build(shards)["manifest_sha256"] != base


def test_shard_digest_is_order_and_name_sensitive(shards, tmp_path):
    d1 = M.shard_digest(shards)
    other = tmp_path / "other"
    other.mkdir()
    (other / "alpha.json").write_text('[{"id": "a"}]', encoding="utf-8")
    (other / "gamma.json").write_text('[{"id": "b"}]', encoding="utf-8")  # same bytes, different name
    assert d1["file_count"] == 2
    assert M.shard_digest(other)["sha256"] != d1["sha256"]


def test_evicted_shards_are_refused_not_read(shards, monkeypatch):
    monkeypatch.setattr(M, "is_dataless", lambda p: p.name == "beta.json")
    with pytest.raises(M.ManifestError, match="evicted"):
        M.shard_digest(shards)


def test_ofe_overrides_are_refused_unless_allowed_and_then_recorded(shards):
    with pytest.raises(M.ManifestError, match="OFE_W_ELIG"):
        _build(shards, env={"OFE_W_ELIG": "0.9", "PATH": "/bin"})
    recorded = _build(shards, env={"OFE_W_ELIG": "0.9"}, allow_env=True)
    assert recorded["environment"]["ofe_overrides"] == {"OFE_W_ELIG": "0.9"}
    assert recorded["manifest_sha256"] != _build(shards)["manifest_sha256"]


def test_matcher_and_release_facts_come_from_the_code(shards):
    m = _build(shards)
    assert m["matcher"]["matcher_version"] == config.MATCHER_VERSION
    assert m["matcher"]["high_priority_target_count"] == config.HIGH_PRIORITY_TARGET_COUNT == 20
    assert m["release_scope"]["match_ai_refine"] is False  # production serves the deterministic ranker
    assert m["run_settings"] == {
        "responsiveness": None, "min_match_threshold": 0, "llm_rerank": False,
        "ranking_entry_point": "src.matcher.ranker.rank_all",
    }
    assert m["as_of"] == "2026-10-14"
    assert set(m["environment"]["packages"]) >= {"scikit-learn", "numpy", "pydantic"}


def test_manifest_is_public_safe(shards):
    m = _build(shards)
    M.assert_public_safe(m)
    text = json.dumps(m)
    for forbidden in ("pair_id", "opportunity_id", "labels", '"seed"'):
        assert forbidden not in text
    for bad in ({**m, "labels": []}, {**m, "pairs": []}):
        with pytest.raises(M.ManifestError):
            M.assert_public_safe(bad)
    with pytest.raises(M.ManifestError):
        M.assert_public_safe({**m, "inputs": {"seed": "x"}})


def test_seed_commitment_hides_the_seed_but_verifies_it():
    commitment = M.seed_commitment("m76-v1", "secret-key")
    assert commitment == M.seed_commitment("m76-v1", "secret-key")
    assert commitment != M.seed_commitment("m76-v2", "secret-key")
    assert commitment != M.seed_commitment("m76-v1", "other-key")
    assert "m76-v1" not in commitment


def test_a_dirty_tree_cannot_be_frozen(shards):
    clean = {"code": {"dirty": False}}
    dirty = {"code": {"dirty": True}}
    M.require_clean_tree(clean)
    with pytest.raises(M.ManifestError, match="dirty"):
        M.require_clean_tree(dirty)


def test_profiles_hash_tracks_the_profile_file(shards, tmp_path):
    p1 = tmp_path / "p1.json"
    p1.write_text('{"profiles": []}', encoding="utf-8")
    p2 = tmp_path / "p2.json"
    p2.write_text('{"profiles": [1]}', encoding="utf-8")
    a = M.build_manifest(as_of=AS_OF, shards_dir=shards, profiles_path=p1, env={})
    b = M.build_manifest(as_of=AS_OF, shards_dir=shards, profiles_path=p2, env={})
    assert a["inputs"]["profiles_sha256"] != b["inputs"]["profiles_sha256"]
    assert a["manifest_sha256"] != b["manifest_sha256"]


def test_no_shards_mode_records_that_the_digest_was_skipped():
    m = M.build_manifest(as_of=AS_OF, shards_dir=None, env={}, generated_at="x")
    assert m["inputs"]["shards"] is None
