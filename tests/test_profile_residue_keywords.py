"""Link labels, contact lines, education dates and awards are not research areas."""
import pytest

from backend.data_loader import _sanitize_opportunity
from src.collectors.faculty_graph import clean_corpus_faculty_keywords, drop_non_topic_keywords, without_profile_residue


@pytest.mark.parametrize("keyword", [
    "2017 BA", "2022 M.P.A", "2025 MPhil", "2006", "2013 – 2017", "2024 (Expected)", "2017 Master of Science",
    "2012 MA in Clinical Psychology", "2022-Present: Mentor / Gerontological Society of America (GSA)",
    "Personal Website", "Kaun Lab Website", "Group web page", "homepage", "Google Scholar", "ORCID iD",
    "ResearchGateProfile", "Curriculum Vitae", "please visit my website", "visit: https://www.example.com",
    "See our research group page for more information", "More news", "Personal Homepage Email",
    "Office: PAB 3-911", "Office Hours: by appointment", "office of the chair", "Room",
    "Email: name <dot> 244 <at> osu <dot> edu", "NSF CAREER Award", "Honors and Awards", "a Sloan Fellowship",
])
def test_profile_residue_is_dropped(keyword):
    assert without_profile_residue(keyword) is None


@pytest.mark.parametrize("keyword,topic", [
    ("Labor Economics Curriculum Vitae", "Labor Economics"),
    ("Public Finance Personal Homepage Email", "Public Finance"),
    ("Neuromorphic materials (see research website)", "Neuromorphic materials"),
    ("invasive species. Barrows Lab website", "invasive species"),
    ("synthetic biology. For more information", "synthetic biology"),
    ("Labor Economics, Curriculum Vitae", "Labor Economics"),
    ("Labor Economics - Personal Website", "Labor Economics"),
    ("Research: Acoustic phonetics", "Acoustic phonetics"),
])
def test_only_the_label_is_taken_off_a_real_area(keyword, topic):
    assert without_profile_residue(keyword) == topic


@pytest.mark.parametrize("keyword", [
    "U.S. Latin@ literatures and cultures", "Chican@ Studies", "Office of Naval Research (ONR)",
    "teaching and learning", "Room Acoustics and Noise", "room temperature fabrication of ceramic films",
    "Website Design", "Website design and management", "web sites", "email security", "phone numbers",
    "1950s", "1918-19 Influenza Pandemic", "2D materials", "3D printing", "20th century art",
    "office work and automation", "scholarly communication", "AI", "ML", "award-winning fiction",
    "literary awards", "investment arbitration awards", "1900-1945", "1945-present: American foreign policy",
    "1947 GATT", "1990 ADA",
])
def test_real_areas_are_kept_word_for_word(keyword):
    assert without_profile_residue(keyword) == keyword


def _row():
    return {
        "id": "faculty-x-1", "source_type": "faculty_research", "source": "utah_faculty", "school": "utah",
        "title": "Prof. Pat Lee — ECON (Economic History, Labor Economics Curriculum Vitae)", "pi_name": "Pat Lee",
        "keywords": ["Economic History", "Labor Economics Curriculum Vitae", "labor economics", "2017 BA", "Google Scholar"],
        "metadata": {}, "eligibility": {}, "application": {},
    }


def test_stored_rows_are_served_clean_before_their_next_refresh():
    row = _row()
    assert drop_non_topic_keywords(row)["keywords"] == ["Economic History", "Labor Economics"]
    served = _row()
    _sanitize_opportunity(served)
    assert served["keywords"] == ["Economic History", "Labor Economics"]


def test_the_refresh_stores_them_clean_and_rebuilds_the_title():
    row = _row()
    assert clean_corpus_faculty_keywords([row]) == 1
    assert row["keywords"] == ["Economic History", "Labor Economics"]
    assert row["title"] == "Prof. Pat Lee — ECON (Economic History, Labor Economics)"
    assert clean_corpus_faculty_keywords([row]) == 0


def test_other_kinds_of_record_are_left_alone():
    row = {"source_type": "campus_program", "keywords": ["Postdoctoral Fellowship", "2026"]}
    assert drop_non_topic_keywords(row)["keywords"] == ["Postdoctoral Fellowship", "2026"]
