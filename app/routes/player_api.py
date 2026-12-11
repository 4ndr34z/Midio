"""Åpne LAN-endepunkter for avspilling, volum og sleep-timer (CSRF-beskyttet)."""

from __future__ import annotations

from flask import Blueprint, jsonify, request

from app.auth import lan_session_required
from app.db import get_db_conn
from app.hostd_client import hostd_rpc
from app.services.nrk_metadata import get_nrk_live_program
from app.validators import SINK_ID_RE, SLUG_RE

player_api_bp = Blueprint("player_api", __name__, url_prefix="/api/player")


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

    status = resp["status"]
    station = status.get("station")
    if status.get("source") == "radio" and isinstance(station, dict):
        nrk_id = str(station.get("nrk_channel_id") or "")
        if nrk_id:
            nrk_live = get_nrk_live_program(nrk_id)
            if nrk_live.get("program_title"):
                cur_title = str(status["track"].get("title") or "")
                sub_title = str(station.get("subtitle") or "")
                if not cur_title or cur_title in {sub_title, "Kobler til strøm..."}:
                    status["track"]["title"] = nrk_live["program_title"]
                if nrk_live.get("program_description"):
                    status["track"]["album"] = nrk_live["program_description"]

    # Ikke eksponer Admin HomeKit-paringskode på det åpne LAN-statusendepunktet
    if isinstance(status.get("homekit"), dict):
        status["homekit"] = {
            "enabled": status["homekit"].get("enabled", True),
            "paired": status["homekit"].get("paired", False),
        }

    return jsonify({"ok": True, "status": status})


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
    return jsonify({"ok": True, "status": resp.get("status")})


@player_api_bp.post("/stop")
@lan_session_required
def player_stop():
    resp = hostd_rpc({"cmd": "stop"})
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke stoppe avspilling.")}), 502
    return jsonify({"ok": True, "status": resp.get("status")})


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
        return jsonify({"ok": False, "error": "Ugyldig AirPlay 2-høyttaler-ID."}), 400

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

    resp = hostd_rpc(payload)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke oppdatere høyttaler.")}), 502
    return jsonify(resp)
