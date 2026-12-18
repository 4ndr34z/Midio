"""WSGI-inngangspunkt for Gunicorn."""

import threading

# Reduser tråd-stack fra 8 MiB til 256 KiB før Gunicorn-tråder opprettes (sparer RAM på RPi 3/4/5 med 16–20 tråder)
try:
    threading.stack_size(262_144)
except (ValueError, RuntimeError):
    pass

from app import create_app

app = create_app()
