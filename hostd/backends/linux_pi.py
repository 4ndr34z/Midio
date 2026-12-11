"""Produksjons-backend for Raspberry Pi 4 / 5 (mpv IPC, PipeWire, BlueZ, shairport-sync, librespot)."""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger("midio.backend.pi")

DSP_PROFILES: dict[str, dict[str, str]] = {
    "flat": {
        "label": "Direkte (Pure Hi-Fi)",
        "af": "",
    },
    "warm": {
        "label": "Varm Stue",
        "af": "lavfi=[equalizer=f=75:t=q:w=1.1:g=3.5,equalizer=f=9000:t=q:w=1.5:g=2.0]",
    },
    "voice": {
        "label": "Tale & Podkast",
        "af": "lavfi=[highpass=f=85,equalizer=f=2400:t=q:w=1.2:g=4.5]",
    },
    "night": {
        "label": "Nattmodus (Loudness)",
        "af": "lavfi=[highpass=f=75,acompressor=threshold=-18dB:ratio=3.5:attack=15:release=250:makeup=3dB]",
    },
    "bass": {
        "label": "Ekstra Fylde",
        "af": "lavfi=[equalizer=f=65:t=q:w=1.0:g=5.0,equalizer=f=140:t=q:w=1.3:g=2.5]",
    },
}

MAC_RE = re.compile(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")
SINK_ID_RE = re.compile(r"^[a-zA-Z0-9_.:@-]{1,120}$")
SHAIRPORT_ITEM_RE = re.compile(
    r"<item><type>([0-9a-fA-F]{8})</type><code>([0-9a-fA-F]{8})</code><length>\d+</length>"
    r"(?:\s*<data encoding=\"base64\">(.*?)</data>)?</item>",
    re.DOTALL,
)


class MpvIpcController:
    """Styrer headless mpv-instans over lokal JSON IPC UNIX-socket (uten shell=True)."""

    def __init__(self, ipc_sock: Path) -> None:
        self.ipc_sock = ipc_sock
        self._proc: subprocess.Popen[bytes] | None = None
        self._lock = threading.RLock()
        with self._lock:
            self._kill_stale_mpv_locked()

    def is_available(self) -> bool:
        return shutil.which("mpv") is not None

    def _find_orphan_mpv_pids_locked(self) -> list[int]:
        marker = f"--input-ipc-server={self.ipc_sock}".encode("utf-8")
        own_pid = os.getpid()
        managed_pid = self._proc.pid if (self._proc is not None and self._proc.poll() is None) else -1
        pids: list[int] = []
        proc_root = Path("/proc")
        if not proc_root.is_dir():
            return pids
        for entry in proc_root.iterdir():
            name = entry.name
            if not name.isdigit():
                continue
            pid = int(name)
            if pid in (own_pid, managed_pid):
                continue
            try:
                raw_cmd = (entry / "cmdline").read_bytes()
            except OSError:
                continue
            if marker in raw_cmd and b"mpv" in raw_cmd:
                pids.append(pid)
        return pids

    def _kill_stale_mpv_locked(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=1.0)
            except (OSError, subprocess.SubprocessError):
                try:
                    self._proc.kill()
                except OSError:
                    pass
        self._proc = None

        orphan_pids = self._find_orphan_mpv_pids_locked()
        for pid in orphan_pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        if orphan_pids:
            time.sleep(0.2)
            for pid in orphan_pids:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass

    def _kill_only_orphans_locked(self) -> None:
        """Dreper eventuelle foreldreløse mpv-prosesser uten å røre den aktive administrerte instansen."""
        orphan_pids = self._find_orphan_mpv_pids_locked()
        for pid in orphan_pids:
            logger.warning("Stopper foreldreløs mpv-prosess (PID %d) på %s", pid, self.ipc_sock)
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        if orphan_pids:
            time.sleep(0.15)
            for pid in orphan_pids:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass

    def ensure_started(self) -> bool:
        if not self.is_available():
            return False
        with self._lock:
            self._kill_only_orphans_locked()
            if self._proc is not None and self._proc.poll() is None and self.ipc_sock.exists():
                return True

            # Rydd alltid opp eventuell tidligere eller halvstartet mpv før ny startes
            self._kill_stale_mpv_locked()
            self.ipc_sock.parent.mkdir(parents=True, exist_ok=True)
            if self.ipc_sock.exists():
                try:
                    self.ipc_sock.unlink()
                except OSError:
                    pass

            low_mem = False
            try:
                for ln in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
                    if ln.startswith("MemTotal:"):
                        low_mem = (int(ln.split()[1]) // 1024) < 1800
                        break
            except (OSError, ValueError):
                pass

            cmd = [
                "mpv",
                "--no-video",
                "--no-terminal",
                "--idle=yes",
                "--keep-open=no",
                "--cache=yes",
                "--cache-secs=4",
                "--demuxer-max-bytes=8MiB" if low_mem else "--demuxer-max-bytes=16MiB",
                f"--input-ipc-server={self.ipc_sock}",
            ]
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            # VIKTIG: Hold låsen helt til mpv faktisk har opprettet IPC-socketen (forhindrer dobbel mpv på RPi 3!)
            for _ in range(45):
                if self._proc.poll() is not None:
                    break
                if self.ipc_sock.exists():
                    return True
                time.sleep(0.1)
            return self.ipc_sock.exists()

    def command(self, args: list[Any]) -> dict[str, Any]:
        with self._lock:
            if not self.ensure_started():
                return {"error": "mpv_unavailable"}
            payload = json.dumps({"command": args}) + "\n"
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                    sock.settimeout(2.0)
                    sock.connect(str(self.ipc_sock))
                    sock.sendall(payload.encode("utf-8"))
                    buf = b""
                    while b"\n" not in buf:
                        chunk = sock.recv(4096)
                        if not chunk:
                            break
                        buf += chunk
                    for line in buf.decode("utf-8", errors="replace").splitlines():
                        msg = json.loads(line)
                        if "error" in msg:
                            return msg
            except (OSError, ValueError) as exc:
                return {"error": str(exc)}
            return {"error": "empty_response"}

    def play_url(self, stream_url: str, loop: bool = False, start_sec: int = 0, af_filter: str = "") -> bool:
        if start_sec > 0:
            res = self.command(["loadfile", stream_url, "replace", -1, {"start": f"+{int(start_sec)}"}])
            if res.get("error") != "success":
                res = self.command(["loadfile", stream_url, "replace"])
        else:
            res = self.command(["loadfile", stream_url, "replace"])
        self.command(["set_property", "loop-file", "inf" if loop else "no"])
        self.command(["set_property", "af", af_filter])
        self.command(["set_property", "pause", False])
        return res.get("error") == "success"

    def seek_relative(self, delta_sec: int) -> bool:
        if not self.ipc_sock.exists():
            return False
        res = self.command(["seek", int(delta_sec), "relative"])
        return res.get("error") == "success"

    def get_position_and_duration(self) -> tuple[int, int]:
        if not self.ipc_sock.exists():
            return 0, 0
        pos_r = self.command(["get_property", "time-pos"])
        dur_r = self.command(["get_property", "duration"])
        pos = int(float(pos_r["data"])) if pos_r.get("error") == "success" and isinstance(pos_r.get("data"), (int, float)) else 0
        dur = int(float(dur_r["data"])) if dur_r.get("error") == "success" and isinstance(dur_r.get("data"), (int, float)) else 0
        return max(0, pos), max(0, dur)

    def set_dsp_filter(self, af_filter: str) -> None:
        if self.ipc_sock.exists():
            self.command(["set_property", "af", af_filter])

    def stop(self) -> None:
        with self._lock:
            self._kill_only_orphans_locked()
            if self.ipc_sock.exists():
                self.command(["stop"])

    def set_volume(self, volume: int, muted: bool = False) -> None:
        vol = max(0, min(100, int(volume)))
        if self.ipc_sock.exists():
            self.command(["set_property", "volume", vol])
            self.command(["set_property", "mute", bool(muted)])

    def get_icy_title(self) -> str:
        if not self.ipc_sock.exists():
            return ""
        meta = self.command(["get_property", "metadata"])
        data = meta.get("data")
        if isinstance(data, dict):
            for key in ("icy-title", "ICY-TITLE", "title", "TITLE"):
                val = str(data.get(key, "")).strip()
                if val:
                    return val
        return ""

    def is_actively_playing(self) -> bool:
        if not self.ipc_sock.exists():
            return False
        idle_resp = self.command(["get_property", "idle-active"])
        return idle_resp.get("error") == "success" and idle_resp.get("data") is False

    def shutdown(self) -> None:
        with self._lock:
            if self.ipc_sock.exists():
                self.command(["quit"])
            self._kill_stale_mpv_locked()


class LinuxPiBackend:
    """Maskinvare-backend for Raspberry Pi OS (PipeWire, BlueZ, shairport-sync, librespot og mpv)."""

    is_simulator = False

    def __init__(
        self,
        run_dir: Path,
        fallback_wav_path: Path,
        on_external_metadata: Callable[[str, dict[str, str]], None],
    ) -> None:
        self.run_dir = run_dir
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.artwork_dir = self.run_dir / "artwork"
        self.artwork_dir.mkdir(parents=True, exist_ok=True)
        self.fallback_wav_path = fallback_wav_path
        self.on_external_metadata = on_external_metadata
        self.mpv = MpvIpcController(self.run_dir / "mpv.sock")
        self._selected_sink = "auto"
        self._dsp_profile = "flat"
        self.cec_auto_wake = False
        self._bt_pairing_until = 0.0
        self._bt_timer: threading.Timer | None = None
        self._bt_agent_proc: subprocess.Popen[bytes] | None = None
        self._bt_streaming_active = False
        self._device_alias = os.environ.get("MIDIO_DEVICE_NAME", "Midio").strip() or "Midio"
        self._stop_event = threading.Event()

        self._ensure_bluetooth_ready()

        self._meta_pipe = Path(os.environ.get("MIDIO_SHAIRPORT_PIPE", str(self.run_dir / "shairport-meta")))
        self._meta_thread = threading.Thread(
            target=self._read_shairport_metadata_loop,
            name="shairport-meta-reader",
            daemon=True,
        )
        self._meta_thread.start()

        self._bt_monitor_thread = threading.Thread(
            target=self._monitor_bluetooth_audio_loop,
            name="bt-a2dp-monitor",
            daemon=True,
        )
        self._bt_monitor_thread.start()

    # --- Radio, Podkast, DSP & HDMI-CEC via mpv ---
    def play_stream(self, url: str, volume: int, muted: bool, loop: bool = False, start_sec: int = 0) -> bool:
        if self.cec_auto_wake:
            self.cec_power(True)
        af_str = DSP_PROFILES.get(self._dsp_profile, DSP_PROFILES["flat"])["af"]
        ok = self.mpv.play_url(url, loop=loop, start_sec=start_sec, af_filter=af_str)
        self.mpv.set_volume(volume, muted)
        return ok

    def seek_relative(self, delta_sec: int) -> bool:
        return self.mpv.seek_relative(delta_sec)

    def get_playback_progress(self) -> tuple[int, int]:
        return self.mpv.get_position_and_duration()

    def set_dsp_profile(self, profile: str) -> bool:
        if profile not in DSP_PROFILES:
            return False
        self._dsp_profile = profile
        self.mpv.set_dsp_filter(DSP_PROFILES[profile]["af"])
        return True

    def get_dsp_status(self) -> dict[str, Any]:
        return {
            "profile": self._dsp_profile,
            "active": self._dsp_profile,
            "profiles": [{"id": k, "label": v["label"]} for k, v in DSP_PROFILES.items()],
        }

    def cec_power(self, turn_on: bool) -> bool:
        if shutil.which("cec-ctl"):
            if turn_on:
                return self._run_quiet(["cec-ctl", "--playback", "--image-view-on"])
            return self._run_quiet(["cec-ctl", "--playback", "--standby", "--to", "0"])
        return False

    def get_cec_status(self) -> dict[str, Any]:
        return {
            "available": shutil.which("cec-ctl") is not None,
            "auto_wake": self.cec_auto_wake,
        }

    def play_fallback_alarm(self, volume: int) -> bool:
        return self.play_stream(str(self.fallback_wav_path), volume=volume, muted=False, loop=True)

    def stop_radio(self) -> None:
        self.mpv.stop()

    def is_stream_healthy(self) -> bool:
        return self.mpv.is_actively_playing()

    def get_radio_icy_title(self) -> str:
        return self.mpv.get_icy_title()

    # --- Avbryt andre kilder («Sist startet vinner») ---
    def interrupt_external_source(self, source_to_stop: str) -> None:
        if source_to_stop == "airplay":
            # Frigi aktiv AirPlay 2-strøm via D-Bus RemoteControl eller lett tjeneste-reload
            self._run_quiet([
                "dbus-send", "--system", "--type=method_call",
                "--dest=org.gnome.ShairportSync",
                "/org/gnome/ShairportSync",
                "org.gnome.ShairportSync.RemoteControl.Pause",
            ])
        elif source_to_stop == "spotify":
            self._run_quiet(["systemctl", "restart", "midio-librespot.service"])
        elif source_to_stop == "bluetooth":
            # Pause eventuelle aktive BlueZ MediaPlayer1-enheter
            self._pause_bluetooth_players()

    def _pause_bluetooth_players(self) -> None:
        out = self._run_capture(["busctl", "--system", "tree", "--list", "org.bluez"])
        for line in out.splitlines():
            path = line.strip()
            if "/player" in path:
                self._run_quiet([
                    "dbus-send", "--system", "--type=method_call",
                    "--dest=org.bluez", path,
                    "org.bluez.MediaPlayer1.Pause",
                ])

    # --- Volum & Lydutganger (PipeWire / PulseAudio / ALSA) ---
    def set_master_volume(self, volume: int, muted: bool) -> None:
        vol = max(0, min(100, int(volume)))
        self.mpv.set_volume(vol, muted)
        if shutil.which("wpctl"):
            self._run_quiet(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{vol / 100.0:.2f}"])
            self._run_quiet(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1" if muted else "0"])
        elif shutil.which("pactl"):
            self._run_quiet(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{vol}%"])
            self._run_quiet(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1" if muted else "0"])

    def list_audio_outputs(self) -> list[dict[str, Any]]:
        outputs: list[dict[str, Any]] = []
        if shutil.which("pactl"):
            raw = self._run_capture(["pactl", "-f", "json", "list", "sinks"])
            default_sink = self._run_capture(["pactl", "get-default-sink"]).strip()
            if raw:
                try:
                    sinks = json.loads(raw)
                    for s in sinks:
                        name = str(s.get("name", ""))
                        desc = str(s.get("description") or name)
                        outputs.append({
                            "id": name,
                            "label": desc,
                            "type": self._classify_sink(name, desc),
                            "active": name == default_sink or name == self._selected_sink,
                        })
                except ValueError:
                    pass
        if not outputs and shutil.which("wpctl"):
            status = self._run_capture(["wpctl", "status"])
            in_sinks = False
            for line in status.splitlines():
                if "Sinks:" in line:
                    in_sinks = True
                    continue
                if in_sinks and ("Sources:" in line or "Filters:" in line or "Streams:" in line):
                    break
                if in_sinks:
                    m = re.search(r"(\*)?\s*(\d+)\.\s+(.+?)(?:\s+\[vol:|$)", line)
                    if m:
                        is_def = bool(m.group(1))
                        sink_id = m.group(2)
                        desc = m.group(3).strip()
                        outputs.append({
                            "id": sink_id,
                            "label": desc,
                            "type": self._classify_sink(sink_id, desc),
                            "active": is_def,
                        })
        if not outputs:
            outputs.append({
                "id": "alsa_default",
                "label": "Systemstandard lydutgang (ALSA/PipeWire)",
                "type": "dac",
                "active": True,
            })
        return outputs

    def select_audio_output(self, sink_id: str) -> bool:
        if not SINK_ID_RE.match(sink_id):
            return False
        self._selected_sink = sink_id
        if shutil.which("pactl") and not sink_id.isdigit():
            return self._run_quiet(["pactl", "set-default-sink", sink_id])
        if shutil.which("wpctl") and sink_id.isdigit():
            return self._run_quiet(["wpctl", "set-default", sink_id])
        return True

    @staticmethod
    def _classify_sink(name: str, desc: str) -> str:
        combined = f"{name} {desc}".lower()
        if any(k in combined for k in ("hifiberry", "iqaudio", "allo", "dac", "i2s")):
            return "i2s_dac"
        if "usb" in combined:
            return "usb_dac"
        if "hdmi" in combined:
            return "hdmi"
        if any(k in combined for k in ("headphone", "bcm2835", "analog", "3.5")):
            return "minijack"
        return "audio"

    # --- Bluetooth A2DP (BlueZ + Headless NoInputNoOutput Agent) ---
    def _ensure_bluetooth_ready(self) -> None:
        if not shutil.which("bluetoothctl"):
            return
        if Path("/usr/sbin/rfkill").is_file():
            self._run_quiet(["sudo", "-n", "/usr/sbin/rfkill", "unblock", "bluetooth"])
        time.sleep(0.3)
        self._run_quiet(["bluetoothctl", "power", "on"])
        self._run_quiet(["bluetoothctl", "system-alias", self._device_alias])
        self._run_quiet(["bluetoothctl", "discoverable", "off"])
        self._run_quiet(["bluetoothctl", "pairable", "off"])

    def _stop_bt_agent(self) -> None:
        if self._bt_agent_proc is not None and self._bt_agent_proc.poll() is None:
            try:
                self._bt_agent_proc.terminate()
                self._bt_agent_proc.wait(timeout=1.0)
            except (OSError, subprocess.SubprocessError):
                try:
                    self._bt_agent_proc.kill()
                except OSError:
                    pass
        self._bt_agent_proc = None

    def start_bluetooth_pairing(self, duration_sec: int = 120) -> dict[str, Any]:
        dur = max(30, min(300, int(duration_sec)))
        self._bt_pairing_until = time.time() + dur
        if Path("/usr/sbin/rfkill").is_file():
            self._run_quiet(["sudo", "-n", "/usr/sbin/rfkill", "unblock", "bluetooth"])
        if shutil.which("bluetoothctl"):
            self._run_quiet(["bluetoothctl", "power", "on"])
            self._run_quiet(["bluetoothctl", "system-alias", self._device_alias])
            self._run_quiet(["bluetoothctl", "pairable", "on"])
            self._run_quiet(["bluetoothctl", "discoverable", "on"])

        # Start PIN-fri headless paringsagent (NoInputNoOutput) kun mens 2-minuttersvinduet er åpent
        self._stop_bt_agent()
        if shutil.which("bt-agent"):
            try:
                self._bt_agent_proc = subprocess.Popen(
                    ["bt-agent", "--capability=NoInputNoOutput"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError:
                self._bt_agent_proc = None

        if self._bt_timer is not None:
            self._bt_timer.cancel()
        self._bt_timer = threading.Timer(dur, self.stop_bluetooth_pairing)
        self._bt_timer.daemon = True
        self._bt_timer.start()
        return self.bluetooth_status()

    def stop_bluetooth_pairing(self) -> dict[str, Any]:
        self._bt_pairing_until = 0.0
        self._stop_bt_agent()
        if shutil.which("bluetoothctl"):
            # Marker ny-parede enheter som klarerte (trusted) slik at de kan koble til igjen senere
            self._trust_all_paired_devices()
            self._run_quiet(["bluetoothctl", "discoverable", "off"])
            self._run_quiet(["bluetoothctl", "pairable", "off"])
        return self.bluetooth_status()

    def _trust_all_paired_devices(self) -> None:
        raw = self._run_capture(["bluetoothctl", "devices", "Paired"])
        for line in raw.splitlines():
            parts = line.strip().split(" ", 2)
            if len(parts) >= 3 and parts[0] == "Device" and MAC_RE.match(parts[1]):
                mac = parts[1]
                info = self._run_capture(["bluetoothctl", "info", mac])
                if "Trusted: no" in info:
                    self._run_quiet(["bluetoothctl", "trust", mac])

    def bluetooth_status(self) -> dict[str, Any]:
        remaining = max(0, int(self._bt_pairing_until - time.time()))
        if remaining == 0 and self._bt_agent_proc is not None:
            self._stop_bt_agent()
        devices: list[dict[str, Any]] = []
        if shutil.which("bluetoothctl"):
            raw = self._run_capture(["bluetoothctl", "devices", "Paired"])
            for line in raw.splitlines():
                parts = line.strip().split(" ", 2)
                if len(parts) >= 3 and parts[0] == "Device" and MAC_RE.match(parts[1]):
                    mac = parts[1]
                    name = parts[2].strip()
                    info = self._run_capture(["bluetoothctl", "info", mac])
                    if "Trusted: no" in info:
                        self._run_quiet(["bluetoothctl", "trust", mac])
                    connected = "Connected: yes" in info
                    devices.append({"mac": mac, "name": name, "connected": connected})
        return {
            "pairing_active": remaining > 0,
            "pairing_remaining_sec": remaining,
            "devices": devices,
        }

    def _monitor_bluetooth_audio_loop(self) -> None:
        """Overvåker aktiv A2DP-lydstrøm og AVRCP-låtinfo («Sist startet vinner»)."""
        last_title = ""
        last_artist = ""
        while not self._stop_event.is_set():
            time.sleep(2.5)
            if not shutil.which("busctl"):
                continue
            tree = self._run_capture(["busctl", "--system", "tree", "--list", "org.bluez"])
            if "/dev_" not in tree:
                if self._bt_streaming_active:
                    self._bt_streaming_active = False
                    last_title, last_artist = "", ""
                    self.on_external_metadata("bluetooth", {"_event": "stop"})
                continue

            transport_paths = [ln.strip() for ln in tree.splitlines() if "/fd" in ln]
            player_paths = [ln.strip() for ln in tree.splitlines() if "/player" in ln]

            is_active = False
            for tp in transport_paths:
                state_out = self._run_capture([
                    "busctl", "--system", "get-property", "org.bluez", tp,
                    "org.bluez.MediaTransport1", "State",
                ])
                if '"active"' in state_out:
                    is_active = True
                    break

            if is_active:
                title, artist, album = "", "", ""
                for pp in player_paths:
                    track_out = self._run_capture([
                        "busctl", "--system", "get-property", "org.bluez", pp,
                        "org.bluez.MediaPlayer1", "Track",
                    ])
                    m_title = re.search(r'"Title"\s+s\s+"([^"]*)"', track_out)
                    m_artist = re.search(r'"Artist"\s+s\s+"([^"]*)"', track_out)
                    m_album = re.search(r'"Album"\s+s\s+"([^"]*)"', track_out)
                    if m_title:
                        title = m_title.group(1).strip()
                    if m_artist:
                        artist = m_artist.group(1).strip()
                    if m_album:
                        album = m_album.group(1).strip()
                    if title or artist:
                        break

                if not self._bt_streaming_active or title != last_title or artist != last_artist:
                    self._bt_streaming_active = True
                    last_title, last_artist = title, artist
                    self.on_external_metadata("bluetooth", {
                        "_event": "start",
                        "title": title or "Strømmer via Bluetooth A2DP",
                        "artist": artist or "Bluetooth Audio",
                        "album": album,
                    })
            elif self._bt_streaming_active:
                self._bt_streaming_active = False
                last_title, last_artist = "", ""
                self.on_external_metadata("bluetooth", {"_event": "stop"})

    def remove_bluetooth_device(self, mac: str) -> bool:
        if not MAC_RE.match(mac):
            return False
        if shutil.which("bluetoothctl"):
            return self._run_quiet(["bluetoothctl", "remove", mac])
        return False

    # --- AirPlay 2 shairport-sync metadata-leser ---
    def _read_shairport_metadata_loop(self) -> None:
        current: dict[str, str] = {"title": "", "artist": "", "album": ""}
        while not self._stop_event.is_set():
            if not self._meta_pipe.exists():
                time.sleep(2.0)
                continue
            try:
                with open(self._meta_pipe, "r", encoding="utf-8", errors="replace") as pipe:
                    buf = ""
                    for line in pipe:
                        if self._stop_event.is_set():
                            break
                        buf += line
                        if "</item>" in buf:
                            for m in SHAIRPORT_ITEM_RE.finditer(buf):
                                code_hex, b64_data = m.group(2), (m.group(3) or "").strip()
                                code = bytes.fromhex(code_hex).decode("ascii", errors="ignore")
                                raw = base64.b64decode(b64_data) if b64_data else b""
                                if code == "minm":
                                    current["title"] = raw.decode("utf-8", errors="replace")
                                elif code == "asar":
                                    current["artist"] = raw.decode("utf-8", errors="replace")
                                elif code == "asal":
                                    current["album"] = raw.decode("utf-8", errors="replace")
                                elif code == "PICT" and 16 < len(raw) < 4_000_000:
                                    art_file = self.artwork_dir / "airplay_cover.bin"
                                    art_file.write_bytes(raw)
                                    current["artwork"] = "airplay_cover.bin"
                                if code in {"minm", "asar", "PICT"}:
                                    self.on_external_metadata("airplay", dict(current))
                            buf = ""
            except OSError:
                time.sleep(2.0)

    @staticmethod
    def _run_quiet(cmd: list[str]) -> bool:
        try:
            res = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=4,
                check=False,
            )
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    @staticmethod
    def _run_capture(cmd: list[str]) -> str:
        try:
            res = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=4,
                check=False,
                text=True,
            )
            return res.stdout or ""
        except (OSError, subprocess.SubprocessError):
            return ""

    def shutdown(self) -> None:
        self._stop_event.set()
        if self._bt_timer is not None:
            self._bt_timer.cancel()
        self._stop_bt_agent()
        self.mpv.shutdown()
