-- Midio PostgreSQL Schema Migration 003 (UP)
-- Utvider radiokatalogen med landkode (ISO-3166 alpha-2) og skiller mellom
-- standardpakke-favoritter og brukerens egne stjernemerkede favoritter (user_pinned).

BEGIN;

ALTER TABLE stations
    ADD COLUMN IF NOT EXISTS country_code VARCHAR(2) NOT NULL DEFAULT 'NO';

ALTER TABLE stations
    ADD COLUMN IF NOT EXISTS user_pinned BOOLEAN NOT NULL DEFAULT FALSE;

CREATE INDEX IF NOT EXISTS idx_stations_country_active
    ON stations (country_code, is_active, is_favorite DESC, favorite_order ASC, name ASC);

CREATE INDEX IF NOT EXISTS idx_stations_user_pinned
    ON stations (user_pinned, is_active);

COMMIT;
