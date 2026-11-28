-- =====================================================================
-- MIGRACIÓ 005: INTEGRACIÓ SUREBETMONITOR (7 CASES) + ESTAT EN TEMPS REAL
-- =====================================================================
-- Objectius:
-- 1. Ampliar surebet_opportunities amb camps estructurats (esport, competició,
--    fase, inici, període, línia, regles de liquidació, avisos, expiració i clau
--    d'oportunitat estable per evitar duplicats).
-- 2. Crear la taula lleugera surebet_monitor_state per publicar el heartbeat,
--    l'estat dels 7 scrapers i la quota de MoviOdds sense dependre de sessions manuals.
-- 3. Crear l'RPC idempotent publish_monitor_cycle(...) exclusiu per a usuaris 'agent'
--    actius: marca com a stale les oportunitats que desapareixen i fa UPSERT de les vigents.
-- 4. Actualitzar v_active_surebets (amb security_invoker=on) mantenint les 11 columnes
--    originals al davant i afegint les noves al final per 100% retrocompatibilitat.
-- =====================================================================

BEGIN;

-- 1. Camps addicionals a surebet_opportunities
ALTER TABLE surebet_opportunities
    ADD COLUMN IF NOT EXISTS agent_id UUID REFERENCES daemon_agents(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS opportunity_key VARCHAR(64),
    ADD COLUMN IF NOT EXISTS sport VARCHAR(64),
    ADD COLUMN IF NOT EXISTS competition VARCHAR(255),
    ADD COLUMN IF NOT EXISTS phase VARCHAR(20),
    ADD COLUMN IF NOT EXISTS start_time_utc TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS market_period VARCHAR(32),
    ADD COLUMN IF NOT EXISTS market_line VARCHAR(32),
    ADD COLUMN IF NOT EXISTS settlement_rules JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS warnings JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS calculated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ;

-- Fer session_id i snapshot_id opcionals per a publicacions del monitor 24/7 continu
ALTER TABLE surebet_opportunities
    ALTER COLUMN session_id DROP NOT NULL,
    ALTER COLUMN snapshot_id DROP NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_surebet_opp_agent_key
ON surebet_opportunities (agent_id, opportunity_key)
WHERE agent_id IS NOT NULL AND opportunity_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_surebet_opp_active_ttl
ON surebet_opportunities (is_stale, is_synthetic, expires_at DESC, net_roi_pct DESC);

-- 2. Taula d'estat global del monitor 24/7 (1 fila per agent)
CREATE TABLE IF NOT EXISTS surebet_monitor_state (
    agent_id UUID PRIMARY KEY REFERENCES daemon_agents(id) ON DELETE CASCADE,
    agent_name VARCHAR(100) NOT NULL,
    is_running BOOLEAN NOT NULL DEFAULT true,
    last_heartbeat TIMESTAMPTZ NOT NULL DEFAULT now(),
    bookmakers_status JSONB NOT NULL DEFAULT '{}'::jsonb,
    moviodds_quota JSONB NOT NULL DEFAULT '{}'::jsonb,
    summary JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE surebet_monitor_state ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS monitor_state_select_authenticated ON surebet_monitor_state;
CREATE POLICY monitor_state_select_authenticated ON surebet_monitor_state
    FOR SELECT TO authenticated
    USING (true);

REVOKE ALL ON surebet_monitor_state FROM anon, PUBLIC;
GRANT SELECT ON surebet_monitor_state TO authenticated;

-- 3. RPC idempotent de publicació de cicle del monitor 24/7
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
    SELECT role INTO v_user_role
    FROM app_users
    WHERE user_id = auth.uid()
      AND is_active = true;

    IF v_user_role IS NULL OR v_user_role != 'agent' THEN
        RAISE EXCEPTION 'Accés denegat: publicació reservada exclusivament a usuaris amb rol agent actiu'
            USING ERRCODE = '42501';
    END IF;

    SELECT id, agent_name INTO v_agent_id, v_agent_name
    FROM daemon_agents
    WHERE agent_user_id = auth.uid()
      AND is_active = true;

    IF v_agent_id IS NULL THEN
        RAISE EXCEPTION 'Accés denegat: agent no trobat o inactiu'
            USING ERRCODE = '42501';
    END IF;

    -- Actualitzar heartbeat de l'agent i estat del monitor
    UPDATE daemon_agents
    SET last_heartbeat = v_now
    WHERE id = v_agent_id;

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

    -- Processar oportunitats vigents sense duplicats
    IF p_opportunities IS NOT NULL AND jsonb_typeof(p_opportunities) = 'array' THEN
        FOR v_item IN SELECT * FROM jsonb_array_elements(p_opportunities)
        LOOP
            v_opp_key := NULLIF(BTRIM(v_item->>'opportunity_key'), '');
            IF v_opp_key IS NULL THEN
                CONTINUE;
            END IF;
            v_keys := array_append(v_keys, v_opp_key);

            INSERT INTO surebet_opportunities (
                agent_id,
                opportunity_key,
                opportunity_type,
                matchup,
                market_key,
                net_roi_pct,
                gross_margin_pct,
                commission_deducted_pct,
                bookmakers,
                sport,
                competition,
                phase,
                start_time_utc,
                market_period,
                market_line,
                settlement_rules,
                warnings,
                detected_at,
                calculated_at,
                expires_at,
                is_stale,
                is_synthetic
            ) VALUES (
                v_agent_id,
                v_opp_key,
                COALESCE(v_item->>'opportunity_type', 'SUREBET'),
                v_item->>'matchup',
                v_item->>'market_key',
                (v_item->>'net_roi_pct')::NUMERIC,
                (v_item->>'gross_margin_pct')::NUMERIC,
                COALESCE((v_item->>'commission_deducted_pct')::NUMERIC, 0.0),
                COALESCE(v_item->'bookmakers', '[]'::jsonb),
                v_item->>'sport',
                v_item->>'competition',
                v_item->>'phase',
                NULLIF(v_item->>'start_time_utc', '')::TIMESTAMPTZ,
                v_item->>'market_period',
                v_item->>'market_line',
                COALESCE(v_item->'settlement_rules', '[]'::jsonb),
                COALESCE(v_item->'warnings', '[]'::jsonb),
                v_now,
                COALESCE(NULLIF(v_item->>'calculated_at', '')::TIMESTAMPTZ, v_now),
                COALESCE(NULLIF(v_item->>'expires_at', '')::TIMESTAMPTZ, v_now + (v_ttl || ' seconds')::INTERVAL),
                false,
                COALESCE((v_item->>'is_synthetic')::BOOLEAN, false)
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

    -- Marcar com a caducades les oportunitats anteriors que ja no apareixen al cicle actual
    UPDATE surebet_opportunities
    SET is_stale = true
    WHERE agent_id = v_agent_id
      AND is_stale = false
      AND (array_length(v_keys, 1) IS NULL OR NOT (opportunity_key = ANY(v_keys)));

    RETURN jsonb_build_object(
        'agent_id', v_agent_id,
        'upserted', v_upserted,
        'timestamp', v_now
    );
END;
$$;

REVOKE ALL ON FUNCTION publish_monitor_cycle(JSONB, JSONB, JSONB, JSONB, INT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION publish_monitor_cycle(JSONB, JSONB, JSONB, JSONB, INT) TO authenticated;

-- 4. Vista v_active_surebets ampliada retrocompatiblement
CREATE OR REPLACE VIEW v_active_surebets
WITH (security_invoker = on) AS
SELECT
    o.id,
    o.session_id,
    o.opportunity_type,
    o.matchup,
    o.market_key,
    o.net_roi_pct,
    o.gross_margin_pct,
    o.commission_deducted_pct,
    o.bookmakers,
    o.detected_at,
    EXTRACT(EPOCH FROM (now() - o.detected_at))::INT AS age_seconds,
    o.opportunity_key,
    o.sport,
    o.competition,
    o.phase,
    o.start_time_utc,
    o.market_period,
    o.market_line,
    o.settlement_rules,
    o.warnings,
    o.calculated_at,
    o.expires_at
FROM surebet_opportunities o
WHERE o.detected_at >= (now() - INTERVAL '30 minutes')
  AND o.is_stale = false
  AND o.is_synthetic = false
  AND (o.expires_at IS NULL OR o.expires_at > now())
ORDER BY o.net_roi_pct DESC;

REVOKE ALL ON v_active_surebets FROM anon, PUBLIC;
GRANT SELECT ON v_active_surebets TO authenticated;

COMMIT;