"""Web-ruter, lokale kanallogoer, AirPlay-cover og helsesjekk."""

from __future__ import annotations

import io
import re
from pathlib import Path

from flask import Blueprint, Response, abort, current_app, jsonify, make_response, render_template, request, send_file, session
from werkzeug.utils import secure_filename

from app.auth import (
    get_admin_access_lockout,
    get_csrf_token,
    get_request_lock_state,
    is_admin_authenticated,
    is_default_pin_active,
    verify_access_unlock_pin,
)
from app.db import get_db_conn
from app.hostd_client import hostd_rpc
from app.i18n import UI_STRINGS, detect_language
from app.services.country_packs import (
    SUPPORTED_COUNTRIES,
    get_active_radio_country,
    get_country_display_name,
)
from app.services.live_metadata import LIVE_ART_DIR, detect_image_mime, resolve_live_art_file
from app.validators import ValidationError, resolve_contained_path

_LIVE_ART_ID_RE = re.compile(r"^[a-f0-9]{24}$")
_SAFE_HOST_RE = re.compile(r"^[a-zA-Z0-9.-]{1,120}$")

web_bp = Blueprint("web", __name__)


@web_bp.get("/cast")
def conference_cast_page():
    """Dedikert 1-klikks presentasjonsside for Linux, Windows og Mac (med 4-sifret Rom-PIN i møteromsmodus)."""
    is_admin = is_admin_authenticated()
    host_resp = hostd_rpc({"cmd": "tv_conference_get", "include_pin": is_admin})
    tv_status = host_resp.get("tv", {}) if host_resp.get("ok") else {}
    conf = tv_status.get("conference", {}) if isinstance(tv_status, dict) else {}

    raw_pin = str(request.args.get("pin") or "").strip()
    prefill_pin = raw_pin if (len(raw_pin) == 4 and raw_pin.isdigit()) else ""

    lang = detect_language(request)
    t = UI_STRINGS[lang]
    return render_template(
        "cast.html",
        lang=lang,
        t=t,
        tv=tv_status,
        conference=conf,
        prefill_pin=prefill_pin,
        is_admin=is_admin,
        is_dev=(current_app.config["ENV_MODE"] == "dev"),
        csrf_token=get_csrf_token(),
    )


@web_bp.get("/artwork/conference-qr.svg")
def serve_conference_qr_svg():
    """Leverer 100 % lokal SVG QR-kode til /cast under 'self' CSP (inkluderer PIN kun for innlogget Admin)."""
    raw_host = (request.host or "midio.local").split(":", 1)[0].strip()
    safe_host = raw_host if _SAFE_HOST_RE.match(raw_host) else "midio.local"
    https_port = ":8443" if current_app.config["ENV_MODE"] == "dev" else ""
    base_url = f"https://{safe_host}{https_port}/cast"

    resp_rpc = hostd_rpc({
        "cmd": "tv_cast_qr",
        "base_url": base_url,
        "include_pin": is_admin_authenticated(),
    })
    svg_text = str(resp_rpc.get("svg") or "")
    if not resp_rpc.get("ok") or not svg_text.startswith("<svg"):
        abort(404)

    resp = Response(svg_text, mimetype="image/svg+xml")
    resp.headers["Cache-Control"] = "no-store, max-age=0"
    return resp


@web_bp.get("/artwork/hotspot-qr.svg")
def serve_hotspot_qr_svg():
    """Leverer 100 % lokal SVG Wi-Fi QR-kode kun for autentisert Admin (Zero Trust)."""
    if not is_admin_authenticated():
        abort(401)
    resp_rpc = hostd_rpc({"cmd": "tv_hotspot_qr"})
    svg_text = str(resp_rpc.get("svg") or "")
    if not resp_rpc.get("ok") or not svg_text.startswith("<svg"):
        abort(404)
    resp = Response(svg_text, mimetype="image/svg+xml")
    resp.headers["Cache-Control"] = "no-store, max-age=0"
    return resp


@web_bp.get("/api/access/status")
def access_lock_status():
    """Returnerer ikke-sensitiv status for nettverkslåsen for gjeldende klient."""
    st = get_request_lock_state()
    lockout = get_admin_access_lockout(st["client_ip"]) if st["locked"] else {"retry_after_sec": 0}
    return jsonify({
        "ok": True,
        "locked": st["locked"],
        "mode": st["mode"],
        "client_iface": st["client_iface"],
        "has_access_pin": st["has_access_pin"],
        "is_admin": st["is_admin"],
        "unlocked": st["unlocked"],
        "retry_after_sec": int(lockout.get("retry_after_sec") or 0),
    })


@web_bp.post("/api/access/unlock")
def access_lock_unlock():
    """Låser opp hovedsiden for gjeldende sesjon med separat Tilgangs-PIN eller Admin-PIN."""
    ip = (request.remote_addr or "0.0.0.0")[:64]
    body = request.get_json(silent=True) or {}
    pin = str(body.get("pin") or "")
    ok, err, role, retry_after = verify_access_unlock_pin(pin, ip)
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
        "role": role,
        "is_admin": is_admin_authenticated(),
        "csrf_token": get_csrf_token(),
    })


@web_bp.post("/api/access/lock")
def access_lock_relock():
    """Låser sesjonen igjen (fjerner både tilgangs-opplåsing og eventuell Admin-økt)."""
    session.pop("access_unlocked", None)
    session.pop("access_lock_ver", None)
    session.pop("is_admin", None)
    st = get_request_lock_state()
    return jsonify({
        "ok": True,
        "locked": st["locked"],
        "is_admin": False,
        "csrf_token": get_csrf_token(),
    })


@web_bp.get("/")
def index():
    lock_state = get_request_lock_state()
    lang = detect_language(request)
    t = UI_STRINGS[lang]

    if lock_state["locked"]:
        lockout = get_admin_access_lockout(lock_state["client_ip"])
        host_resp = hostd_rpc({"cmd": "tv_conference_get", "include_pin": False})
        tv_status = host_resp.get("tv", {}) if host_resp.get("ok") else {}
        conf = tv_status.get("conference", {}) if isinstance(tv_status, dict) else {}
        html = render_template(
            "locked.html",
            lang=lang,
            t=t,
            lock_state=lock_state,
            retry_after_sec=int(lockout.get("retry_after_sec") or 0),
            room_name=conf.get("room_name") or current_app.config.get("DEVICE_NAME", "Midio"),
            conference=conf,
            is_admin=False,
            is_dev=(current_app.config["ENV_MODE"] == "dev"),
            csrf_token=get_csrf_token(),
        )
        resp = make_response(html, 200)
        resp.headers["Cache-Control"] = "no-store, max-age=0"
        return resp

    with get_db_conn() as conn:
        radio_country = get_active_radio_country(conn)
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, slug, name, subtitle, category, region, nrk_channel_id,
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
                SELECT id, name, speakers_json, sort_order
                FROM room_presets
                ORDER BY sort_order ASC, name ASC
                """
            )
            room_presets = cur.fetchall()

            cur.execute(
                """
                SELECT id, slug, title, author, description, feed_type,
                       nrk_series_id, logo_filename, accent_color
                FROM podcast_feeds
                WHERE is_active = TRUE
                ORDER BY sort_order ASC, title ASC
                """
            )
            podcast_feeds = cur.fetchall()

    favorites = [s for s in stations if s["is_favorite"]]
    host_resp = hostd_rpc({"cmd": "status"})
    initial_status = host_resp.get("status") if host_resp.get("ok") else None
    radio_country_name = get_country_display_name(radio_country, lang)

    return render_template(
        "index.html",
        lang=lang,
        t=t,
        radio_country=radio_country,
        radio_country_name=radio_country_name,
        supported_countries=SUPPORTED_COUNTRIES,
        stations=stations,
        favorites=favorites,
        room_presets=room_presets,
        podcast_feeds=podcast_feeds,
        initial_status=initial_status,
        lock_state=lock_state,
        is_admin=is_admin_authenticated(),
        default_pin_warning=is_default_pin_active(),
        is_dev=(current_app.config["ENV_MODE"] == "dev"),
        csrf_token=get_csrf_token(),
    )


@web_bp.get("/panel")
def wall_panel_page():
    """Dedikert berøringsvennlig Veggpanel- og Kiosk-visning (/panel) med nattdemping, Yr-vær, kalender og hurtigknapper."""
    lock_state = get_request_lock_state()
    lang = detect_language(request)
    t = UI_STRINGS[lang]

    if lock_state["locked"]:
        lockout = get_admin_access_lockout(lock_state["client_ip"])
        host_resp = hostd_rpc({"cmd": "tv_conference_get", "include_pin": False})
        tv_status = host_resp.get("tv", {}) if host_resp.get("ok") else {}
        conf = tv_status.get("conference", {}) if isinstance(tv_status, dict) else {}
        html = render_template(
            "locked.html",
            lang=lang,
            t=t,
            lock_state=lock_state,
            retry_after_sec=int(lockout.get("retry_after_sec") or 0),
            room_name=conf.get("room_name") or current_app.config.get("DEVICE_NAME", "Midio"),
            conference=conf,
            is_admin=False,
            is_dev=(current_app.config["ENV_MODE"] == "dev"),
            csrf_token=get_csrf_token(),
        )
        resp = make_response(html, 200)
        resp.headers["Cache-Control"] = "no-store, max-age=0"
        return resp

    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, slug, name, subtitle, category, region, nrk_channel_id,
                       logo_filename, accent_color, is_favorite, favorite_order,
                       codec, bitrate, source, country_code
                FROM stations
                WHERE is_active = TRUE
                ORDER BY is_favorite DESC, favorite_order ASC, name ASC
                LIMIT 12
                """
            )
            stations = cur.fetchall()

            cur.execute(
                """
                SELECT id, name, speakers_json, sort_order
                FROM room_presets
                ORDER BY sort_order ASC, name ASC
                """
            )
            room_presets = cur.fetchall()

    favorites = [s for s in stations if s["is_favorite"]][:6] or stations[:6]
    host_resp = hostd_rpc({"cmd": "status"})
    initial_status = host_resp.get("status") if host_resp.get("ok") else {}
    w_resp = hostd_rpc({"cmd": "tv_widgets_get", "refresh": True})
    tv_widgets = w_resp.get("widgets", {}) if w_resp.get("ok") else ((initial_status.get("tv") or {}).get("widgets") or {})

    return render_template(
        "panel.html",
        lang=lang,
        t=t,
        favorites=favorites,
        room_presets=room_presets,
        initial_status=initial_status,
        tv_widgets=tv_widgets,
        device_name=(initial_status or {}).get("device_name") or current_app.config.get("DEVICE_NAME", "Midio"),
        is_dev=(current_app.config["ENV_MODE"] == "dev"),
        csrf_token=get_csrf_token(),
    )


@web_bp.get("/jukebox")
def party_jukebox_page():
    """Sosial «Jukebox / Fest-kø» for gjester som skanner QR-koden på TV-en."""
    import secrets

    lang = detect_language(request)
    t = UI_STRINGS[lang]
    if not session.get("jukebox_guest_id"):
        session["jukebox_guest_id"] = f"g_{secrets.token_hex(6)}"

    jb_resp = hostd_rpc({"cmd": "jukebox_status", "include_pin": True})
    jb = jb_resp.get("jukebox") if jb_resp.get("ok") else {}
    enabled = bool((jb or {}).get("enabled"))
    req_pin = bool((jb or {}).get("require_pin", True))
    expected_pin = str((jb or {}).get("pin_code") or "")

    q_pin = "".join(ch for ch in str(request.args.get("pin") or "") if ch.isdigit())[:4]
    if enabled and (not req_pin or (q_pin and expected_pin and secrets.compare_digest(q_pin, expected_pin))):
        session["jukebox_guest_ok"] = True
        session["jukebox_verified_pin"] = expected_pin

    pin_ok = bool(
        is_admin_authenticated()
        or (
            enabled
            and (
                not req_pin
                or (
                    session.get("jukebox_guest_ok")
                    and str(session.get("jukebox_verified_pin") or "") == expected_pin
                )
            )
        )
    )

    host_resp = hostd_rpc({"cmd": "status"})
    st = host_resp.get("status") if host_resp.get("ok") else {}
    resp = make_response(
        render_template(
            "jukebox.html",
            lang=lang,
            t=t,
            jukebox_enabled=enabled,
            jukebox_require_pin=req_pin,
            jukebox_pin_ok=pin_ok,
            device_name=(st or {}).get("device_name") or current_app.config.get("DEVICE_NAME", "Midio"),
            csrf_token=get_csrf_token(),
        ),
        200,
    )
    resp.headers["Cache-Control"] = "no-store, max-age=0"
    return resp


@web_bp.get("/artwork/jukebox-qr.svg")
def serve_jukebox_qr_svg():
    """Genererer skarp 100 % lokal SVG QR-kode for kveldens Fest-Jukebox."""
    from hostd.backends.hdmi_hud import render_qr_svg

    jb_resp = hostd_rpc({"cmd": "jukebox_status", "include_pin": True})
    jb = jb_resp.get("jukebox") if jb_resp.get("ok") else {}
    guest_url = str((jb or {}).get("guest_url") or "")
    if not guest_url:
        abort(404)
    svg_text = render_qr_svg(guest_url, size_px=240, quiet_zone=3)
    resp = Response(svg_text, mimetype="image/svg+xml")
    resp.headers["Cache-Control"] = "no-store, max-age=0"
    return resp


@web_bp.get("/manifest.webmanifest")
def pwa_manifest():
    lang = detect_language(request)
    t = UI_STRINGS[lang]
    manifest = {
        "id": "/",
        "name": t["manifest_name"],
        "short_name": "Midio",
        "description": t["manifest_desc"],
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "display_override": ["standalone", "minimal-ui"],
        "orientation": "any",
        "background_color": "#06070b",
        "theme_color": "#06070b",
        "icons": [
            {
                "src": "/static/icons/midio-icon.svg?v=7.9",
                "sizes": "any",
                "type": "image/svg+xml",
                "purpose": "any",
            },
            {
                "src": "/static/icons/icon-192.png?v=7.9",
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": "/static/icons/icon-512.png?v=7.9",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": "/static/icons/icon-512-maskable.png?v=7.9",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "maskable",
            },
            {
                "src": "/apple-touch-icon.png?v=7.9",
                "sizes": "180x180",
                "type": "image/png",
                "purpose": "any",
            },
        ],
    }
    resp = jsonify(manifest)
    resp.mimetype = "application/manifest+json"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@web_bp.get("/api/ui-version")
def ui_version_probe():
    """Lettvekts versjonsprobe (0 cache) så åpne PWA-klienter automatisk oppdaterer seg ved serverendringer."""
    resp = jsonify({
        "ok": True,
        "ui_build_id": str(current_app.config.get("UI_BUILD_ID") or ""),
    })
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return resp


@web_bp.get("/sw.js")
def pwa_service_worker():
    """Minimal, sikker PWA Service Worker: avbryter aldri statiske JS/CSS-nedlastinger og varsler klienter ved ny build."""
    build_id = str(current_app.config.get("UI_BUILD_ID") or "live")
    sw_body = f"""const BUILD_ID = '{build_id}';
const CACHE_NAME = 'midio-pwa-' + BUILD_ID;
const ackedClients = new Set();

self.addEventListener('message', (event) => {{
  if (event && event.data && event.data.type === 'MIDIO_CLIENT_ACK' && event.source && event.source.id) {{
    ackedClients.add(event.source.id);
  }}
}});

self.addEventListener('install', () => {{
  self.skipWaiting();
}});

self.addEventListener('activate', (event) => {{
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
      .then(() => self.clients.matchAll({{ type: 'window', includeUncontrolled: true }}))
      .then((clients) => {{
        clients.forEach((client) => {{
          try {{
            client.postMessage({{ type: 'MIDIO_BUILD_ID', ui_build_id: BUILD_ID }});
          }} catch (_e) {{}}
        }});
        // Redningsnett for eldre PWA-vinduer som står fast med gammel/avbrutt JS uten meldingslytter
        return new Promise((resolve) => {{
          setTimeout(() => {{
            Promise.all(
              clients.map((client) => {{
                if (!ackedClients.has(client.id) && typeof client.navigate === 'function') {{
                  return client.navigate(client.url).catch(() => null);
                }}
                return Promise.resolve(null);
              }})
            ).then(() => resolve());
          }}, 750);
        }});
      }})
  );
}});

self.addEventListener('fetch', (event) => {{
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  // Rør aldri /api/, /static/, /logos/ eller /artwork/ i Service Worker-tråden (unngår WebKit avkutting ved SW-oppdatering)
  if (
    url.pathname.startsWith('/api/') ||
    url.pathname.startsWith('/static/') ||
    url.pathname.startsWith('/logos/') ||
    url.pathname.startsWith('/artwork/')
  ) {{
    return;
  }}
  if (req.mode === 'navigate') {{
    event.respondWith(fetch(new Request(req, {{ cache: 'no-store' }})));
  }}
}});
"""
    resp = Response(sw_body, mimetype="application/javascript")
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    resp.headers["Service-Worker-Allowed"] = "/"
    return resp


@web_bp.get("/favicon.ico")
def serve_favicon_ico():
    icon_path = Path(current_app.root_path) / "static" / "icons" / "favicon.ico"
    if not icon_path.is_file():
        abort(404)
    return send_file(icon_path, mimetype="image/x-icon", max_age=86400)


@web_bp.get("/apple-touch-icon.png")
@web_bp.get("/apple-touch-icon-precomposed.png")
def serve_apple_touch_icon():
    icon_path = Path(current_app.root_path) / "static" / "icons" / "apple-touch-icon.png"
    if not icon_path.is_file():
        abort(404)
    return send_file(icon_path, mimetype="image/png", max_age=86400)


@web_bp.get("/logos/<string:filename>")
def serve_logo(filename: str):
    safe_name = secure_filename(filename)
    if not safe_name:
        abort(404)

    logos_dir: Path = current_app.config["LOGOS_DIR"]
    fallback_static_dir = Path(current_app.root_path) / "static" / "logos"

    for candidate_dir in (logos_dir, fallback_static_dir):
        try:
            target = resolve_contained_path(candidate_dir, safe_name)
        except ValidationError:
            continue
        if target.is_file():
            ext = target.suffix.lower()
            mime_map = {
                ".svg": "image/svg+xml",
                ".png": "image/png",
                ".jpg": "image/jpeg",
                ".webp": "image/webp",
            }
            mime = mime_map.get(ext)
            if not mime:
                abort(404)
            return send_file(target, mimetype=mime, max_age=3600)

    abort(404)


@web_bp.get("/artwork/current")
def serve_current_artwork():
    run_dir: Path = current_app.config["RUN_DIR"]
    v_hint = str(request.args.get("v") or "").strip()
    try:
        if "vinyl_cover.jpg" in v_hint:
            art_path = resolve_contained_path(run_dir, "vinyl_cover.jpg")
        elif "cd_cover.jpg" in v_hint:
            art_path = resolve_contained_path(run_dir, "cd_cover.jpg")
        elif "ab_cover.jpg" in v_hint:
            art_path = resolve_contained_path(run_dir, "ab_cover.jpg")
        else:
            art_path = resolve_contained_path(run_dir / "artwork", "airplay_cover.bin")
    except ValidationError:
        abort(404)

    if not art_path.is_file():
        abort(404)

    raw = art_path.read_bytes()
    mime = detect_image_mime(raw)
    if not mime:
        abort(404)

    resp = send_file(io.BytesIO(raw), mimetype=mime, max_age=0)
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return resp


@web_bp.get("/artwork/audiobook/<cover_id>")
def serve_audiobook_cover(cover_id: str):
    clean_id = (cover_id or "").strip().lower()
    if not re.match(r"^ab_[a-f0-9]{20}$", clean_id):
        abort(404)
    run_dir: Path = current_app.config["RUN_DIR"]
    try:
        art_path = resolve_contained_path(run_dir / "ab_covers", f"{clean_id}.jpg")
    except ValidationError:
        abort(404)
    if not art_path.is_file():
        abort(404)
    raw = art_path.read_bytes()
    mime = detect_image_mime(raw)
    if not mime:
        abort(404)
    return send_file(io.BytesIO(raw), mimetype=mime, max_age=3600)


@web_bp.get("/artwork/live/<art_id>")
def serve_live_radio_artwork(art_id: str):
    clean_id = (art_id or "").strip().lower()
    if not _LIVE_ART_ID_RE.match(clean_id):
        abort(404)
    art_path = resolve_live_art_file(clean_id)
    if art_path is None:
        try:
            art_path = resolve_contained_path(LIVE_ART_DIR, f"{clean_id}.bin")
        except ValidationError:
            abort(404)
    if not art_path.is_file():
        abort(404)

    raw = art_path.read_bytes()
    mime = detect_image_mime(raw)
    if not mime:
        abort(404)

    return send_file(io.BytesIO(raw), mimetype=mime, max_age=3600)


@web_bp.get("/healthz")
def healthz():
    try:
        with get_db_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 AS ok")
                cur.fetchone()
        return jsonify({"ok": True, "service": "midio-web"}), 200
    except Exception:
        return jsonify({"ok": False, "service": "midio-web"}), 503
