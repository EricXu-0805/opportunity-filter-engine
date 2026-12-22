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


@pytest.mark.parametrize("href", [
    URL, URL.rstrip("/"), "/faculty-research/faculty-profiles/sample/",
    "https://law.illinois.edu/faculty/faculty-profiles/sample",
])
def test_law_profile_variants_share_one_canonical_read(monkeypatch, href):
    listing = LISTING.replace(URL, href) + LISTING
    reads = []

    def fetch(url):
        reads.append(url)
        return BeautifulSoup(listing if url == html.LAW_URL else page(""), "html.parser")

    monkeypatch.setattr(html, "_fetch_soup", fetch)
    monkeypatch.setattr(html.time, "sleep", lambda *_: None)
    result, = html.fetch_law()
    assert reads == [html.LAW_URL, URL]
    assert result["url"] == result["source_url"] == URL


@pytest.mark.parametrize("href", [
    URL + "?bio=1", URL + "#other", URL + "extra/", URL.replace("https:", "http:"),
    URL.replace("edu/", "edu.example/"), URL.replace("faculty-research/", "another/"),
    URL.replace("sample/", "../"), "//example.org/faculty-profiles/sample/",
])
def test_law_skips_unexpected_links_before_reading_profiles(monkeypatch, href):
    def fetch(url):
        assert url == html.LAW_URL
        return BeautifulSoup(LISTING.replace(URL, href), "html.parser")

    monkeypatch.setattr(html, "_fetch_soup", fetch)
    assert html.fetch_law() == []


@pytest.mark.parametrize("ending", ["", "/?bio=1", "/extra/"])
def test_law_changed_listing_links_cannot_revive_reviewed_contacts(monkeypatch, tmp_path, ending):
    people = [
        ("Timothy K. Sendek", "timothy-k-sendek", "ched16@illinois.edu"),
        ("Thomas S. Ulen", "thomas-s-ulen", "old@illinois.edu"),
    ]
    stored = []
    listing = ""
    for name, slug, email in people:
        person = {"name": name, "url": html.LAW_URL + slug + "/", "email": email, "title": "Professor"}
        stored.append({**html.normalize_faculty(person, html.LAW_CFG, keywords=["law"]), "school": "uiuc"})
        listing += LISTING.replace(URL, html.LAW_URL + slug + ending).replace("Avery Sample", name)
    path = tmp_path / "stored.json"
    path.write_text(json.dumps(stored), encoding="utf-8")
    monkeypatch.setattr(html, "_fetch_soup", lambda url: BeautifulSoup(listing, "html.parser")
                        if url == html.LAW_URL else None)
    monkeypatch.setattr(html.time, "sleep", lambda *_: None)
    for day in (22, 23):
        uiuc_faculty.merge_into_processed(html.fetch_law(), filepath=path, today=date(2026, 12, day))
        professor, memorial = json.loads(path.read_text(encoding="utf-8"))
        assert not professor["contact_email"] and professor["metadata"]["is_active"]
        assert not memorial["contact_email"] and not memorial["metadata"]["is_active"]
        assert [professor["url"], memorial["url"]] == [row["url"] for row in stored]


@pytest.mark.parametrize(("content", "previous", "expected"), [
    (page('<a href="mailto:as1@lawfirm.example">Email</a>'), "je1@illinois.edu", None),
    (page('<a href="mailto:as1@lawfirm.example">Email</a>'), "as1@lawfirm.example", "as1@lawfirm.example"),
    (page('<a href="mailto:je1@illinois.edu">Email</a>'), "je1@illinois.edu", None),
    (page('<a href="mailto:new@illinois.edu">Email</a>'), "je1@illinois.edu", "new@illinois.edu"),
    (None, "as1@illinois.edu", "as1@illinois.edu"),
])
def test_law_merge_distinguishes_an_assistant_from_a_missing_page(monkeypatch, tmp_path, content, previous, expected):
    person = {"name": "Avery Sample", "url": URL, "email": previous, "title": "Professor"}
    stored = {**html.normalize_faculty(person, html.LAW_CFG, keywords=["law"]), "school": "uiuc"}
    path = tmp_path / "stored.json"
    path.write_text(json.dumps([stored]), encoding="utf-8")
    monkeypatch.setattr(html, "_fetch_soup", lambda url: BeautifulSoup(LISTING, "html.parser")
                        if url == html.LAW_URL else BeautifulSoup(content, "html.parser") if content else None)
    for _ in range(2):
        uiuc_faculty.merge_into_processed(html.fetch_law(), filepath=path)
        merged, = json.loads(path.read_text(encoding="utf-8"))
        assert merged["contact_email"] == expected
        if expected is None:
            assert not verified_send_target(merged)
            assert previous not in json.dumps(merged)


def test_law_same_name_on_a_different_profile_does_not_inherit_old_address(tmp_path):
    def row(url, email):
        person = {"name": "Avery Sample", "url": url, "email": email, "title": "Professor"}
        return {**html.normalize_faculty(person, html.LAW_CFG, keywords=["law"]), "school": "uiuc"}

    path = tmp_path / "stored.json"
    path.write_text(json.dumps([row(URL, "old@illinois.edu")]), encoding="utf-8")
    another = html.LAW_URL + "another/"
    for email in (None, "new@illinois.edu"):
        uiuc_faculty.merge_into_processed([row(another, email)], filepath=path)
        merged, = json.loads(path.read_text(encoding="utf-8"))
        assert merged["url"] == another and merged["contact_email"] == email
