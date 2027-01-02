"""Vanderbilt, Texas and Wisconsin departments whose people pages opened and
named nobody: each list is filled by a script from a feed, which is read now."""
import hashlib
import json
from urllib.parse import parse_qsl, urlencode, urlsplit

import pytest
import requests

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools import utexas_faculty, vanderbilt_faculty, wisc_faculty


class _Answer:
    def __init__(self, url, body):
        self.url, self.body, self.status_code, self.headers = url, body, 200 if body is not None else 404, {}

    def raise_for_status(self):
        if self.body is None:
            raise requests.exceptions.HTTPError("404", response=self)

    def json(self):
        return json.loads(json.dumps(self.body))


def _id(school, short, name):
    return f"faculty-{school}-{short.lower()}-{hashlib.md5(f'{short}-{name}'.encode()).hexdigest()[:8]}"


def _run(monkeypatch, tmp_path, module, shorts, feeds, stored=()):
    """The units' real settings over ``feeds``: (host, {query key: value}) -> body."""
    corpus = tmp_path / "opportunities.json"
    corpus.write_text(json.dumps([{"id": i, "metadata": {}} for i in stored]))
    monkeypatch.setattr(ucb_common, "PROCESSED_FILE", corpus)
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda *_a, **_k: None)
    monkeypatch.setattr(faculty_graph, "_render_soup", lambda *_a, **_k: None)
    monkeypatch.setattr(faculty_graph, "robots_disallowed", lambda _url: False)
    monkeypatch.setattr(module, "SCHOOL", {**module.SCHOOL, "departments": [
        d for d in module.SCHOOL["departments"] if d["short"] in shorts]})
    asked = []

    def get(url, *_a, params=None, **_k):
        if params:
            url += ("&" if "?" in url else "?") + urlencode(params)
        asked.append(url)
        query = dict(parse_qsl(urlsplit(url).query))
        for host, wanted, body in feeds:
            if urlsplit(url).hostname == host and wanted.items() <= query.items():
                return _Answer(url, body)
        return _Answer(url, None)

    monkeypatch.setattr(requests, "get", get)
    return module.fetch_and_normalize(), asked


def _listed(rows):
    return {(r["id"], r["pi_name"], r["metadata"]["faculty_title"], r["contact_email"], r["url"]) for r in rows}


# ---- Vanderbilt: the people-directory block's feed, one group a list ----

_AS = "as.vanderbilt.edu"


def _person(name, *titles, address=True):
    slug = name.lower().replace(" ", "-")
    return {"id": 1, "status": "active", "slug": slug, "full_name": name, "credentials": "",
            "email": f"{slug}@example.edu" if address else "", "other_titles": "",
            "titles": "".join(f"\n{t}<br />" for t in titles)}


def _group(department, group, *people):
    return (_AS, {"department": str(department), "group": str(group)}, {"data": list(people)})


def test_the_two_merged_vanderbilt_units_split_one_list_and_keep_their_ids(monkeypatch, tmp_path):
    home = "Classical and Religious Studies"
    today = dict(vanderbilt_faculty._CLASSICAL_RELIGIOUS_NAMES, **{"Avery Sample": "Avery J. Sample"})
    monkeypatch.setattr(vanderbilt_faculty, "SCHOOL", {**vanderbilt_faculty.SCHOOL, "departments": [
        {**d, "id_names": today} if d["short"] in ("RLST", "CMS") else d
        for d in vanderbilt_faculty.SCHOOL["departments"]]})
    held = [_id("vanderbilt", "CMS", "Avery J. Sample"), _id("vanderbilt", "RLST", "Blake Example"),
            _id("vanderbilt", "CMS", "Casey Secondary")]
    rows, _ = _run(monkeypatch, tmp_path, vanderbilt_faculty, {"RLST", "CMS"}, [
        _group(456, 317,
               _person("Avery Sample", f"Associate Professor of {home}, {home}"),
               _person("Blake Example", f"Professor of {home}, {home}", "Professor of Asian Studies, Asian Studies"),
               _person("Drew Newcomer", f"Lecturer of {home}, {home}"),
               # Their home is the department the first line names.
               _person("Emery Elsewhere", "Professor of History of Art &amp; Architecture, History of Art",
                       f"Professor of {home}, {home}"),
               _person("Frankie Retired", f"Professor of {home}, Emeritus, {home}")),
        _group(456, 318,
               _person("Casey Secondary", f"Professor of {home}, {home}"),
               _person("Gale Philosopher", "Professor of Philosophy, Philosophy", f"Professor of {home}, {home}")),
    ], held)

    bio = "https://as.vanderbilt.edu/classical-religious/bio/"
    assert _listed(rows) == {
        (held[0], "Avery Sample", f"Associate Professor of {home}, {home}", "avery-sample@example.edu",
         f"{bio}avery-sample/"),
        (held[1], "Blake Example", f"Professor of {home}, {home}; Professor of Asian Studies, Asian Studies",
         "blake-example@example.edu", f"{bio}blake-example/"),
        (_id("vanderbilt", "RLST", "Drew Newcomer"), "Drew Newcomer", f"Lecturer of {home}, {home}",
         "drew-newcomer@example.edu", f"{bio}drew-newcomer/"),
        (held[2], "Casey Secondary", f"Professor of {home}, {home}", "casey-secondary@example.edu",
         f"{bio}casey-secondary"),
    }
    assert {r["department"] for r in rows} == {f"Department of {home}"}


def test_the_european_german_and_russian_list_leaves_out_a_visitor_and_a_historian(monkeypatch, tmp_path):
    home = "European, German, and Russian Studies"
    rows, _ = _run(monkeypatch, tmp_path, vanderbilt_faculty, {"GRES"}, [_group(
        455, 315,
        _person("Avery Sample", f"Senior Lecturer of {home}, {home}", address=False),
        _person("Blake Example", f"Centennial Chair of German Studies, {home}", f"Professor of {home}, {home}"),
        _person("Casey Visitor", f"DAAD Visiting Assistant Professor of European Studies, {home}"),
        _person("Drew Historian", "Chair in History, History", f"Professor of {home}, {home}"))])

    assert {(r["pi_name"], r["contact_email"], r["metadata"]["faculty_title"]) for r in rows} == {
        ("Avery Sample", None, f"Senior Lecturer of {home}, {home}"),
        ("Blake Example", "blake-example@example.edu",
         f"Centennial Chair of German Studies, {home}; Professor of {home}, {home}"),
    }
    assert {r["id"] for r in rows} == {_id("vanderbilt", "GRES", n) for n in ("Avery Sample", "Blake Example")}


def test_physics_reads_its_faculty_and_its_instructional_faculty(monkeypatch, tmp_path):
    home = "Physics and Astronomy"
    rows, asked = _run(monkeypatch, tmp_path, vanderbilt_faculty, {"PHYS"}, [
        _group(410, 328, _person("Avery Sample", f"Assistant Professor of Physics &amp; Astronomy, {home}")),
        _group(410, 338,
               _person("Blake Example", f"Senior Lecturer in Physics &amp; Astronomy, {home}",
                       f"Physics Labs Director, {home}"),
               _person("Casey Staff", f"Instructional Lab Manager, {home}")),
    ])

    assert {(r["pi_name"], r["metadata"]["faculty_title"]) for r in rows} == {
        ("Avery Sample", f"Assistant Professor of Physics & Astronomy, {home}"),
        ("Blake Example", f"Senior Lecturer in Physics & Astronomy, {home}"),
    }
    assert sorted(dict(parse_qsl(urlsplit(u).query))["group"] for u in asked) == ["328", "338"]


def test_spanish_leaves_the_people_french_and_italian_holds_when_that_unit_is_not_read(monkeypatch, tmp_path):
    home = "Romance Languages, Cultures, and Diasporas"
    held = [_id("vanderbilt", "SPAN", "Avery Sample"), _id("vanderbilt", "FRIT", "Blake Example")]
    rows, _ = _run(monkeypatch, tmp_path, vanderbilt_faculty, {"FRIT", "SPAN"}, [_group(
        457, 320, *[_person(n, f"Professor of {home}, {home}") for n in
                    ("Avery Sample", "Blake Example", "Casey Newcomer")])], held)

    assert {r["id"] for r in rows} == {held[0], _id("vanderbilt", "SPAN", "Casey Newcomer")}


@pytest.mark.parametrize("shorts", [("RLST", "CMS"), ("SPAN", "FRIT")])
def test_a_vanderbilt_feed_that_fails_is_a_failed_read(monkeypatch, tmp_path, shorts):
    _run(monkeypatch, tmp_path, vanderbilt_faculty, set(shorts), [])
    ledger: dict = {}
    assert vanderbilt_faculty.fetch_and_normalize(unit_ledger=ledger) == []
    assert ledger[shorts[0].lower()]["fetch_status"] == "failed"
    assert not ledger[shorts[0].lower()]["retirement_authorized"]


# ---- Texas: three units of one department, its own faculty only ----

def _cola_person(eid, first, last, title, interests=""):
    return {"type": "persons", "id": "1", "attributes": {
        "eid": eid, "first": first, "last": last, "display_title": title, "interests": interests,
        "email": f"{eid}@example.edu", "role": "faculty"}}


def test_the_three_texas_units_split_the_departments_own_faculty(monkeypatch, tmp_path):
    held = [_id("utexas", "FRIT", "Avery Sample"), _id("utexas", "GERMANIC", "Blake Example"),
            _id("utexas", "SLAVIC", "Casey Fixture")]
    own = [_cola_person("as1", "Avery", "Sample", "Professor, French Linguistics", "Phonology, Syntax"),
           _cola_person("be2", "Blake", "Example", "Associate Professor"),
           _cola_person("cf3", "Casey", "Fixture", "Assistant Professor"),
           # A professor of the department can be another program's affiliate.
           _cola_person("dn4", "Drew", "Newcomer", "Professor, Program in Comparative Literature Affiliate"),
           _cola_person("el5", "Emery", "Lecturer", "Lecturer"),
           _cola_person("fi6", "Frankie", "Instructor", "Assistant Professor of Instruction, French Studies"),
           _cola_person("gp7", "Gale", "Postdoc", "Postdoctoral Fellow")]
    rest = [_cola_person("ha8", "Harper", "Affiliate", "Professor"),
            _cola_person("ie9", "Indigo", "Emerita", "Professor Emerita")]
    api = "webeditor.la.utexas.edu"
    rows, asked = _run(monkeypatch, tmp_path, utexas_faculty, {"FRIT", "GERMANIC", "SLAVIC"}, [
        (api, {"filter[division]": "eue", "filter[categoryitem_id]": "2551"}, {"data": own}),
        (api, {"filter[division]": "eue"}, {"data": own + rest}),
        # The three old divisions answer with an empty list.
        (api, {}, {"data": []}),
    ], held)

    base = "https://liberalarts.utexas.edu/eue/faculty/"
    assert _listed(rows) == {
        (held[0], "Avery Sample", "Professor, French Linguistics", "as1@example.edu", base + "as1"),
        (held[1], "Blake Example", "Associate Professor", "be2@example.edu", base + "be2"),
        (held[2], "Casey Fixture", "Assistant Professor", "cf3@example.edu", base + "cf3"),
        (_id("utexas", "FRIT", "Drew Newcomer"), "Drew Newcomer",
         "Professor, Program in Comparative Literature Affiliate", "dn4@example.edu", base + "dn4"),
    }
    assert next(r for r in rows if r["id"] == held[0])["keywords"] == ["Phonology", "Syntax"]
    # The feed does not say which of the three a person is of.
    assert {r["department"] for r in rows} == {"Department of European and Eurasian Studies"}
    assert {"French", "German", "Russian"} <= set.intersection(*(
        set(r["metadata"][faculty_graph.FACULTY_MAJOR_LABELS_MARKER]) for r in rows))
    # The API answers a request that carries ``page`` with a server error.
    assert not any("page" in dict(parse_qsl(urlsplit(u).query)) for u in asked)


def test_a_texas_feed_that_fails_is_a_failed_read(monkeypatch, tmp_path):
    _run(monkeypatch, tmp_path, utexas_faculty, {"FRIT", "GERMANIC", "SLAVIC"}, [])
    ledger: dict = {}
    assert utexas_faculty.fetch_and_normalize(unit_ledger=ledger) == []
    assert {unit: ledger[unit]["fetch_status"] for unit in ("frit", "germanic", "slavic")} == {
        "frit": "failed", "germanic": "failed", "slavic": "failed"}


# ---- Wisconsin: the CALS directory block's own posts ----

def _post(slug, name, rank, *types, expertise=""):
    return {"title": {"rendered": name}, "link": f"https://dept.example.edu/directory/{slug}/",
            "people-type": list(types), "class_list": ["cals-person"],
            "meta": {"person_position": rank, "person_email": f"{slug}@example.edu",
                     "person_credentials": expertise}}


def test_forest_and_wildlife_reads_rank_address_and_expertise_from_the_posts(monkeypatch, tmp_path):
    rows, asked = _run(monkeypatch, tmp_path, wisc_faculty, {"FWE"}, [
        ("forestandwildlifeecology.wisc.edu", {"people-type": "156,162"}, [
            _post("asample", "Avery Sample", "Professor &amp; Wood Products Specialist", 156,
                  expertise="Forest soils, Remote sensing"),
            _post("bexample", "Blake Example", "Associate Teaching Professor", 162),
            _post("cstaff", "Casey Staff", "Administrative Specialist", 162),
            _post("dretired", "Drew Retired", "Emeritus Professor", 156),
            _post("eother", "Emery Other", "Professor", 167)])])

    assert _listed(rows) == {
        (_id("wisc", "FWE", "Avery Sample"), "Avery Sample", "Professor & Wood Products Specialist",
         "asample@example.edu", "https://dept.example.edu/directory/asample/"),
        (_id("wisc", "FWE", "Blake Example"), "Blake Example", "Associate Teaching Professor",
         "bexample@example.edu", "https://dept.example.edu/directory/bexample/"),
    }
    assert next(r for r in rows if r["pi_name"] == "Avery Sample")["keywords"] == ["Forest soils", "Remote sensing"]
    assert asked == ["https://forestandwildlifeecology.wisc.edu/wp-json/wp/v2/cals-person"
                     "?per_page=100&page=1&people-type=156,162"]


def test_plant_and_agroecosystem_sciences_reads_its_faculty_block_only(monkeypatch, tmp_path):
    rows, _ = _run(monkeypatch, tmp_path, wisc_faculty, {"PAS"}, [
        ("pasdept.wisc.edu", {"people-type": "217"}, [
            _post("asample", "Avery Sample", "Professor (USDA)", 217),
            _post("bexample", "Blake Example", "Associate Professor", 217),
            # The page's second block, under its own heading.
            _post("cretired", "Casey Retired", "Professor Emeritus", 216)])])

    assert {(r["id"], r["contact_email"]) for r in rows} == {
        (_id("wisc", "PAS", "Avery Sample"), "asample@example.edu"),
        (_id("wisc", "PAS", "Blake Example"), "bexample@example.edu"),
    }


@pytest.mark.parametrize("module,shorts", [
    (vanderbilt_faculty, {"RLST", "CMS", "SPAN", "PHYS", "GRES"}), (utexas_faculty, {"FRIT", "GERMANIC", "SLAVIC"}),
    (wisc_faculty, {"FWE", "PAS"})])
def test_the_settings_are_valid(module, shorts):
    school = module.SCHOOL
    assert [e for e in faculty_graph.validate(school) if e.split(":")[0] in shorts or "walk" in e] == []
