"""Purdue Mathematics moved to the College of Science people grid; the roster must still be read."""

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.purdue_faculty import SCHOOL


def _item(login, name, title):
    return f"""
  <div class="people-item" data-groups="[analysis, faculty]" data-position="faculty">
    <img alt="{name}" class="img-responsive" src="/photo.jpg">
    <p class="people-name"><a href="/people/profile/{login}.html">{name}</a></p>
    <p class="people-title">{title}</p>
    <p class="people-research"><a href="../research/analysis.html">Analysis</a></p></div>"""


_PAGE = '<main><h1>Faculty Directory</h1><div class="people-faculty-row">' + "".join([
    _item("asample", "Avery Sample", "Associate Professor of Mathematics"),
    _item("bexample", "Blake Example", "Department Head of Mathematics and Professor"),
    _item("cretired", "Casey Retired", "Professor Emeritus of Mathematics"),
    _item("dvisitor", "Devon Visitor", "Visiting Assistant Professor of Mathematics"),
    _item("electurer", "Ellis Lecturer", "Senior Lecturer"),
    _item("fstaff", "Finley Staff", "Graduate Program Coordinator"),
]) + """
  <div class="people-item" data-position="staff">
    <p class="people-name"><a href="/people/profile/gstaff.html">Gray Staff</a></p>
    <p class="people-title">Professor of Practice Search Coordinator</p></div>
</div></main>"""


def test_people_grid_is_read_and_the_ladder_still_applies(monkeypatch):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "MATH")

    def fetch(url, **_kwargs):
        assert url == dept["directory_url"]
        return BeautifulSoup(_PAGE, "html.parser")

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    specs = faculty_graph._scrape_directory(dept)
    base = "https://www.math.purdue.edu/people/profile/"
    assert [(s["name"], s["title"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Professor of Mathematics", base + "asample.html"),
        ("Blake Example", "Department Head of Mathematics and Professor", base + "bexample.html"),
    ]


def test_a_joint_appointee_whose_row_another_department_holds_is_left_out_by_the_exact_profile_file_name(monkeypatch):
    """The card prints no address, so nothing else could join it to the row the other department holds."""
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "MATH")
    held = list(dept["scrape"]["held_elsewhere"])
    firsts = ("Casey", "Devon", "Ellis", "Finley", "Gray", "Harper")
    page = '<main><div class="people-faculty-row">' + "".join([
        _item("asample", "Avery Sample", "Associate Professor of Mathematics"),
        *(_item(login, f"{firsts[n]} Joint", "Professor of Mathematics and Examples") for n, login in enumerate(held)),
        _item(held[0] + "2", "Blake Namesake", "Assistant Professor of Mathematics"),
    ]) + "</div></main>"

    def fetch(url, **_kwargs):
        assert url == dept["directory_url"]
        return BeautifulSoup(page, "html.parser")

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    base = "https://www.math.purdue.edu/people/profile/"
    assert [s["url"] for s in faculty_graph._scrape_directory(dept)] == [
        base + "asample.html", base + held[0] + "2.html"]
