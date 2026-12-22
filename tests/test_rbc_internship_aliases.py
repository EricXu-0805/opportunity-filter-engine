"""One discovery result per verified pair of RBC channels, with both links intact."""
from copy import deepcopy

import pytest

from backend.lib.rbc_internships import distinct_jobs
from backend.lib.release_scope import release_visible_opportunity_by_id
from backend.lib.school_coverage import countable_opportunities
from backend.lib.target_actionability import actionable_opportunities, assert_target_actionable
from backend.routes import opportunities
from backend.routes.matches import release_actionable_corpus
from tests.test_match_consistency import snapshot_env  # noqa: F401


def listing(channel="rbcglobal1", suffix="", key="general"):
    url = f"https://rbc.wd3.myworkdayjobs.com/{channel}/job/TORONTO-Ontario-Canada/Quantitative-Risk_R-0000195404{suffix}"
    return {
        "id": f"simplify-intern-{key}", "source": "simplify_internships",
        "source_type": "internship", "opportunity_type": "internship",
        "organization": "Royal Bank of Canada", "title": "Quantitative Risk Intern",
        "location": "Toronto, ON, Canada", "posted_date": "2026-12-21",
        "url": url, "source_url": url, "application": {"application_url": url},
        "metadata": {"is_active": True, "simplify_id": key, "first_seen_at": key},
    }


def early():
    return listing("RBCEARLYTALENT1", "-1", "early")


@pytest.mark.parametrize("reverse", [True, False])
def test_discovery_uses_one_channel_but_both_saved_ids_remain_live(monkeypatch, reverse):
    main, alternate = listing(), early()
    rows = [alternate, main] if reverse else [main, alternate]
    prior = deepcopy(rows)
    lookup = {r["id"]: r for r in rows}
    monkeypatch.setattr(opportunities, "load_indexed_opportunities", lambda: (rows, lookup))
    assert countable_opportunities(rows) == [main]
    assert release_actionable_corpus(rows) == rows
    monkeypatch.setattr(opportunities, "load_opportunities", lambda: rows)
    assert opportunities.list_opportunities(limit=50, offset=0)["total"] == 1
    for row in rows:
        saved = release_visible_opportunity_by_id(lookup, row["id"])
        assert saved is row
        assert_target_actionable(saved)
        assert opportunities.get_similar_opportunities(row["id"], limit=5)["total"] == 0
    assert rows == prior


def test_discovery_falls_back_to_the_only_live_channel_without_reactivating_the_other():
    archived, current = listing(), early()
    archived["metadata"].update(is_active=False, deactivation_reason="expired")
    rows = [archived, current]
    prior = deepcopy(rows)
    assert distinct_jobs(actionable_opportunities(rows)) == [current]
    assert rows == prior


@pytest.mark.parametrize("field,other", [
    ("title", "Another role"), ("location", "Vancouver"), ("posted_date", "2026-12-14"),
    ("source", "manual"), ("organization", "Another bank"), ("duration", "Fall 2027"),
    ("application", {"application_url": "https://example.edu/"}), ("eligibility", {"min_gpa": 3.0}),
])
def test_discovery_preserves_disagreements(field, other):
    rows = [listing(), {**early(), field: other}]
    assert distinct_jobs(actionable_opportunities(rows)) == rows


@pytest.mark.parametrize("old,new", [
    ("RBCEARLYTALENT1", "rbcglobal1"), ("myworkdayjobs.com", "myworkdayjobs.com.example.org"),
    ("0000195404", "0000195405"), ("Quantitative-Risk", "Other-Role"), ("-1", "?view=1"),
])
def test_discovery_requires_both_known_channels_and_exact_job_path(old, new):
    main, alternate = listing(), early()
    url = alternate["url"].replace(old, new)
    alternate.update(source_url=url, url=url, application={"application_url": url})
    assert distinct_jobs(actionable_opportunities([main, alternate])) == [main, alternate]


def test_three_way_collision_is_not_automatically_resolved():
    rows = [listing(), early(), listing("RBCEARLYTALENT1", "-2", "third")]
    assert distinct_jobs(actionable_opportunities(rows)) == rows


@pytest.mark.parametrize("queue,expected", [
    (["early"], "early"), (["general"], "general"), (["early", "general"], "general"),
])
@pytest.mark.parametrize("refresh", [False, True])
def test_old_digest_keeps_one_of_its_original_links(monkeypatch, queue, expected, refresh):
    from tests.test_saved_search_digest import AUTH, _Nights, client

    nights = _Nights(monkeypatch, corpus=[early(), listing()])
    ids = [f"simplify-intern-{key}" for key in queue]
    nights.row.update(last_result_ids=ids, last_run_at="2026-09-30", new_match_ids=ids)
    if refresh:
        nights.night()
        assert nights.refreshes[0]["new_matches"] == 0
    else:
        assert client.get("/api/cron/saved-searches/digest", headers=AUTH).status_code == 200
    assert nights.mailed() == [[f"simplify-intern-{expected}"]]
    assert nights.row["new_match_ids"] == []


def test_new_digest_announces_once_and_survives_a_channel_disappearing(monkeypatch):
    from tests.test_saved_search_digest import _night_opp, _Nights

    baseline = _night_opp("previous")
    nights = _Nights(monkeypatch, corpus=[baseline])
    nights.night()
    nights.night(corpus=[baseline, early(), listing()])
    assert nights.refreshes[-1]["new_matches"] == 1
    assert nights.mailed() == [[listing()["id"]]]
    nights.night(corpus=[baseline, early()])
    nights.night(corpus=[baseline, listing(), early()])
    assert [r["new_matches"] for r in nights.refreshes] == [0, 1, 0, 0]
    assert nights.row["new_match_ids"] == []


def test_existing_baseline_does_not_reannounce_a_new_channel(monkeypatch):
    from tests.test_saved_search_digest import _Nights

    nights = _Nights(monkeypatch, corpus=[early()])
    nights.night()
    nights.night(corpus=[early(), listing()])
    assert nights.row["new_match_ids"] == []
    assert nights.mailed() == []


def test_saved_matches_retain_the_original_id_and_public_count_is_one(monkeypatch, snapshot_env):  # noqa: F811
    from backend.routes import matches
    from src.matcher import ranker
    from tests.test_match_consistency import _profile, client

    rows = [listing(), early()]
    for item in rows:
        item.update(keywords=["computer science"], description_clean="Computer science internship.")
    main, alternate = (item["id"] for item in rows)
    ranker.register_corpus(rows)
    monkeypatch.setattr(matches, "load_opportunities_generation", lambda: (rows, "rbc-one-job"))
    monkeypatch.setattr(opportunities, "load_opportunities_by_id", lambda: {r["id"]: r for r in rows})
    profile = _profile(major="Computer Science", desired_fields=["computer science"], seeking_type=["internship"])
    for options, expected in (
        ({}, [main]), ({"favorite_ids": [alternate]}, [alternate]),
        ({"dismissed_ids": [main]}, []), ({"dismissed_ids": [alternate]}, []),
        ({"dismissed_ids": [main], "show_dismissed": True}, [main]),
        ({"tab": "starred", "dismissed_ids": [main], "favorite_ids": [alternate]}, [alternate]),
        ({"tab": "starred", "favorite_ids": [alternate]}, [alternate]),
        ({"tab": "starred", "favorite_ids": [main, alternate]}, [main, alternate]),
    ):
        payload = {"profile": profile, "view": {"tab": "all", "today": "2026-12-22", **options}, "page_size": 5}
        response = client.post("/api/matches/view", json=payload)
        assert response.status_code == 200
        page = response.json()
        assert page["filtered_total"] == len(expected)
        assert {result["opportunity_id"] for result in page["results"]} == set(expected)
        for result in page["results"]:
            assert result["opportunity"]["alternate_listing_id"] == (
                alternate if result["opportunity_id"] == main else main
            )
        assert page["view_counts"]["all"] == int(bool(expected))
    response = client.post("/api/opportunities/batch", json={"ids": [main, alternate]})
    assert response.status_code == 200
    assert [r["id"] for r in response.json()["opportunities"]] == [main, alternate]


def _archived(row):
    row = deepcopy(row)
    row["metadata"].update(is_active=False, deactivated_at="2026-12-22", deactivation_reason="no_longer_listed")
    return row


@pytest.mark.parametrize("reverse", [False, True])
def test_throttled_alert_uses_the_surviving_board_once(monkeypatch, reverse):
    from tests.test_saved_search_digest import _night_opp, _Nights

    main, alternate = listing(), early()
    nights = _Nights(monkeypatch, corpus=[_night_opp("previous")])
    nights.night()
    nights.row["last_digest_sent_at"] = nights.clock.isoformat()
    nights.night(corpus=[main, alternate])
    # One pending ID drives both the badge count and the highlight URL.
    assert nights.row["new_match_ids"] == [main["id"]]
    if reverse:
        # A student could already have the old early-talent link queued.
        nights.row["new_match_ids"] = [alternate["id"]]
    old, live = (alternate, main) if reverse else (main, alternate)
    nights.night(corpus=[live, _archived(old)])
    assert nights.row["new_match_ids"] == [live["id"]]
    assert nights.mailed() == []
    for _ in range(7):
        nights.night()
    assert nights.mailed() == [[live["id"]]]
    assert nights.row["new_match_ids"] == []
    nights.night(corpus=[main, alternate])
    assert sum(r["new_matches"] for r in nights.refreshes) == 1
    assert nights.row["new_match_ids"] == []


@pytest.mark.parametrize("queued", [["general"], ["general", "early"]])
def test_digest_alone_recovers_one_pending_link_without_reactivating_a_closed_board(monkeypatch, queued):
    from tests.test_saved_search_digest import AUTH, _Nights, client

    nights = _Nights(monkeypatch, corpus=[early(), _archived(listing())])
    nights.row["new_match_ids"] = [f"simplify-intern-{key}" for key in queued]
    assert client.get("/api/cron/saved-searches/digest", headers=AUTH).status_code == 200
    assert nights.mailed() == [[early()["id"]]]
    assert nights.row["new_match_ids"] == []


def test_digest_does_not_retarget_a_different_job_or_an_unverified_missing_id(monkeypatch):
    from tests.test_saved_search_digest import AUTH, _Nights, client

    other = {**early(), "duration": "Fall 2027"}
    nights = _Nights(monkeypatch, corpus=[other, _archived(listing())])
    nights.row["new_match_ids"] = [listing()["id"], "not-in-this-load"]
    assert client.get("/api/cron/saved-searches/digest", headers=AUTH).status_code == 200
    assert nights.mailed() == []
    assert nights.row["new_match_ids"] == ["not-in-this-load"]


@pytest.mark.parametrize("changed", [False, True])
def test_missing_historical_board_requires_a_verified_live_counterpart(monkeypatch, changed):
    from tests.test_saved_search_digest import _Nights

    main = "simplify-intern-709efec6-ce79-4ae2-92bf-2c32b329f6a4"
    alternate = listing("RBCEARLYTALENT1", "-1", "bf07495d-51af-4bfa-8cb9-e1a0b8ef439c")
    url = alternate["url"].replace("Quantitative-Risk", "XMLNAME-2027-Summer---GRM--Quantitative-Risk-Intern--4-Months-")
    alternate.update(title="Quantitative Risk Intern - Group Risk Management", duration="Summer 2027",
                     url=url, source_url=url, application={"application_url": url})
    if changed:
        alternate["posted_date"] = "2026-12-22"
    nights = _Nights(monkeypatch, corpus=[alternate])
    nights.row.update(last_result_ids=[main, alternate["id"]], new_match_ids=[main], last_run_at="2026-12-21")
    nights.night()
    assert nights.mailed() == ([] if changed else [[alternate["id"]]])
    assert nights.row["new_match_ids"] == ([main] if changed else [])
    assert nights.refreshes[-1]["new_matches"] == 0
