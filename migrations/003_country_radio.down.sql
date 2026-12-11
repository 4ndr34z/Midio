-- Midio PostgreSQL Schema Migration 003 (DOWN / Rollback)
-- ADVARSEL: Før eventuell tilbakerulling i produksjon bør det tas sikkerhetskopi:
--   pg_dump -U midio -d midio -Fc > midio_pre_003_rollback.dump

BEGIN;

DROP INDEX IF EXISTS idx_stations_user_pinned;
DROP INDEX IF EXISTS idx_stations_country_active;

ALTER TABLE stations
    DROP COLUMN IF EXISTS user_pinned;

ALTER TABLE stations
    DROP COLUMN IF EXISTS country_code;

DELETE FROM app_settings WHERE key = 'radio_country';

COMMIT;
