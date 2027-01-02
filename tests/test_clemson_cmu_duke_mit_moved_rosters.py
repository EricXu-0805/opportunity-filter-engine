"""Department lists that moved or changed markup: Clemson, Carnegie Mellon, Duke and MIT (read 2027-01-02)."""

from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools import clemson_faculty, cmu_faculty, duke_faculty, mit_faculty


@pytest.fixture
def read(monkeypatch):
    """Run a school's named units on the given pages; any other address answers nothing."""

    def run(module, shorts, pages, feeds=None, held=(), profiles=False):
        school = module.SCHOOL
        prefix = f"faculty-{school['id_prefix']}-"
        monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", profiles)
        monkeypatch.setattr(faculty_graph.time, "sleep", lambda *_a: None)
        monkeypatch.setattr(faculty_graph, "_stored_corpus", lambda: [
            {"id": prefix + faculty_graph._id_tail(short, name)} for short, name in held])

        def page(url, **_kwargs):
            return BeautifulSoup(pages[url], "html.parser") if url in pages else None

        def feed(_method, url, **_kwargs):
            return SimpleNamespace(json=lambda: feeds[url], raise_for_status=lambda: None)

        monkeypatch.setattr(ucb_common, "fetch_soup", page)
        monkeypatch.setattr(faculty_graph, "_render_soup", lambda url, **_kwargs: page(url))
        monkeypatch.setattr(faculty_graph, "_ask", feed)
        departments = [d for d in school["departments"] if d["short"] in shorts]
        rows = faculty_graph.fetch_and_normalize({**school, "departments": departments}, deep=True, unit_ledger={})
        return {row["pi_name"]: row for row in rows}

    return run


def _id(module, short, name):
    return f"faculty-{module.SCHOOL['id_prefix']}-{faculty_graph._id_tail(short, name)}"


def _rank(row):
    return row["metadata"]["faculty_title"]


# ---- Clemson ---------------------------------------------------------------
_CLEMSON = "https://www.clemson.edu/business/about/profiles/"


def _clemson_card(name, rank, rest=""):
    slug = name.split()[-1].lower()
    return (f'<div class="large-2 columns"><img id="optionalstuff" alt=""/></div>'
            f'<div class="large-4 small-12 columns"><p class="cu-oversize"><a href="{_CLEMSON}{slug}" title="">{name}</a></p>'
            f'<p><strong>{rank}</strong>{rest}<br/>Ph.D. Example University<br/>Fields: Labor economics, Game theory<br/>'
            f'100 Example Hall<br/><a href="mailto:{slug}@example.edu" title="">{slug}@example.edu</a></p></div>')


@pytest.mark.parametrize("short", ["ECON", "FIN"])
def test_clemson_names_in_an_oversize_paragraph(read, short):
    page = ('<div class="cu-wc"><h2>Faculty</h2><div class="grid-x">'
            + _clemson_card("Avery Sample", "Associate Professor")
            + _clemson_card("Blake Example", "Adjunct Faculty")
            + '<div class="large-4 small-12 columns"><p class="cu-oversize">Open position</p><p><strong>Professor</strong></p></div>'
            + '</div></div><div class="cu-wc"><h2>Staff</h2><div class="grid-x">'
            + _clemson_card("Casey Person", "Administrative Coordinator") + "</div></div>")
    dept = next(d for d in clemson_faculty.SCHOOL["departments"] if d["short"] == short)
    rows = read(clemson_faculty, [short], {dept["directory_url"]: page})
    assert list(rows) == ["Avery Sample"]
    row = rows["Avery Sample"]
    assert (row["id"], row["url"], row["contact_email"], _rank(row)) == (
        _id(clemson_faculty, short, "Avery Sample"), f"{_CLEMSON}sample", "sample@example.edu", "Associate Professor")
    assert [k.lower() for k in row["keywords"]] == ["labor economics", "game theory"]


def test_clemson_economics_rank_is_the_first_bold_line(read):
    dept = next(d for d in clemson_faculty.SCHOOL["departments"] if d["short"] == "ECON")
    page = '<div class="grid-x">' + _clemson_card(
        "Avery Sample", "Professor of Practice<br/>Director", ', <a href="/centers/x.html">Example Center</a>') + "</div>"
    rows = read(clemson_faculty, ["ECON"], {dept["directory_url"]: page})
    assert _rank(rows["Avery Sample"]) == "Professor of Practice"


# ---- Carnegie Mellon, Language Technologies Institute ----------------------
_LTI = "Language Technologies Institute"
_SCS_FEED = "https://www.cs.cmu.edu/directory/api/v1/all.json"


def _scs(key, name, title, *departments, aff="Faculty"):
    first, *_, last = name.split()
    return {"id": key, "n": name, "gn": first, "sn": last, "aff": aff, "em": f"{key}@example.edu",
            "titl": [title], "dept": list(departments), "off": "GHC 1"}


def test_lti_is_read_from_the_school_directory_feed(read, monkeypatch):
    dept = next(d for d in cmu_faculty.SCHOOL["departments"] if d["short"] == "LTI")
    monkeypatch.setitem(dept, "id_names", {**dept.get("id_names", {}), "Blake Quinn Example": "Blake Example"})
    feed = {"info": {"version": "1.01"}, "data": [
        _scs("as1", "Avery Sample", "Associate Research Professor", _LTI),
        _scs("be2", "Blake Quinn Example", "Professor", "Machine Learning Department", _LTI),
        # Home department is a unit of its own here.
        _scs("cp3", "Casey Person", "Assistant Professor", "Human-Computer Interaction Institute", _LTI),
        _scs("dt4", "Dana Testcase", "Professor", "Computer Science Department", _LTI),
        _scs("ef5", "Emery Fiction", "Research Faculty Emeritus - Contingent", _LTI),
        _scs("fi6", "Finley Invented", "Special Faculty - Contingent", _LTI),
        _scs("gm7", "Gray Madeup", "Visiting Research Professional", _LTI),
        # The one record the unit leaves out by its id, however the name is spelled.
        _scs("ah1z", "Harper N. Nobody", "Research Professor", _LTI),
        _scs("hn8", "Harper Nobody", "Senior Research Programmer", _LTI, aff="Staff"),
        _scs("in9", "Indigo Nowhere", "Professor", "Robotics Institute"),
        {"id": "", "n": "", "sn": "", "gn": "", "office": "", "email": ""},
    ]}
    rows = read(cmu_faculty, ["LTI"], {}, {_SCS_FEED: feed})
    assert sorted(rows) == ["Avery Sample", "Blake Quinn Example"]
    row = rows["Avery Sample"]
    assert (row["contact_email"], row["url"], _rank(row)) == (
        "as1@example.edu", "https://www.cs.cmu.edu/directory/as1", "Associate Research Professor")
    assert rows["Blake Quinn Example"]["id"] == _id(cmu_faculty, "LTI", "Blake Example")


# ---- Duke, Biochemistry & Cell Biology --------------------------------------
_BCB = "https://bcb.duke.edu"


def _duke_card(name, position):
    slug = name.lower().replace(" ", "-")
    return (f'<div class="views-row"><div class="views-field views-field-duke-scholars-profile-thumbnail__thumbnail">'
            f'<span class="field-content"><a href="/profile/{slug}"><img alt="{name}"/></a></span></div>'
            f'<div class="views-field views-field-duke-scholars-profile-name__last-name">'
            f'<h3 class="views-field-title"><a href="/profile/{slug}" hreflang="und">{name}</a></h3></div>'
            f'<div class="views-field views-field-field-scholars-primary-position '
            f'views-field-duke-scholars-profile-positions-target-id"><div class="field-content">{position}</div></div></div>')


def _duke_profile(first, last, *titles):
    lines = "".join(f'<li class="title preferred-title">{t}</li>' for t in titles)
    return (f'<main><article class="scholars-profile-full"><div class="scholars-profile-content">'
            f'<h1 class="duke-scholars-profile-name"><div>{first}</div> <div>{last}</div></h1>'
            f'<ul class="list-unstyled">{lines}</ul><div class="duke-scholars-profile-email">'
            f'<a href="mailto:{last.lower()}@example.edu">{last.lower()}@example.edu</a></div></div></article></main>')


def test_duke_merged_department_keeps_each_persons_unit(read):
    primary = "<main><h1 class='title'>Primary &amp; Joint Faculty</h1>" + "".join([
        _duke_card("Avery Sample", "Associate Professor of Biochemistry"),
        _duke_card("Blake Rivers", "Chair"),
        _duke_card("Casey Person", "Professor of Cell Biology and Biomedical Engineering"),
        _duke_card("Dana Testcase", "Professor of Computer Science"),
        _duke_card("Emery Fiction", "Professor Emeritus of Biochemistry"),
        _duke_card("Finley Invented", "Dean of The Graduate School"),
    ]) + "</main>"
    secondary = "<main><h1 class='title'>Secondary Faculty</h1>" + "".join([
        _duke_card("Gray Madeup", "Professor in Surgery"),
        _duke_card("Harper Nobody", "Associate Professor of Neurobiology"),
        _duke_card("Indigo Nowhere", "Associate Professor in the Department of Biomedical Engineering"),
    ]) + "<nav><a href='?page=1'>Next page</a></nav></main>"
    second_page = "<main><h1 class='title'>Secondary Faculty</h1>" + "".join([
        _duke_card("Jules Imaginary", "Assistant Professor of Neurosurgery"),
        _duke_card("Kit Pretend", "Adjunct Professor in Medicine"),
    ]) + "<nav><a href='?page=2'>Next page</a></nav></main>"
    # Two pages on the day it was read; whoever joins opens a third.
    third_page = "<main><h1 class='title'>Secondary Faculty</h1>" + _duke_card("Logan Fictive", "Professor in Medicine") + "</main>"
    rows = read(duke_faculty, ["BIOCHEM", "CELLBIO"], {
        f"{_BCB}/about-us/primary-joint-faculty": primary,
        f"{_BCB}/about-us/people-department/secondary-faculty": secondary,
        f"{_BCB}/about-us/people-department/secondary-faculty?page=1": second_page,
        f"{_BCB}/about-us/people-department/secondary-faculty?page=2": third_page,
        f"{_BCB}/profile/blake-rivers": _duke_profile(
            "Blake", "Rivers", "Chair", "Sample Distinguished Professor of Molecular Biology"),
    }, held=[("BIOCHEM", "Avery Sample"), ("CELLBIO", "Blake Rivers"), ("BIOCHEM", "Gray Madeup")])
    assert {name: row["id"] for name, row in rows.items()} == {
        "Avery Sample": _id(duke_faculty, "BIOCHEM", "Avery Sample"),
        "Blake Rivers": _id(duke_faculty, "CELLBIO", "Blake Rivers"),
        # New to us: the first of the two units.
        "Casey Person": _id(duke_faculty, "BIOCHEM", "Casey Person"),
        "Gray Madeup": _id(duke_faculty, "BIOCHEM", "Gray Madeup"),
        "Jules Imaginary": _id(duke_faculty, "BIOCHEM", "Jules Imaginary"),
        "Logan Fictive": _id(duke_faculty, "BIOCHEM", "Logan Fictive"),
    }
    # The chair's professorship and address come from the profile page.
    chair = rows["Blake Rivers"]
    assert (_rank(chair), chair["contact_email"]) == (
        "Sample Distinguished Professor of Molecular Biology", "rivers@example.edu")
    assert _rank(rows["Avery Sample"]) == "Associate Professor of Biochemistry"
    assert rows["Avery Sample"]["url"] == f"{_BCB}/profile/avery-sample"


# ---- MIT, Music and Theater Arts --------------------------------------------
def _mit_card(site, name, *role):
    slug = name.lower().replace(" ", "-")
    return (f'<article class="tease tease-people col-lg-4" id="tease-1"><div class="position-relative mb-sm">'
            f'<div class="tease__image-link"><img class="tease__image" alt=""/></div><div class="tease__tags" aria-hidden="true">'
            f'<span class="tease__tag"></span></div></div><h3 class="tease__title h3">'
            f'<a href="https://{site}.mit.edu/people/{slug}/">{name}</a></h3>'
            f'<p class="tease__role">{"<br/>".join(role)}</p></article>')


def _mit_list(title, *groups):
    parts = [f'<main id="content"><h1 class="b-hero__title">{title}</h1>']
    for heading, cards in groups:
        parts.append(f'<h2 class="h2 fw-bold">{heading}</h2>' if heading else "")
        parts.append(f'<div class="row b-cards-index__grid">{"".join(cards)}</div>')
    return "".join(parts) + "</main>"


def test_mit_music_and_theater_reads_its_three_program_sites(read):
    music = _mit_list("Faculty", (None, [
        _mit_card("music", "Avery Sample", "Example Career Development Professor", "Assistant Professor of Music"),
        _mit_card("music", "Blake Example", "Institute Professor", "Professor of Music"),
        _mit_card("music", "Casey Person", "Lecturer in Music", "Director, Example Ensemble"),
        _mit_card("music", "Dana Testcase", "Professor of Music", "Professor of Electrical Engineering and Computer Science"),
        _mit_card("music", "Emery Fiction", "Affiliated Artist"),
    ]), ("Emeriti", [
        _mit_card("music", "Finley Invented", "Professor of Music"),
        _mit_card("music", "Gray Madeup", "Professor Emeritus of Music"),
    ]))
    tech = _mit_list("Faculty + Staff", (None, [
        _mit_card("musictech", "Avery Sample", "Example Career Development Professor", "Assistant Professor of Music"),
        _mit_card("musictech", "Harper Nobody", "Academic Programs Specialist"),
    ]))
    theater = _mit_list("People", ("Faculty", [
        _mit_card("theater", "Indigo Nowhere", "Professor of the Practice of Theater Arts"),
    ]), ("Staff", [_mit_card("theater", "Jules Imaginary", "Director of Production")]))
    rows = read(mit_faculty, ["MTA"], {
        "https://music.mit.edu/people/faculty/": music,
        "https://musictech.mit.edu/people/faculty-staff/": tech,
        "https://theater.mit.edu/people/": theater,
    })
    assert {name: (_rank(row), row["url"]) for name, row in rows.items()} == {
        "Avery Sample": ("Assistant Professor of Music", "https://music.mit.edu/people/avery-sample/"),
        "Blake Example": ("Institute Professor", "https://music.mit.edu/people/blake-example/"),
        "Indigo Nowhere": ("Professor of the Practice of Theater Arts", "https://theater.mit.edu/people/indigo-nowhere/"),
    }
    assert rows["Avery Sample"]["id"] == _id(mit_faculty, "MTA", "Avery Sample")


def test_mit_music_address_comes_from_the_persons_own_page(read, monkeypatch):
    site = "https://music.mit.edu/people"
    profile = ('<main><div class="hero"><h1>Avery Sample</h1><div class="hero__contact-value">'
               '<a href="mailto:{}">Email</a></div></div><footer><a href="mailto:office@example.edu">Office</a></footer></main>')
    card = _mit_list("Faculty", (None, [_mit_card("music", "Avery Sample", "Professor of Music")]))
    for address, stored in (("avery@example.edu", "avery@example.edu"), ("avery", None)):
        pages = {f"{site}/faculty/": card, f"{site}/avery-sample/": profile.format(address)}
        profiles = read(mit_faculty, ["MTA"], pages, profiles=True)
        assert profiles["Avery Sample"]["contact_email"] == stored
