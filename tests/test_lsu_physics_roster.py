"""LSU Physics split its faculty page into one table per rank group; the roster must still be read."""

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.lsu_faculty import SCHOOL


def _table(heading, columns, rows):
    head = "".join(f'<th scope="col">{c}</th>' for c in columns)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return (f'<h2>{heading}</h2><div class="table-responsive"><div class="table-responsive">'
            f'<table class="table table-sm"><thead><tr class="top-row">{head}</tr></thead>'
            f'<tbody>{body}</tbody></table></div></div>')


def _name(name, slug=None):
    return f'<a href="/physics/people/faculty/{slug}.php">{name}</a>' if slug else name


def _mail(slug):
    return f'<a href="mailto:{slug}@example.edu">{slug}@example.edu</a>'


_RANKED = ["Name", "Rank", "Phone", "Email", "Office", "Research Area(s)"]
_PAGE = "<main><div class='row'><div class='col-12'>" + "".join([
    _table("Professors", _RANKED, [
        [_name("Avery Sample", "sample"), "Professor and Example Chair of Theoretical Physics", "555-0100",
         _mail("asample"), "101 Hall", "Quantum optics"],
        [_name("Blake Example"), "Assistant Professor", "555-0101", _mail("bexample"), "102 Hall", "Astronomy"],
    ]),
    _table("Research Professors", _RANKED, [
        [_name("Indigo Bench", "bench"), "Research Assistant Professor", "555-0102", _mail("ibench"), "103 Hall",
         "Medical physics"],
    ]),
    _table("Instructors", ["Name", "Phone", "Email", "Office"], [
        [_name("Kit Teacher", "teacher"), "555-0103", _mail("kteacher"), "104 Hall"],
        [_name("Lane Tutor"), "555-0104", _mail("ltutor"), "105 Hall"],
    ]),
    _table("Emeritus Professors", _RANKED, [
        [_name("Casey Retired", "retired"), "Professor Emeritus", "", _mail("cretired"), "", ""],
        [_name("Devon Former", "former"), "Professor", "", _mail("dformer"), "", ""],
    ]),
    _table("Adjunct Faculty", ["Name", "Location", "Phone", "Email"], [
        [_name("Finley Outside"), "Example Cancer Center", "555-0105", _mail("foutside")],
    ]),
]) + "</div></div></main>"


def test_every_rank_table_is_read_and_emeriti_and_adjuncts_are_left_out(monkeypatch):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "PHYS")

    def fetch(url, **_kwargs):
        assert url == dept["directory_url"]
        return BeautifulSoup(_PAGE, "html.parser")

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    specs = faculty_graph._scrape_directory(dept)
    profile = "https://www.lsu.edu/physics/people/faculty/"
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == [
        ("Avery Sample", "Professor", "asample@example.edu", profile + "sample.php"),
        # A row without a profile link is still a person on the roster.
        ("Blake Example", "Assistant Professor", "bexample@example.edu", dept["directory_url"]),
        ("Indigo Bench", "Research Assistant Professor", "ibench@example.edu", profile + "bench.php"),
        # The Instructors table has no Rank column; its heading is the rank.
        ("Kit Teacher", "Instructor", "kteacher@example.edu", profile + "teacher.php"),
        ("Lane Tutor", "Instructor", "ltutor@example.edu", dept["directory_url"]),
    ]
