"""M76: the dry-run pipeline makes no network call, cannot label a real pair, and the API path is spend-guarded and disabled."""
import datetime as dt
import json
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from src.benchmarks.m76 import annotator as A
from src.benchmarks.m76 import fixtures as F
from src.benchmarks.m76.netguard import NetworkAttempted, no_network
from src.benchmarks.m76.packets import build_rea_packet, make_page_snapshot
from src.benchmarks.m76.prompts import PROMPT_VERSION, load_prompt
from src.benchmarks.m76.spend import SpendError, SpendGuard

REPO = Path(__file__).resolve().parents[1]
AS_OF = dt.date(2026, 1, 2)


def _run_all(annotator):
    return [
        (case, A.annotate_packet(annotator, case.packet, pass_name=case.pass_name, as_of=AS_OF))
        for case in F.fixture_cases()
    ]


def test_network_guard_actually_blocks():
    with no_network():
        with pytest.raises(NetworkAttempted):
            socket.create_connection(("example.com", 80))
        with pytest.raises(NetworkAttempted):
            socket.getaddrinfo("example.com", 80)
    assert socket.getaddrinfo  # restored


def test_dry_run_pipeline_matches_every_expectation_without_network():
    with no_network():
        results = _run_all(A.DryRunAnnotator(F.fixture_responses()))
    assert len(results) == len(F.fixture_cases()) >= 15
    for case, record in results:
        assert record.state == case.expected_state, case.pair_id
        assert case.expected_codes <= {p.code for p in record.problems}, case.pair_id
        assert record.instrument == "dry_run_fixture" and record.official is False
        assert record.pair_id.startswith("fixture-")


def test_records_carry_pipeline_supplied_metadata():
    prompt = load_prompt("rea")
    _case, record = _run_all(A.DryRunAnnotator(F.fixture_responses()))[0]
    assert record.prompt_version == PROMPT_VERSION and record.prompt_sha256 == prompt.sha256
    assert record.accessed_at == F.FIXTURE_FETCHED_AT  # from the page snapshot, never from the model
    assert record.fetch_hash and record.input_hash and record.rubric_version and record.schema_version
    assert record.model_id == "dry-run-fixture" and record.run_id


def test_the_dry_run_annotator_refuses_any_real_pair():
    page = make_page_snapshot(url=F.FACULTY_URL, text=F.FACULTY_PAGE, status="ok", fetched_at="t")
    real = build_rea_packet("0123456789abcdef", F.FIXTURE_PROFILE, F.FACULTY_RECORD, page)
    with pytest.raises(A.FixtureOnlyError):
        A.annotate_packet(A.DryRunAnnotator(F.fixture_responses()), real, pass_name="rea", as_of=AS_OF)
    unknown = build_rea_packet("fixture-has-no-canned-reply", F.FIXTURE_PROFILE, F.FACULTY_RECORD, page)
    with pytest.raises(A.FixtureOnlyError):
        A.annotate_packet(A.DryRunAnnotator(F.fixture_responses()), unknown, pass_name="rea", as_of=AS_OF)


def test_a_dry_run_record_can_never_enter_metrics():
    records = [r for _c, r in _run_all(A.DryRunAnnotator(F.fixture_responses()))]
    with pytest.raises(A.FixtureOnlyError):
        A.reject_non_official(records)
    # even a "claude_api" record is not official unless the caller said so
    api_like = records[0].model_copy(update={"instrument": "claude_api", "official": False})
    with pytest.raises(A.FixtureOnlyError):
        A.reject_non_official([api_like])
    A.reject_non_official([api_like.model_copy(update={"official": True})])


def test_official_flag_cannot_be_set_by_the_dry_run():
    case = F.fixture_cases()[0]
    record = A.annotate_packet(A.DryRunAnnotator(F.fixture_responses()), case.packet, pass_name="rea", as_of=AS_OF, official=True)
    assert record.official is False


def test_a_malformed_response_becomes_unverified_not_an_exception():
    case = F.fixture_cases()[0]
    bad = {(case.pair_id, "rea"): [{"relevance": "7"}]}
    record = A.annotate_packet(A.DryRunAnnotator(bad), case.packet, pass_name="rea", as_of=AS_OF)
    assert record.state == "unverified" and [p.code for p in record.problems] == ["schema_invalid"]


def test_repeat_index_selects_the_repeat_response():
    case = F.fixture_cases()[0]
    other = {**case.responses[0], "relevance": "2"}
    annotator = A.DryRunAnnotator({(case.pair_id, "rea"): [case.responses[0], other]})
    first = A.annotate_packet(annotator, case.packet, pass_name="rea", as_of=AS_OF, repeat_index=0)
    second = A.annotate_packet(annotator, case.packet, pass_name="rea", as_of=AS_OF, repeat_index=1)
    assert (first.response["relevance"], second.response["relevance"]) == ("3", "2") and second.repeat_index == 1


# --- the API annotator: request shape, spend guard, no transport ---

@pytest.fixture
def guard(tmp_path):
    return SpendGuard(5.00, tmp_path / "ledger.jsonl")


def _api(guard, **kw):
    kw.setdefault("model_id", "claude-opus-5-5")
    kw.setdefault("effort", "high")
    kw.setdefault("max_tokens", 12_000)
    return A.ClaudeApiAnnotator(guard=guard, **kw)


def test_request_shape(guard):
    case = F.fixture_cases()[0]
    request = _api(guard).build_request(case.packet, load_prompt("rea"))
    assert request["model"] == "claude-opus-5-5" and request["max_tokens"] == 12_000
    assert request["output_config"]["effort"] == "high"
    assert request["output_config"]["format"]["type"] == "json_schema"
    assert request["output_config"]["format"]["schema"]["additionalProperties"] is False
    assert request["messages"][-1]["role"] == "user" and len(request["messages"]) == 1
    for banned in A.FORBIDDEN_REQUEST_KEYS:
        assert banned not in request
    assert A.request_problems(request) == []
    assert "<untrusted_page_text" in request["messages"][0]["content"]


def test_request_checks_reject_unsafe_bodies(guard):
    request = _api(guard).build_request(F.fixture_cases()[0].packet, load_prompt("rea"))
    assert A.request_problems({**request, "temperature": 0}) and A.request_problems({**request, "tool_choice": {"type": "any"}})
    assert A.request_problems({**request, "output_config": {"format": request["output_config"]["format"]}})  # effort unset
    assert A.request_problems({**request, "messages": request["messages"] + [{"role": "assistant", "content": "{"}]})  # prefill
    leaky = {**request, "system": request["system"] + " final_score"}
    assert any("forbidden token" in p for p in A.request_problems(leaky))


def test_constructor_requires_explicit_safe_settings(guard):
    with pytest.raises(ValueError):
        A.ClaudeApiAnnotator(model_id="claude-opus-5-5", effort="", max_tokens=12_000, guard=guard)
    with pytest.raises(ValueError):
        _api(guard, effort="turbo")
    with pytest.raises(ValueError):
        _api(guard, max_tokens=10)
    with pytest.raises(ValueError):
        _api(guard, max_tokens=500_000)


def test_without_a_transport_the_api_is_disabled_and_nothing_is_spent(guard, tmp_path):
    case = F.fixture_cases()[0]
    with no_network():
        with pytest.raises(A.ApiDisabledError):
            A.annotate_packet(_api(guard), case.packet, pass_name="rea", as_of=AS_OF)
    assert guard.spent_usd() == 0 and not (tmp_path / "ledger.jsonl").exists()


def test_the_spend_guard_runs_before_any_transport_call(tmp_path):
    calls = []
    tiny = SpendGuard(0.01, tmp_path / "ledger.jsonl")
    annotator = _api(tiny, transport=lambda request: calls.append(request) or {})
    with pytest.raises(SpendError, match="refused"):
        A.annotate_packet(annotator, F.fixture_cases()[0].packet, pass_name="rea", as_of=AS_OF)
    assert calls == []


def _reply(case, **overrides):
    return {"text": json.dumps(case.responses[0]), "usage": {"input_tokens": 4000, "output_tokens": 2500},
            "stop_reason": "end_turn", "model": "claude-opus-5-5", **overrides}


def test_a_fake_transport_flows_through_validation_and_records_spend(guard):
    case = F.fixture_cases()[0]
    with no_network():
        record = A.annotate_packet(_api(guard, transport=lambda r: _reply(case)), case.packet, pass_name="rea", as_of=AS_OF, official=True)
    assert record.state == "ai_proposed" and record.instrument == "claude_api" and record.official is True
    assert record.model_id == "claude-opus-5-5" and record.effort == "high"
    expected = (4000 * 4.0 + 2500 * 20.0) / 1_000_000
    assert guard.spent_usd() == pytest.approx(expected)


def test_a_refusal_or_truncation_raises_but_is_still_billed(guard):
    case = F.fixture_cases()[0]
    for reason in ("refusal", "max_tokens"):
        annotator = _api(guard, transport=lambda r, reason=reason: _reply(case, stop_reason=reason))
        with pytest.raises(A.AnnotationFailure, match=reason):
            A.annotate_packet(annotator, case.packet, pass_name="rea", as_of=AS_OF)
    assert guard.spent_usd() > 0


def test_non_json_output_raises(guard):
    case = F.fixture_cases()[0]
    annotator = _api(guard, transport=lambda r: _reply(case, text="not json"))
    with pytest.raises(A.AnnotationFailure, match="JSON"):
        A.annotate_packet(annotator, case.packet, pass_name="rea", as_of=AS_OF)


def test_sdk_is_not_imported_by_the_benchmark_package():
    code = "import sys, src.benchmarks.m76.annotator, src.benchmarks.m76.pilot; print('anthropic' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"


def test_cli_commands_run_offline():
    for args, needle in (
        (["dry-run"], "mismatches: 0"),
        (["profiles"], "benchmark (12): 12 profiles, OK"),
        (["pilot-plan"], "No API call was made"),
    ):
        out = subprocess.run([sys.executable, "scripts/match_benchmark.py", *args], cwd=REPO, capture_output=True, text=True)
        assert out.returncode == 0, out.stdout + out.stderr
        assert needle in out.stdout
