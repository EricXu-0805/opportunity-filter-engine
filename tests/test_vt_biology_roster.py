"""Virginia Tech Biology now lists appointments in hand-built photo columns."""
import json

import pytest
from bs4 import BeautifulSoup

from src.collectors import ucb_common
from src.collectors.schools import vt_faculty as vt
from src.normalizers.deactivate_stale_faculty import finalize_unit_ledger

_ROSTER = "https://www.biol.vt.edu/People/Faculty_Members_2026.html"
_PAGE = "https://biol.vt.edu/faculty/sample.html"


def _card(name="Avery Sample", rank="Associate Professor", photo=_PAGE, link=_PAGE, *, inside=False):
    label = (f'<strong><a href="{link}">{name}</a><br></strong>' if inside
             else f'<a href="{link}"><strong>{name}</strong></a><br>')
    return f"""<div class="vt-col vt-col-2">
      <figure><a class="vt-image-link" href="{photo}"><img alt=""></a></figure>
      <div class="text"><div class="vt-text"><p>{label}{rank}<br></p></div></div>
      <div class="vt-text"><p><strong>Research Interests</strong>Professor of Chemistry</p>
        <a href="mailto:another@vt.edu">another@vt.edu</a></div>
    </div>"""


def _read(monkeypatch, html):
    dept = next(d for d in vt.SCHOOL["departments"] if d["short"] == "BIOL")
    assert dept["directory_url"] == _ROSTER
    monkeypatch.setattr(vt, "SCHOOL", {**vt.SCHOOL, "departments": [dept]})

    def fetch(url, **kw):
        assert url == _ROSTER
        return BeautifulSoup(f'<div class="vt-bodycol-content">{html}</div>', "html.parser")

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    ledger = {}
    rows = vt.fetch_and_normalize(deep=True, unit_ledger=ledger)
    return rows, ledger


def test_biology_uses_the_rank_next_to_the_name_and_leaves_unread_contacts_alone(monkeypatch, tmp_path):
    page = _card(photo=_PAGE.replace("biol.", "www.biol."), inside=True)
    rows, ledger = _read(monkeypatch, page)
    assert len(rows) == 1
    assert rows[0]["pi_name"] == "Avery Sample" and rows[0]["url"] == _PAGE
    assert rows[0]["metadata"]["faculty_title"] == "Associate Professor"
    assert not rows[0]["contact_email"]
    old = {**rows[0], "contact_email": "original@vt.edu"}
    path = tmp_path / "opportunities.json"
    path.write_text(json.dumps([old]))
    monkeypatch.setattr(ucb_common, "PROCESSED_FILE", path)
    vt.merge_into_processed(rows)
    merged = json.loads(path.read_text())
    assert len(merged) == 1 and merged[0]["contact_email"] == "original@vt.edu"
    status = finalize_unit_ledger(ledger, merged, "vt_faculty")["biol"]
    assert not status["retirement_authorized"]


@pytest.mark.parametrize("attributes", [
    {"photo": "https://biol.vt.edu/faculty/other.html"},
    {"link": "https://biol.vt.edu/faculty/other.html"},
    {"photo": "https://external.example/faculty/a.html", "link": "https://external.example/faculty/a.html"},
    {"rank": ""}, {"rank": "Curator"}, {"rank": "Professor Emeritus"}, {"rank": "Adjunct Professor"},
    {"name": "Liwu Li", "photo": "https://biol.vt.edu/faculty/li.html", "link": "https://biol.vt.edu/faculty/li.html"},
])
def test_conflicting_or_out_of_scope_cards_cannot_take_a_profile(monkeypatch, attributes):
    good = _card(name="Blair Example", rank="Senior Instructor")
    rows, _ = _read(monkeypatch, _card(**attributes) + good)
    assert [row["pi_name"] for row in rows] == ["Blair Example"]


@pytest.mark.parametrize(("name", "profile", "ident"), [
    ("Mike Rosenzweig", "https://www.biol.vt.edu/faculty/rosenzweig/index.html", "faculty-vt-biol-c249b8be"),
    ("James Tokuhisa", "https://biol.vt.edu/faculty/tokuhisa/index.html", "faculty-vt-biol-e3d3c598"),
    ("Jamie Smyth", "https://fbri.vtc.vt.edu/people-directory/primary-faculty/smyth.html", "faculty-vt-biol-c459f924"),
])
def test_biology_renames_are_bound_to_the_reviewed_profile(monkeypatch, name, profile, ident):
    rows, _ = _read(monkeypatch, _card(name, "Prof. and Dept. Head", profile, profile))
    assert rows[0]["id"] == ident and rows[0]["pi_name"] == name
    other, _ = _read(monkeypatch, _card(name))
    assert other[0]["id"] != ident
