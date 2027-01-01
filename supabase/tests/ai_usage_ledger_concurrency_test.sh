#!/usr/bin/env bash
# Sourced by run_flow_b_test.sh, which supplies the disposable cluster.
# Each race holds the first session's transaction open, waits until the second
# is blocked on the owner lock, then lets both finish.
set -euo pipefail
LEDGER_UID='b7200000-0000-4000-8000-000000000001'
LEDGER_A='b7200000-0000-4000-8000-00000000000a'
LEDGER_B='b7200000-0000-4000-8000-00000000000b'
"${PSQL[@]}" -c "INSERT INTO auth.users(id) VALUES ('$LEDGER_UID'),('b7200000-0000-4000-8000-000000000002')"
ledger_hold() { printf "SELECT public.ai_ledger_hold('%s','%s','email','opp',80,%s,0,600,1,NULL,NULL,NULL)" "$LEDGER_UID" "$1" "$2"; }
ledger_settle() { printf "SELECT public.ai_ledger_settle('%s','%s','%s','%s',0.01,0)" "$LEDGER_UID" "$1" "$2" "$3"; }
ledger_wait() {
  for _attempt in {1..200}; do
    if "${PSQL[@]}" -At -c "SELECT 1 FROM pg_stat_activity WHERE application_name='$1' AND wait_event='$2'" | grep -q 1; then return 0; fi
    sleep 0.02
  done
  return 1
}
# ledger_race <first statement> <second statement>: results in ledger-a.log and ledger-b.log.
ledger_race() {
  local a b
  PGAPPNAME=ofe_ledger_a "${PSQL[@]}" -At -c "BEGIN; SET LOCAL ROLE service_role; $1; SELECT pg_sleep(1.5); COMMIT" >"$WORK/ledger-a.log" 2>&1 &
  a=$!
  if ! ledger_wait ofe_ledger_a PgSleep; then wait "$a" || true; cat "$WORK/ledger-a.log"; exit 1; fi
  PGAPPNAME=ofe_ledger_b "${PSQL[@]}" -At -c "SET ROLE service_role; $2" >"$WORK/ledger-b.log" 2>&1 &
  b=$!
  if ! ledger_wait ofe_ledger_b advisory; then wait "$b" || true; cat "$WORK/ledger-b.log"; exit 1; fi
  wait "$a"; wait "$b"
}
ledger_expect() {
  if ! grep -q "$2" "$WORK/ledger-$1.log"; then echo "ledger $1: expected $2"; cat "$WORK/ledger-a.log" "$WORK/ledger-b.log"; exit 1; fi
}

# The month's gift is one email here, and neither session has created it yet.
ledger_race "$(ledger_hold "$LEDGER_A" 1)" "$(ledger_hold "$LEDGER_B" 1)"
ledger_expect a '"result": "held"'; ledger_expect b '"result": "exhausted"'
"${PSQL[@]}" -c "DO \$\$ BEGIN IF (SELECT count(*) FROM public.ai_grants WHERE owner_id='$LEDGER_UID') <> 1 OR (SELECT count(*) FROM public.ai_actions WHERE owner_id='$LEDGER_UID') <> 1 THEN RAISE EXCEPTION 'two holds took one unit'; END IF; END \$\$"
printf '%s\n' 'PASS ai ledger concurrent holds for the last unit: one held, one refused, one gift row'

HOLD="$("${PSQL[@]}" -At -c "SELECT hold_id FROM public.ai_actions WHERE owner_id='$LEDGER_UID' AND action_id='$LEDGER_A'")"
ledger_race "$(ledger_settle "$LEDGER_A" "$HOLD" released)" "$(ledger_settle "$LEDGER_A" "$HOLD" charged)"
ledger_expect a '"applied": true'; ledger_expect b '"applied": false'; ledger_expect b '"state": "released"'
"${PSQL[@]}" -c "DO \$\$ BEGIN IF (SELECT email_used FROM public.ai_grants WHERE owner_id='$LEDGER_UID') <> 0 THEN RAISE EXCEPTION 'released unit not returned once'; END IF; END \$\$"
printf '%s\n' 'PASS ai ledger concurrent release and charge of one hold: the first decides'

ledger_race "$(ledger_hold "$LEDGER_A" 1)" "$(ledger_hold "$LEDGER_A" 1)"
ledger_expect a '"result": "held"'; ledger_expect b '"result": "in_progress"'
printf '%s\n' 'PASS ai ledger concurrent holds under one action id: one hold'

# The same charge twice on the balance leaves one entry.
"${PSQL[@]}" -c "SELECT public.ai_ledger_credit('$LEDGER_UID','race',0,0,NULL,160)" >/dev/null
"${PSQL[@]}" -c "$(ledger_hold "$LEDGER_B" 1)" >/dev/null
HOLD="$("${PSQL[@]}" -At -c "SELECT hold_id FROM public.ai_actions WHERE owner_id='$LEDGER_UID' AND action_id='$LEDGER_B' AND source='balance'")"
ledger_race "$(ledger_settle "$LEDGER_B" "$HOLD" charged)" "$(ledger_settle "$LEDGER_B" "$HOLD" charged)"
ledger_expect a '"applied": true'; ledger_expect b '"applied": false'
"${PSQL[@]}" -c "DO \$\$ BEGIN IF (SELECT sum(cents) FROM public.ai_balance_entries WHERE owner_id='$LEDGER_UID') <> 80 THEN RAISE EXCEPTION 'charged twice'; END IF; END \$\$"
printf '%s\n' 'PASS ai ledger concurrent charges of one hold: 80 cents once'

# A merge that retires the account while a hold waits: the hold is refused.
ledger_race "RESET ROLE; SET LOCAL test.uid='b7200000-0000-4000-8000-000000000002'; SELECT pg_advisory_xact_lock(hashtext('ofe-profile:$LEDGER_UID')); INSERT INTO public.merged_devices(source_device_id,target_device_id,summary) VALUES('$LEDGER_UID','b7200000-0000-4000-8000-000000000002','{}'::jsonb)" \
  "$(ledger_hold 'b7200000-0000-4000-8000-00000000000c' 1)"
ledger_expect b '"result": "identity_refused"'
"${PSQL[@]}" -c "DO \$\$ BEGIN IF (SELECT sum(cents) FROM public.ai_balance_entries WHERE owner_id='b7200000-0000-4000-8000-000000000002') <> 80 OR (SELECT sum(cents) FROM public.ai_balance_entries WHERE owner_id='$LEDGER_UID') <> 0 THEN RAISE EXCEPTION 'balance not moved once'; END IF; END \$\$"
printf '%s\n' 'PASS ai ledger hold that waited on a merge: the retired id is refused, its balance moved'
