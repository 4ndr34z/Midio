"""Klient for sikker JSON-kommunikasjon med midio-hostd over UNIX-socket."""

from __future__ import annotations

import errno
import json
import logging
import socket
import time
from typing import Any

from flask import current_app

from app.db import get_db_conn

logger = logging.getLogger("midio.hostd_client")


def hostd_rpc(payload: dict[str, Any], timeout: float = 8.0) -> dict[str, Any]:
    sock_path = current_app.config["HOSTD_SOCK"]
    last_exc: OSError | None = None
    for attempt in range(4):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(timeout)
                client.connect(sock_path)
                client.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
                buf = b""
                while b"\n" not in buf:
                    chunk = client.recv(65536)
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
            last_exc = exc
            if exc.errno in {errno.EAGAIN, errno.EWOULDBLOCK, errno.ECONNREFUSED} and attempt < 3:
                time.sleep(0.045 * (attempt + 1))
                continue
            break
    logger.warning("Kunne ikke nå midio-hostd på %s: %s", sock_path, last_exc)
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
                SELECT id, name, speakers_json, sort_order
                FROM room_presets
                ORDER BY sort_order ASC, name ASC
                """
            )
            room_presets = cur.fetchall()

            cur.execute(
                """
                SELECT key, value_json
                FROM app_settings
                WHERE key IN ('dsp_eq', 'hdmi_cec', 'hardware_knob')
                """
            )
            cfg_rows = {r["key"]: r["value_json"] for r in cur.fetchall()}

    if isinstance(cfg_rows.get("dsp_eq"), dict) and not cfg_rows["dsp_eq"].get("managed_by_eq_engine"):
        prof = str(cfg_rows["dsp_eq"].get("profile", "")).strip()
        if prof and prof != "custom":
            hostd_rpc({"cmd": "set_dsp", "profile": prof})
    if isinstance(cfg_rows.get("hdmi_cec"), dict):
        cec_cfg = cfg_rows["hdmi_cec"]
        cec_rpc: dict[str, Any] = {"cmd": "cec_control", "auto_wake": bool(cec_cfg.get("auto_wake", False))}
        if "remote_enabled" in cec_cfg:
            cec_rpc["remote_enabled"] = bool(cec_cfg.get("remote_enabled", True))
        if "volume_sync" in cec_cfg:
            cec_rpc["volume_sync"] = bool(cec_cfg.get("volume_sync", False))
        hostd_rpc(cec_rpc)
    if isinstance(cfg_rows.get("hardware_knob"), dict):
        hostd_rpc({"cmd": "configure_knob", "config": cfg_rows["hardware_knob"]})

    return hostd_rpc({"cmd": "sync_catalog", "stations": stations, "alarms": alarms, "room_presets": room_presets})
