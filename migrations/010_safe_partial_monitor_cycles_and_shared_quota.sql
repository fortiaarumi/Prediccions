BEGIN;

-- Keep a 500-credit monthly ceiling and stop shared usage at 480, preserving all counters.
DO $$
DECLARE c RECORD;
BEGIN
    FOR c IN
        SELECT conname
        FROM pg_constraint
        WHERE conrelid = 'public.moviodds_global_quota'::regclass
          AND contype = 'c'
          AND (pg_get_constraintdef(oid) ILIKE '%hard_monthly_limit%'
               OR pg_get_constraintdef(oid) ILIKE '%preventive_global_stop%')
    LOOP
        EXECUTE format('ALTER TABLE public.moviodds_global_quota DROP CONSTRAINT %I', c.conname);
    END LOOP;
END $$;

ALTER TABLE public.moviodds_global_quota
    ALTER COLUMN hard_monthly_limit SET DEFAULT 500,
    ALTER COLUMN preventive_global_stop SET DEFAULT 480;

UPDATE public.moviodds_global_quota
SET hard_monthly_limit = 500, preventive_global_stop = 480
WHERE id = 1;

ALTER TABLE public.moviodds_global_quota
    ADD CONSTRAINT moviodds_global_quota_hard_monthly_limit_check CHECK (hard_monthly_limit BETWEEN 1 AND 500),
    ADD CONSTRAINT moviodds_global_quota_preventive_global_stop_check CHECK (preventive_global_stop BETWEEN 1 AND LEAST(480, hard_monthly_limit));
CREATE OR REPLACE FUNCTION publish_monitor_cycle(
    p_bookmakers_status JSONB,
    p_moviodds_quota JSONB DEFAULT '{}'::jsonb,
    p_summary JSONB DEFAULT '{}'::jsonb,
    p_opportunities JSONB DEFAULT '[]'::jsonb,
    p_ttl_seconds INT DEFAULT 1800
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_user_role VARCHAR(20);
    v_agent_id UUID;
    v_agent_name VARCHAR(100);
    v_now TIMESTAMPTZ := clock_timestamp();
    v_ttl INT := GREATEST(60, LEAST(COALESCE(p_ttl_seconds, 1800), 3600));
    v_item JSONB;
    v_keys TEXT[] := ARRAY[]::TEXT[];
    v_opp_key TEXT;
    v_upserted INT := 0;
BEGIN
    SELECT role INTO v_user_role FROM app_users WHERE user_id = auth.uid() AND is_active = true;
    IF v_user_role IS NULL OR v_user_role != 'agent' THEN
        RAISE EXCEPTION 'Accés denegat: publicació reservada a agents actius' USING ERRCODE = '42501';
    END IF;

    SELECT id, agent_name INTO v_agent_id, v_agent_name
    FROM daemon_agents WHERE agent_user_id = auth.uid() AND is_active = true;
    IF v_agent_id IS NULL THEN
        RAISE EXCEPTION 'Accés denegat: agent no trobat o inactiu' USING ERRCODE = '42501';
    END IF;

    UPDATE daemon_agents SET last_heartbeat = v_now WHERE id = v_agent_id;

    INSERT INTO surebet_monitor_state (
        agent_id, agent_name, is_running, last_heartbeat,
        bookmakers_status, moviodds_quota, summary, updated_at
    ) VALUES (
        v_agent_id, v_agent_name, true, v_now,
        COALESCE(p_bookmakers_status, '{}'::jsonb),
        COALESCE(p_moviodds_quota, '{}'::jsonb),
        COALESCE(p_summary, '{}'::jsonb),
        v_now
    )
    ON CONFLICT (agent_id) DO UPDATE
    SET agent_name = EXCLUDED.agent_name,
        is_running = true,
        last_heartbeat = v_now,
        bookmakers_status = EXCLUDED.bookmakers_status,
        moviodds_quota = EXCLUDED.moviodds_quota,
        summary = EXCLUDED.summary,
        updated_at = v_now;

    IF p_opportunities IS NOT NULL AND jsonb_typeof(p_opportunities) = 'array' THEN
        FOR v_item IN SELECT * FROM jsonb_array_elements(p_opportunities)
        LOOP
            v_opp_key := NULLIF(BTRIM(v_item->>'opportunity_key'), '');
            IF v_opp_key IS NULL THEN CONTINUE; END IF;
            v_keys := array_append(v_keys, LEFT(v_opp_key, 64));

            INSERT INTO surebet_opportunities (
                agent_id, opportunity_key, opportunity_type, matchup, market_key,
                net_roi_pct, gross_margin_pct, commission_deducted_pct, bookmakers,
                sport, competition, phase, start_time_utc, market_period, market_line,
                settlement_rules, warnings, detected_at, calculated_at, expires_at,
                is_stale, is_synthetic, source_pipeline, is_theoretical, executable_in_spain
            ) VALUES (
                v_agent_id,
                LEFT(v_opp_key, 64),
                CASE WHEN COALESCE(v_item->>'opportunity_type', 'SUREBET') = 'NEAR_ARB' THEN 'NEAR_ARB' ELSE 'SUREBET' END,
                LEFT(COALESCE(NULLIF(BTRIM(v_item->>'matchup'), ''), 'Esdeveniment'), 200),
                LEFT(COALESCE(NULLIF(BTRIM(v_item->>'market_key'), ''), 'MARKET_OTHER'), 100),
                ROUND(COALESCE((v_item->>'net_roi_pct')::NUMERIC, 0.0), 3),
                ROUND(COALESCE((v_item->>'gross_margin_pct')::NUMERIC, 100.0), 3),
                ROUND(COALESCE((v_item->>'commission_deducted_pct')::NUMERIC, 0.0), 3),
                COALESCE(v_item->'bookmakers', '[]'::jsonb),
                LEFT(v_item->>'sport', 64),
                LEFT(v_item->>'competition', 255),
                LEFT(v_item->>'phase', 20),
                NULLIF(v_item->>'start_time_utc', '')::TIMESTAMPTZ,
                LEFT(v_item->>'market_period', 32),
                LEFT(v_item->>'market_line', 32),
                COALESCE(v_item->'settlement_rules', '[]'::jsonb),
                COALESCE(v_item->'warnings', '[]'::jsonb),
                v_now,
                COALESCE(NULLIF(v_item->>'calculated_at', '')::TIMESTAMPTZ, v_now),
                COALESCE(NULLIF(v_item->>'expires_at', '')::TIMESTAMPTZ, v_now + (v_ttl || ' seconds')::INTERVAL),
                false,
                COALESCE((v_item->>'is_synthetic')::BOOLEAN, false),
                'WINDOWS_AGENT',
                false,
                true
            )
            ON CONFLICT (agent_id, opportunity_key)
            WHERE agent_id IS NOT NULL AND opportunity_key IS NOT NULL
            DO UPDATE SET
                opportunity_type = EXCLUDED.opportunity_type,
                matchup = EXCLUDED.matchup,
                market_key = EXCLUDED.market_key,
                net_roi_pct = EXCLUDED.net_roi_pct,
                gross_margin_pct = EXCLUDED.gross_margin_pct,
                commission_deducted_pct = EXCLUDED.commission_deducted_pct,
                bookmakers = EXCLUDED.bookmakers,
                sport = EXCLUDED.sport,
                competition = EXCLUDED.competition,
                phase = EXCLUDED.phase,
                start_time_utc = EXCLUDED.start_time_utc,
                market_period = EXCLUDED.market_period,
                market_line = EXCLUDED.market_line,
                settlement_rules = EXCLUDED.settlement_rules,
                warnings = EXCLUDED.warnings,
                detected_at = v_now,
                calculated_at = EXCLUDED.calculated_at,
                expires_at = EXCLUDED.expires_at,
                is_stale = false,
                is_synthetic = EXCLUDED.is_synthetic;

            v_upserted := v_upserted + 1;
        END LOOP;
    END IF;

    UPDATE surebet_opportunities AS o
    SET is_stale = true
    WHERE o.agent_id = v_agent_id
      AND o.is_stale = false
      AND array_length(v_keys, 1) IS NOT NULL
      AND NOT (o.opportunity_key = ANY(v_keys))
      AND EXISTS (
          SELECT 1
          FROM jsonb_array_elements(CASE WHEN jsonb_typeof(o.bookmakers) = 'array' THEN o.bookmakers ELSE '[]'::jsonb END) AS leg(value)
          WHERE NULLIF(BTRIM(leg.value->>'bookmaker'), '') IS NOT NULL
      )
      AND NOT EXISTS (
          SELECT 1
          FROM jsonb_array_elements(CASE WHEN jsonb_typeof(o.bookmakers) = 'array' THEN o.bookmakers ELSE '[]'::jsonb END) AS leg(value)
          WHERE NULLIF(BTRIM(leg.value->>'bookmaker'), '') IS NOT NULL
            AND lower(COALESCE(p_bookmakers_status -> lower(BTRIM(leg.value->>'bookmaker')) ->> 'status', '')) <> 'active'
      );

    RETURN jsonb_build_object('agent_id', v_agent_id, 'upserted', v_upserted, 'timestamp', v_now);
END;
$$;
REVOKE ALL ON FUNCTION public.publish_monitor_cycle(JSONB, JSONB, JSONB, JSONB, INT) FROM anon, PUBLIC;
GRANT EXECUTE ON FUNCTION public.publish_monitor_cycle(JSONB, JSONB, JSONB, JSONB, INT) TO authenticated;

COMMIT;
