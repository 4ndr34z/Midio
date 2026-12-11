"""Klient for sikker JSON-kommunikasjon med midio-hostd over UNIX-socket."""

from __future__ import annotations

import json
import logging
import socket
from typing import Any

from flask import current_app

from app.db import get_db_conn

logger = logging.getLogger("midio.hostd_client")


def hostd_rpc(payload: dict[str, Any], timeout: float = 2.5) -> dict[str, Any]:
    sock_path = current_app.config["HOSTD_SOCK"]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(timeout)
            client.connect(sock_path)
            client.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
            buf = b""
            while b"\n" not in buf:
                chunk = client.recv(16384)
                if not chunk:
                    break
                buf += chunk
            line = buf.decode("utf-8", errors="replace").strip()
            if not line:
                return {"ok": False, "error": "Tomt svar fra lydmotor."}
            parsed = json.loads(line)
            if isinstance(parsed, dict):
                return parsed
            return {"ok": False, "error": "Ugyldig svar fra lydmotor."}
    except OSError as exc:
        logger.warning("Kunne ikke nå midio-hostd på %s: %s", sock_path, exc)
        return {
            "ok": False,
            "error": "Lydmotoren (midio-hostd) svarer ikke.",
            "offline": True,
        }


def sync_schedules_to_hostd() -> dict[str, Any]:
    """Sender aktiv kanalkatalog og alarmer fra PostgreSQL til midio-hostd."""
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, slug, name, subtitle, stream_url, category, region,
                       nrk_channel_id, logo_filename, accent_color,
                       is_favorite, favorite_order, codec, bitrate
                FROM stations
                WHERE is_active = TRUE
                ORDER BY is_favorite DESC, favorite_order ASC, name ASC
                """
            )
            stations = cur.fetchall()

            cur.execute(
                """
                SELECT a.id, a.label, TO_CHAR(a.alarm_time, 'HH24:MI') AS alarm_time,
                       a.days_bitmask, a.target_volume, a.fade_in_sec, a.is_enabled,
                       a.room_preset_id, rp.name AS room_preset_name,
                       rp.speakers_json AS room_preset_speakers,
                       s.slug AS station_slug, s.name AS station_name
                FROM alarms a
                JOIN stations s ON s.id = a.station_id
                LEFT JOIN room_presets rp ON rp.id = a.room_preset_id
                ORDER BY a.alarm_time ASC
                """
            )
            alarms = cur.fetchall()

            cur.execute(
                """
                SELECT key, value_json
                FROM app_settings
                WHERE key IN ('dsp_eq', 'hdmi_cec', 'hardware_knob')
                """
            )
            cfg_rows = {r["key"]: r["value_json"] for r in cur.fetchall()}

    if isinstance(cfg_rows.get("dsp_eq"), dict):
        hostd_rpc({"cmd": "set_dsp", "profile": cfg_rows["dsp_eq"].get("profile", "flat")})
    if isinstance(cfg_rows.get("hdmi_cec"), dict):
        hostd_rpc({"cmd": "cec_control", "auto_wake": bool(cfg_rows["hdmi_cec"].get("auto_wake", False))})
    if isinstance(cfg_rows.get("hardware_knob"), dict):
        hostd_rpc({"cmd": "configure_knob", "config": cfg_rows["hardware_knob"]})

    return hostd_rpc({"cmd": "sync_catalog", "stations": stations, "alarms": alarms})
