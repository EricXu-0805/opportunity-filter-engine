"""Wisconsin Entomology moved to the CALS people blocks; the roster must still be read."""

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.wisc_faculty import SCHOOL


def _person(name, slug, position, *types):
    kinds = " ".join(f"people-type-{t}" for t in types)
    return (
        f'<li class="wp-block-post post-1 cals-person type-cals-person status-publish hentry {kinds}">'
        '<div class="wp-block-group"><figure class="wp-block-post-featured-image">'
        f'<a href="https://entomology.example.edu/directory/{slug}/"><img alt="Headshot"></a></figure>'
        '<h3 class="wp-elements-1 wp-block-cals-people-person-name has-text-color">'
        f'<a href="https://entomology.example.edu/directory/{slug}/">{name}</a></h3>'
        '<p class="wp-block-cals-people-person-info" data-field="person_position">'
        f'<span class="has-format-italic">{position}</span></p>'
        '<p class="wp-block-cals-people-person-info" data-field="person_email">'
        f'<a href="mailto:{slug}@example.edu">{slug}@example.edu</a></p></div></li>')


def _group(heading, *people):
    return f'<h2>{heading}</h2><ul class="wp-block-post-template">{"".join(people)}</ul>'


_PAGE = "<main><h1>Faculty</h1>" + "".join([
    _group("Department Faculty",
           _person("Avery Sample", "avery-sample", "Professor and Department Chair", "faculty"),
           _person("Blake Example", "blake-example", "Teaching Faculty II", "academic-staff", "faculty")),
    _group("Adjunct Faculty", _person("Harper Parttime", "harper-parttime", "Adjunct Professor", "adjunct-faculty")),
    _group("Affiliate Faculty", _person("Finley Outside", "finley-outside", "Professor", "affiliate-faculty")),
    _group("Emeritus Faculty", _person("Casey Retired", "casey-retired", "Professor Emeritus", "emeritus-faculty")),
]) + "</main>"


def test_department_faculty_blocks_are_read_and_the_other_groups_are_left_out(monkeypatch):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "ENTOM")

    def fetch(url, **_kwargs):
        assert url == dept["directory_url"]
        return BeautifulSoup(_PAGE, "html.parser")

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    specs = faculty_graph._scrape_directory(dept)
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == [
        ("Avery Sample", "Professor and Department Chair", "avery-sample@example.edu",
         "https://entomology.example.edu/directory/avery-sample/"),
        ("Blake Example", "Teaching Faculty II", "blake-example@example.edu",
         "https://entomology.example.edu/directory/blake-example/"),
    ]


def test_the_person_listed_under_a_short_first_name_keeps_the_stored_id():
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "ENTOM")
    rows = [faculty_graph._normalize(SCHOOL, dept, {"name": page_name, "url": "https://x.example.edu/p"})
            for page_name in dept["id_names"]]
    assert [r["id"] for r in rows] == ["faculty-wisc-entom-fecf2792"]
