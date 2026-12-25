#!/usr/bin/env python3
"""Trygg argv-oppstarter for UxPlay (unngår mellomromsfeil i uxplayrc, gir egen virtuell MAC og velger KMS/fakesink)."""

from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import shutil
import socket
import sys
from pathlib import Path

CONFIG_PATH = Path("/run/midio/uxplay_config.json")
STALE_RC_PATH = Path("/run/midio/uxplayrc")
PIN_RE = re.compile(r"^[0-9]{4}$")
_PHYSICAL_DRM_PREFIXES = ("HDMI", "DP", "eDP", "DVI", "VGA")


def _derive_distinct_airplay_mac() -> str:
    """Genererer stabil, lokalt administrert MAC (da:xx:xx:xx:xx:xx) så UxPlay aldri kolliderer med shairport-sync."""
    seed_str = ""
    machine_id = Path("/etc/machine-id")
    if machine_id.is_file():
        try:
            seed_str = machine_id.read_text(encoding="utf-8").strip()
        except OSError:
            pass
    if not seed_str:
        seed_str = socket.gethostname()
    digest = hashlib.sha256(f"midio-uxplay-tv:{seed_str}".encode("utf-8")).digest()
    return f"da:{digest[0]:02x}:{digest[1]:02x}:{digest[2]:02x}:{digest[3]:02x}:{digest[4]:02x}"


def _is_low_memory_board() -> bool:
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                return (int(line.split()[1]) // 1024) < 1800
    except (OSError, ValueError):
        pass
    return False


def _is_hdmi_connected() -> bool:
    drm_root = Path("/sys/class/drm")
    if not drm_root.is_dir():
        return False
    for entry in sorted(drm_root.glob("card*-*")):
        if not entry.is_dir() or "-" not in entry.name:
            continue
        _card, conn = entry.name.split("-", 1)
        if not conn.startswith(_PHYSICAL_DRM_PREFIXES):
            continue
        status_file = entry / "status"
        try:
            if status_file.read_text(encoding="utf-8").strip() == "connected":
                return True
        except OSError:
            continue
    return False


def _has_gst_waylandsink() -> bool:
    return bool(
        glob.glob("/usr/lib/*/gstreamer-1.0/libgstwaylandsink.so")
        or glob.glob("/usr/lib*/gstreamer-1.0/libgstwaylandsink.so")
    )


def _detect_active_wayland_display() -> str:
    """Oppdager aktiv Wayland-socket dersom midio-tv-kiosk (labwc/cage) kjører på samme bruker."""
    existing = (os.environ.get("WAYLAND_DISPLAY") or "").strip()
    if existing:
        return existing
    uid = os.getuid()
    for base in (os.environ.get("XDG_RUNTIME_DIR") or "", f"/run/user/{uid}", f"/tmp/midio-xdg-{uid}"):
        if not base:
            continue
        bpath = Path(base)
        if not bpath.is_dir():
            continue
        for cand in sorted(bpath.glob("wayland-*")):
            if cand.name.endswith(".lock"):
                continue
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                sock.settimeout(0.25)
                sock.connect(str(cand))
                os.environ["XDG_RUNTIME_DIR"] = str(bpath)
                os.environ["WAYLAND_DISPLAY"] = cand.name
                return cand.name
            except OSError:
                continue
            finally:
                try:
                    sock.close()
                except OSError:
                    pass
    return ""


def main() -> int:
    # Fjern eventuell eldre uxplayrc slik at UxPlay aldri leser uquotet tekstkonfigurasjon
    if STALE_RC_PATH.exists():
        try:
            STALE_RC_PATH.unlink()
        except OSError:
            pass

    uxplay_bin = shutil.which("uxplay") or "/usr/bin/uxplay"
    if not Path(uxplay_bin).is_file():
        sys.stderr.write("Fant ikke /usr/bin/uxplay\n")
        return 1

    host_default = (socket.gethostname().split(".")[0].strip() or "Midio").capitalize()
    room_name = f"{host_default} TV"
    port = 7050
    require_pin = False
    pin_code = ""

    if CONFIG_PATH.is_file():
        try:
            cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(cfg, dict):
                rname = str(cfg.get("room_name") or "").strip()[:48]
                if rname:
                    room_name = rname
                p_val = int(cfg.get("port") or 7050)
                if 1024 <= p_val <= 65535 and p_val != 7000:
                    port = p_val
                require_pin = bool(cfg.get("require_pin", False))
                cand_pin = str(cfg.get("pin_code") or "").strip()
                if PIN_RE.match(cand_pin):
                    pin_code = cand_pin
        except (OSError, ValueError):
            pass

    low_mem = _is_low_memory_board()
    out_w, out_h = (1280, 720) if low_mem else (1920, 1080)
    req_size = "1280x720@30" if low_mem else "1920x1080@60"

    vconv = ""
    use_avdec = False
    wl_disp = _detect_active_wayland_display()
    if wl_disp and _has_gst_waylandsink():
        os.environ.setdefault("GST_PLUGIN_FEATURE_RANK", "kmssink:NONE,waylandsink:MAX")
        use_avdec = True
        vconv = "videoconvert ! video/x-raw,format=BGRx"
        vsink = "waylandsink fullscreen=true"
    elif os.environ.get("DISPLAY") or wl_disp:
        vsink = "autovideosink"
    elif _is_hdmi_connected():
        if Path("/sys/module/vc4").is_dir():
            # På RPi Linux 6.12+/6.18 leverer v4l2h264dec kun DMA_DRM-buffere som videoscale ikke kan skalere.
            # Bruk FFmpeg NEON (-avdec) + oppstrøms videoscale add-borders=true med 1:1 PAR og can-scale=false på kmssink,
            # så både iPhone-portrett (886x1920) og 16:9 landskap vises stabilt og i 100 % riktige proporsjoner.
            use_avdec = True
            vconv = (
                f"videoconvert ! videoscale add-borders=true "
                f"! video/x-raw,width={out_w},height={out_h},pixel-aspect-ratio=1/1"
            )
            vsink = (
                f"videoconvert ! capsfilter caps=video/x-raw,width={out_w},height={out_h} "
                f"! kmssink driver-name=vc4 force-modesetting=true can-scale=false"
            )
        else:
            vsink = "kmssink"
    else:
        # Headless uten tilkoblet skjerm: bruk fakesink så AirPlay-økten ikke feiler på manglende DRM CRTC
        vsink = "fakesink"

    argv = [
        uxplay_bin,
        "-n",
        room_name,
        "-nh",
        "-hls",
        "-m",
        _derive_distinct_airplay_mac(),
        "-s",
        req_size,
        "-p",
        str(port),
        "-as",
        "pipewiresink",
    ]
    if use_avdec:
        argv.append("-avdec")
    if vconv:
        argv.extend(["-vc", vconv])
    argv.extend([
        "-vs",
        vsink,
        "-nofreeze",
        "-nohold",
        "-reset",
        "1",
    ])
    if require_pin and pin_code:
        argv.extend(["-pin", pin_code])

    os.execv(uxplay_bin, argv)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
