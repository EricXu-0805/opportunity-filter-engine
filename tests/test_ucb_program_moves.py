"""Berkeley program moves, including a second link found by the news crawl."""
import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from backend import data_loader
from backend.lib.school_coverage import browse_opportunities, countable_opportunities
from backend.routes import matches
from src import evidence
from src.collectors import ucb_campus as campus
from src.collectors import ucb_sources as registry
from src.program_windows import apply_program_window, reviewed_program_cutoff, reviewed_window
from src.reviewed_program_pairs import SURF, verified_pairs
from src.saved_searches.filter import matching_ids


def _entry(key):
    return next((s, p) for s, p in registry.iter_programs() if p["key"] == key)


def _legacy(key):
    source, spec = _entry(key)
    row = campus._normalize_program(source, {**spec, "url": spec["previous_url"]})
    row["metadata"]["last_verified"] = "2026-07-01T00:00:00"
    return row


def test_previous_campus_links_move_once_and_keep_identity_and_activity():
    moves = [(s, p) for s, p in registry.iter_programs() if p.get("previous_url")]
    assert len(moves) >= 24
    for source, spec in moves:
        assert spec["url"] in source["seeds"]
        assert spec["previous_url"] not in source["seeds"]
        row = _legacy(spec["key"])
        active = spec["key"] != "ours_newsletter"
        row["metadata"]["is_active"] = active
        original = row["id"], row["metadata"]["first_seen_at"]
        campus.apply_reviewed_program_move(row)
        assert row["url"] == row["source_url"] == row["application"]["application_url"] == spec["url"]
        assert (row["id"], row["metadata"]["first_seen_at"]) == original
        assert row["metadata"]["is_active"] is active
        assert row["metadata"]["last_verified"] is None
        assert row["metadata"]["seed_page_verified"] is False
        assert row["metadata"]["status"] == "unknown"
        prior = deepcopy(row)
        campus.apply_reviewed_program_move(row)
        assert row == prior
    assert _entry("cbe_dept")[1]["url"] == "https://chemistry.berkeley.edu/cbe-research"


@pytest.mark.parametrize(("path", "value"), [
    ("id", "another-record"), ("school", "another-campus"), ("source", "manual"),
    ("source_url", "https://example.edu/new"), ("url", "https://example.edu/new"),
    ("application.application_url", "https://example.edu/apply"), ("deadline", "2028-04-01"),
    ("metadata.status", "closed"), ("metadata.seed_page_verified", True),
    ("metadata.manually_reviewed", True), ("metadata.reference_only", True),
    ("metadata.discovered", True), ("metadata.collector_key", "stronach"),
    ("metadata.collector_source", "another_directory"),
])
def test_moved_page_does_not_overwrite_an_unrelated_record_or_newer_evidence(path, value):
    row = _legacy("surf")
    first, dot, field = path.partition(".")
    if dot:
        row[first][field] = value
    else:
        row[first] = value
    before = deepcopy(row)
    campus.apply_reviewed_program_move(row)
    assert row == before
    assert reviewed_window(row) is None


def _news():
    source = next(s for s in registry.UCB_SOURCES if s["source_name"] == "ucb_research_news")
    row = campus._normalize_discovered(source, "Summer Undergraduate Research Fellowships (SURF L&S)",
                                      "https://research.berkeley.edu/surf/", "")
    assert row["id"] == SURF.directory_id
    row["metadata"].update(is_active=True, discovered_page_verified=True)
    apply_program_window(row)
    return row


def test_saved_surf_discovery_follows_host_eligibility_only_on_the_reviewed_page():
    host = data_loader._sanitize_opportunity(_legacy("surf"))
    news = _news()
    news["metadata"]["inferred_fields"] = {"paid": "rule:llm_tagger"}
    news["paid"] = "yes"
    alias = data_loader._sanitize_opportunity(deepcopy(news))
    assert alias["id"] == SURF.directory_id
    assert alias["metadata"]["discovered"] and alias["source_type"] == "ucb_announcement"
    assert "paid" not in alias["metadata"].get("inferred_fields", {})
    for key in ("preferred_year", "min_gpa", "international_friendly", "citizenship_required"):
        assert alias["eligibility"][key] == host["eligibility"][key]
    for key in ("compensation_details", "paid", "opportunity_type"):
        assert alias[key] == host[key]
    for field in ("manually_reviewed", "discovered_page_verified"):
        protected = deepcopy(news)
        protected["metadata"][field] = not protected["metadata"][field]
        before = deepcopy(protected)
        campus.apply_reviewed_program_move(protected)
        assert protected == before
    news["eligibility"]["min_gpa"] = 3.5
    campus.apply_reviewed_program_move(news)
    assert news["eligibility"]["min_gpa"] == 3.5
    news = _news()
    news["url"] = "https://example.edu/another-program/"
    before = deepcopy(news)
    campus.apply_reviewed_program_move(news)
    assert news == before


@pytest.mark.parametrize("closed", [True, False])
@pytest.mark.parametrize("complete", [True, False])
def test_prior_discovery_cannot_take_the_id_of_a_later_registry_seed(monkeypatch, tmp_path, closed, complete):
    source, spec = _entry("surf")
    news = next(s for s in registry.UCB_SOURCES if s["source_name"] == "ucb_research_news")
    monkeypatch.setattr(registry, "UCB_SOURCES", [{**news, "programs": []}, {**source, "programs": [spec]}])

    def crawl(entry):
        item = _news()
        if closed:
            item["metadata"].update(status="closed", is_active=False)
        return ({spec["url"]: {"status": "closed" if closed else "unknown", "excerpt": ""}},
                [item] if entry["source_name"] == news["source_name"] else [],
                dict(live_pages_attempted=1, live_pages_loaded=1, seed_pages_expected=1, seed_pages_loaded=1,
                     seed_pages_failed=0, seed_page_errors=[], degraded_page_errors=[], crawl_complete=complete))

    monkeypatch.setattr(campus, "_crawl_source", crawl)
    rows, evidence_read = campus.fetch_and_normalize_with_evidence(deep=True, national=False)
    assert not evidence_read["crawl_errors"]
    assert [r["id"] for r in rows] == [SURF.host_id]
    assert rows[0]["metadata"]["seed_page_verified"]
    path = tmp_path / "campus.json"
    monkeypatch.setattr(campus, "PROCESSED_FILE", path)
    for had_bookmark in (True, False):
        old = [_legacy("surf")]
        if had_bookmark:
            old.append(_news())
        path.write_text(json.dumps(old))
        for _ in range(2):
            campus.merge_into_processed(
                deepcopy(rows), national=False,
                complete_recursive_sources=set(evidence_read["complete_recursive_sources"]),
                overlapping_discoveries=deepcopy(evidence_read["overlapping_discoveries"]),
            )
            saved = {r["id"]: r for r in json.loads(path.read_text())}
            assert set(saved) == {r["id"] for r in old}
            assert saved[SURF.host_id]["url"] == SURF.window.url
            if had_bookmark:
                meta = saved[SURF.directory_id]["metadata"]
                assert meta["is_active"] is not closed
                assert meta.get("deactivation_reason") != "absent_from_complete_recursive_crawl"
                assert meta["status"] == ("closed" if closed else "unknown")


def test_both_surf_bookmarks_resolve_while_browse_and_alerts_show_one():
    host = data_loader._sanitize_opportunity(_legacy("surf"))
    news = _news()
    rows = [news, host]
    assert browse_opportunities(rows) == countable_opportunities(rows) == [host]
    assert matching_ids(rows, {}) == [SURF.host_id]
    assert matching_ids(rows, {}, preferred_ids=[news["id"]]) == [news["id"]]
    assert SURF.reconcile_pending([news["id"]], news["source"]) == [news["id"]]
    assert SURF.reconcile_pending([news["id"], host["id"]], host["source"]) == [host["id"]]
    cards = {row["id"]: matches._match_card(row) for row in rows}
    assert set(cards) == set(SURF.ids)
    assert verified_pairs(cards, projected=True) == (SURF,)
    for card in cards.values():
        assert card["application_deadline_source_url"] == SURF.window.url
        assert card["application_closes_at"] == "2027-03-19T19:00:00+00:00"
    news["application"]["application_url"] = "https://example.edu/new"
    assert reviewed_program_cutoff(news) is None
    assert browse_opportunities(rows) == rows
    assert "application_closes_at" not in matches._match_card(news)


def test_surf_noon_pacific_closes_both_ids_even_inside_a_warm_cache(monkeypatch):
    rows = [data_loader._sanitize_opportunity(_legacy("surf")), _news()]
    noon = datetime(2027, 3, 19, 19, tzinfo=UTC)
    moment = noon - timedelta(seconds=1)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz)

    monkeypatch.setattr(evidence, "datetime", Clock)
    monkeypatch.setattr(matches.time, "time", lambda: moment.timestamp())
    monkeypatch.setattr(matches, "_active_corpus_identity", None)
    monkeypatch.setattr(matches, "_project_cutoffs", ())
    monkeypatch.setattr(matches, "_match_universe", None)
    monkeypatch.setattr(matches, "_match_snapshots", {})
    monkeypatch.setattr(matches, "_match_view_rows", {})
    matches._activate_corpus_generation(rows)
    assert matches.release_actionable_corpus(rows) == rows
    stamp = matches._ranked_with(None)
    moment = noon
    assert matches.release_actionable_corpus(rows) == []
    assert matches._ranked_with(None) != stamp


def test_no_invented_cutoff_time_or_unconfirmed_rose_hills_deadline():
    for key, deadline in (("amgen_scholars", "2027-02-01"), ("stronach", "2027-03-01")):
        row = data_loader._sanitize_opportunity(_legacy(key))
        assert row["deadline"] == deadline and not row["is_rolling"]
        assert reviewed_program_cutoff(row) is None
        assert "application_closes_at" not in matches._match_card(row)
        row["deadline"] = "2028-02-01"
        assert reviewed_window(row) is None
    amgen = data_loader._sanitize_opportunity(_legacy("amgen_scholars"))
    assert amgen["eligibility"]["min_gpa"] == 3.2
    assert amgen["eligibility"]["citizenship_required"] is False
    assert amgen["eligibility"]["international_friendly"] == "no"
    rose = _legacy("rose_hills")
    rose["eligibility"]["eligibility_text_raw"] = "Annual cycle — typically due February."
    campus.apply_reviewed_program_move(rose)
    assert rose["deadline"] is None and rose["eligibility"]["citizenship_required"] is True
    assert "February" not in rose["eligibility"]["eligibility_text_raw"]
