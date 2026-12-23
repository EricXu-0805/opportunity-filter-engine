"""Penn State Nursing's directory on the directory-card template: faculty,
leadership and staff together, fifty cards a page, the credentials inside
the name link, two title lines on a card and all of them on the profile.
Every person here is invented."""

import json
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.psu_faculty import SCHOOL

NURS = next(u for u in SCHOOL["departments"] if u["short"] == "NURS")
ROOT = "https://nursing.psu.edu/about/directory"


def slug(name):
    return name.lower().replace(" ", "-")


def card(name, *titles, credentials="PhD, RN"):
    badge = f' <span class="directory-credentials">{credentials}</span>' if credentials else ""
    lines = "".join(f"<li>{title}</li>" for title in titles)
    return ('<div class="directory-card"><div class="directory-details">'
            f'<h3><a href="{ROOT}/{slug(name)}">{name}{badge}</a></h3>'
            f'<ul class="directory-title-list">{lines}</ul>'
            f'<a href="mailto:{slug(name)}@nursing.example.edu">{slug(name)}@nursing.example.edu</a>'
            '</div></div>')


def profile(name, *titles):
    lines = "".join(f"<li>{title}</li>" for title in titles)
    return (f'<main><div class="directory-header"><h1>{name}</h1>'
            f'<ul class="directory-title-list">{lines}</ul></div></main>')


def read(monkeypatch, pages, stored=()):
    asked = []

    def fetch(url, **_kwargs):
        asked.append(url)
        if url not in pages:
            return None
        page = BeautifulSoup(pages[url], "html.parser")
        page._ofe_final_url = url
        return page

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    monkeypatch.setattr(faculty_graph.time, "sleep", lambda _seconds: None)
    # One stored person of no name on the page: the unit is not on its first read.
    tails = frozenset({"nurs-00000000"} | {faculty_graph._id_tail("NURS", name) for name in stored})
    monkeypatch.setattr(faculty_graph, "_stored_id_tails", lambda school: tails)
    ledger: dict = {}
    with faculty_graph.run_start_ids(frozenset(f"faculty-psu-{tail}" for tail in tails)):
        rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [NURS]}, deep=True, unit_ledger=ledger)
    return ({r["pi_name"]: r["metadata"]["faculty_title"] for r in rows},
            [u for u in asked if u != ROOT and "/directory/p" not in u], ledger["nurs"])


def test_the_credentials_in_the_name_link_are_no_part_of_the_name(monkeypatch):
    people, _profiles, _unit = read(monkeypatch, {
        ROOT: card("Ann Alpha", "Professor") + card("Ben Beta", "Assistant Teaching Professor", credentials="DNP, CRNP")
              + card("Cy Gamma", "Associate Professor", credentials="")})

    assert set(people) == {"Ann Alpha", "Ben Beta", "Cy Gamma"}


def test_reading_a_name_without_its_badge_leaves_the_page_as_it_was():
    page = BeautifulSoup(card("Ann Alpha", "Professor"), "html.parser")
    before = str(page)

    people = faculty_graph._parse_cards(page, NURS["scrape"]["selectors"], ROOT)

    assert [p["name"] for p in people] == ["Ann Alpha"]
    assert str(page) == before


def test_the_ranks_named_for_the_office_rule_are_no_card_gate():
    """``leadership_ranks`` tells the office-before-rank rule what a rank is;
    it turns no card away. The gate runs after the profile pass."""
    page = BeautifulSoup(card("Ann Alpha", "Dean", "Professor") + card("Sam Staff", "Budget Analyst"), "html.parser")

    people = faculty_graph._parse_cards(page, NURS["scrape"]["selectors"], ROOT)

    assert {p["name"]: p["title"] for p in people} == {"Ann Alpha": "Professor", "Sam Staff": "Budget Analyst"}


def test_an_office_on_the_first_line_leaves_the_appointment_on_the_second(monkeypatch):
    people, _profiles, _unit = read(monkeypatch, {
        ROOT: card("Ann Alpha", "Director of Simulation", "Associate Teaching Professor")
              + card("Ben Beta", "Associate Dean for Research", "Professor Emeritus")
              + card("Sam Staff", "Director of Finance", "Budget Analyst")})

    assert people == {"Ann Alpha": "Associate Teaching Professor"}


@pytest.mark.parametrize("office", ["Director of Simulation", "Campus Coordinator",
                                    "Associate Dean for Research", "Chair of the Faculty Council"])
def test_each_office_the_rule_names_gives_way_to_the_rank_under_it(monkeypatch, office):
    # No profile is served here: the card alone gives the rank.
    people, _profiles, _unit = read(monkeypatch, {ROOT: card("Ann Alpha", office, "Assistant Research Professor")})

    assert people == {"Ann Alpha": "Assistant Research Professor"}


def test_a_member_of_the_emeritus_academy_is_no_active_professor(monkeypatch):
    """The university gives "Academy Professor" to retired faculty in its
    Emeritus Academy. The word emeritus on a later line does not by itself
    decide: it can be a rank the person holds from somewhere else."""
    people, _profiles, _unit = read(monkeypatch, {
        ROOT: card("Ann Alpha", "Academy Professor", "Professor Emeritus in Nursing")
              + card("Ben Beta", "Assistant Teaching Professor", "Professor Emeritus, Example State University")
              + card("Cy Gamma", "Director of a Center", "Academy Professor")
              # The title is read as the page spaces it.
              + card("Dee Delta", "Academy\xa0Professor") + card("Eve Eta", "Academy  Professor")})

    assert people == {"Ben Beta": "Assistant Teaching Professor"}


def test_a_stored_member_of_the_emeritus_academy_is_not_kept_by_the_profile(monkeypatch):
    people, _profiles, unit = read(monkeypatch, {
        ROOT: card("Ann Alpha", "Dean", "Director of a Center") + card("Ben Beta", "Professor"),
        f"{ROOT}/ann-alpha": profile("Ann Alpha", "Dean", "Director of a Center", "Academy Professor")},
        stored=("Ann Alpha", "Ben Beta"))

    assert people == {"Ben Beta": "Professor"}
    assert unit["coverage"]["identity_match_failures"] == 0


def test_a_stored_person_whose_card_prints_two_offices_is_judged_by_the_profile(monkeypatch):
    pages = {
        ROOT: card("Ann Alpha", "Dean", "Chair of the Leadership Council")
              + card("Ben Beta", "Director of a Center", "Director of a Program")
              + card("Cy Gamma", "Campus Coordinator", "Director of Outreach")
              + card("Dee Delta", "Director of Advising", "Coordinator of Records"),
        f"{ROOT}/ann-alpha": profile("Ann Alpha", "Dean", "Chair of the Leadership Council", "Professor"),
        f"{ROOT}/ben-beta": profile("Ben Beta", "Director of a Center", "Director of a Program",
                                    "Professor Emeritus"),
        f"{ROOT}/cy-gamma": profile("Cy Gamma", "Campus Coordinator", "Director of Outreach"),
        f"{ROOT}/dee-delta": profile("Dee Delta", "Director of Advising", "Coordinator of Records",
                                     "Teaching Professor"),
    }
    people, profiles, _unit = read(monkeypatch, pages, stored=("Ann Alpha", "Ben Beta", "Cy Gamma"))

    # The corpus does not hold Dee Delta: an office holder not yet stored is
    # not read, and is added once a card states their rank.
    assert people == {"Ann Alpha": "Professor"}
    assert sorted(profiles) == [f"{ROOT}/ann-alpha", f"{ROOT}/ben-beta", f"{ROOT}/cy-gamma"]


def test_a_stored_person_whose_profile_does_not_load_is_not_judged(monkeypatch):
    _people, profiles, unit = read(monkeypatch, {
        ROOT: card("Ann Alpha", "Professor") + card("Ben Beta", "Dean", "Director of a Center")},
        stored=("Ann Alpha", "Ben Beta"))

    assert f"{ROOT}/ben-beta" in profiles
    # Neither observed nor gone: the unit retires nobody on this read.
    assert unit["coverage"]["identity_match_failures"] == 1


def test_a_card_that_states_a_rank_keeps_it_whatever_the_profile_says(monkeypatch):
    people, _profiles, _unit = read(monkeypatch, {
        ROOT: card("Ann Alpha", "Assistant Professor"),
        f"{ROOT}/ann-alpha": profile("Ann Alpha", "Director of a Lab", "Professor")}, stored=("Ann Alpha",))

    assert people == {"Ann Alpha": "Assistant Professor"}


def test_every_page_of_the_directory_is_read(monkeypatch):
    def pager(*pages):
        return '<ul class="pagination">' + "".join(f'<li><a href="{ROOT}/p{n}">{n}</a></li>' for n in pages) + "</ul>"

    asked = []
    last = card("Cy Gamma", "Lecturer") + pager(2, 3)
    pages = {ROOT: card("Ann Alpha", "Professor") + card("Sam Staff", "Academic Adviser") + pager(2, 3),
             f"{ROOT}/p2": card("Ben Beta", "Assistant Research Professor") + pager(2, 3),
             f"{ROOT}/p3": last, f"{ROOT}/p4": last, f"{ROOT}/p5": last}

    def fetch(url, **_kwargs):
        asked.append(url)
        if url not in pages:
            return None
        page = BeautifulSoup(pages[url], "html.parser")
        page._ofe_final_url = url
        return page

    pauses = []
    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    monkeypatch.setattr(faculty_graph.time, "sleep", pauses.append)
    monkeypatch.setattr(faculty_graph, "_stored_id_tails", lambda school: frozenset({"nurs-00000000"}))
    rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [NURS]}, deep=True)

    assert {r["pi_name"] for r in rows} == {"Ann Alpha", "Ben Beta", "Cy Gamma"}
    assert [u for u in asked if u == ROOT or "/directory/p" in u] == [
        ROOT, f"{ROOT}/p2", f"{ROOT}/p3", f"{ROOT}/p4", f"{ROOT}/p5"]
    # A second before each later page of the directory.
    assert pauses.count(1) == 4


def test_the_people_the_page_names_another_way_keep_their_stored_records():
    stored = {row["id"] for row in json.loads(
        Path("data/processed/shards/psu.json").read_text(encoding="utf-8"))}

    assert len(NURS["id_names"]) == 5
    for now, then in NURS["id_names"].items():
        assert f"faculty-psu-{faculty_graph._id_tail('NURS', then)}" in stored
        assert f"faculty-psu-{faculty_graph._id_tail('NURS', now)}" not in stored
