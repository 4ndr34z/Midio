"""Flask App Factory for Midio."""

from __future__ import annotations

import logging

from flask import Flask, jsonify, request
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from app.auth import get_csrf_token, verify_csrf_request
from app.config import Config
from app.db import init_db_pool
from app.hostd_client import sync_schedules_to_hostd
from app.routes.admin_api import admin_api_bp
from app.routes.player_api import player_api_bp
from app.routes.web import web_bp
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

    @app.context_processor
    def inject_globals():
        return {"csrf_token": get_csrf_token()}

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

    return app
