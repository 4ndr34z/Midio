"""Flask App Factory for Midio."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from pathlib import Path

from flask import Flask, jsonify, request
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from app.auth import enforce_network_access_lock, get_csrf_token, verify_csrf_request
from app.config import Config
from app.db import get_db_conn, init_db_pool
from app.hostd_client import hostd_rpc, sync_schedules_to_hostd
from app.routes.admin_api import admin_api_bp
from app.routes.player_api import player_api_bp
from app.routes.web import web_bp
from app.services.acme_dns import (
    decrypt_credentials,
    get_certificate_info,
    read_acme_progress,
    run_certificate_issuance_sync,
)
from migrations.seed_norwegian_radio import bootstrap_database

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("midio.web")


def create_app() -> Flask:
    app = Flask(__name__)
    app.config.from_object(Config)

    if not app.config["SECRET_KEY"]:
        raise RuntimeError("SECRET_KEY miljøvariabel må være satt i produksjon!")
    if not app.config["DATABASE_URL"]:
        raise RuntimeError("DATABASE_URL miljøvariabel må være satt!")

    # Samsvarer med Nginx reverse proxy headers (X-Forwarded-For, X-Forwarded-Proto, Host)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)  # type: ignore[method-assign]

    bootstrap_database(app.config["DATABASE_URL"], logos_dir=app.config["LOGOS_DIR"])
    init_db_pool(app.config["DATABASE_URL"])

    app.before_request(verify_csrf_request)
    app.before_request(enforce_network_access_lock)

    valid_themes = {"nordic", "spatial", "hifi", "roon", "bento"}

    def _compute_ui_build_id() -> str:
        """Beregner deterministisk SHA-256 build-fingerprint av alle lokale maler, JS og CSS."""
        h = hashlib.sha256()
        root = Path(app.root_path)
        tracked_files = sorted(
            list((root / "templates").rglob("*.html"))
            + list((root / "static" / "js").rglob("*.js"))
            + list((root / "static" / "css").rglob("*.css"))
        )
        for fp in tracked_files:
            try:
                if fp.is_file():
                    h.update(fp.name.encode("utf-8"))
                    h.update(fp.read_bytes())
            except OSError:
                pass
        return h.hexdigest()[:12]

    app.config["UI_BUILD_ID"] = _compute_ui_build_id()

    def _active_ui_theme() -> str:
        theme_file = app.config["LOGOS_DIR"] / "ui_theme.json"
        try:
            if theme_file.is_file():
                saved = str(json.loads(theme_file.read_text(encoding="utf-8")).get("theme") or "").strip().lower()
                if saved in valid_themes:
                    return saved
        except (OSError, ValueError, AttributeError):
            pass
        cookie_theme = (request.cookies.get("midio_theme") or "").strip().lower()
        if cookie_theme in valid_themes:
            return cookie_theme
        return "spatial"

    @app.context_processor
    def inject_globals():
        return {
            "csrf_token": get_csrf_token(),
            "ui_theme": _active_ui_theme(),
            "ui_build_id": app.config["UI_BUILD_ID"],
        }

    @app.after_request
    def apply_security_headers(response):
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self'; media-src 'self'; style-src 'self'; script-src 'self'; "
            "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'self'; "
            "form-action 'self'; frame-ancestors 'none'",
        )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy",
            "geolocation=(), microphone=(self), camera=(), fullscreen=(self), display-capture=(self), screen-wake-lock=(self)",
        )
        if response.mimetype == "text/html" and not request.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
        return response

    @app.errorhandler(HTTPException)
    def handle_http_error(exc: HTTPException):
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": exc.description or "Forespørsel avvist."}), exc.code or 400
        return exc

    @app.errorhandler(Exception)
    def handle_unexpected_error(exc: Exception):
        logger.exception("Uventet serverfeil på %s: %s", request.path, exc)
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": "Intern serverfeil."}), 500
        return "Intern serverfeil", 500

    app.register_blueprint(web_bp)
    app.register_blueprint(player_api_bp)
    app.register_blueprint(admin_api_bp)

    with app.app_context():
        sync_schedules_to_hostd()

    def _tls_auto_renewal_worker() -> None:
        time.sleep(45.0)
        while True:
            try:
                tls_dir = app.config["TLS_DIR"]
                cert_info = get_certificate_info(tls_dir)
                prog = read_acme_progress(tls_dir)
                if not prog.get("running") and not cert_info.get("is_self_signed") and int(cert_info.get("days_remaining", 999)) <= 30:
                    with get_db_conn() as conn:
                        with conn.cursor() as cur:
                            cur.execute("SELECT value_json FROM app_settings WHERE key = 'tls_acme_config'")
                            row = cur.fetchone()
                    cfg = (row["value_json"] if isinstance(row, dict) else row[0]) if row else {}
                    if isinstance(cfg, str):
                        cfg = json.loads(cfg)
                    if isinstance(cfg, dict) and cfg.get("auto_renew", True) and cfg.get("domains") and cfg.get("provider"):
                        creds = decrypt_credentials(str(app.config["SECRET_KEY"]), str(cfg.get("encrypted_creds") or ""))
                        if creds.get("api_token"):
                            logger.info("Starter automatisk ACME DNS-01 sertifikatfornyelse (%s dager igjen)...", cert_info.get("days_remaining"))
                            run_certificate_issuance_sync(
                                tls_dir=tls_dir,
                                provider_id=str(cfg["provider"]),
                                api_token=creds["api_token"],
                                api_secret=creds["api_secret"],
                                domains=list(cfg["domains"]),
                                email=str(cfg.get("email") or ""),
                                staging=bool(cfg.get("staging", False)),
                                on_reload_nginx=lambda: hostd_rpc({"cmd": "reload_tls"}),
                            )
            except Exception as exc:
                logger.debug("TLS auto-fornyelsessjekk hoppet over: %s", exc)
            time.sleep(12 * 3600)

    threading.Thread(target=_tls_auto_renewal_worker, daemon=True, name="midio-tls-autorenew").start()

    return app
