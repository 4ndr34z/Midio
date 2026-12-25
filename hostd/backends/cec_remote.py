"""HDMI-CEC TV-fjernkontroll inn (cec-follower + Linux rc_core evdev) med visuell kanalstripe på TV."""

from __future__ import annotations

import fcntl
import logging
import os
import queue
import re
import select
import shutil
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger("midio.cec_remote")

# Matcher linjer fra `cec-follower -m` / `cec-ctl -W` som:
#   Received from TV to Playback Device 1 (0 to 4): USER_CONTROL_PRESSED (0x44):
#     ui-cmd: right (0x04)
_UI_CMD_RE = re.compile(
    r"(?:ui-cmd|ui\s+command):\s*([a-z0-9_ -]+?)\s*(?:\((0x[0-9a-fA-F]+)\))?\s*$",
    re.IGNORECASE,
)
_PHYS_ADDR_RE = re.compile(r"Physical Address\s*:\s*([0-9a-fA-F]\.[0-9a-fA-F]\.[0-9a-fA-F]\.[0-9a-fA-F])")
_STREAM_PATH_RE = re.compile(
    r"(?:SET_STREAM_PATH|ROUTING_CHANGE|ACTIVE_SOURCE).*?phys-addr:\s*([0-9a-fA-F.]+)",
    re.IGNORECASE,
)

_KEY_ALIASES: dict[str, str] = {
    "select": "select",
    "enter": "select",
    "ok": "select",
    "0x00": "select",
    "up": "up",
    "0x01": "up",
    "down": "down",
    "0x02": "down",
    "left": "left",
    "0x03": "left",
    "right": "right",
    "0x04": "right",
    "root-menu": "select",
    "contents-menu": "up",
    "exit": "back",
    "back": "back",
    "clear": "back",
    "0x0d": "back",
    "channel-up": "channel_up",
    "0x30": "channel_up",
    "channel-down": "channel_down",
    "0x31": "channel_down",
    "volume-up": "volume_up",
    "0x41": "volume_up",
    "volume-down": "volume_down",
    "0x42": "volume_down",
    "mute": "mute",
    "mute-function": "mute",
    "restore-volume-function": "mute",
    "0x43": "mute",
    "play": "play",
    "0x44": "play",
    "stop": "stop",
    "0x45": "stop",
    "pause": "pause",
    "pause-play": "play_pause",
    "pause-play-function": "play_pause",
    "0x46": "pause",
    "fast-forward": "forward",
    "0x49": "forward",
    "rewind": "rewind",
    "0x48": "rewind",
    "forward": "next",
    "0x4b": "next",
    "backward": "prev",
    "0x4c": "prev",
    "eject": "eject",
    "0x4a": "eject",
    "f1-blue": "f_blue",
    "blue": "f_blue",
    "0x71": "f_blue",
    "f2-red": "f_red",
    "red": "f_red",
    "0x72": "f_red",
    "f3-green": "f_green",
    "green": "f_green",
    "0x73": "f_green",
    "f4-yellow": "f_yellow",
    "yellow": "f_yellow",
    "0x74": "f_yellow",
    "number-0": "num_0",
    "number-0-or-number-10": "num_0",
    "0": "num_0",
    "0x20": "num_0",
    "number-1": "num_1",
    "1": "num_1",
    "0x21": "num_1",
    "number-2": "num_2",
    "2": "num_2",
    "0x22": "num_2",
    "number-3": "num_3",
    "3": "num_3",
    "0x23": "num_3",
    "number-4": "num_4",
    "4": "num_4",
    "0x24": "num_4",
    "number-5": "num_5",
    "5": "num_5",
    "0x25": "num_5",
    "number-6": "num_6",
    "6": "num_6",
    "0x26": "num_6",
    "number-7": "num_7",
    "7": "num_7",
    "0x27": "num_7",
    "number-8": "num_8",
    "8": "num_8",
    "0x28": "num_8",
    "number-9": "num_9",
    "9": "num_9",
    "0x29": "num_9",
}

# Linux input-event-codes.h (EV_KEY = 0x01) fra kjerne-driveren vc4_hdmi (rc_core CEC passthrough)
_EV_KEY = 0x01
_EVDEV_KEY_MAP: dict[int, str] = {
    2: "num_1",          # KEY_1
    3: "num_2",          # KEY_2
    4: "num_3",          # KEY_3
    5: "num_4",          # KEY_4
    6: "num_5",          # KEY_5
    7: "num_6",          # KEY_6
    8: "num_7",          # KEY_7
    9: "num_8",          # KEY_8
    10: "num_9",         # KEY_9
    11: "num_0",         # KEY_0
    28: "select",        # KEY_ENTER
    71: "num_7",         # KEY_KP7
    72: "num_8",         # KEY_KP8
    73: "num_9",         # KEY_KP9
    75: "num_4",         # KEY_KP4
    76: "num_5",         # KEY_KP5
    77: "num_6",         # KEY_KP6
    79: "num_1",         # KEY_KP1
    80: "num_2",         # KEY_KP2
    81: "num_3",         # KEY_KP3
    82: "num_0",         # KEY_KP0
    96: "select",        # KEY_KPENTER
    352: "select",       # KEY_OK
    353: "select",       # KEY_SELECT
    103: "up",           # KEY_UP
    108: "down",         # KEY_DOWN
    105: "left",         # KEY_LEFT
    106: "right",        # KEY_RIGHT
    1: "back",           # KEY_ESC
    158: "back",         # KEY_BACK
    174: "back",         # KEY_EXIT
    139: "up",           # KEY_MENU -> åpner kanalstripen
    357: "up",           # KEY_OPTION
    402: "channel_up",   # KEY_CHANNELUP
    403: "channel_down", # KEY_CHANNELDOWN
    104: "channel_up",   # KEY_PAGEUP
    109: "channel_down", # KEY_PAGEDOWN
    115: "volume_up",    # KEY_VOLUMEUP
    114: "volume_down",  # KEY_VOLUMEDOWN
    113: "mute",         # KEY_MUTE
    207: "play",         # KEY_PLAY
    119: "pause",        # KEY_PAUSE
    164: "play_pause",   # KEY_PLAYPAUSE
    128: "stop",         # KEY_STOP
    166: "stop",         # KEY_STOPCD
    161: "eject",        # KEY_EJECTCD
    162: "eject",        # KEY_EJECTCLOSECD
    163: "next",         # KEY_NEXTSONG
    165: "prev",         # KEY_PREVIOUSSONG
    208: "forward",      # KEY_FASTFORWARD
    168: "rewind",       # KEY_REWIND
    398: "f_red",        # KEY_RED
    399: "f_green",      # KEY_GREEN
    400: "f_yellow",     # KEY_YELLOW
    401: "f_blue",       # KEY_BLUE
    512: "num_0",        # KEY_NUMERIC_0
    513: "num_1",        # KEY_NUMERIC_1
    514: "num_2",        # KEY_NUMERIC_2
    515: "num_3",        # KEY_NUMERIC_3
    516: "num_4",        # KEY_NUMERIC_4
    517: "num_5",        # KEY_NUMERIC_5
    518: "num_6",        # KEY_NUMERIC_6
    519: "num_7",        # KEY_NUMERIC_7
    520: "num_8",        # KEY_NUMERIC_8
    521: "num_9",        # KEY_NUMERIC_9
}
_INPUT_EVENT_STRUCT = struct.Struct("llHHi")
# Linux input.h EVIOCGRAB (_IOW('E', 0x90, int)) – gir midio-hostd eksklusiv tilgang til
# vc4-hdmi CEC rc_core-enheter slik at Wayland/labwc aldri mottar dupliserte piltast-hendelser,
# mens fysiske USB/Bluetooth-tastaturer på andre /dev/input/event*-noder fungerer helt normalt.
_EVIOCGRAB = 0x40044590


def parse_cec_monitor_key(line: str) -> str | None:
    """Trekker ut normalisert fjernkontrolltast fra en cec-follower / cec-ctl meldingslinje."""
    m = _UI_CMD_RE.search(line or "")
    if not m:
        return None
    name = re.sub(r"\s+", "-", (m.group(1) or "").strip().lower())
    code = (m.group(2) or "").strip().lower()
    return _KEY_ALIASES.get(name) or _KEY_ALIASES.get(code)


def probe_active_cec_adapter() -> tuple[str, str]:
    """Finner aktiv HDMI-CEC-port (/dev/cec0 eller /dev/cec1) som faktisk er koblet til TV (PA != f.f.f.f)."""
    cec_bin = shutil.which("cec-ctl")
    candidates = [c for c in ("/dev/cec0", "/dev/cec1") if Path(c).exists()]
    if not candidates:
        return "", "f.f.f.f"
    if not cec_bin:
        return candidates[0], "f.f.f.f"

    fallback_dev = candidates[0]
    for cand in candidates:
        try:
            res = subprocess.run(
                [cec_bin, "-d", cand],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            m = _PHYS_ADDR_RE.search(res.stdout or "")
            if m:
                pa = m.group(1).lower()
                if pa != "f.f.f.f":
                    return cand, pa
        except (OSError, subprocess.SubprocessError):
            continue
    return fallback_dev, "f.f.f.f"


def _find_hdmi_cec_evdev_paths() -> list[str]:
    """Finner Linux rc_core input-enheter for vc4-hdmi (/dev/input/event*) som pi-brukeren kan lese direkte."""
    found: list[str] = []
    sys_base = Path("/sys/class/input")
    if not sys_base.is_dir():
        return found
    for ev_dir in sorted(sys_base.glob("event*")):
        name_file = ev_dir / "device" / "name"
        try:
            dev_name = name_file.read_text(encoding="utf-8", errors="ignore").strip().lower()
        except OSError:
            continue
        if "jack" in dev_name or "keyboard" in dev_name or "mouse" in dev_name:
            continue
        if "vc4-hdmi" in dev_name or "cec" in dev_name or dev_name.startswith("hdmi"):
            dev_node = Path("/dev/input") / ev_dir.name
            if dev_node.exists() and os.access(dev_node, os.R_OK):
                found.append(str(dev_node))
    return found


class CecRemoteListener:
    """Lytter hendelsesdrevet på HDMI-CEC fjernkontroll via `cec-follower` (ikke-root) + kjerne `rc_core` evdev."""

    def __init__(
        self,
        on_remote_key: Callable[[str], None],
        is_simulator: bool = False,
        osd_name: str = "Midio",
    ) -> None:
        self.on_remote_key = on_remote_key
        self.is_simulator = is_simulator
        clean_osd = re.sub(r"[^A-Za-z0-9 _.-]", "", (osd_name or "Midio")).strip()[:14] or "Midio"
        self.osd_name = clean_osd
        self._enabled = True
        self._volume_sync_enabled = False
        self._stop_event = threading.Event()
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.RLock()
        self._active_dev = "/dev/cec0" if is_simulator else ""
        self._phys_addr = "1.0.0.0" if is_simulator else "f.f.f.f"
        self._evdev_nodes: list[str] = []
        self._last_key = ""
        self._last_key_ts = 0.0
        self._source_key_ts: dict[tuple[str, str], float] = {}
        self._cross_twin_pending: dict[str, tuple[str, int, float]] = {}
        self._evdev_pressed_since: dict[str, float] = {}
        self._evdev_last_repeat_ts: dict[str, float] = {}
        self._events_received = 0
        self._dispatch_queue: queue.Queue[str] = queue.Queue(maxsize=48)

        self._dispatch_thread = threading.Thread(target=self._dispatch_worker_loop, name="midio-cec-dispatch", daemon=True)
        self._dispatch_thread.start()
        self._thread = threading.Thread(target=self._follower_loop, name="midio-cec-follower", daemon=True)
        self._evdev_thread = threading.Thread(target=self._evdev_loop, name="midio-cec-evdev", daemon=True)
        if not self.is_simulator:
            self._thread.start()
            self._evdev_thread.start()

    @staticmethod
    def _find_cec_device() -> str:
        dev, _pa = probe_active_cec_adapter()
        return dev

    def is_supported(self) -> bool:
        if self.is_simulator:
            return True
        return bool(shutil.which("cec-ctl") and self._find_cec_device())

    def set_osd_name(self, name: str) -> None:
        clean = re.sub(r"[^A-Za-z0-9 _.-]", "", (name or "Midio")).strip()[:14] or "Midio"
        with self._lock:
            self.osd_name = clean

    def claim_active_source(self, wake_tv: bool = True) -> bool:
        """Vekker TV (valgfritt), setter Midio som aktiv HDMI-kilde og aktiverer CEC-meny (piltaster/OK) på TV-en."""
        if self.is_simulator:
            return True
        cec_bin = shutil.which("cec-ctl")
        if not cec_bin:
            return False
        cec_dev, pa = probe_active_cec_adapter()
        if not cec_dev:
            return False
        self._ensure_adapter_configured(cec_bin, cec_dev)
        if pa == "f.f.f.f":
            _d2, pa = probe_active_cec_adapter()
        cmd = [cec_bin, "-d", cec_dev, "-s"]
        if wake_tv:
            cmd.append("--image-view-on")
        if pa and pa != "f.f.f.f":
            cmd.extend(["--active-source", f"phys-addr={pa}"])
        try:
            res = subprocess.run(cmd, capture_output=True, timeout=3.5, check=False)
            subprocess.run(
                [cec_bin, "-d", cec_dev, "-s", "--to", "0", "--menu-status", "menu-state=activated"],
                capture_output=True,
                timeout=2.5,
                check=False,
            )
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def standby_tv(self) -> bool:
        if self.is_simulator:
            return True
        cec_bin = shutil.which("cec-ctl")
        cec_dev, _pa = probe_active_cec_adapter()
        if not cec_bin or not cec_dev:
            return False
        try:
            res = subprocess.run(
                [cec_bin, "-d", cec_dev, "-s", "--standby", "--to", "0"],
                capture_output=True,
                timeout=3.5,
                check=False,
            )
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def configure(
        self,
        *,
        remote_enabled: bool | None = None,
        enabled: bool | None = None,
        volume_sync: bool | None = None,
    ) -> dict[str, Any]:
        eff_enabled = remote_enabled if remote_enabled is not None else enabled
        with self._lock:
            if eff_enabled is not None:
                self._enabled = bool(eff_enabled)
            if volume_sync is not None:
                self._volume_sync_enabled = bool(volume_sync)
            want = self._enabled
            proc = self._proc
        if not want and proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        return self.status()

    def status(self) -> dict[str, Any]:
        with self._lock:
            running = (
                bool(self._proc is not None and self._proc.poll() is None)
                or bool(self._evdev_nodes and self._enabled)
                or (self.is_simulator and self._enabled)
            )
            dev = self._active_dev or ("/dev/cec0" if self.is_simulator else self._find_cec_device())
            return {
                "supported": self.is_supported(),
                "device": dev,
                "physical_address": self._phys_addr,
                "remote_enabled": self._enabled,
                "volume_sync": self._volume_sync_enabled,
                "listening": running,
                "last_key": self._last_key,
                "events_received": self._events_received,
            }

    def simulate_key(self, key: str) -> bool:
        norm = _KEY_ALIASES.get((key or "").strip().lower(), (key or "").strip().lower())
        if not norm:
            return False
        self._dispatch_key(norm, source="sim", sync=True)
        return True

    def _dispatch_worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                key = self._dispatch_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self.on_remote_key(key)
            except Exception as exc:
                logger.warning("CEC-fjernkontroll callback feilet for '%s': %s", key, exc)

    def _dispatch_key(
        self,
        key: str,
        source: str = "follower",
        released_before: bool = False,
        sync: bool = False,
    ) -> None:
        now = time.monotonic()
        with self._lock:
            if not self._enabled:
                return
            if key in {"volume_up", "volume_down", "mute"} and not self._volume_sync_enabled:
                return

            # 1. 1-til-1 tvilling-deduplisering mellom Linux kjerne-evdev (rc0) og cec-follower:
            #    Maks 1 ventende tvilling innen 0.32 s slik at teller aldri kan hope seg opp og svelge nye trykk.
            if source in {"evdev", "follower"}:
                pend = self._cross_twin_pending.get(key)
                if pend is not None and (now - pend[2]) < 0.32:
                    p_src, p_cnt, _p_ts = pend
                    if p_src != source and p_cnt > 0:
                        self._cross_twin_pending.pop(key, None)
                        return

            # 2. Samme-kilde prellvern: tillat naturlige klikk på piltaster, men stopp ufrivillig dobbelttrykk
            prev_same = self._source_key_ts.get((source, key), -9.0)
            is_nav = key in {"up", "down", "left", "right", "volume_up", "volume_down"} or key.startswith("num_")
            if source == "evdev" and released_before and is_nav:
                same_gap = 0.08
            elif is_nav:
                same_gap = 0.12
            else:
                same_gap = 0.22
            if (now - prev_same) < same_gap:
                return

            self._source_key_ts[(source, key)] = now
            if source in {"evdev", "follower"}:
                self._cross_twin_pending[key] = (source, 1, now)
            self._last_key = key
            self._last_key_ts = now
            self._events_received += 1

        if sync:
            try:
                self.on_remote_key(key)
            except Exception as exc:
                logger.warning("CEC-fjernkontroll callback feilet for '%s': %s", key, exc)
            return

        try:
            self._dispatch_queue.put_nowait(key)
        except queue.Full:
            pass

    def _ensure_adapter_configured(self, cec_bin: str, cec_dev: str) -> str:
        """Registrerer Playback-enhet med RC Passthrough + alle menyprofiler slik at TV-en sender piltaster og OK."""
        with self._lock:
            osd = self.osd_name
        pa = "f.f.f.f"
        needs_reconfig = True
        try:
            info = subprocess.run(
                [cec_bin, "-d", cec_dev],
                capture_output=True,
                text=True,
                timeout=2.5,
                check=False,
            )
            out = info.stdout or ""
            m = _PHYS_ADDR_RE.search(out)
            if m:
                pa = m.group(1).lower()
            if (
                "Logical Address          : 4" in out or "Primary Device Type    : Playback" in out
            ) and "Source Has Device Root Menu" in out and f"OSD Name                   : '{osd}'" in out:
                needs_reconfig = False
        except (OSError, subprocess.SubprocessError):
            pass

        if needs_reconfig:
            try:
                subprocess.run([cec_bin, "-d", cec_dev, "-C"], capture_output=True, timeout=2.0, check=False)
                cfg_res = subprocess.run(
                    [
                        cec_bin,
                        "-d",
                        cec_dev,
                        "--playback",
                        "--feat-deck-control",
                        "--rc-src-dev-root",
                        "--rc-src-dev-setup",
                        "--rc-src-contents",
                        "--rc-src-media-top",
                        "--rc-src-media-context",
                        "--osd-name",
                        osd,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=3.5,
                    check=False,
                )
                m2 = _PHYS_ADDR_RE.search(cfg_res.stdout or "")
                if m2:
                    pa = m2.group(1).lower()
            except (OSError, subprocess.SubprocessError) as exc:
                logger.debug("CEC-adapterkonfigurasjon feilet på %s: %s", cec_dev, exc)
        return pa

    def _activate_menu_async(self, cec_bin: str, cec_dev: str) -> None:
        def _worker() -> None:
            try:
                subprocess.run(
                    [cec_bin, "-d", cec_dev, "-s", "--to", "0", "--menu-status", "menu-state=activated"],
                    capture_output=True,
                    timeout=2.5,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _follower_loop(self) -> None:
        """Kjører `cec-follower -m` uten root slik at alle TV-forespørsler besvares og tastetrykk fanges live."""
        while not self._stop_event.is_set():
            with self._lock:
                want = self._enabled
            cec_bin = shutil.which("cec-ctl")
            follower_bin = shutil.which("cec-follower")
            stdbuf_bin = shutil.which("stdbuf")
            cec_dev, pa = probe_active_cec_adapter()

            if not want or not cec_bin or not cec_dev or pa == "f.f.f.f":
                with self._lock:
                    self._active_dev = cec_dev
                    self._phys_addr = pa
                self._stop_event.wait(5.0)
                continue

            pa = self._ensure_adapter_configured(cec_bin, cec_dev)
            with self._lock:
                self._active_dev = cec_dev
                self._phys_addr = pa

            if follower_bin:
                cmd = [follower_bin, "-d", cec_dev, "-m"]
            else:
                cmd = [cec_bin, "-d", cec_dev, "-s", "--wait-for-msgs"]
            if stdbuf_bin:
                cmd = [stdbuf_bin, "-oL", *cmd]

            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )
                with self._lock:
                    self._proc = proc
                # Annonser aktiv menystatus til TV ved tilkobling slik at TCL/Samsung/LG videresender D-pad-piler
                self._activate_menu_async(cec_bin, cec_dev)

                if proc.stdout is not None:
                    for line in proc.stdout:
                        if self._stop_event.is_set():
                            break
                        key = parse_cec_monitor_key(line)
                        if key:
                            self._dispatch_key(key)
                            continue
                        sm = _STREAM_PATH_RE.search(line)
                        if sm and sm.group(1).strip().lower() == pa:
                            self._activate_menu_async(cec_bin, cec_dev)
            except OSError as exc:
                logger.debug("CEC-follower kunne ikke starte på %s: %s", cec_dev, exc)
            finally:
                with self._lock:
                    p = self._proc
                    self._proc = None
                if p is not None and p.poll() is None:
                    try:
                        p.terminate()
                        p.wait(timeout=1.0)
                    except (OSError, subprocess.SubprocessError):
                        try:
                            p.kill()
                        except OSError:
                            pass

            self._stop_event.wait(4.0)

    def _evdev_loop(self) -> None:
        """Lytter direkte på Linux rc_core input-noder for vc4-hdmi (/dev/input/event*) med 0.1 ms respons."""
        ev_size = _INPUT_EVENT_STRUCT.size
        while not self._stop_event.is_set():
            with self._lock:
                want = self._enabled
            paths = _find_hdmi_cec_evdev_paths() if want else []
            with self._lock:
                self._evdev_nodes = paths
            if not paths:
                self._stop_event.wait(6.0)
                continue

            fds: list[int] = []
            grabbed_fds: set[int] = set()
            try:
                for p in paths:
                    try:
                        fd = os.open(p, os.O_RDONLY | os.O_NONBLOCK)
                    except OSError:
                        continue
                    try:
                        fcntl.ioctl(fd, _EVIOCGRAB, 1)
                        grabbed_fds.add(fd)
                    except OSError as exc:
                        logger.debug("EVIOCGRAB ikke tilgjengelig på %s: %s", p, exc)
                    fds.append(fd)
                if not fds:
                    self._stop_event.wait(6.0)
                    continue

                while not self._stop_event.is_set():
                    with self._lock:
                        if not self._enabled:
                            break
                    try:
                        rlist, _, _ = select.select(fds, [], [], 1.5)
                    except (OSError, ValueError):
                        break
                    for fd in rlist:
                        try:
                            raw = os.read(fd, ev_size * 16)
                        except BlockingIOError:
                            continue
                        except OSError:
                            raw = b""
                        if not raw:
                            continue
                        for off in range(0, len(raw) - (len(raw) % ev_size), ev_size):
                            _sec, _usec, ev_type, ev_code, ev_val = _INPUT_EVENT_STRUCT.unpack_from(raw, off)
                            if ev_type != _EV_KEY:
                                continue
                            mapped = _EVDEV_KEY_MAP.get(ev_code)
                            if not mapped:
                                continue
                            if ev_val == 0:
                                with self._lock:
                                    self._evdev_pressed_since.pop(mapped, None)
                                    self._evdev_last_repeat_ts.pop(mapped, None)
                            elif ev_val == 1:
                                with self._lock:
                                    was_released = mapped not in self._evdev_pressed_since
                                    self._evdev_pressed_since[mapped] = time.monotonic()
                                    self._evdev_last_repeat_ts.pop(mapped, None)
                                self._dispatch_key(mapped, source="evdev", released_before=was_released)
                            elif ev_val == 2 and mapped in {"up", "down", "left", "right", "volume_up", "volume_down"}:
                                # VIKTIG: Linux rc_core har REP_DELAY=500 ms mens HDMI-CEC slippgrense er 550 ms!
                                # Ved å kreve >= 780 ms sammenhengende hold før autorepeat (og maks 1 steg per 165 ms)
                                # elimineres falske dobbelthopp ved enkeltklikk på trege CEC-TV-er 100 %.
                                now_ev = time.monotonic()
                                fire_rep = False
                                with self._lock:
                                    held_dur = now_ev - self._evdev_pressed_since.get(mapped, now_ev)
                                    prev_rep = self._evdev_last_repeat_ts.get(mapped, 0.0)
                                    min_hold = 0.80 if mapped in {"volume_up", "volume_down"} else 0.78
                                    if held_dur >= min_hold and (now_ev - prev_rep) >= 0.165:
                                        self._evdev_last_repeat_ts[mapped] = now_ev
                                        fire_rep = True
                                if fire_rep:
                                    self._dispatch_key(mapped, source="evdev", released_before=False)
            finally:
                for fd in fds:
                    if fd in grabbed_fds:
                        try:
                            fcntl.ioctl(fd, _EVIOCGRAB, 0)
                        except OSError:
                            pass
                    try:
                        os.close(fd)
                    except OSError:
                        pass

            self._stop_event.wait(3.0)

    def stop(self) -> None:
        self.shutdown()

    def shutdown(self) -> None:
        self._stop_event.set()
        with self._lock:
            p = self._proc
            self._proc = None
        if p is not None and p.poll() is None:
            try:
                p.terminate()
                p.wait(timeout=0.8)
            except (OSError, subprocess.SubprocessError):
                try:
                    p.kill()
                except OSError:
                    pass
