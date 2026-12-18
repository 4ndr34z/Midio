"""Fysisk Volumhjul & Hurtigknapp-støtte (USB/Bluetooth HID evdev + valgfri GPIO Rotary Encoder)."""

from __future__ import annotations

import logging
import os
import select
import shutil
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger("midio.hw_controls")

# Linux input-event konstanter (include/uapi/linux/input-event-codes.h)
EV_KEY = 0x01
KEY_MUTE = 113
KEY_VOLUMEDOWN = 114
KEY_VOLUMEUP = 115
KEY_NEXTSONG = 163
KEY_PLAYPAUSE = 164
KEY_PREVIOUSSONG = 165
KEY_PLAY = 207
KEY_STOPCD = 166

# 64-bit Linux struct input_event: timeval (16 bytes) + type (H) + code (H) + value (i) = 24 bytes
EVENT_STRUCT = struct.Struct("llHHi")


def parse_gpioget_active(raw_output: str) -> bool:
    """Tolker gpioget-utskrift trygt for både libgpiod v1 ('0'/'1') og v2 ('\"17\"=inactive'/'\"17\"=active')."""
    txt = (raw_output or "").strip().lower()
    if not txt or "inactive" in txt:
        return False
    if txt == "1" or txt == "active" or "=active" in txt:
        return True
    tokens = txt.replace('"', " ").replace("=", " ").split()
    if tokens and tokens[-1] in {"1", "active"}:
        return True
    return False


def _detect_libgpiod_v2() -> bool:
    gpioget_bin = shutil.which("gpioget")
    if not gpioget_bin:
        return False
    try:
        res = subprocess.run([gpioget_bin, "--version"], capture_output=True, text=True, timeout=1.5, check=False)
        first = ((res.stdout or res.stderr or "").splitlines() or [""])[0]
        # Eksempel: "gpioget (libgpiod) v2.1" eller "gpioget (libgpiod) v1.6.3"
        if " v2." in first or first.strip().endswith("v2"):
            return True
        if " v1." in first:
            return False
        help_res = subprocess.run([gpioget_bin, "--help"], capture_output=True, text=True, timeout=1.5, check=False)
        return "--chip" in (help_res.stdout or "")
    except (OSError, subprocess.SubprocessError):
        return False


def _detect_primary_gpiochip() -> str:
    """Velger riktig 40-pins GPIO-kontroller på RPi 3/4 (pinctrl-bcm*) og RPi 5 (pinctrl-rp1)."""
    gpiodetect_bin = shutil.which("gpiodetect")
    if gpiodetect_bin:
        try:
            res = subprocess.run([gpiodetect_bin], capture_output=True, text=True, timeout=1.5, check=False)
            for ln in (res.stdout or "").splitlines():
                low = ln.lower()
                if any(tag in low for tag in ("pinctrl-rp1", "pinctrl-bcm2711", "pinctrl-bcm2835")):
                    chip = ln.split()[0].strip()
                    if chip.startswith("gpiochip"):
                        return chip
        except (OSError, subprocess.SubprocessError):
            pass
    return "gpiochip0"


class HardwareControlsManager:
    """Lytter etter USB/Bluetooth-volumhjul (/dev/input/event*) og valgfri GPIO Rotary Encoder."""

    def __init__(
        self,
        on_volume_step: Callable[[int], None],
        on_toggle_mute: Callable[[], None],
        on_toggle_play: Callable[[], None],
        on_cycle_favorite: Callable[[int], None],
    ) -> None:
        self.on_volume_step = on_volume_step
        self.on_toggle_mute = on_toggle_mute
        self.on_toggle_play = on_toggle_play
        self.on_cycle_favorite = on_cycle_favorite

        self.usb_hid_enabled = True
        self.gpio_enabled = False
        self.pin_clk = 17
        self.pin_dt = 27
        self.pin_sw = 22
        self.last_event_summary = ""

        self._stop_event = threading.Event()
        self._gpio_proc: subprocess.Popen[str] | None = None
        self._evdev_thread = threading.Thread(
            target=self._evdev_loop,
            name="midio-evdev-knob",
            daemon=True,
        )
        self._evdev_thread.start()

    def configure(self, cfg: dict[str, Any]) -> dict[str, Any]:
        self.usb_hid_enabled = bool(cfg.get("usb_hid_enabled", True))
        want_gpio = bool(cfg.get("gpio_enabled", False))
        clk = int(cfg.get("pin_clk", 17))
        dt = int(cfg.get("pin_dt", 27))
        sw = int(cfg.get("pin_sw", 22))

        for p in (clk, dt, sw):
            if not 2 <= p <= 27:
                raise ValueError("GPIO-pinner må være mellom BCM 2 og 27.")
        if len({clk, dt, sw}) != 3:
            raise ValueError("CLK, DT og SW må bruke tre ulike GPIO-pinner.")

        self.pin_clk, self.pin_dt, self.pin_sw = clk, dt, sw
        if want_gpio != self.gpio_enabled:
            self.gpio_enabled = want_gpio
            self._restart_gpio_watcher()
        elif self.gpio_enabled:
            self._restart_gpio_watcher()
        return self.status()

    def status(self) -> dict[str, Any]:
        input_dir = Path("/dev/input")
        detected_devices: list[str] = []
        by_id = input_dir / "by-id"
        if by_id.is_dir():
            for entry in sorted(by_id.iterdir()):
                if "event" in entry.name:
                    detected_devices.append(entry.name[:80])
        return {
            "usb_hid_enabled": self.usb_hid_enabled,
            "detected_input_devices": detected_devices,
            "gpio_enabled": self.gpio_enabled,
            "gpiomon_available": shutil.which("gpiomon") is not None,
            "pin_clk": self.pin_clk,
            "pin_dt": self.pin_dt,
            "pin_sw": self.pin_sw,
            "last_event": self.last_event_summary,
        }

    def _evdev_loop(self) -> None:
        open_fds: dict[str, int] = {}
        last_scan = 0.0

        while not self._stop_event.is_set():
            if not self.usb_hid_enabled:
                for fd in open_fds.values():
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                open_fds.clear()
                time.sleep(2.0)
                continue

            now = time.time()
            if now - last_scan > 5.0:
                last_scan = now
                input_dir = Path("/dev/input")
                if input_dir.is_dir():
                    for ev_path in input_dir.glob("event*"):
                        key = str(ev_path)
                        if key not in open_fds:
                            try:
                                fd = os.open(key, os.O_RDONLY | os.O_NONBLOCK)
                                open_fds[key] = fd
                            except OSError:
                                pass

            if not open_fds:
                time.sleep(2.0)
                continue

            try:
                readable, _, _ = select.select(list(open_fds.values()), [], [], 1.0)
            except (OSError, ValueError):
                readable = []

            dead_paths: list[str] = []
            for path_str, fd in list(open_fds.items()):
                if fd not in readable:
                    continue
                try:
                    raw = os.read(fd, EVENT_STRUCT.size * 16)
                    if not raw:
                        dead_paths.append(path_str)
                        continue
                    for offset in range(0, len(raw) - EVENT_STRUCT.size + 1, EVENT_STRUCT.size):
                        _sec, _usec, ev_type, code, value = EVENT_STRUCT.unpack_from(raw, offset)
                        # value == 1 (trykk) eller value == 2 (hold/rotasjon)
                        if ev_type == EV_KEY and value in (1, 2):
                            self._dispatch_key(code, value)
                except OSError:
                    dead_paths.append(path_str)

            for dp in dead_paths:
                fd = open_fds.pop(dp, -1)
                if fd >= 0:
                    try:
                        os.close(fd)
                    except OSError:
                        pass

    def _dispatch_key(self, code: int, value: int) -> None:
        if code == KEY_VOLUMEUP:
            self.last_event_summary = "Volum opp (+3 %)"
            self.on_volume_step(3)
        elif code == KEY_VOLUMEDOWN:
            self.last_event_summary = "Volum ned (-3 %)"
            self.on_volume_step(-3)
        elif code == KEY_MUTE and value == 1:
            self.last_event_summary = "Mute av/på"
            self.on_toggle_mute()
        elif code in (KEY_PLAYPAUSE, KEY_PLAY, KEY_STOPCD) and value == 1:
            self.last_event_summary = "Start / Stopp favoritt"
            self.on_toggle_play()
        elif code == KEY_NEXTSONG and value == 1:
            self.last_event_summary = "Neste favorittkanal"
            self.on_cycle_favorite(1)
        elif code == KEY_PREVIOUSSONG and value == 1:
            self.last_event_summary = "Forrige favorittkanal"
            self.on_cycle_favorite(-1)

    def _stop_gpio_proc(self) -> None:
        proc = self._gpio_proc
        self._gpio_proc = None
        if proc is None:
            return
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except (OSError, subprocess.SubprocessError):
                    pass
            except (OSError, subprocess.SubprocessError):
                pass
        else:
            try:
                proc.wait(timeout=0.2)
            except (OSError, subprocess.SubprocessError):
                pass

    def _restart_gpio_watcher(self) -> None:
        self._stop_gpio_proc()

        if not self.gpio_enabled or not shutil.which("gpiomon"):
            return

        is_v2 = _detect_libgpiod_v2()
        chip = _detect_primary_gpiochip()
        cmd = (
            ["gpiomon", "--chip", chip, str(self.pin_sw), str(self.pin_clk)]
            if is_v2
            else ["gpiomon", chip, str(self.pin_sw), str(self.pin_clk)]
        )

        # Lytt på knappetrykk (SW) og rotasjonspulser (CLK) uten shell=True
        try:
            self._gpio_proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )
            threading.Thread(
                target=self._read_gpiomon_stdout,
                args=(self._gpio_proc, chip, is_v2),
                name="midio-gpiomon",
                daemon=True,
            ).start()
        except OSError as exc:
            logger.warning("Kunne ikke starte gpiomon: %s", exc)

    def _read_gpiomon_stdout(self, proc: subprocess.Popen[str], chip: str, is_v2: bool) -> None:
        if proc.stdout is None:
            return
        last_sw = 0.0
        sw_str = str(self.pin_sw)
        for line in proc.stdout:
            if self._stop_event.is_set() or not self.gpio_enabled:
                break
            tokens = line.replace("\t", " ").strip().split()
            is_sw_event = bool(tokens and (tokens[-1] == sw_str or f" {sw_str} " in f" {' '.join(tokens)} "))
            if is_sw_event:
                now = time.time()
                if now - last_sw > 0.35:
                    last_sw = now
                    self.last_event_summary = f"GPIO {self.pin_sw} trykk"
                    self.on_toggle_play()
            elif shutil.which("gpioget"):
                # Sjekk DT-pinnens tilstand for rotasjonsretning (kompatibel med både libgpiod v1 og v2)
                try:
                    get_cmd = (
                        ["gpioget", "--numeric", "--chip", chip, str(self.pin_dt)]
                        if is_v2
                        else ["gpioget", chip, str(self.pin_dt)]
                    )
                    dt_out = subprocess.run(
                        get_cmd,
                        capture_output=True,
                        text=True,
                        timeout=0.5,
                        check=False,
                    ).stdout.strip()
                    step = 3 if parse_gpioget_active(dt_out) else -3
                    self.last_event_summary = f"GPIO hjul ({'+' if step > 0 else ''}{step}%)"
                    self.on_volume_step(step)
                except (OSError, subprocess.SubprocessError):
                    pass

    def shutdown(self) -> None:
        self._stop_event.set()
        self._stop_gpio_proc()
