"""Web-ruter, lokale kanallogoer, AirPlay-cover og helsesjekk."""

from __future__ import annotations

import io
import json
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
from app.validators import ValidationError, get_default_ui_layout, resolve_contained_path, validate_ui_layout_config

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

            cur.execute(
                "SELECT value_json FROM app_settings WHERE key = 'ui_layout_default'"
            )
            layout_row = cur.fetchone()

    raw_layout = None
    if layout_row:
        raw_layout = layout_row["value_json"] if isinstance(layout_row, dict) else layout_row[0]
        if isinstance(raw_layout, str):
            try:
                raw_layout = json.loads(raw_layout)
            except ValueError:
                raw_layout = None
    ui_layout_default = (
        validate_ui_layout_config(raw_layout, strict=False)
        if isinstance(raw_layout, dict)
        else get_default_ui_layout()
    )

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
        default_ui_layout_json=json.dumps(ui_layout_default, ensure_ascii=False),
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
    """Selvstendig PWA Service Worker:
    1. Beholder 100 % automatisk live-oppdatering på hjemmenettet (Network-First 2.2s på navigasjon).
    2. Mellomlagrer verifisert App Shell etter innlasting så PWA-en starter 100 % offline på farten.
    3. Strømmer nedlastede lydbøker fra IndexedDB (4 MB-blokker) med ekte HTTP 206 Partial Content (< 8 MB RAM).
    """
    build_id = str(current_app.config.get("UI_BUILD_ID") or "live")
    sw_body = f"""const BUILD_ID = '{build_id}';
const SHELL_CACHE = 'midio-shell-' + BUILD_ID;
const IDB_NAME = 'midio_offline_ab_v1';
const IDB_VERSION = 1;
const DEFAULT_CHUNK_BYTES = 4 * 1024 * 1024;
const MAX_RANGE_WINDOW = 8 * 1024 * 1024;
const ackedClients = new Set();
let warmingInFlight = false;

function openOfflineDb() {{
  return new Promise((resolve, reject) => {{
    const req = indexedDB.open(IDB_NAME, IDB_VERSION);
    req.onupgradeneeded = () => {{
      const db = req.result;
      if (!db.objectStoreNames.contains('books')) {{
        db.createObjectStore('books', {{ keyPath: 'book_uid' }});
      }}
      if (!db.objectStoreNames.contains('audio_chunks')) {{
        db.createObjectStore('audio_chunks');
      }}
      if (!db.objectStoreNames.contains('local_progress')) {{
        db.createObjectStore('local_progress', {{ keyPath: 'id' }});
      }}
      if (!db.objectStoreNames.contains('local_bookmarks')) {{
        db.createObjectStore('local_bookmarks', {{ keyPath: 'local_id' }});
      }}
    }};
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  }});
}}

function idbGet(db, storeName, key) {{
  return new Promise((resolve, reject) => {{
    const tx = db.transaction(storeName, 'readonly');
    const st = tx.objectStore(storeName);
    const r = st.get(key);
    r.onsuccess = () => resolve(r.result);
    r.onerror = () => reject(r.error);
  }});
}}

async function warmVerifiedAppShell(urls) {{
  if (warmingInFlight || !Array.isArray(urls) || !urls.length) return;
  warmingInFlight = true;
  try {{
    const cache = await caches.open(SHELL_CACHE);
    for (const rawUrl of urls) {{
      try {{
        const u = new URL(rawUrl, self.location.origin);
        if (u.origin !== self.location.origin) continue;
        const isRootDoc = u.pathname === '/';
        const cacheKey = isRootDoc ? '/__app_shell__' : (u.pathname + u.search);
        if (!isRootDoc) {{
          const existing = await cache.match(cacheKey);
          if (existing) continue;
        }}
        const resp = await fetch(u.href, {{ cache: 'no-store', credentials: 'same-origin' }});
        if (!resp.ok) continue;
        const blob = await resp.blob();
        if (!blob || blob.size < 16) continue;
        const headers = new Headers();
        const ct = resp.headers.get('Content-Type');
        if (ct) headers.set('Content-Type', ct);
        await cache.put(cacheKey, new Response(blob, {{ status: 200, headers }}));
      }} catch (_e) {{}}
    }}
  }} finally {{
    warmingInFlight = false;
  }}
}}

async function serveOfflineCover(bookUid) {{
  try {{
    const db = await openOfflineDb();
    const rec = await idbGet(db, 'books', bookUid);
    db.close();
    if (rec && rec.cover_buf) {{
      return new Response(rec.cover_buf, {{
        status: 200,
        headers: {{
          'Content-Type': rec.cover_mime || 'image/jpeg',
          'Cache-Control': 'private, max-age=3600',
        }},
      }});
    }}
  }} catch (_e) {{}}
  const shell = await caches.open(SHELL_CACHE).catch(() => null);
  const fallback = shell ? await shell.match('/static/icons/icon-512.png?v=7.9') : null;
  return fallback || new Response('', {{ status: 404 }});
}}

async function serveOfflineAudiobookRange(req, bookUid, fileIdx) {{
  let db = null;
  try {{
    db = await openOfflineDb();
    const rec = await idbGet(db, 'books', bookUid);
    if (!rec || !Array.isArray(rec.files)) {{
      db.close();
      return new Response('Offline book not found', {{ status: 404 }});
    }}
    const fe = rec.files.find((f) => Number(f.file_index) === fileIdx) || rec.files[fileIdx];
    if (!fe) {{
      db.close();
      return new Response('Offline file not found', {{ status: 404 }});
    }}

    const totalSize = Math.max(0, Number(fe.actual_size_bytes || fe.size_bytes || 0));
    const chunkSize = Math.max(65536, Number(fe.chunk_size || DEFAULT_CHUNK_BYTES));
    const mime = fe.mime_type || 'audio/mp4';
    if (totalSize <= 0) {{
      db.close();
      return new Response('Empty offline file', {{ status: 404 }});
    }}

    const rangeHdr = req.headers.get('Range') || req.headers.get('range') || '';
    let start = 0;
    let end = Math.min(totalSize - 1, MAX_RANGE_WINDOW - 1);
    let isPartial = false;

    const m = /^bytes=(\\d*)-(\\d*)$/i.exec(rangeHdr.trim());
    if (m) {{
      isPartial = true;
      if (m[1] === '' && m[2] !== '') {{
        const suffixLen = Math.max(1, parseInt(m[2], 10));
        start = Math.max(0, totalSize - suffixLen);
        end = totalSize - 1;
      }} else {{
        start = Math.max(0, parseInt(m[1] || '0', 10));
        if (start >= totalSize) {{
          db.close();
          return new Response('', {{
            status: 416,
            headers: {{ 'Content-Range': 'bytes */' + totalSize }},
          }});
        }}
        if (m[2] !== '') {{
          const reqEnd = parseInt(m[2], 10);
          end = Math.min(totalSize - 1, Math.min(reqEnd, start + MAX_RANGE_WINDOW - 1));
        }} else {{
          end = Math.min(totalSize - 1, start + MAX_RANGE_WINDOW - 1);
        }}
      }}
    }} else if (totalSize > MAX_RANGE_WINDOW) {{
      isPartial = true;
    }} else {{
      end = totalSize - 1;
    }}

    const firstChunk = Math.floor(start / chunkSize);
    const lastChunk = Math.floor(end / chunkSize);
    const parts = [];

    for (let cIdx = firstChunk; cIdx <= lastChunk; cIdx += 1) {{
      const chunkKey = bookUid + '::' + fileIdx + '::' + cIdx;
      const buf = await idbGet(db, 'audio_chunks', chunkKey);
      if (!buf) {{
        db.close();
        return new Response('Missing offline audio chunk ' + cIdx, {{ status: 416 }});
      }}
      const cStartByte = cIdx * chunkSize;
      const sliceFrom = Math.max(0, start - cStartByte);
      const sliceTo = Math.min(buf.byteLength, end - cStartByte + 1);
      if (sliceTo > sliceFrom) {{
        parts.push(new Uint8Array(buf, sliceFrom, sliceTo - sliceFrom));
      }}
    }}
    db.close();

    const bodyBlob = new Blob(parts, {{ type: mime }});
    const headers = {{
      'Content-Type': mime,
      'Content-Length': String(bodyBlob.size),
      'Accept-Ranges': 'bytes',
      'Cache-Control': 'no-store',
    }};
    if (isPartial) {{
      headers['Content-Range'] = 'bytes ' + start + '-' + (start + bodyBlob.size - 1) + '/' + totalSize;
      return new Response(bodyBlob, {{ status: 206, headers }});
    }}
    return new Response(bodyBlob, {{ status: 200, headers }});
  }} catch (_err) {{
    if (db) {{
      try {{ db.close(); }} catch (_e) {{}}
    }}
    return new Response('Offline stream error', {{ status: 500 }});
  }}
}}

function buildSelfHealingRecoveryResponse() {{
  const html = `<!doctype html>
<html lang="no">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover" />
  <title>Midio – Kobler til automatisk…</title>
  <style>
    :root {{ color-scheme: dark; }}
    body {{
      margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
      background: radial-gradient(circle at 50% 25%, #1c1917 0%, #09090b 70%);
      color: #f4f4f5; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      padding: 24px; box-sizing: border-box;
    }}
    .card {{
      max-width: 380px; width: 100%; border-radius: 24px; padding: 28px 24px; text-align: center;
      background: rgba(24, 24, 27, 0.88); border: 1px solid rgba(251, 191, 36, 0.28);
      box-shadow: 0 24px 60px rgba(0,0,0,0.55);
    }}
    .spin {{
      width: 34px; height: 34px; margin: 0 auto 16px; border-radius: 999px;
      border: 3px solid rgba(251, 191, 36, 0.2); border-top-color: #f59e0b;
      animation: rot 0.9s linear infinite;
    }}
    @keyframes rot {{ to {{ transform: rotate(360deg); }} }}
    h1 {{ margin: 0 0 8px; font-size: 17px; font-weight: 800; color: #fff; }}
    p {{ margin: 0; font-size: 13px; line-height: 1.45; color: #a1a1aa; }}
  </style>
</head>
<body>
  <div class="card">
    <div class="spin"></div>
    <h1>Gjenoppretter kontakt med Midio…</h1>
    <p>Siden laster automatisk straks Midio svarer på nettverket.</p>
  </div>
  <script>
    (function () {{
      var busy = false;
      function probe() {{
        if (busy) return;
        busy = true;
        fetch('/healthz?t=' + Date.now(), {{ cache: 'no-store' }})
          .then(function (r) {{ if (r && r.ok) window.location.reload(); }})
          .catch(function () {{}})
          .finally(function () {{ busy = false; }});
      }}
      setInterval(probe, 1800);
      window.addEventListener('online', probe);
      document.addEventListener('visibilitychange', function () {{ if (!document.hidden) probe(); }});
    }})();
  </script>
</body>
</html>`;
  return new Response(html, {{
    status: 200,
    headers: {{
      'Content-Type': 'text/html; charset=utf-8',
      'Cache-Control': 'no-store, max-age=0',
    }},
  }});
}}

async function handleNavigationRequest(req) {{
  const u = new URL(req.url);
  const shellKey = '/__shell__' + (u.pathname === '/' ? '/index' : u.pathname);
  const ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
  const timer = ctrl ? setTimeout(() => ctrl.abort(), 2400) : null;
  try {{
    const netResp = await fetch(new Request(req, {{ cache: 'no-store' }}), ctrl ? {{ signal: ctrl.signal }} : undefined);
    if (timer) clearTimeout(timer);
    if (netResp && netResp.ok) {{
      const clone = netResp.clone();
      caches.open(SHELL_CACHE).then((c) => {{
        c.put(shellKey, clone.clone());
        if (u.pathname === '/') c.put('/__app_shell__', clone);
      }}).catch(() => {{}});
      return netResp;
    }}
    if (netResp && netResp.status >= 500) {{
      const cache = await caches.open(SHELL_CACHE);
      const cachedDoc = (await cache.match(shellKey)) || (u.pathname === '/' ? await cache.match('/__app_shell__') : null);
      return cachedDoc || buildSelfHealingRecoveryResponse();
    }}
    return netResp;
  }} catch (_e) {{
    if (timer) clearTimeout(timer);
    try {{
      const cache = await caches.open(SHELL_CACHE);
      const offlineDoc = (await cache.match(shellKey)) || (u.pathname === '/' ? await cache.match('/__app_shell__') : null);
      if (offlineDoc) return offlineDoc;
    }} catch (_ce) {{}}
    return buildSelfHealingRecoveryResponse();
  }}
}}

self.addEventListener('message', (event) => {{
  const d = event && event.data;
  if (!d) return;
  if (d.type === 'MIDIO_CLIENT_ACK' && event.source && event.source.id) {{
    if (ackedClients.size > 64) ackedClients.clear();
    ackedClients.add(event.source.id);
  }} else if (d.type === 'WARM_APP_SHELL' && Array.isArray(d.urls)) {{
    event.waitUntil(warmVerifiedAppShell(d.urls));
  }}
}});

self.addEventListener('install', () => {{
  self.skipWaiting();
}});

self.addEventListener('activate', (event) => {{
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== SHELL_CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
      .then(() => self.clients.matchAll({{ type: 'window', includeUncontrolled: true }}))
      .then((clients) => {{
        clients.forEach((client) => {{
          try {{
            client.postMessage({{ type: 'MIDIO_BUILD_ID', ui_build_id: BUILD_ID }});
          }} catch (_e) {{}}
        }});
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

  // 1. Virtuelle lokale lydbokstrømmer & omslag fra IndexedDB (fungerer 100 % i flymodus)
  if (url.pathname.startsWith('/offline-media/covers/')) {{
    const bookUid = decodeURIComponent(url.pathname.slice('/offline-media/covers/'.length));
    event.respondWith(serveOfflineCover(bookUid));
    return;
  }}
  if (url.pathname.startsWith('/offline-media/audiobooks/')) {{
    const rest = url.pathname.slice('/offline-media/audiobooks/'.length).split('/');
    if (rest.length >= 2) {{
      const bookUid = decodeURIComponent(rest[0]);
      const fileIdx = Math.max(0, parseInt(rest[1], 10) || 0);
      event.respondWith(serveOfflineAudiobookRange(req, bookUid, fileIdx));
      return;
    }}
  }}

  // 2. API-kall går alltid direkte til nettverk
  if (url.pathname.startsWith('/api/')) return;

  // 3. Hovednavigasjon: Network-First (2.2s) for sanntids serveroppdateringer, øyeblikkelig App Shell-fallback på farten
  if (req.mode === 'navigate') {{
    event.respondWith(handleNavigationRequest(req));
    return;
  }}

  // 4. Verifiserte App Shell-filer (?v=BUILD_ID): betjen fra SHELL_CACHE kun når komplett kopi allerede finnes, ellers nettverk
  if (
    url.pathname.startsWith('/static/') ||
    url.pathname === '/manifest.webmanifest' ||
    url.pathname === '/apple-touch-icon.png' ||
    url.pathname === '/favicon.ico'
  ) {{
    event.respondWith(
      caches.open(SHELL_CACHE).then(async (cache) => {{
        const hit = await cache.match(url.pathname + url.search);
        if (hit) return hit;
        try {{
          return await fetch(req);
        }} catch (_e) {{
          const anyHit = await cache.match(url.pathname, {{ ignoreSearch: true }});
          return anyHit || new Response('', {{ status: 504 }});
        }}
      }})
    );
    return;
  }}

  // 5. Kanallogoer / kunstverk i frakoblet modus: forsøk nettverk raskt, ellers tom 404 så UI aldri henger
  if (url.pathname.startsWith('/logos/') || url.pathname.startsWith('/artwork/')) {{
    event.respondWith(
      fetch(req).catch(() => new Response('', {{ status: 404 }}))
    );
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
        elif "movie_cover.jpg" in v_hint:
            art_path = resolve_contained_path(run_dir, "movie_cover.jpg")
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
    return send_file(art_path, mimetype=mime, max_age=86400, conditional=True)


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
