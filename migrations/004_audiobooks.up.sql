-- Midio PostgreSQL Schema Migration 004 (UP)
-- Dedikert Lydbok-arkiv: Husstandsprofiler («Hvem lytter?»), bokfremdrift med hastighet per bok og bokmerker.
-- Holdes 100 % adskilt fra FLAC-musikkbiblioteket.

BEGIN;

-- 1. Husstandsprofiler («Hvem lytter?») slik at flere i familien husker hver sin posisjon i samme bok
CREATE TABLE IF NOT EXISTS audiobook_profiles (
    id SERIAL PRIMARY KEY,
    slug VARCHAR(64) NOT NULL UNIQUE,
    display_name VARCHAR(80) NOT NULL,
    avatar_color VARCHAR(16) NOT NULL DEFAULT '#f59e0b',
    is_default BOOLEAN NOT NULL DEFAULT FALSE,
    sort_order INTEGER NOT NULL DEFAULT 50,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_audiobook_profiles_sort
    ON audiobook_profiles (is_default DESC, sort_order ASC, display_name ASC);

INSERT INTO audiobook_profiles (slug, display_name, avatar_color, is_default, sort_order)
VALUES ('felles', 'Felles', '#f59e0b', TRUE, 1)
ON CONFLICT (slug) DO NOTHING;

-- 2. Lydbok-avspillingsfremdrift og foretrukket talehastighet per lytterprofil og bok
CREATE TABLE IF NOT EXISTS audiobook_progress (
    profile_id INTEGER NOT NULL REFERENCES audiobook_profiles(id) ON DELETE CASCADE,
    book_uid VARCHAR(220) NOT NULL,
    book_title VARCHAR(240) NOT NULL,
    author VARCHAR(180) NOT NULL DEFAULT '',
    narrator VARCHAR(180) NOT NULL DEFAULT '',
    cover_filename VARCHAR(255) NOT NULL DEFAULT '',
    source_kind VARCHAR(16) NOT NULL DEFAULT 'local' CHECK (source_kind IN ('local', 'nas')),
    rel_path TEXT NOT NULL DEFAULT '',
    chapter_index INTEGER NOT NULL DEFAULT 0 CHECK (chapter_index >= 0),
    chapter_title VARCHAR(240) NOT NULL DEFAULT '',
    file_rel_path TEXT NOT NULL DEFAULT '',
    file_position_sec INTEGER NOT NULL DEFAULT 0 CHECK (file_position_sec >= 0),
    book_position_sec INTEGER NOT NULL DEFAULT 0 CHECK (book_position_sec >= 0),
    book_duration_sec INTEGER NOT NULL DEFAULT 0 CHECK (book_duration_sec >= 0),
    playback_speed NUMERIC(3,2) NOT NULL DEFAULT 1.00 CHECK (playback_speed >= 0.50 AND playback_speed <= 2.50),
    completed BOOLEAN NOT NULL DEFAULT FALSE,
    last_paused_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (profile_id, book_uid)
);

CREATE INDEX IF NOT EXISTS idx_audiobook_progress_recent
    ON audiobook_progress (profile_id, completed, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_audiobook_progress_book_uid
    ON audiobook_progress (book_uid);

-- 3. Bokmerker i lydbøker (manuelle notat-bokmerker + automatisk «Før sovetimer»-sikring)
CREATE TABLE IF NOT EXISTS audiobook_bookmarks (
    id SERIAL PRIMARY KEY,
    profile_id INTEGER NOT NULL REFERENCES audiobook_profiles(id) ON DELETE CASCADE,
    book_uid VARCHAR(220) NOT NULL,
    book_position_sec INTEGER NOT NULL DEFAULT 0 CHECK (book_position_sec >= 0),
    chapter_index INTEGER NOT NULL DEFAULT 0 CHECK (chapter_index >= 0),
    chapter_title VARCHAR(240) NOT NULL DEFAULT '',
    note VARCHAR(280) NOT NULL DEFAULT '',
    kind VARCHAR(20) NOT NULL DEFAULT 'manual' CHECK (kind IN ('manual', 'sleep_guard')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_audiobook_bookmarks_lookup
    ON audiobook_bookmarks (profile_id, book_uid, book_position_sec ASC);

CREATE INDEX IF NOT EXISTS idx_audiobook_bookmarks_profile
    ON audiobook_bookmarks (profile_id);

COMMIT;
