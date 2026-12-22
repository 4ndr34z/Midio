"""1-klikks Backup & Kloning mellom Midio-bokser (beskytter alltid mål-boksens vertsnavn, Admin-PIN og TLS-nøkler)."""

from __future__ import annotations

import base64
import datetime as dt
import json
import re
from pathlib import Path
from typing import Any

from app.hostd_client import hostd_rpc, sync_schedules_to_hostd
from app.validators import ValidationError, slugify_name, validate_public_stream_url

BACKUP_SCHEMA_VERSION = 3
VALID_CATEGORIES = ("stations", "podcasts", "audiobooks", "dsp_eq", "alarms")
_SAFE_LOGO_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,120}\.(svg|png|jpg|jpeg|webp)$")
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _encode_logo_if_safe(logos_dir: Path, filename: str) -> str:
    clean = (filename or "").strip()
    if not _SAFE_LOGO_RE.match(clean):
        return ""
    p = (logos_dir / clean).resolve()
    if p.parent != logos_dir.resolve() or not p.is_file():
        return ""
    try:
        raw = p.read_bytes()
    except OSError:
        return ""
    if not raw or len(raw) > 262_144:
        return ""
    return base64.b64encode(raw).decode("ascii")


def _restore_logo_if_safe(logos_dir: Path, filename: str, b64_data: str) -> str:
    clean = (filename or "").strip()
    if not clean or not _SAFE_LOGO_RE.match(clean) or not b64_data:
        return ""
    try:
        raw = base64.b64decode(b64_data.encode("ascii"), validate=True)
    except Exception:
        return ""
    if not raw or len(raw) > 262_144:
        return ""

    ext = Path(clean).suffix.lower()
    if ext == ".svg":
        txt = raw.decode("utf-8", errors="ignore")
        low = txt.lower()
        if "<svg" not in low or "<script" in low or "javascript:" in low or "<!entity" in low:
            return ""
    elif ext == ".png" and not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return ""
    elif ext in {".jpg", ".jpeg"} and not raw.startswith(b"\xff\xd8\xff"):
        return ""
    elif ext == ".webp" and not (len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"):
        return ""

    logos_dir.mkdir(parents=True, exist_ok=True)
    target = (logos_dir / clean).resolve()
    if target.parent != logos_dir.resolve():
        return ""
    try:
        target.write_bytes(raw)
        return clean
    except OSError:
        return ""


def export_backup_bundle(
    conn,
    logos_dir: Path,
    device_name: str = "Midio",
    categories: list[str] | None = None,
) -> dict[str, Any]:
    """Eksporterer portabel JSON-sikkerhetskopi (ekskluderer alltid Admin-PIN, SECRET_KEY, vertsnavn og TLS-nøkler)."""
    cats = set(categories or VALID_CATEGORIES) & set(VALID_CATEGORIES)
    if not cats:
        cats = set(VALID_CATEGORIES)

    bundle: dict[str, Any] = {
        "midio_backup_version": BACKUP_SCHEMA_VERSION,
        "exported_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "source_device_label": (device_name or "Midio")[:48],
        "categories": sorted(cats),
        "logos_b64": {},
    }

    referenced_logos: set[str] = set()

    with conn.cursor() as cur:
        if "stations" in cats:
            cur.execute("SELECT value_json FROM app_settings WHERE key = 'radio_country'")
            c_row = cur.fetchone()
            radio_country = "NO"
            if c_row:
                v = c_row["value_json"]
                if isinstance(v, dict):
                    radio_country = str(v.get("country_code") or "NO")
                elif isinstance(v, str):
                    radio_country = v.strip('"') or "NO"

            cur.execute(
                """
                SELECT slug, name, subtitle, stream_url, homepage_url, category, region,
                       nrk_channel_id, logo_filename, accent_color, is_favorite,
                       user_pinned, favorite_order, codec, bitrate, source, country_code
                FROM stations
                WHERE is_active = TRUE
                ORDER BY is_favorite DESC, favorite_order ASC, name ASC
                """
            )
            st_rows = cur.fetchall()
            bundle["radio_country"] = radio_country
            bundle["stations"] = st_rows
            for s in st_rows:
                if s.get("source") in {"custom", "radiobrowser"} and s.get("logo_filename"):
                    referenced_logos.add(str(s["logo_filename"]))

        if "podcasts" in cats:
            cur.execute(
                """
                SELECT slug, title, author, description, feed_type,
                       nrk_series_id, rss_url, logo_filename, accent_color, sort_order
                FROM podcast_feeds
                WHERE is_active = TRUE
                ORDER BY sort_order ASC, title ASC
                """
            )
            pod_rows = cur.fetchall()
            bundle["podcasts"] = pod_rows
            for p in pod_rows:
                if p.get("logo_filename"):
                    referenced_logos.add(str(p["logo_filename"]))

            cur.execute(
                """
                SELECT p.episode_uid, f.slug AS feed_slug, p.episode_title, p.feed_title,
                       p.audio_url, p.position_sec, p.duration_sec, p.completed
                FROM podcast_progress p
                LEFT JOIN podcast_feeds f ON f.id = p.feed_id
                ORDER BY p.updated_at DESC
                LIMIT 60
                """
            )
            bundle["podcast_progress"] = cur.fetchall()

        if "alarms" in cats:
            cur.execute("SELECT name, speakers_json, sort_order FROM room_presets ORDER BY sort_order ASC, name ASC")
            bundle["room_presets"] = cur.fetchall()

            cur.execute(
                """
                SELECT a.label, TO_CHAR(a.alarm_time, 'HH24:MI') AS alarm_time,
                       a.days_bitmask, a.target_volume, a.fade_in_sec, a.is_enabled,
                       s.slug AS station_slug, rp.name AS room_preset_name
                FROM alarms a
                JOIN stations s ON s.id = a.station_id
                LEFT JOIN room_presets rp ON rp.id = a.room_preset_id
                ORDER BY a.alarm_time ASC
                """
            )
            bundle["alarms"] = cur.fetchall()

        if "audiobooks" in cats:
            cur.execute(
                """
                SELECT slug, display_name, avatar_color, is_default, sort_order
                FROM audiobook_profiles
                ORDER BY is_default DESC, sort_order ASC, display_name ASC
                """
            )
            bundle["audiobook_profiles"] = cur.fetchall()

            cur.execute(
                """
                SELECT pr.slug AS profile_slug, ap.book_uid, ap.book_title, ap.author, ap.narrator,
                       ap.source_kind, ap.rel_path, ap.chapter_index, ap.chapter_title,
                       ap.file_rel_path, ap.file_position_sec, ap.book_position_sec,
                       ap.book_duration_sec, ap.playback_speed::float AS playback_speed, ap.completed
                FROM audiobook_progress ap
                JOIN audiobook_profiles pr ON pr.id = ap.profile_id
                ORDER BY ap.updated_at DESC
                LIMIT 200
                """
            )
            bundle["audiobook_progress"] = cur.fetchall()

            cur.execute(
                """
                SELECT pr.slug AS profile_slug, bm.book_uid, bm.book_position_sec,
                       bm.chapter_index, bm.chapter_title, bm.note, bm.kind
                FROM audiobook_bookmarks bm
                JOIN audiobook_profiles pr ON pr.id = bm.profile_id
                ORDER BY bm.created_at DESC
                LIMIT 300
                """
            )
            bundle["audiobook_bookmarks"] = cur.fetchall()

    if "dsp_eq" in cats:
        eq_resp = hostd_rpc({"cmd": "eq_export"})
        if eq_resp.get("ok") and isinstance(eq_resp.get("dsp_eq"), dict):
            bundle["dsp_eq"] = eq_resp["dsp_eq"]

    for logo_name in sorted(referenced_logos):
        encoded = _encode_logo_if_safe(logos_dir, logo_name)
        if encoded:
            bundle["logos_b64"][logo_name] = encoded

    return bundle


def import_backup_bundle(
    conn,
    logos_dir: Path,
    bundle: dict[str, Any],
    selected_categories: list[str] | None = None,
) -> dict[str, int]:
    """Importerer valgte kategorier idempotent uten å røre vertsnavn, Admin-PIN eller TLS-sertifikater."""
    if not isinstance(bundle, dict) or int(bundle.get("midio_backup_version") or 0) < 1:
        raise ValidationError("Ugyldig Midio-sikkerhetskopifil.")

    cats = set(selected_categories or bundle.get("categories") or VALID_CATEGORIES) & set(VALID_CATEGORIES)
    if not cats:
        raise ValidationError("Velg minst én kategori å importere.")

    counts = {"stations": 0, "podcasts": 0, "audiobooks": 0, "dsp_eq": 0, "alarms": 0}
    logos_map = bundle.get("logos_b64") if isinstance(bundle.get("logos_b64"), dict) else {}

    with conn.cursor() as cur:
        if "stations" in cats and isinstance(bundle.get("stations"), list):
            rc = str(bundle.get("radio_country") or "").strip().upper()
            if re.match(r"^[A-Z]{2}$", rc):
                cur.execute(
                    """
                    INSERT INTO app_settings (key, value_json, updated_at)
                    VALUES ('radio_country', %s::jsonb, NOW())
                    ON CONFLICT (key) DO UPDATE SET value_json = EXCLUDED.value_json, updated_at = NOW()
                    """,
                    (json.dumps({"country_code": rc}),),
                )

            for raw_st in bundle["stations"][:250]:
                if not isinstance(raw_st, dict):
                    continue
                slug = slugify_name(str(raw_st.get("slug") or raw_st.get("name") or ""))[:110]
                name = str(raw_st.get("name") or "").strip()[:150]
                if not slug or len(name) < 2:
                    continue
                try:
                    stream_url = validate_public_stream_url(str(raw_st.get("stream_url") or ""))
                except ValidationError:
                    continue
                cat = str(raw_st.get("category") or "custom").strip().lower()
                if cat not in {"nrk", "riks", "lokal", "custom"}:
                    cat = "custom"
                src = str(raw_st.get("source") or "custom").strip().lower()
                if src not in {"curated", "radiobrowser", "custom"}:
                    src = "custom"
                cc = str(raw_st.get("country_code") or "NO").strip().upper()
                if not re.match(r"^[A-Z]{2}$", cc):
                    cc = "NO"
                accent = str(raw_st.get("accent_color") or "#f59e0b").strip()
                if not _HEX_COLOR_RE.match(accent):
                    accent = "#f59e0b"

                logo_fn = str(raw_st.get("logo_filename") or "").strip()[:200]
                if logo_fn and logo_fn in logos_map:
                    _restore_logo_if_safe(logos_dir, logo_fn, str(logos_map[logo_fn]))

                cur.execute(
                    """
                    INSERT INTO stations (
                        slug, name, subtitle, stream_url, homepage_url, category, region,
                        nrk_channel_id, logo_filename, accent_color, is_favorite,
                        user_pinned, favorite_order, codec, bitrate, source, country_code, is_active
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, TRUE
                    )
                    ON CONFLICT (slug) DO UPDATE SET
                        name = EXCLUDED.name,
                        subtitle = EXCLUDED.subtitle,
                        stream_url = EXCLUDED.stream_url,
                        is_favorite = EXCLUDED.is_favorite,
                        user_pinned = EXCLUDED.user_pinned,
                        favorite_order = EXCLUDED.favorite_order,
                        is_active = TRUE
                    """,
                    (
                        slug,
                        name,
                        str(raw_st.get("subtitle") or "")[:190],
                        stream_url,
                        str(raw_st.get("homepage_url") or "")[:300],
                        cat,
                        str(raw_st.get("region") or "Riksdekkende")[:75],
                        str(raw_st.get("nrk_channel_id") or "")[:60],
                        logo_fn,
                        accent,
                        bool(raw_st.get("is_favorite", False)),
                        bool(raw_st.get("user_pinned", False)),
                        max(0, min(9999, int(raw_st.get("favorite_order") or 100))),
                        str(raw_st.get("codec") or "AAC")[:24],
                        max(32, min(1411, int(raw_st.get("bitrate") or 192))),
                        src,
                        cc,
                    ),
                )
                counts["stations"] += 1

        if "podcasts" in cats and isinstance(bundle.get("podcasts"), list):
            feed_slug_to_id: dict[str, int] = {}
            for raw_p in bundle["podcasts"][:80]:
                if not isinstance(raw_p, dict):
                    continue
                slug = slugify_name(str(raw_p.get("slug") or raw_p.get("title") or ""))[:110]
                title = str(raw_p.get("title") or "").strip()[:160]
                ftype = str(raw_p.get("feed_type") or "rss").strip().lower()
                if not slug or len(title) < 2 or ftype not in {"nrk", "rss"}:
                    continue
                nrk_sid = str(raw_p.get("nrk_series_id") or "").strip()[:95]
                rss_url = ""
                if ftype == "rss":
                    try:
                        rss_url = validate_public_stream_url(str(raw_p.get("rss_url") or ""))
                    except ValidationError:
                        continue
                elif not nrk_sid:
                    continue

                logo_fn = str(raw_p.get("logo_filename") or "").strip()[:200]
                if logo_fn and logo_fn in logos_map:
                    _restore_logo_if_safe(logos_dir, logo_fn, str(logos_map[logo_fn]))

                accent = str(raw_p.get("accent_color") or "#38bdf8").strip()
                if not _HEX_COLOR_RE.match(accent):
                    accent = "#38bdf8"

                cur.execute(
                    """
                    INSERT INTO podcast_feeds (
                        slug, title, author, description, feed_type,
                        nrk_series_id, rss_url, logo_filename, accent_color, sort_order, is_active
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE)
                    ON CONFLICT (slug) DO UPDATE SET
                        title = EXCLUDED.title,
                        author = EXCLUDED.author,
                        description = EXCLUDED.description,
                        feed_type = EXCLUDED.feed_type,
                        nrk_series_id = EXCLUDED.nrk_series_id,
                        rss_url = EXCLUDED.rss_url,
                        is_active = TRUE
                    RETURNING id
                    """,
                    (
                        slug,
                        title,
                        str(raw_p.get("author") or "NRK")[:120],
                        str(raw_p.get("description") or "")[:240],
                        ftype,
                        nrk_sid,
                        rss_url,
                        logo_fn,
                        accent,
                        max(0, min(999, int(raw_p.get("sort_order") or 50))),
                    ),
                )
                frow = cur.fetchone()
                if frow:
                    feed_slug_to_id[slug] = int(frow["id"])
                    counts["podcasts"] += 1

            if isinstance(bundle.get("podcast_progress"), list):
                for pr in bundle["podcast_progress"][:60]:
                    if not isinstance(pr, dict):
                        continue
                    euid = str(pr.get("episode_uid") or "").strip()[:200]
                    etitle = str(pr.get("episode_title") or "").strip()[:220]
                    aurl = str(pr.get("audio_url") or "").strip()[:1000]
                    if not euid or not etitle or not aurl.startswith(("http://", "https://")):
                        continue
                    fid = feed_slug_to_id.get(str(pr.get("feed_slug") or ""))
                    cur.execute(
                        """
                        INSERT INTO podcast_progress (
                            episode_uid, feed_id, episode_title, feed_title,
                            audio_url, position_sec, duration_sec, completed, updated_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW())
                        ON CONFLICT (episode_uid) DO UPDATE SET
                            position_sec = GREATEST(podcast_progress.position_sec, EXCLUDED.position_sec),
                            completed = EXCLUDED.completed
                        """,
                        (
                            euid,
                            fid,
                            etitle,
                            str(pr.get("feed_title") or "")[:160],
                            aurl,
                            max(0, int(pr.get("position_sec") or 0)),
                            max(0, int(pr.get("duration_sec") or 0)),
                            bool(pr.get("completed", False)),
                        ),
                    )

        if "alarms" in cats:
            preset_name_to_id: dict[str, int] = {}
            if isinstance(bundle.get("room_presets"), list):
                for rp in bundle["room_presets"][:30]:
                    if not isinstance(rp, dict):
                        continue
                    rname = str(rp.get("name") or "").strip()[:95]
                    sp_json = rp.get("speakers_json") if isinstance(rp.get("speakers_json"), list) else []
                    if not rname:
                        continue
                    cur.execute(
                        """
                        INSERT INTO room_presets (name, speakers_json, sort_order)
                        VALUES (%s, %s::jsonb, %s)
                        ON CONFLICT (name) DO UPDATE SET speakers_json = EXCLUDED.speakers_json
                        RETURNING id
                        """,
                        (rname, json.dumps(sp_json), max(0, min(999, int(rp.get("sort_order") or 50)))),
                    )
                    rrow = cur.fetchone()
                    if rrow:
                        preset_name_to_id[rname] = int(rrow["id"])

            if isinstance(bundle.get("alarms"), list):
                for al in bundle["alarms"][:30]:
                    if not isinstance(al, dict):
                        continue
                    st_slug = str(al.get("station_slug") or "").strip()
                    atime = str(al.get("alarm_time") or "").strip()
                    if not st_slug or not re.match(r"^\d{2}:\d{2}$", atime):
                        continue
                    cur.execute("SELECT id FROM stations WHERE slug = %s AND is_active = TRUE", (st_slug,))
                    srow = cur.fetchone()
                    if not srow:
                        continue
                    st_id = int(srow["id"])
                    rp_id = preset_name_to_id.get(str(al.get("room_preset_name") or ""))
                    lbl = str(al.get("label") or "Morgenradio").strip()[:110] or "Morgenradio"
                    dmask = max(1, min(127, int(al.get("days_bitmask") or 31)))
                    tvol = max(5, min(100, int(al.get("target_volume") or 55)))
                    fade = max(0, min(300, int(al.get("fade_in_sec") or 45)))
                    en = bool(al.get("is_enabled", True))

                    cur.execute(
                        "SELECT id FROM alarms WHERE label = %s AND TO_CHAR(alarm_time, 'HH24:MI') = %s LIMIT 1",
                        (lbl, atime),
                    )
                    if not cur.fetchone():
                        cur.execute(
                            """
                            INSERT INTO alarms (
                                label, alarm_time, days_bitmask, station_id,
                                target_volume, fade_in_sec, is_enabled, room_preset_id
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            (lbl, atime, dmask, st_id, tvol, fade, en, rp_id),
                        )
                        counts["alarms"] += 1

        if "audiobooks" in cats:
            prof_slug_to_id: dict[str, int] = {}
            if isinstance(bundle.get("audiobook_profiles"), list):
                for raw_pr in bundle["audiobook_profiles"][:24]:
                    if not isinstance(raw_pr, dict):
                        continue
                    pslug = slugify_name(str(raw_pr.get("slug") or raw_pr.get("display_name") or ""))[:60]
                    pname = str(raw_pr.get("display_name") or "").strip()[:75]
                    if not pslug or len(pname) < 1:
                        continue
                    pcol = str(raw_pr.get("avatar_color") or "#f59e0b").strip()
                    if not _HEX_COLOR_RE.match(pcol):
                        pcol = "#f59e0b"
                    cur.execute(
                        """
                        INSERT INTO audiobook_profiles (slug, display_name, avatar_color, is_default, sort_order)
                        VALUES (%s, %s, %s, %s, %s)
                        ON CONFLICT (slug) DO UPDATE SET
                            display_name = EXCLUDED.display_name,
                            avatar_color = EXCLUDED.avatar_color
                        RETURNING id
                        """,
                        (
                            pslug,
                            pname,
                            pcol,
                            bool(pslug == "felles" or raw_pr.get("is_default", False)),
                            max(0, min(999, int(raw_pr.get("sort_order") or 50))),
                        ),
                    )
                    prow = cur.fetchone()
                    if prow:
                        prof_slug_to_id[pslug] = int(prow["id"])

            cur.execute("SELECT id, slug FROM audiobook_profiles")
            for erow in cur.fetchall():
                prof_slug_to_id.setdefault(str(erow["slug"]), int(erow["id"]))

            if isinstance(bundle.get("audiobook_progress"), list):
                for apr in bundle["audiobook_progress"][:200]:
                    if not isinstance(apr, dict):
                        continue
                    buid = str(apr.get("book_uid") or "").strip()[:220]
                    btitle = str(apr.get("book_title") or "").strip()[:235]
                    pid = prof_slug_to_id.get(str(apr.get("profile_slug") or "felles")) or prof_slug_to_id.get("felles")
                    if not buid or not btitle or not pid:
                        continue
                    skind = str(apr.get("source_kind") or "local").strip().lower()
                    if skind not in {"local", "nas"}:
                        skind = "local"
                    spd = max(0.5, min(2.5, round(float(apr.get("playback_speed") or 1.0), 2)))
                    cur.execute(
                        """
                        INSERT INTO audiobook_progress (
                            profile_id, book_uid, book_title, author, narrator, source_kind,
                            rel_path, chapter_index, chapter_title, file_rel_path,
                            file_position_sec, book_position_sec, book_duration_sec,
                            playback_speed, completed, updated_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
                        ON CONFLICT (profile_id, book_uid) DO UPDATE SET
                            book_position_sec = GREATEST(audiobook_progress.book_position_sec, EXCLUDED.book_position_sec),
                            file_position_sec = CASE
                                WHEN EXCLUDED.book_position_sec >= audiobook_progress.book_position_sec THEN EXCLUDED.file_position_sec
                                ELSE audiobook_progress.file_position_sec
                            END,
                            chapter_index = CASE
                                WHEN EXCLUDED.book_position_sec >= audiobook_progress.book_position_sec THEN EXCLUDED.chapter_index
                                ELSE audiobook_progress.chapter_index
                            END,
                            playback_speed = EXCLUDED.playback_speed,
                            completed = EXCLUDED.completed
                        """,
                        (
                            pid,
                            buid,
                            btitle,
                            str(apr.get("author") or "")[:175],
                            str(apr.get("narrator") or "")[:175],
                            skind,
                            str(apr.get("rel_path") or "")[:500],
                            max(0, int(apr.get("chapter_index") or 0)),
                            str(apr.get("chapter_title") or "")[:235],
                            str(apr.get("file_rel_path") or "")[:500],
                            max(0, int(apr.get("file_position_sec") or 0)),
                            max(0, int(apr.get("book_position_sec") or 0)),
                            max(0, int(apr.get("book_duration_sec") or 0)),
                            spd,
                            bool(apr.get("completed", False)),
                        ),
                    )
                    counts["audiobooks"] += 1

    conn.commit()

    if "dsp_eq" in cats and isinstance(bundle.get("dsp_eq"), dict):
        eq_res = hostd_rpc({"cmd": "eq_import", "dsp_eq": bundle["dsp_eq"]})
        if eq_res.get("ok"):
            counts["dsp_eq"] = 1

    try:
        sync_schedules_to_hostd()
    except Exception:
        pass

    return counts
