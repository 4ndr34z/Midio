#!/usr/bin/env python3
"""Trygg Wayland/Chromium-kioskoppstarter for Midio Interaktiv TV-app (1080p60, skalert 10-fots UI og 100 % skjult peker)."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import struct
import sys
import time
import urllib.request
from pathlib import Path

_PHYSICAL_DRM_PREFIXES = ("HDMI", "DP", "eDP", "DVI", "VGA")
TARGET_URL = "http://127.0.0.1/?tv_kiosk=1"

_CURSOR_ALIASES = (
    "default",
    "left_ptr",
    "arrow",
    "top_left_arrow",
    "right_ptr",
    "hand",
    "hand1",
    "hand2",
    "pointer",
    "pointing_hand",
    "xterm",
    "ibeam",
    "text",
    "watch",
    "wait",
    "progress",
    "left_ptr_watch",
    "cross",
    "crosshair",
    "grab",
    "grabbing",
    "fleur",
    "move",
    "not-allowed",
    "pirate",
    "question_arrow",
)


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


def _wait_for_local_web(timeout_sec: float = 18.0) -> None:
    """Venter kort på at både lokal Nginx/web-tjener og midio-hostd IPC-socket er klare før kiosken åpner skjermen."""
    deadline = time.monotonic() + timeout_sec
    hostd_sock = Path("/run/midio/hostd.sock")
    web_ok = False
    while time.monotonic() < deadline:
        if not web_ok:
            try:
                with urllib.request.urlopen("http://127.0.0.1/healthz", timeout=1.5) as resp:
                    if 200 <= resp.status < 500:
                        web_ok = True
            except Exception:
                pass
        if web_ok and hostd_sock.exists():
            return
        time.sleep(0.35)


def _build_transparent_1x1_xcursor_bytes() -> bytes:
    """Bygger en gyldig 1x1 100 % gjennomsiktig Xcursor-binærfil (ARGB 0x00000000) så Wayland-pekeren er helt usynlig."""
    file_header = struct.pack("<4sIII", b"Xcur", 16, 0x00010000, 1)
    toc_entry = struct.pack("<III", 0xFFFD0002, 1, 28)
    img_chunk = struct.pack("<IIIIIIIIII", 36, 0xFFFD0002, 1, 1, 1, 1, 0, 0, 0, 0x00000000)
    return file_header + toc_entry + img_chunk


def _prepare_invisible_xcursor_theme(base_dir: Path) -> str:
    """Oppretter XCursor-temaet 'midio-invisible' i base_dir og returnerer temanavnet."""
    theme_name = "midio-invisible"
    cursors_dir = base_dir / theme_name / "cursors"
    cursors_dir.mkdir(parents=True, exist_ok=True)
    index_theme = base_dir / theme_name / "index.theme"
    index_theme.write_text(
        "[Icon Theme]\nName=midio-invisible\nComment=Transparent 1x1 TV Kiosk Cursor\n",
        encoding="utf-8",
    )
    raw_cursor = _build_transparent_1x1_xcursor_bytes()
    base_file = cursors_dir / "default"
    base_file.write_bytes(raw_cursor)
    for alias in _CURSOR_ALIASES:
        if alias == "default":
            continue
        target = cursors_dir / alias
        if not target.exists() and not target.is_symlink():
            try:
                target.symlink_to("default")
            except OSError:
                target.write_bytes(raw_cursor)
    return theme_name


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

    # Deaktiver Chromiums passordlagring («Save password?»), autoinnlogging og skjemautfylling 100 % i TV-kiosk
    prefs["credentials_enable_service"] = False
    prefs["credentials_enable_autosignin"] = False
    pm_sec = prefs.get("password_manager")
    if not isinstance(pm_sec, dict):
        pm_sec = {}
    pm_sec["passwords_leak_detection_enabled"] = False
    prefs["password_manager"] = pm_sec

    af_sec = prefs.get("autofill")
    if not isinstance(af_sec, dict):
        af_sec = {}
    af_sec["profile_enabled"] = False
    af_sec["credit_card_enabled"] = False
    af_sec["iban_enabled"] = False
    prefs["autofill"] = af_sec

    try:
        prefs_path.write_text(json.dumps(prefs, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass

    for cred_file in ("Login Data", "Login Data-journal", "Login Data For Account", "Login Data For Account-journal"):
        cp = default_dir / cred_file
        if cp.exists() or cp.is_symlink():
            try:
                cp.unlink()
            except OSError:
                pass

    for lock_name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        lp = profile_dir / lock_name
        if lp.exists() or lp.is_symlink():
            try:
                lp.unlink()
            except OSError:
                pass


def _write_wlr_mode_lock_script(labwc_dir: Path, low_mem: bool) -> Path:
    """Skriver hjelpeskript som låser 4K-TV-er til silkemyk 1920x1080@60Hz (også etter HDMI-CEC hvile/vekking)."""
    target_res = "1280x720" if low_mem else "1920x1080"
    script_path = labwc_dir / "lock_1080p60.py"
    script_code = f"""#!/usr/bin/env python3
import os, re, select, shutil, socket, subprocess, sys, time

wlr = shutil.which("wlr-randr")
if not wlr:
    raise SystemExit(0)

target_res = {target_res!r}


def apply_mode_once() -> bool:
    res = None
    for _ in range(12):
        res = subprocess.run([wlr], capture_output=True, text=True, timeout=3.0, check=False)
        if res.returncode == 0 and res.stdout.strip():
            break
        time.sleep(0.25)
    if not res or res.returncode != 0 or not res.stdout.strip():
        return False

    cur_out = ""
    modes_by_out = {{}}
    current_by_out = {{}}
    for line in (res.stdout or "").splitlines():
        if line and not line[0].isspace():
            cur_out = line.split()[0].strip()
            modes_by_out.setdefault(cur_out, [])
        elif cur_out:
            m = re.search(r"(\\d+x\\d+)\\s+px,\\s+([0-9.]+)\\s+Hz(.*)", line)
            if m:
                res_s, hz_s, tail = m.group(1), m.group(2), m.group(3) or ""
                hz_f = float(hz_s)
                modes_by_out[cur_out].append((res_s, hz_f, hz_s))
                if "current" in tail:
                    current_by_out[cur_out] = (res_s, hz_f)

    changed = False
    for out_name, modes in modes_by_out.items():
        cur_pair = current_by_out.get(out_name)
        if cur_pair and cur_pair[0] == target_res and 49.0 <= cur_pair[1] <= 61.0:
            continue
        matching = [(hz_f, hz_s) for (res_s, hz_f, hz_s) in modes if res_s == target_res and 49.0 <= hz_f <= 61.0]
        if not matching:
            matching = [(hz_f, hz_s) for (res_s, hz_f, hz_s) in modes if res_s == target_res]
        if matching:
            _best_hz_f, best_hz_s = sorted(matching, key=lambda pair: abs(pair[0] - 60.0))[0]
            r1 = subprocess.run(
                [wlr, "--output", out_name, "--mode", f"{{target_res}}@{{best_hz_s}}Hz"],
                capture_output=True,
                timeout=3.0,
                check=False,
            )
            if r1.returncode != 0:
                subprocess.run(
                    [wlr, "--output", out_name, "--mode", target_res],
                    capture_output=True,
                    timeout=3.0,
                    check=False,
                )
            changed = True
    return changed


apply_mode_once()

if "--watch" in sys.argv:
    # Null-CPU kjerne-netlink vakt som re-låser 1080p@60Hz med en gang TV-en vekkes fra HDMI-CEC standby
    nl_sock = None
    try:
        nl_sock = socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM, 15)
        nl_sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
        nl_sock.bind((0, 1))
        nl_sock.setblocking(False)
    except OSError:
        nl_sock = None

    while True:
        if nl_sock is not None:
            rlist, _, _ = select.select([nl_sock], [], [], 30.0)
            if rlist:
                hotplug = False
                while True:
                    try:
                        pkt = nl_sock.recv(16384)
                    except OSError:
                        break
                    txt = pkt.decode("utf-8", "ignore").lower()
                    if "drm" in txt or "hdmi" in txt or "hotplug" in txt:
                        hotplug = True
                if hotplug:
                    time.sleep(0.45)
                    apply_mode_once()
                    time.sleep(1.2)
                    apply_mode_once()
            else:
                apply_mode_once()
        else:
            time.sleep(20.0)
            apply_mode_once()
"""
    script_path.write_text(script_code, encoding="utf-8")
    os.chmod(script_path, 0o700)
    return script_path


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
    low_mem = _is_low_memory_board()
    xdg_dir = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{uid}")
    if not xdg_dir.is_dir():
        xdg_dir = Path(f"/tmp/midio-xdg-{uid}")
        xdg_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(xdg_dir, 0o700)
    os.environ["XDG_RUNTIME_DIR"] = str(xdg_dir)

    # 100 % usynlig Wayland/XCursor-musepeker på TV-skjermen fra første millisekund:
    cursor_base = Path(f"/tmp/midio-tv-cursors-{uid}")
    cursor_theme = _prepare_invisible_xcursor_theme(cursor_base)
    os.environ["XCURSOR_PATH"] = str(cursor_base)
    os.environ["XCURSOR_THEME"] = cursor_theme
    os.environ["XCURSOR_SIZE"] = "1"

    os.environ.setdefault("WLR_LIBINPUT_NO_DEVICES", "1")
    os.environ.setdefault("XKB_DEFAULT_LAYOUT", "no")
    os.environ.setdefault("LANGUAGE", "nb_NO:nb:no")
    os.environ.setdefault("NO_AT_BRIDGE", "1")

    profile_dir = Path(f"/tmp/midio-tv-kiosk-profile-{uid}")
    cache_dir = Path(f"/tmp/midio-tv-kiosk-cache-{uid}")
    cache_dir.mkdir(parents=True, exist_ok=True)
    _prepare_clean_chromium_profile(profile_dir)

    _wait_for_local_web(timeout_sec=16.0)

    # 1.0x native 1080p60-skalering gir oversiktlig høy-oppløst TV-GUI med plass til mange kort ved silkemyk 60 FPS
    scale_factor = "1.0"

    chromium_argv = [
        chromium_bin,
        "--ozone-platform=wayland",
        "--enable-features=UseOzonePlatform,VaapiVideoDecodeLinuxGL,CanvasOopRasterization",
        "--ignore-gpu-blocklist",
        "--enable-gpu-rasterization",
        "--enable-zero-copy",
        "--disable-smooth-scrolling",
        f"--force-device-scale-factor={scale_factor}",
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
        "--disable-save-password-bubble",
        "--disable-restore-session-state",
        "--disable-translate",
        "--disable-features=Translate,OptimizationHints,MediaRouter,DialMediaRouteProvider,PasswordManagerOnboarding,PasswordLeakDetection,AutofillServerCommunication",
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
        rc_xml = f"""<?xml version="1.0"?>
<labwc_config>
  <core>
    <decoration>server</decoration>
  </core>
  <theme>
    <cursorTheme>{cursor_theme}</cursorTheme>
    <cursorSize>1</cursorSize>
  </theme>
  <windowRules>
    <windowRule identifier="*">
      <serverDecoration>no</serverDecoration>
    </windowRule>
  </windowRules>
</labwc_config>
"""
        (labwc_dir / "rc.xml").write_text(rc_xml, encoding="utf-8")
        mode_script = _write_wlr_mode_lock_script(labwc_dir, low_mem=low_mem)
        launcher_sh = labwc_dir / "launch_browser.sh"
        quoted_cmd = " ".join(shlex.quote(arg) for arg in chromium_argv)
        launcher_sh.write_text(
            f"#!/bin/sh\n/usr/bin/python3 {shlex.quote(str(mode_script))} >/dev/null 2>&1\n/usr/bin/python3 {shlex.quote(str(mode_script))} --watch >/dev/null 2>&1 &\nexec {quoted_cmd}\n",
            encoding="utf-8",
        )
        os.chmod(launcher_sh, 0o700)
        os.execv(labwc_bin, [labwc_bin, "-C", str(labwc_dir), "-S", str(launcher_sh)])
        return 0

    assert cage_bin is not None
    os.execv(cage_bin, [cage_bin, "-d", "-s", "--", *chromium_argv])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
