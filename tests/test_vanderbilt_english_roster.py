"""Vanderbilt English moved its roster from /people/ to /faculty/ on the same striped table."""

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.vanderbilt_faculty import SCHOOL

_URL = "https://as.vanderbilt.edu/english/faculty/"
_PAGE = """
<main><h1>Department of English</h1><h1>Faculty</h1><table class="table table-striped"><tbody>
  <tr><td width="100"><a href="/english/bio/avery-sample"><img class="img-rounded" alt="Headshot"></a></td>
      <td align="left" class="biolink"><strong><a href="https://as.vanderbilt.edu/english/bio/avery-sample">Avery
      Sample</a></strong><br/>Associate Professor of English</td>
      <td width="25%"><a href="mailto:avery.sample@example.edu">Email</a><br/>555-0100</td></tr>
  <tr><td width="100"></td>
      <td align="left" class="biolink"><strong><a href="https://as.vanderbilt.edu/english/bio/blake-example">Blake
      Example</a></strong><br/>Senior Lecturer in English</td>
      <td width="25%"><a href="mailto:blake.example@example.edu">Email</a></td></tr>
</tbody></table>
<h1>Emeritus and Retired Faculty</h1><table class="table table-striped"><tbody>
  <tr><td width="100"></td>
      <td align="left" class="biolink"><strong><a href="https://as.vanderbilt.edu/english/bio/casey-retired">Casey
      Retired</a></strong><br/>Professor of English, Emerita</td>
      <td width="25%"><a href="mailto:casey.retired@example.edu">Email</a></td></tr>
</tbody></table></main>
"""


def test_the_roster_is_read_at_its_new_address_without_the_emeritus_table(monkeypatch):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "ENGL")
    # The old /people/ address answers 404.
    monkeypatch.setattr(ucb_common, "fetch_soup",
                        lambda url, **_kwargs: BeautifulSoup(_PAGE, "html.parser") if url == _URL else None)
    specs = faculty_graph._scrape_directory(dept)
    assert [(s["name"], s["email"], s["url"]) for s in specs] == [
        ("Avery Sample", "avery.sample@example.edu", "https://as.vanderbilt.edu/english/bio/avery-sample"),
        ("Blake Example", "blake.example@example.edu", "https://as.vanderbilt.edu/english/bio/blake-example"),
    ]
    assert dept["directory_url"] == _URL
