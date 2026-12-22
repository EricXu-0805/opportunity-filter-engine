"""Macalester moved one department's roster without moving its profiles."""
from bs4 import BeautifulSoup

from src.collectors import ucb_common
from src.collectors.schools import macalester_faculty as mac

_ROSTER = "https://www.macalester.edu/religious-studies/faculty-staff/"
_PROFILE = "https://www.macalester.edu/religious-studies/facultystaff/erikdavis/"


def test_religious_studies_new_roster_keeps_old_profile_and_id(monkeypatch):
    dept = next(d for d in mac.SCHOOL["departments"] if d["short"] == "RELI")
    assert dept["directory_url"] == _ROSTER
    monkeypatch.setattr(mac, "SCHOOL", {**mac.SCHOOL, "departments": [dept]})

    def fetch(url, **_kwargs):
        assert url == _ROSTER
        return BeautifulSoup("""
            <div class="card-profile">
              <li class="fn"><a href="/religious-studies/facultystaff/erikdavis/">Erik Davis</a></li>
              <li class="title">Professor, Religious Studies</li>
            </div>
            <div class="card-profile">
              <li class="fn"><a href="/religious-studies/facultystaff/former/">Jamie Example</a></li>
              <li class="title">(Retired) Professor, Religious Studies</li>
            </div>
            <div class="card-profile">
              <li class="fn"><a href="/religious-studies/facultystaff/visitor/">Alex Example</a></li>
              <li class="title">Visiting Assistant Professor of Religious Studies</li>
            </div>""", "html.parser")

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    rows = mac.fetch_and_normalize(deep=True)
    assert [(r["id"], r["url"]) for r in rows] == [("faculty-macalester-reli-e7cdc6b1", _PROFILE)]
