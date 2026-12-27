"""Åpne LAN-endepunkter for avspilling, SSE-push, rom-scener, podkaster, bibliotek og DSP (CSRF-beskyttet)."""

from __future__ import annotations

import collections
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import stat
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Generator
from pathlib import Path
from typing import Any

from flask import Blueprint, Response, current_app, jsonify, request, send_file, session, stream_with_context
from werkzeug.security import check_password_hash

from app.auth import (
    admin_required,
    extract_verified_cast_token,
    format_wait_duration_nb,
    get_admin_access_lockout,
    get_csrf_token,
    get_ip_pin_stripe_lock,
    get_room_pin_lockout,
    is_admin_authenticated,
    is_ip_rate_limited,
    issue_cast_session_token,
    issue_media_stream_token,
    lan_media_stream_required,
    lan_session_required,
    log_audit_event,
)
from app.db import get_db_conn
from app.hostd_client import hostd_rpc, sync_schedules_to_hostd
from app.services.backup_sync import import_backup_bundle
from app.services.country_packs import get_active_radio_country
from app.services.fleet_discovery import (
    call_peer_json,
    get_or_create_fleet_identity,
    resolve_and_validate_lan_peer,
    save_fleet_config,
    verify_incoming_fleet_request,
)
from app.services.live_metadata import enrich_live_playback_metadata
from app.services.podcasts import (
    fetch_feed_episodes,
    fetch_nrk_preview_episodes,
    fetch_popular_nrk_podcasts,
    resolve_nrk_episode_audio_url,
    resolve_podcast_audio_url,
    search_apple_podcasts,
    search_nrk_podcasts,
)
from app.services.radio_catalog import create_or_cache_station_logo
from app.validators import (
    MAC_RE,
    SINK_ID_RE,
    SLUG_RE,
    ValidationError,
    _SafeRedirectHandler,
    resolve_contained_path,
    safe_fetch_bytes,
    slugify_name,
    validate_public_stream_url,
)

player_api_bp = Blueprint("player_api", __name__, url_prefix="/api/player")

ALLOWED_DSP_PROFILES = {"flat", "warm", "voice", "action", "night", "bass", "custom"}
_NRK_SERIES_RE = re.compile(r"^[a-zA-Z0-9_-]{2,95}$")
_ARTWORK_CACHE_LOCK = threading.Lock()
_ARTWORK_CACHE: collections.OrderedDict[str, tuple[float, bytes, str]] = collections.OrderedDict()


def _is_allowed_podcast_artwork_url(raw_url: str) -> bool:
    u = (raw_url or "").strip()
    if not u.startswith("https://") or len(u) > 700:
        return False
    try:
        host = (urllib.parse.urlparse(u).hostname or "").strip().lower().rstrip(".")
    except ValueError:
        return False
    return host == "gfx.nrk.no" or host.endswith(".mzstatic.com")


def _local_artwork_proxy_url(raw_url: str) -> str:
    u = (raw_url or "").strip()
    if not _is_allowed_podcast_artwork_url(u):
        return ""
    return f"/api/player/podcasts/artwork?u={urllib.parse.quote(u, safe='')}"


def _persist_podcast_progress_if_playing(status: dict[str, Any]) -> None:
    if status.get("source") != "podcast" or not status.get("playing"):
        return
    pod = status.get("podcast")
    if not isinstance(pod, dict) or not pod.get("episode_uid"):
        return
    pos = max(0, int(status.get("media_position_sec") or 0))
    dur = max(0, int(status.get("media_duration_sec") or 0))
    if pos < 5:
        return
    completed = bool(dur > 60 and pos >= (dur - 20))
    try:
        with get_db_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO podcast_progress (
                        episode_uid, feed_id, episode_title, feed_title,
                        audio_url, position_sec, duration_sec, completed, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW())
                    ON CONFLICT (episode_uid) DO UPDATE SET
                        position_sec = EXCLUDED.position_sec,
                        duration_sec = GREATEST(podcast_progress.duration_sec, EXCLUDED.duration_sec),
                        completed = EXCLUDED.completed,
                        updated_at = NOW()
                    """,
                    (
                        str(pod["episode_uid"])[:200],
                        pod.get("feed_id"),
                        str(pod.get("episode_title") or "Episode")[:240],
                        str(pod.get("feed_title") or "Podkast")[:180],
                        str(pod.get("audio_url") or "")[:1000],
                        pos,
                        dur,
                        completed,
                    ),
                )
            conn.commit()
    except Exception:
        pass


def _persist_audiobook_progress_if_needed(status: dict[str, Any]) -> None:
    from app.services.audiobooks import push_audiobook_sync_to_peers_async, resolve_profile, upsert_audiobook_progress

    ab = status.get("audiobook") if (status.get("source") == "audiobook" and status.get("playing")) else None
    stopped_ab = status.get("last_stopped_audiobook")
    target_ab = ab or (stopped_ab if isinstance(stopped_ab, dict) else None)
    if not isinstance(target_ab, dict) or not target_ab.get("book_uid"):
        return

    b_pos = max(0, int(target_ab.get("book_position_sec") or status.get("media_position_sec") or 0))
    b_dur = max(0, int(target_ab.get("book_duration_sec") or status.get("media_duration_sec") or 0))
    is_stop_event = ab is None and stopped_ab is not None
    if b_pos < 2 and not is_stop_event:
        return

    try:
        with get_db_conn() as conn:
            prof = resolve_profile(conn, target_ab.get("profile_id") or target_ab.get("profile_slug"))
            saved = upsert_audiobook_progress(
                conn,
                profile_id=int(prof["id"]),
                book_uid=str(target_ab["book_uid"]),
                book_title=str(target_ab.get("title") or "Lydbok"),
                author=str(target_ab.get("author") or ""),
                narrator=str(target_ab.get("narrator") or ""),
                cover_filename=str(target_ab.get("cover_id") or ""),
                source_kind=str(target_ab.get("source_kind") or "local"),
                rel_path=str(target_ab.get("rel_path") or ""),
                chapter_index=int(target_ab.get("chapter_index") or 0),
                chapter_title=str(target_ab.get("chapter_title") or ""),
                file_rel_path=str(target_ab.get("file_rel_path") or ""),
                file_position_sec=int(target_ab.get("file_position_sec") or 0),
                book_position_sec=b_pos,
                book_duration_sec=b_dur,
                playback_speed=float(target_ab.get("playback_speed") or 1.0),
                completed=True if target_ab.get("completed") else None,
                mark_paused=is_stop_event,
            )
        if is_stop_event:
            hostd_rpc({"cmd": "audiobook_ack_stopped"}, timeout=2.0)
            status["last_stopped_audiobook"] = None
        push_audiobook_sync_to_peers_async(profile=prof, progress=saved, force=is_stop_event)
    except Exception:
        pass


def _enrich_status(status: dict[str, Any]) -> dict[str, Any]:
    station = status.get("station")
    _persist_podcast_progress_if_playing(status)
    _persist_audiobook_progress_if_needed(status)

    try:
        with get_db_conn() as conn:
            with conn.cursor() as cur:
                if (
                    status.get("source") in {"radio", "alarm"}
                    and isinstance(station, dict)
                    and station.get("slug")
                    and not station.get("stream_url")
                ):
                    cur.execute(
                        "SELECT stream_url, nrk_channel_id FROM stations WHERE slug = %s LIMIT 1",
                        (str(station["slug"])[:80],),
                    )
                    st_row = cur.fetchone()
                    if isinstance(st_row, dict):
                        station["stream_url"] = st_row.get("stream_url") or ""
                        if not station.get("nrk_channel_id") and st_row.get("nrk_channel_id"):
                            station["nrk_channel_id"] = st_row["nrk_channel_id"]

                cur.execute(
                    """
                    SELECT id, name, speakers_json
                    FROM room_presets
                    ORDER BY sort_order ASC, name ASC
                    """
                )
                status["room_presets"] = cur.fetchall()
    except Exception:
        status["room_presets"] = []

    try:
        enrich_live_playback_metadata(status)
    except Exception:
        pass

    if isinstance(status.get("homekit"), dict):
        status["homekit"] = {
            "enabled": status["homekit"].get("enabled", True),
            "paired": status["homekit"].get("paired", False),
        }
    status["ui_theme"] = _read_persisted_ui_theme()
    status["ui_build_id"] = str(current_app.config.get("UI_BUILD_ID") or "")
    if session.get("csrf_token") or is_admin_authenticated() or extract_verified_cast_token():
        status["stream_token"] = issue_media_stream_token()
    return status


_VALID_UI_THEMES = {"nordic", "spatial", "hifi", "roon", "bento"}


def _read_persisted_ui_theme() -> str:
    theme_file = current_app.config["LOGOS_DIR"] / "ui_theme.json"
    try:
        if theme_file.is_file():
            saved = str(json.loads(theme_file.read_text(encoding="utf-8")).get("theme") or "").strip().lower()
            if saved in _VALID_UI_THEMES:
                return saved
    except (OSError, ValueError, AttributeError):
        pass
    return "spatial"


@player_api_bp.post("/theme")
@lan_session_required
def player_set_ui_theme():
    """Lagrer valgt UI-tema (blant de 5 Midio-mockupene) for huset + i klient-cookie."""
    body = request.get_json(silent=True) or {}
    theme = str(body.get("theme") or "").strip().lower()
    if theme not in _VALID_UI_THEMES:
        return jsonify({"ok": False, "error": "Ugyldig tema-ID."}), 400

    logos_dir: Path = current_app.config["LOGOS_DIR"]
    theme_file = logos_dir / "ui_theme.json"
    try:
        logos_dir.mkdir(parents=True, exist_ok=True)
        tmp = theme_file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"theme": theme}), encoding="utf-8")
        os.replace(tmp, theme_file)
    except OSError:
        pass

    resp = jsonify({"ok": True, "theme": theme})
    resp.set_cookie(
        "midio_theme",
        theme,
        max_age=365 * 24 * 3600,
        httponly=False,
        samesite="Lax",
        secure=bool(current_app.config.get("SESSION_COOKIE_SECURE", False)),
        path="/",
    )
    return resp


@player_api_bp.get("/status")
def player_status():
    resp = hostd_rpc({"cmd": "status"})
    csrf_tok = get_csrf_token()
    if not resp.get("ok"):
        return jsonify({
            "ok": False,
            "csrf_token": csrf_tok,
            "error": resp.get("error", "Lydmotor utilgjengelig"),
            "status": {
                "device_name": "Midio",
                "source": "idle",
                "playing": False,
                "volume": 55,
                "muted": False,
                "station": None,
                "track": {"title": "Venter på lydmotor...", "artist": "", "album": "", "artwork_file": ""},
                "sleep_remaining_sec": 0,
            },
        }), 200

    return jsonify({"ok": True, "csrf_token": csrf_tok, "status": _enrich_status(resp["status"])})


@player_api_bp.get("/events")
def player_events_sse():
    """Sanntids Server-Sent Events (SSE) push-strøm med begrenset tilkoblingstid for rotasjon."""

    @stream_with_context
    def event_stream() -> Generator[str, None, None]:
        started = time.time()
        last_rev = 0
        # Hold hver SSE-forbindelse åpen i opptil 55 sek før klientens EventSource ruller videre uten polling-støy
        while (time.time() - started) < 55.0:
            if last_rev == 0:
                resp = hostd_rpc({"cmd": "status"}, timeout=6.5)
            else:
                resp = hostd_rpc(
                    {"cmd": "wait_status", "since_rev": last_rev, "timeout_sec": 12.0, "only_if_changed": True},
                    timeout=15.0,
                )
            if resp.get("ok") and resp.get("unchanged"):
                yield "event: ping\ndata: {}\n\n"
                continue
            if not resp.get("ok") or not isinstance(resp.get("status"), dict):
                yield "event: ping\ndata: {}\n\n"
                time.sleep(3.0)
                continue
            st = _enrich_status(resp["status"])
            last_rev = int(st.get("state_rev") or (last_rev + 1))
            payload = json.dumps({"ok": True, "status": st}, ensure_ascii=False)
            yield f"data: {payload}\n\n"

    headers = {
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
        "Connection": "keep-alive",
    }
    return Response(event_stream(), mimetype="text/event-stream", headers=headers)


@player_api_bp.post("/play")
@lan_session_required
def player_play():
    body = request.get_json(silent=True) or {}
    slug = str(body.get("slug") or "").strip().lower()
    raw_station_id = body.get("station_id")
    station_id: int | None = None
    if raw_station_id is not None and str(raw_station_id).strip() != "":
        try:
            station_id = int(raw_station_id)
        except (TypeError, ValueError):
            station_id = None

    if not SLUG_RE.match(slug) and (station_id is None or station_id <= 0):
        return jsonify({"ok": False, "error": "Ugyldig kanal-ID."}), 400

    with get_db_conn() as conn:
        with conn.cursor() as cur:
            if SLUG_RE.match(slug):
                cur.execute(
                    """
                    SELECT id, slug, name, subtitle, stream_url, category, region,
                           nrk_channel_id, logo_filename, accent_color, codec, bitrate
                    FROM stations
                    WHERE slug = %s AND is_active = TRUE
                    """,
                    (slug,),
                )
            else:
                cur.execute(
                    """
                    SELECT id, slug, name, subtitle, stream_url, category, region,
                           nrk_channel_id, logo_filename, accent_color, codec, bitrate
                    FROM stations
                    WHERE id = %s AND is_active = TRUE
                    """,
                    (station_id,),
                )
            station = cur.fetchone()

    if not station:
        return jsonify({"ok": False, "error": "Fant ikke valgt radiokanal."}), 404

    resp = hostd_rpc({"cmd": "play_station", "station": station})
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke starte avspilling.")}), 502
    return jsonify({"ok": True, "status": _enrich_status(resp.get("status", {}))})


@player_api_bp.post("/favorites/toggle")
@lan_session_required
def player_toggle_favorite():
    """Stjernemerk eller fjern en kanal fra Husets favoritter (uten å slette selve kanalen!)."""
    body = request.get_json(silent=True) or {}
    slug = str(body.get("slug") or "").strip().lower()
    if not SLUG_RE.match(slug):
        return jsonify({"ok": False, "error": "Ugyldig kanal-ID."}), 400

    explicit_fav = body.get("is_favorite")

    with get_db_conn() as conn:
        with conn.cursor() as cur:
            if explicit_fav is None:
                cur.execute(
                    """
                    UPDATE stations
                    SET is_favorite = NOT is_favorite,
                        user_pinned = NOT is_favorite
                    WHERE slug = %s AND is_active = TRUE
                    RETURNING id, slug, name, is_favorite
                    """,
                    (slug,),
                )
            else:
                cur.execute(
                    """
                    UPDATE stations
                    SET is_favorite = %s,
                        user_pinned = %s
                    WHERE slug = %s AND is_active = TRUE
                    RETURNING id, slug, name, is_favorite
                    """,
                    (bool(explicit_fav), bool(explicit_fav), slug),
                )
            updated = cur.fetchone()
            if not updated:
                return jsonify({"ok": False, "error": "Fant ikke kanalen."}), 404

            cur.execute(
                """
                SELECT id, slug, name, subtitle, category, region,
                       logo_filename, accent_color, is_favorite, favorite_order,
                       codec, bitrate, source
                FROM stations
                WHERE is_active = TRUE AND is_favorite = TRUE
                ORDER BY favorite_order ASC, name ASC
                """
            )
            favorites = cur.fetchall()
        conn.commit()

    sync_schedules_to_hostd()
    return jsonify({"ok": True, "station": updated, "favorites": favorites})


@player_api_bp.post("/stop")
@lan_session_required
def player_stop():
    if not is_admin_authenticated():
        tok = str(session.get("cast_token") or "")
        chk = hostd_rpc({"cmd": "tv_check_access", "cast_token": tok})
        if chk.get("ok"):
            src = str(chk.get("source") or "")
            if src == "screencast" and not chk.get("owns_cast"):
                return jsonify({"ok": False, "error": "Kun aktiv presentatør eller Admin kan avslutte pågående skjermdeling."}), 403
            if chk.get("require_pin") and (src in {"video", "miracast"} or chk.get("uxplay_streaming")):
                return jsonify({"ok": False, "error": "Krever Admin for å avbryte aktiv møteromsvisning."}), 403

    session.pop("cast_token", None)
    resp = hostd_rpc({"cmd": "stop"})
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke stoppe avspilling.")}), 502
    return jsonify({"ok": True, "status": _enrich_status(resp.get("status", {}))})


@player_api_bp.post("/volume")
@lan_session_required
def player_volume():
    body = request.get_json(silent=True) or {}
    vol_raw = body.get("volume")
    muted_raw = body.get("muted")

    payload: dict[str, object] = {"cmd": "set_volume"}
    if vol_raw is not None:
        try:
            vol = int(vol_raw)
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "Ugyldig volumverdi."}), 400
        if not 0 <= vol <= 100:
            return jsonify({"ok": False, "error": "Volum må være mellom 0 og 100."}), 400
        payload["volume"] = vol

    if muted_raw is not None:
        payload["muted"] = bool(muted_raw)

    resp = hostd_rpc(payload)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke endre volum.")}), 502
    return jsonify(resp)


@player_api_bp.post("/sleep")
@lan_session_required
def player_sleep():
    body = request.get_json(silent=True) or {}
    mode = str(body.get("mode") or "minutes").strip().lower()
    if mode not in {"minutes", "end_of_chapter"}:
        mode = "minutes"
    try:
        minutes = int(body.get("minutes", 0))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Ugyldig antall minutter."}), 400

    if mode == "minutes" and not 0 <= minutes <= 240:
        return jsonify({"ok": False, "error": "Sleep-timer må være mellom 0 og 240 minutter."}), 400

    resp = hostd_rpc({"cmd": "set_sleep_timer", "minutes": minutes, "mode": mode})
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke oppdatere sleep-timer.")}), 400

    # Automatisk «Før sovetimer»-bokmerke når brukeren aktiverer sovetimer midt i en lydbok
    if mode == "end_of_chapter" or minutes > 0:
        try:
            st_resp = hostd_rpc({"cmd": "status"}, timeout=6.0)
            cur_st = st_resp.get("status") or {}
            cur_ab = cur_st.get("audiobook") if (cur_st.get("source") == "audiobook" and cur_st.get("playing")) else None
            if isinstance(cur_ab, dict) and cur_ab.get("book_uid"):
                from app.services.audiobooks import create_bookmark, resolve_profile

                with get_db_conn() as conn:
                    prof = resolve_profile(conn, cur_ab.get("profile_id") or cur_ab.get("profile_slug"))
                    label = "🌙 Startet sovetimer (ved kapittelslutt)" if mode == "end_of_chapter" else f"🌙 Startet sovetimer ({minutes} min)"
                    create_bookmark(
                        conn,
                        profile_id=int(prof["id"]),
                        book_uid=str(cur_ab["book_uid"]),
                        book_position_sec=max(0, int(cur_ab.get("book_position_sec") or 0)),
                        chapter_index=max(0, int(cur_ab.get("chapter_index") or 0)),
                        chapter_title=str(cur_ab.get("chapter_title") or ""),
                        note=label,
                        kind="sleep_guard",
                    )
        except Exception:
            pass

    return jsonify(resp)


@player_api_bp.post("/speakers")
@lan_session_required
def player_update_speaker():
    body = request.get_json(silent=True) or {}
    speaker_id = str(body.get("speaker_id") or "").strip()
    if not SINK_ID_RE.match(speaker_id):
        return jsonify({"ok": False, "error": "Ugyldig høyttaler-ID."}), 400

    payload: dict[str, object] = {"cmd": "airplay_speaker_set", "speaker_id": speaker_id}
    if "selected" in body and body["selected"] is not None:
        payload["selected"] = bool(body["selected"])
    if "volume" in body and body["volume"] is not None:
        try:
            vol = int(body["volume"])
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "Ugyldig høyttalervolum."}), 400
        if not 0 <= vol <= 100:
            return jsonify({"ok": False, "error": "Volum må være mellom 0 og 100."}), 400
        payload["volume"] = vol
    if "linked_room_id" in body and body["linked_room_id"] is not None:
        l_id = str(body.get("linked_room_id") or "").strip()
        if l_id and not SINK_ID_RE.match(l_id):
            return jsonify({"ok": False, "error": "Ugyldig rom-ID."}), 400
        payload["linked_room_id"] = l_id
        payload["linked_room_name"] = str(body.get("linked_room_name") or "").strip()[:80]

    resp = hostd_rpc(payload, timeout=22.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke oppdatere høyttaler.")}), 502
    if isinstance(resp.get("status"), dict):
        resp["status"] = _enrich_status(resp["status"])
    return jsonify(resp)


@player_api_bp.post("/audio-sync")
@lan_session_required
def player_set_audio_sync():
    """Finjusterer millisekund-forsinkelse mellom HDMI TV, Bluetooth og AirPlay 2."""
    body = request.get_json(silent=True) or {}
    payload: dict[str, object] = {"cmd": "set_audio_sync"}
    if body.get("reset"):
        payload["reset"] = True

    bounds = {
        "airplay_delay_ms": (500, 4000),
        "airplay_trim_ms": (-800, 800),
        "bt_latency_ms": (0, 800),
        "hdmi_latency_ms": (0, 800),
    }
    for key, (lo, hi) in bounds.items():
        if key in body and body[key] is not None:
            try:
                val = int(body[key])
            except (TypeError, ValueError):
                return jsonify({"ok": False, "error": f"Ugyldig verdi for {key}."}), 400
            if not (lo <= val <= hi):
                return jsonify({"ok": False, "error": f"{key} må være mellom {lo} og {hi} ms."}), 400
            payload[key] = val

    resp = hostd_rpc(payload, timeout=6.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke oppdatere lydsynk.")}), 502
    if isinstance(resp.get("status"), dict):
        resp["status"] = _enrich_status(resp["status"])
    return jsonify(resp)


@player_api_bp.post("/audio-sync/calibrate/start")
@lan_session_required
def player_audio_sync_cal_start():
    """Starter akustisk mikrofonsynk (chirp-strøm gjennom aktiv multirom-lydkjede)."""
    body = request.get_json(silent=True) or {}
    target = str(body.get("target") or "auto").strip().lower()
    if target not in {"auto", "hdmi", "bt"}:
        return jsonify({"ok": False, "error": "Ugyldig kalibreringsmål."}), 400

    payload: dict[str, object] = {"cmd": "sync_cal_start", "target": target}
    if "delay_ms" in body and body["delay_ms"] is not None:
        try:
            d_val = int(round(float(body["delay_ms"])))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "Ugyldig startforsinkelse."}), 400
        if not (-400 <= d_val <= 2000):
            return jsonify({"ok": False, "error": "Startforsinkelse utenfor gyldig område."}), 400
        payload["delay_ms"] = d_val

    resp = hostd_rpc(payload, timeout=14.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke starte mikrofonsynk.")}), 400
    return jsonify(resp)


@player_api_bp.post("/audio-sync/calibrate/step")
@lan_session_required
def player_audio_sync_cal_step():
    """Flytter midlertidig lokal loopback-forsinkelse under pågående mikrofonsynk."""
    body = request.get_json(silent=True) or {}
    if "delay_ms" not in body or body["delay_ms"] is None:
        return jsonify({"ok": False, "error": "Mangler delay_ms."}), 400
    try:
        d_val = int(round(float(body["delay_ms"])))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Ugyldig delay_ms."}), 400
    if not (-400 <= d_val <= 2000):
        return jsonify({"ok": False, "error": "delay_ms utenfor gyldig område (-400..2000)."}), 400

    resp = hostd_rpc({"cmd": "sync_cal_step", "delay_ms": d_val}, timeout=8.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke oppdatere kalibreringssteg.")}), 400
    return jsonify(resp)


@player_api_bp.post("/audio-sync/calibrate/finish")
@lan_session_required
def player_audio_sync_cal_finish():
    """Avslutter mikrofonsynk og lagrer eventuelt målt forsinkelse permanent."""
    body = request.get_json(silent=True) or {}
    apply_flag = bool(body.get("apply", False))
    payload: dict[str, object] = {"cmd": "sync_cal_finish", "apply": apply_flag}
    if apply_flag and body.get("measured_delay_ms") is not None:
        try:
            m_val = int(round(float(body["measured_delay_ms"])))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "Ugyldig measured_delay_ms."}), 400
        if not (-800 <= m_val <= 2000):
            return jsonify({"ok": False, "error": "Målt forsinkelse utenfor gyldig område."}), 400
        payload["measured_delay_ms"] = m_val

    resp = hostd_rpc(payload, timeout=12.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke avslutte mikrofonsynk.")}), 502
    if isinstance(resp.get("status"), dict):
        resp["status"] = _enrich_status(resp["status"])
    return jsonify(resp)


@player_api_bp.post("/bluetooth/scan")
@lan_session_required
def player_scan_bluetooth_speakers():
    resp = hostd_rpc({"cmd": "bt_speakers_scan", "duration_sec": 7}, timeout=30.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke søke etter Bluetooth-høyttalere.")}), 502
    return jsonify(resp)


@player_api_bp.post("/bluetooth/pair")
@lan_session_required
def player_pair_bluetooth_speaker():
    body = request.get_json(silent=True) or {}
    mac = str(body.get("mac") or "").strip().upper()
    if not MAC_RE.match(mac):
        return jsonify({"ok": False, "error": "Ugyldig Bluetooth MAC-adresse."}), 400
    name = str(body.get("name") or "").strip()[:80]
    linked_room_id = str(body.get("linked_room_id") or "").strip()
    if linked_room_id and not SINK_ID_RE.match(linked_room_id):
        return jsonify({"ok": False, "error": "Ugyldig rom-ID."}), 400
    linked_room_name = str(body.get("linked_room_name") or "").strip()[:80]

    resp = hostd_rpc(
        {
            "cmd": "bt_speaker_pair",
            "mac": mac,
            "name": name,
            "linked_room_id": linked_room_id,
            "linked_room_name": linked_room_name,
        },
        timeout=35.0,
    )
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke koble til Bluetooth-høyttaler.")}), 502
    if isinstance(resp.get("status"), dict):
        resp["status"] = _enrich_status(resp["status"])
    return jsonify(resp)


@player_api_bp.delete("/bluetooth/<speaker_id>")
@lan_session_required
def player_remove_bluetooth_speaker(speaker_id: str):
    sid = (speaker_id or "").strip()
    if not SINK_ID_RE.match(sid) or not sid.lower().startswith("bt_"):
        return jsonify({"ok": False, "error": "Ugyldig Bluetooth-høyttaler-ID."}), 400
    resp = hostd_rpc({"cmd": "bt_speaker_remove", "speaker_id": sid}, timeout=12.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke fjerne Bluetooth-høyttaler.")}), 502
    if isinstance(resp.get("status"), dict):
        resp["status"] = _enrich_status(resp["status"])
    return jsonify(resp)


# --- 1. Ett-klikks Rom-grupper / Scener ---
@player_api_bp.post("/presets/apply")
@lan_session_required
def player_apply_room_preset():
    body = request.get_json(silent=True) or {}
    try:
        preset_id = int(body.get("preset_id", 0))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Ugyldig rom-scene-ID."}), 400

    if preset_id == 0:
        speakers_list: list[dict[str, Any]] = []
    else:
        with get_db_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT speakers_json FROM room_presets WHERE id = %s", (preset_id,))
                row = cur.fetchone()
        if not row:
            return jsonify({"ok": False, "error": "Fant ikke rom-scenen."}), 404
        speakers_list = row["speakers_json"] if isinstance(row["speakers_json"], list) else []

    resp = hostd_rpc({"cmd": "apply_room_preset", "speakers": speakers_list}, timeout=22.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": "Kunne ikke aktivere rom-scene."}), 502
    if isinstance(resp.get("status"), dict):
        resp["status"] = _enrich_status(resp["status"])
    return jsonify(resp)


@player_api_bp.post("/presets/save")
@lan_session_required
def player_save_room_preset():
    body = request.get_json(silent=True) or {}
    name = str(body.get("name") or "").strip()
    if len(name) < 2 or len(name) > 60:
        return jsonify({"ok": False, "error": "Scenenavn må være mellom 2 og 60 tegn."}), 400

    st_resp = hostd_rpc({"cmd": "status"})
    speakers = st_resp.get("status", {}).get("airplay_speakers", []) if st_resp.get("ok") else []
    selected = [
        {"speaker_id": str(s["id"]), "name": str(s["name"]), "volume": int(s["volume"]), "type": str(s.get("type") or "AirPlay 2")}
        for s in speakers
        if isinstance(s, dict) and s.get("selected") and s.get("type") in {"AirPlay 2", "Bluetooth"}
    ]
    if not selected:
        return jsonify({"ok": False, "error": "Huk av minst ett rom eller en Bluetooth-høyttaler før du lagrer en scene."}), 400

    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM room_presets")
            if int((cur.fetchone() or {}).get("cnt", 0)) >= 16:
                return jsonify({"ok": False, "error": "Maks 16 rom-scener er lagret. Slett en gammel først."}), 400

            cur.execute(
                """
                INSERT INTO room_presets (name, speakers_json)
                VALUES (%s, %s::jsonb)
                ON CONFLICT (name) DO UPDATE SET
                    speakers_json = EXCLUDED.speakers_json
                RETURNING id, name, speakers_json
                """,
                (name, json.dumps(selected, ensure_ascii=False)),
            )
            saved = cur.fetchone()
        conn.commit()

    return jsonify({"ok": True, "preset": saved}), 201


@player_api_bp.delete("/presets/<int:preset_id>")
@lan_session_required
def player_delete_room_preset(preset_id: int):
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM room_presets WHERE id = %s RETURNING id", (preset_id,))
            deleted = cur.fetchone()
        conn.commit()
    if not deleted:
        return jsonify({"ok": False, "error": "Fant ikke rom-scenen."}), 404
    return jsonify({"ok": True})


# --- 2. Norske Podkaster & Fortsett der du slapp ---
@player_api_bp.get("/podcasts")
def player_list_podcasts():
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, slug, title, author, description, feed_type,
                       nrk_series_id, logo_filename, accent_color
                FROM podcast_feeds
                WHERE is_active = TRUE
                ORDER BY sort_order ASC, title ASC
                """
            )
            feeds = cur.fetchall()

            cur.execute(
                """
                SELECT p.episode_uid, p.feed_id, p.episode_title, p.feed_title,
                       p.audio_url, p.position_sec, p.duration_sec, p.completed,
                       f.slug AS feed_slug, f.logo_filename
                FROM podcast_progress p
                LEFT JOIN podcast_feeds f ON f.id = p.feed_id
                WHERE p.completed = FALSE AND p.position_sec >= 10
                ORDER BY p.updated_at DESC
                LIMIT 6
                """
            )
            continue_listening = cur.fetchall()

    return jsonify({"ok": True, "feeds": feeds, "continue_listening": continue_listening})


@player_api_bp.post("/podcasts/progress/delete")
@lan_session_required
def player_delete_podcast_progress():
    """Fjerner én påbegynt podkastepisode (eller tømmer hele «Fortsett»-listen) fra podcast_progress."""
    body = request.get_json(silent=True) or {}
    clear_all = bool(body.get("clear_all"))
    episode_uid = str(body.get("episode_uid") or "").strip()[:200]

    if not clear_all and not episode_uid:
        return jsonify({"ok": False, "error": "Mangler episode-ID."}), 400

    # Stopp avspilling først dersom brukeren fjerner episoden som spilles akkurat nå, slik at den ikke lagres på nytt
    st_resp = hostd_rpc({"cmd": "status"})
    cur_st = st_resp.get("status") if isinstance(st_resp, dict) else None
    stopped_status = None
    if isinstance(cur_st, dict) and cur_st.get("source") == "podcast" and cur_st.get("playing"):
        active_uid = str((cur_st.get("podcast") or {}).get("episode_uid") or "").strip()
        if clear_all or (active_uid and active_uid == episode_uid):
            stop_res = hostd_rpc({"cmd": "stop"})
            if isinstance(stop_res, dict) and isinstance(stop_res.get("status"), dict):
                stopped_status = stop_res["status"]

    with get_db_conn() as conn:
        with conn.cursor() as cur:
            if clear_all:
                cur.execute("DELETE FROM podcast_progress WHERE completed = FALSE")
            else:
                cur.execute("DELETE FROM podcast_progress WHERE episode_uid = %s", (episode_uid,))

            cur.execute(
                """
                SELECT p.episode_uid, p.feed_id, p.episode_title, p.feed_title,
                       p.audio_url, p.position_sec, p.duration_sec, p.completed,
                       f.slug AS feed_slug, f.logo_filename
                FROM podcast_progress p
                LEFT JOIN podcast_feeds f ON f.id = p.feed_id
                WHERE p.completed = FALSE AND p.position_sec >= 10
                ORDER BY p.updated_at DESC
                LIMIT 6
                """
            )
            continue_listening = cur.fetchall()
        conn.commit()

    out: dict[str, Any] = {"ok": True, "continue_listening": continue_listening}
    if stopped_status is not None:
        out["status"] = _enrich_status(stopped_status)
    return jsonify(out)


@player_api_bp.get("/podcasts/artwork")
def player_podcast_artwork_proxy():
    """Sikker, allowlistet miniatyrbilde-proxy (kun gfx.nrk.no og *.mzstatic.com) slik at streng img-src 'self' CSP overholdes 100 %."""
    raw_u = str(request.args.get("u") or "").strip()
    if not _is_allowed_podcast_artwork_url(raw_u):
        return Response(b"", status=404)

    now = time.time()
    with _ARTWORK_CACHE_LOCK:
        hit = _ARTWORK_CACHE.get(raw_u)
        if hit and hit[0] > now:
            _ARTWORK_CACHE.move_to_end(raw_u)
            return Response(
                hit[1],
                mimetype=hit[2],
                headers={"Cache-Control": "public, max-age=86400"},
            )

    try:
        raw_bytes, _ct = safe_fetch_bytes(raw_u, timeout=4.5, max_bytes=450_000)
    except Exception:
        return Response(b"", status=404)

    if raw_bytes.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        return Response(b"", status=404)

    with _ARTWORK_CACHE_LOCK:
        _ARTWORK_CACHE[raw_u] = (now + 3600.0, raw_bytes, mime)
        while len(_ARTWORK_CACHE) > 72:
            _ARTWORK_CACHE.popitem(last=False)

    return Response(raw_bytes, mimetype=mime, headers={"Cache-Control": "public, max-age=86400"})


@player_api_bp.get("/podcasts/nrk-popular")
def player_nrk_popular_podcasts():
    """Returnerer populære NRK-podkaster for hurtig utforskning i Podkast-fanen."""
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, nrk_series_id FROM podcast_feeds WHERE is_active = TRUE AND nrk_series_id <> ''")
            existing_nrk: dict[str, int] = {}
            for r in cur.fetchall():
                sid = str(r["nrk_series_id"]).strip().lower()
                existing_nrk[sid] = int(r["id"])
                if sid.startswith("series:"):
                    existing_nrk[sid.split(":", 1)[1]] = int(r["id"])

    popular = fetch_popular_nrk_podcasts()
    for item in popular:
        sid = str(item.get("nrk_series_id") or "").strip().lower()
        item["saved_feed_id"] = existing_nrk.get(sid, 0)
        item["local_artwork_url"] = _local_artwork_proxy_url(str(item.get("artwork_url") or ""))
    return jsonify({"ok": True, "popular": popular})


@player_api_bp.get("/podcasts/nrk-preview/<series_id>")
def player_nrk_preview_series(series_id: str):
    """Forhåndsviser episoder i en NRK-podkast eller NRK-serie direkte fra søk uten å måtte abonnere først."""
    sid = (series_id or "").strip().lower()
    if not _NRK_SERIES_RE.match(sid):
        return jsonify({"ok": False, "error": "Ugyldig NRK-serie-ID."}), 400
    nrk_kind = str(request.args.get("kind") or "podcast").strip().lower()
    if nrk_kind not in {"podcast", "series", "auto"}:
        nrk_kind = "podcast"

    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT episode_uid, position_sec, duration_sec, completed
                FROM podcast_progress
                WHERE episode_uid LIKE %s
                """,
                (f"nrk:{sid}:%",),
            )
            prog_rows = {r["episode_uid"]: r for r in cur.fetchall()}

    try:
        episodes = fetch_nrk_preview_episodes(sid, nrk_kind=nrk_kind, progress_map=prog_rows)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502

    return jsonify({"ok": True, "series_id": sid, "nrk_kind": nrk_kind, "episodes": episodes})


@player_api_bp.get("/podcasts/search")
def player_unified_podcast_search():
    """Samlet søk i NRK Radio/Podkast (psapi.nrk.no: serier + enkeltepisoder) og Apple Podcasts."""
    q = str(request.args.get("q") or "").strip()
    source = str(request.args.get("source") or "all").strip().lower()
    if source not in {"all", "nrk", "apple"}:
        source = "all"
    if len(q) < 2:
        return jsonify({"ok": True, "series": [], "episodes": [], "source": source})

    # Direkte innlimt lenke rutes automatisk til riktig katalog
    low_q = q.lower()
    if "radio.nrk.no/" in low_q:
        source = "nrk"
    elif "podcasts.apple.com/" in low_q:
        source = "apple"

    with get_db_conn() as conn:
        active_country = get_active_radio_country(conn)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, feed_type, nrk_series_id, rss_url FROM podcast_feeds WHERE is_active = TRUE"
            )
            existing_rss: dict[str, int] = {}
            existing_nrk: dict[str, int] = {}
            for r in cur.fetchall():
                fid = int(r["id"])
                if r.get("rss_url"):
                    existing_rss[str(r["rss_url"]).strip()] = fid
                if r.get("nrk_series_id"):
                    ns = str(r["nrk_series_id"]).strip().lower()
                    existing_nrk[ns] = fid
                    if ns.startswith("series:"):
                        existing_nrk[ns.split(":", 1)[1]] = fid

    requested_country = str(request.args.get("country") or active_country).strip().upper()
    nrk_series: list[dict[str, Any]] = []
    nrk_episodes: list[dict[str, Any]] = []
    apple_series: list[dict[str, Any]] = []
    errors: list[str] = []

    if source in {"all", "nrk"}:
        try:
            nrk_data = search_nrk_podcasts(q, limit=14)
            nrk_series = nrk_data.get("series", [])
            nrk_episodes = nrk_data.get("episodes", [])
        except ValidationError as exc:
            errors.append(str(exc))

    if source in {"all", "apple"}:
        try:
            apple_series = search_apple_podcasts(q, country=requested_country, limit=14)
        except ValidationError as exc:
            errors.append(str(exc))

    if not nrk_series and not nrk_episodes and not apple_series and errors:
        return jsonify({"ok": False, "error": errors[0]}), 502

    for item in nrk_series:
        sid = str(item.get("nrk_series_id") or "").strip().lower()
        item["source"] = "nrk"
        item["saved_feed_id"] = existing_nrk.get(sid, 0)
        item["local_artwork_url"] = _local_artwork_proxy_url(str(item.get("artwork_url") or ""))

    for ep in nrk_episodes:
        ep["source"] = "nrk"
        ep["local_artwork_url"] = _local_artwork_proxy_url(str(ep.get("artwork_url") or ""))

    # Filtrer bort duplikate NRK-serier fra Apple-treff når både NRK og Apple søkes samtidig
    nrk_titles_norm = {re.sub(r"\W+", "", str(s.get("title") or "").lower()) for s in nrk_series}
    filtered_apple: list[dict[str, Any]] = []
    for item in apple_series:
        item["source"] = "apple"
        item["saved_feed_id"] = existing_rss.get(str(item.get("rss_url") or "").strip(), 0)
        item["local_artwork_url"] = _local_artwork_proxy_url(str(item.get("artwork_url") or ""))
        tnorm = re.sub(r"\W+", "", str(item.get("title") or "").lower())
        if source == "all" and tnorm and tnorm in nrk_titles_norm and "nrk" in str(item.get("author") or "").lower():
            continue
        filtered_apple.append(item)

    merged_series = nrk_series + filtered_apple
    return jsonify({
        "ok": True,
        "source": source,
        "country": requested_country,
        "series": merged_series,
        "episodes": nrk_episodes,
    })


@player_api_bp.get("/podcasts/apple-search")
def player_apple_podcast_search():
    """Søker direkte i Apple Podcasts-katalogen i aktivt radioland (eller slår opp Apple Podcasts-lenke fra iPhone)."""
    q = str(request.args.get("q") or "").strip()
    if len(q) < 2:
        return jsonify({"ok": True, "results": []})

    with get_db_conn() as conn:
        active_country = get_active_radio_country(conn)
        with conn.cursor() as cur:
            cur.execute("SELECT id, rss_url FROM podcast_feeds WHERE is_active = TRUE AND rss_url <> ''")
            existing = {str(r["rss_url"]).strip(): int(r["id"]) for r in cur.fetchall()}

    requested_country = str(request.args.get("country") or active_country).strip().upper()
    try:
        results = search_apple_podcasts(q, country=requested_country, limit=16)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502

    for item in results:
        item["saved_feed_id"] = existing.get(item["rss_url"], 0)
        item["local_artwork_url"] = _local_artwork_proxy_url(str(item.get("artwork_url") or ""))

    return jsonify({"ok": True, "results": results, "country": requested_country})


@player_api_bp.post("/podcasts/subscribe")
@lan_session_required
def player_subscribe_podcast():
    """Legger til en podkast fra NRK Radio/Podkast eller Apple Podcasts (med lokalt cachet coverbilde) i Midio."""
    body = request.get_json(silent=True) or {}
    raw_nrk_sid = str(body.get("nrk_series_id") or "").strip().lower()
    feed_type = str(body.get("feed_type") or ("nrk" if raw_nrk_sid else "rss")).strip().lower()
    if feed_type not in {"nrk", "rss"}:
        return jsonify({"ok": False, "error": "Ugyldig podkastkilde."}), 400

    title = str(body.get("title") or "").strip()[:160]
    default_author = "NRK" if feed_type == "nrk" else "Apple Podcasts"
    author = str(body.get("author") or default_author).strip()[:120] or default_author
    description = str(body.get("description") or body.get("genre") or default_author).strip()[:240]
    artwork_url = str(body.get("artwork_url") or "").strip()[:600]

    if len(title) < 2:
        return jsonify({"ok": False, "error": "Podkasttittel mangler."}), 400

    stored_nrk_sid = ""
    validated_rss = ""
    accent_color = "#38bdf8" if feed_type == "nrk" else "#a855f7"

    if feed_type == "nrk":
        clean_sid = raw_nrk_sid.split(":", 1)[1].strip() if raw_nrk_sid.startswith("series:") else raw_nrk_sid
        if not _NRK_SERIES_RE.match(clean_sid):
            return jsonify({"ok": False, "error": "Ugyldig NRK-serie-ID."}), 400
        nrk_kind = str(body.get("nrk_kind") or ("series" if raw_nrk_sid.startswith("series:") else "podcast")).strip().lower()
        stored_nrk_sid = f"series:{clean_sid}" if nrk_kind == "series" else clean_sid
        slug = f"pod-nrk-{slugify_name(clean_sid)}"[:110]
    else:
        raw_rss = str(body.get("rss_url") or "").strip()
        try:
            validated_rss = validate_public_stream_url(raw_rss)
        except ValidationError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        slug = f"pod-{slugify_name(title)}"[:110]

    logo_filename = create_or_cache_station_logo(
        logos_dir=current_app.config["LOGOS_DIR"],
        slug=slug,
        name=title,
        category="nrk" if feed_type == "nrk" else "custom",
        accent_color=accent_color,
        favicon_url=artwork_url if artwork_url.startswith(("http://", "https://")) else "",
    )

    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM podcast_feeds WHERE is_active = TRUE")
            if int((cur.fetchone() or {}).get("cnt", 0)) >= 80:
                return jsonify({"ok": False, "error": "Maks 80 aktive podkaster nådd. Fjern en gammel først."}), 400

            cur.execute(
                """
                INSERT INTO podcast_feeds (
                    slug, title, author, description, feed_type,
                    nrk_series_id, rss_url, logo_filename, accent_color, sort_order, is_active
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 50, TRUE)
                ON CONFLICT (slug) DO UPDATE SET
                    title = EXCLUDED.title,
                    author = EXCLUDED.author,
                    description = EXCLUDED.description,
                    feed_type = EXCLUDED.feed_type,
                    nrk_series_id = EXCLUDED.nrk_series_id,
                    rss_url = EXCLUDED.rss_url,
                    logo_filename = EXCLUDED.logo_filename,
                    accent_color = EXCLUDED.accent_color,
                    is_active = TRUE
                RETURNING id, slug, title, author, description, feed_type,
                          nrk_series_id, logo_filename, accent_color
                """,
                (slug, title, author, description, feed_type, stored_nrk_sid, validated_rss, logo_filename, accent_color),
            )
            feed = cur.fetchone()
        conn.commit()

    return jsonify({"ok": True, "feed": feed}), 201


@player_api_bp.delete("/podcasts/<int:feed_id>")
@lan_session_required
def player_unsubscribe_podcast(feed_id: int):
    """Slutt å følge en podkast fra podkastoversikten."""
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE podcast_feeds SET is_active = FALSE WHERE id = %s AND is_active = TRUE RETURNING id, title",
                (feed_id,),
            )
            removed = cur.fetchone()
        conn.commit()
    if not removed:
        return jsonify({"ok": False, "error": "Fant ikke podkasten."}), 404
    return jsonify({"ok": True, "removed": removed})


@player_api_bp.get("/podcasts/<int:feed_id>/episodes")
def player_podcast_episodes(feed_id: int):
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, slug, title, author, description, feed_type,
                       nrk_series_id, rss_url, logo_filename
                FROM podcast_feeds
                WHERE id = %s AND is_active = TRUE
                """,
                (feed_id,),
            )
            feed = cur.fetchone()
            if not feed:
                return jsonify({"ok": False, "error": "Fant ikke valgt podkast."}), 404

            cur.execute(
                """
                SELECT episode_uid, position_sec, duration_sec, completed
                FROM podcast_progress
                WHERE feed_id = %s
                """,
                (feed_id,),
            )
            prog_rows = {r["episode_uid"]: r for r in cur.fetchall()}

    try:
        episodes = fetch_feed_episodes(feed, prog_rows)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502

    return jsonify({"ok": True, "feed": feed, "episodes": episodes})


@player_api_bp.post("/podcasts/play")
@lan_session_required
def player_play_podcast():
    body = request.get_json(silent=True) or {}
    try:
        feed_id = int(body.get("feed_id") or 0)
    except (TypeError, ValueError):
        feed_id = 0

    episode_uid = str(body.get("episode_uid") or "").strip()[:200]
    title = str(body.get("title") or "Episode").strip()[:220]
    subtitle = str(body.get("subtitle") or "").strip()[:240]
    nrk_series_id = str(body.get("nrk_series_id") or "").strip()
    nrk_episode_id = str(body.get("nrk_episode_id") or "").strip()
    nrk_kind = str(body.get("nrk_kind") or "auto").strip().lower()
    raw_audio_url = str(body.get("audio_url") or "").strip()
    artwork_url = str(body.get("artwork_url") or "").strip()[:600]
    resume = bool(body.get("resume", True))
    duration_sec = max(0, int(body.get("duration_sec") or 0))

    if not episode_uid and nrk_series_id and nrk_episode_id:
        episode_uid = f"nrk:{nrk_series_id}:{nrk_episode_id}"[:200]
    if not episode_uid:
        return jsonify({"ok": False, "error": "Mangler episode-ID."}), 400

    feed_title = str(body.get("feed_title") or body.get("series_title") or "NRK Podkast").strip()[:180]
    feed_slug = f"pod-direct-{slugify_name(nrk_series_id or feed_title)}"[:80] if nrk_series_id else "pod-oppdatert"
    logo_filename = ""

    start_sec = 0
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            if feed_id > 0:
                cur.execute(
                    "SELECT id, slug, title, logo_filename FROM podcast_feeds WHERE id = %s AND is_active = TRUE",
                    (feed_id,),
                )
                frow = cur.fetchone()
                if frow:
                    feed_title = frow["title"]
                    feed_slug = frow["slug"]
                    logo_filename = frow["logo_filename"]
            elif nrk_series_id:
                cur.execute(
                    """
                    SELECT id, slug, title, logo_filename
                    FROM podcast_feeds
                    WHERE is_active = TRUE AND nrk_series_id IN (%s, %s)
                    LIMIT 1
                    """,
                    (nrk_series_id.lower(), f"series:{nrk_series_id.lower()}"),
                )
                frow = cur.fetchone()
                if frow:
                    feed_id = int(frow["id"])
                    feed_title = frow["title"]
                    feed_slug = frow["slug"]
                    logo_filename = frow["logo_filename"]

            if resume:
                cur.execute(
                    "SELECT position_sec, completed, audio_url FROM podcast_progress WHERE episode_uid = %s",
                    (episode_uid,),
                )
                prow = cur.fetchone()
                if prow and not prow["completed"] and int(prow["position_sec"]) > 5:
                    start_sec = int(prow["position_sec"])
                if prow and not raw_audio_url and prow.get("audio_url"):
                    raw_audio_url = str(prow["audio_url"])

    if not logo_filename:
        logo_filename = create_or_cache_station_logo(
            logos_dir=current_app.config["LOGOS_DIR"],
            slug=feed_slug,
            name=feed_title,
            category="nrk" if nrk_series_id else "custom",
            accent_color="#38bdf8",
            favicon_url=artwork_url if artwork_url.startswith(("http://", "https://")) else "",
        )

    # Gjenopprett NRK serie- og episode-ID fra episode_uid ('nrk:<serie>:<episode>') ved "Fortsett å lytte" når CDN-lenke har utløpt
    if not (nrk_series_id and nrk_episode_id) and episode_uid.startswith("nrk:"):
        uid_parts = episode_uid.split(":", 2)
        if len(uid_parts) == 3 and uid_parts[1].strip() and uid_parts[2].strip():
            nrk_series_id = uid_parts[1].strip()
            nrk_episode_id = uid_parts[2].strip()

    try:
        if nrk_series_id and nrk_episode_id:
            playable_audio_url = resolve_nrk_episode_audio_url(nrk_series_id, nrk_episode_id, nrk_kind=nrk_kind)
            persistent_audio_url = playable_audio_url
        else:
            persistent_audio_url = validate_public_stream_url(raw_audio_url)
            playable_audio_url = resolve_podcast_audio_url(persistent_audio_url)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO podcast_progress (
                    episode_uid, feed_id, episode_title, feed_title,
                    audio_url, position_sec, duration_sec, completed, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, FALSE, NOW())
                ON CONFLICT (episode_uid) DO UPDATE SET
                    audio_url = EXCLUDED.audio_url,
                    updated_at = NOW()
                """,
                (
                    episode_uid,
                    feed_id if feed_id > 0 else None,
                    title,
                    feed_title,
                    persistent_audio_url[:1000],
                    start_sec,
                    duration_sec,
                ),
            )
        conn.commit()

    resp = hostd_rpc({
        "cmd": "play_podcast",
        "episode": {
            "episode_uid": episode_uid,
            "feed_id": feed_id if feed_id > 0 else None,
            "feed_slug": feed_slug,
            "feed_title": feed_title,
            "logo_filename": logo_filename,
            "title": title,
            "subtitle": subtitle,
            "audio_url": playable_audio_url,
            "persistent_url": persistent_audio_url[:1000],
            "start_sec": start_sec,
            "duration_sec": duration_sec,
        },
    })
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke starte podkast.")}), 502
    return jsonify({"ok": True, "resumed_at_sec": start_sec, "status": _enrich_status(resp.get("status", {}))})


@player_api_bp.post("/seek")
@lan_session_required
def player_seek():
    body = request.get_json(silent=True) or {}
    try:
        delta = int(body.get("delta_sec", 0))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Ugyldig spoleverdi."}), 400

    resp = hostd_rpc({"cmd": "seek_media", "delta_sec": delta})
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": "Kunne ikke spole i nåværende kilde."}), 502
    st = _enrich_status(resp.get("status", {}))
    return jsonify({"ok": True, "status": st})


# --- 3. Lokalt FLAC/MP3-musikkbibliotek (OwnTone / NAS / USB & Flerfil-/Mappeopplasting) ---
LIBRARY_MEDIA_ROOT = Path(os.environ.get("MIDIO_OWNTONE_MEDIA_DIR", "/var/lib/midio/owntone-media"))
LIBRARY_MIN_FREE_BYTES = 512 * 1024 * 1024  # Hold alltid minst 512 MB ledig på SD-kortet
UPLOAD_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{6,48}$")
UNSAFE_PATH_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
ALLOWED_LIBRARY_UPLOAD_EXTS = frozenset({
    ".flac", ".mp3", ".m4a", ".wav", ".ogg", ".opus",
    ".aac", ".alac", ".aiff", ".aif", ".ape", ".wv",
    ".dsf", ".dff", ".lrc", ".jpg", ".jpeg", ".png", ".webp",
})
IGNORED_UPLOAD_FILENAMES = frozenset({
    ".ds_store", "thumbs.db", "desktop.ini", "midio_live_bridge",
})


def _library_disk_summary() -> dict[str, float]:
    try:
        if LIBRARY_MEDIA_ROOT.exists():
            usage = shutil.disk_usage(LIBRARY_MEDIA_ROOT)
            return {
                "free_gb": round(usage.free / (1024 ** 3), 1),
                "total_gb": round(usage.total / (1024 ** 3), 1),
                "free_bytes": int(usage.free),
            }
    except OSError:
        pass
    return {"free_gb": 0.0, "total_gb": 0.0, "free_bytes": 0}


def _library_folders_summary(tracks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    counts: collections.Counter[str] = collections.Counter()
    for tr in tracks:
        if not isinstance(tr, dict):
            continue
        fld = str(tr.get("folder") or "").strip()
        if not fld and tr.get("path"):
            hp = str(tr.get("path") or "")
            if hp.startswith("/var/lib/midio/owntone-media/"):
                sub = hp[len("/var/lib/midio/owntone-media/"):]
                if "/" in sub:
                    fld = sub.rsplit("/", 1)[0]
        if fld:
            counts[fld] += 1
    return [{"name": k, "count": counts[k]} for k in sorted(counts.keys(), key=str.lower)]


def _sanitize_library_upload_path(raw_rel_path: str, raw_subfolder: str = "") -> tuple[Path, Path, str]:
    """Validerer og sanerer relativ fil-/mappesti mot path traversal, symlinker og ulovlige filtyper."""
    if not LIBRARY_MEDIA_ROOT.is_dir():
        raise ValidationError("Biblioteksmappen /var/lib/midio/owntone-media er ikke tilgjengelig.")
    media_root = LIBRARY_MEDIA_ROOT.resolve()

    decoded_rel = urllib.parse.unquote(str(raw_rel_path or "")).replace("\\", "/").strip("/")
    decoded_sub = urllib.parse.unquote(str(raw_subfolder or "")).replace("\\", "/").strip("/")
    raw_parts = [p.strip() for p in f"{decoded_sub}/{decoded_rel}".split("/") if p.strip()]
    if not raw_parts:
        raise ValidationError("Mangler filnavn.")
    if len(raw_parts) > 6:
        # Slå sammen ekstra dype undermapper slik at vi maks har 4 mappenivåer + filnavn
        raw_parts = [*raw_parts[:3], " - ".join(raw_parts[3:-1]), raw_parts[-1]]

    clean_parts: list[str] = []
    for idx, part in enumerate(raw_parts):
        if part in {".", ".."} or part.lower() in IGNORED_UPLOAD_FILENAMES or part.startswith("."):
            raise ValidationError("Skjulte systemfiler eller ugyldig mappesti avvist.")
        cleaned = UNSAFE_PATH_CHARS_RE.sub("-", part).strip(" .")
        if not cleaned:
            raise ValidationError("Ugyldig tegn i fil- eller mappenavn.")
        max_len = 140 if idx == len(raw_parts) - 1 else 80
        clean_parts.append(cleaned[:max_len])

    if len(clean_parts) >= 2 and clean_parts[0].upper() == "SMB":
        raise ValidationError("Mappen «SMB» er reservert for skrivebeskyttet nettverksdeling. Velg en annen målmappe for opplasting.")

    filename = clean_parts[-1]
    ext = os.path.splitext(filename)[1].lower()
    if ext not in ALLOWED_LIBRARY_UPLOAD_EXTS:
        raise ValidationError(f"Filtypen «{ext or 'ukjent'}» støttes ikke i musikkbiblioteket.")

    cur_dir = media_root
    for folder_seg in clean_parts[:-1]:
        cur_dir = cur_dir / folder_seg
        if cur_dir.exists() and cur_dir.is_symlink():
            raise ValidationError("Symlinker er ikke tillatt i biblioteksmappen.")

    target_path = cur_dir / filename
    resolved_parent = cur_dir.resolve(strict=False)
    resolved_target = target_path.resolve(strict=False)
    if not resolved_parent.is_relative_to(media_root) or not resolved_target.is_relative_to(media_root):
        raise ValidationError("Ugyldig målsti utenfor musikkbiblioteket.")
    if target_path.exists() and (target_path.is_symlink() or target_path.is_dir()):
        raise ValidationError("Kan ikke overskrive mappe eller symlink.")

    rel_display = "/".join(clean_parts)
    return media_root, target_path, rel_display


@player_api_bp.get("/library")
def player_list_library():
    from app.services.nas_music import load_music_smb_config, public_music_smb_view

    q = str(request.args.get("q") or "").strip()[:100]
    resp = hostd_rpc({"cmd": "library_list", "query": q})
    tracks = resp.get("tracks", []) if resp.get("ok") else []
    smb_mount = resp.get("smb_mount", {}) if resp.get("ok") and isinstance(resp.get("smb_mount"), dict) else {"mounted": False}
    try:
        with get_db_conn() as conn:
            smb_pub = public_music_smb_view(load_music_smb_config(conn), mount_status=smb_mount)
    except Exception:
        smb_pub = public_music_smb_view({})
    smb_pub["mount"] = smb_mount
    return jsonify({
        "ok": True,
        "tracks": tracks,
        "folders": _library_folders_summary(tracks),
        "disk": _library_disk_summary(),
        "smb": smb_pub,
    })


@player_api_bp.post("/library/rescan")
@lan_session_required
def player_rescan_library():
    resp = hostd_rpc({"cmd": "library_rescan"}, timeout=6.0)
    return jsonify({
        "ok": bool(resp.get("ok", True)),
        "media_scan": resp.get("media_scan", {}),
    })


@player_api_bp.post("/library/upload-chunk")
@lan_session_required
def player_upload_library_chunk():
    upload_id = str(request.headers.get("X-Upload-Id") or "").strip()
    if not UPLOAD_ID_RE.match(upload_id):
        return jsonify({"ok": False, "error": "Ugyldig opplastings-ID."}), 400

    raw_rel = str(request.headers.get("X-Rel-Path") or "").strip()
    raw_sub = str(request.headers.get("X-Subfolder") or "").strip()
    try:
        chunk_idx = int(request.headers.get("X-Chunk-Index") or "0")
        total_chunks = int(request.headers.get("X-Total-Chunks") or "1")
        total_size = int(request.headers.get("X-Total-Size") or "0")
        expected_offset = int(request.headers.get("X-Offset") or "0")
    except ValueError:
        return jsonify({"ok": False, "error": "Ugyldig chunk-metadata."}), 400

    if chunk_idx < 0 or total_chunks < 1 or chunk_idx >= total_chunks or total_chunks > 4096:
        return jsonify({"ok": False, "error": "Chunk-indeks utenfor gyldig område."}), 400
    if total_size < 1 or total_size > 4 * 1024 * 1024 * 1024:
        return jsonify({"ok": False, "error": "Filstørrelsen må være mellom 1 byte og 4 GB."}), 400

    try:
        media_root, target_path, rel_display = _sanitize_library_upload_path(raw_rel, raw_sub)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    chunk_bytes = request.get_data(cache=False)
    if not chunk_bytes and total_size > 0:
        return jsonify({"ok": False, "error": "Tom datablokk mottatt."}), 400

    try:
        free_now = shutil.disk_usage(media_root).free
    except OSError:
        return jsonify({"ok": False, "error": "Kunne ikke lese ledig lagringsplass."}), 500
    remaining_needed = max(len(chunk_bytes), total_size - expected_offset)
    if free_now - remaining_needed < LIBRARY_MIN_FREE_BYTES:
        return jsonify({
            "ok": False,
            "error": "Ikke nok ledig lagringsplass på Midio (holder alltid minst 512 MB i reserve).",
        }), 507

    parent_dir = target_path.parent
    try:
        cur_walk = media_root
        for rel_seg in parent_dir.relative_to(media_root).parts:
            cur_walk = cur_walk / rel_seg
            if not cur_walk.exists():
                cur_walk.mkdir(mode=0o777, exist_ok=True)
                try:
                    os.chmod(cur_walk, 0o777)
                except OSError:
                    pass
    except OSError as exc:
        return jsonify({"ok": False, "error": f"Kunne ikke opprette undermappe: {exc}"}), 500

    part_path = parent_dir / f".{target_path.name[:90]}.{upload_id}.midio_part"
    try:
        if chunk_idx == 0:
            with open(part_path, "wb") as fh:
                fh.write(chunk_bytes)
        else:
            if not part_path.is_file():
                return jsonify({"ok": False, "error": "Midlertidig opplastingsfil mangler."}), 409
            cur_len = part_path.stat().st_size
            if cur_len != expected_offset:
                return jsonify({"ok": False, "error": "Uventet filposisjon under chunk-opplasting."}), 409
            with open(part_path, "ab") as fh:
                fh.write(chunk_bytes)

        completed = chunk_idx == (total_chunks - 1)
        if completed:
            final_size = part_path.stat().st_size
            if final_size != total_size:
                part_path.unlink(missing_ok=True)
                return jsonify({"ok": False, "error": "Filstørrelsen stemte ikke etter siste blokk."}), 400
            try:
                os.chmod(part_path, 0o666)
            except OSError:
                pass
            os.replace(part_path, target_path)
    except OSError as exc:
        part_path.unlink(missing_ok=True)
        return jsonify({"ok": False, "error": f"Skrivefeil til biblioteket: {exc}"}), 500

    return jsonify({
        "ok": True,
        "completed": completed,
        "rel_path": rel_display,
        "chunk_index": chunk_idx,
    })


@player_api_bp.post("/library/upload-abort")
@lan_session_required
def player_abort_library_upload():
    body = request.get_json(silent=True) or {}
    upload_id = str(body.get("upload_id") or "").strip()
    if UPLOAD_ID_RE.match(upload_id) and LIBRARY_MEDIA_ROOT.is_dir():
        for p in LIBRARY_MEDIA_ROOT.rglob(f"*.{upload_id}.midio_part"):
            try:
                if not p.is_symlink():
                    p.unlink(missing_ok=True)
            except OSError:
                pass
    return jsonify({"ok": True})


@player_api_bp.post("/library/upload-complete")
@lan_session_required
def player_complete_library_upload():
    hostd_rpc({"cmd": "library_rescan"}, timeout=5.0)
    resp = hostd_rpc({"cmd": "library_list", "query": ""}, timeout=5.0)
    tracks = resp.get("tracks", []) if resp.get("ok") else []
    return jsonify({
        "ok": True,
        "tracks": tracks,
        "folders": _library_folders_summary(tracks),
        "disk": _library_disk_summary(),
    })


@player_api_bp.post("/library/delete")
@lan_session_required
def player_delete_library_track():
    from app.services.nas_music import load_music_smb_config, public_music_smb_view

    body = request.get_json(silent=True) or {}
    path = str(body.get("path") or "").strip()[:500]
    if not path or ".." in path.split("/"):
        return jsonify({"ok": False, "error": "Ugyldig filsti."}), 400
    resp = hostd_rpc({"cmd": "library_delete", "path": path}, timeout=15.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke slette lydfilen.")}), 400
    list_resp = hostd_rpc({"cmd": "library_list", "query": ""}, timeout=6.0)
    tracks = list_resp.get("tracks", []) if list_resp.get("ok") else []
    smb_mount = list_resp.get("smb_mount", {}) if isinstance(list_resp.get("smb_mount"), dict) else {"mounted": False}
    try:
        with get_db_conn() as conn:
            smb_pub = public_music_smb_view(load_music_smb_config(conn), mount_status=smb_mount)
    except Exception:
        smb_pub = public_music_smb_view({})
    smb_pub["mount"] = smb_mount
    return jsonify({
        "ok": True,
        "deleted_name": resp.get("deleted_name", ""),
        "tracks": tracks,
        "folders": _library_folders_summary(tracks),
        "disk": _library_disk_summary(),
        "smb": smb_pub,
    })


@player_api_bp.post("/library/move")
@lan_session_required
def player_move_library_track():
    from app.services.nas_music import load_music_smb_config, public_music_smb_view

    body = request.get_json(silent=True) or {}
    path = str(body.get("path") or "").strip()[:500]
    target_storage = str(body.get("target_storage") or "").strip().lower()
    if not path or ".." in path.split("/") or target_storage not in {"local", "nas"}:
        return jsonify({"ok": False, "error": "Ugyldig filsti eller målplassering."}), 400
    resp = hostd_rpc(
        {"cmd": "library_move", "path": path, "target_storage": target_storage},
        timeout=90.0,
    )
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke flytte lydfilen.")}), 400
    list_resp = hostd_rpc({"cmd": "library_list", "query": ""}, timeout=6.0)
    tracks = list_resp.get("tracks", []) if list_resp.get("ok") else []
    smb_mount = list_resp.get("smb_mount", {}) if isinstance(list_resp.get("smb_mount"), dict) else {"mounted": False}
    try:
        with get_db_conn() as conn:
            smb_pub = public_music_smb_view(load_music_smb_config(conn), mount_status=smb_mount)
    except Exception:
        smb_pub = public_music_smb_view({})
    smb_pub["mount"] = smb_mount
    return jsonify({
        "ok": True,
        "moved_name": resp.get("moved_name", ""),
        "target_storage": target_storage,
        "tracks": tracks,
        "folders": _library_folders_summary(tracks),
        "disk": _library_disk_summary(),
        "smb": smb_pub,
    })


@player_api_bp.post("/library/play")
@lan_session_required
def player_play_library():
    body = request.get_json(silent=True) or {}
    uri = str(body.get("uri") or "").strip()[:200]
    path = str(body.get("path") or "").strip()[:500]
    if not uri:
        return jsonify({"ok": False, "error": "Ugyldig biblioteks-URI."}), 400
    if path and (".." in path or not path.startswith(("/var/lib/midio/owntone-media/", "/app/hostd/assets/"))):
        path = ""

    resp = hostd_rpc({
        "cmd": "play_library_track",
        "track": {
            "uri": uri,
            "path": path,
            "title": str(body.get("title") or "Lydspor")[:200],
            "artist": str(body.get("artist") or "Lokalt Bibliotek")[:160],
            "album": str(body.get("album") or "")[:160],
            "codec": str(body.get("codec") or "FLAC")[:24],
            "duration_sec": max(0, int(body.get("duration_sec") or 0)),
        },
    })
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke spille av lydfil.")}), 502
    return jsonify({"ok": True, "status": _enrich_status(resp.get("status", {}))})


# --- 5. 10-bånds EQ per utgang, Auto-Loudness & DSP-profiler ---
@player_api_bp.post("/dsp")
@lan_session_required
def player_set_dsp():
    body = request.get_json(silent=True) or {}
    profile = str(body.get("profile") or "flat").strip().lower()
    if profile not in ALLOWED_DSP_PROFILES:
        return jsonify({"ok": False, "error": "Ugyldig EQ/DSP-profil."}), 400

    resp = hostd_rpc({"cmd": "set_dsp", "profile": profile})
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": "Kunne ikke aktivere EQ-profil."}), 502

    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO app_settings (key, value_json, updated_at)
                VALUES ('dsp_eq', %s::jsonb, NOW())
                ON CONFLICT (key) DO UPDATE SET
                    value_json = EXCLUDED.value_json,
                    updated_at = NOW()
                """,
                (json.dumps({"profile": profile, "managed_by_eq_engine": True}),),
            )
        conn.commit()
    return jsonify({"ok": True, "dsp": resp.get("dsp")})


@player_api_bp.get("/eq")
def player_get_eq():
    out_key = str(request.args.get("output_key") or "").strip()[:48]
    resp = hostd_rpc({"cmd": "get_eq", "output_key": out_key or None})
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke hente EQ-status.")}), 502
    return jsonify({"ok": True, "dsp": resp.get("dsp")})


@player_api_bp.post("/eq")
@lan_session_required
def player_set_eq():
    """Oppdaterer 10-bånds EQ (-12..+12 dB), hurtigprofil eller automatisk Iso-Loudness for valgt lydutgang."""
    body = request.get_json(silent=True) or {}
    payload: dict[str, Any] = {"cmd": "set_eq"}

    out_key = str(body.get("output_key") or "").strip()[:48]
    if out_key:
        payload["output_key"] = out_key

    if body.get("reset"):
        payload["reset"] = True
    elif body.get("preset"):
        preset = str(body.get("preset") or "").strip().lower()
        if preset not in ALLOWED_DSP_PROFILES:
            return jsonify({"ok": False, "error": "Ugyldig EQ-forhåndsvalg."}), 400
        payload["preset"] = preset
    elif "bands" in body:
        raw_bands = body.get("bands")
        if not isinstance(raw_bands, list) or len(raw_bands) != 10:
            return jsonify({"ok": False, "error": "EQ må inneholde nøyaktig 10 frekvensbånd."}), 400
        clean_bands: list[float] = []
        for val in raw_bands:
            try:
                fval = round(max(-12.0, min(12.0, float(val))), 2)
            except (TypeError, ValueError):
                return jsonify({"ok": False, "error": "Ugyldig dB-verdi i EQ-bånd."}), 400
            clean_bands.append(fval)
        payload["bands"] = clean_bands

    if "loudness_enabled" in body and body["loudness_enabled"] is not None:
        payload["loudness_enabled"] = bool(body["loudness_enabled"])

    resp = hostd_rpc(payload)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke oppdatere equalizer.")}), 502

    dsp_obj = resp.get("dsp") or {}
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO app_settings (key, value_json, updated_at)
                VALUES ('dsp_eq', %s::jsonb, NOW())
                ON CONFLICT (key) DO UPDATE SET
                    value_json = EXCLUDED.value_json,
                    updated_at = NOW()
                """,
                (json.dumps({"profile": dsp_obj.get("profile", "flat"), "managed_by_eq_engine": True}),),
            )
        conn.commit()

    out_resp: dict[str, Any] = {"ok": True, "dsp": dsp_obj}
    if isinstance(resp.get("status"), dict):
        out_resp["status"] = _enrich_status(resp["status"])
    return jsonify(out_resp)


# --- 5b. Midio-flåte på lokalnettet (mDNS, engangs Admin-PIN-paring, Handoff & Volum) ---
def _is_lan_caller_ip(raw_ip: str) -> bool:
    try:
        ip_obj = ipaddress.ip_address((raw_ip or "").strip())
        return bool(ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local)
    except ValueError:
        return False


@player_api_bp.get("/fleet/hello")
def player_fleet_hello():
    """Offentlig lese-endepunkt på privat LAN for flåte-oppdagelse og sanntids «Spiller nå»-kort (ingen hemmeligheter)."""
    if not _is_lan_caller_ip(request.remote_addr or ""):
        return jsonify({"ok": False, "error": "Kun tilgjengelig på lokalnettet."}), 403

    st_resp = hostd_rpc({"cmd": "status"}, timeout=6.0)
    st = st_resp.get("status", {}) if st_resp.get("ok") else {}
    id_info = st.get("device_identity") or {}
    host_short = str(id_info.get("hostname") or socket.gethostname().split(".")[0].strip().lower() or "midio")
    disp_name = str(st.get("device_name") or id_info.get("display_name") or "Midio")

    with get_db_conn() as conn:
        fleet_cfg = get_or_create_fleet_identity(conn, disp_name)

    track = st.get("track") or {}
    station = st.get("station") or {}
    usbip_st = st.get("usbip") or {}
    usbip_pub = {
        "server_enabled": bool(usbip_st.get("server_enabled") and usbip_st.get("daemon_running")),
        "tcp_port": int(usbip_st.get("tcp_port") or 3240),
        "exports": list(usbip_st.get("exported_devices") or []) if (usbip_st.get("server_enabled") and usbip_st.get("daemon_running")) else [],
    }
    nfs_st = st.get("nfs_server") or {}
    nfs_active = bool(nfs_st.get("server_enabled") and nfs_st.get("service_running"))
    nfs_pub = {
        "server_enabled": nfs_active,
        "nfs_port": int(nfs_st.get("nfs_port") or 2049),
        "shares": list(nfs_st.get("active_shares") or []) if nfs_active else [],
    }
    return jsonify({
        "ok": True,
        "service": "midio",
        "fleet_id": fleet_cfg["self_id"],
        "hostname": host_short,
        "hostname_local": f"{host_short}.local",
        "display_name": disp_name,
        "playing": bool(st.get("playing")),
        "source": str(st.get("source") or "idle"),
        "track_title": str(track.get("title") or ""),
        "track_artist": str(track.get("artist") or ""),
        "station_name": str(station.get("name") or ""),
        "volume": int(st.get("volume", 55)),
        "muted": bool(st.get("muted", False)),
        "usbip": usbip_pub,
        "nfs": nfs_pub,
    })


@player_api_bp.get("/fleet")
def player_fleet_overview():
    """Returnerer denne boksens identitet + oppdagede og sammenkoblede Midio-bokser på lokalnettet."""
    if not _is_lan_caller_ip(request.remote_addr or "") and not is_admin_authenticated():
        return jsonify({"ok": False, "error": "Kun tilgjengelig på lokalnettet."}), 403

    force = request.args.get("refresh") == "1"
    disc_resp = hostd_rpc({"cmd": "fleet_discover", "force": force}, timeout=14.0)
    discovered = disc_resp.get("peers", []) if disc_resp.get("ok") else []
    identity = disc_resp.get("identity") or {}
    if not identity:
        id_resp = hostd_rpc({"cmd": "device_identity_get"}, timeout=3.0)
        identity = id_resp.get("identity") or {"hostname": "midio", "hostname_local": "midio.local", "display_name": "Midio"}

    with get_db_conn() as conn:
        fleet_cfg = get_or_create_fleet_identity(conn, str(identity.get("display_name") or "Midio"))
    self_id = str(fleet_cfg["self_id"])
    paired_map: dict[str, dict[str, Any]] = fleet_cfg.get("peers") or {}

    merged: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_hosts: set[str] = set()

    for d in discovered:
        if not isinstance(d, dict):
            continue
        fid = str(d.get("fleet_id") or "").strip()
        h_loc = str(d.get("hostname_local") or "").strip().lower()
        ip_str = str(d.get("ip") or "").strip()
        if fid == self_id:
            continue

        matched_pid = ""
        matched_entry: dict[str, Any] | None = None
        if fid and fid in paired_map:
            matched_pid = fid
            matched_entry = paired_map[fid]
        else:
            for pid, pentry in paired_map.items():
                if h_loc and str(pentry.get("hostname_local") or "").lower() == h_loc:
                    matched_pid = pid
                    matched_entry = pentry
                    break

        if matched_pid:
            seen_ids.add(matched_pid)
        if h_loc:
            seen_hosts.add(h_loc)

        merged.append({
            "peer_id": matched_pid or fid,
            "paired": matched_entry is not None,
            "online": True,
            "ip": ip_str,
            "hostname": str(d.get("hostname") or ""),
            "hostname_local": h_loc or ip_str,
            "display_name": str(d.get("display_name") or (matched_entry or {}).get("display_name") or h_loc),
            "url": f"https://{h_loc or ip_str}",
            "playing": bool(d.get("playing")),
            "source": str(d.get("source") or "idle"),
            "track_title": str(d.get("track_title") or ""),
            "track_artist": str(d.get("track_artist") or ""),
            "station_name": str(d.get("station_name") or ""),
            "volume": int(d.get("volume", 55)),
            "muted": bool(d.get("muted", False)),
        })

    # Inkluder sammenkoblede bokser som ikke dukket opp i mDNS-skannet (sjekk raskt /fleet/hello direkte)
    for pid, pentry in paired_map.items():
        if pid in seen_ids or not isinstance(pentry, dict):
            continue
        h_target = str(pentry.get("host") or pentry.get("hostname_local") or "").strip()
        h_loc = str(pentry.get("hostname_local") or h_target).strip().lower()
        if h_loc in seen_hosts:
            continue
        live: dict[str, Any] = {}
        online = False
        if h_target:
            try:
                hello = call_peer_json(h_target, "/api/player/fleet/hello", method="GET", timeout=1.2)
                if hello.get("ok"):
                    live = hello
                    online = True
            except Exception:
                online = False
        merged.append({
            "peer_id": pid,
            "paired": True,
            "online": online,
            "ip": str(pentry.get("last_ip") or ""),
            "hostname": str(live.get("hostname") or pentry.get("hostname") or ""),
            "hostname_local": str(live.get("hostname_local") or h_loc),
            "display_name": str(live.get("display_name") or pentry.get("display_name") or h_loc),
            "url": f"https://{live.get('hostname_local') or h_loc or h_target}",
            "playing": bool(live.get("playing", False)),
            "source": str(live.get("source") or "idle"),
            "track_title": str(live.get("track_title") or ""),
            "track_artist": str(live.get("track_artist") or ""),
            "station_name": str(live.get("station_name") or ""),
            "volume": int(live.get("volume", 55)),
            "muted": bool(live.get("muted", False)),
        })

    return jsonify({
        "ok": True,
        "self_id": self_id,
        "identity": identity,
        "peers": merged,
    })


@player_api_bp.post("/fleet/pair-accept")
def player_fleet_pair_accept():
    """Mottar engangs paringsforespørsel fra en annen Midio-boks på LAN, verifiserer Admin-PIN og utsteder delt 256-bit HMAC-nøkkel."""
    actor_ip = (request.remote_addr or "0.0.0.0")[:64]
    if not _is_lan_caller_ip(actor_ip):
        return jsonify({"ok": False, "error": "Flåte-paring er kun tillatt på lokalnettet."}), 403

    body = request.get_json(silent=True) or {}
    pin = str(body.get("admin_pin") or "").strip()
    caller_id = str(body.get("caller_id") or "").strip()
    caller_host = str(body.get("caller_hostname_local") or "").strip().lower()[:64]
    caller_disp = str(body.get("caller_display_name") or "Midio").strip()[:48]

    if not re.match(r"^[a-z0-9_-]{4,48}$", caller_id):
        return jsonify({"ok": False, "error": "Ugyldig flåte-ID fra avsender."}), 400

    with get_ip_pin_stripe_lock(actor_ip):
        lock = get_admin_access_lockout(actor_ip)
        if lock["locked"]:
            wait_txt = format_wait_duration_nb(lock["retry_after_sec"])
            return jsonify({"ok": False, "error": f"For mange feil PIN-forsøk. Vent {wait_txt}."}), 429

        with get_db_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT value_json FROM app_settings WHERE key = 'admin_pin_hash'")
                row = cur.fetchone()
            stored_hash = str((row["value_json"] or {}).get("hash", "")) if row else ""
            if not pin or not stored_hash or not check_password_hash(stored_hash, pin):
                log_audit_event("admin_login_failed", actor_ip, {"via": "fleet_pair"})
                return jsonify({"ok": False, "error": "Feil Admin-PIN på mål-boksen."}), 401

            log_audit_event("admin_login_ok", actor_ip, {"via": "fleet_pair", "caller": caller_host})
            id_resp = hostd_rpc({"cmd": "device_identity_get"}, timeout=3.0)
            id_info = id_resp.get("identity") or {}
            own_host = str(id_info.get("hostname") or socket.gethostname().split(".")[0].strip().lower() or "midio")
            own_disp = str(id_info.get("display_name") or "Midio")

            fleet_cfg = get_or_create_fleet_identity(conn, own_disp)
            if caller_id == fleet_cfg["self_id"]:
                return jsonify({"ok": False, "error": "Kan ikke pare en Midio-boks med seg selv."}), 400

            shared_secret = secrets.token_hex(32)
            fleet_cfg["peers"][caller_id] = {
                "peer_id": caller_id,
                "host": caller_host or actor_ip,
                "last_ip": actor_ip,
                "hostname": caller_host.replace(".local", ""),
                "hostname_local": caller_host or actor_ip,
                "display_name": caller_disp,
                "secret_hex": shared_secret,
                "paired_at": int(time.time()),
            }
            save_fleet_config(conn, fleet_cfg)

            shared_fleet_config: dict[str, Any] | None = None
            try:
                from app.services.fleet_config_sync import (
                    build_local_fleet_sync_payload,
                    load_fleet_share_prefs,
                )

                prefs_acc = load_fleet_share_prefs(conn)
                active_acc = [
                    k for k in ("music_smb", "audiobook_nas", "movie_nas", "nas_music", "usbip") if prefs_acc.get(k)
                ]
                if active_acc:
                    shared_fleet_config = build_local_fleet_sync_payload(conn, active_acc)
            except Exception:
                shared_fleet_config = None

    return jsonify({
        "ok": True,
        "peer_id": fleet_cfg["self_id"],
        "hostname": own_host,
        "hostname_local": f"{own_host}.local",
        "display_name": own_disp,
        "secret_hex": shared_secret,
        "shared_fleet_config": shared_fleet_config,
    })


@player_api_bp.post("/fleet/pair")
@admin_required
def player_fleet_pair_initiate():
    """Parer denne Midio-boksen med en annen Midio-boks på LAN ved hjelp av mål-boksens Admin-PIN."""
    body = request.get_json(silent=True) or {}
    target_host = str(body.get("host") or "").strip()
    target_pin = str(body.get("admin_pin") or "").strip()
    if not target_host or not target_pin:
        return jsonify({"ok": False, "error": "Oppgi adresse og Admin-PIN for Midio-boksen du vil koble til."}), 400

    try:
        clean_host, lan_ip, _port = resolve_and_validate_lan_peer(target_host)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    id_resp = hostd_rpc({"cmd": "device_identity_get"}, timeout=3.0)
    id_info = id_resp.get("identity") or {}
    own_host_local = str(id_info.get("hostname_local") or f"{socket.gethostname().split('.')[0].strip().lower() or 'midio'}.local")
    own_disp = str(id_info.get("display_name") or "Midio")

    with get_db_conn() as conn:
        fleet_cfg = get_or_create_fleet_identity(conn, own_disp)
        self_id = str(fleet_cfg["self_id"])

    try:
        remote = call_peer_json(
            clean_host,
            "/api/player/fleet/pair-accept",
            method="POST",
            payload={
                "admin_pin": target_pin,
                "caller_id": self_id,
                "caller_hostname_local": own_host_local,
                "caller_display_name": own_disp,
            },
            timeout=6.0,
        )
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    remote_id = str(remote.get("peer_id") or "").strip()
    secret_hex = str(remote.get("secret_hex") or "").strip()
    if not remote.get("ok") or not remote_id or len(secret_hex) != 64:
        return jsonify({"ok": False, "error": str(remote.get("error") or "Paring ble avvist av mål-boksen.")}), 400

    rem_h_local = str(remote.get("hostname_local") or clean_host).strip().lower()
    rem_disp = str(remote.get("display_name") or clean_host).strip()[:48]

    auto_synced_sections: list[str] = []
    pulled_sections: list[str] = []
    with get_db_conn() as conn:
        fleet_cfg = get_or_create_fleet_identity(conn, own_disp)
        peer_entry = {
            "peer_id": remote_id,
            "host": rem_h_local if rem_h_local.endswith(".local") else lan_ip,
            "last_ip": lan_ip,
            "hostname": str(remote.get("hostname") or rem_h_local.replace(".local", "")),
            "hostname_local": rem_h_local,
            "display_name": rem_disp,
            "secret_hex": secret_hex,
            "paired_at": int(time.time()),
        }
        fleet_cfg["peers"][remote_id] = peer_entry
        save_fleet_config(conn, fleet_cfg)

        # Toveis automatisk synkronisering av aktive «Del i flåte»-oppsett (både ut til og inn fra paret boks!)
        try:
            from app.services.fleet_config_sync import (
                apply_incoming_fleet_config_sync,
                broadcast_fleet_config_to_peers,
                build_local_fleet_sync_payload,
                load_fleet_share_prefs,
            )

            incoming_shared = remote.get("shared_fleet_config")
            if isinstance(incoming_shared, dict) and incoming_shared.get("sections"):
                pull_res = apply_incoming_fleet_config_sync(conn, incoming_shared, sender_peer=peer_entry)
                pulled_sections = list((pull_res.get("applied") or {}).keys())

            prefs = load_fleet_share_prefs(conn)
            active_secs = [
                k for k in ("music_smb", "audiobook_nas", "movie_nas", "nas_music", "usbip") if prefs.get(k)
            ]
            if active_secs:
                sync_payload = build_local_fleet_sync_payload(conn, active_secs)
                broadcast_fleet_config_to_peers(
                    conn,
                    sync_payload,
                    target_peer_id=remote_id,
                    attach_server_usbip_on_first_peer=False,
                )
                auto_synced_sections = active_secs
        except Exception:
            pass

    log_audit_event("fleet_peer_paired", request.remote_addr or "0.0.0.0", {"peer_id": remote_id, "host": rem_h_local})
    return jsonify({
        "ok": True,
        "peer_id": remote_id,
        "display_name": rem_disp,
        "hostname_local": rem_h_local,
        "auto_synced_sections": auto_synced_sections,
        "pulled_sections": pulled_sections,
    })


@player_api_bp.delete("/fleet/peers/<peer_id>")
@admin_required
def player_fleet_unpair(peer_id: str):
    pid = (peer_id or "").strip()
    with get_db_conn() as conn:
        fleet_cfg = get_or_create_fleet_identity(conn)
        removed = fleet_cfg.get("peers", {}).pop(pid, None)
        if not removed:
            return jsonify({"ok": False, "error": "Fant ikke sammenkoblet Midio-boks."}), 404
        save_fleet_config(conn, fleet_cfg)
    return jsonify({"ok": True})


def _authenticate_signed_fleet_request() -> tuple[dict[str, Any] | None, bytes]:
    if not _is_lan_caller_ip(request.remote_addr or ""):
        return None, b""
    raw_body = request.get_data(cache=True)
    caller_id = str(request.headers.get("X-Midio-Fleet-Id") or "").strip()
    ts_str = str(request.headers.get("X-Midio-Fleet-Ts") or "").strip()
    sig_hex = str(request.headers.get("X-Midio-Fleet-Sig") or "").strip()
    with get_db_conn() as conn:
        fleet_cfg = get_or_create_fleet_identity(conn)
    peer = verify_incoming_fleet_request(
        fleet_cfg.get("peers") or {},
        caller_id,
        ts_str,
        sig_hex,
        request.method,
        request.path,
        raw_body,
    )
    return peer, raw_body


@player_api_bp.post("/fleet/remote-exec")
def player_fleet_remote_exec():
    """Utfører HMAC-SHA256-verifisert avspillingshandoff eller volumkommando fra en sammenkoblet Midio-boks."""
    peer, raw_body = _authenticate_signed_fleet_request()
    if peer is None:
        return jsonify({"ok": False, "error": "Ugyldig eller utløpt flåte-signatur."}), 401

    try:
        body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except ValueError:
        return jsonify({"ok": False, "error": "Ugyldig JSON."}), 400

    cmd = str(body.get("action") or "").strip()
    if cmd == "stop":
        resp = hostd_rpc({"cmd": "stop"})
        return jsonify({"ok": bool(resp.get("ok"))})

    if cmd == "set_volume":
        payload: dict[str, Any] = {"cmd": "set_volume"}
        if body.get("volume") is not None:
            payload["volume"] = max(0, min(100, int(body["volume"])))
        if body.get("muted") is not None:
            payload["muted"] = bool(body["muted"])
        resp = hostd_rpc(payload)
        return jsonify({"ok": bool(resp.get("ok"))})

    if cmd == "play_station":
        st_in = body.get("station")
        if not isinstance(st_in, dict):
            return jsonify({"ok": False, "error": "Mangler stasjonsdata."}), 400
        try:
            clean_url = validate_public_stream_url(str(st_in.get("stream_url") or ""))
        except ValidationError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        slug = slugify_name(str(st_in.get("slug") or st_in.get("name") or "radio"))[:80]
        name = str(st_in.get("name") or "Nettradio")[:140]

        # Bruk lokal stasjon fra DB hvis slug finnes (gir lokalt lagret logo!)
        local_st: dict[str, Any] | None = None
        with get_db_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, slug, name, subtitle, stream_url, category, region,
                           nrk_channel_id, logo_filename, accent_color, codec, bitrate
                    FROM stations
                    WHERE slug = %s AND is_active = TRUE
                    LIMIT 1
                    """,
                    (slug,),
                )
                local_st = cur.fetchone()

        station_obj = local_st or {
            "slug": slug,
            "name": name,
            "subtitle": str(st_in.get("subtitle") or "")[:180],
            "stream_url": clean_url,
            "category": str(st_in.get("category") or "nrk")[:24],
            "region": str(st_in.get("region") or "")[:64],
            "nrk_channel_id": str(st_in.get("nrk_channel_id") or "")[:48],
            "logo_filename": create_or_cache_station_logo(
                logos_dir=current_app.config["LOGOS_DIR"],
                slug=slug,
                name=name,
                category="nrk",
                accent_color=str(st_in.get("accent_color") or "#f59e0b"),
            ),
            "accent_color": str(st_in.get("accent_color") or "#f59e0b")[:16],
            "codec": str(st_in.get("codec") or "AAC")[:16],
            "bitrate": int(st_in.get("bitrate") or 192),
        }
        resp = hostd_rpc({"cmd": "play_station", "station": station_obj})
        return jsonify({"ok": bool(resp.get("ok"))})

    if cmd == "play_podcast":
        ep_in = body.get("episode")
        if not isinstance(ep_in, dict):
            return jsonify({"ok": False, "error": "Mangler episodedata."}), 400
        euid = str(ep_in.get("episode_uid") or "").strip()[:200]
        raw_url = str(ep_in.get("audio_url") or "").strip()
        start_sec = max(0, int(ep_in.get("start_sec") or 0))
        dur_sec = max(0, int(ep_in.get("duration_sec") or 0))
        feed_title = str(ep_in.get("feed_title") or "Podkast")[:160]
        ep_title = str(ep_in.get("title") or "Episode")[:220]

        playable_url = ""
        if euid.startswith("nrk:"):
            parts = euid.split(":", 2)
            if len(parts) == 3:
                try:
                    playable_url = resolve_nrk_episode_audio_url(parts[1], parts[2])
                except ValidationError:
                    playable_url = ""
        if not playable_url:
            try:
                valid_u = validate_public_stream_url(raw_url)
                playable_url = resolve_podcast_audio_url(valid_u)
            except ValidationError as exc:
                return jsonify({"ok": False, "error": str(exc)}), 400

        slug = f"pod-handoff-{slugify_name(feed_title)}"[:80]
        logo_fn = create_or_cache_station_logo(
            logos_dir=current_app.config["LOGOS_DIR"],
            slug=slug,
            name=feed_title,
            category="nrk" if euid.startswith("nrk:") else "custom",
            accent_color="#38bdf8",
        )
        resp = hostd_rpc({
            "cmd": "play_podcast",
            "episode": {
                "episode_uid": euid,
                "feed_id": None,
                "feed_slug": slug,
                "feed_title": feed_title,
                "logo_filename": logo_fn,
                "title": ep_title,
                "subtitle": feed_title,
                "audio_url": playable_url,
                "persistent_url": playable_url[:1000],
                "start_sec": start_sec,
                "duration_sec": dur_sec,
            },
        })
        return jsonify({"ok": bool(resp.get("ok"))})

    return jsonify({"ok": False, "error": "Ukjent flåte-handling."}), 400


@player_api_bp.post("/fleet/clone-receive")
def player_fleet_clone_receive():
    """Mottar HMAC-signert 1-klikks konfigurasjonskloning over LAN (rører aldri vertsnavn, Admin-PIN eller TLS)."""
    peer, raw_body = _authenticate_signed_fleet_request()
    if peer is None:
        return jsonify({"ok": False, "error": "Ugyldig eller utløpt flåte-signatur."}), 401
    try:
        body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        bundle = body.get("bundle")
        categories = body.get("categories")
        with get_db_conn() as conn:
            counts = import_backup_bundle(
                conn,
                current_app.config["LOGOS_DIR"],
                bundle if isinstance(bundle, dict) else {},
                selected_categories=categories if isinstance(categories, list) else None,
            )
    except (ValidationError, ValueError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    log_audit_event("fleet_clone_received", request.remote_addr or "0.0.0.0", {"from": peer.get("hostname_local"), "counts": counts})
    return jsonify({"ok": True, "imported": counts})


@player_api_bp.post("/fleet/config-sync")
def player_fleet_config_sync_receive():
    """Mottar HMAC-SHA256-signert «Del i flåte»-oppdatering (NAS-lagring & USB over Ethernet) fra en sammenkoblet Midio-boks."""
    from app.services.fleet_config_sync import apply_incoming_fleet_config_sync

    peer, raw_body = _authenticate_signed_fleet_request()
    if peer is None:
        return jsonify({"ok": False, "error": "Ugyldig eller utløpt flåte-signatur."}), 401
    try:
        body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        with get_db_conn() as conn:
            res = apply_incoming_fleet_config_sync(conn, body, sender_peer=peer)
    except (ValidationError, ValueError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    log_audit_event(
        "fleet_config_synced",
        request.remote_addr or "0.0.0.0",
        {"from": peer.get("hostname_local"), "applied": res.get("applied")},
    )
    return jsonify(res)


@player_api_bp.post("/fleet/usbip-release")
def player_fleet_usbip_release():
    """Mottar HMAC-signert forespørsel om å frigjøre en delt USB/IP-enhet når en annen flåteboks kobler seg til."""
    peer, raw_body = _authenticate_signed_fleet_request()
    if peer is None:
        return jsonify({"ok": False, "error": "Ugyldig eller utløpt flåte-signatur."}), 401
    try:
        body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except ValueError:
        return jsonify({"ok": False, "error": "Ugyldig JSON."}), 400
    import_id = str(body.get("import_id") or "").strip()[:120]
    if not import_id:
        return jsonify({"ok": False, "error": "Mangler import_id."}), 400
    resp = hostd_rpc({"cmd": "usbip_release_for_peer", "import_id": import_id}, timeout=12.0)
    return jsonify({"ok": bool(resp.get("ok"))})


@player_api_bp.post("/fleet/action")
@lan_session_required
def player_fleet_action():
    """Sender Handoff («Flytt musikken hit» / «Spill også der»), volum eller stopp til en sammenkoblet Midio-boks."""
    body = request.get_json(silent=True) or {}
    peer_id = str(body.get("peer_id") or "").strip()
    action = str(body.get("action") or "").strip().lower()

    with get_db_conn() as conn:
        fleet_cfg = get_or_create_fleet_identity(conn)
    self_id = str(fleet_cfg["self_id"])
    peer = (fleet_cfg.get("peers") or {}).get(peer_id)
    if not isinstance(peer, dict):
        return jsonify({"ok": False, "error": "Midio-boksen må pares med Admin-PIN én gang først."}), 404

    target_host = str(peer.get("host") or peer.get("hostname_local") or peer.get("last_ip") or "").strip()
    secret_hex = str(peer.get("secret_hex") or "")

    if action == "stop":
        try:
            res = call_peer_json(
                target_host,
                "/api/player/fleet/remote-exec",
                method="POST",
                payload={"action": "stop"},
                self_id=self_id,
                secret_hex=secret_hex,
            )
            return jsonify({"ok": bool(res.get("ok"))})
        except ValidationError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 502

    if action == "set_volume":
        payload: dict[str, Any] = {"action": "set_volume"}
        if body.get("volume") is not None:
            payload["volume"] = max(0, min(100, int(body["volume"])))
        if body.get("muted") is not None:
            payload["muted"] = bool(body["muted"])
        try:
            res = call_peer_json(
                target_host,
                "/api/player/fleet/remote-exec",
                method="POST",
                payload=payload,
                self_id=self_id,
                secret_hex=secret_hex,
            )
            return jsonify({"ok": bool(res.get("ok"))})
        except ValidationError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 502

    if action == "handoff":
        move_stream = bool(body.get("move", True))
        st_resp = hostd_rpc({"cmd": "status"})
        if not st_resp.get("ok"):
            return jsonify({"ok": False, "error": "Lydmotor utilgjengelig."}), 502
        st = _enrich_status(st_resp.get("status") or {})
        src = str(st.get("source") or "idle")
        if not st.get("playing") or src not in {"radio", "podcast"}:
            return jsonify({
                "ok": False,
                "error": "Start en radiokanal eller podkast først for å flytte avspillingen til en annen Midio-boks.",
            }), 400

        if src == "radio":
            station = dict(st.get("station") or {})
            if not station.get("stream_url"):
                return jsonify({"ok": False, "error": "Fant ikke strømme-URL for aktiv radiokanal."}), 400
            remote_payload: dict[str, Any] = {"action": "play_station", "station": station}
        else:
            pod = dict(st.get("podcast") or {})
            track = st.get("track") or {}
            remote_payload = {
                "action": "play_podcast",
                "episode": {
                    "episode_uid": str(pod.get("episode_uid") or ""),
                    "feed_title": str(pod.get("feed_title") or track.get("artist") or "Podkast"),
                    "title": str(pod.get("episode_title") or track.get("title") or "Episode"),
                    "audio_url": str(pod.get("audio_url") or ""),
                    "start_sec": max(0, int(st.get("media_position_sec") or 0)),
                    "duration_sec": max(0, int(st.get("media_duration_sec") or 0)),
                },
            }

        try:
            res = call_peer_json(
                target_host,
                "/api/player/fleet/remote-exec",
                method="POST",
                payload=remote_payload,
                self_id=self_id,
                secret_hex=secret_hex,
                timeout=8.0,
            )
        except ValidationError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 502

        if not res.get("ok"):
            return jsonify({"ok": False, "error": str(res.get("error") or "Mål-boksen kunne ikke starte avspilling.")}), 502

        local_status = st
        if move_stream:
            stop_resp = hostd_rpc({"cmd": "stop"})
            if stop_resp.get("ok") and isinstance(stop_resp.get("status"), dict):
                local_status = _enrich_status(stop_resp["status"])

        return jsonify({
            "ok": True,
            "moved": move_stream,
            "target_name": peer.get("display_name") or target_host,
            "status": local_status,
        })

    return jsonify({"ok": False, "error": "Ugyldig handling."}), 400


# --- 6. Direktelytting på enheten du sitter på (Nettleser-lydstrøm under 'self') ---
_LOCAL_AUDIO_MIMES = {
    ".flac": "audio/flac",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
}


@player_api_bp.get("/browser-stream")
def player_browser_stream():
    """Strømmer aktiv radio, podkast eller lokal lydfil direkte til nettleseren på brukerens enhet (100 % 'self' CSP)."""
    target = hostd_rpc({"cmd": "get_browser_stream_target"}, timeout=3.0)
    if not target.get("ok") or not target.get("playing"):
        return jsonify({"ok": False, "error": "Ingen aktiv avspilling å strømme til nettleseren."}), 404

    source = str(target.get("source") or "")
    if source not in {"radio", "podcast", "library", "alarm"}:
        return jsonify({
            "ok": False,
            "error": "Eksterne kilder (AirPlay 2 / Spotify / Bluetooth) spilles kun direkte på Pi-utgangen.",
        }), 409

    # 1. Lokal lydfil (FLAC / WAV / MP3 fra bibliotek eller lokal fallback-vekketone)
    if source == "library" or (source == "alarm" and target.get("alarm_fallback_active")):
        raw_path = (
            "/app/hostd/assets/fallback_alarm.wav"
            if (source == "alarm" and target.get("alarm_fallback_active"))
            else str(target.get("library_path") or "").strip()
        )
        if not raw_path:
            return jsonify({"ok": False, "error": "Fant ikke lokal lydfil."}), 404

        resolved = Path(raw_path).resolve()
        allowed_roots = (
            Path("/var/lib/midio/owntone-media").resolve(),
            Path("/app/hostd/assets").resolve(),
        )
        if not any(root == resolved or root in resolved.parents for root in allowed_roots) or not resolved.is_file():
            return jsonify({"ok": False, "error": "Lokal lydfil er ikke tilgjengelig."}), 404

        mime = _LOCAL_AUDIO_MIMES.get(resolved.suffix.lower(), "application/octet-stream")
        return send_file(resolved, mimetype=mime, conditional=True, max_age=0)

    # 2. Direkteradio eller Podkast (kun Midios egen autoriserte strøm, SSRF-validert)
    raw_url = str(target.get("stream_url") or "").strip()
    try:
        validated_url = validate_public_stream_url(raw_url)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    req_headers = {
        "User-Agent": "Midio/2.0 (+SelfHosted BrowserRelay)",
        "Accept": "audio/*, */*;q=0.8",
        "Icy-MetaData": "0",
    }
    client_range = request.headers.get("Range")
    if source == "podcast" and client_range and client_range.startswith("bytes="):
        req_headers["Range"] = client_range[:64]

    opener = urllib.request.build_opener(_SafeRedirectHandler())
    upstream_req = urllib.request.Request(validated_url, headers=req_headers)
    try:
        upstream = opener.open(upstream_req, timeout=8.0)
    except urllib.error.URLError:
        return jsonify({"ok": False, "error": "Kunne ikke koble til lydstrøm."}), 502

    content_type = (upstream.headers.get("Content-Type") or "audio/mpeg").split(";")[0].strip()
    if content_type in {"text/plain", "text/html", "application/octet-stream"}:
        content_type = "audio/mpeg"

    status_code = getattr(upstream, "status", 200) or 200
    resp_headers = {
        "Cache-Control": "no-store",
        "X-Accel-Buffering": "no",
    }
    for passthrough_hdr in ("Content-Range", "Accept-Ranges", "Content-Length"):
        # Ikke send Content-Length på uendelige direkteradiostrømmer
        if source == "podcast" and upstream.headers.get(passthrough_hdr):
            resp_headers[passthrough_hdr] = upstream.headers[passthrough_hdr]

    @stream_with_context
    def relay_chunks() -> Generator[bytes, None, None]:
        try:
            while True:
                chunk = upstream.read(16384)
                if not chunk:
                    break
                yield chunk
        except (OSError, GeneratorExit):
            pass
        finally:
            try:
                upstream.close()
            except Exception:
                pass

    return Response(relay_chunks(), status=status_code, mimetype=content_type, headers=resp_headers)


# --- 7. Midio TV / HDMI-Video, Trådløs PC-Skjermdeling, AirPlay TV (UxPlay) & DLNA ---
_ALLOWED_VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".m4v", ".webm"}


@player_api_bp.get("/tv/videos")
def player_tv_list_videos():
    """Henter lokale filmer fra /var/lib/midio/owntone-media samt HDMI-, AirPlay TV-, MICE- og møteromsstatus."""
    resp = hostd_rpc({"cmd": "tv_list_videos", "include_pin": is_admin_authenticated()})
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": "TV/Video-motor er ikke tilgjengelig."}), 502
    return jsonify({
        "ok": True,
        "videos": resp.get("videos", []),
        "tv": resp.get("tv", {}),
    })


@player_api_bp.get("/tv/conference")
def player_tv_get_conference():
    """Henter møteromsstatus (inkluderer gjeldende 4-sifret PIN kun for autentisert Admin)."""
    resp = hostd_rpc({"cmd": "tv_conference_get", "include_pin": is_admin_authenticated()})
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": "Kunne ikke lese møteromsstatus."}), 502
    return jsonify({"ok": True, "tv": resp.get("tv", {})})


_ALLOWED_TEXT_KEYS: dict[str, int] = {
    "hud_eyebrow": 64,
    "hud_heading": 56,
    "hud_airplay_title": 48,
    "hud_airplay_line": 76,
    "hud_miracast_title": 48,
    "hud_miracast_line": 76,
    "hud_browser_title": 48,
    "hud_browser_line": 76,
    "hud_wifi_label": 32,
    "hud_cast_label": 32,
    "hud_pin_label": 28,
    "hud_footer": 280,
    "cast_heading": 56,
    "cast_sub": 120,
    "cast_pin_label": 40,
    "cast_name_label": 40,
    "cast_name_ph": 40,
    "cast_start_btn": 40,
}


@player_api_bp.post("/tv/conference")
@admin_required
def player_tv_set_conference():
    """Bytter mellom Hjemmemodus og Møteromsmodus, og lagrer redigerbare skjermtekster. Krever Admin."""
    body = request.get_json(silent=True) or {}
    payload: dict[str, Any] = {"cmd": "tv_conference_config"}

    if "mode" in body and body["mode"] is not None:
        mode = str(body["mode"]).strip().lower()
        if mode not in {"home", "conference"}:
            return jsonify({"ok": False, "error": "Ugyldig modus (bruk 'home' eller 'conference')."}), 400
        payload["mode"] = mode

    if "tv_ui_mode" in body and body["tv_ui_mode"] is not None:
        tv_ui_m = str(body["tv_ui_mode"]).strip().lower()
        if tv_ui_m not in {"classic", "webapp"}:
            return jsonify({"ok": False, "error": "Ugyldig TV-visningsmodus (bruk 'classic' eller 'webapp')."}), 400
        payload["tv_ui_mode"] = tv_ui_m

    if "show_standby_hud" in body and body["show_standby_hud"] is not None:
        payload["show_standby_hud"] = bool(body["show_standby_hud"])
    if "ble_proximity" in body and body["ble_proximity"] is not None:
        payload["ble_proximity"] = bool(body["ble_proximity"])
    if "mice_enabled" in body and body["mice_enabled"] is not None:
        payload["mice_enabled"] = bool(body["mice_enabled"])
    if "room_name" in body and body["room_name"] is not None:
        rname = str(body["room_name"]).strip()
        if len(rname) < 2 or len(rname) > 48:
            return jsonify({"ok": False, "error": "Romnavn må være mellom 2 og 48 tegn."}), 400
        payload["room_name"] = rname
    if "cast_url" in body and body["cast_url"] is not None:
        cu = str(body["cast_url"]).strip()[:180]
        if cu and not cu.startswith(("http://", "https://")):
            return jsonify({"ok": False, "error": "Cast-URL må starte med https:// eller http://."}), 400
        payload["cast_url"] = cu
    if "cast_display_url" in body and body["cast_display_url"] is not None:
        payload["cast_display_url"] = str(body["cast_display_url"]).strip()[:96]
    if body.get("rotate_pin_now"):
        payload["rotate_pin_now"] = True
    if body.get("reset_texts"):
        payload["reset_texts"] = True
    elif isinstance(body.get("texts"), dict):
        cleaned_texts: dict[str, str] = {}
        for k, max_len in _ALLOWED_TEXT_KEYS.items():
            if k in body["texts"] and body["texts"][k] is not None:
                raw_t = str(body["texts"][k]).replace("\r\n", "\n").replace("\r", "\n")
                if k == "hud_footer":
                    lines = [" ".join(ln.split()) for ln in raw_t.split("\n")]
                    val = "\n".join(ln for ln in lines if ln)[:max_len]
                else:
                    val = " ".join(raw_t.replace("\n", " ").split())
                if len(val) > max_len:
                    return jsonify({"ok": False, "error": f"Teksten for '{k}' kan ikke overstige {max_len} tegn."}), 400
                cleaned_texts[k] = val
        payload["texts"] = cleaned_texts

    resp = hostd_rpc(payload)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": "Kunne ikke oppdatere møteromsmodus."}), 502
    if isinstance(resp.get("status"), dict):
        resp["status"] = _enrich_status(resp["status"])
    return jsonify(resp)


@player_api_bp.post("/tv/ui-mode")
@lan_session_required
def player_tv_set_ui_mode():
    """Bytter mellom Klassisk TV-hvileskjerm ('classic') og Full Interaktiv Web-app på TV ('webapp')."""
    body = request.get_json(silent=True) or {}
    tv_ui_mode = str(body.get("tv_ui_mode") or "").strip().lower()
    if tv_ui_mode not in {"classic", "webapp"}:
        return jsonify({"ok": False, "error": "Ugyldig TV-visningsmodus (bruk 'classic' eller 'webapp')."}), 400

    # Zero Trust: i møteromsmodus kreves Admin-innlogging for å endre TV-skjermens visningsmodus
    conf_st = hostd_rpc({"cmd": "tv_conference_get", "include_pin": False}, timeout=4.0)
    cur_conf_mode = str(((conf_st.get("tv") or {}).get("conference") or {}).get("mode") or "home")
    if cur_conf_mode == "conference" and not is_admin_authenticated():
        return jsonify({"ok": False, "error": "Admin-PIN kreves for å endre TV-visningsmodus i møteromsmodus."}), 403

    resp = hostd_rpc({"cmd": "tv_ui_mode_set", "tv_ui_mode": tv_ui_mode}, timeout=10.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error") or "Kunne ikke bytte TV-visningsmodus."}), 400
    if isinstance(resp.get("status"), dict):
        resp["status"] = _enrich_status(resp["status"])
    return jsonify(resp)


@player_api_bp.get("/tv/remote-events")
def player_tv_poll_remote_events():
    """Sanntids hendelsesstrøm (long-poll) for HDMI-CEC-fjernkontroll til lokal TV-nettleser (?tv_kiosk=1)."""
    addr_raw = (request.remote_addr or "").strip()
    try:
        rem_ip = ipaddress.ip_address(addr_raw)
        if isinstance(rem_ip, ipaddress.IPv6Address) and rem_ip.ipv4_mapped is not None:
            rem_ip = rem_ip.ipv4_mapped
        if not (rem_ip.is_loopback or rem_ip.is_private):
            return jsonify({"ok": False, "error": "Kun tillatt fra lokal enhet eller privat LAN."}), 403
    except ValueError:
        return jsonify({"ok": False, "error": "Ugyldig klientadresse."}), 403

    try:
        since_seq = max(0, int(request.args.get("since", "0")))
    except ValueError:
        since_seq = 0
    try:
        wait_ms = max(0, min(12000, int(request.args.get("wait_ms", "0"))))
    except ValueError:
        wait_ms = 0

    wait_sec = wait_ms / 1000.0
    resp = hostd_rpc(
        {"cmd": "tv_remote_poll", "since_seq": since_seq, "wait_sec": wait_sec},
        timeout=wait_sec + 4.0,
    )
    if not resp.get("ok"):
        return jsonify({"ok": False, "seq": since_seq, "events": []}), 200
    return jsonify({
        "ok": True,
        "seq": int(resp.get("seq") or 0),
        "events": list(resp.get("events") or []),
        "tv_ui_mode": str(resp.get("tv_ui_mode") or "classic"),
        "tv_streaming": resp.get("tv_streaming"),
    })


@player_api_bp.get("/tv/streaming-state")
@lan_session_required
def player_tv_streaming_state():
    """Returnerer sanntids lydprofil (DSP), kinolys/eksplosjonsmodus, multirom-høyttalere og gyldig nøkkel for TV-strømme-HUD."""
    from app.auth import is_local_tv_kiosk_extension_request, issue_tv_kiosk_token

    xf_proto = str(request.headers.get("X-Forwarded-Proto") or "").split(",", 1)[0].strip().lower()
    is_https_req = bool(request.is_secure or xf_proto == "https")
    pref_host = str(request.host or "").strip()[:255] if is_https_req else ""
    resp = hostd_rpc(
        {
            "cmd": "tv_streaming_control",
            "action": "get_media_state",
            "preferred_https_host": pref_host,
        },
        timeout=5.0,
    )
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error") or "Kunne ikke hente TV-strømmetilstand."}), 502
    resp["csrf_token"] = get_csrf_token()
    if is_local_tv_kiosk_extension_request():
        resp["tv_kiosk_token"] = issue_tv_kiosk_token()
    return jsonify(resp)


@player_api_bp.post("/tv/streaming")
@lan_session_required
def player_tv_streaming_control():
    """Åpner eller styrer DRM-strømmetjenester (NRK TV, Netflix, Prime Video, Disney+) og tilhørende lyd/stemning/multirom."""
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        return jsonify({"ok": False, "error": "Ugyldig JSON-payload."}), 400

    action = str(body.get("action") or "").strip().lower()
    if action not in {"open", "home", "input", "media", "device_login", "claim_device_login"}:
        return jsonify({"ok": False, "error": "Ugyldig strømmehandling."}), 400

    if action == "claim_device_login":
        from app.auth import has_verified_local_tv_kiosk_token

        if not has_verified_local_tv_kiosk_token():
            return jsonify({"ok": False, "error": "Kun lokal TV-kiosk kan hente innloggingsbillett."}), 403
        claim_resp = hostd_rpc(
            {
                "cmd": "tv_streaming_control",
                "action": "claim_device_login",
                "ticket": str(body.get("ticket") or "").strip()[:80],
            },
            timeout=4.0,
        )
        return jsonify(claim_resp), (200 if claim_resp.get("ok") else 400)

    if action in {"open", "home", "device_login"}:
        conf_st = hostd_rpc({"cmd": "tv_conference_get", "include_pin": False}, timeout=4.0)
        cur_conf_mode = str(((conf_st.get("tv") or {}).get("conference") or {}).get("mode") or "home")
        if cur_conf_mode == "conference" and not is_admin_authenticated():
            return jsonify({"ok": False, "error": "Admin-PIN kreves for å styre TV-strømmetjenester i møteromsmodus."}), 403

    rpc_payload: dict[str, Any] = {
        "cmd": "tv_streaming_control",
        "action": action,
    }
    if action == "open":
        rpc_payload["service"] = str(body.get("service") or "").strip().lower()
    elif action == "device_login":
        rpc_payload["code"] = str(body.get("code") or "").strip()[:24]
        rpc_payload["login_mode"] = str(body.get("login_mode") or "credentials").strip().lower()[:24]
        rpc_payload["username"] = str(body.get("username") or "")[:160]
        rpc_payload["password"] = str(body.get("password") or "")[:160]
        rpc_payload["otp"] = str(body.get("otp") or "")[:24]
    elif action == "input":
        rpc_payload["kind"] = str(body.get("kind") or "").strip().lower()
        for k in ("dx", "dy", "key", "text", "submit"):
            if k in body:
                rpc_payload[k] = body[k]
    elif action == "media":
        sub = str(body.get("sub_action") or "").strip().lower()
        if sub not in {
            "set_dsp",
            "set_cinema_lights",
            "set_cinema_fx",
            "set_audio_mode",
            "toggle_speaker",
            "set_volume",
            "adjust_lipsync",
            "adjust_room_sync",
            "set_webauthn_active",
            "cancel_webauthn",
        }:
            return jsonify({"ok": False, "error": "Ugyldig lyd-/stemningshandling."}), 400
        rpc_payload["sub_action"] = sub
        if "active" in body and body["active"] is not None:
            rpc_payload["active"] = bool(body["active"])
        if "profile" in body:
            rpc_payload["profile"] = str(body.get("profile") or "").strip().lower()[:24]
        if "enabled" in body and body["enabled"] is not None:
            rpc_payload["enabled"] = bool(body["enabled"])
        if "mode" in body:
            rpc_payload["mode"] = str(body.get("mode") or "").strip().lower()[:24]
        if "speaker_id" in body:
            sid = str(body.get("speaker_id") or "").strip()
            if not SINK_ID_RE.match(sid):
                return jsonify({"ok": False, "error": "Ugyldig høyttaler-ID."}), 400
            rpc_payload["speaker_id"] = sid
        if "selected" in body and body["selected"] is not None:
            rpc_payload["selected"] = bool(body["selected"])
        for num_k, lo, hi in (
            ("volume", 0, 100),
            ("delta", -30, 30),
            ("delta_ms", -400, 400),
            ("trim_ms", -800, 800),
        ):
            if num_k in body and body[num_k] is not None:
                try:
                    v_i = int(body[num_k])
                except (TypeError, ValueError):
                    return jsonify({"ok": False, "error": f"Ugyldig tallverdi for {num_k}."}), 400
                if not lo <= v_i <= hi:
                    return jsonify({"ok": False, "error": f"Verdi for {num_k} er utenfor gyldig område."}), 400
                rpc_payload[num_k] = v_i
        for flt_k, f_lo, f_hi in (("delta_sec", -1.5, 1.5), ("delay_sec", 0.0, 4.5)):
            if flt_k in body and body[flt_k] is not None:
                try:
                    v_f = round(float(body[flt_k]), 3)
                except (TypeError, ValueError):
                    return jsonify({"ok": False, "error": f"Ugyldig desimaltall for {flt_k}."}), 400
                if not f_lo <= v_f <= f_hi:
                    return jsonify({"ok": False, "error": f"Verdi for {flt_k} er utenfor gyldig område."}), 400
                rpc_payload[flt_k] = v_f
        if "muted" in body and body["muted"] is not None:
            rpc_payload["muted"] = bool(body["muted"])

    resp = hostd_rpc(rpc_payload, timeout=10.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error") or "Kunne ikke utføre TV-strømmekommando."}), 400
    if isinstance(resp.get("status"), dict):
        resp["status"] = _enrich_status(resp["status"])
    return jsonify(resp)


def _format_tv_remote_sse_event(ev: dict[str, Any], fallback_seq: int) -> str:
    ev_seq = int(ev.get("seq") or fallback_seq)
    if ev.get("type") == "browser_cmd":
        frame = {
            "type": "browser_cmd",
            "seq": ev_seq,
            "action": str(ev.get("action") or ""),
            "payload": ev.get("payload") if isinstance(ev.get("payload"), dict) else {},
        }
    else:
        frame = {
            "type": "key",
            "seq": ev_seq,
            "key": ev.get("key"),
        }
    return f"id: {ev_seq}\ndata: {json.dumps(frame, ensure_ascii=False)}\n\n"


@player_api_bp.get("/tv/remote-stream")
def player_tv_stream_remote_events():
    """Vedvarende lav-latens SSE-strøm (<2 ms) av HDMI-CEC-taster til lokal TV-nettleser (?tv_kiosk=1)."""
    addr_raw = (request.remote_addr or "").strip()
    try:
        rem_ip = ipaddress.ip_address(addr_raw)
        if isinstance(rem_ip, ipaddress.IPv6Address) and rem_ip.ipv4_mapped is not None:
            rem_ip = rem_ip.ipv4_mapped
        if not (rem_ip.is_loopback or rem_ip.is_private):
            return jsonify({"ok": False, "error": "Kun tillatt fra lokal enhet eller privat LAN."}), 403
    except ValueError:
        return jsonify({"ok": False, "error": "Ugyldig klientadresse."}), 403

    raw_last_id = (request.headers.get("Last-Event-ID") or request.args.get("since") or "0").strip()
    try:
        resume_seq = max(0, int(raw_last_id))
    except ValueError:
        resume_seq = 0

    def _gen() -> Generator[str, None, None]:
        yield "retry: 350\n\n"
        init_resp = hostd_rpc({"cmd": "tv_remote_poll", "since_seq": resume_seq, "wait_sec": 0.0}, timeout=3.0)
        if init_resp.get("ok"):
            cur_seq = max(1, int(init_resp.get("seq") or 1))
            ready_frame = {
                "type": "ready",
                "seq": cur_seq,
                "tv_streaming": init_resp.get("tv_streaming"),
            }
            yield f"id: {cur_seq}\ndata: {json.dumps(ready_frame, ensure_ascii=False)}\n\n"
            if resume_seq > 0 and not init_resp.get("reset"):
                for ev in init_resp.get("events") or []:
                    yield _format_tv_remote_sse_event(ev, cur_seq)
        else:
            cur_seq = max(0, resume_seq)
            yield f"data: {json.dumps({'type': 'waiting'})}\n\n"

        started = time.monotonic()
        # Forny SSE-strømmen rent etter 150s (godt innenfor Gunicorn 180s worker-timeout) med Last-Event-ID-kontinuitet
        while (time.monotonic() - started) < 150.0:
            resp = hostd_rpc(
                {"cmd": "tv_remote_poll", "since_seq": cur_seq, "wait_sec": 12.0},
                timeout=15.0,
            )
            if not resp.get("ok"):
                yield ": keepalive\n\n"
                time.sleep(0.8)
                continue
            host_seq = max(1, int(resp.get("seq") or 1))
            if cur_seq <= 0:
                cur_seq = host_seq
                ready_frame = {
                    "type": "ready",
                    "seq": cur_seq,
                    "tv_streaming": resp.get("tv_streaming"),
                }
                yield f"id: {cur_seq}\ndata: {json.dumps(ready_frame, ensure_ascii=False)}\n\n"
                continue
            cur_seq = host_seq
            events = resp.get("events") or []
            if events:
                for ev in events:
                    yield _format_tv_remote_sse_event(ev, cur_seq)
            else:
                yield ": ping\n\n"

    headers = {
        "Cache-Control": "no-cache, no-transform",
        "X-Accel-Buffering": "no",
        "Connection": "keep-alive",
    }
    return Response(stream_with_context(_gen()), mimetype="text/event-stream", headers=headers)


@player_api_bp.post("/tv/hotspot")
@admin_required
def player_tv_set_hotspot():
    """Konfigurerer 5 GHz direkte Møteroms-Wi-Fi (USB-dongle med Zero Trust Internett-deling). Krever Admin."""
    actor_ip = (request.remote_addr or "unknown").strip()
    body = request.get_json(silent=True) or {}
    payload: dict[str, Any] = {"cmd": "tv_hotspot_config"}

    if "enabled" in body and body["enabled"] is not None:
        payload["enabled"] = bool(body["enabled"])
    if "isolate_lan" in body and body["isolate_lan"] is not None:
        payload["isolate_lan"] = bool(body["isolate_lan"])
    if "security_type" in body and body["security_type"] is not None:
        sec_t = str(body["security_type"]).strip().lower()
        if sec_t not in {"wpa_psk", "open"}:
            return jsonify({"ok": False, "error": "Ugyldig sikkerhetstype (bruk 'wpa_psk' eller 'open')."}), 400
        payload["security_type"] = sec_t
    if body.get("regenerate_password"):
        payload["regenerate_password"] = True

    if "ssid" in body and body["ssid"] is not None:
        ssid = str(body["ssid"]).strip()
        if any(ord(c) < 0x20 or ord(c) == 0x7F for c in ssid) or not (2 <= len(ssid.encode("utf-8")) <= 32):
            return jsonify({"ok": False, "error": "Wi-Fi-navn (SSID) må være mellom 2 og 32 tegn."}), 400
        payload["ssid"] = ssid

    if "password" in body and body["password"] is not None and not body.get("regenerate_password"):
        pw = str(body["password"]).strip()
        if pw:
            if not (8 <= len(pw) <= 63) or any(ord(c) < 0x20 or ord(c) > 0x7E for c in pw):
                return jsonify({"ok": False, "error": "WPA2-passord må være mellom 8 og 63 vanlige ASCII-tegn."}), 400
            payload["password"] = pw

    resp = hostd_rpc(payload, timeout=32.0)
    log_audit_event(
        "hotspot_config_updated",
        actor_ip,
        {
            "enabled": payload.get("enabled"),
            "ssid": payload.get("ssid"),
            "isolate_lan": payload.get("isolate_lan"),
            "security_type": payload.get("security_type"),
            "password_changed": bool("password" in payload or payload.get("regenerate_password")),
            "ok": bool(resp.get("ok")),
        },
    )
    if not resp.get("ok"):
        return jsonify({
            "ok": False,
            "error": str(resp.get("error") or "Kunne ikke oppdatere USB Wi-Fi Hotspot."),
            "tv": resp.get("tv", {}),
        }), 400
    if isinstance(resp.get("status"), dict):
        resp["status"] = _enrich_status(resp["status"])
    return jsonify(resp)


def _room_pin_lockout_response(actor_ip: str):
    """Returnerer HTTP 429 + Retry-After dersom IP er i progressiv brute-force-sperre for Rom-PIN."""
    lock = get_room_pin_lockout(actor_ip)
    if not lock["locked"]:
        return None
    wait_txt = format_wait_duration_nb(lock["retry_after_sec"])
    resp = jsonify({
        "ok": False,
        "error_code": "room_pin_locked",
        "retry_after_sec": lock["retry_after_sec"],
        "error": f"For mange feil PIN-forsøk. Vent {wait_txt} før du prøver på nytt.",
    })
    resp.headers["Retry-After"] = str(lock["retry_after_sec"])
    return resp, 429


def _record_room_pin_failure(actor_ip: str, pin_provided: bool, default_msg: str):
    """Logger mislykket Rom-PIN-forsøk og returnerer umiddelbar 429-sperre når grensen (2/3/4/5) nås."""
    if pin_provided:
        log_audit_event("room_pin_failed", actor_ip)
        lock = get_room_pin_lockout(actor_ip)
        if int(lock.get("fail_count") or 0) >= 10:
            # Roter Rom-PIN automatisk ved vedvarende angrep, men ALDRI midt i en aktiv presentasjon/avspilling
            chk = hostd_rpc({"cmd": "tv_check_access", "cast_token": ""}, timeout=2.0)
            if chk.get("ok") and not chk.get("playing") and not chk.get("uxplay_streaming"):
                hostd_rpc({"cmd": "tv_rotate_pin", "restart_uxplay": True}, timeout=3.0)
        if lock["locked"]:
            wait_txt = format_wait_duration_nb(lock["retry_after_sec"])
            resp = jsonify({
                "ok": False,
                "error_code": "room_pin_locked",
                "retry_after_sec": lock["retry_after_sec"],
                "error": f"Feil Rom-PIN ({lock['fail_count']} feil på rad). Sperret i {wait_txt}.",
            })
            resp.headers["Retry-After"] = str(lock["retry_after_sec"])
            return resp, 429
    return jsonify({
        "ok": False,
        "error_code": "invalid_room_pin",
        "retry_after_sec": 0,
        "error": default_msg,
    }), 403


def _verify_room_pin_serialized(actor_ip: str, pin: str, is_adm: bool, require_input_recorded: bool, fail_msg: str):
    """Serialiserer Rom-PIN-sjekk per klient-IP (64-stripet lås) uten å holde låsen under tunge medieoperasjoner."""
    if is_adm:
        return None
    with get_ip_pin_stripe_lock(actor_ip):
        locked_resp = _room_pin_lockout_response(actor_ip)
        if locked_resp is not None:
            return locked_resp
        chk = hostd_rpc({"cmd": "tv_verify_pin", "pin": pin}, timeout=2.5)
        if chk.get("ok") and not chk.get("valid"):
            return _record_room_pin_failure(actor_ip, bool(pin) or require_input_recorded, fail_msg)
    return None


@player_api_bp.post("/tv/play-url")
@lan_session_required
def player_tv_play_url():
    """Sender nettvideo (YouTube, NRK åpne HLS-strømmer, Twitch, MP4/M3U8) til HDMI-TV via yt-dlp + mpv."""
    actor_ip = (request.remote_addr or "unknown").strip()
    is_adm = is_admin_authenticated()
    body = request.get_json(silent=True) or {}
    raw_url = str(body.get("url") or "").strip()
    pin = str(body.get("pin") or "").strip()[:8]

    pin_err = _verify_room_pin_serialized(
        actor_ip,
        pin,
        is_adm,
        False,
        "Krever 4-sifret Rom-PIN fra TV-skjermen eller Admin i Møteromsmodus.",
    )
    if pin_err is not None:
        return pin_err
    try:
        validated_url = validate_public_stream_url(raw_url)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    host_label = urllib.parse.urlsplit(validated_url).hostname or "Nettvideo"
    custom_title = str(body.get("title") or "").strip()[:160]
    title = custom_title or f"Video fra {host_label}"

    resp = hostd_rpc({
        "cmd": "tv_play_video",
        "target": validated_url,
        "title": title,
        "subtitle": f"HDMI Fullskjerm • {host_label}",
        "pin": pin,
        "admin_bypass": is_adm,
    })
    if not resp.get("ok"):
        if resp.get("error_code") == "invalid_room_pin":
            return _record_room_pin_failure(
                actor_ip,
                bool(pin),
                "Krever 4-sifret Rom-PIN fra TV-skjermen eller Admin i Møteromsmodus.",
            )
        return jsonify({"ok": False, "error": "Kunne ikke starte video på HDMI-utgangen."}), 502
    if not is_adm and pin:
        log_audit_event("room_pin_ok", actor_ip)
    return jsonify({"ok": True, "status": _enrich_status(resp.get("status", {}))})


@player_api_bp.post("/tv/play-local")
@lan_session_required
def player_tv_play_local():
    """Spiller av en lokal film (.mp4/.mkv/.mov/.webm) fra /var/lib/midio/owntone-media på HDMI-TV."""
    actor_ip = (request.remote_addr or "unknown").strip()
    is_adm = is_admin_authenticated()
    body = request.get_json(silent=True) or {}
    raw_path = str(body.get("path") or "").strip()
    pin = str(body.get("pin") or "").strip()[:8]

    pin_err = _verify_room_pin_serialized(
        actor_ip,
        pin,
        is_adm,
        False,
        "Krever 4-sifret Rom-PIN fra TV-skjermen eller Admin i Møteromsmodus.",
    )
    if pin_err is not None:
        return pin_err
    if not raw_path or ".." in raw_path:
        return jsonify({"ok": False, "error": "Ugyldig videofilsti."}), 400

    is_dev = current_app.config["ENV_MODE"] == "dev"
    media_root = Path("/var/lib/midio/owntone-media").resolve()
    resolved = Path(raw_path).resolve()

    if media_root not in resolved.parents or resolved.suffix.lower() not in _ALLOWED_VIDEO_EXTS:
        return jsonify({"ok": False, "error": "Filen ligger utenfor tillatt mediemappe eller har ugyldig format."}), 400
    if not is_dev and not resolved.is_file():
        return jsonify({"ok": False, "error": "Fant ikke valgt videofil på disken."}), 404

    title = str(body.get("title") or resolved.stem)[:160]
    resp = hostd_rpc({
        "cmd": "tv_play_video",
        "target": str(resolved),
        "title": title,
        "subtitle": f"Lokal film ({resolved.suffix.lstrip('.').upper()}) • HDMI",
        "pin": pin,
        "admin_bypass": is_adm,
    })
    if not resp.get("ok"):
        if resp.get("error_code") == "invalid_room_pin":
            return _record_room_pin_failure(
                actor_ip,
                bool(pin),
                "Krever 4-sifret Rom-PIN fra TV-skjermen eller Admin i Møteromsmodus.",
            )
        return jsonify({"ok": False, "error": "Kunne ikke starte lokal film på HDMI."}), 502
    if not is_adm and pin:
        log_audit_event("room_pin_ok", actor_ip)
    return jsonify({"ok": True, "status": _enrich_status(resp.get("status", {}))})


@player_api_bp.post("/tv/control")
@lan_session_required
def player_tv_control():
    """Fjernkontroll for aktiv HDMI-video (pause/fortsett, undertekster, lydspor)."""
    body = request.get_json(silent=True) or {}
    action = str(body.get("action") or "").strip().lower()
    if action not in {"toggle_pause", "subtitles", "audio_track"}:
        return jsonify({"ok": False, "error": "Ugyldig TV-kontrollkommando."}), 400

    if not is_admin_authenticated():
        tok = extract_verified_cast_token()
        chk = hostd_rpc({"cmd": "tv_check_access", "cast_token": tok})
        if chk.get("ok"):
            src = str(chk.get("source") or "")
            if src == "screencast" and not chk.get("owns_cast"):
                return jsonify({"ok": False, "error": "Kun aktiv presentatør eller Admin kan styre pågående skjermdeling."}), 403
            if chk.get("require_pin") and not chk.get("owns_cast"):
                return jsonify({"ok": False, "error": "Krever Admin eller aktiv presentasjonsøkt i Møteromsmodus."}), 403

    resp = hostd_rpc({"cmd": "tv_control", "action": action})
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": "Kunne ikke utføre TV-kommando."}), 502
    if isinstance(resp.get("status"), dict):
        resp["status"] = _enrich_status(resp["status"])
    return jsonify(resp)


@player_api_bp.post("/tv/receivers")
@lan_session_required
def player_tv_toggle_receiver():
    """Skrur AirPlay TV (UxPlay), BLE-nærhetsfyr, Miracast/MS-MICE eller DLNA-mottaker av eller på."""
    body = request.get_json(silent=True) or {}
    receiver = str(body.get("receiver") or "").strip().lower()
    if receiver not in {"uxplay", "dlna", "mice", "ble"}:
        return jsonify({"ok": False, "error": "Ugyldig TV-mottaker."}), 400

    # I låst møteromsmodus må en uinnlogget gjest ikke kunne slå av mottakerne for andre møtedeltakere
    is_adm = is_admin_authenticated()
    if not is_adm:
        conf_check = hostd_rpc({"cmd": "tv_conference_get", "include_pin": False})
        if conf_check.get("tv", {}).get("conference", {}).get("require_pin"):
            return jsonify({"ok": False, "error": "Krever Admin-innlogging når Møteromsmodus er aktiv."}), 401

    enabled = bool(body.get("enabled", True))
    resp = hostd_rpc({
        "cmd": "tv_receiver_set",
        "receiver": receiver,
        "enabled": enabled,
        "include_pin": is_adm,
    })
    if not resp.get("ok"):
        return jsonify({
            "ok": False,
            "error": "Kunne ikke endre status for TV-mottaker (sjekk at pakken er installert på Pi-en).",
        }), 502
    if isinstance(resp.get("status"), dict):
        resp["status"] = _enrich_status(resp["status"])
    return jsonify(resp)


@player_api_bp.post("/tv/webrtc/offer")
@lan_session_required
def player_tv_webrtc_offer():
    """Forhandler lav-latens LAN WebRTC-skjermdeling (SDP offer -> answer) mot hostd GStreamer webrtcbin."""
    actor_ip = (request.remote_addr or "unknown").strip()
    is_adm = is_admin_authenticated()

    body = request.get_json(silent=True) or {}
    sdp = str(body.get("sdp") or "").strip()
    label = str(body.get("label") or "PC / Nettleser Skjermdeling").strip()[:120]
    pin = str(body.get("pin") or "").strip()[:8]

    if (
        not sdp
        or len(sdp) > 65_536
        or "v=0" not in sdp
        or "m=video" not in sdp
        or "a=fingerprint:" not in sdp
    ):
        return jsonify({"ok": False, "error": "Ugyldig WebRTC SDP-tilbud."}), 400

    pin_err = _verify_room_pin_serialized(
        actor_ip,
        pin,
        is_adm,
        True,
        "Feil 4-sifret Rom-PIN. Se koden på TV-skjermen i møterommet.",
    )
    if pin_err is not None:
        return pin_err

    resp = hostd_rpc(
        {
            "cmd": "tv_webrtc_offer",
            "sdp": sdp,
            "label": label,
            "pin": pin,
            "admin_bypass": is_adm,
        },
        timeout=18.0,
    )
    if not resp.get("ok"):
        if resp.get("error_code") == "invalid_room_pin":
            with get_ip_pin_stripe_lock(actor_ip):
                return _record_room_pin_failure(
                    actor_ip,
                    True,
                    "Feil 4-sifret Rom-PIN. Se koden på TV-skjermen i møterommet.",
                )
        status_code = 503 if resp.get("unavailable") else 502
        return jsonify({
            "ok": False,
            "unavailable": bool(resp.get("unavailable", False)),
            "error": str(resp.get("error") or "WebRTC-mottaker utilgjengelig."),
        }), status_code

    if not is_adm and pin:
        log_audit_event("room_pin_ok", actor_ip)
    raw_cast_tok = str(resp.get("cast_token") or "")
    session["cast_token"] = raw_cast_tok
    return jsonify({
        "ok": True,
        "type": "answer",
        "sdp": str(resp.get("sdp") or ""),
        "cast_session_token": issue_cast_session_token(raw_cast_tok),
        "status": _enrich_status(resp.get("status", {})),
    })


@player_api_bp.post("/tv/screencast/start")
@lan_session_required
def player_tv_screencast_start():
    """Starter lav-latens mottaker på HDMI for trådløs PC/Mac/Linux skjermdeling fra nettleseren (med PIN-sjekk)."""
    actor_ip = (request.remote_addr or "unknown").strip()
    is_adm = is_admin_authenticated()

    body = request.get_json(silent=True) or {}
    label = str(body.get("label") or "PC / Nettleser Skjermdeling").strip()[:120]
    pin = str(body.get("pin") or "").strip()[:8]

    pin_err = _verify_room_pin_serialized(
        actor_ip,
        pin,
        is_adm,
        True,
        "Feil 4-sifret Rom-PIN. Se koden på TV-skjermen i møterommet.",
    )
    if pin_err is not None:
        return pin_err

    resp = hostd_rpc({
        "cmd": "tv_screencast_start",
        "label": label,
        "pin": pin,
        "admin_bypass": is_adm,
    }, timeout=15.0)
    if not resp.get("ok"):
        if resp.get("error_code") == "invalid_room_pin":
            with get_ip_pin_stripe_lock(actor_ip):
                return _record_room_pin_failure(
                    actor_ip,
                    True,
                    "Feil 4-sifret Rom-PIN. Se koden på TV-skjermen i møterommet.",
                )
        err_msg = str(resp.get("error") or "Kunne ikke klargjøre HDMI-skjermdeling.")
        return jsonify({"ok": False, "error": err_msg}), 502

    if not is_adm and pin:
        log_audit_event("room_pin_ok", actor_ip)
    raw_cast_tok = str(resp.get("cast_token") or "")
    session["cast_token"] = raw_cast_tok
    return jsonify({
        "ok": True,
        "cast_session_token": issue_cast_session_token(raw_cast_tok),
        "status": _enrich_status(resp.get("status", {})),
    })


@player_api_bp.post("/tv/screencast/chunk")
@lan_session_required
def player_tv_screencast_chunk():
    """Mottar 200–250ms binære WebM/fMP4-skjermdelingspakker og sender dem atomisk til hostd over UNIX-socket."""
    if not is_admin_authenticated():
        tok = extract_verified_cast_token()
        if not tok:
            return jsonify({"ok": False, "error": "Ikke autorisert for aktiv skjermdelingsøkt."}), 403
        chk = hostd_rpc({"cmd": "tv_check_access", "cast_token": tok})
        if not chk.get("owns_cast"):
            return jsonify({"ok": False, "error": "Skjermdelingsøkten er avsluttet eller overtatt."}), 403

    chunk = request.get_data(cache=False)
    if not chunk:
        return jsonify({"ok": True, "bytes": 0})
    if len(chunk) > 2_800_000:
        return jsonify({"ok": False, "error": "Videopakke er for stor."}), 413

    if current_app.config["ENV_MODE"] == "dev":
        return jsonify({"ok": True, "bytes": len(chunk)})

    run_dir: Path = current_app.config["RUN_DIR"]
    try:
        sock_path = resolve_contained_path(run_dir, "screencast.sock")
        st_mode = sock_path.stat().st_mode
    except (ValidationError, OSError):
        return jsonify({"ok": False, "error": "Skjermdelingskanal er ikke aktiv."}), 409

    if not stat.S_ISSOCK(st_mode):
        return jsonify({"ok": False, "error": "Ugyldig mottakerkanal."}), 409

    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(3.0)
            client.connect(str(sock_path))
            client.sendall(chunk)
        return jsonify({"ok": True, "bytes": len(chunk)})
    except OSError:
        return jsonify({"ok": False, "error": "Skjermdelingskanalen ble lukket av TV-mottakeren."}), 409


@player_api_bp.post("/tv/screencast/stop")
@lan_session_required
def player_tv_screencast_stop():
    if not is_admin_authenticated():
        tok = extract_verified_cast_token()
        chk = hostd_rpc({"cmd": "tv_check_access", "cast_token": tok})
        if not chk.get("owns_cast"):
            return jsonify({"ok": False, "error": "Ikke autorisert til å stoppe pågående presentasjon."}), 403
    session.pop("cast_token", None)
    resp = hostd_rpc({"cmd": "stop"})
    return jsonify({"ok": bool(resp.get("ok")), "status": _enrich_status(resp.get("status", {}))})


# --- Sanntids Analoge VU-metere & 24-bånds Spektrum, Midio TrueRoom, NRK Fra Start, Platespiller & Synkron Flåte ---
@player_api_bp.get("/viz")
@lan_session_required
def player_audio_viz():
    """Returnerer sanntids venstre/høyre VU (dB + peak), 24-bånds frekvensspekter og 3D-historikk fra PipeWire-bussen."""
    resp = hostd_rpc({"cmd": "get_audio_viz"}, timeout=1.8)
    if not resp.get("ok"):
        return jsonify({"ok": False, "viz": {"active": False, "vu_l_db": -45.0, "vu_r_db": -45.0, "spectrum": [0.0] * 24}})
    return jsonify({"ok": True, "viz": resp.get("viz", {})})


@player_api_bp.post("/tv/viz")
@lan_session_required
def player_set_tv_viz():
    """Hurtigbytte av TV «Nå spilles»-visualisering (cover, vu, spectrum, spectrum3d, lyrics) direkte fra spilleren."""
    body = request.get_json(silent=True) or {}
    mode = str(body.get("mode") or "cover").strip().lower()
    if mode not in {"cover", "vu", "spectrum", "spectrum3d", "lyrics"}:
        return jsonify({"ok": False, "error": "Ugyldig TV-visningsmodus."}), 400
    resp = hostd_rpc({"cmd": "set_tv_viz", "mode": mode}, timeout=3.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke endre TV-visning.")}), 502
    if isinstance(resp.get("status"), dict):
        resp["status"] = _enrich_status(resp["status"])
    return jsonify(resp)


@player_api_bp.post("/eq/trueroom/start")
@lan_session_required
def player_trueroom_start():
    """Starter 12-sekunders logaritmisk romkalibreringssveip (Midio TrueRoom)."""
    body = request.get_json(silent=True) or {}
    out_key = str(body.get("output_key") or "").strip()[:80] or None
    resp = hostd_rpc({"cmd": "trueroom_start", "output_key": out_key}, timeout=12.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke starte TrueRoom-sveip.")}), 502
    if isinstance(resp.get("status"), dict):
        resp["status"] = _enrich_status(resp["status"])
    return jsonify(resp)


@player_api_bp.post("/eq/trueroom/finish")
@lan_session_required
def player_trueroom_finish():
    """Fullfører eller avbryter Midio TrueRoom og lagrer 10-bånds romkorreksjonskurve på aktiv lydutgang."""
    body = request.get_json(silent=True) or {}
    apply_curve = bool(body.get("apply", False))
    out_key = str(body.get("output_key") or "").strip()[:80] or None
    raw_bands = body.get("correction_bands")
    clean_bands: list[float] | None = None
    if isinstance(raw_bands, list) and len(raw_bands) == 10:
        try:
            clean_bands = [round(max(-12.0, min(12.0, float(x))), 1) for x in raw_bands]
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "Ugyldige korreksjonsverdier."}), 400

    resp = hostd_rpc(
        {
            "cmd": "trueroom_finish",
            "apply": apply_curve,
            "output_key": out_key,
            "correction_bands": clean_bands,
        },
        timeout=10.0,
    )
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke lagre TrueRoom-kurve.")}), 502
    if apply_curve and clean_bands is not None:
        with get_db_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO app_settings (key, value_json, updated_at)
                    VALUES ('dsp_eq', %s::jsonb, NOW())
                    ON CONFLICT (key) DO UPDATE SET value_json = EXCLUDED.value_json, updated_at = NOW()
                    """,
                    (json.dumps({"profile": "custom", "managed_by_eq_engine": True}),),
                )
            conn.commit()
    if isinstance(resp.get("status"), dict):
        resp["status"] = _enrich_status(resp["status"])
    return jsonify(resp)


@player_api_bp.get("/nrk/guide")
@lan_session_required
def player_nrk_live_guide():
    """Returnerer pågående program, tidslinje og fremdriftsprosent for alle aktive NRK-radiokanaler."""
    from app.services.nrk_live_guide import fetch_nrk_guide_batch, normalize_nrk_channel_id

    raw_channels = str(request.args.get("channels") or "").strip()
    if raw_channels:
        ch_list = [c.strip() for c in raw_channels.split(",") if c.strip()]
    else:
        with get_db_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT slug, nrk_channel_id, stream_url
                    FROM stations
                    WHERE is_active = TRUE AND (nrk_channel_id != '' OR category = 'nrk')
                    ORDER BY is_favorite DESC, favorite_order ASC
                    LIMIT 18
                    """
                )
                rows = cur.fetchall()
        ch_list = [
            normalize_nrk_channel_id(str(r.get("nrk_channel_id") or ""), str(r.get("stream_url") or ""))
            for r in rows
        ]
    programs = fetch_nrk_guide_batch([c for c in ch_list if c])
    return jsonify({"ok": True, "programs": programs})


@player_api_bp.post("/nrk/restart")
@lan_session_required
def player_nrk_restart_from_beginning():
    """Starter pågående NRK-radioprogram sømløst fra første sekund via On-Demand eller 3-timers HLS DVR."""
    from app.services.nrk_live_guide import normalize_nrk_channel_id, resolve_nrk_restart_playback

    body = request.get_json(silent=True) or {}
    station_id = body.get("station_id")
    raw_ch = str(body.get("nrk_channel_id") or "").strip()
    station_name = str(body.get("station_name") or "").strip()[:80]

    with get_db_conn() as conn:
        with conn.cursor() as cur:
            if station_id is not None:
                cur.execute(
                    "SELECT id, name, nrk_channel_id, stream_url FROM stations WHERE id = %s AND is_active = TRUE",
                    (int(station_id),),
                )
                row = cur.fetchone()
                if row:
                    station_name = str(row["name"])
                    raw_ch = normalize_nrk_channel_id(str(row.get("nrk_channel_id") or ""), str(row.get("stream_url") or ""))
            elif not raw_ch:
                st_resp = hostd_rpc({"cmd": "status"})
                cur_st = (st_resp.get("status") or {}).get("station") or {}
                station_name = station_name or str(cur_st.get("name") or "")
                raw_ch = normalize_nrk_channel_id(str(cur_st.get("nrk_channel_id") or ""), str(cur_st.get("stream_url") or ""))

    try:
        rst = resolve_nrk_restart_playback(raw_ch, station_name=station_name)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    play_resp = hostd_rpc(
        {
            "cmd": "play_podcast",
            "episode": {
                "episode_uid": f"nrk_dvr:{rst['program_id']}",
                "feed_title": rst["feed_title"],
                "title": rst["title"],
                "subtitle": rst["subtitle"],
                "audio_url": rst["audio_url"],
                "persistent_url": rst["audio_url"],
                "duration_sec": int(rst.get("duration_sec") or 0),
                "start_sec": 0,
            },
        },
        timeout=14.0,
    )
    if not play_resp.get("ok"):
        return jsonify({"ok": False, "error": play_resp.get("error", "Kunne ikke starte programmet fra begynnelsen.")}), 502
    return jsonify({
        "ok": True,
        "restarted": rst,
        "status": _enrich_status(play_resp.get("status", {})),
    })


@player_api_bp.get("/linein")
@lan_session_required
def player_linein_status():
    resp = hostd_rpc({"cmd": "linein_status"}, timeout=4.0)
    return jsonify({"ok": bool(resp.get("ok")), "line_in": resp.get("line_in", {})})


@player_api_bp.post("/linein/start")
@lan_session_required
def player_linein_start():
    body = request.get_json(silent=True) or {}
    preset_id = int(body.get("preset_id") or 0)
    preset_speakers: list[dict[str, Any]] | None = None
    if preset_id > 0:
        with get_db_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT speakers_json FROM room_presets WHERE id = %s", (preset_id,))
                row = cur.fetchone()
                if row and isinstance(row.get("speakers_json"), list):
                    preset_speakers = list(row["speakers_json"])
    resp = hostd_rpc({"cmd": "linein_start", "preset_speakers": preset_speakers}, timeout=14.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Fant ingen tilkoblet USB-platespiller eller Line-In.")}), 400
    return jsonify({"ok": True, "line_in": resp.get("line_in", {}), "status": _enrich_status(resp.get("status", {}))})


@player_api_bp.post("/linein/simulate")
@lan_session_required
def player_linein_simulate():
    resp = hostd_rpc({"cmd": "linein_simulate", "duration_sec": 20.0}, timeout=10.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": "Kunne ikke simulere vinylsignal."}), 502
    return jsonify({"ok": True, "line_in": resp.get("line_in", {}), "status": _enrich_status(resp.get("status", {}))})


@player_api_bp.post("/fleet/group")
@lan_session_required
def player_fleet_sync_group():
    """Ett-klikks «Grupper alle bokser»: synkroniserer flere Midio-bokser på LAN over felles OwnTone RAOP-klokke."""
    body = request.get_json(silent=True) or {}
    enable = bool(body.get("enable", True))
    group_vol = body.get("group_volume")
    raw_names = body.get("peer_names") if isinstance(body.get("peer_names"), list) else []
    peer_names = [str(x).strip()[:64] for x in raw_names if str(x).strip()]

    # Hvis naboboksen er paret og spiller en separat lokal strøm, send høflig stopp før vi kobler inn synkron RAOP
    if enable:
        id_resp = hostd_rpc({"cmd": "device_identity_get"}, timeout=3.0)
        dev_name = str((id_resp.get("identity") or {}).get("display_name") or "Midio")
        with get_db_conn() as conn:
            fleet_cfg = get_or_create_fleet_identity(conn, dev_name)
        peers_map = fleet_cfg.get("peers") or {}
        for _pid, peer in peers_map.items():
            if not isinstance(peer, dict):
                continue
            p_disp = str(peer.get("display_name") or "").strip()
            if peer_names and p_disp.lower() not in {n.lower() for n in peer_names}:
                continue
            target_host = str(peer.get("host") or peer.get("hostname_local") or peer.get("last_ip") or "").strip()
            secret_hex = str(peer.get("secret_hex") or "")
            if target_host and len(secret_hex) == 64:
                try:
                    call_peer_json(
                        target_host,
                        "/api/player/fleet/remote-exec",
                        method="POST",
                        payload={"action": "stop"},
                        self_id=str(fleet_cfg["self_id"]),
                        secret_hex=secret_hex,
                        timeout=2.5,
                    )
                except Exception:
                    pass

    resp = hostd_rpc(
        {
            "cmd": "fleet_sync_group",
            "peer_names": peer_names or None,
            "enable": enable,
            "group_volume": (int(group_vol) if group_vol is not None else None),
        },
        timeout=18.0,
    )
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke gruppere Midio-boksene.")}), 400
    if isinstance(resp.get("status"), dict):
        resp["status"] = _enrich_status(resp["status"])
    return jsonify(resp)


# --- 8. Vinyl-ID, Live Lyrics, 2.1 Subwoofer-delefilter, NAS Musikk, USB CD, RTL-SDR DAB+/FM & Fest-Jukebox ---
@player_api_bp.post("/vinyl-id/identify")
@lan_session_required
def player_vinyl_id_identify():
    resp = hostd_rpc({"cmd": "vinyl_id_identify"}, timeout=8.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke starte Vinyl-ID.")}), 400
    if isinstance(resp.get("status"), dict):
        resp["status"] = _enrich_status(resp["status"])
    return jsonify(resp)


@player_api_bp.get("/lyrics")
@lan_session_required
def player_get_live_lyrics():
    payload: dict[str, Any] = {"cmd": "lyrics_lookup"}
    for key in ("artist", "title", "album", "source"):
        val = request.args.get(key)
        if val is not None:
            payload[key] = str(val).strip()[:160]
    if request.args.get("duration_sec"):
        try:
            payload["duration_sec"] = int(request.args["duration_sec"])
        except ValueError:
            pass
    resp = hostd_rpc(payload, timeout=7.5)
    if not resp.get("ok"):
        return jsonify({"ok": False, "lyrics": {"found": False, "lines": [], "plain_lines": []}}), 200
    return jsonify(resp)


@player_api_bp.post("/lyrics/offset")
@lan_session_required
def player_set_lyrics_offset():
    body = request.get_json(silent=True) or {}
    try:
        off = max(-15.0, min(15.0, float(body.get("offset_sec", 0.0))))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Ugyldig tidsjustering."}), 400
    resp = hostd_rpc({"cmd": "lyrics_offset", "offset_sec": off}, timeout=4.0)
    return jsonify(resp)


@player_api_bp.post("/eq/crossover")
@lan_session_required
def player_set_subwoofer_crossover():
    body = request.get_json(silent=True) or {}
    cfg_in = body.get("config") if isinstance(body.get("config"), dict) else body
    resp = hostd_rpc({"cmd": "set_crossover", "config": cfg_in}, timeout=8.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke oppdatere 2.1 Subwoofer-delefilter.")}), 400
    if isinstance(resp.get("status"), dict):
        resp["status"] = _enrich_status(resp["status"])
    return jsonify(resp)


@player_api_bp.get("/nas/browse")
@lan_session_required
def player_nas_browse():
    from app.services.nas_music import (
        browse_nas_library,
        load_music_smb_config,
        load_nas_config,
        public_music_smb_view,
        public_nas_config_view,
        resolve_nas_server_config,
    )

    section = str(request.args.get("section") or "recent").strip().lower()
    if section not in {"recent", "albums", "playlists"}:
        section = "recent"
    q = str(request.args.get("q") or "").strip()[:90]
    album_id = str(request.args.get("album_id") or "").strip()[:160]
    playlist_id = str(request.args.get("playlist_id") or "").strip()[:160]
    server_id = str(request.args.get("server_id") or "").strip()[:32]

    with get_db_conn() as conn:
        cfg = load_nas_config(conn)
        smb_cfg = load_music_smb_config(conn)

    srv_cfg = resolve_nas_server_config(cfg, server_id=server_id)
    nas_pub = public_nas_config_view(cfg)
    if srv_cfg.get("id"):
        nas_pub["selected_server_id"] = srv_cfg["id"]
        nas_pub["server_label"] = srv_cfg.get("server_label") or nas_pub["server_label"]

    lib_resp = hostd_rpc({"cmd": "library_list", "query": q})
    all_lib_tracks = lib_resp.get("tracks", []) if lib_resp.get("ok") else []
    smb_mount = lib_resp.get("smb_mount", {}) if lib_resp.get("ok") and isinstance(lib_resp.get("smb_mount"), dict) else {"mounted": False}
    smb_pub = public_music_smb_view(smb_cfg, mount_status=smb_mount)
    smb_pub["mount"] = smb_mount
    smb_tracks = [
        tr for tr in all_lib_tracks
        if isinstance(tr, dict) and (tr.get("is_smb") or str(tr.get("folder") or "") == "SMB" or str(tr.get("folder") or "").startswith("SMB/"))
    ]

    if not srv_cfg.get("enabled") or not srv_cfg.get("base_url"):
        return jsonify({
            "ok": True,
            "configured": False,
            "nas": nas_pub,
            "smb": smb_pub,
            "smb_tracks": smb_tracks,
            "smb_folders": _library_folders_summary(smb_tracks),
            "albums": [],
            "playlists": [],
            "tracks": [],
        })
    try:
        data = browse_nas_library(srv_cfg, section=section, query=q, album_id=album_id, playlist_id=playlist_id)
        data["nas"] = nas_pub
        data["smb"] = smb_pub
        data["smb_tracks"] = smb_tracks
        data["smb_folders"] = _library_folders_summary(smb_tracks)
        return jsonify(data)
    except ValidationError as exc:
        return jsonify({
            "ok": False,
            "configured": True,
            "nas": nas_pub,
            "smb": smb_pub,
            "smb_tracks": smb_tracks,
            "smb_folders": _library_folders_summary(smb_tracks),
            "error": str(exc),
        }), 400


@player_api_bp.get("/nas/cover/<path:cover_id>")
def player_nas_cover_proxy(cover_id: str):
    """Lokal cover-proxy for Navidrome / Subsonic / Jellyfin under streng 'self' CSP."""
    from app.services.nas_music import fetch_nas_cover_bytes, load_nas_config, resolve_nas_server_config

    clean_id = (cover_id or "").strip()[:160]
    server_id = str(request.args.get("server_id") or "").strip()[:32]
    cache_key = f"nas_cov::{server_id}::{clean_id}"
    now = time.time()
    with _ARTWORK_CACHE_LOCK:
        hit = _ARTWORK_CACHE.get(cache_key)
        if hit and hit[0] > now:
            _ARTWORK_CACHE.move_to_end(cache_key)
            return Response(hit[1], mimetype=hit[2], headers={"Cache-Control": "private, max-age=7200"})

    with get_db_conn() as conn:
        cfg = load_nas_config(conn)
    srv_cfg = resolve_nas_server_config(cfg, server_id=server_id)
    if not srv_cfg.get("enabled") or not srv_cfg.get("base_url"):
        return Response(b"", status=404)
    try:
        raw_bytes, _ct = fetch_nas_cover_bytes(srv_cfg, clean_id)
    except Exception:
        return Response(b"", status=404)

    mime = "image/png" if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n") else ("image/webp" if raw_bytes[:4] == b"RIFF" else "image/jpeg")
    with _ARTWORK_CACHE_LOCK:
        _ARTWORK_CACHE[cache_key] = (now + 7200.0, raw_bytes, mime)
        while len(_ARTWORK_CACHE) > 80:
            _ARTWORK_CACHE.popitem(last=False)
    return Response(raw_bytes, mimetype=mime, headers={"Cache-Control": "private, max-age=7200"})


@player_api_bp.post("/nas/play")
@lan_session_required
def player_nas_play():
    from app.services.nas_music import browse_nas_library, build_nas_stream_url, load_nas_config, resolve_nas_server_config

    body = request.get_json(silent=True) or {}
    server_id = str(body.get("server_id") or "").strip()[:32]
    with get_db_conn() as conn:
        cfg = load_nas_config(conn)
    srv_cfg = resolve_nas_server_config(cfg, server_id=server_id)
    if not srv_cfg.get("enabled") or not srv_cfg.get("base_url"):
        return jsonify({"ok": False, "error": "NAS-musikkbibliotek er ikke aktivert ennå."}), 400

    album_id = str(body.get("album_id") or "").strip()[:160]
    playlist_id = str(body.get("playlist_id") or "").strip()[:160]
    start_index = max(0, int(body.get("start_index") or 0))

    try:
        if album_id or playlist_id:
            b_res = browse_nas_library(srv_cfg, album_id=album_id, playlist_id=playlist_id)
            tracks = list(b_res.get("tracks") or [])
            if not tracks:
                return jsonify({"ok": False, "error": "Fant ingen lydspor i albumet/spillelisten."}), 404
            idx = min(len(tracks) - 1, start_index)
            first = dict(tracks[idx])
            first["stream_url"] = build_nas_stream_url(srv_cfg, str(first["id"]))
            rest = []
            for qt in tracks[idx + 1 : idx + 120]:
                q_copy = dict(qt)
                q_copy["stream_url"] = build_nas_stream_url(srv_cfg, str(qt["id"]))
                rest.append(q_copy)
            resp = hostd_rpc({"cmd": "play_nas_track", "track": first, "queue_rest": rest}, timeout=12.0)
        else:
            track_id = str(body.get("track_id") or body.get("id") or "").strip()[:160]
            stream_url = build_nas_stream_url(srv_cfg, track_id)
            tr_payload = {
                "id": track_id,
                "stream_url": stream_url,
                "title": str(body.get("title") or "NAS-spor")[:180],
                "artist": str(body.get("artist") or "NAS")[:140],
                "album": str(body.get("album") or "")[:160],
                "codec": str(body.get("codec") or "FLAC")[:16],
                "bitrate": int(body.get("bitrate") or 0),
                "duration_sec": max(0, int(body.get("duration_sec") or 0)),
                "server_label": str(srv_cfg.get("server_label") or "NAS Musikk"),
            }
            resp = hostd_rpc({"cmd": "play_nas_track", "track": tr_payload}, timeout=12.0)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke starte NAS-avspilling.")}), 502
    return jsonify({"ok": True, "status": _enrich_status(resp.get("status", {}))})


@player_api_bp.get("/cd")
@lan_session_required
def player_cd_status():
    resp = hostd_rpc({"cmd": "cd_status"}, timeout=5.0)
    return jsonify({"ok": bool(resp.get("ok")), "usb_cd": resp.get("usb_cd", {})})


@player_api_bp.post("/cd/rescan")
@lan_session_required
def player_cd_rescan():
    resp = hostd_rpc({"cmd": "cd_rescan"}, timeout=8.0)
    if isinstance(resp.get("status"), dict):
        resp["status"] = _enrich_status(resp["status"])
    return jsonify(resp)


@player_api_bp.post("/cd/play")
@lan_session_required
def player_cd_play():
    body = request.get_json(silent=True) or {}
    try:
        track_num = max(1, min(99, int(body.get("track_num") or 1)))
    except (TypeError, ValueError):
        track_num = 1
    try:
        start_offset_sec = max(0.0, min(7200.0, float(body.get("start_offset_sec") or 0.0)))
    except (TypeError, ValueError):
        start_offset_sec = 0.0
    resume = bool(body.get("resume", False))
    resp = hostd_rpc(
        {
            "cmd": "cd_play",
            "track_num": track_num,
            "start_offset_sec": start_offset_sec,
            "resume": resume,
        },
        timeout=14.0,
    )
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke spille av lyd-CD.")}), 400
    return jsonify({"ok": True, "usb_cd": resp.get("usb_cd", {}), "status": _enrich_status(resp.get("status", {}))})


@player_api_bp.post("/cd/mode")
@lan_session_required
def player_cd_mode():
    body = request.get_json(silent=True) or {}
    rpc_req: dict[str, Any] = {"cmd": "cd_mode"}
    if "shuffle" in body and body["shuffle"] is not None:
        rpc_req["shuffle"] = bool(body["shuffle"])
    if "repeat" in body and body["repeat"] is not None:
        rep = str(body["repeat"]).strip().lower()
        if rep not in {"off", "one", "all"}:
            return jsonify({"ok": False, "error": "Ugyldig repeat-modus (off, one, all)."}), 400
        rpc_req["repeat"] = rep
    resp = hostd_rpc(rpc_req, timeout=5.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke oppdatere CD-modus.")}), 400
    return jsonify({"ok": True, "usb_cd": resp.get("usb_cd", {}), "status": _enrich_status(resp.get("status", {}))})


@player_api_bp.post("/cd/rip")
@lan_session_required
def player_cd_rip():
    body = request.get_json(silent=True) or {}
    storage = "nas" if str(body.get("storage") or "local").strip().lower() == "nas" else "local"
    resp = hostd_rpc({"cmd": "cd_rip", "storage": storage}, timeout=10.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error") or resp.get("message") or "Kunne ikke starte FLAC-ripping."}), 400
    return jsonify(resp)


@player_api_bp.post("/cd/cancel-rip")
@lan_session_required
def player_cd_cancel_rip():
    resp = hostd_rpc({"cmd": "cd_cancel_rip"}, timeout=6.0)
    return jsonify(resp)


@player_api_bp.post("/cd/eject")
@lan_session_required
def player_cd_eject():
    resp = hostd_rpc({"cmd": "cd_eject"}, timeout=8.0)
    if isinstance(resp.get("status"), dict):
        resp["status"] = _enrich_status(resp["status"])
    return jsonify(resp)


@player_api_bp.get("/rtlsdr")
@lan_session_required
def player_rtlsdr_status():
    resp = hostd_rpc({"cmd": "rtlsdr_status"}, timeout=5.0)
    return jsonify({"ok": bool(resp.get("ok")), "rtlsdr": resp.get("rtlsdr", {})})


@player_api_bp.post("/rtlsdr/fm")
@lan_session_required
def player_rtlsdr_play_fm():
    body = request.get_json(silent=True) or {}
    try:
        mhz = round(max(87.5, min(108.0, float(body.get("mhz", 91.8)))), 1)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Ugyldig FM-frekvens (87.5–108.0 MHz)."}), 400
    label = str(body.get("label") or f"FM {mhz:.1f} MHz").strip()[:64]
    resp = hostd_rpc({"cmd": "rtlsdr_play_fm", "mhz": mhz, "label": label}, timeout=12.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke starte FM-mottaker.")}), 400
    return jsonify({"ok": True, "rtlsdr": resp.get("rtlsdr", {}), "status": _enrich_status(resp.get("status", {}))})


@player_api_bp.post("/rtlsdr/dab")
@lan_session_required
def player_rtlsdr_play_dab():
    body = request.get_json(silent=True) or {}
    block = str(body.get("block") or "12D").strip().upper()[:4]
    sid = str(body.get("sid") or "").strip()[:20]
    label = str(body.get("label") or "").strip()[:64]
    resp = hostd_rpc({"cmd": "rtlsdr_play_dab", "block": block, "sid": sid, "label": label}, timeout=14.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke starte DAB+-mottak.")}), 400
    return jsonify({"ok": True, "rtlsdr": resp.get("rtlsdr", {}), "status": _enrich_status(resp.get("status", {}))})


@player_api_bp.post("/rtlsdr/scan")
@lan_session_required
def player_rtlsdr_scan_dab():
    resp = hostd_rpc({"cmd": "rtlsdr_scan_dab"}, timeout=8.0)
    return jsonify({"ok": bool(resp.get("ok")), "rtlsdr": resp.get("rtlsdr", {})})


# --- Sosial «Jukebox / Fest-kø» (Vertskontroller + Sikrede Gjeste-endepunkter for /jukebox) ---
@player_api_bp.post("/jukebox/config")
@lan_session_required
def player_jukebox_host_toggle():
    body = request.get_json(silent=True) or {}
    resp = hostd_rpc({"cmd": "jukebox_config", "config": body}, timeout=6.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": "Kunne ikke oppdatere Fest-Jukebox."}), 400
    return jsonify(resp)


@player_api_bp.post("/queue/next")
@lan_session_required
def player_queue_next():
    resp = hostd_rpc({"cmd": "queue_next"}, timeout=12.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Køen er tom.")}), 400
    if isinstance(resp.get("status"), dict):
        resp["status"] = _enrich_status(resp["status"])
    return jsonify(resp)


@player_api_bp.post("/queue/remove")
@lan_session_required
def player_queue_remove():
    body = request.get_json(silent=True) or {}
    resp = hostd_rpc({"cmd": "queue_remove", "item_id": str(body.get("item_id") or "")}, timeout=5.0)
    return jsonify(resp)


@player_api_bp.post("/queue/clear")
@lan_session_required
def player_queue_clear():
    resp = hostd_rpc({"cmd": "queue_clear"}, timeout=5.0)
    return jsonify(resp)


def _verify_jukebox_guest_access() -> tuple[bool, dict[str, Any], str]:
    jb_resp = hostd_rpc({"cmd": "jukebox_status", "include_pin": True}, timeout=4.0)
    jb = jb_resp.get("jukebox") if jb_resp.get("ok") else {}
    if not isinstance(jb, dict) or not jb.get("enabled"):
        return False, {}, "Fest-Jukebox er ikke aktiv akkurat nå."
    if is_admin_authenticated() or not jb.get("require_pin", True):
        return True, jb, ""
    expected = str(jb.get("pin_code") or "")
    if session.get("jukebox_guest_ok") and str(session.get("jukebox_verified_pin") or "") == expected:
        return True, jb, ""
    return False, jb, "Oppgi den 4-sifrede Fest-PIN-koden fra TV-skjermen."


@player_api_bp.post("/jukebox/guest-auth")
def player_jukebox_guest_auth():
    ip = (request.remote_addr or "0.0.0.0")[:64]
    if is_ip_rate_limited(ip):
        return jsonify({"ok": False, "error": "For mange forsøk. Vent litt og prøv igjen."}), 429

    body = request.get_json(silent=True) or {}
    pin = "".join(ch for ch in str(body.get("pin") or "") if ch.isdigit())[:4]
    jb_resp = hostd_rpc({"cmd": "jukebox_status", "include_pin": True}, timeout=4.0)
    jb = jb_resp.get("jukebox") if jb_resp.get("ok") else {}
    if not isinstance(jb, dict) or not jb.get("enabled"):
        return jsonify({"ok": False, "error": "Fest-Jukebox er deaktivert."}), 403
    expected = str(jb.get("pin_code") or "")
    if jb.get("require_pin", True) and (not pin or not expected or not secrets.compare_digest(pin, expected)):
        log_audit_event("jukebox_pin_failed", ip)
        return jsonify({"ok": False, "error": "Feil 4-sifret Fest-PIN."}), 401

    if not session.get("jukebox_guest_id"):
        session["jukebox_guest_id"] = f"g_{secrets.token_hex(6)}"
    session["jukebox_guest_ok"] = True
    session["jukebox_verified_pin"] = expected
    return jsonify({"ok": True})


@player_api_bp.get("/jukebox/guest-state")
def player_jukebox_guest_state():
    ok_acc, jb, err = _verify_jukebox_guest_access()
    if not ok_acc:
        return jsonify({"ok": False, "pin_required": bool(jb.get("enabled")), "enabled": bool(jb.get("enabled")), "error": err}), 401
    st_resp = hostd_rpc({"cmd": "status"}, timeout=4.0)
    st = _enrich_status(st_resp.get("status", {})) if st_resp.get("ok") else {}
    tr = st.get("track") or {}
    station = st.get("station") or {}
    return jsonify({
        "ok": True,
        "enabled": True,
        "now_playing": {
            "playing": bool(st.get("playing")),
            "source": str(st.get("source") or "idle"),
            "title": str(tr.get("title") or ""),
            "artist": str(tr.get("artist") or ""),
            "album": str(tr.get("album") or ""),
            "artwork_url": str(
                tr.get("live_artwork_url")
                or (f"/artwork/current?v={urllib.parse.quote(str(tr.get('artwork_file')))}" if tr.get("artwork_file") else "")
                or (f"/logos/{urllib.parse.quote(str(station.get('logo_filename')))}" if station.get("logo_filename") else "")
            ),
        },
        "queue": jb.get("queue", []),
        "allow_podcasts": bool(jb.get("allow_podcasts", True)),
        "max_per_guest": int(jb.get("max_per_guest", 5)),
    })


@player_api_bp.get("/jukebox/guest-search")
def player_jukebox_guest_search():
    from app.services.nas_music import browse_nas_library, load_nas_config
    from app.services.podcasts import search_nrk_podcasts

    ok_acc, jb, err = _verify_jukebox_guest_access()
    if not ok_acc:
        return jsonify({"ok": False, "error": err}), 401

    q = str(request.args.get("q") or "").strip()[:80]
    items: list[dict[str, Any]] = []

    # 1. Lokalt FLAC-bibliotek
    lib_resp = hostd_rpc({"cmd": "library_list", "query": q}, timeout=4.5)
    for tr in (lib_resp.get("tracks") or [])[:25]:
        if isinstance(tr, dict):
            items.append({
                "kind": "library",
                "id": str(tr.get("uri") or tr.get("path") or ""),
                "title": str(tr.get("title") or "Spor"),
                "artist": str(tr.get("artist") or "Lokalt FLAC"),
                "album": str(tr.get("album") or ""),
                "duration_sec": int(tr.get("duration_sec") or 0),
                "uri": str(tr.get("uri") or ""),
                "path": str(tr.get("path") or ""),
                "badge": "FLAC",
            })

    # 2. NAS (Navidrome / OpenSubsonic / Jellyfin – søker på tvers av alle aktive servere)
    try:
        with get_db_conn() as conn:
            nas_cfg = load_nas_config(conn)
        enabled_srvs = [
            s for s in (nas_cfg.get("servers") or [])
            if isinstance(s, dict) and s.get("enabled") and s.get("base_url")
        ]
        if not enabled_srvs and nas_cfg.get("enabled") and nas_cfg.get("base_url"):
            enabled_srvs = [nas_cfg]
        for srv_c in enabled_srvs:
            try:
                nas_res = browse_nas_library(srv_c, section="recent", query=q, limit=20)
                for nt in (nas_res.get("tracks") or [])[:20]:
                    items.append({
                        "kind": "nas",
                        "nas_track_id": str(nt["id"]),
                        "server_id": str(nt.get("server_id") or srv_c.get("id") or ""),
                        "title": nt["title"],
                        "artist": nt["artist"],
                        "album": nt.get("album", ""),
                        "duration_sec": int(nt.get("duration_sec") or 0),
                        "cover_url": nt.get("cover_url", ""),
                        "badge": f"NAS {nt.get('codec','FLAC')}",
                    })
            except Exception:
                continue
    except Exception:
        pass

    # 3. NRK Podkast-episoder (dersom tillatt og søkeord >= 2 tegn)
    if jb.get("allow_podcasts", True) and len(q) >= 2:
        try:
            nrk_res = search_nrk_podcasts(q, limit=10)
            for ep in (nrk_res.get("episodes") or [])[:10]:
                if isinstance(ep, dict) and ep.get("audio_url"):
                    items.append({
                        "kind": "podcast",
                        "episode_uid": str(ep.get("episode_uid") or ""),
                        "title": str(ep.get("title") or "Episode"),
                        "artist": str(ep.get("feed_title") or "NRK Podkast"),
                        "album": str(ep.get("subtitle") or "")[:90],
                        "duration_sec": int(ep.get("duration_sec") or 0),
                        "audio_url": str(ep["audio_url"]),
                        "badge": "NRK",
                    })
        except Exception:
            pass

    return jsonify({"ok": True, "results": items[:50]})


@player_api_bp.post("/jukebox/guest-add")
def player_jukebox_guest_add():
    from app.services.nas_music import build_nas_stream_url, load_nas_config

    ok_acc, _jb, err = _verify_jukebox_guest_access()
    if not ok_acc:
        return jsonify({"ok": False, "error": err}), 401

    if not session.get("jukebox_guest_id"):
        session["jukebox_guest_id"] = f"g_{secrets.token_hex(6)}"
    guest_id = "host" if is_admin_authenticated() else str(session["jukebox_guest_id"])

    body = request.get_json(silent=True) or {}
    kind = str(body.get("kind") or "library").strip().lower()
    guest_name = str(body.get("guest_name") or "").strip()[:28]

    item_payload: dict[str, Any] = {
        "kind": kind,
        "title": str(body.get("title") or "")[:180],
        "artist": str(body.get("artist") or "")[:140],
        "album": str(body.get("album") or "")[:140],
        "duration_sec": max(0, int(body.get("duration_sec") or 0)),
        "cover_url": str(body.get("cover_url") or "")[:300],
    }

    if kind == "nas":
        from app.services.nas_music import resolve_nas_server_config

        nas_tid = str(body.get("nas_track_id") or body.get("id") or "").strip()[:160]
        nas_srv_id = str(body.get("server_id") or "").strip()[:32]
        with get_db_conn() as conn:
            nas_cfg = load_nas_config(conn)
        srv_cfg = resolve_nas_server_config(nas_cfg, server_id=nas_srv_id)
        try:
            item_payload["stream_url"] = build_nas_stream_url(srv_cfg, nas_tid)
        except ValidationError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
    elif kind == "podcast":
        au = str(body.get("audio_url") or "").strip()
        if not au.startswith("https://"):
            return jsonify({"ok": False, "error": "Ugyldig podkast-URL."}), 400
        item_payload["audio_url"] = au
        item_payload["episode_uid"] = str(body.get("episode_uid") or "")[:140]
    else:
        uri = str(body.get("uri") or "").strip()[:300]
        path = str(body.get("path") or "").strip()[:500]
        if path and (".." in path or not path.startswith(("/var/lib/midio/owntone-media/", "/app/hostd/assets/"))):
            path = ""
        if not uri and not path:
            return jsonify({"ok": False, "error": "Ugyldig biblioteksspor."}), 400
        item_payload["uri"] = uri
        item_payload["path"] = path

    resp = hostd_rpc(
        {"cmd": "queue_add", "item": item_payload, "guest_token": guest_id, "guest_name": guest_name},
        timeout=8.0,
    )
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke legge til i fest-køen.")}), 400
    return jsonify(resp)


@player_api_bp.post("/jukebox/guest-vote")
def player_jukebox_guest_vote():
    ok_acc, _jb, err = _verify_jukebox_guest_access()
    if not ok_acc:
        return jsonify({"ok": False, "error": err}), 401
    if not session.get("jukebox_guest_id"):
        session["jukebox_guest_id"] = f"g_{secrets.token_hex(6)}"
    body = request.get_json(silent=True) or {}
    resp = hostd_rpc(
        {
            "cmd": "queue_vote",
            "item_id": str(body.get("item_id") or "")[:64],
            "guest_token": str(session["jukebox_guest_id"]),
        },
        timeout=5.0,
    )
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke stemme.")}), 400
    return jsonify(resp)


# --- 9. Låthistorikk, Kveldsmodus, Flåte-metadatasynk & Intercom / Kunngjøring ---
@player_api_bp.get("/history")
@lan_session_required
def player_track_history_get():
    try:
        lim = max(1, min(100, int(request.args.get("limit") or 100)))
    except (TypeError, ValueError):
        lim = 100
    resp = hostd_rpc({"cmd": "track_history_get", "limit": lim}, timeout=5.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "history": []}), 200
    return jsonify({"ok": True, "history": resp.get("history", [])})


@player_api_bp.delete("/history")
@lan_session_required
def player_track_history_clear():
    resp = hostd_rpc({"cmd": "track_history_clear"}, timeout=5.0)
    return jsonify({"ok": bool(resp.get("ok")), "history": []})


@player_api_bp.post("/tv/night-dim")
@lan_session_required
def player_tv_night_dim():
    body = request.get_json(silent=True) or {}
    mode = str(body.get("mode") or "cycle").strip().lower()
    if mode not in {"off", "auto", "on", "cycle"}:
        return jsonify({"ok": False, "error": "Ugyldig kveldsmodus."}), 400
    resp = hostd_rpc({"cmd": "tv_night_dim", "mode": mode}, timeout=6.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke oppdatere kveldsmodus.")}), 400
    if isinstance(resp.get("status"), dict):
        resp["status"] = _enrich_status(resp["status"])
    return jsonify(resp)


@player_api_bp.post("/intercom")
@lan_session_required
def player_intercom_announce():
    body = request.get_json(silent=True) or {}
    preset = str(body.get("preset") or "chime").strip().lower()
    if preset not in {"dinner", "doorbell", "alert", "chime"}:
        preset = "chime"
    message = str(body.get("message") or "").strip()[:140]
    audio_b64 = str(body.get("audio_b64") or "").strip()
    if len(audio_b64) > 2_400_000:
        return jsonify({"ok": False, "error": "Taleopptaket er for langt (maks ~15 sekunder)."}), 400
    also_peers = bool(body.get("also_peers", False))
    try:
        announce_volume = max(40, min(95, int(body.get("announce_volume") or 70)))
    except (TypeError, ValueError):
        announce_volume = 70
    resp = hostd_rpc(
        {
            "cmd": "intercom_announce",
            "message": message,
            "preset": preset,
            "audio_b64": audio_b64,
            "also_peers": also_peers,
            "announce_volume": announce_volume,
        },
        timeout=12.0,
    )
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke spille av kunngjøring.")}), 400
    return jsonify(resp)


@player_api_bp.post("/fleet/sync-meta")
def player_fleet_sync_meta():
    """Boks-til-boks LAN-synk av CD/Vinyl/Radio-metadata, albumcover og kunngjøringsbanner over OwnTone RAOP."""
    try:
        rem_ip = ipaddress.ip_address((request.remote_addr or "").strip())
        if not (rem_ip.is_private or rem_ip.is_loopback):
            return jsonify({"ok": False, "error": "Kun tillatt på privat LAN."}), 403
    except ValueError:
        return jsonify({"ok": False, "error": "Ugyldig avsender-IP."}), 403

    if request.headers.get("X-Midio-Fleet-Sync") != "1":
        return jsonify({"ok": False, "error": "Mangler flåte-header."}), 403

    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        return jsonify({"ok": False, "error": "Ugyldig JSON."}), 400

    cover_b64 = str(body.get("cover_b64") or "")
    if len(cover_b64) > 700_000:
        cover_b64 = ""

    rpc_payload: dict[str, Any] = {
        "cmd": "fleet_apply_peer_meta",
        "clear": bool(body.get("clear", False)),
        "master_name": str(body.get("master_name") or "Midio")[:40],
        "master_host": str(body.get("master_host") or "")[:64],
        "source_kind": str(body.get("source_kind") or "cd")[:24],
        "title": str(body.get("title") or "")[:160],
        "artist": str(body.get("artist") or "")[:140],
        "album": str(body.get("album") or "")[:160],
        "station_name": str(body.get("station_name") or "")[:80],
        "position_sec": max(0, min(86400, int(body.get("position_sec") or 0))),
        "duration_sec": max(0, min(86400, int(body.get("duration_sec") or 0))),
        "cover_b64": cover_b64,
    }
    if isinstance(body.get("announcement"), dict):
        ann_in = body["announcement"]
        ann_audio = str(ann_in.get("audio_b64") or "")
        rpc_payload["announcement"] = {
            "message": str(ann_in.get("message") or "")[:140],
            "title": str(ann_in.get("title") or "KUNNGJØRING")[:36],
            "duration_sec": max(3.0, min(20.0, float(ann_in.get("duration_sec") or 10.0))),
            "play_local": bool(ann_in.get("play_local", False)),
            "preset": str(ann_in.get("preset") or "chime")[:24],
            "announce_volume": max(40, min(95, int(ann_in.get("announce_volume") or 70))),
            "audio_b64": ann_audio if len(ann_audio) <= 1_800_000 else "",
        }
    resp = hostd_rpc(rpc_payload, timeout=8.0)
    return jsonify({"ok": bool(resp.get("ok"))})


# --- Generasjon 9: Vinyl & Kassett-Studio, Levende Atmosfære (WLED + Lydlandskap) & Følg meg i huset ---
@player_api_bp.get("/vinyl-studio")
@lan_session_required
def player_vinyl_studio_status():
    resp = hostd_rpc({"cmd": "vinyl_rip_status"}, timeout=5.0)
    return jsonify({"ok": bool(resp.get("ok")), "vinyl_studio": resp.get("vinyl_studio", {})})


@player_api_bp.post("/vinyl-studio/start")
@lan_session_required
def player_vinyl_studio_start():
    body = request.get_json(silent=True) or {}
    resp = hostd_rpc({"cmd": "vinyl_rip_start", "options": body}, timeout=8.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error") or resp.get("message") or "Kunne ikke starte Vinyl-Studio."}), 400
    return jsonify(resp)


@player_api_bp.post("/vinyl-studio/stop")
@lan_session_required
def player_vinyl_studio_stop():
    resp = hostd_rpc({"cmd": "vinyl_rip_stop"}, timeout=8.0)
    return jsonify(resp)


@player_api_bp.get("/atmosphere")
@lan_session_required
def player_atmosphere_status():
    resp = hostd_rpc({"cmd": "atmosphere_status"}, timeout=5.0)
    return jsonify({"ok": bool(resp.get("ok")), "atmosphere": resp.get("atmosphere", {})})


@player_api_bp.post("/atmosphere/config")
@lan_session_required
def player_atmosphere_config():
    body = request.get_json(silent=True) or {}
    resp = hostd_rpc({"cmd": "atmosphere_config", "config": body}, timeout=6.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke lagre atmosfære-innstillinger.")}), 400
    return jsonify(resp)


@player_api_bp.post("/atmosphere/hue/discover")
@lan_session_required
def player_atmosphere_hue_discover():
    resp = hostd_rpc({"cmd": "atmosphere_hue_discover"}, timeout=10.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke søke etter Philips Hue Bridge.")}), 400
    return jsonify(resp)


@player_api_bp.post("/atmosphere/hue/pair")
@lan_session_required
def player_atmosphere_hue_pair():
    body = request.get_json(silent=True) or {}
    bridge_ip = str(body.get("bridge_ip") or "").strip()[:45]
    resp = hostd_rpc({"cmd": "atmosphere_hue_pair", "bridge_ip": bridge_ip}, timeout=8.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke koble til Philips Hue Bridge.")}), 400
    return jsonify(resp)


@player_api_bp.post("/atmosphere/hue/groups")
@lan_session_required
def player_atmosphere_hue_groups():
    resp = hostd_rpc({"cmd": "atmosphere_hue_groups"}, timeout=6.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke hente rom fra Philips Hue Bridge.")}), 400
    return jsonify(resp)


@player_api_bp.post("/atmosphere/hue/test")
@lan_session_required
def player_atmosphere_hue_test():
    resp = hostd_rpc({"cmd": "atmosphere_hue_test"}, timeout=6.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke teste Philips Hue-lysene.")}), 400
    return jsonify(resp)


@player_api_bp.post("/atmosphere/hue/unpair")
@lan_session_required
def player_atmosphere_hue_unpair():
    resp = hostd_rpc({"cmd": "atmosphere_hue_unpair"}, timeout=5.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke koble fra Philips Hue Bridge.")}), 400
    return jsonify(resp)


@player_api_bp.post("/atmosphere/soundscape")
@lan_session_required
def player_atmosphere_soundscape():
    body = request.get_json(silent=True) or {}
    payload: dict[str, Any] = {"cmd": "soundscape_set"}
    if body.get("mode") is not None:
        payload["mode"] = str(body.get("mode") or "off").strip().lower()[:24]
    if body.get("volume_pct") is not None:
        try:
            payload["volume_pct"] = max(5, min(100, int(body["volume_pct"])))
        except (TypeError, ValueError):
            pass
    resp = hostd_rpc(payload, timeout=6.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": "Kunne ikke oppdatere Nordisk Lydlandskap."}), 400
    return jsonify(resp)


@player_api_bp.post("/atmosphere/mood")
@lan_session_required
def player_atmosphere_mood():
    body = request.get_json(silent=True) or {}
    mood_val = str(body.get("mood") or "off").strip()[:32]
    resp = hostd_rpc({"cmd": "atmosphere_mood_set", "mood": mood_val}, timeout=6.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke aktivere stemning.")}), 400
    return jsonify(resp)


@player_api_bp.get("/follow-me")
@lan_session_required
def player_follow_me_status():
    resp = hostd_rpc({"cmd": "follow_me_status"}, timeout=5.0)
    return jsonify({"ok": bool(resp.get("ok")), "follow_me": resp.get("follow_me", {})})


@player_api_bp.post("/follow-me/scan")
@lan_session_required
def player_follow_me_scan():
    resp = hostd_rpc({"cmd": "follow_me_scan"}, timeout=10.0)
    return jsonify(resp)


@player_api_bp.post("/follow-me/config")
@lan_session_required
def player_follow_me_config():
    body = request.get_json(silent=True) or {}
    resp = hostd_rpc({"cmd": "follow_me_config", "config": body}, timeout=6.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke lagre Følg meg-oppsett.")}), 400
    return jsonify(resp)


@player_api_bp.get("/fleet/presence-rssi")
def player_fleet_presence_rssi():
    """Returnerer lokal RSSI for en SHA-256-hashet Bluetooth-enhet til andre Midio-bokser på privat LAN."""
    try:
        rem_ip = ipaddress.ip_address((request.remote_addr or "").strip())
        if not (rem_ip.is_private or rem_ip.is_loopback):
            return jsonify({"ok": False, "error": "Kun tillatt på privat LAN."}), 403
    except ValueError:
        return jsonify({"ok": False, "error": "Ugyldig avsender-IP."}), 403

    if request.headers.get("X-Midio-Fleet-Sync") != "1":
        return jsonify({"ok": False, "error": "Mangler flåte-header."}), 403

    mac_hash = re.sub(r"[^a-f0-9]", "", str(request.args.get("hash") or "").lower())[:24]
    if len(mac_hash) < 12:
        return jsonify({"ok": False, "error": "Ugyldig enhets-hash."}), 400

    resp = hostd_rpc({"cmd": "follow_me_peer_rssi", "mac_hash": mac_hash}, timeout=3.5)
    return jsonify(resp)


# =============================================================================
# 11. DEDIKERT LYDBOK-ARKIV, PROFILER, KAPITLER, BOKMERKER, NAS & CD->M4B
# =============================================================================

@player_api_bp.get("/audiobooks")
def player_list_audiobooks():
    from app.services.audiobooks import (
        audiobooks_disk_summary,
        get_profile_progress_list,
        list_profiles,
        load_audiobook_nas_config,
        match_progress_for_book,
        public_audiobook_nas_view,
        resolve_profile,
    )

    q = str(request.args.get("q") or "").strip()[:100]
    force_rescan = str(request.args.get("rescan") or "") in {"1", "true"}
    prof_arg = request.args.get("profile")

    resp = hostd_rpc({"cmd": "audiobooks_list", "query": q, "force_rescan": force_rescan}, timeout=12.0)
    raw_books = resp.get("books", []) if resp.get("ok") else []
    scan_info = resp.get("scan", {"scanning": False}) if resp.get("ok") and isinstance(resp.get("scan"), dict) else {"scanning": False}
    nas_mount = resp.get("nas_mount", {"mounted": False})

    with get_db_conn() as conn:
        profiles = list_profiles(conn)
        active_profile = resolve_profile(conn, prof_arg)
        prog_rows = get_profile_progress_list(conn, int(active_profile["id"]))
        nas_cfg_pub = public_audiobook_nas_view(load_audiobook_nas_config(conn), mount_status=nas_mount)

    enriched_books: list[dict[str, Any]] = []
    continue_books: list[dict[str, Any]] = []

    for b in raw_books:
        if not isinstance(b, dict):
            continue
        item = dict(b)
        pr = match_progress_for_book(item, prog_rows)
        if pr:
            pos = max(0, int(pr.get("book_position_sec") or 0))
            dur = max(1, int(item.get("duration_sec") or pr.get("book_duration_sec") or 1))
            pct = min(100, int(round((pos / dur) * 100)))
            item["progress"] = {
                "book_position_sec": pos,
                "book_duration_sec": dur,
                "percent": pct,
                "chapter_index": int(pr.get("chapter_index") or 0),
                "chapter_title": str(pr.get("chapter_title") or ""),
                "playback_speed": float(pr.get("playback_speed") or 1.0),
                "completed": bool(pr.get("completed", False)),
                "updated_epoch": float(pr.get("updated_epoch") or 0.0),
            }
            if pos >= 5 and not pr.get("completed"):
                continue_books.append(item)
        else:
            item["progress"] = None
        enriched_books.append(item)

    continue_books.sort(key=lambda x: float((x.get("progress") or {}).get("updated_epoch") or 0.0), reverse=True)

    return jsonify({
        "ok": True,
        "profile": active_profile,
        "profiles": profiles,
        "continue_listening": continue_books[:12],
        "books": enriched_books,
        "scan": scan_info,
        "disk": audiobooks_disk_summary(),
        "nas": {**nas_cfg_pub, "mount": nas_mount},
    })


@player_api_bp.get("/audiobooks/<book_uid>")
def player_get_audiobook_detail(book_uid: str):
    from app.services.audiobooks import (
        get_profile_progress_list,
        list_bookmarks,
        match_progress_for_book,
        resolve_profile,
        sanitize_public_book_files,
    )

    clean_uid = (book_uid or "").strip()[:220]
    resp = hostd_rpc({"cmd": "audiobook_get", "book_uid": clean_uid}, timeout=8.0)
    if not resp.get("ok") or not isinstance(resp.get("book"), dict):
        return jsonify({"ok": False, "error": resp.get("error", "Fant ikke lydboken.")}), 404

    book = dict(resp["book"])
    public_files = sanitize_public_book_files(book)
    book["files"] = public_files
    if not book.get("total_size_bytes"):
        book["total_size_bytes"] = sum(int(f.get("size_bytes") or 0) for f in public_files)
    with get_db_conn() as conn:
        prof = resolve_profile(conn, request.args.get("profile"))
        prog_rows = get_profile_progress_list(conn, int(prof["id"]))
        pr = match_progress_for_book(book, prog_rows)
        bms = list_bookmarks(conn, int(prof["id"]), clean_uid)

    if pr:
        dur = max(1, int(book.get("duration_sec") or pr.get("book_duration_sec") or 1))
        pos = max(0, int(pr.get("book_position_sec") or 0))
        book["progress"] = {
            "book_position_sec": pos,
            "book_duration_sec": dur,
            "percent": min(100, int(round((pos / dur) * 100))),
            "chapter_index": int(pr.get("chapter_index") or 0),
            "chapter_title": str(pr.get("chapter_title") or ""),
            "playback_speed": float(pr.get("playback_speed") or 1.0),
            "completed": bool(pr.get("completed", False)),
            "last_paused_epoch": float(pr.get("last_paused_epoch") or 0.0),
        }
    else:
        book["progress"] = None

    return jsonify({
        "ok": True,
        "profile": prof,
        "book": book,
        "bookmarks": bms,
    })


@player_api_bp.post("/audiobooks/play")
@lan_session_required
def player_play_audiobook():
    from app.services.audiobooks import (
        compute_smart_rewind_sec,
        get_profile_progress_list,
        match_progress_for_book,
        resolve_profile,
        upsert_audiobook_progress,
    )

    body = request.get_json(silent=True) or {}
    book_uid = str(body.get("book_uid") or "").strip()[:220]
    if not book_uid:
        return jsonify({"ok": False, "error": "Mangler lydbok-ID."}), 400

    b_resp = hostd_rpc({"cmd": "audiobook_get", "book_uid": book_uid}, timeout=8.0)
    if not b_resp.get("ok") or not isinstance(b_resp.get("book"), dict):
        return jsonify({"ok": False, "error": b_resp.get("error", "Fant ikke lydboken.")}), 404
    book = b_resp["book"]

    with get_db_conn() as conn:
        prof = resolve_profile(conn, body.get("profile_id") or body.get("profile"))
        prog_rows = get_profile_progress_list(conn, int(prof["id"]))
        pr = match_progress_for_book(book, prog_rows)

    explicit_pos = body.get("start_sec")
    explicit_chap = body.get("chapter_index")
    rewind_applied = 0
    speed = float(body.get("speed") or (pr.get("playback_speed") if pr else 1.0) or 1.0)
    speed = max(0.75, min(2.0, round(speed, 2)))

    if explicit_chap is not None:
        chaps = book.get("chapters") or []
        c_idx = max(0, min(max(0, len(chaps) - 1), int(explicit_chap)))
        start_sec = int(chaps[c_idx]["start_sec"]) if chaps else 0
    elif explicit_pos is not None:
        start_sec = max(0, int(explicit_pos))
    elif pr and not pr.get("completed") and int(pr.get("book_position_sec") or 0) > 0:
        saved_pos = int(pr["book_position_sec"])
        paused_epoch = float(pr.get("last_paused_epoch") or pr.get("updated_epoch") or 0.0)
        if paused_epoch > 0 and body.get("smart_rewind", True):
            rewind_applied = compute_smart_rewind_sec(max(0.0, time.time() - paused_epoch))
        start_sec = max(0, saved_pos - rewind_applied)
    else:
        start_sec = 0

    p_resp = hostd_rpc(
        {
            "cmd": "audiobook_play",
            "book_uid": book_uid,
            "start_sec": start_sec,
            "speed": speed,
            "profile_id": int(prof["id"]),
            "profile_slug": str(prof["slug"]),
            "profile_name": str(prof["display_name"]),
        },
        timeout=10.0,
    )
    if not p_resp.get("ok"):
        return jsonify({"ok": False, "error": p_resp.get("error", "Kunne ikke starte lydboken.")}), 502

    st = p_resp.get("status") or {}
    cur_ab = st.get("audiobook") or {}
    try:
        with get_db_conn() as conn:
            upsert_audiobook_progress(
                conn,
                profile_id=int(prof["id"]),
                book_uid=book_uid,
                book_title=book["title"],
                author=book.get("author") or "",
                narrator=book.get("narrator") or "",
                cover_filename=book.get("cover_id") or "",
                source_kind=book.get("source_kind") or "local",
                rel_path=book.get("rel_path") or "",
                chapter_index=int(cur_ab.get("chapter_index") or 0),
                chapter_title=str(cur_ab.get("chapter_title") or ""),
                file_rel_path=str(cur_ab.get("file_rel_path") or ""),
                file_position_sec=int(cur_ab.get("file_position_sec") or 0),
                book_position_sec=start_sec,
                book_duration_sec=int(book.get("duration_sec") or 0),
                playback_speed=speed,
                completed=False,
                mark_paused=False,
            )
    except Exception:
        pass

    return jsonify({
        "ok": True,
        "smart_rewind_sec": rewind_applied,
        "profile": prof,
        "status": _enrich_status(st),
    })


@player_api_bp.post("/audiobooks/chapter")
@lan_session_required
def player_audiobook_chapter():
    body = request.get_json(silent=True) or {}
    payload: dict[str, Any] = {"cmd": "audiobook_chapter"}
    if body.get("chapter_index") is not None:
        payload["chapter_index"] = max(0, int(body["chapter_index"]))
    else:
        payload["delta"] = int(body.get("delta") or 1)
    resp = hostd_rpc(payload, timeout=8.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke bytte kapittel.")}), 400
    return jsonify({"ok": True, "position_sec": resp.get("position_sec", 0), "status": _enrich_status(resp.get("status", {}))})


@player_api_bp.post("/audiobooks/seek")
@lan_session_required
def player_audiobook_seek():
    body = request.get_json(silent=True) or {}
    pos = max(0, int(body.get("position_sec") or 0))
    resp = hostd_rpc({"cmd": "audiobook_seek", "position_sec": pos}, timeout=8.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke spole i lydboken.")}), 400
    return jsonify({"ok": True, "position_sec": resp.get("position_sec", pos), "status": _enrich_status(resp.get("status", {}))})


@player_api_bp.post("/audiobooks/speed")
@lan_session_required
def player_audiobook_speed():
    from app.services.audiobooks import push_audiobook_sync_to_peers_async, resolve_profile, upsert_audiobook_progress

    body = request.get_json(silent=True) or {}
    try:
        spd = max(0.75, min(2.0, round(float(body.get("speed") or 1.0), 2)))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Ugyldig avspillingshastighet."}), 400

    resp = hostd_rpc({"cmd": "audiobook_speed", "speed": spd}, timeout=5.0)
    book_uid = str(body.get("book_uid") or "").strip()[:220]
    st = resp.get("status") or {}
    cur_ab = st.get("audiobook") if st.get("source") == "audiobook" else None

    target_uid = str((cur_ab or {}).get("book_uid") or book_uid)
    if target_uid:
        try:
            with get_db_conn() as conn:
                prof = resolve_profile(conn, (cur_ab or {}).get("profile_id") or body.get("profile"))
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE audiobook_progress SET playback_speed = %s, updated_at = NOW() WHERE profile_id = %s AND book_uid = %s",
                        (spd, int(prof["id"]), target_uid),
                    )
                    if cur.rowcount == 0 and cur_ab:
                        saved = upsert_audiobook_progress(
                            conn,
                            profile_id=int(prof["id"]),
                            book_uid=target_uid,
                            book_title=str(cur_ab.get("title") or "Lydbok"),
                            author=str(cur_ab.get("author") or ""),
                            playback_speed=spd,
                            book_position_sec=int(cur_ab.get("book_position_sec") or 0),
                            book_duration_sec=int(cur_ab.get("book_duration_sec") or 0),
                        )
                        push_audiobook_sync_to_peers_async(profile=prof, progress=saved, force=True)
                    else:
                        conn.commit()
        except Exception:
            pass

    return jsonify({"ok": True, "playback_speed": spd, "status": _enrich_status(st)})


@player_api_bp.post("/audiobooks/mark-state")
@lan_session_required
def player_audiobook_mark_state():
    from app.services.audiobooks import push_audiobook_sync_to_peers_async, resolve_profile, upsert_audiobook_progress

    body = request.get_json(silent=True) or {}
    book_uid = str(body.get("book_uid") or "").strip()[:220]
    action = str(body.get("action") or "reset").strip().lower()
    b_resp = hostd_rpc({"cmd": "audiobook_get", "book_uid": book_uid}, timeout=6.0)
    if not b_resp.get("ok") or not isinstance(b_resp.get("book"), dict):
        return jsonify({"ok": False, "error": "Fant ikke lydboken."}), 404
    book = b_resp["book"]
    dur = int(book.get("duration_sec") or 0)

    with get_db_conn() as conn:
        prof = resolve_profile(conn, body.get("profile"))
        saved = upsert_audiobook_progress(
            conn,
            profile_id=int(prof["id"]),
            book_uid=book_uid,
            book_title=book["title"],
            author=book.get("author") or "",
            narrator=book.get("narrator") or "",
            source_kind=book.get("source_kind") or "local",
            rel_path=book.get("rel_path") or "",
            book_position_sec=(dur if action == "complete" else 0),
            book_duration_sec=dur,
            completed=(action == "complete"),
            mark_paused=True,
        )
    push_audiobook_sync_to_peers_async(profile=prof, progress=saved, force=True)
    return jsonify({"ok": True, "progress": saved})


@player_api_bp.get("/audiobooks/profiles")
def player_list_audiobook_profiles():
    from app.services.audiobooks import list_profiles

    with get_db_conn() as conn:
        profiles = list_profiles(conn)
    return jsonify({"ok": True, "profiles": profiles})


@player_api_bp.post("/audiobooks/profiles")
@lan_session_required
def player_create_audiobook_profile():
    from app.services.audiobooks import create_profile, list_profiles

    body = request.get_json(silent=True) or {}
    try:
        with get_db_conn() as conn:
            created = create_profile(conn, str(body.get("display_name") or ""), str(body.get("avatar_color") or ""))
            profiles = list_profiles(conn)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "profile": created, "profiles": profiles})


@player_api_bp.delete("/audiobooks/profiles/<int:profile_id>")
@lan_session_required
def player_delete_audiobook_profile(profile_id: int):
    from app.services.audiobooks import delete_profile, list_profiles

    try:
        with get_db_conn() as conn:
            delete_profile(conn, profile_id)
            profiles = list_profiles(conn)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "profiles": profiles})


@player_api_bp.post("/audiobooks/bookmarks")
@lan_session_required
def player_add_audiobook_bookmark():
    from app.services.audiobooks import create_bookmark, list_bookmarks, push_audiobook_sync_to_peers_async, resolve_profile

    body = request.get_json(silent=True) or {}
    book_uid = str(body.get("book_uid") or "").strip()[:220]
    pos = max(0, int(body.get("book_position_sec") or 0))
    ch_idx = max(0, int(body.get("chapter_index") or 0))
    ch_title = str(body.get("chapter_title") or "").strip()[:240]
    note = str(body.get("note") or "").strip()[:260]

    try:
        with get_db_conn() as conn:
            prof = resolve_profile(conn, body.get("profile"))
            bm = create_bookmark(
                conn,
                profile_id=int(prof["id"]),
                book_uid=book_uid,
                book_position_sec=pos,
                chapter_index=ch_idx,
                chapter_title=ch_title,
                note=note,
                kind="manual",
            )
            all_bms = list_bookmarks(conn, int(prof["id"]), book_uid)
        push_audiobook_sync_to_peers_async(profile=prof, bookmarks=[bm], force=True)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "bookmark": bm, "bookmarks": all_bms})


@player_api_bp.delete("/audiobooks/bookmarks/<int:bookmark_id>")
@lan_session_required
def player_remove_audiobook_bookmark(bookmark_id: int):
    from app.services.audiobooks import delete_bookmark, resolve_profile

    with get_db_conn() as conn:
        prof = resolve_profile(conn, request.args.get("profile"))
        ok = delete_bookmark(conn, int(prof["id"]), bookmark_id)
    return jsonify({"ok": ok})


@player_api_bp.post("/audiobooks/<book_uid>/metadata")
@lan_session_required
def player_update_audiobook_metadata(book_uid: str):
    body = request.get_json(silent=True) or {}
    cov_b64 = str(body.get("cover_b64") or "").strip()
    if len(cov_b64) > 6_000_000:
        return jsonify({"ok": False, "error": "Omslagsbildet er for stort (maks 4 MB)."}), 400
    resp = hostd_rpc(
        {
            "cmd": "audiobook_update_meta",
            "book_uid": str(book_uid or "").strip()[:220],
            "title": body.get("title"),
            "author": body.get("author"),
            "narrator": body.get("narrator"),
            "description": body.get("description"),
            "cover_b64": cov_b64,
        },
        timeout=12.0,
    )
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke lagre bokinformasjon.")}), 400
    return jsonify({"ok": True, "book": resp.get("book")})


@player_api_bp.post("/audiobooks/upload-chunk")
@lan_session_required
def player_upload_audiobook_chunk():
    from app.services.audiobooks import AUDIOBOOK_MIN_FREE_BYTES, sanitize_audiobook_upload_path

    upload_id = str(request.headers.get("X-Upload-Id") or "").strip()
    if not UPLOAD_ID_RE.match(upload_id):
        return jsonify({"ok": False, "error": "Ugyldig opplastings-ID."}), 400

    raw_rel = str(request.headers.get("X-Rel-Path") or "").strip()
    raw_sub = str(request.headers.get("X-Subfolder") or "").strip()
    try:
        chunk_idx = int(request.headers.get("X-Chunk-Index") or "0")
        total_chunks = int(request.headers.get("X-Total-Chunks") or "1")
        total_size = int(request.headers.get("X-Total-Size") or "0")
        expected_offset = int(request.headers.get("X-Offset") or "0")
    except ValueError:
        return jsonify({"ok": False, "error": "Ugyldig chunk-metadata."}), 400

    if chunk_idx < 0 or total_chunks < 1 or chunk_idx >= total_chunks or total_chunks > 4096:
        return jsonify({"ok": False, "error": "Chunk-indeks utenfor gyldig område."}), 400
    if total_size < 1 or total_size > 4 * 1024 * 1024 * 1024:
        return jsonify({"ok": False, "error": "Filstørrelsen må være mellom 1 byte og 4 GB."}), 400

    try:
        ab_root, target_path, rel_display = sanitize_audiobook_upload_path(raw_rel, raw_sub)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    chunk_bytes = request.get_data(cache=False)
    if not chunk_bytes and total_size > 0:
        return jsonify({"ok": False, "error": "Tom datablokk mottatt."}), 400

    try:
        free_now = shutil.disk_usage(ab_root).free
    except OSError:
        return jsonify({"ok": False, "error": "Kunne ikke lese ledig lagringsplass."}), 500
    remaining_needed = max(len(chunk_bytes), total_size - expected_offset)
    if free_now - remaining_needed < AUDIOBOOK_MIN_FREE_BYTES:
        return jsonify({"ok": False, "error": "Ikke nok ledig plass på Midio (holder alltid minst 512 MB i reserve)."}), 507

    parent_dir = target_path.parent
    try:
        cur_walk = ab_root
        for rel_seg in parent_dir.relative_to(ab_root).parts:
            cur_walk = cur_walk / rel_seg
            if not cur_walk.exists():
                cur_walk.mkdir(mode=0o777, exist_ok=True)
                try:
                    os.chmod(cur_walk, 0o777)
                except OSError:
                    pass
    except OSError as exc:
        return jsonify({"ok": False, "error": f"Kunne ikke opprette lydbokmappe: {exc}"}), 500

    part_path = parent_dir / f".{target_path.name[:90]}.{upload_id}.ab_part"
    try:
        if chunk_idx == 0:
            with open(part_path, "wb") as fh:
                fh.write(chunk_bytes)
        else:
            if not part_path.is_file() or part_path.stat().st_size != expected_offset:
                return jsonify({"ok": False, "error": "Uventet filposisjon under lydbok-opplasting."}), 409
            with open(part_path, "ab") as fh:
                fh.write(chunk_bytes)

        completed = chunk_idx == (total_chunks - 1)
        if completed:
            if part_path.stat().st_size != total_size:
                part_path.unlink(missing_ok=True)
                return jsonify({"ok": False, "error": "Filstørrelsen stemte ikke etter siste blokk."}), 400
            try:
                os.chmod(part_path, 0o666)
            except OSError:
                pass
            os.replace(part_path, target_path)
    except OSError as exc:
        part_path.unlink(missing_ok=True)
        return jsonify({"ok": False, "error": f"Skrivefeil til lydbok-arkivet: {exc}"}), 500

    return jsonify({"ok": True, "completed": completed, "rel_path": rel_display, "chunk_index": chunk_idx})


@player_api_bp.post("/audiobooks/upload-abort")
@lan_session_required
def player_abort_audiobook_upload():
    from app.services.audiobooks import get_audiobooks_root

    body = request.get_json(silent=True) or {}
    upload_id = str(body.get("upload_id") or "").strip()
    ab_root = get_audiobooks_root()
    if UPLOAD_ID_RE.match(upload_id) and ab_root.is_dir():
        for p in ab_root.rglob(f"*.{upload_id}.ab_part"):
            try:
                if not p.is_symlink():
                    p.unlink(missing_ok=True)
            except OSError:
                pass
    return jsonify({"ok": True})


@player_api_bp.post("/audiobooks/upload-complete")
@lan_session_required
def player_complete_audiobook_upload():
    hostd_rpc({"cmd": "audiobooks_list", "query": "", "force_rescan": True}, timeout=20.0)
    return player_list_audiobooks()


@player_api_bp.get("/audiobooks/cd-rip/status")
def player_audiobook_cd_rip_status():
    resp = hostd_rpc({"cmd": "audiobook_cd_rip_status"}, timeout=5.0)
    return jsonify({"ok": bool(resp.get("ok")), "cd_rip": resp.get("cd_rip", {})})


@player_api_bp.post("/audiobooks/cd-rip/start-disc")
@lan_session_required
def player_audiobook_cd_rip_start():
    body = request.get_json(silent=True) or {}
    resp = hostd_rpc({"cmd": "audiobook_cd_rip_start", "meta": body}, timeout=10.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke starte ripping av lydbok-CD.")}), 400
    return jsonify(resp)


@player_api_bp.post("/audiobooks/cd-rip/finalize")
@lan_session_required
def player_audiobook_cd_rip_finalize():
    body = request.get_json(silent=True) or {}
    resp = hostd_rpc({"cmd": "audiobook_cd_rip_finalize", "meta": body}, timeout=180.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke ferdigstille .m4b-lydbok.")}), 400
    return jsonify(resp)


@player_api_bp.post("/audiobooks/cd-rip/cancel")
@lan_session_required
def player_audiobook_cd_rip_cancel():
    resp = hostd_rpc({"cmd": "audiobook_cd_rip_cancel"}, timeout=6.0)
    return jsonify(resp)


@player_api_bp.get("/audiobooks/<book_uid>/file/<int:file_idx>")
def player_download_audiobook_file(book_uid: str, file_idx: int):
    """Strømmer eller laster ned en lydbokfil med full HTTP 206 Range-støtte (og valgfri iOS AAC-konvertering)."""
    from app.services.audiobooks import resolve_audiobook_download_path
    from app.validators import resolve_contained_path

    clean_uid = (book_uid or "").strip()[:220]
    resp = hostd_rpc({"cmd": "audiobook_get", "book_uid": clean_uid}, timeout=8.0)
    if not resp.get("ok") or not isinstance(resp.get("book"), dict):
        return jsonify({"ok": False, "error": "Fant ikke lydboken."}), 404
    book = resp["book"]

    want_aac = str(request.args.get("transcode") or "").strip().lower() == "aac"
    if want_aac:
        tr_resp = hostd_rpc(
            {"cmd": "audiobook_transcode_aac", "book_uid": clean_uid, "file_index": int(file_idx)},
            timeout=245.0,
        )
        if not tr_resp.get("ok") or not tr_resp.get("cache_filename"):
            return jsonify({"ok": False, "error": tr_resp.get("error", "Kunne ikke konvertere lydfil til AAC.")}), 502
        run_dir: Path = current_app.config["RUN_DIR"]
        try:
            aac_path = resolve_contained_path(run_dir / "ab_aac_cache", str(tr_resp["cache_filename"]))
        except ValidationError:
            return jsonify({"ok": False, "error": "Ugyldig AAC-mellomlagersti."}), 400
        if not aac_path.is_file():
            return jsonify({"ok": False, "error": "Konvertert AAC-fil mangler."}), 404
        dl_resp = send_file(aac_path, mimetype="audio/mp4", conditional=True, max_age=0)
        dl_resp.headers["Accept-Ranges"] = "bytes"
        dl_resp.headers["Cache-Control"] = "no-store"
        return dl_resp

    try:
        safe_path, mime = resolve_audiobook_download_path(book, int(file_idx))
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 404

    dl_resp = send_file(safe_path, mimetype=mime, conditional=True, max_age=0)
    dl_resp.headers["Accept-Ranges"] = "bytes"
    dl_resp.headers["Cache-Control"] = "no-store"
    return dl_resp


@player_api_bp.post("/audiobooks/offline-sync")
@lan_session_required
def player_audiobook_offline_sync():
    """Fletter inn frakoblede posisjoner og bokmerker fra PWA ('På farten') når enheten er tilbake på nett."""
    from app.services.audiobooks import merge_offline_client_sync

    body = request.get_json(silent=True) or {}
    prof_arg = body.get("profile") or body.get("profile_slug")
    prog_items = body.get("progress") if isinstance(body.get("progress"), list) else []
    bm_items = body.get("bookmarks") if isinstance(body.get("bookmarks"), list) else []

    with get_db_conn() as conn:
        merged = merge_offline_client_sync(
            conn,
            profile_slug=prof_arg,
            progress_items=prog_items,
            bookmark_items=bm_items,
        )
    return jsonify(merged)


@player_api_bp.post("/fleet/audiobook-sync")
def player_fleet_audiobook_sync_receive():
    """Mottar HMAC-SHA256-verifisert lydbok-posisjon, lytterprofil og bokmerker fra sammenkoblet Midio-boks på LAN."""
    from app.services.audiobooks import apply_incoming_fleet_audiobook_sync

    peer, raw_body = _authenticate_signed_fleet_request()
    if peer is None:
        return jsonify({"ok": False, "error": "Ugyldig eller utløpt flåte-signatur."}), 401
    try:
        payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except ValueError:
        return jsonify({"ok": False, "error": "Ugyldig JSON."}), 400
    if not isinstance(payload, dict):
        return jsonify({"ok": False, "error": "Ugyldig datapakke."}), 400

    with get_db_conn() as conn:
        res = apply_incoming_fleet_audiobook_sync(conn, payload)
    return jsonify(res)


# =============================================================================
# TV & FILM — Multi-format Filmbibliotek, Nettleser-strømming og Fysisk DVD-ROM
# =============================================================================

_MOVIE_UID_ROUTE_RE = re.compile(r"^mov_[0-9a-f]{12,40}$")
_SUB_KEY_ROUTE_RE = re.compile(r"^(?:ext|emb|bmp)_\d{1,3}$")


def _render_fallback_movie_poster_svg(title: str, badge: str = "FILM") -> bytes:
    safe_t = (
        (title or "Film")[:28]
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
    safe_b = (
        (badge or "FILM")[:10]
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 480">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#1e293b"/>
      <stop offset="55%" stop-color="#0f172a"/>
      <stop offset="100%" stop-color="#31102f"/>
    </linearGradient>
  </defs>
  <rect width="320" height="480" fill="url(#bg)"/>
  <rect x="24" y="24" width="76" height="28" rx="8" fill="#f59e0b" fill-opacity="0.18" stroke="#f59e0b" stroke-opacity="0.45"/>
  <text x="62" y="43" text-anchor="middle" fill="#fbbf24" font-family="system-ui,sans-serif" font-size="13" font-weight="700">{safe_b}</text>
  <circle cx="160" cy="210" r="46" fill="#ffffff" fill-opacity="0.06" stroke="#ffffff" stroke-opacity="0.16"/>
  <polygon points="150,190 150,230 182,210" fill="#f59e0b"/>
  <text x="160" y="340" text-anchor="middle" fill="#f8fafc" font-family="system-ui,sans-serif" font-size="18" font-weight="700">{safe_t}</text>
</svg>"""
    return svg.encode("utf-8")


@player_api_bp.get("/movies")
@lan_session_required
def player_list_movies():
    from app.services.audiobooks import list_profiles, resolve_profile
    from app.services.movies import load_movie_nas_config, public_movie_nas_config

    prof_arg = request.args.get("profile")
    force_rescan = str(request.args.get("rescan") or "") in {"1", "true"}

    with get_db_conn() as conn:
        profiles = list_profiles(conn)
        active_profile = resolve_profile(conn, prof_arg)
        raw_movie_nas_cfg = load_movie_nas_config(conn)

    resp = hostd_rpc(
        {
            "cmd": "movies_catalog",
            "profile_slug": str(active_profile["slug"]),
            "force_rescan": force_rescan,
        },
        timeout=15.0,
    )
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke hente filmbiblioteket.")}), 502

    nas_cfg_pub = public_movie_nas_config(raw_movie_nas_cfg, mount_status=resp.get("nas_mount") if isinstance(resp.get("nas_mount"), dict) else None)
    resp["profiles"] = profiles
    resp["active_profile"] = active_profile
    resp["nas_config"] = nas_cfg_pub
    resp["stream_token"] = issue_media_stream_token()
    return jsonify(resp)


@player_api_bp.post("/movies/rescan")
@lan_session_required
def player_rescan_movies():
    resp = hostd_rpc({"cmd": "movies_rescan"}, timeout=6.0)
    return jsonify(resp if resp.get("ok") else {"ok": False, "error": "Skanning kunne ikke startes."})


_FALLBACK_POSTER_SVG_CACHE: dict[str, tuple[float, bytes, str]] = {}


@player_api_bp.get("/movies/<movie_uid>/poster")
@lan_session_required
def player_movie_poster(movie_uid: str):
    import hashlib
    from app.services.movies import resolve_web_poster_file

    if not _MOVIE_UID_ROUTE_RE.match(movie_uid or ""):
        return Response("Ugyldig film-ID", status=400)

    poster_path = resolve_web_poster_file(movie_uid)
    if poster_path is not None:
        mime = "image/jpeg"
        try:
            with poster_path.open("rb") as fh:
                hdr = fh.read(12)
            if hdr.startswith(b"\x89PNG\r\n\x1a\n"):
                mime = "image/png"
            elif hdr[:4] == b"RIFF" and hdr[8:12] == b"WEBP":
                mime = "image/webp"
        except OSError:
            pass
        resp = send_file(poster_path, mimetype=mime, conditional=True)
        resp.headers["Cache-Control"] = "private, max-age=3600"
        return resp

    now_mono = time.monotonic()
    cached = _FALLBACK_POSTER_SVG_CACHE.get(movie_uid)
    if cached is not None and now_mono - cached[0] < 300.0:
        svg_bytes, etag = cached[1], cached[2]
    else:
        info = hostd_rpc({"cmd": "movies_get_one", "movie_uid": movie_uid}, timeout=3.0)
        mov = info.get("movie") if info.get("ok") and isinstance(info.get("movie"), dict) else {}
        svg_bytes = _render_fallback_movie_poster_svg(
            str(mov.get("clean_name") or mov.get("title") or "Film"),
            str(mov.get("format_badge") or "FILM"),
        )
        etag = hashlib.sha1(svg_bytes).hexdigest()[:16]
        if len(_FALLBACK_POSTER_SVG_CACHE) > 600:
            _FALLBACK_POSTER_SVG_CACHE.clear()
        _FALLBACK_POSTER_SVG_CACHE[movie_uid] = (now_mono, svg_bytes, etag)

    if request.if_none_match.contains(etag):
        resp_304 = Response(status=304)
        resp_304.set_etag(etag)
        resp_304.headers["Cache-Control"] = "private, max-age=600"
        return resp_304

    resp = Response(svg_bytes, mimetype="image/svg+xml")
    resp.set_etag(etag)
    resp.headers["Cache-Control"] = "private, max-age=600"
    return resp


@player_api_bp.get("/dvd/poster")
@lan_session_required
def player_dvd_poster():
    from app.services.movies import resolve_web_poster_file

    info = hostd_rpc({"cmd": "dvd_status"}, timeout=3.5)
    dvd = info.get("dvd") if info.get("ok") and isinstance(info.get("dvd"), dict) else {}
    disc = dvd.get("disc") if isinstance(dvd.get("disc"), dict) else {}
    poster_id = str(disc.get("poster_id") or "").strip()
    if re.match(r"^dvd_[0-9a-f]{12,40}$", poster_id):
        poster_path = resolve_web_poster_file(poster_id)
        if poster_path is not None:
            mime = "image/jpeg"
            try:
                with poster_path.open("rb") as fh:
                    hdr = fh.read(12)
                if hdr.startswith(b"\x89PNG\r\n\x1a\n"):
                    mime = "image/png"
                elif hdr[:4] == b"RIFF" and hdr[8:12] == b"WEBP":
                    mime = "image/webp"
            except OSError:
                pass
            resp = send_file(poster_path, mimetype=mime, conditional=True)
            resp.headers["Cache-Control"] = "private, max-age=3600"
            return resp

    svg_bytes = _render_fallback_movie_poster_svg(
        str(disc.get("title") or "DVD-Film"),
        "DVD-ROM",
    )
    resp = Response(svg_bytes, mimetype="image/svg+xml")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@player_api_bp.get("/movies/<movie_uid>/subtitle/<sub_key>.vtt")
@lan_media_stream_required
def player_movie_subtitle_vtt(movie_uid: str, sub_key: str):
    if not _MOVIE_UID_ROUTE_RE.match(movie_uid or "") or not _SUB_KEY_ROUTE_RE.match(sub_key or ""):
        return Response("Ugyldig undertekst-ID", status=400)
    try:
        start_sec = max(0.0, float(request.args.get("start") or 0.0))
    except ValueError:
        start_sec = 0.0

    resp = hostd_rpc(
        {
            "cmd": "movies_subtitle_vtt",
            "movie_uid": movie_uid,
            "sub_key": sub_key,
            "start_sec": start_sec,
        },
        timeout=22.0,
    )
    if not resp.get("ok") or not isinstance(resp.get("vtt"), str):
        return Response("WEBVTT\n\n", mimetype="text/vtt; charset=utf-8", status=404)
    vtt_resp = Response(resp["vtt"], mimetype="text/vtt; charset=utf-8")
    vtt_resp.headers["Cache-Control"] = "no-store"
    return vtt_resp


@player_api_bp.get("/movies/<movie_uid>/hls.m3u8")
@lan_media_stream_required
def player_stream_movie_hls_playlist(movie_uid: str):
    from app.services.movies import _HLS_SID_RE, rewrite_hls_playlist_urls

    if not _MOVIE_UID_ROUTE_RE.match(movie_uid or ""):
        return jsonify({"ok": False, "error": "Ugyldig film-ID."}), 400

    sid = str(request.args.get("sid") or "").strip()
    if not _HLS_SID_RE.match(sid):
        return jsonify({"ok": False, "error": "Mangler gyldig HLS-sesjon."}), 400
    prev_sid = str(request.args.get("prev_sid") or "").strip()
    if prev_sid and not _HLS_SID_RE.match(prev_sid):
        prev_sid = ""

    try:
        start_sec = max(0.0, float(request.args.get("start") or 0.0))
    except ValueError:
        start_sec = 0.0
    try:
        audio_idx = max(0, int(request.args.get("audio") or 0))
    except ValueError:
        audio_idx = 0
    burn_sub = str(request.args.get("burn_sub") or "").strip()
    if burn_sub and not _SUB_KEY_ROUTE_RE.match(burn_sub):
        burn_sub = ""
    force_transcode = str(request.args.get("transcode") or "") in {"1", "true"}
    mt_tok = str(request.args.get("mt") or "").strip()

    rpc = hostd_rpc(
        {
            "cmd": "movies_hls_playlist",
            "kind": "movie",
            "sid": sid,
            "prev_sid": prev_sid,
            "movie_uid": movie_uid,
            "start_sec": start_sec,
            "audio_idx": audio_idx,
            "burn_sub_key": burn_sub,
            "force_transcode": force_transcode,
        },
        timeout=18.0,
    )
    if not rpc.get("ok") or not isinstance(rpc.get("m3u8"), str):
        return jsonify({"ok": False, "error": rpc.get("error", "Kunne ikke starte HLS-strøm.")}), 502

    rewritten = rewrite_hls_playlist_urls(rpc["m3u8"], sid=sid, mt_token=mt_tok)
    resp = Response(rewritten, mimetype="application/vnd.apple.mpegurl")
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    resp.headers["X-Accel-Buffering"] = "no"
    return resp


@player_api_bp.get("/dvd/<int:title_num>/hls.m3u8")
@lan_media_stream_required
def player_stream_dvd_hls_playlist(title_num: int):
    from app.services.movies import _HLS_SID_RE, rewrite_hls_playlist_urls

    sid = str(request.args.get("sid") or "").strip()
    if not _HLS_SID_RE.match(sid):
        return jsonify({"ok": False, "error": "Mangler gyldig HLS-sesjon."}), 400
    prev_sid = str(request.args.get("prev_sid") or "").strip()
    if prev_sid and not _HLS_SID_RE.match(prev_sid):
        prev_sid = ""

    try:
        start_sec = max(0.0, float(request.args.get("start") or 0.0))
    except ValueError:
        start_sec = 0.0
    try:
        audio_idx = max(0, int(request.args.get("audio") or 0))
    except ValueError:
        audio_idx = 0
    burn_sub = str(request.args.get("burn_sub") or "").strip()
    if burn_sub and not _SUB_KEY_ROUTE_RE.match(burn_sub):
        burn_sub = ""
    mt_tok = str(request.args.get("mt") or "").strip()

    rpc = hostd_rpc(
        {
            "cmd": "movies_hls_playlist",
            "kind": "dvd",
            "sid": sid,
            "prev_sid": prev_sid,
            "dvd_title": max(1, min(99, int(title_num))),
            "start_sec": start_sec,
            "audio_idx": audio_idx,
            "burn_sub_key": burn_sub,
        },
        timeout=26.0,
    )
    if not rpc.get("ok") or not isinstance(rpc.get("m3u8"), str):
        return jsonify({"ok": False, "error": rpc.get("error", "Kunne ikke starte DVD HLS-strøm.")}), 502

    rewritten = rewrite_hls_playlist_urls(rpc["m3u8"], sid=sid, mt_token=mt_tok)
    resp = Response(rewritten, mimetype="application/vnd.apple.mpegurl")
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    resp.headers["X-Accel-Buffering"] = "no"
    return resp


@player_api_bp.get("/movies/hls/<sid>/<seg_name>")
@lan_media_stream_required
def player_stream_movie_hls_segment(sid: str, seg_name: str):
    from app.services.movies import resolve_hls_segment_file

    seg_file = resolve_hls_segment_file(sid, seg_name)
    if seg_file is None:
        return Response("Segment ikke funnet", status=404)
    try:
        hostd_rpc({"cmd": "movies_hls_touch", "sid": sid, "seg_name": seg_name}, timeout=1.5)
    except Exception:
        pass
    dl = send_file(seg_file, mimetype="video/mp2t", conditional=True)
    dl.headers["Cache-Control"] = "no-store"
    dl.headers["X-Accel-Buffering"] = "no"
    return dl


@player_api_bp.post("/movies/hls/stop")
@lan_session_required
def player_stop_movie_hls():
    from app.services.movies import _HLS_SID_RE

    body = request.get_json(silent=True) or {}
    sid = str(body.get("sid") or "").strip()
    if sid and _HLS_SID_RE.match(sid):
        hostd_rpc({"cmd": "movies_hls_stop", "sid": sid}, timeout=3.0)
    return jsonify({"ok": True})


@player_api_bp.post("/movies/fx-pulse")
@lan_session_required
def player_movie_fx_pulse():
    """Utløser sanntids eksplosjons-/lynglimt på smartlys når film spilles i nettleser med Effektlys aktivert."""
    body = request.get_json(silent=True) or {}
    kind = str(body.get("fx_kind") or "explosion").strip().lower()
    if kind not in {"explosion", "flash", "rumble"}:
        kind = "explosion"
    try:
        strength = max(0.15, min(1.0, float(body.get("strength") or 0.85)))
    except (TypeError, ValueError):
        strength = 0.85
    color_hex = str(body.get("color_hex") or "").strip()[:7]
    resp = hostd_rpc(
        {
            "cmd": "movies_fx_pulse",
            "fx_kind": kind,
            "strength": strength,
            "color_hex": color_hex,
        },
        timeout=2.0,
    )
    return jsonify(resp if resp.get("ok") else {"ok": False})


@player_api_bp.get("/movies/<movie_uid>/stream")
@lan_media_stream_required
def player_stream_movie(movie_uid: str):
    from app.services.movies import open_hostd_movie_stream, resolve_direct_web_movie_file

    if not _MOVIE_UID_ROUTE_RE.match(movie_uid or ""):
        return jsonify({"ok": False, "error": "Ugyldig film-ID."}), 400

    try:
        start_sec = max(0.0, float(request.args.get("start") or 0.0))
    except ValueError:
        start_sec = 0.0
    try:
        audio_idx = max(0, int(request.args.get("audio") or 0))
    except ValueError:
        audio_idx = 0
    burn_sub = str(request.args.get("burn_sub") or "").strip()
    if burn_sub and not _SUB_KEY_ROUTE_RE.match(burn_sub):
        burn_sub = ""
    force_transcode = str(request.args.get("transcode") or "") in {"1", "true"}

    info = hostd_rpc({"cmd": "movies_get_one", "movie_uid": movie_uid}, timeout=4.0)
    mov = info.get("movie") if info.get("ok") and isinstance(info.get("movie"), dict) else None
    if not mov:
        return jsonify({"ok": False, "error": "Fant ikke filmen."}), 404

    if start_sec < 1.0:
        try:
            hostd_rpc({"cmd": "movies_prepare_browser_stream", "kind": "movie"}, timeout=2.5)
        except Exception:
            pass

    # Direkte 0%-CPU HTTP 206 Range-strømming for nettleser-native H.264/AAC .mp4 uten innbrent DVD-tekst
    if (
        not force_transcode
        and mov.get("browser_direct_ok")
        and start_sec < 0.5
        and audio_idx == 0
        and not burn_sub
        and mov.get("source_kind") in {"local", "nas"}
    ):
        direct_file = resolve_direct_web_movie_file(str(mov["source_kind"]), str(mov.get("rel_path") or ""))
        if direct_file is not None:
            dl = send_file(direct_file, mimetype="video/mp4", conditional=True)
            dl.headers["Accept-Ranges"] = "bytes"
            dl.headers["Cache-Control"] = "no-store"
            return dl

    try:
        _hdr, chunk_iter = open_hostd_movie_stream(
            {
                "kind": "movie",
                "movie_uid": movie_uid,
                "start_sec": start_sec,
                "audio_idx": audio_idx,
                "burn_sub_key": burn_sub,
                "force_transcode": force_transcode,
            }
        )
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502

    resp = Response(stream_with_context(chunk_iter), mimetype="video/mp4")
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Accel-Buffering"] = "no"
    return resp


@player_api_bp.get("/dvd/stream/<int:title_num>")
@lan_media_stream_required
def player_stream_dvd(title_num: int):
    from app.services.movies import open_hostd_movie_stream

    try:
        start_sec = max(0.0, float(request.args.get("start") or 0.0))
    except ValueError:
        start_sec = 0.0
    try:
        audio_idx = max(0, int(request.args.get("audio") or 0))
    except ValueError:
        audio_idx = 0
    burn_sub = str(request.args.get("burn_sub") or "").strip()
    if burn_sub and not _SUB_KEY_ROUTE_RE.match(burn_sub):
        burn_sub = ""

    if start_sec < 1.0:
        try:
            hostd_rpc({"cmd": "movies_prepare_browser_stream", "kind": "dvd"}, timeout=2.5)
        except Exception:
            pass

    try:
        _hdr, chunk_iter = open_hostd_movie_stream(
            {
                "kind": "dvd",
                "dvd_title": max(1, min(99, int(title_num))),
                "start_sec": start_sec,
                "audio_idx": audio_idx,
                "burn_sub_key": burn_sub,
            }
        )
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502

    resp = Response(stream_with_context(chunk_iter), mimetype="video/mp4")
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Accel-Buffering"] = "no"
    return resp


@player_api_bp.post("/movies/progress")
@lan_session_required
def player_save_movie_progress():
    from app.services.audiobooks import resolve_profile

    body = request.get_json(silent=True) or {}
    movie_uid = str(body.get("movie_uid") or "").strip()
    if not _MOVIE_UID_ROUTE_RE.match(movie_uid):
        return jsonify({"ok": False, "error": "Ugyldig film-ID."}), 400

    with get_db_conn() as conn:
        prof = resolve_profile(conn, body.get("profile") or body.get("profile_slug"))

    resp = hostd_rpc(
        {
            "cmd": "movies_save_progress",
            "profile_slug": str(prof["slug"]),
            "movie_uid": movie_uid,
            "position_sec": float(body.get("position_sec") or 0.0),
            "duration_sec": float(body.get("duration_sec") or 0.0),
            "audio_idx": body.get("audio_idx"),
            "sub_key": body.get("sub_key"),
        },
        timeout=4.0,
    )
    return jsonify(resp)


@player_api_bp.post("/movies/config")
@lan_session_required
def player_update_movies_config():
    body = request.get_json(silent=True) or {}
    resp = hostd_rpc({"cmd": "movies_update_config", "config": body}, timeout=4.0)
    return jsonify(resp)


@player_api_bp.post("/movies/play-tv")
@lan_session_required
def player_play_movie_on_tv():
    from app.services.audiobooks import resolve_profile

    body = request.get_json(silent=True) or {}
    ip = (request.remote_addr or "0.0.0.0")[:64]
    is_adm = is_admin_authenticated()
    pin = str(body.get("pin") or "").strip()[:8]

    if not is_adm:
        locked_resp = _room_pin_lockout_response(ip)
        if locked_resp is not None:
            return locked_resp

    with get_db_conn() as conn:
        prof = resolve_profile(conn, body.get("profile") or body.get("profile_slug"))

    resp = hostd_rpc(
        {
            "cmd": "movies_play_tv",
            "kind": str(body.get("kind") or "movie"),
            "movie_uid": str(body.get("movie_uid") or ""),
            "dvd_title": int(body.get("dvd_title") or 1),
            "profile_slug": str(prof["slug"]),
            "start_sec": float(body.get("start_sec") or 0.0),
            "audio_idx": int(body.get("audio_idx") or 0),
            "sub_key": str(body.get("sub_key") or ""),
            "cinema_lights": body.get("cinema_lights", True),
            "tv_audio_mode": str(body.get("tv_audio_mode") or ""),
            "pin": pin,
            "admin_bypass": is_adm,
        },
        timeout=25.0,
    )
    if not resp.get("ok"):
        if resp.get("error_code") == "invalid_room_pin":
            return _record_room_pin_failure(
                ip,
                bool(pin),
                str(resp.get("error") or "Krever gyldig 4-sifret Rom-PIN i Møteromsmodus."),
            )
        return jsonify(resp), 400
    return jsonify(resp)


@player_api_bp.post("/movies/control-tv")
@lan_session_required
def player_control_movie_on_tv():
    body = request.get_json(silent=True) or {}
    resp = hostd_rpc({"cmd": "movies_control_tv", **body}, timeout=6.0)
    return jsonify(resp), (200 if resp.get("ok") else 400)


@player_api_bp.post("/movies/<movie_uid>/delete")
@lan_session_required
def player_delete_movie(movie_uid: str):
    uid = (movie_uid or "").strip()
    if not re.match(r"^mov_[0-9a-f]{12,40}$", uid):
        return jsonify({"ok": False, "error": "Ugyldig film-ID."}), 400
    resp = hostd_rpc({"cmd": "movies_delete", "movie_uid": uid}, timeout=20.0)
    return jsonify(resp), (200 if resp.get("ok") else 400)


@player_api_bp.post("/movies/<movie_uid>/move")
@lan_session_required
def player_move_movie(movie_uid: str):
    uid = (movie_uid or "").strip()
    if not re.match(r"^mov_[0-9a-f]{12,40}$", uid):
        return jsonify({"ok": False, "error": "Ugyldig film-ID."}), 400
    body = request.get_json(silent=True) or {}
    target_storage = str(body.get("target_storage") or "").strip().lower()
    if target_storage not in {"local", "nas"}:
        return jsonify({"ok": False, "error": "Målplassering må være 'local' eller 'nas'."}), 400
    resp = hostd_rpc(
        {"cmd": "movies_move", "movie_uid": uid, "target_storage": target_storage},
        timeout=300.0,
    )
    return jsonify(resp), (200 if resp.get("ok") else 400)


@player_api_bp.post("/dvd/eject")
@lan_session_required
def player_dvd_eject():
    resp = hostd_rpc({"cmd": "dvd_eject"}, timeout=10.0)
    return jsonify(resp), (200 if resp.get("ok") else 400)


@player_api_bp.post("/dvd/rip/start")
@lan_session_required
def player_dvd_rip_start():
    body = request.get_json(silent=True) or {}
    storage = "nas" if str(body.get("storage") or "local").strip().lower() == "nas" else "local"
    rip_mode = str(body.get("rip_mode") or "main").strip().lower()
    if rip_mode not in {"main", "all_titles", "title"}:
        rip_mode = "main"
    resp = hostd_rpc(
        {
            "cmd": "dvd_rip_start",
            "title_num": body.get("title_num"),
            "rip_mode": rip_mode,
            "storage": storage,
            "custom_title": str(body.get("custom_title") or "")[:120],
        },
        timeout=12.0,
    )
    return jsonify(resp), (200 if resp.get("ok") else 400)


@player_api_bp.post("/dvd/rip/cancel")
@lan_session_required
def player_dvd_rip_cancel():
    resp = hostd_rpc({"cmd": "dvd_rip_cancel"}, timeout=6.0)
    return jsonify(resp)




