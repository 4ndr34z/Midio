-- Midio PostgreSQL Schema Migration 002 (DOWN / ROLLBACK)
-- ADVARSEL: Dette skriptet fjerner rom-grupper og podkast-tabeller.
-- Ta alltid sikkerhetskopi før kjøring:
--   pg_dump -Fc -h 127.0.0.1 -U midio -d midio > midio_v2_backup_$(date +%F_%H%M).dump

BEGIN;

DROP INDEX IF EXISTS idx_podcast_progress_recent;
DROP INDEX IF EXISTS idx_podcast_progress_feed_id;
DROP TABLE IF EXISTS podcast_progress;

DROP INDEX IF EXISTS idx_podcast_feeds_active_sort;
DROP TABLE IF EXISTS podcast_feeds;

DROP INDEX IF EXISTS idx_alarms_room_preset_id;
ALTER TABLE alarms DROP COLUMN IF EXISTS room_preset_id;

DROP INDEX IF EXISTS idx_room_presets_sort;
DROP TABLE IF EXISTS room_presets;

COMMIT;
