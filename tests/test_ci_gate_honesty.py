"""A gate that cannot fail is a lie about coverage — pin the shape of ours.

Every defect below shipped as green CI: the audits ran under
`continue-on-error`, so "Dependency audit ✓" in the checks list meant nothing;
`npm run lint --if-present` turned into a pass the moment the script was
deleted; the cron workflows `exit 0`-ed when their secrets were unset, so a
revoked CRON_SECRET was an invisible nightly no-op; and ops-scan — the job that
exists to notice trouble — had no alert step at all, so its own death looked
exactly like "no incidents".

These are workflow *properties*, not code paths, so they are asserted against
the workflow YAML directly (same approach as
tests/test_ops_plumbing.py::TestWorkflowWiring and tests/test_refresh_alerting).
The runtime halves of the same story are unit-tested: the assemble floor in
tests/test_shard_corpus.py, the NO-GO exit code in
tests/test_truthfulness_framework.py, and the response checker in
tests/test_ops_plumbing.py.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

_REPO = Path(__file__).resolve().parents[1]
_WORKFLOWS = _REPO / ".github" / "workflows"
sys.path.insert(0, str(_REPO / "scripts"))

# The four checks the release gate (`ci:*` in scripts/release_gate.py) and the
# refresh-PR verifier (scripts/verify_refresh_pr.py) require: Backend,
# Frontend, Migrations and E2E. GitHub branch protection, which lives outside
# this repo, requires only Backend, Frontend and E2E (read 2026-10-09), so a red
# Migrations check alone does not block a merge; the deploy-backend job in
# ci.yml waits for it anyway, so such a commit does not deploy. The security audits were moved OUT of these
# into an advisory job precisely so that no required job needs a step whose
# failure is ignored.
REQUIRED_CI_JOBS = ("backend", "frontend", "migrations", "e2e")
ADVISORY_CI_JOB = "security-advisory"
# The advisory audits live in their own workflow rather than in ci.yml, because
# Render's `autoDeployTrigger: checksPass` waits on EVERY check run of a commit
# and counts only success/neutral/skipped as passing — it has no notion of
# "required". While the advisory job ran on push-to-main, one red audit stopped
# backend deploys entirely (four days on da18e7b).
ADVISORY_WORKFLOW = "security-advisory.yml"
RELEASE_GATE_WORKFLOW = "release-gate.yml"
CI_WORKFLOWS = ("ci.yml", ADVISORY_WORKFLOW)

# Endpoint-calling crons: without these secrets the run does nothing at all, so
# "unset" must fail rather than pass. (RESEND_API_KEY/OPERATOR_EMAIL configure
# the alert itself and stay optional — see test_alert_config_stays_optional.)
ENDPOINT_CRONS = ("daily-reminders.yml", "saved-searches-refresh.yml", "ops-scan.yml")
CRON_REQUIRED_SECRETS = ("BACKEND_URL", "CRON_SECRET")
ALL_CRONS = (*ENDPOINT_CRONS, "refresh-data.yml")


def _workflow(name: str) -> dict:
    return yaml.safe_load((_WORKFLOWS / name).read_text(encoding="utf-8"))


def _jobs(name: str) -> dict:
    return _workflow(name)["jobs"]


def _triggers(name: str) -> dict:
    """A workflow's `on:` block.

    YAML 1.1 resolves the bare key `on` to the boolean True, so PyYAML stores
    the trigger map under True, not "on". Read both so this keeps working if
    the file is ever written as `"on":`.
    """
    wf = _workflow(name)
    block = wf.get(True, wf.get("on"))
    assert isinstance(block, dict), f"{name}: unreadable `on:` block"
    return block


def _steps(workflow_name: str) -> list[dict]:
    """Every step of every job in a workflow."""
    return [s for job in _jobs(workflow_name).values() for s in job["steps"]]


def _named_step(workflow_name: str, fragment: str, job_id: str | None = None) -> dict:
    steps = (_jobs(workflow_name)[job_id]["steps"] if job_id
             else _steps(workflow_name))
    matches = [s for s in steps
               if fragment.lower() in str(s.get("name", "")).lower()]
    assert matches, f"{workflow_name}: no step named like {fragment!r}"
    return matches[0]


def _exit_zero_guards(run: str, secrets: tuple[str, ...]) -> list[str]:
    """Lines that test one of ``secrets`` for emptiness and then exit 0."""
    lines = run.splitlines()
    found: list[str] = []
    for i, line in enumerate(lines):
        if "-z " not in line or not any(s in line for s in secrets):
            continue
        if "exit 0" in " ".join(lines[i:i + 4]):
            found.append(line.strip())
    return found


# --------------------------------------------------------- required CI jobs

def test_the_required_jobs_still_exist_under_these_ids():
    """Guards the premise of every other assertion in this file."""
    jobs = _jobs("ci.yml")
    missing = [j for j in REQUIRED_CI_JOBS if j not in jobs]
    assert not missing, (
        f"required CI job(s) {missing} vanished or were renamed — update "
        "REQUIRED_CI_JOBS here and the branch-protection settings together"
    )


def test_no_required_job_waits_for_another():
    """E2E had `needs: [backend, frontend]` and used nothing either produced:
    it installs its own backend dependencies and builds the frontend itself.
    The wait only put Backend's 34 minutes in front of E2E's 27.
    """
    jobs = _jobs("ci.yml")
    for job_id in REQUIRED_CI_JOBS:
        needs = jobs[job_id].get("needs", [])
        needs = [needs] if isinstance(needs, str) else needs
        waited = sorted(set(needs) & set(REQUIRED_CI_JOBS))
        assert not waited, f"{job_id} waits for {waited}"


def test_no_required_job_contains_a_step_whose_failure_is_ignored():
    """The core rule: a required check must not carry a decorative step.

    `pip-audit --strict` and `npm audit --audit-level=high` both ran with
    `continue-on-error: true` inside Backend and Frontend. They rendered as
    steps of a *required* job, so the checks list read as though dependency
    advisories gated a merge, while in fact no finding could ever fail
    anything. Either a step gates or it belongs in the advisory job.
    """
    jobs = _jobs("ci.yml")
    offenders: list[str] = []
    for job_id in REQUIRED_CI_JOBS:
        job = jobs[job_id]
        if job.get("continue-on-error"):
            offenders.append(f"{job_id} (job-level continue-on-error)")
        for step in job["steps"]:
            if step.get("continue-on-error"):
                label = step.get("name") or step.get("uses") or step.get("run")
                offenders.append(f"{job_id} -> {str(label)[:60]}")
    assert not offenders, (
        "required CI jobs contain step(s) that pretend to gate: "
        + "; ".join(offenders)
    )


def test_advisory_workflow_never_attaches_a_check_to_a_main_commit():
    """A red audit must not be able to stop a deploy.

    Render waits for every check run on the commit, so an advisory job running
    on push-to-main is a deploy gate no matter what branch protection says.
    That is not theory: three cryptography advisories turned this job red on
    da18e7b and the backend stopped deploying for four days while Vercel — which
    does not wait for checks — shipped the new frontend against it.

    `pull_request` keeps full coverage (every change reaches main through a PR,
    including the daily data-refresh PR) while leaving the squash-merge commit
    with only the four required checks. `schedule` would undo this: a scheduled
    run attaches its check to the newest default-branch commit.
    """
    triggers = _triggers(ADVISORY_WORKFLOW)
    assert "pull_request" in triggers, "the audits must still run on every PR"
    assert "push" not in triggers, (
        "push-to-main puts an advisory check on a main commit, which Render's "
        "checksPass treats as a deploy gate"
    )
    assert "schedule" not in triggers, (
        "a scheduled run attaches its check to the newest main commit — same "
        "failure mode by another route"
    )


def test_the_release_gate_runs_but_can_never_freeze_a_deploy():
    """The gate is wired now, and wired so it cannot repeat #736.

    scripts/release_gate.py went unwired from #733 until 2026-08-14, so the
    committed ledger described a SHA that no longer existed on main. Wiring it
    is worth doing and worth doing carefully: NO-GO is its EXPECTED answer until
    an operator gathers the infrastructure evidence, so a version of this that
    ran automatically would sit permanently red on main and stop Render exactly
    as the advisory audit did.
    """
    triggers = _triggers(RELEASE_GATE_WORKFLOW)
    assert set(triggers) == {"workflow_dispatch"}, (
        "the release gate answers NO-GO by design; any trigger that fires "
        "without a human puts a permanent red check on main, and Render's "
        "checksPass reads that as 'do not deploy'"
    )

    steps = _steps(RELEASE_GATE_WORKFLOW)
    runs = " ".join(str(s.get("run", "")) for s in steps)
    assert "scripts/release_gate.py" in runs, "the gate is not actually invoked"
    # It must surface its own exit code. truthfulness_audit.py used to decide
    # NO-GO and return 0, which is how a verdict stops being a verdict.
    assert any(
        "exit" in str(s.get("run", "")) and "gate" in str(s.get("id", "") or s.get("run", ""))
        for s in steps
    ), "the gate's NO-GO exit code is swallowed instead of failing the job"
    for step in steps:
        assert not step.get("continue-on-error"), step.get("name")


def test_dependency_audits_live_in_a_non_required_advisory_job():
    """Moved, not deleted — and not silenced either.

    An upstream CVE published against a transitive dep must not block an
    unrelated release, which is why these are advisory. But they now fail
    honestly inside a job that is not a required check, instead of being
    swallowed inside one that is.
    """
    jobs = _jobs(ADVISORY_WORKFLOW)
    assert ADVISORY_CI_JOB in jobs, "the advisory audit job is gone"
    assert ADVISORY_CI_JOB not in _jobs("ci.yml"), (
        "the advisory job must not be back in the workflow that runs on main"
    )

    advisory = jobs[ADVISORY_CI_JOB]
    runs = " ".join(str(s.get("run", "")) for s in advisory["steps"])
    assert "pip-audit" in runs, "pip-audit disappeared with the move"
    assert "npm audit" in runs, "npm audit disappeared with the move"
    # The inherited exception must survive relocation, or the move quietly
    # changes which findings are accepted.
    assert "--ignore-vuln GHSA-4xh5-x5gv-qwph" in runs
    assert "--audit-level=high" in runs

    # Advisory means "not required", NOT "cannot fail": a continue-on-error
    # here would recreate the same lie one job over.
    assert not advisory.get("continue-on-error")
    assert not any(s.get("continue-on-error") for s in advisory["steps"])

    # And the audits must not have been left behind in a required job too.
    ci_jobs = _jobs("ci.yml")
    for job_id in REQUIRED_CI_JOBS:
        job_runs = " ".join(str(s.get("run", "")) for s in ci_jobs[job_id]["steps"])
        assert "pip-audit " not in job_runs, job_id
        assert "npm audit " not in job_runs, job_id


@pytest.mark.parametrize(("today", "passed"), [("20270128", True), ("20270129", False)])
def test_the_pillow_exception_is_no_longer_passed_after_its_date(today, passed, tmp_path):
    """GHSA-rr9w-vmjp-9cg9 had no fixed Pillow on 2026-12-29. It is accepted
    through 2027-01-28 UTC and reported again from the next day."""
    step = _named_step(ADVISORY_WORKFLOW, "(pip-audit)")
    tools = tmp_path / "bin"
    tools.mkdir()
    for name, body in (("date", f'[ "$*" = "-u +%Y%m%d" ] || exit 64\necho {today}'),
                       ("pip-audit", 'echo "$@"')):
        (tools / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (tools / name).chmod(0o755)
    audit = subprocess.run(["bash", "-e", "-c", str(step["run"])], capture_output=True, text=True,
                           timeout=30, check=False, env={"PATH": f"{tools}:{os.environ['PATH']}"})
    assert audit.returncode == 0, audit.stderr
    arguments = audit.stdout.split()
    assert ("GHSA-rr9w-vmjp-9cg9" in arguments) is passed
    assert arguments[:3] == ["--requirement", "requirements.txt", "--strict"]
    ignored = [arguments[i + 1] for i, word in enumerate(arguments) if word == "--ignore-vuln"]
    assert ignored == ["GHSA-4xh5-x5gv-qwph"] + ["GHSA-rr9w-vmjp-9cg9"] * passed


def test_python_findings_do_not_skip_the_npm_audit():
    # The advisory job must record both ecosystems, even when pip-audit
    # already failed. Failed prerequisites must still block their own steps.
    steps = _jobs(ADVISORY_WORKFLOW)[ADVISORY_CI_JOB]["steps"]
    by_id = {step["id"]: step for step in steps if "id" in step}
    checkout = next(s for s in steps if s.get("uses", "").startswith("actions/checkout@"))
    setup = next(s for s in steps if s.get("uses", "").startswith("actions/setup-node@"))
    install = next(s for s in steps if s.get("run", "").startswith("npm ci"))
    audit = next(s for s in steps if s.get("run", "").startswith("npm audit"))
    for dependency, step in ((checkout, setup), (setup, install), (install, audit)):
        assert by_id[dependency["id"]] is dependency and steps.index(dependency) < steps.index(step)
        condition = " ".join(step.get("if", "").split())
        assert "!cancelled()" in condition
        assert f"steps.{dependency['id']}.outcome == 'success'" in condition


def test_frontend_lint_cannot_be_deleted_into_a_pass():
    """`npm run lint --if-present` exits 0 when the script is missing.

    So removing "lint" from package.json — a one-line, plausible-looking
    change — converted the lint gate into a permanent pass with no signal
    anywhere. Without the flag, npm exits non-zero on a missing script.
    """
    lint = _named_step("ci.yml", "Lint", job_id="frontend")
    assert str(lint.get("run", "")).strip() == "npm run lint"
    # Nowhere in CI (comments excluded — the parsed `run` bodies only), so it
    # cannot creep back into another npm invocation either.
    for workflow in CI_WORKFLOWS:
        for job_id, job in _jobs(workflow).items():
            for step in job["steps"]:
                assert "--if-present" not in str(step.get("run", "")), (
                    f"{workflow}:{job_id}: --if-present makes a deleted npm "
                    "script indistinguishable from a pass"
                )


def test_corpus_assemble_is_a_gating_step():
    """pytest's data-quality suite skips when the work file is absent.

    53 tests in tests/test_opportunity_data_quality.py and friends skip on a
    missing work file, so an assemble that writes `[]` and exits 0 (empty or
    unchecked-out shards directory) handed pytest a vacuously green
    data-quality gate. assemble now enforces
    shard_corpus.MIN_ASSEMBLED_RECORDS and exits non-zero below it — which
    only means anything if this step's failure is not swallowed.
    """
    from shard_corpus import MIN_ASSEMBLED_RECORDS

    step = _named_step("ci.yml", "Assemble corpus", job_id="backend")
    run = str(step.get("run", ""))
    assert "shard_corpus.py assemble" in run
    assert not step.get("continue-on-error")
    assert "|| true" not in run
    assert "--allow-empty" not in run, (
        "CI must never bypass the floor — that is the hole this closed"
    )
    # A floor of 0/1 would restore the hole while looking configured.
    assert MIN_ASSEMBLED_RECORDS >= 1000


# ------------------------------------------------- suites CI never runs

_SUPABASE = _REPO / "supabase"


def _required_sql_runner_code() -> str:
    """Non-comment lines of every supabase/tests runner a required job runs."""
    runners = sorted({
        runner
        for job_id in REQUIRED_CI_JOBS
        for step in _jobs("ci.yml")[job_id]["steps"]
        for runner in re.findall(r"supabase/tests/[\w.-]+\.sh", str(step.get("run", "")))
    })
    assert runners, "no required CI step runs a supabase/tests runner"
    return "\n".join(
        line
        for runner in runners
        for line in (_REPO / runner).read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )


def test_every_sql_suite_is_run_by_a_required_ci_step():
    """A SQL suite that only a hand-run runner reaches guards nothing.

    The contact-material, target-resume provenance and private-import suites
    were written and passed locally, but only manual runners (TLS clusters,
    `supabase db advisors`, a DB-name guard) ever executed them, so a later
    migration could break contact-attachment RLS or the provenance CHECK with
    CI green. Every suite must be named by a runner a required job executes.
    """
    tests_dir = _SUPABASE / "tests"
    suites = sorted(
        p.name
        for pattern in ("*_test.sql", "*_test.sh")
        for p in tests_dir.glob(pattern)
        if not p.name.startswith("run_")
    )
    assert suites, "found no SQL suites — the glob no longer matches"
    code = _required_sql_runner_code()
    unreached = [name for name in suites if name not in code]
    assert not unreached, f"SQL suites no required CI step runs: {unreached}"


def test_migration_history_contract_names_every_migration():
    """The real-CLI history check only proves the versions it lists.

    It stopped at 20260925115022 while five later migrations shipped, so a
    missing or renamed one of those still produced a green history contract.
    """
    versions = sorted(
        p.name.split("_", 1)[0] for p in (_SUPABASE / "migrations").glob("*.sql")
    )
    contract = (_SUPABASE / "tests" / "migration_history_contract_test.sql").read_text(
        encoding="utf-8"
    )
    block = re.search(r"FOREACH v_version IN ARRAY ARRAY\[(.*?)\]", contract, re.S)
    assert block, "migration_history_contract_test.sql: version array not found"
    listed = re.findall(r"'([^']+)'", block.group(1))
    assert len(listed) == len(set(listed)), "duplicate version in the contract"
    assert sorted(listed) == versions, (
        f"missing from contract: {sorted(set(versions) - set(listed))}; "
        f"not a migration: {sorted(set(listed) - set(versions))}"
    )


def test_no_test_module_lives_outside_the_ci_pytest_root():
    """CI collects `pytest tests/` only; a test module in scripts/ never runs.

    The guard tests for the destructive local material verifiers (loopback-only
    endpoint, candidate project, batch-namespace account) sat in scripts/, so
    loosening those guards would have left every required check green.
    """
    run = str(_named_step("ci.yml", "Run pytest", job_id="backend").get("run", ""))
    assert run.split()[:2] == ["pytest", "tests/"], run
    stray = sorted(
        str(p.relative_to(_REPO)) for p in (_REPO / "scripts").rglob("test_*.py")
    )
    assert not stray, f"test modules CI never collects: {stray}"


# ------------------------------------------------------------------- crons

def test_every_cron_alerts_the_operator_when_it_dies():
    """ops-scan had no alert step at all.

    The workflow that turns each refresh's artifacts into collector_failure and
    data_drift incidents emailed nobody when it died — and a scan that never
    ran is indistinguishable from a scan that found nothing, which the admin
    operations queue then renders as an all-clear.
    """
    for name in ALL_CRONS:
        step = _named_step(name, "Alert operator")
        condition = str(step.get("if", ""))
        assert "failure()" in condition, name
        # Exceeding timeout-minutes CANCELS a job rather than failing it, so
        # bare failure() misses exactly the runs that hung (refresh-data lost
        # three five-hour runs that way).
        assert "cancelled()" in condition, name
        run = str(step.get("run", ""))
        assert "api.resend.com/emails" in run, name
        assert "actions/runs/" in run, f"{name}: alert must link the run"


def test_endpoint_crons_fail_on_a_missing_required_secret():
    """`exit 0` on an unset secret made a revoked secret invisible.

    Every cron opened with "secret not set — skipping" + exit 0, so a rotated
    CRON_SECRET or a renamed BACKEND_URL produced a green run every night
    while nothing happened — and because the job succeeded, the
    `if: failure()` operator alert never fired either.
    """
    for name in ENDPOINT_CRONS:
        runs = [str(s.get("run", "")) for s in _steps(name)]

        preflight = [r for r in runs if "exit 1" in r
                     and all(secret in r for secret in CRON_REQUIRED_SECRETS)]
        assert preflight, (
            f"{name}: no step fails the job when a required secret is unset"
        )
        assert "::error::" in preflight[0], (
            f"{name}: the failure must say which secret is missing"
        )

        # ...and no step anywhere may go back to passing on one.
        for run in runs:
            for offender in _exit_zero_guards(run, CRON_REQUIRED_SECRETS):
                raise AssertionError(
                    f"{name}: `exit 0` on a missing required secret: {offender}"
                )


def test_alert_config_stays_optional():
    """No chicken-and-egg: the alert step must not need to alert to report.

    RESEND_API_KEY/OPERATOR_EMAIL configure the notification itself. Making
    them fatal *here* would relocate the silence instead of removing it (and
    would fail a job for lacking the means to report that it failed), so the
    alert step logs and exits 0 when they are unset — the job's own failure is
    already recorded in the Actions run.

    Separately: daily-reminders DOES require RESEND_API_KEY in its preflight,
    because its health-check and digest steps deliver through it. That is about
    the workflow's own work, not about alerting, and the alert step still
    degrades to a log line rather than failing on it.
    """
    for name in ALL_CRONS:
        run = str(_named_step(name, "Alert operator").get("run", ""))
        assert "OPERATOR_EMAIL" in run and "exit 0" in run, name
        # `|| true` on the send: an alerting failure must not overwrite the
        # real failure. The honest cost is that delivery is unverified.
        assert "|| true" in run, name


# ------------------------------------------------------------ silent curls
ADMIN_READS = {
    "Data-quality health check": '{"ok": true, "alerts": []}',
    "New-feedback digest": '{"count": 0}',
    "New-orders digest": '{"count": 0}',
}


def _run_step(step: dict, tmp_path: Path, curl: str, *, payments: bool = True) -> subprocess.CompletedProcess:
    """Run a step's script the way Actions does (`bash -e`), with ``curl`` faked,
    in a checkout whose release contract has ``payments`` on or off."""
    fake = tmp_path / "bin" / "curl"
    fake.parent.mkdir(exist_ok=True)
    fake.write_text(f"#!/bin/sh\n{curl}\n", encoding="utf-8")
    fake.chmod(0o755)
    contract = tmp_path / "checkout" / "backend" / "lib" / "release_scope.py"
    contract.parent.mkdir(parents=True, exist_ok=True)
    for package in (contract.parent.parent, contract.parent):
        (package / "__init__.py").touch()
    contract.write_text(f"RELEASE_SCOPE = {{'payments': {payments}}}\n", encoding="utf-8")
    script = re.sub(r"\$\{\{.*?\}\}", "https://backend.example", str(step["run"]))
    env = {"PATH": f"{fake.parent}:{os.environ['PATH']}", "ADMIN_TOKEN": "admin-token-value",
           "RESEND_API_KEY": "resend-key-value", "OPERATOR_EMAIL": "op@example.com"}
    return subprocess.run(["bash", "-e", "-c", script], env=env, capture_output=True,
                          text=True, timeout=30, check=False, cwd=tmp_path / "checkout")


@pytest.mark.parametrize("name", ADMIN_READS)
def test_a_refused_admin_read_fails_the_reminders_run(name, tmp_path):
    """`|| exit 0` on these reads turned a revoked ADMIN_TOKEN, or one broken
    endpoint, into a green run that had checked and delivered nothing."""
    step = _named_step("daily-reminders.yml", name)
    refused = _run_step(
        step, tmp_path, 'echo "curl: (22) The requested URL returned error: 401" >&2; exit 22')
    output = refused.stdout + refused.stderr
    assert refused.returncode != 0, output
    assert "::error::" in output
    assert "admin-token-value" not in output

    healthy = _run_step(step, tmp_path, f"echo '{ADMIN_READS[name]}'")
    assert healthy.returncode == 0, healthy.stdout + healthy.stderr


def test_the_orders_digest_reads_nothing_while_payments_is_outside_the_release(tmp_path):
    """/api/admin/orders answers 404 to everyone while the release contract has
    payments off. From 2026-12-23 that 404 failed the run every night: the
    operator was mailed an alert and the dead man's switch got no check-in."""
    from backend.lib.release_scope import RELEASE_SCOPE
    from backend.main import _release_feature_for_path

    # What the skip rests on: the route is closed by this feature and no other.
    assert _release_feature_for_path("/api/admin/orders") == "payments"
    step = _named_step("daily-reminders.yml", "New-orders digest")
    refused = 'echo "curl: (22) The requested URL returned error: 404" >&2; exit 22'
    asked = tmp_path / "asked"
    closed = _run_step(step, tmp_path, f'touch "{asked}"; {refused}', payments=False)
    assert closed.returncode == 0, closed.stdout + closed.stderr
    assert not asked.exists(), "nothing is asked of a route the release closes"
    assert "payments" in closed.stdout

    # Released, the same 404 is a broken read again.
    released = _run_step(step, tmp_path, refused)
    assert released.returncode != 0 and "::error::" in released.stdout + released.stderr

    # A contract the step cannot read is not taken for "off": the step stops
    # there, before it asks.
    unread = _run_step(step, tmp_path, f'touch "{asked}"; echo \'{{"count": 0}}\'')
    assert unread.returncode == 0 and asked.exists(), "the contract is read, then the route"
    asked.unlink()
    (tmp_path / "checkout" / "backend" / "lib" / "release_scope.py").unlink()
    script = re.sub(r"\$\{\{.*?\}\}", "https://backend.example", str(step["run"]))
    unread = subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path / "checkout", capture_output=True,
                            text=True, timeout=30, check=False,
                            env={"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "ADMIN_TOKEN": "t",
                                 "RESEND_API_KEY": "k", "OPERATOR_EMAIL": "op@example.com"})
    assert unread.returncode != 0 and not asked.exists(), unread.stdout + unread.stderr
    assert "release_scope" in unread.stderr

    # The runner has no dependencies installed: the step's own line must read
    # the real contract on a bare interpreter.
    [line] = re.findall(r'python3 -c "([^"]*release_scope[^"]*)"', str(step["run"]))
    bare = subprocess.run([sys.executable, "-S", "-c", line], cwd=_REPO, capture_output=True, text=True,
                          timeout=30, check=False, env={"PATH": os.environ["PATH"]})
    assert (bare.returncode, bare.stdout.strip()) == (0, "on" if RELEASE_SCOPE["payments"] else "off"), bare.stderr


def test_one_failed_admin_read_does_not_stop_the_digests():
    """The digests used to run whatever the health check met. Now that it can
    fail the job, they still run whenever the reminders step succeeded."""
    assert _named_step("daily-reminders.yml", "Fire reminder cron")["id"] == "reminders"
    for name in ("New-feedback digest", "New-orders digest"):
        condition = str(_named_step("daily-reminders.yml", name).get("if", ""))
        assert "!cancelled()" in condition, name
        assert "steps.reminders.outcome == 'success'" in condition, name


# ------------------------------------------------------- committed file sizes
def test_the_daily_scan_fails_before_a_committed_file_reaches_githubs_limit(tmp_path):
    """GitHub refuses a push holding a file over 100 MiB. professor_tracking.json
    was 78.7 MB on 2026-12-21 and nothing measured it, so the first sign would
    have been a refresh that could no longer publish."""
    step = _named_step("ops-scan.yml", "file sizes")
    assert int(step["env"]["LIMIT_BYTES"]) == 85_000_000

    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "small.json").write_bytes(b"x" * 99)
    (tmp_path / "big file.json").write_bytes(b"x" * 100)

    def commit_and_check() -> subprocess.CompletedProcess:
        subprocess.run([*git, "add", "-A"], cwd=tmp_path, check=True)
        subprocess.run([*git, "commit", "-qm", "c"], cwd=tmp_path, check=True)
        return subprocess.run(["bash", "-e", "-c", step["run"]], cwd=tmp_path, text=True,
                              env={**os.environ, "LIMIT_BYTES": "100"},
                              capture_output=True, timeout=30, check=False)

    over = commit_and_check()
    assert over.returncode != 0
    assert "big file.json" in over.stdout and "small.json" not in over.stdout
    (tmp_path / "big file.json").unlink()
    assert commit_and_check().returncode == 0

    (tmp_path / ".git" / "HEAD").write_text("ref: refs/heads/absent\n")
    unlisted = subprocess.run(["bash", "-e", "-c", step["run"]], cwd=tmp_path, capture_output=True,
                              env={**os.environ, "LIMIT_BYTES": "100"}, timeout=30, check=False)
    assert unlisted.returncode != 0


def test_the_size_check_cannot_cost_the_scan_its_check_in():
    names = [str(s.get("name", "")) for s in _steps("ops-scan.yml")]
    order = [next(i for i, n in enumerate(names) if fragment in n)
             for fragment in ("dead man", "file sizes", "Alert operator")]
    assert order == sorted(order), names
