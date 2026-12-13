"""MIT Civil and Environmental Engineering lists each person as a WordPress post block."""

import hashlib

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.mit_faculty import SCHOOL


def _post(name, slug, title, intro):
    return (
        '<li class="wp-block-post post-1 people type-people status-publish hentry">'
        '<div class="wp-block-group cp-people-box-link">'
        '<figure class="wp-block-post-featured-image"><img alt="Headshot"></figure>'
        '<div class="wp-block-group cp-people-title">'
        f'<h2 class="has-text-align-center wp-block-post-title"><a href="https://cee.mit.edu/people_individual/'
        f'{slug}/" target="_self">{name}</a></h2>'
        '<div class="is-acf-field is-text-field has-text-align-center wp-block-mfb-meta-field-block">'
        f'<div class="value">{title}</div></div>'
        '<div class="is-acf-field is-textarea-field has-text-align-center wp-block-mfb-meta-field-block">'
        f'<div class="value">{intro}</div></div></div></div></li>')


_PAGE = ('<main><h1>Faculty</h1><ul class="columns-3 wp-block-post-template">'
         + _post("Avery Sample", "avery-sample", "Example Career Development Professor, Associate Professor",
                 "Studies the ecology of coastal microbes.")
         + _post("Blake Example", "blake-example", "Professor, Associate Department Head",
                 "Models urban water systems.")
         + _post("Casey Retired", "casey-retired", "Professor Emeritus", "Structural mechanics.")
         + _post("Devon Visitor", "devon-visitor", "Visiting Associate Professor", "Transport networks.")
         + _post("Kit Teacher", "kit-teacher", "Senior Lecturer", "Teaches design studios.")
         + '</ul></main>')


def _profile(name, address, linked=True):
    # The department's own address sits in the footer list the older profile pages kept the person's in.
    shown = f'<a href="mailto:{address}">{address}</a>' if linked else address
    return ('<html><head><title>' + name + ' - CEE</title></head><body><main><h1>' + name + '</h1>'
            '<div class="is-acf-field is-text-field cp-email-field wp-block-mfb-meta-field-block">'
            f'<div class="prefix">EMAIL</div><div class="value"><p>{shown}</p></div></div></main>'
            '<footer><ul><li><a href="mailto:office@example.edu">Contact the department</a></li></ul></footer>'
            '</body></html>')


# Some profiles link the address, some print it as text.
_PROFILES = {
    "https://cee.mit.edu/people_individual/avery-sample/": _profile("Avery Sample", "asample@example.edu"),
    "https://cee.mit.edu/people_individual/blake-example/": _profile(
        "Blake Example", "bexample@example.edu", linked=False),
}


def _fetch(dept):
    def fetch(url, **_kwargs):
        if url == dept["directory_url"]:
            return BeautifulSoup(_PAGE, "html.parser")
        page = _PROFILES.get(url)
        return BeautifulSoup(page, "html.parser") if page else None
    return fetch


def test_post_blocks_are_read_and_the_ladder_still_applies(monkeypatch):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "CEE")
    monkeypatch.setattr(ucb_common, "fetch_soup", _fetch(dept))
    specs = faculty_graph._scrape_directory(dept)
    assert [(s["name"], s["title"], s["url"], s["research_areas"]) for s in specs] == [
        ("Avery Sample", "Example Career Development Professor, Associate Professor",
         "https://cee.mit.edu/people_individual/avery-sample/", "Studies the ecology of coastal microbes."),
        ("Blake Example", "Professor, Associate Department Head",
         "https://cee.mit.edu/people_individual/blake-example/", "Models urban water systems."),
    ]


def test_the_address_is_read_from_each_profile_on_every_run(monkeypatch):
    # The listing has no address, and a joint appointee is told from a new person only by it.
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "CEE")
    monkeypatch.setattr(ucb_common, "fetch_soup", _fetch(dept))
    specs = faculty_graph._scrape_directory(dept)
    assert [(s["name"], s["email"]) for s in specs] == [
        ("Avery Sample", "asample@example.edu"), ("Blake Example", "bexample@example.edu")]


def test_a_joint_appointee_is_left_to_the_row_another_department_holds(monkeypatch):
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    cee = next(d for d in SCHOOL["departments"] if d["short"] == "CEE")
    monkeypatch.setattr(ucb_common, "fetch_soup", _fetch(cee))
    # Another department's listing gives the same person, stored there, with the same address.
    home = {"short": "HOME", "name": "Department of Example Studies", "majors": ["Example Studies"],
            "directory_url": "https://home.example.edu/people/",
            "faculty": [faculty_graph.faculty("Avery Q. Sample", title="Professor",
                                              url="https://home.example.edu/people/avery-sample",
                                              email="asample@example.edu")]}
    school = {**SCHOOL, "departments": [cee, home]}
    stored = f"faculty-mit-{faculty_graph._id_tail('HOME', 'Avery Q. Sample')}"
    with faculty_graph.run_start_ids(frozenset({stored})):
        rows = faculty_graph.fetch_and_normalize(school, deep=True)
    assert sorted((r["id"], r["pi_name"]) for r in rows) == sorted([
        (stored, "Avery Q. Sample"),
        (f"faculty-mit-{faculty_graph._id_tail('CEE', 'Blake Example')}", "Blake Example"),
    ])


def test_cards_reviewed_as_another_departments_professors_are_left_to_those_rows(monkeypatch):
    # The reviewed cards are in the config; here each is put on the page as it is there.
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    cee = next(d for d in SCHOOL["departments"] if d["short"] == "CEE")
    # The table's first two entries; the four after them have their own test below.
    reviewed = dict(list(cee["scrape"]["selectors"]["reviewed_profile_links"].items())[:2])
    homes = ("ARCH", "EECS")
    assert sorted(faculty_graph._id_tail(short, name) for (_card_link, name), short in zip(
        reviewed, homes, strict=True)) == ["arch-818fbecb", "eecs-5e75b45f"]
    for ((card_link, name), home_page), short in zip(reviewed.items(), homes, strict=True):
        slug = card_link.removeprefix("https://cee.mit.edu/people_individual/").rstrip("/")
        page = ('<main><ul class="wp-block-post-template">'
                + _post(name, slug, "Professor", "Studies example systems.")
                + '</ul></main>')
        asked = []

        def fetch(url, page=page, asked=asked, **_kwargs):
            asked.append(url)
            return BeautifulSoup(page, "html.parser") if url == cee["directory_url"] else None

        monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
        home = {"short": short, "name": "Department of Example Studies", "majors": ["Example Studies"],
                "directory_url": "https://home.example.edu/people/",
                "faculty": [faculty_graph.faculty(name, title="Professor", url=home_page)]}
        stored = f"faculty-mit-{faculty_graph._id_tail(short, name)}"
        with faculty_graph.run_start_ids(frozenset({stored})):
            rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [cee, home]}, deep=True)
        assert [r["id"] for r in rows] == [stored]
        # The address pass reads the department's own profile pages only.
        assert asked == [cee["directory_url"]]


def _arch_card(name, link):
    return ('<article class="profile"><a class="card-link" href="' + link + '"></a>'
            f'<h4 class="faux-full-title">{name}</h4>'
            '<div class="field--name-field-professional-titles">Professor</div></article>')


_ARCH_SPELLINGS = ["/people/", "/index%2ephp/people/", "/index%2Ephp/people/"]


@pytest.mark.parametrize("spelling", _ARCH_SPELLINGS)
def test_architecture_stores_a_profile_link_in_one_spelling(monkeypatch, spelling):
    # Its listing pages link one profile two ways, and which page does changes by the week.
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    arch = next(d for d in SCHOOL["departments"] if d["short"] == "ARCH")
    page = "<main>" + _arch_card("Avery Sample", spelling + "avery-sample") + "</main>"
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **_kwargs: (
        BeautifulSoup(page, "html.parser") if url == arch["directory_url"] else None))
    specs = faculty_graph._scrape_directory(arch)
    assert [(s["name"], s["url"]) for s in specs] == [
        ("Avery Sample", "https://architecture.mit.edu/people/avery-sample")]


def test_architecture_pages_that_spell_the_links_differently_give_one_row_a_person(monkeypatch):
    # The spelling goes by listing page: a person the first page links one way is linked the
    # other way on the next.
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    arch = next(d for d in SCHOOL["departments"] if d["short"] == "ARCH")
    pages = {
        arch["directory_url"]: "<main>" + _arch_card("Avery Sample", "/people/avery-sample") + "</main>",
        arch["directory_url"] + "&page=1": (
            "<main>" + _arch_card("Avery Sample", "/index%2ephp/people/avery-sample")
            + _arch_card("Blake Example", "/index%2Ephp/people/blake-example") + "</main>"),
    }
    asked = []

    def fetch(url, **_kwargs):
        asked.append(url)
        return BeautifulSoup(pages[url], "html.parser") if url in pages else None

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    specs = faculty_graph._scrape_directory(arch)
    assert arch["directory_url"] + "&page=1" in asked
    assert [(s["name"], s["url"]) for s in specs] == [
        ("Avery Sample", "https://architecture.mit.edu/people/avery-sample"),
        ("Blake Example", "https://architecture.mit.edu/people/blake-example")]


def test_a_reviewed_link_is_looked_up_by_the_link_in_its_stored_spelling(monkeypatch):
    # No unit has both a link rule and a reviewed table today. One that does keys its table by
    # the link as it is stored, so the rule is applied first.
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    arch = next(d for d in SCHOOL["departments"] if d["short"] == "ARCH")
    home = "https://home.example.edu/people/avery-sample"
    unit = {**arch, "scrape": {**arch["scrape"], "selectors": {
        **arch["scrape"]["selectors"],
        "reviewed_profile_links": {
            ("https://architecture.mit.edu/people/avery-sample", "Avery Sample"): home}}}}
    page = "<main>" + _arch_card("Avery Sample", "/index%2ephp/people/avery-sample") + "</main>"
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **_kwargs: (
        BeautifulSoup(page, "html.parser") if url == arch["directory_url"] else None))
    assert [(s["name"], s["url"]) for s in faculty_graph._scrape_directory(unit)] == [("Avery Sample", home)]


def test_a_link_architectures_page_gives_outside_a_card_is_known_by_the_stored_spelling(monkeypatch):
    # The links of a page are what tells a person the cards missed from one who left. Stored
    # rows hold the first spelling, so a link in the second has to be read as the same page.
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    arch = next(d for d in SCHOOL["departments"] if d["short"] == "ARCH")
    page = ("<main>" + _arch_card("Avery Sample", "/people/avery-sample")
            + '<p><a href="/index%2ephp/people/blake-example">Blake Example</a></p></main>')
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **_kwargs: (
        BeautifulSoup(page, "html.parser") if url == arch["directory_url"] else None))
    ledger = {}
    faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [arch]}, deep=True, unit_ledger=ledger)
    links = {value for kind, value in ledger["arch"]["document_identities"] if kind == "url"}
    assert "architecture.mit.edu/people/blake-example" in links
    assert not [link for link in links if "%2e" in link]


@pytest.mark.parametrize("spelling", _ARCH_SPELLINGS)
def test_the_card_reviewed_as_architectures_is_left_to_that_row_however_its_page_is_linked(monkeypatch, spelling):
    # Stored with the other spelling in three of the eight refreshes to 2026-12-08, the row no
    # longer met this unit's card, and the person was given a second id with no address.
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    cee = next(d for d in SCHOOL["departments"] if d["short"] == "CEE")
    arch = next(d for d in SCHOOL["departments"] if d["short"] == "ARCH")
    site = "https://architecture.mit.edu/people/"
    (card_link, name), home_page = next(
        entry for entry in cee["scrape"]["selectors"]["reviewed_profile_links"].items()
        if entry[1].startswith(site))
    slug = card_link.removeprefix("https://cee.mit.edu/people_individual/").rstrip("/")
    pages = {
        cee["directory_url"]: ('<main><ul class="wp-block-post-template">'
                               + _post(name, slug, "Professor", "Studies example systems.") + "</ul></main>"),
        arch["directory_url"]: "<main>" + _arch_card(name, spelling + home_page.removeprefix(site)) + "</main>",
    }
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **_kwargs: (
        BeautifulSoup(pages[url], "html.parser") if url in pages else None))
    stored = f"faculty-mit-{faculty_graph._id_tail('ARCH', name)}"
    # The school reads this unit before Architecture.
    order = [d["short"] for d in SCHOOL["departments"]]
    assert order.index("CEE") < order.index("ARCH")
    with faculty_graph.run_start_ids(frozenset({stored})):
        rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [cee, arch]}, deep=True)
    assert [(r["id"], r["url"]) for r in rows] == [(stored, home_page)]


# Four more of the people other departments hold, by the id each card would get: the department,
# and a digest of its page for the person, so a reviewed link that changes fails here without
# being spelled.
_HELD_ELSEWHERE = {
    "cee-5090b0e5": ("EAPS", "75ba910b5b5b7d3c"),
    "cee-64210735": ("NSE", "5392c1e6c2e42081"),
    "cee-6d03eefd": ("IDSS", "445cc2cbf81f3d90"),
    "cee-b117f621": ("CHEME", "00271380d778b82a"),
}


@pytest.mark.parametrize("card_id", sorted(_HELD_ELSEWHERE))
def test_a_reviewed_card_is_left_to_its_home_row_when_the_profile_cannot_be_fetched(monkeypatch, card_id):
    # A card left to that row by its profile's address alone was given an id of its own the first
    # time the profile could not be fetched.
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    cee = next(d for d in SCHOOL["departments"] if d["short"] == "CEE")
    reviewed = cee["scrape"]["selectors"]["reviewed_profile_links"]
    names = {faculty_graph._id_tail("CEE", name): name for _card_link, name in reviewed}
    assert card_id in sorted(names)
    name = names[card_id]
    words = name.lower().split()
    short, digest = _HELD_ELSEWHERE[card_id]
    home_page = next(link for (_card_link, listed), link in reviewed.items() if listed == name)
    assert hashlib.sha256(home_page.encode()).hexdigest()[:16] == digest
    avery = "https://cee.mit.edu/people_individual/avery-sample/"
    pages = {cee["directory_url"]: (
        '<main><ul class="wp-block-post-template">'
        + _post("Avery Sample", "avery-sample", "Associate Professor", "Studies the ecology of coastal microbes.")
        + _post(name, "-".join(words), "Professor", "Studies example systems.")
        + '</ul></main>'),
        avery: _PROFILES[avery]}
    asked = []

    def fetch(url, **_kwargs):
        # The listing and the invented person's profile answer; nothing else does.
        asked.append(url)
        return BeautifulSoup(pages[url], "html.parser") if url in pages else None

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    home = {"short": short, "name": "Department of Example Studies", "majors": ["Example Studies"],
            "directory_url": "https://home.example.edu/people/",
            "faculty": [faculty_graph.faculty(name, title="Professor", url=home_page)]}
    # Each home department is read where the school's own order has it, before or after this one.
    order = [d["short"] for d in SCHOOL["departments"]]
    departments = [home, cee] if order.index(short) < order.index("CEE") else [cee, home]
    stored = f"faculty-mit-{faculty_graph._id_tail(short, name)}"
    ledger = {}
    with faculty_graph.run_start_ids(frozenset({stored})):
        rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": departments}, deep=True,
                                                 unit_ledger=ledger)
    assert {r["id"]: r["contact_email"] for r in rows} == {
        stored: None,
        f"faculty-mit-{faculty_graph._id_tail('CEE', 'Avery Sample')}": "asample@example.edu"}
    # Read on this page all the same: the unit has seen the person it leaves to the other row.
    assert f"faculty-mit-{card_id}" in ledger["cee"]["observed_entity_ids"]
    # The address pass reads the department's own profile pages only, not the other department's.
    assert asked == [cee["directory_url"], avery]
