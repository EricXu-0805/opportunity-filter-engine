"""M76: the documentation keeps the official scope, the deviations and the honest 'nothing has run' status."""
from pathlib import Path

import pytest

DOCS = Path(__file__).resolve().parents[1] / "docs" / "m76"


def _text(name):
    return (DOCS / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("name", ["PROJECT_LOG.md", "EVALUATION_PROTOCOL.md", "RESULTS.md", "PILOT_RUNBOOK.md"])
def test_documents_exist(name):
    assert (DOCS / name).stat().st_size > 500


def test_official_requirements_are_preserved_in_the_protocol():
    text = _text("EVALUATION_PROTOCOL.md")
    for phrase in (
        "scripts/match_benchmark.py", "10–12 synthetic student profiles", "About 450 labeled", "Eric annotates CS/ECE",
        "independently blind-annotates 20%", "private spreadsheet", "production baseline before implementation",
    ):
        assert phrase in text, phrase


def test_deviations_are_recorded_in_both_documents():
    protocol, log = _text("EVALUATION_PROTOCOL.md"), _text("PROJECT_LOG.md")
    for dv in ("DV-001", "DV-002", "DV-003"):
        assert dv in protocol and dv in log
    assert "never labeled inter-rater" in log or "none of the substitutes is called inter-rater" in protocol.lower()


def test_three_tiers_label_states_and_agreement_kinds_are_documented():
    protocol = _text("EVALUATION_PROTOCOL.md")
    for term in ("LLM-judged", "Human-reviewed", "Human-only", "ai_proposed", "unverified", "human_independent",
                 "human_verified", "human_corrected", "AI–human agreement", "Intra-rater", "AI–AI consistency"):
        assert term in protocol, term
    assert "never presented as independent human ground truth" in protocol


def test_simplifications_are_recorded():
    log, protocol = _text("PROJECT_LOG.md"), _text("EVALUATION_PROTOCOL.md")
    assert "predefined repeat subset" in log and "not three runs per pair" in log
    assert "prediction-powered inference" in log and "prediction-powered inference" in protocol
    assert "Eric" in log and "do not need Eric's approval" in log


def test_results_document_does_not_claim_results():
    text = _text("RESULTS.md")
    assert "No benchmark result exists yet" in text
    assert text.count("not run") >= 4
    assert "ground truth" in text


def test_runbook_names_the_owner_steps_and_the_spend_layers():
    text = _text("PILOT_RUNBOOK.md")
    for phrase in ("M76_PRIVATE_DIR", "provider-side spend limit", "SpendGuard", "iCloud", "Python 3.11", "66"):
        assert phrase in text, phrase


def test_documented_pilot_counts_match_the_code():
    from src.benchmarks.m76 import pilot

    counts = pilot.call_counts()
    assert counts["total_calls"] == 66 and counts["pairs"] == 24 and counts["repeat_subset"] == 8
    assert "total pilot calls 66" in _text("PROJECT_LOG.md") and "= 66" in _text("EVALUATION_PROTOCOL.md")
