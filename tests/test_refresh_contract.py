"""Fail-closed publication contracts for one isolated refresh summary."""

from __future__ import annotations

import pytest

from src.collectors.refresh_contract import (
    NATIONAL_SOURCES,
    evaluate_refresh_summary,
    expected_sources,
    national_campus_sources,
)


def _ok(fetched: int = 1, **extra) -> dict:
    return {"status": "ok", "fetched": fetched, **extra}


def _graph_ok(fetched: int = 4, **extra) -> dict:
    evidence = {
        "deep": True,
        "crawl_sources_expected": 1,
        "crawl_sources_loaded": 1,
        "live_pages_attempted": 1,
        "live_pages_loaded": 1,
        "seed_pages_expected": 1,
        "seed_pages_loaded": 1,
        "seed_pages_failed": 0,
        "seed_records": fetched,
        "discovered_records": 0,
        "crawl_errors": [],
        "degraded_page_errors": [],
    }
    evidence.update(extra)
    return _ok(fetched, **evidence)


def _summary(
    schools: set[str] | None,
    sources: dict,
    *,
    national: bool = False,
    deep: bool = True,
) -> dict:
    payload = {
        "request": {
            "schools": sorted(schools) if schools is not None else None,
            "national": national,
            "deep": deep,
        },
        "sources": {
            **sources,
            "professor_tracking": {
                "status": "ok",
                "release_ready": True,
            },
        }
    }
    if schools is not None or national:
        payload["shard"] = {
            "schools": sorted(schools or ()),
            "national": national,
        }
    return payload


def test_generic_deep_school_requires_graph_and_faculty():
    assert set(expected_sources({"uw"}, national=False, deep=True)) == {
        "campus_graph:uw",
        "uw_faculty",
    }
    verdict = evaluate_refresh_summary(
        _summary(
            {"uw"},
            {
                "campus_graph:uw": _graph_ok(),
                "uw_faculty": _ok(100),
                "deactivate_stale_faculty": {
                    "status": "ok",
                    "skipped_partial_scrape": [],
                },
            },
        ),
        schools={"uw"},
        national=False,
        deep=True,
    )
    assert verdict["ready"] is True


def test_aggregate_faculty_retirement_hold_is_explicitly_degraded():
    verdict = evaluate_refresh_summary(
        _summary(
            {"uw"},
            {
                "campus_graph:uw": _graph_ok(),
                "uw_faculty": _ok(100),
                "deactivate_stale_faculty": {
                    "status": "ok",
                    "skipped_partial_scrape": [],
                    "skipped_missing_unit_ledger": ["uw_faculty"],
                },
            },
        ),
        schools={"uw"},
        national=False,
        deep=True,
    )

    assert verdict["ready"] is True
    assert verdict["status"] == "degraded"
    assert any("per-unit lineage" in warning for warning in verdict["warnings"])


def test_quick_school_excludes_deep_faculty_but_keeps_seed_graph():
    assert set(expected_sources({"uw"}, national=False, deep=False)) == {
        "campus_graph:uw",
    }


def test_quick_faculty_only_school_cannot_report_vacuous_success():
    verdict = evaluate_refresh_summary(
        _summary({"unc"}, {}, deep=False),
        schools={"unc"},
        national=False,
        deep=False,
    )

    assert verdict["ready"] is False
    assert any("no mandatory producer" in reason for reason in verdict["reasons"])


def test_deep_campus_graph_total_live_outage_is_degraded_not_blocked():
    """Measured umich, 2026-08-08: 0/9 seeds, 0 live pages, 6/6 sources dark.

    Every Michigan campus_graph seed host answers the Cloudflare managed
    challenge, so this school's crawl cannot come back non-empty again. Its
    12 seed records still emit from config with seed_page_verified=False,
    and merge_into_processed hands them back their previous status,
    is_active and last_verified — the corpus keeps saying exactly what it
    said before. Blocking here withheld fifteen other schools' fresh data
    for three weeks and changed nothing about Michigan's.
    """
    graph = _graph_ok(fetched=12)
    graph["crawl_sources_expected"] = 6
    graph["crawl_sources_loaded"] = 0
    graph["live_pages_attempted"] = 9
    graph["live_pages_loaded"] = 0
    graph["seed_pages_expected"] = 9
    graph["seed_pages_loaded"] = 0
    graph["seed_pages_failed"] = 9

    verdict = evaluate_refresh_summary(
        _summary(
            {"uw"},
            {
                "campus_graph:uw": graph,
                "uw_faculty": _ok(100),
            },
        ),
        schools={"uw"},
        national=False,
        deep=True,
    )

    assert verdict["ready"] is True
    assert verdict["status"] == "degraded"
    assert any("loaded no live page at all" in w for w in verdict["warnings"])


def test_deep_campus_graph_partial_configured_seed_fetch_is_degraded_only():
    """An unreachable seed costs coverage; it cannot corrupt what we keep.

    campus_graph only lets ``merge_into_processed`` retire discoveries for
    sources whose crawl came back ``crawl_complete``, so a failed seed
    already preserves every prior record. Vetoing the release on top of
    that bought no safety and cost the Saturday shard three weeks of
    publication when Michigan put its UROP pages behind a Cloudflare
    challenge (observed 2026-08-08, run 31243355936).
    """
    graph = _graph_ok(
        live_pages_attempted=3,
        live_pages_loaded=2,
        seed_pages_expected=3,
        seed_pages_loaded=2,
        seed_pages_failed=1,
        crawl_errors=["uw_hub: seed fetch failed: https://example.edu/missing"],
    )

    verdict = evaluate_refresh_summary(
        _summary(
            {"uw"},
            {
                "campus_graph:uw": graph,
                "uw_faculty": _ok(100),
            },
        ),
        schools={"uw"},
        national=False,
        deep=True,
    )

    assert verdict["ready"] is True
    assert verdict["status"] == "degraded"
    assert any("2/3 configured seed pages" in w for w in verdict["warnings"])
    assert any("seed fetch failed" in w for w in verdict["warnings"])


def test_deep_campus_graph_wholly_unreachable_source_is_degraded_only():
    """The exact Saturday shape: one source blocked, the rest crawled.

    Georgia Tech's bioresearch source timed out while its siblings loaded,
    so ``crawl_sources_loaded`` fell short of expected. That mismatch was
    filed under "inconsistent evidence" — an arithmetic contradiction —
    when it is just an unreached host.
    """
    graph = _graph_ok(
        crawl_sources_expected=3,
        crawl_sources_loaded=2,
        live_pages_attempted=4,
        live_pages_loaded=3,
        seed_pages_expected=3,
        seed_pages_loaded=2,
        seed_pages_failed=1,
        crawl_errors=["gt_lab: crawl failed: read timeout"],
    )

    verdict = evaluate_refresh_summary(
        _summary(
            {"uw"},
            {
                "campus_graph:uw": graph,
                "uw_faculty": _ok(100),
            },
        ),
        schools={"uw"},
        national=False,
        deep=True,
    )

    assert verdict["ready"] is True
    assert any("2/3 configured crawl sources" in w for w in verdict["warnings"])


def test_deep_campus_graph_seed_arithmetic_contradiction_still_blocks():
    """Unreachable is tolerated; evidence that cannot be true is not."""
    graph = _graph_ok(
        seed_pages_expected=3,
        seed_pages_loaded=1,
        seed_pages_failed=1,
    )

    verdict = evaluate_refresh_summary(
        _summary(
            {"uw"},
            {
                "campus_graph:uw": graph,
                "uw_faculty": _ok(100),
            },
        ),
        schools={"uw"},
        national=False,
        deep=True,
    )

    assert verdict["ready"] is False
    assert any(
        "inconsistent live-crawl" in reason for reason in verdict["reasons"]
    )


def test_deep_campus_graph_recursive_page_failure_is_degraded_only():
    graph = _graph_ok(
        live_pages_attempted=2,
        live_pages_loaded=1,
        degraded_page_errors=[
            "uw_hub: discovered-page fetch failed: https://example.edu/detail"
        ],
    )

    verdict = evaluate_refresh_summary(
        _summary(
            {"uw"},
            {
                "campus_graph:uw": graph,
                "uw_faculty": _ok(100),
            },
        ),
        schools={"uw"},
        national=False,
        deep=True,
    )

    assert verdict["ready"] is True
    assert any("degraded on recursive" in warning for warning in verdict["warnings"])


def test_national_requires_its_external_sources_and_open_campus_programs():
    open_programs = national_campus_sources()
    assert {"stanford_external_research", "ucb_external_research"} <= open_programs
    assert set(expected_sources(None, national=True, deep=True)) == (
        NATIONAL_SOURCES | open_programs
    )
    verdict = evaluate_refresh_summary(
        _summary(
            None,
            {
                **{key: _ok(3) for key in NATIONAL_SOURCES},
                **{key: _graph_ok() for key in open_programs},
            },
            national=True,
        ),
        schools=None,
        national=True,
        deep=True,
    )
    assert verdict["ready"] is True
    assert verdict["publishable"] == ["national"]


def test_an_open_campus_program_crawl_is_judged_against_the_national_shard():
    """Its records publish in national.json, so an unreachable page degrades
    national, and a failed collection withholds national alone."""
    sources = {
        **{key: _ok(3) for key in NATIONAL_SOURCES},
        **{key: _graph_ok() for key in national_campus_sources()},
        "stanford_external_research": _graph_ok(
            fetched=1, live_pages_loaded=0, crawl_sources_loaded=0,
            seed_pages_loaded=0, seed_pages_failed=1,
        ),
    }
    verdict = evaluate_refresh_summary(
        _summary(None, sources, national=True),
        schools=None, national=True, deep=True,
    )
    assert verdict["publishable"] == ["national"]
    assert ("dark_crawl", "stanford_external_research") in {
        (item["kind"], item["source"]) for item in verdict["degradations"]
    }

    sources["stanford_external_research"] = {"status": "error", "error": "boom"}
    verdict = evaluate_refresh_summary(
        _summary(None, sources, national=True),
        schools=None, national=True, deep=True,
    )
    assert verdict["publishable"] == []
    assert verdict["structural_reasons"] == []
    assert verdict["by_unit"]["national"]["ready"] is False


def _school_day_with_the_internship_list(**sources) -> dict:
    """A deep uw,wisc run that also read the internship list, every source clean but ``sources``."""
    summary = _summary({"uw", "wisc"}, {
        "campus_graph:uw": _graph_ok(), "campus_graph:wisc": _graph_ok(),
        "uw_faculty": _ok(100), "wisc_faculty": _ok(100),
        "simplify_internships": _ok(5140),
        **sources,
    })
    summary["request"]["national_sources"] = ["simplify_internships"]
    return summary


def _judged_with_the_internship_list(summary: dict) -> dict:
    return evaluate_refresh_summary(summary, schools={"uw", "wisc"}, national=False, deep=True,
                                    national_sources={"simplify_internships"})


def test_a_school_shard_that_also_read_the_internship_list_requires_it_and_no_other_national_source():
    with_list = expected_sources({"uw"}, national=False, deep=True,
                                 national_sources={"simplify_internships"})
    assert set(with_list) - set(expected_sources({"uw"}, national=False, deep=True)) == {"simplify_internships"}
    assert with_list["simplify_internships"].school is None

    verdict = _judged_with_the_internship_list(_school_day_with_the_internship_list())
    assert verdict["ready"] is True
    assert verdict["publishable"] == ["national", "uw", "wisc"]

    missing = _school_day_with_the_internship_list()
    del missing["sources"]["simplify_internships"]
    verdict = _judged_with_the_internship_list(missing)
    assert verdict["publishable"] == ["uw", "wisc"]
    assert verdict["by_unit"]["national"]["reasons"] == ["required source missing: simplify_internships"]


def test_the_internship_list_and_the_days_schools_are_withheld_independently():
    failed_list = _judged_with_the_internship_list(_school_day_with_the_internship_list(
        simplify_internships={"status": "error", "error": "list answered 503"}))
    assert failed_list["publishable"] == ["uw", "wisc"]
    assert failed_list["structural_reasons"] == []
    assert failed_list["by_unit"]["national"] == {
        "ready": False, "reasons": ["source simplify_internships reported error: list answered 503"]}

    failed_school = _judged_with_the_internship_list(_school_day_with_the_internship_list(
        uw_faculty={"status": "error", "error": "HTTP 500"}))
    assert failed_school["publishable"] == ["national", "wisc"]
    assert failed_school["by_unit"]["national"] == {"ready": True, "reasons": []}

    empty_list = _judged_with_the_internship_list(_school_day_with_the_internship_list(
        simplify_internships={"status": "suspicious_zero", "fetched": 0, "suspicious_zero_baseline": 5133}))
    assert empty_list["publishable"] == ["national", "uw", "wisc"]
    assert {"kind": "suspicious_zero", "source": "simplify_internships",
            "detail": "0 records, previously 5133"} in empty_list["degradations"]


def test_a_summary_is_judged_only_as_the_run_it_records():
    # A run that read the internship list is not a plain school shard's, nor the reverse.
    with_list = _school_day_with_the_internship_list()
    plain = evaluate_refresh_summary(with_list, schools={"uw", "wisc"}, national=False, deep=True)
    assert plain["publishable"] == [] and plain["structural_reasons"]

    without = _school_day_with_the_internship_list()
    del without["request"]["national_sources"]
    verdict = _judged_with_the_internship_list(without)
    assert verdict["publishable"] == [] and verdict["structural_reasons"]


def test_uiuc_and_ucb_special_source_sets_are_explicit():
    uiuc = set(expected_sources({"uiuc"}, national=False, deep=True))
    assert {
        "uiuc_our_rss",
        "uiuc_urap",
        "uiuc_ursa",
        "uiuc_drp",
        "uiuc_siebel",
        "uiuc_other",
        "uiuc_faculty",
    } <= uiuc

    ucb = set(expected_sources({"ucb"}, national=False, deep=True))
    assert {"ucb_urap", "ucb_campus", "ucb_urap_projects"} <= ucb
    assert "ucb_pmb_faculty" in ucb


def test_missing_and_errored_required_sources_block_release():
    """Accuracy failures still fail closed.

    A source absent from the summary, or one that reported an error, means
    what we would publish may be WRONG - the run cannot vouch for it. That
    still blocks. Only the EMPTY case is reclassified (next test): a zero
    costs coverage, never accuracy, and blocking on it withheld every sibling
    department in the school.
    """
    cases = [
        {},
        {"campus_graph:uw": _graph_ok(), "uw_faculty": {"status": "error", "error": "down"}},
    ]
    for sources in cases:
        verdict = evaluate_refresh_summary(
            _summary({"uw"}, sources),
            schools={"uw"},
            national=False,
            deep=True,
        )
        assert verdict["ready"] is False
        assert verdict["reasons"]
        assert verdict["publishable"] == []


def test_zero_emitting_required_source_degrades_instead_of_blocking():
    """The department-vetoes-school fix, at the contract's own level."""
    verdict = evaluate_refresh_summary(
        _summary({"uw"}, {"campus_graph:uw": _graph_ok(), "uw_faculty": _ok(0)}),
        schools={"uw"},
        national=False,
        deep=True,
    )
    assert verdict["ready"] is True
    assert verdict["status"] == "degraded"
    assert verdict["publishable"] == ["uw"]
    assert verdict["reasons"] == []
    assert any(
        item["kind"] == "suspicious_zero" and item["source"] == "uw_faculty"
        for item in verdict["degradations"]
    )


def test_reconciled_raw_fetch_with_zero_emitted_degrades_publication():
    verdict = evaluate_refresh_summary(
        _summary(
            {"uw"},
            {
                "campus_graph:uw": _graph_ok(),
                "uw_faculty": {
                    "status": "ok",
                    "raw_fetched": 20,
                    "fetched": 0,
                    "emitted": 0,
                    "rejected": 20,
                },
            },
        ),
        schools={"uw"},
        national=False,
        deep=True,
    )
    # Fetched 20 and kept none. Still a zero - it publishes nothing - so it
    # degrades its own source rather than withholding its school, and the
    # emptiness is reported rather than swallowed.
    assert verdict["ready"] is True
    assert verdict["publishable"] == ["uw"]
    assert any("emitted zero records" in warning for warning in verdict["warnings"])
    assert any(
        item["kind"] == "suspicious_zero" and item["source"] == "uw_faculty"
        for item in verdict["degradations"]
    )


def test_incomplete_or_inconsistent_source_count_accounting_blocks_release():
    for faculty in (
        {
            "status": "ok",
            "raw_fetched": 20,
            "emitted": 0,
        },
        {
            "status": "ok",
            "raw_fetched": 20,
            "emitted": 10,
            "rejected": 5,
        },
    ):
        verdict = evaluate_refresh_summary(
            _summary(
                {"uw"},
                {
                    "campus_graph:uw": _graph_ok(),
                    "uw_faculty": faculty,
                },
            ),
            schools={"uw"},
            national=False,
            deep=True,
        )
        assert verdict["ready"] is False
        assert any("count" in reason for reason in verdict["reasons"])


def test_quick_uiuc_empty_static_faculty_is_reported_every_run():
    expected = expected_sources({"uiuc"}, national=False, deep=False)
    assert "uiuc_faculty" in expected
    sources = {key: _ok(1) for key in expected}
    sources["uiuc_faculty"] = _ok(
        0,
        stale_deactivation_authorized=False,
    )

    verdict = evaluate_refresh_summary(
        _summary({"uiuc"}, sources, deep=False),
        schools={"uiuc"},
        national=False,
        deep=False,
    )

    # Reported, every run, until it emits records again - but the other UIUC
    # producers are not withheld along with it.
    assert verdict["status"] == "degraded"
    assert verdict["publishable"] == ["uiuc"]
    assert any("uiuc_faculty" in warning for warning in verdict["warnings"])
    assert any(
        item["kind"] == "suspicious_zero" and item["source"] == "uiuc_faculty"
        for item in verdict["degradations"]
    )


def test_uiuc_release_requires_explicit_stale_deactivation_hold():
    expected = expected_sources({"uiuc"}, national=False, deep=True)
    sources = {key: _ok(1) for key in expected}
    sources["uiuc_faculty"]["stale_deactivation_authorized"] = False
    sources["deactivate_stale_faculty"] = {
        "status": "ok",
        "skipped_partial_scrape": [],
        "deactivation_not_authorized": ["uiuc_faculty"],
    }

    held = evaluate_refresh_summary(
        _summary({"uiuc"}, sources),
        schools={"uiuc"},
        national=False,
        deep=True,
    )

    assert held["ready"] is True
    assert held["status"] == "degraded"

    sources["uiuc_faculty"].pop("stale_deactivation_authorized")
    unsafe = evaluate_refresh_summary(
        _summary({"uiuc"}, sources),
        schools={"uiuc"},
        national=False,
        deep=True,
    )
    assert unsafe["ready"] is False


def test_national_and_school_selector_cannot_be_combined():
    verdict = evaluate_refresh_summary(
        _summary({"uw"}, {}, national=True),
        schools={"uw"},
        national=True,
        deep=True,
    )
    assert verdict["ready"] is False
    assert any("mutually exclusive" in reason for reason in verdict["reasons"])


def test_urca_empty_snapshot_blocks_on_evidence_not_on_emptiness():
    base = {
        "campus_graph:ucsb": _graph_ok(),
        "ucsb_faculty": _ok(100),
    }
    blocked = evaluate_refresh_summary(
        _summary({"ucsb"}, {**base, "ucsb_urca_projects": _ok(0)}),
        schools={"ucsb"},
        national=False,
        deep=True,
    )
    assert blocked["ready"] is False

    structurally_complete_but_empty = evaluate_refresh_summary(
        _summary(
            {"ucsb"},
            {
                **base,
                "ucsb_urca_projects": _ok(
                    0,
                    empty_confirmed=False,
                    sitemap_complete=False,
                    sitemap_structure_complete=True,
                    sitemaps_expected=1,
                    sitemaps_loaded=1,
                    unexpected_location_count=0,
                ),
            },
        ),
        schools={"ucsb"},
        national=False,
        deep=True,
    )
    # Still blocked - but now on the reason that was always the real one.
    # ``sitemap_complete`` is false, so the snapshot cannot be trusted for
    # what it DID emit; that is an accuracy failure and stays fail-closed.
    # It no longer ALSO blocks for being empty, which is what used to take
    # the rest of UC Santa Barbara down with it.
    assert structurally_complete_but_empty["ready"] is False
    assert structurally_complete_but_empty["publishable"] == []
    assert any(
        "lacks complete sitemap evidence" in reason
        for reason in structurally_complete_but_empty["reasons"]
    )
    assert not any(
        "emitted zero records" in reason
        for reason in structurally_complete_but_empty["reasons"]
    )


def test_urca_positive_rows_still_require_complete_sitemap_evidence():
    verdict = evaluate_refresh_summary(
        _summary(
            {"ucsb"},
            {
                "campus_graph:ucsb": _graph_ok(),
                "ucsb_faculty": _ok(100),
                "ucsb_urca_projects": _ok(
                    1,
                    empty_confirmed=False,
                    sitemap_complete=False,
                    sitemaps_expected=2,
                    sitemaps_loaded=1,
                    unexpected_location_count=0,
                ),
            },
        ),
        schools={"ucsb"},
        national=False,
        deep=True,
    )

    assert verdict["ready"] is False
    assert any("complete sitemap evidence" in reason for reason in verdict["reasons"])


def test_a_partial_faculty_scrape_degrades_without_withholding_its_school():
    """It used to block, and blocking cost the school its other departments.

    ``skipped_partial_scrape`` IS deactivate_stale_faculty's own record that it
    declined to retire from that source, and merges are upsert-only, so the
    records are already preserved twice over. Vetoing publication on top of
    that re-spends a safety budget already spent and charges every sibling
    department for it.
    """
    uw = evaluate_refresh_summary(
        _summary(
            {"uw"},
            {
                "campus_graph:uw": _graph_ok(),
                "uw_faculty": _ok(100),
                "deactivate_stale_faculty": {
                    "status": "ok",
                    "skipped_partial_scrape": ["uw_faculty"],
                },
            },
        ),
        schools={"uw"},
        national=False,
        deep=True,
    )
    assert uw["ready"] is True
    assert uw["status"] == "degraded"
    assert uw["publishable"] == ["uw"]
    # Degraded, not waived: keyed so ops opens one incident for the source.
    assert any(
        item["kind"] == "partial_scrape" and item["source"] == "uw_faculty"
        for item in uw["degradations"]
    )
    assert any("cannot claim the source is complete" in w for w in uw["warnings"])


def test_uiuc_empty_departments_still_block_release():
    uiuc_sources = {
        key: _ok(1)
        for key in expected_sources({"uiuc"}, national=False, deep=True)
    }
    uiuc_sources["uiuc_faculty"]["empty_departments"] = ["matse"]
    uiuc = evaluate_refresh_summary(
        _summary({"uiuc"}, uiuc_sources),
        schools={"uiuc"},
        national=False,
        deep=True,
    )
    assert uiuc["ready"] is False
    assert any("empty departments" in reason for reason in uiuc["reasons"])


def _uiuc_with_empty_departments(baselines, empty=None, refused=None) -> dict:
    sources = {
        key: _ok(1)
        for key in expected_sources({"uiuc"}, national=False, deep=True)
    }
    sources["uiuc_faculty"].update(
        stale_deactivation_authorized=False,
        empty_departments=list(baselines) if empty is None else empty,
    )
    if baselines is not None:
        sources["uiuc_faculty"]["empty_department_baselines"] = baselines
    if refused is not None:
        sources["uiuc_faculty"]["empty_departments_refused"] = refused
    sources["deactivate_stale_faculty"] = {
        "status": "ok",
        "skipped_partial_scrape": [],
        "deactivation_not_authorized": ["uiuc_faculty"],
    }
    return evaluate_refresh_summary(
        _summary({"uiuc"}, sources),
        schools={"uiuc"},
        national=False,
        deep=True,
    )


@pytest.mark.parametrize("baselines", [
    {"Department of Tides": 38},
    {"Department of Tides": 38, "School of Kites": 1},
])
def test_one_or_two_empty_uiuc_departments_with_stored_rows_degrade_and_publish(baselines):
    """One department of 31 answered 403 on 2026-11-09 and UIUC, 3,498 rows
    read that day, was withheld. Its stored rows are kept either way."""
    uiuc = _uiuc_with_empty_departments(baselines)

    assert uiuc["ready"] is True
    assert uiuc["status"] == "degraded"
    assert uiuc["publishable"] == ["uiuc"]
    # One keyed entry per department, so the run names each of them.
    assert [item for item in uiuc["degradations"] if item["kind"] == "empty_department"] == [
        {"kind": "empty_department", "source": "uiuc_faculty",
         "detail": f"{name}: 0 records, previously {count}"}
        for name, count in sorted(baselines.items())
    ]
    for name in baselines:
        assert any(name in warning and "preserved untouched" in warning
                   for warning in uiuc["warnings"])


def test_three_empty_uiuc_departments_still_block_release():
    uiuc = _uiuc_with_empty_departments(
        {"Department of Tides": 38, "School of Kites": 12, "Department of Maps": 20})

    assert uiuc["publishable"] == []
    assert uiuc["by_unit"]["uiuc"]["reasons"] == [
        "uiuc_faculty reported empty departments: "
        "['Department of Maps', 'Department of Tides', 'School of Kites']"
    ]
    assert not [item for item in uiuc["degradations"] if item["kind"] == "empty_department"]


_EIGHT = {f"Department of {name}": 10 + index for index, name in enumerate(
    ["Tides", "Kites", "Maps", "Wells", "Reeds", "Dunes", "Fords", "Moors"])}


@pytest.mark.parametrize("unrefused", [0, 1, 2])
def test_uiuc_departments_whose_directory_answered_403_do_not_count_toward_the_limit(unrefused):
    """From 2026-11-30 the college's sites answered four, then eight,
    department directories with a challenge page and UIUC was withheld three
    Mondays running."""
    refused = sorted(_EIGHT)[unrefused:]
    uiuc = _uiuc_with_empty_departments(_EIGHT, refused=refused)

    assert uiuc["status"] == "degraded"
    assert uiuc["publishable"] == ["uiuc"]
    assert [item["detail"] for item in uiuc["degradations"] if item["kind"] == "empty_department"] == [
        f"{name}: directory answered 403, previously {count}" if name in refused
        else f"{name}: 0 records, previously {count}"
        for name, count in sorted(_EIGHT.items())
    ]
    for name in _EIGHT:
        said = "none of them is retired" if name in refused else "preserved untouched"
        assert any(name in warning and said in warning for warning in uiuc["warnings"])


@pytest.mark.parametrize("refused", [
    sorted(_EIGHT)[3:],                      # three the sites did not refuse
    ["Department of Elsewhere"],             # a name that is not among the empty ones
    [f"Department of Elsewhere {n}" for n in range(6)],
    ["Department of Tides"] * 6,             # one refused department named six times
    [],
    None,
    "Department of Tides",
    {"Department of Tides": True},
    [["Department of Tides"], 7, None],
])
def test_empty_uiuc_departments_the_sites_did_not_refuse_still_block_past_the_limit(refused):
    uiuc = _uiuc_with_empty_departments(_EIGHT, refused=refused)

    assert uiuc["publishable"] == []
    assert uiuc["by_unit"]["uiuc"]["reasons"] == [
        f"uiuc_faculty reported empty departments: {sorted(_EIGHT)}"]
    assert not [item for item in uiuc["degradations"] if item["kind"] == "empty_department"]


def test_a_uiuc_run_blocked_by_its_own_error_describes_no_department_as_publishing():
    sources = {key: _ok(1) for key in expected_sources({"uiuc"}, national=False, deep=True)}
    sources["uiuc_faculty"] = {
        "status": "error", "error": "static: no rows", "fetched": 0,
        "stale_deactivation_authorized": False,
        "empty_departments": sorted(_EIGHT), "empty_department_baselines": _EIGHT,
        "empty_departments_refused": sorted(_EIGHT)}
    sources["deactivate_stale_faculty"] = {
        "status": "ok", "skipped_partial_scrape": [], "deactivation_not_authorized": ["uiuc_faculty"]}
    uiuc = evaluate_refresh_summary(_summary({"uiuc"}, sources), schools={"uiuc"}, national=False, deep=True)

    assert uiuc["publishable"] == []
    assert not [item for item in uiuc["degradations"] if item["kind"] == "empty_department"]
    assert not [warning for warning in uiuc["warnings"] if "still publishes" in warning]


def test_a_refused_uiuc_department_without_stored_rows_still_blocks_release():
    uiuc = _uiuc_with_empty_departments(
        {"Department of Tides": 38, "School of Kites": 0}, refused=["Department of Tides", "School of Kites"])

    assert uiuc["publishable"] == []
    assert any("empty departments" in reason for reason in uiuc["by_unit"]["uiuc"]["reasons"])


@pytest.mark.parametrize("empty, baselines", [
    (["Department of Tides"], {"Department of Tides": 0}),
    (["Department of Tides", "School of Kites"], {"Department of Tides": 38, "School of Kites": 0}),
    (["Department of Tides", "School of Kites"], {"Department of Tides": 38}),
    (["Department of Tides"], {}),
    (["Department of Tides"], None),
    (["Department of Tides"], {"Department of Tides": True}),
    (["Department of Tides"], {"Department of Tides": "38"}),
    (["Department of Tides"], {"Department of Tides": -1}),
])
def test_an_empty_uiuc_department_without_stored_rows_still_blocks_release(empty, baselines):
    """A department the corpus never held rows for is a directory that has
    not worked yet, not one that stopped: nothing is there to keep."""
    uiuc = _uiuc_with_empty_departments(baselines, empty)

    assert uiuc["publishable"] == []
    assert any("empty departments" in reason for reason in uiuc["by_unit"]["uiuc"]["reasons"])


def test_an_errored_uiuc_faculty_source_blocks_whatever_its_departments_say():
    """The department rule replaces one block, not the error status: a failed
    component still withholds UIUC beside an isolated empty department."""
    sources = {
        key: _ok(1)
        for key in expected_sources({"uiuc"}, national=False, deep=True)
    }
    sources["uiuc_faculty"].update(
        status="error",
        error="js: js UIUC faculty component fetched zero records",
        stale_deactivation_authorized=False,
        empty_departments=["Department of Tides"],
        empty_department_baselines={"Department of Tides": 38},
    )
    sources["deactivate_stale_faculty"] = {
        "status": "ok",
        "skipped_partial_scrape": [],
        "deactivation_not_authorized": ["uiuc_faculty"],
    }
    uiuc = evaluate_refresh_summary(
        _summary({"uiuc"}, sources), schools={"uiuc"}, national=False, deep=True)

    assert uiuc["publishable"] == []
    assert uiuc["by_unit"]["uiuc"]["reasons"] == [
        "source uiuc_faculty reported error: js: js UIUC faculty component fetched zero records"
    ]


def test_ucd_zero_is_explicitly_degraded_without_withholding_ucd():
    """Retained deliberately while UC Davis is unsupported.

    The school left the supported set on 2026-09-06 (src/school_scope.py) and
    is no longer a registered slug, so this passes `schools` explicitly to keep
    exercising the rule. Keeping it green means re-enabling the school restores
    its publication protections rather than shipping without them.
    """
    verdict = evaluate_refresh_summary(
        _summary(
            {"ucd"},
            {
                "campus_graph:ucd": _graph_ok(),
                "ucd_faculty": _ok(0),
            },
        ),
        schools={"ucd"},
        national=False,
        deep=True,
    )
    # UC Davis faculty is walled off by Cloudflare and has never emitted a
    # record. It is degraded, and reported so on every run - but it no longer
    # withholds the seven UC Davis programs that DO collect.
    assert verdict["ready"] is True
    assert verdict["status"] == "degraded"
    assert verdict["publishable"] == ["ucd"]
    assert any("UC Davis" in warning for warning in verdict["warnings"])
    assert any(
        item["kind"] == "suspicious_zero" and item["source"] == "ucd_faculty"
        for item in verdict["degradations"]
    )


def test_ucd_quick_mode_cannot_skip_faculty_and_report_ready():
    """Retained deliberately while UC Davis is unsupported.

    The school left the supported set on 2026-09-06 (src/school_scope.py) and
    is no longer a registered slug, so this passes `schools` explicitly to keep
    exercising the rule. Keeping it green means re-enabling the school restores
    its publication protections rather than shipping without them.
    """
    verdict = evaluate_refresh_summary(
        _summary(
            {"ucd"},
            {"campus_graph:ucd": _ok(4)},
            deep=False,
        ),
        schools={"ucd"},
        national=False,
        deep=False,
    )

    assert verdict["ready"] is False
    assert verdict["status"] == "blocked"
    assert any(
        "UC Davis publication requires deep mode" in reason
        for reason in verdict["reasons"]
    )


def test_tracking_not_ready_warns_but_does_not_block_corpus_release():
    summary = _summary(
        {"uw"},
        {
            "campus_graph:uw": _graph_ok(),
            "uw_faculty": _ok(100),
        },
    )
    summary["sources"]["professor_tracking"]["release_ready"] = False
    verdict = evaluate_refresh_summary(
        summary,
        schools={"uw"},
        national=False,
        deep=True,
    )
    assert verdict["ready"] is True
    assert verdict["status"] == "degraded"
    assert any("remain hidden" in warning for warning in verdict["warnings"])


def test_local_only_tracking_failure_cannot_block_opportunity_artifact():
    summary = _summary(
        {"uw"},
        {
            "campus_graph:uw": _graph_ok(),
            "uw_faculty": _ok(100),
        },
    )
    summary["sources"]["professor_tracking"] = {
        "status": "error",
        "error": "ledger write failed",
        "publication_status": "local_only_not_in_refresh_artifact",
    }

    verdict = evaluate_refresh_summary(
        summary,
        schools={"uw"},
        national=False,
        deep=True,
        require_tracking=False,
    )

    assert verdict["ready"] is True
    assert verdict["status"] == "degraded"
    assert any("local-only" in warning for warning in verdict["warnings"])


def test_budget_deferred_source_is_degraded_not_blocked():
    """A source the run's wall-clock budget never started must not block the
    schools that DID finish from publishing — that is the entire point of the
    budget (#712). The contract predates those statuses and rejected anything
    that was not exactly "ok", so refresh_all exited 2 and the workflow threw
    away the whole run: the precise loss the budget was added to prevent.

    Safe to publish: a deferred source wrote nothing, so its school keeps the
    records from its previous refresh, and deactivate_stale_faculty only
    considers sources reporting "ok" — it provably cannot retire them.
    """
    verdict = evaluate_refresh_summary(
        _summary(
            {"uw"},
            {
                "campus_graph:uw": _graph_ok(),
                "uw_faculty": {"status": "deferred_deadline"},
            },
        ),
        schools={"uw"},
        national=False,
        deep=True,
    )

    assert verdict["ready"] is True
    assert verdict["status"] == "degraded"
    assert any("time budget" in warning for warning in verdict["warnings"])


def test_budget_truncated_source_is_degraded_not_blocked():
    """Same for a source cut mid-flight (#714): its partial harvest merged
    (upsert-only, richer-guard), and stale retirement skips it, so the shard
    publishes what it has rather than losing every school in the run."""
    verdict = evaluate_refresh_summary(
        _summary(
            {"uw"},
            {
                "campus_graph:uw": _graph_ok(),
                "uw_faculty": {
                    "status": "partial_deadline",
                    "fetched": 40,
                    "skipped_departments": 12,
                },
            },
        ),
        schools={"uw"},
        national=False,
        deep=True,
    )

    assert verdict["ready"] is True
    assert verdict["status"] == "degraded"
    assert any("time budget" in warning for warning in verdict["warnings"])


def test_budget_status_does_not_excuse_an_empty_completed_source():
    """The budget exemption must not launder an empty completed source.

    A source that finished and found nothing is NOT "stopped at the run time
    budget", and must not be reported as though it were - the two have
    different causes and different fixes. It gets its own degradation kind.
    """
    verdict = evaluate_refresh_summary(
        _summary(
            {"uw"},
            {
                "campus_graph:uw": _graph_ok(),
                "uw_faculty": _ok(0),
            },
        ),
        schools={"uw"},
        national=False,
        deep=True,
    )

    assert verdict["ready"] is True
    kinds = {
        item["kind"] for item in verdict["degradations"]
        if item["source"] == "uw_faculty"
    }
    assert kinds == {"suspicious_zero"}
    assert "time_budget" not in kinds
    assert any("emitted zero records" in warning for warning in verdict["warnings"])


def test_every_budget_status_the_engine_emits_is_known_to_the_contract():
    """Pin the producer's status vocabulary to the contract's. refresh_all
    grew two statuses (#712, #714) that the contract had never heard of, and
    nothing failed until a real run hit the budget. A new status added to
    refresh_all without a decision here must fail this test instead.
    """
    import re
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[1]
        / "src" / "collectors" / "refresh_all.py"
    ).read_text(encoding="utf-8")
    emitted = set(re.findall(r'"status": "([a-z_]+)"', source))
    emitted |= set(re.findall(r'\["status"\] = "([a-z_]+)"', source))

    from src.collectors.refresh_contract import (
        CONDITION_REFRESH_STATUSES,
        RELEASABLE_INCOMPLETE_STATUSES,
    )

    # Condition progress is a separate report, not a collector source status.
    known = {"ok", "error"} | RELEASABLE_INCOMPLETE_STATUSES | CONDITION_REFRESH_STATUSES
    assert emitted <= known, (
        f"refresh_all emits status(es) the release contract has never been "
        f"told how to judge: {sorted(emitted - known)}. Decide explicitly: "
        f"blocking, or releasable-with-warning."
    )


def test_degradations_are_keyed_for_the_operator_queue():
    """A warning nobody can dedupe is a warning nobody tracks.

    #725 stopped an unreachable seed from vetoing publication, which is
    right — but it left the gap visible only as prose in a run log. These
    keys are what let ops-scan open one incident per gap and close it when
    a later run stops reporting it.
    """
    graph = _graph_ok(fetched=12)
    graph["crawl_sources_expected"] = 6
    graph["crawl_sources_loaded"] = 0
    graph["live_pages_attempted"] = 9
    graph["live_pages_loaded"] = 0
    graph["seed_pages_expected"] = 9
    graph["seed_pages_loaded"] = 0
    graph["seed_pages_failed"] = 9
    graph["crawl_errors"] = ["umich_urop_hub: seed fetch failed: https://x"]

    verdict = evaluate_refresh_summary(
        _summary(
            {"uw"},
            {
                "campus_graph:uw": graph,
                "uw_faculty": _ok(100),
            },
        ),
        schools={"uw"},
        national=False,
        deep=True,
    )

    assert verdict["ready"] is True
    keys = {(d["kind"], d["source"]) for d in verdict["degradations"]}
    assert ("dark_crawl", "campus_graph:uw") in keys
    assert ("crawl_errors", "campus_graph:uw") in keys
    # Every degradation must also read as prose, and vice versa: one list
    # cannot quietly grow past the other.
    assert len(verdict["degradations"]) <= len(verdict["warnings"])
    assert all(
        isinstance(d.get("detail"), str) and d["detail"]
        for d in verdict["degradations"]
    )


def test_a_clean_run_reports_no_degradations():
    verdict = evaluate_refresh_summary(
        _summary(
            {"uw"},
            {
                "campus_graph:uw": _graph_ok(),
                "uw_faculty": _ok(100),
                "deactivate_stale_faculty": {
                    "status": "ok",
                    "skipped_partial_scrape": [],
                },
            },
        ),
        schools={"uw"},
        national=False,
        deep=True,
    )

    assert verdict["ready"] is True
    assert verdict["degradations"] == []


def test_a_budget_stop_is_a_keyed_degradation():
    verdict = evaluate_refresh_summary(
        _summary(
            {"uw"},
            {
                "campus_graph:uw": _graph_ok(),
                "uw_faculty": {"status": "partial_deadline", "fetched": 0},
            },
        ),
        schools={"uw"},
        national=False,
        deep=True,
    )

    assert verdict["ready"] is True
    assert {
        (d["kind"], d["source"], d["detail"]) for d in verdict["degradations"]
    } == {("time_budget", "uw_faculty", "partial_deadline")}


def test_one_broken_school_no_longer_withholds_the_others():
    """2026-08-08: UCSB's sitemap errored and fifteen schools lost their run.

    Publication is per shard file, so the verdict is too. The broken school
    keeps its previously committed shard; the rest publish.
    """
    graph = _graph_ok(fetched=20)
    verdict = evaluate_refresh_summary(
        _summary(
            {"ucsb", "umich", "caltech"},
            {
                "campus_graph:ucsb": graph,
                "campus_graph:umich": _graph_ok(fetched=12),
                "campus_graph:caltech": _graph_ok(fetched=31),
                "ucsb_faculty": _ok(300),
                "umich_faculty": _ok(1420),
                "caltech_faculty": _ok(469),
                "ucsb_urca_projects": {
                    "status": "error",
                    "error": "URCA sitemap evidence is incomplete",
                },
            },
        ),
        schools={"ucsb", "umich", "caltech"},
        national=False,
        deep=True,
    )

    assert verdict["ready"] is False
    assert verdict["publishable"] == ["caltech", "umich"]
    assert verdict["by_unit"]["ucsb"]["ready"] is False
    assert any(
        "ucsb_urca_projects" in reason
        for reason in verdict["by_unit"]["ucsb"]["reasons"]
    )
    assert verdict["by_unit"]["umich"]["reasons"] == []
    assert verdict["structural_reasons"] == []


def test_a_structural_failure_publishes_nothing():
    """A shard that does not match the request invalidates every unit.

    Per-school publication is only safe while the summary can be trusted to
    describe the run that produced it.
    """
    summary = _summary(
        {"uw", "wisc"},
        {
            "campus_graph:uw": _graph_ok(),
            "campus_graph:wisc": _graph_ok(),
            "uw_faculty": _ok(100),
            "wisc_faculty": _ok(100),
        },
    )
    summary["shard"] = {"schools": ["uw"], "national": False}

    verdict = evaluate_refresh_summary(
        summary, schools={"uw", "wisc"}, national=False, deep=True
    )

    assert verdict["ready"] is False
    assert verdict["publishable"] == []
    assert verdict["structural_reasons"]
    assert all(not v["ready"] for v in verdict["by_unit"].values())


def test_a_clean_shard_publishes_every_unit_it_targeted():
    verdict = evaluate_refresh_summary(
        _summary(
            {"uw", "wisc"},
            {
                "campus_graph:uw": _graph_ok(),
                "campus_graph:wisc": _graph_ok(),
                "uw_faculty": _ok(100),
                "wisc_faculty": _ok(100),
                "deactivate_stale_faculty": {
                    "status": "ok",
                    "skipped_partial_scrape": [],
                },
            },
        ),
        schools={"uw", "wisc"},
        national=False,
        deep=True,
    )

    assert verdict["ready"] is True
    assert verdict["publishable"] == ["uw", "wisc"]


def test_a_broken_national_source_withholds_only_national():
    verdict = evaluate_refresh_summary(
        _summary(
            None,
            {
                key: (
                    {"status": "error", "error": "NSF API 500"}
                    if key == "nsf_reu" else _ok(3)
                )
                for key in NATIONAL_SOURCES
            },
            national=True,
        ),
        schools=None,
        national=True,
        deep=True,
    )

    assert verdict["ready"] is False
    assert verdict["publishable"] == []
    assert verdict["by_unit"]["national"]["ready"] is False


# ---------------------------------------------------------------------------
# The UC Berkeley shape, from the run recorded on 2026-09-05: 56 sources, 55
# harvesting cleanly, one silent zero, and five departments scraping 94-100%
# of their stored counts. That run published nothing for a fourth consecutive
# week, and 3,062 records went on aging.
# ---------------------------------------------------------------------------

_UCB_PARTIAL = [
    "ucb_datascience_faculty", "ucb_econ_faculty", "ucb_ling_faculty",
    "ucb_scandinavian_faculty", "ucb_soc_faculty",
]


def _ucb_summary(**over):
    """UCB as it actually ran: every source ok except the ones named here."""
    sources = {
        key: _ok(40)
        for key in expected_sources({"ucb"}, national=False, deep=True)
    }
    sources["ucb_campus"] = _graph_ok()
    sources["ucb_eecs_faculty"] = {
        "status": "suspicious_zero", "fetched": 0,
        "suspicious_zero_baseline": 144, "zero_class": "suspicious_zero",
    }
    sources["deactivate_stale_faculty"] = {
        "status": "ok",
        "skipped_partial_scrape": list(_UCB_PARTIAL),
    }
    sources.update(over)
    return evaluate_refresh_summary(
        _summary({"ucb"}, sources), schools={"ucb"}, national=False, deep=True,
    )


class TestUcbShardIsolation:
    def test_healthy_departments_publish_while_one_is_dead_and_five_are_short(self):
        verdict = _ucb_summary()
        assert verdict["ready"] is True
        assert verdict["publishable"] == ["ucb"]
        assert verdict["reasons"] == []

    def test_the_school_is_partially_degraded_not_blocked(self):
        verdict = _ucb_summary()
        assert verdict["status"] == "degraded"
        assert verdict["by_unit"]["ucb"]["ready"] is True

    def test_a_suspicious_zero_is_not_published_as_data(self):
        """It degrades and keeps its baseline; nothing claims it was seen."""
        verdict = _ucb_summary()
        zero = [d for d in verdict["degradations"]
                if d["kind"] == "suspicious_zero"]
        assert [d["source"] for d in zero] == ["ucb_eecs_faculty"]
        assert "144" in zero[0]["detail"]

    def test_a_source_robots_txt_shuts_out_degrades_in_its_own_words(self):
        """The same verdict as any zero that is not a success, and the text
        says the run asked for nothing rather than that the source failed."""
        verdict = _ucb_summary(ucb_eecs_faculty={
            "status": "suspicious_zero", "fetched": 0, "suspicious_zero_baseline": 144,
            "zero_class": "suspicious_zero", "zero_reason": "robots_disallowed"})
        zero = [d for d in verdict["degradations"] if d["kind"] == "suspicious_zero"]
        assert [d["source"] for d in zero] == ["ucb_eecs_faculty"]
        assert zero[0]["detail"] == "not read (robots.txt), 144 record(s) kept"
        said = [w for w in verdict["warnings"] if "ucb_eecs_faculty" in w]
        assert said and all("robots.txt shuts out every roster address" in w for w in said)
        assert not any("emitted zero records" in w for w in said)
        assert verdict["ready"] is True and verdict["publishable"] == ["ucb"]
        assert verdict["status"] == "degraded"

    def test_a_source_whose_site_refuses_it_degrades_in_its_own_words(self):
        verdict = _ucb_summary(ucb_eecs_faculty={
            "status": "suspicious_zero", "fetched": 0, "suspicious_zero_baseline": 144,
            "zero_class": "suspicious_zero", "zero_reason": "refused"})
        zero = [d for d in verdict["degradations"] if d["kind"] == "suspicious_zero"]
        assert [d["source"] for d in zero] == ["ucb_eecs_faculty"]
        assert zero[0]["detail"] == "not read (the site refuses the request), 144 record(s) kept"
        said = [w for w in verdict["warnings"] if "ucb_eecs_faculty" in w]
        assert said and all("its site refuses the request at every roster address" in w for w in said)
        assert not any("emitted zero records" in w or "robots.txt" in w for w in said)
        assert all("are preserved untouched and the school still publishes" in w for w in said)
        assert verdict["ready"] is True and verdict["publishable"] == ["ucb"]
        assert verdict["status"] == "degraded"

    def test_a_refused_source_whose_rows_another_list_dated_says_so(self):
        verdict = _ucb_summary(ucb_eecs_faculty={
            "status": "suspicious_zero", "fetched": 0, "attested": 120, "suspicious_zero_baseline": 144,
            "zero_class": "suspicious_zero", "zero_reason": "refused"})
        said = [w for w in verdict["warnings"] if "ucb_eecs_faculty" in w]
        assert said and all("144 record(s) the corpus holds for it are preserved, 120 of them dated by another "
                            "official list that names them, and the school still publishes" in w for w in said)
        assert not any("untouched" in w for w in said)
        assert verdict["status"] == "degraded" and verdict["publishable"] == ["ucb"]

    def test_every_short_department_is_reported_individually(self):
        """One incident per source, so a second one going short is visible."""
        verdict = _ucb_summary()
        short = sorted(d["source"] for d in verdict["degradations"]
                       if d["kind"] == "partial_scrape")
        assert short == sorted(_UCB_PARTIAL)

    def test_one_dead_department_does_not_veto_unrelated_schools(self):
        """The between-school half of the invariant, which already held."""
        sources = {
            key: _ok(40)
            for key in expected_sources({"ucb", "uw"}, national=False, deep=True)
        }
        sources["ucb_campus"] = _graph_ok()
        sources["campus_graph:uw"] = _graph_ok()
        sources["ucb_eecs_faculty"] = {
            "status": "suspicious_zero", "fetched": 0,
            "suspicious_zero_baseline": 144,
        }
        sources["deactivate_stale_faculty"] = {
            "status": "ok", "skipped_partial_scrape": list(_UCB_PARTIAL),
        }
        verdict = evaluate_refresh_summary(
            _summary({"ucb", "uw"}, sources),
            schools={"ucb", "uw"}, national=False, deep=True,
        )
        assert verdict["publishable"] == ["ucb", "uw"]

    def test_a_structural_fault_still_withholds_everything(self):
        """Degrading a department must not have loosened the real blocks.

        A reason nobody can pin to a shard describes the run itself, and
        publishing on that evidence would be a guess.
        """
        verdict = _ucb_summary(**{"ucb_stat_faculty": {"status": "error",
                                                       "error": "boom"}})
        assert verdict["ready"] is False
        assert verdict["publishable"] == []

    def test_an_error_status_still_blocks_its_own_school(self):
        verdict = _ucb_summary(**{"ucb_chem_faculty": {"status": "error",
                                                       "error": "boom"}})
        assert verdict["by_unit"]["ucb"]["ready"] is False


def test_b55_partial_failure_can_publish_but_not_claim_complete_success():
    info = _graph_ok(status="partial_failure", condition_capture_counts={"captured": 0, "empty": 0, "unsupported": 1, "failed": 0}, condition_capture_complete=False)
    summary = _summary({"uw"}, {"campus_graph:uw": info, "uw_faculty": _ok(100)})
    verdict = evaluate_refresh_summary(summary, schools={"uw"}, national=False, deep=True, require_tracking=False)
    assert verdict["ready"] is True
    assert verdict["status"] == "degraded"
    assert verdict["publishable"] == ["uw"]
    assert any(item["kind"] == "partial_failure" for item in verdict["degradations"])


def test_b55_partial_failure_does_not_bypass_malformed_deep_evidence():
    info = _graph_ok(status="partial_failure", seed_pages_loaded=9)
    verdict = evaluate_refresh_summary(_summary({"uw"}, {"campus_graph:uw": info, "uw_faculty": _ok(100)}),
                                      schools={"uw"}, national=False, deep=True, require_tracking=False)
    assert verdict["ready"] is False


def test_b55_forged_ok_with_failed_capture_is_still_degraded():
    info = _graph_ok(condition_capture_counts={"captured": 0, "empty": 0, "unsupported": 0, "failed": 1}, condition_capture_complete=False)
    verdict = evaluate_refresh_summary(_summary({"uw"}, {"campus_graph:uw": info, "uw_faculty": _ok(100)}),
                                      schools={"uw"}, national=False, deep=True, require_tracking=False)
    assert verdict["status"] == "degraded"
