"""Departments whose directory moved to another page or template are read from where it is now."""

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools import (
    dartmouth_faculty,
    lsu_faculty,
    purdue_faculty,
    rpi_faculty,
    umn_faculty,
    unl_faculty,
    yale_faculty,
)


def _dept(module, short):
    return next(d for d in module.SCHOOL["departments"] if d["short"] == short)


def _read(monkeypatch, module, short, html, coverage=None):
    """The unit's specs from a site that answers only the address the unit asks first."""
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    monkeypatch.setattr("time.sleep", lambda *_args: None)
    dept = _dept(module, short)
    asked = []

    def saved(url, **_kwargs):
        asked.append(url)
        return BeautifulSoup(html, "html.parser") if url == dept["scrape"]["url"] else None

    monkeypatch.setattr(ucb_common, "fetch_soup", saved)
    monkeypatch.setattr(faculty_graph, "_ACTIVE_COVERAGE", faculty_graph._new_coverage())
    specs = faculty_graph._scrape_directory(dept)
    if coverage is not None:
        coverage.update(faculty_graph._ACTIVE_COVERAGE)
    assert asked[0] == dept["scrape"]["url"] and dept["directory_url"] in asked[0]
    return specs


def _grid_item(position, name, title, login=None):
    link = f'<a href="../profile/{login}.html">{name}</a>' if login else name
    return (f'<div class="people-item" data-groups="organic" data-position="{position}" data-type="{position}">'
            f'<img class="img-responsive" src="/photo.jpg"><p class="people-name">{link}</p>'
            f'<p class="people-title">{title}</p>'
            '<p class="people-research"><a href="../research/organic.html">Organic</a></p></div>')


def test_purdue_chemistry_is_read_from_the_people_grid(monkeypatch):
    page = '<main><div class="people-faculty-row">' + "".join([
        _grid_item("faculty", "Avery Sample", "Associate Professor", "asample"),
        _grid_item("joint", "Blake Example", "Professor of Sample Biology", "bexample"),
        _grid_item("practice", "Casey Placeholder", "Professor of Practice", "cplaceholder"),
        _grid_item("faculty", "Devon Specimen", "Professor"),
        _grid_item("practice", "Ellis Lecturer", "Senior Lecturer"),
        _grid_item("unassigned", "Finley Visitor", "Distinguished Visiting Professor"),
        _grid_item("affiliate", "Gray Affiliate", "Affiliated Professor", "gaffiliate"),
        _grid_item("faculty", "Harper Unranked", "None"),
    ]) + "</div></main>"
    coverage = {}
    specs = _read(monkeypatch, purdue_faculty, "CHEM", page, coverage)
    base = "https://www.chem.purdue.edu/people/profile/"
    assert [(s["name"], s["title"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Professor", base + "asample.html"),
        ("Blake Example", "Professor of Sample Biology", base + "bexample.html"),
        ("Casey Placeholder", "Professor of Practice", base + "cplaceholder.html"),
        # No profile link on the card: the engine falls back to the directory's address.
        ("Devon Specimen", "Professor", "https://www.chem.purdue.edu/people/faculty/"),
    ]
    # A card that names someone without a profile link is still a card the reader understood.
    assert (coverage["raw_roster_rows"], coverage["unparsed_rows"]) == (8, 0)


def test_rpi_civil_engineering_is_read_from_the_engineering_cards(monkeypatch):
    def card(name, slug, rank):
        return ('<div class="profile-card card"><div class="card-body"><div>'
                f'<div class="profile-card-name"><a href="https://faculty.rpi.edu/{slug}">{name}</a></div>'
                f'<div class="profile-card-title">{rank}</div></div></div></div>')

    page = ("<h2>Faculty</h2>" + card("Avery Sample", "avery-sample", "Associate Professor")
            + card("Blake Example", "blake-example", "Professor of Practice")
            + card("Casey Placeholder", "casey-placeholder", "")
            + "<h2>Affiliated Faculty</h2>" + card("Devon Specimen", "devon-specimen", "Professor")
            + "<h2>Emeritus Faculty</h2>" + card("Ellis Retired", "ellis-retired", "Professor Emeritus")
            + "<h2>Staff</h2>" + card("Finley Staff", "finley-staff", "Senior Business Administrator"))
    specs = _read(monkeypatch, rpi_faculty, "CEE", page)
    assert [(s["name"], s["title"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Professor", "https://faculty.rpi.edu/avery-sample"),
        ("Blake Example", "Professor of Practice", "https://faculty.rpi.edu/blake-example"),
    ]


def _teaser(name, login, rank):
    return (f'<div class="views-row"><article about="/about/directory/profile/{login}" '
            'class="user user--view-mode-teaser-grid"><div class="grid-item--body">'
            f'<h3 class="user--display-name"><a href="/about/directory/profile/{login}">{name}</a></h3>'
            f'<div class="field field--name-field-role-title">{rank}</div></div></article></div>')


@pytest.mark.parametrize(("short", "own", "other"), [
    ("Anth", "Faculty", "Affiliate Faculty"),
    ("AmStud", "Core Faculty", "Affiliate Faculty"),
])
def test_two_umn_grids_keep_the_cards_under_the_departments_own_heading(monkeypatch, short, own, other):
    page = ("<main><h1>Faculty</h1>"
            f"<h2>{own}</h2>" + _teaser("Avery Sample", "asample", "Associate Professor")
            + _teaser("Blake Example", "bexample", "Department Chair & Professor")
            + f"<h2>{other}</h2>" + _teaser("Casey Placeholder", "cplaceholder", "Professor")
            + "<h2>Emeriti</h2>" + _teaser("Devon Specimen", "dspecimen", "Professor")
            + "<h2>Fellows</h2>" + _teaser("Ellis Fellow", "efellow", "Assistant Professor") + "</main>")
    specs = _read(monkeypatch, umn_faculty, short, page)
    base = "https://cla.umn.edu/about/directory/profile/"
    assert [(s["name"], s["title"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Professor", base + "asample"),
        ("Blake Example", "Department Chair & Professor", base + "bexample"),
    ]


def _shielded(address, key=0x5A):
    return f"{key:02x}" + "".join(f"{ord(ch) ^ key:02x}" for ch in address)


def _hubbard(name, slug, rank):
    payload = _shielded(f"{slug}@example.edu")
    title = f'<div class="job-title">{rank}</div>' if rank is not None else ""
    return ('<div class="staff-member"><div class="inner">'
            f'<a href="https://hubbardschool.umn.edu/people/{slug}"><div class="staff-image"><img src="/p.jpg"></div></a>'
            f'<div class="text-area"><a href="https://hubbardschool.umn.edu/people/{slug}">'
            f'<h2 class="title">{name}</h2>{title}</a>'
            f'<div class="email"><a href="/cdn-cgi/l/email-protection#{payload}">'
            f'<span class="__cf_email__" data-cfemail="{payload}">[email&#160;protected]</span></a></div>'
            '</div></div></div>')


def test_umn_hubbard_school_is_read_from_its_own_site_by_the_faculty_tag(monkeypatch):
    page = "<main>" + "".join([
        _hubbard("Avery Sample", "avery-sample", "Associate Professor"),
        _hubbard("Blake Example, APR, Fellow PRSA", "blake-example", "Senior Lecturer"),
        _hubbard("Casey Placeholder", "casey-placeholder", None),
        _hubbard("Devon Specimen", "devon-specimen", "Senior Fellow"),
        _hubbard("Ellis Adjunct", "ellis-adjunct", "Adjunct Instructor"),
        _hubbard("Finley Retired", "finley-retired", "Professor Emeritus"),
    ]) + "</main>"
    dept = _dept(umn_faculty, "HSJMC")
    assert dept["scrape"]["url"].endswith("?field_field_directory_tag_target_id=126")
    specs = _read(monkeypatch, umn_faculty, "HSJMC", page)
    base = "https://hubbardschool.umn.edu/people/"
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Professor", "avery-sample@example.edu", base + "avery-sample"),
        ("Blake Example", "Senior Lecturer", "blake-example@example.edu", base + "blake-example"),
    ]


def _profile_card(name, slug, appointment, tag):
    return ('<div class="views-row"><div class="profile-card profile-card--default">'
            '<div class="profile-card__inner"><ul class="profile-card__list">'
            f'<li class="profile-card__list-item"><a class="profile-card__name" href="/people/{slug}">'
            f'<span>{name}</span></a></li>'
            f'<li class="profile-card__list-item profile-card__appointments"><p>{appointment}</p></li>'
            '<li class="profile-card__list-item profile-card__tags">'
            f'<a class="profile-card__tag" href="/people?tag=1">{tag}</a></li></ul></div></div></div>')


@pytest.mark.parametrize(("short", "address"), [
    ("EARS", "https://eaps.dartmouth.edu/people"),
    ("PHYS", "https://physics.dartmouth.edu/people/people"),
])
def test_two_dartmouth_departments_are_read_from_the_shared_profile_cards(monkeypatch, short, address):
    page = "<main>" + "".join([
        _profile_card("Avery Sample", "avery-sample", "Associate Professor of Sample Sciences", "Faculty"),
        _profile_card("Blake Example", "blake-example", "Professor of Engineering", "Affiliated Faculty"),
        _profile_card("Casey Placeholder", "casey-placeholder", "Professor Emeritus", "Emeriti"),
        _profile_card("Devon Specimen", "devon-specimen", "Department Administrator", "Staff"),
        _profile_card("Ellis Visitor", "ellis-visitor", "Visiting Professor", "Adjunct/Visiting Faculty"),
    ]) + "</main>"
    dept = _dept(dartmouth_faculty, short)
    assert dept["scrape"]["url"] == address
    specs = _read(monkeypatch, dartmouth_faculty, short, page)
    assert [(s["name"], s["title"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Professor of Sample Sciences",
         address.split("/people")[0] + "/people/avery-sample")]


def _lsu_lines(name, slug, rank):
    return (f'<a href="/eng/cee/people/{slug}.php">{name}</a><br/>{rank}<br/>3200 Sample Hall<br/>'
            f'<a href="mailto:{slug}@example.edu">{slug}@example.edu</a>')


def test_lsu_civil_engineering_is_read_by_grid_cell_whatever_the_cell_is_made_of(monkeypatch):
    page = ('<main><div class="row"><div class="col-12">'
            # The chair: a tinted box with its own heading, name and rank in separate paragraphs.
            '<div style="padding: 20px;"><img src="/c.jpg"/><h2>Department Chair</h2>'
            '<p><a href="/eng/cee/people/sample.php">Avery Sample, Ph.D., P.E. (TX), F. ASCE</a></p>'
            '<p>Professor<br/>3200 Sample Hall<br/><a href="mailto:sample@example.edu">sample@example.edu</a></p></div>'
            # The advisors: one half-width cell each, inside one tinted wrapper.
            '<div style="padding: 20px;"><div class="row"><div class="col-lg-6"><div style="padding: 20px;">'
            '<h2>Undergraduate Advisor</h2><p>' + _lsu_lines("Blake Example", "bexample", "Associate Professor")
            + '</p></div></div></div></div>'
            '<h2>Faculty</h2><div class="row">'
            # The usual cell: a photograph paragraph, then one paragraph of lines.
            '<div class="col-lg-3"><p><img src="/a.jpg"/></p><p>'
            + _lsu_lines("Casey Placeholder, Ph.D.", "placeholder", "Assistant Professor") + '</p></div>'
            # A cell written as spans, whose photograph links the profile too.
            '<div class="col-lg-3"><p><a href="/eng/cee/people/specimen.php"><img src="/b.jpg"/></a></p>'
            '<span><a href="/eng/cee/people/specimen.php">Devon Specimen</a></span><br/><span>Instructor</span><br/>'
            '<span><a href="mailto:specimen@example.edu">specimen@example.edu</a></span></div>'
            # Someone with no profile page: the reader cannot name them, and says so.
            '<div class="col-lg-3"><p><span>Ellis Linkless<br/></span><span>Assistant Professor<br/>'
            '<a href="mailto:linkless@example.edu">linkless@example.edu</a></span></p></div>'
            # Padding at the end of the last row.
            '<div class="col-lg-3"><p>&nbsp;</p></div><div class="col-lg-3"><p>&nbsp;</p></div>'
            '</div></div></div></main>')
    coverage = {}
    specs = _read(monkeypatch, lsu_faculty, "CEE", page, coverage)
    base = "https://www.lsu.edu/eng/cee/people/"
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == [
        ("Avery Sample", "Professor", "sample@example.edu", base + "sample.php"),
        ("Blake Example", "Associate Professor", "bexample@example.edu", base + "bexample.php"),
        ("Casey Placeholder", "Assistant Professor", "placeholder@example.edu", base + "placeholder.php"),
        ("Devon Specimen", "Instructor", "specimen@example.edu", base + "specimen.php"),
    ]
    assert (coverage["raw_roster_rows"], coverage["unparsed_rows"]) == (5, 1)


def test_nebraska_biological_systems_engineering_is_read_from_the_page_it_moved_to(monkeypatch):
    def teaser(name, slug, rank):
        return ('<div class="unlcms-teaser-person"><a class="dcf-card-link" itemprop="name" '
                f'href="/person/{slug}/"><span>{name}</span></a><span itemprop="jobTitle">{rank}</span>'
                f'<address><a href="mailto:{slug}@example.edu">{slug}@example.edu</a></address></div>')

    page = ("<main><h1>Faculty &amp; Staff</h1>" + teaser("Avery Sample", "avery-sample", "Associate Professor")
            + "<h2>Adjunct Faculty</h2>" + teaser("Blake Example", "blake-example", "Adjunct Professor")
            + "<h2>Staff</h2>" + teaser("Casey Placeholder", "casey-placeholder", "Research Technologist")
            + "</main>")
    assert _dept(unl_faculty, "BSE")["scrape"]["url"] == "https://bse.unl.edu/about/faculty-staff/"
    specs = _read(monkeypatch, unl_faculty, "BSE", page)
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Professor", "avery-sample@example.edu",
         "https://bse.unl.edu/person/avery-sample/"),
        ("Blake Example", "Adjunct Professor", "blake-example@example.edu",
         "https://bse.unl.edu/person/blake-example/"),
    ]


@pytest.mark.parametrize(("module", "short", "count"), [
    (yale_faculty, "SPAN", 3), (umn_faculty, "Anth", 3), (umn_faculty, "HSJMC", 3), (unl_faculty, "BSE", 1),
])
def test_a_name_the_new_page_writes_another_way_keeps_the_id_it_was_stored_under(module, short, count):
    dept = _dept(module, short)
    assert len(dept["id_names"]) == count
    plain = {**dept, "id_names": {}}
    for written, stored in dept["id_names"].items():
        spec = {"name": written, "title": "Professor", "url": "https://example.edu/people/sample"}
        assert (faculty_graph._normalize(module.SCHOOL, dept, spec)["id"]
                == faculty_graph._normalize(module.SCHOOL, plain, {**spec, "name": stored})["id"]
                != faculty_graph._normalize(module.SCHOOL, plain, spec)["id"])
