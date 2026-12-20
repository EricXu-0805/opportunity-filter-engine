"""A supplementary WP address must not choose the id of a joint appointment."""

import json

import pytest
from bs4 import BeautifulSoup

from backend.lib.contact_visibility import send_target_strength
from src.collectors import faculty_graph as fg
from src.collectors import pi_enricher, ucb_common
from src.collectors.schools import utexas_faculty as ut


def _dept(short):
    return next(d for d in ut.SCHOOL["departments"] if d["short"] == short)


def _card(short, email, name="Avery Sample", slug="avery-sample"):
    api = _dept(short)["api"]
    return {
        "link": api["base"] + f"/person/{slug}/" if slug else "",
        "title": {"rendered": name},
        **api["category_include"],
        "meta": {
            "cockrell_directory_position_title": "Professor",
            "cockrell_directory_contact_email": email,
        },
    }


def _stored(short, card, email=None):
    row = fg._normalize(ut.SCHOOL, _dept(short), {
        "name": card["title"]["rendered"], "url": card["link"], "email": email,
    })
    row["metadata"]["first_seen_at"] = "2026-01-01"
    return row


def _read(monkeypatch, tmp_path, feeds, stored):
    path = tmp_path / "opportunities.json"
    path.write_text(json.dumps(stored))
    monkeypatch.setattr(ucb_common, "PROCESSED_FILE", path)
    depts = [_dept(s) for s in feeds]
    answers = {d["api"]["base"] + "/wp-json/wp/v2/person?per_page=100&page=1": feeds[d["short"]]
               for d in depts}
    monkeypatch.setattr(fg, "_wp_get_json", lambda url: answers.get(url, []))
    ledger = {}
    with fg.run_start_ids(frozenset(r["id"] for r in stored)):
        rows = fg.fetch_and_normalize({**ut.SCHOOL, "departments": depts}, deep=True, unit_ledger=ledger)
    ut.merge_into_processed(rows)
    merged = json.loads(path.read_text())
    result = fg.collapse_same_person_faculty(merged, published_ids=frozenset(r["id"] for r in stored),
                                             archived=fg.duplicate_archive_stamps(stored))
    assert not result["archived_by_school"]
    return result["kept"], ledger


@pytest.mark.parametrize("short", ["CHEME", "AERO", "CAEE", "BME"])
def test_unique_address_on_a_stored_profile_is_filled_once(monkeypatch, tmp_path, short):
    card = _card(short, " Avery@Austin.UTexas.edu ")
    stored = _stored(short, card)
    rows = [stored]
    for _ in range(2):
        rows, ledger = _read(monkeypatch, tmp_path, {short: [card]}, rows)
        assert len(rows) == 1
        row = rows[0]
        assert row["id"] == stored["id"]
        assert row["contact_email"] == "avery@austin.utexas.edu"
        assert row["metadata"]["first_seen_at"] == "2026-01-01"
        assert row["metadata"]["faculty_title"] == "Professor"
        assert send_target_strength(row) == 1  # no fabricated verification stamp
        assert ledger[short.lower()]["observed_entity_ids"] == [stored["id"]]
        assert "@" not in json.dumps(ledger)


@pytest.mark.parametrize("order", [("BME", "ME"), ("ME", "BME")])
@pytest.mark.parametrize("second", ["avery@utexas.edu", "avery@other.utexas.edu"])
def test_sibling_seen_in_either_order_keeps_both_sightings(monkeypatch, tmp_path, order, second):
    cards = {"BME": _card("BME", "avery@utexas.edu"), "ME": _card("ME", second)}
    held = [_stored(short, card) for short, card in cards.items()]
    rows, ledger = _read(monkeypatch, tmp_path, {s: [cards[s]] for s in order}, held)
    assert {r["id"]: r["contact_email"] for r in rows} == {held[0]["id"]: None, held[1]["id"]: second}
    for row in held:
        assert ledger[row["id"].split("-")[2]]["observed_entity_ids"] == [row["id"]]


@pytest.mark.parametrize("active", [True, False])
def test_unread_sibling_reserves_its_login_even_if_archived(monkeypatch, tmp_path, active):
    card = _card("AERO", "avery@utexas.edu")
    other = _stored("ME", _card("ME", None), "avery@other.utexas.edu")
    other["metadata"]["is_active"] = active
    rows, _ = _read(monkeypatch, tmp_path, {"AERO": [card]}, [_stored("AERO", card), other])
    assert [r["contact_email"] for r in rows] == [None, "avery@other.utexas.edu"]


def test_two_supplementary_claims_do_not_compete_for_a_login(monkeypatch, tmp_path):
    feeds = {"CHEME": [_card("CHEME", "avery@utexas.edu")], "BME": [_card("BME", "avery@utexas.edu")]}
    stored = [_stored(s, cards[0]) for s, cards in feeds.items()]
    rows, _ = _read(monkeypatch, tmp_path, feeds, stored)
    assert [r["id"] for r in rows] == [r["id"] for r in stored]
    assert "avery@utexas.edu" not in json.dumps(rows)


@pytest.mark.parametrize("case", [
    "new", "changed_page", "changed_name", "no_profile", "archived", "rejected", "already_held",
    "unit", "placeholder", "external", "bad_address", "ambiguous", "same_url", "manual",
])
def test_backfill_requires_an_unambiguous_empty_stored_profile(monkeypatch, tmp_path, case):
    address = {
        "unit": "office@utexas.edu", "placeholder": "firstname.lastname@utexas.edu",
        "external": "avery@notutexas.edu", "bad_address": "avery@utexas.edu, another@utexas.edu",
    }.get(case, "avery@utexas.edu")
    card = _card("BME", address, slug="" if case == "no_profile" else "avery-sample")
    old = _stored("BME", card, "previous@utexas.edu" if case == "already_held" else None)
    if case == "changed_page":
        old["url"] += "other/"
    if case == "changed_name":
        old["pi_name"] = "Another Sample"
    if case == "archived":
        old["metadata"]["is_active"] = False
    if case == "manual":
        old["metadata"]["manually_reviewed"] = True
    if case == "rejected":
        old["metadata"]["identity_bound"] = False
    cards = [card]
    if case == "same_url":
        cards.append(_card("BME", "other@utexas.edu"))
    if case == "ambiguous":
        cards.append(_card("BME", "other@utexas.edu", slug="different"))
    rows, _ = _read(monkeypatch, tmp_path, {"BME": cards}, [] if case == "new" else [old])
    assert len(rows) == 1
    assert rows[0]["contact_email"] == old["contact_email"]
    assert address not in json.dumps(rows)


@pytest.mark.parametrize("reverse", [True, False])
def test_suppressed_namesake_cannot_lend_an_address_to_a_stored_profile(monkeypatch, tmp_path, reverse):
    holder = _card("CHEME", None, "Blake Example", "blake")
    namesake = _card("BME", "wrong@utexas.edu")
    namesake["link"] = holder["link"]
    own = _card("BME", None, slug="avery-second")
    stored = [_stored("CHEME", holder), _stored("BME", own)]
    cards = [namesake, own]
    rows, _ = _read(monkeypatch, tmp_path, {"CHEME": [holder], "BME": cards[::-1] if reverse else cards}, stored)
    assert [r["contact_email"] for r in rows] == [None, None]


def test_login_on_a_locally_skipped_card_is_reserved(monkeypatch, tmp_path):
    target = _card("BME", "avery@utexas.edu")
    first = _card("ME", None, "Blake Example", "blake")
    duplicate = _card("ME", "avery@utexas.edu", "Blake Example", "blake")
    rows, _ = _read(monkeypatch, tmp_path, {"BME": [target], "ME": [first, duplicate]},
                    [_stored("BME", target), _stored("ME", first)])
    assert [r["contact_email"] for r in rows] == [None, None]


def test_supplementary_card_without_a_profile_still_reserves_its_login(monkeypatch, tmp_path):
    target = _card("BME", "avery@utexas.edu")
    other = _card("CHEME", "avery@austin.utexas.edu", "Blake Example", slug="")
    rows, _ = _read(monkeypatch, tmp_path, {"BME": [target], "CHEME": [other]},
                    [_stored("BME", target), _stored("CHEME", other)])
    assert [r["contact_email"] for r in rows] == [None, None]


@pytest.mark.parametrize("review", [
    {"identity_bound": False},
    {"manually_reviewed": True},
    {"contact_source_url": "https://bme.utexas.edu/people/"},
])
def test_a_blank_contact_review_survives_listing_only_updates(monkeypatch, tmp_path, review):
    card = _card("BME", "avery@utexas.edu")
    old = _stored("BME", card)
    old["metadata"].update(review)
    rows = [old]
    for current in [_card("BME", None), card, card]:
        rows, _ = _read(monkeypatch, tmp_path, {"BME": [current]}, rows)
        assert not rows[0]["contact_email"]
        assert not send_target_strength(rows[0])
        assert rows[0]["metadata"]["faculty_title"] == "Professor"


@pytest.mark.parametrize("change", ["page", "login", "missing", "duplicate", "sibling", "archived_owner"])
def test_only_reconfirmed_supplements_survive_a_reread(monkeypatch, tmp_path, change):
    card = _card("BME", "avery@utexas.edu")
    rows, _ = _read(monkeypatch, tmp_path, {"BME": [card]}, [_stored("BME", card)])
    assert send_target_strength(rows[0]) == 1
    cards = [card]
    feeds = {"BME": cards}
    if change == "page":
        card["link"] += "different/"
    if change == "login":
        cards[0] = _card("BME", "other@utexas.edu")
    if change == "missing":
        cards[0] = _card("BME", None)
    if change == "duplicate":
        cards.append(_card("BME", "other@utexas.edu"))
    if change == "sibling":
        feeds["CHEME"] = [_card("CHEME", "avery@austin.utexas.edu", "Blake Other", "blake")]
    if change == "archived_owner":
        owner = _stored("ME", _card("ME", None, "Blake Other", "blake"), "avery@austin.utexas.edu")
        owner["metadata"]["is_active"] = False
        rows.append(owner)
    reread, _ = _read(monkeypatch, tmp_path, feeds, rows)
    current = next(r for r in reread if r["id"] == rows[0]["id"])
    assert not current["contact_email"]
    assert not send_target_strength(current)
    assert current["metadata"]["is_active"]
    assert current["metadata"]["first_seen_at"] == "2026-01-01"


def test_independent_address_is_not_a_supplement(monkeypatch, tmp_path):
    card = _card("BME", "avery@utexas.edu")
    old = _stored("BME", card, "avery@utexas.edu")
    rows, _ = _read(monkeypatch, tmp_path, {"BME": [card]}, [old])
    rows, _ = _read(monkeypatch, tmp_path, {"BME": [_card("BME", "other@utexas.edu")]}, rows)
    assert rows[0]["contact_email"] == "avery@utexas.edu"


def test_page_scan_cannot_overrule_a_supplement_decision(monkeypatch, tmp_path):
    monkeypatch.setattr(pi_enricher, "DELAY", 0)
    fetched = []

    def profile(url):
        fetched.append(url)
        return BeautifulSoup("<p>Contact: avery@utexas.edu</p>", "html.parser")

    monkeypatch.setattr(pi_enricher, "_fetch_soup", profile)
    card = _card("BME", "avery@utexas.edu")
    rows, _ = _read(monkeypatch, tmp_path, {"BME": [card]}, [_stored("BME", card)])
    rows, _ = _read(monkeypatch, tmp_path, {"BME": [_card("BME", None)]}, rows)
    for short in ("CHEME", "CAEE", "AERO"):
        rows.append(_stored(short, _card(short, None)))
    rows[1]["metadata"]["manually_reviewed"] = True
    control = _stored("ME", _card("ME", None))
    pi_enricher.enrich_opportunities(rows + [control])
    assert fetched == [control["url"]]
    assert all(not r["contact_email"] for r in rows)
    assert control["contact_email"] == "avery@utexas.edu"


def test_reviewed_replacement_is_no_longer_a_supplement(monkeypatch, tmp_path):
    card = _card("BME", "avery@utexas.edu")
    rows, _ = _read(monkeypatch, tmp_path, {"BME": [card]}, [_stored("BME", card)])
    rows[0]["contact_email"] = "reviewed@utexas.edu"
    rows[0]["metadata"]["manually_reviewed"] = True
    for _ in range(3):
        rows, _ = _read(monkeypatch, tmp_path, {"BME": [card]}, rows)
        assert rows[0]["contact_email"] == "reviewed@utexas.edu"


@pytest.mark.parametrize("changed", ["profile", "owner", "inactive", None])
def test_archived_supplement_is_never_revived_as_a_recipient(monkeypatch, tmp_path, changed):
    card = _card("BME", "avery@utexas.edu")
    rows, _ = _read(monkeypatch, tmp_path, {"BME": [card]}, [_stored("BME", card)])
    owner = _stored("ME", _card("ME", None, slug="different-page"), "avery@utexas.edu")
    rows[0]["metadata"].update(is_active=False, deactivation_reason="duplicate_of_live_record",
                               duplicate_of=owner["id"], deactivated_at="2026-01-04")
    if changed == "profile":
        card["link"] += "other/"
    if changed == "owner":
        owner["contact_email"] = "new@utexas.edu"
    if changed == "inactive":
        owner["metadata"]["is_active"] = False
    rows.append(owner)
    rows, _ = _read(monkeypatch, tmp_path, {"BME": [card]}, rows)
    assert not send_target_strength(rows[0])
    if changed:
        assert not rows[0]["contact_email"]
        # Losing an archive's join key must not make the formerly shared
        # address available to the next directory pass.
        for _ in range(2):
            rows, _ = _read(monkeypatch, tmp_path, {"BME": [card]}, rows)
            assert not rows[0]["contact_email"]
            assert not send_target_strength(rows[0])
    else:
        rows, _ = _read(monkeypatch, tmp_path, {"BME": [card]}, rows)
        assert rows[0]["metadata"]["duplicate_of"] == owner["id"]
        assert rows[0]["metadata"]["deactivated_at"] == "2026-01-04"
        assert not send_target_strength(rows[0])


@pytest.mark.parametrize("veto", [True, False])
def test_duplicate_cannot_override_a_review_or_move_a_supplement_to_another_id(veto):
    recipient = _stored("BME", _card("BME", None))
    other = _stored("ME", _card("ME", None), "avery@utexas.edu")
    other["keywords"] = ["Materials"]
    other["metadata"]["first_seen_at"] = "2026-01-02"
    if veto:
        recipient["metadata"].update(wp_backfill_blocked=True, identity_bound=False)
    else:
        other["metadata"]["email_source"] = fg.WP_BACKFILL_SOURCE
    result = fg.collapse_same_person_faculty([recipient, other], published_ids=frozenset([recipient["id"]]))
    assert result["kept"] == [recipient]
    assert not recipient["contact_email"]
    if veto:
        assert recipient["metadata"]["identity_bound"] is False


@pytest.mark.parametrize("review", [{"manually_reviewed": True}, {"identity_bound": False}])
@pytest.mark.parametrize("same_page", [True, False])
def test_unread_reviewed_contact_cannot_be_filled_by_a_sibling(monkeypatch, tmp_path, review, same_page):
    card = _card("BME", None)
    old = _stored("BME", card)
    old["metadata"].update(review)
    old["keywords"] = ["Materials"]
    other = _card("ME", "other@utexas.edu")
    if same_page:
        other["link"] = card["link"]
    rows, _ = _read(monkeypatch, tmp_path, {"BME": [], "ME": [other]}, [old])
    assert len(rows) == 1 and rows[0]["id"] == old["id"]
    assert not rows[0]["contact_email"]
    assert not send_target_strength(rows[0])
    assert review.items() <= rows[0]["metadata"].items()
