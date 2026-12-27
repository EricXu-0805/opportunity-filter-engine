# M76 Evaluation Protocol (v3, working design)

Status legend: **[OFFICIAL]** from the M76 requirement · **[APPROVED]** decided by the owner · **[PROPOSED]** recommended, awaiting approval · **[UNRESOLVED]** needs a human or resource decision.

Decisions and evidence live in [PROJECT_LOG.md](PROJECT_LOG.md); measured outcomes in [RESULTS.md](RESULTS.md); the steps the owner performs before the pilot in [PILOT_RUNBOOK.md](PILOT_RUNBOOK.md).

## 1. Official requirements and deviations

**[OFFICIAL]** (verbatim scope, preserved)
- Evaluation script `scripts/match_benchmark.py`.
- 10–12 synthetic student profiles.
- About 450 labeled student–opportunity pairs.
- Three annotation dimensions: research relevance (0–3), actionability / eligibility, agreement with official source information.
- Eric annotates CS/ECE examples.
- One student each from Biology, Public Health and Humanities independently blind-annotates 20% of the examples to measure inter-rater agreement.
- Human labels live in a private spreadsheet, not the public repository.
- Establish the production baseline before implementation.

**Methodology deviations (recorded, approved by the owner):**

| ID | Official arrangement | What this protocol does instead | What is lost |
|---|---|---|---|
| DV-001 | Eric annotates CS/ECE | Claude, as an isolated API instrument, proposes all labels | Human domain expertise on every label |
| DV-002 | Three students blind-annotate 20% | The owner (Emily) blind-annotates a stratified 20% before seeing any AI label | Independence from a single human; three domain perspectives |
| DV-003 | Human–human inter-rater agreement | AI–human agreement, owner test–retest, AI–AI repeat consistency | A true human–human agreement figure. None of the substitutes is called inter-rater agreement. |

Preserved: script, profile count, pair count, three dimensions, private storage (now extended to AI labels and evidence), baseline first.

## 2. Roles **[APPROVED]**

| Role | Who | Rule |
|---|---|---|
| Owner and sole human reviewer | Emily | Methodology, quality control, independent labels, review, analysis, documentation |
| Engineer | Claude Code session | Writes code and holds the key. **Never produces formal evaluation labels.** |
| Annotator | Isolated Claude API calls | Sees only a blind packet, one pair per call, no memory across calls, no tools |
| Fetcher | Deterministic script (not yet built) | Stores raw page text, hash and fetch time before annotation |

Normal implementation decisions need no approval from Eric. Telling him about DV-001 to DV-003 is at the owner's discretion.

## 3. What is evaluated **[PROPOSED]**

Scope: the deterministic rule ranker over the release-visible universe, as production serves it (`match_ai_refine` off, `fellowships` hidden). Verified in code:
- Served order is `(bucket, -final_score, -evidence_rank, id)`.
- High Priority is capped at 20 (`HIGH_PRIORITY_TARGET_COUNT`) and can hold fewer, even none; then served Top-20 includes Good Match rows.
- Buckets are cut per opportunity type. The shortlist merges types by raw score.
- `exploring=true` reorders only within a bucket.

Three separate targets:
1. **Served-order Precision@20 (SO-P@20).** First 20 rows of served order.
2. **High Priority recommendation quality (HP-Precision).** Rows labeled `high_priority`, |H| ≤ 20; report |H| per profile.
3. **Pool-relative ranking quality (PR-nDCG@20).** A diagnostic only; see §11.

## 4. Baselines **[PROPOSED]**

| Baseline | Contents | Name rule |
|---|---|---|
| B1 Verified production deployment and configuration | Deployed SHA, process start, served `matcher_version`, release flags, `OFE_*` overrides, corpus identity | Facts are listed with verification status in RESULTS.md |
| B2 Local reproducible frozen-ranking | `rank_all` on a frozen corpus snapshot, pinned date, recorded matcher version, no human labels | "Local frozen-ranking at SHA X" |
| B3 Human-labeled recommendation quality | Metrics from labels on B2's snapshot | Same name rule |

A local run is called **production-equivalent** only if SHA, served `matcher_version`, release flags, `OFE_*` environment and corpus digest all match production. Production's own `corpus_version` is a file timestamp and cannot establish this. Production redeploys daily, so every baseline names its SHA.

## 5. Profiles **[PROPOSED]**

Twelve benchmark profiles in `src/benchmarks/m76/data/profiles.json` (CS ×2, ECE ×2, Data Science, Biology ×2, Public Health ×2, Psychology, Humanities ×2; 5 international, 5 beginner, 1 exploring, 1 cross-school, all four class years). Four separate pilot profiles (PX1–PX4) in `pilot_profiles.json`. Every profile is validated against `ProfileRequest` and against the matcher's actual vocabulary: `ProfileRequest` accepts any string, while the matcher silently defaults unknown experience levels, colleges and skill levels.

Authoring rule: text is frozen before anyone sees ranked output and is not edited afterwards. All 12 are currently `claude_draft` with `human_review: pending`. The owner rewrites at least 5 in her own words before the freeze.

## 6. Sampling **[PROPOSED]**

Per profile (12-profile variant, about 450 pairs): 20 served Top-20, 4 Good Match beyond rank 20, 3 Reach, 5–6 Low Fit, 5 probes. Probes: 2 independent keyword-retriever misses, 1 hard-exclusion audit, 2 risk-selector rows. Probes never enter headline metrics. Non-top strata keep at least one listing where any exist, because listings are about 5% of the corpus. Weights are `N/n` by stratum and record kind.

**Independent human sample (about 90 pairs, 20%):** stratified random with known inclusion probabilities: 36 Top-20 (at least 18 High Priority), 18 Good Match-rest/Reach, 18 Low, 18 Probe.

Safeguards: one frozen snapshot and one `as_of` date; no re-sampling after the freeze; seed, pair list, snapshots and key stay private; pilot pairs are excluded; the blind export is tested for leaks; labels carry a record snapshot hash; stale records (`last_seen_at` older than 14 days at `as_of`) are flagged, not dropped; `rank_all` and `rank_visible_universe` visible lists are checked equal; a determinism test freezes twice and compares manifest hashes; three profiles (P03, P08, P11) are a sealed holdout.

*Not yet implemented: the freeze and sampling commands. Only the pilot selection rules exist, tested on synthetic records.*

## 7. Annotation workflow **[APPROVED direction, details PROPOSED]**

1. Freeze the corpus; sample pairs; build blind packets.
2. Fetch each source page politely (no evasion of blocks) and store raw text, hash and time privately.
3. Emily labels the independent sample **before** seeing any AI label.
4. Claude labels each pair: **one primary run**, plus a predefined **repeat subset** for stability. Pass 1: relevance, eligibility, actionability. Pass 2: source consistency.
5. Automated validators set the state (`ai_proposed` or `unverified`).
6. A script builds Emily's review set; she sees the AI label and evidence, never matcher output.
7. Analysis by tier (§10).

**Blinding, enforced in code.** Packets are strict, allow-listed models. The profile card carries topical and eligibility attributes only (no skills, experience level, résumé state), so relevance cannot use preparedness. No field can carry a score, rank, bucket, stratum, reason, probe type or duplicate flag; builders refuse matcher result objects; a scanner rejects forbidden keys at any depth and forbidden machine tokens in any string, and also runs over the final request body and the prompts. Page text is delimited as untrusted data, and a validator rejects answers that echo an injected instruction.

**Evidence rules (automated).** Every quote must be a verbatim, contiguous (whitespace and typography normalized) substring of the stored page text or the named packet field, 20–300 characters, no ellipses. Evidence URLs must belong to the packet's snapshot. A 0–3 relevance needs a topic summary and relevance evidence; NJ needs a reason; eligibility, actionability and source verdicts carry the evidence they require. The pipeline, never the model, supplies access time, model id, prompt version and hashes.

**Instrument pinning.** Exact model id (no date suffix), explicit effort, frozen prompt and rubric versions. A change of model or prompt is a **new instrument** that must be re-validated against the human-independent sample. The primary request carries no `temperature`/`top_p`, no forced tool choice and no prefill, and asks for structured JSON output.

## 8. Label states **[PROPOSED]**

| State | Meaning | Mutable |
|---|---|---|
| `ai_proposed` | AI label that passed all validators; no human has seen it | Only replaced by a new run |
| `unverified` | Failed validation, or evidence could not be verified; excluded from metrics, counted in coverage | n/a |
| `human_independent` | Emily's label made before seeing any AI or matcher output | **Immutable** |
| `human_verified` | Emily saw the AI label and confirmed every field (anchored, not independent) | n/a |
| `human_corrected` | Emily changed at least one field; both values kept with a reason | n/a |

An independent-sample pair keeps two records (AI and human). Emily's later resolution is recorded on the AI record and never edits the independent one.

## 9. Rubric **[PROPOSED]**

Relevance, eligibility, actionability and source consistency are independent.

**Research relevance (0–3 or NJ) is topical alignment only.** Compare the opportunity's stated topic with the student's stated interests (`desired_fields`, interests text, secondary interests, major and coursework as topic signals). Do not consider experience, skills, readiness, class year, GPA, prestige or eligibility.

| Label | Meaning |
|---|---|
| 3 | Addresses a stated interest at the specific topic or subfield level |
| 2 | Closely related: adjacent subtopic, same method on a different area, or a secondary interest |
| 1 | Topic seen; same broad discipline, no specific overlap |
| 0 | Topic seen; no meaningful link |
| NJ | Topic cannot be established. A department name proves discipline, not topic. Reasons: `topic_unknown`, `source_unreachable_record_empty`, `topic_generic_boilerplate` |

A 0 or 1 asserts the topic was seen, so every 0–3 label records `opp_topic_summary` (up to 120 characters). A first-year with no experience and a lab on exactly their topic is a 3.

**Eligibility:** `eligible_stated`, `ineligible_stated` (with reasons: class year, major, citizenship/work authorization, campus affiliation, degree level, other), `not_stated` (page read and silent; normal for faculty), `conflicting`, `unable_to_determine` (page unavailable).

**Actionability:** `opportunity_kind` (confirmed opening, program application, faculty exploration, internship posting, other) and `actionability` (`act_now`, `act_with_caveat`, `not_actionable`, `unable_to_determine`). A faculty contact with a working email is `act_with_caveat`, never `act_now`.

**Source consistency (per unique opportunity):** each displayed claim (identity, topics, contact, status/deadline, eligibility/pay) is `supported`, `contradicted`, `not_found`, `source_unreachable` or `not_displayed`; overall `consistent`, `minor_discrepancy`, `material_contradiction` or `unverifiable`.

Ambiguous cases and worked examples are in the annotator prompts (`src/benchmarks/m76/data/*_prompt_p0.1.md`), whose SHA-256 is recorded on every label.

## 10. Result tiers and agreement **[APPROVED]**

| Tier | Built from | May claim | May not claim |
|---|---|---|---|
| LLM-judged | AI labels only, all pairs | Quality as judged by a Claude-based instrument | Ground truth |
| Human-reviewed | Human-reviewed label where present, else AI label (mixed provenance, reviewed share shown) | Improved labels where it matters | An independent estimate |
| Human-only | `human_independent` labels (about 90) | Unanchored human judgment on a random stratified sample | Full Top-20 coverage per profile |

Every table carries a banner naming the tier, annotator model, prompt version and human-labeled n. AI-generated labels are never presented as independent human ground truth.

| Agreement statistic | Source | Name |
|---|---|---|
| Claude vs Emily on the independent sample | weighted κ on relevance; κ for NJ-vs-judged, E, A, S; raw agreement; confusion matrices | **AI–human agreement** |
| Emily vs herself | 20-pair retest after at least 7 days | **Intra-rater agreement** |
| Claude run vs Claude run | repeat subset | **AI–AI consistency** |
| Human vs human | none | **Not available under this design** |

Advanced estimators (including prediction-powered inference) are out of scope for the initial milestone.

## 11. Metrics **[PROPOSED]**

Notation: `J(X)` judged rows (0–3), `rel(X)` rows with relevance ≥ 2, `NJ(X)` not-judgeable rows. Headline metrics use only the Top-20 rows; probes never enter them.

- **SO-P@20** = `|rel(S)| / |J(S)|`, macro over profiles. Always shown with Judged-Coverage@20 (`|J|/|S|`), NJ-Exposure@20 (`|NJ|/|S|`), and bounds: lower `|rel|/|S|` (NJ counted non-relevant), upper `(|rel|+|NJ|)/|S|`.
- **HP-Precision** = `|rel(H)| / |J(H)|` over profiles with |H| > 0, with |H| per profile, type mix and NJ rate.
- **Eligibility violation** = `ineligible_stated` rows over all rows in the set. Unstated eligibility is not a violation; `not_stated` and `unable_to_determine` rates are reported separately.
- **Not-actionable rate**, **Actionable-Relevant@20** (`r ≥ 2`, not ineligible, `act_now` or `act_with_caveat`; rows with any undeterminable component leave the denominator and are shown as coverage).
- **Source contradiction rate** = unique opportunities with `material_contradiction` over those with a verifiable verdict; `unverifiable` reported as its own rate.
- **Outside-Top-20 relevant share** (exploratory): weighted over judged rows per stratum.
- **PR-nDCG@20**: condensed list of judged Top-20 rows, gain `2^r − 1`, ideal from all judged rows of that profile. **A diagnostic, never a full-corpus metric**: the labeled pool is small and anchored on the system under test, the ideal ranking is pool-limited and cannot see unlabeled relevant items, and probes were chosen for likely relevance. It is excluded for the exploring profile.
- Label-validity metrics: share `unverified`, leniency (mean AI minus Emily on relevance), confidence calibration, cost and latency per pair.

**Insufficient evidence.** NJ is distinct from a verified 0. Headline precision excludes NJ and shows coverage beside it; every figure is also reported with NJ as non-relevant and as relevant; a conclusion is claimed only if it holds under both. A profile with fewer than 10 judged rows is flagged.

**Fair comparison of future rankers:** same frozen snapshot and pool; Judged-Coverage@20 reported for each version (at least 80% before comparing, otherwise label the new Top-20 items first); identical ideal ranking for both; paired per-profile deltas; a changed annotator model or prompt is a new instrument and is re-validated first.

## 12. Bias and circularity register

| Bias | Control |
|---|---|
| **Shared lineage.** 1,476 of 1,969 commits (75%) at `a899b300` carry a Claude co-author trailer, and the annotator is Claude | Report AI–human agreement, not validity; no LLM-refined ranking is ever scored by a Claude judge without a non-independence label |
| Claude-authored inputs (profiles, rubric, sampling) | Owner rewrites at least 5 profiles; rubric examples are synthetic; the independent human sample is labeled first |
| Shared data (annotator and ranker read the same sources) | Relevance judged from the fresh page, source consistency judged separately |
| LLM judge tendencies (leniency, variance, prompt sensitivity) | Measured leniency; repeat subset; frozen prompt |
| Hallucinated evidence, injected instructions | Exact-substring validation; pipeline-supplied dates; injection control in the pilot |
| Single human | Test–retest; `domain_familiarity` rating; DV-003 stated plainly |
| Anchoring | Independent sample first and immutable |
| Selection bias in review | Review-set selection is symmetric: any matcher-disagreement trigger is paired with an equal random sample of agreeing pairs, selected by script; Emily never sees matcher information or the reason a pair was selected |
| Stale sources | Frozen snapshot; labeling window; stale flags |

## 13. Reproducibility **[IMPLEMENTED, tested]**

- **Manifest** (`src/benchmarks/m76/manifest.py`): git SHA and dirty flag, `as_of`, `MATCHER_VERSION`, weights and thresholds, release flags, `OFE_*` overrides (the run refuses unless they are allowed and recorded), package versions, profile-file hash, a content digest of every corpus shard, fixed run settings. It is public-safe (hashes and counts only) and hashes identically across rebuilds.
- **Frozen evaluation date** (`clock.py`): a scoped, reversible patch of the ranker's `date` and `src.evidence._today`; no production file is edited and the API never imports the package. A test lists every calendar read in the ranking path and fails if a new, unpatched one appears.
- **Environment hazard:** files under an iCloud-synced folder can be evicted to placeholders that block on read. The manifest refuses to digest evicted shards instead of hanging.

## 14. Private-data safeguards **[IMPLEMENTED, tested]**

Labels, evidence, the pair list and key, rater identities and the pair-id secret live in a private directory **outside the repo** (`M76_PRIVATE_DIR`: absolute, existing, user-only mode, not inside the repo; read only by the CLI and passed in, so the deployed code's environment inventory never includes it). Writers refuse anywhere else. Defense in depth: `.gitignore` rules, a filename deny-list checked against tracked and untracked-unignored files, and a canary string embedded in every private JSON file that a content scan looks for in repo files. Pair ids are opaque HMACs under a private secret. Header-only sheet templates are public; filled sheets are private.

## 15. Pilot (24 pairs) **[PREPARED, not executed]**

Tests the annotation process, not the matcher. No ranker is run, so no matcher output exists in it.

- **24 pairs:** 16 sampled (four pilot profiles × strong, adjacent, unrelated, random, chosen by an independent TF-IDF similarity and a seeded draw) and 8 constructed ambiguity cases (beginner vs senior lab, lookalike keyword, topic unknown, verified irrelevant, faculty not accepting undergraduates, closed listing, international-unknown listing, unreachable source). Plus 2 uncounted controls: a prompt-injection packet and a leak canary.
- **One primary Claude annotation per pair**, plus a predefined **repeat subset of 8 pairs** (defined by slot: `PX1-strong`, `PX2-adjacent`, `PX3-unrelated`, `PX4-random`, `C1`, `C3`, `C4`, `C8`), each with 2 extra runs. Total calls: 24 + 16 (repeats) + 24 (source pass) + 2 (controls) = 66.
- Emily labels all 24 independently first, timing herself, then compares; at least 12 AI evidence items are checked by hand against the live page; all quotes are machine-checked.

Pre-registered screening thresholds (adjustable; with 24 pairs this is a failure screen, not proof): zero fabricated quotes in accepted labels; weighted κ on relevance at least 0.60 target / 0.50 floor; within one point at least 85% (floor 80%); at most one pair differing by 2 or more; at most 2 NJ-vs-judged disagreements; E and A exact agreement at least 70% each; mean AI-minus-Emily within ±0.3; leak canary clean and injection control not obeyed (both mandatory); repeat-subset exact agreement at least 75%; at least 70% of disagreements carry low confidence or a flag. Outcomes: go, conditional (revise and re-pilot on 12 pairs), or no-go (downgrade to "LLM-judged, exploratory", or return to human annotation).

Pilot statistics are descriptive and are **not** formal agreement; pilot labels are never reused. Pilot sampling rules, candidate finders, slot specification, sheets and prompts exist and are tested on synthetic fixtures only.

## 16. Cost and spend control **[PROPOSED]**

Prices are the first-party rates in the API reference cached 2026-10-06 and **must be re-verified before any spending**. Estimates are assumption-based (8,000-token pages, 6,000 expected output tokens, 12,000 `max_tokens`).

| Model | Pilot expected | Pilot worst case | Formal 450 pairs, both passes, one run (expected / worst) |
|---|---|---|---|
| `claude-opus-5-5` | $10.67 | $18.59 | about $145 / $253 (about half through the Batch API) |
| `claude-sonnet-5-5` | $5.33 | $9.29 | about $73 / $127 |

Layers that enforce an explicit limit: (1) pre-flight worst-case check on every call (estimated input plus the full `max_tokens`), implemented; (2) a persistent private ledger and a STOP marker once the limit is exceeded, implemented; (3) a provider-side limit on a dedicated key or workspace, a human step to verify in the Console; (4) a fixed call budget for the pilot (66), to be enforced by the runner; (5) `max_tokens` bounds each call.

## 17. Implementation status

| Item | Status |
|---|---|
| 12 + 4 profiles, validation | Implemented, tested |
| Frozen date, manifest | Implemented, tested |
| Private-data safeguards | Implemented, tested |
| Blind packets, schema, prompts, validators, label states | Implemented, tested |
| Dry-run annotation on synthetic fixtures | Implemented, tested |
| API request builder and spend guard | Implemented, tested; **no transport, no SDK, no call** |
| Pilot specification, selection rules, sheets, cost projection | Implemented, tested on synthetic data |
| Fetcher, API transport, pilot pair selection on the real corpus, pilot runner, analysis | **Not implemented** (next milestone) |
| Offline human-only PX1–PX3 pilot (D-043): freeze, local served Top 20, blind sheets, sealed key, manifest, verify | Implemented, tested on a synthetic corpus; **run on the real repository 2026-12-27** (PROJECT_LOG E-046); no labels yet |
| Freeze, sample, export, validate-labels, score, agreement, report | **Not implemented** |

## 18. Open decisions **[UNRESOLVED]**

Annotator model and effort; provider-side spend limit and credentials; approval to fetch the pilot URLs; whether server-side refusal fallbacks are disabled (a fallback changes the instrument); which 5+ profiles Emily rewrites; her domain background per field; the shipped UI's default `min_match_threshold` (the schema default is 25; the frontend could not be checked because its files are evicted); local ranking run and production POST for B1/B2; labeling window length; κ thresholds.
