"""Wisconsin Pharmaceutical Sciences lists each professor under a heading with a lab summary."""

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.wisc_faculty import SCHOOL


def _person(name, slug, rank, lab=True):
    lab_link = f' | <a href="https://pharmacy.example.edu/faculty/{slug}-lab/">Lab Website</a>' if lab else ""
    return (
        '<div class="panel panel-default"><div><div><div class="faculty-info"><div>'
        f'<h3 style="margin-top: 0;"><strong><a href="http://apps.pharmacy.wisc.edu/sopdir/{slug}">{name}</a>'
        f', PhD ({rank}){lab_link} </strong></h3></div>'
        '<div class="r-description"><p><strong>Research:</strong> Drug delivery.</p></div></div></div></div></div>')


_PAGE = (
    "<main><h2>Faculty</h2>"
    + _person("Avery Sample", "avery_sample", "Assistant Professor")
    + _person("Blake Example", "blake_example", "Professor", lab=False)
    + "<h2>Affiliate Faculty</h2>"
    + _person("Finley Outside", "finley_outside", "Professor of Chemistry")
    + "<h2>Emeritus Faculty</h2><dl>"
    '<dt><a href="http://apps.pharmacy.wisc.edu/sopdir/casey_retired"><strong>Casey Retired</strong></a></dt>'
    "<dd>Professor Emeritus</dd></dl></main>"
)


def test_faculty_headings_are_read_and_affiliates_and_emeriti_are_left_out(monkeypatch):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "PHARMSCI")

    def fetch(url, **_kwargs):
        assert url == dept["directory_url"]
        return BeautifulSoup(_PAGE, "html.parser")

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    specs = faculty_graph._scrape_directory(dept)
    assert [(s["name"], s["url"]) for s in specs] == [
        ("Avery Sample", "http://apps.pharmacy.wisc.edu/sopdir/avery_sample"),
        ("Blake Example", "http://apps.pharmacy.wisc.edu/sopdir/blake_example"),
    ]
