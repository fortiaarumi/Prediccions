-- =====================================================================
-- MIGRACIÓ 006: CONTROL COMPARTIT D'OPERADORS I NOMS DE DISPOSITIUS
-- =====================================================================
-- No modifica retroactivament 005. Transaccional, idempotent i sense DROP CASCADE.
-- 1. Normalitza els noms visibles a 'PC Fortià' i 'PC Lofish' sense duplicar.
-- 2. Permet a tots dos operadors actius veure i aturar sessions compartides.
-- =====================================================================

BEGIN;

-- 1. Noms visibles exactes sense duplicar dispositius
UPDATE daemon_agents
SET display_name = 'PC Fortià'
WHERE id = 'f5d6101a-1545-406c-a869-28fe483ac6cd'
   OR agent_name = 'Windows-PC-Local';

UPDATE daemon_agents
SET display_name = 'PC Lofish'
WHERE id = '54ca2443-bbad-4abe-b345-8be27a428ef9'
   OR agent_name = 'PC-Lofish';

-- 2. Lectura compartida de sessions i snapshots entre operadors/admins actius
DROP POLICY IF EXISTS "Lectura de sessions per propietari, agent assignat o admin" ON surebet_sessions;
CREATE POLICY "Lectura de sessions per propietari, agent assignat o admin"
ON surebet_sessions FOR SELECT
TO authenticated
USING (
    created_by = auth.uid() OR
    EXISTS (SELECT 1 FROM daemon_agents WHERE agent_user_id = auth.uid() AND id = surebet_sessions.claimed_by_agent_id) OR
    EXISTS (SELECT 1 FROM app_users WHERE user_id = auth.uid() AND role IN ('admin', 'operator') AND is_active = true)
);

DROP POLICY IF EXISTS "Lectura de snapshots per propietaris o admin" ON surebet_snapshots;
CREATE POLICY "Lectura de snapshots per propietaris o admin"
ON surebet_snapshots FOR SELECT
TO authenticated
USING (
    EXISTS (SELECT 1 FROM app_users WHERE user_id = auth.uid() AND role IN ('admin', 'operator') AND is_active = true) OR
    EXISTS (SELECT 1 FROM daemon_agents WHERE agent_user_id = auth.uid() AND id = surebet_snapshots.agent_id)
);

-- 3. Aturada compartida: qualsevol admin o operator actiu pot sol·licitar l'aturada
CREATE OR REPLACE FUNCTION request_session_cancellation(p_session_id UUID)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_role VARCHAR(20);
    v_status VARCHAR(20);
    v_claimed_at TIMESTAMPTZ;
    v_heartbeat_at TIMESTAMPTZ;
    v_claimed_agent_id UUID;
    v_now TIMESTAMPTZ := clock_timestamp();
BEGIN
    SELECT role INTO v_role
    FROM app_users
    WHERE user_id = auth.uid() AND is_active = true;

    IF v_role IS NULL OR v_role NOT IN ('admin', 'operator') THEN
        RAISE EXCEPTION 'Accés denegat: només operadors o administradors actius poden aturar sessions'
            USING ERRCODE = '42501';
    END IF;

    SELECT status, claimed_at, heartbeat_at, claimed_by_agent_id
    INTO v_status, v_claimed_at, v_heartbeat_at, v_claimed_agent_id
    FROM surebet_sessions
    WHERE id = p_session_id;

    IF v_status IS NULL THEN
        RETURN false;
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

REVOKE ALL ON FUNCTION request_session_cancellation(UUID) FROM anon, PUBLIC;
GRANT EXECUTE ON FUNCTION request_session_cancellation(UUID) TO authenticated;

COMMIT;
