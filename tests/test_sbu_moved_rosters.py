"""Eight Stony Brook units left their old addresses in 2026-11; each is read where it lives now."""

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.sbu_faculty import SCHOOL

_PEOPLE = "https://people.example.edu/"


def _card(name, title="", *, email=True, link=True, tag=""):
    """One card of the dept-faculty-directory theme."""
    slug = name.lower().replace(" ", "-")
    label = f'<span class="dept-faculty-directory__name">{name}</span>'
    if link:
        label = f'<a class="dept-faculty-directory__profile-link" href="{_PEOPLE}{slug}.html">{label}</a>'
    return (
        f'<article class="dept-faculty-directory__card" role="listitem">{label}'
        + (f'<p class="dept-faculty-directory__title">{title}</p>' if title else "")
        + (f'<p class="dept-faculty-directory__department">{tag}</p>' if tag else "")
        + ('<div class="dept-faculty-directory__contact"><a class="dept-faculty-directory__contact-link '
           'dept-faculty-directory__contact-link--email" '
           f'href="mailto:{email if isinstance(email, str) else slug + "@example.edu"}">Email</a></div>'
           if email else "")
        + "</article>")


def _directory(*panels):
    """Panels are (tab label, group headings and cards); a tab label of None is an untabbed page."""
    tabs, sections = [], []
    for n, (tab, *body) in enumerate(panels):
        grids = "".join(
            f'<h3 class="dept-faculty-directory__group-title">{part}</h3>' if isinstance(part, str)
            else f'<div class="dept-faculty-directory__grid" role="list">{"".join(part)}</div>'
            for part in body)
        if tab is None:
            sections.append(grids)
            continue
        tabs.append(f'<button class="dept-faculty-directory__tab" id="tab-{n}" role="tab">{tab}</button>')
        sections.append(f'<section class="dept-faculty-directory__panel" role="tabpanel" '
                        f'aria-labelledby="tab-{n}">{grids}</section>')
    return (f'<main><div class="dept-faculty-directory__tabs" role="tablist">{"".join(tabs)}</div>'
            f'{"".join(sections)}</main>')


def _profile_card(name, title, *, email=True, desc=""):
    """One card of the dept-people-profile theme."""
    slug = name.split(",")[0].lower().replace(" ", "-")
    return (
        '<div class="dept-people-profile-card"><div class="dept-people-profile-card-body">'
        f'<p class="dept-people-profile-card-name">{name}</p>'
        f'<p class="dept-people-profile-card-title">{title}</p>'
        + (f'<p class="dept-people-profile-card-email"><a href="mailto:{slug}@example.edu">Email</a></p>'
           if email else "")
        + (f'<p class="dept-people-profile-card-desc">{desc}</p>' if desc else "")
        + '</div><div class="dept-people-profile-card-footer">'
        f'<a class="dept-people-profile-card-link" href="https://lab.example.org/{slug}">View Website</a>'
        '</div></div>')


def _profile_group(heading, *cards):
    head = f'<h2 class="dept-people-profile-group-title">{heading}</h2>' if heading else ""
    return (f'<div class="dept-people-profile-wrap">{head}'
            f'<div class="dept-people-profile-grid">{"".join(cards)}</div></div>')


def _row(name, title, *, email=True, link=True):
    slug = name.lower().replace(" ", "-")
    return (name, title, f"{slug}@example.edu" if email else None, f"{_PEOPLE}{slug}.html" if link else None)


# unit -> (address it is read at, page, the people read: name, title, address, link or None for the directory)
_UNITS = {
    "PHY": (
        "https://www.stonybrook.edu/physics/people/faculty.html",
        _directory(
            ("Professors", "Professors", [_card("Avery Sample", "Professor", tag="Nuclear theory")]),
            ("Emeritus Professors", "Emeritus Professors",
             [_card("Casey Retired", "Professor"), _card("Devon Former", "Professor Emeritus")]),
            ("Research Professors, Visiting Scholars", "Research Professors, Visiting Scholars",
             [_card("Ellis Guest", "Visiting Scholar")]),
            ("Lecturers", "Lecturers", [_card("Blake Example", "Lecturer")]),
            ("Adjunct/Affiliated Professors", "Adjunct/Affiliated Professors",
             [_card("Finley Outside", "Adjunct Professor")]),
        ),
        [_row("Avery Sample", "Professor"), _row("Blake Example", "Lecturer")],
    ),
    "ECE": (
        "https://www.stonybrook.edu/electrical/faculty/faculty-directory.html",
        _directory(
            ("Core Faculty", "Core Faculty",
             [_card("Avery Sample", "Associate Professor", link=False), _card("Ellis Guest", "Visiting Professor")]),
            ("Affiliated Faculty", "Affiliated Faculty", [_card("Finley Outside", "Professor")]),
            ("Research Faculty", "Research Faculty", [_card("Blake Example", email=False, link=False)]),
            ("Adjunct Faculty", "Adjunct Faculty", [_card("Harper Parttime", link=False)]),
            ("Emeritus Faculty", "Emeritus Faculty", [_card("Casey Retired", email=False, link=False)]),
        ),
        [_row("Avery Sample", "Associate Professor", link=False), _row("Blake Example", "", email=False, link=False)],
    ),
    "MSCE": (
        "https://www.stonybrook.edu/matsci-chemeng/faculty/",
        _directory((None, [_card("Avery Sample", "Professor", tag="Chair"), _card("Casey Retired", "Emeritus"),
                           _card("Blake Example", "Research Professor")])),
        [_row("Avery Sample", "Professor"), _row("Blake Example", "Research Professor")],
    ),
    "ME": (
        "https://www.stonybrook.edu/mechanical-engineering/people/faculty.html",
        _directory((
            "Faculty",
            "Tenure-Line Faculty", [_card("Avery Sample", "Professor & Chair")],
            "Teaching Faculty & Instructors",
            [_card("Blake Example", "Assistant Professor of Practice"), _card("Gray Office", "Department Manager"),
             _card("Harper Parttime", "Adjunct Lecturer")],
            # The last card misspells the address's domain.
            "Research Faculty", [_card("Indigo Bench", "Research Assistant Professor"),
                                 _card("Kit Typo", "Research Professor", email="Kit-Typo@Example.com")],
            "Affiliated Faculty", [_card("Finley Outside", "Professor, Biomedical Engineering")],
            "Emeritus Faculty", [_card("Casey Retired", "Professor Emeritus")],
        )),
        [_row("Avery Sample", "Professor & Chair"), _row("Blake Example", "Assistant Professor of Practice"),
         _row("Indigo Bench", "Research Assistant Professor"), _row("Kit Typo", "Research Professor", email=False)],
    ),
    "WGSS": (
        "https://www.stonybrook.edu/wgss/people/",
        _directory(
            ("Faculty", [_card("Avery Sample", "Associate Professor", email=False, tag="RESEARCH: Feminist theory"),
                         _card("Harper Parttime", "Adjunct Faculty", email=False)]),
            ("Emeritus", [_card("Casey Retired", "Distinguished Professor Emerita", email=False)]),
            ("Graduate Students", [_card("Jules Learner", "PhD Student 2024-Present")]),
            ("Staff", [_card("Gray Office", "Department Administrator", email=False, link=False)]),
            ("Associate Faculty", [_card("Finley Outside", email=False, link=False, tag="History")]),
        ),
        [_row("Avery Sample", "Associate Professor", email=False)],
    ),
    "BUS": (
        "https://www.stonybrook.edu/business/faculty-research/faculty-directory/index.html",
        _directory(
            ("All", "College of Business Faculty",
             [_card("Avery Sample", "Professor", tag="Finance"),
              _card("Blake Example", "Assistant Professor of Practice", tag="Accounting"),
              _card("Harper Parttime", "Adjunct Faculty", tag="Marketing"),
              _card("Casey Retired", "Emeritus", tag="Marketing"),
              _card("Ellis Guest", "Visiting Assistant Professor", tag="Finance"),
              _card("Kit Teacher", "Senior Lecturer", tag="Finance")]),
            ("Finance", "College of Business Faculty", [_card("Avery Sample", "Professor", tag="Finance")]),
            ("Research Professors", [_card("Finley Outside", email=False, link=False)]),
        ),
        # The card's address is not read here (see the Business test below).
        [_row("Avery Sample", "Professor", email=False),
         _row("Blake Example", "Assistant Professor of Practice", email=False)],
    ),
    "BME": (
        "https://www.stonybrook.edu/bme/faculty/",
        _profile_group(None, _profile_card("Avery Sample", "SUNY Distinguished Professor"),
                       _profile_card("Blake Example", "Assistant Professor of Practice", email=False),
                       _profile_card("Casey Retired", "Professor Emeritus"),
                       _profile_card("Ellis Guest", "Visiting Professor")),
        [_row("Avery Sample", "SUNY Distinguished Professor", link=False),
         _row("Blake Example", "Assistant Professor of Practice", email=False, link=False)],
    ),
    "EST": (
        "https://www.stonybrook.edu/dtas/faculty/",
        # The card's line gives the degree before the topics.
        _profile_group("Core Faculty", _profile_card("Avery Sample, PhD", "Professor and Chair",
                                                     desc="PhD, Example University, Policy Studies;\n Energy policy"),
                       _profile_card("Casey Retired, PhD", "Professor Emeritus"))
        + _profile_group("Teaching Faculty", _profile_card("Blake Example", "Assistant Professor of Practice"),
                         _profile_card("Ellis Guest, PhD", "Visiting Assistant Professor")),
        [_row("Avery Sample", "Professor and Chair", link=False),
         _row("Blake Example", "Assistant Professor of Practice", link=False)],
    ),
}


def _read(monkeypatch, short):
    address, page, _expected = _UNITS[short]
    dept = next(d for d in SCHOOL["departments"] if d["short"] == short)
    # Only the new address answers; the old ones are retired (404) or an index without cards.
    monkeypatch.setattr(ucb_common, "fetch_soup",
                        lambda url, **_kwargs: BeautifulSoup(page, "html.parser") if url == address else None)
    return dept, faculty_graph._scrape_directory(dept)


@pytest.mark.parametrize("short", sorted(_UNITS))
def test_unit_is_read_at_its_new_address_and_only_its_faculty(monkeypatch, short):
    dept, specs = _read(monkeypatch, short)
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == [
        (name, title, email, link or dept["directory_url"]) for name, title, email, link in _UNITS[short][2]]
    assert dept["directory_url"] == _UNITS[short][0]


@pytest.mark.parametrize(("short", "research"), [("PHY", "Nuclear theory"), ("EST", "Energy policy")])
def test_the_card_research_line_is_kept_where_the_page_has_one(monkeypatch, short, research):
    _dept, specs = _read(monkeypatch, short)
    assert specs[0]["research_areas"] == research


@pytest.mark.parametrize("short", ["MSCE", "WGSS", "BUS"])
def test_a_role_or_area_tag_is_not_read_as_research(monkeypatch, short):
    _dept, specs = _read(monkeypatch, short)
    assert specs
    assert [s["research_areas"] for s in specs] == [""] * len(specs)


@pytest.mark.parametrize(("short", "stored_ids"), [
    ("PHY", {"faculty-sbu-phy-89b36680", "faculty-sbu-phy-3fdbbf89"}),
    ("ECE", {"faculty-sbu-ece-c5185e67", "faculty-sbu-ece-eff3cce7"}),
    ("MSCE", {"faculty-sbu-msce-b3cc83e3", "faculty-sbu-msce-79e7a5a2", "faculty-sbu-msce-62b7ec17",
              "faculty-sbu-msce-1bb34c80", "faculty-sbu-msce-f801d132", "faculty-sbu-msce-61068012"}),
    ("ME", {"faculty-sbu-me-b2a79861", "faculty-sbu-me-c911616b", "faculty-sbu-me-d8f344b9"}),
    ("EST", {"faculty-sbu-est-f3c60e45", "faculty-sbu-est-052fbdae", "faculty-sbu-est-84ed5980"}),
    ("BUS", {"faculty-sbu-bus-e6bbb34c", "faculty-sbu-bus-b6127670"}),
])
def test_people_the_new_pages_spell_differently_keep_their_stored_ids(short, stored_ids):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == short)
    rows = [faculty_graph._normalize(SCHOOL, dept, {"name": page_name, "url": "https://x.example.edu/p"})
            for page_name in dept["id_names"]]
    assert {r["id"] for r in rows} == stored_ids
    assert [r["pi_name"] for r in rows] == list(dept["id_names"])


_WGSS_PAGES = "https://www.stonybrook.edu/wgss/people/"
_WGSS_PROFILE = ('<html><head><title>Avery Sample | Department</title></head><body><h1>Avery Sample</h1>'
                 '<ul><li><p><a href="mailto:avery-sample@example.edu">avery-sample@example.edu</a></p></li></ul>'
                 '</body></html>')


def test_a_wgss_card_for_another_departments_professor_is_left_to_that_row(monkeypatch):
    # The Faculty tab also lists people other departments hold, and its cards carry no address:
    # the profile's address, read on every run, is what tells such a person from a new one.
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    address, page, _expected = _UNITS["WGSS"]
    # The department's cards link its own profile pages; the pass reads no other.
    pages = {address: page.replace(_PEOPLE, _WGSS_PAGES), f"{_WGSS_PAGES}avery-sample.html": _WGSS_PROFILE}
    monkeypatch.setattr(ucb_common, "fetch_soup",
                        lambda url, **_kwargs: BeautifulSoup(pages[url], "html.parser") if url in pages else None)
    wgss = next(d for d in SCHOOL["departments"] if d["short"] == "WGSS")
    assert [(s["name"], s["email"]) for s in faculty_graph._scrape_directory(wgss)] == [
        ("Avery Sample", "avery-sample@example.edu")]

    home = {"short": "HOME", "name": "Department of Example Studies", "majors": ["Example Studies"],
            "directory_url": "https://home.example.edu/people/",
            "faculty": [faculty_graph.faculty("Avery Sample", title="Professor",
                                              url="https://home.example.edu/people/avery-sample",
                                              email="avery-sample@example.edu")]}
    stored = f"faculty-sbu-{faculty_graph._id_tail('HOME', 'Avery Sample')}"
    with faculty_graph.run_start_ids(frozenset({stored})):
        rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [home, wgss]}, deep=True)
    assert [r["id"] for r in rows] == [stored]


# Five professors Sociology and History hold whom the Faculty tab lists too, by the id each card
# would get: the department, and the page its row links, spelled from the card's own name. No link
# is read from the reviewed table.
_WGSS_HELD_ELSEWHERE = {
    "wgss-0320c55f": ("SOC", "https://www.stonybrook.edu/commcms/wgss/people/{first}{last}"),
    "wgss-791d323f": ("HIST", "https://www.stonybrook.edu/commcms/wgss/people/{first}{last}.php"),
    "wgss-e5fb0463": ("SOC", "https://www.stonybrook.edu/sociology/people/{first}-{last}.html"),
    "wgss-e984bcf3": ("SOC", "https://www.stonybrook.edu/commcms/wgss/people/{first}{last}"),
    "wgss-fa38cd8d": ("SOC", "https://www.stonybrook.edu/commcms/wgss/people/{first}{last}"),
}


@pytest.mark.parametrize("card_id", sorted(_WGSS_HELD_ELSEWHERE))
def test_a_reviewed_wgss_card_is_left_to_its_home_row_when_the_profile_cannot_be_fetched(monkeypatch, card_id):
    # A card left to that row by its profile's address alone was given an id of its own, for good,
    # the first time the profile could not be fetched.
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    wgss = next(d for d in SCHOOL["departments"] if d["short"] == "WGSS")
    reviewed = wgss["scrape"]["selectors"].get("reviewed_profile_links", {})
    names = {faculty_graph._id_tail("WGSS", name): name for _card_link, name in reviewed}
    assert card_id in sorted(names)
    name = names[card_id]
    first, last = name.lower().split()
    short, home_page = _WGSS_HELD_ELSEWHERE[card_id]

    def card(person):
        return _card(person, "Professor", email=False).replace(
            f"{_PEOPLE}{person.lower().replace(' ', '-')}.html", f"{_WGSS_PAGES}{person.replace(' ', '-')}.html")

    avery = f"{_WGSS_PAGES}Avery-Sample.html"
    pages = {wgss["directory_url"]: _directory(("Faculty", [card("Avery Sample"), card(name)])),
             avery: _WGSS_PROFILE}
    asked = []

    def fetch(url, **_kwargs):
        # The listing and the invented person's profile answer; nothing else does.
        asked.append(url)
        return BeautifulSoup(pages[url], "html.parser") if url in pages else None

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    home = {"short": short, "name": "Department of Example Studies", "majors": ["Example Studies"],
            "directory_url": "https://home.example.edu/people/",
            "faculty": [faculty_graph.faculty(name, title="Professor",
                                              url=home_page.format(first=first, last=last))]}
    stored = f"faculty-sbu-{faculty_graph._id_tail(short, name)}"
    ledger = {}
    with faculty_graph.run_start_ids(frozenset({stored})):
        rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [home, wgss]}, deep=True,
                                                 unit_ledger=ledger)
    assert [(r["id"], r["contact_email"]) for r in rows] == [
        (stored, None),
        (f"faculty-sbu-{faculty_graph._id_tail('WGSS', 'Avery Sample')}", "avery-sample@example.edu")]
    # Read on this page all the same: the unit has seen the person it leaves to the other row.
    assert f"faculty-sbu-{card_id}" in ledger["wgss"]["observed_entity_ids"]
    # The address pass reads the department's own profile pages only, not the other department's.
    assert asked == [wgss["directory_url"], avery]


def test_a_business_address_is_the_profile_pages_not_the_directory_cards(monkeypatch):
    # The directory card of a person with a numbered address leaves the number out; the person's
    # own page prints the address, above the college's box in the footer.
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    address, page, _expected = _UNITS["BUS"]
    # The college's cards link its own profile pages; the pass reads no other.
    own_pages = "https://www.stonybrook.edu/business/faculty-research/faculty-directory/"
    page = page.replace(_PEOPLE, own_pages)

    def profile(name, own):
        own = f'<p><a href="mailto:{own}">{own}</a></p>' if own else ""
        return (f'<html><head><title>{name} | College of Business</title></head><body><h1>{name}</h1>'
                f'<section class="dept-content-snippet">{own}</section><footer class="dept-footer">'
                '<p><a href="mailto:collegeofbusiness@example.edu">collegeofbusiness@example.edu</a></p></footer>'
                '</body></html>')

    pages = {address: page,
             f"{own_pages}avery-sample.html": profile("Avery Sample", "avery.sample.4@example.edu"),
             f"{own_pages}blake-example.html": profile("Blake Example", None)}
    monkeypatch.setattr(ucb_common, "fetch_soup",
                        lambda url, **_kwargs: BeautifulSoup(pages[url], "html.parser") if url in pages else None)
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "BUS")
    assert [(s["name"], s["email"]) for s in faculty_graph._scrape_directory(dept)] == [
        ("Avery Sample", "avery.sample.4@example.edu"), ("Blake Example", None)]


def test_business_cards_reviewed_as_another_departments_professors_are_left_to_those_rows(monkeypatch):
    # The reviewed cards are in the config; here each is put on the "All" tab as it is there.
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    bus = next(d for d in SCHOOL["departments"] if d["short"] == "BUS")
    reviewed = bus["scrape"]["selectors"]["reviewed_profile_links"]
    assert len(reviewed) == 4
    assert sorted(faculty_graph._id_tail(short, name) for (_card_link, name), short in zip(
        reviewed, ("ECON", "ECON", "POL", "POL"), strict=True)) == [
            "econ-87dc6fd3", "econ-db7639ce", "pol-35bc08d6", "pol-d7f7e820"]
    for ((card_link, name), home_page), short in zip(reviewed.items(), ("ECON", "ECON", "POL", "POL"), strict=True):
        assert card_link.startswith("https://www.stonybrook.edu/business/faculty-research/faculty-directory/")
        card = _card(name, "Professor", email=False).replace(
            f"{_PEOPLE}{name.lower().replace(' ', '-')}.html", card_link)
        page = _directory(("All", "College of Business Faculty", [card]))
        asked = []

        def fetch(url, page=page, asked=asked, **_kwargs):
            asked.append(url)
            return BeautifulSoup(page, "html.parser") if url == bus["directory_url"] else None

        monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
        home = {"short": short, "name": "Department of Example Studies", "majors": ["Example Studies"],
                "directory_url": "https://home.example.edu/people/",
                "faculty": [faculty_graph.faculty(name, title="Professor", url=home_page)]}
        stored = f"faculty-sbu-{faculty_graph._id_tail(short, name)}"
        with faculty_graph.run_start_ids(frozenset({stored})):
            rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [home, bus]}, deep=True)
        assert [r["id"] for r in rows] == [stored]
        # The address pass reads the college's own profile pages only, not the other department's.
        assert asked == [bus["directory_url"]]


def test_an_msce_card_reviewed_as_a_chemistry_professor_is_left_to_that_row(monkeypatch):
    # The reviewed card is in the config; here it is put on the page as it is there.
    msce = next(d for d in SCHOOL["departments"] if d["short"] == "MSCE")
    reviewed = msce["scrape"]["selectors"]["reviewed_profile_links"]
    assert [faculty_graph._id_tail("CHEM", name) for _card_link, name in reviewed] == ["chem-032929b0"]
    ((card_link, name), home_page), = reviewed.items()
    card = _card(name, "Professor").replace(f"{_PEOPLE}{name.lower().replace(' ', '-')}.html", card_link)
    page = _directory((None, [card]))
    monkeypatch.setattr(
        ucb_common, "fetch_soup",
        lambda url, **_kwargs: BeautifulSoup(page, "html.parser") if url == msce["directory_url"] else None)
    # Chemistry's own listing has no address; its row is the stored one.
    home = {"short": "CHEM", "name": "Department of Example Studies", "majors": ["Example Studies"],
            "directory_url": "https://home.example.edu/people/",
            "faculty": [faculty_graph.faculty(name, title="Professor", url=home_page)]}
    stored = f"faculty-sbu-{faculty_graph._id_tail('CHEM', name)}"
    with faculty_graph.run_start_ids(frozenset({stored})):
        rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [msce, home]}, deep=True)
    assert [r["id"] for r in rows] == [stored]
