"""MIT Civil and Environmental Engineering lists each person as a WordPress post block."""

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.mit_faculty import SCHOOL


def _post(name, slug, title, intro):
    return (
        '<li class="wp-block-post post-1 people type-people status-publish hentry">'
        '<div class="wp-block-group cp-people-box-link">'
        '<figure class="wp-block-post-featured-image"><img alt="Headshot"></figure>'
        '<div class="wp-block-group cp-people-title">'
        f'<h2 class="has-text-align-center wp-block-post-title"><a href="https://cee.example.edu/people_individual/'
        f'{slug}/" target="_self">{name}</a></h2>'
        '<div class="is-acf-field is-text-field has-text-align-center wp-block-mfb-meta-field-block">'
        f'<div class="value">{title}</div></div>'
        '<div class="is-acf-field is-textarea-field has-text-align-center wp-block-mfb-meta-field-block">'
        f'<div class="value">{intro}</div></div></div></div></li>')


_PAGE = ('<main><h1>Faculty</h1><ul class="columns-3 wp-block-post-template">'
         + _post("Avery Sample", "avery-sample", "Example Career Development Professor, Associate Professor",
                 "Studies the ecology of coastal microbes.")
         + _post("Blake Example", "blake-example", "Professor, Associate Department Head",
                 "Models urban water systems.")
         + _post("Casey Retired", "casey-retired", "Professor Emeritus", "Structural mechanics.")
         + _post("Devon Visitor", "devon-visitor", "Visiting Associate Professor", "Transport networks.")
         + _post("Kit Teacher", "kit-teacher", "Senior Lecturer", "Teaches design studios.")
         + '</ul></main>')


def test_post_blocks_are_read_and_the_ladder_still_applies(monkeypatch):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "CEE")

    def fetch(url, **_kwargs):
        assert url == dept["directory_url"]
        return BeautifulSoup(_PAGE, "html.parser")

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    specs = faculty_graph._scrape_directory(dept)
    assert [(s["name"], s["title"], s["url"], s["research_areas"]) for s in specs] == [
        ("Avery Sample", "Example Career Development Professor, Associate Professor",
         "https://cee.example.edu/people_individual/avery-sample/", "Studies the ecology of coastal microbes."),
        ("Blake Example", "Professor, Associate Department Head",
         "https://cee.example.edu/people_individual/blake-example/", "Models urban water systems."),
    ]
