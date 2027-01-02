"""UCLA department lists that moved or were rebuilt, read with the units' own settings (2027-01-02)."""

from copy import deepcopy

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools import ucla_faculty


def _unit(short):
    return deepcopy(next(d for d in ucla_faculty.SCHOOL["departments"] if d["short"] == short))


def _read(monkeypatch, dept, pages, feeds=None, profiles=False):
    """The rows one unit gives when only these pages and feeds exist."""
    def page(url, *_args, **_kwargs):
        if url not in pages:
            return None
        return ucb_common._mark_fetched_soup_observation(
            BeautifulSoup(pages[url], "html.parser"), requested_url=url, final_url=url)

    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", profiles)
    monkeypatch.setattr(ucb_common, "fetch_soup", page)
    monkeypatch.setattr(faculty_graph, "_wp_get_json", lambda url, **_kw: (feeds or {}).get(url))
    monkeypatch.setattr("time.sleep", lambda *_args: None)
    school = {**ucla_faculty.SCHOOL, "departments": [dept]}
    return {r["pi_name"]: r for r in faculty_graph.fetch_and_normalize(school, deep=True)}


_COMPLIT = "https://complit.ucla.edu/faculty/"
_COMPLIT_FACULTY = _COMPLIT + "?wpv_view_count=1017&wpv-faculty-category=ladder"


def _complit_card(name, title, slug="", email=""):
    photo = '<img class="wp-post-image" src="/p.jpg">'
    photo = f'<a href="https://complit.ucla.edu/person/{slug}/">{photo}</a>' if slug else photo
    mail = f'<p><a href="mailto:{email}">{email}</a></p>' if email else ""
    return ('<li class="faculty-list"><div class="faculty-item">'
            f'<div class="faculty-img-container">{photo}</div><div class="faculty-info">'
            f'<h3 class="faculty-name">{name}</h3><p class="faculty-position"><em>{title}</em></p>{mail}'
            '</div></div></li>')


def _complit_page(*cards):
    return ('<main><h2 class="ucla-ribbon__text">Faculty</h2><article><ul class="wpv-loop js-wpv-loop-faculty">'
            + "".join(cards) + "</ul></article></main>")


def test_comparative_literature_reads_its_own_faculty_filter(monkeypatch):
    core = [_complit_card("Avery Sample", "Associate Professor; Director of Graduate Studies",
                          "avery-sample", "avery@example.edu"),
            _complit_card("Blair Sample", "Professor"),
            _complit_card("Casey Retired", "Professor Emerita of French", "casey-retired")]
    rows = _read(monkeypatch, _unit("COMPLIT"), {
        _COMPLIT: _complit_page(*core, _complit_card("Devon Elsewhere", "Professor", "devon-elsewhere")),
        _COMPLIT_FACULTY: _complit_page(*core),
    })
    assert set(rows) == {"Avery Sample", "Blair Sample"}
    avery = rows["Avery Sample"]
    assert avery["url"].rstrip("/") == "https://complit.ucla.edu/person/avery-sample"
    assert avery["contact_email"] == "avery@example.edu"
    assert avery["metadata"]["faculty_title"] == "Associate Professor"


def test_comparative_literature_topics_come_from_the_new_profile_page(monkeypatch):
    profile = ('<html><head><title>Avery Sample</title></head><body><main><article><div class="info-box">'
               '<h1 class="person-name">Avery Sample</h1><p class="person-position"><em>Professor</em></p>'
               '<p class="office"><strong>Office:</strong> 1 Example Hall</p>'
               '<p class="research-interests"><strong>Research Interests: </strong>'
               'Translation studies, Caribbean literature</p></div>'
               '<h3>Education</h3><p class="education">Example University</p></article></main></body></html>')
    rows = _read(monkeypatch, _unit("COMPLIT"), {
        _COMPLIT_FACULTY: _complit_page(_complit_card("Avery Sample", "Professor", "avery-sample")),
        "https://complit.ucla.edu/person/avery-sample/": profile,
    }, profiles=True)
    assert {k.lower() for k in rows["Avery Sample"]["keywords"]} == {"translation studies", "caribbean literature"}


_GENDER = "https://gender.ucla.edu/core-faculty/"


def _gender_card(name, title, slug="", folder="person"):
    label = f'<a href="https://gender.ucla.edu/{folder}/{slug}/">{name}</a>' if slug else name
    return ('<li><div class="profile-img"><img src="/p.jpg"></div><div class="info-box">'
            f'<h3 class="person-name">{label}</h3><p class="person-position">{title}</p></div></li>')


def _gender_page(*cards):
    return ('<main><h1 class="av-special-heading-tag">CORE FACULTY</h1><div class="avia_textblock">'
            '<ul class="wpv-loop js-wpv-loop">' + "".join(cards) + "</ul></div></main>"
            '<h3 class="widgettitle">Contact us</h3><ul><li><a href="/about/">About</a></li></ul>')


def test_gender_studies_reads_the_core_faculty_page(monkeypatch):
    rows = _read(monkeypatch, _unit("GENDER"), {
        _GENDER: _gender_page(_gender_card("Avery Sample", "Associate Professor and Chair", "avery-sample"),
                              _gender_card("Casey Retired", "Professor Emerita", "casey-retired"),
                              _gender_card("Blair Sample", "Professor"),
                              _gender_card("Reading Group", "Professor", "reading-group", folder="events")),
        # Where the old address lands today.
        "https://gender.ucla.edu/people/faculty/":
            '<main><h1 class="av-special-heading-tag">Faculty Resources</h1></main>',
    })
    assert set(rows) == {"Avery Sample"}
    assert rows["Avery Sample"]["metadata"]["faculty_title"] == "Associate Professor and Chair"


def test_gender_studies_topics_are_the_first_paragraph_of_the_profile_block(monkeypatch):
    profile = ('<html><head><title>Avery Sample</title></head><body><div class="person-info">'
               '<h1 class="person-name">Avery Sample</h1></div><h3>Research Interests</h3>'
               '<p class="research-interest"><p>Labor history, Disability studies</p>'
               '<h3>Publications</h3><p>A Book Nobody Wrote, Example Press</p></p></body></html>')
    rows = _read(monkeypatch, _unit("GENDER"), {
        _GENDER: _gender_page(_gender_card("Avery Sample", "Professor", "avery-sample")),
        "https://gender.ucla.edu/person/avery-sample/": profile,
    }, profiles=True)
    assert {k.lower() for k in rows["Avery Sample"]["keywords"]} == {"labor history", "disability studies"}


_MCDB = "https://www.mcdb.ucla.edu/wp-json/wp/v2/"


def _mcdb_post(name, groups, areas=()):
    return {"link": f"https://www.mcdb.ucla.edu/faculty-member/{name.lower().replace(' ', '-')}/",
            "title": {"rendered": name}, "group-with": list(groups), "model": [], "research-area": list(areas),
            "acf": []}


def test_mcdb_reads_the_renamed_feed_without_retired_or_unlisted_people(monkeypatch):
    rows = _read(monkeypatch, _unit("MCDB"), {}, {
        _MCDB + "model?per_page=100&page=1": [],
        _MCDB + "research-area?per_page=100&page=1": [{"id": 122, "name": "Plant Biology"}],
        _MCDB + "faculty-member?per_page=100&page=1": [
            _mcdb_post("Avery Professor", [33], [122]), _mcdb_post("Blair Lecturer", [114]),
            _mcdb_post("Casey Adjunct", [35]), _mcdb_post("Devon Research", [135]),
            _mcdb_post("Ellis Minor", [64]), _mcdb_post("Flynn Retired", [34]),
            _mcdb_post("Gray Recalled", [34, 135]), _mcdb_post("Harper Unlisted", [])],
    })
    assert set(rows) == {"Avery Professor", "Blair Lecturer", "Casey Adjunct", "Devon Research", "Ellis Minor"}
    assert [k.lower() for k in rows["Avery Professor"]["keywords"]] == ["plant biology"]


def test_mcdb_leaves_the_joint_professor_to_the_unit_that_holds_the_row():
    records = [{"slug": "karen-sears"}, {"slug": "avery-sample"}, {}]
    assert _unit("MCDB")["api"]["filter_records"](records) == records[1:]


@pytest.mark.parametrize("short", ["GENDER", "MCDB"])
def test_a_name_respelled_by_the_new_list_keeps_its_id(monkeypatch, short):
    pins = _unit(short)["id_names"]
    assert pins

    def ids(names, pinned):
        dept = _unit(short)
        if not pinned:
            dept.pop("id_names")
        rows = _read(monkeypatch, dept,
                     {_GENDER: _gender_page(*(_gender_card(n, "Professor", f"p{i}") for i, n in enumerate(names)))},
                     {_MCDB + "faculty-member?per_page=100&page=1": [_mcdb_post(n, [33]) for n in names]})
        return {r["id"] for r in rows.values()}

    assert ids(pins, pinned=True) == ids(pins.values(), pinned=False) != ids(pins, pinned=False)
