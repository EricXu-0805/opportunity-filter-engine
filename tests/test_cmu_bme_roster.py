"""CMU Biomedical Engineering moved to the College of Engineering directory cards."""

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.cmu_faculty import SCHOOL

_URL = "https://bme.engineering.cmu.edu/directory/index.html"


def _card(name, slug, *titles):
    items = "".join(f'<li class="titleDepartmentGroup">{t}</li>' for t in titles)
    return (
        '<li><div class="bio" itemscope itemtype="http://schema.org/Person"><div class="contain">'
        f'<a href="bios/{slug}.html"><div class="bioPic"><img alt="Headshot"></div>'
        f'<p class="bioname" itemprop="name">{name}</p></a>'
        f'<ul class="biometa" itemprop="jobTitle">{items}</ul>'
        f'<dl class="biometa"><dt>Email</dt><dd><a href="mailto:{slug}@example.edu">{slug}@example.edu</a></dd></dl>'
        f'<p class="bioLink"><a href="bios/{slug}.html"><span class="sr-only">{name}</span>Bio</a></p>'
        '</div></div></li>')


_PAGE = "<main><h3>Faculty</h3><ul>" + "".join([
    _card("Avery Sample", "sample-avery", "Associate Professor, <a href='https://www.example.edu/bme/'>Biomedical"
          " Engineering</a>"),
    _card("Blake Example", "example-blake", "Associate Teaching Professor & Associate Department Head,"
          " Biomedical Engineering"),
]) + "</ul><h3>Courtesy faculty</h3><ul>" + "".join([
    _card("Finley Outside", "outside-finley", "Example Chair Professor, Chemical Engineering",
          "Professor, Biomedical Engineering"),
    _card("Casey Retired", "retired-casey", "Emeritus Professor, Chemical Engineering"),
    _card("Harper Lab", "lab-harper", "Senior Systems Scientist, Example Institute"),
]) + "</ul><h3>Administrative staff</h3><ul>" + "".join([
    _card("Gray Office", "office-gray", "Director of Finance and Operations, Biomedical Engineering"),
]) + "</ul></main>"


def test_directory_cards_are_read_and_the_ladder_still_applies(monkeypatch):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "BME")
    # The old address only redirects here.
    monkeypatch.setattr(ucb_common, "fetch_soup",
                        lambda url, **_kwargs: BeautifulSoup(_PAGE, "html.parser") if url == _URL else None)
    specs = faculty_graph._scrape_directory(dept)
    bios = "https://bme.engineering.cmu.edu/directory/bios/"
    # The cards print an address; it is not read (see the next test).
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Professor, Biomedical Engineering", None, bios + "sample-avery.html"),
        ("Blake Example", "Associate Teaching Professor & Associate Department Head, Biomedical Engineering",
         None, bios + "example-blake.html"),
        # Another department's professor, read here as the old page did.
        ("Finley Outside", "Example Chair Professor, Chemical Engineering", None, bios + "outside-finley.html"),
    ]
    assert dept["directory_url"] == _URL


def _home(name, slug, *, email=None):
    return {"short": "HOME", "name": "Department of Example Studies", "majors": ["Example Studies"],
            "directory_url": "https://home.example.edu/people/",
            "faculty": [faculty_graph.faculty(name, title="Professor",
                                              url=f"https://home.example.edu/people/{slug}.html", email=email)]}


def test_a_courtesy_card_does_not_take_the_home_departments_row_out_of_the_run(monkeypatch):
    # Both rows are stored and the home department, read later, lists the person with the same
    # address: a courtesy row carrying it would be the one emitted, and the home row would go unread.
    bme = next(d for d in SCHOOL["departments"] if d["short"] == "BME")
    monkeypatch.setattr(ucb_common, "fetch_soup",
                        lambda url, **_kwargs: BeautifulSoup(_PAGE, "html.parser") if url == _URL else None)
    home = _home("Finley Outside", "outside-finley", email="outside-finley@example.edu")
    stored = {f"faculty-cmu-{faculty_graph._id_tail(short, 'Finley Outside')}" for short in ("BME", "HOME")}
    with faculty_graph.run_start_ids(frozenset(stored)):
        rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [bme, home]}, deep=True)
    assert stored <= {r["id"] for r in rows}


def test_a_courtesy_card_reviewed_as_another_departments_professor_is_left_to_that_row(monkeypatch):
    # The reviewed cards are in the config; here each is put on the page as it is there.
    bme = next(d for d in SCHOOL["departments"] if d["short"] == "BME")
    reviewed = bme["scrape"]["selectors"]["reviewed_profile_links"]
    assert {faculty_graph._id_tail("PSY", name) for _card_link, name in reviewed} == {"psy-c92eff9a"}
    for (card_link, name), home_page in reviewed.items():
        slug = card_link.rsplit("/", 1)[1].removesuffix(".html")
        assert card_link == f"https://bme.engineering.cmu.edu/directory/bios/{slug}.html"
        page = ("<main><h3>Courtesy faculty</h3><ul>"
                + _card(name, slug, "Assistant Professor, Example Studies") + "</ul></main>")
        monkeypatch.setattr(
            ucb_common, "fetch_soup",
            lambda url, page=page, **_kwargs: BeautifulSoup(page, "html.parser") if url == _URL else None)
        home = {**_home(name, "x"), "short": "PSY"}
        home["faculty"][0]["url"] = home_page
        stored = f"faculty-cmu-{faculty_graph._id_tail('PSY', name)}"
        with faculty_graph.run_start_ids(frozenset({stored})):
            rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [bme, home]}, deep=True)
        assert [r["id"] for r in rows] == [stored]


def test_people_the_college_directory_spells_differently_keep_their_stored_ids():
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "BME")
    rows = [faculty_graph._normalize(SCHOOL, dept, {"name": page_name, "url": "https://x.example.edu/p"})
            for page_name in dept["id_names"]]
    assert sorted(r["id"].rsplit("-", 1)[1] for r in rows) == (
        "051cac1b 0672a5d4 0aa17778 13ed08ce 251930e9 26c1dfb1 2d10c909 2dd7a5d0 371bb244 38afd070 3eff2d3c "
        "65ccbe78 6cdce309 94f2d92f 9f1d90f5 a842d126 acff7fdc b28cf527 d18c894a d5bdfcc9 d98a8094 dd699091 "
        "eb81d9ee fb16307b").split()
    assert {r["id"].rsplit("-", 1)[0] for r in rows} == {"faculty-cmu-bme"}
