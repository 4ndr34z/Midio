-- Midio PostgreSQL Schema Migration 002 (UP)
-- Utvider Midio med Rom-grupper (Multi-rom scener), Rom-styrte alarmer og Norske Podkaster med fremdrift

BEGIN;

-- 1. Rom-scener / Multi-rom grupper med lagret volumprofil per høyttaler
CREATE TABLE IF NOT EXISTS room_presets (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL UNIQUE,
    speakers_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    sort_order INTEGER NOT NULL DEFAULT 50,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_room_presets_sort
    ON room_presets (sort_order ASC, name ASC);

-- Knytt vekkerklokker valgfritt til en bestemt rom-scene (f.eks. kun Soverom)
ALTER TABLE alarms
    ADD COLUMN IF NOT EXISTS room_preset_id INTEGER REFERENCES room_presets(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS idx_alarms_room_preset_id
    ON alarms (room_preset_id);

-- 2. Norske Podkast-kataloger (NRK Psapi-serier og valgfrie RSS-feeder)
CREATE TABLE IF NOT EXISTS podcast_feeds (
    id SERIAL PRIMARY KEY,
    slug VARCHAR(120) NOT NULL UNIQUE,
    title VARCHAR(180) NOT NULL,
    author VARCHAR(160) NOT NULL DEFAULT 'NRK',
    description TEXT NOT NULL DEFAULT '',
    feed_type VARCHAR(20) NOT NULL CHECK (feed_type IN ('nrk', 'rss')),
    nrk_series_id VARCHAR(100) NOT NULL DEFAULT '',
    rss_url TEXT NOT NULL DEFAULT '',
    logo_filename VARCHAR(255) NOT NULL DEFAULT '',
    accent_color VARCHAR(16) NOT NULL DEFAULT '#38bdf8',
    sort_order INTEGER NOT NULL DEFAULT 50,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_podcast_feeds_active_sort
    ON podcast_feeds (is_active, sort_order ASC, title ASC);

-- 3. Podkast-avspillingsfremdrift («Fortsett der du slapp»)
CREATE TABLE IF NOT EXISTS podcast_progress (
    episode_uid VARCHAR(200) PRIMARY KEY,
    feed_id INTEGER REFERENCES podcast_feeds(id) ON DELETE CASCADE,
    episode_title VARCHAR(240) NOT NULL,
    feed_title VARCHAR(180) NOT NULL DEFAULT '',
    audio_url TEXT NOT NULL,
    position_sec INTEGER NOT NULL DEFAULT 0 CHECK (position_sec >= 0),
    duration_sec INTEGER NOT NULL DEFAULT 0 CHECK (duration_sec >= 0),
    completed BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_podcast_progress_feed_id
    ON podcast_progress (feed_id);

CREATE INDEX IF NOT EXISTS idx_podcast_progress_recent
    ON podcast_progress (completed, updated_at DESC);

COMMIT;
