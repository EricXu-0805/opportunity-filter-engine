"""Georgia's ecology, public affairs and public health profiles keep each subject in a section under its own heading."""

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.uga_faculty import SCHOOL

_EDUCATION = ("Education", "<ul><li>PhD, Soil Science, Sample University, 2006</li><li>BS, Biology, Athens, GA, 2001</li></ul>")
_HONORS = ("Honors, Awards, and Achievements", "<ul><li>2019 Sample Teaching Award</li></ul>")
_EXPERTISE = ("Areas of Expertise", "<ul><li>Soil microbes</li><li>Waterborne disease</li></ul>")
_INTERESTS = ("Research Interests", "<p>The lab studies how soil microbes move through wells.</p>")


def _read(monkeypatch, short, *sections):
    """Topics and research text of a profile with these sections, in page order."""
    dept = next(d for d in SCHOOL["departments"] if d["short"] == short)
    title, content = ("expList_title", "exp_content") if short == "POLS" else ("expList-title", "exp-content")
    # The ecology pages name the person in no <h1>, only under their own heading.
    name = "<h1>About UGA</h1><h2 class='single-title'>Avery Sample</h2>" if short == "ECOL" else "<h1>Avery Sample</h1>"
    page = BeautifulSoup(f"<html><body>{name}<div id='expList'>" + "".join(
        f"<p class='{title}'><span>{heading}</span></p><div class='{content} entry'>{body}</div>"
        for heading, body in sections) + "</div></body></html>", "html.parser")
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda *_args, **_kwargs: page)
    _title, text, items, _mail, read = faculty_graph._enrich_profile(
        "https://example.edu/faculty-member/avery-sample/", dept["scrape"]["profile_enrich"],
        expected_name="Avery Sample")
    assert read
    person = {"keywords": items, "research_areas": text}
    return faculty_graph._clean_keywords(person), faculty_graph._research_text(person)


@pytest.mark.parametrize("short", ["ECOL", "POLS", "EPIB"])
def test_topics_come_from_the_expertise_list_and_the_text_from_research_interests(monkeypatch, short):
    assert _read(monkeypatch, short, _EDUCATION, _EXPERTISE, _HONORS, _INTERESTS) == (
        ["Soil microbes", "Waterborne disease"], "The lab studies how soil microbes move through wells.")


def test_a_page_that_states_no_research_gives_none_rather_than_its_degrees(monkeypatch):
    assert _read(monkeypatch, "EPIB", _EDUCATION, _HONORS) == ([], "")


def test_either_section_alone_is_enough(monkeypatch):
    assert _read(monkeypatch, "EPIB", _EDUCATION, _EXPERTISE) == (
        ["Soil microbes", "Waterborne disease"], "Soil microbes; Waterborne disease")
    listed = ("Research Interests", "<ul><li>Research: Soil microbes</li><li>Wells</li></ul>")
    assert _read(monkeypatch, "EPIB", _EDUCATION, listed) == (["Soil microbes", "Wells"], "Soil microbes; Wells")


@pytest.mark.parametrize("line", ["Soil microbes, waterborne disease, wells", "Soil microbes<br>waterborne disease<br>wells"])
def test_topics_written_as_a_line_are_split(monkeypatch, line):
    line = ("Areas of Expertise", f"<p>{line}</p>")
    topics, text = _read(monkeypatch, "HPM", _EDUCATION, line, _INTERESTS)
    assert topics == ["Soil microbes", "waterborne disease", "wells"]
    assert text == "The lab studies how soil microbes move through wells."


def test_the_two_sites_that_ask_for_a_pause_are_read_slowly():
    """Their robots.txt states "Crawl-delay: 10"."""
    hosts = {d["short"]: ucb_common.stated_crawl_delay(d["directory_url"]) for d in SCHOOL["departments"]}
    assert {short for short, delay in hosts.items() if delay == 10} == {
        "POLS", "PADP", "INTL", "EPIB", "EHS", "HPB", "HPM", "GERO"}


def test_a_held_page_is_known_by_every_key_research_is_read_with():
    keys = {key for d in SCHOOL["departments"] for key in (d.get("scrape") or {}).get("profile_enrich") or ()}
    assert {key for key in keys if key.startswith("research")} <= set(faculty_graph._PROFILE_RESEARCH_KEYS)
