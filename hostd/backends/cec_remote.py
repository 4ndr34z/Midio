"""HDMI-CEC TV-fjernkontroll inn (cec-ctl monitor) med visuell kanalstripe på TV."""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger("midio.cec_remote")

# Matcher linjer fra `cec-ctl -m` som:
#   Received from TV to Playback Device 1 (0 to 4): USER_CONTROL_PRESSED (0x44):
#     ui-cmd: volume-up (0x41)
# eller eldre/nyere v4l-utils-format: `ui-cmd: select (0x00)` / `key: play`
_UI_CMD_RE = re.compile(
    r"(?:ui-cmd|ui\s+command):\s*([a-z0-9_ -]+?)\s*(?:\((0x[0-9a-fA-F]+)\))?\s*$",
    re.IGNORECASE,
)

_KEY_ALIASES: dict[str, str] = {
    "select": "select",
    "enter": "select",
    "0x00": "select",
    "up": "up",
    "0x01": "up",
    "down": "down",
    "0x02": "down",
    "left": "left",
    "0x03": "left",
    "right": "right",
    "0x04": "right",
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
    "0x46": "pause",
    "fast-forward": "forward",
    "0x49": "forward",
    "rewind": "rewind",
    "0x48": "rewind",
    "forward": "next",
    "0x4b": "next",
    "backward": "prev",
    "0x4c": "prev",
}


def parse_cec_monitor_key(line: str) -> str | None:
    """Trekker ut normalisert fjernkontrolltast fra en cec-ctl monitor-linje."""
    m = _UI_CMD_RE.search(line or "")
    if not m:
        return None
    name = re.sub(r"\s+", "-", (m.group(1) or "").strip().lower())
    code = (m.group(2) or "").strip().lower()
    return _KEY_ALIASES.get(name) or _KEY_ALIASES.get(code)


class CecRemoteListener:
    """Lytter passivt på HDMI-CEC fjernkontroll-hendelser fra TV-en via `/dev/cec0` (0 % polling-CPU)."""

    def __init__(
        self,
        on_remote_key: Callable[[str], None],
        is_simulator: bool = False,
    ) -> None:
        self.on_remote_key = on_remote_key
        self.is_simulator = is_simulator
        self._enabled = True
        self._volume_sync_enabled = False
        self._stop_event = threading.Event()
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.RLock()
        self._last_key = ""
        self._last_key_ts = 0.0
        self._events_received = 0

        self._thread = threading.Thread(target=self._monitor_loop, name="midio-cec-remote", daemon=True)
        if not self.is_simulator:
            self._thread.start()

    @staticmethod
    def _find_cec_device() -> str:
        for cand in ("/dev/cec0", "/dev/cec1"):
            if Path(cand).exists():
                return cand
        return ""

    def is_supported(self) -> bool:
        if self.is_simulator:
            return True
        return bool(shutil.which("cec-ctl") and self._find_cec_device())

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
            running = bool(self._proc is not None and self._proc.poll() is None) or (self.is_simulator and self._enabled)
            return {
                "supported": self.is_supported(),
                "device": "/dev/cec0" if self.is_simulator else self._find_cec_device(),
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
        self._dispatch_key(norm)
        return True

    def _dispatch_key(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            if not self._enabled:
                return
            if key in {"volume_up", "volume_down", "mute"} and not self._volume_sync_enabled:
                return
            # Debounce repeterte CEC-trykk (160 ms for navigasjon/volum, 280 ms for ok/play/stop)
            min_gap = 0.16 if key in {"up", "down", "left", "right", "volume_up", "volume_down"} else 0.28
            if key == self._last_key and (now - self._last_key_ts) < min_gap:
                return
            self._last_key = key
            self._last_key_ts = now
            self._events_received += 1

        try:
            self.on_remote_key(key)
        except Exception as exc:
            logger.warning("CEC-fjernkontroll callback feilet for '%s': %s", key, exc)

    def _monitor_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                want = self._enabled
            cec_bin = shutil.which("cec-ctl")
            cec_dev = self._find_cec_device()
            if not want or not cec_bin or not cec_dev:
                self._stop_event.wait(6.0)
                continue

            # Sørg for at Pi-en er registrert som logisk Playback-enhet med OSD-navn på HDMI-CEC-bussen
            try:
                subprocess.run(
                    [cec_bin, "-d", cec_dev, "--playback", "--osd-name", "Midio"],
                    capture_output=True,
                    timeout=3.0,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                pass

            try:
                proc = subprocess.Popen(
                    [cec_bin, "-d", cec_dev, "-m"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    bufsize=1,
                )
                with self._lock:
                    self._proc = proc
                if proc.stdout is not None:
                    for line in proc.stdout:
                        if self._stop_event.is_set():
                            break
                        key = parse_cec_monitor_key(line)
                        if key:
                            self._dispatch_key(key)
            except OSError as exc:
                logger.debug("cec-ctl monitor kunne ikke starte: %s", exc)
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

            self._stop_event.wait(5.0)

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
