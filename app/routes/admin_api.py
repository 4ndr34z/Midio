"""Admin-beskyttede endepunkter for lydutgang, Bluetooth, HomeKit, alarmer og kanaler."""

from __future__ import annotations

import json
from pathlib import Path
import secrets
from typing import Any

from flask import Blueprint, Response, current_app, jsonify, request, session

from app.auth import (
    admin_required,
    get_csrf_token,
    get_host_network_topology,
    get_network_access_lock_config,
    get_request_lock_state,
    is_admin_authenticated,
    is_default_pin_active,
    is_ip_rate_limited,
    log_audit_event,
    update_admin_pin,
    update_network_access_lock_config,
    verify_admin_pin,
)
from app.db import get_db_conn
from app.hostd_client import hostd_rpc, sync_schedules_to_hostd
from app.services.acme_dns import (
    DNS_PROVIDERS,
    PROVIDER_MAP,
    build_dns_driver,
    decrypt_credentials,
    encrypt_credentials,
    get_certificate_info,
    mask_secret_preview,
    parse_and_validate_domains,
    read_acme_progress,
    spawn_certificate_issuance,
    validate_acme_email,
)
from app.services.backup_sync import VALID_CATEGORIES, export_backup_bundle, import_backup_bundle
from app.services.nas_music import (
    encrypt_nas_secret,
    load_music_smb_config,
    load_nas_config,
    mutate_nas_music_store,
    public_music_smb_view,
    public_nas_config_view,
    test_nas_connection,
    validate_and_save_music_smb_config,
    validate_nas_base_url,
)
from app.services.country_packs import (
    SUPPORTED_COUNTRIES,
    apply_country_pack,
    get_active_radio_country,
    normalize_country_code,
)
from app.services.fleet_discovery import call_peer_json, get_or_create_fleet_identity
from app.services.radio_catalog import (
    create_or_cache_station_logo,
    search_radiobrowser,
    validate_and_prepare_station,
)
from app.validators import (
    MAC_RE,
    SINK_ID_RE,
    TIME_HHMM_RE,
    ValidationError,
    get_default_ui_layout,
    slugify_name,
    validate_public_stream_url,
    validate_ui_layout_config,
)

admin_api_bp = Blueprint("admin_api", __name__, url_prefix="/api/admin")


def _client_ip() -> str:
    return (request.remote_addr or "0.0.0.0")[:64]


def _get_raw_tls_setting(conn) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute("SELECT value_json FROM app_settings WHERE key = 'tls_acme_config'")
        row = cur.fetchone()
    if not row:
        return {}
    val = row["value_json"] if isinstance(row, dict) else row[0]
    if isinstance(val, str):
        try:
            val = json.loads(val)
        except ValueError:
            return {}
    return val if isinstance(val, dict) else {}


def _build_public_tls_state(conn) -> dict[str, Any]:
    secret_key = str(current_app.config["SECRET_KEY"])
    tls_dir = current_app.config["TLS_DIR"]
    raw_cfg = _get_raw_tls_setting(conn)
    creds = decrypt_credentials(secret_key, str(raw_cfg.get("encrypted_creds") or ""))
    has_token = bool(creds.get("api_token"))
    has_secret = bool(creds.get("api_secret"))

    return {
        "providers": DNS_PROVIDERS,
        "config": {
            "provider": str(raw_cfg.get("provider") or "domeneshop"),
            "domains": ", ".join(raw_cfg.get("domains") or []),
            "email": str(raw_cfg.get("email") or ""),
            "staging": bool(raw_cfg.get("staging", False)),
            "auto_renew": bool(raw_cfg.get("auto_renew", True)),
            "has_credentials": has_token,
            "has_secret": has_secret,
            "token_masked": mask_secret_preview(creds.get("api_token", "")),
        },
        "certificate": get_certificate_info(tls_dir),
        "progress": read_acme_progress(tls_dir),
    }


def _save_tls_config_from_body(conn, body: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    secret_key = str(current_app.config["SECRET_KEY"])
    existing = _get_raw_tls_setting(conn)
    prev_creds = decrypt_credentials(secret_key, str(existing.get("encrypted_creds") or ""))

    provider = str(body.get("provider") or existing.get("provider") or "domeneshop").strip().lower()
    if provider not in PROVIDER_MAP:
        raise ValidationError("Ugyldig DNS-API-leverandør.")

    raw_domains = body.get("domains") if "domains" in body else existing.get("domains", [])
    domains = parse_and_validate_domains(raw_domains)
    email = validate_acme_email(str(body.get("email") if "email" in body else existing.get("email") or ""))
    staging = bool(body.get("staging", existing.get("staging", False)))
    auto_renew = bool(body.get("auto_renew", existing.get("auto_renew", True)))

    new_tok = str(body.get("api_token") or "").strip()
    new_sec = str(body.get("api_secret") or "").strip()
    same_provider = provider == str(existing.get("provider") or "")

    final_tok = new_tok if new_tok else (prev_creds.get("api_token", "") if same_provider else "")
    final_sec = new_sec if new_sec else (prev_creds.get("api_secret", "") if same_provider else "")

    prov_meta = PROVIDER_MAP[provider]
    if "api_token" in prov_meta["fields"] and not final_tok:
        raise ValidationError(f"Oppgi API-token for {prov_meta['name']}.")
    if "api_secret" in prov_meta["fields"] and not final_sec:
        raise ValidationError(f"Oppgi API-hemlighet (Secret) for {prov_meta['name']}.")

    creds = {"api_token": final_tok, "api_secret": final_sec}
    record = {
        "provider": provider,
        "domains": domains,
        "email": email,
        "staging": staging,
        "auto_renew": auto_renew,
        "encrypted_creds": encrypt_credentials(secret_key, creds),
    }

    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO app_settings (key, value_json, updated_at)
            VALUES ('tls_acme_config', %s::jsonb, NOW())
            ON CONFLICT (key) DO UPDATE SET
                value_json = EXCLUDED.value_json,
                updated_at = NOW()
            """,
            (json.dumps(record),),
        )
    conn.commit()
    return record, creds


def _build_access_lock_admin_state() -> dict[str, Any]:
    cfg = get_network_access_lock_config(force_refresh=True)
    topo = get_host_network_topology(force_refresh=True)
    req_st = get_request_lock_state()
    return {
        "mode": cfg["mode"],
        "has_access_pin": bool(cfg["has_access_pin"]),
        "client_ip": req_st["client_ip"],
        "client_iface": req_st["client_iface"],
        "topology": {
            "wlan0_ips": topo.get("wlan0_ips") or [],
            "eth_ips": topo.get("eth_ips") or [],
            "hotspot_ips": topo.get("hotspot_ips") or [],
            "hotspot_active": bool(topo.get("hotspot_active", False)),
            "default_iface": topo.get("default_iface") or "",
            "default_kind": topo.get("default_kind") or "other",
        },
    }


@admin_api_bp.post("/login")
def admin_login():
    ip = _client_ip()
    body = request.get_json(silent=True) or {}
    pin = str(body.get("pin") or "")
    ok, err, retry_after = verify_admin_pin(pin, ip)
    if not ok:
        status_code = 429 if retry_after > 0 else 401
        resp = jsonify({
            "ok": False,
            "error": err,
            "retry_after_sec": retry_after,
        })
        if retry_after > 0:
            resp.headers["Retry-After"] = str(retry_after)
        return resp, status_code

    return jsonify({
        "ok": True,
        "is_admin": True,
        "default_pin_warning": is_default_pin_active(),
        "csrf_token": get_csrf_token(),
    })


@admin_api_bp.post("/logout")
def admin_logout():
    session.pop("is_admin", None)
    session.pop("access_unlocked", None)
    session.pop("access_lock_ver", None)
    st = get_request_lock_state()
    return jsonify({
        "ok": True,
        "is_admin": False,
        "locked_now": bool(st["locked"]),
        "csrf_token": get_csrf_token(),
    })


@admin_api_bp.get("/overview")
@admin_required
def admin_overview():
    with get_db_conn() as conn:
        active_country = get_active_radio_country(conn)
        tls_state = _build_public_tls_state(conn)
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, slug, name, subtitle, stream_url, category, region,
                       logo_filename, accent_color, is_favorite, favorite_order,
                       codec, bitrate, source, country_code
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
                       a.fade_in_sec, a.is_enabled, a.room_preset_id,
                       rp.name AS room_preset_name,
                       s.name AS station_name, s.slug AS station_slug
                FROM alarms a
                JOIN stations s ON s.id = a.station_id
                LEFT JOIN room_presets rp ON rp.id = a.room_preset_id
                ORDER BY a.alarm_time ASC, a.id ASC
                """
            )
            alarms = cur.fetchall()

            cur.execute(
                """
                SELECT id, name, speakers_json
                FROM room_presets
                ORDER BY sort_order ASC, name ASC
                """
            )
            room_presets = cur.fetchall()

            cur.execute(
                """
                SELECT id, slug, title, author, description, feed_type,
                       nrk_series_id, rss_url, logo_filename
                FROM podcast_feeds
                WHERE is_active = TRUE
                ORDER BY sort_order ASC, title ASC
                """
            )
            podcast_feeds = cur.fetchall()
        nas_cfg_pub = public_nas_config_view(load_nas_config(conn))
        music_smb_raw = load_music_smb_config(conn)
        from app.services.audiobooks import load_audiobook_nas_config, public_audiobook_nas_view
        from app.services.fleet_config_sync import load_fleet_share_prefs
        from app.services.movies import load_movie_nas_config, public_movie_nas_config
        ab_nas_raw = load_audiobook_nas_config(conn)
        movie_nas_raw = load_movie_nas_config(conn)
        fleet_share_prefs = load_fleet_share_prefs(conn)

    host_resp = hostd_rpc({"cmd": "status"})
    host_status = host_resp.get("status", {}) if host_resp.get("ok") else {}
    smb_st_resp = hostd_rpc({"cmd": "music_smb_status"}, timeout=4.0)
    smb_mount_obj = smb_st_resp.get("smb_mount", {}) if smb_st_resp.get("ok") else {"mounted": False}
    music_smb_pub = public_music_smb_view(music_smb_raw, mount_status=smb_mount_obj)
    music_smb_pub["mount"] = smb_mount_obj
    ab_st_resp = hostd_rpc({"cmd": "audiobook_nas_status"}, timeout=4.0)
    ab_mount_obj = ab_st_resp.get("nas_mount", {}) if ab_st_resp.get("ok") else {"mounted": False}
    ab_nas_pub = public_audiobook_nas_view(ab_nas_raw, mount_status=ab_mount_obj)
    ab_nas_pub["mount"] = ab_mount_obj
    mv_st_resp = hostd_rpc({"cmd": "movie_nas_status"}, timeout=4.0)
    mv_mount_obj = mv_st_resp.get("nas_mount", {}) if mv_st_resp.get("ok") else {"mounted": False}
    movie_nas_pub = public_movie_nas_config(movie_nas_raw, mount_status=mv_mount_obj)
    movie_nas_pub["mount"] = mv_mount_obj
    hw_resp = hostd_rpc({"cmd": "hw_test"})
    hw_report = hw_resp.get("hardware", {}) if hw_resp.get("ok") else {}
    upd_resp = hostd_rpc({"cmd": "update_status", "force_check": False})
    upd_status = upd_resp.get("updater", {}) if upd_resp.get("ok") else {}
    id_resp = hostd_rpc({"cmd": "device_identity_get"})
    dev_identity = id_resp.get("identity", {}) if id_resp.get("ok") else (host_status.get("device_identity") or {})
    w_resp = hostd_rpc({"cmd": "tv_widgets_get", "refresh": False})
    tv_widgets = w_resp.get("widgets", {}) if w_resp.get("ok") else ((host_status.get("tv") or {}).get("widgets") or {})
    ms_resp = hostd_rpc({"cmd": "media_scan_status"}, timeout=3.0)
    media_scan = ms_resp if ms_resp.get("ok") else {"interval_mode": "daily"}
    wg_resp = hostd_rpc({"cmd": "wireguard_status", "refresh": True}, timeout=6.0)
    wg_state = wg_resp.get("wireguard", {}) if wg_resp.get("ok") else (host_status.get("wireguard") or {})
    usbip_resp = hostd_rpc({"cmd": "usbip_status", "refresh": True, "discover_fleet": False}, timeout=6.0)
    usbip_state = usbip_resp.get("usbip", {}) if usbip_resp.get("ok") else (host_status.get("usbip") or {})
    nfs_resp = hostd_rpc({"cmd": "nfs_server_status", "refresh": True}, timeout=6.0)
    nfs_state = nfs_resp.get("nfs_server", {}) if nfs_resp.get("ok") else (host_status.get("nfs_server") or {})

    return jsonify({
        "ok": True,
        "is_admin": is_admin_authenticated(),
        "default_pin_warning": is_default_pin_active(),
        "radio_country": active_country,
        "supported_countries": SUPPORTED_COUNTRIES,
        "stations": stations,
        "alarms": alarms,
        "room_presets": room_presets,
        "podcast_feeds": podcast_feeds,
        "hardware": hw_report,
        "updater": upd_status,
        "device_identity": dev_identity,
        "tv_widgets": tv_widgets,
        "tls": tls_state,
        "access_lock": _build_access_lock_admin_state(),
        "dsp": host_status.get("dsp", {}),
        "cec": host_status.get("cec", {}),
        "hardware_knob": host_status.get("hardware_knob", {}),
        "audio_outputs": host_status.get("audio_outputs", []),
        "bluetooth": host_status.get("bluetooth", {"pairing_active": False, "pairing_remaining_sec": 0, "devices": []}),
        "homekit": host_status.get("homekit", {}),
        "line_in": host_status.get("line_in", {}),
        "vinyl_id": host_status.get("vinyl_id", {}),
        "usb_cd": host_status.get("usb_cd", {}),
        "rtlsdr": host_status.get("rtlsdr", {}),
        "squeezelite": host_status.get("squeezelite", {}),
        "jukebox": host_status.get("jukebox", {}),
        "nas_music": nas_cfg_pub,
        "music_smb": music_smb_pub,
        "audiobook_nas": ab_nas_pub,
        "movie_nas": movie_nas_pub,
        "media_scan": media_scan,
        "wireguard": wg_state,
        "usbip": usbip_state,
        "nfs_server": nfs_state,
        "fleet_share_prefs": fleet_share_prefs,
        "mqtt": host_status.get("mqtt", {}),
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


@admin_api_bp.get("/access-lock")
@admin_required
def admin_get_access_lock():
    return jsonify({"ok": True, "access_lock": _build_access_lock_admin_state()})


@admin_api_bp.post("/access-lock")
@admin_required
def admin_set_access_lock():
    """Konfigurerer nettverkslås (Av / Kun wlan0 / Bedriftsnett / Alle) og valgfri separat Tilgangs-PIN."""
    body = request.get_json(silent=True) or {}
    mode = body.get("mode")
    access_pin = body.get("access_pin")
    clear_access_pin = bool(body.get("clear_access_pin", False))
    try:
        update_network_access_lock_config(
            mode=str(mode) if mode is not None else None,
            access_pin=str(access_pin) if access_pin is not None else None,
            clear_access_pin=clear_access_pin,
            actor_ip=_client_ip(),
        )
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "access_lock": _build_access_lock_admin_state()})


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
    raw_country = str(request.args.get("country") or "").strip().upper()
    with get_db_conn() as conn:
        active_country = get_active_radio_country(conn)
    search_country = raw_country if raw_country else active_country
    try:
        results = search_radiobrowser(query=query, country_code=search_country, limit=30)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502
    return jsonify({"ok": True, "results": results, "country": search_country})


@admin_api_bp.post("/stations/country")
@admin_required
def admin_switch_radio_country():
    """Bytter aktiv standardpakke til valgt land og beholder stjernemerkede favoritter og egne kanaler."""
    body = request.get_json(silent=True) or {}
    raw_country = str(body.get("country_code") or "").strip().upper()
    try:
        with get_db_conn() as conn:
            result = apply_country_pack(conn, current_app.config["LOGOS_DIR"], raw_country)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    sync_schedules_to_hostd()
    log_audit_event("radio_country_changed", _client_ip(), result)
    return jsonify({"ok": True, "result": result})


@admin_api_bp.post("/stations")
@admin_required
def admin_add_station():
    body = request.get_json(silent=True) or {}
    with get_db_conn() as conn:
        active_country = get_active_radio_country(conn)

    station_cc = normalize_country_code(str(body.get("country_code") or ""), fallback=active_country)
    try:
        prepared = validate_and_prepare_station(
            logos_dir=current_app.config["LOGOS_DIR"],
            name=str(body.get("name") or ""),
            stream_url=str(body.get("stream_url") or ""),
            category=str(body.get("category") or "lokal"),
            region=str(body.get("region") or station_cc),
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
                    logo_filename, accent_color, is_favorite, user_pinned, favorite_order,
                    codec, bitrate, source, country_code, is_active
                ) VALUES (
                    %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, 90,
                    %s, %s, %s, %s, TRUE
                )
                ON CONFLICT (slug) DO UPDATE SET
                    name = EXCLUDED.name,
                    subtitle = EXCLUDED.subtitle,
                    stream_url = EXCLUDED.stream_url,
                    category = EXCLUDED.category,
                    region = EXCLUDED.region,
                    logo_filename = EXCLUDED.logo_filename,
                    is_favorite = EXCLUDED.is_favorite,
                    user_pinned = EXCLUDED.user_pinned,
                    codec = EXCLUDED.codec,
                    bitrate = EXCLUDED.bitrate,
                    country_code = EXCLUDED.country_code,
                    is_active = TRUE
                RETURNING id, slug, name, subtitle, category, region, logo_filename,
                          accent_color, is_favorite, codec, bitrate, source, country_code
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
                    is_fav,
                    prepared["codec"],
                    prepared["bitrate"],
                    prepared["source"],
                    station_cc,
                ),
            )
            station = cur.fetchone()
        conn.commit()

    sync_schedules_to_hostd()
    log_audit_event("station_added", _client_ip(), {"slug": prepared["slug"], "country": station_cc})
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
                SET is_favorite = %s,
                    user_pinned = %s
                WHERE id = %s AND is_active = TRUE
                RETURNING id, slug, is_favorite
                """,
                (is_fav, is_fav, station_id),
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
            cur.execute("SELECT id, slug, source FROM stations WHERE id = %s AND is_active = TRUE", (station_id,))
            st_row = cur.fetchone()
            if not st_row:
                return jsonify({"ok": False, "error": "Fant ikke kanalen."}), 404
            if st_row["source"] == "curated":
                return jsonify({
                    "ok": False,
                    "error": "Standardkanaler kan ikke slettes. Klikk på stjerneknappen (★) for å legge til eller fjerne favoritter.",
                }), 400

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


@admin_api_bp.post("/stations/restore")
@admin_required
def admin_restore_curated_stations():
    """Gjenoppretter standardkanaler for det aktive landet."""
    try:
        with get_db_conn() as conn:
            active_country = get_active_radio_country(conn)
            res = apply_country_pack(conn, current_app.config["LOGOS_DIR"], active_country)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    sync_schedules_to_hostd()
    log_audit_event("curated_stations_restored", _client_ip(), res)
    return jsonify({"ok": True, "restored_count": res["station_count"], "country_code": res["country_code"]})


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

    raw_preset = body.get("room_preset_id")
    room_preset_id: int | None = None
    if raw_preset not in (None, "", 0, "0"):
        try:
            room_preset_id = int(raw_preset)
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "Ugyldig rom-scene for alarm."}), 400

    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM stations WHERE id = %s AND is_active = TRUE", (station_id,))
            if not cur.fetchone():
                return jsonify({"ok": False, "error": "Valgt radiokanal finnes ikke."}), 404

            if room_preset_id is not None:
                cur.execute("SELECT id FROM room_presets WHERE id = %s", (room_preset_id,))
                if not cur.fetchone():
                    return jsonify({"ok": False, "error": "Valgt rom-scene finnes ikke."}), 404

            cur.execute(
                """
                INSERT INTO alarms (
                    label, alarm_time, days_bitmask, station_id,
                    target_volume, fade_in_sec, room_preset_id, is_enabled
                )
                VALUES (%s, %s::time, %s, %s, %s, %s, %s, TRUE)
                RETURNING id
                """,
                (label, alarm_time, days_bitmask, station_id, target_volume, fade_in_sec, room_preset_id),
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
                SELECT a.id, a.label, a.target_volume, a.fade_in_sec,
                       a.room_preset_id, rp.speakers_json AS room_preset_speakers,
                       s.slug AS station_slug
                FROM alarms a
                JOIN stations s ON s.id = a.station_id
                LEFT JOIN room_presets rp ON rp.id = a.room_preset_id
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


@admin_api_bp.post("/podcasts")
@admin_required
def admin_add_podcast():
    body = request.get_json(silent=True) or {}
    title = str(body.get("title") or "").strip()
    feed_type = str(body.get("feed_type") or "rss").strip().lower()
    if len(title) < 2 or len(title) > 160 or feed_type not in {"nrk", "rss"}:
        return jsonify({"ok": False, "error": "Oppgi gyldig podkasttittel og kilde."}), 400

    nrk_series_id = ""
    rss_url = ""
    if feed_type == "nrk":
        nrk_series_id = slugify_name(str(body.get("nrk_series_id") or "")).replace("-", "_")
        if len(nrk_series_id) < 2:
            return jsonify({"ok": False, "error": "Oppgi gyldig NRK-serie-ID."}), 400
    else:
        try:
            rss_url = validate_public_stream_url(str(body.get("rss_url") or ""))
        except ValidationError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    slug = f"pod-{slugify_name(title)}"
    logo_filename = create_or_cache_station_logo(
        logos_dir=current_app.config["LOGOS_DIR"],
        slug=slug,
        name=title,
        category="nrk" if feed_type == "nrk" else "custom",
        accent_color="#38bdf8",
    )

    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO podcast_feeds (
                    slug, title, author, description, feed_type,
                    nrk_series_id, rss_url, logo_filename, accent_color, is_active
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, '#38bdf8', TRUE)
                ON CONFLICT (slug) DO UPDATE SET
                    title = EXCLUDED.title,
                    feed_type = EXCLUDED.feed_type,
                    nrk_series_id = EXCLUDED.nrk_series_id,
                    rss_url = EXCLUDED.rss_url,
                    is_active = TRUE
                RETURNING id, slug, title
                """,
                (
                    slug,
                    title,
                    str(body.get("author") or ("NRK" if feed_type == "nrk" else "RSS"))[:120],
                    str(body.get("description") or "")[:240],
                    feed_type,
                    nrk_series_id,
                    rss_url,
                    logo_filename,
                ),
            )
            created = cur.fetchone()
        conn.commit()
    log_audit_event("podcast_added", _client_ip(), {"slug": slug})
    return jsonify({"ok": True, "podcast": created}), 201


@admin_api_bp.delete("/podcasts/<int:feed_id>")
@admin_required
def admin_delete_podcast(feed_id: int):
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE podcast_feeds SET is_active = FALSE WHERE id = %s RETURNING id", (feed_id,))
            removed = cur.fetchone()
        conn.commit()
    if not removed:
        return jsonify({"ok": False, "error": "Fant ikke podkasten."}), 404
    return jsonify({"ok": True})


@admin_api_bp.post("/library/rescan")
@admin_required
def admin_library_rescan():
    resp = hostd_rpc({"cmd": "library_rescan"})
    log_audit_event("library_rescan", _client_ip())
    return jsonify({"ok": bool(resp.get("ok"))})


@admin_api_bp.post("/cec")
@admin_required
def admin_cec_control():
    body = request.get_json(silent=True) or {}
    action = str(body.get("action") or "").strip().lower()
    if action and action not in {"wake", "standby", "claim", "simulate_key"}:
        return jsonify({"ok": False, "error": "Ugyldig HDMI-CEC-kommando."}), 400

    payload: dict[str, Any] = {"cmd": "cec_control", "action": action}
    if action == "simulate_key":
        payload["key"] = str(body.get("key") or "").strip().lower()[:24]

    cec_db_patch: dict[str, bool] = {}
    for field in ("auto_wake", "remote_enabled", "volume_sync"):
        if field in body and body[field] is not None:
            bval = bool(body[field])
            payload[field] = bval
            cec_db_patch[field] = bval

    if cec_db_patch:
        with get_db_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT value_json FROM app_settings WHERE key = 'hdmi_cec'")
                row = cur.fetchone()
                existing = dict(row["value_json"]) if (row and isinstance(row.get("value_json"), dict)) else {}
                existing.update(cec_db_patch)
                cur.execute(
                    """
                    INSERT INTO app_settings (key, value_json, updated_at)
                    VALUES ('hdmi_cec', %s::jsonb, NOW())
                    ON CONFLICT (key) DO UPDATE SET
                        value_json = EXCLUDED.value_json,
                        updated_at = NOW()
                    """,
                    (json.dumps(existing),),
                )
            conn.commit()

    resp = hostd_rpc(payload)
    return jsonify({"ok": bool(resp.get("ok")), "cec": resp.get("cec")})


@admin_api_bp.post("/knob")
@admin_required
def admin_configure_knob():
    body = request.get_json(silent=True) or {}
    try:
        cfg = {
            "usb_hid_enabled": bool(body.get("usb_hid_enabled", True)),
            "gpio_enabled": bool(body.get("gpio_enabled", False)),
            "pin_clk": int(body.get("pin_clk", 17)),
            "pin_dt": int(body.get("pin_dt", 27)),
            "pin_sw": int(body.get("pin_sw", 22)),
        }
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Ugyldige GPIO-tallverdier."}), 400

    resp = hostd_rpc({"cmd": "configure_knob", "config": cfg})
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke lagre volumhjul-oppsett.")}), 400

    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO app_settings (key, value_json, updated_at)
                VALUES ('hardware_knob', %s::jsonb, NOW())
                ON CONFLICT (key) DO UPDATE SET
                    value_json = EXCLUDED.value_json,
                    updated_at = NOW()
                """,
                (json.dumps(cfg),),
            )
        conn.commit()
    log_audit_event("hardware_knob_updated", _client_ip(), cfg)
    return jsonify({"ok": True, "hardware_knob": resp.get("hardware_knob")})


@admin_api_bp.get("/hw-test")
@admin_required
def admin_hardware_test():
    """Kjører sanntids maskinvare- og RPi 3/4/5 kompatibilitetstest."""
    resp = hostd_rpc({"cmd": "hw_test"})
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": "Kunne ikke kjøre maskinvaretest."}), 502
    return jsonify({"ok": True, "hardware": resp.get("hardware", {})})


@admin_api_bp.get("/update/status")
@admin_required
def admin_update_status():
    """Henter versjonsstatus mot GitHub og eventuell pågående oppgraderingslogg."""
    force_check = request.args.get("check") == "1"
    resp = hostd_rpc({"cmd": "update_status", "force_check": force_check})
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": "Kunne ikke hente oppdateringsstatus."}), 502
    return jsonify({"ok": True, "updater": resp.get("updater", {})})


@admin_api_bp.post("/update/run")
@admin_required
def admin_update_run():
    """Starter innebygd OTA-oppgradering med automatisk Rollback-vern."""
    resp = hostd_rpc({"cmd": "update_start"})
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke starte oppgradering.")}), 500
    log_audit_event("system_upgrade_triggered", _client_ip(), {})
    return jsonify({"ok": True, "updater": resp.get("updater", {})})


@admin_api_bp.post("/update/config")
@admin_required
def admin_update_config():
    """Aktiverer eller deaktiverer valgfri nattlig auto-oppdatering (kl. 04:10)."""
    body = request.get_json(silent=True) or {}
    enabled = bool(body.get("auto_update_enabled", False))
    resp = hostd_rpc({"cmd": "update_config", "auto_update_enabled": enabled})
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": "Kunne ikke lagre oppdateringsinnstilling."}), 500
    log_audit_event("system_upgrade_config_changed", _client_ip(), {"auto_update_enabled": enabled})
    return jsonify({"ok": True, "updater": resp.get("updater", {})})


@admin_api_bp.get("/tls/status")
@admin_required
def admin_tls_status():
    """Henter aktivt TLS-sertifikat og sanntidsfremdrift for ACME DNS-01."""
    with get_db_conn() as conn:
        tls_state = _build_public_tls_state(conn)
    return jsonify({"ok": True, "tls": tls_state})


@admin_api_bp.post("/tls/config")
@admin_required
def admin_tls_save_or_test():
    """Lagrer krypterte DNS-API-nøkler (f.eks. Domeneshop.no) og tester valgfritt DNS-sonetilgang."""
    body = request.get_json(silent=True) or {}
    test_dns = bool(body.get("test_dns", False))
    try:
        with get_db_conn() as conn:
            cfg, creds = _save_tls_config_from_body(conn, body)
            test_msg = ""
            if test_dns:
                driver = build_dns_driver(cfg["provider"], creds["api_token"], creds["api_secret"])
                test_msg = driver.test_zone_access(cfg["domains"])
            tls_state = _build_public_tls_state(conn)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    log_audit_event(
        "tls_dns_tested" if test_dns else "tls_config_saved",
        _client_ip(),
        {"provider": cfg["provider"], "domains": cfg["domains"], "staging": cfg["staging"]},
    )
    return jsonify({"ok": True, "test_message": test_msg, "tls": tls_state})


@admin_api_bp.post("/tls/issue")
@admin_required
def admin_tls_issue_certificate():
    """Starter asynkron Let's Encrypt DNS-01 sertifikatutstedelse og laster inn i Nginx."""
    body = request.get_json(silent=True) or {}
    tls_dir = current_app.config["TLS_DIR"]
    try:
        with get_db_conn() as conn:
            if body.get("domains") or body.get("provider") or body.get("api_token"):
                cfg, creds = _save_tls_config_from_body(conn, body)
            else:
                cfg = _get_raw_tls_setting(conn)
                if not cfg.get("domains") or not cfg.get("provider"):
                    raise ValidationError("Konfigurer domenenavn og DNS-API-nøkkel først.")
                creds = decrypt_credentials(str(current_app.config["SECRET_KEY"]), str(cfg.get("encrypted_creds") or ""))
                if not creds.get("api_token"):
                    raise ValidationError("DNS-API-token mangler.")

            spawn_certificate_issuance(
                tls_dir=tls_dir,
                provider_id=str(cfg["provider"]),
                api_token=creds["api_token"],
                api_secret=creds["api_secret"],
                domains=list(cfg["domains"]),
                email=str(cfg.get("email") or ""),
                staging=bool(cfg.get("staging", False)),
                on_reload_nginx=lambda: hostd_rpc({"cmd": "reload_tls"}),
            )
            tls_state = _build_public_tls_state(conn)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    log_audit_event(
        "tls_certificate_requested",
        _client_ip(),
        {"provider": cfg["provider"], "domains": cfg["domains"], "staging": cfg.get("staging", False)},
    )
    return jsonify({"ok": True, "tls": tls_state})


# --- Enhetsidentitet (.local), 1-klikks Backup/Kloning & TV-hvileskjermkort (Yr, Kalender, Foto) ---
@admin_api_bp.get("/device-identity")
@admin_required
def admin_get_device_identity():
    resp = hostd_rpc({"cmd": "device_identity_get"}, timeout=5.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke hente enhetsidentitet.")}), 502
    return jsonify({"ok": True, "identity": resp.get("identity", {})})


@admin_api_bp.post("/device-identity")
@admin_required
def admin_set_device_identity():
    """Endrer boksens nettverksnavn (<navn>.local) og visningsnavn atomisk uten å røre Admin-PIN eller Let's Encrypt."""
    body = request.get_json(silent=True) or {}
    hostname = str(body.get("hostname") or "").strip().lower()
    display_name = str(body.get("display_name") or "").strip()
    if not hostname:
        return jsonify({"ok": False, "error": "Oppgi ønsket nettverksnavn (f.eks. stue eller kjokken)."}), 400

    resp = hostd_rpc(
        {"cmd": "device_rename", "hostname": hostname, "display_name": display_name},
        timeout=50.0,
    )
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke endre nettverksnavn.")}), 400

    log_audit_event(
        "device_renamed",
        _client_ip(),
        {"hostname_local": resp.get("hostname_local"), "display_name": resp.get("display_name")},
    )
    return jsonify(resp)


@admin_api_bp.get("/backup/export")
@admin_required
def admin_export_backup():
    """Eksporterer valgte kategorier som portabel .json-sikkerhetskopi (aldri Admin-PIN, vertsnavn eller TLS-nøkler)."""
    raw_cats = str(request.args.get("categories") or "").strip()
    cats = [c.strip().lower() for c in raw_cats.split(",") if c.strip()] if raw_cats else list(VALID_CATEGORIES)

    id_resp = hostd_rpc({"cmd": "device_identity_get"}, timeout=3.0)
    id_info = id_resp.get("identity") or {}
    dev_name = str(id_info.get("display_name") or "Midio")
    host_slug = str(id_info.get("hostname") or "midio")

    with get_db_conn() as conn:
        bundle = export_backup_bundle(conn, current_app.config["LOGOS_DIR"], device_name=dev_name, categories=cats)

    log_audit_event("backup_exported", _client_ip(), {"categories": bundle.get("categories")})
    if request.args.get("download") == "1":
        payload_bytes = json.dumps(bundle, ensure_ascii=False, indent=2).encode("utf-8")
        fname = f"midio-backup-{host_slug}.json"
        return Response(
            payload_bytes,
            mimetype="application/json",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )
    return jsonify({"ok": True, "bundle": bundle})


@admin_api_bp.post("/backup/import")
@admin_required
def admin_import_backup():
    """Importerer valgte kategorier fra opplastet Midio .json-sikkerhetskopi."""
    bundle: dict[str, Any] | None = None
    cats: list[str] | None = None

    if request.files and "file" in request.files:
        f = request.files["file"]
        raw = f.read(8 * 1024 * 1024)
        try:
            parsed = json.loads(raw.decode("utf-8"))
            if isinstance(parsed, dict):
                bundle = parsed
        except ValueError:
            return jsonify({"ok": False, "error": "Filen er ikke gyldig JSON."}), 400
        raw_cats = str(request.form.get("categories") or "").strip()
        if raw_cats:
            cats = [c.strip().lower() for c in raw_cats.split(",") if c.strip()]
    else:
        body = request.get_json(silent=True) or {}
        if isinstance(body.get("bundle"), dict):
            bundle = body["bundle"]
        elif body.get("midio_backup_version"):
            bundle = body
        if isinstance(body.get("categories"), list):
            cats = [str(c).strip().lower() for c in body["categories"]]

    if not isinstance(bundle, dict):
        return jsonify({"ok": False, "error": "Fant ingen gyldig sikkerhetskopipakke."}), 400

    try:
        with get_db_conn() as conn:
            counts = import_backup_bundle(
                conn,
                current_app.config["LOGOS_DIR"],
                bundle,
                selected_categories=cats,
            )
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    log_audit_event("backup_imported", _client_ip(), {"counts": counts})
    return jsonify({"ok": True, "imported": counts})


@admin_api_bp.post("/fleet/clone")
@admin_required
def admin_fleet_clone_to_peer():
    """1-klikks direkte LAN-kloning og «Del i flåte» av valgte kategorier til én eller alle sammenkoblede Midio-bokser."""
    from app.services.fleet_config_sync import (
        broadcast_fleet_config_to_peers,
        build_local_fleet_sync_payload,
    )

    body = request.get_json(silent=True) or {}
    peer_id = str(body.get("peer_id") or "").strip() or "all"
    raw_cats = body.get("categories") if isinstance(body.get("categories"), list) else list(VALID_CATEGORIES)
    requested = [str(c).strip().lower() for c in raw_cats if str(c).strip()]

    backup_cats = [c for c in requested if c in VALID_CATEGORIES]
    want_nas_sync = "nas_storage" in requested
    want_usbip_sync = "usbip_devices" in requested

    if not backup_cats and not want_nas_sync and not want_usbip_sync:
        return jsonify({"ok": False, "error": "Velg minst én kategori å dele i flåten."}), 400

    id_resp = hostd_rpc({"cmd": "device_identity_get"}, timeout=3.0)
    dev_name = str((id_resp.get("identity") or {}).get("display_name") or "Midio")

    with get_db_conn() as conn:
        fleet_cfg = get_or_create_fleet_identity(conn, dev_name)
        peers_map: dict[str, dict[str, Any]] = fleet_cfg.get("peers") or {}
        if not peers_map:
            return jsonify({"ok": False, "error": "Par minst én Midio-boks i toppmenyen først."}), 404

        if peer_id == "all":
            target_peers = list(peers_map.items())
        else:
            p_one = peers_map.get(peer_id)
            if not isinstance(p_one, dict):
                return jsonify({"ok": False, "error": "Velg en sammenkoblet Midio-boks på lokalnettet først."}), 404
            target_peers = [(peer_id, p_one)]

        bundle = (
            export_backup_bundle(conn, current_app.config["LOGOS_DIR"], device_name=dev_name, categories=backup_cats)
            if backup_cats
            else None
        )

        sync_sections: list[str] = []
        if want_nas_sync:
            sync_sections.extend(["music_smb", "audiobook_nas", "movie_nas", "nas_music"])
        if want_usbip_sync:
            sync_sections.append("usbip")
        sync_payload = build_local_fleet_sync_payload(conn, sync_sections) if sync_sections else None

        synced_names: list[str] = []
        agg_imported: dict[str, int] = {}
        last_err = ""

        if bundle and backup_cats:
            for _pid, peer in target_peers:
                target_host = str(peer.get("last_ip") or peer.get("host") or peer.get("hostname_local") or "").strip()
                try:
                    remote_res = call_peer_json(
                        target_host,
                        "/api/player/fleet/clone-receive",
                        method="POST",
                        payload={"bundle": bundle, "categories": backup_cats},
                        self_id=str(fleet_cfg["self_id"]),
                        secret_hex=str(peer.get("secret_hex") or ""),
                        timeout=16.0,
                    )
                    if remote_res.get("ok"):
                        p_name = str(peer.get("display_name") or target_host)
                        if p_name not in synced_names:
                            synced_names.append(p_name)
                        for k, v in (remote_res.get("imported") or {}).items():
                            agg_imported[k] = max(agg_imported.get(k, 0), int(v or 0))
                    else:
                        last_err = str(remote_res.get("error") or "Kloning ble avvist av mål-boksen.")
                except ValidationError as exc:
                    last_err = str(exc)

        if sync_payload:
            sync_res = broadcast_fleet_config_to_peers(
                conn,
                sync_payload,
                target_peer_id=peer_id,
                attach_server_usbip_on_first_peer=False,
            )
            for p_name in sync_res.get("synced_peers") or []:
                if p_name not in synced_names:
                    synced_names.append(p_name)
            if want_nas_sync:
                agg_imported["nas_storage"] = 1
            if want_usbip_sync:
                agg_imported["usbip_devices"] = len(sync_payload.get("usbip_items") or [])
            if sync_res.get("failed_peers") and not synced_names:
                last_err = str(sync_res["failed_peers"][0].get("error") or last_err)

    if not synced_names:
        return jsonify({"ok": False, "error": last_err or "Fikk ikke kontakt med mål-boksen i flåten."}), 502

    target_label = ", ".join(synced_names)
    log_audit_event(
        "fleet_cloned_to_peer",
        _client_ip(),
        {"peer_id": peer_id, "targets": synced_names, "imported": agg_imported},
    )
    return jsonify({
        "ok": True,
        "target_name": target_label,
        "synced_peers": synced_names,
        "imported": agg_imported,
    })


@admin_api_bp.post("/fleet/share-config")
@admin_required
def admin_fleet_share_config():
    """Lagrer «Del i flåte»-valg og synkroniserer valgte NAS- / USB over Ethernet-oppsett til sammenkoblede enheter."""
    from app.services.fleet_config_sync import (
        broadcast_fleet_config_to_peers,
        build_local_fleet_sync_payload,
        load_fleet_share_prefs,
        save_fleet_share_prefs,
    )

    body = request.get_json(silent=True) or {}
    peer_id = str(body.get("peer_id") or "all").strip() or "all"
    prefs_in = body.get("prefs") if isinstance(body.get("prefs"), dict) else {}
    sections = body.get("sections") if isinstance(body.get("sections"), list) else []
    nfs_peer_share = body.get("nfs_peer_share") if isinstance(body.get("nfs_peer_share"), dict) else None
    usbip_override = body.get("usbip_items") if isinstance(body.get("usbip_items"), list) else None

    with get_db_conn() as conn:
        prefs = save_fleet_share_prefs(conn, prefs_in) if prefs_in else load_fleet_share_prefs(conn)
        clean_secs = [str(s).strip().lower() for s in sections if str(s).strip()]
        if nfs_peer_share and "nfs_peer_share" not in clean_secs:
            clean_secs.append("nfs_peer_share")
        if usbip_override is not None and "usbip" not in clean_secs:
            clean_secs.append("usbip")

        sync_res: dict[str, Any] = {"ok": True, "synced_peers": [], "failed_peers": [], "peer_count": 0}
        if clean_secs:
            payload = build_local_fleet_sync_payload(
                conn,
                clean_secs,
                usbip_override=usbip_override,
                nfs_peer_share=nfs_peer_share,
            )
            try:
                sync_res = broadcast_fleet_config_to_peers(
                    conn,
                    payload,
                    target_peer_id=peer_id,
                    attach_server_usbip_on_first_peer=bool(body.get("attach_on_peer", True)),
                )
            except ValidationError as exc:
                return jsonify({"ok": False, "error": str(exc), "fleet_share_prefs": prefs}), 400

    log_audit_event(
        "fleet_config_shared",
        _client_ip(),
        {"sections": clean_secs, "synced_peers": sync_res.get("synced_peers")},
    )
    return jsonify({
        "ok": True,
        "fleet_share_prefs": prefs,
        "fleet_sync": sync_res,
    })


@admin_api_bp.get("/tv-widgets")
@admin_required
def admin_get_tv_widgets():
    refresh = request.args.get("refresh", "1") != "0"
    resp = hostd_rpc({"cmd": "tv_widgets_get", "refresh": refresh}, timeout=10.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke hente TV-hvileskjermkort.")}), 502
    return jsonify({"ok": True, "widgets": resp.get("widgets", {})})


@admin_api_bp.get("/tv-widgets/weather-search")
@admin_required
def admin_search_tv_weather_locations():
    """Søker etter norske steder via Kartverket Stedsnavn (samme kilde som Yr.no) + internasjonale byer."""
    q = str(request.args.get("q") or "").strip()[:80]
    if len(q) < 2:
        return jsonify({"ok": True, "results": []})
    resp = hostd_rpc({"cmd": "tv_weather_search", "query": q, "limit": 12}, timeout=8.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Stedssøk feilet.")}), 502
    return jsonify({"ok": True, "results": resp.get("results", [])})


@admin_api_bp.post("/tv-widgets")
@admin_required
def admin_save_tv_widgets():
    body = request.get_json(silent=True) or {}
    cfg_in = body.get("config") if isinstance(body.get("config"), dict) else body
    resp = hostd_rpc({"cmd": "tv_widgets_config", "config": cfg_in}, timeout=12.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke lagre TV-hvileskjermkort.")}), 400
    log_audit_event("tv_widgets_updated", _client_ip(), {"weather": cfg_in.get("weather_enabled"), "calendar": cfg_in.get("calendar_enabled"), "photos": cfg_in.get("photos_enabled")})
    return jsonify({"ok": True, "widgets": resp.get("widgets", {})})


@admin_api_bp.post("/tv-widgets/photos")
@admin_required
def admin_upload_tv_photo():
    """Laster opp bilde til TV-fotokarusellen (skaleres automatisk lokalt til 1920x1080 JPEG)."""
    raw_bytes = b""
    orig_name = "photo.jpg"
    if request.files and "file" in request.files:
        f = request.files["file"]
        orig_name = str(f.filename or "photo.jpg")[:80]
        raw_bytes = f.read(16 * 1024 * 1024 + 1)
    else:
        orig_name = str(request.headers.get("X-Photo-Name") or "photo.jpg")[:80]
        raw_bytes = request.get_data(cache=False)

    if not raw_bytes or len(raw_bytes) > 16 * 1024 * 1024:
        return jsonify({"ok": False, "error": "Velg en bildefil (JPEG/PNG/WebP, maks 16 MB)."}), 400

    run_dir: Path = Path(current_app.config["RUN_DIR"])
    run_dir.mkdir(parents=True, exist_ok=True)
    temp_fn = f"upload_{secrets.token_hex(10)}.bin"
    staging = run_dir / temp_fn
    try:
        staging.write_bytes(raw_bytes)
    except OSError as exc:
        return jsonify({"ok": False, "error": f"Kunne ikke mellomlagre bilde: {exc}"}), 500

    resp = hostd_rpc(
        {"cmd": "tv_photo_upload", "temp_filename": temp_fn, "original_name": orig_name},
        timeout=15.0,
    )
    if staging.exists():
        try:
            staging.unlink()
        except OSError:
            pass

    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Bildeopplasting feilet.")}), 400
    log_audit_event("tv_photo_uploaded", _client_ip(), {"photo": resp.get("photo")})
    return jsonify({"ok": True, "photo": resp.get("photo"), "widgets": resp.get("widgets", {})}), 201


@admin_api_bp.get("/tv-widgets/photos/<filename>")
@admin_required
def admin_get_tv_photo_thumb(filename: str):
    import base64

    resp = hostd_rpc({"cmd": "tv_photo_thumb", "filename": filename}, timeout=5.0)
    b64 = str(resp.get("thumb_b64") or "")
    if not resp.get("ok") or not b64:
        return Response(b"", status=404)
    raw = base64.b64decode(b64.encode("ascii"))
    mime = "image/png" if raw.startswith(b"\x89PNG") else "image/jpeg"
    return Response(raw, mimetype=mime, headers={"Cache-Control": "private, max-age=3600"})


@admin_api_bp.delete("/tv-widgets/photos/<filename>")
@admin_required
def admin_delete_tv_photo(filename: str):
    resp = hostd_rpc({"cmd": "tv_photo_delete", "filename": filename}, timeout=6.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": "Fant ikke bildet."}), 404
    log_audit_event("tv_photo_deleted", _client_ip(), {"filename": filename})
    return jsonify({"ok": True, "widgets": resp.get("widgets", {})})


@admin_api_bp.get("/mqtt")
@admin_required
def admin_get_mqtt():
    resp = hostd_rpc({"cmd": "mqtt_status"}, timeout=5.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": "Kunne ikke hente MQTT-status."}), 502
    return jsonify({"ok": True, "mqtt": resp.get("mqtt", {})})


@admin_api_bp.post("/mqtt")
@admin_required
def admin_save_mqtt():
    body = request.get_json(silent=True) or {}
    cfg_in = body.get("config") if isinstance(body.get("config"), dict) else body
    resp = hostd_rpc({"cmd": "mqtt_config", "config": cfg_in}, timeout=8.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke lagre MQTT-innstillinger.")}), 400
    log_audit_event(
        "mqtt_config_updated",
        _client_ip(),
        {"enabled": bool(cfg_in.get("enabled")), "broker_host": str(cfg_in.get("broker_host") or "")[:80]},
    )
    return jsonify({"ok": True, "mqtt": resp.get("mqtt", {})})


@admin_api_bp.post("/mqtt/discover")
@admin_required
def admin_discover_mqtt():
    resp = hostd_rpc({"cmd": "mqtt_discover"}, timeout=12.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke søke på lokalnettet.")}), 502
    return jsonify({"ok": True, "devices": resp.get("devices", [])})


@admin_api_bp.post("/mqtt/test")
@admin_required
def admin_test_mqtt():
    body = request.get_json(silent=True) or {}
    cfg_in = body.get("config") if isinstance(body.get("config"), dict) else body
    resp = hostd_rpc({"cmd": "mqtt_test", "config": cfg_in}, timeout=10.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke teste MQTT-tilkobling.")}), 502
    return jsonify({"ok": True, "test": resp.get("test", {})})


@admin_api_bp.post("/mqtt/republish")
@admin_required
def admin_republish_mqtt():
    resp = hostd_rpc({"cmd": "mqtt_republish"}, timeout=6.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke synkronisere Home Assistant-entiteter.")}), 502
    return jsonify(
        {
            "ok": True,
            "republished": bool(resp.get("republished")),
            "entity_count": int(resp.get("entity_count") or 16),
            "mqtt": resp.get("mqtt", {}),
        }
    )


@admin_api_bp.post("/atmosphere/ha/connect")
@admin_required
def admin_atmosphere_ha_connect():
    body = request.get_json(silent=True) or {}
    req_rpc: dict[str, Any] = {
        "cmd": "atmosphere_ha_connect",
        "ha_url": str(body.get("ha_url") or "").strip()[:180],
        "ha_token": str(body.get("ha_token") or "").strip()[:1024],
    }
    if isinstance(body.get("ha_entity_ids"), list):
        req_rpc["ha_entity_ids"] = body["ha_entity_ids"][:16]
    if "ha_enabled" in body:
        req_rpc["ha_enabled"] = bool(body.get("ha_enabled"))
    resp = hostd_rpc(req_rpc, timeout=8.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke hente lys fra Home Assistant.")}), 400
    log_audit_event("atmosphere_ha_connected", _client_ip(), {"ha_url": req_rpc["ha_url"][:80]})
    return jsonify(resp)


@admin_api_bp.post("/atmosphere/ha/select")
@admin_required
def admin_atmosphere_ha_select():
    body = request.get_json(silent=True) or {}
    eids = body.get("ha_entity_ids") if isinstance(body.get("ha_entity_ids"), list) else []
    req_rpc: dict[str, Any] = {"cmd": "atmosphere_ha_select", "ha_entity_ids": eids[:16]}
    if "ha_enabled" in body:
        req_rpc["ha_enabled"] = bool(body.get("ha_enabled"))
    resp = hostd_rpc(req_rpc, timeout=6.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke oppdatere valgte lys.")}), 400
    return jsonify(resp)


@admin_api_bp.post("/atmosphere/ha/test")
@admin_required
def admin_atmosphere_ha_test():
    resp = hostd_rpc({"cmd": "atmosphere_ha_test"}, timeout=8.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke teste Home Assistant-lys.")}), 400
    return jsonify(resp)


@admin_api_bp.post("/atmosphere/ha/unpair")
@admin_required
def admin_atmosphere_ha_unpair():
    resp = hostd_rpc({"cmd": "atmosphere_ha_unpair"}, timeout=6.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke koble fra Home Assistant-lys.")}), 400
    log_audit_event("atmosphere_ha_unpaired", _client_ip(), {})
    return jsonify(resp)


@admin_api_bp.post("/linein")
@admin_required
def admin_save_linein():
    body = request.get_json(silent=True) or {}
    cfg_in = body.get("config") if isinstance(body.get("config"), dict) else body
    resp = hostd_rpc({"cmd": "linein_config", "config": cfg_in}, timeout=6.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke lagre Line-In-oppsett.")}), 400
    log_audit_event("linein_config_updated", _client_ip(), cfg_in)
    return jsonify({"ok": True, "line_in": resp.get("line_in", {})})


@admin_api_bp.post("/vinyl-id")
@admin_required
def admin_save_vinyl_id():
    body = request.get_json(silent=True) or {}
    cfg_in = body.get("config") if isinstance(body.get("config"), dict) else body
    resp = hostd_rpc({"cmd": "vinyl_id_config", "config": cfg_in}, timeout=6.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke lagre Vinyl-ID-innstillinger.")}), 400
    log_audit_event("vinyl_id_config_updated", _client_ip(), {"enabled": bool(cfg_in.get("enabled", True))})
    return jsonify({"ok": True, "vinyl_id": resp.get("vinyl_id", {})})


def _execute_smb_mount_operation(
    *,
    mount_cmd: str,
    unmount_cmd: str,
    status_cmd: str,
    status_field: str,
    mount_payload: dict[str, Any],
    timeout_sec: float = 24.0,
) -> tuple[bool, dict[str, Any], dict[str, Any]]:
    op = str(mount_payload.get("op") or ("mount" if mount_payload.get("enabled") else "unmount_all"))
    boot_conns = mount_payload.get("boot_connections")
    slot_id = str(mount_payload.get("slot_id") or "").strip().lower()

    if op == "mount":
        m_resp = hostd_rpc(
            {"cmd": mount_cmd, "config": mount_payload, "boot_connections": boot_conns},
            timeout=timeout_sec,
        )
        st_resp = hostd_rpc({"cmd": status_cmd}, timeout=5.0)
        st_obj = st_resp.get(status_field, {}) if st_resp.get("ok") else {"mounted": False}
        if not m_resp.get("ok"):
            return False, m_resp, st_obj
        # Sikre at eventuelle søsken-tilkoblinger (f.eks. nas_1 etter migrering fra gammel direkte-mount) også er montert!
        mounts_now = st_obj.get("mounts") if isinstance(st_obj.get("mounts"), dict) else {}
        remounted_sibling = False
        for item in (boot_conns or []):
            sib_id = str(item.get("slot_id") or item.get("id") or "").strip().lower()
            if sib_id and sib_id != slot_id and not (isinstance(mounts_now.get(sib_id), dict) and mounts_now[sib_id].get("mounted")):
                r_sib = hostd_rpc({"cmd": mount_cmd, "config": item, "boot_connections": boot_conns}, timeout=timeout_sec)
                if r_sib.get("ok"):
                    remounted_sibling = True
        if remounted_sibling:
            st_resp2 = hostd_rpc({"cmd": status_cmd}, timeout=5.0)
            if st_resp2.get("ok"):
                st_obj = st_resp2.get(status_field, st_obj)
        return True, st_obj, st_obj

    if op == "unmount_slot":
        m_resp = hostd_rpc(
            {"cmd": unmount_cmd, "slot_id": slot_id, "boot_connections": boot_conns},
            timeout=14.0,
        )
        st_resp = hostd_rpc({"cmd": status_cmd}, timeout=5.0)
        st_obj = st_resp.get(status_field, {}) if st_resp.get("ok") else {"mounted": False}
        return True, st_obj if st_resp.get("ok") else m_resp, st_obj

    if op == "sync_all":
        hostd_rpc({"cmd": unmount_cmd, "boot_connections": boot_conns or []}, timeout=14.0)
        last_err = ""
        for item in (boot_conns or []):
            r_one = hostd_rpc({"cmd": mount_cmd, "config": item, "boot_connections": boot_conns}, timeout=timeout_sec)
            if not r_one.get("ok"):
                last_err = str(r_one.get("error") or last_err)
        st_resp = hostd_rpc({"cmd": status_cmd}, timeout=5.0)
        st_obj = st_resp.get(status_field, {}) if st_resp.get("ok") else {"mounted": False}
        if last_err and not st_obj.get("mounted"):
            return False, {"ok": False, "error": last_err}, st_obj
        return True, st_obj, st_obj

    m_resp = hostd_rpc({"cmd": unmount_cmd, "boot_connections": []}, timeout=14.0)
    st_resp = hostd_rpc({"cmd": status_cmd}, timeout=5.0)
    st_obj = st_resp.get(status_field, {}) if st_resp.get("ok") else {"mounted": False}
    return True, st_obj if st_resp.get("ok") else m_resp, st_obj


@admin_api_bp.get("/nas-music")
@admin_required
def admin_get_nas_music():
    with get_db_conn() as conn:
        cfg = load_nas_config(conn)
    return jsonify({"ok": True, "nas_music": public_nas_config_view(cfg)})


@admin_api_bp.post("/nas-music")
@admin_required
def admin_save_nas_music():
    body = request.get_json(silent=True) or {}
    cfg_in = dict(body.get("config") if isinstance(body.get("config"), dict) else body)
    if "action" in body and "action" not in cfg_in:
        cfg_in["action"] = body["action"]
    if "id" in body and "id" not in cfg_in:
        cfg_in["id"] = body["id"]

    with get_db_conn() as conn:
        existing = load_nas_config(conn)

    try:
        new_cfg, test_msg = mutate_nas_music_store(existing, cfg_in, test_now=bool(body.get("test_now")))
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    fleet_sync_info: dict[str, Any] | None = None
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO app_settings (key, value_json, updated_at)
                VALUES ('nas_music_config', %s::jsonb, NOW())
                ON CONFLICT (key) DO UPDATE SET value_json = EXCLUDED.value_json, updated_at = NOW()
                """,
                (json.dumps(new_cfg, ensure_ascii=False),),
            )
        conn.commit()
        from app.services.fleet_config_sync import (
            broadcast_fleet_config_to_peers,
            build_local_fleet_sync_payload,
            load_fleet_share_prefs,
            save_fleet_share_prefs,
        )

        prefs = load_fleet_share_prefs(conn)
        if "share_in_fleet" in body or "share_in_fleet" in cfg_in:
            want_share = bool(body.get("share_in_fleet", cfg_in.get("share_in_fleet", False)))
            prefs = save_fleet_share_prefs(conn, {"nas_music": want_share})
        if prefs.get("nas_music"):
            p_sync = build_local_fleet_sync_payload(conn, ["nas_music"])
            fleet_sync_info = broadcast_fleet_config_to_peers(conn, p_sync)
    log_audit_event(
        "nas_music_updated",
        _client_ip(),
        {
            "enabled": new_cfg.get("enabled"),
            "servers_count": len(new_cfg.get("servers") or []),
            "active_server_id": new_cfg.get("active_server_id"),
        },
    )
    return jsonify({"ok": True, "nas_music": public_nas_config_view(new_cfg), "message": test_msg, "fleet_sync": fleet_sync_info})


@admin_api_bp.get("/music-smb")
@admin_required
def admin_get_music_smb():
    with get_db_conn() as conn:
        cfg = load_music_smb_config(conn)
    m_resp = hostd_rpc({"cmd": "music_smb_status"}, timeout=5.0)
    m_obj = m_resp.get("smb_mount", {}) if m_resp.get("ok") else {"mounted": False}
    return jsonify({
        "ok": True,
        "smb": public_music_smb_view(cfg, mount_status=m_obj),
        "mount": m_obj,
    })


@admin_api_bp.post("/music-smb")
@admin_required
def admin_save_music_smb():
    body = request.get_json(silent=True) or {}
    cfg_in = dict(body.get("config") if isinstance(body.get("config"), dict) else body)
    if "action" in body and "action" not in cfg_in:
        cfg_in["action"] = body["action"]
    if "id" in body and "id" not in cfg_in:
        cfg_in["id"] = body["id"]
    try:
        with get_db_conn() as conn:
            stored, mount_payload = validate_and_save_music_smb_config(conn, cfg_in)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    ok_m, m_resp, st_obj = _execute_smb_mount_operation(
        mount_cmd="music_smb_mount",
        unmount_cmd="music_smb_unmount",
        status_cmd="music_smb_status",
        status_field="smb_mount",
        mount_payload=mount_payload,
        timeout_sec=24.0,
    )
    if not ok_m:
        return jsonify({
            "ok": False,
            "error": m_resp.get("error", "Kunne ikke koble til SMB-musikkmappen."),
            "smb": public_music_smb_view(stored, mount_status=st_obj),
            "mount": st_obj,
        }), 400

    fleet_sync_info: dict[str, Any] | None = None
    with get_db_conn() as conn:
        from app.services.fleet_config_sync import (
            broadcast_fleet_config_to_peers,
            build_local_fleet_sync_payload,
            load_fleet_share_prefs,
            save_fleet_share_prefs,
        )

        prefs = load_fleet_share_prefs(conn)
        if "share_in_fleet" in body or "share_in_fleet" in cfg_in:
            want_share = bool(body.get("share_in_fleet", cfg_in.get("share_in_fleet", False)))
            prefs = save_fleet_share_prefs(conn, {"music_smb": want_share})
        if prefs.get("music_smb"):
            fleet_sync_info = broadcast_fleet_config_to_peers(
                conn,
                build_local_fleet_sync_payload(conn, ["music_smb"]),
            )

    log_audit_event(
        "music_smb_updated",
        _client_ip(),
        {
            "enabled": stored["enabled"],
            "connections_count": len(stored.get("connections") or []),
            "slot_id": mount_payload.get("slot_id", ""),
            "op": mount_payload.get("op", ""),
        },
    )
    return jsonify({
        "ok": True,
        "smb": public_music_smb_view(stored, mount_status=st_obj),
        "mount": m_resp,
        "fleet_sync": fleet_sync_info,
    })


@admin_api_bp.post("/squeezelite")
@admin_required
def admin_save_squeezelite():
    body = request.get_json(silent=True) or {}
    cfg_in = body.get("config") if isinstance(body.get("config"), dict) else body
    resp = hostd_rpc({"cmd": "squeezelite_config", "config": cfg_in}, timeout=8.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke oppdatere Squeezelite.")}), 400
    log_audit_event("squeezelite_updated", _client_ip(), {"enabled": bool(cfg_in.get("enabled"))})
    return jsonify({"ok": True, "squeezelite": resp.get("squeezelite", {})})


@admin_api_bp.post("/cd")
@admin_required
def admin_save_usb_cd():
    body = request.get_json(silent=True) or {}
    cfg_in = body.get("config") if isinstance(body.get("config"), dict) else body
    resp = hostd_rpc({"cmd": "cd_config", "config": cfg_in}, timeout=6.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke lagre CD-innstillinger.")}), 400
    log_audit_event("usb_cd_config_updated", _client_ip(), cfg_in)
    return jsonify({"ok": True, "usb_cd": resp.get("usb_cd", {})})


@admin_api_bp.post("/rtlsdr")
@admin_required
def admin_save_rtlsdr():
    body = request.get_json(silent=True) or {}
    cfg_in = body.get("config") if isinstance(body.get("config"), dict) else body
    resp = hostd_rpc({"cmd": "rtlsdr_config", "config": cfg_in}, timeout=6.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke lagre DAB+/FM-innstillinger.")}), 400
    log_audit_event("rtlsdr_config_updated", _client_ip(), {"auto_fallback": bool(cfg_in.get("auto_fallback_enabled", True))})
    return jsonify({"ok": True, "rtlsdr": resp.get("rtlsdr", {})})


@admin_api_bp.post("/jukebox")
@admin_required
def admin_save_jukebox():
    body = request.get_json(silent=True) or {}
    cfg_in = body.get("config") if isinstance(body.get("config"), dict) else body
    resp = hostd_rpc({"cmd": "jukebox_config", "config": cfg_in}, timeout=6.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke oppdatere Jukebox-innstillinger.")}), 400
    log_audit_event("jukebox_config_updated", _client_ip(), {"enabled": bool(cfg_in.get("enabled"))})
    return jsonify({"ok": True, "jukebox": resp.get("jukebox", {})})


@admin_api_bp.get("/audiobooks/nas")
@admin_required
def admin_get_audiobook_nas():
    from app.services.audiobooks import load_audiobook_nas_config, public_audiobook_nas_view

    with get_db_conn() as conn:
        cfg = load_audiobook_nas_config(conn)
    m_resp = hostd_rpc({"cmd": "audiobook_nas_status"}, timeout=5.0)
    m_obj = m_resp.get("nas_mount", {}) if m_resp.get("ok") else {"mounted": False}
    return jsonify({
        "ok": True,
        "nas": public_audiobook_nas_view(cfg, mount_status=m_obj),
        "mount": m_obj,
    })


@admin_api_bp.post("/audiobooks/nas")
@admin_required
def admin_save_audiobook_nas():
    from app.services.audiobooks import public_audiobook_nas_view, validate_and_save_audiobook_nas_config

    body = request.get_json(silent=True) or {}
    cfg_in = dict(body.get("config") if isinstance(body.get("config"), dict) else body)
    if "action" in body and "action" not in cfg_in:
        cfg_in["action"] = body["action"]
    if "id" in body and "id" not in cfg_in:
        cfg_in["id"] = body["id"]
    try:
        with get_db_conn() as conn:
            stored, mount_payload = validate_and_save_audiobook_nas_config(conn, cfg_in)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    ok_m, m_resp, st_obj = _execute_smb_mount_operation(
        mount_cmd="audiobook_nas_mount",
        unmount_cmd="audiobook_nas_unmount",
        status_cmd="audiobook_nas_status",
        status_field="nas_mount",
        mount_payload=mount_payload,
        timeout_sec=22.0,
    )
    if not ok_m:
        return jsonify({
            "ok": False,
            "error": m_resp.get("error", "Kunne ikke montere delt NAS-mappe."),
            "nas": public_audiobook_nas_view(stored, mount_status=st_obj),
            "mount": st_obj,
        }), 400

    fleet_sync_info: dict[str, Any] | None = None
    with get_db_conn() as conn:
        from app.services.fleet_config_sync import (
            broadcast_fleet_config_to_peers,
            build_local_fleet_sync_payload,
            load_fleet_share_prefs,
            save_fleet_share_prefs,
        )

        prefs = load_fleet_share_prefs(conn)
        if "share_in_fleet" in body or "share_in_fleet" in cfg_in:
            want_share = bool(body.get("share_in_fleet", cfg_in.get("share_in_fleet", False)))
            prefs = save_fleet_share_prefs(conn, {"audiobook_nas": want_share})
        if prefs.get("audiobook_nas"):
            fleet_sync_info = broadcast_fleet_config_to_peers(
                conn,
                build_local_fleet_sync_payload(conn, ["audiobook_nas"]),
            )

    log_audit_event(
        "audiobook_nas_updated",
        _client_ip(),
        {
            "enabled": stored["enabled"],
            "connections_count": len(stored.get("connections") or []),
            "slot_id": mount_payload.get("slot_id", ""),
            "op": mount_payload.get("op", ""),
        },
    )
    return jsonify({
        "ok": True,
        "nas": public_audiobook_nas_view(stored, mount_status=st_obj),
        "mount": m_resp,
        "fleet_sync": fleet_sync_info,
    })


@admin_api_bp.post("/media-scan")
@admin_required
def admin_media_scan_control():
    body = request.get_json(silent=True) or {}
    resp: dict[str, Any] = {}
    if "interval_mode" in body and body["interval_mode"] is not None:
        mode = str(body["interval_mode"]).strip().lower()
        if mode not in {"daily", "6h", "1h", "manual"}:
            return jsonify({"ok": False, "error": "Ugyldig skanneintervall."}), 400
        resp = hostd_rpc({"cmd": "media_scan_config", "interval_mode": mode}, timeout=5.0)
        log_audit_event("media_scan_interval_updated", _client_ip(), {"interval_mode": mode})

    if body.get("run_now"):
        target = str(body.get("target") or "all").strip().lower()
        if target not in {"all", "music", "audiobooks", "movies"}:
            return jsonify({"ok": False, "error": "Ugyldig skannemål."}), 400
        resp = hostd_rpc({"cmd": "media_scan_run", "target": target}, timeout=8.0)
        log_audit_event("media_scan_triggered", _client_ip(), {"target": target})

    if not resp:
        resp = hostd_rpc({"cmd": "media_scan_status"}, timeout=4.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke kommunisere med skannemotoren.")}), 502
    return jsonify({"ok": True, "media_scan": resp})


@admin_api_bp.post("/nas-browse")
@admin_required
def admin_browse_nas_folders():
    """Blar gjennom tilgjengelige SMB-shares / NFS-exports og undermapper på lokalnettet (skrivebeskyttet)."""
    from app.services.audiobooks import load_audiobook_nas_config
    from app.services.movies import load_movie_nas_config
    from app.services.nas_music import decrypt_nas_secret, normalize_smb_connections_store

    body = request.get_json(silent=True) or {}
    cfg_in = dict(body.get("config") if isinstance(body.get("config"), dict) else body)
    target = str(cfg_in.get("target") or "movies").strip().lower()
    if target not in {"music", "audiobooks", "movies"}:
        return jsonify({"ok": False, "error": "Ugyldig mål for mappevelger."}), 400

    raw_host = str(cfg_in.get("host") or "").strip()[:220]
    raw_share = str(cfg_in.get("share") or "").strip()[:220]
    raw_subdir = str(cfg_in.get("subdir") or "").strip()[:220]
    if not raw_host and not raw_share:
        return jsonify({"ok": False, "error": "Skriv inn serveradresse (IP eller vertsnavn, f.eks. 192.168.6.23) først."}), 400

    proto = str(cfg_in.get("protocol") or "smb").strip().lower()
    if proto not in {"smb", "nfs"}:
        return jsonify({"ok": False, "error": "Protokoll må være SMB eller NFS."}), 400

    auth_mode = str(cfg_in.get("auth_mode") or "anonymous").strip().lower()
    username = str(cfg_in.get("username") or "").strip()[:96]
    password = str(cfg_in.get("password") or "")[:256]
    domain = str(cfg_in.get("domain") or "").strip()[:64]
    smb_version = str(cfg_in.get("smb_version") or "auto").strip().lower()
    slot_id = str(cfg_in.get("id") or cfg_in.get("slot_id") or "").strip().lower()

    # Gjenbruk lagret, kryptert passord hvis brukeren redigerer eller legger til ny mappe på en allerede lagret server
    if not password and auth_mode == "credentials":
        with get_db_conn() as conn:
            stores = []
            if target == "movies":
                stores = [load_movie_nas_config(conn), load_audiobook_nas_config(conn), load_music_smb_config(conn)]
            elif target == "audiobooks":
                stores = [load_audiobook_nas_config(conn), load_movie_nas_config(conn), load_music_smb_config(conn)]
            else:
                stores = [load_music_smb_config(conn), load_movie_nas_config(conn), load_audiobook_nas_config(conn)]

        matched_enc = ""
        host_low = raw_host.strip("/\\").split("/")[0].split("\\")[0].lower()
        for raw_st in stores:
            norm_st = normalize_smb_connections_store(raw_st)
            for idx_s, c in enumerate(norm_st.get("connections") or []):
                pw_enc = str(c.get("password_enc") or "")
                if not pw_enc:
                    continue
                if idx_s == 0 and slot_id and c.get("id") == slot_id:
                    matched_enc = pw_enc
                    if not username:
                        username = str(c.get("username") or "")
                    if not domain:
                        domain = str(c.get("domain") or "")
                    break
                c_host = str(c.get("host") or "").lower()
                c_user = str(c.get("username") or "")
                if c_host and c_host == host_low and (not username or c_user.lower() == username.lower()):
                    matched_enc = pw_enc
                    if not username:
                        username = c_user
                    if not domain:
                        domain = str(c.get("domain") or "")
                    break
            if matched_enc:
                break
        if matched_enc:
            password = decrypt_nas_secret(matched_enc)

    resp = hostd_rpc(
        {
            "cmd": "nas_browse",
            "config": {
                "target": target,
                "protocol": proto,
                "list_shares": bool(cfg_in.get("list_shares", False)),
                "auth_mode": auth_mode,
                "host": raw_host,
                "share": raw_share,
                "subdir": raw_subdir,
                "username": username,
                "password": password,
                "domain": domain,
                "smb_version": smb_version,
            },
        },
        timeout=26.0,
    )
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke bla i nettverksmappen.")}), 400
    return jsonify(resp)


@admin_api_bp.get("/movies/nas")
@admin_required
def admin_get_movie_nas():
    from app.services.movies import load_movie_nas_config, public_movie_nas_config

    m_st = hostd_rpc({"cmd": "movie_nas_status"}, timeout=6.0)
    m_obj = m_st.get("nas_mount", {"mounted": False}) if m_st.get("ok") else {"mounted": False}
    with get_db_conn() as conn:
        cfg = public_movie_nas_config(load_movie_nas_config(conn), mount_status=m_obj)
    return jsonify({
        "ok": True,
        "nas": cfg,
        "mount": m_obj,
    })


@admin_api_bp.post("/movies/nas")
@admin_required
def admin_save_and_mount_movie_nas():
    from app.services.movies import public_movie_nas_config, save_movie_nas_config

    body = request.get_json(silent=True) or {}
    cfg_in = dict(body.get("config") if isinstance(body.get("config"), dict) else body)
    if "action" in body and "action" not in cfg_in:
        cfg_in["action"] = body["action"]
    if "id" in body and "id" not in cfg_in:
        cfg_in["id"] = body["id"]
    try:
        with get_db_conn() as conn:
            stored, mount_payload = save_movie_nas_config(conn, cfg_in)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    ok_m, m_resp, st_obj = _execute_smb_mount_operation(
        mount_cmd="movie_nas_mount",
        unmount_cmd="movie_nas_unmount",
        status_cmd="movie_nas_status",
        status_field="nas_mount",
        mount_payload=mount_payload,
        timeout_sec=38.0,
    )
    if not ok_m:
        return jsonify({
            "ok": False,
            "error": m_resp.get("error", "Kunne ikke montere film-NAS."),
            "nas": public_movie_nas_config(stored, mount_status=st_obj),
            "mount": st_obj,
        }), 400

    fleet_sync_info: dict[str, Any] | None = None
    with get_db_conn() as conn:
        from app.services.fleet_config_sync import (
            broadcast_fleet_config_to_peers,
            build_local_fleet_sync_payload,
            load_fleet_share_prefs,
            save_fleet_share_prefs,
        )

        prefs = load_fleet_share_prefs(conn)
        if "share_in_fleet" in body or "share_in_fleet" in cfg_in:
            want_share = bool(body.get("share_in_fleet", cfg_in.get("share_in_fleet", False)))
            prefs = save_fleet_share_prefs(conn, {"movie_nas": want_share})
        if prefs.get("movie_nas"):
            fleet_sync_info = broadcast_fleet_config_to_peers(
                conn,
                build_local_fleet_sync_payload(conn, ["movie_nas"]),
            )

    log_audit_event(
        "movie_nas_mounted",
        _client_ip(),
        {
            "enabled": stored.get("enabled"),
            "connections_count": len(stored.get("connections") or []),
            "slot_id": mount_payload.get("slot_id", ""),
            "op": mount_payload.get("op", ""),
        },
    )
    return jsonify({
        "ok": True,
        "nas": public_movie_nas_config(stored, mount_status=st_obj),
        "mount": m_resp,
        "fleet_sync": fleet_sync_info,
    })


@admin_api_bp.post("/movies/nas/unmount")
@admin_required
def admin_unmount_movie_nas():
    from app.services.fleet_config_sync import (
        broadcast_fleet_config_to_peers,
        build_local_fleet_sync_payload,
        load_fleet_share_prefs,
    )
    from app.services.movies import clear_movie_nas_enabled, load_movie_nas_config, public_movie_nas_config

    body = request.get_json(silent=True) or {}
    slot_id = str(body.get("id") or body.get("slot_id") or "").strip().lower()

    fleet_sync_info: dict[str, Any] | None = None
    with get_db_conn() as conn:
        mount_op = clear_movie_nas_enabled(conn, slot_id=slot_id)
        raw_cfg = load_movie_nas_config(conn)
        if load_fleet_share_prefs(conn).get("movie_nas"):
            fleet_sync_info = broadcast_fleet_config_to_peers(
                conn,
                build_local_fleet_sync_payload(conn, ["movie_nas"]),
            )
    _ok_u, m_resp, st_obj = _execute_smb_mount_operation(
        mount_cmd="movie_nas_mount",
        unmount_cmd="movie_nas_unmount",
        status_cmd="movie_nas_status",
        status_field="nas_mount",
        mount_payload=mount_op,
        timeout_sec=15.0,
    )
    cfg = public_movie_nas_config(raw_cfg, mount_status=st_obj)
    log_audit_event("movie_nas_unmounted", _client_ip(), {"slot_id": slot_id})
    return jsonify({"ok": True, "nas": cfg, "mount": m_resp, "fleet_sync": fleet_sync_info})


@admin_api_bp.get("/ui-layout-default")
@admin_required
def admin_get_ui_layout_default():
    """Returnerer husstandens lagrede standardoppsett for startside og bunnmeny."""
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT value_json FROM app_settings WHERE key = 'ui_layout_default'")
            row = cur.fetchone()
    raw_val = None
    if row:
        raw_val = row["value_json"] if isinstance(row, dict) else row[0]
        if isinstance(raw_val, str):
            try:
                raw_val = json.loads(raw_val)
            except ValueError:
                raw_val = None
    normalized = (
        validate_ui_layout_config(raw_val, strict=False)
        if isinstance(raw_val, dict)
        else get_default_ui_layout()
    )
    return jsonify({"ok": True, "layout": normalized, "has_saved_default": bool(row)})


@admin_api_bp.post("/ui-layout-default")
@admin_required
def admin_save_ui_layout_default():
    """Lagrer husstandens standardoppsett for startside og bunnmeny i PostgreSQL."""
    body = request.get_json(silent=True) or {}
    candidate = body.get("layout") if isinstance(body.get("layout"), dict) else body
    try:
        normalized = validate_ui_layout_config(candidate, strict=True)
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO app_settings (key, value_json, updated_at)
                VALUES ('ui_layout_default', %s::jsonb, NOW())
                ON CONFLICT (key) DO UPDATE SET
                    value_json = EXCLUDED.value_json,
                    updated_at = NOW()
                """,
                (json.dumps(normalized, ensure_ascii=False),),
            )
        conn.commit()

    log_audit_event(
        "ui_layout_default_updated",
        _client_ip(),
        {
            "enabled_modules": [m["id"] for m in normalized["modules"] if m["enabled"]],
            "dock_tabs": normalized["dock_tabs"],
            "auto_hide_disconnected_sources": normalized["auto_hide_disconnected_sources"],
        },
    )
    return jsonify({"ok": True, "layout": normalized})


@admin_api_bp.get("/wireguard")
@admin_required
def admin_get_wireguard():
    """Henter aktiv WireGuard VPN-klient- og LAN-Gateway-status (aldri private nøkler)."""
    refresh = request.args.get("refresh", "1") != "0"
    resp = hostd_rpc({"cmd": "wireguard_status", "refresh": refresh}, timeout=7.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke hente WireGuard-status.")}), 502
    return jsonify({"ok": True, "wireguard": resp.get("wireguard", {})})


@admin_api_bp.post("/wireguard/config")
@admin_required
def admin_save_wireguard_config():
    """Laster opp / limer inn WireGuard .conf-fil og/eller lagrer LAN-Gateway- og rutingsinnstillinger."""
    conf_text = ""
    profile_name = ""
    connect_now = True
    opts: dict[str, Any] = {}

    if request.files and "file" in request.files:
        f = request.files["file"]
        raw_bytes = f.read(64 * 1024 + 1)
        if len(raw_bytes) > 64 * 1024:
            return jsonify({"ok": False, "error": "Konfigurasjonsfilen er for stor (maks 64 KB)."}), 400
        try:
            conf_text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            return jsonify({"ok": False, "error": "Konfigurasjonsfilen må være en gyldig UTF-8 tekstfil (.conf)."}), 400
        profile_name = str(request.form.get("profile_name") or f.filename or "").strip()[:64]
        if "connect_now" in request.form:
            connect_now = str(request.form.get("connect_now") or "1").strip().lower() not in {"0", "false", "no"}
        for b_key in ("gateway_enabled", "kill_switch", "auto_connect", "allow_vpn_inbound"):
            if b_key in request.form:
                opts[b_key] = str(request.form.get(b_key) or "").strip().lower() in {"1", "true", "yes", "on"}
        if "routing_mode" in request.form:
            opts["routing_mode"] = str(request.form.get("routing_mode") or "all").strip().lower()
    else:
        body = request.get_json(silent=True) or {}
        conf_text = str(body.get("conf_text") or "").strip()
        profile_name = str(body.get("profile_name") or "").strip()[:64]
        if "connect_now" in body and body["connect_now"] is not None:
            connect_now = bool(body["connect_now"])
        for b_key in ("enabled", "gateway_enabled", "kill_switch", "auto_connect", "allow_vpn_inbound"):
            if b_key in body and body[b_key] is not None:
                opts[b_key] = bool(body[b_key])
        if "routing_mode" in body and body["routing_mode"] is not None:
            opts["routing_mode"] = str(body["routing_mode"]).strip().lower()

    if conf_text:
        rpc_req: dict[str, Any] = {
            "cmd": "wireguard_upload",
            "conf_text": conf_text,
            "profile_name": profile_name,
            "connect_now": connect_now,
            **opts,
        }
        resp = hostd_rpc(rpc_req, timeout=32.0)
        if not resp.get("ok"):
            return jsonify({
                "ok": False,
                "error": resp.get("error", "Kunne ikke aktivere WireGuard-konfigurasjon."),
                "wireguard": resp.get("wireguard", {}),
            }), 400
        wg_out = resp.get("wireguard", {})
        log_audit_event(
            "wireguard_profile_uploaded",
            _client_ip(),
            {
                "profile_name": wg_out.get("profile_name"),
                "endpoint": wg_out.get("primary_endpoint"),
                "gateway_enabled": wg_out.get("gateway_enabled"),
                "routing_mode": wg_out.get("routing_mode"),
                "connect_now": connect_now,
            },
        )
        return jsonify({"ok": True, "wireguard": wg_out})

    if profile_name:
        opts["profile_name"] = profile_name
    resp = hostd_rpc({"cmd": "wireguard_config", "config": opts}, timeout=32.0)
    if not resp.get("ok"):
        return jsonify({
            "ok": False,
            "error": resp.get("error", "Kunne ikke oppdatere WireGuard-innstillinger."),
            "wireguard": resp.get("wireguard", {}),
        }), 400
    wg_out = resp.get("wireguard", {})
    log_audit_event(
        "wireguard_options_updated",
        _client_ip(),
        {
            "gateway_enabled": wg_out.get("gateway_enabled"),
            "routing_mode": wg_out.get("routing_mode"),
            "kill_switch": wg_out.get("kill_switch"),
            "auto_connect": wg_out.get("auto_connect"),
            "allow_vpn_inbound": wg_out.get("allow_vpn_inbound"),
        },
    )
    return jsonify({"ok": True, "wireguard": wg_out})


@admin_api_bp.post("/wireguard/action")
@admin_required
def admin_wireguard_action():
    """Starter, stopper eller sletter lagret WireGuard-profil."""
    body = request.get_json(silent=True) or {}
    action = str(body.get("action") or "").strip().lower()
    cmd_map = {
        "connect": "wireguard_connect",
        "disconnect": "wireguard_disconnect",
        "delete": "wireguard_delete",
    }
    if action not in cmd_map:
        return jsonify({"ok": False, "error": "Ugyldig WireGuard-handling."}), 400

    resp = hostd_rpc({"cmd": cmd_map[action]}, timeout=32.0)
    if not resp.get("ok"):
        return jsonify({
            "ok": False,
            "error": resp.get("error", f"WireGuard-handling ({action}) feilet."),
            "wireguard": resp.get("wireguard", {}),
        }), 400
    log_audit_event(f"wireguard_{action}", _client_ip(), {})
    return jsonify({"ok": True, "wireguard": resp.get("wireguard", {})})


# ==============================================================================
# USB over Ethernet (USB/IP – Klient & Tjener med Zero Trust brannmur og auto-attach)
# ==============================================================================


@admin_api_bp.get("/usbip")
@admin_required
def admin_get_usbip():
    """Henter lokal og fjerntilkoblet USB/IP-status samt evt. delte USB-enheter fra flåten."""
    refresh = request.args.get("refresh", "1") != "0"
    discover_fleet = request.args.get("discover_fleet", "0") == "1"
    resp = hostd_rpc({"cmd": "usbip_status", "refresh": refresh, "discover_fleet": discover_fleet}, timeout=10.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke hente USB/IP-status.")}), 502
    return jsonify({
        "ok": True,
        "usbip": resp.get("usbip", {}),
        "fleet_exports": resp.get("fleet_exports", []),
    })


@admin_api_bp.post("/usbip/server")
@admin_required
def admin_save_usbip_server():
    """Konfigurerer USB/IP-tjener (på/av, TCP-port og Zero Trust IP-tilgangskontroll)."""
    body = request.get_json(silent=True) or {}
    rpc_req: dict[str, Any] = {"cmd": "usbip_server_config"}
    if "server_enabled" in body and body["server_enabled"] is not None:
        rpc_req["server_enabled"] = bool(body["server_enabled"])
    if "tcp_port" in body and body["tcp_port"] not in (None, ""):
        try:
            rpc_req["tcp_port"] = int(body["tcp_port"])
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "TCP-port må være et gyldig tall (1024–65535)."}), 400
    if "access_mode" in body and body["access_mode"] is not None:
        rpc_req["access_mode"] = str(body["access_mode"]).strip().lower()
    if "allowed_cidrs" in body and body["allowed_cidrs"] is not None:
        rpc_req["allowed_cidrs"] = body["allowed_cidrs"]

    resp = hostd_rpc(rpc_req, timeout=20.0)
    if not resp.get("ok"):
        return jsonify({
            "ok": False,
            "error": resp.get("error", "Kunne ikke lagre USB/IP-tjenerinnstillinger."),
            "usbip": resp.get("usbip", {}),
        }), 400

    usbip_out = resp.get("usbip", {})
    log_audit_event(
        "usbip_server_configured",
        _client_ip(),
        {
            "server_enabled": usbip_out.get("server_enabled"),
            "tcp_port": usbip_out.get("tcp_port"),
            "access_mode": usbip_out.get("access_mode"),
            "allowed_cidrs": usbip_out.get("allowed_cidrs"),
        },
    )
    return jsonify({"ok": True, "usbip": usbip_out})


@admin_api_bp.post("/usbip/export")
@admin_required
def admin_toggle_usbip_export():
    """Deler eller slutter å dele en fysisk USB-enhet på denne Midio-boksen."""
    body = request.get_json(silent=True) or {}
    busid = str(body.get("busid") or "").strip()[:32]
    export = bool(body.get("export", True))
    if not busid:
        return jsonify({"ok": False, "error": "Mangler USB busid."}), 400

    resp = hostd_rpc({"cmd": "usbip_export_device", "busid": busid, "export": export}, timeout=20.0)
    if not resp.get("ok"):
        return jsonify({
            "ok": False,
            "error": resp.get("error", "Kunne ikke endre USB-deling."),
            "usbip": resp.get("usbip", {}),
        }), 400

    fleet_sync_info: dict[str, Any] | None = None
    with get_db_conn() as conn:
        from app.services.fleet_config_sync import (
            _detect_own_lan_host_and_name,
            broadcast_fleet_config_to_peers,
            build_local_fleet_sync_payload,
            load_fleet_share_prefs,
        )

        want_fleet = bool(body.get("share_in_fleet")) or bool(load_fleet_share_prefs(conn).get("usbip"))
        if want_fleet:
            own_host, own_name = _detect_own_lan_host_and_name()
            usbip_st = resp.get("usbip") or {}
            tcp_p = int(usbip_st.get("tcp_port") or 3240)
            dev_info = next((d for d in (usbip_st.get("local_devices") or []) if d.get("busid") == busid), {})
            item_sync = {
                "host": own_host,
                "port": tcp_p,
                "busid": busid,
                "vid_pid": str(dev_info.get("vid_pid") or ""),
                "label": str(dev_info.get("label") or busid),
                "category": str(dev_info.get("category") or "other"),
                "peer_name": own_name,
                "source_is_server": True,
                "attach_on_peer": bool(body.get("attach_on_peer", True)),
                "remove": not export,
            }
            p_sync = build_local_fleet_sync_payload(conn, ["usbip"], usbip_override=[item_sync])
            fleet_sync_info = broadcast_fleet_config_to_peers(
                conn,
                p_sync,
                attach_server_usbip_on_first_peer=bool(body.get("attach_on_peer", True)),
            )

    log_audit_event("usbip_device_export_toggled", _client_ip(), {"busid": busid, "export": export})
    return jsonify({"ok": True, "usbip": resp.get("usbip", {}), "fleet_sync": fleet_sync_info})


@admin_api_bp.post("/usbip/scan")
@admin_required
def admin_scan_usbip_remote():
    """Søker etter delte USB-enheter på andre Midio-bokser i flåten eller på en oppgitt IP/vert:port."""
    body = request.get_json(silent=True) or {}
    if bool(body.get("fleet", False)):
        resp = hostd_rpc({"cmd": "usbip_scan_remote", "fleet": True}, timeout=14.0)
        if not resp.get("ok"):
            return jsonify({"ok": False, "error": resp.get("error", "Flåtesøk etter USB-enheter feilet.")}), 400
        return jsonify({"ok": True, "fleet_exports": resp.get("fleet_exports", [])})

    host = str(body.get("host") or "").strip()[:255]
    if not host:
        return jsonify({"ok": False, "error": "Oppgi IP-adresse eller vertsnavn."}), 400
    port_raw = body.get("port")
    port_val: int | None = None
    if port_raw not in (None, "", 0):
        try:
            port_val = int(port_raw)
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "Ugyldig TCP-port."}), 400

    resp = hostd_rpc({"cmd": "usbip_scan_remote", "host": host, "port": port_val}, timeout=14.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Fikk ikke kontakt med USB/IP-tjener.")}), 400
    return jsonify({
        "ok": True,
        "host": resp.get("host", host),
        "port": resp.get("port", port_val or 3240),
        "exports": resp.get("exports", []),
    })


@admin_api_bp.post("/usbip/attach")
@admin_required
def admin_attach_usbip_device():
    """Kobler til en ekstern USB-enhet over nettverket (med valgfri automatisk gjenoppkobling)."""
    body = request.get_json(silent=True) or {}
    host = str(body.get("host") or "").strip()[:255]
    busid = str(body.get("busid") or "").strip()[:32]
    if not host or not busid:
        return jsonify({"ok": False, "error": "Mangler vert eller USB busid."}), 400

    port_val: int | None = None
    if body.get("port") not in (None, "", 0):
        try:
            port_val = int(body["port"])
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "Ugyldig TCP-port."}), 400

    # Dersom en annen sammenkoblet Midio-boks i flåten holder den eksklusive USB/IP-enheten nå, frigjør den først for sømløs 1-klikks overtakelse
    eff_port = port_val or 3240
    if bool(body.get("release_from_fleet", True)):
        try:
            from app.services.fleet_config_sync import release_usbip_on_fleet_peers

            with get_db_conn() as conn:
                release_usbip_on_fleet_peers(conn, host=host, port=eff_port, busid=busid)
        except Exception:
            pass

    resp = hostd_rpc(
        {
            "cmd": "usbip_attach",
            "host": host,
            "port": port_val,
            "busid": busid,
            "label": str(body.get("label") or "")[:110],
            "vid_pid": str(body.get("vid_pid") or "")[:12],
            "category": str(body.get("category") or "other")[:24],
            "peer_name": str(body.get("peer_name") or "")[:64],
            "auto_reconnect": bool(body.get("auto_reconnect", True)),
        },
        timeout=18.0,
    )
    if not resp.get("ok"):
        return jsonify({
            "ok": False,
            "error": resp.get("error", "Kunne ikke koble til ekstern USB-enhet."),
            "usbip": resp.get("usbip", {}),
        }), 400

    fleet_sync_info: dict[str, Any] | None = None
    with get_db_conn() as conn:
        from app.services.fleet_config_sync import (
            broadcast_fleet_config_to_peers,
            build_local_fleet_sync_payload,
            load_fleet_share_prefs,
            save_fleet_share_prefs,
        )

        prefs = load_fleet_share_prefs(conn)
        if "share_in_fleet" in body:
            prefs = save_fleet_share_prefs(conn, {"usbip": bool(body.get("share_in_fleet"))})
        if prefs.get("usbip"):
            fleet_sync_info = broadcast_fleet_config_to_peers(
                conn,
                build_local_fleet_sync_payload(conn, ["usbip"]),
                attach_server_usbip_on_first_peer=False,
            )

    log_audit_event("usbip_device_attached", _client_ip(), {"host": host, "port": port_val or 3240, "busid": busid})
    return jsonify({"ok": True, "usbip": resp.get("usbip", {}), "fleet_sync": fleet_sync_info})


@admin_api_bp.post("/usbip/detach")
@admin_required
def admin_detach_usbip_device():
    """Kobler fra en fjerntilkoblet USB-enhet (og fjerner eventuelt auto-gjenoppkobling)."""
    body = request.get_json(silent=True) or {}
    port_val: int | None = None
    if body.get("port") not in (None, ""):
        try:
            port_val = int(body["port"])
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "Ugyldig vhci-port."}), 400
    import_id = str(body.get("import_id") or "").strip()[:120]
    forget_auto = bool(body.get("forget_auto_reconnect", True))

    resp = hostd_rpc(
        {
            "cmd": "usbip_detach",
            "port": port_val,
            "import_id": import_id,
            "forget_auto_reconnect": forget_auto,
        },
        timeout=14.0,
    )
    if not resp.get("ok"):
        return jsonify({
            "ok": False,
            "error": resp.get("error", "Kunne ikke koble fra USB-enhet."),
            "usbip": resp.get("usbip", {}),
        }), 400

    log_audit_event("usbip_device_detached", _client_ip(), {"port": port_val, "import_id": import_id})
    return jsonify({"ok": True, "usbip": resp.get("usbip", {})})


@admin_api_bp.post("/usbip/autoconnect")
@admin_required
def admin_set_usbip_autoconnect():
    """Slår automatisk gjenoppkobling av/på for en lagret USB/IP-import."""
    body = request.get_json(silent=True) or {}
    import_id = str(body.get("import_id") or "").strip()[:120]
    if not import_id:
        return jsonify({"ok": False, "error": "Mangler tilkoblings-ID."}), 400
    auto_rec = bool(body.get("auto_reconnect", True))

    resp = hostd_rpc(
        {"cmd": "usbip_import_autoconnect", "import_id": import_id, "auto_reconnect": auto_rec},
        timeout=8.0,
    )
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke oppdatere auto-gjenoppkobling.")}), 400
    return jsonify({"ok": True, "usbip": resp.get("usbip", {})})


# ---------------------------------------------------------------------------
# Innebygd NFS NAS-tjener (del lokal lagring og tilkoblet USB-lagring over NFS)
# ---------------------------------------------------------------------------
@admin_api_bp.get("/nfs-server")
@admin_required
def admin_get_nfs_server_status():
    """Returnerer status for NFS NAS-tjener, lokale mapper og tilkoblede USB-lagringsvolumer."""
    refresh = str(request.args.get("refresh", "1")).strip().lower() not in {"0", "false", "no"}
    discover_fleet = str(request.args.get("fleet", "0")).strip().lower() in {"1", "true", "yes"}
    resp = hostd_rpc(
        {"cmd": "nfs_server_status", "refresh": refresh, "discover_fleet": discover_fleet},
        timeout=12.0,
    )
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Kunne ikke hente NFS-tjenerstatus.")}), 400
    return jsonify({
        "ok": True,
        "nfs_server": resp.get("nfs_server", {}),
        "fleet_shares": resp.get("fleet_shares", []),
    })


@admin_api_bp.post("/nfs-server/config")
@admin_required
def admin_configure_nfs_server():
    """Aktiverer/deaktiverer NFS NAS-tjener, auto-deling av USB-disker og Zero Trust-tilgangskontroll."""
    body = request.get_json(silent=True) or {}
    access_mode = str(body.get("access_mode") or "lan_wg").strip().lower()
    if access_mode not in {"lan_wg", "allowlist"}:
        return jsonify({"ok": False, "error": "Ugyldig tilgangsmodus for NFS."}), 400
    auto_usb_mode = "ro" if str(body.get("auto_usb_mode") or "rw").strip().lower() == "ro" else "rw"

    resp = hostd_rpc(
        {
            "cmd": "nfs_server_config",
            "server_enabled": bool(body.get("server_enabled", False)),
            "access_mode": access_mode,
            "allowed_cidrs": body.get("allowed_cidrs") or [],
            "auto_share_usb": bool(body.get("auto_share_usb", True)),
            "auto_usb_mode": auto_usb_mode,
        },
        timeout=25.0,
    )
    if not resp.get("ok"):
        return jsonify({
            "ok": False,
            "error": resp.get("error", "Kunne ikke oppdatere NFS NAS-tjener."),
            "nfs_server": resp.get("nfs_server", {}),
        }), 400

    log_audit_event(
        "nfs_server_configured",
        _client_ip(),
        {"enabled": bool(body.get("server_enabled", False)), "access_mode": access_mode},
    )
    return jsonify({"ok": True, "nfs_server": resp.get("nfs_server", {})})


@admin_api_bp.post("/nfs-server/share")
@admin_required
def admin_toggle_nfs_share():
    """Slår NFS-deling av/på eller bytter ro/rw-modus for en lokal mappe eller tilkoblet USB-disk."""
    body = request.get_json(silent=True) or {}
    kind = str(body.get("kind") or "").strip().lower()
    share_id = str(body.get("id") or "").strip()[:96]
    if kind not in {"local", "usb"} or not share_id:
        return jsonify({"ok": False, "error": "Ugyldig delingstype eller ID."}), 400

    enabled_raw = body.get("enabled")
    enabled_val = None if enabled_raw is None else bool(enabled_raw)
    mode_raw = body.get("mode")
    mode_val = None
    if mode_raw is not None:
        mode_val = "rw" if str(mode_raw).strip().lower() == "rw" else "ro"

    resp = hostd_rpc(
        {
            "cmd": "nfs_share_toggle",
            "kind": kind,
            "id": share_id,
            "enabled": enabled_val,
            "mode": mode_val,
        },
        timeout=25.0,
    )
    if not resp.get("ok"):
        return jsonify({
            "ok": False,
            "error": resp.get("error", "Kunne ikke oppdatere NFS-deling."),
            "nfs_server": resp.get("nfs_server", {}),
        }), 400

    fleet_sync_info: dict[str, Any] | None = None
    if bool(body.get("share_in_fleet", False)):
        from app.services.fleet_config_sync import (
            _detect_own_lan_host_and_name,
            broadcast_fleet_config_to_peers,
            build_local_fleet_sync_payload,
        )

        nfs_st = resp.get("nfs_server") or {}
        own_host, _ = _detect_own_lan_host_and_name()
        exp_path = ""
        target_mount = str(body.get("fleet_target") or "").strip().lower()
        if kind == "local":
            sh_match = next((s for s in (nfs_st.get("local_shares") or []) if s.get("id") == share_id), None)
            if sh_match:
                exp_path = str(sh_match.get("export_path") or "")
                if not target_mount and share_id in {"music", "audiobooks", "movies"}:
                    target_mount = share_id
        else:
            u_match = next((u for u in (nfs_st.get("usb_devices") or []) if u.get("id") == share_id), None)
            if u_match:
                exp_path = str(u_match.get("export_path") or "")
        if exp_path and target_mount in {"music", "audiobooks", "movies"}:
            with get_db_conn() as conn:
                p_sync = build_local_fleet_sync_payload(
                    conn,
                    ["nfs_peer_share"],
                    nfs_peer_share={
                        "target": target_mount,
                        "host": own_host,
                        "export_path": exp_path,
                        "enabled": True if enabled_val is None else bool(enabled_val),
                    },
                )
                fleet_sync_info = broadcast_fleet_config_to_peers(conn, p_sync)

    log_audit_event(
        "nfs_share_toggled",
        _client_ip(),
        {"kind": kind, "id": share_id, "enabled": enabled_val, "mode": mode_val},
    )
    return jsonify({"ok": True, "nfs_server": resp.get("nfs_server", {}), "fleet_sync": fleet_sync_info})


@admin_api_bp.post("/nfs-server/usb-mount")
@admin_required
def admin_mount_nfs_usb_volume():
    """Monterer en tilkoblet USB-lagringsenhet under /media/midio/<navn>."""
    body = request.get_json(silent=True) or {}
    vol_id = str(body.get("id") or "").strip()[:96]
    if not vol_id:
        return jsonify({"ok": False, "error": "Mangler USB-volum-ID."}), 400

    resp = hostd_rpc({"cmd": "nfs_usb_mount", "id": vol_id}, timeout=20.0)
    if not resp.get("ok"):
        return jsonify({
            "ok": False,
            "error": resp.get("error", "Kunne ikke montere USB-disk."),
            "nfs_server": resp.get("nfs_server", {}),
        }), 400

    log_audit_event("nfs_usb_mounted", _client_ip(), {"id": vol_id})
    return jsonify({"ok": True, "nfs_server": resp.get("nfs_server", {})})


@admin_api_bp.post("/nfs-server/usb-unmount")
@admin_required
def admin_unmount_nfs_usb_volume():
    """Stopper eventuell NFS-eksport og løser ut USB-lagringsenheten trygt."""
    body = request.get_json(silent=True) or {}
    vol_id = str(body.get("id") or "").strip()[:96]
    if not vol_id:
        return jsonify({"ok": False, "error": "Mangler USB-volum-ID."}), 400

    resp = hostd_rpc({"cmd": "nfs_usb_unmount", "id": vol_id}, timeout=20.0)
    if not resp.get("ok"):
        return jsonify({
            "ok": False,
            "error": resp.get("error", "Kunne ikke løse ut USB-disk."),
            "nfs_server": resp.get("nfs_server", {}),
        }), 400

    log_audit_event("nfs_usb_unmounted", _client_ip(), {"id": vol_id})
    return jsonify({"ok": True, "nfs_server": resp.get("nfs_server", {})})


@admin_api_bp.post("/nfs-server/discover-fleet")
@admin_required
def admin_discover_fleet_nfs_shares():
    """Søker etter delte NFS-mapper fra andre Midio-enheter på lokalnettet eller WireGuard."""
    resp = hostd_rpc({"cmd": "nfs_discover_fleet"}, timeout=14.0)
    if not resp.get("ok"):
        return jsonify({"ok": False, "error": resp.get("error", "Flåtesøk etter NFS-delinger feilet.")}), 400
    return jsonify({"ok": True, "fleet_shares": resp.get("fleet_shares", [])})





