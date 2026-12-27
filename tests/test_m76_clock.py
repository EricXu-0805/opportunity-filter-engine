"""M76: the frozen evaluation date controls the ranking path and leaves production untouched."""
import datetime as dt
import importlib
import re
from collections import Counter
from pathlib import Path

import pytest

from src import evidence
from src.benchmarks.m76 import clock
from src.matcher import ranker

REPO = Path(__file__).resolve().parents[1]


def _profile():
    return {
        "year": "sophomore", "major": "CS", "home_school": "uiuc", "seeking_type": ["research"],
        "hard_skills": [{"name": "Python", "level": "experienced"}], "resume_ready": True,
        "experience_level": "some", "can_cold_email": True, "preferences": {"min_match_threshold": 0},
    }


def _opp(**overrides):
    return {
        "id": "opp-clock", "source_type": "campus_program", "school": "uiuc",
        "title": "Computer vision research", "opportunity_type": "research", "keywords": ["computer vision"],
        "paid": "yes", "on_campus": True,
        "eligibility": {"preferred_year": ["sophomore"], "majors": ["CS"], "skills_required": ["Python"],
                        "international_friendly": "yes"},
        "application": {"contact_method": "portal", "application_effort": "medium",
                        "application_url": "https://example.edu/apply"},
        "metadata": {"is_active": True}, **overrides,
    }


def test_dates_are_pinned_inside_and_restored_after():
    original_date = ranker.date
    original_today = evidence._today
    pinned = dt.date(2026, 3, 4)
    with clock.frozen_evaluation_date(pinned):
        assert ranker.date.today() == pinned
        assert evidence._today() == pinned
    assert ranker.date is original_date is dt.date
    assert evidence._today is original_today
    assert ranker.date.today() == dt.date.today()


def test_frozen_date_class_still_behaves_like_date():
    with clock.frozen_evaluation_date(dt.date(2026, 3, 4)):
        assert isinstance(dt.date(2026, 1, 1), ranker.date)
        assert ranker.date.fromisoformat("2026-03-10") > ranker.date.today()
        assert (ranker.date.fromisoformat("2026-03-10") - ranker.date.today()).days == 6


def test_reentry_is_refused_and_state_recovers_after_an_exception():
    with clock.frozen_evaluation_date(dt.date(2026, 3, 4)):
        with pytest.raises(clock.ClockError):
            with clock.frozen_evaluation_date(dt.date(2026, 3, 5)):
                pass
    with pytest.raises(RuntimeError):
        with clock.frozen_evaluation_date(dt.date(2026, 3, 4)):
            raise RuntimeError("boom")
    assert ranker.date is dt.date
    with clock.frozen_evaluation_date(dt.date(2026, 3, 6)):
        assert evidence._today() == dt.date(2026, 3, 6)


def test_rejects_datetimes_and_non_dates():
    with pytest.raises(clock.ClockError):
        with clock.frozen_evaluation_date(dt.datetime(2026, 3, 4)):
            pass
    with pytest.raises(clock.ClockError):
        with clock.frozen_evaluation_date("2026-03-04"):  # type: ignore[arg-type]
            pass


def test_the_ranker_result_follows_the_frozen_date_and_is_repeatable():
    deadline = "2026-06-01"
    corpus = [_opp(deadline=deadline)]
    with clock.frozen_evaluation_date(dt.date(2026, 5, 1)):
        before = ranker.rank_all(_profile(), corpus)
        before_again = ranker.rank_all(_profile(), corpus)
    with clock.frozen_evaluation_date(dt.date(2026, 7, 1)):
        after = ranker.rank_all(_profile(), corpus)
    assert [r.opportunity_id for r in before] == ["opp-clock"]
    assert [(r.opportunity_id, r.final_score) for r in before] == [(r.opportunity_id, r.final_score) for r in before_again]
    assert after == []  # a stated deadline that has passed closes the listing under the later pinned date


def test_deadline_countdown_reasons_follow_the_frozen_date():
    corpus = [_opp(deadline="2026-06-10")]
    with clock.frozen_evaluation_date(dt.date(2026, 6, 5)):
        near = ranker.rank_all(_profile(), corpus)[0]
    with clock.frozen_evaluation_date(dt.date(2026, 1, 5)):
        far = ranker.rank_all(_profile(), corpus)[0]
    assert (near.final_score, near.reasons_fit, near.next_steps) != (far.final_score, far.reasons_fit, far.next_steps)


# Every calendar read in the ranking path. A new one that clock.py does not patch would make a benchmark
# date-dependent without anyone noticing, so this list is exact: adding a read must update it deliberately.
EXPECTED_CLOCK_READS = Counter(
    {
        ("src/matcher/ranker.py", "date.today()"): 7,
        # its definition and two decision-relevant calls: target_truth's stated-deadline closure and
        # configured_note_window_passed (M90, #1128), both resolved through the patched module attribute
        ("src/evidence.py", "_today()"): 3,
        # _today's body, target_truth's exact program cutoff, and the seen_at metadata stamp
        ("src/evidence.py", "datetime.now("): 3,
        ("src/urap_windows.py", "datetime.now("): 1,  # window_phase's default now
        # an attempt stamp the collectors write, and two "not dated in the future" checks
        ("src/contact_instructions.py", "datetime.now("): 3,
        ("backend/lib/contact_visibility.py", "datetime.now("): 2,  # future-stamp refusal, default now
    }
)


def test_no_unpatched_calendar_reads_in_the_ranking_path():
    found = Counter()
    for rel, _line, text in clock.scan_clock_calls(REPO):
        match = re.search(r"date\.today\(\)|datetime\.utcnow\(|datetime\.now\(|time\.time\(\)|_today\(\)", text)
        found[(rel, match.group(0))] += 1
    assert found == EXPECTED_CLOCK_READS, found


def _configured_listing(note):
    """A config-built campus program row whose window is prose in metadata.deadline_note."""
    return _opp(
        id="opp-configured-note", source="uiuc_research_programs",
        metadata={"is_active": True, "deadline_note": note},
    )


def test_configured_note_window_follows_the_frozen_date():
    # M90 (#1128) added a second decision-relevant _today() read: once a configured program's note
    # dates are past, the served title stops claiming "(applications open)". The count guard above
    # cannot tell which read changed, so pin this one's behaviour at the grace boundary.
    from backend.lib import public_projection

    record = _configured_listing("Application deadline: February 14, 2026")
    assert evidence.configured_note_last_date(record) == dt.date(2026, 2, 14)
    original_today = evidence._today
    with clock.frozen_evaluation_date(dt.date(2026, 2, 15)):  # last date + one day of grace
        assert evidence.configured_note_window_passed(record) is False
    with clock.frozen_evaluation_date(dt.date(2026, 2, 16)):
        assert evidence.configured_note_window_passed(record) is True
    assert evidence._today is original_today
    # The served-title caller uses this same function, so the patch reaches it too.
    assert public_projection.configured_note_window_passed is evidence.configured_note_window_passed


def test_exact_instants_follow_the_frozen_date():
    from src import urap_windows

    frozen_modules = [importlib.import_module(name) for name in clock.DATETIME_PATCH_MODULES]
    window = {"status": "open", "deadline_at": "2026-11-20T12:00:00-08:00"}
    with clock.frozen_evaluation_date(dt.date(2026, 11, 19)):
        assert {m.datetime.now(dt.UTC) for m in frozen_modules} == {clock.frozen_instant(dt.date(2026, 11, 19))}
        assert all(isinstance(dt.datetime(2026, 1, 1), m.datetime) for m in frozen_modules)
        assert urap_windows.window_phase(window) == "open"
    with clock.frozen_evaluation_date(dt.date(2026, 11, 20)):  # a cutoff during the day has passed
        assert urap_windows.window_phase(window) == "closed"
    assert all(m.datetime is dt.datetime for m in frozen_modules)


def test_an_exact_program_cutoff_follows_the_frozen_date(monkeypatch):
    cutoff = dt.datetime(2027, 1, 12, 5, 59, tzinfo=dt.UTC)
    monkeypatch.setattr(evidence, "reviewed_program_cutoff", lambda record: cutoff)
    record = _opp(deadline="2027-01-11")
    with clock.frozen_evaluation_date(dt.date(2027, 1, 11)):
        assert evidence.target_truth(record).actionable
    with clock.frozen_evaluation_date(dt.date(2027, 1, 12)):
        assert not evidence.target_truth(record).actionable


def test_patch_targets_exist():

    for name in clock.DATE_PATCH_MODULES:
        assert importlib.import_module(name).date is dt.date
    for name in clock.DATETIME_PATCH_MODULES:
        assert importlib.import_module(name).datetime is dt.datetime
    for name, attr in clock.FUNCTION_PATCHES:
        assert callable(getattr(importlib.import_module(name), attr))


def test_nothing_outside_the_benchmark_imports_the_benchmark_package():
    offenders = []
    for root in ("backend", "src"):
        for path in (REPO / root).rglob("*.py"):
            rel = path.relative_to(REPO).as_posix()
            if rel.startswith("src/benchmarks/"):
                continue
            if "benchmarks.m76" in path.read_text(encoding="utf-8"):
                offenders.append(rel)
    assert offenders == []
