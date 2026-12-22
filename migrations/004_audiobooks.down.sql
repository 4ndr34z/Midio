-- Midio PostgreSQL Schema Migration 004 (DOWN / ROLLBACK)
-- Før kjøring av rollback i produksjon anbefales backup:
--   pg_dump -U midio -d midio -t audiobook_profiles -t audiobook_progress -t audiobook_bookmarks > midio_audiobooks_backup.sql

BEGIN;

DROP INDEX IF EXISTS idx_audiobook_bookmarks_profile;
DROP INDEX IF EXISTS idx_audiobook_bookmarks_lookup;
DROP TABLE IF EXISTS audiobook_bookmarks;

DROP INDEX IF EXISTS idx_audiobook_progress_book_uid;
DROP INDEX IF EXISTS idx_audiobook_progress_recent;
DROP TABLE IF EXISTS audiobook_progress;

DROP INDEX IF EXISTS idx_audiobook_profiles_sort;
DROP TABLE IF EXISTS audiobook_profiles;

COMMIT;
