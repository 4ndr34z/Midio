"""Konfigurasjon for Midio Flask-applikasjon."""

from __future__ import annotations

import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


class Config:
    ENV_MODE = os.environ.get("MIDIO_ENV", "prod").strip().lower()
    DEVICE_NAME = (os.environ.get("DEVICE_NAME") or "Midio").strip() or "Midio"
    PUBLIC_CAST_URL = (os.environ.get("PUBLIC_CAST_URL") or "").strip()
    SECRET_KEY = os.environ.get("SECRET_KEY") or (
        secrets.token_hex(32) if ENV_MODE == "dev" else ""
    )
    DATABASE_URL = os.environ.get("DATABASE_URL", "")
    HOSTD_SOCK = os.environ.get("MIDIO_HOSTD_SOCK", "/run/midio/hostd.sock")
    RUN_DIR = Path(os.environ.get("MIDIO_RUN_DIR", "/run/midio"))
    LOGOS_DIR = Path(os.environ.get("MIDIO_LOGOS_DIR", str(BASE_DIR / "app" / "static" / "logos")))
    TLS_DIR = Path(os.environ.get("MIDIO_TLS_DIR", "/srv/midio/tls"))
    AUDIOBOOKS_DIR = Path(os.environ.get("MIDIO_AUDIOBOOKS_DIR", "/var/lib/midio/audiobooks"))
    AUDIOBOOKS_NAS_DIR = Path(os.environ.get("MIDIO_AUDIOBOOKS_NAS_DIR", "/var/lib/midio/audiobooks-nas"))

    # Sesjons- og cookie-herding
    SESSION_COOKIE_NAME = "midio_session"
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Strict"
    SESSION_COOKIE_SECURE = os.environ.get("MIDIO_COOKIE_SECURE", "0") == "1"
    PERMANENT_SESSION_LIFETIME = 60 * 60 * 12  # 12 timer for admin-sesjon
    MAX_CONTENT_LENGTH = 16 * 1024 * 1024  # 16 MB per HTTP-kall (støtter 4 MB binær-chunks for bibliotekopplasting; Nginx er 18m)
