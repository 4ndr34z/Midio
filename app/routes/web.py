"""Web-ruter, lokale kanallogoer, AirPlay-cover og helsesjekk."""

from __future__ import annotations

import io
from pathlib import Path

from flask import Blueprint, abort, current_app, jsonify, render_template, send_file
from werkzeug.utils import secure_filename

from app.auth import get_csrf_token, is_admin_authenticated, is_default_pin_active
from app.db import get_db_conn
from app.hostd_client import hostd_rpc
from app.validators import ValidationError, resolve_contained_path

web_bp = Blueprint("web", __name__)


@web_bp.get("/")
def index():
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, slug, name, subtitle, category, region,
                       logo_filename, accent_color, is_favorite, favorite_order,
                       codec, bitrate, source
                FROM stations
                WHERE is_active = TRUE
                ORDER BY is_favorite DESC, favorite_order ASC, name ASC
                """
            )
            stations = cur.fetchall()

    favorites = [s for s in stations if s["is_favorite"]]
    host_resp = hostd_rpc({"cmd": "status"})
    initial_status = host_resp.get("status") if host_resp.get("ok") else None

    return render_template(
        "index.html",
        stations=stations,
        favorites=favorites,
        initial_status=initial_status,
        is_admin=is_admin_authenticated(),
        default_pin_warning=is_default_pin_active(),
        is_dev=(current_app.config["ENV_MODE"] == "dev"),
        csrf_token=get_csrf_token(),
    )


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
    art_dir = run_dir / "artwork"
    try:
        art_path = resolve_contained_path(art_dir, "airplay_cover.bin")
    except ValidationError:
        abort(404)

    if not art_path.is_file():
        abort(404)

    raw = art_path.read_bytes()
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif raw.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    else:
        abort(404)

    return send_file(io.BytesIO(raw), mimetype=mime, max_age=5)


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
