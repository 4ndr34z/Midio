#!/usr/bin/env python3
"""Sikker, argumentløs HDMI/EDID-vekker for Raspberry Pi (vc4-kms-v3d).

Løser kjente tilfeller der micro-HDMI-overganger eller 4K-TV-er ikke holder 5V HPD høy
før TMDS/DDC vekkes: prober DDC/EDID på HDMI-A-1 og HDMI-A-2 og aktiverer vc4 force_hotplug
utelukkende på portene som faktisk svarer med en gyldig fysisk EDID-blokk (>= 128 bytes).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

DRM_ROOT = Path("/sys/class/drm")
VC4_FORCE_HOTPLUG = Path("/sys/module/vc4/parameters/force_hotplug")
VTCON_DIR = Path("/sys/class/vtconsole")
EDID_HEADER = b"\x00\xff\xff\xff\xff\xff\xff\x00"


def _unbind_framebuffer_vtconsole() -> None:
    """Skjuler Linux tekstkonsoll (tty1 login:) fra HDMI-framebufferet (/dev/fb0) slik at TV-en kun viser Midio."""
    if not VTCON_DIR.is_dir():
        return
    for vt in sorted(VTCON_DIR.glob("vtcon*")):
        name_file = vt / "name"
        bind_file = vt / "bind"
        try:
            desc = name_file.read_text(encoding="utf-8", errors="ignore").lower() if name_file.is_file() else ""
            if "frame buffer" in desc and bind_file.is_file():
                if bind_file.read_text(encoding="utf-8").strip() != "0":
                    bind_file.write_text("0\n", encoding="utf-8")
        except OSError:
            continue


def _read_status(connector_dir: Path) -> str:
    status_file = connector_dir / "status"
    try:
        return status_file.read_text(encoding="utf-8").strip()
    except OSError:
        return "unknown"


def _has_valid_edid(connector_dir: Path) -> bool:
    edid_file = connector_dir / "edid"
    try:
        raw = edid_file.read_bytes()
    except OSError:
        return False
    return len(raw) >= 128 and raw[:8] == EDID_HEADER


def _trigger_detect(connector_dir: Path) -> None:
    status_file = connector_dir / "status"
    try:
        status_file.write_text("detect\n", encoding="utf-8")
    except OSError:
        pass


def _connector_bit(name: str) -> int:
    if name.endswith("HDMI-A-1"):
        return 1
    if name.endswith("HDMI-A-2"):
        return 2
    return 0


def main() -> int:
    if not DRM_ROOT.is_dir():
        sys.stdout.write(json.dumps({"ok": True, "connected": False, "mask": 0}) + "\n")
        return 0

    connectors = sorted(DRM_ROOT.glob("card*-HDMI-*"))
    if not connectors:
        other_conns = [
            c
            for c in sorted(DRM_ROOT.glob("card*-*"))
            if c.is_dir() and "-" in c.name and c.name.split("-", 1)[1].startswith(("DP", "eDP", "DVI", "VGA"))
        ]
        for conn in other_conns:
            _trigger_detect(conn)
        connected_other = any(_read_status(c) == "connected" for c in other_conns)
        if connected_other:
            _unbind_framebuffer_vtconsole()
        sys.stdout.write(json.dumps({"ok": True, "connected": connected_other, "mask": 0}) + "\n")
        return 0

    # Hurtigsjekk: hvis en port allerede står som connected med gyldig EDID, trenger vi ikke skrive til vc4
    for conn in connectors:
        if _read_status(conn) == "connected" and _has_valid_edid(conn):
            _unbind_framebuffer_vtconsole()
            sys.stdout.write(json.dumps({"ok": True, "connected": True, "port": conn.name}) + "\n")
            return 0

    if not VC4_FORCE_HOTPLUG.is_file():
        for conn in connectors:
            _trigger_detect(conn)
        connected_now = any(_read_status(c) == "connected" for c in connectors)
        if connected_now:
            _unbind_framebuffer_vtconsole()
        sys.stdout.write(json.dumps({"ok": True, "connected": connected_now, "mask": 0}) + "\n")
        return 0

    # Probe alle HDMI-porter via DDC/EDID og behold kun bitene der en ekte TV svarer med EDID
    probe_mask = 0
    for conn in connectors:
        probe_mask |= _connector_bit(conn.name)
    if probe_mask == 0:
        probe_mask = 3

    try:
        VC4_FORCE_HOTPLUG.write_text(f"{probe_mask}\n", encoding="utf-8")
    except OSError as exc:
        sys.stdout.write(json.dumps({"ok": False, "error": str(exc)}) + "\n")
        return 1

    active_mask = 0
    active_ports: list[str] = []
    for conn in connectors:
        _trigger_detect(conn)
        if _has_valid_edid(conn):
            active_mask |= _connector_bit(conn.name)
            active_ports.append(conn.name)

    try:
        VC4_FORCE_HOTPLUG.write_text(f"{active_mask}\n", encoding="utf-8")
    except OSError:
        pass

    for conn in connectors:
        if not (_connector_bit(conn.name) & active_mask):
            _trigger_detect(conn)

    if active_mask:
        _unbind_framebuffer_vtconsole()

    sys.stdout.write(
        json.dumps({"ok": True, "connected": bool(active_mask), "mask": active_mask, "ports": active_ports}) + "\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
