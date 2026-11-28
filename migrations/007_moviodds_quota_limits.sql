BEGIN;

ALTER TABLE public.moviodds_global_quota
    DROP CONSTRAINT moviodds_global_quota_hard_monthly_limit_check,
    DROP CONSTRAINT moviodds_global_quota_preventive_global_stop_check,
    ALTER COLUMN hard_monthly_limit SET DEFAULT 5000,
    ALTER COLUMN preventive_global_stop SET DEFAULT 4800,
    ADD CHECK (hard_monthly_limit BETWEEN 1 AND 5000),
    ADD CHECK (preventive_global_stop BETWEEN 1 AND LEAST(4800, hard_monthly_limit));

UPDATE public.moviodds_global_quota
SET hard_monthly_limit = 5000, preventive_global_stop = 4800
WHERE id = 1;

COMMIT;
