#!/usr/bin/env python3
"""Hook-skript for librespot (--onevent) som sender Spotify Connect-status og metadata til midio-hostd."""

from __future__ import annotations

import json
import os
import socket
import sys


def main() -> int:
    player_event = os.environ.get("PLAYER_EVENT", "")
    if player_event not in {"playing", "started", "track_changed", "paused", "stopped", "session_disconnected"}:
        return 0

    sock_path = os.environ.get("MIDIO_HOSTD_SOCK", "/run/midio/hostd.sock")
    is_active = player_event in {"playing", "started", "track_changed"}
    title = os.environ.get("NAME", "").strip()
    artists = os.environ.get("ARTISTS", "").strip().replace("\n", ", ")
    album = os.environ.get("ALBUM", "").strip()

    payload = {
        "cmd": "external_event",
        "source": "spotify",
        "event": "start" if is_active else "stop",
        "title": title,
        "artist": artists,
        "album": album,
    }
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(2.0)
            client.connect(sock_path)
            client.sendall((json.dumps(payload) + "\n").encode("utf-8"))
            client.recv(4096)
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
