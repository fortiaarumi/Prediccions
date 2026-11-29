BEGIN;
ALTER TABLE public.moviodds_global_quota ADD COLUMN last_reserved_at timestamptz;
ALTER FUNCTION public.reserve_moviodds_credit(integer) RENAME TO reserve_moviodds_budget;
REVOKE ALL ON FUNCTION public.reserve_moviodds_budget(integer) FROM authenticated, anon, PUBLIC;
CREATE FUNCTION public.reserve_moviodds_credit(p_estimated_cost integer DEFAULT 1)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE last_slot timestamptz; result jsonb; estimate integer;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM app_users WHERE user_id=auth.uid() AND role='agent' AND is_active)
  THEN RAISE insufficient_privilege; END IF;
  SELECT last_reserved_at, greatest(1, p_estimated_cost, last_request_cost)
    INTO STRICT last_slot, estimate FROM moviodds_global_quota WHERE id=1 FOR UPDATE;
  IF last_slot + interval '10 minutes' > clock_timestamp() THEN
    RETURN jsonb_build_object('allowed',false,'reason','interval global de 10 minuts');
  END IF;
  result := reserve_moviodds_budget(estimate);
  IF (result->>'allowed')::boolean THEN
    UPDATE moviodds_global_quota SET last_reserved_at=clock_timestamp() WHERE id=1;
  END IF;
  RETURN result || jsonb_build_object('interval_seconds',600);
END $$;
REVOKE ALL ON FUNCTION public.reserve_moviodds_credit(integer) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.reserve_moviodds_credit(integer) TO authenticated;
COMMIT;
