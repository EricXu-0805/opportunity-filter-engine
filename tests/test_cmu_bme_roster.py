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
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Professor, Biomedical Engineering", "sample-avery@example.edu",
         bios + "sample-avery.html"),
        ("Blake Example", "Associate Teaching Professor & Associate Department Head, Biomedical Engineering",
         "example-blake@example.edu", bios + "example-blake.html"),
        # Another department's professor: read here with the address that lets
        # the school-wide dedup leave the row to the home department.
        ("Finley Outside", "Example Chair Professor, Chemical Engineering", "outside-finley@example.edu",
         bios + "outside-finley.html"),
    ]
    assert dept["directory_url"] == _URL


def test_people_the_college_directory_spells_differently_keep_their_stored_ids():
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "BME")
    rows = [faculty_graph._normalize(SCHOOL, dept, {"name": page_name, "url": "https://x.example.edu/p"})
            for page_name in dept["id_names"]]
    assert sorted(r["id"].rsplit("-", 1)[1] for r in rows) == (
        "051cac1b 0672a5d4 0aa17778 13ed08ce 251930e9 26c1dfb1 2d10c909 2dd7a5d0 371bb244 38afd070 3eff2d3c "
        "65ccbe78 6cdce309 94f2d92f 9f1d90f5 a842d126 acff7fdc b28cf527 d18c894a d5bdfcc9 d98a8094 dd699091 "
        "eb81d9ee fb16307b").split()
    assert {r["id"].rsplit("-", 1)[0] for r in rows} == {"faculty-cmu-bme"}
