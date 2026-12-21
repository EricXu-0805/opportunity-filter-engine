"""Remove navigation from the old medical profile harvest without asserting a new read."""
import json
from copy import deepcopy

import pytest

from backend.data_loader import _sanitize_opportunity
from src.collectors import ucb_common
from src.collectors.schools import jhu_faculty

TITLE = "Assistant Professor of Cell Biology"
URL = "https://profiles.hopkinsmedicine.org/provider/avery-example/1234567"


@pytest.mark.parametrize("tail", [" X Profile https://x.com/example", " LinkedIn", " LinkedIn https://www.linkedin.com/in/example"])
def test_frozen_som_rank_is_clean_on_ingest_and_on_loading_an_old_shard(monkeypatch, tmp_path, tail):
    dept = deepcopy(next(d for d in jhu_faculty.SCHOOL["departments"] if d["short"] == "SOM"))
    path = tmp_path / "seed.json"
    dept["json_dir"]["file"] = str(path)
    monkeypatch.setattr(jhu_faculty, "SCHOOL", {**jhu_faculty.SCHOOL, "departments": [dept]})
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda *a, **kw: pytest.fail("unexpected profile fetch"))
    path.write_text(json.dumps([dict(name="Avery Example", url=URL, title=TITLE + tail,
                                     department="School of Medicine — Cell Biology", email="example@jh.edu")]))
    ledger = {}
    row, = jhu_faculty.fetch_and_normalize(unit_ledger=ledger)
    assert row["metadata"]["faculty_title"] == TITLE
    assert row["contact_email"] == "example@jh.edu" and row["url"] == URL
    assert row["metadata"]["last_verified"] == "2026-07-26" and row["metadata"]["last_seen_at"] is None
    assert ledger["som"]["live_roster_count"] == 0
    for field in (row["description_clean"], row["description_raw"], row["eligibility"]["eligibility_text_raw"]):
        assert f"{TITLE} Avery Example" in field and tail not in field

    old = deepcopy(row)
    old["metadata"]["faculty_title"] = TITLE + tail
    assert _sanitize_opportunity(old) == _sanitize_opportunity(row)
    assert old["metadata"]["faculty_title"] == TITLE
    assert "faculty_title_observation" not in old["metadata"]


@pytest.mark.parametrize(("change", "metadata"), [
    ({"source": "other_faculty"}, {}),
    ({"id": "faculty-jhu-bsph-abcdef01"}, {}),
    ({"url": "https://other.example.edu/provider/avery-example/1234567"}, {}),
    ({}, {"verification_scope": "directory"}),
    ({}, {"manually_reviewed": True}),
    ({}, {"faculty_title_observation": {"title": TITLE + " LinkedIn"}}),
    ({}, {"faculty_title": TITLE + " LinkedIn Research Group"}),
    ({}, {"faculty_title": TITLE + " X Profile https://other.example.edu/foo"}),
])
def test_other_appointments_and_unrelated_text_stay_intact(change, metadata):
    row = {"id": "faculty-jhu-som-abcdef01", "source": "jhu_faculty", "source_type": "faculty_research",
           "school": "jhu", "pi_name": "Avery Example", "url": URL, **change,
           "metadata": {"faculty_title": TITLE + " LinkedIn", "verification_scope": "curated",
                        "curated": True, **metadata}}
    before = row["metadata"]["faculty_title"]
    assert _sanitize_opportunity(row)["metadata"]["faculty_title"] == before
