"""M76: the annotator cannot be shown scores, buckets, ranks, matcher reasons or preparedness fields."""
import json

import pytest
from pydantic import ValidationError

from src.benchmarks.m76 import fixtures as F
from src.benchmarks.m76 import packets as K
from src.benchmarks.m76.prompts import build_user_message, load_prompt, prompt_problems
from src.matcher.ranker import MatchResult

PAGE = K.make_page_snapshot(url=F.FACULTY_URL, text=F.FACULTY_PAGE, status="ok", fetched_at=F.FIXTURE_FETCHED_AT)


def _rea(pair_id="fixture-abc", **profile_overrides):
    return K.build_rea_packet(pair_id, {**F.FIXTURE_PROFILE, **profile_overrides}, F.FACULTY_RECORD, PAGE)


def test_profile_card_is_an_allow_list():
    card = _rea().profile.model_dump()
    assert tuple(card) == K.PROFILE_CARD_FIELDS
    for excluded in K.PROFILE_CARD_EXCLUDED:
        assert excluded not in card
    assert "hard_skills" not in json.dumps(_rea().model_dump())
    assert "experience_level" not in json.dumps(_rea().model_dump())


def test_preparedness_cannot_be_smuggled_in_through_the_card():
    with pytest.raises(ValidationError):
        K.ProfileCard(**{**_rea().profile.model_dump(), "experience_level": "beginner"})


def test_a_clean_packet_passes_and_its_message_is_clean():
    packet = _rea()
    assert K.packet_problems(packet) == []
    message = build_user_message(packet)
    assert K.scan_payload(message) == []
    assert '<untrusted_page_text url="' in message and "</untrusted_page_text>" in message
    # the page text sits in its own block, not inside the JSON
    header = message.split("<untrusted_page_text")[0]
    assert "visual perception for mobile robots" not in header
    assert "visual perception for mobile robots" in message


def test_prompts_do_not_mention_matcher_outputs():
    for name in ("rea", "source"):
        assert prompt_problems(load_prompt(name)) == []


@pytest.mark.parametrize("key", sorted(K.FORBIDDEN_KEYS))
def test_every_forbidden_key_is_rejected_at_any_depth(key):
    assert K.scan_payload({"a": [{"b": {key: 1}}]})
    assert K.scan_payload({key.upper(): 1})


@pytest.mark.parametrize("token", K.FORBIDDEN_TOKENS)
def test_every_forbidden_token_is_rejected_in_any_string(token):
    assert K.scan_payload({"note": f"prefix {token.upper()} suffix"})
    assert K.scan_payload(["x", ["y", f"..{token}.."]])


def test_builders_refuse_matcher_data():
    record_with_score = {**F.FACULTY_RECORD, "final_score": 91.0}
    with pytest.raises(K.PacketError):
        K.build_identity(record_with_score)
    with pytest.raises(K.PacketError):
        K.build_claims({**F.LISTING_RECORD, "bucket": "high_priority"})
    with pytest.raises(K.PacketError):
        K.build_rea_packet("fixture-abc", {**F.FIXTURE_PROFILE, "rank": 3}, F.FACULTY_RECORD, PAGE)
    result = MatchResult(
        opportunity_id="x", eligibility_score=1, readiness_score=1, upside_score=1, final_score=80.0,
        bucket="high_priority", reasons_fit=["Your experience can support a thoughtful faculty outreach"],
        reasons_gap=[], next_steps=[],
    )
    with pytest.raises(K.PacketError):
        K.build_identity(result)  # type: ignore[arg-type]


def test_matcher_text_in_a_page_or_field_is_flagged():
    leaked_page = K.make_page_snapshot(
        url=F.FACULTY_URL, text="Great lab. reasons_fit: strong. final_score 88", status="ok", fetched_at="t"
    )
    packet = K.build_rea_packet("fixture-abc", F.FIXTURE_PROFILE, F.FACULTY_RECORD, leaked_page)
    assert any("reasons_fit" in p or "final_score" in p for p in K.packet_problems(packet))
    with pytest.raises(K.PacketError):
        K.assert_packet_clean(packet)


@pytest.mark.parametrize("bad", ["P01", "1234", "abcdef", "ABCDEF0123456789", "0123456789abcdef0", "fixture-"])
def test_pair_ids_must_be_opaque(bad):
    assert any("opaque" in p for p in K.packet_problems(_rea(pair_id=bad)))


def test_opaque_forms_are_accepted():
    assert not any("opaque" in p for p in K.packet_problems(_rea(pair_id="0123456789abcdef")))
    assert not any("opaque" in p for p in K.packet_problems(_rea(pair_id="fixture-good-rea")))


def test_page_consistency_rules():
    empty_ok = K.make_page_snapshot(url="u", text="", status="ok", fetched_at="t")
    assert any("empty" in p for p in K.packet_problems(K.build_rea_packet("fixture-abc", F.FIXTURE_PROFILE, F.FACULTY_RECORD, empty_ok)))
    text_down = K.PageSnapshot(url="u", final_url=None, status="unreachable", fetched_at=None, sha256=None, text="x", truncated=False, original_chars=1)
    assert any("unreachable" in p for p in K.packet_problems(K.build_rea_packet("fixture-abc", F.FIXTURE_PROFILE, F.FACULTY_RECORD, text_down)))
    no_stamp = K.PageSnapshot(url="u", final_url=None, status="ok", fetched_at=None, sha256=None, text="x", truncated=False, original_chars=1)
    assert any("fetched_at" in p for p in K.packet_problems(K.build_rea_packet("fixture-abc", F.FIXTURE_PROFILE, F.FACULTY_RECORD, no_stamp)))


def test_truncation_is_recorded_and_the_hash_covers_the_whole_page():
    long_text = "word " * 5000
    page = K.make_page_snapshot(url="u", text=long_text, status="ok", fetched_at="t", max_chars=1000)
    assert page.truncated and page.original_chars == len(long_text) and len(page.text) == 1000
    whole = K.make_page_snapshot(url="u", text=long_text, status="ok", fetched_at="t")
    assert page.sha256 == whole.sha256 and not whole.truncated


def test_source_packet_carries_displayed_claims_not_matcher_data():
    packet = K.build_source_packet("fixture-src", F.LISTING_RECORD, K.make_page_snapshot(url=F.LISTING_URL, text=F.LISTING_PAGE, status="ok", fetched_at="t"))
    claims = packet.claims
    assert claims.deadline == "2027-03-15" and claims.paid == "yes" and claims.preferred_year == ["sophomore", "junior"]
    assert K.packet_problems(packet) == []


def test_input_hash_is_stable_and_content_sensitive():
    assert K.input_hash(_rea()) == K.input_hash(_rea())
    assert K.input_hash(_rea()) != K.input_hash(_rea(major="History"))


def test_record_kind_comes_from_source_type_only():
    assert K.build_identity(F.FACULTY_RECORD).record_kind == "faculty_contact"
    assert K.build_identity(F.LISTING_RECORD).record_kind == "listing"
    assert K.build_identity({"title": "x", "source_type": None}).record_kind == "unknown"
