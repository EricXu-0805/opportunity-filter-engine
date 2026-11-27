"""NYU Steinhardt moved its faculty directory and changed its person cards; the roster must still be read."""

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.nyu_faculty import SCHOOL


def _card(user: int, name: str, title: str, email: str | None) -> str:
    mail = (f'<div class="person-card__email"><div class="icon-with-text icon-with-text--person-card">'
            f'<a href="mailto:{email}" class="person-card__email-link">{email}</a></div></div>') if email else ""
    return f"""
  <div class="person-card person-card--has-picture"><div class="person-card__inner">
    <div class="person-card__picture"><article><img alt=""></article></div>
    <div class="person-card__content">
      <h2 class="person-card__name"><a href="/user/{user}" class="person-card__link">{name}</a></h2>
      <h3 class="person-card__job-title">{title}</h3>{mail}
    </div></div></div>"""


_PAGE = f"""
<main><h1>Faculty</h1><div class="view-content">
  {_card(101, "Avery Sample", "Associate Professor of Music Technology", "avery.sample@example.edu")}
  {_card(102, "Blake Example", "Clinical Assistant Professor of Occupational Therapy", None)}
  {_card(103, "Casey Retired", "Professor Emeritus of Applied Psychology", "casey.retired@example.edu")}
  {_card(104, "Devon Visitor", "Visiting Assistant Professor of Media, Culture, and Communication", "devon.visitor@example.edu")}
  {_card(105, "Emery Staff", "Director of Faculty Affairs", "emery.staff@example.edu")}
  {_card(106, "Finley Adjunct", "Adjunct Instructor", "finley.adjunct@example.edu")}
</div></main>
"""


def _dept() -> dict:
    return next(d for d in SCHOOL["departments"] if d["short"] == "STEIN")


def test_steinhardt_person_cards_are_read_and_the_rank_gate_still_applies(monkeypatch):
    dept = _dept()
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **_kwargs: BeautifulSoup(_PAGE, "html.parser"))
    rows = [faculty_graph._normalize(SCHOOL, dept, s) for s in faculty_graph._scrape_directory(dept)]
    assert [(r["pi_name"], r["metadata"]["faculty_title"], r["url"], r["contact_email"]) for r in rows if r] == [
        ("Avery Sample", "Associate Professor of Music Technology",
         "https://steinhardt.nyu.edu/user/101", "avery.sample@example.edu"),
        ("Blake Example", "Clinical Assistant Professor of Occupational Therapy",
         "https://steinhardt.nyu.edu/user/102", None),
        # This unit's gate drops emeriti and staff; it has always kept visiting and adjunct teachers.
        ("Devon Visitor", "Visiting Assistant Professor of Media, Culture, and Communication",
         "https://steinhardt.nyu.edu/user/104", "devon.visitor@example.edu"),
        ("Finley Adjunct", "Adjunct Instructor", "https://steinhardt.nyu.edu/user/106", "finley.adjunct@example.edu"),
    ]


def test_steinhardt_is_read_where_its_old_address_redirects():
    dept = _dept()
    assert dept["scrape"]["url"] == dept["directory_url"] == "https://steinhardt.nyu.edu/about/faculty"
