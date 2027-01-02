"""Results-page view rows (M74): the view pass reads each card's own values
without projecting a card for every visible row.

A snapshot keeps one `_MatchViewRow` per visible row and projects cards only
for the rows a response serves. These tests hold the row built straight from
a canonical record equal to the row read off the full card, the view pass over
rows equal to the view pass over cards, and the page cards equal to
`_match_card`, so the switch cannot change a response.
"""

import copy
import os
import sys
from datetime import date

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import backend.routes.matches as m_module
from backend.main import app
from backend.schemas import MatchViewState
from src.matcher import ranker
from src.matcher.ranker import MatchResult
from tests.test_public_contact_projection import CONTACT_VARIANTS

client = TestClient(app)


def _listing(ident: str, **overrides) -> dict:
    base = {
        "id": ident,
        "title": f"Robotics Research {ident}",
        "organization": "Example University",
        "department": "Computer Science",
        "opportunity_type": "research",
        "source": "example_board",
        "source_type": "campus_program",
        "school": "uiuc",
        "audience": "open",
        "paid": "yes",
        "on_campus": True,
        "is_rolling": False,
        "deadline": "2099-01-15",
        "posted_date": "2026-09-01",
        "url": f"https://example.edu/{ident}",
        "contact_email": f"{ident}@example.edu",
        "description_clean": "Machine learning for robot perception.",
        "keywords": ["machine learning", "robotics"],
        "eligibility": {"international_friendly": "yes", "skills_required": ["Python"]},
        "application": {"application_url": f"https://example.edu/{ident}/apply"},
        "metadata": {"is_active": True},
    }
    base.update(overrides)
    return base


def test_stamp_only_deadline_stays_an_estimate_on_the_card_and_in_filters():
    listing = _listing("source-stamped", deadline="2026-03-01",
                       metadata={"inferred_fields": {"deadline": "estimate:award_start"}})
    card = m_module._match_card(listing)
    assert card["deadline"] == "2026-03-01"
    assert card["deadline_is_estimate"] is True
    assert m_module._view_row_from_card(card).deadline is None
    assert m_module._match_view_row(listing).deadline is None


def _faculty(ident: str, **overrides) -> dict:
    base = {
        "id": ident,
        "title": "Prof. Jane Doe",
        "pi_name": "Jane Doe",
        "faculty_title": "Lecturer",
        "organization": "Example University",
        "department": "Electrical & Computer Engineering",
        "opportunity_type": "research",
        "source": "example_faculty",
        "source_type": "faculty_research",
        "school": "ucb",
        "url": f"https://example.edu/people/{ident}",
        "description_clean": "Research on power electronics at example dot edu.",
        "keywords": ["power electronics", "control systems"],
        "eligibility": {"international_friendly": "yes", "majors": ["EECS"]},
        "application": {"application_url": f"https://example.edu/{ident}"},
        "metadata": {"is_active": True, "research_areas_raw": "Power & Energy"},
    }
    base.update(overrides)
    return base


def _records() -> list[dict]:
    """Records that exercise every step between a record and its card's view."""
    records = [
        _listing("plain"),
        _listing("title-email", title="Email jane@example.edu about the lab"),
        _listing("org-email", organization="jane at example dot edu"),
        _listing("dept-email", department="Contact: jane[at]example[dot]edu"),
        _listing("source-email", source="feed jane@example.edu"),
        _listing("school-email", school="jane@example.edu", audience="jane@example.edu"),
        _listing("paid-email", paid="jane@example.edu", posted_date="jane@example.edu"),
        _listing(
            "keywords-email",
            keywords=["machine learning", "coordinator@example.edu", 7, None,
                      ["nested", "jane@example.edu"], {"k": "jane@example.edu"}],
        ),
        _listing("intl-email", eligibility={"international_friendly": "jane@example.edu"}),
        _listing("eligibility-list", eligibility=["not", "a", "dict"]),
        _listing("suffix-open", title="Summer Lab (applications open)"),
        _listing("suffix-page-says-open", title="Summer Lab (applications open)", source="example_research_programs",
                 description="Our summary.\n\nFrom the program page: Applications are now open.",
                 metadata={"is_active": True, "seed_page_verified": True}),
        _listing("suffix-closed", title="Summer Lab (applications open)",
                 metadata={"is_active": True, "listing_status": "closed"}),
        _listing("suffix-note-passed", title="Summer Lab (applications open)", source="jhu_research_programs",
                 deadline=None, metadata={"is_active": True,
                                          "deadline_note": "2025 cohort applications were due January 24, 2025"}),
        _listing("passed", deadline="2020-01-01"),
        _listing("estimate", deadline_is_estimate=True),
        _listing("inferred-deadline",
                 metadata={"is_active": True, "inferred_fields": {"deadline": "estimate:award"}}),
        _listing("bad-deadline", deadline="soon"),
        _listing("no-description", description_clean=None,
                 description_raw="Raw text naming jane@example.edu"),
        _listing("empty-description", description_clean=""),
        _listing("no-title", title=None),
        _listing("numeric-title", title=12345),
        _listing("rolling", is_rolling=True, deadline=None),
        _listing("off-campus", on_campus=False, audience="unknown", school=None),
        _listing("no-scope", school=None),
        _listing("unknown-kind", source_type=None, title="Lab (applications open)"),
        _listing("unreviewed-kind", source_type="mystery_feed"),
        _listing("source-type-email", source_type="jane@example.edu"),
        _faculty("faculty"),
        _faculty("faculty-prof", faculty_title="Professor of EECS"),
        _faculty("faculty-email", description_clean="Write to jane.doe@example.edu."),
        _faculty("faculty-suffix", title="Jane Doe (applications open)", pi_name=""),
        _faculty("faculty-not-accepting",
                 description_clean="Not currently accepting undergraduate students."),
    ]
    for index, variant in enumerate(CONTACT_VARIANTS):
        records.append(_listing(f"variant-description-{index}", description_clean=variant))
        records.append(_listing(f"variant-title-{index}", title=f"Lab {variant}"))
        records.append(_listing(f"variant-keyword-{index}", keywords=["robotics", variant]))
    for record in records:
        if record.get("title") is None:
            del record["title"]
        if record.get("source_type") is None:
            del record["source_type"]
    return records


RECORDS = _records()


@pytest.mark.parametrize("record", RECORDS, ids=[record["id"] for record in RECORDS])
def test_the_row_built_from_the_record_is_the_row_read_off_its_card(record):
    before = copy.deepcopy(record)

    built = m_module._match_view_row(record)
    memoized = m_module._match_view_row(record, m_module._memoized(m_module.contains_embedded_email))
    read = m_module._view_row_from_card(m_module._match_card(record), record=record)

    assert built == read
    assert memoized == read
    assert built.record is record
    assert record == before, "building a view row must not touch the canonical record"


def _results(records: list[dict]) -> list[MatchResult]:
    buckets = ("high_priority", "good_match", "reach")
    return [
        MatchResult(
            opportunity_id=record["id"],
            eligibility_score=60.0,
            readiness_score=60.0,
            upside_score=60.0,
            final_score=40.0 + index % 50,
            bucket=buckets[index % 3],
            reasons_fit=[f"Fit {index}"],
            reasons_gap=[],
            next_steps=[],
            field_relevant=index % 2 == 0,
        )
        for index, record in enumerate(records)
    ]


_TODAY = date(2026, 10, 11).isoformat()
VIEWS = [
    {},
    {"tab": "all"},
    {"tab": "good_match"},
    {"tab": "reach"},
    {"tab": "starred", "favorite_ids": ["plain", "faculty", "title-email"]},
    {"tab": "all", "dismissed_ids": ["plain", "faculty"]},
    {"tab": "all", "dismissed_ids": ["plain"], "show_dismissed": True},
    {"tab": "all", "paid": "yes"},
    {"tab": "all", "paid": "no"},
    {"tab": "all", "intl": "yes"},
    {"tab": "all", "source": "example_faculty"},
    {"tab": "all", "source": "[email redacted]"},
    {"tab": "all", "on_campus": "yes"},
    {"tab": "all", "on_campus": "no"},
    {"tab": "all", "deadline": "rolling"},
    {"tab": "all", "deadline": "30"},
    {"tab": "all", "deadline": "passed"},
    {"tab": "all", "scope": "campus"},
    {"tab": "all", "scope": "open"},
    {"tab": "all", "min_score": 60},
    {"tab": "all", "sort_by": "newest"},
    {"tab": "all", "sort_by": "deadline"},
    {"tab": "all", "search_query": "machine learning"},
    {"tab": "all", "search_query": "ml"},
    {"tab": "all", "search_query": "edu"},
    {"tab": "all", "search_query": "@"},
    {"tab": "all", "search_query": "jane"},
    {"tab": "all", "search_query": "coordinator"},
    {"tab": "all", "search_query": "example"},
    {"tab": "all", "search_query": "email"},
    {"tab": "all", "search_query": "redacted"},
    {"tab": "all", "search_query": "["},
    {"tab": "all", "search_query": "lab"},
    {"tab": "all", "search_query": "fit 3"},
    {"tab": "high_priority", "search_query": "robotics", "sort_by": "deadline", "paid": "yes"},
]


@pytest.mark.parametrize("overrides", VIEWS, ids=[str(view) for view in VIEWS])
def test_the_view_pass_over_rows_answers_as_it_did_over_cards(overrides):
    results = _results(RECORDS)
    cards = {record["id"]: m_module._match_card(record) for record in RECORDS}
    rows = {record["id"]: m_module._match_view_row(record) for record in RECORDS}
    view = MatchViewState(**{"today": _TODAY, **overrides})

    on_cards = m_module._apply_match_view(results, cards, view, "uiuc")
    on_rows = m_module._apply_match_view_rows(results, rows, view, "uiuc")

    assert on_rows == on_cards


def test_a_redacted_contact_is_not_searchable():
    """Search reads the card's text, so an address the card hides finds nothing."""
    record = _listing(
        "hidden-contact",
        description_clean="Questions to jane.doe@example.edu about robot perception.",
        keywords=["robotics"],
    )
    rows = {record["id"]: m_module._match_view_row(record)}
    results = _results([record])

    def found(query: str) -> list[str]:
        view = MatchViewState(today=_TODAY, tab="all", search_query=query)
        filtered, *_ = m_module._apply_match_view_rows(results, rows, view, "uiuc")
        return [result.opportunity_id for result in filtered]

    assert found("robotics") == ["hidden-contact"]
    for query in ("jane.doe", "@", "example.edu", "robot perception"):
        assert found(query) == [], query


def test_our_own_words_around_a_topic_are_not_searchable():
    """A search for "AI" listed every professor whose line begins "Matches
    topics AI added to your interests"."""
    lines = {
        "one": "Matches topics AI added to your interests: microbial ecology",
        "two": "Matches your interests: microbial genomics",
        "three": "Topics AI added to your interests align with topics we inferred for Prof. Lee",
    }
    records = [_listing(ident) for ident in lines]
    rows = {record["id"]: m_module._match_view_row(record) for record in records}
    results = _results(records)
    for result in results:
        result.reasons_fit = [lines[result.opportunity_id]]

    def found(query: str) -> list[str]:
        view = MatchViewState(today=_TODAY, tab="all", search_query=query)
        filtered, *_ = m_module._apply_match_view_rows(results, rows, view, "uiuc")
        return sorted(result.opportunity_id for result in filtered)

    for query in ("AI", "added", "your interests", "inferred"):
        assert found(query) == [], query
    assert (found("microbial"), found("ecology")) == (["one", "two"], ["one"])


# M104: "illinois.edu" found two results through a professor's homepage and a
# program short link inside the description, neither of which the card shows.
WEB_ADDRESS_RECORDS = [
    _listing(
        "linked",
        title="Robot Perception Lab",
        description_clean=(
            "Details at https://croy.web.engr.illinois.edu/, www.cs.illinois.edu/robots "
            "and go.illinois.edu/FGSRP. Robot perception projects."
        ),
    ),
    _listing(
        "worded",
        title="Prairie Restoration",
        description_clean="Field work across Illinois prairies; apply at go.illinois.edu/prairie.",
    ),
    _listing("titled", title="Illinois Robotics Scholars", description_clean="See https://illinois.edu/."),
    _listing("organized", organization="University of Illinois Urbana-Champaign",
             description_clean="Apply at go.illinois.edu/apply."),
    _listing("degrees", description_clean="M.Phil and D.Sc holders who know ASP.NET and C.elegans biology.The lab"),
]


def test_a_web_address_in_the_description_is_not_searchable():
    """Search reads words a student can read: a URL or bare domain in the
    description is no reason to match, the rest of the card still is."""
    rows = {record["id"]: m_module._match_view_row(record) for record in WEB_ADDRESS_RECORDS}
    results = _results(WEB_ADDRESS_RECORDS)

    def found(query: str) -> list[str]:
        view = MatchViewState(today=_TODAY, tab="all", search_query=query)
        filtered, *_ = m_module._apply_match_view_rows(results, rows, view, "uiuc")
        return sorted(result.opportunity_id for result in filtered)

    for query in ("illinois.edu", "go.illinois.edu", "https", "www", "croy", "fgsrp", "edu", "robots"):
        assert found(query) == [], query
    assert found("robot perception") == ["linked"]
    assert found("illinois") == ["organized", "titled", "worded"]
    assert found("prairies") == ["worded"]
    for query in ("m.phil", "d.sc", "asp.net", "c.elegans", "biology.the"):
        assert found(query) == ["degrees"], query


@pytest.fixture
def match_env(monkeypatch):
    from tests.test_match_consistency import _opp, _varied_corpus

    corpus = sorted(
        [*_varied_corpus(), _opp("opp-email", description_clean="Mail opp@example.edu")],
        key=lambda record: record["id"],
    )
    ranker_state = (
        ranker._corpus_ref,
        ranker._corpus_rows,
        ranker._static_cache,
        ranker._sim_matrix,
        dict(ranker._kw_word_res),
    )
    ranker.register_corpus(corpus)
    monkeypatch.setattr(m_module, "load_opportunities_generation", lambda: (corpus, "view-rows"))
    monkeypatch.setattr(m_module, "load_opportunities_by_id", lambda: {o["id"]: o for o in corpus})
    monkeypatch.setattr(m_module, "_SNAPSHOT_TTL_SECONDS", 300)
    m_module._match_snapshots.clear()
    yield corpus
    m_module._match_snapshots.clear()
    with ranker.corpus_generation_lock:
        (
            ranker._corpus_ref,
            ranker._corpus_rows,
            ranker._static_cache,
            ranker._sim_matrix,
            old_keyword_res,
        ) = ranker_state
        ranker._kw_word_res.clear()
        ranker._kw_word_res.update(old_keyword_res)


def test_a_page_projects_cards_only_for_its_own_rows(match_env, monkeypatch):
    from tests.test_match_consistency import _profile

    projected: list[str] = []
    real_match_card = m_module._match_card

    def counting_match_card(opportunity):
        projected.append(opportunity["id"])
        return real_match_card(opportunity)

    monkeypatch.setattr(m_module, "_match_card", counting_match_card)
    body = {"profile": _profile(), "view": {"tab": "all", "today": _TODAY}, "page_size": 3}

    response = client.post("/api/matches/view", json=body)

    assert response.status_code == 200, response.text
    page = response.json()
    assert page["filtered_total"] > 3
    served = [row["opportunity_id"] for row in page["results"]]
    assert projected == served
    by_id = {record["id"]: record for record in match_env}
    for row in page["results"]:
        expected = m_module._public_match_payload(real_match_card(by_id[row["opportunity_id"]]))
        assert row["opportunity"] == expected

    # The next page projects its own rows; the first page's are kept.
    projected.clear()
    again = client.post("/api/matches/view", json=body)
    assert again.json() == page
    assert projected == []
    following = client.post("/api/matches/view", json={**body, "cursor": page["next_cursor"]})
    assert following.status_code == 200, following.text
    assert projected == [row["opportunity_id"] for row in following.json()["results"]]


def test_a_snapshot_is_not_served_into_the_next_utc_day(match_env, monkeypatch):
    """Cards are projected when a page is served and their truth reads the UTC
    day, so a list ranked on one UTC day is not served on the next even while
    the host's own calendar has not turned."""
    from src import evidence as evidence_module
    from tests.test_match_consistency import _profile

    utc = {"today": date(2026, 10, 11)}
    monkeypatch.setattr(evidence_module, "_today", lambda: utc["today"])
    rankings: list[int] = []
    real_rank = m_module.rank_visible_universe

    def counting_rank(*args, **kwargs):
        rankings.append(1)
        return real_rank(*args, **kwargs)

    monkeypatch.setattr(m_module, "rank_visible_universe", counting_rank)
    body = {"profile": _profile(), "view": {"tab": "all", "today": _TODAY}, "page_size": 3}

    assert client.post("/api/matches/view", json=body).status_code == 200
    assert client.post("/api/matches/view", json=body).status_code == 200
    assert len(rankings) == 1

    utc["today"] = date(2026, 10, 12)
    assert client.post("/api/matches/view", json=body).status_code == 200
    assert len(rankings) == 2


@pytest.fixture
def view_row_table(monkeypatch):
    monkeypatch.setattr(m_module, "_active_corpus_identity", None)
    monkeypatch.setattr(m_module, "_match_view_rows", {})
    monkeypatch.setattr(m_module, "_match_snapshots", {})
    built: list[str] = []
    real_row = m_module._match_view_row

    def recording_row(opportunity, redacts=m_module.contains_embedded_email):
        built.append(opportunity["id"])
        return real_row(opportunity, redacts)

    monkeypatch.setattr(m_module, "_match_view_row", recording_row)
    return built


def test_rows_of_the_active_generation_are_built_once(view_row_table):
    corpus = [_listing(f"kept-{n}") for n in range(3)]
    identity = m_module._activate_corpus_generation(corpus)
    ids = {record["id"] for record in corpus}

    first = m_module._snapshot_view_rows(corpus, ids, identity)
    again = m_module._snapshot_view_rows(corpus, ids, identity)

    assert view_row_table == [record["id"] for record in corpus]
    assert again == first
    assert all(first[record["id"]].record is record for record in corpus)


def _petit_program() -> dict:
    return _listing("petit", title="Petit Scholars (applications open)", source="gatech_research_programs",
                    description="Our summary.\n\nFrom the program page: Applications are now open.",
                    deadline=None, metadata={"is_active": True, "seed_page_verified": True,
                                             "deadline_note": "2027 cohort applications were due "
                                             "Sept. 15, 2026; dates for the next cohort are not posted yet"})


def test_a_row_whose_note_window_ends_later_is_not_kept_past_its_day(view_row_table, monkeypatch):
    """M90: a configured program's suffix goes once every date its deadline
    note gives is two UTC days back, and the row stays visible. A row shared
    from an earlier day of the generation would keep the suffix searchable
    after the card dropped it."""
    from src import evidence as evidence_module

    utc = {"today": date(2026, 9, 16)}
    monkeypatch.setattr(evidence_module, "_today", lambda: utc["today"])
    program = _petit_program()
    corpus = [program, _listing("kept")]
    identity = m_module._activate_corpus_generation(corpus)
    ids = {record["id"] for record in corpus}

    assert m_module._snapshot_view_rows(corpus, ids, identity)["petit"].title == "Petit Scholars (applications open)"
    utc["today"] = date(2026, 9, 17)
    rows = m_module._snapshot_view_rows(corpus, ids, identity)

    assert rows["petit"].title == "Petit Scholars"
    # Only that row is built again, and once its window has ended it is shared.
    assert view_row_table == ["petit", "kept", "petit"]
    m_module._snapshot_view_rows(corpus, ids, identity)
    assert view_row_table == ["petit", "kept", "petit"]


def test_a_reload_during_a_build_leaves_no_old_row_in_the_table(view_row_table, monkeypatch):
    """The ranking keeps its rows, but a reload that emptied the table while
    they were built must not find them there: each one holds an old record."""
    old = [_listing(f"old-{n}") for n in range(4)]
    new = [_listing(f"new-{n}") for n in range(4)]
    identity = m_module._activate_corpus_generation(old)
    recording_row = m_module._match_view_row

    def reloading_row(opportunity, redacts=m_module.contains_embedded_email):
        if len(view_row_table) == 1:
            m_module._activate_corpus_generation(new)
        return recording_row(opportunity, redacts)

    monkeypatch.setattr(m_module, "_match_view_row", reloading_row)

    rows = m_module._snapshot_view_rows(old, {record["id"] for record in old}, identity)

    assert m_module._active_corpus_identity == id(new)
    assert all(rows[record["id"]].record is record for record in old)
    assert m_module._match_view_rows == {}


def test_no_ascii_character_is_a_format_control():
    """contains_embedded_email skips the per-character format-control scan
    for ASCII text; that is exact only while no ASCII character is one."""
    import unicodedata

    from backend.lib.public_projection import _format_control_views

    assert not [code for code in range(128) if unicodedata.category(chr(code)) == "Cf"]
    for text in ("plain ascii text", "jane​@example.edu", "a­b﻿c", "用户⁠艾特"):
        spaced = "".join(" " if unicodedata.category(c) == "Cf" else c for c in text)
        removed = "".join(c for c in text if unicodedata.category(c) != "Cf")
        assert _format_control_views(text) == (spaced, removed)


def test_a_row_built_across_midnight_utc_is_not_shared(view_row_table, monkeypatch):
    """Whether a row's title can still change is asked before the row is
    built: a row built on 16 Sept with the suffix and judged on 17 Sept would
    be shared with it for the rest of the generation (review M90)."""
    from src import evidence as evidence_module

    utc = {"today": date(2026, 9, 16)}
    monkeypatch.setattr(evidence_module, "_today", lambda: utc["today"])
    recording = m_module._match_view_row

    def build_then_midnight(opportunity, redacts=m_module.contains_embedded_email):
        row = recording(opportunity, redacts)
        utc["today"] = date(2026, 9, 17)
        return row

    monkeypatch.setattr(m_module, "_match_view_row", build_then_midnight)
    corpus = [_petit_program()]
    identity = m_module._activate_corpus_generation(corpus)
    assert m_module._snapshot_view_rows(corpus, {"petit"}, identity)["petit"].title == (
        "Petit Scholars (applications open)")
    monkeypatch.setattr(m_module, "_match_view_row", recording)

    assert m_module._snapshot_view_rows(corpus, {"petit"}, identity)["petit"].title == "Petit Scholars"


@pytest.mark.parametrize("paid,expected_ids", [
    ("yes", {"nsf", "paid"}),
    ("no", {"default", "missing", "unpaid"}),
])
def test_pay_filter_uses_the_displayed_evidence_in_views_and_saved_searches(paid, expected_ids):
    from src.saved_searches.filter import matching_ids

    records = [
        _listing("default", source="simplify_internships", source_type="internship", paid="stipend"),
        _listing("nsf", source="nsf_reu", paid="yes"),
        _listing("paid", paid="stipend"),
        _listing("missing", paid=None),
        _listing("unpaid", paid="no"),
    ]
    view = MatchViewState(today=_TODAY, paid=paid)
    cards = {r["id"]: m_module._match_card(r) for r in records}
    rows = {r["id"]: m_module._match_view_row(r) for r in records}
    results = _results(records)
    assert cards["default"]["paid_attribution"] == "inferred"
    for filtered, *_ in (
        m_module._apply_match_view(results, cards, view, "uiuc"),
        m_module._apply_match_view_rows(results, rows, view, "uiuc"),
    ):
        assert {r.opportunity_id for r in filtered} == expected_ids
    assert set(matching_ids(records, {"paid": paid})) == expected_ids


def test_type_filter_paginates_counted_results_without_changing_the_profile(match_env):
    from tests.test_match_consistency import _profile

    profile = _profile(seeking_type=["research", "internship"])
    view = {"tab": "all", "today": _TODAY, "opportunity_type": "internship", "favorite_ids": ["opp-03", "opp-00"]}
    request = {"view": view, "page_size": 1, "profile": profile}
    first = client.post("/api/matches/view", json=request)
    assert first.status_code == 200, first.text
    page = first.json()
    assert page["applied_opportunity_type"] == "internship"
    assert page["view_counts"]["all"] == page["filtered_total"] == 3
    assert page["view_counts"]["starred"] == 1
    found = []
    while True:
        assert page["results"][0]["opportunity"]["opportunity_type"] == "internship"
        found.append(page["results"][0]["opportunity_id"])
        if not page["next_cursor"]:
            break
        following = client.post("/api/matches/view", json={**request, "cursor": page["next_cursor"]})
        assert following.status_code == 200, following.text
        page = following.json()
    assert set(found) == {"opp-03", "opp-07", "opp-11"}
    request["cursor"] = first.json()["next_cursor"]
    request["view"] = {**view, "opportunity_type": "research"}
    assert client.post("/api/matches/view", json=request).status_code == 409


def test_type_filter_agrees_with_saved_searches_on_normalized_and_unknown_types():
    from src.saved_searches.filter import matching_ids

    records = [
        _listing("canonical", opportunity_type="summer_program"),
        _listing("old", opportunity_type="Summer program"),
        _listing("research"),
        _listing("unknown", opportunity_type=None),
    ]
    cards = {r["id"]: m_module._match_card(r) for r in records}
    rows = {r["id"]: m_module._match_view_row(r) for r in records}
    results = _results(records)
    view = MatchViewState(today=_TODAY, opportunity_type="summer_program")
    expected = {"canonical", "old"}
    for filtered, *_ in (
        m_module._apply_match_view(results, cards, view, "uiuc"),
        m_module._apply_match_view_rows(results, rows, view, "uiuc"),
    ):
        assert {r.opportunity_id for r in filtered} == expected
    assert set(matching_ids(records, {"opportunityType": "summer_program"})) == expected
    assert set(matching_ids(records, {})) == {r["id"] for r in records}

def test_research_topic_paginates_only_exact_public_tags_across_the_full_view(match_env):
    from tests.test_match_consistency import _profile

    profile = _profile(seeking_type=["research", "internship"])
    view = {"tab": "all", "today": _TODAY, "research_topic": "Materials Science", "favorite_ids": ["opp-02", "opp-03"]}
    request = {"profile": profile, "view": view, "page_size": 1}
    first = client.post("/api/matches/view", json=request)
    assert first.status_code == 200, first.text
    page = first.json()
    assert page["applied_research_topic"] == "Materials Science"
    assert page["view_counts"]["all"] == page["filtered_total"] == 3
    assert page["view_counts"]["starred"] == 1
    ids = []
    while True:
        for row in page["results"]:
            assert "materials science" in row["opportunity"]["keywords"]
            ids.append(row["opportunity_id"])
        if not page["next_cursor"]:
            break
        following = client.post("/api/matches/view", json={**request, "cursor": page["next_cursor"]})
        assert following.status_code == 200, following.text
        page = following.json()
    assert sorted(ids) == ["opp-02", "opp-06", "opp-10"]
    changed = {**request, "view": {**view, "research_topic": "machine learning"}, "cursor": first.json()["next_cursor"]}
    assert client.post("/api/matches/view", json=changed).status_code == 409
    assert client.post("/api/matches/view", json={**request, "view": {**view, "research_topic": "a" * 101}}).status_code == 422


def test_research_topics_match_published_whole_tags_in_results_and_saved_searches():
    from src.saved_searches.filter import matching_ids

    records = [
        _listing("exact", keywords=["Graph Neural Networks"]),
        _listing("substring", keywords=["applied graph neural networks"]),
        _listing("prose-only", title="Graph neural networks", description_clean="Graph neural networks."),
        _listing("other-type", keywords=["graph neural networks"], opportunity_type="internship"),
        _listing("contact", keywords=["private@example.edu"]),
    ]
    cards = {r["id"]: m_module._match_card(r) for r in records}
    rows = {r["id"]: m_module._match_view_row(r) for r in records}
    results = _results(records)
    for topic, expected in [
        ("  graph NEURAL networks ", {"exact"}), ("Networks", set()),
        ("private@example.edu", set()), ("[email redacted]", set()),
    ]:
        view = MatchViewState(today=_TODAY, research_topic=topic, opportunity_type="research")
        for filtered, *_ in (
            m_module._apply_match_view(results, cards, view, "uiuc"),
            m_module._apply_match_view_rows(results, rows, view, "uiuc"),
        ):
            assert {r.opportunity_id for r in filtered} == expected
        assert set(matching_ids(records, {"researchTopic": topic, "opportunityType": "research"})) == expected


# A directory stores the name as its page prints it; a student types it the
# way they say it.
NAME_RECORDS = [
    _faculty("adve", title="Sarita V Adve — CS (parallel computing, compilers)", pi_name="Sarita V Adve",
             description_clean="Faculty research profile for Sarita V Adve in the Siebel School.",
             keywords=["parallel computing", "compilers"]),
    _faculty("schutt", title="José E. Schutt-Ainé — ECE", pi_name="José E. Schutt-Ainé",
             description_clean="Faculty research profile.", keywords=["signal integrity"]),
    _faculty("tenorio", title="Maria Cecilia Tenorio — Spanish", pi_name="Maria Cecilia Tenorio",
             description_clean="Faculty research profile.", keywords=["phonology"]),
    _faculty("kumar", title="Rakesh Kumar — ECE", pi_name="Rakesh Kumar",
             description_clean="Faculty research profile. Works with Sarita on Adve-style memory models.",
             keywords=["computer architecture"]),
]


def _found(records: list[dict], query: str) -> list[str]:
    rows = {record["id"]: m_module._match_view_row(record) for record in records}
    view = MatchViewState(today=_TODAY, tab="all", search_query=query)
    filtered, *_ = m_module._apply_match_view_rows(_results(records), rows, view, "ucb")
    return sorted(result.opportunity_id for result in filtered)


@pytest.mark.parametrize("query", [
    "Sarita Adve", "sarita v. adve", "Adve, Sarita", "Adve Sarita", "Prof. Sarita Adve", "Professor Adve",
    "Dr. Adve", "Sarita  Adve", " Sarita Adve ", "Sarita\tAdve", "Sarita V Adve",
])
def test_a_name_is_found_without_its_middle_initial_in_another_order_or_under_a_title(query):
    assert _found(NAME_RECORDS, query) == ["adve"]


@pytest.mark.parametrize("query,expected", [
    ("Jose Schutt-Aine", "schutt"), ("José Schutt-Ainé", "schutt"), ("Schutt Aine", "schutt"),
    ("schutt-aine, jose", "schutt"), ("JOSE E SCHUTT-AINE", "schutt"), ("Jose\u0301 Schutt-Aine\u0301", "schutt"),
    ("María Tenório", "tenorio"), ("Cecília", "tenorio"),
])
def test_a_name_is_found_with_or_without_its_accents_and_hyphen(query, expected):
    assert _found(NAME_RECORDS, query) == [expected]


def test_folding_changes_accented_latin_letters_and_nothing_else():
    assert ranker.fold_search_text("José Schutt-Ainé — ECE") == "jose schutt-aine — ece"
    # Typed on a keyboard that composes, or stored as a letter and a mark.
    assert ranker.fold_search_text("Tenório") == ranker.fold_search_text("Teno\u0301rio") == "tenorio"
    assert ranker.fold_search_text("İlker") == "ilker"
    for untouched in ("c++ / c# — “robotics”", "机器学习", "ロボット", "αβγ"):
        assert ranker.fold_search_text(untouched) == untouched
    # Letter by letter, so the text around an accent is as it was.
    whole = "Ünïted 机器学习 Résumé"
    assert ranker.fold_search_text(whole) == "".join(ranker.fold_search_text(char) for char in whole)


def test_the_words_of_a_name_must_all_be_in_one_title():
    """Another card's description naming both words is not that person."""
    assert _found(NAME_RECORDS, "Sarita Kumar") == []
    assert _found(NAME_RECORDS, "Rakesh Adve") == []
    assert _found(NAME_RECORDS, "Kumar, Rakesh") == ["kumar"]


def test_a_short_word_of_a_name_is_a_whole_word_of_the_title():
    """"Yi Lu" is two short words: neither may sit inside a longer name, the
    rule one short term already follows."""
    records = [
        _faculty("yi-lu", title="Yi Lu — ECE", pi_name="Yi Lu", description_clean="Faculty research profile.",
                 keywords=["queueing"]),
        _faculty("yiling-lu", title="Yiling Lu — CS", pi_name="Yiling Lu", description_clean="Faculty research profile.",
                 keywords=["databases"]),
        _faculty("yi-luo", title="Yi M. Luo — Physics", pi_name="Yi M. Luo", description_clean="Faculty research profile.",
                 keywords=["optics"]),
        _faculty("luyi", title="Luyi Zhang — MSE (yield)", pi_name="Luyi Zhang",
                 description_clean="Faculty research profile.", keywords=["yield"]),
    ]
    assert _found(records, "Yi Lu") == ["yi-lu"]
    assert _found(records, "Lu, Yi") == ["yi-lu"]
    assert _found(records, "Lu Yi") == ["yi-lu"]


def test_a_title_before_a_name_is_dropped_on_a_persons_row_only():
    """"Prof. Adve" asks for Adve. On a program "research professor" still
    asks for both words: without "professor" it would be every title that
    says research."""
    records = [
        NAME_RECORDS[0],
        _listing("program", title="Undergraduate Research Apprenticeship", keywords=["mentoring"],
                 description_clean="Work beside a graduate mentor."),
        _listing("shadow", title="Shadow a Research Professor", keywords=["mentoring"],
                 description_clean="A week in a lab."),
    ]
    assert _found(records, "Prof. Adve") == ["adve"]
    assert _found(records, "research professor") == ["shadow"]
    assert _found(records, "professor research") == ["shadow"]
    assert _found(records, "Dr. Research") == []
    assert ranker.search_title_words("prof. adve") == (["prof", "adve"], ["adve"])
    assert ranker.search_title_words("professor") == (["professor"], [])
    assert ranker.search_title_words("adve") == (["adve"], [])


@pytest.mark.parametrize("query", [",", "-", " , - ", ". ;"])
def test_punctuation_alone_has_no_title_words(query):
    """No words is not "every word is in the title"."""
    assert ranker.search_title_words(query) == ([], [])
    record = _listing("plain", title="Alpha Lab", organization="Org", department="Dept",
                      description_clean="words only", keywords=["kw"])
    assert _found([record], query) == []


def test_a_topic_of_several_words_is_still_a_phrase_outside_the_title():
    """`computer` in one keyword and `vision` in the description is not
    computer vision; the title-word rule does not reach other fields."""
    records = [
        _listing("apart", title="Imaging Lab", keywords=["computer engineering"],
                 description_clean="Night vision sensors."),
        _listing("phrase", title="Imaging Lab", keywords=["computer vision"], description_clean="Sensors."),
        _listing("titled", title="Vision and Computer Graphics Lab", keywords=[], description_clean="Sensors."),
    ]
    assert _found(records, "computer vision") == ["phrase", "titled"]
    assert _found(records, "cv") == ["phrase", "titled"]


def test_stray_spaces_in_a_search_change_nothing():
    records = [_listing("plain", title="Robotics Lab", keywords=["robotics"], description_clean="Robot arms.")]
    for query in ("robotics", "robotics ", "  robotics", "robot  arms"):
        assert _found(records, query) == ["plain"], query


def _person(ident: str, name: str, **overrides) -> dict:
    return _faculty(ident, title=f"{name} — ECE", pi_name=name, description_clean="Faculty research profile.",
                    keywords=["queueing"], **overrides)


def test_a_word_typed_twice_needs_two_words_of_the_title():
    """"Wei Wei" is one person, not everyone named Wei."""
    people = [_person("wei-wei", "Wei Wei"), _person("wei-he", "Wei He"), _person("na-wei", "Na Wei"),
              _person("ciao-wei", "Ciao-Wei Chen")]
    for query in ("Wei Wei", "wei, wei", "Prof. Wei Wei"):
        assert _found(people, query) == ["wei-wei"], query
    assert _found(people, "Wei") == ["ciao-wei", "na-wei", "wei-he", "wei-wei"]
    programs = [_listing("twice", title="Research Experience in Cancer Research", keywords=[], description_clean="A summer."),
                _listing("once", title="Summer Research Program", keywords=[], description_clean="A summer.")]
    assert _found(programs, "research research") == ["twice"]


def test_a_typed_word_of_any_length_is_a_whole_word_of_the_title():
    """"Tong Zhang" is not Tongxiao Zhang and "Chen Cheng" is not Zuofu Cheng.
    A term typed whole is read inside longer words as before."""
    people = [_person("tong-zhang", "Tong Zhang"), _person("tongxiao-zhang", "Tongxiao Zhang"),
              _person("chen-cheng", "Chen Cheng"), _person("zuofu-cheng", "Zuofu Cheng"),
              _person("chengxiang-zhai", "Chengxiang Zhai"), _person("li-chen", "Li Chen"),
              _person("jiachen-li", "Jiachen Li")]
    assert _found(people, "Tong Zhang") == ["tong-zhang"]
    assert _found(people, "Zhang, Tong") == ["tong-zhang"]
    assert _found(people, "Chen Cheng") == ["chen-cheng"]
    assert _found(people, "Cheng Chen") == ["chen-cheng"]
    assert _found(people, "Li Chen") == ["li-chen"]
    assert _found(people, "Chen, Li") == ["li-chen"]
    assert _found(people, "Prof. Zhang") == ["tong-zhang", "tongxiao-zhang"]
    assert _found(people, "Tong") == ["tong-zhang", "tongxiao-zhang"]
    assert _found(people, "Cheng") == ["chen-cheng", "chengxiang-zhai", "zuofu-cheng"]
    program = _listing("robotics", title="Robotics and Armstrong Lab", keywords=[], description_clean="A summer.")
    assert _found([program], "robot arm") == []
    assert _found([program], "armstrong robotics") == ["robotics"]


# Text a directory stores with two spaces, a no-break space, a tab, or a
# letter and a mark in place of an accented letter.
STORED_ODDLY = [
    _faculty("two-spaces", title="Placid Ferreira — MechSE", pi_name="Placid Ferreira",
             description_clean="Faculty research profile.", keywords=["nanoscale manufacturing", "dynamics  & controls"]),
    _faculty("no-break", title="Carla Caceres — IB", pi_name="Carla Caceres",
             description_clean="Faculty research profile.", keywords=["Ecology\u00a0and Evolutionary Biology"]),
    _listing("tab", title="Surgical Devices Lab", keywords=[], description_clean="Soft\trobotics for surgery."),
    _faculty("marks", title="Go\u0308kc\u0327e Dayan\u0131kl\u0131 — STAT", pi_name="Go\u0308kc\u0327e Dayan\u0131kl\u0131",
             description_clean="Faculty research profile.", keywords=["statistics"]),
    _faculty("dotted", title="\u0130dil \u00d6zkan — JS", pi_name="\u0130dil \u00d6zkan",
             description_clean="Faculty research profile.", keywords=["history"]),
]


@pytest.mark.parametrize("query,expected", [
    ("dynamics  & controls", ["two-spaces"]),
    (" dynamics  & controls ", ["two-spaces"]),
    ("Ecology\u00a0and Evolutionary Biology", ["no-break"]),
    ("soft\trobotics", ["tab"]),
    ("\u0130", ["dotted"]),
    ("Idil Ozkan", ["dotted"]),
    ("Gokce", ["marks"]),
    ("Go\u0308kc\u0327e", ["marks"]),
])
def test_a_search_typed_the_way_a_record_stores_its_text_finds_the_record(query, expected):
    assert _found(STORED_ODDLY, query) == expected


def test_a_combining_mark_alone_is_a_search_not_an_empty_box():
    assert _found(STORED_ODDLY, "\u0301") == []
    assert _found(STORED_ODDLY, "\u0308") == ["marks"]


@pytest.mark.parametrize("query", ["\u0301 \u0308", "\u0301 \u0301", " \u0301  \u0301 ", "\u0301\t\u0308"])
def test_combining_marks_and_spaces_are_a_search_not_an_empty_box(query):
    """Folded, they are spaces alone, and a space is in every title."""
    assert _found(STORED_ODDLY, query) == []


def test_a_combining_mark_between_two_words_is_a_stray_space():
    records = [_listing("plain", title="Robotics Lab", keywords=["robotics"], description_clean="Robot arms.")]
    assert _found(records, "robot \u0301 arms") == ["plain"]


@pytest.mark.parametrize("query", [
    "dynamics  & controls", " dynamics  & controls ", "Ecology\u00a0and Evolutionary Biology", "soft\trobotics",
    "\u0130", "i", "go", "e", "go ", "statistics", "robotics ", "Dayan\u0131kl\u0131",
])
def test_the_results_page_lists_every_record_its_saved_search_reports(query):
    """The digest keeps the whole-term rule; the page reads the query that
    way too, beside its folded form, so it never lists less."""
    from src.saved_searches.filter import matching_ids

    reported = set(matching_ids(STORED_ODDLY, {}, query))
    assert reported
    assert reported <= set(_found(STORED_ODDLY, query))


class TestOnTopicProfessorsOnly:
    """The view that leaves out professors whose card says their area looks
    different. Off unless the page asks for it."""

    RECORDS = [
        _faculty("on", title="Prof. Ada On", pi_name="Ada On"),
        _faculty("off", title="Prof. Bo Off", pi_name="Bo Off"),
        _faculty("off-starred", title="Prof. Cy Star", pi_name="Cy Star"),
        _listing("off-listing"),
    ]

    def _apply(self, **view):
        results = _results(self.RECORDS)
        for result in results[1:]:
            result.off_topic = True
        rows = {record["id"]: m_module._match_view_row(record) for record in self.RECORDS}
        filtered, counts, *_ = m_module._apply_match_view_rows(
            results, rows, MatchViewState(today=_TODAY, **{"tab": "all", "favorite_ids": ["off-starred"], **view}), "uiuc",
        )
        return [result.opportunity_id for result in filtered], counts

    def test_the_default_view_lists_everyone_and_counts_nothing_new(self):
        listed, counts = self._apply()
        assert listed == ["on", "off", "off-starred", "off-listing"]
        assert "off_topic_professors" not in counts

    def test_it_leaves_out_the_professor_of_another_area_and_says_how_many(self):
        listed, counts = self._apply(professors="on_topic")
        assert listed == ["on", "off-starred", "off-listing"]
        assert counts["all"] == 3
        assert counts["off_topic_professors"] == 1

    def test_the_count_is_the_tab_on_screen(self):
        """`_results` deals the buckets in turn: "off" is the Good Match."""
        counted = {tab: self._apply(professors="on_topic", tab=tab)[1]["off_topic_professors"]
                   for tab in ("all", "high_priority", "good_match", "reach", "starred")}
        assert counted == {"all": 1, "high_priority": 0, "good_match": 1, "reach": 0, "starred": 0}

    def test_the_count_follows_the_other_filters(self):
        _, counts = self._apply(professors="on_topic", opportunity_type="internship")
        assert counts["off_topic_professors"] == 0

    def test_a_search_still_finds_the_professor_by_name(self):
        listed, counts = self._apply(professors="on_topic", search_query="Bo Off")
        assert listed == ["off"]
        assert counts["off_topic_professors"] == 0

    def test_a_star_keeps_the_professor_in_the_starred_tab(self):
        listed, _ = self._apply(professors="on_topic", tab="starred")
        assert listed == ["off-starred"]

    def test_the_identity_of_a_page_that_does_not_ask_is_unchanged(self):
        assert "professors" not in m_module._normalized_view_payload(MatchViewState(today=_TODAY))
        assert m_module._match_view_id(MatchViewState(today=_TODAY, professors="on_topic")) != (
            m_module._match_view_id(MatchViewState(today=_TODAY)))


OWNER = {"research_interests_text": "robot perception, compilers", "desired_fields": ["Computer Architecture"]}


@pytest.mark.parametrize(("keywords", "areas", "fields", "off_topic"), [
    (["medieval history"], "Medieval History, Archives", None, True),
    # Lazebnik's and Adve's rows: the page names the area and the keywords do not.
    (["Flickr30K", "Affine Invariant"], "Robotics", None, False),
    (["parallel computing"], "Compilers, Architecture, Parallel Computing", None, False),
    # A field the student chose, which the alignment does not read beside a text.
    (["parallel computing"], "Architecture", None, False),
    (["parallel computing"], "Architecture", {}, True),
    # The keywords alone can meet it too.
    (["parallel architecture"], None, None, False),
    (["medieval history"], None, None, True),
])
def test_a_professor_is_off_topic_only_when_nothing_on_the_row_meets_the_student(keywords, areas, fields, off_topic):
    row = _faculty("x", keywords=keywords, opportunity_type="research")
    row["metadata"] = {**(row.get("metadata") or {}), "research_areas_raw": areas}
    profile = OWNER if fields is None else {**OWNER, "desired_fields": []}
    result = ranker.rank_opportunity(profile, row)
    assert ranker.TOPIC_MISMATCH_GAP in result.reasons_gap
    assert result.off_topic is off_topic


@pytest.mark.parametrize(("text", "areas", "off_topic"), [
    # Raginsky's page for a student of information theory: neither word is a
    # topic alone.
    ("information theory, signal processing", "Information theory, Statistical learning", False),
    ("social computing, information systems", "Data and Information Systems", False),
    ("data science", "Data Science and Big Data Analytics", False),
    ("learning theory", "Statistical Learning Theory", False),
    ("information system", "Information Systems", False),
    ("information theory", "Theory of Information", True),
    ("information theory", "Information and coding theory", True),
    ("information theory", "Theory of computation, Information retrieval", True),
    ("data, science", "Data Science", True),
    ("crop data", "Census data", True),
])
def test_two_words_that_name_a_field_only_together_count_as_a_pair(text, areas, off_topic):
    row = _faculty("x", keywords=["medieval history"], opportunity_type="research")
    row["metadata"] = {**(row.get("metadata") or {}), "research_areas_raw": areas}
    result = ranker.rank_opportunity({"research_interests_text": f"compilers, {text}"}, row)
    assert ranker.TOPIC_MISMATCH_GAP in result.reasons_gap
    assert result.off_topic is off_topic


def test_a_pair_in_a_chosen_field_counts_too():
    row = _faculty("x", keywords=["medieval history"], opportunity_type="research")
    row["metadata"] = {**(row.get("metadata") or {}), "research_areas_raw": "Data Science"}
    profile = {"research_interests_text": "compilers, robotics", "desired_fields": ["Data Science"]}
    assert ranker.rank_opportunity(profile, row).off_topic is False
    assert ranker.rank_opportunity({**profile, "desired_fields": []}, row).off_topic is True


def test_an_area_we_inferred_does_not_keep_a_professor():
    row = _faculty("x", keywords=["medieval history"], opportunity_type="research")
    row["metadata"] = {**(row.get("metadata") or {}), "research_areas_raw": "Robotics"}
    assert ranker.rank_opportunity(OWNER, row).off_topic is False
    row["metadata"]["inferred_fields"] = {"metadata.research_areas_raw": "rule:test"}
    assert ranker.rank_opportunity(OWNER, row).off_topic is True


def test_a_professor_who_meets_the_student_is_never_off_topic():
    row = _faculty("x", keywords=["compilers"], opportunity_type="research")
    result = ranker.rank_opportunity(OWNER, row)
    assert ranker.TOPIC_MISMATCH_GAP not in result.reasons_gap and result.off_topic is False


# --- The results page's rows by kind, its search and the rows left out for
# citizenship (owner's decision, 2027-01-01).


def test_a_name_answers_what_it_begins_with_and_not_what_it_contains():
    """"RISS" is a program. It was also everyone named Morrissey, whose name
    their department line and description repeat."""
    people = [
        _faculty("morrissey", title="Colleen Morrissey — ECE", pi_name="Colleen Morrissey",
                 description_clean="Faculty research profile for Colleen Morrissey in ECE. Research areas: optics.",
                 keywords=["optics", "Morrissey group"]),
        _faculty("accent", title="Nérissa Vale — ECE", pi_name="Nérissa Vale",
                 description_clean="Faculty research profile for Nérissa Vale in ECE.", keywords=["optics"]),
    ]
    program = _listing("riss", title="Robotics Institute Summer Scholars (RISS)", keywords=["robotics"],
                       description_clean="A summer of robotics.")
    assert _found([*people, program], "RISS") == ["riss"]
    assert _found([*people, program], "morris") == ["morrissey"]
    assert _found([*people, program], "Nerissa") == ["accent"]
    # The name alone is read from its start. What a person works on still
    # answers a word inside a longer one.
    assert _found(people, "ptics") == ["accent", "morrissey"]


def test_several_words_find_a_row_that_shows_them_in_different_places():
    records = [
        _faculty("ada", title="Ada Sample — ME", pi_name="Ada Sample", organization="Example State University",
                 metadata={"is_active": True, "research_areas_raw": "soft robotics, haptics"}, keywords=["haptics"]),
        _listing("vision", title="Summer Vision Program", organization="Example University", keywords=["robotics"],
                 description_clean="Housing is included."),
        _listing("other", title="Summer Chemistry Program", organization="Example University", keywords=["chemistry"],
                 description_clean="Housing is included, and a robotics tour."),
    ]
    assert _found(records, "robotics example state") == ["ada"]
    assert _found(records, "sample haptics") == ["ada"]
    assert _found(records, "vision robotics") == ["vision"]
    assert _found(records, "robotics and vision") == ["vision"]
    assert _found(records, "vision chemistry") == []


def test_a_persons_name_does_not_meet_half_a_universitys():
    """"John Smith" listed every Smith at Johns Hopkins, and John Smith last."""
    smiths = [
        _faculty("avery", title="Avery Smith — ME", pi_name="Avery Smith", organization="Johns Hopkins University"),
        _faculty("john", title="John Smith — ME", pi_name="John Smith", organization="Example University"),
    ]
    assert _found(smiths, "John Smith") == ["john"]
    assert _found(smiths, "smith johns hopkins") == ["avery"]
    # Without a name in it the university is read from its start, as before.
    areas = [_faculty("jo", title="Jo Vale — ME", pi_name="Jo Vale", organization="Johns Hopkins University", keywords=["haptics"])]
    assert _found(areas, "john hopkins haptics") == ["jo"]


def _view_counts(records: list[dict], **view) -> dict:
    rows = {record["id"]: m_module._match_view_row(record) for record in records}
    state = MatchViewState(today=_TODAY, **{"tab": "all", **view})
    _, counts, *_ = m_module._apply_match_view_rows(_results(records), rows, state, "ucb")
    return counts


KINDS = [
    _faculty("prof-a"), _faculty("prof-b"), _listing("opening"),
    _listing("summer", opportunity_type="summer_program"), _listing("job", opportunity_type="internship"),
]


def test_the_view_counts_each_kind_and_keeps_the_counts_while_a_type_is_chosen():
    by_kind = {"professors": 2, "research_postings": 1, "summer_programs": 1, "internships": 1, "other_kinds": 0}
    for chosen, listed in (("", 5), ("professor", 2), ("research_posting", 1), ("research", 3),
                           ("summer_program", 1), ("internship", 1)):
        counts = _view_counts(KINDS, opportunity_type=chosen)
        assert counts["all"] == listed, chosen
        assert {key: counts[key] for key in by_kind} == by_kind, chosen


def test_the_professors_counted_as_close_are_the_ones_the_ranking_found_on_topic():
    rows = {record["id"]: m_module._match_view_row(record) for record in KINDS}
    near, below, *others = _results(KINDS)
    near.on_topic, near.field_relevant = True, False
    below.on_topic, below.field_relevant = None, True
    state = MatchViewState(today=_TODAY, tab="all")
    _, counts, *_ = m_module._apply_match_view_rows([near, below, *others], rows, state, "ucb")
    assert (counts["professors"], counts["professors_on_topic"]) == (2, 1)


def test_a_saved_type_reads_as_the_results_page_reads_it():
    from src.saved_searches.filter import match_filter

    for chosen in ("professor", "research_posting", "research", "summer_program", "internship"):
        rows = {record["id"]: m_module._match_view_row(record) for record in KINDS}
        state = MatchViewState(today=_TODAY, tab="all", opportunity_type=chosen)
        filtered, *_ = m_module._apply_match_view_rows(_results(KINDS), rows, state, "ucb")
        assert {r.opportunity_id for r in filtered} == {
            record["id"] for record in KINDS if match_filter(record, {"opportunityType": chosen})
        }, chosen


def test_a_professor_card_carries_the_stated_research_areas_and_only_those():
    stated = _faculty("stated", metadata={"is_active": True, "research_areas_raw": "Robotics, Computer Vision"})
    assert m_module._match_card(stated)["research_areas"] == "Robotics, Computer Vision"
    matched = _faculty("matched", keywords=["Flickr30K"],
                       metadata={"is_active": True, "inferred_fields": {"keywords": "derived:openalex_topics"}})
    assert "research_areas" not in m_module._match_card(matched)
    assert "research_areas" not in m_module._match_card(_listing("posting"))


def test_a_program_card_says_which_terms_its_own_page_states(monkeypatch):
    listed = _listing("listed", opportunity_type="summer_program")
    assert "official_terms" not in m_module._match_card(listed)
    quote = {"text": "international students may apply", "source_url": "https://example.edu/faq",
             "observed_at": "2026-12-01"}
    monkeypatch.setattr(
        m_module.host_program_terms, "quote",
        lambda record, field: quote if field == "international_students" else None,
    )
    assert m_module._match_card(listed)["official_terms"] == {"international": quote}
