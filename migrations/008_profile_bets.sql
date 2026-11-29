BEGIN;
CREATE TABLE public.profile_bets (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL DEFAULT auth.uid() REFERENCES auth.users(id) ON DELETE CASCADE,
  kind text NOT NULL CHECK (kind IN ('single','combo','surebet')),
  source_key text NOT NULL CHECK (length(source_key) BETWEEN 1 AND 250),
  snapshot jsonb NOT NULL CHECK (jsonb_typeof(snapshot) = 'object'),
  tickets jsonb NOT NULL CHECK (jsonb_typeof(tickets) = 'array'),
  placed_at timestamptz NOT NULL DEFAULT now(),
  revision integer NOT NULL DEFAULT 1,
  UNIQUE (user_id, kind, source_key)
);
CREATE FUNCTION public.validate_profile_tickets() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE t jsonb;
BEGIN
  IF jsonb_array_length(NEW.tickets) NOT BETWEEN 1 AND 32 OR
     (NEW.kind <> 'surebet' AND jsonb_array_length(NEW.tickets) <> 1) OR
     (NEW.kind = 'surebet' AND jsonb_array_length(NEW.tickets) < 2)
  THEN RAISE EXCEPTION 'Nombre de tiquets invàlid'; END IF;
  FOR t IN SELECT value FROM jsonb_array_elements(NEW.tickets) LOOP
    IF NOT (t ?& ARRAY['book','stake','odd','status','selection']) OR
       jsonb_typeof(t->'stake') IS DISTINCT FROM 'number' OR
       jsonb_typeof(t->'odd') IS DISTINCT FROM 'number' OR
       (t->>'stake')::numeric <= 0 OR round((t->>'stake')::numeric,2) <> (t->>'stake')::numeric OR
       (t->>'odd')::numeric <= 1 OR coalesce(trim(t->>'book'),'') = '' OR
       coalesce(t->>'status','') NOT IN ('pending','won','lost','void','manual') OR
       (t->>'status' = 'manual' AND (jsonb_typeof(t->'returned') IS DISTINCT FROM 'number' OR (t->>'returned')::numeric < 0))
    THEN RAISE EXCEPTION 'Import, quota o liquidació invàlids'; END IF;
  END LOOP;
  IF TG_OP = 'UPDATE' THEN NEW.revision := OLD.revision + 1; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER validate_tickets BEFORE INSERT OR UPDATE ON public.profile_bets
FOR EACH ROW EXECUTE FUNCTION public.validate_profile_tickets();
ALTER TABLE public.profile_bets ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_bets ON public.profile_bets FOR ALL TO authenticated
 USING (user_id = (SELECT auth.uid())) WITH CHECK (user_id = (SELECT auth.uid()));
REVOKE ALL ON public.profile_bets FROM PUBLIC, anon, authenticated;
GRANT SELECT, DELETE ON public.profile_bets TO authenticated;
GRANT INSERT(kind,source_key,snapshot,tickets), UPDATE(tickets) ON public.profile_bets TO authenticated;
COMMIT;
