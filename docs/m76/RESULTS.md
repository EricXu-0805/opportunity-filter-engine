# M76 Results

**No benchmark result exists yet.** No label, sample or evaluation exists. The offline PX1–PX3 pilot has produced a local frozen ranking and blank annotation sheets (PROJECT_LOG E-046); it measures nothing until the owner labels them. This file records what is established and where each future result will go. Every table must carry its tier banner (see EVALUATION_PROTOCOL.md §10); AI-generated labels are never presented as independent human ground truth.

## Foundation verification (2026-10-14)

| Check | Result |
|---|---|
| Branch | `feature/m76-match-benchmark` at `c99142c2` = remote `main`, 0 ahead / 0 behind before M76 files |
| M76 tests | 254 passed (annotator 18, clock 9, docs 11, manifest 11, packets 59, pilot 19, private guard 36, profiles 22, sheets 22, spend 9, validators 38) |
| Lint | `ruff check backend src tests` passes (ruff 0.7.4, the CI version) |
| Mutation checks | 5 of 5 deliberate breakages detected by tests |
| Existing matcher suites | 486 passed, 7 skipped, 2 failed in the old iCloud environment (E-007, E-008); 488 / 7 / 0 after migration |
| Production behavior | Unchanged: the only tracked file modified is `.gitignore`; nothing outside `src/benchmarks`, `tests/test_m76_*`, `scripts/match_benchmark.py` and `docs/m76` was added; no production module imports the benchmark package (tested) |
| API / network | None used. Dry-run runs under a socket guard |

## Migration verification (2026-10-19)

Development moved to `~/Developer/opportunity-filter-engine` (standalone shallow clone at `c99142c2`, outside iCloud). Details and evidence: PROJECT_LOG E-015 to E-025.

| Check | Result |
|---|---|
| M76 files restored | 40 of 40 match the backup manifest; `.gitignore` byte-identical to the original |
| Corpus | 117 shards, 411 MB, 144,519 records, all readable; 2,099 tracked files, none evicted |
| M76 tests | 254 passed; `ruff check backend src tests` passes |
| Existing matcher suites | **488 passed, 7 skipped, 0 failed** (the two earlier failures were caused by evicted files and now pass) |
| Independence | Own `.git`, no alternates, no reference to the old repo, fsck clean |
| Old worktrees | Untouched |

## Baselines

| Baseline | Status |
|---|---|
| B1 Verified production deployment and configuration | SHA `42d77e64` verified 2026-10-13 (equal to remote `main` that day). Not re-checked 2026-10-14. Served `matcher_version`, `OFE_*` overrides and corpus digest: **unverified** |
| B2 Local reproducible frozen-ranking | Not run |
| B3 Human-labeled recommendation quality | Not run |

No local run may be called production-equivalent until SHA, served `matcher_version`, release flags, `OFE_*` environment and corpus digest are shown to match.

## Pilot (24 pairs)

Prepared, not executed. Results will be recorded here as descriptive pilot statistics, kept apart from formal agreement:

| Measure | Result |
|---|---|
| Evidence quality | not run |
| Claude–Emily agreement | not run |
| Repeat-subset stability | not run |
| Cost and latency per pair | not run |
| Go / conditional / no-go | not decided |

## Formal benchmark

Not started. Tables to be filled per tier: LLM-judged, human-reviewed, human-only; AI–human, intra-rater and AI–AI agreement reported separately.
