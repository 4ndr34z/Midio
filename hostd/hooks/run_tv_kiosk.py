#!/usr/bin/env python3
"""Trygg Wayland/Chromium-kioskoppstarter for Midio Interaktiv TV-app (1080p60, skalert 10-fots UI og 100 % skjult peker)."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import struct
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

_PHYSICAL_DRM_PREFIXES = ("HDMI", "DP", "eDP", "DVI", "VGA")
TARGET_URL = "http://127.0.0.1/?tv_kiosk=1"
# ChromeOS ARM64 (X11; CrOS aarch64) Google Chrome-profil:
# - Matcher 100 % den innebygde plattformsignaturen (os_name="ChromeOS", architecture_name="arm64") i /opt/WidevineCdm (libwidevinecdm0)
# - Forhindrer Netflix «Feilkode E100» på ARM64 og støttes offisielt av NRK TV, Netflix, Prime Video og Disney+
DESKTOP_CHROME_UA = (
    "Mozilla/5.0 (X11; CrOS aarch64 16181.47.0) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/156.0.0.0 Safari/537.36"
)
WINDOWS_CHROME_UA = DESKTOP_CHROME_UA
DEFAULT_EXT_DIR = Path(__file__).resolve().parent.parent / "assets" / "tv_kiosk_ext"
PULSE_LIPSYNC_C_SRC = Path(__file__).resolve().parent.parent / "assets" / "pulse_lipsync_shim.c"


def _ensure_pulse_lipsync_preload_so(
    build_dir: Path,
    c_src: Path = PULSE_LIPSYNC_C_SRC,
) -> Path | None:
    """Kompilerer lettvekts pa_stream_get_latency@PULSE_0-modul for automatisk 2,2 s leppesynk mot AirPlay 2."""
    if not c_src.is_file():
        return None
    cc_bin = shutil.which("gcc") or shutil.which("cc")
    if not cc_bin:
        return None
    try:
        build_dir.mkdir(parents=True, exist_ok=True)
        so_path = build_dir / "libmidio_pulse_lipsync.so"
        src_mtime = c_src.stat().st_mtime
        if so_path.is_file() and so_path.stat().st_size > 1024 and so_path.stat().st_mtime >= src_mtime:
            return so_path
        ver_map = build_dir / "pulse_lipsync.ver"
        ver_map.write_text(
            "PULSE_0 {\n  global:\n    pa_stream_get_latency;\n  local:\n    *;\n};\n",
            encoding="utf-8",
        )
        tmp_so = build_dir / f"libmidio_pulse_lipsync.{os.getpid()}.so"
        res = subprocess.run(
            [
                cc_bin,
                "-shared",
                "-fPIC",
                "-O2",
                "-Wall",
                f"-Wl,--version-script={ver_map}",
                str(c_src),
                "-ldl",
                "-o",
                str(tmp_so),
            ],
            capture_output=True,
            text=True,
            timeout=15.0,
            check=False,
        )
        try:
            ver_map.unlink(missing_ok=True)
        except OSError:
            pass
        if res.returncode == 0 and tmp_so.is_file() and tmp_so.stat().st_size > 1024:
            os.chmod(tmp_so, 0o755)
            tmp_so.replace(so_path)
            return so_path
        try:
            tmp_so.unlink(missing_ok=True)
        except OSError:
            pass
    except (OSError, subprocess.SubprocessError):
        return None
    return None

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


def _resolve_persistent_profile_dir(uid: int) -> Path:
    """Velger persistent Chromium-profilmappe slik at strømmeinnlogginger (NRK TV, Netflix, Prime Video, Disney+) bevares over omstart."""
    state_root = Path("/var/lib/midio")
    if state_root.is_dir() and os.access(state_root, os.W_OK):
        p = state_root / f"tv-kiosk-profile-{uid}"
        p.mkdir(parents=True, exist_ok=True)
        return p
    try:
        cfg_root = Path.home() / ".config"
        cfg_root.mkdir(parents=True, exist_ok=True)
        if os.access(cfg_root, os.W_OK):
            p = cfg_root / f"midio-tv-kiosk-profile-{uid}"
            p.mkdir(parents=True, exist_ok=True)
            return p
    except OSError:
        pass
    p = Path(f"/tmp/midio-tv-kiosk-profile-{uid}")
    p.mkdir(parents=True, exist_ok=True)
    return p


def _compute_ext_dir_digest(ext_dir: Path | None) -> str:
    """Beregner SHA-256 over alle filer i TV-utvidelsen slik at MV3 Service Worker alltid lastes ferskt ved oppdatering."""
    if ext_dir is None or not ext_dir.is_dir():
        return ""
    h = hashlib.sha256()
    try:
        for p in sorted(ext_dir.iterdir(), key=lambda x: x.name):
            if p.is_file():
                h.update(p.name.encode("utf-8"))
                h.update(b"\0")
                h.update(p.read_bytes())
                h.update(b"\0")
    except OSError:
        return ""
    return h.hexdigest()


def _prepare_clean_chromium_profile(
    profile_dir: Path,
    widevine_dir: Path = Path("/opt/WidevineCdm"),
    ext_dir: Path | None = DEFAULT_EXT_DIR,
) -> None:
    """Sikrer Widevine DRM, lydfri gjenoppretting og 100 % deaktivert passordboble uten å slette strømmecookies."""
    default_dir = profile_dir / "Default"
    default_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(profile_dir, 0o700)
    except OSError:
        pass

    # Registrer Raspberry Pi Widevine L3 CDM (/opt/WidevineCdm) i profilen slik at EME/DRM aktiveres umiddelbart ved oppstart
    if (widevine_dir / "manifest.json").is_file():
        wv_hint_dir = profile_dir / "WidevineCdm"
        try:
            wv_hint_dir.mkdir(parents=True, exist_ok=True)
            (wv_hint_dir / "latest-component-updated-widevine-cdm").write_text(
                json.dumps({"Path": str(widevine_dir)}),
                encoding="utf-8",
            )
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
    content_settings = profile_sec.get("default_content_setting_values")
    if not isinstance(content_settings, dict):
        content_settings = {}
    # Tillat varsler, DRM, lyd, lokasjon og lagringstilgang automatisk uten sprettopp-dialoger på TV
    content_settings["notifications"] = 1
    content_settings["protected_media_identifier"] = 1
    content_settings["sound"] = 1
    content_settings["geolocation"] = 1
    content_settings["cookies"] = 1
    content_settings["popups"] = 1
    content_settings["clipboard"] = 1
    content_settings["local_fonts"] = 1
    content_settings["window_placement"] = 1
    content_settings["storage_access"] = 1
    profile_sec["default_content_setting_values"] = content_settings
    prefs["profile"] = profile_sec

    webkit_sec = prefs.get("webkit")
    if not isinstance(webkit_sec, dict):
        webkit_sec = {}
    webprefs_sec = webkit_sec.get("webprefs")
    if not isinstance(webprefs_sec, dict):
        webprefs_sec = {}
    webprefs_sec["encrypted_media_enabled"] = True
    webkit_sec["webprefs"] = webprefs_sec
    prefs["webkit"] = webkit_sec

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

    # Hvis TV-utvidelsen (background.js / streaming_hud.js / manifest.json) er oppdatert på disk:
    # tøm utvidelsens MV3 Service Worker-registrering og ScriptCache (uten å røre Cookies/Local Storage for Netflix-innlogging!)
    ext_digest = _compute_ext_dir_digest(ext_dir)
    ext_marker = profile_dir / ".midio_ext_sha256"
    prev_digest = ""
    if ext_marker.is_file():
        try:
            prev_digest = ext_marker.read_text(encoding="utf-8").strip()
        except OSError:
            prev_digest = ""
    if ext_digest and ext_digest != prev_digest:
        ext_sec = prefs.get("extensions")
        if isinstance(ext_sec, dict):
            ext_settings = ext_sec.get("settings")
            if isinstance(ext_settings, dict):
                stale_eids = [
                    _eid
                    for _eid, einfo in ext_settings.items()
                    if isinstance(einfo, dict) and "tv_kiosk_ext" in str(einfo.get("path") or "")
                ]
                for _eid in stale_eids:
                    ext_settings.pop(_eid, None)
        sw_dir = default_dir / "Service Worker"
        if sw_dir.is_dir():
            shutil.rmtree(sw_dir, ignore_errors=True)
        try:
            ext_marker.write_text(ext_digest + "\n", encoding="utf-8")
        except OSError:
            pass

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

    # Engangsopprydding av lokalt mellomlagret DRM/ESN-tilstand (beholder Cookies/innlogging!) ved overgang til ChromeOS ARM64 Widevine-profil
    ua_mig_marker = profile_dir / ".midio_drm_ua_v3"
    if not ua_mig_marker.is_file():
        for stale_sub in ("Local Storage", "Session Storage", "IndexedDB", "Service Worker"):
            sp = default_dir / stale_sub
            if sp.is_dir():
                shutil.rmtree(sp, ignore_errors=True)
        try:
            ua_mig_marker.write_text("cros_aarch64_chrome_156\n", encoding="utf-8")
        except OSError:
            pass


def _build_chromium_argv(
    chromium_bin: str,
    profile_dir: Path,
    cache_dir: Path,
    scale_factor: str = "1.0",
    ext_dir: Path | None = DEFAULT_EXT_DIR,
) -> list[str]:
    """Bygger Chromium-oppstartsargumenter med PipeWire-lyd, Widevine DRM, Desktop Google Chrome UA og TV-fjernkontrollutvidelse."""
    argv = [
        chromium_bin,
        "--ozone-platform=wayland",
        "--enable-features=UseOzonePlatform,CanvasOopRasterization",
        "--ignore-gpu-blocklist",
        "--enable-gpu-rasterization",
        "--enable-zero-copy",
        "--disable-smooth-scrolling",
        f"--force-device-scale-factor={scale_factor}",
        f"--user-agent={WINDOWS_CHROME_UA}",
        "--lang=nb",
        "--kiosk",
        f"--app={TARGET_URL}",
        "--autoplay-policy=no-user-gesture-required",
        "--audio-buffer-size=2048",
        "--no-first-run",
        "--no-default-browser-check",
        "--noerrdialogs",
        "--deny-permission-prompts",
        "--disable-infobars",
        "--disable-session-crashed-bubble",
        "--disable-save-password-bubble",
        "--disable-restore-session-state",
        "--disable-translate",
        "--disable-features=Translate,OptimizationHints,MediaRouter,DialMediaRouteProvider,PasswordManagerOnboarding,PasswordLeakDetection,AutofillServerCommunication",
        "--disable-background-networking",
        "--disable-sync",
        "--check-for-update-interval=31536000",
        "--password-store=basic",
        f"--user-data-dir={profile_dir}",
        f"--disk-cache-dir={cache_dir}",
        "--disk-cache-size=67108864",
    ]
    if ext_dir is not None and (ext_dir / "manifest.json").is_file():
        argv.append("--silent-debugger-extension-api")
        argv.append(f"--load-extension={ext_dir}")
    return argv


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
            rlist, _, _ = select.select([nl_sock], [], [])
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
            time.sleep(180.0)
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

    profile_dir = _resolve_persistent_profile_dir(uid)
    cache_dir = Path(f"/tmp/midio-tv-kiosk-cache-{uid}")
    cache_dir.mkdir(parents=True, exist_ok=True)
    _prepare_clean_chromium_profile(profile_dir)
    preload_so = _ensure_pulse_lipsync_preload_so(profile_dir)

    _wait_for_local_web(timeout_sec=16.0)

    # 1.0x native 1080p60-skalering gir oversiktlig høy-oppløst TV-GUI med plass til mange kort ved silkemyk 60 FPS
    scale_factor = "1.0"
    chromium_argv = _build_chromium_argv(
        chromium_bin=chromium_bin,
        profile_dir=profile_dir,
        cache_dir=cache_dir,
        scale_factor=scale_factor,
        ext_dir=DEFAULT_EXT_DIR,
    )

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
        preload_line = f"export LD_PRELOAD={shlex.quote(str(preload_so))}\n" if preload_so else ""
        launcher_sh.write_text(
            f"#!/bin/sh\n/usr/bin/python3 {shlex.quote(str(mode_script))} >/dev/null 2>&1\n/usr/bin/python3 {shlex.quote(str(mode_script))} --watch >/dev/null 2>&1 &\nexport PULSE_LATENCY_MSEC=80\n{preload_line}exec {quoted_cmd}\n",
            encoding="utf-8",
        )
        os.chmod(launcher_sh, 0o700)
        os.execv(labwc_bin, [labwc_bin, "-C", str(labwc_dir), "-S", str(launcher_sh)])
        return 0

    assert cage_bin is not None
    os.environ["PULSE_LATENCY_MSEC"] = "80"
    if preload_so:
        os.environ["LD_PRELOAD"] = str(preload_so)
    os.execv(cage_bin, [cage_bin, "-d", "-s", "--", *chromium_argv])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
