"""Offline tests for scripts/truthfulness_audit.py — the manual
sample-verification framework.

Locks in: every category gets a sample file with the full row schema;
verification_status derivation mirrors the Phase-1 audit rules; sampling is
deterministic for a given seed; and the report gate is FAIL-CLOSED (any
pending, any unresolved critical, or a missing category file => NO-GO).
"""

from __future__ import annotations

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from truthfulness_audit import (
    CATEGORIES,
    ROW_FIELDS,
    derive_verification_status,
    main,
)


def _rec(rid, **overrides):
    """A minimal-but-schema-shaped corpus record."""
    record = {
        "id": rid,
        "source": "test_faculty",
        "source_url": f"https://example.edu/{rid}",
        "source_type": "faculty_research",
        "title": f"Research with Prof. {rid}",
        "organization": "Test University",
        "department": "Department of Testing",
        "pi_name": f"Pat {rid.title()}",
        "contact_email": f"{rid}@example.edu",
        "url": f"https://example.edu/{rid}",
        "deadline": None,
        "is_rolling": True,
        "eligibility": {
            "international_friendly": "unknown",
            "citizenship_required": False,
            "eligibility_text_raw": "",
            "work_auth_notes": "",
        },
        "keywords": ["testing"],
        "school": "testu",
        "metadata": {
            "faculty_title": "Assistant Professor",
            "research_areas_raw": "testing",
            "is_active": True,
        },
    }
    meta = overrides.pop("metadata", None)
    elig = overrides.pop("eligibility", None)
    record.update(overrides)
    if meta:
        record["metadata"] = {**record["metadata"], **meta}
    if elig:
        record["eligibility"] = {**record["eligibility"], **elig}
    return record


def _synthetic_corpus():
    """~18 tiny records with at least one risk case per category."""
    blanket_kw = ["artificial intelligence", "machine learning"]
    return [
        # multi-campus org: same org string under two school slugs
        _rec("purdue-a", organization="Purdue University", school="purdue",
             metadata={"faculty_title": "Professor",
                       "recent_works": [{"title": "Paper One"}, {"title": "Paper Two"}],
                       "email_source": "profile_page"}),
        _rec("purduefw-b", organization="Purdue University", school="purduefw"),
        # similarly-named orgs sharing the word "Columbia"
        _rec("columbia-a", organization="Columbia University", school="columbia"),
        _rec("ccc-a", organization="Columbia College Chicago", school="ccc",
             metadata={"faculty_title": "Professor Emeritus"}),
        # constructed / wayback / null / generic emails
        _rec("stan-a", school="stanford", organization="Stanford University",
             metadata={"email_source": "constructed_sunetid"}),
        _rec("stan-b", school="stanford", organization="Stanford University",
             metadata={"email_source": "wayback"}),
        _rec("stan-c", school="stanford", organization="Stanford University",
             contact_email=None, department="",
             metadata={"faculty_title": ""}),
        # same pi_name under two schools + non-professor rank + initials-only
        _rec("mit-a", school="mit", organization="MIT", pi_name="John Doe",
             department="Institute for Data Science",
             metadata={"faculty_title": "Lecturer"}, keywords=[]),
        _rec("yale-a", school="yale", organization="Yale University",
             pi_name="John Doe", metadata={"faculty_title": "Senior Research Scientist"}),
        _rec("mit-b", school="mit", organization="MIT", pi_name="J. R. Smith",
             metadata={"recent_works": [{"title": "Old Paper"}],
                       "research_areas_raw": ""}),
        # dept-blanket keywords: 3 records, same school+dept, identical keywords
        _rec("mit-e1", school="mit", organization="MIT",
             department="EECS", keywords=blanket_kw, metadata={"research_areas_raw": ""}),
        _rec("mit-e2", school="mit", organization="MIT",
             department="EECS", keywords=blanket_kw, metadata={"research_areas_raw": ""}),
        _rec("mit-e3", school="mit", organization="MIT",
             department="EECS", keywords=blanket_kw, metadata={"research_areas_raw": ""}),
        # past explicit deadline
        _rec("mit-d", school="mit", organization="MIT",
             deadline="2025-01-15", is_rolling=False),
        # nsf_reu policy-derived intl "no" + estimated deadline
        _rec("reu-a", source="nsf_reu", source_type="summer_program",
             school=None, organization="NSF REU Site", pi_name=None,
             deadline="2026-02-01", is_rolling=False, deadline_is_estimate=True,
             eligibility={"international_friendly": "no", "citizenship_required": True},
             metadata={"faculty_title": ""}),
        # campus programs: status unknown/discovered/stale-year, intl yes,
        # generic email, rolling-with-note
        _rec("prog-a", source="testu_research_programs", source_type="campus_program",
             campus_source_type="program", pi_name=None,
             title="Summer Research Program 2019", contact_email="info@example.edu",
             eligibility={"international_friendly": "yes"},
             metadata={"faculty_title": "", "status": "unknown", "discovered": True,
                       "collector_source": "campus_graph",
                       "deadline_note": "Applications reviewed monthly"}),
        _rec("prog-b", source="testu_research_programs", source_type="campus_program",
             campus_source_type="program", pi_name=None,
             title="Undergraduate Research Fellowship",
             eligibility={"international_friendly": "yes"},
             metadata={"faculty_title": "", "status": "open",
                       "collector_source": "campus_graph"}),
        # job-board record: must NOT land in the program category
        _rec("job-a", source="simplify_internships", source_type="internship",
             organization="BigCo", school=None, pi_name=None,
             metadata={"faculty_title": ""}),
        # inactive record: must never be sampled
        _rec("dead-a", metadata={"is_active": False}),
    ]


def _write_corpus(tmp_path):
    corpus = tmp_path / "corpus.json"
    corpus.write_text(json.dumps(_synthetic_corpus()), encoding="utf-8")
    return corpus


def _run_sample(tmp_path, out_name="samples", seed=20260731, per_category=6):
    corpus = _write_corpus(tmp_path)
    out = tmp_path / out_name
    rc = main(["sample", "--corpus", str(corpus), "--out", str(out),
               "--seed", str(seed), "--per-category", str(per_category)])
    assert rc == 0
    return out


def _load(path):
    return json.loads(path.read_text(encoding="utf-8"))


# ------------------------------------------------------------ sample command

def test_sample_produces_every_category_with_row_schema(tmp_path):
    out = _run_sample(tmp_path)
    for cat in CATEGORIES:
        data = _load(out / f"{cat}.json")
        assert data["category"] == cat
        assert data["seed"] == 20260731
        assert isinstance(data["risk_pool_gaps"], list)
        assert len(data["samples"]) >= 1, f"no samples for {cat}"
        for row in data["samples"]:
            assert set(row) == set(ROW_FIELDS), f"row schema mismatch in {cat}"
            assert row["review_result"] == "pending"
            assert row["entity_type"] == cat
            assert row["entity_id"] != "dead-a", "inactive record was sampled"


def test_program_pool_excludes_job_boards(tmp_path):
    out = _run_sample(tmp_path)
    data = _load(out / "program.json")
    ids = {row["entity_id"] for row in data["samples"]}
    assert "job-a" not in ids
    assert ids <= {"prog-a", "prog-b", "reu-a"}


# ------------------------------------------- verification_status derivation

def test_verification_status_derivation():
    # publication without attribution status => unverified (fail-closed)
    assert derive_verification_status(
        "publication", {"metadata": {"recent_works": [{"title": "X"}]}}) == "unverified"
    assert derive_verification_status(
        "publication", {"metadata": {"recent_works": [{"title": "X"}],
                                     "publication_attribution_status": "verified_author_id"}},
    ) == "verified"
    # constructed_* email => inferred; profile_page => verified; null => unknown
    assert derive_verification_status(
        "email", {"contact_email": "a@b.edu",
                  "metadata": {"email_source": "constructed_sunetid"}}) == "inferred"
    assert derive_verification_status(
        "email", {"contact_email": "a@b.edu",
                  "metadata": {"email_source": "profile_page"}}) == "verified"
    assert derive_verification_status("email", {"contact_email": None, "metadata": {}}) == "unknown"
    # intl unknown stays unknown; a yes/no claim is unverified
    assert derive_verification_status(
        "international", {"eligibility": {"international_friendly": "unknown"}}) == "unknown"
    assert derive_verification_status(
        "international", {"eligibility": {"international_friendly": "yes"}}) == "unverified"
    # estimated deadline => inferred; blanket faculty rolling => policy_default
    assert derive_verification_status(
        "deadline", {"deadline": "2026-05-01", "deadline_is_estimate": True}) == "inferred"
    assert derive_verification_status(
        "deadline", {"is_rolling": True, "source_type": "faculty_research"}) == "policy_default"


# ------------------------------------------------------------- determinism

def test_same_seed_produces_identical_samples(tmp_path):
    out1 = _run_sample(tmp_path, out_name="samples1", seed=42)
    out2 = _run_sample(tmp_path, out_name="samples2", seed=42)
    for cat in CATEGORIES:
        d1, d2 = _load(out1 / f"{cat}.json"), _load(out2 / f"{cat}.json")
        assert d1["samples"] == d2["samples"], f"non-deterministic samples for {cat}"
        assert d1["risk_pool_gaps"] == d2["risk_pool_gaps"]


# ---------------------------------------------------------------- report

def _sample_row(cat, seq, review_result="pending", severity=None, notes=""):
    return {
        "sample_id": f"{cat}-{seq:03d}",
        "entity_type": cat,
        "entity_id": f"rec-{cat}-{seq}",
        "field_name": "x",
        "system_value": "v",
        "verification_status": "unverified",
        "source_url": "https://example.edu",
        "source_evidence": "",
        "manual_expected_value": None,
        "review_result": review_result,
        "error_type": None,
        "severity": severity,
        "reviewer": None if review_result == "pending" else "tester",
        "reviewed_at": None if review_result == "pending" else "2026-07-31T00:00:00+00:00",
        "notes": notes,
        "risk_case": None,
    }


def _write_samples_dir(tmp_path, review_result="verified_correct", n=8):
    samples_dir = tmp_path / "review"
    samples_dir.mkdir(exist_ok=True)
    for cat in CATEGORIES:
        payload = {
            "category": cat,
            "generated_at": "2026-07-31T00:00:00+00:00",
            "seed": 1,
            "corpus_records": 18,
            "risk_pool_gaps": [],
            "samples": [_sample_row(cat, i, review_result) for i in range(1, n + 1)],
        }
        (samples_dir / f"{cat}.json").write_text(json.dumps(payload), encoding="utf-8")
    return samples_dir


def _run_report(tmp_path, samples_dir):
    """Run `report` and assert the exit code MATCHES the printed decision.

    The exit code used to be a hardcoded 0, so the GO/NO-GO decision it exists
    to produce could not gate anything: a NO-GO printed its banner and then
    told the caller everything was fine. Every report test now re-checks that
    contract for free.
    """
    out = tmp_path / "report.json"
    rc = main(["report", "--samples", str(samples_dir), "--out", str(out)])
    report = _load(out)
    expected = 0 if report["truthfulness_approved"] else 1
    assert rc == expected, (
        f"decision {report['decision']} must exit {expected}, got {rc}"
    )
    return report


def test_report_all_pending_is_no_go(tmp_path):
    samples_dir = _write_samples_dir(tmp_path, review_result="pending")
    report = _run_report(tmp_path, samples_dir)
    assert report["truthfulness_approved"] is False
    assert report["decision"] == "NO-GO"
    assert all(not c["complete"] for c in report["categories"].values())


def test_report_fully_reviewed_is_go_and_critical_blocks(tmp_path):
    samples_dir = _write_samples_dir(tmp_path, review_result="verified_correct")
    report = _run_report(tmp_path, samples_dir)
    assert report["truthfulness_approved"] is True
    assert report["decision"] == "GO"
    assert report["critical_open"] == []

    # one unresolved critical incorrect_value => NO-GO, listed in critical_open
    email_file = samples_dir / "email.json"
    data = json.loads(email_file.read_text(encoding="utf-8"))
    data["samples"][0] = _sample_row("email", 1, review_result="incorrect_value",
                                     severity="critical")
    email_file.write_text(json.dumps(data), encoding="utf-8")
    report = _run_report(tmp_path, samples_dir)
    assert report["truthfulness_approved"] is False
    assert report["decision"] == "NO-GO"
    assert report["critical_open"] == ["email-001"]

    for note in (
        "UNRESOLVED: waiting on the department",
        "Previous reviewer wrote RESOLVED: but the wrong link is still live",
    ):
        data["samples"][0]["notes"] = note
        email_file.write_text(json.dumps(data), encoding="utf-8")
        report = _run_report(tmp_path, samples_dir)
        assert report["critical_open"] == ["email-001"]
        assert report["decision"] == "NO-GO"

    # same critical with a "RESOLVED:" notes prefix => approved again
    data["samples"][0] = _sample_row("email", 1, review_result="incorrect_value",
                                     severity="critical",
                                     notes="RESOLVED: pipeline fixed in #999, re-scraped")
    email_file.write_text(json.dumps(data), encoding="utf-8")
    report = _run_report(tmp_path, samples_dir)
    assert report["truthfulness_approved"] is True
    assert report["critical_open"] == []


def test_report_missing_category_file_is_no_go(tmp_path):
    samples_dir = _write_samples_dir(tmp_path, review_result="verified_correct")
    (samples_dir / "publication.json").unlink()
    report = _run_report(tmp_path, samples_dir)
    assert report["truthfulness_approved"] is False
    assert report["decision"] == "NO-GO"
    assert report["categories"]["publication"]["present"] is False


def test_report_under_eight_samples_is_incomplete(tmp_path):
    samples_dir = _write_samples_dir(tmp_path, review_result="verified_correct", n=5)
    report = _run_report(tmp_path, samples_dir)
    assert report["truthfulness_approved"] is False
    assert all(c["sample_count"] == 5 and not c["complete"]
               for c in report["categories"].values())


# ------------------------------------------------------------- exit contract

def test_report_exit_code_carries_the_decision(tmp_path, capsys):
    """NO-GO must exit 1; GO must exit 0 — and both must print the summary.

    `run_report` returned 0 unconditionally, which made the fail-closed gate
    decorative: `truthfulness_audit.py report` inside a CI step or a `&&` chain
    reported success while the report on disk said NO-GO. The human summary is
    still printed before the non-zero exit, so a blocked release stays
    diagnosable rather than merely broken.
    """
    out = tmp_path / "report.json"

    no_go = _write_samples_dir(tmp_path, review_result="pending")
    assert main(["report", "--samples", str(no_go), "--out", str(out)]) == 1
    printed = capsys.readouterr().out
    assert "TRUTHFULNESS DECISION: NO-GO" in printed
    assert "category" in printed, "the per-category table must still print"
    assert _load(out)["decision"] == "NO-GO", "the report must still be written"

    go = _write_samples_dir(tmp_path, review_result="verified_correct")
    assert main(["report", "--samples", str(go), "--out", str(out)]) == 0
    assert "TRUTHFULNESS DECISION: GO" in capsys.readouterr().out


def test_sample_still_exits_zero(tmp_path):
    """Drawing samples has no verdict to report — only `report` gates."""
    corpus = _write_corpus(tmp_path)
    assert main(["sample", "--corpus", str(corpus),
                 "--out", str(tmp_path / "s"), "--seed", "7",
                 "--per-category", "4"]) == 0


# ---------------------------------------------------------------------------
# Coverage: how much the corpus claims at all, which no sample of ten can say
#
# Two holes found by hand on 2026-08-23 were invisible to a report that
# returned GO on the same corpus, both days:
#
#   * 47,024 harvested publications on 15,917 professors, 0 of them passing
#     the attribution gate, so no cold email had ever cited a paper;
#   * a stale-faculty pass structurally unable to reach 98.4% of the corpus.
#
# Neither is a truthfulness failure. A record that claims nothing is perfectly
# truthful, and the sample-based audit is right to pass it. What was missing
# is a number for the silence — so coverage is REPORTED and never gated, the
# same call made for `no_channel` in the reminders cron.
# ---------------------------------------------------------------------------


def test_sampling_records_corpus_wide_stratum_counts(tmp_path):
    from scripts.truthfulness_audit import RISK_SELECTORS

    samples_dir = tmp_path / "samples"
    corpus = _write_corpus(tmp_path)
    main(["sample", "--corpus", str(corpus), "--out", str(samples_dir), "--seed", "1"])
    data = json.loads((samples_dir / "publication.json").read_text(encoding="utf-8"))
    coverage = data["coverage"]
    assert coverage["pool"] > 0
    # Every stratum is counted, including the ones at zero — a stratum that
    # drops out of the report because nothing matched is exactly the hole.
    assert set(coverage["strata"]) == {tag for tag, _ in RISK_SELECTORS["publication"]}


def test_a_capability_nothing_uses_reads_as_zero_not_as_absent(tmp_path):
    samples_dir = tmp_path / "samples"
    corpus = _write_corpus(tmp_path)
    main(["sample", "--corpus", str(corpus), "--out", str(samples_dir), "--seed", "1"])
    coverage = json.loads(
        (samples_dir / "publication.json").read_text(encoding="utf-8")
    )["coverage"]
    # The fixture corpus stamps no attribution, so this is the 0-of-N state the
    # real corpus was in and nothing reported.
    assert coverage["strata"]["verified_author_id"] == 0


def test_coverage_reaches_the_report_and_does_not_gate_it(tmp_path):
    samples_dir = _write_samples_dir(tmp_path, review_result="verified_correct")
    # A category whose capability covers nothing at all.
    path = samples_dir / "publication.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["coverage"] = {"pool": 1000, "strata": {"verified_author_id": 0}}
    path.write_text(json.dumps(data), encoding="utf-8")

    report = _run_report(tmp_path, samples_dir)
    assert report["categories"]["publication"]["coverage"]["strata"] == {
        "verified_author_id": 0
    }
    # Zero coverage is not a truthfulness finding.
    assert report["decision"] == "GO"


def test_resampling_refuses_to_discard_human_verdicts(tmp_path, capsys):
    """A verdict is the one input the audit cannot re-derive.

    Everything else in a sample file comes from the corpus and regenerates for
    free. A review_result is a person having opened a source page and checked
    a record against it. `sample` rewrites each category file wholesale, so
    re-running it on a reviewed directory silently reset every verdict to
    pending — which is exactly what happened while building the coverage block
    above: ten verdicts across publication.json alone, recoverable only
    because they were still in git.
    """
    samples_dir = _write_samples_dir(tmp_path, review_result="verified_correct")
    corpus = _write_corpus(tmp_path)
    rc = main(["sample", "--corpus", str(corpus), "--out", str(samples_dir),
               "--seed", "1"])
    assert rc == 2
    assert "refusing to overwrite reviewed samples" in capsys.readouterr().err
    after = json.loads((samples_dir / "email.json").read_text(encoding="utf-8"))
    assert all(s["review_result"] == "verified_correct" for s in after["samples"])


def test_force_still_resamples(tmp_path):
    samples_dir = _write_samples_dir(tmp_path, review_result="verified_correct")
    corpus = _write_corpus(tmp_path)
    assert main(["sample", "--corpus", str(corpus), "--out", str(samples_dir),
                 "--seed", "1", "--force"]) == 0
    after = json.loads((samples_dir / "email.json").read_text(encoding="utf-8"))
    assert all(s["review_result"] == "pending" for s in after["samples"])


def test_an_unreviewed_directory_resamples_without_a_flag(tmp_path):
    # The guard must not make the ordinary first run harder.
    samples_dir = _write_samples_dir(tmp_path, review_result="pending")
    corpus = _write_corpus(tmp_path)
    assert main(["sample", "--corpus", str(corpus), "--out", str(samples_dir),
                 "--seed", "1"]) == 0


def _reu_award(number=1, **overrides):
    """An award as NSF's service returns it."""
    return {"id": str(number), "title": f"REU Site: Example {number}", "startDate": "06/01/2025",
            "expDate": "05/31/2029", "fundProgramName": "Example Program", **overrides}


def _reu_row(abstract="", today="2027-01-01", **award):
    from datetime import date

    from src.collectors.nsf_reu import normalize_award

    return normalize_award(_reu_award(abstractText=abstract, **award), date.fromisoformat(today))


class TestAnEstimatedReuDeadlineIsForASummerTheAwardPaysFor:
    """An award runs for several years and admits a group every summer. The
    estimate read the award's first summer alone, so 71 of the 159 listed Sites
    carried a date of 2026 on 2027-01-01, for groups that had come and gone."""

    @staticmethod
    def _estimate(start: str, end: str, today: str) -> str | None:
        row = _reu_row(today=today, startDate=start, expDate=end)
        assert row["start_date"] is None and row["deadline_is_estimate"] is (row["deadline"] is not None)
        return row["deadline"]

    def test_the_estimate_is_for_the_next_summer_whatever_year_the_award_began(self):
        for start in ("06/01/2024", "09/15/2025", "12/15/2026", "06/01/2027", "07/15/2027"):
            assert self._estimate(start, "05/31/2030", "2027-01-01") == "2027-02-01"

    def test_it_stands_until_that_summer_begins(self):
        assert self._estimate("09/01/2025", "08/31/2028", "2027-05-31") == "2027-02-01"
        assert self._estimate("09/01/2025", "08/31/2028", "2027-06-01") == "2028-02-01"

    def test_an_award_that_starts_after_july_pays_for_the_following_summer(self):
        assert self._estimate("08/01/2027", "07/31/2030", "2027-01-01") == "2028-02-01"

    def test_an_award_that_ends_before_the_summer_does_has_no_group_left(self):
        assert self._estimate("06/01/2024", "07/31/2027", "2027-01-01") == "2027-02-01"
        assert self._estimate("06/01/2024", "07/30/2027", "2027-01-01") is None
        assert self._estimate("06/01/2024", "07/31/2027", "2027-06-01") is None

    def test_a_date_nsf_did_not_give_is_not_estimated_from(self):
        assert self._estimate("", "07/31/2030", "2027-01-01") is None
        assert self._estimate("06/01/2024", "", "2027-01-01") is None


class TestTheReuListIsReadWhole:
    """Asked for the words "REU Site", NSF answers with thousands of awards, and
    the 500 newest of them held 140 of the 458 running Sites (2027-01-01)."""

    def _read(self, monkeypatch, pages):
        """``pages(attempt, offset, size)`` stands in for the service."""
        from datetime import date

        from src.collectors import nsf_reu

        asked = []

        class Answer:
            def __init__(self, awards, total):
                self.body = {"response": {"award": awards, "metadata": {"totalCount": total}}}

            def raise_for_status(self):
                pass

            def json(self):
                return self.body

        def get(url, *, params, timeout):
            asked.append(params)
            attempt = sum(1 for earlier in asked if earlier["offset"] == params["offset"])
            return Answer(*pages(attempt, params["offset"], params["rpp"]))

        monkeypatch.setattr(nsf_reu.requests, "get", get)
        rows, evidence = nsf_reu.fetch_and_normalize_with_evidence(date(2027, 1, 1))
        return {row["metadata"]["nsf_award_id"] for row in rows}, evidence, asked

    def test_every_page_is_read_from_the_first_award(self, monkeypatch):
        awards = [_reu_award(n) for n in range(230)]
        ids, evidence, asked = self._read(monkeypatch, lambda attempt, offset, size: (
            awards[offset:offset + size], 230))
        assert ids == {str(n) for n in range(230)}
        assert evidence == {"awards_read": 230, "list_complete": True, "list_errors": [], "left_out": []}
        assert [(p["offset"], p["ProgRefCode"], p["expDateStart"]) for p in asked] == [
            (0, "9250", "07/31/2027"), (100, "9250", "07/31/2027"), (200, "9250", "07/31/2027")]

    def test_an_award_the_pages_skipped_is_found_on_the_next_pass(self, monkeypatch):
        awards = [_reu_award(n) for n in range(120)]

        def pages(attempt, offset, size):
            page = awards[offset:offset + size]
            # The first pass repeats award 99 at the head of page two.
            return ([awards[99], *page[1:]] if (attempt, offset) == (1, 100) else page), 120

        ids, evidence, _ = self._read(monkeypatch, pages)
        assert ids == {str(n) for n in range(120)} and evidence["list_complete"]

    def test_a_page_that_fails_ends_only_its_own_pass(self, monkeypatch):
        awards = [_reu_award(n) for n in range(120)]

        def pages(attempt, offset, size):
            if (attempt, offset) == (1, 100):
                raise OSError("timed out")
            return awards[offset:offset + size], 120

        ids, evidence, asked = self._read(monkeypatch, pages)
        assert ids == {str(n) for n in range(120)} and evidence["list_complete"]
        assert [p["offset"] for p in asked] == [0, 100, 0, 100]

    @pytest.mark.parametrize("kept, total", [(0, 0), (100, 150)], ids=["an empty page", "a lower total"])
    def test_a_page_that_contradicts_the_others_does_not_end_the_list(self, monkeypatch, kept, total):
        awards = [_reu_award(n) for n in range(230)]

        def pages(attempt, offset, size):
            page = awards[offset:offset + size]
            return (page[:kept], total) if (attempt, offset) == (1, 100) else (page, 230)

        ids, evidence, _ = self._read(monkeypatch, pages)
        assert len(ids) == 230 and evidence["list_complete"]

    @pytest.mark.parametrize("fault, read", [("short", 119), ("error", 100)])
    def test_a_list_not_read_whole_says_so_and_keeps_what_it_read(self, monkeypatch, fault, read):
        def pages(attempt, offset, size):
            if fault == "error" and offset:
                raise OSError("timed out")
            return [_reu_award(n) for n in range(offset, min(offset + size, 119))], 120

        ids, evidence, _ = self._read(monkeypatch, pages)
        assert len(ids) == read and not evidence["list_complete"]
        [line] = evidence["list_errors"]
        assert line.startswith(f"read {read} of the 120 awards")

    def test_an_award_that_cannot_be_read_leaves_the_list_incomplete(self, monkeypatch):
        awards = [_reu_award(1), _reu_award(2, expDate=""), _reu_award(3, abstractText=7)]
        ids, evidence, _ = self._read(monkeypatch, lambda attempt, offset, size: (awards, 3))
        assert ids == {"1"} and not evidence["list_complete"]
        [line] = evidence["list_errors"]
        assert line.startswith("2 awards could not be read: 2 (no start or end date), 3 (")

    def test_only_a_running_site_is_kept(self, monkeypatch):
        awards = [_reu_award(1), _reu_award(2, expDate="06/30/2027"), _reu_award(3, title="CAREER: Example")]
        ids, evidence, _ = self._read(monkeypatch, lambda attempt, offset, size: (awards, 3))
        assert ids == {"1"} and evidence["list_complete"]

    @pytest.mark.parametrize("abstract, listed", [
        ("This program provides yearlong research experiences that teach students to design a research project.", False),
        ("This Site will provide students with research experience across 25 weeks of the academic year.", False),
        ("The central component is a semester-long laboratory immersion, which results in a completed project.", False),
        ("Students join year-long, cohort-based research experiences. This unconventional schedule serves "
         "students for whom a traditional summer research experience is not feasible.", False),
        ("Ten students take part in a year-long, paid research experience. Upon completion of the Spring "
         "Workshop, they begin their 10-week, in-person summer research program.", True),
        ("Ten students spend ten weeks with a mentor.", True),
    ])
    def test_a_site_of_the_academic_year_without_a_summer_is_no_summer_program(self, monkeypatch, abstract, listed):
        ids, evidence, _ = self._read(monkeypatch, lambda *page: ([_reu_award(1, abstractText=abstract)], 1))
        assert ids == ({"1"} if listed else set()) and evidence["list_complete"]

    @pytest.mark.parametrize("title, abstract, listed", [
        # Community college students.
        ("Chemistry for Community College Students at Example State", "", False),
        ("Plants", "This Site will support 24 students, primarily from community colleges with limited research "
         "opportunities.", False),
        ("Water", "The Site provides ten community college students in the area with summer internships.", False),
        ("Watersheds", "It will support the training of 10 community or junior college students per year.", False),
        ("Soil", "The Site will annually provide 12 students selected from two-year community colleges with the "
         "opportunity to do research.", False),
        ("Chemistry", "This award supports the training of 9 students, recruited from community colleges in the "
         "region.", False),
        ("Stars", "Students will principally be recruited from community colleges.", False),
        ("Numbers", "The Site focuses on students from the local area, the Inland Valley.", False),
        # The students of one region.
        ("Rivers", "Participants will be recruited from colleges and universities in Ohio.", False),
        ("Rivers", "Ten students from institutions in the state of Ohio take part.", False),
        ("Rivers", "The program serves students from nearby institutions.", False),
        # One that looks for them first, or only says where they may come from.
        ("Rivers", "Students from community colleges are encouraged to apply.", True),
        ("Rivers", "Recruitment is national, with a particular focus on students from smaller colleges in the "
         "Midwest.", True),
        ("Rivers", "Recruiting will focus on students from two-year colleges, with a special focus on institutions in "
         "the Gulf region.", True),
        ("Rivers", "Ten students from institutions in the United States take part.", True),
        ("Rivers", "For all students, and for community college students with little research at home.", True),
    ])
    def test_a_site_that_takes_some_students_only_is_not_listed_as_open_to_all(self, monkeypatch, title, abstract, listed):
        award = _reu_award(1, title=f"REU Site: {title}", abstractText=abstract)
        ids, evidence, _ = self._read(monkeypatch, lambda *page: ([award], 1))
        assert ids == ({"1"} if listed else set()) and evidence["list_complete"]

    def test_one_program_is_one_row_in_whatever_order_nsf_lists_its_awards(self, monkeypatch):
        awards = [
            _reu_award(1, title="REU Site: Rivers", expDate="08/31/2027", abstractText="The longer abstract of the two."),
            _reu_award(2, title="REU Site Renewal: Rivers", expDate="08/31/2029", abstractText="Renewed."),
            _reu_award(3, title="Collaborative Research: REU Site: Bridges"),
            _reu_award(4, title="Collaborative Research: REU Site: Bridges"),
        ]
        for order in (awards, awards[::-1]):
            ids, _, _ = self._read(monkeypatch, lambda attempt, offset, size, order=order: (order, 4))
            assert ids == {"2", "3"}


@pytest.mark.parametrize("title, site", [
    ("RET Site: Summer Institute for Secondary Teachers", False),
    ("Collaborative Research: RET Site: Classrooms on the Prairie", False),
    ("2026 Investigators Annual Meeting", False),
    ("Travel: Student Travel to a Summer School", False),
    ("REU/RET Site: Physics for Students and Teachers", True),
    ("REU Site: REU/RET Physics at Example State", True),
    ("REU Site: Conference Interpreting and Language Science", True),
])
def test_a_site_for_teachers_alone_or_a_meeting_is_no_program_whoever_pays_for_it(title, site):
    """The Sites element alone makes an award a Site, except for these."""
    from src.collectors.nsf_reu import _is_reu_site

    assert _is_reu_site({"title": title, "fundProgramName": "RSCH EXPER FOR UNDERGRAD SITES"}) is site


class TestAReuSitesFieldsAreTheOnesItWorksIn:
    """One loose word of the abstract gave a field: two thirds of the Sites
    were CS, and a physics Site was Sociology and Materials Science as well."""

    @staticmethod
    def _majors(title, abstract, directorate="", division=""):
        return _reu_row(abstract, title=f"REU Site: {title}", dirAbbr=directorate,
                        divAbbr=division)["eligibility"]["majors"]

    def test_the_division_that_pays_names_the_field_and_a_word_in_passing_does_not(self):
        abstract = ("Ten students spend ten weeks with a mentor. Social events, course materials, a seminar on "
                    "scientific computing and networking with alumni round off the geometry of the summer. "
                    "Networking, social outings and materials for the course are part of every week of computing.")
        assert self._majors("Summer at the Cyclotron", abstract, "MPS", "PHY") == ["Physics"]
        assert self._majors("Summer at the Cyclotron", abstract) == ["STEM"]

    def test_a_field_the_title_names_or_two_sentences_name_is_added(self):
        assert self._majors("Robotics for Rivers", "", "GEO", "GCP") == [
            "CS", "ECE", "Earth Sciences", "Mechanical Engineering"]
        once = "Students learn polymer synthesis."
        assert self._majors("Summer in Ohio", once, "MPS", "CHE") == ["Chemistry"]
        # The same sentence again is one sentence.
        assert self._majors("Summer in Ohio", f"{once} {once}", "MPS", "CHE") == ["Chemistry"]
        assert self._majors("Summer in Ohio", f"{once} Polymer testing follows.", "MPS", "CHE") == [
            "Chemistry", "Materials Science"]

    @pytest.mark.parametrize("own, beside", [
        ("Each student joins a physics laboratory.",
         "This project is jointly funded by the Division of Engineering Education and the Division of Physics."),
        ("Some projects grow semiconductor films.",
         "This Site is supported in part by funds provided by the Semiconductor Research Corporation."),
        ("Projects use machine learning to sort images.",
         "The first week is a bootcamp introducing ethics, data visualization and machine learning."),
        ("One group studies polymer membranes.",
         "Students attend workshops on career planning and polymer testing."),
    ])
    def test_who_shares_the_cost_and_what_a_workshop_is_on_are_no_second_sentence(self, own, beside):
        assert self._majors("Summer in Ohio", f"{own} {beside}", "BIO", "IIC") == ["Biology"]
        assert self._majors("Summer in Ohio", f"{own} {own[:-1]} all summer.", "BIO", "IIC") != ["Biology"]

    @pytest.mark.parametrize("field, of_something_else, of_the_research", [
        ("Physics", "Projects explore quantum approaches to data. One compares quantum algorithms.",
         "Projects grow quantum materials. One builds quantum devices."),
        ("Mechanical Engineering", "Chips must be trusted in automotive, aerospace and business use. Graduates work in "
         "military and aerospace jobs.", "Students join an aerospace engineering group. Projects test aerospace structures."),
        ("Atmospheric Sciences", "Extreme weather threatens bridges. Students study resilience to extreme weather.",
         "Students forecast the weather. They compare weather models."),
        ("Mathematics", "Secondary mathematics teachers take part. Lessons use integrated mathematics and science "
         "instruction.", "Students write up their mathematics. They meet mathematicians every week."),
        ("Chemistry", "A cruise maps biogeochemical tracers. Geochemical data are public.",
         "Students learn chemical analysis. Projects are in inorganic chemistry."),
        ("Materials Science", "Course materials are free. Reading materials are posted online.",
         "Projects test innovative materials. Students present their materials chemistry."),
    ])
    def test_a_field_is_named_by_words_of_the_research(self, field, of_something_else, of_the_research):
        assert field not in self._majors("Summer in Ohio", of_something_else)
        assert field in self._majors("Summer in Ohio", of_the_research)

    def test_a_site_the_geosciences_pay_for_on_the_sky_is_not_earth_science(self):
        sky = "Students study the solar wind and space weather. Projects in heliophysics model space weather."
        assert self._majors("Solar and Space Physics at Example State", sky, "GEO", "AGS") == ["Astronomy", "Physics"]
        # with a word of the earth it is both
        assert "Earth Sciences" in self._majors("Climate of the Ocean and the Atmosphere", sky, "GEO", "AGS")
        assert "Earth Sciences" in self._majors("Action in Weather", "This site focuses on water resources.", "GEO", "GCP")
        # and a Site its title does not put in the sky is earth science without one
        assert self._majors("Summer in Ohio", "Students core a glacier.", "GEO", "GCP") == ["Earth Sciences"]

    def test_a_site_that_names_every_field_keeps_the_one_it_is_paid_under_and_the_five_it_names_most(self):
        words = "physics, chemistry, biology, mathematics, economics, linguistics, anthropology and psychology"
        abstract = f"Projects span {words}. Mentors teach {words}. " + " ".join(
            f"Group {n} works on {field}." for n, field in enumerate(
                ["economics", "linguistics", "psychology", "mathematics", "biology"]))
        assert self._majors("All of It", abstract, "GEO", "GCP") == [
            "Biology", "Earth Sciences", "Economics", "Linguistics", "Mathematics", "Psychology"]

    def test_a_network_is_a_topic_only_with_the_word_that_makes_it_one(self):
        def topics(abstract):
            return _reu_row(abstract)["keywords"]

        assert topics("Students build professional networks and learn about networks of alumni.") == []
        assert topics("Students train neural networks and deploy sensor\nnetworks.") == ["neural networks", "sensor networks"]


@pytest.mark.parametrize("nsf, name", [
    ("REU Site: Coastal Resilience", "Coastal Resilience"),
    ("REU-Site:  Coastal Resilience", "Coastal Resilience"),
    ("REU Site - Coastal Resilience", "Coastal Resilience"),
    ("REU Sites: Coastal Resilience", "Coastal Resilience"),
    ("REU/RET Site: Coastal Resilience", "Coastal Resilience"),
    ("NSF REU: Coastal Resilience", "Coastal Resilience"),
    ("Collaborative Research: REU SITE: Coastal Resilience", "Coastal Resilience"),
    ("Collaborative Research: Multisite REU in Synthetic Biology", "Synthetic Biology"),
    ("Research Infrastructure: REU Site: Coastal Resilience", "Coastal Resilience"),
    ("Renewal: REU Site: Coastal Resilience", "Coastal Resilience"),
    ("REU Site Renewal: Coastal Resilience", "Coastal Resilience"),
    ("DoD ASSURE-REU Site: Coastal Resilience", "Coastal Resilience"),
    ("REU Site: REU/RET Physics Site at Example State", "Physics Site at Example State"),
    ("REU Site in Physics at Example State", "Physics at Example State"),
    ("REU Site Example Aquarium: Plankton to Whales", "Example Aquarium: Plankton to Whales"),
    ("Coastal Resilience (REU) - Site", "Coastal Resilience (REU)"),
    # words of the program's own name
    ("Math REU at Example State", "Math REU at Example State"),
    ("REU Site: in situ Microscopy", "in situ Microscopy"),
])
def test_a_site_is_named_without_the_words_nsf_files_it_under(nsf, name):
    row = _reu_row(title=nsf)
    assert (row["title"], row["lab_or_program"]) == (f"REU: {name}", name)


def test_a_name_that_opens_with_reu_is_not_said_twice():
    row = _reu_row(title="REU Site: REU@EXU - Security for Connected Homes")
    assert row["title"] == row["lab_or_program"] == "REU@EXU - Security for Connected Homes"


class TestAReuSitesTermsAreTheOnesItsAbstractStates:
    """What most Sites do is not one Site's term: every row said 8-10 weeks,
    $6,000-$7,000, freshman to junior, a resume and a recommendation."""

    def test_a_term_the_abstract_does_not_state_is_left_open(self):
        from backend.lib.opportunity_detail import build_detail_fields

        row = _reu_row("Ten students work with a mentor.")
        assert (row["duration"], row["compensation_details"]) == ("Summer", "NSF-funded stipend")
        assert row["eligibility"]["preferred_year"] == []
        assert {row["application"][key] for key in (
            "requires_resume", "requires_transcript", "requires_recommendation", "requires_cover_letter")} == {"unknown"}
        assert row["application"]["application_url"] == row["url"]
        fields = build_detail_fields(row, row)["fields"]
        assert fields["timing"]["inferred"]["duration"] == {"value": "Summer", "basis": "program_policy"}
        assert "class_year" in fields["eligibility"]["unknown"]

    @pytest.mark.parametrize("abstract, length", [
        ("This Site supports the training of 10 students for 10 weeks during the summers of 2025-2027.", "10 weeks"),
        ("The program offers an eight-week, residential experience.", "8 weeks"),
        ("A 9\u2013week summer program.", "9 weeks"),
        ("Students are trained for 10 and a half weeks.", "10.5 weeks"),
        ("Hosted over eight and a half weeks during the summer.", "8.5 weeks"),
        ("Ten consecutive weeks of research.", "10 weeks"),
        # the parts of a program, and what leads up to it
        ("The program is divided into a 3-week curriculum and a 6-week mentored research experience.", "Summer"),
        ("Students join a six-week, remote onboarding followed by a nine-week, residential summer program.", "9 weeks"),
        ("Students spend five weeks in the field.", "Summer"),
        ("The program runs over 25 weeks.", "Summer"),
        # a range is not a length
        ("Students spend 8-10 weeks on campus.", "Summer"),
        ("The program lasts 8 to 10 weeks.", "Summer"),
    ])
    def test_the_length_is_the_one_the_abstract_states(self, abstract, length):
        from backend.lib.opportunity_detail import build_detail_fields

        row = _reu_row(abstract)
        assert row["duration"] == length
        basis = build_detail_fields(row, row)["fields"]["timing"]["inferred"]["duration"]["basis"]
        assert basis == ("program_policy" if length == "Summer" else "text_scan")

    @pytest.mark.parametrize("abstract, years", [
        ("The Site serves rising sophomore, junior and senior undergraduates.", ["freshman", "sophomore", "junior"]),
        ("Preference will be given to rising second and third years.", ["freshman", "sophomore"]),
        ("Ten junior or senior undergraduate students will be selected.", ["junior", "senior"]),
        ("The program recruits freshmen and sophomores from liberal arts colleges.", ["freshman", "sophomore"]),
        ("This project provides mentored research opportunities for college sophomores.", ["sophomore"]),
        ("They recruit 4 freshmen or sophomores from two-year colleges and 8 juniors or rising seniors.",
         ["freshman", "sophomore", "junior"]),
        # years of something else
        ("Students work beside senior researchers and a junior faculty member in the first year.", []),
        ("High school juniors and seniors tour the laboratory.", []),
        ("Ten junior college students join.", []),
    ])
    def test_the_class_years_are_the_ones_it_names_as_the_year_a_student_is_in_now(self, abstract, years):
        row = _reu_row(abstract)
        assert row["eligibility"]["preferred_year"] == years
        stamp = row["metadata"]["inferred_fields"].get("eligibility.preferred_year")
        assert stamp == ("rule:stated_class_years" if years else None)

    def test_the_papers_are_the_ones_it_asks_an_applicant_for(self):
        def papers(abstract):
            application = _reu_row(abstract)["application"]
            return [application[f"requires_{paper}"] for paper in ("resume", "transcript", "recommendation")]

        assert papers("Applications will include a personal statement, two letters of recommendation, and "
                      "college transcripts.") == ["unknown", "yes", "yes"]
        assert papers("Send a CV and a letter of reference.") == ["yes", "unknown", "yes"]
        # a resume the students learn to write
        assert papers("Workshops cover resume writing and how to read a transcript.") == ["unknown"] * 3

    def test_a_site_held_online_is_remote_and_every_other_is_on_campus(self):
        from backend.lib.opportunity_detail import build_detail_fields

        online = _reu_row("The program will be conducted purely online to allow research without traveling.")
        campus = _reu_row("Students may apply online and keep on-line research diaries.")
        assert (online["remote_option"], online["on_campus"]) == ("remote", False)
        assert (campus["remote_option"], campus["on_campus"]) == ("no", True)
        bases = [build_detail_fields(row, row)["fields"]["location"]["inferred"]["remote_option"]["basis"]
                 for row in (online, campus)]
        assert bases == ["text_scan", "program_policy"]

    @pytest.mark.parametrize("abstract, page", [
        ("More at https://biology.example.edu/reu.", "https://biology.example.edu/reu"),
        ("See www.example.edu/reu/ (applications open in fall).", "https://www.example.edu/reu/"),
        ("Details: sites.example.edu/reu/; write to pat@example.edu.", "https://sites.example.edu/reu/"),
        # past projects first, the next summer's last
        ("Past projects: https://example.org/past, and for next summer https://example.org/next.",
         "https://example.org/next"),
        ("Apply at https://etap.nsf.gov/award/9999/opportunity/1.", "https://etap.nsf.gov/award/9999/opportunity/1"),
        # every Site's, and no address at all
        ("Students apply on-line (https://etap.nsf.gov).", None),
        ("Students are paid by Example.com and write to pat@lab.example.edu/reu.", None),
    ])
    def test_the_link_is_the_programs_own_page_when_the_abstract_gives_one(self, abstract, page):
        row = _reu_row(abstract)
        assert row["application"]["application_url"] == (page or row["url"])
        assert row["url"] == row["source_url"] == "https://www.nsf.gov/awardsearch/showAward?AWD_ID=1"

    def test_the_place_is_where_the_students_work(self):
        kept = {"awardeeCity": "Springfield", "awardeeStateCode": "IL"}
        assert _reu_row(**kept, perfCity="Woods Hole", perfStateCode="MA")["location"] == "Woods Hole, MA"
        assert _reu_row(**kept)["location"] == "Springfield, IL"
        assert _reu_row(**kept, perfCity="WASHINGTON DC", perfStateCode="DC")["location"] == "WASHINGTON, DC"

    def test_a_site_whose_abstract_names_another_place_is_shown_there_and_not_on_campus(self):
        away = _reu_row(number=2547056, perfCity="ANN ARBOR", perfStateCode="MI")
        assert (away["location"], away["on_campus"]) == ("Paris, France", None)


def _stored_reu(ident, source="nsf_reu", **metadata):
    return {"id": ident, "source": source, "metadata": {"is_active": True, **metadata}}


def test_a_site_nsf_no_longer_lists_is_retired_and_no_other_row():
    from datetime import date

    from src.collectors.nsf_reu import deactivate_unlisted

    rows = [_stored_reu("nsf-reu-1"), _stored_reu("nsf-reu-2"), _stored_reu("sro-1", "uiuc_sro"),
            _stored_reu("nsf-reu-3", is_active=False, deactivated_at="2026-07-26", deactivation_reason="deadline_passed")]
    assert deactivate_unlisted(rows, {"nsf-reu-1"}, today=date(2027, 1, 3)) == (1, 0)
    assert [r["metadata"]["is_active"] for r in rows] == [True, False, True, False]
    assert rows[1]["metadata"] == {"is_active": False, "deactivated_at": "2027-01-03",
                                   "deactivation_reason": "no_longer_listed"}
    assert rows[3]["metadata"]["deactivated_at"] == "2026-07-26"


@pytest.mark.parametrize("held, leaves_out, today, this_read, a_week_later", [
    (100, 10, "2027-01-03", (0, 0), (10, 0)),
    (100, 11, "2027-01-03", (0, 11), (0, 11)),
    (20, 5, "2027-01-03", (0, 0), (5, 0)),
    (20, 6, "2027-01-03", (0, 6), (0, 6)),
    # On June 1 the summer these awards end in is over, and all of them go.
    (100, 100, "2027-05-24", (0, 100), (0, 100)),
    (100, 100, "2027-06-01", (100, 0), (0, 0)),
])
def test_a_list_without_many_sites_the_coming_summer_is_paid_for_retires_none(
        held, leaves_out, today, this_read, a_week_later):
    from datetime import date, timedelta

    from src.collectors.nsf_reu import deactivate_unlisted

    rows = [_stored_reu(f"nsf-reu-{n}", nsf_end_date="08/31/2027") for n in range(held)]
    listed, day = {row["id"] for row in rows[leaves_out:]}, date.fromisoformat(today)
    assert deactivate_unlisted(rows, listed, today=day) == this_read
    assert deactivate_unlisted(rows, listed, today=day + timedelta(days=7)) == a_week_later
    assert sum(not row["metadata"]["is_active"] for row in rows) == this_read[0] + a_week_later[0]


@pytest.mark.parametrize("left_out, ends, retired_on", [
    ([], "08/31/2027", "2027-01-10"),
    # NSF lists it, and it is no Site we show.
    (["nsf-reu-2"], "08/31/2027", "2027-01-03"),
    # Its last summer is over.
    ([], "05/31/2027", "2027-01-03"),
])
def test_an_award_that_still_pays_is_gone_when_a_read_on_a_second_day_lacks_it_too(left_out, ends, retired_on):
    from datetime import date

    from src.collectors.nsf_reu import deactivate_unlisted

    rows = [_stored_reu("nsf-reu-1"), _stored_reu("nsf-reu-2", nsf_end_date=ends)]
    for day in ("2027-01-03", "2027-01-03", "2027-01-10"):
        deactivate_unlisted(rows, {"nsf-reu-1"}, left_out, today=date.fromisoformat(day))
    assert rows[1]["metadata"]["deactivated_at"] == retired_on


def test_an_award_read_again_is_not_half_gone(tmp_path):
    from src.collectors.nsf_reu import merge_into_processed

    held = _reu_row()
    held["metadata"]["missing_since"] = "2027-01-03"
    path = tmp_path / "opportunities.json"
    path.write_text(json.dumps([held]), encoding="utf-8")
    merge_into_processed([_reu_row()], str(path))
    assert "missing_since" not in json.loads(path.read_text(encoding="utf-8"))[0]["metadata"]


@pytest.mark.parametrize("stored, complete, rows_after", [
    ({}, False, {"1", "3"}),
    ({}, True, {"1", "2", "3"}),
    # Another source's row stands for it: it is still one program.
    ({"is_active": False, "deactivation_reason": "duplicate_of_live_record"}, False, {"1", "3"}),
    ({"is_active": False, "deactivation_reason": "deadline_passed"}, False, {"1", "2", "3"}),
])
def test_a_read_cut_short_adds_no_second_row_for_a_program(tmp_path, stored, complete, rows_after):
    from src.collectors.nsf_reu import merge_into_processed

    held = _reu_row(title="REU Site: Bridges")
    held["title"] = "REU: Collaborative Research: REU Site: Bridges"  # as rows were named until 2027-01
    held["metadata"].update(stored)
    path = tmp_path / "opportunities.json"
    path.write_text(json.dumps([held]), encoding="utf-8")
    read = [_reu_row(number=2, title="Collaborative Research: REU Site: Bridges"),
            _reu_row(number=3, title="REU Site: Rivers")]
    merge_into_processed(read, str(path), complete=complete)
    assert {row["metadata"]["nsf_award_id"] for row in json.loads(path.read_text(encoding="utf-8"))} == rows_after


class TestAProgramIsShownOnceUnderTheDayItNames:
    """58 of the running Sites were also in UIUC's list of outside programs or
    typed in by hand, with a stated day for the summer we only estimate
    (2027-01-01)."""

    ABSTRACT = "Students study the resilience of tidal marshes with the Tidal Marsh Fellows at the coast."

    def _site(self, number=1, title="Coastal Resilience", abstract=ABSTRACT, **award):
        return _reu_row(abstract, number=number, title=f"REU Site: {title}", awardeeName="Example State University",
                        awardeeCity="Springfield", awardeeStateCode="IL", **{"piEmail": "pat@bio.example.edu", **award})

    @staticmethod
    def _listed(title="Coastal Resilience REU", **overrides):
        row = {"id": "sro-1", "source": "uiuc_sro", "title": title, "organization": "Example State University",
               "url": "https://researchops.web.illinois.edu/opportunity/example", "contact_email": None,
               "application": {"application_url": "https://www.example.edu/summer"}, "description_raw": "",
               "deadline": "2027-01-20", "deadline_is_estimate": False}
        return {**row, **overrides, "metadata": {"is_active": True, **overrides.get("metadata", {})}}

    @staticmethod
    def _shown(*rows, read=None, today="2027-01-01"):
        """The rows a student sees, after checking that only ours changed."""
        import copy
        from datetime import date

        from src.collectors.nsf_reu import yield_to_stated_dates

        others = [copy.deepcopy(row) for row in rows if row["source"] != "nsf_reu"]
        ours = {row["id"] for row in rows if row["source"] == "nsf_reu"}
        aside = yield_to_stated_dates(list(rows), ours if read is None else read, date.fromisoformat(today))
        assert [row for row in rows if row["source"] != "nsf_reu"] == others
        assert aside == sum(row["metadata"].get("deactivation_reason") == "duplicate_of_live_record" for row in rows)
        return [row["id"] for row in rows if row["metadata"]["is_active"]]

    def test_the_row_with_the_stated_day_is_the_one_shown(self):
        site, listed = self._site(), self._listed()
        assert self._shown(site, listed) == ["sro-1"]
        assert {key: site["metadata"][key] for key in ("is_active", "deactivated_at", "deactivation_reason", "duplicate_of")} == {
            "is_active": False, "deactivated_at": "2027-01-01", "deactivation_reason": "duplicate_of_live_record",
            "duplicate_of": "sro-1"}

    @pytest.mark.parametrize("other, stands_aside", [
        # the day has gone by: a closed program does not come back under our estimate
        ({"deadline": "2026-12-15"}, True),
        ({"deadline": "2026-12-15", "metadata": {"is_active": False, "deactivation_reason": "deadline_passed"}}, True),
        # no day stated for this summer
        ({"deadline": "2027-01-20", "deadline_is_estimate": True}, False),
        ({"metadata": {"inferred_fields": {"deadline": "estimate:anticipated"}}}, False),
        ({"deadline": "2026-02-01"}, False),
        ({"deadline": None}, False),
        # withdrawn before its day came
        ({"metadata": {"is_active": False, "deactivation_reason": "no_longer_listed"}}, False),
    ])
    def test_only_a_day_stated_for_the_coming_summer_counts(self, other, stands_aside):
        site = self._site()
        assert ("nsf-reu-1" not in self._shown(site, self._listed(**other))) is stands_aside

    def test_a_date_of_our_own_that_is_no_estimate_stays(self):
        site = self._site()
        site["deadline_is_estimate"] = False
        assert self._shown(site, self._listed()) == ["nsf-reu-1", "sro-1"]

    @pytest.mark.parametrize("other, same_program", [
        ({"title": "Summer on the Shore", "contact_email": "Pat@bio.example.edu"}, True),
        ({"title": "Summer on the Shore", "application": {"application_url": "http://example.org/shore/"}}, True),
        ({"title": "Tidal Marsh Fellowship"}, True),
        ({"title": "Coastal Resilience (CORE) Program at Example State University"}, True),
        # an REU at the same host, all of whose telling words the abstract has
        ({"title": "REU in Tidal Resilience"}, True),
        ({"title": "REU in Robotics"}, False),
        ({"title": "Summer Undergraduate Research Program"}, False),
        ({"title": "Marsh Ecology Internship"}, False),
        # the same title at another university
        ({"organization": "Other College", "application": {"application_url": "https://other.example.org/reu"}}, False),
    ])
    def test_what_makes_it_the_same_program(self, other, same_program):
        site, stored = (self._site(abstract=f"{self.ABSTRACT} See https://www.example.org/shore.") for _ in range(2))
        assert ("nsf-reu-1" not in self._shown(site, self._listed(**other))) is same_program
        del stored["description_raw"]  # as a shard keeps a short text, in description_clean alone
        assert ("nsf-reu-1" not in self._shown(stored, self._listed(**other))) is same_program

    def test_two_sites_of_one_university_are_told_apart(self):
        robots = self._site(2, "Robotics for Farms", "Students build robots for farms.", piEmail="lee@cs.example.edu")
        assert self._shown(self._site(), robots, self._listed()) == ["nsf-reu-2", "sro-1"]
        # A row that fits both says nothing of either.
        twin = self._site(3, "Coastal Resilience Abroad")
        assert self._shown(self._site(), twin, self._listed(title="Summer", contact_email="pat@bio.example.edu")) == [
            "nsf-reu-1", "nsf-reu-3", "sro-1"]

    def test_a_site_that_has_ended_keeps_its_match(self):
        ended, running = self._site(), self._site(2, "Coastal Engineering")
        ended["metadata"].update(is_active=False, deactivation_reason="no_longer_listed")
        assert self._shown(ended, running, self._listed()) == ["nsf-reu-2", "sro-1"]

    def test_it_comes_back_when_the_other_row_is_gone_and_not_when_that_row_moves_on_to_next_year(self):
        site, listed = self._site(), self._listed()
        self._shown(site, listed)
        next_year = self._listed(deadline="2028-01-20")
        assert self._shown(site, next_year, today="2027-04-01") == ["sro-1"]
        # Not read on this run: nothing says it still runs.
        assert self._shown(site, read=set()) == []
        assert self._shown(site) == ["nsf-reu-1"]
        assert not {"deactivated_at", "deactivation_reason", "duplicate_of"} & set(site["metadata"])
        withdrawn = self._listed(metadata={"is_active": False, "deactivation_reason": "no_longer_listed"})
        self._shown(site, listed)
        assert self._shown(site, withdrawn) == ["nsf-reu-1"]

    def test_the_next_read_keeps_it_aside_for_this_summer_and_lists_it_for_the_next(self, tmp_path):
        from src.collectors.nsf_reu import merge_into_processed

        site = self._site()
        self._shown(site, self._listed())
        path = tmp_path / "opportunities.json"

        def read_on(day):
            path.write_text(json.dumps([site]), encoding="utf-8")
            merge_into_processed([_reu_row(today=day, title="REU Site: Coastal Resilience")], str(path))
            return json.loads(path.read_text(encoding="utf-8"))[0]["metadata"]

        assert (read_on("2027-04-01")["is_active"], read_on("2027-04-01")["duplicate_of"]) == (False, "sro-1")
        assert read_on("2027-06-01")["is_active"] is True and "duplicate_of" not in read_on("2027-06-01")


def test_the_emeritus_or_visiting_stratum_reads_titles_in_any_case_and_form():
    from truthfulness_audit import RISK_SELECTORS

    selects = dict(RISK_SELECTORS["professor"])["emeritus_or_visiting"]
    picked = [
        "Professor Emerita", "Professor Emeritus", "Professors Emeriti",
        "Associate Professor (retired)", "Retired", "visiting assistant professor",
        "Professor Emerit", "Professor Emertius", "Professor Emeritas", "Visitor",
        "Research Professor and Distinguished Professor of History Emer.",
        "Visiting Lecturer, Vietnamese Language Program Coordinator",
        "Professor Emeritus, Director of Visiting International Scholars (VIS) Program",
    ]
    passed_over = [
        "Assistant Professor", "Meritorious Teaching Professor", "Retirement Research Fellow", "",
        "Professor Director of Visiting International Scholars (VIS) Program",
        "Professor of Emergency Medicine", "Visitor Services Coordinator",
    ]
    assert [t for t in picked if not selects(_rec("t", metadata={"faculty_title": t}), {})] == []
    assert [t for t in passed_over if selects(_rec("t", metadata={"faculty_title": t}), {})] == []
