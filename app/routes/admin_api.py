"""Admin-beskyttede endepunkter for lydutgang, Bluetooth, HomeKit, alarmer og kanaler."""

from __future__ import annotations

import json

from flask import Blueprint, current_app, jsonify, request, session

from app.auth import (
    admin_required,
    get_csrf_token,
    is_admin_authenticated,
    is_default_pin_active,
    is_ip_rate_limited,
    log_audit_event,
    update_admin_pin,
    verify_admin_pin,
)
from app.db import get_db_conn
from app.hostd_client import hostd_rpc, sync_schedules_to_hostd
from app.services.radio_catalog import search_norwegian_radiobrowser, validate_and_prepare_station
from app.validators import MAC_RE, SINK_ID_RE, TIME_HHMM_RE, ValidationError

admin_api_bp = Blueprint("admin_api", __name__, url_prefix="/api/admin")


def _client_ip() -> str:
    return (request.remote_addr or "0.0.0.0")[:64]


@admin_api_bp.post("/login")
def admin_login():
    ip = _client_ip()
    if is_ip_rate_limited(ip):
        return jsonify({
            "ok": False,
            "error": "For mange mislykkede innloggingsforsøk. Vent 10 minutter.",
        }), 429

    body = request.get_json(silent=True) or {}
    pin = str(body.get("pin") or "")
    ok, err = verify_admin_pin(pin, ip)
    if not ok:
        return jsonify({"ok": False, "error": err}), 401

    return jsonify({
        "ok": True,
        "is_admin": True,
        "default_pin_warning": is_default_pin_active(),
        "csrf_token": get_csrf_token(),
    })


@admin_api_bp.post("/logout")
def admin_logout():
    session.pop("is_admin", None)
    return jsonify({"ok": True, "is_admin": False, "csrf_token": get_csrf_token()})


@admin_api_bp.get("/overview")
@admin_required
def admin_overview():
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, slug, name, subtitle, stream_url, category, region,
                       logo_filename, accent_color, is_favorite, favorite_order,
                       codec, bitrate, source
                FROM stations
                WHERE is_active = TRUE
                ORDER BY is_favorite DESC, favorite_order ASC, name ASC
                """
            )
            stations = cur.fetchall()

            cur.execute(
                """
                SELECT a.id, a.label, TO_CHAR(a.alarm_time, 'HH24:MI') AS alarm_time,
                       a.days_bitmask, a.station_id, a.target_volume,
                       a.fade_in_sec, a.is_enabled,
                       s.name AS station_name, s.slug AS station_slug
                FROM alarms a
                JOIN stations s ON s.id = a.station_id
                ORDER BY a.alarm_time ASC, a.id ASC
                """
            )
            alarms = cur.fetchall()

    host_resp = hostd_rpc({"cmd": "status"})
    host_status = host_resp.get("status", {}) if host_resp.get("ok") else {}

    return jsonify({
        "ok": True,
        "is_admin": is_admin_authenticated(),
        "default_pin_warning": is_default_pin_active(),
        "stations": stations,
        "alarms": alarms,
        "audio_outputs": host_status.get("audio_outputs", []),
        "bluetooth": host_status.get("bluetooth", {"pairing_active": False, "pairing_remaining_sec": 0, "devices": []}),
        "homekit": host_status.get("homekit", {}),
        "is_simulator": bool(host_status.get("is_simulator", False)),
    })


@admin_api_bp.post("/pin")
@admin_required
def admin_change_pin():
    body = request.get_json(silent=True) or {}
    new_pin = str(body.get("new_pin") or "").strip()
    try:
        update_admin_pin(new_pin, _client_ip())
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "default_pin_warning": False})


@admin_api_bp.post("/output")
@admin_required
def admin_select_output():
    body = request.get_json(silent=True) or {}
    sink_id = str(body.get("sink_id") or "").strip()
    if not SINK_ID_RE.match(sink_id):
        return jsonify({"ok": False, "error": "Ugyldig lydutgang-ID."}), 400

    resp = hostd_rpc({"cmd": "select_output", "sink_id": sink_id})
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": "Kunne ikke bytte lydutgang."}), 502

    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO app_settings (key, value_json, updated_at)
                VALUES ('audio_output', %s::jsonb, NOW())
                ON CONFLICT (key) DO UPDATE SET
                    value_json = EXCLUDED.value_json,
                    updated_at = NOW()
                """,
                (json.dumps({"selected_sink": sink_id}),),
            )
        conn.commit()

    log_audit_event("audio_output_changed", _client_ip(), {"sink_id": sink_id})
    return jsonify({"ok": True, "audio_outputs": resp.get("audio_outputs", [])})


@admin_api_bp.post("/bluetooth/pair")
@admin_required
def admin_bt_pair():
    body = request.get_json(silent=True) or {}
    action = str(body.get("action") or "start")
    if action not in {"start", "stop"}:
        return jsonify({"ok": False, "error": "Ugyldig handling."}), 400

    cmd = "bt_pair_start" if action == "start" else "bt_pair_stop"
    resp = hostd_rpc({"cmd": cmd, "duration_sec": 120})
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": "Kunne ikke styre Bluetooth-adapter."}), 502

    log_audit_event(f"bluetooth_pair_{action}", _client_ip())
    return jsonify({"ok": True, "bluetooth": resp.get("bluetooth")})


@admin_api_bp.post("/bluetooth/remove")
@admin_required
def admin_bt_remove():
    body = request.get_json(silent=True) or {}
    mac = str(body.get("mac") or "").strip()
    if not MAC_RE.match(mac):
        return jsonify({"ok": False, "error": "Ugyldig Bluetooth MAC-adresse."}), 400

    resp = hostd_rpc({"cmd": "bt_remove", "mac": mac})
    log_audit_event("bluetooth_device_removed", _client_ip(), {"mac": mac})
    return jsonify({"ok": bool(resp.get("ok")), "bluetooth": resp.get("bluetooth")})


@admin_api_bp.get("/radiobrowser")
@admin_required
def admin_radiobrowser_search():
    query = str(request.args.get("q") or "").strip()
    try:
        results = search_norwegian_radiobrowser(query=query, limit=30)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502
    return jsonify({"ok": True, "results": results})


@admin_api_bp.post("/stations")
@admin_required
def admin_add_station():
    body = request.get_json(silent=True) or {}
    try:
        prepared = validate_and_prepare_station(
            logos_dir=current_app.config["LOGOS_DIR"],
            name=str(body.get("name") or ""),
            stream_url=str(body.get("stream_url") or ""),
            category=str(body.get("category") or "lokal"),
            region=str(body.get("region") or "Norge"),
            subtitle=str(body.get("subtitle") or ""),
            codec=str(body.get("codec") or "AAC"),
            bitrate=int(body.get("bitrate") or 128),
            accent_color=str(body.get("accent_color") or "#10b981"),
            favicon_url=str(body.get("favicon_url") or ""),
            source=str(body.get("source") or "custom"),
        )
    except (ValidationError, ValueError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    is_fav = bool(body.get("is_favorite", False))
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO stations (
                    slug, name, subtitle, stream_url, category, region,
                    logo_filename, accent_color, is_favorite, favorite_order,
                    codec, bitrate, source, is_active
                ) VALUES (
                    %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, 90,
                    %s, %s, %s, TRUE
                )
                ON CONFLICT (slug) DO UPDATE SET
                    name = EXCLUDED.name,
                    subtitle = EXCLUDED.subtitle,
                    stream_url = EXCLUDED.stream_url,
                    category = EXCLUDED.category,
                    region = EXCLUDED.region,
                    logo_filename = EXCLUDED.logo_filename,
                    is_favorite = EXCLUDED.is_favorite,
                    codec = EXCLUDED.codec,
                    bitrate = EXCLUDED.bitrate,
                    is_active = TRUE
                RETURNING id, slug, name, subtitle, category, region, logo_filename,
                          accent_color, is_favorite, codec, bitrate, source
                """,
                (
                    prepared["slug"],
                    prepared["name"],
                    prepared["subtitle"],
                    prepared["stream_url"],
                    prepared["category"],
                    prepared["region"],
                    prepared["logo_filename"],
                    prepared["accent_color"],
                    is_fav,
                    prepared["codec"],
                    prepared["bitrate"],
                    prepared["source"],
                ),
            )
            station = cur.fetchone()
        conn.commit()

    sync_schedules_to_hostd()
    log_audit_event("station_added", _client_ip(), {"slug": prepared["slug"]})
    return jsonify({"ok": True, "station": station}), 201


@admin_api_bp.post("/stations/<int:station_id>/favorite")
@admin_required
def admin_toggle_favorite(station_id: int):
    body = request.get_json(silent=True) or {}
    is_fav = bool(body.get("is_favorite", True))
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE stations
                SET is_favorite = %s
                WHERE id = %s AND is_active = TRUE
                RETURNING id, slug, is_favorite
                """,
                (is_fav, station_id),
            )
            updated = cur.fetchone()
        conn.commit()

    if not updated:
        return jsonify({"ok": False, "error": "Fant ikke kanalen."}), 404

    sync_schedules_to_hostd()
    return jsonify({"ok": True, "station": updated})


@admin_api_bp.delete("/stations/<int:station_id>")
@admin_required
def admin_delete_station(station_id: int):
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM alarms WHERE station_id = %s", (station_id,))
            in_use = int((cur.fetchone() or {}).get("cnt", 0)) > 0
            if in_use:
                return jsonify({
                    "ok": False,
                    "error": "Kanalen brukes i en vekkerklokke. Endre eller slett alarmen først.",
                }), 409

            cur.execute(
                """
                UPDATE stations
                SET is_active = FALSE, is_favorite = FALSE
                WHERE id = %s AND is_active = TRUE
                RETURNING slug
                """,
                (station_id,),
            )
            removed = cur.fetchone()
        conn.commit()

    if not removed:
        return jsonify({"ok": False, "error": "Fant ikke kanalen."}), 404

    sync_schedules_to_hostd()
    log_audit_event("station_removed", _client_ip(), {"station_id": station_id})
    return jsonify({"ok": True})


@admin_api_bp.post("/alarms")
@admin_required
def admin_create_alarm():
    body = request.get_json(silent=True) or {}
    label = str(body.get("label") or "Morgenradio").strip()[:120] or "Morgenradio"
    alarm_time = str(body.get("alarm_time") or "").strip()
    if not TIME_HHMM_RE.match(alarm_time):
        return jsonify({"ok": False, "error": "Tidspunkt må være på formatet HH:MM."}), 400

    try:
        days_bitmask = int(body.get("days_bitmask", 31))
        station_id = int(body.get("station_id", 0))
        target_volume = int(body.get("target_volume", 55))
        fade_in_sec = int(body.get("fade_in_sec", 45))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Ugyldige tallverdier for alarm."}), 400

    if not 1 <= days_bitmask <= 127:
        return jsonify({"ok": False, "error": "Velg minst én ukedag."}), 400
    if not 5 <= target_volume <= 100:
        return jsonify({"ok": False, "error": "Målvolum må være mellom 5 og 100 %."}), 400
    if not 0 <= fade_in_sec <= 300:
        return jsonify({"ok": False, "error": "Fade-in må være mellom 0 og 300 sekunder."}), 400

    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM stations WHERE id = %s AND is_active = TRUE", (station_id,))
            if not cur.fetchone():
                return jsonify({"ok": False, "error": "Valgt radiokanal finnes ikke."}), 404

            cur.execute(
                """
                INSERT INTO alarms (label, alarm_time, days_bitmask, station_id, target_volume, fade_in_sec, is_enabled)
                VALUES (%s, %s::time, %s, %s, %s, %s, TRUE)
                RETURNING id
                """,
                (label, alarm_time, days_bitmask, station_id, target_volume, fade_in_sec),
            )
            created = cur.fetchone()
        conn.commit()

    sync_schedules_to_hostd()
    log_audit_event("alarm_created", _client_ip(), {"alarm_id": created["id"] if created else 0})
    return jsonify({"ok": True, "alarm_id": created["id"] if created else 0}), 201


@admin_api_bp.post("/alarms/<int:alarm_id>/toggle")
@admin_required
def admin_toggle_alarm(alarm_id: int):
    body = request.get_json(silent=True) or {}
    enabled = bool(body.get("is_enabled", True))
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE alarms
                SET is_enabled = %s
                WHERE id = %s
                RETURNING id, is_enabled
                """,
                (enabled, alarm_id),
            )
            row = cur.fetchone()
        conn.commit()

    if not row:
        return jsonify({"ok": False, "error": "Fant ikke alarmen."}), 404

    sync_schedules_to_hostd()
    return jsonify({"ok": True, "alarm": row})


@admin_api_bp.post("/alarms/<int:alarm_id>/test")
@admin_required
def admin_test_alarm(alarm_id: int):
    body = request.get_json(silent=True) or {}
    force_fallback = bool(body.get("force_fallback", False))

    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT a.id, a.label, a.target_volume, a.fade_in_sec, s.slug AS station_slug
                FROM alarms a
                JOIN stations s ON s.id = a.station_id
                WHERE a.id = %s
                """,
                (alarm_id,),
            )
            alarm = cur.fetchone()

    if not alarm:
        return jsonify({"ok": False, "error": "Fant ikke alarmen."}), 404

    sync_schedules_to_hostd()
    resp = hostd_rpc({"cmd": "test_alarm", "alarm": alarm, "force_fallback": force_fallback})
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": "Kunne ikke utløse testalarm."}), 502
    return jsonify({"ok": True, "status": resp.get("status")})


@admin_api_bp.delete("/alarms/<int:alarm_id>")
@admin_required
def admin_delete_alarm(alarm_id: int):
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM alarms WHERE id = %s RETURNING id", (alarm_id,))
            deleted = cur.fetchone()
        conn.commit()

    if not deleted:
        return jsonify({"ok": False, "error": "Fant ikke alarmen."}), 404

    sync_schedules_to_hostd()
    log_audit_event("alarm_deleted", _client_ip(), {"alarm_id": alarm_id})
    return jsonify({"ok": True})


@admin_api_bp.post("/simulator/event")
@admin_required
def admin_simulator_event():
    if current_app.config["ENV_MODE"] != "dev":
        return jsonify({"ok": False, "error": "Simulator er kun tilgjengelig i utviklingsmodus."}), 403

    body = request.get_json(silent=True) or {}
    source = str(body.get("source") or "")
    event = str(body.get("event") or "start")
    if source not in {"airplay", "spotify", "bluetooth"} or event not in {"start", "stop"}:
        return jsonify({"ok": False, "error": "Ugyldig simulator-hendelse."}), 400

    sample_tracks = {
        "airplay": ("Optimist", "Jahn Teigen", "AirPlay 2 • Andreas sin iPhone"),
        "spotify": ("Take On Me", "a-ha", "Spotify Connect • Hunting High and Low"),
        "bluetooth": ("Elektrisk", "Marcus & Martinus", "Bluetooth A2DP • Andreas sin iPhone"),
    }
    t_title, t_artist, t_album = sample_tracks[source]
    resp = hostd_rpc({
        "cmd": "external_event",
        "source": source,
        "event": event,
        "title": str(body.get("title") or t_title)[:160],
        "artist": str(body.get("artist") or t_artist)[:160],
        "album": str(body.get("album") or t_album)[:160],
    })
    return jsonify(resp)


@admin_api_bp.post("/speakers/pin")
@admin_required
def admin_speaker_pin():
    body = request.get_json(silent=True) or {}
    speaker_id = str(body.get("speaker_id") or "").strip()
    pin = str(body.get("pin") or "").strip()
    if not SINK_ID_RE.match(speaker_id) or not (len(pin) == 4 and pin.isdigit()):
        return jsonify({"ok": False, "error": "Oppgi 4-sifret AirPlay PIN-kode."}), 400

    resp = hostd_rpc({"cmd": "airplay_speaker_pin", "speaker_id": speaker_id, "pin": pin})
    log_audit_event("airplay_speaker_pin", _client_ip(), {"speaker_id": speaker_id})
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": "AirPlay PIN-paring feilet."}), 502
    return jsonify(resp)
