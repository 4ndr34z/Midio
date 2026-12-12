"""CSRF-beskyttelse, Admin PIN-autentisering og database-støttet rate-limiting."""

from __future__ import annotations

import functools
import ipaddress
import json
import secrets
from collections.abc import Callable
from typing import Any

from flask import abort, jsonify, request, session
from werkzeug.security import check_password_hash, generate_password_hash

from app.db import get_db_conn

MAX_FAILED_ATTEMPTS = 5
LOCKOUT_WINDOW_MINUTES = 10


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
