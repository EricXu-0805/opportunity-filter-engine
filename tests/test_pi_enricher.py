"""Tests for the PI / contact-email enricher's school-domain generalization.

Every school's faculty must get email recovery on ITS OWN institutional
domain(s) — the machinery was UIUC-gated (illinois.edu hardcoded), leaving the
other schools with zero recovery. The network (_fetch_soup) is monkeypatched.
"""

import pytest
from bs4 import BeautifulSoup

from src.collectors import pi_enricher
from src.collectors.pi_enricher import (
    SCHOOL_EMAIL_DOMAINS,
    _email_re,
    _extract_contact_from_generic_page,
    _school_domains,
    enrich_opportunities,
)


def test_school_domains_from_stamped_school_field():
    assert _school_domains({"school": "stanford"}) == ("stanford.edu",)
    assert _school_domains({"school": "uw"}) == ("washington.edu", "uw.edu")


def test_school_domains_falls_back_to_source_registry():
    # Fresh records aren't school-stamped until apply_school_audience runs
    # AFTER the enricher; the source registry must fill the gap.
    assert _school_domains({"source": "gatech_faculty"}) == ("gatech.edu",)
    assert _school_domains({"source": "ucb_eecs_faculty"}) == ("berkeley.edu",)


def test_school_domains_default_for_national_records():
    # SRO/REU records (school=None) keep the historical UIUC-only scope.
    assert _school_domains({"source": "uiuc_sro"}) == ("illinois.edu",)
    assert _school_domains({"source": "nsf_reu"}) == ("illinois.edu",)
    assert _school_domains({}) == ("illinois.edu",)


def test_every_registered_school_has_email_domains():
    from src.collectors.schools import SCHOOL_CONFIGS

    slugs = {cfg["school_slug"] for cfg in SCHOOL_CONFIGS} | {"uiuc", "ucb"}
    missing = slugs - set(SCHOOL_EMAIL_DOMAINS)
    assert not missing, f"schools without email-recovery domains: {missing}"


def test_email_re_matches_subdomains_never_lookalikes():
    pat = _email_re(("utexas.edu", "illinois.edu"))
    assert pat.findall("contact jdoe@austin.utexas.edu or x") == ["jdoe@austin.utexas.edu"]
    assert pat.findall("jdoe@utexas.edu") == ["jdoe@utexas.edu"]
    assert pat.findall("x@myillinois.edu spam@notutexas.edu") == []


def test_generic_page_extracts_own_school_email_only():
    soup = BeautifulSoup(
        "<p>Prof. Jane Roe — jroe@cs.stanford.edu (assistant: bob@gmail.com, "
        "peer: pal@illinois.edu)</p>", "html.parser")
    info = _extract_contact_from_generic_page(soup, ("stanford.edu",))
    assert info["contact_email"] == "jroe@cs.stanford.edu"


def _fac(source, url, school=None):
    opp = {"source": source, "source_type": "faculty_research",
           "pi_name": "Jane Roe", "url": url}
    if school:
        opp["school"] = school
    return opp


def _stub_page(monkeypatch, html):
    fetched = []

    def fake(url):
        fetched.append(url)
        return BeautifulSoup(html, "html.parser")

    monkeypatch.setattr(pi_enricher, "_fetch_soup", fake)
    monkeypatch.setattr(pi_enricher, "DELAY", 0)
    return fetched


def test_enrich_recovers_email_for_non_uiuc_faculty(monkeypatch):
    fetched = _stub_page(monkeypatch, "<p>Contact: jroe@wisc.edu</p>")
    opps = [_fac("wisc_faculty", "https://cs.wisc.edu/people/jane-roe")]
    stats = enrich_opportunities(opps)
    assert fetched == ["https://cs.wisc.edu/people/jane-roe"]
    assert stats["enriched"] == 1
    assert opps[0]["contact_email"] == "jroe@wisc.edu"


def test_enrich_never_scrapes_off_school_urls(monkeypatch):
    fetched = _stub_page(monkeypatch, "<p>jroe@stanford.edu</p>")
    opps = [_fac("stanford_faculty", "https://scholar.google.com/jane-roe")]
    stats = enrich_opportunities(opps)
    assert fetched == []
    assert stats["scraped"] == 0
    assert opps[0].get("contact_email") is None


def test_enrich_respects_scrape_budget(monkeypatch):
    fetched = _stub_page(monkeypatch, "<p>no email here</p>")
    opps = [
        _fac("uw_faculty", "https://ece.uw.edu/people/a"),
        _fac("uw_faculty", "https://ece.uw.edu/people/b"),
        _fac("uw_faculty", "https://ece.uw.edu/people/c"),
    ]
    stats = enrich_opportunities(opps, max_scrapes=2)
    assert len(fetched) == 2
    assert stats["scraped"] == 2
    assert stats["skipped_budget"] == 1


def test_enrich_fetches_nothing_after_the_deadline(monkeypatch):
    """The pass runs after every source, so the deadline is often gone by the
    time it starts; on 2026-10-01 it fetched past it until the job was killed."""
    fetched = _stub_page(monkeypatch, "<p>no email here</p>")
    opps = [
        _fac("uw_faculty", "https://ece.uw.edu/people/a"),
        _fac("uw_faculty", "https://ece.uw.edu/people/b"),
    ]
    stats = enrich_opportunities(opps, max_scrapes=1000, deadline=0.0)
    assert fetched == []
    assert stats["scraped"] == 0
    assert stats["skipped_deadline"] == 2


def test_enrich_fetches_normally_before_the_deadline(monkeypatch):
    import time

    fetched = _stub_page(monkeypatch, "<p>no email here</p>")
    opps = [_fac("uw_faculty", "https://ece.uw.edu/people/a")]
    stats = enrich_opportunities(opps, deadline=time.monotonic() + 3600)
    assert len(fetched) == 1
    assert stats["skipped_deadline"] == 0


def test_records_behind_a_rejected_certificate_skip_the_fetch_and_the_delay(monkeypatch):
    """On 2026-10-01 this pass fetched 54 www.math.ucla.edu profiles whose
    certificate failed verification, 2 s apart (DELAY follows every scrape),
    and each took a slot of the 1,000-scrape budget."""
    from src.collectors import ucb_common
    from tests.test_ucb_common import rejected_certificate

    calls: list[str] = []

    def fake_get(url, **kwargs):
        calls.append(url)
        raise rejected_certificate(url)

    slept: list[float] = []
    monkeypatch.setattr(pi_enricher.requests, "get", fake_get)
    monkeypatch.setattr(pi_enricher.time, "sleep", lambda s: slept.append(s))
    opps = [_fac("ucla_faculty", f"https://www.math.ucla.edu/people/ladder/p{i}", school="ucla")
            for i in range(5)]
    ucb_common.reset_certificate_circuit()
    try:
        stats = enrich_opportunities(opps, max_scrapes=3)
        report = ucb_common.rejected_certificate_report()
    finally:
        ucb_common.reset_certificate_circuit()

    assert calls == [opps[0]["url"]]
    assert slept == [pi_enricher.DELAY]
    assert (stats["scraped"], stats["skipped_certificate"], stats["skipped_budget"]) == (1, 4, 0)
    assert report == {"hosts": {"www.math.ucla.edu": 4}, "skipped": 4}


def test_a_host_with_a_stated_crawl_delay_is_left_to_the_unit_that_reads_it(monkeypatch):
    """The pass asks for a page every two seconds. A profile on a host whose
    robots.txt asks for more is read by its unit, at the host's pace."""
    calls: list[str] = []

    def fake_get(url, **kwargs):
        calls.append(url)
        raise pi_enricher.requests.ConnectionError("down")

    monkeypatch.setattr(pi_enricher.requests, "get", fake_get)
    monkeypatch.setattr(pi_enricher.time, "sleep", lambda s: None)
    opps = [_fac("tamu_faculty", f"https://{host}/directory/sample-person/", school="tamu")
            for host in ("www.arch.tamu.edu", "mays.tamu.edu", "pvfa.tamu.edu", "bush.tamu.edu")]
    stats = enrich_opportunities(opps)
    assert calls == [opps[3]["url"]]
    assert (stats["scraped"], stats["skipped_crawl_delay"]) == (1, 3)


def test_a_page_its_hosts_robots_txt_shuts_out_is_not_asked_for(monkeypatch):
    from src.collectors import ucb_common

    calls: list[str] = []

    def fake_get(url, **kwargs):
        calls.append(url)
        raise pi_enricher.requests.ConnectionError("down")

    monkeypatch.setattr(pi_enricher.requests, "get", fake_get)
    monkeypatch.setattr(pi_enricher.time, "sleep", lambda s: None)
    monkeypatch.setitem(ucb_common.ROBOTS_RULES, "bush.tamu.edu", {"disallow": ("/people/",)})
    opps = [_fac("tamu_faculty", f"https://bush.tamu.edu/{path}/sample-person/", school="tamu")
            for path in ("people", "directory")]
    stats = enrich_opportunities(opps)
    assert calls == [opps[1]["url"]]
    assert (stats["scraped"], stats["skipped_robots"]) == (1, 1)


@pytest.mark.parametrize(("source", "directory"), [
    ("colby_faculty", "https://www.colby.edu/people/people-directory"),
    ("haverford_faculty", "https://www.haverford.edu/users"),
])
def test_repeated_distinct_profile_refusals_defer_only_that_directory_for_this_run(monkeypatch, source, directory):
    from requests import Response

    calls = []
    monkeypatch.setattr(pi_enricher, "_contact_probe_phase", lambda: 0)
    responses = iter([403, 403, 200, 403, 403, 403, 403, 200, 200])

    def get(url, **kwargs):
        calls.append(url)
        response = Response()
        response.url = url
        response.status_code = next(responses)
        response._content = b"<p>Faculty profile</p>"
        return response

    monkeypatch.setattr(pi_enricher.requests, "get", get)
    monkeypatch.setattr(pi_enricher, "DELAY", 0)
    urls = [f"{directory}/{name}/" for name in ("a", "b", "c", "d", "d", "e", "f", "g")]
    other = directory.rsplit("/", 1)[0] + "/department/contact"
    rows = [_fac(source, url) for url in [*urls, other]]
    stats = enrich_opportunities(rows, max_scrapes=8)
    assert calls == [*urls[:7], other]
    assert (stats["scraped"], stats["skipped_forbidden"], stats["skipped_budget"]) == (8, 1, 0)
    assert all("contact_email" not in row for row in rows)
    assert enrich_opportunities([rows[-2]])["skipped_forbidden"] == 0
    assert calls[-1] == urls[-1]


def test_partially_recovered_directory_reaches_even_its_last_profile(monkeypatch):
    from requests import Response

    rows = [_fac("colby_faculty", f"https://www.colby.edu/people/people-directory/person-{i}/") for i in range(15)]
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        response = Response()
        response.url = url
        response.status_code = 200 if url == rows[-1]["url"] else 403
        response._content = b"<p>example@colby.edu</p>"
        return response

    monkeypatch.setattr(pi_enricher.requests, "get", get)
    monkeypatch.setattr(pi_enricher, "DELAY", 0)
    for phase in range(4):
        monkeypatch.setattr(pi_enricher, "_contact_probe_phase", lambda phase=phase: phase)
        stats = enrich_opportunities(rows)
        assert stats["skipped_forbidden"] > 0
    assert set(calls) == {row["url"] for row in rows}
    assert rows[-1]["contact_email"] == "example@colby.edu"
    assert all(not row.get("contact_email") for row in rows[:-1])


def test_a_directory_that_is_sampled_stays_sampled_when_its_refusal_is_a_challenge(monkeypatch):
    monkeypatch.setattr(pi_enricher, "_contact_probe_phase", lambda: 1)
    asked = _answers(monkeypatch, lambda url: (403, {"cf-mitigated": "challenge"}, b""))
    rows = [_fac("colby_faculty", f"https://www.colby.edu/people/people-directory/person-{i}/") for i in range(12)]
    assert enrich_opportunities(rows)["skipped_forbidden"] == 7
    assert asked == [rows[i]["url"] for i in (0, 1, 2, 5, 9)]


def _answers(monkeypatch, answer):
    """The contact step's own requests, each answered with ``answer(url)``: a status, headers, a body and,
    where the page sent the request on, the address that answered."""
    from requests import Response

    asked = []

    def get(url, **kwargs):
        asked.append(url)
        response = Response()
        response.status_code, headers, response._content, *moved = answer(url)
        response.url = moved[0] if moved else url
        response.headers.update(headers)
        return response

    monkeypatch.setattr(pi_enricher.requests, "get", get)
    monkeypatch.setattr(pi_enricher, "DELAY", 0)
    return asked


@pytest.mark.parametrize("answer, asked_for", [
    # www.amherst.edu gave the first to 273 pages on 2026-12-28.
    ((405, {"x-amzn-waf-action": "captcha"}, b"<title>Human Verification</title>"), 3),
    ((202, {"x-amzn-waf-action": "challenge"}, b""), 3),
    ((403, {"cf-mitigated": "challenge"}, b""), 3),
    ((200, {}, b"<title>Just a moment...</title>"), 3),
    # These can be one page's own answer.
    ((403, {}, b"Forbidden"), 5),
    ((404, {}, b"Not found"), 5),
    # A page that is served can load Cloudflare's script.
    ((200, {}, b"<script src='/cdn-cgi/challenge-platform/scripts/jsd/main.js'></script><p>Faculty</p>"), 5),
], ids=["aws-waf 405", "aws-waf 202", "cloudflare 403", "challenge page", "bare 403", "dead link", "script"])
def test_a_site_that_challenges_is_not_asked_for_its_other_pages(monkeypatch, answer, asked_for):
    site = "https://www.amherst.edu/people/facstaff/"
    asked = _answers(monkeypatch, lambda url: answer if url.startswith(site) else (200, {}, b"<p>roe@amherst.edu</p>"))
    rows = [_fac("amherst_faculty", site + name) for name in "abcde"]
    elsewhere = _fac("amherst_faculty", "https://roelab.sites.amherst.edu/")
    stats = enrich_opportunities([*rows, elsewhere], max_scrapes=6)
    assert asked == [row["url"] for row in rows[:asked_for]] + [elsewhere["url"]], "another host is its own question"
    assert (stats["scraped"], stats["skipped_forbidden"], stats["skipped_budget"]) == (asked_for + 1, 5 - asked_for, 0)
    assert elsewhere["contact_email"] == "roe@amherst.edu" and not any(row.get("contact_email") for row in rows)


def test_a_site_that_challenges_some_pages_is_read_to_its_end(monkeypatch):
    """Two challenges in a row at most, among pages that are served."""
    site = "https://www.amherst.edu/people/facstaff/"
    asked = _answers(monkeypatch, lambda url: (405, {"x-amzn-waf-action": "captcha"}, b"") if url[-1] in "abdeg"
                     else (200, {}, f"<p>{url[-1]}roe@amherst.edu</p>".encode()))
    rows = [_fac("amherst_faculty", site + name) for name in "abcdefgh"]
    assert enrich_opportunities(rows)["skipped_forbidden"] == 0 and asked == [row["url"] for row in rows]
    assert [row["url"][-1] for row in rows if row.get("contact_email")] == ["c", "f", "h"]


def test_a_challenge_is_of_the_host_that_answered(monkeypatch):
    signs_in, serves = [f"https://www.amherst.edu/a{n}" for n in range(3)], "https://www.amherst.edu/b"
    login = "https://login.amherst.edu/"
    asked = _answers(monkeypatch, lambda url: (403, {"cf-mitigated": "challenge"}, b"", login + url[-2:]) if url in signs_in
                     else (200, {}, b"<p>roe@amherst.edu</p>"))
    rows = [_fac("amherst_faculty", url) for url in (*signs_in, serves, login + "c")]
    stats = enrich_opportunities(rows)
    assert asked == [*signs_in, serves] and rows[3]["contact_email"] == "roe@amherst.edu"
    assert stats["skipped_forbidden"] == 1


def test_a_challenge_to_another_step_says_nothing_of_this_one(monkeypatch):
    """www.amherst.edu served its rosters on the day it challenged this step."""
    from types import SimpleNamespace

    from src.collectors import ucb_common

    page = "https://www.amherst.edu/people/facstaff/jroe"
    asked = _answers(monkeypatch, lambda url: (200, {}, b"<p>roe@amherst.edu</p>"))
    ucb_common.remember_refusal(page, "challenge_page", challenge=True)
    for n in range(3):
        ucb_common.note_challenge("condition", SimpleNamespace(
            status_code=202, headers={"x-amzn-waf-action": "challenge"}, content=b"", url=page + str(n)))
    row = _fac("amherst_faculty", page)
    enrich_opportunities([row])
    assert asked == [page] and row["contact_email"] == "roe@amherst.edu"


def test_profile_fetch_completes_the_incommon_chain(monkeypatch):
    """Georgia Tech's department sites omit their InCommon intermediate.

    ucb_common.fetch_soup has repaired that chain for months; this enricher
    calls requests.get itself and inherited certifi's default, so every one
    of those hosts failed verification. The 2026-08-08 run logged 210 such
    failures across arch/planning/id/music/ic/bc/cse.gatech.edu alone.
    """
    from src.collectors.ucb_common import _ca_bundle

    seen: dict = {}

    def fake_get(url, **kwargs):
        seen.update(kwargs)
        raise RuntimeError("stop after capturing the request")

    monkeypatch.setattr(pi_enricher.requests, "get", fake_get)
    pi_enricher._fetch_soup("https://arch.gatech.edu/people/someone")

    assert seen.get("verify") == _ca_bundle()


def test_enrich_never_readdresses_a_tombstoned_record(monkeypatch):
    """`identity_bound: False` means the address was reviewed and rejected
    (clear_contact_claim nulls it). Scraping the page again put
    jiwon.kang@fsu.edu back next to that tombstone on the 09-21 and 09-28
    refreshes, and test_no_record_holds_an_address_and_a_tombstone failed
    each data PR after hours of scraping."""
    fetched = _stub_page(monkeypatch, "<p>Contact: jkang@fsu.edu</p>")
    opp = _fac("fsu_faculty", "https://stat.fsu.edu/person/jiwon-kang", school="fsu")
    opp["contact_email"] = None
    opp["metadata"] = {"identity_bound": False}
    stats = enrich_opportunities([opp])
    assert fetched == []
    assert opp["contact_email"] is None
    assert "email_source" not in opp["metadata"]
    assert stats["scraped"] == 0
    assert stats["skipped_tombstoned"] == 1
    assert stats["failed"] == 0


def test_enrich_never_readdresses_a_professor_listed_in_memoriam(monkeypatch):
    """uiuc_faculty retires a directory card listed under "In Memoriam" and
    drops its address. The profile page still shows the address, and this pass
    runs after the merge on every refresh, so it put the address back."""
    fetched = _stub_page(monkeypatch, "<p>Contact: person5@illinois.edu</p>")
    opp = _fac("uiuc_faculty", "https://psychology.illinois.edu/directory/profile/person5", school="uiuc")
    opp["contact_email"] = None
    opp["metadata"] = {"is_active": False, "deactivated_at": "2026-10-23",
                       "deactivation_reason": "listed_in_memoriam"}
    stats = enrich_opportunities([opp])
    assert fetched == []
    assert opp["contact_email"] is None
    assert "email_source" not in opp["metadata"]
    assert (stats["scraped"], stats["skipped_in_memoriam"], stats["failed"]) == (0, 1, 0)


@pytest.mark.parametrize("reason", ["duplicate_of_live_record", "absent_from_directory_rescrape"])
def test_enrich_spends_no_scrape_on_a_row_no_longer_active(monkeypatch, reason):
    """No student is offered an inactive row, so its page never takes a slot
    of the scrape budget from a live row still missing an address."""
    fetched = _stub_page(monkeypatch, "<p>no email here</p>")
    gone = _fac("uw_faculty", "https://ece.uw.edu/people/a")
    gone["metadata"] = {"is_active": False, "deactivated_at": "2026-11-06", "deactivation_reason": reason}
    live = _fac("uw_faculty", "https://ece.uw.edu/people/b")
    stats = enrich_opportunities([gone, live], max_scrapes=1)
    assert fetched == ["https://ece.uw.edu/people/b"]
    assert (stats["skipped_inactive"], stats["skipped_budget"], stats["scraped"]) == (1, 0, 1)
    assert gone.get("contact_email") is None



def test_enrich_names_no_pi_on_an_internship_listing(monkeypatch):
    """An internship row's "lab" is the company. On the national day, the
    only one whose pool holds these rows, the lab-title rule took the word
    before "Group" for a surname and stamped it; the next read of the list
    cleared it, so the value came and went every week."""
    fetched = _stub_page(monkeypatch, "<p>no email here</p>")
    listing = {"source": "simplify_internships", "source_type": "internship", "pi_name": None,
               "contact_email": None, "lab_or_program": "Example Analytics Group",
               "url": "https://jobs.example.com/posting/1", "metadata": {"is_active": True}}
    before = {**listing, "metadata": dict(listing["metadata"])}
    # The rule still names the lab of a research program.
    program = {"source": "nsf_reu", "source_type": "reu", "pi_name": None, "contact_email": None,
               "lab_or_program": "Example Analytics Group", "url": "", "metadata": {}}
    stats = enrich_opportunities([listing, program])
    assert listing == before
    assert fetched == []
    assert (stats["skipped_program"], stats["inferred_pi"]) == (1, 1)
    assert program["pi_name"] == "Example Analytics"
    assert program["metadata"]["inferred_fields"] == {"pi_name": "rule:lab_title_surname"}


def test_enrich_reads_no_address_or_pi_off_a_reference_page(monkeypatch):
    """A row kept as reference material (a guide or a directory page) names
    no one to write to, and the address on its page is the office that
    publishes it. A UIUC-only run, whose scrape budget reached such a row,
    scanned the page and stored that address, and the data-quality gate
    refused the run after two hours of scraping (2026-12-17)."""
    fetched = _stub_page(monkeypatch, "<p>Questions: asample@illinois.edu</p>")
    guide = {"source": "manual", "source_type": "uiuc_research", "school": "uiuc", "pi_name": None,
             "contact_email": None, "lab_or_program": "Example Analytics Group",
             "url": "https://dept.illinois.edu/research/undergraduate-research",
             "metadata": {"reference_only": True, "is_active": True}}
    before = {**guide, "metadata": dict(guide["metadata"])}
    # A posting's page on the same site still gives its row an address.
    posting = {**guide, "url": "https://dept.illinois.edu/research/openings", "lab_or_program": "",
               "metadata": {"is_active": True}}
    stats = enrich_opportunities([guide, posting])
    assert guide == before
    assert fetched == ["https://dept.illinois.edu/research/openings"]
    assert (stats["skipped_program"], stats["scraped"], stats["enriched"]) == (1, 1, 1)
    assert posting["contact_email"] == "asample@illinois.edu"
    assert posting["metadata"]["email_source"] == "page_scan"


def _listing_contact_field(inner):
    return BeautifulSoup(
        '<div class="field field--name-field-contact-email field--type-email field--label-inline">'
        '<div class="field__label">Contact Email(s)</div><div class="field__items">'
        f'<div class="field__item">{inner}</div></div></div>', "html.parser")


def test_a_listing_contact_address_typed_with_a_capital_is_kept_in_lower_case():
    """The listing's "Contact Email(s)" field links its address with mailto, so
    nothing on the page can be glued onto it. One typed "Avery.sampleton@" was
    stored as typed; the data-quality gate reads that shape as a label mashed
    onto an address, and the national refresh failed on it."""
    soup = _listing_contact_field(
        '<a href="mailto:Avery.sampleton@example.edu">Avery.sampleton@example.edu</a>')
    email = pi_enricher._extract_contact_from_sro(soup)["contact_email"]
    assert email == "avery.sampleton@example.edu"
    assert pi_enricher._is_likely_real_email(email)


@pytest.mark.parametrize("typed", ["lab555-0142@example.edu", "Avery2024-2025@example.edu"])
def test_a_linked_listing_address_the_gate_rejects_in_lower_case_too_is_not_stored(typed):
    """Lower case answers only the capital-letter rule. A linked address whose
    local part reads as a phone number fails the gate in lower case as well,
    and stored it would stop the refresh the same way."""
    soup = _listing_contact_field(f'<a href="mailto:{typed}">{typed}</a>')
    assert not pi_enricher._is_likely_real_email(typed.lower())
    assert "contact_email" not in pi_enricher._extract_contact_from_sro(soup)


def test_a_refused_listing_contact_address_is_not_replaced_by_another_on_the_page():
    """The page-wide scan is for a listing whose contact field names nobody.
    When the field named an address and it was refused, the next address on
    the page belongs to someone else."""
    housing = BeautifulSoup('<p>Housing: <a href="mailto:housing@example.edu">housing@example.edu</a></p>',
                            "html.parser")
    for inner in ('<a href="mailto:lab555-0142@example.edu">lab555-0142@example.edu</a>',
                  '<a href="mailto:lab555-0142@example.edu">Email the lab</a>',
                  '<a href="mailto:avery.sample@example.edu,blake.sample@example.edu">Email the lab</a>',
                  "Avery.sampleton@example.edu"):
        soup = _listing_contact_field(inner)
        soup.append(BeautifulSoup(str(housing), "html.parser"))
        assert "contact_email" not in pi_enricher._extract_contact_from_sro(soup, ("example.edu",))
    nobody = _listing_contact_field("See the program site")
    nobody.append(housing)
    assert pi_enricher._extract_contact_from_sro(nobody, ("example.edu",))["contact_email"] == "housing@example.edu"


@pytest.mark.parametrize("href", [
    "mailto:Avery.Sample@example.edu?subject=Summer%20position",
    "mailto: Avery.Sample@example.edu ",
])
def test_a_linked_listing_address_is_the_address_alone(href):
    soup = _listing_contact_field(f'<a href="{href}">Email the lab</a>')
    assert pi_enricher._extract_contact_from_sro(soup)["contact_email"] == "avery.sample@example.edu"


def test_an_accepted_listing_contact_address_is_not_replaced_by_one_earlier_on_the_page():
    soup = BeautifulSoup("<p>Housing: housing@example.edu</p>", "html.parser")
    soup.append(_listing_contact_field(
        '<a href="mailto:avery.sample@example.edu">avery.sample@example.edu</a>'))
    assert pi_enricher._extract_contact_from_sro(soup, ("example.edu",))["contact_email"] == "avery.sample@example.edu"


def test_a_second_listing_contact_address_is_read_when_the_first_is_refused():
    """The field is "Contact Email(s)", one item per address. With the first
    refused the page scan is off, so an address in the second was lost."""
    soup = _listing_contact_field(
        '<a href="mailto:lab555-0142@example.edu">lab555-0142@example.edu</a></div>'
        '<div class="field__item"><a href="mailto:Blake.Sample@example.edu">Blake.Sample@example.edu</a>')
    assert pi_enricher._extract_contact_from_sro(soup)["contact_email"] == "blake.sample@example.edu"


def test_a_listing_contact_address_without_a_link_is_stored_only_if_the_gate_accepts_it():
    """Text without a mailto link is read with a space between its elements, so
    a label beside the address is not glued onto it, and the address is judged
    like every other one the enricher reads off a page."""
    glued = _listing_contact_field("<strong>Coordinator</strong><span>avery.sample@example.edu</span>")
    assert pi_enricher._extract_contact_from_sro(glued)["contact_email"] == "avery.sample@example.edu"
    typed = _listing_contact_field("Avery.sampleton@example.edu")
    assert "contact_email" not in pi_enricher._extract_contact_from_sro(typed)


def test_a_generic_page_stores_no_labelled_address_the_gate_rejects():
    """The address after a "Contact" heading was the one address a generic page
    could give that skipped the corruption rule."""
    soup = BeautifulSoup("<h3>Contact</h3><p>Coordinatoravery.sample@example.org</p>", "html.parser")
    assert "contact_email" not in _extract_contact_from_generic_page(soup, ("example.edu",))
    plain = BeautifulSoup("<h3>Contact</h3><p>avery.sample@example.org</p>", "html.parser")
    assert _extract_contact_from_generic_page(plain, ("example.edu",))["contact_email"] == "avery.sample@example.org"


@pytest.mark.parametrize("second", [
    {"url": "https://cs.wisc.edu/people#blair", "metadata": {"is_active": False}},
    {"source_url": "https://cs.wisc.edu/people/#blair", "contact_email": "blair@wisc.edu"},
])
def test_enrich_skips_shared_faculty_page_before_spending_budget(monkeypatch, second):
    fetched = _stub_page(monkeypatch, "<p>Contact: sample@wisc.edu</p>")
    first = _fac("wisc_faculty", "https://cs.wisc.edu/people#jane")
    other = {**_fac("wisc_faculty", "https://cs.wisc.edu/blair"), "pi_name": "Blair Sample", **second}
    person = _fac("wisc_faculty", "https://cs.wisc.edu/people?person=jane")
    stats = enrich_opportunities([first, other, person], max_scrapes=1)
    assert fetched == [person["url"]]
    assert "contact_email" not in first
    assert person["contact_email"] == "sample@wisc.edu"
    assert stats["skipped_shared_page"] == 1
    assert stats["skipped_budget"] == 0


def test_limited_save_checks_all_owners_and_retains_unprocessed_rows(monkeypatch, tmp_path):
    import json

    path = tmp_path / "opportunities.json"
    monkeypatch.setattr(pi_enricher, "PROCESSED_FILE", path)
    fetched = _stub_page(monkeypatch, "<p>Contact: jroe@wisc.edu</p>")
    first = _fac("wisc_faculty", "https://cs.wisc.edu/people/jane")
    second = _fac("wisc_faculty", "https://cs.wisc.edu/directory#jane")
    outside = {**second, "pi_name": "Blair Sample", "url": "https://cs.wisc.edu/directory#blair"}
    tail = _fac("wisc_faculty", "https://cs.wisc.edu/other")
    rows = [first, second, outside, tail]
    path.write_text(json.dumps(rows))
    pi_enricher._cli(["--save", "--limit", "2"])
    saved = json.loads(path.read_text())
    assert len(saved) == len(rows) and saved[1:] == rows[1:]
    assert saved[0]["contact_email"] == "jroe@wisc.edu"
    assert fetched == [first["url"]]
    pi_enricher._cli(["--save", "--limit", "0"])
    assert json.loads(path.read_text()) == saved and fetched == [first["url"]]
