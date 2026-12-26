"""M76: the spend guard refuses any call whose worst case could pass the explicit limit."""
import json
import math

import pytest

from src.benchmarks.m76 import spend as S


def test_a_positive_finite_limit_is_required(tmp_path):
    for bad in (0, -1, float("nan"), float("inf"), None, "5"):
        with pytest.raises(S.SpendError):
            S.SpendGuard(bad, tmp_path / "l.jsonl")  # type: ignore[arg-type]


def test_worst_case_uses_the_full_max_tokens_as_output(tmp_path):
    g = S.SpendGuard(10, tmp_path / "l.jsonl")
    assert g.worst_case_usd("claude-opus-5-5", 10_000, 12_000) == pytest.approx((10_000 * 4 + 12_000 * 20) / 1e6)


def test_calls_are_refused_when_spent_plus_worst_case_exceeds_the_limit(tmp_path):
    g = S.SpendGuard(0.50, tmp_path / "l.jsonl")
    worst = g.authorize("claude-opus-5-5", 10_000, 12_000)  # 0.28
    assert worst == pytest.approx(0.28)
    g.record("claude-opus-5-5", 10_000, 12_000)
    with pytest.raises(S.SpendError, match="refused"):
        g.authorize("claude-opus-5-5", 10_000, 12_000)  # 0.28 + 0.28 > 0.50


def test_the_ledger_persists_across_instances(tmp_path):
    path = tmp_path / "l.jsonl"
    S.SpendGuard(1.0, path).record("claude-sonnet-5-5", 100_000, 50_000, label="a")
    again = S.SpendGuard(1.0, path)
    assert again.spent_usd() == pytest.approx((100_000 * 2 + 50_000 * 10) / 1e6)
    assert json.loads(path.read_text().splitlines()[0])["label"] == "a"


def test_exceeding_the_limit_writes_a_stop_marker_that_blocks_further_calls(tmp_path):
    g = S.SpendGuard(0.01, tmp_path / "l.jsonl")
    g.record("claude-opus-5-5", 100_000, 100_000)  # far over the limit
    assert g.stop_marker.exists()
    with pytest.raises(S.SpendError, match="stop marker"):
        g.authorize("claude-haiku-5-5", 1, 1)
    # a fresh guard sees the marker too
    with pytest.raises(S.SpendError, match="stop marker"):
        S.SpendGuard(100.0, tmp_path / "l.jsonl").authorize("claude-haiku-5-5", 1, 1)


def test_an_unknown_model_has_no_price_and_is_refused(tmp_path):
    g = S.SpendGuard(1.0, tmp_path / "l.jsonl")
    with pytest.raises(S.SpendError, match="no price"):
        g.authorize("claude-unknown", 1, 1)
    with pytest.raises(S.SpendError, match="no price"):
        S.call_cost("claude-unknown", 1, 1)


def test_token_estimate_is_conservative():
    text = "a" * 7000
    assert S.approx_tokens(text) == math.ceil(7000 / 3.5) == 2000


def test_estimates_scale_and_carry_the_price_date():
    est = S.estimate_run(model="claude-opus-5-5", calls=10, system_tokens=2000, packet_tokens=8000, output_tokens=6000)
    assert est["usd_per_call"] == pytest.approx((10_000 * 4 + 6_000 * 20) / 1e6, abs=1e-4)
    assert est["usd_total"] == pytest.approx(est["usd_per_call"] * 10, abs=0.01)
    assert "verify" in est["prices_as_of"]
    cheaper = S.estimate_run(model="claude-sonnet-5-5", calls=10, system_tokens=2000, packet_tokens=8000, output_tokens=6000)
    assert cheaper["usd_total"] < est["usd_total"]


def test_price_table_is_complete_for_the_candidate_models():
    assert {"claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-1"} <= set(S.PRICES)
    assert all(p_in > 0 and p_out > p_in for p_in, p_out in S.PRICES.values())
