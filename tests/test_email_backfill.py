"""Tests for the school-specific email backfill routes (Stanford constructed
SUNet + Princeton Wayback). All network is monkeypatched; the value under test
is the accuracy gating — the displayName gate on the Stanford CAP route, the
personal-email picker on Wayback snapshots, provenance stamping on apply, and
the carry-forward of the provenance flag across re-scrapes.
"""
import json
from copy import deepcopy
from datetime import date

import pytest
from bs4 import BeautifulSoup

from src.collectors import email_backfill as eb
from src.collectors import profile_email as pe


class _Resp:
    def __init__(self, status=200, text="", payload=None):
        self.status_code = status
        self.text = text
        self._payload = payload

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def test_stanford_constructs_from_uid_with_name_gate(monkeypatch):
    def _fake_get(url, **kw):
        if url == "https://profiles.stanford.edu/adam-boies":
            return _Resp(text='src="proxy/api/cap/profiles/333038/resources/profilephoto"')
        if url.endswith("/cap/profiles/333038"):
            return _Resp(payload={"data": {"uid": "aboies", "displayName": "Adam Boies",
                                           "email": None}})
        return _Resp(status=404)
    monkeypatch.setattr(eb, "_get", _fake_get)
    out = eb.stanford_email_for("Adam Boies", "https://me.stanford.edu/people/adam-boies")
    assert out == {"email": "aboies@stanford.edu", "uid": "aboies",
                   "display_name": "Adam Boies", "source": "constructed_sunetid"}


def test_stanford_rejects_wrong_person_slug_collision(monkeypatch):
    # A dept slug resolving to a DIFFERENT person's Stanford profile must be
    # rejected by the displayName gate — never construct someone else's address.
    def _fake_get(url, **kw):
        if "profiles.stanford.edu/j" in url and "cap" not in url:
            return _Resp(text='src="proxy/api/cap/profiles/111/resources/profilephoto"')
        if url.endswith("/cap/profiles/111"):
            return _Resp(payload={"data": {"uid": "jsmith2", "displayName": "Jane Smith"}})
        return _Resp(status=404)
    monkeypatch.setattr(eb, "_get", _fake_get)
    assert eb.stanford_email_for("John Smith", "https://me.stanford.edu/people/j-smith") is None
    assert eb.stanford_email_for("Jane Doe", "https://me.stanford.edu/people/j-doe") is None


def test_princeton_wayback_picks_personal_email(monkeypatch):
    def _fake_get(url, **kw):
        if "cdx" in url:
            return _Resp(payload=[["urlkey", "timestamp"],
                                  ["x", "20150101000000"],
                                  ["x", "20170916081638"],
                                  ["x", "20260218135600"]])
        if "20170916081638id_" in url:
            return _Resp(text='Contact: <a href="mailto:aizenman@Princeton.EDU">email</a> '
                              'or <a href="mailto:web@math.princeton.edu">webmaster</a>')
        return _Resp(status=404)
    monkeypatch.setattr(eb, "_get", _fake_get)
    monkeypatch.setattr(eb.time, "sleep", lambda s: None)
    out = eb.princeton_wayback_email_for(
        "Michael Aizenman", "https://phy.princeton.edu/people/michael-aizenman")
    assert out is not None
    assert out["email"] == "aizenman@princeton.edu"
    assert out["source"] == "wayback"


def test_princeton_wayback_rejects_webmaster_only_snapshot(monkeypatch):
    # Live smoke caught this: De Lellis' archived math page carries ONLY
    # www@math.princeton.edu (the webmaster) — the single-candidate fallback
    # must not adopt it as his address.
    def _fake_get(url, **kw):
        if "cdx" in url:
            return _Resp(payload=[["urlkey", "timestamp"], ["x", "20191215202856"]])
        return _Resp(text='<a href="mailto:www@math.princeton.edu">contact</a>')
    monkeypatch.setattr(eb, "_get", _fake_get)
    monkeypatch.setattr(eb.time, "sleep", lambda s: None)
    assert eb.princeton_wayback_email_for(
        "Camillo De Lellis", "https://www.math.princeton.edu/people/camillo-de-lellis") is None


def test_princeton_wayback_no_email_in_snapshots(monkeypatch):
    def _fake_get(url, **kw):
        if "cdx" in url:
            return _Resp(payload=[["urlkey", "timestamp"], ["x", "20240101000000"]])
        return _Resp(text="redesigned page with no contact info")
    monkeypatch.setattr(eb, "_get", _fake_get)
    monkeypatch.setattr(eb.time, "sleep", lambda s: None)
    assert eb.princeton_wayback_email_for("Dmitry Abanin",
                                          "https://phy.princeton.edu/people/dmitry-abanin") is None


class TestUiucNetidConstruction:
    def test_constructs_modern_and_legacy_netids(self):
        ece = {"pi_name": "Rainer Engelken", "school": "uiuc", "source": "uiuc_faculty",
               "url": "https://ece.illinois.edu/about/directory/faculty/engelken"}
        legacy = {"pi_name": "Bruce Hajek", "school": "uiuc", "source": "uiuc_faculty",
                  "url": "https://ece.illinois.edu/about/directory/faculty/b-hajek"}
        cee = {"pi_name": "Imad Al-Qadi", "school": "uiuc", "source": "uiuc_faculty",
               "url": "https://cee.illinois.edu/directory/profile/alqadi"}
        assert eb.uiuc_netid_email_for(ece)["email"] == "engelken@illinois.edu"
        assert eb.uiuc_netid_email_for(legacy)["email"] == "b-hajek@illinois.edu"
        out = eb.uiuc_netid_email_for(cee)
        assert out == {"email": "alqadi@illinois.edu", "netid": "alqadi",
                       "source": "constructed_netid"}

    def test_rejects_name_slugs_and_foreign_hosts(self):
        # firstname-lastname slug (iSchool style) — 65% global accuracy is why
        # construction is gated to netid shapes; this must never construct.
        name_slug = {"pi_name": "Masooda Bashir", "school": "uiuc", "source": "uiuc_faculty",
                     "url": "https://ece.illinois.edu/about/directory/faculty/masooda-bashir"}
        other_host = {"pi_name": "Jessie Chin", "school": "uiuc", "source": "uiuc_faculty",
                      "url": "https://ischool.illinois.edu/people/jessie-chin"}
        long_slug = {"pi_name": "X", "school": "uiuc", "source": "uiuc_faculty",
                     "url": "https://ece.illinois.edu/about/directory/faculty/verylongslugname"}
        assert eb.uiuc_netid_email_for(name_slug) is None
        assert eb.uiuc_netid_email_for(other_host) is None
        assert eb.uiuc_netid_email_for(long_slug) is None

    def test_construct_uiuc_is_updates_only_and_stamps_provenance(self):
        opps = [
            {"pi_name": "Rainer Engelken", "school": "uiuc", "source": "uiuc_faculty",
             "url": "https://ece.illinois.edu/about/directory/faculty/engelken"},
            {"pi_name": "Klara Nahrstedt", "school": "uiuc", "source": "uiuc_faculty",
             "url": "https://ece.illinois.edu/about/directory/faculty/klara",
             "contact_email": "klara@illinois.edu"},
            {"pi_name": "Jane Doe", "school": "uw", "source": "uw_faculty",
             "url": "https://ece.illinois.edu/about/directory/faculty/jdoe"},
        ]
        n = eb.construct_uiuc(opps)
        assert n == 1
        assert opps[0]["contact_email"] == "engelken@illinois.edu"
        assert opps[0]["metadata"]["email_source"] == "constructed_netid"
        # existing email untouched, no provenance stamp added
        assert opps[1]["contact_email"] == "klara@illinois.edu"
        assert "email_source" not in (opps[1].get("metadata") or {})
        # non-uiuc record never constructed even on a matching host
        assert "contact_email" not in opps[2]


def test_apply_stamps_provenance_and_is_updates_only():
    opps = [
        {"pi_name": "A", "school": "stanford", "source": "stanford_faculty",
         "url": "https://me.stanford.edu/people/a"},
        {"pi_name": "B", "school": "stanford", "source": "stanford_faculty",
         "url": "https://me.stanford.edu/people/b", "contact_email": "existing@stanford.edu"},
    ]
    mapping = {
        "https://me.stanford.edu/people/a": {"email": "auid@stanford.edu",
                                             "source": "constructed_sunetid"},
        "https://me.stanford.edu/people/b": {"email": "nope@stanford.edu",
                                             "source": "constructed_sunetid"},
    }
    n = eb.apply_backfill(opps, mapping)
    assert n == 1
    assert opps[0]["contact_email"] == "auid@stanford.edu"
    assert opps[0]["metadata"]["email_source"] == "constructed_sunetid"
    assert opps[1]["contact_email"] == "existing@stanford.edu"
    assert "email_source" not in (opps[1].get("metadata") or {})


def test_harvest_checkpoints_misses_and_resumes(monkeypatch, tmp_path):
    opps = [
        {"pi_name": f"P{i} Roe", "school": "stanford", "source": "stanford_faculty",
         "url": f"https://me.stanford.edu/people/p{i}"}
        for i in range(3)
    ]
    ckpt = str(tmp_path / "st.json")
    monkeypatch.setattr(eb, "stanford_email_for", lambda *a, **k: None)
    monkeypatch.setattr(eb.time, "sleep", lambda s: None)
    assert eb.harvest(opps, "stanford", checkpoint_path=ckpt, throttle=0) == {}
    assert len(json.load(open(ckpt + ".misses"))) == 3

    calls = []
    monkeypatch.setattr(eb, "stanford_email_for", lambda *a, **k: calls.append(1))
    eb.harvest(opps, "stanford", checkpoint_path=ckpt, resume=True, throttle=0)
    assert calls == []


def test_carry_forward_keeps_email_source():
    from src.collectors.uiuc_faculty import _carry_forward_enrichment
    existing = {"contact_email": "aboies@stanford.edu", "keywords": ["nanoparticles"],
                "metadata": {"email_source": "constructed_sunetid"}}
    incoming = {"keywords": [], "metadata": {"last_seen_at": "2026-07-10"}}
    _carry_forward_enrichment(existing, incoming)
    assert incoming["contact_email"] == "aboies@stanford.edu"
    assert incoming["metadata"]["email_source"] == "constructed_sunetid"
    # a fresh scrape that carries its OWN email wins — no flag is stamped
    incoming2 = {"contact_email": "new@stanford.edu", "keywords": [], "metadata": {}}
    _carry_forward_enrichment(existing, incoming2)
    assert incoming2["contact_email"] == "new@stanford.edu"
    assert "email_source" not in incoming2["metadata"]


def test_carry_forward_does_not_resurrect_a_role_mailbox_for_a_person():
    from src.collectors.uiuc_faculty import _carry_forward_enrichment
    # UKy shipped a faculty member carrying the college's ciwebmanager@ box.
    # Her profile publishes no personal address, so every later harvest emits
    # None — and an unconditional carry re-installs the bad value forever, so
    # no scrape fix could ever dislodge it. Let it decay.
    incoming = {"pi_name": "Sarah Barriage", "metadata": {}}
    _carry_forward_enrichment({"contact_email": "ciwebmanager@uky.edu"}, incoming)
    assert incoming.get("contact_email") is None
    # A program record (no person named) legitimately IS reachable at a role
    # box — that carry must survive.
    prog = {"metadata": {}}
    _carry_forward_enrichment({"contact_email": "contact@research.usf.edu"}, prog)
    assert prog["contact_email"] == "contact@research.usf.edu"
    # And a real personal address still carries, which is what the carry exists for.
    person = {"pi_name": "Jane Doe", "metadata": {}}
    _carry_forward_enrichment({"contact_email": "jane@x.edu"}, person)
    assert person["contact_email"] == "jane@x.edu"


class TestUtexasDigitalMeasuresEmail:
    def _resp(self, name="Andres Almazan", email="andres.almazan@mccombs.utexas.edu"):
        class _R:
            status_code = 200
            def json(self):
                return {"items": [
                    {"data": {"records": [{"value":
                        f'<span>{name}</span><br />The University of Texas at Austin'
                        f'<br />Professor<br />Finance<br />'
                        f'<a href="mailto:{email}">{email}</a><br />CBA 6.322'}]}},
                    {"heading": {"value": "Research Expertise"}},
                ]}
        return _R()

    def _opp(self, name="Andres Almazan",
             url="https://www.mccombs.utexas.edu/faculty-and-research/faculty-directory/profile/?username=almazana"):
        return {"pi_name": name, "url": url, "school": "utexas",
                "source": "utexas_faculty"}

    def test_extracts_published_email(self, monkeypatch):
        monkeypatch.setattr(eb, "_get", lambda url, **kw: self._resp())
        found = eb.utexas_dm_email_for(self._opp())
        assert found["email"] == "andres.almazan@mccombs.utexas.edu"
        assert found["source"] == "digitalmeasures_profile"

    def test_wrong_person_block_rejected(self, monkeypatch):
        monkeypatch.setattr(eb, "_get", lambda url, **kw: self._resp(name="Jane Roe"))
        assert eb.utexas_dm_email_for(self._opp()) is None

    def test_non_mccombs_url_skipped_without_fetch(self, monkeypatch):
        def _boom(url, **kw):
            raise AssertionError("must not fetch")
        monkeypatch.setattr(eb, "_get", _boom)
        assert eb.utexas_dm_email_for(
            self._opp(url="https://www.cs.utexas.edu/people/faculty/jane")) is None

    def test_non_utexas_domain_email_rejected(self, monkeypatch):
        monkeypatch.setattr(
            eb, "_get",
            lambda url, **kw: self._resp(email="someone@gmail.com"))
        assert eb.utexas_dm_email_for(self._opp()) is None


@pytest.fixture
def protected_rows(monkeypatch):
    class ReviewDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 21)

    monkeypatch.setattr("src.normalizers.reviewed_faculty_profiles.date", ReviewDate)
    return [
        {"id": "faculty-cmu-lti-91ee2cae", "source_type": "faculty_research",
         "source": "cmu_faculty", "school": "cmu", "pi_name": "Alexander Hauptmann",
         "department": "Language Technologies Institute",
         "url": "https://lti.cs.cmu.edu/people/faculty/hauptmann-alexander.html",
         "metadata": {"is_active": True}},
        *[{"id": f"faculty-utexas-{short}-12345678", "school": "utexas", "source": "utexas_faculty",
           "source_type": "faculty_research", "pi_name": "Avery Sample",
           "url": f"https://{short}.utexas.edu/person/avery-sample/",
           "source_url": f"https://{short}.utexas.edu/bio/avery-sample/"}
          for short in ("cheme", "aero", "caee", "bme")],
    ]


def test_manual_harvest_skips_reviewed_memorial_and_roster_only_units(protected_rows, monkeypatch):
    control = {**protected_rows[-1], "id": "faculty-utexas-me-12345678",
               "source_url": "https://me.utexas.edu/person/sample/"}
    calls = []

    def fetch(url):
        calls.append(url)
        return BeautifulSoup('<a href="mailto:sample@utexas.edu">Email</a>', "html.parser")

    mapping = pe.harvest_emails([*protected_rows, control], fetch=fetch, sample=1)
    assert calls == [control["source_url"]]
    assert mapping == {control["source_url"]: "sample@utexas.edu"}
    monkeypatch.setitem(eb._SCHOOL_FNS, "utexas", lambda o: pytest.fail("unexpected lookup"))
    assert eb.harvest(protected_rows, "utexas", throttle=0) == {}


@pytest.mark.parametrize("profile", [True, False])
def test_old_maps_cannot_fill_protected_records_even_with_a_shared_url(protected_rows, profile):
    # Check at apply time: a map may predate a review or come from a different run.
    control = {**protected_rows[-1], "id": "faculty-utexas-me-12345678", "metadata": {}}
    before = deepcopy(protected_rows)
    mapping = {o["source_url"] if profile and "source_url" in o else o["url"]:
               ("sample@utexas.edu" if profile else {"source": "legacy", "email": "sample@utexas.edu"})
               for o in protected_rows}
    apply = pe.apply_emails if profile else eb.apply_backfill
    assert apply([*protected_rows, control], mapping) == 1
    assert protected_rows == before
    assert control["contact_email"] == "sample@utexas.edu"


@pytest.mark.parametrize("profile", [True, False])
def test_resume_drops_only_protected_urls_before_rewriting_checkpoint(protected_rows, profile, tmp_path):
    path = tmp_path / "emails.json"
    value = "sample@utexas.edu" if profile else {"source": "legacy", "email": "sample@utexas.edu"}
    keep = {"https://example.edu/other": value}
    stale = {(r.get("source_url") or r["url"]) if profile else r["url"]: value for r in protected_rows}
    path.write_text(json.dumps({**keep, **stale}))
    if profile:
        result = pe.harvest_emails(protected_rows, checkpoint_path=str(path), resume=True,
                                   fetch=lambda _: pytest.fail("unexpected profile fetch"))
    else:
        result = eb.harvest(protected_rows, "utexas", checkpoint_path=str(path), resume=True, throttle=0)
    assert result == json.loads(path.read_text()) == keep


@pytest.mark.parametrize("review", [
    {"is_active": False}, {"identity_bound": False}, {"manually_reviewed": True},
    {"reference_only": True}, {"wp_backfill_blocked": True}, {"source_snapshot": {}},
])
def test_other_manual_backfills_respect_existing_vetoes(review):
    row = {"source_type": "faculty_research", "source": "uiuc_faculty", "school": "uiuc",
           "url": "https://ece.illinois.edu/about/directory/faculty/sampl", "pi_name": "Avery Sample",
           "metadata": review}
    before = deepcopy(row)
    assert eb.construct_uiuc([row]) == 0
    assert pe.apply_emails([row], {row["url"]: "sample@illinois.edu"}) == 0
    assert row == before


@pytest.mark.parametrize("kind", [{"source_type": "internship"}, {}])
def test_school_backfill_does_not_copy_a_profile_address_onto_a_program(kind):
    program = {**kind, "source": "listing", "pi_name": "Avery Sample", "url": "https://example.edu/shared"}
    before = deepcopy(program)
    assert eb.apply_backfill([program], {program["url"]: {"source": "legacy", "email": "sample@example.edu"}}) == 0
    assert program == before


@pytest.mark.parametrize("profile", [True, False])
@pytest.mark.parametrize("other", [
    {"pi_name": "Blake Other", "metadata": {"is_active": False}},
    {"pi_name": "Blake Other", "contact_email": "blake@example.edu"},
    {"school": "other", "source": "other_faculty"},
    {"pi_name": "Blake Other", "url": "https://example.edu/people/#blake"},
])
def test_url_map_never_supplies_two_different_faculty_identities(profile, other, monkeypatch, tmp_path):
    url = "https://example.edu/people/"
    first = {"school": "stanford", "source": "stanford_faculty", "source_type": "faculty_research",
             "pi_name": "Avery Sample", "url": url}
    rows = [first, {**first, **other}]
    before = deepcopy(rows)
    value = "avery@example.edu" if profile else {"source": "legacy", "email": "avery@example.edu"}
    path = tmp_path / "previous.json"
    mapping = {row["url"]: value for row in rows}
    path.write_text(json.dumps(mapping))
    apply = pe.apply_emails if profile else eb.apply_backfill
    assert apply(rows, mapping) == 0
    assert rows == before

    def forbidden(*args):
        pytest.fail("a shared directory cannot supply an individual email")

    monkeypatch.setitem(eb._SCHOOL_FNS, "stanford", forbidden)
    for resume in (True, False):
        options = dict(sample=1, checkpoint_path=str(path), resume=resume, throttle=0)
        if profile:
            result = pe.harvest_emails(rows, schools=["stanford"], fetch=forbidden, **options)
        else:
            result = eb.harvest(rows, "stanford", **options)
        assert result == json.loads(path.read_text()) == {}


def test_person_specific_queries_on_the_same_path_do_not_collide():
    rows = [{"source_type": "faculty_research", "school": "utexas", "pi_name": name,
             "url": f"https://example.edu/people/?username={user}#bio"}
            for name, user in (("Avery Sample", "avery"), ("Blake Other", "blake"))]
    assert pe.apply_emails(rows, {rows[0]["url"]: "avery@example.edu"}) == 1
    assert rows[0]["contact_email"] == "avery@example.edu"
    assert "contact_email" not in rows[1]


@pytest.mark.parametrize("found", [True, False])
def test_named_checkpoint_rechecks_a_reassigned_url(monkeypatch, tmp_path, found):
    url = "https://me.stanford.edu/people/current"
    row = {"source": "stanford_faculty", "school": "stanford", "pi_name": "Avery Sample", "url": url}
    other = {**row, "url": url + "-other", "pi_name": "Blake Other"}
    old = {"display_name": "Blake Other", "source": "constructed_sunetid", "email": "blake@stanford.edu"}
    fresh = {"display_name": "Avery Sample", "source": "constructed_sunetid", "email": "avery@stanford.edu"}
    mapping = {url: old, other["url"]: old}
    assert eb.apply_backfill([row], mapping) == 0
    assert "contact_email" not in row
    path = tmp_path / "emails.json"
    path.write_text(json.dumps(mapping))
    calls = []

    def lookup(record):
        calls.append(record["url"])
        return fresh if found else None

    monkeypatch.setitem(eb._SCHOOL_FNS, "stanford", lookup)
    result = eb.harvest([row, other], "stanford", checkpoint_path=str(path), resume=True, throttle=0)
    assert calls == [url]
    expected = {other["url"]: old}
    if found:
        expected[url] = fresh
    assert result == json.loads(path.read_text()) == expected
    assert eb.apply_backfill([row, other], result) == len(expected)
    assert row.get("contact_email") == (fresh["email"] if found else None)


def test_incomplete_manual_maps_never_write_a_partial_contact():
    row = {"source_type": "faculty_research", "pi_name": "Avery Sample"}
    assert pe.apply_emails([row], {None: "avery@example.edu"}) == 0
    row["url"] = "https://example.edu/avery"
    before = deepcopy(row)
    assert eb.apply_backfill([row], {row["url"]: {"email": "avery@example.edu"}}) == 0
    assert row == before
