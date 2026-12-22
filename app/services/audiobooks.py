"""Tjenestelag for Midios dedikerte Lydbok-arkiv (100 % isolert fra FLAC-musikkbiblioteket).

Ansvar:
- Husstandsprofiler («Hvem lytter?»), per-bok fremdrift, hastighetsvalg og bokmerker i PostgreSQL.
- Smart Auto-Rewind etter lang pause (5s / 15s / 30s).
- Chunked dra-og-slipp opplasting direkte til /var/lib/midio/audiobooks (med streng sti- og filtypevalidering).
- Kryptert lagring av SMB/NFS NAS-konfigurasjon i app_settings ('audiobook_nas_config').
- Automatisk, HMAC-SHA256-signert LAN-flåtesynkronisering mellom Midio-bokser (f.eks. midio.local <-> kieran.local).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import shutil
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

from app.validators import ValidationError, slugify_name

logger = logging.getLogger("midio.audiobooks_service")

ALLOWED_AUDIOBOOK_UPLOAD_EXTS = {
    ".m4b",
    ".m4a",
    ".mp4",
    ".mp3",
    ".opus",
    ".ogg",
    ".oga",
    ".flac",
    ".aac",
    ".wav",
    ".wma",
    ".aa",
    ".aaxc",
    ".cue",
    ".opf",
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".txt",
    ".nfo",
    ".json",
}
ALLOWED_AUDIOBOOK_AUDIO_EXTS = {
    ".m4b",
    ".m4a",
    ".mp4",
    ".mp3",
    ".opus",
    ".ogg",
    ".oga",
    ".flac",
    ".aac",
    ".wav",
    ".wma",
    ".aa",
    ".aaxc",
}
IGNORED_UPLOAD_NAMES = {".ds_store", "thumbs.db", "desktop.ini"}
AUDIOBOOK_MIN_FREE_BYTES = 512 * 1024 * 1024  # 512 MB sikkerhetsreserve på SD/NVMe

_UNSAFE_PATH_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_BOOK_UID_RE = re.compile(r"^[a-zA-Z0-9_:-]{4,220}$")
_HOST_RE = re.compile(r"^[a-zA-Z0-9]([a-zA-Z0-9.-]{0,118}[a-zA-Z0-9])?$")
_SHARE_RE = re.compile(r"^[a-zA-Z0-9._ /+-]{1,180}$")

PROFILE_PALETTE = ("#f59e0b", "#10b981", "#38bdf8", "#a78bfa", "#f43f5e", "#fb923c")

_FLEET_PUSH_LOCK = threading.Lock()
_LAST_FLEET_PUSH_BY_KEY: dict[str, float] = {}


def compute_smart_rewind_sec(paused_seconds: float) -> int:
    """Returnerer automatisk tilbakespoling i sekunder etter hvor lenge boken har stått på pause."""
    if paused_seconds < 120.0:
        return 0
    if paused_seconds < 1800.0:
        return 5
    if paused_seconds < 86400.0:
        return 15
    return 30


# -----------------------------------------------------------------------------
# 1. Husstandsprofiler («Hvem lytter?»)
# -----------------------------------------------------------------------------
def list_profiles(conn: Any) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, slug, display_name, avatar_color, is_default, sort_order
            FROM audiobook_profiles
            ORDER BY is_default DESC, sort_order ASC, display_name ASC
            """
        )
        rows = cur.fetchall()
    if rows:
        return rows
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO audiobook_profiles (slug, display_name, avatar_color, is_default, sort_order)
            VALUES ('felles', 'Felles', '#f59e0b', TRUE, 1)
            ON CONFLICT (slug) DO UPDATE SET is_default = TRUE
            RETURNING id, slug, display_name, avatar_color, is_default, sort_order
            """
        )
        row = cur.fetchone()
    conn.commit()
    return [row] if row else []


def resolve_profile(conn: Any, profile_id_or_slug: Any = None) -> dict[str, Any]:
    profiles = list_profiles(conn)
    if profile_id_or_slug is not None:
        raw = str(profile_id_or_slug).strip()
        for pr in profiles:
            if str(pr["id"]) == raw or str(pr["slug"]).lower() == raw.lower():
                return pr
    for pr in profiles:
        if pr.get("is_default"):
            return pr
    return profiles[0]


def create_profile(conn: Any, display_name: str, avatar_color: str = "") -> dict[str, Any]:
    clean_name = (display_name or "").strip()[:48]
    if len(clean_name) < 1:
        raise ValidationError("Skriv inn et navn på lytteren (f.eks. Andreas, Kjøkken eller Barn).")
    slug = slugify_name(clean_name)[:48]
    if not slug:
        raise ValidationError("Ugyldig profilnavn.")

    existing = list_profiles(conn)
    if len(existing) >= 12 and not any(p["slug"] == slug for p in existing):
        raise ValidationError("Maks 12 lytterprofiler er støttet.")

    col = (avatar_color or "").strip()
    if not _HEX_COLOR_RE.match(col):
        col = PROFILE_PALETTE[len(existing) % len(PROFILE_PALETTE)]

    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO audiobook_profiles (slug, display_name, avatar_color, is_default, sort_order)
            VALUES (%s, %s, %s, FALSE, %s)
            ON CONFLICT (slug) DO UPDATE SET
                display_name = EXCLUDED.display_name,
                avatar_color = EXCLUDED.avatar_color
            RETURNING id, slug, display_name, avatar_color, is_default, sort_order
            """,
            (slug, clean_name, col, 10 + len(existing)),
        )
        row = cur.fetchone()
    conn.commit()
    return row


def delete_profile(conn: Any, profile_id: int) -> None:
    with conn.cursor() as cur:
        cur.execute("SELECT is_default, slug FROM audiobook_profiles WHERE id = %s", (int(profile_id),))
        row = cur.fetchone()
        if not row:
            raise ValidationError("Fant ikke lytterprofilen.")
        if row.get("is_default") or row.get("slug") == "felles":
            raise ValidationError("Standardprofilen «Felles» kan ikke slettes.")
        cur.execute("DELETE FROM audiobook_profiles WHERE id = %s", (int(profile_id),))
    conn.commit()


# -----------------------------------------------------------------------------
# 2. Posisjonslagring, Hastighet per bok & Bokmerker
# -----------------------------------------------------------------------------
def get_profile_progress_list(conn: Any, profile_id: int) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT profile_id, book_uid, book_title, author, narrator, cover_filename,
                   source_kind, rel_path, chapter_index, chapter_title,
                   file_rel_path, file_position_sec, book_position_sec, book_duration_sec,
                   playback_speed::float AS playback_speed, completed,
                   EXTRACT(EPOCH FROM last_paused_at) AS last_paused_epoch,
                   EXTRACT(EPOCH FROM updated_at) AS updated_epoch
            FROM audiobook_progress
            WHERE profile_id = %s
            ORDER BY completed ASC, updated_at DESC
            """,
            (int(profile_id),),
        )
        return cur.fetchall()


def match_progress_for_book(
    book: dict[str, Any],
    progress_rows: list[dict[str, Any]],
) -> dict[str, Any] | None:
    b_uid = str(book.get("book_uid") or "")
    for row in progress_rows:
        if row.get("book_uid") == b_uid:
            return row
    # Fallback på (tittel, forfatter) slik at posisjon synkronisert fra annen Midio-boks eller flyttet mellom lokal/NAS treffer direkte
    b_t = (book.get("title") or "").strip().lower()
    b_a = (book.get("author") or "").strip().lower()
    if b_t:
        for row in progress_rows:
            if (row.get("book_title") or "").strip().lower() == b_t and (row.get("author") or "").strip().lower() == b_a:
                return row
    return None


def upsert_audiobook_progress(
    conn: Any,
    *,
    profile_id: int,
    book_uid: str,
    book_title: str,
    author: str = "",
    narrator: str = "",
    cover_filename: str = "",
    source_kind: str = "local",
    rel_path: str = "",
    chapter_index: int = 0,
    chapter_title: str = "",
    file_rel_path: str = "",
    file_position_sec: int = 0,
    book_position_sec: int = 0,
    book_duration_sec: int = 0,
    playback_speed: float = 1.0,
    completed: bool | None = None,
    mark_paused: bool = False,
) -> dict[str, Any]:
    clean_uid = (book_uid or "").strip()[:220]
    if not clean_uid or not _BOOK_UID_RE.match(clean_uid):
        raise ValidationError("Ugyldig lydbok-ID.")
    sk = source_kind if source_kind in {"local", "nas"} else "local"
    b_pos = max(0, int(book_position_sec or 0))
    b_dur = max(0, int(book_duration_sec or 0))
    spd = max(0.75, min(2.0, round(float(playback_speed or 1.0), 2)))
    if completed is None:
        is_comp = bool(b_dur > 60 and b_pos >= max(b_dur - 15, int(b_dur * 0.992)))
    else:
        is_comp = bool(completed)

    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO audiobook_progress (
                profile_id, book_uid, book_title, author, narrator, cover_filename,
                source_kind, rel_path, chapter_index, chapter_title, file_rel_path,
                file_position_sec, book_position_sec, book_duration_sec,
                playback_speed, completed, last_paused_at, updated_at
            ) VALUES (
                %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s,
                %s, %s, CASE WHEN %s THEN NOW() ELSE NULL END, NOW()
            )
            ON CONFLICT (profile_id, book_uid) DO UPDATE SET
                book_title = EXCLUDED.book_title,
                author = EXCLUDED.author,
                narrator = CASE WHEN EXCLUDED.narrator <> '' THEN EXCLUDED.narrator ELSE audiobook_progress.narrator END,
                cover_filename = CASE WHEN EXCLUDED.cover_filename <> '' THEN EXCLUDED.cover_filename ELSE audiobook_progress.cover_filename END,
                source_kind = EXCLUDED.source_kind,
                rel_path = EXCLUDED.rel_path,
                chapter_index = EXCLUDED.chapter_index,
                chapter_title = EXCLUDED.chapter_title,
                file_rel_path = EXCLUDED.file_rel_path,
                file_position_sec = EXCLUDED.file_position_sec,
                book_position_sec = EXCLUDED.book_position_sec,
                book_duration_sec = GREATEST(audiobook_progress.book_duration_sec, EXCLUDED.book_duration_sec),
                playback_speed = EXCLUDED.playback_speed,
                completed = EXCLUDED.completed,
                last_paused_at = CASE WHEN %s THEN NOW() ELSE audiobook_progress.last_paused_at END,
                updated_at = NOW()
            RETURNING profile_id, book_uid, book_title, author, narrator, source_kind, rel_path,
                      chapter_index, chapter_title, file_rel_path, file_position_sec,
                      book_position_sec, book_duration_sec, playback_speed::float AS playback_speed,
                      completed, EXTRACT(EPOCH FROM updated_at) AS updated_epoch
            """,
            (
                int(profile_id),
                clean_uid,
                (book_title or "Lydbok").strip()[:240],
                (author or "").strip()[:180],
                (narrator or "").strip()[:180],
                (cover_filename or "").strip()[:255],
                sk,
                (rel_path or "").strip()[:500],
                max(0, int(chapter_index or 0)),
                (chapter_title or "").strip()[:240],
                (file_rel_path or "").strip()[:500],
                max(0, int(file_position_sec or 0)),
                b_pos,
                b_dur,
                spd,
                is_comp,
                bool(mark_paused),
                bool(mark_paused),
            ),
        )
        saved = cur.fetchone()
    conn.commit()
    return saved


def list_bookmarks(conn: Any, profile_id: int, book_uid: str) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, profile_id, book_uid, book_position_sec, chapter_index,
                   chapter_title, note, kind,
                   TO_CHAR(created_at AT TIME ZONE 'Europe/Oslo', 'DD.MM HH24:MI') AS created_label,
                   EXTRACT(EPOCH FROM created_at) AS created_epoch
            FROM audiobook_bookmarks
            WHERE profile_id = %s AND book_uid = %s
            ORDER BY book_position_sec ASC, id DESC
            """,
            (int(profile_id), str(book_uid)[:220]),
        )
        return cur.fetchall()


def create_bookmark(
    conn: Any,
    *,
    profile_id: int,
    book_uid: str,
    book_position_sec: int,
    chapter_index: int = 0,
    chapter_title: str = "",
    note: str = "",
    kind: str = "manual",
) -> dict[str, Any]:
    clean_uid = (book_uid or "").strip()[:220]
    if not clean_uid or not _BOOK_UID_RE.match(clean_uid):
        raise ValidationError("Ugyldig lydbok-ID.")
    clean_kind = kind if kind in {"manual", "sleep_guard"} else "manual"
    clean_note = (note or "").strip()[:260]
    if not clean_note:
        clean_note = "🌙 Startet sovetimer her" if clean_kind == "sleep_guard" else "Bokmerke"

    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO audiobook_bookmarks (
                profile_id, book_uid, book_position_sec, chapter_index, chapter_title, note, kind
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING id, profile_id, book_uid, book_position_sec, chapter_index,
                      chapter_title, note, kind,
                      TO_CHAR(created_at AT TIME ZONE 'Europe/Oslo', 'DD.MM HH24:MI') AS created_label
            """,
            (
                int(profile_id),
                clean_uid,
                max(0, int(book_position_sec or 0)),
                max(0, int(chapter_index or 0)),
                (chapter_title or "").strip()[:240],
                clean_note,
                clean_kind,
            ),
        )
        row = cur.fetchone()
        if clean_kind == "sleep_guard":
            # Behold maks 3 siste automatiske sovetimer-bokmerker per bok så listen forblir ryddig
            cur.execute(
                """
                DELETE FROM audiobook_bookmarks
                WHERE id IN (
                    SELECT id FROM audiobook_bookmarks
                    WHERE profile_id = %s AND book_uid = %s AND kind = 'sleep_guard'
                    ORDER BY created_at DESC
                    OFFSET 3
                )
                """,
                (int(profile_id), clean_uid),
            )
    conn.commit()
    return row


def delete_bookmark(conn: Any, profile_id: int, bookmark_id: int) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM audiobook_bookmarks WHERE id = %s AND profile_id = %s",
            (int(bookmark_id), int(profile_id)),
        )
        deleted = cur.rowcount > 0
    conn.commit()
    return deleted


# -----------------------------------------------------------------------------
# 3. Isolert opplasting til /var/lib/midio/audiobooks (aldri blandet med FLAC)
# -----------------------------------------------------------------------------
def get_audiobooks_root() -> Path:
    cfg_dir = ""
    try:
        from flask import current_app

        if current_app:
            cfg_dir = str(current_app.config.get("AUDIOBOOKS_DIR") or "")
    except Exception:
        cfg_dir = ""
    root = Path(cfg_dir or os.environ.get("MIDIO_AUDIOBOOKS_DIR", "/var/lib/midio/audiobooks"))
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return root


def audiobooks_disk_summary() -> dict[str, float]:
    root = get_audiobooks_root()
    try:
        if root.exists():
            usage = shutil.disk_usage(root)
            return {
                "free_gb": round(usage.free / (1024 ** 3), 1),
                "total_gb": round(usage.total / (1024 ** 3), 1),
                "free_bytes": int(usage.free),
            }
    except OSError:
        pass
    return {"free_gb": 0.0, "total_gb": 0.0, "free_bytes": 0}


def sanitize_audiobook_upload_path(raw_rel_path: str, raw_subfolder: str = "") -> tuple[Path, Path, str]:
    root = get_audiobooks_root()
    if not root.is_dir():
        raise ValidationError("Lydbok-arkivet (/var/lib/midio/audiobooks) er ikke tilgjengelig.")
    resolved_root = root.resolve()

    dec_rel = urllib.parse.unquote(str(raw_rel_path or "")).replace("\\", "/").strip("/")
    dec_sub = urllib.parse.unquote(str(raw_subfolder or "")).replace("\\", "/").strip("/")
    raw_parts = [p.strip() for p in f"{dec_sub}/{dec_rel}".split("/") if p.strip()]
    if not raw_parts:
        raise ValidationError("Mangler filnavn for lydbok-opplasting.")
    if len(raw_parts) > 12:
        raw_parts = [*raw_parts[:8], " - ".join(raw_parts[8:-1]), raw_parts[-1]]

    clean_parts: list[str] = []
    for idx, part in enumerate(raw_parts):
        if part in {".", ".."} or part.lower() in IGNORED_UPLOAD_NAMES or part.startswith("."):
            raise ValidationError("Skjulte systemfiler eller ugyldig mappesti ble avvist.")
        cleaned = _UNSAFE_PATH_RE.sub("-", part).strip(" .")
        if not cleaned:
            raise ValidationError("Ugyldig tegn i fil- eller mappenavn.")
        clean_parts.append(cleaned[: (150 if idx == len(raw_parts) - 1 else 85)])

    filename = clean_parts[-1]
    ext = os.path.splitext(filename)[1].lower()
    if ext not in ALLOWED_AUDIOBOOK_UPLOAD_EXTS:
        raise ValidationError(f"Filtypen «{ext or 'ukjent'}» støttes ikke i lydbok-arkivet.")

    cur_dir = resolved_root
    for seg in clean_parts[:-1]:
        cur_dir = cur_dir / seg
        if cur_dir.exists() and cur_dir.is_symlink():
            raise ValidationError("Symlinker er ikke tillatt i lydbok-arkivet.")

    target_path = cur_dir / filename
    if not cur_dir.resolve(strict=False).is_relative_to(resolved_root) or not target_path.resolve(strict=False).is_relative_to(resolved_root):
        raise ValidationError("Ugyldig målsti utenfor lydbok-arkivet.")
    if target_path.exists() and (target_path.is_symlink() or target_path.is_dir()):
        raise ValidationError("Kan ikke overskrive mappe eller symlink.")

    return resolved_root, target_path, "/".join(clean_parts)


# -----------------------------------------------------------------------------
# 4. SMB/NFS NAS-oppsett for Lydbok-arkivet
# -----------------------------------------------------------------------------
def load_audiobook_nas_config(conn: Any) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute("SELECT value_json FROM app_settings WHERE key = 'audiobook_nas_config' LIMIT 1")
        row = cur.fetchone()
    raw = (row.get("value_json") if isinstance(row, dict) else None) or {}
    if not isinstance(raw, dict):
        raw = {}
    uname = str(raw.get("username") or "").strip()[:96]
    mode = str(raw.get("auth_mode") or ("credentials" if uname else "anonymous")).strip().lower()
    if mode not in {"anonymous", "credentials"}:
        mode = "credentials" if uname else "anonymous"
    return {
        "enabled": bool(raw.get("enabled", False)),
        "protocol": str(raw.get("protocol") or "smb").strip().lower(),
        "auth_mode": mode,
        "host": str(raw.get("host") or "").strip(),
        "share": str(raw.get("share") or "").strip(),
        "subdir": str(raw.get("subdir") or "").strip(),
        "username": uname,
        "domain": str(raw.get("domain") or "").strip()[:64],
        "smb_version": str(raw.get("smb_version") or "auto").strip().lower(),
        "password_enc": str(raw.get("password_enc") or ""),
    }


def public_audiobook_nas_view(cfg: dict[str, Any]) -> dict[str, Any]:
    uname = str(cfg.get("username") or "")
    mode = str(cfg.get("auth_mode") or ("credentials" if uname else "anonymous"))
    return {
        "enabled": bool(cfg.get("enabled", False)),
        "protocol": str(cfg.get("protocol") or "smb"),
        "auth_mode": mode if mode in {"anonymous", "credentials"} else "anonymous",
        "host": str(cfg.get("host") or ""),
        "share": str(cfg.get("share") or ""),
        "subdir": str(cfg.get("subdir") or ""),
        "username": uname,
        "domain": str(cfg.get("domain") or ""),
        "smb_version": str(cfg.get("smb_version") or "auto"),
        "has_password": bool(cfg.get("password_enc")),
    }


def validate_and_save_audiobook_nas_config(conn: Any, cfg_in: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    from app.services.nas_music import build_normalized_smb_config

    existing = load_audiobook_nas_config(conn)
    stored, mount_payload = build_normalized_smb_config(existing, cfg_in)
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO app_settings (key, value_json, updated_at)
            VALUES ('audiobook_nas_config', %s::jsonb, NOW())
            ON CONFLICT (key) DO UPDATE SET value_json = EXCLUDED.value_json, updated_at = NOW()
            """,
            (json.dumps(stored, ensure_ascii=False),),
        )
    conn.commit()
    return stored, mount_payload


# -----------------------------------------------------------------------------
# 5. Automatisk LAN-Flåtesynkronisering (midio.local <-> kieran.local)
# -----------------------------------------------------------------------------
def push_audiobook_sync_to_peers_async(
    *,
    profile: dict[str, Any],
    progress: dict[str, Any] | None = None,
    bookmarks: list[dict[str, Any]] | None = None,
    force: bool = False,
) -> None:
    """Sender lydbok-fremdrift og bokmerker asynkront til alle sammenkoblede Midio-bokser på LAN."""
    b_uid = str((progress or {}).get("book_uid") or "")
    p_slug = str(profile.get("slug") or "felles")
    throttle_key = f"{p_slug}::{b_uid}"
    now = time.time()

    with _FLEET_PUSH_LOCK:
        last_ts = _LAST_FLEET_PUSH_BY_KEY.get(throttle_key, 0.0)
        if not force and (now - last_ts) < 28.0:
            return
        _LAST_FLEET_PUSH_BY_KEY[throttle_key] = now

    try:
        from app.db import get_db_conn
        from app.services.fleet_discovery import call_peer_json, get_or_create_fleet_identity

        with get_db_conn() as conn:
            fleet_cfg = get_or_create_fleet_identity(conn)
    except Exception:
        return

    peers_map = fleet_cfg.get("peers") or {}
    self_id = str(fleet_cfg.get("self_id") or "")
    if not peers_map or not self_id:
        return

    payload = {
        "profile": {
            "slug": p_slug,
            "display_name": str(profile.get("display_name") or "Felles")[:75],
            "avatar_color": str(profile.get("avatar_color") or "#f59e0b")[:16],
        },
        "progress": progress,
        "bookmarks": bookmarks or [],
        "sent_at": now,
    }

    def _worker() -> None:
        for _pid, pinfo in list(peers_map.items()):
            if not isinstance(pinfo, dict):
                continue
            target_host = str(pinfo.get("ip") or pinfo.get("host") or "").strip()
            sec_hex = str(pinfo.get("secret_hex") or "").strip()
            if not target_host or len(sec_hex) != 64:
                continue
            try:
                call_peer_json(
                    target_host,
                    "/api/player/fleet/audiobook-sync",
                    method="POST",
                    payload=payload,
                    self_id=self_id,
                    secret_hex=sec_hex,
                    timeout=3.0,
                )
            except Exception as exc:
                logger.debug("Lydbok-flåtesynk mot %s hoppet over: %s", target_host, exc)

    threading.Thread(target=_worker, name="ab-fleet-sync", daemon=True).start()


def get_audiobooks_nas_root() -> Path:
    cfg_dir = ""
    try:
        from flask import current_app

        if current_app:
            cfg_dir = str(current_app.config.get("AUDIOBOOKS_NAS_DIR") or "")
    except Exception:
        cfg_dir = ""
    return Path(cfg_dir or os.environ.get("MIDIO_AUDIOBOOKS_NAS_DIR", "/var/lib/midio/audiobooks-nas"))


def sanitize_public_book_files(book: dict[str, Any]) -> list[dict[str, Any]]:
    """Fjerner interne serverstier (abs_path) og returnerer kun trygg nedlastingsmetadata per lydfil."""
    raw_files = book.get("files") or []
    out: list[dict[str, Any]] = []
    for idx, fe in enumerate(raw_files):
        if not isinstance(fe, dict):
            continue
        ext = str(fe.get("ext") or Path(str(fe.get("file_rel_path") or "")).suffix).lower()
        out.append(
            {
                "file_index": int(fe.get("file_index", idx)),
                "start_sec": max(0, int(fe.get("start_sec") or 0)),
                "end_sec": max(0, int(fe.get("end_sec") or 0)),
                "duration_sec": max(1, int(fe.get("duration_sec") or 1)),
                "size_bytes": max(0, int(fe.get("size_bytes") or 0)),
                "ext": ext,
                "mime_type": str(fe.get("mime_type") or "audio/mp4"),
                "needs_ios_aac": ext in {".opus", ".ogg", ".oga"},
            }
        )
    return out


def resolve_audiobook_download_path(book: dict[str, Any], file_index: int) -> tuple[Path, str]:
    """Validerer og finner eksakt filsti for nedlasting av en lydbokfil innenfor lokal- eller NAS-rot (støtter undermapper, blokkerer traversal/symlinker)."""
    raw_files = book.get("files") or []
    if file_index < 0 or file_index >= len(raw_files):
        raise ValidationError("Ugyldig filindeks i lydboken.")
    fe = raw_files[file_index]
    rel_path = str(fe.get("file_rel_path") or "").replace("\\", "/").strip().lstrip("/")
    if not rel_path or "\x00" in rel_path:
        raise ValidationError("Mangler filsti for lydboken.")

    parts = [p for p in rel_path.split("/") if p]
    if not parts or any(p in {".", ".."} for p in parts):
        raise ValidationError("Ugyldig filsti i lydboken.")

    base_root = get_audiobooks_nas_root() if book.get("source_kind") == "nas" else get_audiobooks_root()
    if not base_root.is_dir():
        raise ValidationError("Lydbok-lagringskatalogen er ikke tilgjengelig.")
    resolved_root = base_root.resolve()

    cur = resolved_root
    for seg in parts:
        cur = cur / seg
        if cur.is_symlink():
            raise ValidationError("Symlinker er ikke tillatt ved nedlasting fra lydbok-arkivet.")

    try:
        safe_path = cur.resolve(strict=True)
    except OSError as exc:
        raise ValidationError("Lydbokfilen er ikke tilgjengelig på lagringsmediet.") from exc

    if not safe_path.is_relative_to(resolved_root) or safe_path == resolved_root:
        raise ValidationError("Tilgang utenfor tillatt lydbok-katalog ble avvist.")
    if not safe_path.is_file():
        raise ValidationError("Lydbokfilen er ikke tilgjengelig på lagringsmediet.")
    ext = safe_path.suffix.lower()
    if ext not in ALLOWED_AUDIOBOOK_AUDIO_EXTS:
        raise ValidationError("Ikke tillatt lydfiltype.")
    mime = str(fe.get("mime_type") or "audio/mp4")
    return safe_path, mime


def merge_offline_client_sync(
    conn: Any,
    *,
    profile_slug: Any = None,
    progress_items: list[dict[str, Any]] | None = None,
    bookmark_items: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Fletter inn frakoblede posisjonsoppdateringer og bokmerker fra PWA ('På farten') med nyeste-tidsstempel-vinner."""
    prof = resolve_profile(conn, profile_slug)
    profile_id = int(prof["id"])
    now_ts = time.time()

    updated_books: list[str] = []
    added_bookmarks = 0
    pushed_progress: list[dict[str, Any]] = []
    pushed_bookmarks: list[dict[str, Any]] = []

    with conn.cursor() as cur:
        for item in (progress_items or [])[:60]:
            if not isinstance(item, dict):
                continue
            buid = str(item.get("book_uid") or "").strip()[:220]
            if not buid or not _BOOK_UID_RE.match(buid):
                continue

            raw_client_ts = float(item.get("updated_epoch") or now_ts)
            # Beskytt mot fremtidig klokkeskjevhet på klienten (maks +60s foran serverklokke)
            client_ts = max(1_600_000_000.0, min(raw_client_ts, now_ts + 60.0))

            cur.execute(
                "SELECT EXTRACT(EPOCH FROM updated_at) AS cur_epoch FROM audiobook_progress WHERE profile_id = %s AND book_uid = %s",
                (profile_id, buid),
            )
            cur_row = cur.fetchone()
            cur_epoch = float(cur_row["cur_epoch"]) if (cur_row and cur_row.get("cur_epoch") is not None) else 0.0

            if client_ts >= (cur_epoch - 0.5):
                sk = str(item.get("source_kind") or "local")
                if sk not in {"local", "nas"}:
                    sk = "local"
                b_pos = max(0, int(item.get("book_position_sec") or 0))
                b_dur = max(0, int(item.get("book_duration_sec") or 0))
                spd = max(0.75, min(2.0, round(float(item.get("playback_speed") or 1.0), 2)))
                if item.get("completed") is None:
                    is_comp = bool(b_dur > 60 and b_pos >= max(b_dur - 15, int(b_dur * 0.992)))
                else:
                    is_comp = bool(item.get("completed"))
                ts_dt = dt.datetime.fromtimestamp(client_ts, tz=dt.timezone.utc)

                cur.execute(
                    """
                    INSERT INTO audiobook_progress (
                        profile_id, book_uid, book_title, author, narrator, cover_filename,
                        source_kind, rel_path, chapter_index, chapter_title, file_rel_path,
                        file_position_sec, book_position_sec, book_duration_sec,
                        playback_speed, completed, last_paused_at, updated_at
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s,
                        %s, %s, %s,
                        %s, %s, %s, %s
                    )
                    ON CONFLICT (profile_id, book_uid) DO UPDATE SET
                        book_title = CASE WHEN EXCLUDED.book_title <> '' THEN EXCLUDED.book_title ELSE audiobook_progress.book_title END,
                        author = CASE WHEN EXCLUDED.author <> '' THEN EXCLUDED.author ELSE audiobook_progress.author END,
                        narrator = CASE WHEN EXCLUDED.narrator <> '' THEN EXCLUDED.narrator ELSE audiobook_progress.narrator END,
                        chapter_index = EXCLUDED.chapter_index,
                        chapter_title = EXCLUDED.chapter_title,
                        book_position_sec = EXCLUDED.book_position_sec,
                        book_duration_sec = GREATEST(audiobook_progress.book_duration_sec, EXCLUDED.book_duration_sec),
                        playback_speed = EXCLUDED.playback_speed,
                        completed = EXCLUDED.completed,
                        last_paused_at = EXCLUDED.last_paused_at,
                        updated_at = EXCLUDED.updated_at
                    RETURNING profile_id, book_uid, book_title, author, narrator, source_kind, rel_path,
                              chapter_index, chapter_title, file_rel_path, file_position_sec,
                              book_position_sec, book_duration_sec, playback_speed::float AS playback_speed,
                              completed, EXTRACT(EPOCH FROM updated_at) AS updated_epoch
                    """,
                    (
                        profile_id,
                        buid,
                        str(item.get("book_title") or "Lydbok").strip()[:240],
                        str(item.get("author") or "").strip()[:180],
                        str(item.get("narrator") or "").strip()[:180],
                        str(item.get("cover_filename") or "").strip()[:255],
                        sk,
                        str(item.get("rel_path") or "").strip()[:500],
                        max(0, int(item.get("chapter_index") or 0)),
                        str(item.get("chapter_title") or "").strip()[:240],
                        str(item.get("file_rel_path") or "").strip()[:500],
                        max(0, int(item.get("file_position_sec") or 0)),
                        b_pos,
                        b_dur,
                        spd,
                        is_comp,
                        ts_dt,
                        ts_dt,
                    ),
                )
                saved_row = cur.fetchone()
                updated_books.append(buid)
                if saved_row:
                    pushed_progress.append(dict(saved_row))

        for bm in (bookmark_items or [])[:80]:
            if not isinstance(bm, dict):
                continue
            buid = str(bm.get("book_uid") or "").strip()[:220]
            if not buid or not _BOOK_UID_RE.match(buid):
                continue
            bpos = max(0, int(bm.get("book_position_sec") or 0))
            bnote = str(bm.get("note") or "Bokmerke").strip()[:260]
            bkind = str(bm.get("kind") or "manual")
            if bkind not in {"manual", "sleep_guard"}:
                bkind = "manual"
            cur.execute(
                """
                SELECT 1 FROM audiobook_bookmarks
                WHERE profile_id = %s AND book_uid = %s AND book_position_sec = %s AND note = %s
                LIMIT 1
                """,
                (profile_id, buid, bpos, bnote),
            )
            if not cur.fetchone():
                cur.execute(
                    """
                    INSERT INTO audiobook_bookmarks (
                        profile_id, book_uid, book_position_sec, chapter_index, chapter_title, note, kind
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                    RETURNING id, profile_id, book_uid, book_position_sec, chapter_index, chapter_title, note, kind
                    """,
                    (
                        profile_id,
                        buid,
                        bpos,
                        max(0, int(bm.get("chapter_index") or 0)),
                        str(bm.get("chapter_title") or "")[:240],
                        bnote,
                        bkind,
                    ),
                )
                ins_bm = cur.fetchone()
                added_bookmarks += 1
                if ins_bm:
                    pushed_bookmarks.append(dict(ins_bm))

    conn.commit()

    # Synkroniser umiddelbart videre til sammenkoblede Midio-bokser i huset (f.eks. midio.local <-> kieran.local)
    for pr_item in pushed_progress:
        push_audiobook_sync_to_peers_async(profile=prof, progress=pr_item, bookmarks=pushed_bookmarks, force=True)
    if not pushed_progress and pushed_bookmarks:
        push_audiobook_sync_to_peers_async(profile=prof, progress=None, bookmarks=pushed_bookmarks, force=True)

    server_progress = get_profile_progress_list(conn, profile_id)
    return {
        "ok": True,
        "profile": prof,
        "updated_books": updated_books,
        "added_bookmarks": added_bookmarks,
        "server_progress": server_progress,
    }


def apply_incoming_fleet_audiobook_sync(conn: Any, payload: dict[str, Any]) -> dict[str, Any]:
    prof_in = payload.get("profile") if isinstance(payload.get("profile"), dict) else {}
    pslug = slugify_name(str(prof_in.get("slug") or "felles"))[:60] or "felles"
    pname = str(prof_in.get("display_name") or "Felles").strip()[:75] or "Felles"
    pcol = str(prof_in.get("avatar_color") or "#f59e0b").strip()
    if not _HEX_COLOR_RE.match(pcol):
        pcol = "#f59e0b"

    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO audiobook_profiles (slug, display_name, avatar_color, is_default, sort_order)
            VALUES (%s, %s, %s, %s, 20)
            ON CONFLICT (slug) DO UPDATE SET
                display_name = EXCLUDED.display_name,
                avatar_color = EXCLUDED.avatar_color
            RETURNING id
            """,
            (pslug, pname, pcol, pslug == "felles"),
        )
        p_row = cur.fetchone()
        profile_id = int(p_row["id"])

        prog = payload.get("progress")
        updated_prog = False
        if isinstance(prog, dict) and prog.get("book_uid") and prog.get("book_title"):
            buid = str(prog["book_uid"]).strip()[:220]
            if _BOOK_UID_RE.match(buid):
                inc_epoch = float(prog.get("updated_epoch") or payload.get("sent_at") or time.time())
                cur.execute(
                    "SELECT EXTRACT(EPOCH FROM updated_at) AS cur_epoch FROM audiobook_progress WHERE profile_id = %s AND book_uid = %s",
                    (profile_id, buid),
                )
                cur_row = cur.fetchone()
                cur_epoch = float(cur_row["cur_epoch"]) if (cur_row and cur_row.get("cur_epoch") is not None) else 0.0
                if inc_epoch >= (cur_epoch - 1.0):
                    sk = str(prog.get("source_kind") or "local")
                    if sk not in {"local", "nas"}:
                        sk = "local"
                    spd = max(0.75, min(2.0, round(float(prog.get("playback_speed") or 1.0), 2)))
                    ts_dt = dt.datetime.fromtimestamp(inc_epoch, tz=dt.timezone.utc)
                    cur.execute(
                        """
                        INSERT INTO audiobook_progress (
                            profile_id, book_uid, book_title, author, narrator, source_kind,
                            rel_path, chapter_index, chapter_title, file_rel_path,
                            file_position_sec, book_position_sec, book_duration_sec,
                            playback_speed, completed, last_paused_at, updated_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (profile_id, book_uid) DO UPDATE SET
                            book_title = EXCLUDED.book_title,
                            author = EXCLUDED.author,
                            narrator = EXCLUDED.narrator,
                            chapter_index = EXCLUDED.chapter_index,
                            chapter_title = EXCLUDED.chapter_title,
                            file_rel_path = EXCLUDED.file_rel_path,
                            file_position_sec = EXCLUDED.file_position_sec,
                            book_position_sec = EXCLUDED.book_position_sec,
                            book_duration_sec = GREATEST(audiobook_progress.book_duration_sec, EXCLUDED.book_duration_sec),
                            playback_speed = EXCLUDED.playback_speed,
                            completed = EXCLUDED.completed,
                            last_paused_at = EXCLUDED.last_paused_at,
                            updated_at = EXCLUDED.updated_at
                        """,
                        (
                            profile_id,
                            buid,
                            str(prog.get("book_title") or "Lydbok")[:240],
                            str(prog.get("author") or "")[:180],
                            str(prog.get("narrator") or "")[:180],
                            sk,
                            str(prog.get("rel_path") or "")[:500],
                            max(0, int(prog.get("chapter_index") or 0)),
                            str(prog.get("chapter_title") or "")[:240],
                            str(prog.get("file_rel_path") or "")[:500],
                            max(0, int(prog.get("file_position_sec") or 0)),
                            max(0, int(prog.get("book_position_sec") or 0)),
                            max(0, int(prog.get("book_duration_sec") or 0)),
                            spd,
                            bool(prog.get("completed", False)),
                            ts_dt,
                            ts_dt,
                        ),
                    )
                    updated_prog = True

        bms = payload.get("bookmarks")
        added_bm = 0
        if isinstance(bms, list):
            for bm in bms[:50]:
                if not isinstance(bm, dict) or not bm.get("book_uid"):
                    continue
                buid = str(bm["book_uid"]).strip()[:220]
                if not _BOOK_UID_RE.match(buid):
                    continue
                bpos = max(0, int(bm.get("book_position_sec") or 0))
                bnote = str(bm.get("note") or "Bokmerke").strip()[:260]
                bkind = str(bm.get("kind") or "manual")
                if bkind not in {"manual", "sleep_guard"}:
                    bkind = "manual"
                cur.execute(
                    """
                    SELECT 1 FROM audiobook_bookmarks
                    WHERE profile_id = %s AND book_uid = %s AND book_position_sec = %s AND note = %s
                    LIMIT 1
                    """,
                    (profile_id, buid, bpos, bnote),
                )
                if not cur.fetchone():
                    cur.execute(
                        """
                        INSERT INTO audiobook_bookmarks (
                            profile_id, book_uid, book_position_sec, chapter_index, chapter_title, note, kind
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            profile_id,
                            buid,
                            bpos,
                            max(0, int(bm.get("chapter_index") or 0)),
                            str(bm.get("chapter_title") or "")[:240],
                            bnote,
                            bkind,
                        ),
                    )
                    added_bm += 1

    conn.commit()
    return {"ok": True, "updated_progress": updated_prog, "added_bookmarks": added_bm}
