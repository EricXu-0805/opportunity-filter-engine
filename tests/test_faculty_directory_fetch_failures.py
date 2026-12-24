from datetime import date, timedelta
from unittest.mock import Mock

import pytest
import requests

from src.collectors import faculty_graph as fg
from src.collectors import ucb_common
from src.collectors.schools.umn_faculty import SCHOOL
from src.normalizers.deactivate_stale_faculty import (
    LOW_READ_GRACE_DAYS,
    deactivate_stale_faculty,
    finalize_unit_ledger,
    unit_retirement_authority,
)


@pytest.mark.parametrize("answers, reason, attempts", [
    ([429, 429, 429], "http_429", 3),
    ([503, 503, 503], "http_503", 3),
    ([403], "http_403", 1),
    ([requests.exceptions.Timeout()] * 3, "timeout", 3),
    ([requests.exceptions.ConnectionError()] * 3, "connection_failed", 3),
    ([429, 200], None, 2),
    ([200], None, 1),
    ([], "rate_limit_circuit_open", 0),
])
def test_empty_umn_roster_reports_the_terminal_fetch_or_a_real_empty_page(monkeypatch, answers, reason, attempts):
    dept = next(d for d in SCHOOL["departments"] if d["short"].lower() == "ansci")
    url = dept["scrape"]["url"]
    session = Mock()
    events = []
    for answer in answers:
        if isinstance(answer, int):
            response = requests.Response()
            response.status_code = answer
            response.url = url
            response._content = b"<html><body>No roster cards</body></html>"
            answer = response
        events.append(answer)
    session.get.side_effect = events
    monkeypatch.setattr(ucb_common.requests, "Session", lambda: session)
    monkeypatch.setattr(ucb_common.time, "sleep", lambda delay: None)
    monkeypatch.setattr(ucb_common, "_consecutive_429", {})
    monkeypatch.setattr(ucb_common, "_rate_limited_hosts", set() if answers else {"ansci.umn.edu"})

    ledger = {}
    assert fg.fetch_and_normalize(dict(SCHOOL, departments=[dept]), deep=True, unit_ledger=ledger) == []
    # A failed or empty directory with a known prior person must retain them.
    prior = fg._normalize(SCHOOL, dept, fg.faculty("Sam Baidoo", title="Professor",
                          url="https://ansci.umn.edu/people/sam-baidoo"))
    assert prior["id"] == "faculty-umn-ansci-72a6966b"
    finalize_unit_ledger(ledger, [prior], SCHOOL["source"])
    unit = ledger["ansci"]
    assert session.get.call_count == attempts
    assert unit["baseline_active_count"] == 1 and unit["retirement_authorized"] is False
    assert unit["parse_status"] == "zero_rows"
    assert unit["fetch_status"] == ("failed" if reason else "ok")
    assert unit.get("directory_fetch_failure") == reason
    assert unit["failure_reason"] == reason


@pytest.mark.parametrize("paginated", [False, True], ids=["ordinary-render", "hash-render"])
def test_missing_render_is_distinct_from_a_received_empty_page_and_recovers(monkeypatch, paginated):
    from bs4 import BeautifulSoup

    from src.collectors.schools.haverford_faculty import SCHOOL as HAVERFORD

    dept = next(d for d in HAVERFORD["departments"] if d["short"] == "CHEM")
    if paginated:
        dept = dict(dept, scrape={**dept["scrape"], "paginate": {"mode": "hash"}})
    school = dict(HAVERFORD, departments=[dept])
    record = fg._normalize(school, dept, fg.faculty("Clyde Daly", title="Assistant Professor of Chemistry",
                           url="https://www.haverford.edu/users/cdaly2"))
    person = BeautifulSoup(
        '<div class="faculty-staff-row"><div class="profile_link-full-name">'
        '<a href="/users/cdaly2">Clyde Daly</a></div>'
        '<div class="italic">Assistant Professor of Chemistry</div></div>',
        "html.parser",
    )
    empty = BeautifulSoup("<main>Faculty directory</main>", "html.parser")
    render = Mock(side_effect=[None, empty, person])
    monkeypatch.setattr(fg, "_render_paginated_soup" if paginated else "_render_soup", render)
    for expected_fetch, reason, expected_ids in [
        ("failed", "rendered_directory_unavailable", []),
        ("ok", None, []),
        ("ok", None, ["faculty-haverford-chem-c5fbfe2f"]),
    ]:
        ledger = {}
        result = fg.fetch_and_normalize(school, deep=True, unit_ledger=ledger)
        finalize_unit_ledger(ledger, [record], school["source"])
        unit = ledger["chem"]
        assert [r["id"] for r in result] == expected_ids
        assert unit["fetch_status"] == expected_fetch
        assert unit.get("directory_fetch_failure") == reason
        if not expected_ids:
            assert unit["parse_status"] == "zero_rows"
            assert unit["failure_reason"] == reason and not unit["retirement_authorized"]
        else:
            assert unit["parse_status"] == "ok" and unit["observed_count"] == 1
    assert render.call_count == 3


# --- a host that refuses the plain request is not rendered -------------------
#
# The browser is for pages that need JavaScript. Until 2026-12-24, 253 units
# on hosts that answer the plain request with a 403 or a challenge page were
# also set to be read through it.

class _Answer:
    def __init__(self, status, headers=None, body=b""):
        self.status_code, self.headers, self.content = status, headers or {}, body


_CLOUDFLARE = _Answer(403, {"cf-mitigated": "challenge"})
_AWS_WAF = _Answer(202, {"x-amzn-waf-action": "challenge"})


def _no_browser(monkeypatch) -> list:
    """A browser that only records that a reader started it."""
    import sys
    import types

    started: list = []

    def start():
        started.append("browser")
        raise RuntimeError("no browser in tests")

    module = types.ModuleType("playwright.sync_api")
    module.sync_playwright = start
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", module)
    return started


_TODAY = date.today()


def _stored_person_after_the_pass(school, dept, ledger, emitted=()):
    """A person the unit stored long ago and this read did not see, after the
    retirement pass has weighed the read: the row and the pass's report."""
    stored = fg._normalize(school, dept, fg.faculty("Alex Example", title="Professor",
                                                    url="https://people.example.edu/alex-example"))
    # Past the longest grace the pass gives, so only the unit's authority keeps the row.
    stored["metadata"]["last_seen_at"] = (_TODAY - timedelta(days=LOW_READ_GRACE_DAYS + 30)).isoformat()
    corpus = [*emitted, stored]
    finalize_unit_ledger(ledger, corpus, school["source"])
    return stored, deactivate_stale_faculty(corpus, {school["source"]: ledger}, today=_TODAY)


def _rendered_units():
    from src.collectors.schools.colby_faculty import SCHOOL as COLBY
    from src.collectors.schools.haverford_faculty import SCHOOL as HAVERFORD
    from src.collectors.schools.jhu_faculty import SCHOOL as JHU

    chem = next(d for d in HAVERFORD["departments"] if d["short"] == "CHEM")
    return {
        "roster": (HAVERFORD, chem),
        "hash-router roster": (HAVERFORD, dict(chem, scrape={**chem["scrape"], "paginate": {"mode": "hash"}})),
        "page of JSON": (COLBY, next(d for d in COLBY["departments"] if (d.get("json_dir") or {}).get("render"))),
        "sitemap": (JHU, next(d for d in JHU["departments"] if (d.get("sitemap") or {}).get("render"))),
    }


@pytest.mark.parametrize("answer, reason", [(_CLOUDFLARE, "http_403"), (_AWS_WAF, "challenge_page")],
                         ids=["cloudflare", "aws-waf"])
@pytest.mark.parametrize("kind", ["roster", "hash-router roster", "page of JSON", "sitemap"])
def test_a_unit_on_a_host_that_refuses_the_plain_request_is_not_rendered(monkeypatch, kind, answer, reason):
    school, dept = _rendered_units()[kind]
    asked = []
    monkeypatch.setattr(ucb_common, "_plain_answer", lambda url: asked.append(url) or answer)
    started = _no_browser(monkeypatch)

    ledger = {}
    assert fg.fetch_and_normalize(dict(school, departments=[dept]), deep=True, unit_ledger=ledger) == []

    assert started == [], "no browser is started for a page the site refused"
    assert len(asked) == 1, "the host is asked once"
    [unit] = ledger.values()
    assert (unit["fetch_status"], unit["parse_status"]) == ("failed", "zero_rows")
    assert unit["failure_reason"] == unit["directory_fetch_failure"] == reason
    # A failed read, which is what keeps the people the unit has stored.
    stored, report = _stored_person_after_the_pass(school, dept, ledger)
    assert unit["baseline_active_count"] == 1
    assert unit_retirement_authority(unit, 1) == (False, "fetch_failed")
    assert stored["metadata"]["is_active"] is True and report["newly_deactivated"] == 0


_AWS_WAF_PAGE = (b'<html><body><div id="challenge-container"></div>'
                 b'<script src="https://0123abcd.edge.token.awswaf.com/0123abcd/challenge.js"></script></body></html>')
_ANUBIS_PAGE = (b"<html><head><title>Making sure you're not a bot!</title></head><body>"
                b'<script id="anubis_challenge" type="application/json">{}</script></body></html>')


def _plain_roster(monkeypatch, status, body, paginate=None):
    """A unit read with a plain request, and the session that answers it."""
    dept = next(d for d in SCHOOL["departments"] if d["short"].lower() == "ansci")
    assert not dept["scrape"].get("render")
    if paginate:
        dept = dict(dept, scrape={**dept["scrape"], "paginate": paginate})
    response = requests.Response()
    response.status_code, response.url, response._content = status, dept["scrape"]["url"], body
    session = Mock()
    session.get.return_value = response
    monkeypatch.setattr(ucb_common.requests, "Session", lambda: session)
    monkeypatch.setattr(ucb_common.time, "sleep", lambda delay: None)
    return dept, session


@pytest.mark.parametrize("paginate", [None, {"param": "page", "max": 4}], ids=["one page", "paged"])
@pytest.mark.parametrize("status, body", [(202, _AWS_WAF_PAGE), (200, _ANUBIS_PAGE)], ids=["aws-waf", "anubis"])
def test_a_plain_roster_answered_with_a_challenge_page_is_a_refused_read(monkeypatch, status, body, paginate):
    """On 2026-12-24 Cornell's Arts & Sciences hosts began answering the plain
    request with an AWS WAF challenge, a 202 that parses as a page: 23 units
    read "page received, nobody on it". It is the site's refusal, and no
    further page of the roster is asked for."""
    dept, session = _plain_roster(monkeypatch, status, body, paginate)

    ledger = {}
    assert fg.fetch_and_normalize(dict(SCHOOL, departments=[dept]), deep=True, unit_ledger=ledger) == []

    assert session.get.call_count == 1
    unit = ledger["ansci"]
    assert (unit["fetch_status"], unit["parse_status"]) == ("failed", "zero_rows")
    assert unit["failure_reason"] == unit["directory_fetch_failure"] == "challenge_page"
    other_page = dept["scrape"]["url"].rsplit("/", 1)[0] + "/staff"
    assert ucb_common.plain_request_refused(other_page) == "challenge_page", "a challenge is the host's answer for the run"
    stored, report = _stored_person_after_the_pass(SCHOOL, dept, ledger)
    assert unit_retirement_authority(unit, 1) == (False, "fetch_failed")
    assert stored["metadata"]["is_active"] is True and report["newly_deactivated"] == 0


def test_a_roster_that_loads_a_challenge_platforms_script_is_still_a_roster(monkeypatch):
    # A served page can carry the script for its own forms: the cards say it is the roster.
    page = (b'<html><head><script src="/cdn-cgi/challenge-platform/h/g/scripts/jsd/main.js"></script></head><body><table>'
            b'<tr><td class="views-field-title"><a href="/people/alex-example">Alex Example</a></td><td>Professor</td></tr>'
            b"</table></body></html>")
    dept, _ = _plain_roster(monkeypatch, 200, page)

    ledger = {}
    emitted = fg.fetch_and_normalize(dict(SCHOOL, departments=[dept]), deep=True, unit_ledger=ledger)

    assert [r["pi_name"] for r in emitted] == ["Alex Example"]
    unit = ledger["ansci"]
    assert (unit["fetch_status"], unit["parse_status"], unit["observed_count"]) == ("ok", "ok", 1)
    assert "directory_fetch_failure" not in unit and ucb_common._plain_answers == {}


@pytest.mark.parametrize("body, reason", [
    (_ANUBIS_PAGE.replace(b"<body>", b'<body><p>Loading...</p><p><a href="/people/">Why am I seeing this?</a></p>'),
     "challenge_page"),
    # A site can give Anubis's page a title of its own.
    (b'<html><head><title>Checking Your Browser</title></head><body><p>Loading...</p>'
     b'<script id="anubis_challenge" type="application/json">{}</script></body></html>', "challenge_page"),
    (b'<html><head><title>Just a moment...</title></head><body><p>Verifying you are human.</p></body></html>', "challenge_page"),
    # The element Cloudflare runs its challenge in, under a title of the site's.
    (b'<html><head><title>Example University</title></head><body><div id="challenge-running"></div>'
     b'<p>Checking your browser.</p></body></html>', "challenge_page"),
    (b'<html><head><title>Example University</title></head><body><div id="cf-challenge-running"></div>'
     b'<p>Checking your browser.</p></body></html>', "challenge_page"),
], ids=["anubis", "anubis under the site's title", "interstitial", "running element", "running element, older id"])
def test_a_card_selector_as_plain_as_a_paragraph_does_not_make_a_challenge_page_a_roster(monkeypatch, body, reason):
    """Three units read their people from the page's paragraphs, and a
    challenge page has paragraphs of its own."""
    dept, session = _plain_roster(monkeypatch, 200, body)
    dept = dict(dept, scrape={**dept["scrape"], "selectors": {"card": "p", "name": "a[href*='/people/']"}})

    ledger = {}
    assert fg.fetch_and_normalize(dict(SCHOOL, departments=[dept]), deep=True, unit_ledger=ledger) == []

    unit = ledger["ansci"]
    assert (unit["fetch_status"], unit["parse_status"]) == ("failed", "zero_rows")
    assert unit["failure_reason"] == unit["directory_fetch_failure"] == reason
    assert unit["coverage"]["raw_roster_rows"] == unit["coverage"]["unparsed_rows"] == 0, "its paragraphs are not roster rows"
    assert ucb_common.refusal_on_record(dept["scrape"]["url"].rsplit("/", 1)[0] + "/staff") == reason, "the host's answer"


def test_a_refused_roster_withholds_retirements_when_another_reader_of_the_unit_counts_every_row(monkeypatch):
    """A unit can read a roster page and a feed that states its total. With
    the page refused, the feed's rows are all accounted for, which says
    nothing of a person only the page lists."""
    dept, _ = _plain_roster(monkeypatch, 403, b"")
    dept = dict(dept, json_dir={
        "url": "https://feed.example.edu/people", "records_key": "results", "name_fields": ["name"],
        "paginate": {"param": "page", "count_key": "pageCount", "max": 4},
        "total_key": "total", "total_distinct_key": "email"})
    school = dict(SCHOOL, departments=[dept])
    feed = Mock()
    feed.json.return_value = {"pageCount": 1, "total": 1, "results": [
        {"name": "Blair Sample", "title": "Professor", "email": "blair@example.edu",
         "url": "https://people.example.edu/blair-sample"}]}
    monkeypatch.setattr(requests, "get", lambda *a, **k: feed)

    ledger = {}
    emitted = fg.fetch_and_normalize(school, deep=True, unit_ledger=ledger)

    assert [r["pi_name"] for r in emitted] == ["Blair Sample"]
    unit = ledger["ansci"]
    assert (unit["fetch_status"], unit["parse_status"]) == ("ok", "ok")
    assert unit["directory_fetch_failure"] == "http_403"
    assert unit["coverage"]["raw_roster_rows"] == unit["coverage"]["parsed_faculty_rows"] == 1
    stored, report = _stored_person_after_the_pass(school, dept, ledger, emitted)
    assert unit_retirement_authority(unit, 2) == (False, "blocked_partial_render_rows")
    assert stored["metadata"]["is_active"] is True and report["newly_deactivated"] == 0


def test_units_that_read_one_refused_page_ask_its_host_once(monkeypatch):
    from src.collectors.schools.colby_faculty import SCHOOL as COLBY

    first, second = [d for d in COLBY["departments"] if (d.get("json_dir") or {}).get("render")][:2]
    assert first["json_dir"]["url"] == second["json_dir"]["url"]
    asked = []
    monkeypatch.setattr(ucb_common, "_plain_answer", lambda url: asked.append(url) or _CLOUDFLARE)
    started = _no_browser(monkeypatch)

    ledger = {}
    assert fg.fetch_and_normalize(dict(COLBY, departments=[first, second]), deep=True, unit_ledger=ledger) == []

    assert asked == [first["json_dir"]["url"]] and started == []
    assert [(u["fetch_status"], u["failure_reason"]) for u in ledger.values()] == [("failed", "http_403")] * 2


def test_a_curated_list_is_still_emitted_when_the_units_roster_is_refused(monkeypatch):
    """The people a config names are emitted; the refused roster is on the
    unit, and nobody the roster alone would list is retired."""
    from src.collectors.schools.umich_faculty import SCHOOL as UMICH

    dept = next(d for d in UMICH["departments"] if d["short"] == "CSE")
    assert dept["faculty"] and dept["scrape"]["render"]
    monkeypatch.setattr(ucb_common, "_plain_answer", lambda url: _CLOUDFLARE)
    started = _no_browser(monkeypatch)

    ledger = {}
    emitted = fg.fetch_and_normalize(dict(UMICH, departments=[dept]), deep=True, unit_ledger=ledger)

    assert len(emitted) == len(dept["faculty"]) and started == []
    [unit] = ledger.values()
    assert (unit["fetch_status"], unit["parse_status"]) == ("ok", "ok")
    assert unit["directory_fetch_failure"] == "http_403"
    stored, report = _stored_person_after_the_pass(UMICH, dept, ledger, emitted)
    assert unit["baseline_active_count"] == len(emitted) + 1
    assert unit_retirement_authority(unit, len(emitted) + 1) == (False, "empty_roster")
    assert stored["metadata"]["is_active"] is True and report["newly_deactivated"] == 0


def test_a_listing_page_that_is_rendered_is_not_read_on_a_host_that_refuses(monkeypatch):
    from src.collectors.schools.northwestern_faculty import SCHOOL as NORTHWESTERN

    dept = next(d for d in NORTHWESTERN["departments"] if d["short"] == "LAW")
    assert dept["sitemap"]["list_render"] and not dept["sitemap"]["render"]
    asked = []
    monkeypatch.setattr(ucb_common, "_plain_answer", lambda url: asked.append(url) or _CLOUDFLARE)
    started = _no_browser(monkeypatch)

    ledger = {}
    assert fg.fetch_and_normalize(dict(NORTHWESTERN, departments=[dept]), deep=True, unit_ledger=ledger) == []

    assert asked == dept["sitemap"]["list_pages"] and started == []
    [unit] = ledger.values()
    assert (unit["fetch_status"], unit["failure_reason"]) == ("failed", "http_403")


def test_profiles_that_are_rendered_are_not_read_on_a_host_that_refuses(monkeypatch):
    """The listing is a plain fetch the site serves; each profile is a render,
    and the host refuses the plain request for the first of them."""
    from bs4 import BeautifulSoup

    from src.collectors.schools.upenn_faculty import SCHOOL as UPENN

    dept = next(d for d in UPENN["departments"] if d["short"] == "PHGY")
    assert dept["sitemap"]["profile_render"] and not dept["sitemap"].get("render")
    [listing] = dept["sitemap"]["list_pages"]
    links = "".join(f'<a href="/physiol/people/person-{n}">Person {n}</a>' for n in range(3))
    monkeypatch.setattr(ucb_common, "fetch_soup",
                        lambda url, **_: BeautifulSoup(links, "html.parser") if url == listing else None)
    monkeypatch.setattr(fg.time, "sleep", lambda _s: None)
    asked = []
    monkeypatch.setattr(ucb_common, "_plain_answer", lambda url: asked.append(url) or _CLOUDFLARE)
    started = _no_browser(monkeypatch)

    ledger = {}
    assert fg.fetch_and_normalize(dict(UPENN, departments=[dept]), deep=True, unit_ledger=ledger) == []

    assert asked == ["https://www.med.upenn.edu/physiol/people/person-0"] and started == []
    [unit] = ledger.values()
    assert (unit["fetch_status"], unit["parse_status"]) == ("failed", "zero_rows")
    assert unit["failure_reason"] == unit["directory_fetch_failure"] == "http_403"


@pytest.mark.parametrize("kind", ["roster", "hash-router roster", "page of JSON", "sitemap"])
def test_a_unit_on_a_host_that_serves_the_plain_request_is_still_rendered(monkeypatch, kind):
    school, dept = _rendered_units()[kind]
    monkeypatch.setattr(ucb_common, "_plain_answer", lambda url: _Answer(200, body=b"<html><body>app</body></html>"))
    started = _no_browser(monkeypatch)

    fg.fetch_and_normalize(dict(school, departments=[dept]), deep=True, unit_ledger={})

    assert started, "the browser is still how a page that needs JavaScript is read"
