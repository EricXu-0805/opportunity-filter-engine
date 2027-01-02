# Release procedure and promotion gates

The release decision is evidence-based and the default is **NO-GO**.
`scripts/release_gate.py` is the arbiter: it exits 0 only when every required
gate presents current evidence bound to one frozen release SHA, and exits 1
otherwise. A NO-GO is the normal outcome until evidence has been gathered —
it is not a bug to be worked around.

```
python scripts/release_gate.py --release-sha <40-hex> \
    --evidence evidence/ci.json --evidence evidence/canaries.json \
    --out data/releases/<sha>.json
```

## 1. Freeze the SHA

One immutable 40-hex commit SHA identifies the whole release: backend build,
frontend build, migration set, E2E run, canaries, and artifacts. The gate
refuses short SHAs and tags (both ambiguous), refuses a SHA not present in
the repository, and refuses to gather local evidence from a dirty worktree or
a HEAD that differs from the release SHA.

Deployed services prove their own identity via `backend/lib/build_info.py`
(`RENDER_GIT_COMMIT`, falling back to `OFE_RELEASE_SHA`, else **null** — never
a fabricated placeholder, and never a locally computed `git rev-parse`, which
would say nothing about what is actually running). `/api/health` and
`/api/ready` both report it.

## 2. Gather evidence

| Gate | Source | Who can produce it |
|---|---|---|
| `release_sha`, `worktree` | this repo | the gate itself |
| `ledger_currency` | `data/releases/CURRENT.json` vs the candidate | the gate itself |
| `corpus` | shard record floor | the gate itself |
| `freshness` | `professor_tracking.json` counts vs `FRESHNESS_MIN_PCT` | the gate itself |
| `tracking_release_ready` | `professor_tracking.json` strict contract | the gate itself |
| `truthfulness` | `data/audits/truthfulness_report.json` (GO + age ≤30d) | the gate itself |
| `flag_parity` | backend vs frontend release-scope tables, by name **and value** | the gate itself |
| `release_record` | the SHA `/api/health` reports, the `data-release-sha` on the frontend's HTML, and — derived from those two commits — each side's data version (last shard commit) and flag table | the gate itself with `--backend-url`/`--frontend-url`, or an operator |
| `restore_drill` | `data/releases/drills/<drill_id>.json` | an operator, via `scripts/restore_drill.py` |
| `ci:*` (4 required checks: Backend, Frontend, Migrations, E2E; branch protection requires all but Migrations) | `scripts/verify_refresh_pr.py`-shaped snapshot | CI, bound to the head SHA |
| `open_incidents` | `GET /api/admin/ops/incidents?unresolved_only=true` → `rollup` (the gate counts `release_blocking_total`: every unresolved incident except a `manual_review:snapshot_refresh:*` reminder, the standing `collector_failure:unread_rosters` incident (`corpus_freshness` judges re-observation) and an `acknowledged` incident, which the gate lists beside its verdict without blocking) | an operator with `ADMIN_TOKEN` |
| `provider_readiness` | `GET /api/ready` → `reported.providers` | an operator with `ADMIN_TOKEN` |
| `api_ready` | `GET /api/ready` on the deployed instance | an operator |
| `render_canary`, `vercel_canary`, `supabase_canary` | the deployed environments | an operator |
| `backup`, `restore` | see `docs/DISASTER_RECOVERY.md` | an operator |
| `scheduler` | cron run history | an operator |
| `dead_man` | `ops_heartbeats` + a recorded drill (migration 032) | an operator |

Evidence files are JSON keyed by gate name; every external gate must carry a
`release_sha` so it can be bound to the release. Evidence for a different SHA
is a FAIL, not a pass.

Operator-gathered evidence lives at `data/releases/evidence/<sha>.json` and the
release-gate workflow reads it **from the default branch**, not from the
checkout. That is not a shortcut: evidence about a deploy cannot exist inside
the commit being deployed, while `check_worktree_clean` requires HEAD to equal
the release SHA. Omit a gate's key rather than inventing one — an absent key
reads as UNVERIFIED and blocks, which is the answer that keeps the gate worth
consulting.

### The release record

One record ties together what is actually serving: the backend's commit, the
frontend's commit, the data each was built with, and the flags each enforces.
The gate fails when either deploy is on a commit other than the candidate, or
when the two deploys' data versions or flag tables differ. Without
`--release-sha` it does not compare the two deployed commits with each other;
the `release_sha` gate already fails such a run.

```
python scripts/release_gate.py --release-sha <40-hex> \
    --backend-url https://<render host> --frontend-url https://<site> ...
```

The gate reads `GET /api/health` → `release_sha` and the `data-release-sha`
attribute on `GET /`. Everything else is derived from those two commits,
because a deploy builds one commit's tree. Render's build only runs
`pip install`. `data_loader` reads `data/processed/shards` when no
`opportunities.json` exists, and that file is gitignored. The frontend's
coverage numbers (`school-stats.json`) are committed with the shards by the
refresh workflow. So the data version is the last commit that touched the
shards at that SHA. If either deploy reports no full SHA, the gate says
`UNVERIFIED`. An observation older than one day is stale. The release-gate
workflow passes the `BACKEND_URL`/`FRONTEND_URL` secrets the cron workflows
already use. Without `--backend-url`/`--frontend-url`, an operator can record
`{"deployment": {"observed_at", "backend_sha", "frontend_sha"}}` instead.

`UNVERIFIED` is deliberately distinct from `FAIL`: both block, but the first
means "we have no evidence either way" and the second means "we have evidence
of a problem". Collapsing them would hide which gates need infrastructure
access and which need fixing.

### Evidence expires

Every gate describing a live observation — the canaries, `api_ready`,
`promotion`, `scheduler`, `dead_man`, `rollback`, `backup`, `open_incidents`,
`provider_readiness` — must carry `observed_at`. Undated evidence is
`UNVERIFIED`, and evidence past that gate's maximum age is `FAIL`. The limits
live in `_EVIDENCE_MAX_AGE_DAYS`; `backup` is 7 days because that is the
retention window, so an older recovery point is not a worse option but no
option at all.

`ci:*` carries no age limit on purpose: it is keyed on the commit, so a result
for the candidate SHA cannot predate a change to the candidate.

The ledger checks itself the same way. `ledger_currency` fails when the
committed ledger describes another SHA or is more than 7 days old — the state
`data/releases/CURRENT.json` was in on 2026-09-03, when it was 127 commits
behind and still read as the project's release posture.

Two flags keep that check satisfiable rather than permanently red, because a
ledger is written *after* the candidate it describes and can never sit inside
that candidate's own tree:

- `--update-current` makes the run itself the refresh. The gate reports
  `ledger_currency` PASS on that basis and says so in the evidence — the
  statement is made true by the run. It excuses nothing else; a refreshing run
  that is missing evidence is still NO-GO, and `--update-current` cannot
  publish a GO the evidence does not support.
- `--ledger PATH` reads the ledger from somewhere other than the checkout. The
  release-gate workflow points it at the default branch's copy, for the same
  reason it reads operator evidence and drill records from there.

Refresh the ledger by regenerating it. Never edit it.

### `NOT_APPLICABLE` — the only verdict that does not block

A gate exists to protect a shipped path. When every path it protects sits
behind a source-controlled-off flag, `FAIL` is a lie of a different kind: an
unexplained permanent red that nobody can action and everybody learns to skip.
The gate reports `NOT_APPLICABLE` instead, always naming the flag, and keeps
the underlying verdict under `evidence.would_be` so the gap stays visible and
the check re-arms by itself when the flag flips.

Today that covers `freshness` and `tracking_release_ready`: every consumer of
`professor_tracking.json` is behind `professor_signals`, which is `False`.
Their real numbers are still reported in the ledger's `freshness_percent` and
`fully_stale_school_count` — "not applicable" is a statement about the release
surface, never a reason to stop measuring.

Three rules keep this from becoming an escape hatch:

- A gate stops applying only when **every** feature requiring it is off. One
  enabled consumer keeps it blocking — which is why a missing LLM key still
  blocks with `ask_ai` closed, because `resume_renovate` is accepted and shares
  it.
- An unknown flag state — unreadable table, unrecognised flag name — leaves
  every gate applying. Uncertainty never buys an exemption.
- An operator may declare an external gate `NOT_APPLICABLE` only **with** a
  `reason`. A bare `"status": "NOT_APPLICABLE"` is rejected as
  `exemption_unexplained`; that is how a real blocker gets retired without
  being fixed.

`restore_drill` is deliberately absent from the applicability map. Recovery is
not a feature, so no flag may retire it.

## 3. Promotion stages

| Stage | Entry criteria | Evidence | Stop / rollback condition |
|---|---|---|---|
| **Release candidate** | SHA frozen; all 4 required CI checks green on that exact SHA; no critical check skipped | `ci:*` PASS | any required check missing, skipped, or red |
| **Canary** | RC criteria met; deployed to Render + Vercel at the same SHA | `render_canary`, `vercel_canary`, `supabase_canary`, `api_ready` PASS | `/api/ready` non-200; deployed SHA ≠ release SHA; 5xx rate rises |
| **Internal validation** | canary green; representative flows exercised by an operator | `promotion` evidence naming the flows checked | any flow fails, or a new `ops_incident` opens |
| **Limited production** | internal validation recorded; backup point recorded and restore capability proven | `backup` + `restore` PASS | error-rate or latency regression; any unresolved incident |
| **Full production** | limited-production window observed clean; scheduler + dead-man verified | `scheduler`, `dead_man` PASS | any of the above |

Deployment succeeding is not promotion. Each stage requires its evidence
recorded in the ledger before the next begins.

### The dead man's switch (migration 032)

Every scheduled workflow POSTs `/api/cron/heartbeat` as its last step. A
pg_cron job (`ops-dead-man-sweep`, every 10 minutes) files a `collector_failure`
incident for any heartbeat past its deadline, and the daily `/api/cron/ops-scan`
reads the sweep's *own* heartbeat — so pg_cron dying is caught from GitHub and
GitHub dying is caught from Postgres. Both land in `ops_incidents`, which
`open_incidents` already blocks on.

To gather `dead_man` evidence, run a drill rather than asserting the design:

```sql
-- 1. an immediately-overdue heartbeat
insert into ops_heartbeats (name, description, expected_interval_seconds, grace_seconds, priority)
values ('release_drill', 'release-gate drill', 1, 0, 'low');
-- 2. the sweep must file it
select * from ops_dead_man_sweep();
select status, failure_state, detail->>'overdue_seconds' from ops_incidents
  where dedup_key = 'dead_man:release_drill';
-- 3. check in, sweep again: the incident must close itself
select record_ops_heartbeat('release_drill', '{"source":"drill"}'::jsonb);
select * from ops_dead_man_sweep();
-- 4. tear the row down; leave the incident as the record
delete from ops_heartbeats where name = 'release_drill';
```

Record the observed row values in the evidence file. A drill that was not run
is `UNVERIFIED`, not `PASS` — the design being correct is not evidence that
the switch is armed.

### The operator alert drill

Each scheduled workflow's failure alert ends in `|| true`, so no run shows
whether the mail arrived. `.github/workflows/alert-drill.yml` sends one alert
down the same path (the `RESEND_API_KEY` and `OPERATOR_EMAIL` secrets, the
`RESEND_FROM_EMAIL` sender, Resend's `/emails` API) with `[DRILL]` in the
subject and the text. It fails when either secret is missing or Resend answers
outside 2xx. It has no schedule: start it from the Actions tab (alert-drill,
Run workflow). Resend accepting the mail is not delivery, so the drill counts
only once the mail is in the `OPERATOR_EMAIL` inbox. While `render.yaml` says
`checksPass`, a failed drill on main holds that commit's backend deploy like
any other red check.

### A scheduled workflow can hold the backend deploy

`render.yaml` sets `autoDeployTrigger: checksPass`, and Render waits for
**every** check run on the commit — it has no notion of "required". That is
what froze the backend for four days in August when the non-required
`Security advisory` job went red (#733).

The same mechanism has a second, quieter form: a workflow that runs *on main*
hangs its check on main's head commit for as long as it runs. Observed
2026-08-14 — `c549ffb` merged with all four required checks green, and Render
never queued a deploy, because a manually dispatched `refresh` was still
`in_progress` against that commit. `Deploys` showed `0656768` Live and no
pending build.

The block is **per commit, and a later clean commit skips over it**. Measured
the same afternoon: `c549ffb` stayed undeployed with its `refresh` check still
running, and when `6c57d30` merged behind it with only the four CI checks,
Render deployed that instead — carrying `c549ffb`'s code with it. `c549ffb`
never got a deploy of its own and never needed one.

So the exposure is narrower than "merges during the refresh window are lost",
and it is worse where it lands: **the last merge before a quiet period.** If
nothing merges after it, nothing carries it, and it waits for the refresh to
finish — or forever, if the refresh fails. That is precisely the #733 shape:
the four-day freeze happened because nothing merged behind the stuck commit.

Vercel is unaffected; it deploys fails-open, which is how the front and back
ends drift apart in the meantime.

Check before concluding a deploy is stuck:

```bash
gh api repos/<owner>/<repo>/commits/<sha>/check-runs \
  --jq '.check_runs[] | "\(.name): \(.status) \(.conclusion)"'
```

The structural fix is to stop letting an unrelated job decide. `ci.yml` has a
`Deploy backend (Render hook)` job for that: on a push to main, once Backend,
Frontend, E2E (the three checks branch protection requires) and Migrations
(which the release gate's `ci:*` also requires) have passed, on that commit or
on its pull request (the next section), it POSTs
the Render deploy hook with `ref` set to that commit, and fails on any answer
outside 2xx. It first asks GitHub for the head of main and deploys only if the
commit is still the head; otherwise it logs a notice and passes, and the newer
commit's own run deploys. Until the `RENDER_DEPLOY_HOOK_URL` secret exists it
logs a notice, deploys nothing and passes, so its own check cannot hold today's
`checksPass` deploy. Nothing changes until the owner switches over.

### A merge does not run the suite a second time

Every push to main used to run Backend, Frontend, Migrations and E2E again on
a tree its pull request had already tested. Over the 22 green first-attempt
runs on main from 2026-11-01 to 11-14, when E2E still waited for Backend, that
put a median 60 minutes in front of the deploy job. `ci.yml` now starts with a
`Decide (run or skip the suite)` job. On a push to main it runs
`scripts/ci_skip_decision.py`, which reads six answers from the GitHub API and
says skip only when all of these hold:

- the pushed commit is the merge commit of exactly one merged pull request,
  into main, whose head is in this repository;
- the commit is a merge of that head or a single-parent (squash) commit, and
  its tree is the head's tree;
- the commit main was on, its first parent, is an ancestor of the head, so the
  `pull_request` run, which tests the head merged into main, tested that tree;
- the newest `pull_request` run of `ci.yml` for the head is `completed` and
  `success`, and its Backend, Frontend, Migrations and E2E jobs are each
  `success`.

Then the four jobs are skipped and the deploy job runs at once. An API error,
a missing or ambiguous answer, a failed checkout or a crash of the script all
answer skip=false, and the four jobs run as before. They also run on every
pull request and every manual run. The answer and its reason are a notice on
the run page.

A replay of the script on 2026-11-16 over the last 60 commits on main answered
skip for 57. The other three (#1152, #1162, #1165) were merged one to three
commits behind main, so their trees were not their heads' trees, and the suite
would have run. The replay read the API as it answers now, not as it answered
seconds after each merge. On that date the push path itself had never run: it
cannot before the workflow is on main.

What changes for anyone reading a main commit's checks:

- On a skipped commit the four checks read `skipped`. The release gate's
  `ci:*` then reports `SKIPPED` for that SHA, which blocks: the suite did not
  run on that commit, and the gate does not read the pull request's run. A
  manual run on the same commit does not change that today. The check-runs
  listing came newest first when read on 2026-11-16, and the gate keeps the
  last entry of each name, which is the oldest.
- To run the suite on the head of main: `gh workflow run ci.yml --ref main`.
  A manual run never skips and never deploys.
- If the `Decide` job itself fails, the four jobs still run and the deploy job
  does not. Re-run the failed job while that commit is still the head of main.

### Switching the backend deploy to the CI hook

Steps 2 and 3 belong together; do them in one sitting.

1. In the Render dashboard, open the `opportunity-filter-engine-api` service,
   then Settings, then Deploy Hook, and copy the URL. It contains a key, and
   anyone holding it can deploy the service, so it goes nowhere except the
   secret in step 2.
2. In GitHub, open the repository's Settings, then Secrets and variables, then
   Actions, and add a repository secret named `RENDER_DEPLOY_HOOK_URL` with
   the URL as its value.
3. Open one PR that changes `render.yaml` to `autoDeployTrigger: off`, and
   merge it. Render's deploy documentation says a deploy-hook call that names
   a commit turns the service's auto-deploys off by itself; the blueprint line
   keeps a later Blueprint sync from turning `checksPass` back on. If the
   service is not synced from the Blueprint, also set auto-deploy to Off in
   its Build & Deploy settings.
4. On the merge commit, check three things: the `Deploy backend (Render hook)`
   job log says "Render accepted the deploy of" that SHA, Render's Events list
   a deploy of that SHA, and `/api/health` reports it as `release_sha` once
   the deploy is live.

The first hook call after step 2 turns auto-deploy off in the dashboard, and
it comes before the job's own check finishes, so a push to main between steps
2 and 3 should be built once, by the hook.

After the switch, a check that branch protection does not require (a refresh
dispatched on main, the alert drill, the Migrations job) no longer holds a
backend deploy. A red Migrations check still stops a release candidate, because
the release gate counts it, but the backend code on that commit deploys. A non-2xx answer from the hook fails the job with the status
code and is not retried. A 404 usually means the hook was regenerated in Render
and the secret still holds the old URL.

**Re-run only the head commit's run.** Once the cause is fixed, re-run the
failed jobs of the run for the commit at the head of main; that commit carries
every earlier one. Never re-run an older main run to clear its red X. Its
deploy job sees that main has moved and deploys nothing, but the re-run still
joins `ci.yml`'s concurrency group, and a run waiting there for a newer commit
is cancelled to make room for it, which leaves that newer commit undeployed
until its own run is re-run.

To switch back, delete the secret and set `autoDeployTrigger: checksPass` in
`render.yaml` again, and turn auto-deploy back on in the dashboard if Render
left it off.

## 4. Rollback

**Trigger:** `/api/ready` non-200 after deploy, deployed SHA ≠ release SHA,
a new `high`/`urgent` `ops_incident`, or any user-visible correctness report.

**Actor:** the operator running the release.

**Application rollback:** Render — redeploy the previous successful deploy
from the dashboard (the blueprint pins no version, so the previous image is
the rollback target). Vercel — promote the previous production deployment.
Both are SHA-identifiable via `/api/health`, so a rollback can be *verified*
rather than assumed: re-read `release_sha` after the rollback and confirm it
matches the intended previous SHA. If the Vercel deployment being promoted was
built without the current `OFE_PROXY_SECRET`, promote it, then remove that
variable from Render: until then all visitors share one rate limit (§6).

**Course-status build (checklist M13): roll back with the switch, never by
redeploying.** To withdraw the course list, set `courseStatus` to `false` in
`frontend/src/lib/release-scope.ts` (and `course_status` in
`backend/lib/release_scope.py`, which only reports the state) and deploy that.
The build with the switch off still reads, sends and answers the `courses`
that other tabs and devices wrote. Do not promote or redeploy the earlier
frontend build that only knew `courses` (b8602cb0 and before): it refuses
every profile question holding a `courses` operation and asks for a reload,
so once students have saved course statuses those questions could never be
answered there.

**Migration recovery — read this before releasing anything with a migration.**
Migrations in this repo are **forward-only**: 0 of 33 carry a down script,
and the pattern is supersession (006 supersedes 004; 026 revokes what 019
granted). Three migrations are also **not idempotent** (`002_interactions.sql`,
`003_profile_versions.sql`, `0181_oauth_merge_secret.sql` use bare
`CREATE POLICY` / `CREATE INDEX` / `ADD COLUMN`), so re-running them against a
live database errors. Consequences:

- There is no automated schema rollback. Recovery from a bad migration is a
  restore to the recorded pre-release point (see `DISASTER_RECOVERY.md`), or a
  hand-written forward fix reviewed as its own change.
- A release containing a migration therefore **cannot** reach limited
  production until `backup` and `restore` evidence exists. The gate enforces
  this by requiring both.

**Data recovery:** restore to the pre-release recovery point. Note that some
data changes are deliberately irreversible by design (e.g.
`024_contacted_status.sql` declines to rewrite existing rows rather than
guess), so a restore is the only route back for those.

**Post-rollback validation:** `/api/ready` returns 200; `/api/health`
`release_sha` equals the intended previous SHA; re-run the gate against that
SHA and confirm the previously-passing gates still pass.

## 5. Known gate weaknesses (recorded, not hidden)

- **Test scope ≠ shipped scope.** `tests/conftest.py` has an autouse fixture
  that forces `feature_enabled` → True for every module that does not opt out.
  Exactly one of ~126 test modules opts out, so the great majority of tests
  validate the flags-ON surface rather than what ships. `tests/test_release_scope.py`
  is the only module proving the real production surface. Narrowing that
  fixture is tracked separately; until then, "CI green" is weaker evidence
  about production behavior than it appears.
- **Migration application to production is manual** (dashboard SQL editor), so
  nothing forces the applied set to match the committed set. The ledger itself
  is no longer the problem: checked on 2026-08-14, production's
  `supabase_migrations.schema_migrations` holds **33 rows and covers all 33
  committed migrations**. It read as "3 of 33" because three of them (012, 013,
  014) were applied with `supabase db push` and are recorded under timestamp
  versions (`20260611111920` etc.) rather than their numeric prefixes — a
  naming difference that a count of matching prefixes reports as a gap.
  Reconcile by name, not by version string. `scripts/check_migration_parity.py`
  does that reconciliation offline. `--print-sql` prints the read-only export
  query. Its output goes back in through `--applied` (JSON or `psql --csv`).
  The script reports files production never ran, rows the repo does not have,
  and rows recorded twice, and exits 1 on any of them. It compares md5 where a
  row holds one statement. Run the query against production only with the
  owner's OK (backlog Q4). Run on 2026-10-15 and 2026-10-16 with that OK.
  Every row matched a file by name. One file had no row:
  `20261011090000_tracker_attachments_require_signin.sql`, which the owner
  ran by hand in the SQL editor on 2026-10-12 after the MCP connector declined
  it. On 2026-10-16, after a read-only check that its policy is live as
  written, the row was added with the file's exact text (owner's OK), and the
  script now reports 52 rows for 52 files and exits 0. Of the 30
  single-statement rows, 3 match their files byte for byte, 16 differ only in
  leading and trailing whitespace, and 11 (`014`, `024`-`032`, `034`) match
  once `--` comments are removed and whitespace is collapsed (md5 of the
  normalized text, computed in the database and locally): the applied SQL
  differs from the files only in comments and spacing.
- **`/api/ready` is not wired to `render.yaml`'s `healthCheckPath`** on
  purpose. It gates on corpus freshness, and at the time of writing the corpus
  sat at 94h against a 96h stale bound — pointing the instance probe at it
  would turn a late scraper into a total outage. Wiring it is a deliberate
  owner decision with that consequence understood.

## 6. Environment variables

Each table lists every variable read by the Python code in `backend/` and
`src/`, by the frontend (`next.config.js`, `frontend/scripts/`, `frontend/src/`),
and as `secrets.*`/`vars.*` by the workflows. `tests/test_release_gate.py` scans
those and fails when a variable is read but missing here, or listed here but
read nowhere. The operator tools in the top-level `scripts/` directory are not
scanned or listed (for example `snapshot_reminder.py` reads `RESEND_FROM` and
`OPERATOR_EMAIL`, and `restore_drill.py` reads `DRILL_*`). In the Required
column, `required` means production loses a shipped capability without the
variable. Each backend `required` row has a test that removes it and expects
the failure named in its last column.

### Backend (Render web service)

`WEB_CONCURRENCY` is not read: `render.yaml` starts uvicorn with `--workers 1`,
which takes precedence over it. One worker holds about 1.3-1.5 GB of the
Standard plan's 2 GB, so a second worker would not fit. Render runs the start
command its dashboard shows, so after a change to `startCommand` check Settings,
Start Command, and set it there by hand if the service is not synced from the
Blueprint.

| Variable | Required | When missing |
|---|---|---|
| `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` | required | Accounts, cloud save, reminders, saved searches and the incident queue stop. Signed-in requests are treated as signed out. Incident reads and the heartbeat answer 503 and name the variable. Each cron answers `{"status": "skipped", "missing": [...]}`, which fails the workflow's `check_cron_response.py` step. `/api/ready` reports `providers.supabase: missing` without gating. |
| `CRON_SECRET` | required | Every `/api/cron/*` route answers 503 and names the variable. |
| `ADMIN_TOKEN` | required | Every `/api/admin/*` route, and `/api/ready` with a token, answers 503 and names the variable. The release gate cannot collect `open_incidents` or `provider_readiness` without it. |
| `VAPID_PRIVATE_KEY`, `VAPID_PUBLIC_KEY`, `VAPID_SUBJECT` | required | The reminders cron sends nothing and lists the missing names, and its workflow step fails. `/api/push/vapid-public-key` answers 503 when no public key is set. |
| `RESEND_API_KEY`, `RESEND_FROM_EMAIL` | required | The saved-search digest cron sends nothing and lists the missing names, and its workflow step fails. Reminders lose the email fallback and count the row as `no_channel`. |
| `RESTORE_LINK_SECRET` | required | Digests cannot sign unsubscribe links. The digest cron sends nothing, lists the variable, and its step fails. The unsubscribe link answers 503. |
| `OPENROUTER_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY` | optional | The first one set is the LLM provider. With none set, AI drafting falls back to templates and nothing reports the fallback (owner question Q44). The release gate's `provider_readiness` still requires an LLM provider. `OPENROUTER_API_KEY` also enables the per-task model table. |
| `OFE_CHAT_MODELS`, `OFE_STRONG_MODEL`, `OFE_MODEL_*` | optional | The model defaults in `backend/lib/llm.py` apply. |
| `OFE_MATCH_TOPICS`, `OFE_MATCH_ORDER`, `OFE_MATCH_AI_PER_DAY`, `OFE_MATCH_AI_PER_VISITOR_DAY` | optional | Both jobs of the matching model are on, at most 1,500 calls a UTC day in all and 100 for one address (`backend/lib/match_ai.py`). `0` switches a job off; a daily number of 0 switches off both. |
| `OFE_GLOBAL_LLM_PER_MIN`, `OFE_GLOBAL_LLM_PER_DAY`, `OFE_GLOBAL_EMAIL_PER_HOUR`, `OFE_COLD_EMAIL_CRITIQUE`, `OFE_COLD_EMAIL_NDRAFT` | optional | Built-in budgets and draft settings apply. |
| `OFE_BLOCKING_AI_MAX_WORKERS`, `OFE_BLOCKING_AI_MAX_PENDING`, `OFE_SINGLE_LLM_TIMEOUT_SECONDS`, `OFE_MULTI_LLM_TIMEOUT_SECONDS`, `OFE_LOCAL_WORK_TIMEOUT_SECONDS`, `OFE_MATCH_TIMEOUT_SECONDS`, `OFE_MATCH_SNAPSHOT_MAX`, `OFE_MATCH_SNAPSHOT_TTL` | optional | Bounded defaults in `backend/lib/blocking.py` and `backend/routes/matches.py` apply. An unparseable value falls back to the default. |
| `OFE_MAX_REQUEST_BODY_BYTES` | optional | The default body limit, 1 MiB (`DEFAULT_MAX_REQUEST_BODY_BYTES` in `backend/lib/request_body.py`), applies. Set, it replaces the default and caps the larger limits of the full-target, export, material and private-import routes. An unparseable value, or one outside 1 KiB to 16 MiB, falls back to the default. Keep it at or below the default: the routes without a larger limit of their own are sized and measured for bodies of up to the default (`backend/lib/request_body.py`). Whatever the body limits, the request lane (`backend/lib/blocking.py`; the full-target, selection-plan, export, private-import save and cold-email routes work on it, and so does the count of any body past the default limit) has a capacity of `REQUEST_LANE_CAPACITY` pieces of work, 16, waiting for it or running on it, and no variable changes it. A request whose first work on the lane finds 16 pieces of work there is answered at once with a 503, `{"detail": {"code": "request_lane_full"}}` and `Retry-After: 5`; that work does not run, nor anything after it. By then the request's body has been read, and a private-import route has verified its caller with Supabase. Only work on the lane counts: a request counts for nothing while its body arrives or while it waits on Supabase or a model provider. The later work of a request already admitted is never refused, so the lane can hold more than 16 pieces of work; while it does, every new request is refused. |
| `OFE_PROXY_SECRET` | optional | Per-visitor rate limits fall back to `OFE_TRUSTED_PROXY_HOPS`. Generate it with `openssl rand -hex 32`: a line break inside the value makes every opportunity page unavailable. The same value as on Vercel; one under 32 characters counts as unset. Set it on Vercel and redeploy the frontend first: with it only here, all visitors of the site share the frontend's address and one rate limit. Before turning it off or changing it, and right after promoting a frontend built without the current value, remove it here; set it again once the live frontend sends the same one. Check after setting it, from a machine with one fixed IPv4 address and no VPN or proxy: of six quick `curl -4` GETs to `https://joinalab.com/api/import-url` the sixth answers 429, and a seventh sent straight to the Render URL answers 429 too. If the sixth is 429 and the seventh 405, the frontend is not sending the secret: remove it here. With no 429 among the six, the check settles nothing. |
| `OFE_TRUSTED_PROXY_HOPS` | optional | Used only without `OFE_PROXY_SECRET`. One proxy hop (Render's) is trusted for the client IP. |
| `OFE_DISABLE_RATE_LIMIT` | optional | Rate limits apply. Set it only in local test runs, never in production. |
| `OFE_MATERIAL_ARCHIVE_ENABLED` | optional | Defaults to on (`1`). The archive still needs the Supabase pair. |
| `OFE_METERING_ENABLED` | optional | Usage metering stays off. |
| `OFE_AI_LEDGER` | optional | The AI usage ledger stays off: writing works as before, signed in or not, and no ledger table is read. Set to `1` or `true`, email and résumé generation and their edits need a signed-in account with a confirmed address and count against its allowance (`backend/lib/ai_pricing.py`). Set to `trial`, that holds for the operated trial account alone (named in `backend/lib/ai_ledger.py`) and everyone else stays off. Apply `20270101120000_ai_usage_ledger.sql` first: without it those routes answer 503 `AI_LEDGER_UNAVAILABLE`. |
| `OFE_CORPUS_WARN_HOURS`, `OFE_CORPUS_STALE_HOURS` | optional | `/api/ready` and the admin health check use 72 h to warn and 96 h to call the corpus stale. |
| `OFE_SOURCE_WARN_DAYS`, `OFE_SOURCE_STALE_DAYS` | optional | The defaults in `src/collectors/source_health.py` apply. |
| `OFE_W_ELIG`, `OFE_W_READY`, `OFE_W_UPSIDE`, `OFE_BUCKET_HIGH`, `OFE_BUCKET_GOOD`, `OFE_BUCKET_REACH`, `OFE_HIGH_PRIORITY_TARGET`, `OFE_RESEARCH_ROWS_PER_OTHER`, `OFE_PROGRAM_TOPIC_SIM`, `OFE_PROGRAM_MAJOR_SIM`, `OFE_OWN_MAJOR_TEXT_SIM`, `OFE_INTL_UNKNOWN`, `OFE_INTL_UNKNOWN_INTERNSHIP`, `OFE_INTL_NO_SPONSORSHIP_INTERNSHIP`, `OFE_COURSE_UNKNOWN`, `OFE_COURSE_PER`, `OFE_COURSE_MAX_COUNT`, `OFE_COURSE_RELEVANCE`, `OFE_COURSE_FOCUS_BONUS`, `OFE_INTEREST_BONUS_CAP`, `OFE_EMPTY_INTEREST_MAJOR_BONUS`, `OFE_OWN_MAJOR_BONUS`, `OFE_INTEREST_BONUS_PER_HIT`, `OFE_DEADLINE_PENALTY`, `OFE_GRAD_LEVEL_PENALTY`, `OFE_TOPIC_UNKNOWN_PEN`, `OFE_TOPIC_MISMATCH_PEN`, `OFE_EXPLORE_MAJOR_FLOOR`, `OFE_EXPLORE_READINESS_DROP`, `OFE_STRETCH_K`, `OFE_STRETCH_MID`, `OFE_STRETCH_BLEND`, `OFE_SEMANTIC_TOPK`, `OFE_SEMANTIC_W`, `OFE_SEMANTIC_FALLBACK_CAP`, `OFE_SEASONAL_BOOST`, `OFE_SEASONAL_FACTOR`, `OFE_SEASONAL_MONTHS`, `OFE_SIM_SCALE_TFIDF`, `OFE_ELIG_MAJOR_W`, `OFE_IMPLICIT_MAJOR_PER_HIT`, `OFE_IMPLICIT_MAJOR_CEIL`, `OFE_COLLEGE_AFFINITY_MAX`, `OFE_HOME_SCHOOL_AFFINITY_MAX`, `OFE_RESPONSIVENESS_BONUS`, `OFE_THIN_INVENTORY_FLOOR` | optional | Matcher tuning. The values in `src/matcher/config.py` apply. Most of them feed `_matcher_fingerprint()`, so an override shows up as a different `MATCHER_VERSION`. |
| `OFE_PAYMENTS_ENABLED` | optional | The payments kill switch stays off. `payments` is closed in `release_scope.py` anyway. Once it is released there, this variable off makes `/api/admin/orders` answer 404 and the nightly `daily-reminders` run fail on its orders digest. |
| `FRONTEND_URL` | optional | Email links point at `https://joinalab.com`. |
| `PUBLIC_BACKEND_URL`, `RENDER_EXTERNAL_URL` | optional | Unsubscribe links point at the production Render URL. Render sets `RENDER_EXTERNAL_URL` itself. |
| `EMAIL_POSTAL_ADDRESS` | optional | Digests omit the postal-address footer line. |
| `NEXT_PUBLIC_VAPID_PUBLIC_KEY` | optional | Read only as a fallback for `VAPID_PUBLIC_KEY`. |
| `GITHUB_TOKEN` | optional | GitHub profile imports use the unauthenticated limit of 60 requests per hour, shared by every student behind Render's egress IP. |
| `SENTRY_DSN`, `SENTRY_ENVIRONMENT`, `SENTRY_RELEASE`, `SENTRY_TRACES_SAMPLE_RATE` | optional | Without `SENTRY_DSN`, or with one Sentry rejects (the log says `SENTRY_DSN was rejected`), errors are not reported to Sentry. With it, errors only: `SENTRY_TRACES_SAMPLE_RATE` defaults to 0, and the privacy page covers error diagnostics, not traces. One process sends an error at most 10 times a day and 100 errors a day in all, so an event count is not a request count. The Sentry project needs the two privacy settings listed under `NEXT_PUBLIC_SENTRY_DSN`. |
| `RENDER_GIT_COMMIT`, `OFE_RELEASE_SHA`, `RENDER`, `OFE_ENVIRONMENT` | optional | `/api/health` reports `release_sha: null` and `environment: "unknown"`. The release record then cannot bind the backend (UNVERIFIED). CORS also grants the `localhost:3000` and `127.0.0.1:3000` development origins unless `RENDER` is `true`, `1` or `yes`, or `OFE_ENVIRONMENT` is `production`; both are matched in any letter case. Render sets `RENDER_GIT_COMMIT` and `RENDER` itself. |

### Data refresh (GitHub Actions `refresh-data.yml` and the collector CLIs)

| Variable | Required | When missing |
|---|---|---|
| `OFE_ENRICH_PROFILES` | optional | The per-profile enrichment pass is skipped. The workflow sets it in the first week of each month. |
| `OPENALEX_API_KEY` | optional | OpenAlex calls go out without a key. No workflow sets it. |
| `LLM_MODEL`, `OPENAI_BASE_URL` | optional | LLM tagging is used only when a provider key is set; otherwise the rule-based tagger runs. |

### Frontend (Vercel build; `NEXT_PUBLIC_*` values are inlined at build time)

| Variable | Required | When missing |
|---|---|---|
| `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY` | required | The app runs local-only: no sign-in, no cloud save. It logs one console warning and the build does not fail. A production build that fails fast is not implemented yet. |
| `NEXT_PUBLIC_AUTH_PROVIDERS` | required | No OAuth buttons render, so Google sign-in disappears. |
| `NEXT_PUBLIC_SITE_URL` | required | Canonical, Open Graph and sitemap URLs name `opportunity-filter-engine.vercel.app`. On 10-08 production's canonical was `joinalab.com`. |
| `OFE_PROXY_SECRET` | optional | The backend cannot tell this site's visitors apart and, once it has the value itself, gives them all one rate limit. `vercel.json` adds it to `/api` requests and `api-server.ts` to server-rendered reads. Production only, never `NEXT_PUBLIC_`; a new value needs a redeploy. |
| `NEXT_PUBLIC_AUTH_EMAIL_MODE` | optional | `dev-echo`: the magic-link form shows the test-sender warning. Set it to `live` to hide the warning. |
| `NEXT_PUBLIC_API_URL`, `BACKEND_URL` | optional | Browser calls use `/api`, which the Next rewrite sends to the production Render URL (`127.0.0.1:8000` outside production). |
| `NEXT_PUBLIC_SENTRY_DSN` | optional | Browser errors are not reported to Sentry: no listener, no request, and the SDK is not downloaded. Set it for Production only and redeploy; the DSN is public by design. The CSP allows its host only while it is set. One browser tab sends an error once and 10 errors in all; nothing limits the visitors together, and they share the monthly quota with the backend. In the Sentry project keep JavaScript source fetching on, since it reads the source maps from the site. In that project and the backend's, turn on "Prevent Storing of IP Addresses" and add the advanced data scrubbing rule `[Remove] [Anything] from [$user.geo.**]`: without the rule Sentry stores the city it works out from the visitor's IP address. |
| `VERCEL_GIT_COMMIT_SHA`, `OFE_RELEASE_SHA`, `VERCEL_ENV`, `OFE_ENVIRONMENT`, `NEXT_PUBLIC_RELEASE_SHA`, `NEXT_PUBLIC_RELEASE_ENV`, `NODE_ENV` | optional | The page says `data-release-sha="unknown"`, so the release record cannot bind the frontend. Vercel sets the first and third itself. |

### GitHub Actions secrets and variables

| Variable | Required | When missing |
|---|---|---|
| `BACKEND_URL`, `CRON_SECRET` | required | The cron workflows fail their "Require the secrets" step. The release gate does not observe the backend. |
| `ADMIN_TOKEN`, `RESEND_API_KEY` | required | `daily-reminders.yml` fails its secrets step. Without `RESEND_API_KEY`, `alert-drill.yml` fails too. |
| `REFRESH_PAT` | required | `refresh-data.yml` cannot open its data PR and fails. |
| `FRONTEND_URL` | optional | Alert emails lose their dashboard link. The release gate does not observe the frontend. |
| `OPERATOR_EMAIL` | optional | No alert or digest email is sent. The `daily-reminders.yml` alert step prints the alerts to the job log; the other alert steps log that they cannot alert and pass. `snapshot-reminder.yml` fails when a snapshot refresh is due, and `alert-drill.yml` fails. |
| `RENDER_DEPLOY_HOOK_URL` | optional | The `Deploy backend (Render hook)` job in `ci.yml` logs a notice, deploys nothing and passes, and Render's own auto-deploy (`render.yaml` `autoDeployTrigger`) decides. Once the switch-over in §3 sets that to `off`, nothing deploys the backend without this secret. |
| `RESEND_FROM_EMAIL` | optional | A repository variable (`vars.`), not a secret. Workflow emails are sent from Resend's test sender, `JoinALab <onboarding@resend.dev>`. |
