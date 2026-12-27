# M76 Pilot Runbook

What the owner does before the 24-pair pilot can run, and what the pilot needs from the tooling. Nothing here has been executed. See [EVALUATION_PROTOCOL.md](EVALUATION_PROTOCOL.md) §15 for the design.

## A. Steps for the owner (in order)

1. **Get the repository out of iCloud.** The worktree lives under `~/Desktop`, and 1,209 of its 2,099 tracked files (including 55 corpus shards) are evicted placeholders that block on read. Either move the worktree to a folder iCloud does not manage (for example `~/dev/`), or turn off "Desktop & Documents Folders" syncing, then make sure files are downloaded. Check with `ls -lO <file>`: a `dataless` flag means evicted. The manifest refuses to run on evicted shards.
2. **Use Python 3.11 or newer.** CI runs 3.11; the system `python3` is 3.9. Create a venv and `pip install -r requirements.txt`. Do **not** add `anthropic` to `requirements.txt` (it feeds the Render deploy); install it only in your local tooling environment when the transport milestone lands.
3. **Create the private directory outside the repo** and export it:
   `mkdir -p ~/m76-private && chmod 700 ~/m76-private && export M76_PRIVATE_DIR=$HOME/m76-private`
   Then run `python scripts/match_benchmark.py guard` (all lists must be empty and the private directory shown ready) and `python scripts/match_benchmark.py init-private` (creates the pair-id secret; contents are not printed).
4. **Create a dedicated Anthropic API key** for M76 only, in a workspace you can put a **provider-side spend limit** on (verify the exact setting in the Console). Export it as `ANTHROPIC_API_KEY` in your own shell. Never paste it into a chat or a file in the repo.
5. **Choose the spend ceiling** and set the provider-side limit at or just above it. Proposed pilot ceiling: **$40** (projection: expected about $11, worst case about $19 for `claude-opus-5-5`; run `python scripts/match_benchmark.py pilot-plan` for the current numbers and re-verify prices first).
6. **Choose the annotator model and effort.** Proposed: `claude-opus-5-5` at effort `high`, `max_tokens` 12,000. A cheaper comparator (`claude-sonnet-5-5`) is optional and off by default.
7. **Approve outbound fetching** of about 24–30 public university pages, rate-limited, one request per page, no evasion of blocks or paywalls.
8. **Review the pilot profiles** (`src/benchmarks/m76/data/pilot_profiles.json`) and, separately, decide which at least 5 of the 12 benchmark profiles you will rewrite in your own words (set `authored_by` to `emily_rewrite`).
9. **Curate pilot cases C1 and approve C8's handling:** C1 (beginner vs senior-level lab) needs your choice from a candidate list; C8 (unreachable page) is determined by the fetch.
10. **Decide** whether to disable server-side refusal fallbacks for the annotator (recommended: disable, because a fallback silently changes the instrument; if enabled, the served model must be recorded per label).
11. **Tell the engineer to start the next milestone** (below). The pilot cannot run until it exists.

## B. What the next engineering milestone must add (not built)

| Component | Notes |
|---|---|
| Fetcher | Polite, rate-limited, records status, final URL, fetch time and SHA-256 of the full text; never evades blocks; writes to the private directory |
| API transport | Wraps the Anthropic SDK; passes the request built by `ClaudeApiAnnotator.build_request`; returns text, usage, stop reason, served model; handles refusal and truncation |
| Pilot runner | Selects the 16 sampled pairs with `select_sampled` (seeded, matcher-independent); builds constructed cases; enforces the 66-call budget; writes records and the spend ledger to the private directory |
| Emily's blind sheet for the real pilot pairs | Built from `sheets.blind_relevance_rows` before any AI label exists |
| Pilot analysis | Descriptive agreement, evidence audit, repeat-subset stability, cost and latency |

## C. API configuration requirements

| Requirement | Value |
|---|---|
| Credential | `ANTHROPIC_API_KEY` for a dedicated key; or an `ant auth login` profile |
| Model | exact id `claude-opus-5-5` (no date suffix) |
| Effort | set explicitly (`output_config.effort`); the default for this model is `medium` |
| Output | `output_config.format` JSON schema (`ReaResponse` / `SourceResponse`); constraints stripped from the schema and enforced client-side |
| Not sent | `temperature`, `top_p`, `top_k`, `tool_choice`, `tools`, an assistant prefill (the current models reject them) |
| `max_tokens` | 12,000 (bounds output and thinking tokens; used in the worst-case spend check) |
| Stop reasons | anything other than `end_turn` (`refusal`, `max_tokens`) is a failure, still billed and recorded |
| Run-to-run variance | sampling parameters cannot be set on this model, so repeats differ; this is what the repeat subset measures |
| Data sent | the synthetic profile card, opportunity identity or displayed claims, and public page text. Faculty contact emails appear only in the source-pass packet |

## D. Enforcing an explicit spending limit

1. Provider-side limit on the dedicated key or workspace (human step; the only control that holds if the code is bypassed).
2. `SpendGuard`: before every request, refuses unless recorded spend plus the worst case (estimated input tokens plus the full `max_tokens` as output) stays at or under the limit.
3. A persistent append-only ledger in the private directory, so the limit holds across restarts, and a STOP marker that blocks every later call once exceeded.
4. A fixed call budget for the pilot (66 calls).
5. Prices are the 2026-10-06 cached rates; re-verify before use.

## E. Pilot sequence once the above is done

1. Build pairs; fetch pages; build blind packets and Emily's sheet.
2. Emily labels all 24 independently, timing herself, **before** opening any AI output.
3. Run Claude: 24 primary R/E/A calls, 24 source calls, 16 repeat calls (8 pairs × 2), 2 control calls.
4. Validate; compare; classify every disagreement (AI hallucination, AI leniency, rubric ambiguity, human error, genuine ambiguity); hand-check at least 12 evidence items against the live pages.
5. Record results in RESULTS.md and the go / conditional / no-go decision in PROJECT_LOG.md.

## F. Offline human-only pilot, PX1–PX3 (D-043; run 2026-12-27, labels pending)

A separate, smaller pilot: the local matcher's served Top 20 for PX1–PX3, labelled blind by the owner. No AI label, API key, spend, page fetch or production call. Steps A.4–A.7 and A.10 are not needed for it.

1. Private directory: done (`~/m76-private`, mode 700; `M76_PRIVATE_DIR` exported from `~/.bash_profile`; pair-id secret created by `init-private`).
2. Review PX1–PX3: done 2026-11-19 (owner-directed edits, `human_review: approved`, threshold 25 as production applies; PROJECT_LOG D-047, D-048).
   The date below was approved by the owner on 2026-12-27 (PROJECT_LOG D-049; it replaces 2026-11-18).
3. `python scripts/match_benchmark.py pilot-preflight --as-of 2026-12-26`: must end with `READY for pilot-run`. Writes nothing.
4. `python scripts/match_benchmark.py pilot-run --as-of 2026-12-26`: loads the committed shards, ranks under the frozen date with the network blocked, and writes `$M76_PRIVATE_DIR/pilot-px/<run id>/`. It refuses to overwrite an existing run.
5. `python scripts/match_benchmark.py pilot-verify --run-dir <run dir>`: rebuilds the run in a fresh process and compares every hash; reads no sheet. The freeze includes the commit, so verify from a checkout of the run's own commit (the first hash in the run id).
6. Label a copy of `annotation_sheet.csv` (D-051), following `README.txt` in the run directory. The two `blind_*` sheets hold the same rows in the formal M76 columns. Open `key/` (rank, score, match reasons) only after every row is labelled.
