"""M76: blind sheets show no matcher information, use the shared vocabulary, and hold human evidence to the same standard."""
import csv
import io
from pathlib import Path

import pytest

from src.benchmarks.m76 import annotation_schema as S
from src.benchmarks.m76 import fixtures as F
from src.benchmarks.m76 import sheets as H
from src.benchmarks.m76.packets import (
    FORBIDDEN_KEYS,
    build_rea_packet,
    build_source_packet,
    make_page_snapshot,
    scan_payload,
)

REPO = Path(__file__).resolve().parents[1]
TEMPLATES = REPO / "docs" / "m76" / "templates"


def _packets(n=12):
    page = make_page_snapshot(url=F.FACULTY_URL, text=F.FACULTY_PAGE, status="ok", fetched_at=F.FIXTURE_FETCHED_AT)
    return [build_rea_packet(f"fixture-pair-{i:02d}", F.FIXTURE_PROFILE, F.FACULTY_RECORD, page) for i in range(n)]


def test_templates_are_header_only_and_match_the_code():
    for name, columns in (("blind_sheet_template.csv", H.RELEVANCE_SHEET_COLUMNS), ("source_sheet_template.csv", H.SOURCE_SHEET_COLUMNS)):
        text = (TEMPLATES / name).read_text(encoding="utf-8")
        assert text == H.header_csv(columns)
        assert len(text.strip().splitlines()) == 1


def test_no_column_could_carry_matcher_information():
    for columns in (H.RELEVANCE_SHEET_COLUMNS, H.SOURCE_SHEET_COLUMNS):
        assert not {c.lower() for c in columns} & FORBIDDEN_KEYS
        assert scan_payload(list(columns)) == []
        assert len(set(columns)) == len(columns)


def test_preparedness_fields_are_not_on_the_sheet():
    joined = " ".join(H.RELEVANCE_SHEET_COLUMNS).lower()
    for field in ("skill", "experience", "resume", "gpa"):
        assert field not in joined


def test_rows_contain_context_only_and_empty_label_columns():
    row = H.relevance_row(_packets(1)[0])
    assert tuple(row) == H.RELEVANCE_SHEET_COLUMNS
    assert all(row[c] == "" for c in H.LABEL_COLUMNS)
    assert row["profile_international"] == "yes" and row["opp_record_kind"] == "faculty_contact"


def test_blind_rows_are_shuffled_by_seed_and_scanned():
    packets = _packets()
    a = H.blind_relevance_rows(packets, shuffle_seed="seed-1")
    assert a == H.blind_relevance_rows(packets, shuffle_seed="seed-1")
    assert [r["pair_id"] for r in a] != [r["pair_id"] for r in H.blind_relevance_rows(packets, shuffle_seed="seed-2")]
    assert [r["pair_id"] for r in a] != sorted(r["pair_id"] for r in a)
    assert sorted(r["pair_id"] for r in a) == sorted(p.pair_id for p in packets)


def test_a_row_with_leaked_text_is_refused():
    packet = _packets(1)[0]
    bad = packet.model_copy(update={"opportunity": packet.opportunity.model_copy(update={"title": "Lab (final_score 90)"})})
    with pytest.raises(ValueError, match="leaks"):
        H.blind_relevance_rows([bad], shuffle_seed="s")


def test_source_row_shows_displayed_claims():
    packet = build_source_packet("fixture-src", F.LISTING_RECORD, make_page_snapshot(url=F.LISTING_URL, text=F.LISTING_PAGE, status="ok", fetched_at="t"))
    row = H.source_row(packet)
    assert tuple(row) == H.SOURCE_SHEET_COLUMNS
    assert row["displayed_deadline"] == "2027-03-15" and "international: yes" in row["displayed_eligibility_pay"]
    assert all(row[c] == "" for c in H.SOURCE_LABEL_COLUMNS)


def test_sheet_vocabulary_is_the_schema_vocabulary():
    assert H.ALLOWED_VALUES["rel"] == S.RELEVANCE and H.ALLOWED_VALUES["eligibility"] == S.ELIGIBILITY
    assert H.ALLOWED_VALUES["actionability"] == S.ACTIONABILITY and H.ALLOWED_VALUES["opportunity_kind"] == S.OPPORTUNITY_KIND
    assert H.ALLOWED_VALUES["overall"] == S.SOURCE_OVERALL and H.ALLOWED_VALUES["claim_contact"] == S.CLAIM_RESULTS
    assert set(H.ALLOWED_VALUES["nj_reason"]) == {""} | set(S.NJ_REASONS)


def _filled(packet, **overrides):
    row = H.relevance_row(packet)
    row.update(
        rel="3", opp_topic_summary="visual perception for mobile robots", rel_basis="source_page",
        eligibility="not_stated", opportunity_kind="faculty_exploration", actionability="act_with_caveat",
        evidence_quote="visual perception for mobile robots", evidence_url=F.FACULTY_URL,
        page_accessed_at=F.FIXTURE_FETCHED_AT, source_status="ok", domain_familiarity="4", time_spent_s="180",
    )
    row.update(overrides)
    return row


def test_a_complete_human_row_passes_and_human_evidence_is_checked_like_the_ais():
    packet = _packets(1)[0]
    packets = {packet.pair_id: packet}
    assert H.validate_returned_relevance_rows([_filled(packet)], packets) == []
    fabricated = _filled(packet, evidence_quote="pioneering deep learning for autonomous vehicles")
    assert any("not in the stored page text" in p for p in H.validate_returned_relevance_rows([fabricated], packets))
    wrong_url = _filled(packet, evidence_url="https://elsewhere.example.org/x")
    assert any("not in the snapshot" in p for p in H.validate_returned_relevance_rows([wrong_url], packets))


@pytest.mark.parametrize(
    "overrides, needle",
    [
        ({"rel": ""}, "rel is empty"),
        ({"rel": "4"}, "rel="),
        ({"opp_topic_summary": ""}, "needs opp_topic_summary"),
        ({"opp_topic_summary": "x" * 130}, "over 120"),
        ({"rel": "NJ", "opp_topic_summary": "", "nj_reason": ""}, "needs nj_reason"),
        ({"eligibility": "maybe"}, "eligibility="),
        ({"eligibility": "ineligible_stated"}, "needs reasons"),
        ({"eligibility_reasons": "major; astrology"}, "unknown eligibility_reasons"),
        ({"evidence_quote": "", "evidence_url": ""}, "needs evidence_quote"),
        ({"domain_familiarity": "9"}, "domain_familiarity"),
        ({"source_status": "mostly-ok"}, "source_status"),
    ],
)
def test_human_rows_are_validated(overrides, needle):
    packet = _packets(1)[0]
    problems = H.validate_returned_relevance_rows([_filled(packet, **overrides)], {packet.pair_id: packet})
    assert any(needle in p for p in problems), problems


def test_a_not_judgeable_row_needs_no_evidence_quote():
    packet = _packets(1)[0]
    row = _filled(packet, rel="NJ", nj_reason="topic_unknown", opp_topic_summary="", evidence_quote="", evidence_url="")
    assert H.validate_returned_relevance_rows([row], {packet.pair_id: packet}) == []


def test_public_template_writer_writes_only_a_header(tmp_path):
    out = tmp_path / "t.csv"
    H.write_public_template(out, H.RELEVANCE_SHEET_COLUMNS)
    rows = list(csv.reader(io.StringIO(out.read_text())))
    assert len(rows) == 1 and tuple(rows[0]) == H.RELEVANCE_SHEET_COLUMNS
