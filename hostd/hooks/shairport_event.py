#!/usr/bin/env python3
"""Hook-skript for shairport-sync (AirPlay 2) som melder aktiv/inaktiv økt til midio-hostd."""

from __future__ import annotations

import json
import os
import socket
import sys


def notify_hostd(action: str) -> int:
    sock_path = os.environ.get("MIDIO_HOSTD_SOCK", "/run/midio/hostd.sock")
    payload = {
        "cmd": "external_event",
        "source": "airplay",
        "event": action,
    }
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(2.0)
            client.connect(sock_path)
            client.sendall((json.dumps(payload) + "\n").encode("utf-8"))
            client.recv(4096)
        return 0
    except OSError:
        return 0


if __name__ == "__main__":
    event_name = sys.argv[1] if len(sys.argv) > 1 else "start"
    if event_name not in {"start", "stop"}:
        sys.exit(1)
    sys.exit(notify_hostd(event_name))
