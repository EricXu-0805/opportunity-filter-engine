"""Departments whose directory moved to another page or template are read from where it is now."""

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools import (
    dartmouth_faculty,
    lsu_faculty,
    neu_faculty,
    purdue_faculty,
    rpi_faculty,
    umn_faculty,
    unl_faculty,
    utexas_faculty,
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
    # People another department's row already holds, by profile file name.
    held = list(_dept(purdue_faculty, "CHEM")["scrape"]["held_elsewhere"])
    assert len(held) == 4
    page = '<main><div class="people-faculty-row">' + "".join([
        _grid_item("faculty", "Avery Sample", "Associate Professor", "asample"),
        _grid_item("joint", "Blake Example", "Professor of Sample Biology", "bexample"),
        _grid_item("practice", "Casey Placeholder", "Professor of Practice", "cplaceholder"),
        _grid_item("faculty", "Devon Specimen", "Professor"),
        _grid_item("practice", "Ellis Lecturer", "Senior Lecturer"),
        _grid_item("unassigned", "Finley Visitor", "Distinguished Visiting Professor"),
        # The page marks affiliates by position alone; their rank reads like anyone's.
        _grid_item("affiliate", "Gray Affiliate", "Distinguished Professor", "gaffiliate"),
        _grid_item("faculty", "Harper Unranked", "None"),
    ] + [_grid_item(position, f"Held Elsewhere {n}", "Professor", login)
         for n, (position, login) in enumerate(zip(("joint", "faculty", "affiliate", "affiliate"), held, strict=True))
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
        ("Gray Affiliate", "Distinguished Professor", base + "gaffiliate.html"),
    ]
    # The card's research line names the person's division, which is not what they study.
    assert not any(s.get("research_areas") or s.get("keywords") for s in specs)
    # A card that names someone without a profile link is still a card the reader understood.
    assert (coverage["raw_roster_rows"], coverage["unparsed_rows"]) == (12, 0)


def test_rpi_civil_engineering_is_read_from_the_engineering_cards(monkeypatch):
    def card(name, slug, rank):
        return ('<div class="profile-card card"><div class="card-body"><div>'
                f'<div class="profile-card-name"><a href="https://faculty.rpi.edu/{slug}">{name}</a></div>'
                + (f'<div class="profile-card-title">{rank}</div>' if rank is not None else "")
                + '</div></div></div>')

    page = ("<h2>Faculty</h2>" + card("Avery Sample", "avery-sample", "Associate Professor")
            + card("Blake Example", "blake-example", "Professor of Practice")
            + card("Casey Placeholder", "casey-placeholder", "")
            + card("Gray Unranked", "gray-unranked", None)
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


def test_umn_anthropology_keeps_the_cards_under_its_own_heading(monkeypatch):
    page = ("<main><h2>In This Section</h2><h1>Faculty</h1>"
            "<h2>Faculty</h2>" + _teaser("Avery Sample", "asample", "Associate Professor")
            + _teaser("Blake Example", "bexample", "Department Chair & Professor")
            + "<h2>Affiliated Graduate Faculty</h2>" + _teaser("Casey Placeholder", "cplaceholder", "Professor")
            + "<h2>Faculty Emeriti</h2>" + _teaser("Devon Specimen", "dspecimen", "Professor")
            + "<h2>Instructional Staff</h2>" + _teaser("Ellis Teaching", "eteaching", "Lecturer") + "</main>")
    specs = _read(monkeypatch, umn_faculty, "Anth", page)
    base = "https://cla.umn.edu/about/directory/profile/"
    assert [(s["name"], s["title"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Professor", base + "asample"),
        ("Blake Example", "Department Chair & Professor", base + "bexample"),
    ]


def _featured(office, name, login, *lines):
    address = _shielded(f"{login}@example.edu")
    return ('<div class="paragraph paragraph--type--featured-list-item"><div class="featured-list-item--body">'
            f'<div class="field field--name-field-title">{office}</div>'
            '<div class="clearfix text-formatted field field--name-field-body">'
            f'<p><a href="/about/directory/profile/{login}">{name}</a></p>'
            + "".join(f"<p>{line}</p>" for line in lines)
            + f'<p><a href="/cdn-cgi/l/email-protection#{address}"><span class="__cf_email__" '
            f'data-cfemail="{address}">[email&#160;protected]</span></a></p></div></div></div>')


def test_umn_american_studies_reads_its_core_faculty_and_the_chair_in_the_block_above_them(monkeypatch):
    # The chair has no card among the core faculty: only the block above them, under
    # the sidebar's heading, and a card among the affiliates that states the office alone.
    page = ("<main><h2>In This Section</h2><h1>Faculty</h1>"
            + _featured("Department Chair", "Blake Example", "bexample", "Professor", "107 Sample Hall")
            + _featured("Department Administrator", "Gray Office", "goffice", "107 Sample Hall")
            + "<h2>Core Faculty</h2>" + _teaser("Avery Sample", "asample", "Associate Professor")
            + "<h2>Visiting Faculty</h2>" + _teaser("Finley Visitor", "fvisitor", "Professor")
            + "<h2>Fellows</h2>" + _teaser("Ellis Fellow", "efellow", "Assistant Professor")
            + "<h2>Affiliate Faculty</h2>" + _teaser("Blake Example", "bexample", "Department Chair")
            + _teaser("Casey Placeholder", "cplaceholder", "Professor")
            + "<h2>Emeriti Faculty</h2>" + _teaser("Devon Specimen", "dspecimen", "Professor") + "</main>")
    specs = _read(monkeypatch, umn_faculty, "AmStud", page)
    base = "https://cla.umn.edu/about/directory/profile/"
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Professor", None, base + "asample"),
        ("Blake Example", "Professor", "bexample@example.edu", base + "bexample"),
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
        _hubbard("Gray Teaching", "gray-teaching", "Senior Teaching Fellow, Sample Advisor, Faculty Director of Sample"),
    ]) + "</main>"
    dept = _dept(umn_faculty, "HSJMC")
    assert dept["scrape"]["url"].endswith("?field_field_directory_tag_target_id=126")
    specs = _read(monkeypatch, umn_faculty, "HSJMC", page)
    base = "https://hubbardschool.umn.edu/people/"
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Professor", "avery-sample@example.edu", base + "avery-sample"),
        ("Blake Example", "Senior Lecturer", "blake-example@example.edu", base + "blake-example"),
        ("Gray Teaching", "Senior Teaching Fellow, Sample Advisor, Faculty Director of Sample",
         "gray-teaching@example.edu", base + "gray-teaching"),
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
            # The advisors: one half-width cell each, inside one tinted wrapper, with no
            # rank. Each of them has a cell in the grid below, which states it.
            '<div style="padding: 20px;"><div class="row"><div class="col-lg-6"><div style="padding: 20px;">'
            '<h2>Undergraduate Advisor</h2><p><a href="/eng/cee/people/bexample.php">Blake Example, Ph.D.</a><br/>'
            '3200 Sample Hall<br/><a href="mailto:bexample@example.edu">bexample@example.edu</a>'
            '</p></div></div></div></div>'
            '<h2>Faculty</h2><div class="row">'
            '<div class="col-lg-3"><p><img src="/e.jpg"/></p><p>'
            + _lsu_lines("Blake Example, Ph.D.", "bexample", "Associate Professor") + '</p></div>'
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
    # Two dots: the one-dot address the unit used to ask answers 404.
    assert _dept(lsu_faculty, "CEE")["scrape"]["url"] == "https://www.lsu.edu/eng/cee/people/faculty-and-instructors..php"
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


def _cockrell_person(slug, listed_as, rank, kind, job, *areas, address=True):
    return {"title": {"rendered": listed_as}, "link": f"https://dept.example.edu/people/{slug}/",
            "cockrell_person_type": [kind], "cockrell_person_job_type": [job],
            "cockrell_person_research_area": list(areas),
            "meta": {"cockrell_directory_position_title": rank,
                     "cockrell_directory_contact_email": f"{slug}@example.edu" if address else ""}}


def _read_cockrell(monkeypatch, short, records):
    dept = _dept(utexas_faculty, short)
    base = dept["api"]["base"]
    asked = []

    def feed(url):
        asked.append(url)
        return [{"id": 7, "name": "Sample Systems"}] if "/cockrell_person_research_area?" in url else records

    monkeypatch.setattr(faculty_graph, "_wp_get_json", feed)
    specs = faculty_graph._fetch_wp_api(dept)
    assert asked == [f"{base}/wp-json/wp/v2/cockrell_person_research_area?per_page=100&page=1",
                     f"{base}/wp-json/wp/v2/person?per_page=100&page=1"]
    assert dept["directory_url"].startswith(base + "/")
    rows = [faculty_graph._normalize(utexas_faculty.SCHOOL, dept, spec) for spec in specs]
    return [(r["pi_name"], r["metadata"].get("faculty_title"), r["contact_email"], r["url"], r["keywords"])
            for r in rows if r is not None]


@pytest.mark.parametrize("short", ["CHEME", "AERO", "CAEE", "BME", "ME"])
def test_a_cockrell_department_lands_the_rank_its_feed_record_carries_and_mechanical_the_address(monkeypatch, short):
    include = _dept(utexas_faculty, short)["api"]["category_include"]
    faculty, track = include["cockrell_person_type"][0], include["cockrell_person_job_type"][0]
    base = "https://dept.example.edu/people/"
    # The four units whose stored rows were read without an address still read none.
    address = (lambda slug: f"{slug}@example.edu") if short == "ME" else (lambda slug: None)
    assert _read_cockrell(monkeypatch, short, [
        _cockrell_person("asample", "Avery Sample", "Associate Professor ", faculty, track, 7),
        _cockrell_person("bexample", "Blake Example", "Professor &amp; Director of the Sample Center", faculty, track),
        _cockrell_person("cplaceholder", "Casey Placeholder", "Assistant Professor", faculty, track, address=False),
        # Some sites leave a retired professor under the tenure-track term.
        _cockrell_person("fretired", "Finley Retired", "Professor Emeritus", faculty, track),
        # The department files its other emeriti and its staff under other terms.
        _cockrell_person("dretired", "Drew Retired", "Professor Emeritus", faculty, 99901),
        _cockrell_person("estaff", "Emery Staff", "Program Coordinator", 99902, track),
    ]) == [
        ("Avery Sample", "Associate Professor", address("asample"), base + "asample/", ["Sample Systems"]),
        ("Blake Example", "Professor & Director of the Sample Center", address("bexample"), base + "bexample/", []),
        ("Casey Placeholder", "Assistant Professor", None, base + "cplaceholder/", []),
    ]


def test_utexas_mechanical_engineering_is_read_from_the_cockrell_feed_under_the_title_gate_it_had(monkeypatch):
    dept = _dept(utexas_faculty, "ME")
    assert (dept["api"]["base"], dept["directory_url"]) == ("https://me.utexas.edu",
                                                            "https://me.utexas.edu/people/faculty/")
    include = dept["api"]["category_include"]
    faculty, track = include["cockrell_person_type"][0], include["cockrell_person_job_type"][0]
    # The department's tenure-track term holds every one of these ranks.
    ranks = ["Professor", "Research Assistant Professor", "Research Professor", "Professor of Practice",
             "Associate Professor of Practice", "Professor of Instruction", "Professor Emeritus",
             "Senior Lecturer", "Adjunct Professor", "Visiting Associate Professor"]
    read = _read_cockrell(monkeypatch, "ME", [
        _cockrell_person(f"p{n}", f"Avery Person{'abcdefghij'[n]}", rank, faculty, track)
        for n, rank in enumerate(ranks)])
    assert [rank for _, rank, *_ in read] == ["Professor", "Research Assistant Professor"]


def test_northeastern_business_is_read_from_the_story_cards_one_numbered_page_after_another(monkeypatch):
    def card(name, slug, label, *kinds, address=True):
        contact = (f'<li class="person-line-contact-item"><span class="dmsb-icon" aria-hidden="true"></span>'
                   f'<a class="person-line-contact-item__email" href="mailto:{slug}@example.edu"> {slug}@example.edu </a></li>'
                   if address else "")
        link = f"https://damore-mckim.northeastern.edu/people/{slug}/"
        return (f'<li class="wp-block-post dmsb_person type-dmsb_person status-publish hentry '
                f'{" ".join("dmsb_person_type-" + k for k in kinds)}"><div class="wp-block-dmsb-query-loop-item">'
                f'<div class="person-line person-line--story " itemscope><a class="story-card-image" href="{link}"></a>'
                f'<div class="person-line-content"><h3 itemprop="name" class="person-line-name">'
                f'<a class="person-line-name-link" href="{link}">{name}</a></h3>'
                + (f'<div class="story-card-label">{label}</div>' if label else "")
                + f'<ul class="person-line-contact-info">{contact}</ul></div></div></div></li>')

    def page(*cards):
        return ('<main><ul class="wp-block-post-template">' + "".join(cards) + '</ul>'
                '<nav class="wp-block-query-pagination"><div class="wp-block-query-pagination-numbers">'
                '<span aria-current="page" class="page-numbers current">1</span>'
                '<a class="page-numbers" href="https://damore-mckim.northeastern.edu/people/?pg=2">2</a>'
                '</div></nav></main>')

    dept = _dept(neu_faculty, "DMSB")
    first = dept["scrape"]["url"]
    pages = {
        first: page(
            card("Avery Sample", "avery-sample", "Associate Professor, Finance",
                 "faculty", "standing-faculty", "associate-professors"),
            # The card names the office alone; the rank is on the profile, which the unit does not read.
            card("Blake Example", "blake-example", "Group Chair, Finance", "faculty", "group-chairs", "professors"),
            card("Casey Placeholder", "casey-placeholder", "Part-time Lecturer, Marketing",
                 "faculty", "part-time-faculty"),
            card("Devon Specimen", "devon-specimen", "Academic Advisor, Undergraduate Programs", "staff"),
            card("Ellis Retired", "ellis-retired", "Professor Emeritus, Accounting", "emeritus", "faculty"),
            card("Finley Student", "finley-student", "", "student-leaders")),
        first + "?pg=2": page(
            card("Gray Teaching", "gray-teaching", "Assistant Teaching Professor, Supply Chain &amp; Information Management",
                 "faculty", "teaching", address=False)),
    }
    asked = []

    def saved(url, **_kwargs):
        asked.append(url)
        return BeautifulSoup(pages[url], "html.parser") if url in pages else None

    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    monkeypatch.setattr("time.sleep", asked.append)
    monkeypatch.setattr(ucb_common, "fetch_soup", saved)
    monkeypatch.setattr(faculty_graph, "_ACTIVE_COVERAGE", faculty_graph._new_coverage())
    specs = faculty_graph._scrape_directory(dept)
    assert asked[:5] == [first, 2, first + "?pg=2", 2, first + "?pg=3"]
    base = "https://damore-mckim.northeastern.edu/people/"
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Professor, Finance", "avery-sample@example.edu", base + "avery-sample/"),
        ("Gray Teaching", "Assistant Teaching Professor, Supply Chain & Information Management", None,
         base + "gray-teaching/"),
    ]
    # A card with no label line (a student group's entry) is not one of the roster's rows.
    assert faculty_graph._ACTIVE_COVERAGE["raw_roster_rows"] == 6
    # The two pages past the last one end the walk; they are not pages it failed to read.
    assert asked[5:] == [2, first + "?pg=3", 2, first + "?pg=4", 2, first + "?pg=4"]
    assert faculty_graph._ACTIVE_COVERAGE["partial_render_rows"] == 0


@pytest.mark.parametrize("stop", ["circuit", "retry_circuit", "short_budget", "expired_during_pause", "default"])
def test_northeastern_business_spaces_only_possible_follow_up_reads(monkeypatch, caplog, stop):
    dept = _dept(neu_faculty, "DMSB" if stop != "default" else "CAMD")
    first = dept["scrape"]["url"]
    calls = []
    monkeypatch.setattr(ucb_common, "_rate_limited_hosts", set())
    monkeypatch.setattr(faculty_graph, "_ACTIVE_COVERAGE", faculty_graph._new_coverage())

    def saved(url):
        calls.append(url)
        if url == first:
            return BeautifulSoup('<a href="?pg=2">2</a>', "html.parser")
        if stop == "circuit" or (stop == "retry_circuit" and calls.count(url) == 2):
            # The common fetcher's 429 circuit opened while reading page two.
            ucb_common._rate_limited_hosts.add("damore-mckim.northeastern.edu")
        return None

    def pause(seconds):
        calls.append(seconds)
        if stop == "expired_during_pause":
            budget.deadline = 0

    monkeypatch.setattr(ucb_common, "fetch_soup", saved)
    monkeypatch.setattr("time.sleep", pause)
    with faculty_graph.source_budget(1 if stop == "short_budget" else 60) as budget:
        faculty_graph._scrape_directory(dept)
    if stop == "default":
        assert len(calls) > 1 and all(isinstance(call, str) for call in calls)
        return
    assert calls == {
        "circuit": [first, 2, first + "?pg=2"],
        "retry_circuit": [first, 2, first + "?pg=2", 2, first + "?pg=2"],
        "short_budget": [first],
        "expired_during_pause": [first, 2],
    }[stop]
    assert budget.exhausted == (stop in {"short_budget", "expired_during_pause"})
    assert faculty_graph._ACTIVE_COVERAGE["partial_render_rows"] == 1
    assert "DMSB roster page(s) [2] were not read" in caplog.text


@pytest.mark.parametrize(("module", "short", "count"), [
    (yale_faculty, "SPAN", 3), (umn_faculty, "Anth", 3), (umn_faculty, "HSJMC", 3), (unl_faculty, "BSE", 1),
    (utexas_faculty, "ME", 1), (utexas_faculty, "AERO", 1),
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
