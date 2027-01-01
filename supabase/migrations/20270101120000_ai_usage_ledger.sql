-- One account's AI allowance and what it was spent on. ai_grants holds units
-- (a monthly gift, or a package), ai_balance_entries holds money in integer
-- cents, and ai_actions holds one row per writing action: held before the
-- provider is called, then charged or released once. The backend reaches all
-- of it through the functions below with the service role; a browser only
-- SELECTs its own rows. Amounts and limits are arguments, set in
-- backend/lib/ai_pricing.py. No profile text, draft or prompt is stored.
CREATE TABLE public.ai_grants (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  owner_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  kind text NOT NULL CHECK (kind IN ('gift','package')),
  -- A gift's UTC month (YYYY-MM), or the operator's reference for a package.
  period text NOT NULL CHECK (length(period) BETWEEN 1 AND 120),
  email_units integer NOT NULL CHECK (email_units >= 0),
  email_used integer NOT NULL DEFAULT 0 CHECK (email_used BETWEEN 0 AND email_units),
  resume_units integer NOT NULL CHECK (resume_units >= 0),
  resume_used integer NOT NULL DEFAULT 0 CHECK (resume_used BETWEEN 0 AND resume_units),
  expires_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  UNIQUE (owner_id,kind,period)
);
-- One payment is one reference, whoever holds it after a merge.
CREATE UNIQUE INDEX ai_grants_reference_idx ON public.ai_grants(period) WHERE kind = 'package';

CREATE TABLE public.ai_actions (
  owner_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  action_id uuid NOT NULL,
  kind text NOT NULL CHECK (kind IN ('email','resume','edit')),
  parent_action_id uuid,
  opportunity_id text CHECK (length(opportunity_id) BETWEEN 1 AND 200),
  state text NOT NULL CHECK (state IN ('held','charged','released')),
  source text NOT NULL CHECK (source IN ('gift','package','balance','included')),
  grant_id uuid REFERENCES public.ai_grants(id) ON DELETE SET NULL,
  cents integer NOT NULL DEFAULT 0 CHECK (cents >= 0),
  -- Renewed by every hold, so a settle can only reach the hold it belongs to.
  hold_id uuid NOT NULL DEFAULT gen_random_uuid(),
  -- Requests admitted under this action, and those of them served free after it was charged.
  runs integer NOT NULL DEFAULT 1,
  free_runs integer NOT NULL DEFAULT 0,
  -- What the provider stated, and how many requests it stated nothing for.
  provider_cost_usd numeric(12,6),
  unpriced_requests integer NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  expires_at timestamptz NOT NULL,
  settled_at timestamptz,
  PRIMARY KEY (owner_id,action_id),
  FOREIGN KEY (owner_id,parent_action_id) REFERENCES public.ai_actions(owner_id,action_id) ON DELETE CASCADE,
  CHECK ((kind = 'edit') = (parent_action_id IS NOT NULL)),
  CHECK ((source = 'balance') = (cents > 0))
);
CREATE INDEX ai_actions_owner_time_idx ON public.ai_actions(owner_id,created_at DESC);
CREATE INDEX ai_actions_parent_idx ON public.ai_actions(owner_id,parent_action_id) WHERE parent_action_id IS NOT NULL;

CREATE TABLE public.ai_balance_entries (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  owner_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  cents integer NOT NULL,
  -- Exactly one: the action a charge pays for, or a reference: the operator's
  -- for a top-up, 'merged:<uid>' for a balance moved between accounts.
  action_id uuid,
  reference text CHECK (length(reference) BETWEEN 1 AND 120),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  UNIQUE (owner_id,action_id),
  UNIQUE (owner_id,reference),
  FOREIGN KEY (owner_id,action_id) REFERENCES public.ai_actions(owner_id,action_id) ON DELETE CASCADE,
  CHECK ((action_id IS NOT NULL AND reference IS NULL AND cents < 0)
    OR (action_id IS NULL AND reference IS NOT NULL AND cents <> 0))
);
CREATE UNIQUE INDEX ai_balance_entries_reference_idx ON public.ai_balance_entries(reference)
  WHERE reference NOT LIKE 'merged:%';

ALTER TABLE public.ai_grants ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ai_actions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ai_balance_entries ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.ai_grants,public.ai_actions,public.ai_balance_entries FROM PUBLIC,anon,authenticated,service_role;
GRANT SELECT ON public.ai_grants,public.ai_balance_entries TO authenticated;
-- Everything but the hold token and what the provider charged us.
GRANT SELECT (owner_id,action_id,kind,parent_action_id,opportunity_id,state,source,grant_id,cents,created_at,
  expires_at,settled_at) ON public.ai_actions TO authenticated;
-- The restore drill counts rows with the service role.
GRANT SELECT ON public.ai_grants,public.ai_actions,public.ai_balance_entries TO service_role;
CREATE POLICY ai_grants_select_own ON public.ai_grants FOR SELECT TO authenticated
  USING ((SELECT auth.uid()) = owner_id AND private.target_resume_owner_active(owner_id));
CREATE POLICY ai_actions_select_own ON public.ai_actions FOR SELECT TO authenticated
  USING ((SELECT auth.uid()) = owner_id AND private.target_resume_owner_active(owner_id));
CREATE POLICY ai_balance_entries_select_own ON public.ai_balance_entries FOR SELECT TO authenticated
  USING ((SELECT auth.uid()) = owner_id AND private.target_resume_owner_active(owner_id));

-- Each call below reads the clock once, after the lock: read twice across
-- midnight on the 1st, last month's gift is expired and this month's missing.
CREATE FUNCTION private.ai_ledger_now() RETURNS timestamptz
LANGUAGE sql VOLATILE SET search_path = '' AS $$ SELECT clock_timestamp() $$;

-- Lock order as in append_outcome_note: auth row, then owner advisory. False
-- for a guest, an unknown uid and one merged into another account.
CREATE FUNCTION private.ai_ledger_lock(p_owner uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
  PERFORM 1 FROM auth.users WHERE id=p_owner AND is_anonymous IS FALSE FOR KEY SHARE;
  IF NOT FOUND THEN RETURN false; END IF;
  PERFORM pg_advisory_xact_lock(hashtext('ofe-profile:' || p_owner::text));
  RETURN NOT EXISTS(SELECT 1 FROM public.merged_devices WHERE source_device_id=p_owner::text);
END;
$$;

-- Gives held units back: the one hold named, or every expired hold. The caller
-- has the owner lock. A hold on the balance has no entry yet, so it only stops
-- counting against what is available.
CREATE FUNCTION private.ai_ledger_release(p_owner uuid,p_now timestamptz,p_action uuid DEFAULT NULL,p_hold uuid DEFAULT NULL)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE released integer;
BEGIN
  WITH gone AS (
    UPDATE public.ai_actions SET state='released',settled_at=p_now
    WHERE owner_id=p_owner AND state='held'
      AND CASE WHEN p_action IS NULL THEN expires_at<=p_now ELSE action_id=p_action AND hold_id=p_hold END
    RETURNING grant_id,kind
  ), units AS (
    SELECT grant_id,count(*) FILTER (WHERE kind='email') AS emails,count(*) FILTER (WHERE kind='resume') AS resumes
    FROM gone WHERE grant_id IS NOT NULL GROUP BY grant_id
  ), returned AS (
    UPDATE public.ai_grants g SET email_used=g.email_used-units.emails,resume_used=g.resume_used-units.resumes
    FROM units WHERE g.id=units.grant_id
  )
  SELECT count(*) INTO released FROM gone;
  RETURN released > 0;
END;
$$;

-- What a hold and a summary both start with: the lock, the sweep and this
-- month's gift. Last month's unused gift has expired, so nothing adds up.
-- Returns the moment the caller must use too, or NULL for a refused account.
CREATE FUNCTION private.ai_ledger_open(p_owner uuid,p_gift_emails integer,p_gift_resumes integer)
RETURNS timestamptz LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE moment timestamptz; utc_month timestamp;
BEGIN
  IF NOT private.ai_ledger_lock(p_owner) THEN RETURN NULL; END IF;
  moment := private.ai_ledger_now();
  PERFORM private.ai_ledger_release(p_owner,moment);
  utc_month := date_trunc('month',moment AT TIME ZONE 'UTC');
  INSERT INTO public.ai_grants(owner_id,kind,period,email_units,resume_units,expires_at,created_at)
    VALUES(p_owner,'gift',to_char(utc_month,'YYYY-MM'),p_gift_emails,p_gift_resumes,
      (utc_month + interval '1 month') AT TIME ZONE 'UTC',moment)
    ON CONFLICT (owner_id,kind,period) DO NOTHING;
  RETURN moment;
END;
$$;

CREATE FUNCTION private.ai_ledger_balance(p_owner uuid) RETURNS bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
  SELECT coalesce((SELECT sum(cents) FROM public.ai_balance_entries WHERE owner_id=p_owner),0)
    - coalesce((SELECT sum(cents) FROM public.ai_actions WHERE owner_id=p_owner AND state='held'),0);
$$;

-- result: held | free (already charged, this request costs nothing) |
-- in_progress | finished (its requests are used up, or its charge is too old:
-- a new id works) | conflict (the id names another action) | no_parent |
-- exhausted | steps_limit (too many résumés today without a charge) |
-- identity_refused
CREATE FUNCTION private.ai_ledger_hold(
  p_owner uuid,p_action uuid,p_kind text,p_opportunity_id text,p_parent uuid,p_parent_kind text,p_included integer,
  p_price_cents integer,p_gift_emails integer,p_gift_resumes integer,p_hold_seconds integer,
  p_free_runs integer,p_free_hours integer,p_max_runs integer,p_max_uncharged integer
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
  act public.ai_actions%ROWTYPE; moment timestamptz; pool_id uuid; paid_from text; price integer := 0;
BEGIN
  IF p_action IS NULL OR p_kind IS NULL OR p_kind NOT IN ('email','resume','edit')
    OR coalesce(p_price_cents,0) <= 0 OR coalesce(p_hold_seconds,0) <= 0
    OR coalesce(p_free_runs,p_max_runs) IS NULL THEN
    RAISE EXCEPTION 'invalid_ai_hold' USING ERRCODE = '22023';
  END IF;
  moment := private.ai_ledger_open(p_owner,p_gift_emails,p_gift_resumes);
  IF moment IS NULL THEN RETURN jsonb_build_object('result','identity_refused'); END IF;
  IF p_kind='edit' AND NOT EXISTS(SELECT 1 FROM public.ai_actions WHERE owner_id=p_owner AND action_id=p_parent
      AND kind=p_parent_kind AND state='charged' AND opportunity_id=p_opportunity_id) THEN
    RETURN jsonb_build_object('result','no_parent');
  END IF;

  SELECT * INTO act FROM public.ai_actions WHERE owner_id=p_owner AND action_id=p_action;
  IF FOUND THEN
    -- A résumé's first steps name no opportunity; the first step that does binds the action to it.
    IF act.kind<>p_kind OR act.parent_action_id IS DISTINCT FROM p_parent OR act.opportunity_id<>p_opportunity_id THEN
      RETURN jsonb_build_object('result','conflict');
    END IF;
    IF act.state='held' THEN RETURN jsonb_build_object('result','in_progress'); END IF;
    IF act.state='charged' THEN
      IF act.free_runs>=p_free_runs OR act.runs>=p_max_runs
        OR act.settled_at + make_interval(hours => p_free_hours) <= moment THEN
        RETURN jsonb_build_object('result','finished');
      END IF;
      UPDATE public.ai_actions SET runs=runs+1,free_runs=free_runs+1 WHERE owner_id=p_owner AND action_id=p_action;
      RETURN jsonb_build_object('result','free','source',act.source,'cents',0);
    END IF;
    IF act.runs>=p_max_runs THEN RETURN jsonb_build_object('result','finished'); END IF;
  ELSIF p_max_uncharged <= (SELECT count(*) FROM public.ai_actions WHERE owner_id=p_owner AND kind=p_kind
      AND state<>'charged' AND created_at >= date_trunc('day',moment AT TIME ZONE 'UTC') AT TIME ZONE 'UTC') THEN
    RETURN jsonb_build_object('result','steps_limit');
  END IF;

  IF p_kind='edit' THEN
    IF (SELECT count(*) FROM public.ai_actions WHERE owner_id=p_owner AND parent_action_id=p_parent
        AND source='included' AND state IN ('held','charged')) < p_included THEN
      paid_from := 'included';
    END IF;
  ELSE
    UPDATE public.ai_grants SET email_used=email_used+(p_kind='email')::integer,
        resume_used=resume_used+(p_kind='resume')::integer
      WHERE id=(SELECT id FROM public.ai_grants WHERE owner_id=p_owner
        AND (expires_at IS NULL OR expires_at>moment)
        AND CASE p_kind WHEN 'email' THEN email_used<email_units ELSE resume_used<resume_units END
        ORDER BY kind='gift' DESC,expires_at NULLS LAST,created_at,id LIMIT 1)
      RETURNING id,kind INTO pool_id,paid_from;
  END IF;
  IF paid_from IS NULL THEN
    IF private.ai_ledger_balance(p_owner) < p_price_cents THEN
      RETURN jsonb_build_object('result','exhausted');
    END IF;
    paid_from := 'balance'; price := p_price_cents;
  END IF;

  INSERT INTO public.ai_actions AS a(owner_id,action_id,kind,parent_action_id,opportunity_id,state,source,grant_id,cents,
      created_at,expires_at)
    VALUES(p_owner,p_action,p_kind,p_parent,p_opportunity_id,'held',paid_from,pool_id,price,
      moment,moment + make_interval(secs => p_hold_seconds))
    ON CONFLICT (owner_id,action_id) DO UPDATE SET state='held',source=EXCLUDED.source,grant_id=EXCLUDED.grant_id,
      cents=EXCLUDED.cents,expires_at=EXCLUDED.expires_at,hold_id=EXCLUDED.hold_id,settled_at=NULL,runs=a.runs+1,
      opportunity_id=coalesce(a.opportunity_id,EXCLUDED.opportunity_id)
    RETURNING * INTO act;
  RETURN jsonb_build_object('result','held','hold_id',act.hold_id,'source',act.source,'cents',act.cents);
END;
$$;

-- Ends one hold once: 'charged' or 'released' applies only while that hold
-- stands. A NULL outcome records provider cost alone, which a model call that
-- outlived its request also does, whatever became of the action.
CREATE FUNCTION private.ai_ledger_settle(
  p_owner uuid,p_action uuid,p_hold uuid,p_outcome text,p_cost_usd numeric,p_unpriced integer
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE act public.ai_actions%ROWTYPE; moment timestamptz; applied boolean := false;
BEGIN
  IF p_outcome IS NOT NULL AND p_outcome NOT IN ('charged','released') OR p_cost_usd < 0 OR p_cost_usd >= 1000000 OR p_unpriced < 0 THEN
    RAISE EXCEPTION 'invalid_ai_settlement' USING ERRCODE = '22023';
  END IF;
  IF NOT private.ai_ledger_lock(p_owner) THEN RETURN jsonb_build_object('applied',false,'state',NULL); END IF;
  moment := private.ai_ledger_now();
  UPDATE public.ai_actions SET unpriced_requests=unpriced_requests+coalesce(p_unpriced,0),
      provider_cost_usd=CASE WHEN p_cost_usd IS NULL THEN provider_cost_usd ELSE coalesce(provider_cost_usd,0)+p_cost_usd END
    WHERE owner_id=p_owner AND action_id=p_action;
  IF p_outcome='charged' THEN
    UPDATE public.ai_actions SET state='charged',settled_at=moment
      WHERE owner_id=p_owner AND action_id=p_action AND state='held' AND hold_id=p_hold
      RETURNING * INTO act;
    applied := FOUND;
    IF applied AND act.source='balance' THEN
      INSERT INTO public.ai_balance_entries(owner_id,cents,action_id) VALUES(p_owner,-act.cents,p_action);
    END IF;
  ELSIF p_outcome='released' THEN
    -- A missing hold id must not read as "every expired hold" or match anything.
    applied := p_action IS NOT NULL AND private.ai_ledger_release(p_owner,moment,p_action,p_hold);
  END IF;
  RETURN jsonb_build_object('applied',applied,
    'state',(SELECT state FROM public.ai_actions WHERE owner_id=p_owner AND action_id=p_action));
END;
$$;

-- free_requests_left and free_until say what a hold of that id would still answer 'free'.
CREATE FUNCTION private.ai_ledger_summary(
  p_owner uuid,p_gift_emails integer,p_gift_resumes integer,p_actions integer,
  p_free_email_runs integer,p_free_edit_runs integer,p_free_hours integer,p_max_runs integer
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE moment timestamptz;
BEGIN
  moment := private.ai_ledger_open(p_owner,p_gift_emails,p_gift_resumes);
  IF moment IS NULL THEN RETURN jsonb_build_object('result','identity_refused'); END IF;
  RETURN jsonb_build_object('result','ok','balance_cents',private.ai_ledger_balance(p_owner)) || (
    SELECT jsonb_build_object(
      'gift',jsonb_build_object(
        'emails',coalesce(sum(email_units-email_used) FILTER (WHERE kind='gift'),0),
        'resumes',coalesce(sum(resume_units-resume_used) FILTER (WHERE kind='gift'),0),
        'resets_at',max(expires_at) FILTER (WHERE kind='gift')),
      'package',jsonb_build_object(
        'emails',coalesce(sum(email_units-email_used) FILTER (WHERE kind='package'),0),
        'resumes',coalesce(sum(resume_units-resume_used) FILTER (WHERE kind='package'),0),
        'next_expires_at',min(expires_at) FILTER (WHERE kind='package' AND (email_used<email_units OR resume_used<resume_units))))
    FROM public.ai_grants WHERE owner_id=p_owner AND (expires_at IS NULL OR expires_at>moment)
  ) || jsonb_build_object('actions',(
    SELECT coalesce(jsonb_agg(to_jsonb(recent) ORDER BY recent.created_at DESC,recent.action_id),'[]'::jsonb) FROM (
      SELECT a.action_id,a.kind,a.parent_action_id,a.opportunity_id,a.state,a.source,a.cents,a.created_at,a.settled_at,
        (SELECT count(*) FROM public.ai_actions e WHERE e.owner_id=p_owner AND e.parent_action_id=a.action_id
          AND e.source='included' AND e.state IN ('held','charged')) AS included_edits_used,
        CASE WHEN a.state<>'charged' OR a.kind='resume' AND a.settled_at + make_interval(hours => p_free_hours) <= moment THEN 0
          ELSE greatest(0,CASE a.kind WHEN 'email' THEN p_free_email_runs-a.free_runs WHEN 'edit' THEN p_free_edit_runs-a.free_runs
            ELSE p_max_runs-a.runs END) END AS free_requests_left,
        CASE WHEN a.state='charged' AND a.kind='resume' THEN a.settled_at + make_interval(hours => p_free_hours) END AS free_until
      FROM public.ai_actions a WHERE a.owner_id=p_owner ORDER BY a.created_at DESC,a.action_id LIMIT p_actions
    ) recent));
END;
$$;

-- The operator's only way to add units or money. The reference makes a repeat
-- harmless: the same one with the same amounts adds nothing, with others it is refused.
-- It is looked up in every account, because a merge leaves the top-up's entry with
-- the retired one; the same reference in another live account is refused too.
CREATE FUNCTION private.ai_ledger_credit(
  p_owner uuid,p_reference text,p_emails integer,p_resumes integer,p_expires_at timestamptz,p_cents integer
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE had_units public.ai_grants%ROWTYPE; had_cents integer;
BEGIN
  IF p_reference IS NULL OR p_reference !~ '\S' OR p_reference LIKE 'merged:%' OR p_emails IS NULL OR p_resumes IS NULL OR p_cents IS NULL
    OR least(p_emails,p_resumes,p_cents) < 0 OR p_emails+p_resumes+p_cents = 0 THEN
    RAISE EXCEPTION 'invalid_ai_credit' USING ERRCODE = '22023';
  END IF;
  IF NOT private.ai_ledger_lock(p_owner) THEN RAISE EXCEPTION 'identity_refused' USING ERRCODE = '42501'; END IF;
  SELECT * INTO had_units FROM public.ai_grants WHERE kind='package' AND period=p_reference;
  SELECT cents INTO had_cents FROM public.ai_balance_entries WHERE reference=p_reference;
  IF EXISTS(SELECT 1 FROM (SELECT owner_id FROM public.ai_grants WHERE kind='package' AND period=p_reference
      UNION ALL SELECT owner_id FROM public.ai_balance_entries WHERE reference=p_reference) had
    WHERE had.owner_id<>p_owner AND NOT EXISTS(SELECT 1 FROM public.merged_devices WHERE source_device_id=had.owner_id::text)) THEN
    RAISE EXCEPTION 'ai_credit_conflict' USING ERRCODE = '23505';
  END IF;
  IF had_units.id IS NOT NULL OR had_cents IS NOT NULL THEN
    IF coalesce(had_units.email_units,0)<>p_emails OR coalesce(had_units.resume_units,0)<>p_resumes
      OR coalesce(had_cents,0)<>p_cents OR (had_units.id IS NOT NULL AND had_units.expires_at IS DISTINCT FROM p_expires_at) THEN
      RAISE EXCEPTION 'ai_credit_conflict' USING ERRCODE = '23505';
    END IF;
    RETURN jsonb_build_object('replayed',true);
  END IF;
  IF p_emails+p_resumes > 0 THEN
    INSERT INTO public.ai_grants(owner_id,kind,period,email_units,resume_units,expires_at)
      VALUES(p_owner,'package',p_reference,p_emails,p_resumes,p_expires_at);
  END IF;
  IF p_cents > 0 THEN
    INSERT INTO public.ai_balance_entries(owner_id,cents,reference) VALUES(p_owner,p_cents,p_reference);
  END IF;
  RETURN jsonb_build_object('replayed',false);
END;
$$;

-- Flow B moves what was paid for: unexpired packages and the balance. The
-- monthly gift stays behind, or a merge would add a second one. A hold of the
-- source is given back first; its settle then finds a retired account and does nothing.
CREATE FUNCTION private.merge_ai_ledger()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE from_id uuid; to_id uuid; moment timestamptz; moved integer;
BEGIN
  IF NOT EXISTS(SELECT 1 FROM public.ai_grants WHERE owner_id::text=NEW.source_device_id AND kind='package')
    AND NOT EXISTS(SELECT 1 FROM public.ai_balance_entries WHERE owner_id::text=NEW.source_device_id) THEN RETURN NEW; END IF;
  IF NEW.source_device_id=NEW.target_device_id OR auth.uid()::text IS DISTINCT FROM NEW.target_device_id
    OR NOT EXISTS(SELECT 1 FROM auth.users WHERE id::text=NEW.target_device_id) THEN
    RAISE EXCEPTION 'identity_changed' USING ERRCODE = '42501';
  END IF;
  from_id := NEW.source_device_id::uuid; to_id := NEW.target_device_id::uuid;
  PERFORM pg_advisory_xact_lock(hashtext('ofe-profile:' || least(NEW.source_device_id,NEW.target_device_id)));
  PERFORM pg_advisory_xact_lock(hashtext('ofe-profile:' || greatest(NEW.source_device_id,NEW.target_device_id)));
  moment := private.ai_ledger_now();
  UPDATE public.ai_actions SET expires_at=moment WHERE owner_id=from_id AND state='held';
  PERFORM private.ai_ledger_release(from_id,moment);
  UPDATE public.ai_grants SET owner_id=to_id
    WHERE owner_id=from_id AND kind='package' AND (expires_at IS NULL OR expires_at>moment);
  moved := private.ai_ledger_balance(from_id);
  IF moved > 0 THEN
    INSERT INTO public.ai_balance_entries(owner_id,cents,reference)
      VALUES(from_id,-moved,'merged:' || to_id),(to_id,moved,'merged:' || from_id);
  END IF;
  RETURN NEW;
END;
$$;
CREATE TRIGGER merged_devices_ai_ledger AFTER INSERT ON public.merged_devices
  FOR EACH ROW EXECUTE FUNCTION private.merge_ai_ledger();

CREATE FUNCTION public.ai_ledger_hold(
  p_owner uuid,p_action uuid,p_kind text,p_opportunity_id text,p_price_cents integer,p_gift_emails integer,
  p_gift_resumes integer,p_hold_seconds integer,p_free_runs integer,p_free_hours integer,p_max_runs integer,
  p_max_uncharged integer
) RETURNS jsonb LANGUAGE sql SECURITY INVOKER SET search_path = '' AS $$
  SELECT private.ai_ledger_hold(p_owner,p_action,p_kind,p_opportunity_id,NULL,NULL,0,p_price_cents,p_gift_emails,
    p_gift_resumes,p_hold_seconds,p_free_runs,p_free_hours,p_max_runs,p_max_uncharged);
$$;
CREATE FUNCTION public.ai_ledger_hold_edit(
  p_owner uuid,p_action uuid,p_parent uuid,p_parent_kind text,p_opportunity_id text,p_included integer,
  p_price_cents integer,p_gift_emails integer,p_gift_resumes integer,p_hold_seconds integer,p_free_runs integer
) RETURNS jsonb LANGUAGE sql SECURITY INVOKER SET search_path = '' AS $$
  SELECT private.ai_ledger_hold(p_owner,p_action,'edit',p_opportunity_id,p_parent,p_parent_kind,p_included,p_price_cents,
    p_gift_emails,p_gift_resumes,p_hold_seconds,p_free_runs,NULL,NULL,NULL);
$$;
CREATE FUNCTION public.ai_ledger_settle(
  p_owner uuid,p_action uuid,p_hold uuid,p_outcome text,p_cost_usd numeric,p_unpriced integer
) RETURNS jsonb LANGUAGE sql SECURITY INVOKER SET search_path = '' AS $$
  SELECT private.ai_ledger_settle(p_owner,p_action,p_hold,p_outcome,p_cost_usd,p_unpriced);
$$;
CREATE FUNCTION public.ai_ledger_summary(
  p_owner uuid,p_gift_emails integer,p_gift_resumes integer,p_actions integer,
  p_free_email_runs integer,p_free_edit_runs integer,p_free_hours integer,p_max_runs integer
) RETURNS jsonb LANGUAGE sql SECURITY INVOKER SET search_path = '' AS $$
  SELECT private.ai_ledger_summary(p_owner,p_gift_emails,p_gift_resumes,p_actions,p_free_email_runs,p_free_edit_runs,
    p_free_hours,p_max_runs);
$$;
CREATE FUNCTION public.ai_ledger_credit(
  p_owner uuid,p_reference text,p_emails integer,p_resumes integer,p_expires_at timestamptz,p_cents integer
) RETURNS jsonb LANGUAGE sql SECURITY INVOKER SET search_path = '' AS $$
  SELECT private.ai_ledger_credit(p_owner,p_reference,p_emails,p_resumes,p_expires_at,p_cents);
$$;

-- Supabase grants EXECUTE on new functions to its API roles by default.
REVOKE ALL ON FUNCTION private.ai_ledger_now(),private.merge_ai_ledger(),
  private.ai_ledger_lock(uuid),private.ai_ledger_release(uuid,timestamptz,uuid,uuid),
  private.ai_ledger_open(uuid,integer,integer),private.ai_ledger_balance(uuid),
  private.ai_ledger_hold(uuid,uuid,text,text,uuid,text,integer,integer,integer,integer,integer,integer,integer,integer,integer),
  private.ai_ledger_settle(uuid,uuid,uuid,text,numeric,integer),
  private.ai_ledger_summary(uuid,integer,integer,integer,integer,integer,integer,integer),
  private.ai_ledger_credit(uuid,text,integer,integer,timestamptz,integer),
  public.ai_ledger_hold(uuid,uuid,text,text,integer,integer,integer,integer,integer,integer,integer,integer),
  public.ai_ledger_hold_edit(uuid,uuid,uuid,text,text,integer,integer,integer,integer,integer,integer),
  public.ai_ledger_settle(uuid,uuid,uuid,text,numeric,integer),
  public.ai_ledger_summary(uuid,integer,integer,integer,integer,integer,integer,integer),
  public.ai_ledger_credit(uuid,text,integer,integer,timestamptz,integer)
  FROM PUBLIC,anon,authenticated,service_role;
GRANT EXECUTE ON FUNCTION
  private.ai_ledger_hold(uuid,uuid,text,text,uuid,text,integer,integer,integer,integer,integer,integer,integer,integer,integer),
  private.ai_ledger_settle(uuid,uuid,uuid,text,numeric,integer),
  private.ai_ledger_summary(uuid,integer,integer,integer,integer,integer,integer,integer),
  private.ai_ledger_credit(uuid,text,integer,integer,timestamptz,integer),
  public.ai_ledger_hold(uuid,uuid,text,text,integer,integer,integer,integer,integer,integer,integer,integer),
  public.ai_ledger_hold_edit(uuid,uuid,uuid,text,text,integer,integer,integer,integer,integer,integer),
  public.ai_ledger_settle(uuid,uuid,uuid,text,numeric,integer),
  public.ai_ledger_summary(uuid,integer,integer,integer,integer,integer,integer,integer),
  public.ai_ledger_credit(uuid,text,integer,integer,timestamptz,integer)
  TO service_role;
COMMENT ON TABLE public.ai_actions IS 'One row per AI writing action of a signed-in account: held, then charged or released once. Auth-account deletion removes it.';
