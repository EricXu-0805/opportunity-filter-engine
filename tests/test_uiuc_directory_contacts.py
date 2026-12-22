"""Only the named professor's own Contact block can supply a Law address."""
import json
from copy import deepcopy
from datetime import date

import pytest
from bs4 import BeautifulSoup

from backend.data_loader import _sanitize_opportunity
from backend.lib.contact_visibility import verified_send_target
from src.collectors import email_backfill, pi_enricher, profile_email, uiuc_faculty
from src.collectors import uiuc_html_faculty as html
from src.evidence import is_unit_mailbox_email
from src.normalizers.reviewed_faculty_profiles import apply_reviewed_faculty_profiles

URL = html.LAW_URL + "sample/"
LISTING = f'<article class="faculty-member"><h2><a href="{URL}">Avery Sample</a></h2></article>'
ASSISTANT = '<h4><strong>Assistant:</strong></h4><p>Jamie Example<br><a href="mailto:je1@illinois.edu">Email</a></p>'


def page(mail, *, name="Avery Sample"):
    return f"""
    <a href="mailto:sidebar@illinois.edu">Contact the college</a>
    <div class="wp-block-column">
      <div><h2>{name}</h2></div>
      <div><h3>Contact</h3></div>
      <div>{mail}</div>
      {ASSISTANT}
    </div>"""


@pytest.mark.parametrize(("content", "expected"), [
    (page('<a href="mailto:AS1@illinois.edu?subject=Hello">as1@illinois.edu</a>'), "as1@illinois.edu"),
    (page('<a href="mailto:as1@illinois.edu">Email</a>', name="Somebody Else"), None),
    (page('<a href="mailto:avery@lawfirm.example">Email</a>'), None),
    (page('<a href="mailto:as1@illinois.edu">wrong@illinois.edu</a>'), None),
    (page('<a href="mailto:as1@illinois.edu">A</a><a href="mailto:as2@illinois.edu">B</a>'), None),
    (page('<a href="mailto:ahr2@illinois.edu">Email</a>'), "ahr2@illinois.edu"),
    (page('<a href="mailto:law-assistant@illinois.edu">Email</a>'), None),
    (page('<a href="mailto:hr@illinois.edu">Email</a>'), None),
    (page('<a href="mailto:info@illinois.edu">Email</a>'), None),
    (page('<a href="mailto:a@b@illinois.edu">Email</a>'), None),
    (page(''), None),
    ('<p>Unavailable</p>' + ASSISTANT, None),
])
def test_law_reads_only_one_campus_address_from_named_contact(monkeypatch, content, expected):
    monkeypatch.setattr(html, "_fetch_soup", lambda url: BeautifulSoup(
        LISTING if url == html.LAW_URL else content, "html.parser"))
    result, = html.fetch_law()
    assert result["pi_name"] == "Avery Sample"
    assert (result["contact_email"] or None) == expected


def test_law_does_not_fall_back_to_page_order_or_legacy_maps(monkeypatch):
    row = {"source": "uiuc_faculty", "school": "uiuc", "source_type": "faculty_research",
           "pi_name": "Avery Sample", "url": URL, "department": "College of Law"}
    original = deepcopy(row)

    def forbidden(*_args, **_kwargs):
        pytest.fail("Generic profile scans cannot bind an assistant's address")

    monkeypatch.setattr(pi_enricher, "_fetch_soup", forbidden)
    assert pi_enricher.enrich_opportunities([row])["scraped"] == 0
    assert profile_email.harvest_emails([row], fetch=forbidden) == {}
    assert profile_email.apply_emails([row], {URL: "je1@illinois.edu"}) == 0
    assert email_backfill.apply_backfill([row], {URL: {"email": "je1@illinois.edu", "source": "legacy"}}) == 0
    assert row == original


def test_uiuc_art_school_inbox_does_not_block_a_person_named_art_elsewhere():
    assert is_unit_mailbox_email("ART@illinois.edu")
    assert not is_unit_mailbox_email("art@sample.edu")
    assert not is_unit_mailbox_email("art2@illinois.edu")
    card = BeautifulSoup("""<article><h2><a href="/people/avery">Avery Sample</a></h2>
        <a href="mailto:art@illinois.edu">Email</a></article>""", "html.parser").article
    assert not html._faa_card(card, html.FAA_UNITS[-1])["contact_email"]


def test_law_rejection_on_load_and_refresh_respects_owner_and_new_address():
    url = html.LAW_URL + "timothy-k-sendek/"
    row = {"id": "faculty-law-8f0454b9", "school": "uiuc", "source": "uiuc_faculty",
           "source_type": "faculty_research", "pi_name": "Timothy K. Sendek", "contact_email": "ched16@illinois.edu",
           "url": url, "source_url": url, "metadata": {"is_active": True, "email_source": "page_scan"}}
    other = [dict(row, pi_name="Jamie Example"), dict(row, contact_email="other@illinois.edu")]
    before = deepcopy(other)
    clean = _sanitize_opportunity(deepcopy(row))
    assert not verified_send_target(clean) and not clean.get("contact_email")
    assert apply_reviewed_faculty_profiles([row], lambda school: school == "uci", today=date(2026, 12, 22)) == 0
    assert apply_reviewed_faculty_profiles([row, *other], today=date(2026, 12, 22)) == 1
    assert row["metadata"]["identity_bound"] is False and row["metadata"]["is_active"] is True
    assert row["contact_email"] is None and other == before
    assert apply_reviewed_faculty_profiles([row], today=date(2026, 12, 22)) == 0


def test_law_repeated_merge_cannot_revive_assistant_address_or_memorial(tmp_path):
    def person(name, slug, email):
        row = html.normalize_faculty(
            {"name": name, "url": html.LAW_URL + slug + "/", "email": email, "title": "Professor"},
            html.LAW_CFG, keywords=["law"],
        )
        return {**row, "school": "uiuc"}

    def incoming():
        return [
            person("Timothy K. Sendek", "timothy-k-sendek", ""),
            person("Thomas S. Ulen", "thomas-s-ulen", "old@illinois.edu"),
            person("Avery Sample", "sample", "as1@illinois.edu"),
        ]

    previous = incoming()
    previous[0]["contact_email"] = "ched16@illinois.edu"
    path = tmp_path / "opportunities.json"
    path.write_text(json.dumps(previous), encoding="utf-8")
    ids = frozenset(row["id"] for row in previous)
    dates = set()
    for day in (22, 23):
        uiuc_faculty.merge_into_processed(incoming(), filepath=path, published_ids=ids, today=date(2026, 12, day))
        rows = {row["id"]: row for row in json.loads(path.read_text(encoding="utf-8"))}
        assert rows.keys() == ids
        professor, memorial, control = (rows[row["id"]] for row in previous)
        assert professor["metadata"]["is_active"] and not professor["contact_email"]
        assert not memorial["metadata"]["is_active"] and not memorial["contact_email"]
        dates.add(memorial["metadata"]["deactivated_at"])
        assert control["contact_email"] == "as1@illinois.edu"
    assert len(dates) == 1 and dates.pop()
