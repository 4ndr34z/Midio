#!/usr/bin/env python3
"""Trygg Wayland/Chromium-kioskoppstarter for Midio Interaktiv TV-app (1080p60/720p60 på HDMI uten lydkonflikt)."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
import time
import urllib.request
from pathlib import Path

_PHYSICAL_DRM_PREFIXES = ("HDMI", "DP", "eDP", "DVI", "VGA")
TARGET_URL = "http://127.0.0.1/?tv_kiosk=1"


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


def _wait_for_local_web(timeout_sec: float = 18.0) -> None:
    """Venter kort på at lokal Nginx/web-tjener svarer på 127.0.0.1 før kiosken åpner skjermen."""
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen("http://127.0.0.1/healthz", timeout=1.5) as resp:
                if 200 <= resp.status < 500:
                    return
        except Exception:
            pass
        time.sleep(0.45)


def _prepare_clean_chromium_profile(profile_dir: Path) -> None:
    """Sikrer at Chromium aldri viser krasj-/gjenopprettingsbobler etter strømbrudd eller DRM-bytte."""
    default_dir = profile_dir / "Default"
    default_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(profile_dir, 0o700)
    except OSError:
        pass

    prefs_path = default_dir / "Preferences"
    prefs: dict[str, object] = {}
    if prefs_path.is_file():
        try:
            loaded = json.loads(prefs_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                prefs = loaded
        except (OSError, ValueError):
            prefs = {}

    profile_sec = prefs.get("profile")
    if not isinstance(profile_sec, dict):
        profile_sec = {}
    profile_sec["exit_type"] = "Normal"
    profile_sec["exited_cleanly"] = True
    prefs["profile"] = profile_sec
    prefs["translate"] = {"enabled": False}
    prefs["browser"] = {"has_seen_welcome_page": True, "check_default_browser": False}

    try:
        prefs_path.write_text(json.dumps(prefs, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass

    for lock_name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        lp = profile_dir / lock_name
        if lp.exists() or lp.is_symlink():
            try:
                lp.unlink()
            except OSError:
                pass


def main() -> int:
    if not _is_hdmi_connected():
        sys.stderr.write("Ingen tilkoblet HDMI-skjerm oppdaget – starter ikke TV-kiosk.\n")
        return 0

    chromium_bin = shutil.which("chromium") or shutil.which("chromium-browser")
    if not chromium_bin:
        sys.stderr.write("Fant ikke chromium eller chromium-browser.\n")
        return 1

    labwc_bin = shutil.which("labwc")
    cage_bin = shutil.which("cage")
    if not labwc_bin and not cage_bin:
        sys.stderr.write("Fant verken labwc eller cage Wayland-kompositør.\n")
        return 1

    uid = os.getuid()
    xdg_dir = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{uid}")
    if not xdg_dir.is_dir():
        xdg_dir = Path(f"/tmp/midio-xdg-{uid}")
        xdg_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(xdg_dir, 0o700)
    os.environ["XDG_RUNTIME_DIR"] = str(xdg_dir)

    # Kritisk på Raspberry Pi uten fysisk USB-mus/tastatur (kun HDMI-CEC):
    os.environ.setdefault("WLR_LIBINPUT_NO_DEVICES", "1")
    os.environ.setdefault("XKB_DEFAULT_LAYOUT", "no")
    os.environ.setdefault("LANGUAGE", "nb_NO:nb:no")
    os.environ.setdefault("NO_AT_BRIDGE", "1")

    profile_dir = Path(f"/tmp/midio-tv-kiosk-profile-{uid}")
    cache_dir = Path(f"/tmp/midio-tv-kiosk-cache-{uid}")
    cache_dir.mkdir(parents=True, exist_ok=True)
    _prepare_clean_chromium_profile(profile_dir)

    _wait_for_local_web(timeout_sec=16.0)

    chromium_argv = [
        chromium_bin,
        "--ozone-platform=wayland",
        "--enable-features=UseOzonePlatform,VaapiVideoDecodeLinuxGL",
        "--lang=nb",
        "--kiosk",
        f"--app={TARGET_URL}",
        "--mute-audio",
        "--autoplay-policy=no-user-gesture-required",
        "--no-first-run",
        "--no-default-browser-check",
        "--noerrdialogs",
        "--disable-infobars",
        "--disable-session-crashed-bubble",
        "--disable-restore-session-state",
        "--disable-translate",
        "--disable-features=Translate,OptimizationHints,MediaRouter,DialMediaRouteProvider",
        "--disable-background-networking",
        "--disable-sync",
        "--disable-component-update",
        "--check-for-update-interval=31536000",
        "--password-store=basic",
        f"--user-data-dir={profile_dir}",
        f"--disk-cache-dir={cache_dir}",
        "--disk-cache-size=33554432",
    ]

    if labwc_bin:
        labwc_dir = Path(f"/tmp/midio-tv-labwc-{uid}")
        labwc_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(labwc_dir, 0o700)
        rc_xml = """<?xml version="1.0"?>
<labwc_config>
  <core>
    <decoration>server</decoration>
  </core>
  <windowRules>
    <windowRule identifier="*">
      <serverDecoration>no</serverDecoration>
    </windowRule>
  </windowRules>
</labwc_config>
"""
        (labwc_dir / "rc.xml").write_text(rc_xml, encoding="utf-8")
        launcher_sh = labwc_dir / "launch_browser.sh"
        quoted_cmd = " ".join(shlex.quote(arg) for arg in chromium_argv)
        launcher_sh.write_text(f"#!/bin/sh\nexec {quoted_cmd}\n", encoding="utf-8")
        os.chmod(launcher_sh, 0o700)
        os.execv(labwc_bin, [labwc_bin, "-C", str(labwc_dir), "-S", str(launcher_sh)])
        return 0

    assert cage_bin is not None
    os.execv(cage_bin, [cage_bin, "-d", "-s", "--", *chromium_argv])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
