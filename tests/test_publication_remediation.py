"""Historical remediation of professor-paper attribution.

The product rule this file defends, in two halves:

    verified attribution              -> a trusted professor paper
    everything else                   -> not a trusted professor paper

    old-gate record -> re-harvest -> re-attribute -> exactly-once disposition

The second half is what makes the first half true of data that already exists.
6,255 professors carry papers a *superseded* gate approved — gate 1 judged a
paper by the nine-field family the professor's department could plausibly
touch, which handed a UIUC MRI professor a search-agent paper. Stamping future
harvests correctly does nothing for them, so these tests are about the
machinery that finds them, withdraws the trust, re-judges them, and proves each
was processed exactly once.

Where a case can be exercised through a real application path it is — the
backend match card, the professor detail projection, the cold-email builder —
rather than through the gate helper alone, because the helper being right has
never been the thing that broke.
"""
from __future__ import annotations

import importlib.util
import json
import threading
from pathlib import Path

import pytest

from src.publication_remediation import (
    DISPOSITION_AMBIGUOUS,
    DISPOSITION_NEEDS_REVIEW,
    DISPOSITION_REMOVED,
    DISPOSITION_UNKNOWN,
    DISPOSITION_VERIFIED,
    FAILED,
    HARVEST_SUCCEEDED,
    NEEDS_REVIEW,
    QUEUED,
    VERIFIED_COMPLETE,
    Ledger,
    apply_disposition,
    disposition_for,
    idempotency_key,
    invalidate_derived_keywords,
    invalidate_population,
    invalidate_record,
    pending_population,
    population_summary,
    remediation_population,
    take_off_namesakes,
    unit_for,
)
from src.publication_trust import (
    CURRENT_WORKS_GATE,
    NAME_MATCH,
    NAMESAKES,
    PENDING_REMEDIATION,
    VERIFIED_AUTHOR_ID,
    attribution_status,
    is_pending_remediation,
    needs_publication_remediation,
    verified_recent_works,
    works_are_verified,
)

_OLD_GATE = CURRENT_WORKS_GATE - 1

_WORKS = [
    {"title": "SearchAuditor: Auditing Failures in Long-Horizon Search Agents", "year": 2026},
    {"title": "Spectral-Spatial Networks for Geochemical Anomalies", "year": 2026},
    {"title": "Crafter: Editable Scientific Figure Generation", "year": 2026},
]


def faculty(
    rid="fac-1",
    *,
    status=VERIFIED_AUTHOR_ID,
    gate=_OLD_GATE,
    works=_WORKS,
    school="uiuc",
    name="Zhi-Pei Liang",
    url="https://ece.illinois.edu/about/directory/faculty/zliang",
    keywords=("magnetic resonance imaging",),
    keyword_source="derived:openalex_topics",
    author_id=None,
):
    """A faculty record shaped exactly like the corpus, not like a fixture.

    Defaults describe the real record this whole effort started from: a UIUC
    MRI professor stamped verified at gate 1, holding three 2026 papers that
    are not his.
    """
    md: dict = {"is_active": True}
    if works is not None:
        md["recent_works"] = [dict(w) for w in works]
    if status is not None:
        md["publication_attribution_status"] = status
    if gate is not None:
        md["works_gate"] = gate
    if author_id:
        md["publication_author_id"] = author_id
    if keyword_source:
        md["inferred_fields"] = {"keywords": keyword_source}
    return {
        "id": rid,
        "source_type": "faculty_research",
        "title": f"Research with Prof. {name}",
        "opportunity_type": "research",
        "pi_name": name,
        "school": school,
        "department": "Electrical & Computer Engineering",
        "url": url,
        "source_url": url,
        "keywords": list(keywords),
        "eligibility": {},
        "application": {},
        "metadata": md,
    }


@pytest.fixture
def ledger(tmp_path):
    return Ledger(tmp_path / "ledger.jsonl")


# ---------------------------------------------------------------------------
# 1-8  Historical remediation
# ---------------------------------------------------------------------------

class TestRemediationPopulation:
    def test_old_gate_relationship_enters_the_population(self):
        """1. A record an older gate stamped is selected for re-judgement."""
        record = faculty(gate=_OLD_GATE)
        assert needs_publication_remediation(record)
        population = remediation_population([record])
        assert [u["professor_id"] for u in population] == ["fac-1"]
        assert population[0]["relationship_count"] == 3
        assert population[0]["old_gate_version"] == _OLD_GATE
        assert population[0]["to_gate_version"] == CURRENT_WORKS_GATE

    def test_absent_gate_stamp_reads_as_the_oldest_gate(self):
        """The 6,255 real records carry no works_gate at all — the field is
        newer than they are. Reading its absence as "current" would exclude
        the entire population from its own remediation."""
        record = faculty(gate=None)
        assert "works_gate" not in record["metadata"]
        assert needs_publication_remediation(record)

    def test_current_gate_verified_relationship_is_not_re_run(self):
        """2. Already judged by the living rule: leave it alone."""
        record = faculty(gate=CURRENT_WORKS_GATE)
        assert not needs_publication_remediation(record)
        assert remediation_population([record]) == []
        # And it stays trusted — the remediation must not cost a good record.
        assert works_are_verified(record)
        assert verified_recent_works(record)

    def test_legacy_missing_verification_fails_closed_and_is_not_in_scope(self):
        """3. A record with works and no stamp is already untrusted.

        It must not be swept into the remediation population — that population
        is about withdrawing trust, and there is none here to withdraw. It must
        also stay untrusted, which is the part that matters."""
        record = faculty(status=None, gate=None)
        assert not works_are_verified(record)
        assert verified_recent_works(record) == []
        assert not needs_publication_remediation(record)
        assert remediation_population([record]) == []

    def test_name_match_is_untrusted_and_out_of_scope(self):
        record = faculty(status=NAME_MATCH, gate=None)
        assert not works_are_verified(record)
        assert not needs_publication_remediation(record)

    def test_population_is_deterministic_and_counts_both_dimensions(self):
        records = [faculty("b"), faculty("a"), faculty("c", works=_WORKS[:1])]
        first = remediation_population(records)
        second = remediation_population(records)
        assert [u["professor_id"] for u in first] == ["a", "b", "c"]
        assert first == second
        summary = population_summary(records)
        # Professors and relationships are different numbers, and the report
        # has to be able to say both. 3 professors, 3+3+1 relationships.
        assert summary["old_gate_professors"] == 3
        assert summary["old_gate_relationships"] == 7


class TestInvalidationWindow:
    def test_old_relationship_becomes_unavailable_while_pending(self):
        """4. Trust is withdrawn the moment the population is identified."""
        record = faculty()
        assert works_are_verified(record)

        assert invalidate_record(record) is True

        assert not works_are_verified(record)
        assert is_pending_remediation(record)
        assert verified_recent_works(record) == []
        # The papers stay as candidates for the re-harvest to be judged
        # against; only the trust is gone.
        assert len(record["metadata"]["recent_works"]) == 3
        # The resolved-author claim goes with the trust: that id asserts "this
        # OpenAlex person is this professor", which is the claim in doubt.
        assert "publication_author_id" not in record["metadata"]

    def test_the_withdrawn_status_is_the_shared_literal(self):
        """The invalidation must write the status the trust module knows, not a
        private string of its own. A drifted literal would be reported by
        `attribution_status` as None — indistinguishable from a legacy record —
        and the ledger, the operator queue and the re-harvest all key on the
        difference between "withdrawn on purpose" and "never stamped"."""
        record = faculty()
        invalidate_record(record)
        assert record["metadata"]["publication_attribution_status"] == PENDING_REMEDIATION
        assert attribution_status(record) == PENDING_REMEDIATION
        assert PENDING_REMEDIATION != VERIFIED_AUTHOR_ID

    def test_invalidation_is_idempotent(self):
        record = faculty()
        assert invalidate_record(record) is True
        snapshot = json.dumps(record, sort_keys=True)
        assert invalidate_record(record) is False
        assert json.dumps(record, sort_keys=True) == snapshot

    def test_invalidation_leaves_the_current_gate_alone(self):
        good = faculty("good", gate=CURRENT_WORKS_GATE)
        stale = faculty("stale", gate=_OLD_GATE)
        result = invalidate_population([good, stale])
        assert result == {"professors_withdrawn": 1, "relationships_withdrawn": 3}
        assert works_are_verified(good)
        assert is_pending_remediation(stale)

    def test_pending_records_are_tracked_separately_from_the_population(self):
        """The two questions — "what is still unsafe" and "what is safe but
        unresolved" — must not collapse into one, or the first hitting zero
        reads as done while thousands of professors are still withdrawn."""
        record = faculty()
        invalidate_record(record)
        assert remediation_population([record]) == []
        assert [u["professor_id"] for u in pending_population([record])] == ["fac-1"]
        assert population_summary([record])["pending_professors"] == 1


class TestDispositions:
    def test_verified_re_attribution_restores_the_relationship(self, ledger):
        """5. Only a fresh verified stamp brings a record back."""
        from src.collectors.openalex_enrich import apply_works

        record = faculty()
        invalidate_record(record)
        entry = {"author_id": "A5000", "works": [{"title": "Real MRI Paper", "year": 2026}]}
        apply_works([record], {unit_for(record)["person_key"]: entry})

        assert works_are_verified(record)
        assert record["metadata"]["works_gate"] == CURRENT_WORKS_GATE
        assert record["metadata"]["publication_author_id"] == "A5000"
        assert [w["title"] for w in verified_recent_works(record)] == ["Real MRI Paper"]
        assert disposition_for(record, entry, harvested=True) == DISPOSITION_VERIFIED

    def test_rediscovery_is_not_verification(self):
        """7 (contract §7). The same paper coming back does not re-trust it —
        the NEW stamp does. A harvest that resolves no author leaves the record
        exactly as untrusted as the withdrawal left it, even though the titles
        on the record are unchanged."""
        from src.collectors.openalex_enrich import apply_works

        record = faculty()
        invalidate_record(record)
        # The pre-provenance bare-list form: same titles, no author id.
        apply_works([record], {unit_for(record)["person_key"]: list(_WORKS)})
        assert not works_are_verified(record)
        assert verified_recent_works(record) == []

    def test_failed_re_attribution_removes_the_trusted_relationship(self):
        """6. The gate rejected every paper: the citations are retracted."""
        from src.collectors.openalex_enrich import apply_works

        record = faculty()
        invalidate_record(record)
        entry = {"author_id": "A5000", "works": []}
        apply_works([record], {unit_for(record)["person_key"]: entry})

        assert "recent_works" not in record["metadata"]
        assert not works_are_verified(record)
        assert record["metadata"]["works_gate"] == CURRENT_WORKS_GATE
        assert disposition_for(record, entry, harvested=True) == DISPOSITION_REMOVED

    def test_retraction_reaches_records_the_withdrawal_already_touched(self):
        """The withdrawal is what makes the record un-verified, so a retraction
        rule keyed only on `works_are_verified` would refuse to clean up
        exactly the records the remediation created. Regression guard."""
        from src.collectors.openalex_enrich import _is_a_retraction

        withdrawn = faculty()
        invalidate_record(withdrawn)
        assert _is_a_retraction({"author_id": "A1", "works": []}, withdrawn)
        # A record already at the current gate is not retracted by a run that
        # merely happened to return nothing for it.
        current = faculty(gate=CURRENT_WORKS_GATE)
        assert not _is_a_retraction({"author_id": "A1", "works": []}, current)
        # And a person nobody asked about is never cleared.
        assert not _is_a_retraction(None, withdrawn)

    def test_ambiguous_attribution_stays_unavailable(self):
        """7. Two candidates the rule cannot separate: no restoration."""
        record = faculty()
        invalidate_record(record)
        assert disposition_for(record, None, harvested=True) == DISPOSITION_AMBIGUOUS
        apply_disposition(record, DISPOSITION_AMBIGUOUS)
        assert not works_are_verified(record)
        assert verified_recent_works(record) == []
        assert "recent_works" not in record["metadata"]

    def test_manual_review_stays_unavailable_until_verified(self):
        """8. Routed to a human; untrusted in the meantime."""
        record = faculty()
        invalidate_record(record)
        apply_disposition(record, DISPOSITION_NEEDS_REVIEW)
        assert not works_are_verified(record)
        assert record["metadata"]["publication_remediation"]["disposition"] == \
            DISPOSITION_NEEDS_REVIEW

    def test_unresolved_unit_loses_its_candidates_and_stops_being_re_bought(self):
        record = faculty()
        invalidate_record(record)
        outcome = apply_disposition(record, DISPOSITION_UNKNOWN)
        assert outcome["relationships_removed"] == 3
        assert "recent_works" not in record["metadata"]
        assert record["metadata"]["works_gate"] == CURRENT_WORKS_GATE


# ---------------------------------------------------------------------------
# 9-15  Ledger / idempotency
# ---------------------------------------------------------------------------

class TestLedger:
    def test_one_logical_ledger_record_per_unit(self, ledger):
        """9."""
        record = faculty()
        unit = unit_for(record)
        ledger.append(unit, QUEUED, relationships_before=3)
        assert ledger.claim(unit) is True
        ledger.append(unit, HARVEST_SUCCEEDED)
        ledger.settle(unit, record, DISPOSITION_VERIFIED)

        index = ledger.index()
        assert list(index) == [unit["idempotency_key"]]
        assert index[unit["idempotency_key"]]["status"] == VERIFIED_COMPLETE
        assert index[unit["idempotency_key"]]["result"] == DISPOSITION_VERIFIED
        assert ledger.duplicate_count() == 0

    def test_retry_after_failure_is_safe(self, ledger):
        """10. A failure leaves the unit claimable, and the second attempt is
        the one that counts."""
        record = faculty()
        unit = unit_for(record)
        assert ledger.claim(unit) is True
        ledger.fail(unit, "OpenAlex 429")
        assert ledger.index()[unit["idempotency_key"]]["status"] == FAILED
        assert ledger.is_complete(unit["idempotency_key"]) is False

        assert ledger.claim(unit) is True
        ledger.settle(unit, record, DISPOSITION_VERIFIED)
        entry = ledger.index()[unit["idempotency_key"]]
        assert entry["status"] == VERIFIED_COMPLETE
        assert entry["attempt_count"] == 2       # retries are allowed...
        assert ledger.duplicate_count() == 0     # ...duplicates are not

    def test_retry_after_committed_success_does_not_reapply(self, ledger):
        """11. The §9 scenario: attempt 1 times out AFTER the commit."""
        record = faculty()
        unit = unit_for(record)
        ledger.claim(unit)
        ledger.settle(unit, record, DISPOSITION_VERIFIED)

        # Attempt 2 arrives. It must decline before touching anything.
        assert ledger.claim(unit) is False
        assert ledger.is_complete(unit["idempotency_key"]) is True
        assert ledger.duplicate_count() == 0

    def test_crash_between_mutation_and_ledger_is_reconciled_not_reapplied(self, ledger):
        """The gap the two files cannot close by ordering: the corpus write
        landed, the ledger append did not. The mutated record is its own proof,
        so the replay records the completion instead of mutating again."""
        from src.collectors.openalex_enrich import apply_works

        record = faculty()
        invalidate_record(record)
        unit = unit_for(record)
        ledger.claim(unit)
        # ...mutation happens and is durable...
        apply_works([record], {unit["person_key"]:
                               {"author_id": "A1", "works": [{"title": "T", "year": 2026}]}})
        # ...and the process dies before settle().
        assert not ledger.is_complete(unit["idempotency_key"])

        before = json.dumps(record, sort_keys=True)
        assert ledger.reconcile(unit, record) is True
        assert json.dumps(record, sort_keys=True) == before   # nothing re-applied
        assert ledger.is_complete(unit["idempotency_key"])
        assert ledger.index()[unit["idempotency_key"]]["reconciled"] is True
        assert ledger.duplicate_count() == 0

    def test_reconcile_refuses_a_unit_whose_mutation_did_not_land(self, ledger):
        record = faculty()          # still at the old gate: no proof of anything
        unit = unit_for(record)
        assert ledger.reconcile(unit, record) is False
        assert not ledger.is_complete(unit["idempotency_key"])

    def test_scheduler_rerun_does_not_reprocess(self, ledger):
        """12."""
        record = faculty()
        unit = unit_for(record)
        ledger.claim(unit)
        ledger.settle(unit, record, DISPOSITION_REMOVED)

        for _ in range(5):          # five nightly reruns
            assert ledger.claim(unit) is False
        assert ledger.report()["completed"] == 1
        assert ledger.duplicate_count() == 0

    def test_concurrent_workers_cannot_both_claim_a_finished_unit(self, ledger):
        """13. Two workers race a unit that already has a result."""
        record = faculty()
        unit = unit_for(record)
        ledger.claim(unit)
        ledger.settle(unit, record, DISPOSITION_VERIFIED)

        results: list[bool] = []
        lock = threading.Lock()

        def worker():
            got = Ledger(ledger.path).claim(dict(unit))
            with lock:
                results.append(got)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert results == [False] * 8
        assert ledger.duplicate_count() == 0

    def test_concurrent_appends_do_not_corrupt_the_log(self, ledger):
        """The lock's other job: eight writers, eight readable lines."""
        units = [unit_for(faculty(f"fac-{i}")) for i in range(8)]

        def worker(u):
            Ledger(ledger.path).append(u, QUEUED)

        threads = [threading.Thread(target=worker, args=(u,)) for u in units]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(list(ledger.events())) == 8
        assert len(ledger.index()) == 8

    def test_failed_remediation_is_not_marked_completed(self, ledger):
        """14. Starting, or harvesting nothing, is not completion."""
        record = faculty()
        unit = unit_for(record)
        ledger.append(unit, QUEUED)
        assert ledger.is_complete(unit["idempotency_key"]) is False
        ledger.claim(unit)
        assert ledger.is_complete(unit["idempotency_key"]) is False
        ledger.append(unit, HARVEST_SUCCEEDED)
        assert ledger.is_complete(unit["idempotency_key"]) is False
        ledger.fail(unit, "roster incomplete")
        assert ledger.is_complete(unit["idempotency_key"]) is False
        assert ledger.report()["completed"] == 0

    def test_ledger_preserves_the_final_disposition(self, ledger):
        """15."""
        for rid, disposition in (
            ("a", DISPOSITION_VERIFIED),
            ("b", DISPOSITION_REMOVED),
            ("c", DISPOSITION_AMBIGUOUS),
            ("d", DISPOSITION_NEEDS_REVIEW),
        ):
            record = faculty(rid)
            unit = unit_for(record)
            ledger.claim(unit)
            ledger.settle(unit, record, disposition)

        report = ledger.report()
        assert report["by_result"] == {
            DISPOSITION_VERIFIED: 1,
            DISPOSITION_REMOVED: 1,
            DISPOSITION_AMBIGUOUS: 1,
            DISPOSITION_NEEDS_REVIEW: 1,
        }
        assert report["by_status"] == {VERIFIED_COMPLETE: 3, NEEDS_REVIEW: 1}
        assert report["duplicate_logical_remediations"] == 0

    def test_a_torn_final_line_does_not_destroy_the_audit_trail(self, ledger):
        record = faculty()
        unit = unit_for(record)
        ledger.claim(unit)
        ledger.settle(unit, record, DISPOSITION_VERIFIED)
        with ledger.path.open("a", encoding="utf-8") as fh:
            fh.write('{"idempotency_key": "half-writ')   # crashed mid-append

        assert ledger.is_complete(unit["idempotency_key"])
        assert ledger.duplicate_count() == 0

    def test_a_bumped_gate_is_a_different_logical_unit(self, ledger):
        """The invariant is unit + TARGET GATE. A future gate 3 must be able to
        re-remediate a record gate 2 already settled, without that reading as a
        duplicate."""
        record = faculty()
        unit2 = unit_for(record, to_gate=2)
        unit3 = unit_for(record, to_gate=3)
        assert unit2["idempotency_key"] != unit3["idempotency_key"]
        ledger.claim(unit2)
        ledger.settle(unit2, record, DISPOSITION_VERIFIED)
        assert ledger.claim(unit3) is True
        assert ledger.duplicate_count() == 0

    def test_survives_a_new_process(self, ledger):
        """10 (durability). Proof is on disk, not in memory."""
        record = faculty()
        unit = unit_for(record)
        ledger.claim(unit)
        ledger.settle(unit, record, DISPOSITION_VERIFIED)

        fresh = Ledger(ledger.path)          # a restarted worker
        assert fresh.is_complete(unit["idempotency_key"])
        assert fresh.report()["completed"] == 1

    def test_idempotency_key_is_stable_and_self_describing(self):
        assert idempotency_key("fac-1", 2) == "fac-1@gate2"
        assert unit_for(faculty())["idempotency_key"] == f"fac-1@gate{CURRENT_WORKS_GATE}"


# ---------------------------------------------------------------------------
# 16-18  Re-harvest
# ---------------------------------------------------------------------------

class TestReHarvest:
    def test_withdrawn_records_are_selected_by_the_current_harvest_path(self):
        """16. The remediation reuses `_works_targets`, the supported
        selector, rather than a private list — so a record the withdrawal
        touched is picked up by the same pass a normal harvest uses."""
        from src.collectors.openalex_enrich import _works_targets

        withdrawn = faculty("withdrawn")
        invalidate_record(withdrawn)
        done = faculty("done", gate=CURRENT_WORKS_GATE)
        legacy = faculty("legacy", status=None, gate=None)

        targets = _works_targets([withdrawn, done, legacy], ["uiuc"])
        ids = {t["id"] for t in targets}
        assert "withdrawn" in ids       # withdrawn -> re-harvest
        assert "legacy" in ids          # never stamped -> still a target
        assert "done" not in ids        # judged by the living rule -> skip

    def test_harvest_failure_is_not_verified_completion(self, ledger):
        """17."""
        record = faculty()
        invalidate_record(record)
        unit = unit_for(record)
        ledger.claim(unit)
        ledger.fail(unit, "budget exhausted (confirmed 429)")

        assert ledger.report()["completed"] == 0
        assert not works_are_verified(record)
        # And the record is still in the pending population, so the next run
        # picks it up rather than leaving it stranded.
        assert [u["professor_id"] for u in pending_population([record])] == ["fac-1"]

    def test_a_never_asked_unit_is_not_a_disposition(self):
        """A harvest that did not run must not produce a verdict. `harvested`
        false is `unknown`, never `removed` — the difference between "we asked
        and there is nothing" and "we never asked" is the difference between a
        correction and a fabrication."""
        record = faculty()
        invalidate_record(record)
        assert disposition_for(record, None, harvested=False) == DISPOSITION_UNKNOWN

    def test_rediscovered_paper_without_verified_attribution_stays_blocked(self):
        """18."""
        from src.collectors.openalex_enrich import apply_works

        record = faculty()
        invalidate_record(record)
        # A bare-list answer rediscovers all three titles; none becomes citable.
        apply_works([record], {unit_for(record)["person_key"]: list(_WORKS)})
        assert verified_recent_works(record) == []
        assert not works_are_verified(record)


# ---------------------------------------------------------------------------
# 19-21  The trusted professor record
# ---------------------------------------------------------------------------

class TestTrustedProfessorRecord:
    def test_removed_paper_no_longer_appears_in_the_professor_api(self):
        """19. Through the real projection, not the helper."""
        from backend.routes.opportunities import _redact

        record = faculty(author_id="A-WRONG")
        invalidate_record(record)
        payload = _redact(record)
        md = payload.get("metadata") or {}
        assert "recent_works" not in md
        assert "publication_attribution_status" not in md
        assert "publication_author_id" not in md
        # And the audit trail the withdrawal leaves behind must not become the
        # back door that re-publishes what the strip above removed: it names
        # the gate, the withdrawal time, and the author id we have explicitly
        # stopped standing behind.
        assert "publication_remediation" not in md
        assert "works_gate" not in md
        assert "A-WRONG" not in json.dumps(payload)

    def test_removed_paper_no_longer_appears_on_the_match_card(self):
        """20. The detail/profile surface reads the card projection."""
        from backend.routes.matches import _match_card

        record = faculty()
        invalidate_record(record)
        card = _match_card(record)
        assert "recent_works" not in card
        assert "publication_attribution_status" not in card

    def test_a_verified_paper_still_appears_correctly(self):
        """21. The remediation must not cost a record that is actually fine."""
        from backend.routes.matches import _match_card
        from backend.routes.opportunities import _redact

        record = faculty(gate=CURRENT_WORKS_GATE, author_id="A5000")
        invalidate_population([record])          # a full remediation sweep

        card = _match_card(record)
        assert card["publication_attribution_status"] == VERIFIED_AUTHOR_ID
        assert len(card["recent_works"]) == 2    # card cap, not a removal
        assert (_redact(record)["metadata"]["recent_works"])


# ---------------------------------------------------------------------------
# 22-27  Downstream
# ---------------------------------------------------------------------------
# The exhaustive per-surface sweep lives in tests/test_publication_trust.py,
# whose UNVERIFIED_STATUSES tuple now includes PENDING_REMEDIATION — so every
# surface there is asserted against this status by construction. What follows
# pins the four the contract names explicitly, against a record put into the
# withdrawn state by the REAL invalidation rather than by a hand-set literal.

class TestDownstreamFailsClosed:
    def test_cannot_affect_the_match_score(self):
        """23. Through the real ranker.

        The rule-based ranker reads no publication data at all, which is a
        property worth pinning rather than assuming: a future scorer that
        reached for `recent_works` would silently let a stranger's paper move a
        student's ranking. Scored against a profile whose stated interests are
        the *wrong* papers' topics, a withdrawn record must not out-score the
        same record with no papers at all.
        """
        from src.matcher.ranker import rank_opportunity

        profile = {
            "year": "sophomore", "major": "Electrical Engineering",
            "college": "Grainger College of Engineering",
            "research_interests_text": "long-horizon search agents, geochemical anomalies",
            "desired_fields": ["search agents", "geochemical anomalies"],
            "hard_skills": [], "coursework": [], "seeking_type": ["research"],
            "home_school": "uiuc", "can_cold_email": True, "international_student": False,
        }
        withdrawn = faculty("w")
        invalidate_record(withdrawn)
        paperless = faculty("p", works=None, status=None, gate=None)

        with_papers = rank_opportunity(profile, withdrawn)
        without = rank_opportunity(profile, paperless)
        assert with_papers.final_score == without.final_score
        assert "SearchAuditor" not in json.dumps(
            [with_papers.reasons_fit, with_papers.reasons_gap, with_papers.next_steps]
        )

    def test_cannot_enter_the_line_the_matching_model_reads(self):
        """22. That line is where papers actually reach a model, so that is
        where the exclusion has to be observed."""
        from backend.lib.match_ai import _professor_line

        withdrawn = faculty("wd")
        assert "SearchAuditor" in _professor_line(withdrawn)
        invalidate_record(withdrawn)
        assert "SearchAuditor" not in _professor_line(withdrawn)

    def test_cannot_enter_ask_ai_prompt_context(self):
        """24 + 25. Filtered before the context is built, not after."""
        from backend.routes.cold_email import _format_recent_works

        record = faculty()
        invalidate_record(record)
        assert _format_recent_works(record) == ""

    def test_cannot_influence_resume_tailoring(self, monkeypatch):
        """26. Tailor may quote a professor's paper title as target text, and
        reads publications only through the trust gate: the same record's
        titles are quotable while it is verified and nowhere in the anchors or
        the prompt once trust is withdrawn."""
        import inspect

        from backend.routes import tailor

        captured: list = []
        monkeypatch.setattr(tailor, "chat_completion", lambda messages, **kwargs: captured.append(messages))
        profile = {"name": "A Student", "year": "sophomore", "major": "ECE", "hard_skills": [], "coursework": []}

        def tailor_input(record):
            captured.clear()
            anchors = tailor._snapshot_anchors(record, record)
            tailor._ai_tailor_bullets(profile, record, ["Built a Python EEG parser"], anchors=anchors)
            return [anchor.text for anchor in anchors], json.dumps(captured, ensure_ascii=False)

        record = faculty()
        titles, _ = tailor_input(record)
        assert _WORKS[0]["title"] in titles
        assert invalidate_record(record)
        titles, prompt = tailor_input(record)
        assert not any("SearchAuditor" in title for title in titles)
        assert "SearchAuditor" not in prompt
        source = inspect.getsource(tailor)
        assert "publication_attribution_status" not in source
        assert source.count("recent_works") == source.count("verified_recent_works")

    def test_cannot_enter_a_cold_email(self):
        """27. The claim this whole effort exists to stop.

        "Your recent paper on SearchAuditor…" in an email a student sends under
        their own name, to a professor who did not write it.
        """
        from src.recommender.cold_email import _common_parts

        record = faculty(keywords=(), keyword_source=None)
        invalidate_record(record)
        profile = {"name": "A Student", "year": "sophomore", "major": "ECE",
                   "school": "UIUC", "hard_skills": []}
        parts = _common_parts(profile, record)
        assert not parts.get("recent_works")
        assert "SearchAuditor" not in json.dumps(parts)

    def test_a_withdrawn_paper_cannot_be_the_evidence_that_unlocks_a_draft(self):
        """The gate one level up: a verified paper is one of the things that
        lets the provider personalize at all. A record whose ONLY specific
        signal was its papers must stop qualifying when they are withdrawn,
        or the draft runs and has to invent its specificity."""
        from src.recommender.cold_email import has_source_backed_target_evidence

        record = faculty(keywords=(), keyword_source=None)
        record["description_clean"] = ""
        assert has_source_backed_target_evidence(record) is True
        invalidate_record(record)
        assert has_source_backed_target_evidence(record) is False


# ---------------------------------------------------------------------------
# 28-31  Derived artifacts
# ---------------------------------------------------------------------------

class TestDerivedArtifacts:
    def test_keywords_from_the_discredited_resolution_are_invalidated(self):
        """28 + 30. The sibling derivation.

        `metadata.keywords` stamped derived:openalex_topics came from the SAME
        author resolution that chose the papers. When the re-judgement destroys
        the relationship, the description that rests on the same evidence goes
        with it — otherwise the professor keeps being described by a stranger's
        research areas after the stranger's papers have been taken away.
        """
        record = faculty()
        invalidate_record(record)
        outcome = apply_disposition(record, DISPOSITION_AMBIGUOUS)

        assert outcome["keywords_invalidated"] is True
        # Emptied, not deleted: the field's shape is part of the record
        # contract, and an empty list is what makes the record a target for the
        # next keyword harvest.
        assert record["keywords"] == []
        assert "keywords" not in (record["metadata"].get("inferred_fields") or {})

    def test_scraped_keywords_survive_because_they_share_no_provenance(self):
        """The other half, and the reason this is not a blanket delete: a
        keyword the professor's own page stated is not evidence from OpenAlex
        and is not impeached by anything the re-harvest found."""
        record = faculty(keyword_source=None)
        invalidate_record(record)
        outcome = apply_disposition(record, DISPOSITION_AMBIGUOUS)

        assert outcome["keywords_invalidated"] is False
        assert record["keywords"] == ["magnetic resonance imaging"]

    def test_a_re_verified_record_keeps_its_derived_keywords(self):
        """Destroying the derivation is the cost of destroying the
        relationship. A record the current gate re-verifies has had its
        resolution confirmed, so there is nothing to invalidate."""
        record = faculty()
        invalidate_record(record)
        outcome = apply_disposition(record, DISPOSITION_VERIFIED)
        assert outcome["keywords_invalidated"] is False
        assert record["keywords"] == ["magnetic resonance imaging"]
        assert "publication_remediation" not in record["metadata"]

    def test_invalidating_derived_keywords_keeps_other_inference_stamps(self):
        record = faculty()
        record["metadata"]["inferred_fields"]["eligibility.international_friendly"] = \
            "rule:federal_org"
        assert invalidate_derived_keywords(record) is True
        assert record["keywords"] == []
        assert record["metadata"]["inferred_fields"] == {
            "eligibility.international_friendly": "rule:federal_org"
        }

    def test_invalidating_derived_keywords_leaves_stated_keywords_alone(self):
        record = faculty(keyword_source=None)
        assert invalidate_derived_keywords(record) is False
        assert record["keywords"] == ["magnetic resonance imaging"]

    # 29 + 31, the client match cache, run where the cache does: "discards a
    # page cached before pubtrust-v3 that cites a verified paper" in
    # frontend/src/lib/match-cache.test.ts.

    def test_the_withdrawal_is_recorded_on_the_record_for_audit(self):
        record = faculty(author_id="A-WRONG")
        invalidate_record(record)
        block = record["metadata"]["publication_remediation"]
        assert block["from_gate"] == _OLD_GATE
        assert block["to_gate"] == CURRENT_WORKS_GATE
        assert block["prior_status"] == VERIFIED_AUTHOR_ID
        assert block["prior_author_id"] == "A-WRONG"
        assert block["withdrawn_at"]


class TestNamesakes:
    """Professors a reader listed: the index took them for, or put them together
    with, another person of that name."""

    TOPICS = ("gender politics", "stroke rehabilitation", "electoral systems", "labor dynamics")

    def _listed(self, monkeypatch, review, **fields):
        monkeypatch.setitem(NAMESAKES, "listed", review)
        return faculty("listed", gate=CURRENT_WORKS_GATE, **{"author_id": "A1", "keywords": self.TOPICS, **fields})

    def test_what_was_kept_stays_and_the_rest_goes(self, monkeypatch):
        own, title = _WORKS[1], f"A Example — Politics ({', '.join(self.TOPICS[:3])})"
        record = self._listed(monkeypatch, {"author": "A1", "papers": [own["title"]], "topics": ["gender politics", "electoral systems", "labor dynamics"]})
        record["title"] = title
        bystander = faculty("bystander", gate=CURRENT_WORKS_GATE, author_id="A1", keywords=self.TOPICS)
        untouched = json.dumps(bystander)
        assert take_off_namesakes([record, bystander]) == {"professors": 1, "papers_removed": 2, "topics_removed": 1}
        assert record["metadata"]["recent_works"] == [own] and works_are_verified(record)
        assert record["metadata"]["publication_author_id"] == "A1"
        assert record["keywords"] == ["gender politics", "electoral systems", "labor dynamics"]
        assert record["title"] == "A Example — Politics (gender politics, electoral systems, labor dynamics)"
        assert record["metadata"]["inferred_fields"] == {"keywords": "derived:openalex_topics"}
        assert json.dumps(bystander) == untouched
        after = json.dumps(record)
        assert take_off_namesakes([record]) == {"professors": 0, "papers_removed": 0, "topics_removed": 0}
        assert json.dumps(record) == after

    def test_another_persons_author_is_not_asked_again(self, monkeypatch):
        from src.collectors.openalex_enrich import apply_works
        from src.collectors.uiuc_faculty import _carry_forward_enrichment

        namesake, later_match = "https://openalex.org/A901", "https://openalex.org/A902"
        record = self._listed(monkeypatch, {"author": namesake, "papers": [], "topics": []}, author_id=namesake)
        record["title"] = f"A Example — Politics ({', '.join(self.TOPICS[:3])})"
        take_off_namesakes([record])
        assert record["keywords"] == [] and record["title"] == "A Example — Politics"
        assert not {"recent_works", "publication_attribution_status", "publication_author_id", "inferred_fields"} & set(record["metadata"])
        withdrawn = record["metadata"]["publication_remediation"]
        assert (withdrawn["revoked_author_id"], withdrawn["reason"]) == (namesake, "reviewed_exclusions_cover_every_stored_work")
        next_paper = {"title": "The namesake's next paper", "year": 2026}
        rescraped = {**record, "metadata": {"is_active": True}}
        _carry_forward_enrichment(record, rescraped)
        assert apply_works([rescraped], {record["url"]: {"author_id": namesake, "works": [next_paper]}}) == 0
        # The verdict is about one author. What comes with another one stays.
        assert apply_works([rescraped], {record["url"]: {"author_id": later_match, "works": [next_paper]}}) == 1
        rescraped.update(keywords=["electoral systems"])
        rescraped["metadata"]["inferred_fields"] = {"keywords": "derived:openalex_topics"}
        assert take_off_namesakes([rescraped])["professors"] == 0
        assert verified_recent_works(rescraped) == [next_paper] and rescraped["keywords"] == ["electoral systems"]

    def test_topics_of_an_author_who_was_read_do_not_come_back(self, monkeypatch):
        """The record had no topics when its papers were read, so a harvest of
        topics fills it, and asks the index for the same name."""
        record = self._listed(monkeypatch, {"author": "A1", "papers": []}, keywords=())
        take_off_namesakes([record])
        record.update(keywords=list(self.TOPICS), title="A Example — Politics (two, other, words)")
        record["metadata"]["inferred_fields"] = {"keywords": "derived:openalex_topics"}
        assert take_off_namesakes([record]) == {"professors": 1, "papers_removed": 0, "topics_removed": 4}
        assert record["keywords"] == [] and "inferred_fields" not in record["metadata"]
        assert record["title"] == "A Example — Politics (two, other, words)"

    def test_the_same_author_under_the_long_form_of_the_id(self, monkeypatch):
        """And an entry that names no paper and no topic: nothing was kept."""
        record = self._listed(monkeypatch, {"author": "A1"}, author_id="https://openalex.org/A1")
        assert verified_recent_works(record) == []
        assert take_off_namesakes([record]) == {"professors": 1, "papers_removed": 3, "topics_removed": 4}

    @pytest.mark.parametrize("kept, left", [(["gender politics"], {"inferred_fields"}), ([], set())])
    def test_papers_that_come_after_only_topics_were_read_wait_for_a_reader(self, monkeypatch, kept, left):
        record = self._listed(monkeypatch, {"topics": kept})
        assert verified_recent_works(record) == []
        assert take_off_namesakes([record]) == {"professors": 1, "papers_removed": 3, "topics_removed": 4 - len(kept)}
        # Nobody has read this author, so nothing is said about them.
        assert set(record["metadata"]) == {"is_active", "works_gate"} | left

    def test_right_topics_stay_when_no_paper_is_left(self, monkeypatch):
        record = self._listed(monkeypatch, {"author": "A1", "papers": [], "topics": ["gender politics"]})
        title = record["title"]
        take_off_namesakes([record])
        assert record["keywords"] == ["gender politics"] and record["title"] == title
        # No verdict on the author, who is partly this professor.
        assert set(record["metadata"]) == {"is_active", "works_gate", "inferred_fields"}

    def test_the_own_pages_topics_and_papers_nobody_sees_are_left_alone(self, monkeypatch):
        stated = self._listed(monkeypatch, {"topics": []}, keyword_source=None, status=None)
        unseen = self._listed(monkeypatch, {"topics": []}, status=None)
        before = json.dumps(stated), unseen["metadata"]["recent_works"]
        assert take_off_namesakes([stated]) == {"professors": 0, "papers_removed": 0, "topics_removed": 0}
        assert take_off_namesakes([unseen]) == {"professors": 1, "papers_removed": 0, "topics_removed": 4}
        assert (json.dumps(stated), unseen["metadata"]["recent_works"]) == before
        assert "inferred_fields" not in unseen["metadata"]

    def test_the_command_writes_only_with_save(self, monkeypatch):
        written = []
        monkeypatch.setattr(driver, "save_shards", lambda _shards, touched: written.extend(sorted(touched)) or sorted(touched))
        for args in ([], ["--save"]):
            shards = {"asu": [faculty("other")], "uiuc": [self._listed(monkeypatch, {"topics": []})]}
            monkeypatch.setattr(driver, "load_shards", lambda shards=shards: shards)
            assert driver.main(["namesakes", *args]) == 0
            assert written == (["uiuc"] if args else [])


# ---------------------------------------------------------------------------
# Manual review routing
# ---------------------------------------------------------------------------

class TestManualReview:
    def test_unsettled_units_reach_the_review_queue_with_evidence(self, ledger):
        settled = faculty("settled")
        unclear = faculty("unclear")
        for record, disposition in ((settled, DISPOSITION_VERIFIED),
                                    (unclear, DISPOSITION_AMBIGUOUS)):
            unit = unit_for(record)
            ledger.claim(unit)
            ledger.settle(unit, record, disposition)

        queue = ledger.manual_review_queue()
        assert [row["professor_id"] for row in queue] == ["unclear"]
        row = queue[0]
        assert row["reason"] == DISPOSITION_AMBIGUOUS
        assert row["review_status"] == "open"
        assert row["school"] == "uiuc"
        assert row["dedup_key"].startswith("manual_review:publication_attribution:")
        assert row["from_gate_version"] == _OLD_GATE

    def test_a_queued_review_does_not_restore_trust(self):
        record = faculty()
        invalidate_record(record)
        apply_disposition(record, DISPOSITION_NEEDS_REVIEW)
        assert verified_recent_works(record) == []


# ---------------------------------------------------------------------------
# The pipeline enforces the invariant without anyone running a script
# ---------------------------------------------------------------------------
# §2 of the contract. The refresh pass itself is exercised end to end by
# test_post_merge_pass_withdraws_superseded_publication_trust in
# tests/test_refresh_all.py.

class TestPipelineEnforcement:
    def test_the_pass_is_idempotent_over_a_clean_corpus(self):
        clean = [faculty("a", gate=CURRENT_WORKS_GATE), faculty("b", status=None, gate=None)]
        assert invalidate_population(clean) == {
            "professors_withdrawn": 0, "relationships_withdrawn": 0
        }


# ---------------------------------------------------------------------------
# The driver: scripts/remediate_publications.py
# ---------------------------------------------------------------------------

_spec = importlib.util.spec_from_file_location(
    "remediate_publications",
    Path(__file__).resolve().parents[1] / "scripts" / "remediate_publications.py",
)
driver = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(driver)


_NO_GATE = object()


class TestApplyDriver:
    """`apply` run through the real CLI against an in-memory one-shard corpus."""

    def _apply(self, tmp_path, monkeypatch, *, works_gate=CURRENT_WORKS_GATE):
        record = faculty()
        invalidate_record(record)
        before = json.dumps(record, sort_keys=True)
        written: list[list[str]] = []
        monkeypatch.setattr(driver, "load_shards", lambda: {"uiuc": [record]})
        monkeypatch.setattr(
            driver, "save_shards",
            lambda _shards, touched: written.append(sorted(touched)) or sorted(touched),
        )

        mapping = tmp_path / "works.json"
        mapping.write_text(json.dumps({
            unit_for(record)["person_key"]: {
                "author_id": "A5000",
                "works": [{"title": "Real MRI Paper", "year": 2026}],
            },
        }), encoding="utf-8")
        manifest = {
            "schools_requested": ["uiuc"],
            "schools_answered": ["uiuc"],
            "budget_exhausted": False,
            "reasons": {},
            "mapping_entries": 1,
        }
        if works_gate is not _NO_GATE:
            manifest["works_gate"] = works_gate
        manifest_path = tmp_path / "manifest.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        ledger = tmp_path / "ledger.jsonl"

        rc = driver.main([
            "--ledger", str(ledger), "apply", str(mapping),
            "--manifest", str(manifest_path), "--save",
        ])
        return rc, record, before, written, ledger

    @pytest.mark.parametrize(
        "works_gate", [CURRENT_WORKS_GATE - 1, _NO_GATE], ids=["older_gate", "no_gate"],
    )
    def test_refuses_a_harvest_the_current_gate_did_not_choose(
        self, tmp_path, monkeypatch, works_gate,
    ):
        """apply_works stamps works_gate at the CURRENT gate on every write, so
        papers an older rule chose would land certified by a rule that never
        judged them. A manifest that does not name the current gate cannot show
        which rule chose its papers."""
        rc, record, before, written, ledger = self._apply(
            tmp_path, monkeypatch, works_gate=works_gate,
        )
        assert rc == 2
        assert json.dumps(record, sort_keys=True) == before
        assert written == []
        assert not ledger.exists()

    def test_lands_the_same_harvest_when_the_current_gate_chose_it(self, tmp_path, monkeypatch):
        """The control: identical files, current gate, and the unit settles."""
        rc, record, _before, written, ledger = self._apply(tmp_path, monkeypatch)
        assert rc == 0
        assert record["metadata"]["works_gate"] == CURRENT_WORKS_GATE
        assert [w["title"] for w in verified_recent_works(record)] == ["Real MRI Paper"]
        assert written == [["uiuc"]]
        entry = Ledger(ledger).index()[unit_for(record)["idempotency_key"]]
        assert (entry["status"], entry["result"]) == (VERIFIED_COMPLETE, DISPOSITION_VERIFIED)


class TestInvalidateKeywordsDriver:
    """`invalidate-keywords` run through the real CLI against in-memory shards.

    For withdrawn professors whose derived topics a reviewer read and found to
    be someone else's, ahead of a re-harvest that may never reach them.
    """

    def _run(self, monkeypatch, shards, *args):
        written: list[str] = []
        monkeypatch.setattr(driver, "load_shards", lambda: shards)
        monkeypatch.setattr(
            driver, "save_shards",
            lambda _shards, touched: written.extend(sorted(touched)) or sorted(touched),
        )
        return driver.main(["invalidate-keywords", *args]), written

    @staticmethod
    def _withdrawn(rid, **kwargs):
        record = faculty(rid, **kwargs)
        invalidate_record(record)
        return record

    def test_clears_the_named_records_derived_keywords_and_nothing_else(self, monkeypatch):
        named = self._withdrawn("named")
        bystander = self._withdrawn("bystander")
        before = json.dumps(named, sort_keys=True)
        untouched = json.dumps(bystander, sort_keys=True)

        rc, written = self._run(
            monkeypatch, {"uiuc": [named, bystander]}, "--professors", "named", "--save",
        )

        assert rc == 0
        assert written == ["uiuc"]
        assert named["keywords"] == []
        assert "inferred_fields" not in named["metadata"]
        # Only the keywords and their stamp moved: the withdrawn papers, the
        # status and the audit block are the re-harvest's, not this command's.
        named["keywords"] = ["magnetic resonance imaging"]
        named["metadata"]["inferred_fields"] = {"keywords": "derived:openalex_topics"}
        assert json.dumps(named, sort_keys=True) == before
        assert json.dumps(bystander, sort_keys=True) == untouched

    @pytest.mark.parametrize("problem", ["stated", "trusted", "absent"])
    def test_refuses_the_whole_run_over_one_record_it_may_not_clear(self, monkeypatch, problem):
        """Source-stated keywords share no provenance with the withdrawn papers,
        and a record whose papers are trusted has a resolution the current gate
        confirmed. Either way nothing is written, the valid ids included."""
        records = {
            "stated": self._withdrawn("problem", keyword_source=None),
            "trusted": faculty("problem", gate=CURRENT_WORKS_GATE),
            "absent": faculty("someone-else", gate=CURRENT_WORKS_GATE),
        }
        named = self._withdrawn("named")
        other = records[problem]
        snapshots = [json.dumps(r, sort_keys=True) for r in (named, other)]

        rc, written = self._run(
            monkeypatch, {"uiuc": [named, other]},
            "--professors", "named,problem", "--save",
        )

        assert rc == 2
        assert written == []
        assert [json.dumps(r, sort_keys=True) for r in (named, other)] == snapshots

    def test_without_save_it_reports_and_writes_nothing(self, monkeypatch):
        rc, written = self._run(
            monkeypatch, {"uiuc": [self._withdrawn("named")]}, "--professors", "named",
        )
        assert rc == 0
        assert written == []

    def test_a_second_run_changes_nothing(self, monkeypatch):
        named = self._withdrawn("named")
        shards = {"uiuc": [named]}
        self._run(monkeypatch, shards, "--professors", "named", "--save")
        after_first = json.dumps(named, sort_keys=True)

        rc, written = self._run(monkeypatch, shards, "--professors", "named", "--save")

        assert rc == 0
        assert written == []
        assert json.dumps(named, sort_keys=True) == after_first
