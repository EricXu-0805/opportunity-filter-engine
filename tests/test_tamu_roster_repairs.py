"""Texas A&M: the engineering feed retagged one department, and four schools moved their rosters."""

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
    _person("Gray Officer", ["itde", "Staff"], ["Program Coordinator"], "goffice"),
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
            ("Gray Officer", "Director of the Example Institute, Example Institute"),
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
        ("Gray Officer", "Director of the Example Institute, Example Institute",
         "https://bush.tamu.edu/directory/gray-officer/"),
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
        ("Gray Officer", "Director of Advising, Example Office"),
        ("Harper Bureau", "Faculty Affairs Administrator, Office of the Dean")]) + "".join(
        f'<a class="pagination__page" href="https://bush.tamu.edu/directory/page/{n}/">{n}</a>' for n in (2, 3, 30))

    def fetch(url, **_kwargs):
        page = BeautifulSoup(pages.get(url, whole_school), "html.parser")
        page._ofe_final_url = url if url in pages else "https://bush.tamu.edu/directory/"
        return page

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


# ---- Mays, Architecture and PVFA: the same cards, with the rank on the profile ----

_ARCH_VIEW = "https://www.arch.tamu.edu/directory/?filter%5Bteam%5D={}&filter%5Brole%5D=faculty&s="
_CARD_VIEWS = {
    "MAYS": "https://mays.tamu.edu/directory/",
    "ARCH": _ARCH_VIEW.format("architecture"),
    "COSC": _ARCH_VIEW.format("construction-science"),
    "LAUP": _ARCH_VIEW.format("landscape-architecture-and-urban-planning"),
    "PVFA": "https://pvfa.tamu.edu/directory/?filter%5Brole%5D=faculty&s=",
}


def _profile_link(view, name):
    return f"{view.split('/directory/')[0]}/directory/{name.lower().replace(' ', '-')}/"


def _card_page(view, page, last, people):
    site, query = view.split("/directory/")
    cards = "".join(
        '<div class="linked-card linked-card--directory"><div class="linked-card__info">'
        f'<a aria-label="Profile" class="linked-card__link" href="{_profile_link(view, name)}">{name}</a>'
        f'<span class="linked-card__title">{title}</span></div><img alt="Headshot"/></div>'
        for name, title in people)
    pager = "".join(
        f'<li class="pagination__item"><span class="pagination__page pagination__page--current">{n}</span></li>'
        if n == page else
        f'<li class="pagination__item"><a class="pagination__page" '
        f'href="{site}/directory/page/{n}/{query.removesuffix("=")}">{n}</a></li>'
        for n in range(1, last + 1))
    return (f'<main><section class="section-wrap"><div class="directory">{cards}</div></section>'
            f'<nav class="pagination"><ul class="pagination__list">{pager}</ul></nav></main>')


def _profile_page(name, titles, contact="", tags=(), heading="", items="", links=""):
    tagged = [f'<a class="tag tag--category" href="https://x.example.edu/academic-specialty/'
              f'{t.lower().replace(" ", "-")}/" tabindex="0">{t}</a>' for t in tags]
    # One tag is printed bare; several are printed as a list.
    expertise = tagged[0] if len(tagged) == 1 else (
        '<ul class="tag-collection">' + "".join(f"<li>{tag}</li>" for tag in tagged) + "</ul>")
    section = (
        '<section class="section-wrap"><div class="card-group"><div class="section-intro section-intro--center">'
        '<div class="section-intro__container"><div class="section-intro__content"><div class="heading-group">'
        f"<h2>{heading}</h2></div></div></div></div>{items}</div></section>" if heading else "")
    return (
        '<main><div class="profile-preview profile-preview--inline"><div class="profile-preview__info">'
        f'<div class="info__container"><h1 class="info__name">{name}</h1>'
        f'<span class="info__title">{"<br/>".join(titles)}</span></div>'
        f'<span class="profile-preview__label">Contact</span><ul class="info__contact">{contact}'
        '<li class="location"><svg><use href="#pin"></use></svg>Example Hall 101</li></ul>'
        + (f'<span class="profile-preview__label">Areas of Expertise</span>{expertise}' if tags else "")
        + f"</div></div>{section}{links}</main>")


def _mailto(address):
    return f'<li class="email"><svg><use href="#mail"></use></svg><a href="mailto:{address}">{address}</a></li>'


# The School of Architecture's profiles print the address through Cloudflare's
# email protection: no mailto link, and the text is a placeholder.
_MASKED = ('<li class="email"><svg><use href="#mail"></use></svg><a href="/cdn-cgi/l/email-protection#0a0b0c">'
           '<span class="__cf_email__" data-cfemail="0a0b0c">[email&#160;protected]</span></a></li>')


def _carded_site(short):
    view = _CARD_VIEWS[short]
    site, query = view.split("/directory/")
    pages = {
        view: _card_page(view, 1, 2, [
            ("Avery Sample", "Professor, Example Studies"),
            # An office holder's card prints the office alone; the profile prints the rank under it.
            ("Gray Officer", "Associate Dean for Research"),
            ("Casey Retired", "Professor Emeritus, Example Studies"),
            ("Devon Visitor", "Visiting Lecturer, Example Studies")]),
        f"{site}/directory/page/2/{query}": _card_page(view, 2, 2, [
            ("Blake Example", "Senior Lecturer, Example Studies"),
            ("Jules Bench", "Program Coordinator II"),
            ("Kit Student", ""),
            ("Harper Bureau", "Academic Program Director for the Ph.D. in Example Studies"),
            ("Lane Campus", "Director of the Example Campus"),
            ("Marlow Ledger", "Lecturer, Example Studies"),
            ("Indigo Bench", "Assistant Professor, Example Studies")]),
        _profile_link(view, "Avery Sample"): _profile_page(
            "Avery Sample", ["Professor, Example Studies", "Example Chair in Example Studies"],
            _mailto("asample@example.edu"), tags=["Example Systems", "Sample Markets"],
            heading="Research Interests",
            items='<div class="inline-flow"><div class="card card--inline"><div class="card__content">'
                  '<div class="heading-group"><h3>Closed-Loop Examples</h3></div></div></div>'
                  '<div class="card card--inline"><div class="card__content"><div class="heading-group">'
                  "<h3>Sample Markets</h3></div></div></div></div>"),
        _profile_link(view, "Gray Officer"): _profile_page(
            "Gray Officer", ["Associate Dean for Research", "Professor, Example Studies"],
            _mailto("goffice@example.edu"), tags=["Example Governance"]),
        _profile_link(view, "Casey Retired"): _profile_page("Casey Retired", ["Professor Emeritus, Example Studies"]),
        _profile_link(view, "Devon Visitor"): _profile_page("Devon Visitor", ["Visiting Lecturer, Example Studies"]),
        _profile_link(view, "Blake Example"): _profile_page(
            "Blake Example", ["Senior Lecturer, Example Studies"], _MASKED, heading="Scholarly Interests",
            items='<div class="custom-content__container"><ul><li>Example performance</li>'
                  "<li>Sample festivals</li></ul></div>",
            # An address outside the person's own contact list is not theirs.
            links='<section><h2>Links</h2><a href="mailto:office@example.edu">Example Office</a></section>'),
        _profile_link(view, "Jules Bench"): _profile_page(
            "Jules Bench", ["Program Coordinator II, Example Office"], _mailto("jbench@example.edu")),
        _profile_link(view, "Harper Bureau"): _profile_page(
            "Harper Bureau", ["Academic Program Director for the Ph.D. in Example Studies; "
                              "Head of Research for the Example Lab"],
            _mailto("hbureau@example.edu")),
        _profile_link(view, "Lane Campus"): _profile_page(
            "Lane Campus", ["Director of the Example Campus; Associate Director of Operations"],
            _mailto("lcampus@example.edu")),
        _profile_link(view, "Marlow Ledger"): _profile_page(
            "Marlow Ledger", ["Lecturer, Example Studies"], _mailto("mledger@example.edu"),
            tags=["BUAD", "Example Auditing", "ACCT"]),
        # Kit Student's profile does not answer, and Indigo Bench's is answered by the directory.
    }
    asked = []

    def fetch(url, **_kwargs):
        asked.append(url)
        if url == _profile_link(view, "Indigo Bench"):
            page = BeautifulSoup(pages[view], "html.parser")
            page._ofe_final_url = f"{site}/directory/"
            return page
        return BeautifulSoup(pages[url], "html.parser") if url in pages else None

    return view, fetch, asked


@pytest.fixture(scope="module")
def _tamu_id_tails():
    # Reuse the real stored IDs when validating ARCH and LAUP absence holds.
    return faculty_graph._stored_id_tails(SCHOOL)


def _stored_as(monkeypatch, short, *names):
    tails = frozenset({faculty_graph._id_tail(short, name) for name in names} | {f"{short.lower()}-00000000"})
    monkeypatch.setattr(faculty_graph, "_stored_id_tails", lambda school: tails)


@pytest.fixture
def carded_dept(short, monkeypatch, request):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == short)
    if dept.get("absence_holds"):
        tails = request.getfixturevalue("_tamu_id_tails")
        monkeypatch.setattr(faculty_graph, "_stored_id_tails", lambda school: tails)
    elif short == "MAYS":
        # Mays reads its whole directory, and an unranked card's profile only for a stored person.
        _stored_as(monkeypatch, short, "Gray Officer")
    return dept


@pytest.mark.parametrize("short", sorted(_CARD_VIEWS))
def test_a_carded_unit_takes_rank_from_the_card_and_reads_a_profile_where_it_must(monkeypatch, short, carded_dept):
    view, fetch, asked = _carded_site(short)
    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    monkeypatch.setattr("requests.get", lambda *_args, **_kwargs: pytest.fail("the old feed was asked"))
    rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [carded_dept]}, deep=True)
    read = {r["pi_name"]: (r["metadata"]["faculty_title"], r["contact_email"], r["keywords"], r["url"]) for r in rows}
    director = {"Harper Bureau": (
        "Academic Program Director for the Ph.D. in Example Studies",
        "hbureau@example.edu", [], _profile_link(view, "Harper Bureau"))}
    # Mays's tags are the school's specialties and course prefixes: a specialty stands in only for
    # a person with no interests section of their own, and a prefix never does.
    mays = short == "MAYS"
    assert read == {
        # A card that states a rank keeps its own line: the chair the profile adds is not read into it.
        "Avery Sample": ("Professor, Example Studies", "asample@example.edu",
                         ["Closed-Loop Examples", "Sample Markets"] if mays else
                         ["Example Systems", "Sample Markets", "Closed-Loop Examples"],
                         _profile_link(view, "Avery Sample")),
        "Gray Officer": ("Associate Dean for Research Professor, Example Studies", "goffice@example.edu",
                        ["Example Governance"], _profile_link(view, "Gray Officer")),
        "Marlow Ledger": ("Lecturer, Example Studies", "mledger@example.edu",
                          ["Example Auditing"] if mays else ["BUAD", "Example Auditing", "ACCT"],
                          _profile_link(view, "Marlow Ledger")),
        "Blake Example": ("Senior Lecturer, Example Studies", None, ["Example performance", "Sample festivals"],
                          _profile_link(view, "Blake Example")),
        "Indigo Bench": ("Assistant Professor, Example Studies", None, [], _profile_link(view, "Indigo Bench")),
        # Only PVFA's faculty view titles a professor by an office alone, and only by this office:
        # Lane Campus, a director of something else, is read nowhere.
        **(director if short == "PVFA" else {}),
    }
    # Both pages of the view were read before any profile.
    assert asked[:2] == [view, view.replace("/directory/", "/directory/page/2/")]
    # Then the profiles that decide a rank, then the ones read for an address and interests. A card
    # that says emeritus or visiting is judged without its profile; of Mays's cards with no rank,
    # the school's staff and students among them, only a stored person's is asked for.
    unranked = ["Gray Officer"] if mays else [
        "Gray Officer", "Jules Bench", "Kit Student", *([] if short == "PVFA" else ["Harper Bureau"]), "Lane Campus"]
    ranked = ["Avery Sample", "Blake Example", *(["Harper Bureau"] if short == "PVFA" else []),
              "Marlow Ledger", "Indigo Bench"]
    profiles = [url for url in asked if url != view and "/directory/page/" not in url]
    assert profiles == [_profile_link(view, name) for name in unranked + ranked]


def test_mays_reads_every_unranked_card_while_the_corpus_holds_none_of_its_people(monkeypatch):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "MAYS")
    view, fetch, asked = _carded_site("MAYS")
    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    monkeypatch.setattr(faculty_graph, "_stored_id_tails", lambda school: frozenset({"arch-00000000"}))
    rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [dept]}, deep=True)
    assert "Gray Officer" in [r["pi_name"] for r in rows]
    assert {_profile_link(view, name) for name in ("Gray Officer", "Jules Bench", "Kit Student", "Lane Campus")} <= set(asked)


@pytest.mark.parametrize("short", ["MAYS", "PVFA"])
def test_a_ranked_cards_profile_is_read_once_and_six_people_a_week(monkeypatch, tmp_path, short, carded_dept):
    import json

    view = _CARD_VIEWS[short]
    people = [(f"Sample Person{n}", "Professor, Example Studies") for n in "ABCDEFGHIJ"]
    pages = {view: _card_page(view, 1, 1, people),
             **{_profile_link(view, name): _profile_page(name, [title], _mailto(f"p{i}@example.edu"))
                for i, (name, title) in enumerate(people)}}
    down: set[str] = set()
    asked: list[str] = []

    def fetch(url, **_kwargs):
        asked.append(url)
        if url in down or url not in pages:
            return None
        # As the real fetch marks a page it read: the row keeps a capture of it.
        return ucb_common._mark_fetched_soup_observation(
            BeautifulSoup(pages[url], "html.parser"), requested_url=url, final_url=url)

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    stored = tmp_path / "opportunities.json"
    stored.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(ucb_common, "PROCESSED_FILE", stored)

    def week():
        """One refresh: read against what the corpus holds, then merge into it."""
        del asked[:]
        corpus = json.loads(stored.read_text(encoding="utf-8"))
        with faculty_graph.run_start_profiles(faculty_graph.captured_profile_pages(corpus)):
            rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [carded_dept]}, deep=True)
        assert [r["pi_name"] for r in rows] == [name for name, _title in people]
        if not corpus:
            stored.write_text(json.dumps(rows, default=str), encoding="utf-8")
        else:
            faculty_graph.merge_into_processed(rows)
        addresses = [bool(r["contact_email"]) for r in json.loads(stored.read_text(encoding="utf-8"))]
        return addresses, [url.split("/directory/")[1].strip("/") for url in asked if url in pages and url != view]

    assert week() == ([True] * 6 + [False] * 4, [f"sample-person{n}" for n in "abcdef"])
    # The next week reads the four that are left; the six read before come from their cards alone
    # and keep what their profiles gave. The week after reads none.
    assert week() == ([True] * 10, [f"sample-person{n}" for n in "ghij"])
    assert week() == ([True] * 10, [])
    # A host that stops answering is asked six times, not once for every card.
    stored.write_text("[]", encoding="utf-8")
    down.update(url for url in pages if url != view)
    assert week() == ([False] * 10, [f"sample-person{n}" for n in "abcdef"])


@pytest.mark.parametrize("short", ["ARCH", "COSC", "LAUP", "PVFA"])
def test_the_page_after_a_carded_views_last_one_is_the_whole_directory_and_is_not_read(monkeypatch, short, carded_dept):
    view, fetch, _asked = _carded_site(short)
    site = view.split("/directory/")[0]
    whole = _card_page(view, 1, 1, [("Morgan Desk", "Professor, Another Department")]) + "".join(
        f'<a class="pagination__page" href="{site}/directory/page/{n}/">{n}</a>' for n in (2, 3, 30))

    def fetch_past_the_end(url, **kwargs):
        if "/directory/page/" in url and "/page/2/" not in url:
            page = BeautifulSoup(whole, "html.parser")
            page._ofe_final_url = f"{site}/directory/"
            return page
        return fetch(url, **kwargs)

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch_past_the_end)
    ledger: dict = {}
    rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [carded_dept]}, deep=True, unit_ledger=ledger)
    assert "Morgan Desk" not in [r["pi_name"] for r in rows]
    assert {"Avery Sample", "Blake Example"} <= {r["pi_name"] for r in rows}
    assert ledger[short.lower()]["coverage"]["partial_render_rows"] == 0


@pytest.mark.parametrize(("short", "stored"), [
    ("MAYS", "2d048f03 36ca78db 46ec983e 5427bf14 6f9881bc 782b752f bc872e0a cb51f5ea fbbfe466"),
    ("ARCH", "df68356a"),
    ("COSC", "05ddcc7b d4829b6c"),
    ("PVFA", "1b2f9e34 4520b9d0"),
])
def test_carded_people_keep_the_ids_stored_under_their_older_spelling(short, stored):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == short)
    rows = [faculty_graph._normalize(SCHOOL, dept, {"name": page_name, "url": "https://x.example.edu/p"})
            for page_name in dept["id_names"]]
    assert sorted(r["id"] for r in rows) == [f"faculty-tamu-{short.lower()}-{tail}" for tail in stored.split()]
    assert [r["pi_name"] for r in rows] == list(dept["id_names"])


@pytest.mark.parametrize("short", ["LAUP", "MAYS", "PVFA"])
def test_a_carded_unit_retires_nobody_on_a_read_that_could_not_judge_a_stored_person(monkeypatch, short, carded_dept):
    from datetime import date

    from src.normalizers import deactivate_stale_faculty as stale

    view, fetch, _asked = _carded_site(short)
    office, emeritus, staff = (f"faculty-tamu-{faculty_graph._id_tail(short, name)}"
                               for name in ("Gray Officer", "Casey Retired", "Jules Bench"))
    left = f"faculty-tamu-{short.lower()}-00000000"
    names = {office: "Gray Officer", emeritus: "Casey Retired", staff: "Jules Bench", left: "Lane Departed"}

    def stored(rid):
        # A row last read on the directory as it was: nothing on the page ties it to a card.
        return {"id": rid, "source": SCHOOL["source"], "source_type": "faculty_research", "school": "tamu",
                "department": carded_dept["name"], "pi_name": names[rid],
                "url": f"https://old.example.edu/people/{names[rid].lower().replace(' ', '-')}/",
                "metadata": {"is_active": True, "last_seen_at": "2026-07-21"}}

    def retired(known, down=()):
        if short == "MAYS":
            tails = frozenset(rid.removeprefix("faculty-tamu-") for rid in known)
            monkeypatch.setattr(faculty_graph, "_stored_id_tails", lambda school: tails)
        unread = {_profile_link(view, name) for name in down}
        monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **kw: None if url in unread else fetch(url, **kw))
        ledger: dict = {}
        with faculty_graph.run_start_ids(frozenset(known)):
            rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [carded_dept]}, deep=True, unit_ledger=ledger)
        read = {r["id"] for r in rows}
        # Mays asks for an office holder's profile only when the corpus holds the person.
        assert (office in read) is ("Gray Officer" not in down and (short != "MAYS" or office in known))
        corpus = [*(stored(rid) for rid in known if rid not in read), *rows]
        stale.finalize_unit_ledger(ledger, corpus, SCHOOL["source"])
        result = stale.deactivate_stale_faculty(corpus, {SCHOOL["source"]: ledger}, today=date(2026, 12, 22),
                                                dry_run=True)
        return {proposal["entity_id"] for proposal in result["proposals"]}

    assert retired({office, left}) == {left}
    # The card prints no rank, and the profile that states it did not load.
    assert retired({office, left}, down=["Gray Officer"]) == set()
    # A card the corpus holds no row for is staff as far as the read can tell.
    assert retired({left}, down=["Gray Officer"]) == {left}
    # A card that says emeritus was judged on its own title.
    assert retired({emeritus, left}, down=["Casey Retired"]) == {emeritus, left}
    # So was a card whose profile loaded and names no rank.
    assert retired({staff, left}) == {staff, left}
