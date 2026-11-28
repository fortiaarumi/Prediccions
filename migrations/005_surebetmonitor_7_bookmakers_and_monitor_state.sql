-- =====================================================================
-- MIGRACIÓ 005: INTEGRACIÓ SUREBETMONITOR (7 CASES) + MULTIDISPOSITIU + QUOTA GLOBAL MOVIODDS
-- =====================================================================
-- Compatible i idempotent sobre l'esquema existent (001-004).
-- Sense costos addicionals ni eliminació destructiva de dades.
-- =====================================================================

BEGIN;

-- ---------------------------------------------------------------------
-- 1. SUPORT MULTIDISPOSITIU A daemon_agents I surebet_sessions
-- ---------------------------------------------------------------------
ALTER TABLE daemon_agents
    ADD COLUMN IF NOT EXISTS device_id VARCHAR(100),
    ADD COLUMN IF NOT EXISTS display_name VARCHAR(120),
    ADD COLUMN IF NOT EXISTS monitor_version VARCHAR(32),
    ADD COLUMN IF NOT EXISTS device_status VARCHAR(20) NOT NULL DEFAULT 'OFFLINE',
    ADD COLUMN IF NOT EXISTS remote_control_enabled BOOLEAN NOT NULL DEFAULT true,
    ADD COLUMN IF NOT EXISTS allow_continuous BOOLEAN NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS active_session_id UUID;

CREATE UNIQUE INDEX IF NOT EXISTS uq_daemon_agents_device_id
ON daemon_agents (device_id)
WHERE device_id IS NOT NULL;

UPDATE daemon_agents
SET display_name = COALESCE(display_name, agent_name)
WHERE display_name IS NULL;

-- Permetre lectura d'agents a usuaris autenticats (selector de dispositius web)
ALTER TABLE daemon_agents ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS daemon_agents_select_authenticated ON daemon_agents;
CREATE POLICY daemon_agents_select_authenticated ON daemon_agents
    FOR SELECT TO authenticated
    USING (
        EXISTS (
            SELECT 1 FROM app_users
            WHERE user_id = auth.uid()
              AND is_active = true
              AND role IN ('admin', 'operator', 'viewer', 'agent')
        )
    );
REVOKE ALL ON daemon_agents FROM anon, PUBLIC;
GRANT SELECT ON daemon_agents TO authenticated;

-- Ampliar durades a surebet_sessions (0 = mode continu, o 60..86400s fins a 24h) + dispositiu objectiu
ALTER TABLE surebet_sessions
    ADD COLUMN IF NOT EXISTS target_agent_id UUID REFERENCES daemon_agents(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS is_continuous BOOLEAN NOT NULL DEFAULT false;

ALTER TABLE surebet_sessions DROP CONSTRAINT IF EXISTS surebet_sessions_duration_seconds_check;
ALTER TABLE surebet_sessions
    ADD CONSTRAINT surebet_sessions_duration_seconds_check
    CHECK (duration_seconds = 0 OR duration_seconds BETWEEN 60 AND 86400);

-- Substituir el bloqueig global únic per bloqueig per dispositiu objectiu (o cua automàtica)
DROP INDEX IF EXISTS uq_surebet_single_active_session;
DROP INDEX IF EXISTS uq_agent_single_active_session;
DROP INDEX IF EXISTS uq_surebet_active_per_target;
CREATE UNIQUE INDEX IF NOT EXISTS uq_surebet_active_per_target
ON surebet_sessions (target_agent_id)
WHERE target_agent_id IS NOT NULL AND status IN ('PENDING', 'RUNNING', 'CANCEL_REQUESTED');

CREATE UNIQUE INDEX IF NOT EXISTS uq_surebet_pending_auto
ON surebet_sessions ((1))
WHERE target_agent_id IS NULL AND status = 'PENDING';

CREATE UNIQUE INDEX IF NOT EXISTS uq_surebet_running_per_claimed_agent
ON surebet_sessions (claimed_by_agent_id)
WHERE claimed_by_agent_id IS NOT NULL AND status IN ('RUNNING', 'CANCEL_REQUESTED');

-- ---------------------------------------------------------------------
-- 2. QUOTA GLOBAL CENTRALITZADA MOVIODDS (500 CRÈDITS COMPARTITS)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS moviodds_global_quota (
    id INT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    month VARCHAR(7) NOT NULL,
    hard_monthly_limit INT NOT NULL DEFAULT 500 CHECK (hard_monthly_limit <= 500),
    preventive_global_stop INT NOT NULL DEFAULT 480 CHECK (preventive_global_stop <= 500),
    internal_used INT NOT NULL DEFAULT 0 CHECK (internal_used >= 0),
    external_used INT NOT NULL DEFAULT 0 CHECK (external_used >= 0),
    api_reported_used INT,
    shared_quota_verified BOOLEAN NOT NULL DEFAULT false,
    exhausted_by_server BOOLEAN NOT NULL DEFAULT false,
    queries_enabled BOOLEAN NOT NULL DEFAULT true,
    last_request_cost INT,
    last_agent_id UUID REFERENCES daemon_agents(id) ON DELETE SET NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO moviodds_global_quota (
    id, month, hard_monthly_limit, preventive_global_stop, internal_used, external_used, shared_quota_verified, queries_enabled
) VALUES (
    1, to_char(clock_timestamp() AT TIME ZONE 'UTC', 'YYYY-MM'), 500, 480, 1, 0, false, true
)
ON CONFLICT (id) DO NOTHING;

ALTER TABLE moviodds_global_quota ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS moviodds_quota_select_authenticated ON moviodds_global_quota;
CREATE POLICY moviodds_quota_select_authenticated ON moviodds_global_quota
    FOR SELECT TO authenticated
    USING (
        EXISTS (
            SELECT 1 FROM app_users
            WHERE user_id = auth.uid()
              AND is_active = true
              AND role IN ('admin', 'operator', 'viewer', 'agent')
        )
    );

REVOKE ALL ON moviodds_global_quota FROM anon, PUBLIC;
GRANT SELECT ON moviodds_global_quota TO authenticated;

-- Reserva atòmica de crèdits abans de consultar MoviOdds (evita races multi-PC)
CREATE OR REPLACE FUNCTION reserve_moviodds_credit(p_estimated_cost INT DEFAULT 1)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_user_role VARCHAR(20);
    v_agent_id UUID;
    v_now TIMESTAMPTZ := clock_timestamp() AT TIME ZONE 'UTC';
    v_month VARCHAR(7) := to_char(v_now, 'YYYY-MM');
    v_row moviodds_global_quota%ROWTYPE;
    v_est_used INT;
    v_cost INT := GREATEST(1, COALESCE(p_estimated_cost, 1));
BEGIN
    SELECT role INTO v_user_role FROM app_users WHERE user_id = auth.uid() AND is_active = true;
    IF v_user_role IS NULL OR v_user_role != 'agent' THEN
        RAISE EXCEPTION 'Accés denegat: reserva de crèdits reservada a agents actius' USING ERRCODE = '42501';
    END IF;

    SELECT id INTO v_agent_id FROM daemon_agents WHERE agent_user_id = auth.uid() AND is_active = true;
    IF v_agent_id IS NULL THEN
        RAISE EXCEPTION 'Accés denegat: agent no trobat o inactiu' USING ERRCODE = '42501';
    END IF;

    SELECT * INTO v_row FROM moviodds_global_quota WHERE id = 1 FOR UPDATE;

    -- Reinici mensual automàtic si canvia el mes UTC
    IF v_row.month <> v_month THEN
        UPDATE moviodds_global_quota
        SET month = v_month,
            internal_used = 0,
            external_used = 0,
            api_reported_used = NULL,
            exhausted_by_server = false,
            queries_enabled = true,
            updated_at = clock_timestamp()
        WHERE id = 1
        RETURNING * INTO v_row;
    END IF;

    IF NOT v_row.queries_enabled THEN
        RETURN jsonb_build_object('allowed', false, 'reason', 'consultes MoviOdds desactivades manualment o preventivament', 'estimated_global_used', v_row.internal_used + v_row.external_used, 'preventive_global_stop', v_row.preventive_global_stop);
    END IF;

    IF v_row.exhausted_by_server THEN
        RETURN jsonb_build_object('allowed', false, 'reason', 'quota marcada com esgotada pel servidor MoviOdds', 'estimated_global_used', v_row.internal_used + v_row.external_used, 'preventive_global_stop', v_row.preventive_global_stop);
    END IF;

    v_est_used := GREATEST(v_row.internal_used + v_row.external_used, COALESCE(v_row.api_reported_used, 0));
    IF (v_est_used + v_cost) > v_row.preventive_global_stop THEN
        RETURN jsonb_build_object(
            'allowed', false,
            'reason', format('aturada preventiva global assolida (%s/%s)', v_est_used, v_row.preventive_global_stop),
            'estimated_global_used', v_est_used,
            'preventive_global_stop', v_row.preventive_global_stop
        );
    END IF;

    UPDATE moviodds_global_quota
    SET internal_used = internal_used + v_cost,
        last_request_cost = v_cost,
        last_agent_id = v_agent_id,
        updated_at = clock_timestamp()
    WHERE id = 1;

    RETURN jsonb_build_object(
        'allowed', true,
        'reserved_cost', v_cost,
        'estimated_global_used', v_est_used + v_cost,
        'preventive_global_stop', v_row.preventive_global_stop,
        'hard_monthly_limit', v_row.hard_monthly_limit,
        'shared_quota_verified', v_row.shared_quota_verified
    );
END;
$$;

CREATE OR REPLACE FUNCTION reconcile_moviodds_credit(
    p_reserved_cost INT DEFAULT 1,
    p_actual_cost INT DEFAULT 1,
    p_api_reported_used INT DEFAULT NULL,
    p_exhausted BOOLEAN DEFAULT false
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_user_role VARCHAR(20);
    v_agent_id UUID;
    v_delta INT := COALESCE(p_actual_cost, 1) - COALESCE(p_reserved_cost, 1);
    v_row moviodds_global_quota%ROWTYPE;
BEGIN
    SELECT role INTO v_user_role FROM app_users WHERE user_id = auth.uid() AND is_active = true;
    IF v_user_role IS NULL OR v_user_role != 'agent' THEN
        RAISE EXCEPTION 'Accés denegat' USING ERRCODE = '42501';
    END IF;
    SELECT id INTO v_agent_id FROM daemon_agents WHERE agent_user_id = auth.uid() AND is_active = true;

    UPDATE moviodds_global_quota
    SET internal_used = GREATEST(0, internal_used + v_delta),
        api_reported_used = COALESCE(p_api_reported_used, api_reported_used),
        exhausted_by_server = exhausted_by_server OR COALESCE(p_exhausted, false),
        queries_enabled = CASE WHEN COALESCE(p_exhausted, false) THEN false ELSE queries_enabled END,
        last_request_cost = GREATEST(0, COALESCE(p_actual_cost, 1)),
        last_agent_id = COALESCE(v_agent_id, last_agent_id),
        updated_at = clock_timestamp()
    WHERE id = 1
    RETURNING * INTO v_row;

    RETURN row_to_json(v_row)::jsonb;
END;
$$;

REVOKE ALL ON FUNCTION reserve_moviodds_credit(INT) FROM anon, PUBLIC;
GRANT EXECUTE ON FUNCTION reserve_moviodds_credit(INT) TO authenticated;
REVOKE ALL ON FUNCTION reconcile_moviodds_credit(INT, INT, INT, BOOLEAN) FROM anon, PUBLIC;
GRANT EXECUTE ON FUNCTION reconcile_moviodds_credit(INT, INT, INT, BOOLEAN) TO authenticated;

-- ---------------------------------------------------------------------
-- 3. OPORTUNITATS I ESTAT DEL MONITOR (surebet_opportunities + surebet_monitor_state)
-- ---------------------------------------------------------------------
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

ALTER TABLE surebet_opportunities
    ALTER COLUMN session_id DROP NOT NULL,
    ALTER COLUMN snapshot_id DROP NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_surebet_opp_agent_key
ON surebet_opportunities (agent_id, opportunity_key)
WHERE agent_id IS NOT NULL AND opportunity_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_surebet_opp_active_ttl
ON surebet_opportunities (is_stale, is_synthetic, expires_at DESC, net_roi_pct DESC);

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
    USING (
        EXISTS (
            SELECT 1 FROM app_users
            WHERE user_id = auth.uid()
              AND is_active = true
              AND role IN ('admin', 'operator', 'viewer', 'agent')
        )
    );

-- Permetre transició RUNNING -> CANCELLED al trigger (aturada local de l'agent o desconnexió >90s)
CREATE OR REPLACE FUNCTION trg_fn_validate_session_integrity()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF OLD.created_by <> NEW.created_by THEN
            RAISE EXCEPTION 'Camp immutable: no es permet modificar el creador de la sessió'
                USING ERRCODE = '42501';
        END IF;

        IF OLD.created_at <> NEW.created_at THEN
            RAISE EXCEPTION 'Camp immutable: no es permet alterar la data de creació'
                USING ERRCODE = '42501';
        END IF;

        IF OLD.status <> NEW.status THEN
            IF OLD.status = 'PENDING' AND NEW.status NOT IN ('RUNNING', 'CANCELLED') THEN
                RAISE EXCEPTION 'Transició d''estat invàlida des de PENDING a %', NEW.status
                    USING ERRCODE = '22000';
            END IF;

            IF OLD.status = 'RUNNING' AND NEW.status NOT IN ('CANCEL_REQUESTED', 'CANCELLED', 'COMPLETED', 'FAILED', 'TIMEOUT') THEN
                RAISE EXCEPTION 'Transició d''estat invàlida des de RUNNING a %', NEW.status
                    USING ERRCODE = '22000';
            END IF;

            IF OLD.status = 'CANCEL_REQUESTED' AND NEW.status NOT IN ('CANCELLED', 'FAILED', 'TIMEOUT') THEN
                RAISE EXCEPTION 'Transició d''estat invàlida des de CANCEL_REQUESTED a %', NEW.status
                    USING ERRCODE = '22000';
            END IF;

            IF OLD.status IN ('COMPLETED', 'CANCELLED', 'FAILED', 'TIMEOUT') THEN
                RAISE EXCEPTION 'La sessió ja es troba en estat terminal (%) i no admet nous canvis', OLD.status
                    USING ERRCODE = '22000';
            END IF;
        ELSE
            IF OLD.status IN ('COMPLETED', 'CANCELLED', 'FAILED', 'TIMEOUT') THEN
                RAISE EXCEPTION 'No es permet actualitzar sessions en estat terminal (%)', OLD.status
                    USING ERRCODE = '42501';
            END IF;
        END IF;
    END IF;

    NEW.updated_at := clock_timestamp();
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION trg_fn_validate_session_integrity() FROM PUBLIC, anon, authenticated;

REVOKE ALL ON surebet_monitor_state FROM anon, PUBLIC;
GRANT SELECT ON surebet_monitor_state TO authenticated;

-- ---------------------------------------------------------------------
-- 4. RPCs MULTIDISPOSITIU (registre, reserva atòmica, heartbeat i publicació)
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION register_agent_device(
    p_device_id VARCHAR,
    p_display_name VARCHAR DEFAULT NULL,
    p_monitor_version VARCHAR DEFAULT '2.0',
    p_remote_control_enabled BOOLEAN DEFAULT true,
    p_allow_continuous BOOLEAN DEFAULT false
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_user_role VARCHAR(20);
    v_agent_id UUID;
    v_now TIMESTAMPTZ := clock_timestamp();
    v_busy BOOLEAN := false;
    v_status VARCHAR(20);
BEGIN
    SELECT role INTO v_user_role FROM app_users WHERE user_id = auth.uid() AND is_active = true;
    IF v_user_role IS NULL OR v_user_role != 'agent' THEN
        RAISE EXCEPTION 'Accés denegat: registre reservat a agents actius' USING ERRCODE = '42501';
    END IF;

    SELECT id INTO v_agent_id FROM daemon_agents WHERE agent_user_id = auth.uid() AND is_active = true;
    IF v_agent_id IS NULL THEN
        RAISE EXCEPTION 'Agent no trobat o inactiu per aquest usuari' USING ERRCODE = '42501';
    END IF;

    SELECT EXISTS (
        SELECT 1 FROM surebet_sessions
        WHERE claimed_by_agent_id = v_agent_id AND status IN ('RUNNING', 'CANCEL_REQUESTED')
    ) INTO v_busy;

    v_status := CASE
        WHEN NOT COALESCE(p_remote_control_enabled, true) THEN 'DISABLED'
        WHEN v_busy THEN 'BUSY'
        ELSE 'ONLINE'
    END;

    UPDATE daemon_agents
    SET device_id = COALESCE(NULLIF(BTRIM(p_device_id), ''), device_id),
        display_name = COALESCE(NULLIF(BTRIM(p_display_name), ''), display_name, agent_name),
        monitor_version = COALESCE(NULLIF(BTRIM(p_monitor_version), ''), monitor_version),
        remote_control_enabled = COALESCE(p_remote_control_enabled, true),
        allow_continuous = COALESCE(p_allow_continuous, false),
        device_status = v_status,
        last_heartbeat = v_now
    WHERE id = v_agent_id;

    RETURN jsonb_build_object('agent_id', v_agent_id, 'device_status', v_status, 'timestamp', v_now);
END;
$$;

DROP FUNCTION IF EXISTS create_search_session_v2(INT, VARCHAR);
DROP FUNCTION IF EXISTS create_search_session_v2(INT, UUID, BOOLEAN);
CREATE OR REPLACE FUNCTION create_search_session_v2(
    p_duration_seconds INT DEFAULT 600,
    p_target_agent_id UUID DEFAULT NULL,
    p_is_continuous BOOLEAN DEFAULT false
)
RETURNS UUID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_user_role VARCHAR(20);
    v_session_id UUID;
    v_now TIMESTAMPTZ := clock_timestamp();
    v_dur INT := CASE WHEN COALESCE(p_is_continuous, false) THEN 0 ELSE COALESCE(p_duration_seconds, 600) END;
    v_eligible BOOLEAN := false;
BEGIN
    SELECT role INTO v_user_role FROM app_users WHERE user_id = auth.uid() AND is_active = true;
    IF v_user_role IS NULL OR v_user_role NOT IN ('admin', 'operator') THEN
        RAISE EXCEPTION 'Accés denegat: creació reservada a operadors i administradors' USING ERRCODE = '42501';
    END IF;

    IF NOT COALESCE(p_is_continuous, false) AND (v_dur < 60 OR v_dur > 86400) THEN
        RAISE EXCEPTION 'La durada ha d''estar entre 60 i 86400 segons (o mode continu)' USING ERRCODE = '22000';
    END IF;

    -- Neteja preventiva de sessions zombis o expirades
    UPDATE surebet_sessions
    SET status = 'TIMEOUT',
        error_message = 'Sessió tancada automàticament per timeout o pèrdua de batec',
        updated_at = v_now
    WHERE status IN ('RUNNING', 'CANCEL_REQUESTED')
      AND (
          (NOT is_continuous AND expires_at IS NOT NULL AND v_now > expires_at)
          OR (v_now - COALESCE(heartbeat_at, claimed_at) > INTERVAL '90 seconds')
      );

    SELECT EXISTS (
        SELECT 1 FROM daemon_agents da
        WHERE da.is_active = true
          AND da.remote_control_enabled = true
          AND da.last_heartbeat IS NOT NULL
          AND da.last_heartbeat >= (v_now - INTERVAL '90 seconds')
          AND (p_target_agent_id IS NULL OR da.id = p_target_agent_id)
          AND (NOT COALESCE(p_is_continuous, false) OR da.allow_continuous = true)
          AND (
              p_target_agent_id IS NOT NULL
              OR NOT EXISTS (
                  SELECT 1 FROM surebet_sessions s2
                  WHERE s2.claimed_by_agent_id = da.id
                    AND s2.status IN ('RUNNING', 'CANCEL_REQUESTED')
              )
          )
    ) INTO v_eligible;

    IF NOT v_eligible THEN
        RAISE EXCEPTION 'El dispositiu seleccionat no està en línia, té el control remot desactivat o no admet mode continu'
            USING ERRCODE = 'P0002';
    END IF;

    v_session_id := gen_random_uuid();
    INSERT INTO surebet_sessions (
        id, created_by, duration_seconds, status, target_agent_id, is_continuous, created_at, updated_at
    ) VALUES (
        v_session_id, auth.uid(), v_dur, 'PENDING', p_target_agent_id, COALESCE(p_is_continuous, false), v_now, v_now
    );

    RETURN v_session_id;
EXCEPTION
    WHEN unique_violation THEN
        RAISE EXCEPTION 'Ja existeix una sessió activa o pendent per aquest dispositiu' USING ERRCODE = '23505';
END;
$$;

DROP FUNCTION IF EXISTS claim_next_pending_session();
CREATE OR REPLACE FUNCTION claim_next_pending_session()
RETURNS TABLE (
    session_id UUID,
    duration_sec INT,
    assigned_agent_id UUID,
    is_continuous BOOLEAN
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_user_role VARCHAR(20);
    v_agent daemon_agents%ROWTYPE;
    v_session_id UUID;
    v_duration INT;
    v_cont BOOLEAN;
    v_now TIMESTAMPTZ := clock_timestamp();
BEGIN
    SELECT role INTO v_user_role FROM app_users WHERE user_id = auth.uid() AND is_active = true;
    IF v_user_role IS NULL OR v_user_role != 'agent' THEN
        RAISE EXCEPTION 'Accés denegat' USING ERRCODE = '42501';
    END IF;

    SELECT * INTO v_agent FROM daemon_agents WHERE agent_user_id = auth.uid() AND is_active = true;
    IF v_agent.id IS NULL THEN
        RAISE EXCEPTION 'Agent no trobat o inactiu' USING ERRCODE = '42501';
    END IF;

    UPDATE daemon_agents
    SET last_heartbeat = v_now,
        device_status = CASE WHEN NOT remote_control_enabled THEN 'DISABLED' ELSE device_status END
    WHERE id = v_agent.id;

    IF NOT v_agent.remote_control_enabled THEN
        RETURN;
    END IF;

    -- Neteja de sessions zombis
    UPDATE surebet_sessions
    SET status = 'TIMEOUT',
        error_message = 'Sessió avortada: batec de cor perdut o temps expirat',
        updated_at = v_now
    WHERE status IN ('RUNNING', 'CANCEL_REQUESTED')
      AND (
          (NOT surebet_sessions.is_continuous AND expires_at IS NOT NULL AND v_now > expires_at)
          OR (v_now - COALESCE(heartbeat_at, claimed_at) > INTERVAL '90 seconds')
      );

    IF EXISTS (
        SELECT 1 FROM surebet_sessions
        WHERE claimed_by_agent_id = v_agent.id
          AND status IN ('RUNNING', 'CANCEL_REQUESTED')
    ) THEN
        RETURN;
    END IF;

    SELECT s.id, s.duration_seconds, s.is_continuous
    INTO v_session_id, v_duration, v_cont
    FROM surebet_sessions s
    WHERE s.status = 'PENDING'
      AND (s.target_agent_id = v_agent.id OR s.target_agent_id IS NULL)
      AND (NOT s.is_continuous OR v_agent.allow_continuous = true)
    ORDER BY (s.target_agent_id = v_agent.id) DESC, s.created_at ASC
    LIMIT 1
    FOR UPDATE SKIP LOCKED;

    IF v_session_id IS NOT NULL THEN
        UPDATE surebet_sessions
        SET status = 'RUNNING',
            claimed_by_agent_id = v_agent.id,
            claimed_at = v_now,
            heartbeat_at = v_now,
            expires_at = CASE WHEN v_cont THEN NULL ELSE v_now + (v_duration || ' seconds')::INTERVAL END,
            updated_at = v_now
        WHERE id = v_session_id;

        UPDATE daemon_agents
        SET active_session_id = v_session_id,
            device_status = 'BUSY'
        WHERE id = v_agent.id;

        RETURN QUERY SELECT v_session_id, v_duration, v_agent.id, v_cont;
    ELSE
        UPDATE daemon_agents
        SET active_session_id = NULL,
            device_status = 'ONLINE'
        WHERE id = v_agent.id;
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION request_session_cancellation(p_session_id UUID)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_role VARCHAR(20);
    v_created_by UUID;
    v_status VARCHAR(20);
    v_claimed_at TIMESTAMPTZ;
    v_heartbeat_at TIMESTAMPTZ;
    v_claimed_agent_id UUID;
    v_now TIMESTAMPTZ := clock_timestamp();
BEGIN
    SELECT role INTO v_role
    FROM app_users
    WHERE user_id = auth.uid() AND is_active = true;

    SELECT created_by, status, claimed_at, heartbeat_at, claimed_by_agent_id
    INTO v_created_by, v_status, v_claimed_at, v_heartbeat_at, v_claimed_agent_id
    FROM surebet_sessions
    WHERE id = p_session_id;

    IF v_status IS NULL THEN
        RETURN false;
    END IF;

    IF v_role IS NULL OR v_role NOT IN ('admin', 'operator') OR (v_role <> 'admin' AND v_created_by <> auth.uid()) THEN
        RAISE EXCEPTION 'Accés denegat: no podeu cancel·lar sessions alienes' USING ERRCODE = '42501';
    END IF;

    IF v_status = 'PENDING' THEN
        UPDATE surebet_sessions
        SET status = 'CANCELLED', updated_at = v_now
        WHERE id = p_session_id;
        RETURN true;

    ELSIF v_status = 'RUNNING' THEN
        IF v_now - COALESCE(v_heartbeat_at, v_claimed_at) > INTERVAL '90 seconds' THEN
            UPDATE surebet_sessions
            SET status = 'CANCELLED',
                error_message = 'Sessió cancel·lada immediatament pel servidor (l''agent Windows està desconnectat)',
                updated_at = v_now
            WHERE id = p_session_id;
            IF v_claimed_agent_id IS NOT NULL THEN
                UPDATE daemon_agents
                SET active_session_id = NULL,
                    device_status = CASE WHEN remote_control_enabled THEN 'ONLINE' ELSE 'DISABLED' END
                WHERE id = v_claimed_agent_id AND active_session_id = p_session_id;
            END IF;
            RETURN true;
        ELSE
            UPDATE surebet_sessions
            SET status = 'CANCEL_REQUESTED', updated_at = v_now
            WHERE id = p_session_id;
            RETURN true;
        END IF;

    ELSIF v_status = 'CANCEL_REQUESTED' THEN
        UPDATE surebet_sessions
        SET status = 'CANCELLED',
            error_message = 'Cancel·lació forçada: l''agent no ha confirmat la parada cooperativa',
            updated_at = v_now
        WHERE id = p_session_id;
        IF v_claimed_agent_id IS NOT NULL THEN
            UPDATE daemon_agents
            SET active_session_id = NULL,
                device_status = CASE WHEN remote_control_enabled THEN 'ONLINE' ELSE 'DISABLED' END
            WHERE id = v_claimed_agent_id AND active_session_id = p_session_id;
        END IF;
        RETURN true;

    ELSE
        RETURN false;
    END IF;
END;
$$;

DROP FUNCTION IF EXISTS complete_session(UUID, JSONB);
CREATE OR REPLACE FUNCTION complete_session(p_session_id UUID, p_summary JSONB DEFAULT '{}'::jsonb)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_user_role VARCHAR(20);
    v_agent_id UUID;
BEGIN
    SELECT role INTO v_user_role FROM app_users WHERE user_id = auth.uid() AND is_active = true;
    IF v_user_role IS NULL OR v_user_role != 'agent' THEN RAISE EXCEPTION 'Accés denegat' USING ERRCODE = '42501'; END IF;
    SELECT id INTO v_agent_id FROM daemon_agents WHERE agent_user_id = auth.uid() AND is_active = true;
    IF v_agent_id IS NULL THEN RAISE EXCEPTION 'Accés denegat' USING ERRCODE = '42501'; END IF;

    UPDATE surebet_sessions
    SET status = 'COMPLETED', summary = COALESCE(p_summary, summary), updated_at = clock_timestamp()
    WHERE id = p_session_id AND claimed_by_agent_id = v_agent_id;

    UPDATE daemon_agents SET active_session_id = NULL, device_status = 'ONLINE' WHERE id = v_agent_id;
    RETURN true;
END;
$$;

DROP FUNCTION IF EXISTS cancel_session(UUID);
CREATE OR REPLACE FUNCTION cancel_session(p_session_id UUID)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_user_role VARCHAR(20);
    v_agent_id UUID;
BEGIN
    SELECT role INTO v_user_role FROM app_users WHERE user_id = auth.uid() AND is_active = true;
    IF v_user_role IS NULL OR v_user_role != 'agent' THEN RAISE EXCEPTION 'Accés denegat' USING ERRCODE = '42501'; END IF;
    SELECT id INTO v_agent_id FROM daemon_agents WHERE agent_user_id = auth.uid() AND is_active = true;
    IF v_agent_id IS NULL THEN RAISE EXCEPTION 'Accés denegat' USING ERRCODE = '42501'; END IF;

    UPDATE surebet_sessions
    SET status = 'CANCELLED', updated_at = clock_timestamp()
    WHERE id = p_session_id AND claimed_by_agent_id = v_agent_id;

    UPDATE daemon_agents SET active_session_id = NULL, device_status = 'ONLINE' WHERE id = v_agent_id;
    RETURN true;
END;
$$;

DROP FUNCTION IF EXISTS fail_session(UUID, TEXT);
CREATE OR REPLACE FUNCTION fail_session(p_session_id UUID, p_error_message TEXT DEFAULT 'Error')
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_user_role VARCHAR(20);
    v_agent_id UUID;
BEGIN
    SELECT role INTO v_user_role FROM app_users WHERE user_id = auth.uid() AND is_active = true;
    IF v_user_role IS NULL OR v_user_role != 'agent' THEN RAISE EXCEPTION 'Accés denegat' USING ERRCODE = '42501'; END IF;
    SELECT id INTO v_agent_id FROM daemon_agents WHERE agent_user_id = auth.uid() AND is_active = true;
    IF v_agent_id IS NULL THEN RAISE EXCEPTION 'Accés denegat' USING ERRCODE = '42501'; END IF;

    UPDATE surebet_sessions
    SET status = 'FAILED', error_message = p_error_message, updated_at = clock_timestamp()
    WHERE id = p_session_id AND claimed_by_agent_id = v_agent_id;

    UPDATE daemon_agents SET active_session_id = NULL, device_status = 'ONLINE' WHERE id = v_agent_id;
    RETURN true;
END;
$$;

-- RPC de publicació de cicle del monitor 24/7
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

    UPDATE surebet_opportunities
    SET is_stale = true
    WHERE agent_id = v_agent_id
      AND is_stale = false
      AND (array_length(v_keys, 1) IS NULL OR NOT (opportunity_key = ANY(v_keys)));

    RETURN jsonb_build_object('agent_id', v_agent_id, 'upserted', v_upserted, 'timestamp', v_now);
END;
$$;

REVOKE ALL ON FUNCTION claim_next_pending_session() FROM anon, PUBLIC;
GRANT EXECUTE ON FUNCTION claim_next_pending_session() TO authenticated;
REVOKE ALL ON FUNCTION register_agent_device(VARCHAR, VARCHAR, VARCHAR, BOOLEAN, BOOLEAN) FROM anon, PUBLIC;
GRANT EXECUTE ON FUNCTION register_agent_device(VARCHAR, VARCHAR, VARCHAR, BOOLEAN, BOOLEAN) TO authenticated;
REVOKE ALL ON FUNCTION create_search_session_v2(INT, UUID, BOOLEAN) FROM anon, PUBLIC;
GRANT EXECUTE ON FUNCTION create_search_session_v2(INT, UUID, BOOLEAN) TO authenticated;
REVOKE ALL ON FUNCTION complete_session(UUID, JSONB) FROM anon, PUBLIC;
GRANT EXECUTE ON FUNCTION complete_session(UUID, JSONB) TO authenticated;
REVOKE ALL ON FUNCTION cancel_session(UUID) FROM anon, PUBLIC;
GRANT EXECUTE ON FUNCTION cancel_session(UUID) TO authenticated;
REVOKE ALL ON FUNCTION fail_session(UUID, TEXT) FROM anon, PUBLIC;
GRANT EXECUTE ON FUNCTION fail_session(UUID, TEXT) TO authenticated;
REVOKE ALL ON FUNCTION request_session_cancellation(UUID) FROM anon, PUBLIC;
GRANT EXECUTE ON FUNCTION request_session_cancellation(UUID) TO authenticated;
REVOKE ALL ON FUNCTION publish_monitor_cycle(JSONB, JSONB, JSONB, JSONB, INT) FROM anon, PUBLIC;
GRANT EXECUTE ON FUNCTION publish_monitor_cycle(JSONB, JSONB, JSONB, JSONB, INT) TO authenticated;

-- ---------------------------------------------------------------------
-- 5. VISTA v_active_surebets AMPLIADA RETROCOMPATIBLEMENT
--    Preserva estrictament les 14 columnes de 001-003 en nom, tipus i ordre
--    i afegeix les noves columnes de SurebetMonitor al final (15..26).
-- ---------------------------------------------------------------------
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
    o.source_pipeline,
    o.is_theoretical,
    o.executable_in_spain,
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
    o.expires_at,
    o.is_synthetic
FROM surebet_opportunities o
WHERE o.detected_at >= (now() - INTERVAL '30 minutes')
  AND o.is_stale = false
  AND o.is_synthetic = false
  AND (o.expires_at IS NULL OR o.expires_at > now())
ORDER BY o.net_roi_pct DESC;

REVOKE ALL ON v_active_surebets FROM anon, PUBLIC;
GRANT SELECT ON v_active_surebets TO authenticated;

COMMIT;