-- AI usage ledger (20270101120000_ai_usage_ledger.sql), on a real migration
-- replay with the platform stubs. No hosted database.
\set ON_ERROR_STOP on
SET client_min_messages = warning;
-- As on Supabase; put back at the end, the stub role does not have it.
ALTER ROLE service_role BYPASSRLS;
INSERT INTO auth.users(id,is_anonymous) SELECT ('b7100000-0000-4000-8000-'||lpad(n::text,12,'0'))::uuid,n=9 FROM generate_series(1,10) n;
CREATE FUNCTION pg_temp.u(n int) RETURNS uuid LANGUAGE sql AS $$ SELECT ('b7100000-0000-4000-8000-'||lpad(n::text,12,'0'))::uuid $$;
CREATE FUNCTION pg_temp.hold(o uuid,a uuid,kind text DEFAULT 'email',opp text DEFAULT 'opp') RETURNS jsonb LANGUAGE sql AS
 $$ SELECT public.ai_ledger_hold(o,a,kind,opp,80,3,1,600,CASE kind WHEN 'email' THEN 1 ELSE 2 END,CASE kind WHEN 'resume' THEN 24 END) $$;
CREATE FUNCTION pg_temp.edit(o uuid,a uuid,parent uuid,parent_kind text DEFAULT 'email',opp text DEFAULT 'opp') RETURNS jsonb LANGUAGE sql AS
 $$ SELECT public.ai_ledger_hold_edit(o,a,parent,parent_kind,opp,3,10,3,1,600,1) $$;
CREATE FUNCTION pg_temp.settle(o uuid,a uuid,h jsonb,outcome text,cost numeric DEFAULT NULL) RETURNS jsonb LANGUAGE sql AS
 $$ SELECT public.ai_ledger_settle(o,a,(h->>'hold_id')::uuid,outcome,cost,0) $$;
CREATE FUNCTION pg_temp.summary(o uuid) RETURNS jsonb LANGUAGE sql AS $$ SELECT public.ai_ledger_summary(o,3,1,50) $$;
CREATE FUNCTION pg_temp.ok(passed boolean,what text) RETURNS void LANGUAGE plpgsql AS
 $$ BEGIN IF passed IS NOT TRUE THEN RAISE EXCEPTION 'TEST FAIL ai ledger: %',what; END IF; END $$;

SET ROLE service_role;
DO $$
DECLARE o uuid:=pg_temp.u(1); a uuid; h jsonb; s jsonb; n int;
BEGIN
 s:=pg_temp.summary(o);
 PERFORM pg_temp.ok(s->'gift'->>'emails'='3' AND s->'gift'->>'resumes'='1' AND s->>'balance_cents'='0'
   AND s->'package'->>'emails'='0' AND s->'actions'='[]'::jsonb,'first read gives the gift '||s::text);
 PERFORM pg_temp.ok((s->'gift'->>'resets_at')::timestamptz=
   (date_trunc('month',now() AT TIME ZONE 'UTC')+interval '1 month') AT TIME ZONE 'UTC','gift resets on the first, UTC');

 -- Held, released, held again under the same id, then charged once.
 a:=gen_random_uuid(); h:=pg_temp.hold(o,a);
 PERFORM pg_temp.ok(h->>'result'='held' AND h->>'source'='gift' AND h->>'cents'='0','gift first');
 PERFORM pg_temp.ok(pg_temp.summary(o)->'gift'->>'emails'='2','a held unit is not available');
 PERFORM pg_temp.ok(pg_temp.hold(o,a)->>'result'='in_progress','same id while held');
 PERFORM pg_temp.ok(pg_temp.settle(o,a,h,'released',0.01)->>'applied'='true','release');
 PERFORM pg_temp.ok(pg_temp.summary(o)->'gift'->>'emails'='3','release gives the unit back');
 PERFORM pg_temp.ok(pg_temp.settle(o,a,h,'released')->>'applied'='false','second release');
 PERFORM pg_temp.ok(pg_temp.summary(o)->'gift'->>'emails'='3','second release gives nothing back');
 s:=h; h:=pg_temp.hold(o,a);
 PERFORM pg_temp.ok(h->>'result'='held' AND h->>'hold_id'<>s->>'hold_id','a released id can be held again');
 PERFORM pg_temp.ok(pg_temp.settle(o,a,s,'charged')->>'applied'='false' AND pg_temp.settle(o,a,s,'released')->>'applied'='false',
   'a settle from the earlier hold does not reach the new one');
 PERFORM pg_temp.ok(pg_temp.settle(o,a,NULL,'charged')->>'applied'='false' AND pg_temp.settle(o,a,NULL,'released')->>'applied'='false',
   'a settle without a hold id changes nothing');
 PERFORM pg_temp.ok(pg_temp.settle(o,a,h,'charged',0.02)->>'applied'='true','charge');
 PERFORM pg_temp.ok(pg_temp.settle(o,a,h,'charged')->>'applied'='false' AND pg_temp.settle(o,a,h,'released')->>'state'='charged',
   'charged is final');
 PERFORM public.ai_ledger_settle(o,a,NULL,NULL,0.005,1);
 PERFORM pg_temp.ok((SELECT (provider_cost_usd,unpriced_requests,state)=(0.035,1,'charged') FROM public.ai_actions WHERE owner_id=o AND action_id=a),
   'late cost is added and nothing else changes');
 PERFORM pg_temp.ok(pg_temp.hold(o,a,'email','other')->>'result'='conflict' AND pg_temp.hold(o,a,'resume')->>'result'='conflict',
   'an id names one action');
 PERFORM pg_temp.ok(pg_temp.hold(o,a)->>'result'='free' AND pg_temp.hold(o,a)->>'result'='finished','one free re-run');

 -- Two more gift emails, then nothing is left and an email is refused.
 FOR n IN 1..2 LOOP a:=gen_random_uuid(); PERFORM pg_temp.settle(o,a,pg_temp.hold(o,a),'charged'); END LOOP;
 PERFORM pg_temp.ok(pg_temp.hold(o,gen_random_uuid())->>'result'='exhausted','fourth email');
 PERFORM pg_temp.ok(pg_temp.hold(o,gen_random_uuid(),'resume')->>'source'='gift','the résumé unit is separate');
 RAISE WARNING 'PASS ai ledger gift, hold, release, charge once, late cost, free re-run';
END $$;

DO $$
DECLARE o uuid:=pg_temp.u(2); a uuid; h jsonb; s jsonb; n int; seen text[]:='{}';
BEGIN
 PERFORM pg_temp.ok(public.ai_ledger_credit(o,'late',1,0,now()+interval '60 days',0)->>'replayed'='false','credit');
 PERFORM public.ai_ledger_credit(o,'never',1,0,NULL,0);
 PERFORM public.ai_ledger_credit(o,'soon',1,0,now()+interval '40 days',100);
 PERFORM public.ai_ledger_credit(o,'gone',5,5,now()-interval '1 second',0);
 PERFORM pg_temp.ok(public.ai_ledger_credit(o,'late',1,0,(SELECT expires_at FROM public.ai_grants WHERE owner_id=o AND period='late'),0)->>'replayed'='true',
   'the same credit twice adds nothing');
 BEGIN PERFORM public.ai_ledger_credit(o,'soon',1,0,now()+interval '40 days',200); RAISE EXCEPTION 'changed credit accepted';
 EXCEPTION WHEN unique_violation THEN NULL; END;
 FOR n IN 1..7 LOOP
  a:=gen_random_uuid(); h:=pg_temp.hold(o,a); PERFORM pg_temp.settle(o,a,h,'charged');
  seen:=seen||coalesce((SELECT g.period FROM public.ai_actions x JOIN public.ai_grants g ON g.id=x.grant_id WHERE x.owner_id=o AND x.action_id=a AND g.kind='package'),h->>'source',h->>'result');
 END LOOP;
 PERFORM pg_temp.ok(seen=ARRAY['gift','gift','gift','soon','late','never','balance'],'spend order '||seen::text);
 s:=pg_temp.summary(o);
 PERFORM pg_temp.ok(s->>'balance_cents'='20' AND s->'package'->>'emails'='0','80 cents taken once '||s::text);
 PERFORM pg_temp.ok((SELECT count(*) FROM public.ai_balance_entries WHERE owner_id=o AND cents=-80)=1,'one charge entry');
 PERFORM pg_temp.ok(pg_temp.hold(o,gen_random_uuid())->>'result'='exhausted','20 cents do not buy an email');

 -- A hold on the balance counts against it before it is charged, and comes back.
 PERFORM public.ai_ledger_credit(o,'more',0,0,NULL,80);
 a:=gen_random_uuid(); h:=pg_temp.hold(o,a);
 PERFORM pg_temp.ok(h->>'cents'='80' AND pg_temp.summary(o)->>'balance_cents'='20','held cents are not available');
 PERFORM pg_temp.settle(o,a,h,'released');
 PERFORM pg_temp.ok(pg_temp.summary(o)->>'balance_cents'='100','released cents are');
 RAISE WARNING 'PASS ai ledger spend order, balance, operator credit';
END $$;

-- Edits: three succeed free, a failed one does not count, the fourth costs 10 cents.
DO $$
DECLARE o uuid:=pg_temp.u(3); p uuid:=gen_random_uuid(); a uuid; h jsonb; n int;
BEGIN
 h:=pg_temp.hold(o,p);
 PERFORM pg_temp.ok(pg_temp.edit(o,gen_random_uuid(),p)->>'result'='no_parent','a held parent');
 PERFORM pg_temp.settle(o,p,h,'charged');
 PERFORM pg_temp.ok(pg_temp.edit(o,gen_random_uuid(),gen_random_uuid())->>'result'='no_parent','an unknown parent');
 PERFORM pg_temp.ok(pg_temp.edit(o,gen_random_uuid(),NULL)->>'result'='no_parent','no parent named');
 PERFORM pg_temp.ok(pg_temp.edit(pg_temp.u(4),gen_random_uuid(),p)->>'result'='no_parent','another account''s parent');
 PERFORM pg_temp.ok(pg_temp.edit(o,gen_random_uuid(),p,'resume')->>'result'='no_parent','a parent of the other kind');
 PERFORM pg_temp.ok(pg_temp.edit(o,gen_random_uuid(),p,'email','other')->>'result'='no_parent','a parent for another opportunity');
 a:=gen_random_uuid(); PERFORM pg_temp.settle(o,a,pg_temp.edit(o,a,p),'released');
 FOR n IN 1..3 LOOP a:=gen_random_uuid(); h:=pg_temp.edit(o,a,p);
  PERFORM pg_temp.ok(h->>'source'='included' AND h->>'cents'='0','included edit '||n); PERFORM pg_temp.settle(o,a,h,'charged'); END LOOP;
 PERFORM pg_temp.ok(pg_temp.edit(o,a,gen_random_uuid())->>'result'='no_parent' AND pg_temp.edit(o,a,p)->>'result'='free','edit replay');
 PERFORM pg_temp.ok(pg_temp.edit(o,gen_random_uuid(),p)->>'result'='exhausted','fourth edit without money');
 PERFORM pg_temp.ok(pg_temp.edit(o,gen_random_uuid(),a)->>'result'='no_parent','an edit is not a parent');
 PERFORM public.ai_ledger_credit(o,'edits',0,0,NULL,15);
 a:=gen_random_uuid(); h:=pg_temp.edit(o,a,p);
 PERFORM pg_temp.ok(h->>'source'='balance' AND h->>'cents'='10','fourth edit costs 10'); PERFORM pg_temp.settle(o,a,h,'charged');
 PERFORM pg_temp.ok(pg_temp.summary(o)->>'balance_cents'='5','balance after the fourth edit');
 PERFORM pg_temp.ok((SELECT x->>'included_edits_used' FROM jsonb_array_elements(pg_temp.summary(o)->'actions') x WHERE x->>'action_id'=p::text)='3','edits used is reported');
 RAISE WARNING 'PASS ai ledger edits';
END $$;

-- One résumé: free steps share the id, the opportunity binds when first named,
-- and after the charge further steps are free up to the cap and for 24 hours.
DO $$
DECLARE o uuid:=pg_temp.u(5); a uuid:=gen_random_uuid(); h jsonb;
BEGIN
 h:=pg_temp.hold(o,a,'resume',NULL); PERFORM pg_temp.settle(o,a,h,'released');
 h:=pg_temp.hold(o,a,'resume','opp'); PERFORM pg_temp.ok(h->>'result'='held','second step'); PERFORM pg_temp.settle(o,a,h,'charged');
 PERFORM pg_temp.ok(pg_temp.hold(o,a,'resume','other')->>'result'='conflict','bound to its opportunity');
 PERFORM pg_temp.ok(pg_temp.hold(o,a,'resume',NULL)->>'result'='free','a later step without one');
 PERFORM pg_temp.ok(pg_temp.hold(o,a,'resume','opp')->>'result'='free' AND pg_temp.hold(o,a,'resume','opp')->>'result'='finished','step cap');
 PERFORM pg_temp.ok(pg_temp.hold(o,gen_random_uuid(),'resume')->>'result'='exhausted','one résumé a month');
END $$;
RESET ROLE;
UPDATE public.ai_actions SET free_runs=0,settled_at=now()-interval '24 hours 1 second' WHERE owner_id=pg_temp.u(5);
-- Last month's gift, one unit used, and an abandoned hold on it.
DO $$
DECLARE o uuid:=pg_temp.u(6); a uuid:=gen_random_uuid(); h jsonb; b uuid:=gen_random_uuid();
BEGIN
 PERFORM pg_temp.ok((SELECT pg_temp.hold(pg_temp.u(5),action_id,'resume','opp')->>'result' FROM public.ai_actions WHERE owner_id=pg_temp.u(5) AND state='charged')='finished','24 hours');
 h:=pg_temp.hold(o,a); PERFORM pg_temp.hold(o,b);
 UPDATE public.ai_actions SET expires_at=now()-interval '1 second' WHERE owner_id=o AND action_id=a;
 PERFORM pg_temp.ok(pg_temp.summary(o)->'gift'->>'emails'='2','only the expired hold is swept');
 PERFORM pg_temp.ok(pg_temp.settle(o,a,h,'charged')->>'applied'='false','a swept hold cannot be charged');
 PERFORM pg_temp.ok(pg_temp.hold(o,a)->>'result'='held','and can be held again');
 UPDATE public.ai_grants SET period='2000-01',expires_at=now()-interval '1 second' WHERE owner_id=o;
 PERFORM pg_temp.ok(pg_temp.summary(o)->'gift'->>'emails'='3','a new month starts at three, whatever was left');
 PERFORM pg_temp.ok((SELECT count(*) FROM public.ai_grants WHERE owner_id=o)=2,'last month''s row stays');
 RAISE WARNING 'PASS ai ledger résumé steps, expiry sweep, monthly reset';
END $$;

-- Who is refused, and who can read or write what.
INSERT INTO public.merged_devices(source_device_id,target_device_id,summary) VALUES(pg_temp.u(8)::text,pg_temp.u(1)::text,'{}'::jsonb);
SET ROLE service_role;
DO $$
DECLARE n int; o uuid;
BEGIN
 FOREACH o IN ARRAY ARRAY[pg_temp.u(8),pg_temp.u(9),pg_temp.u(99)] LOOP
  PERFORM pg_temp.ok(pg_temp.hold(o,gen_random_uuid())->>'result'='identity_refused' AND pg_temp.summary(o)->>'result'='identity_refused','refused '||o);
  BEGIN PERFORM public.ai_ledger_credit(o,'x',1,0,NULL,0); RAISE EXCEPTION 'credited a refused account';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
 END LOOP;
 PERFORM pg_temp.ok(NOT EXISTS(SELECT 1 FROM public.ai_grants WHERE owner_id IN (pg_temp.u(8),pg_temp.u(9))),'no gift for a refused account');
 BEGIN UPDATE public.ai_grants SET email_used=0; RAISE EXCEPTION 'service role wrote a table directly';
 EXCEPTION WHEN insufficient_privilege THEN NULL; END;
END $$;
RESET ROLE;
SET ROLE authenticated;
SELECT set_config('test.uid',pg_temp.u(2)::text,false);
DO $$
DECLARE statement text;
BEGIN
 PERFORM pg_temp.ok((SELECT count(*)>0 AND bool_and(owner_id=pg_temp.u(2)) FROM public.ai_grants)
   AND (SELECT count(action_id)>0 AND bool_and(owner_id=pg_temp.u(2)) FROM public.ai_actions)
   AND (SELECT count(*)>0 AND bool_and(owner_id=pg_temp.u(2)) FROM public.ai_balance_entries),'a browser reads its own rows only');
 FOREACH statement IN ARRAY ARRAY['SELECT provider_cost_usd FROM public.ai_actions','SELECT hold_id FROM public.ai_actions',
   'UPDATE public.ai_grants SET email_used=0','DELETE FROM public.ai_actions',
   'INSERT INTO public.ai_balance_entries(owner_id,cents,reference) VALUES(auth.uid(),100,''x'')',
   'SELECT public.ai_ledger_credit(auth.uid(),''x'',1,0,NULL,0)','SELECT public.ai_ledger_summary(auth.uid(),3,1,50)',
   'SELECT public.ai_ledger_hold(auth.uid(),gen_random_uuid(),''email'',''o'',80,3,1,600,1,NULL)',
   'SELECT private.ai_ledger_settle(auth.uid(),gen_random_uuid(),NULL,NULL,0,0)','SELECT private.ai_ledger_release(auth.uid())'] LOOP
  BEGIN EXECUTE statement; RAISE EXCEPTION 'a browser could run: %',statement;
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
 END LOOP;
END $$;
RESET ROLE;
SET ROLE anon;
DO $$ BEGIN
 BEGIN PERFORM 1 FROM public.ai_grants; RAISE EXCEPTION 'anon reads grants'; EXCEPTION WHEN insufficient_privilege THEN NULL; END;
END $$;
RESET ROLE;
DELETE FROM auth.users WHERE id IN (pg_temp.u(2),pg_temp.u(3));
DO $$ BEGIN
 PERFORM pg_temp.ok(NOT EXISTS(SELECT 1 FROM public.ai_grants WHERE owner_id IN (pg_temp.u(2),pg_temp.u(3)))
   AND NOT EXISTS(SELECT 1 FROM public.ai_actions WHERE owner_id IN (pg_temp.u(2),pg_temp.u(3)))
   AND NOT EXISTS(SELECT 1 FROM public.ai_balance_entries WHERE owner_id IN (pg_temp.u(2),pg_temp.u(3))),'account deletion removes the ledger');
 RAISE WARNING 'PASS ai ledger refusals, grants, read-own, deletion';
END $$;
ALTER ROLE service_role NOBYPASSRLS;
