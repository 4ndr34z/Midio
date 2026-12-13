"""CSRF-beskyttelse, Admin PIN-autentisering, Nettverkslås (Tilgangs-PIN) og database-støttet rate-limiting."""

from __future__ import annotations

import functools
import ipaddress
import json
import secrets
import threading
import time
from collections.abc import Callable
from typing import Any

from flask import abort, jsonify, request, session
from werkzeug.security import check_password_hash, generate_password_hash

from app.db import get_db_conn
from app.hostd_client import hostd_rpc

MAX_FAILED_ATTEMPTS = 5
LOCKOUT_WINDOW_MINUTES = 10

VALID_ACCESS_LOCK_MODES = ("off", "wlan0", "corp", "all")

_CACHE_LOCK = threading.Lock()
_LOCK_CFG_CACHE: dict[str, Any] | None = None
_LOCK_CFG_TS = 0.0
_TOPO_CACHE: dict[str, Any] | None = None
_TOPO_TS = 0.0

_LOCK_CFG_TTL_SEC = 3.0
_TOPO_TTL_SEC = 15.0


def get_csrf_token() -> str:
    token = session.get("csrf_token")
    if not token or not isinstance(token, str):
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def verify_csrf_request() -> None:
    """Håndhever gyldig CSRF-token på alle tilstandsendrende HTTP-kall."""
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return
    expected = session.get("csrf_token")
    provided = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token") or ""
    if not expected or not provided or not secrets.compare_digest(str(expected), str(provided)):
        abort(403, description="Ugyldig eller manglende CSRF-token.")


def is_admin_authenticated() -> bool:
    return bool(session.get("is_admin") is True)


def admin_required(view_func: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(view_func)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        if not is_admin_authenticated():
            return jsonify({"ok": False, "error": "Krever Admin-innlogging."}), 401
        return view_func(*args, **kwargs)

    return wrapped


def lan_session_required(view_func: Callable[..., Any]) -> Callable[..., Any]:
    """Eksplisitt tilgangskontroll for åpen LAN-avspilling: krever aktiv sesjon og privat LAN/loopback-IP."""

    @functools.wraps(view_func)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        if not session.get("csrf_token") and not is_admin_authenticated():
            return jsonify({"ok": False, "error": "Krever gyldig nettlesersesjon."}), 401
        raw_ip = (request.remote_addr or "").strip()
        try:
            ip_obj = ipaddress.ip_address(raw_ip)
            is_lan = ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local
        except ValueError:
            is_lan = False
        if not is_lan and not is_admin_authenticated():
            return jsonify({"ok": False, "error": "Avspillingskontroll uten innlogging er kun tillatt på lokalnettet."}), 403
        return view_func(*args, **kwargs)

    return wrapped


def log_audit_event(event_type: str, actor_ip: str, details: dict[str, Any] | None = None) -> None:
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO audit_events (event_type, actor_ip, details_json)
                VALUES (%s, %s, %s::jsonb)
                """,
                (event_type, actor_ip[:64], json.dumps(details or {})),
            )
        conn.commit()


def is_ip_rate_limited(actor_ip: str) -> bool:
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM audit_events
                WHERE event_type = 'admin_login_failed'
                  AND actor_ip = %s
                  AND created_at >= NOW() - (%s * INTERVAL '1 minute')
                """,
                (actor_ip[:64], LOCKOUT_WINDOW_MINUTES),
            )
            row = cur.fetchone()
            return bool(row and int(row["cnt"]) >= MAX_FAILED_ATTEMPTS)


def is_room_pin_rate_limited(actor_ip: str) -> bool:
    """Beskytter 4-sifret møteroms-PIN mot gjetting over LAN (maks 6 feil på 5 minutter per IP)."""
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM audit_events
                WHERE event_type = 'room_pin_failed'
                  AND actor_ip = %s
                  AND created_at >= NOW() - (5 * INTERVAL '1 minute')
                """,
                (actor_ip[:64],),
            )
            row = cur.fetchone()
            return bool(row and int(row["cnt"]) >= 6)


def verify_admin_pin(pin_input: str, actor_ip: str) -> tuple[bool, str]:
    if is_ip_rate_limited(actor_ip):
        return False, "For mange mislykkede forsøk. Vent 10 minutter før du prøver igjen."

    pin = (pin_input or "").strip()
    if not pin or len(pin) > 64:
        return False, "Oppgi gyldig PIN eller passord."

    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT value_json FROM app_settings WHERE key = 'admin_pin_hash'")
            row = cur.fetchone()

    if not row:
        return False, "Admin-autentisering er ikke konfigurert."

    stored_hash = str(row["value_json"].get("hash", ""))
    if stored_hash and check_password_hash(stored_hash, pin):
        # Roter sesjonsdata ved innlogging
        old_csrf = get_csrf_token()
        session.clear()
        session["csrf_token"] = old_csrf
        session["is_admin"] = True
        session.permanent = True
        log_audit_event("admin_login_ok", actor_ip)
        return True, ""

    log_audit_event("admin_login_failed", actor_ip)
    return False, "Feil Admin-PIN eller passord."


def is_default_pin_active() -> bool:
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT value_json FROM app_settings WHERE key = 'admin_pin_hash'")
            row = cur.fetchone()
            if not row:
                return False
            return bool(row["value_json"].get("is_default", False))


def update_admin_pin(new_pin: str, actor_ip: str) -> None:
    cleaned = (new_pin or "").strip()
    if len(cleaned) < 4 or len(cleaned) > 64:
        raise ValueError("Ny PIN/passord må være mellom 4 og 64 tegn.")

    payload = {
        "hash": generate_password_hash(cleaned, method="scrypt"),
        "is_default": False,
    }
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO app_settings (key, value_json, updated_at)
                VALUES ('admin_pin_hash', %s::jsonb, NOW())
                ON CONFLICT (key) DO UPDATE SET
                    value_json = EXCLUDED.value_json,
                    updated_at = NOW()
                """,
                (json.dumps(payload),),
            )
        conn.commit()
    log_audit_event("admin_pin_changed", actor_ip)


def invalidate_network_access_lock_cache() -> None:
    global _LOCK_CFG_CACHE, _LOCK_CFG_TS
    with _CACHE_LOCK:
        _LOCK_CFG_CACHE = None
        _LOCK_CFG_TS = 0.0


def get_network_access_lock_config(force_refresh: bool = False) -> dict[str, Any]:
    """Henter konfigurasjon for nettverkslås (mode, has_access_pin, pin_hash, lock_version)."""
    global _LOCK_CFG_CACHE, _LOCK_CFG_TS
    now = time.monotonic()
    with _CACHE_LOCK:
        if not force_refresh and _LOCK_CFG_CACHE is not None and (now - _LOCK_CFG_TS) < _LOCK_CFG_TTL_SEC:
            return dict(_LOCK_CFG_CACHE)

    raw_cfg: dict[str, Any] = {}
    try:
        with get_db_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT value_json FROM app_settings WHERE key = 'network_access_lock'")
                row = cur.fetchone()
        if row:
            val = row["value_json"] if isinstance(row, dict) else row[0]
            if isinstance(val, str):
                val = json.loads(val)
            if isinstance(val, dict):
                raw_cfg = val
    except Exception:
        pass

    mode = str(raw_cfg.get("mode") or "off").strip().lower()
    if mode not in VALID_ACCESS_LOCK_MODES:
        mode = "off"
    pin_hash = str(raw_cfg.get("pin_hash") or "").strip()
    lock_version = str(raw_cfg.get("lock_version") or "v1").strip() or "v1"

    parsed = {
        "mode": mode,
        "pin_hash": pin_hash,
        "has_access_pin": bool(pin_hash),
        "lock_version": lock_version,
    }
    with _CACHE_LOCK:
        _LOCK_CFG_CACHE = dict(parsed)
        _LOCK_CFG_TS = now
    return parsed


def update_network_access_lock_config(
    mode: str | None,
    access_pin: str | None,
    clear_access_pin: bool,
    actor_ip: str,
) -> dict[str, Any]:
    """Oppdaterer nettverkslås-modus og eventuell separat Tilgangs-PIN (scrypt-hashet)."""
    cur_cfg = get_network_access_lock_config(force_refresh=True)
    new_mode = str(mode if mode is not None else cur_cfg["mode"]).strip().lower()
    if new_mode not in VALID_ACCESS_LOCK_MODES:
        raise ValueError("Ugyldig låsemodus. Velg off, wlan0, corp eller all.")

    pin_hash = cur_cfg["pin_hash"]
    lock_version = cur_cfg["lock_version"]
    rotate_version = False

    if clear_access_pin:
        pin_hash = ""
        rotate_version = True
    elif access_pin is not None and access_pin.strip():
        cleaned = access_pin.strip()
        if len(cleaned) < 4 or len(cleaned) > 64:
            raise ValueError("Tilgangs-PIN må være mellom 4 og 64 tegn.")
        pin_hash = generate_password_hash(cleaned, method="scrypt")
        rotate_version = True

    if new_mode != cur_cfg["mode"] and new_mode != "off":
        rotate_version = True

    if rotate_version:
        lock_version = secrets.token_hex(8)

    record = {
        "mode": new_mode,
        "pin_hash": pin_hash,
        "lock_version": lock_version,
    }
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO app_settings (key, value_json, updated_at)
                VALUES ('network_access_lock', %s::jsonb, NOW())
                ON CONFLICT (key) DO UPDATE SET
                    value_json = EXCLUDED.value_json,
                    updated_at = NOW()
                """,
                (json.dumps(record),),
            )
        conn.commit()

    invalidate_network_access_lock_cache()
    log_audit_event(
        "access_lock_updated",
        actor_ip,
        {"mode": new_mode, "has_access_pin": bool(pin_hash), "rotated": rotate_version},
    )
    return get_network_access_lock_config(force_refresh=True)


def get_host_network_topology(force_refresh: bool = False) -> dict[str, Any]:
    """Henter og cacher vertens nettverksgrensesnitt (wlan0, eth0, USB-hotspot) fra hostd."""
    global _TOPO_CACHE, _TOPO_TS
    now = time.monotonic()
    with _CACHE_LOCK:
        if not force_refresh and _TOPO_CACHE is not None and (now - _TOPO_TS) < _TOPO_TTL_SEC:
            return dict(_TOPO_CACHE)

    resp = hostd_rpc({"cmd": "network_topology"}, timeout=2.5)
    if resp.get("ok"):
        topo = {
            "wlan0_cidrs": list(resp.get("wlan0_cidrs") or []),
            "eth_cidrs": list(resp.get("eth_cidrs") or []),
            "hotspot_cidrs": list(resp.get("hotspot_cidrs") or ["10.42.0.0/24"]),
            "wlan0_ips": list(resp.get("wlan0_ips") or []),
            "eth_ips": list(resp.get("eth_ips") or []),
            "hotspot_ips": list(resp.get("hotspot_ips") or []),
            "hotspot_iface": str(resp.get("hotspot_iface") or ""),
            "hotspot_active": bool(resp.get("hotspot_active", False)),
            "default_iface": str(resp.get("default_iface") or ""),
            "default_kind": str(resp.get("default_kind") or "other"),
            "is_simulator": bool(resp.get("is_simulator", False)),
        }
        with _CACHE_LOCK:
            _TOPO_CACHE = dict(topo)
            _TOPO_TS = now
        return topo

    with _CACHE_LOCK:
        if _TOPO_CACHE is not None:
            return dict(_TOPO_CACHE)
    return {
        "wlan0_cidrs": [],
        "eth_cidrs": [],
        "hotspot_cidrs": ["10.42.0.0/24"],
        "wlan0_ips": [],
        "eth_ips": [],
        "hotspot_ips": [],
        "hotspot_iface": "",
        "hotspot_active": False,
        "default_iface": "",
        "default_kind": "other",
        "is_simulator": False,
    }


def _ip_in_cidrs(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address, cidrs: list[str]) -> bool:
    for raw_c in cidrs:
        try:
            net = ipaddress.ip_network(raw_c, strict=False)
            if ip_obj.version == net.version and ip_obj in net:
                return True
        except ValueError:
            continue
    return False


def classify_client_interface(raw_ip: str | None = None, topo: dict[str, Any] | None = None) -> str:
    """Klassifiserer innkommende klient-IP som 'loopback', 'hotspot', 'eth0', 'wlan0' eller 'other'."""
    addr_str = (raw_ip if raw_ip is not None else (request.remote_addr or "")).strip()
    try:
        ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address = ipaddress.ip_address(addr_str)
        if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
            ip_obj = ip_obj.ipv4_mapped
    except ValueError:
        return "other"

    if ip_obj.is_loopback:
        return "loopback"

    t = topo if topo is not None else get_host_network_topology()
    if _ip_in_cidrs(ip_obj, t.get("hotspot_cidrs") or ["10.42.0.0/24"]):
        return "hotspot"
    if _ip_in_cidrs(ip_obj, t.get("eth_cidrs") or []):
        return "eth0"
    if _ip_in_cidrs(ip_obj, t.get("wlan0_cidrs") or []):
        return "wlan0"

    # Klient på et annet rutet bedrifts-VLAN eller ekstern IP: følg vertens default uplink-grensesnitt
    default_kind = str(t.get("default_kind") or "other")
    if default_kind in {"wlan0", "eth0"}:
        return default_kind
    return "other"


def is_interface_locked_by_mode(client_iface: str, mode: str) -> bool:
    if mode == "off":
        return False
    if client_iface == "loopback":
        return False
    if mode == "wlan0":
        return client_iface == "wlan0"
    if mode == "corp":
        return client_iface != "hotspot"
    if mode == "all":
        return True
    return False


def is_access_session_unlocked(cfg: dict[str, Any] | None = None) -> bool:
    if is_admin_authenticated():
        return True
    c = cfg if cfg is not None else get_network_access_lock_config()
    if session.get("access_unlocked") is not True:
        return False
    return secrets.compare_digest(
        str(session.get("access_lock_ver") or ""),
        str(c.get("lock_version") or ""),
    )


def get_request_lock_state() -> dict[str, Any]:
    """Returnerer full låsestatus for gjeldende HTTP-forespørsel."""
    cfg = get_network_access_lock_config()
    mode = str(cfg.get("mode") or "off")
    client_ip = (request.remote_addr or "").strip()
    client_iface = classify_client_interface(client_ip)
    iface_locked = is_interface_locked_by_mode(client_iface, mode)
    unlocked = is_access_session_unlocked(cfg)
    return {
        "mode": mode,
        "client_ip": client_ip,
        "client_iface": client_iface,
        "iface_locked": iface_locked,
        "unlocked": unlocked,
        "locked": bool(iface_locked and not unlocked),
        "has_access_pin": bool(cfg.get("has_access_pin")),
        "is_admin": is_admin_authenticated(),
    }


def is_access_pin_rate_limited(actor_ip: str) -> bool:
    """Beskytter både Tilgangs-PIN og Admin-PIN mot gjetting (maks 5 feil på 10 minutter per IP)."""
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM audit_events
                WHERE event_type IN ('access_pin_failed', 'admin_login_failed')
                  AND actor_ip = %s
                  AND created_at >= NOW() - (%s * INTERVAL '1 minute')
                """,
                (actor_ip[:64], LOCKOUT_WINDOW_MINUTES),
            )
            row = cur.fetchone()
            return bool(row and int(row["cnt"]) >= MAX_FAILED_ATTEMPTS)


def verify_access_unlock_pin(pin_input: str, actor_ip: str) -> tuple[bool, str, str]:
    """Verifiserer enten separat Tilgangs-PIN (vanlig bruker) eller Admin-PIN (full tilgang).

    Returnerer (ok, feilmelding, role) der role er 'access', 'admin' eller ''.
    """
    if is_access_pin_rate_limited(actor_ip):
        return False, "For mange mislykkede forsøk. Vent 10 minutter før du prøver igjen.", ""

    pin = (pin_input or "").strip()
    if not pin or len(pin) > 64:
        return False, "Oppgi gyldig tilgangs-PIN eller Admin-PIN.", ""

    cfg = get_network_access_lock_config(force_refresh=True)
    access_hash = str(cfg.get("pin_hash") or "")
    lock_ver = str(cfg.get("lock_version") or "v1")

    # 1. Sjekk separat Tilgangs-PIN først (gir kun vanlig sidetilgang, ikke automatisk Admin)
    if access_hash and check_password_hash(access_hash, pin):
        old_csrf = get_csrf_token()
        was_admin = is_admin_authenticated()
        cast_tok = session.get("cast_token")
        session.clear()
        session["csrf_token"] = old_csrf
        session["access_unlocked"] = True
        session["access_lock_ver"] = lock_ver
        if was_admin:
            session["is_admin"] = True
        if cast_tok:
            session["cast_token"] = cast_tok
        session.permanent = True
        log_audit_event("access_pin_ok", actor_ip)
        return True, "", "admin" if was_admin else "access"

    # 2. Admin-PIN fungerer alltid som opplåsing (og gir full Admin-tilgang)
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT value_json FROM app_settings WHERE key = 'admin_pin_hash'")
            row = cur.fetchone()
    stored_admin_hash = str(row["value_json"].get("hash", "")) if row else ""
    if stored_admin_hash and check_password_hash(stored_admin_hash, pin):
        old_csrf = get_csrf_token()
        cast_tok = session.get("cast_token")
        session.clear()
        session["csrf_token"] = old_csrf
        session["is_admin"] = True
        session["access_unlocked"] = True
        session["access_lock_ver"] = lock_ver
        if cast_tok:
            session["cast_token"] = cast_tok
        session.permanent = True
        log_audit_event("admin_login_ok", actor_ip, {"via": "access_lock"})
        return True, "", "admin"

    log_audit_event("access_pin_failed", actor_ip)
    return False, "Feil tilgangs-PIN eller Admin-PIN.", ""


# Eksplisitt allowlist for stier som alltid skal være tilgjengelige selv når nettverkslåsen er aktiv
_LOCK_EXEMPT_EXACT_PATHS = frozenset({
    "/healthz",
    "/cast",
    "/favicon.ico",
    "/apple-touch-icon.png",
    "/apple-touch-icon-precomposed.png",
    "/manifest.webmanifest",
    "/sw.js",
    "/api/access/status",
    "/api/access/unlock",
    "/api/access/lock",
    "/api/admin/login",
    "/api/admin/logout",
    "/api/player/tv/conference",
    "/api/player/tv/webrtc/offer",
    "/api/player/tv/screencast/start",
    "/api/player/tv/screencast/chunk",
    "/api/player/tv/screencast/stop",
})


def enforce_network_access_lock():
    """Global Zero Trust before_request-vakt som håndhever nettverkslåsen på alle ikke-unntatte ruter."""
    path = request.path or "/"
    if path.startswith("/static/") or path in _LOCK_EXEMPT_EXACT_PATHS:
        return None
    # Tillat «Frys bilde på TV» fra /cast kun dersom nettleseren eier en aktiv cast-økt
    if path == "/api/player/tv/control" and session.get("cast_token"):
        return None

    state = get_request_lock_state()
    if not state["locked"]:
        return None

    # Hovedsiden (GET /) rendrer den pene PIN-låseskjermen i web.py
    if path == "/" and request.method in {"GET", "HEAD"}:
        return None

    if path.startswith("/api/"):
        return jsonify({
            "ok": False,
            "locked": True,
            "mode": state["mode"],
            "client_iface": state["client_iface"],
            "error": "Tilgang til hovedsiden er låst på dette nettverket. Oppgi PIN for å låse opp.",
        }), 401

    abort(401)
