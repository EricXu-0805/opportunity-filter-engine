"""Durham's root-relative profile links belong to the College of Engineering host."""

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.unl_faculty import SCHOOL

_HOST = "https://engineering.unl.edu"
_DIRECTORY = _HOST + "/durhamschool/about/faculty-staff/"
_DURHAM = next(d for d in SCHOOL["departments"] if d["short"] == "DURH")


def _card(name, path, email):
    address = f'<address><a href="mailto:{email}">{email}</a></address>' if email else ""
    return (
        '<div class="unlcms-teaser-person">'
        f'<a class="dcf-card-link" itemprop="name" href="{path}"><span>{name}</span></a>'
        '<span itemprop="jobTitle">Associate Professor</span>'
        f"{address}</div>"
    )


def test_durham_profiles_use_the_college_host_and_the_path_on_each_card(monkeypatch):
    people = [
        ("Avery Sample", "/durhamschool/person/avery-sample/", "avery@example.edu"),
        ("Blake Example", "/person/blake-example/", "blake@example.edu"),
        ("Casey Placeholder", "/mem/person/casey-placeholder/", "casey@example.edu"),
    ]
    pages = {_DIRECTORY: "<main>" + "".join(_card(*person) for person in people) + "</main>"}
    for name, path, _email in people:
        pages[_HOST + path] = (
            f'<main><h1>{name}</h1><div class="unlcms-grid-person-detail-bio">'
            '<h2>Research Areas</h2><ul><li>Architectural acoustics</li></ul></div></main>'
        )
    asked = []

    def fetch(url, **_kwargs):
        asked.append(url)
        return BeautifulSoup(pages[url], "html.parser") if url in pages else None

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    monkeypatch.setattr("time.sleep", lambda _: None)
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [_DURHAM]}, deep=True)
    assert _DURHAM["directory_url"] == _DIRECTORY
    assert asked == list(pages)
    assert [(r["pi_name"], r["url"], r["source_url"], r["contact_email"]) for r in rows] == [
        (name, _HOST + path, _HOST + path, email) for name, path, email in people
    ]
    assert all(r["metadata"]["verification_scope"] == "profile" for r in rows)
    assert all("Architectural acoustics" in r["keywords"] for r in rows)


def test_durham_joint_appointment_keeps_the_existing_mechanical_engineering_id(monkeypatch):
    # Both directories point to the Durham profile. One card lacks an address.
    mme = next(d for d in SCHOOL["departments"] if d["short"] == "MME")
    name, path = "Avery Sample", "/durhamschool/person/avery-sample/"
    pages = {
        mme["directory_url"]: _card(name, path, "avery@example.edu"),
        # The legacy host redirects to this same listing, still with root-relative links.
        _DURHAM["directory_url"]: _card(name, path, None),
    }
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **_kwargs: (
        BeautifulSoup(pages[url], "html.parser") if url in pages else None))
    monkeypatch.setattr("time.sleep", lambda _: None)
    stored = "faculty-unl-" + faculty_graph._id_tail("MME", name)
    with faculty_graph.run_start_ids(frozenset({stored})):
        rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [mme, _DURHAM]}, deep=True)
    assert [(r["id"], r["url"]) for r in rows] == [(stored, _HOST + path)]
