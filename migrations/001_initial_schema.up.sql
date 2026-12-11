-- Midio PostgreSQL Schema Migration 001 (UP)
-- Idempotent og transaksjonssikker opprettelse av grunnskjema

BEGIN;

CREATE TABLE IF NOT EXISTS stations (
    id SERIAL PRIMARY KEY,
    slug VARCHAR(120) NOT NULL UNIQUE,
    name VARCHAR(160) NOT NULL,
    subtitle VARCHAR(200) NOT NULL DEFAULT '',
    stream_url TEXT NOT NULL,
    homepage_url TEXT NOT NULL DEFAULT '',
    category VARCHAR(32) NOT NULL CHECK (category IN ('nrk', 'riks', 'lokal', 'custom')),
    region VARCHAR(80) NOT NULL DEFAULT 'Riksdekkende',
    nrk_channel_id VARCHAR(64) NOT NULL DEFAULT '',
    logo_filename VARCHAR(255) NOT NULL DEFAULT '',
    accent_color VARCHAR(16) NOT NULL DEFAULT '#f59e0b',
    is_favorite BOOLEAN NOT NULL DEFAULT FALSE,
    favorite_order INTEGER NOT NULL DEFAULT 100,
    codec VARCHAR(32) NOT NULL DEFAULT 'AAC',
    bitrate INTEGER NOT NULL DEFAULT 192,
    source VARCHAR(32) NOT NULL DEFAULT 'curated' CHECK (source IN ('curated', 'radiobrowser', 'custom')),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_stations_category_active
    ON stations (category, is_active, name);

CREATE INDEX IF NOT EXISTS idx_stations_favorites
    ON stations (is_favorite, favorite_order, name);

CREATE TABLE IF NOT EXISTS alarms (
    id SERIAL PRIMARY KEY,
    label VARCHAR(120) NOT NULL DEFAULT 'Morgenradio',
    alarm_time TIME NOT NULL,
    days_bitmask SMALLINT NOT NULL DEFAULT 31 CHECK (days_bitmask BETWEEN 1 AND 127),
    station_id INTEGER NOT NULL REFERENCES stations(id) ON DELETE RESTRICT,
    target_volume SMALLINT NOT NULL DEFAULT 55 CHECK (target_volume BETWEEN 5 AND 100),
    fade_in_sec SMALLINT NOT NULL DEFAULT 45 CHECK (fade_in_sec BETWEEN 0 AND 300),
    is_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    last_fired_date DATE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_alarms_station_id
    ON alarms (station_id);

CREATE INDEX IF NOT EXISTS idx_alarms_enabled_time
    ON alarms (is_enabled, alarm_time);

CREATE TABLE IF NOT EXISTS app_settings (
    key VARCHAR(80) PRIMARY KEY,
    value_json JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS audit_events (
    id BIGSERIAL PRIMARY KEY,
    event_type VARCHAR(64) NOT NULL,
    actor_ip VARCHAR(64) NOT NULL,
    details_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_audit_events_type_ip_created
    ON audit_events (event_type, actor_ip, created_at DESC);

COMMIT;
