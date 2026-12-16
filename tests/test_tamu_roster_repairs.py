"""Texas A&M: the engineering feed retagged one department, and the Bush School moved its rosters."""

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.tamu_faculty import SCHOOL


def _person(name, tags, titles, slug, unit="itde"):
    return {"name": name, "tag": tags, "titles": titles, "email": f"{slug}@example.edu",
            "link": f"/{unit}/profiles/{slug}.html"}


_FEED = [
    _person("Avery Sample", ["itde", "Faculty"], ["Associate Professor, Interdisciplinary Engineering"], "asample"),
    _person("Blake Example", ["itde", "Faculty"],
            ["Professor of Practice, Interdisciplinary Engineering", "Faculty Member, Example Institute"], "bexample"),
    _person("Casey Retired", ["itde", "Faculty"], ["Professor Emeritus, Interdisciplinary Engineering"], "cretired"),
    _person("Devon Visitor", ["itde", "Faculty"], ["Visiting Assistant Professor"], "dvisitor"),
    _person("Finley Outside", ["itde", "Affiliated Faculty"], ["Professor, Civil Engineering"], "foutside"),
    _person("Gray Office", ["itde", "Staff"], ["Program Coordinator"], "goffice"),
    _person("Harper Other", ["etid", "Faculty"], ["Professor, Engineering Technology"], "hother", unit="etid"),
]


def test_the_department_is_read_under_the_tag_the_feed_uses(monkeypatch):
    class _Response:
        def raise_for_status(self):
            pass

        def json(self):
            return _FEED

    monkeypatch.setattr("requests.get", lambda *_args, **_kwargs: _Response())
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "MTDE")
    people = faculty_graph._fetch_json_dir(dept)
    assert [(p["name"], p["email"], p["url"]) for p in people] == [
        ("Avery Sample", "asample@example.edu", "https://engineering.tamu.edu/itde/profiles/asample.html"),
        ("Blake Example", "bexample@example.edu", "https://engineering.tamu.edu/itde/profiles/bexample.html"),
    ]
    assert people[0]["title"] == "Associate Professor, Interdisciplinary Engineering"


_BUSH_TEAMS = {"INTA": "international-affairs", "POLS": "political-science",
               "PSAA": "public-service-and-administration"}


def _bush_page(team, page, last, people):
    query = f"?filter%5Blocation%5D&filter%5Bteam%5D={team}&filter%5Bresearch_affiliation%5D&filter%5Brole%5D=faculty&s"
    cards = "".join(
        '<div class="linked-card linked-card--directory"><div class="linked-card__info">'
        f'<a class="linked-card__link" href="https://bush.tamu.edu/directory/{name.lower().replace(" ", "-")}/">'
        f'{name}</a><span class="linked-card__title">{title}</span></div><img alt="Headshot"></div>'
        for name, title in people)
    pager = "".join(
        f'<li class="pagination__item"><span class="pagination__page pagination__page--current">{n}</span></li>'
        if n == page else
        f'<li class="pagination__item"><a class="pagination__page" '
        f'href="https://bush.tamu.edu/directory/page/{n}/{query}">{n}</a></li>'
        for n in range(1, last + 1))
    return (f'<main><section class="section-wrap"><div class="directory">{cards}</div></section>'
            f'<nav class="pagination"><ul class="pagination__list">{pager}</ul></nav></main>')


@pytest.mark.parametrize("short", sorted(_BUSH_TEAMS))
def test_bush_school_units_read_every_page_of_their_directory_view(monkeypatch, short):
    team = _BUSH_TEAMS[short]
    query = f"?filter%5Blocation%5D=&filter%5Bteam%5D={team}&filter%5Bresearch_affiliation%5D=&filter%5Brole%5D=faculty&s="
    pages = {
        f"https://bush.tamu.edu/directory/{query}": _bush_page(team, 1, 3, [
            ("Avery Sample", "Professor & Department Head, Example Studies"),
            ("Casey Retired", "Professor of the Practice Emerita, Example Studies"),
            ("Devon Visitor", "Visiting Professor of the Practice, Example Studies")]),
        # The faculty view shows a professor who holds an office under the office alone.
        f"https://bush.tamu.edu/directory/page/2/{query}": _bush_page(team, 2, 3, [
            ("Blake Example", "Senior Lecturer, Example Studies"),
            ("Gray Office", "Director of the Example Institute, Example Institute"),
            ("Harper Bureau", "Associate Dean for Research, Example University, Example Studies"),
            ("Jules Bench", "Research Scientist, Example Studies"),
            ("Kit Guest", "Visiting Lecture, Example Studies")]),
        f"https://bush.tamu.edu/directory/page/3/{query}": _bush_page(team, 3, 3, [
            ("Indigo Bench", "Associate Professor of the Practice, Example Studies")]),
    }
    asked = []

    def fetch(url, **_kwargs):
        asked.append(url)
        page = pages.get(url)
        return BeautifulSoup(page, "html.parser") if page else None

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    dept = next(d for d in SCHOOL["departments"] if d["short"] == short)
    specs = faculty_graph._scrape_directory(dept)
    assert [(s["name"], s["title"], s["url"]) for s in specs] == [
        ("Avery Sample", "Professor & Department Head, Example Studies",
         "https://bush.tamu.edu/directory/avery-sample/"),
        ("Blake Example", "Senior Lecturer, Example Studies", "https://bush.tamu.edu/directory/blake-example/"),
        ("Gray Office", "Director of the Example Institute, Example Institute",
         "https://bush.tamu.edu/directory/gray-office/"),
        ("Harper Bureau", "Associate Dean for Research, Example University, Example Studies",
         "https://bush.tamu.edu/directory/harper-bureau/"),
        ("Indigo Bench", "Associate Professor of the Practice, Example Studies",
         "https://bush.tamu.edu/directory/indigo-bench/"),
    ]
    # Every page the pager links was asked for, in order, before the walk ran past the end.
    assert asked[:3] == list(pages)


@pytest.mark.parametrize("short", sorted(_BUSH_TEAMS))
def test_the_page_after_a_bush_units_last_one_is_the_whole_schools_directory_and_is_not_read(monkeypatch, short):
    team = _BUSH_TEAMS[short]
    query = f"?filter%5Blocation%5D=&filter%5Bteam%5D={team}&filter%5Bresearch_affiliation%5D=&filter%5Brole%5D=faculty&s="
    pages = {
        f"https://bush.tamu.edu/directory/{query}": _bush_page(team, 1, 2, [
            ("Avery Sample", "Professor & Department Head, Example Studies")]),
        f"https://bush.tamu.edu/directory/page/2/{query}": _bush_page(team, 2, 2, [
            ("Blake Example", "Senior Lecturer, Example Studies")]),
    }
    # Where the site sends page 3 and page 4 of a two-page view: every unit's
    # people and the offices' staff, thirty pages of them.
    whole_school = _bush_page(team, 1, 1, [
        ("Gray Office", "Director of Advising, Example Office"),
        ("Harper Bureau", "Faculty Affairs Administrator, Office of the Dean")]) + "".join(
        f'<a class="pagination__page" href="https://bush.tamu.edu/directory/page/{n}/">{n}</a>' for n in (2, 3, 30))

    def fetch(url, **_kwargs):
        if url in pages:
            return BeautifulSoup(pages[url], "html.parser")
        redirected = BeautifulSoup(whole_school, "html.parser")
        redirected._ofe_final_url = "https://bush.tamu.edu/directory/"
        return redirected

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    dept = next(d for d in SCHOOL["departments"] if d["short"] == short)
    ledger: dict = {}
    rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [dept]}, deep=True, unit_ledger=ledger)
    assert [r["pi_name"] for r in rows] == ["Avery Sample", "Blake Example"]
    assert ledger[short.lower()]["coverage"]["partial_render_rows"] == 0


@pytest.mark.parametrize(("short", "stored"), [
    ("INTA", "040077cd 119c5234 21a93424 3c56f0b7 4daa26a1 51094aaa 5c889a68 8614e7a2 98f9af8d b0170bbe b1deb415 "
             "c9b47932 da52223e"),
    ("POLS", "04a790f5 0a0cf6ae 5f54df1c 8b783d7d 97e13bcc a34e7afc b4db6b18 d97acdc9 f848f5e0 f9a8d496"),
    ("PSAA", "18d0ec25 3a26c987 4ab2f06d 65a7447e 8f8dc725"),
])
def test_bush_school_people_keep_the_ids_stored_under_their_older_spelling(short, stored):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == short)
    rows = [faculty_graph._normalize(SCHOOL, dept, {"name": page_name, "url": "https://x.example.edu/p"})
            for page_name in dept["id_names"]]
    assert sorted(r["id"] for r in rows) == [f"faculty-tamu-{short.lower()}-{tail}" for tail in stored.split()]
    assert [r["pi_name"] for r in rows] == list(dept["id_names"])


def test_a_bush_card_reviewed_as_another_colleges_professor_is_left_to_that_row(monkeypatch):
    # The reviewed cards are in the config; here each is put on the directory view as it is there.
    inta = next(d for d in SCHOOL["departments"] if d["short"] == "INTA")
    reviewed = inta["scrape"]["selectors"]["reviewed_profile_links"]
    assert {faculty_graph._id_tail("GEOG", name) for _card_link, name in reviewed} == {"geog-2318d940"}
    for (card_link, name), home_page in reviewed.items():
        slug = card_link.removeprefix("https://bush.tamu.edu/directory/").rstrip("/")
        assert name.lower().replace(" ", "-") == slug
        page = _bush_page(_BUSH_TEAMS["INTA"], 1, 1, [(name, "Associate Professor of the Practice, Example Studies")])
        monkeypatch.setattr(
            ucb_common, "fetch_soup",
            lambda url, page=page, **_kwargs: (
                BeautifulSoup(page, "html.parser") if url == inta["directory_url"] else None))
        home = {"short": "GEOG", "name": "Department of Example Studies", "majors": ["Example Studies"],
                "directory_url": "https://home.example.edu/people/",
                "faculty": [faculty_graph.faculty(name, title="Associate Professor of the Practice", url=home_page,
                                                  email="someone@example.edu")]}
        stored = f"faculty-tamu-{faculty_graph._id_tail('GEOG', name)}"
        with faculty_graph.run_start_ids(frozenset({stored})):
            rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [home, inta]}, deep=True)
        assert [r["id"] for r in rows] == [stored]
