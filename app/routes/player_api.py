"""Åpne LAN-endepunkter for avspilling, SSE-push, rom-scener, podkaster, bibliotek og DSP (CSRF-beskyttet)."""

from __future__ import annotations

import json
import os
import socket
import stat
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Generator
from pathlib import Path
from typing import Any

from flask import Blueprint, Response, current_app, jsonify, request, send_file, session, stream_with_context

from app.auth import (
    admin_required,
    extract_verified_cast_token,
    format_wait_duration_nb,
    get_ip_pin_stripe_lock,
    get_room_pin_lockout,
    is_admin_authenticated,
    issue_cast_session_token,
    lan_session_required,
    log_audit_event,
)
from app.db import get_db_conn
from app.hostd_client import hostd_rpc, sync_schedules_to_hostd
from app.services.country_packs import get_active_radio_country
from app.services.live_metadata import enrich_live_playback_metadata
from app.services.podcasts import (
    fetch_feed_episodes,
    resolve_nrk_episode_audio_url,
    resolve_podcast_audio_url,
    search_apple_podcasts,
)
from app.services.radio_catalog import create_or_cache_station_logo
from app.validators import (
    MAC_RE,
    SINK_ID_RE,
    SLUG_RE,
    ValidationError,
    _SafeRedirectHandler,
    resolve_contained_path,
    slugify_name,
    validate_public_stream_url,
)

player_api_bp = Blueprint("player_api", __name__, url_prefix="/api/player")

ALLOWED_DSP_PROFILES = {"flat", "warm", "voice", "night", "bass"}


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


def _enrich_status(status: dict[str, Any]) -> dict[str, Any]:
    station = status.get("station")
    _persist_podcast_progress_if_playing(status)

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
    return status


@player_api_bp.get("/status")
def player_status():
    resp = hostd_rpc({"cmd": "status"})
    if not resp.get("ok"):
        return jsonify({
            "ok": False,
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

    return jsonify({"ok": True, "status": _enrich_status(resp["status"])})


@player_api_bp.get("/events")
def player_events_sse():
    """Sanntids Server-Sent Events (SSE) push-strøm med begrenset tilkoblingstid for rotasjon."""

    @stream_with_context
    def event_stream() -> Generator[str, None, None]:
        started = time.time()
        last_rev = 0
        # Hold hver SSE-forbindelse åpen i maks 24 sek før klientens EventSource automatisk ruller videre
        while (time.time() - started) < 24.0:
            if last_rev == 0:
                resp = hostd_rpc({"cmd": "status"}, timeout=3.0)
            else:
                resp = hostd_rpc(
                    {"cmd": "wait_status", "since_rev": last_rev, "timeout_sec": 10.0},
                    timeout=13.0,
                )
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
    if not SLUG_RE.match(slug):
        return jsonify({"ok": False, "error": "Ugyldig kanal-ID."}), 400

    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, slug, name, subtitle, stream_url, category, region,
                       nrk_channel_id, logo_filename, accent_color, codec, bitrate
                FROM stations
                WHERE slug = %s AND is_active = TRUE
                """,
                (slug,),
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
    try:
        minutes = int(body.get("minutes", 0))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Ugyldig antall minutter."}), 400

    if not 0 <= minutes <= 240:
        return jsonify({"ok": False, "error": "Sleep-timer må være mellom 0 og 240 minutter."}), 400

    resp = hostd_rpc({"cmd": "set_sleep_timer", "minutes": minutes})
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke oppdatere sleep-timer.")}), 502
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

    return jsonify({"ok": True, "results": results, "country": requested_country})


@player_api_bp.post("/podcasts/subscribe")
@lan_session_required
def player_subscribe_podcast():
    """Legger til en podkast fra Apple Podcasts (med lokalt cachet coverbilde) i Midio."""
    body = request.get_json(silent=True) or {}
    title = str(body.get("title") or "").strip()[:160]
    author = str(body.get("author") or "Apple Podcasts").strip()[:120] or "Apple Podcasts"
    description = str(body.get("description") or body.get("genre") or "Apple Podcasts").strip()[:240]
    raw_rss = str(body.get("rss_url") or "").strip()
    artwork_url = str(body.get("artwork_url") or "").strip()[:600]

    if len(title) < 2:
        return jsonify({"ok": False, "error": "Podkasttittel mangler."}), 400

    try:
        validated_rss = validate_public_stream_url(raw_rss)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    slug = f"pod-{slugify_name(title)}"
    logo_filename = create_or_cache_station_logo(
        logos_dir=current_app.config["LOGOS_DIR"],
        slug=slug,
        name=title,
        category="custom",
        accent_color="#a855f7",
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
                ) VALUES (%s, %s, %s, %s, 'rss', '', %s, %s, '#a855f7', 50, TRUE)
                ON CONFLICT (slug) DO UPDATE SET
                    title = EXCLUDED.title,
                    author = EXCLUDED.author,
                    description = EXCLUDED.description,
                    feed_type = 'rss',
                    rss_url = EXCLUDED.rss_url,
                    logo_filename = EXCLUDED.logo_filename,
                    is_active = TRUE
                RETURNING id, slug, title, author, description, feed_type,
                          nrk_series_id, logo_filename, accent_color
                """,
                (slug, title, author, description, validated_rss, logo_filename),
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
    raw_audio_url = str(body.get("audio_url") or "").strip()
    resume = bool(body.get("resume", True))
    duration_sec = max(0, int(body.get("duration_sec") or 0))

    if not episode_uid:
        return jsonify({"ok": False, "error": "Mangler episode-ID."}), 400

    feed_title = str(body.get("feed_title") or "Norsk Podkast").strip()[:180]
    feed_slug = "pod-oppdatert"
    logo_filename = "pod-oppdatert.svg"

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

    # Gjenopprett NRK serie- og episode-ID fra episode_uid ('nrk:<serie>:<episode>') ved "Fortsett å lytte" når CDN-lenke har utløpt
    if not (nrk_series_id and nrk_episode_id) and episode_uid.startswith("nrk:"):
        uid_parts = episode_uid.split(":", 2)
        if len(uid_parts) == 3 and uid_parts[1].strip() and uid_parts[2].strip():
            nrk_series_id = uid_parts[1].strip()
            nrk_episode_id = uid_parts[2].strip()

    try:
        if nrk_series_id and nrk_episode_id:
            playable_audio_url = resolve_nrk_episode_audio_url(nrk_series_id, nrk_episode_id)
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


# --- 3. Lokalt FLAC/MP3-musikkbibliotek (OwnTone / NAS / USB) ---
@player_api_bp.get("/library")
def player_list_library():
    q = str(request.args.get("q") or "").strip()[:100]
    resp = hostd_rpc({"cmd": "library_list", "query": q})
    return jsonify({"ok": True, "tracks": resp.get("tracks", []) if resp.get("ok") else []})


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


# --- 5. DSP Equalizer & Nattmodus ---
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
                (json.dumps({"profile": profile}),),
            )
        conn.commit()
    return jsonify({"ok": True, "dsp": resp.get("dsp")})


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
