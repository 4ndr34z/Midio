"""CSRF-beskyttelse, Admin PIN-autentisering, Nettverkslås (Tilgangs-PIN) og database-støttet rate-limiting."""

from __future__ import annotations

import functools
import hashlib
import hmac
import ipaddress
import json
import math
import secrets
import threading
import time
from collections.abc import Callable
from typing import Any

from flask import abort, current_app, jsonify, request, session
from werkzeug.security import check_password_hash, generate_password_hash

from app.db import get_db_conn
from app.hostd_client import hostd_rpc

# Progressiv brute-force-sperre per IP (etter siste vellykkede PIN-innlogging i glidende vindu):
# 1 feil -> 0 s, 2 feil -> 30 s, 3 feil -> 1 min, 4 feil -> 5 min, 5+ feil -> 10 min
PIN_LOCKOUT_WINDOW_MINUTES = 30
PIN_LOCKOUT_STEPS_SEC: tuple[tuple[int, int], ...] = (
    (5, 600),  # 5+ feil: 10 minutter
    (4, 300),  # 4 feil:  5 minutter
    (3, 60),   # 3 feil:  1 minutt
    (2, 30),   # 2 feil:  30 sekunder
)

_ADMIN_ACCESS_FAIL_EVENTS = ("admin_login_failed", "access_pin_failed")
_ADMIN_ACCESS_OK_EVENTS = ("admin_login_ok", "access_pin_ok")
_ROOM_PIN_FAIL_EVENTS = ("room_pin_failed",)
_ROOM_PIN_OK_EVENTS = ("room_pin_ok",)

VALID_ACCESS_LOCK_MODES = ("off", "wlan0", "corp", "all")

_CACHE_LOCK = threading.Lock()
_LOCK_CFG_CACHE: dict[str, Any] | None = None
_LOCK_CFG_TS = 0.0
_TOPO_CACHE: dict[str, Any] | None = None
_TOPO_TS = 0.0

_LOCK_CFG_TTL_SEC = 3.0
_TOPO_TTL_SEC = 15.0

# 64-stripet IP-lås serialiserer parallelle PIN-forsøk fra samme IP så brute-force-sperren trer i kraft umiddelbart
_PIN_LOCK_STRIPES: tuple[threading.Lock, ...] = tuple(threading.Lock() for _ in range(64))


def get_ip_pin_stripe_lock(actor_ip: str) -> threading.Lock:
    digest = hashlib.sha256((actor_ip or "0.0.0.0").encode("utf-8", errors="replace")).digest()
    return _PIN_LOCK_STRIPES[digest[0] & 63]


def issue_cast_session_token(raw_cast_token: str, ttl_sec: int = 14400) -> str:
    """Utsteder tilstandsløs HMAC-SHA256-signert cast_session_token (4t TTL) for pagehide/keepalive og iOS/Safari."""
    tok = (raw_cast_token or "").strip()
    secret = str(current_app.config.get("SECRET_KEY") or "")
    if not tok or not secret or "|" in tok:
        return ""
    exp_ts = int(time.time()) + max(60, int(ttl_sec))
    msg = f"v1|{exp_ts}|{tok}"
    sig = hmac.new(secret.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{msg}|{sig}"


def verify_cast_session_token(signed_token: str) -> str:
    """Verifiserer HMAC-SHA256 cast_session_token og returnerer underliggende hostd cast_token (eller '')."""
    raw = (signed_token or "").strip()
    secret = str(current_app.config.get("SECRET_KEY") or "")
    if not raw or not secret or len(raw) > 320:
        return ""
    parts = raw.split("|")
    if len(parts) != 4 or parts[0] != "v1" or not parts[1].isdigit() or not parts[2] or not parts[3]:
        return ""
    exp_ts = int(parts[1])
    if exp_ts < int(time.time()):
        return ""
    msg = f"v1|{parts[1]}|{parts[2]}"
    expected_sig = hmac.new(secret.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()
    if not secrets.compare_digest(expected_sig, parts[3]):
        return ""
    return parts[2]


def extract_verified_cast_token() -> str:
    """Henter aktiv hostd cast_token fra sesjons-cookie eller signert X-Cast-Session-Token / JSON-kropp."""
    sess_tok = str(session.get("cast_token") or "").strip()
    if sess_tok:
        return sess_tok
    hdr_tok = (request.headers.get("X-Cast-Session-Token") or "").strip()
    if hdr_tok:
        verified = verify_cast_session_token(hdr_tok)
        if verified:
            return verified
    if request.is_json:
        body = request.get_json(silent=True)
        if isinstance(body, dict) and body.get("cast_session_token"):
            verified = verify_cast_session_token(str(body.get("cast_session_token") or ""))
            if verified:
                return verified
    return ""


_DOCKER_LOCAL_BRIDGE_NET = ipaddress.ip_network("172.16.0.0/12")


def is_local_tv_kiosk_extension_request() -> bool:
    """Verifiserer at kallet kommer fra lokal TV-kiosk Chromium MV3-utvidelse (127.0.0.1 + Sec-Fetch-Site: none)."""
    host_only = (request.host or "").split(":", 1)[0].strip().lower()
    if host_only not in {"127.0.0.1", "localhost"}:
        return False
    sec_fetch_site = (request.headers.get("Sec-Fetch-Site") or "").strip().lower()
    if sec_fetch_site != "none":
        return False
    raw_ip = (request.remote_addr or "").strip()
    try:
        rem_ip = ipaddress.ip_address(raw_ip)
        if isinstance(rem_ip, ipaddress.IPv6Address) and rem_ip.ipv4_mapped is not None:
            rem_ip = rem_ip.ipv4_mapped
        if rem_ip.is_loopback:
            return True
        if isinstance(rem_ip, ipaddress.IPv4Address) and rem_ip in _DOCKER_LOCAL_BRIDGE_NET:
            return True
    except ValueError:
        return False
    return False


def issue_tv_kiosk_token(ttl_sec: int = 14400) -> str:
    """Utsteder tilstandsløs HMAC-SHA256-signert nøkkel (4t TTL) for lokal TV-strømme-HUD (uavhengig av SameSite=Strict-cookies)."""
    secret = str(current_app.config.get("SECRET_KEY") or "")
    if not secret:
        return ""
    exp_ts = int(time.time()) + max(300, int(ttl_sec))
    nonce = secrets.token_urlsafe(12).replace("|", "_")
    msg = f"tvk1|{exp_ts}|{nonce}"
    sig = hmac.new(secret.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{msg}|{sig}"


def verify_tv_kiosk_token(signed_token: str) -> bool:
    """Verifiserer HMAC-SHA256 nøkkel fra lokal TV-strømme-HUD."""
    raw = (signed_token or "").strip()
    secret = str(current_app.config.get("SECRET_KEY") or "")
    if not raw or not secret or len(raw) > 220:
        return False
    parts = raw.split("|")
    if len(parts) != 4 or parts[0] != "tvk1" or not parts[1].isdigit() or not parts[2] or not parts[3]:
        return False
    if int(parts[1]) < int(time.time()):
        return False
    msg = f"tvk1|{parts[1]}|{parts[2]}"
    expected_sig = hmac.new(secret.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()
    return secrets.compare_digest(expected_sig, parts[3])


def has_verified_local_tv_kiosk_token() -> bool:
    """Krever både lokal TV-kiosk MV3-opprinnelse (127.0.0.1 + Sec-Fetch-Site: none) OG gyldig HMAC-signert header."""
    if not is_local_tv_kiosk_extension_request():
        return False
    hdr_tok = (request.headers.get("X-Midio-TV-Kiosk-Token") or "").strip()
    return bool(hdr_tok and verify_tv_kiosk_token(hdr_tok))


def get_csrf_token() -> str:
    token = session.get("csrf_token")
    if not token or not isinstance(token, str):
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def verify_csrf_request() -> None:
    """Håndhever gyldig CSRF-token (og Sec-Fetch-Site) på alle tilstandsendrende HTTP-kall."""
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return
    sec_fetch_site = (request.headers.get("Sec-Fetch-Site") or "").strip().lower()
    if sec_fetch_site and sec_fetch_site not in {"same-origin", "none"}:
        abort(403, description="Kryss-opprinnelse-forespørsel avvist (Sec-Fetch-Site).")

    expected = session.get("csrf_token")
    provided = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token") or ""
    if expected and provided and secrets.compare_digest(str(expected), str(provided)):
        return

    # Tillat lokal TV-kiosk Chromium MV3-utvidelse (127.0.0.1 + Sec-Fetch-Site: none + HMAC-signert X-Midio-TV-Kiosk-Token)
    if request.path == "/api/player/tv/streaming" and has_verified_local_tv_kiosk_token():
        return

    # Tillat pagehide/keepalive stop/freeze på /cast dersom signert HMAC cast_session_token er gyldig og same-origin
    if request.path in {"/api/player/tv/screencast/stop", "/api/player/tv/control"}:
        if (not sec_fetch_site or sec_fetch_site == "same-origin") and extract_verified_cast_token():
            return

    # Tillat boks-til-boks Midio-flåtekall på privat LAN / WireGuard uten nettleser-cookie (sikret med 256-bit HMAC-SHA256 / Admin-PIN, blokkert for cross-origin nettlesere via Sec-Fetch-Site over)
    if not sec_fetch_site and request.path in {
        "/api/player/fleet/pair-accept",
        "/api/player/fleet/remote-exec",
        "/api/player/fleet/clone-receive",
        "/api/player/fleet/sync-meta",
        "/api/player/fleet/audiobook-sync",
        "/api/player/fleet/config-sync",
        "/api/player/fleet/usbip-release",
    }:
        try:
            rem_ip = ipaddress.ip_address((request.remote_addr or "").strip())
            is_cgnat = isinstance(rem_ip, ipaddress.IPv4Address) and rem_ip in ipaddress.ip_network("100.64.0.0/10")
            if rem_ip.is_private or rem_ip.is_loopback or is_cgnat:
                if request.path == "/api/player/fleet/pair-accept" and request.headers.get("X-Midio-Fleet-Pair") == "1":
                    return
                if request.path == "/api/player/fleet/sync-meta" and request.headers.get("X-Midio-Fleet-Sync") == "1":
                    return
                if request.headers.get("X-Midio-Fleet-Sig") and request.headers.get("X-Midio-Fleet-Id"):
                    return
        except ValueError:
            pass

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


def issue_media_stream_token(ttl_sec: int = 21600) -> str:
    """Utsteder tilstandsløs HMAC-SHA256-signert mediestrøm-nøkkel (6t TTL) for iOS AppleCoreMedia / mobil <video>."""
    secret = str(current_app.config.get("SECRET_KEY") or "")
    if not secret:
        return ""
    exp_ts = int(time.time()) + max(300, int(ttl_sec))
    nonce = secrets.token_urlsafe(12).replace("|", "_")
    msg = f"mv1|{exp_ts}|{nonce}"
    sig = hmac.new(secret.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{msg}|{sig}"


def verify_media_stream_token(signed_token: str) -> bool:
    """Verifiserer HMAC-SHA256 mediestrøm-nøkkel for <video> og HLS-segmenter på mobilnettlesere."""
    raw = (signed_token or "").strip()
    secret = str(current_app.config.get("SECRET_KEY") or "")
    if not raw or not secret or len(raw) > 220:
        return False
    parts = raw.split("|")
    if len(parts) != 4 or parts[0] != "mv1" or not parts[1].isdigit() or not parts[2] or not parts[3]:
        return False
    if int(parts[1]) < int(time.time()):
        return False
    msg = f"mv1|{parts[1]}|{parts[2]}"
    expected_sig = hmac.new(secret.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()
    return secrets.compare_digest(expected_sig, parts[3])


def lan_media_stream_required(view_func: Callable[..., Any]) -> Callable[..., Any]:
    """Tilgangskontroll for skrivebeskyttede <video>/HLS/WebVTT-strømmer på LAN (støtter sesjon ELLER signert mt-token for iOS Safari)."""

    @functools.wraps(view_func)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        mt_tok = str(request.args.get("mt") or "").strip()
        has_auth = bool(
            session.get("csrf_token")
            or is_admin_authenticated()
            or extract_verified_cast_token()
            or (mt_tok and verify_media_stream_token(mt_tok))
        )
        if not has_auth:
            return jsonify({"ok": False, "error": "Krever gyldig nettlesersesjon."}), 401
        raw_ip = (request.remote_addr or "").strip()
        try:
            ip_obj = ipaddress.ip_address(raw_ip)
            is_lan = ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local
        except ValueError:
            is_lan = False
        if not is_lan and not is_admin_authenticated():
            return jsonify({"ok": False, "error": "Videostrømming uten Admin-innlogging er kun tillatt på lokalnettet."}), 403
        return view_func(*args, **kwargs)

    return wrapped


def lan_session_required(view_func: Callable[..., Any]) -> Callable[..., Any]:
    """Eksplisitt tilgangskontroll for åpen LAN-avspilling: krever aktiv sesjon og privat LAN/loopback-IP."""

    @functools.wraps(view_func)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        is_tv_ext_ok = (
            (request.path == "/api/player/tv/streaming-state" and request.method == "GET" and is_local_tv_kiosk_extension_request())
            or (request.path == "/api/player/tv/streaming" and has_verified_local_tv_kiosk_token())
        )
        if not is_tv_ext_ok and not session.get("csrf_token") and not is_admin_authenticated() and not extract_verified_cast_token():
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


def compute_lockout_duration_sec(fail_count: int) -> int:
    """Returnerer progressiv sperretid i sekunder basert på antall feil på rad."""
    n = int(fail_count or 0)
    for threshold, sec in PIN_LOCKOUT_STEPS_SEC:
        if n >= threshold:
            return sec
    return 0


def format_wait_duration_nb(seconds: int) -> str:
    """Formaterer gjenstående sperretid på lesbart norsk (f.eks. '30 sekunder', '4 min 15 sek')."""
    s = max(1, int(seconds))
    if s < 60:
        return f"{s} sekund" if s == 1 else f"{s} sekunder"
    mins, rem = divmod(s, 60)
    if rem == 0:
        return f"{mins} minutt" if mins == 1 else f"{mins} minutter"
    return f"{mins} min {rem} sek"


def get_pin_lockout_status(
    actor_ip: str,
    failed_events: tuple[str, ...],
    ok_events: tuple[str, ...],
) -> dict[str, Any]:
    """Beregner progressiv brute-force-sperre fra PostgreSQL audit_events siden siste vellykkede PIN."""
    ip = (actor_ip or "0.0.0.0")[:64]
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                WITH baseline AS (
                    SELECT GREATEST(
                        NOW() - (%s * INTERVAL '1 minute'),
                        COALESCE(
                            (
                                SELECT MAX(created_at)
                                FROM audit_events
                                WHERE actor_ip = %s
                                  AND event_type = ANY(%s)
                                  AND created_at >= NOW() - (%s * INTERVAL '1 minute')
                            ),
                            NOW() - (%s * INTERVAL '1 minute')
                        )
                    ) AS since_ts
                )
                SELECT
                    COUNT(*) AS fail_count,
                    EXTRACT(EPOCH FROM (NOW() - MAX(e.created_at))) AS last_fail_age_sec
                FROM audit_events e, baseline b
                WHERE e.actor_ip = %s
                  AND e.event_type = ANY(%s)
                  AND e.created_at > b.since_ts
                """,
                (
                    PIN_LOCKOUT_WINDOW_MINUTES,
                    ip,
                    list(ok_events),
                    PIN_LOCKOUT_WINDOW_MINUTES,
                    PIN_LOCKOUT_WINDOW_MINUTES,
                    ip,
                    list(failed_events),
                ),
            )
            row = cur.fetchone()

    fail_count = int(row["fail_count"] or 0) if row else 0
    lockout_sec = compute_lockout_duration_sec(fail_count)
    if lockout_sec <= 0 or not row or row["last_fail_age_sec"] is None:
        return {
            "locked": False,
            "retry_after_sec": 0,
            "fail_count": fail_count,
            "lockout_sec": lockout_sec,
        }

    age_sec = max(0.0, float(row["last_fail_age_sec"]))
    remaining = max(0, int(math.ceil(lockout_sec - age_sec)))
    return {
        "locked": remaining > 0,
        "retry_after_sec": remaining,
        "fail_count": fail_count,
        "lockout_sec": lockout_sec,
    }


def get_admin_access_lockout(actor_ip: str) -> dict[str, Any]:
    return get_pin_lockout_status(actor_ip, _ADMIN_ACCESS_FAIL_EVENTS, _ADMIN_ACCESS_OK_EVENTS)


def get_room_pin_lockout(actor_ip: str) -> dict[str, Any]:
    return get_pin_lockout_status(actor_ip, _ROOM_PIN_FAIL_EVENTS, _ROOM_PIN_OK_EVENTS)


def is_ip_rate_limited(actor_ip: str) -> bool:
    return bool(get_admin_access_lockout(actor_ip)["locked"])


def is_room_pin_rate_limited(actor_ip: str) -> bool:
    """Progressiv brute-force-sperre for 4-sifret møteroms-PIN (30s / 1m / 5m / 10m)."""
    return bool(get_room_pin_lockout(actor_ip)["locked"])


def verify_admin_pin(pin_input: str, actor_ip: str) -> tuple[bool, str, int]:
    """Verifiserer Admin-PIN. Returnerer (ok, feilmelding, retry_after_sec)."""
    lock = get_admin_access_lockout(actor_ip)
    if lock["locked"]:
        wait_txt = format_wait_duration_nb(lock["retry_after_sec"])
        return False, f"For mange feil forsøk. Vent {wait_txt} før du prøver igjen.", lock["retry_after_sec"]

    pin = (pin_input or "").strip()
    if not pin or len(pin) > 64:
        return False, "Oppgi gyldig PIN eller passord.", 0

    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT value_json FROM app_settings WHERE key = 'admin_pin_hash'")
            row = cur.fetchone()

    if not row:
        return False, "Admin-autentisering er ikke konfigurert.", 0

    stored_hash = str(row["value_json"].get("hash", ""))
    if stored_hash and check_password_hash(stored_hash, pin):
        # Roter sesjonsdata ved innlogging
        old_csrf = get_csrf_token()
        cast_tok = session.get("cast_token")
        session.clear()
        session["csrf_token"] = old_csrf
        session["is_admin"] = True
        if cast_tok:
            session["cast_token"] = cast_tok
        session.permanent = True
        log_audit_event("admin_login_ok", actor_ip)
        return True, "", 0

    log_audit_event("admin_login_failed", actor_ip)
    after = get_admin_access_lockout(actor_ip)
    if after["locked"]:
        wait_txt = format_wait_duration_nb(after["retry_after_sec"])
        return (
            False,
            f"Feil Admin-PIN ({after['fail_count']} feil på rad). Sperret i {wait_txt}.",
            after["retry_after_sec"],
        )
    return False, "Feil Admin-PIN eller passord.", 0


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
    """Progressiv brute-force-sperre for Tilgangs-PIN og Admin-PIN (30s / 1m / 5m / 10m)."""
    return bool(get_admin_access_lockout(actor_ip)["locked"])


def verify_access_unlock_pin(pin_input: str, actor_ip: str) -> tuple[bool, str, str, int]:
    """Verifiserer enten separat Tilgangs-PIN (vanlig bruker) eller Admin-PIN (full tilgang).

    Returnerer (ok, feilmelding, role, retry_after_sec) der role er 'access', 'admin' eller ''.
    """
    lock = get_admin_access_lockout(actor_ip)
    if lock["locked"]:
        wait_txt = format_wait_duration_nb(lock["retry_after_sec"])
        return False, f"For mange feil forsøk. Vent {wait_txt} før du prøver igjen.", "", lock["retry_after_sec"]

    pin = (pin_input or "").strip()
    if not pin or len(pin) > 64:
        return False, "Oppgi gyldig tilgangs-PIN eller Admin-PIN.", "", 0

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
        return True, "", ("admin" if was_admin else "access"), 0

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
        return True, "", "admin", 0

    log_audit_event("access_pin_failed", actor_ip)
    after = get_admin_access_lockout(actor_ip)
    if after["locked"]:
        wait_txt = format_wait_duration_nb(after["retry_after_sec"])
        return (
            False,
            f"Feil tilgangs-PIN ({after['fail_count']} feil på rad). Sperret i {wait_txt}.",
            "",
            after["retry_after_sec"],
        )
    return False, "Feil tilgangs-PIN eller Admin-PIN.", "", 0


# Eksplisitt allowlist for stier som alltid skal være tilgjengelige selv når nettverkslåsen er aktiv
_LOCK_EXEMPT_EXACT_PATHS = frozenset({
    "/healthz",
    "/api/ui-version",
    "/cast",
    "/jukebox",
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
    "/api/player/tv/remote-events",
    "/api/player/tv/remote-stream",
    "/api/player/tv/webrtc/offer",
    "/api/player/tv/screencast/start",
    "/api/player/tv/screencast/chunk",
    "/api/player/tv/screencast/stop",
    "/api/player/fleet/hello",
    "/api/player/fleet/pair-accept",
    "/api/player/fleet/remote-exec",
    "/api/player/fleet/clone-receive",
    "/api/player/fleet/sync-meta",
    "/api/player/fleet/audiobook-sync",
    "/api/player/fleet/config-sync",
    "/api/player/fleet/usbip-release",
    "/api/player/jukebox/guest-state",
    "/api/player/jukebox/guest-auth",
    "/api/player/jukebox/guest-search",
    "/api/player/jukebox/guest-add",
    "/api/player/jukebox/guest-vote",
})


def enforce_network_access_lock():
    """Global Zero Trust before_request-vakt som håndhever nettverkslåsen på alle ikke-unntatte ruter."""
    path = request.path or "/"
    if path.startswith("/static/") or path in _LOCK_EXEMPT_EXACT_PATHS:
        return None
    # Tillat lesing av albumcover/kanallogoer på /jukebox når gjesten har gyldig Fest-PIN
    if session.get("jukebox_guest_ok") and request.method in {"GET", "HEAD"} and (
        path in {"/artwork/current", "/api/player/podcasts/artwork"}
        or path.startswith(("/artwork/live/", "/logos/", "/api/player/nas/cover/"))
    ):
        return None
    # Tillat «Frys bilde på TV» fra /cast kun dersom nettleseren eier en aktiv cast-økt
    if path == "/api/player/tv/control" and extract_verified_cast_token():
        return None
    # Tillat lokal TV-strømme-HUD (🟡 Gul tast på fysisk TV) selv om nettverkslåsen er påslått på LAN
    if path == "/api/player/tv/streaming-state" and request.method == "GET" and is_local_tv_kiosk_extension_request():
        return None
    if path == "/api/player/tv/streaming" and has_verified_local_tv_kiosk_token():
        return None

    state = get_request_lock_state()
    if not state["locked"]:
        return None

    # Hovedsiden (GET /) og Veggpanelet (GET /panel) rendrer den pene PIN-låseskjermen i web.py
    if path in {"/", "/panel"} and request.method in {"GET", "HEAD"}:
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
