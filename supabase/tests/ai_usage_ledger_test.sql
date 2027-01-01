-- AI usage ledger (20270101120000_ai_usage_ledger.sql), on a real migration
-- replay with the platform stubs. No hosted database.
\set ON_ERROR_STOP on
SET client_min_messages = warning;
-- As on Supabase; put back at the end, the stub role does not have it.
ALTER ROLE service_role BYPASSRLS;
INSERT INTO auth.users(id,is_anonymous) SELECT ('b7100000-0000-4000-8000-'||lpad(n::text,12,'0'))::uuid,n=9 FROM generate_series(1,20) n;
CREATE FUNCTION pg_temp.u(n int) RETURNS uuid LANGUAGE sql AS $$ SELECT ('b7100000-0000-4000-8000-'||lpad(n::text,12,'0'))::uuid $$;
CREATE FUNCTION pg_temp.hold(o uuid,a uuid,kind text DEFAULT 'email',opp text DEFAULT 'opp') RETURNS jsonb LANGUAGE sql AS
 $$ SELECT public.ai_ledger_hold(o,a,kind,opp,80,3,1,600,CASE kind WHEN 'email' THEN 2 END,CASE kind WHEN 'resume' THEN 24 END,
   CASE kind WHEN 'resume' THEN 4 END,CASE kind WHEN 'resume' THEN 2 END) $$;
CREATE FUNCTION pg_temp.edit(o uuid,a uuid,parent uuid,parent_kind text DEFAULT 'email',opp text DEFAULT 'opp') RETURNS jsonb LANGUAGE sql AS
 $$ SELECT public.ai_ledger_hold_edit(o,a,parent,parent_kind,opp,3,10,3,1,600,2) $$;
CREATE FUNCTION pg_temp.settle(o uuid,a uuid,h jsonb,outcome text,cost numeric DEFAULT NULL) RETURNS jsonb LANGUAGE sql AS
 $$ SELECT public.ai_ledger_settle(o,a,(h->>'hold_id')::uuid,outcome,cost,0) $$;
CREATE FUNCTION pg_temp.summary(o uuid) RETURNS jsonb LANGUAGE sql AS $$ SELECT public.ai_ledger_summary(o,3,1,50,2,2,24,4) $$;
CREATE FUNCTION pg_temp.left_free(o uuid,a uuid) RETURNS text LANGUAGE sql AS
 $$ SELECT (x->>'free_requests_left')||coalesce(' until '||(x->>'free_until'),'') FROM jsonb_array_elements(pg_temp.summary(o)->'actions') x WHERE x->>'action_id'=a::text $$;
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
 PERFORM pg_temp.ok(pg_temp.summary(o)->'gift'->>'emails'='2' AND pg_temp.left_free(o,a)='0','a held unit is not available');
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
 PERFORM pg_temp.ok(pg_temp.left_free(o,a)='2' AND pg_temp.hold(o,a)->>'result'='free' AND pg_temp.left_free(o,a)='1'
   AND pg_temp.hold(o,a)->>'result'='free' AND pg_temp.left_free(o,a)='0' AND pg_temp.hold(o,a)->>'result'='finished','two free re-runs, and the summary says how many are left');

 -- Two more gift emails, then nothing is left and an email is refused.
 FOR n IN 1..2 LOOP a:=gen_random_uuid(); PERFORM pg_temp.settle(o,a,pg_temp.hold(o,a),'charged'); END LOOP;
 PERFORM pg_temp.ok(pg_temp.hold(o,gen_random_uuid())->>'result'='exhausted','fourth email');
 PERFORM pg_temp.ok(pg_temp.hold(o,gen_random_uuid(),'resume')->>'source'='gift','the résumé unit is separate');
 RAISE WARNING 'PASS ai ledger gift, hold, release, charge once, late cost, free re-runs';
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
 PERFORM pg_temp.ok(pg_temp.edit(o,a,gen_random_uuid())->>'result'='no_parent' AND pg_temp.edit(o,a,p)->>'result'='free' AND pg_temp.left_free(o,a)='1','edit replay');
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
 PERFORM pg_temp.ok(pg_temp.left_free(o,a)='2 until '||(SELECT to_jsonb(settled_at+interval '24 hours')#>>'{}' FROM public.ai_actions WHERE owner_id=o AND action_id=a),'requests before the charge count, and the 24 hours run from it');
 PERFORM pg_temp.ok(pg_temp.hold(o,a,'resume',NULL)->>'result'='free','a later step without one');
 PERFORM pg_temp.ok(pg_temp.hold(o,a,'resume','opp')->>'result'='free' AND pg_temp.left_free(o,a) LIKE '0 until %' AND pg_temp.hold(o,a,'resume','opp')->>'result'='finished','step cap');
 PERFORM pg_temp.ok(pg_temp.hold(o,gen_random_uuid(),'resume')->>'result'='exhausted','one résumé a month');
END $$;
RESET ROLE;
UPDATE public.ai_actions SET runs=1,settled_at=now()-interval '24 hours 1 second' WHERE owner_id=pg_temp.u(5);
-- Last month's gift, one unit used, and an abandoned hold on it.
DO $$
DECLARE o uuid:=pg_temp.u(6); a uuid:=gen_random_uuid(); h jsonb; b uuid:=gen_random_uuid();
BEGIN
 PERFORM pg_temp.ok((SELECT pg_temp.hold(pg_temp.u(5),action_id,'resume','opp')->>'result' FROM public.ai_actions WHERE owner_id=pg_temp.u(5) AND state='charged')='finished','24 hours');
 PERFORM pg_temp.ok((SELECT pg_temp.left_free(pg_temp.u(5),action_id) FROM public.ai_actions WHERE owner_id=pg_temp.u(5) AND state='charged') LIKE '0 until %','nothing is free after them');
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

-- What a settle, a re-hold and a credit may not do.
SET ROLE service_role;
DO $$
DECLARE o uuid:=pg_temp.u(11); p uuid:=gen_random_uuid(); q uuid:=gen_random_uuid(); a uuid:=gen_random_uuid(); h jsonb; x public.ai_actions%ROWTYPE; n int; old_expiry timestamptz;
BEGIN
 h:=pg_temp.hold(o,a); SELECT * INTO x FROM public.ai_actions WHERE owner_id=o AND action_id=a; old_expiry:=x.expires_at;
 PERFORM pg_temp.ok(x.expires_at-x.created_at=interval '600 seconds','a hold lasts as long as asked');
 BEGIN PERFORM pg_temp.settle(o,a,h,'charged',-0.01); RAISE EXCEPTION 'negative cost accepted'; EXCEPTION WHEN invalid_parameter_value THEN NULL; END;
 BEGIN PERFORM pg_temp.settle(o,a,h,'charged','NaN'); RAISE EXCEPTION 'NaN cost accepted'; EXCEPTION WHEN invalid_parameter_value THEN NULL; END;
 FOR n IN 1..3 LOOP BEGIN
  PERFORM public.ai_ledger_credit(o,'negative',CASE n WHEN 1 THEN -1 ELSE 2 END,CASE n WHEN 2 THEN -1 ELSE 2 END,NULL,CASE n WHEN 3 THEN -1 ELSE 2 END);
  RAISE EXCEPTION 'negative credit % accepted',n; EXCEPTION WHEN invalid_parameter_value THEN NULL; END; END LOOP;
 BEGIN PERFORM public.ai_ledger_credit(o,'merged:x',1,0,NULL,0); RAISE EXCEPTION 'a merge''s reference accepted'; EXCEPTION WHEN invalid_parameter_value THEN NULL; END;
 PERFORM pg_temp.settle(o,a,h,'released');
 -- Spend the gift on others, then the first id comes back on money worth exactly one email.
 FOREACH p IN ARRAY ARRAY[p,q,gen_random_uuid()] LOOP PERFORM pg_temp.settle(o,p,pg_temp.hold(o,p),'charged'); END LOOP;
 PERFORM public.ai_ledger_credit(o,'exact',0,0,NULL,80);
 h:=public.ai_ledger_hold(o,a,'email','opp',80,3,1,30,1,NULL,NULL,NULL); SELECT * INTO x FROM public.ai_actions WHERE owner_id=o AND action_id=a;
 PERFORM pg_temp.ok(h->>'result'='held' AND h->>'source'='balance','a balance equal to the price buys one');
 PERFORM pg_temp.ok(x.source='balance' AND x.cents=80 AND x.grant_id IS NULL AND x.settled_at IS NULL AND x.runs=2 AND x.expires_at<old_expiry,
   'a second hold replaces everything of the first '||to_jsonb(x)::text);
 PERFORM pg_temp.settle(o,a,h,'released');
 PERFORM pg_temp.ok(pg_temp.edit(o,gen_random_uuid(),a)->>'result'='no_parent','a released parent');
 a:=gen_random_uuid(); PERFORM pg_temp.settle(o,a,pg_temp.edit(o,a,q),'charged');
 p:=(SELECT action_id FROM public.ai_actions WHERE owner_id=o AND kind='email' AND state='charged' AND action_id<>q LIMIT 1);
 PERFORM pg_temp.ok(pg_temp.edit(o,a,p)->>'result'='conflict','an edit id under another valid parent');
 RAISE WARNING 'PASS ai ledger re-hold, parents, exact balance, refused amounts';
END $$;

-- At most 4 requests per résumé and 2 uncharged résumés a day here (40 and 10 in ai_pricing).
DO $$
DECLARE o uuid:=pg_temp.u(12); a uuid:=gen_random_uuid(); b uuid:=gen_random_uuid(); h jsonb; n int;
BEGIN
 FOR n IN 1..4 LOOP h:=pg_temp.hold(o,a,'resume'); PERFORM pg_temp.ok(h->>'result'='held','step '||n); PERFORM pg_temp.settle(o,a,h,'released'); END LOOP;
 PERFORM pg_temp.ok(pg_temp.hold(o,a,'resume')->>'result'='finished','fifth request of one uncharged action');
 h:=pg_temp.hold(o,b,'resume'); PERFORM pg_temp.settle(o,b,h,'released');
 PERFORM pg_temp.ok(pg_temp.hold(o,gen_random_uuid(),'resume')->>'result'='steps_limit','third uncharged résumé today');
 PERFORM pg_temp.ok(pg_temp.summary(o)->'gift'->>'resumes'='1' AND pg_temp.hold(o,gen_random_uuid())->>'result'='held','nothing was taken and emails go on');
 h:=pg_temp.hold(o,b,'resume'); PERFORM pg_temp.ok(h->>'result'='held','an action already open goes on'); PERFORM pg_temp.settle(o,b,h,'charged');
 PERFORM public.ai_ledger_credit(o,'r',0,1,NULL,0);
 PERFORM pg_temp.ok(pg_temp.hold(o,gen_random_uuid(),'resume')->>'result'='held','a charged résumé does not count');
 PERFORM pg_temp.ok(pg_temp.hold(o,b,'resume')->>'result'='free' AND pg_temp.hold(o,b,'resume')->>'result'='free'
   AND pg_temp.hold(o,b,'resume')->>'result'='finished','requests before the charge count in the total');
END $$;
RESET ROLE;
UPDATE public.ai_actions SET created_at=date_trunc('day',now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'-interval '1 second'
  WHERE owner_id=pg_temp.u(12) AND kind='resume' AND state='released';
UPDATE public.ai_actions SET state='released',expires_at=now(),settled_at=now() WHERE owner_id=pg_temp.u(12) AND kind='resume' AND state='held';
UPDATE public.ai_grants SET resume_used=0 WHERE owner_id=pg_temp.u(12);
DO $$ BEGIN PERFORM pg_temp.ok(pg_temp.hold(pg_temp.u(12),gen_random_uuid(),'resume')->>'result'='held','yesterday''s do not count');
 RAISE WARNING 'PASS ai ledger résumé request limits'; END $$;

-- A substituted clock. Every reading is later than the one before it, so a
-- function that read it twice would see both sides of the month.
CREATE TABLE pg_temp.readings(n int,at timestamptz);
CREATE SEQUENCE pg_temp.reading;
CREATE OR REPLACE FUNCTION private.ai_ledger_now() RETURNS timestamptz LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE i bigint:=nextval('pg_temp.reading'); BEGIN RETURN (SELECT at FROM pg_temp.readings WHERE n=i); END $$;
DO $$
DECLARE o uuid:=pg_temp.u(13); h jsonb; before_midnight timestamptz:='2031-01-31 23:59:59.9+00'; after_midnight timestamptz:='2031-02-01 00:00:00.1+00';
BEGIN
 PERFORM public.ai_ledger_credit(o,'clock',0,0,NULL,800);
 INSERT INTO pg_temp.readings VALUES(1,before_midnight),(2,after_midnight);
 h:=pg_temp.hold(o,gen_random_uuid());
 PERFORM pg_temp.ok(h->>'source'='gift' AND currval('pg_temp.reading')=1,'one reading and January''s gift, not the balance '||h::text);
 PERFORM pg_temp.ok((SELECT period FROM public.ai_grants WHERE owner_id=o)='2031-01','January''s gift');
 h:=pg_temp.hold(o,gen_random_uuid());
 PERFORM pg_temp.ok(h->>'source'='gift' AND (SELECT max(period) FROM public.ai_grants WHERE owner_id=o)='2031-02','February''s gift on the other side');
 -- The gift goes first even when a package ends sooner.
 INSERT INTO pg_temp.readings VALUES(3,after_midnight),(4,after_midnight+interval '10 minutes'),(5,after_midnight+interval '10 minutes');
 PERFORM public.ai_ledger_credit(o,'short',1,0,after_midnight+interval '1 hour',0);
 h:=pg_temp.hold(o,gen_random_uuid());
 PERFORM pg_temp.ok(h->>'source'='gift','gift before a sooner-expiring package');
 h:=pg_temp.summary(o);
 PERFORM pg_temp.ok(h->'gift'->>'emails'='3' AND h->'package'->>'emails'='1','the sweep uses the same reading, ten minutes on '||h::text);
 RAISE WARNING 'PASS ai ledger reads the clock once, across the end of a month';
END $$;
CREATE OR REPLACE FUNCTION private.ai_ledger_now() RETURNS timestamptz LANGUAGE sql VOLATILE SET search_path = '' AS $$ SELECT clock_timestamp() $$;

-- A merge moves packages and the balance once, and no gift.
SELECT public.ai_ledger_credit(pg_temp.u(14),'pack',2,1,now()+interval '90 days',0),public.ai_ledger_credit(pg_temp.u(14),'dead',5,5,now()-interval '1 day',0),
  public.ai_ledger_credit(pg_temp.u(14),'cash',0,0,NULL,200),public.ai_ledger_credit(pg_temp.u(15),'own',1,0,NULL,30);
SELECT set_config('test.uid',pg_temp.u(14)::text,false),set_config('test.jwt','{"is_anonymous":true}',false);
CREATE TABLE pg_temp.merge_grant AS SELECT public.mint_merge_grant('ledger-merge@example.invalid')::text AS token;
DO $$
DECLARE s uuid:=pg_temp.u(14); t uuid:=pg_temp.u(15); a uuid; h jsonb; held uuid[]:='{}'; first jsonb; before_state jsonb; n int;
BEGIN
 -- The source spends its gift and 80 cents, and has a package email and 80 more cents held.
 FOR n IN 1..3 LOOP a:=gen_random_uuid(); PERFORM pg_temp.settle(s,a,pg_temp.hold(s,a),'charged'); END LOOP;
 UPDATE public.ai_grants SET email_used=email_units WHERE owner_id=s AND period='pack';
 a:=gen_random_uuid(); PERFORM pg_temp.settle(s,a,pg_temp.hold(s,a),'charged');
 a:=gen_random_uuid(); PERFORM pg_temp.ok(pg_temp.hold(s,a)->>'source'='balance','held cents'); held:=held||a;
 UPDATE public.ai_grants SET email_used=0 WHERE owner_id=s AND period='pack';
 a:=gen_random_uuid(); h:=pg_temp.hold(s,a); PERFORM pg_temp.ok(h->>'source'='package','held package unit'); held:=held||a;

 PERFORM set_config('test.uid',t::text,false),set_config('test.jwt','{"email":"ledger-merge@example.invalid"}',false);
 first:=public.redeem_merge_grant((SELECT token FROM pg_temp.merge_grant)::uuid);
 PERFORM pg_temp.ok(first->>'merged'='true','merged '||first::text);
 PERFORM pg_temp.ok((SELECT bool_and(state='released') FROM public.ai_actions WHERE owner_id=s AND action_id=ANY(held)),'held actions are given back');
 PERFORM pg_temp.ok(pg_temp.settle(s,a,h,'charged')->>'applied'='false','and their settle does nothing');
 h:=pg_temp.summary(t);
 PERFORM pg_temp.ok(h->>'balance_cents'='150' AND h->'package'->>'emails'='3' AND h->'package'->>'resumes'='1'
   AND h->'gift'->>'emails'='3' AND h->'gift'->>'resumes'='1','30 and 120 cents, both packages, one gift '||h::text);
 PERFORM pg_temp.ok(private.ai_ledger_balance(s)=0 AND (SELECT array_agg(kind||period ORDER BY kind) FROM public.ai_grants WHERE owner_id=s)
   =ARRAY['gift'||to_char(now() AT TIME ZONE 'UTC','YYYY-MM'),'packagedead'],'the source keeps its gift and what had expired');
 SELECT jsonb_build_object('g',(SELECT jsonb_agg(g ORDER BY id) FROM public.ai_grants g),'b',(SELECT jsonb_agg(b ORDER BY id) FROM public.ai_balance_entries b)) INTO before_state;
 PERFORM pg_temp.ok(public.redeem_merge_grant((SELECT token FROM pg_temp.merge_grant)::uuid)=first,'replayed merge');
 PERFORM pg_temp.ok(before_state=jsonb_build_object('g',(SELECT jsonb_agg(g ORDER BY id) FROM public.ai_grants g),'b',(SELECT jsonb_agg(b ORDER BY id) FROM public.ai_balance_entries b)),
   'a replayed merge moves nothing');
 -- A payment retried against the account that is left adds nothing, in units or in money.
 PERFORM pg_temp.ok(public.ai_ledger_credit(t,'cash',0,0,NULL,200)->>'replayed'='true','top-up retried after the merge');
 PERFORM pg_temp.ok(public.ai_ledger_credit(t,'pack',2,1,(SELECT expires_at FROM public.ai_grants WHERE period='pack'),0)->>'replayed'='true','package retried after the merge');
 PERFORM pg_temp.ok(pg_temp.summary(t)->>'balance_cents'='150','nothing was added');
 FOR n IN 1..2 LOOP
  BEGIN
   PERFORM public.ai_ledger_credit(pg_temp.u(16),(ARRAY['own','clock'])[n],1,0,NULL,CASE n WHEN 1 THEN 30 ELSE 0 END);
   RAISE EXCEPTION 'one reference in two live accounts';
  EXCEPTION WHEN unique_violation THEN PERFORM pg_temp.ok(SQLERRM='ai_credit_conflict','conflict '||SQLERRM); END;
 END LOOP;
 BEGIN
  PERFORM public.ai_ledger_credit(pg_temp.u(16),'x',1,0,NULL,0);
  INSERT INTO public.merged_devices(source_device_id,target_device_id,summary) VALUES(pg_temp.u(16)::text,pg_temp.u(17)::text,'{}'::jsonb);
  RAISE EXCEPTION 'moved to an account the caller does not hold';
 EXCEPTION WHEN insufficient_privilege THEN NULL; END;
 RAISE WARNING 'PASS ai ledger merge: packages and balance once, holds given back, no gift, exact replay';
END $$;
SELECT set_config('test.jwt','',false);

-- Who is refused, and who can read or write what.
-- u(8) had a full ledger before the merge; the rows that stay are no longer readable.
SELECT public.ai_ledger_credit(pg_temp.u(8),'topup',0,0,NULL,80),pg_temp.hold(pg_temp.u(8),gen_random_uuid());
SELECT set_config('test.uid',pg_temp.u(1)::text,false);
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
 PERFORM pg_temp.ok(NOT EXISTS(SELECT 1 FROM public.ai_grants WHERE owner_id=pg_temp.u(9)),'no gift for a guest');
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
   'SELECT public.ai_ledger_credit(auth.uid(),''x'',1,0,NULL,0)','SELECT public.ai_ledger_summary(auth.uid(),3,1,50,2,2,24,40)',
   'SELECT public.ai_ledger_hold(auth.uid(),gen_random_uuid(),''email'',''o'',80,3,1,600,1,NULL,NULL,NULL)',
   'SELECT private.ai_ledger_settle(auth.uid(),gen_random_uuid(),NULL,NULL,0,0)','SELECT private.ai_ledger_release(auth.uid(),now())','SELECT private.ai_ledger_now()'] LOOP
  BEGIN EXECUTE statement; RAISE EXCEPTION 'a browser could run: %',statement;
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
 END LOOP;
END $$;
RESET ROLE;
DO $$ BEGIN PERFORM pg_temp.ok((SELECT count(*) FROM public.ai_grants WHERE owner_id=pg_temp.u(8))>0
   AND (SELECT count(*) FROM public.ai_actions WHERE owner_id=pg_temp.u(8))>0
   AND (SELECT count(*) FROM public.ai_balance_entries WHERE owner_id=pg_temp.u(8))>0,'the retired account has rows'); END $$;
SET ROLE authenticated;
SELECT set_config('test.uid',pg_temp.u(8)::text,false);
DO $$ BEGIN
 PERFORM pg_temp.ok((SELECT count(*) FROM public.ai_grants)=0,'a retired session reads no grants');
 PERFORM pg_temp.ok((SELECT count(action_id) FROM public.ai_actions)=0,'a retired session reads no actions');
 PERFORM pg_temp.ok((SELECT count(*) FROM public.ai_balance_entries)=0,'a retired session reads no entries');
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
