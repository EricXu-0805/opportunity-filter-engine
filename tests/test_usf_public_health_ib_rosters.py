"""USF Public Health moved to the directory-person cards and Integrative Biology moved its roster page."""

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.usf_faculty import SCHOOL


def _person(netid, first, last, credentials, position):
    return f"""
  <li class="directory-person">
    <a class="directory-person-link" href="/publichealth/overviewcoph/faculty/{netid}">
      <img alt="Profile picture of {first} {last}, {credentials}" src="/photo">
      <div class="name"><span class="first">{first}</span> <span class="last">{last}</span>
        <span class="credentials">{credentials}</span></div></a>
    <div class="directory-details"><div class="positions"><span class="primary">{position}</span></div>
      <div class="contact-email"><a href="mailto:{netid}@example.edu"><i class="gms"></i> {netid}@example.edu</a></div>
      <span class="role">F</span></div></li>"""


_COPH_PAGE = "<main><ul>" + "".join([
    _person("asample", "Avery", "Sample", "PhD, MPH", "Associate Professor, Department of Examples; Director, Example Center"),
    _person("bexample", "Blake", "Example", "MD, PhD", "Instructor I"),
    _person("cretired", "Casey", "Retired", "PhD", "Professor Emeritus, Department of Examples"),
    _person("dpostdoc", "Devon", "Postdoc", "PhD", "Postdoctoral Scholar"),
    _person("estaff", "Ellis", "Staff", "MPH", "Director, Office of Examples"),
]) + "</ul></main>"


def _tile(name_html, position, address):
    return f"""
  <div class="snippetImageGrid_item u-flexItem--mid"><img alt="headshot" src="/photo.png">
    <p class="media-caption"><h4>{name_html}</h4>
      <p><strong>{position}</strong><br>Tampa<br><a href="mailto:{address}">Email</a></p></p></div>"""


_IB = "/arts-sciences/departments/ib/people/faculty"
_IB_PAGE = (
    "<main><h2>Faculty</h2><h3>Leadership &amp; Administration</h3>"
    + _tile(f'<a href="{_IB}/avery-sample.aspx">Avery Sample</a>', "Department Chair &amp; Professor", "asample@example.edu")
    + "<h3>Faculty</h3>"
    + _tile(f'<a href="{_IB}/blake-example.aspx">Blake Example</a>', "Assistant Professor of Instruction", "bexample@example.edu")
    + _tile("Casey Unlinked", "Associate Professor", "cunlinked@example.edu")
    + _tile(f'<a href="{_IB}/devon-visitor.aspx">Devon Visitor</a>', "Visiting Assistant Professor", "dvisitor@example.edu")
    + _tile(f'<a href="{_IB}/ellis-adjunct.aspx">Ellis Adjunct</a>', "Adjunct Instructor", "eadjunct@example.edu")
    + _tile(f'<a href="{_IB}/finley-retired.aspx">Finley Retired</a>', "Professor Emeritus", "fretired@example.edu")
    + "</main>"
)


def _scrape(monkeypatch, short, url, page):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == short)

    def fetch(requested, **_kwargs):
        assert requested == url
        return BeautifulSoup(page, "html.parser")

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    return dept, faculty_graph._scrape_directory(dept)


def test_public_health_directory_person_cards_are_read(monkeypatch):
    url = "https://health.usf.edu/publichealth/overviewcoph/faculty/"
    dept, specs = _scrape(monkeypatch, "COPH", url, _COPH_PAGE)
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Professor, Department of Examples; Director, Example Center",
         "asample@example.edu", url + "asample"),
        ("Blake Example", "Instructor I", "bexample@example.edu", url + "bexample"),
        ("Casey Retired", "Professor Emeritus, Department of Examples", "cretired@example.edu", url + "cretired"),
    ]
    # The unit's ladder has no drop list; the engine's retired-title gate is what leaves the emeritus out.
    rows = [faculty_graph._normalize(SCHOOL, dept, s) for s in specs]
    assert [r["pi_name"] for r in rows if r] == ["Avery Sample", "Blake Example"]


def test_integrative_biology_is_read_from_its_moved_page(monkeypatch):
    url = "https://www.usf.edu/arts-sciences/departments/ib/people/faculty.aspx"
    _dept, specs = _scrape(monkeypatch, "IB", url, _IB_PAGE)
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == [
        ("Avery Sample", "Professor", "asample@example.edu", f"https://www.usf.edu{_IB}/avery-sample.aspx"),
        ("Blake Example", "Assistant Professor of Instruction", "bexample@example.edu",
         f"https://www.usf.edu{_IB}/blake-example.aspx"),
        ("Casey Unlinked", "Associate Professor", "cunlinked@example.edu", url),
    ]
