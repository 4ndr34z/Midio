"""Bluetooth LE Nærhets-fyrtårn (Apple Continuity 0x004C Type 0x09 AirPlay Service Discovery) via BlueZ."""

from __future__ import annotations

import ipaddress
import logging
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger("midio.ble_proximity")


def detect_primary_lan_ipv4() -> str:
    """Finner aktiv LAN IPv4-adresse (ekskluderer loopback og interne Docker-subnett 172.24.0.0/14)."""
    for target in ("1.1.1.1", "8.8.8.8", "192.168.1.1"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((target, 80))
                cand = s.getsockname()[0]
                ip_obj = ipaddress.IPv4Address(cand)
                if not ip_obj.is_loopback and ip_obj not in ipaddress.IPv4Network("172.24.0.0/14"):
                    return cand
        except OSError:
            continue

    try:
        out = subprocess.run(
            ["hostname", "-I"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        ).stdout
        for tok in (out or "").split():
            try:
                ip_obj = ipaddress.IPv4Address(tok.strip())
                if not ip_obj.is_loopback and ip_obj not in ipaddress.IPv4Network("172.24.0.0/14"):
                    return str(ip_obj)
            except ValueError:
                continue
    except (OSError, subprocess.SubprocessError):
        pass
    return "127.0.0.1"


def build_airplay_ble_manufacturer_payload(ipv4: str, port: int = 7000, seed: int = 0x30) -> bytes:
    """Bygger 10-byte Apple AirPlay BLE-nyttelast under Company ID 0x004C (Continuity Type 0x09).

    Wire-format i AD Type 0xFF (Manufacturer Specific Data):
      [0x4C, 0x00] (Apple Company ID, little-endian – legges på av BlueZ når ID=0x004c)
      0x09         (Apple Continuity Type: AirPlay Service Discovery)
      0x08         (Lengde på påfølgende data = 8 bytes)
      0x13         (Flagg: AirPlay støttet + eksplisitt TCP-port inkludert i bit 4)
      <seed>       (1 byte rullerende teller ved endring)
      <ip0..ip3>   (4 bytes IPv4-adresse)
      <p_hi, p_lo> (2 bytes big-endian AirPlay TCP-port, standard 7000 = 0x1B58)
    """
    try:
        ip_bytes = ipaddress.IPv4Address(ipv4).packed
    except ValueError:
        ip_bytes = b"\x7f\x00\x00\x01"
    clamped_port = max(1024, min(65535, int(port)))
    seed_byte = int(seed) & 0xFF
    return bytes([
        0x09,
        0x08,
        0x13,
        seed_byte,
        ip_bytes[0],
        ip_bytes[1],
        ip_bytes[2],
        ip_bytes[3],
        (clamped_port >> 8) & 0xFF,
        clamped_port & 0xFF,
    ])


class AirPlayBleProximityBeacon:
    """Kringkaster strømgjerrig BLE-nærhetsfyr på hci0 slik at Mac, iPhone og iPad finner Midio TV i rommet."""

    def __init__(self, airplay_port: int = 7000, is_simulator: bool = False) -> None:
        self.airplay_port = airplay_port
        self.is_simulator = is_simulator
        self._lock = threading.RLock()
        self._enabled = False
        self._active = False
        self._current_ip = ""
        self._seed = 0x30
        self._proc: subprocess.Popen[str] | None = None
        self._using_btmgmt = False
        self._stop_event = threading.Event()
        self._watch_thread: threading.Thread | None = None

    def start(self) -> bool:
        with self._lock:
            self._enabled = True
            if self.is_simulator:
                self._current_ip = detect_primary_lan_ipv4()
                self._active = True
                return True
            ok = self._apply_advertisement_locked(force=True)
            if self._watch_thread is None or not self._watch_thread.is_alive():
                self._stop_event.clear()
                self._watch_thread = threading.Thread(
                    target=self._ip_watchdog_loop,
                    name="midio-ble-beacon-watch",
                    daemon=True,
                )
                self._watch_thread.start()
            return ok

    def stop(self) -> None:
        with self._lock:
            self._enabled = False
            self._stop_event.set()
            self._teardown_advertisement_locked()

    def _teardown_advertisement_locked(self) -> None:
        self._active = False
        if self._proc is not None:
            if self._proc.poll() is None:
                try:
                    if self._proc.stdin:
                        self._proc.stdin.write("advertise off\nadvertise.clear\nquit\n")
                        self._proc.stdin.flush()
                except OSError:
                    pass
                try:
                    self._proc.terminate()
                    self._proc.wait(timeout=1.5)
                except (OSError, subprocess.SubprocessError):
                    try:
                        self._proc.kill()
                    except OSError:
                        pass
            self._proc = None

        if self._using_btmgmt and Path("/usr/bin/btmgmt").is_file():
            try:
                subprocess.run(
                    ["sudo", "-n", "/usr/bin/btmgmt", "rm-adv", "1"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2.5,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                pass
            self._using_btmgmt = False

    def _apply_advertisement_locked(self, force: bool = False) -> bool:
        ip_now = detect_primary_lan_ipv4()
        proc_alive = self._proc is not None and self._proc.poll() is None
        if not force and self._active and ip_now == self._current_ip and (proc_alive or self._using_btmgmt):
            return True

        self._teardown_advertisement_locked()
        if ip_now.startswith("127."):
            self._current_ip = ip_now
            return False

        if Path("/usr/sbin/rfkill").is_file():
            try:
                subprocess.run(
                    ["sudo", "-n", "/usr/sbin/rfkill", "unblock", "bluetooth"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2.0,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                pass

        self._seed = ((self._seed + 1) & 0x7F) or 0x30
        payload = build_airplay_ble_manufacturer_payload(ip_now, self.airplay_port, self._seed)
        hex_tokens = " ".join(f"0x{b:02x}" for b in payload)

        # Primærmetode: kjernebasert btmgmt add-adv med -g (LE General Discoverable AD Flags 0x02/0x06,
        # 100–150 ms intervall og null ekstra CSIP RSI-felt eller bakgrunnsprosess)
        if Path("/usr/bin/btmgmt").is_file():
            # AD Structure: [Len=0x0D] [Type=0xFF] [0x4C, 0x00] + 10 bytes payload = 14 bytes (+ 3 bytes AD Flags fra -g)
            ad_hex = "0dff4c00" + payload.hex()
            try:
                subprocess.run(
                    ["sudo", "-n", "/usr/bin/btmgmt", "rm-adv", "1"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2.0,
                    check=False,
                )
                res = subprocess.run(
                    ["sudo", "-n", "/usr/bin/btmgmt", "add-adv", "-d", ad_hex, "-g", "1"],
                    capture_output=True,
                    text=True,
                    timeout=3.0,
                    check=False,
                )
                if res.returncode == 0:
                    self._using_btmgmt = True
                    self._current_ip = ip_now
                    self._active = True
                    logger.info("AirPlay BLE-nærhetsfyr aktivt via btmgmt (%s:%d)", ip_now, self.airplay_port)
                    return True
            except (OSError, subprocess.SubprocessError):
                pass

        # Sekundærmetode: BlueZ D-Bus LEAdvertisingManager1 via vedvarende bluetoothctl-prosess (krever ikke root)
        if shutil.which("bluetoothctl"):
            try:
                proc = subprocess.Popen(
                    ["bluetoothctl"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    bufsize=1,
                )
                # Vent på at bluetoothctl kobler til bluetoothd over D-Bus før kommandoer sendes
                time.sleep(0.45)
                if proc.stdin is not None and proc.poll() is None:
                    cmds = (
                        "power on\n"
                        "advertise off\n"
                        "advertise.clear\n"
                        "advertise.discoverable on\n"
                        f"advertise.manufacturer 0x004c {hex_tokens}\n"
                        "advertise peripheral\n"
                    )
                    proc.stdin.write(cmds)
                    proc.stdin.flush()
                time.sleep(0.35)
                if proc.poll() is None:
                    self._proc = proc
                    self._current_ip = ip_now
                    self._active = True
                    logger.info("AirPlay BLE-nærhetsfyr aktivt på hci0 (%s:%d)", ip_now, self.airplay_port)
                    return True
            except OSError as exc:
                logger.warning("Kunne ikke starte BLE-nærhetsfyr via bluetoothctl: %s", exc)

        return False

    def _ip_watchdog_loop(self) -> None:
        while not self._stop_event.is_set():
            time.sleep(20.0)
            if self._stop_event.is_set():
                break
            with self._lock:
                if not self._enabled or self.is_simulator:
                    return
                self._apply_advertisement_locked(force=False)

    def status(self) -> dict[str, Any]:
        with self._lock:
            proc_ok = (self._proc is not None and self._proc.poll() is None) or self._using_btmgmt or self.is_simulator
            active = bool(self._enabled and self._active and proc_ok)
            return {
                "enabled": self._enabled,
                "active": active,
                "ipv4": self._current_ip or detect_primary_lan_ipv4(),
                "port": self.airplay_port,
            }
