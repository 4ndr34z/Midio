-- Midio PostgreSQL Schema Migration 001 (DOWN / ROLLBACK)
-- ADVARSEL: Dette skriptet fjerner Midio-tabellene.
-- Ta alltid sikkerhetskopi før kjøring:
--   pg_dump -Fc -h 127.0.0.1 -U midio -d midio > midio_backup_$(date +%F_%H%M).dump

BEGIN;

DROP INDEX IF EXISTS idx_audit_events_type_ip_created;
DROP TABLE IF EXISTS audit_events;

DROP TABLE IF EXISTS app_settings;

DROP INDEX IF EXISTS idx_alarms_enabled_time;
DROP INDEX IF EXISTS idx_alarms_station_id;
DROP TABLE IF EXISTS alarms;

DROP INDEX IF EXISTS idx_stations_favorites;
DROP INDEX IF EXISTS idx_stations_category_active;
DROP TABLE IF EXISTS stations;

COMMIT;
