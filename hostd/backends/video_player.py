"""HDMI TV- og Videomotor for Midio: YouTube/HLS/NRK (yt-dlp + mpv DRM/KMS), Lokale filmer, Nettleser-skjermdeling, AirPlay TV (UxPlay) og DLNA."""

from __future__ import annotations

import json
import logging
import os
import shutil
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger("midio.video")

VIDEO_EXTENSIONS = {".mp4", ".mkv", ".mov", ".m4v", ".webm"}


def detect_hdmi_displays() -> dict[str, Any]:
    """Leser tilkoblede HDMI-skjermer direkte fra Linux DRM sysfs (/sys/class/drm)."""
    drm_root = Path("/sys/class/drm")
    connectors: list[dict[str, str]] = []
    connected_any = False
    preferred_mode = ""

    if drm_root.is_dir():
        for entry in sorted(drm_root.glob("card*-HDMI-*")):
            status_file = entry / "status"
            modes_file = entry / "modes"
            try:
                st = status_file.read_text(encoding="utf-8").strip() if status_file.is_file() else "unknown"
            except OSError:
                st = "unknown"
            top_mode = ""
            if modes_file.is_file():
                try:
                    lines = [m.strip() for m in modes_file.read_text(encoding="utf-8").splitlines() if m.strip()]
                    if lines:
                        top_mode = lines[0]
                except OSError:
                    pass
            if st == "connected":
                connected_any = True
                if top_mode and not preferred_mode:
                    preferred_mode = top_mode
            connectors.append({
                "port": entry.name,
                "status": st,
                "mode": top_mode,
            })

    return {
        "connected": connected_any,
        "resolution": preferred_mode or ("1920x1080 (Simulert)" if not connectors else ""),
        "connectors": connectors,
    }


def _is_low_memory_board() -> bool:
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                return (int(line.split()[1]) // 1024) < 1800
    except (OSError, ValueError):
        pass
    return False


class VideoController:
    """Styrer fullskjerms HDMI-video (mpv DRM/KMS), nettleser-skjermdeling, UxPlay (AirPlay Video) og DLNA."""

    def __init__(self, run_dir: Path, media_dir: Path, is_simulator: bool = False) -> None:
        self.run_dir = run_dir
        self.media_dir = media_dir
        self.is_simulator = is_simulator
        self.ipc_sock = self.run_dir / "mpv-video.sock"
        self.screencast_pipe = self.run_dir / "screencast.pipe"

        self._lock = threading.RLock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._pipe_keepalive_fd: int | None = None
        self._paused = False
        self._sim_playing = False
        self._sim_uxplay = True
        self._sim_dlna = True
        self._low_mem = _is_low_memory_board()
        if not self.is_simulator:
            with self._lock:
                self._terminate_mpv_locked()

    def _find_ytdlp(self) -> str:
        for candidate in ("/opt/midio-hostd-venv/bin/yt-dlp", shutil.which("yt-dlp") or ""):
            if candidate and Path(candidate).is_file():
                return candidate
        return ""

    def _ensure_mpv_video(self, low_latency: bool = False) -> bool:
        if self.is_simulator:
            return True
        if not shutil.which("mpv"):
            return False

        with self._lock:
            if not low_latency and self._proc is not None and self._proc.poll() is None and self.ipc_sock.exists():
                return True
            self._terminate_mpv_locked()

            self.run_dir.mkdir(parents=True, exist_ok=True)
            if self.ipc_sock.exists():
                try:
                    self.ipc_sock.unlink()
                except OSError:
                    pass

            # RPi 3 bruker maks 720p H.264 for jevn maskinvaredekoding på 1 GB RAM; RPi 4/5 bruker 1080p60
            max_h = 720 if self._low_mem else 1080
            ytdl_fmt = (
                f"bestvideo[height<={max_h}][vcodec^=avc]+bestaudio/"
                f"best[height<={max_h}][vcodec^=avc]/best[height<={max_h}]/best"
            )

            cmd = [
                "mpv",
                "--no-config",
                "--no-terminal",
                "--idle=yes",
                "--keep-open=no",
                "--fs",
                "--hwdec=auto-safe",
                "--vo=gpu,drm",
                f"--input-ipc-server={self.ipc_sock}",
            ]
            if low_latency:
                cmd.extend([
                    "--profile=low-latency",
                    "--cache=no",
                    "--untimed",
                ])
            else:
                cmd.extend([
                    "--cache=yes",
                    "--demuxer-max-bytes=12MiB" if self._low_mem else "--demuxer-max-bytes=32MiB",
                    f"--ytdl-format={ytdl_fmt}",
                ])
                ytdlp_bin = self._find_ytdlp()
                if ytdlp_bin:
                    cmd.append(f"--script-opts=ytdl_hook-ytdl_path={ytdlp_bin}")

            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            # Hold låsen til IPC-socket faktisk er opprettet (forhindrer dobbel mpv-instans)
            for _ in range(45):
                if self._proc.poll() is not None:
                    break
                if self.ipc_sock.exists():
                    return True
                time.sleep(0.1)
            return self.ipc_sock.exists()

    def _terminate_mpv_locked(self) -> None:
        if self._pipe_keepalive_fd is not None:
            try:
                os.close(self._pipe_keepalive_fd)
            except OSError:
                pass
            self._pipe_keepalive_fd = None
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=1.5)
            except (OSError, subprocess.SubprocessError):
                try:
                    self._proc.kill()
                except OSError:
                    pass
        self._proc = None

        marker = f"--input-ipc-server={self.ipc_sock}".encode("utf-8")
        own_pid = os.getpid()
        proc_root = Path("/proc")
        if proc_root.is_dir():
            for entry in proc_root.iterdir():
                if not entry.name.isdigit() or int(entry.name) == own_pid:
                    continue
                try:
                    raw_cmd = (entry / "cmdline").read_bytes()
                    if marker in raw_cmd and b"mpv" in raw_cmd:
                        os.kill(int(entry.name), signal.SIGTERM)
                except OSError:
                    pass

        if self.ipc_sock.exists():
            try:
                self.ipc_sock.unlink()
            except OSError:
                pass

    def _ipc_cmd(self, args: list[Any]) -> dict[str, Any]:
        if self.is_simulator:
            return {"error": "success"}
        if not self.ipc_sock.exists():
            return {"error": "not_running"}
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
                    parsed = json.loads(line)
                    if "error" in parsed:
                        return parsed
        except (OSError, json.JSONDecodeError) as exc:
            return {"error": str(exc)}
        return {"error": "empty"}

    def play_video(self, target: str, volume: int = 65, muted: bool = False) -> bool:
        """Starter avspilling av offentlig video-URL eller lokal filmfil på HDMI."""
        if not target or target.startswith("-"):
            return False
        self._paused = False
        if self.is_simulator:
            self._sim_playing = True
            return True

        if not self._ensure_mpv_video(low_latency=False):
            return False
        res = self._ipc_cmd(["loadfile", target, "replace"])
        self._ipc_cmd(["set_property", "volume", max(0, min(100, int(volume)))])
        self._ipc_cmd(["set_property", "mute", bool(muted)])
        self._ipc_cmd(["set_property", "pause", False])
        return res.get("error") == "success"

    def start_screencast_receiver(self, volume: int = 75, muted: bool = False) -> tuple[bool, str]:
        """Oppretter sanntids FIFO-rør for trådløs PC/Mac/Linux-skjermdeling fra nettleseren."""
        self.run_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self._terminate_mpv_locked()
            if self.screencast_pipe.exists():
                try:
                    self.screencast_pipe.unlink()
                except OSError:
                    pass
            os.mkfifo(self.screencast_pipe, 0o666)
            os.chmod(self.screencast_pipe, 0o666)
            # Hold FIFO åpen med O_RDWR så den ikke får EOF mellom nettleserens 250ms HTTP-chunks!
            self._pipe_keepalive_fd = os.open(str(self.screencast_pipe), os.O_RDWR | os.O_NONBLOCK)

        self._paused = False
        if self.is_simulator:
            self._sim_playing = True
            return True, str(self.screencast_pipe)

        if not self._ensure_mpv_video(low_latency=True):
            return False, ""
        self._ipc_cmd(["loadfile", str(self.screencast_pipe), "replace"])
        self._ipc_cmd(["set_property", "volume", max(0, min(100, int(volume)))])
        self._ipc_cmd(["set_property", "mute", bool(muted)])
        return True, str(self.screencast_pipe)

    def toggle_pause(self) -> bool:
        self._paused = not self._paused
        if not self.is_simulator:
            self._ipc_cmd(["set_property", "pause", self._paused])
        return self._paused

    def seek_relative(self, delta_sec: int) -> bool:
        if self.is_simulator:
            return True
        res = self._ipc_cmd(["seek", int(delta_sec), "relative"])
        return res.get("error") == "success"

    def cycle_subtitles(self) -> bool:
        if self.is_simulator:
            return True
        return self._ipc_cmd(["cycle", "sub"]).get("error") == "success"

    def cycle_audio_track(self) -> bool:
        if self.is_simulator:
            return True
        return self._ipc_cmd(["cycle", "audio"]).get("error") == "success"

    def set_volume(self, volume: int, muted: bool = False) -> None:
        if self.is_simulator:
            return
        self._ipc_cmd(["set_property", "volume", max(0, min(100, int(volume)))])
        self._ipc_cmd(["set_property", "mute", bool(muted)])

    def stop(self) -> None:
        self._paused = False
        self._sim_playing = False
        with self._lock:
            self._terminate_mpv_locked()
            if self.screencast_pipe.exists():
                try:
                    self.screencast_pipe.unlink()
                except OSError:
                    pass

    def list_local_videos(self) -> list[dict[str, Any]]:
        """Finner lokale videofiler (.mp4, .mkv, .mov, .webm) i /var/lib/midio/owntone-media."""
        if self.is_simulator:
            return [
                {
                    "path": "/var/lib/midio/owntone-media/Demo_BigBuckBunny_1080p.mp4",
                    "title": "Demo Naturfilm 1080p (Simulator)",
                    "size_mb": 42.5,
                    "format": "MP4",
                }
            ]

        if not self.media_dir.is_dir():
            return []

        base = self.media_dir.resolve()
        items: list[dict[str, Any]] = []
        for root_str, _dirs, files in os.walk(base):
            root_path = Path(root_str).resolve()
            if base != root_path and base not in root_path.parents:
                continue
            rel_depth = len(root_path.relative_to(base).parts)
            if rel_depth > 3:
                continue
            for fname in sorted(files):
                fpath = (root_path / fname).resolve()
                if fpath.suffix.lower() in VIDEO_EXTENSIONS and fpath.is_file():
                    try:
                        sz_mb = round(fpath.stat().st_size / (1024 * 1024), 1)
                    except OSError:
                        sz_mb = 0.0
                    items.append({
                        "path": str(fpath),
                        "title": fpath.stem.replace("_", " "),
                        "size_mb": sz_mb,
                        "format": fpath.suffix.lstrip(".").upper(),
                    })
                    if len(items) >= 80:
                        return items
        return items

    # --- AirPlay TV (UxPlay) & DLNA/UPnP (gmediarender) mottakertjenester ---
    def _service_active(self, unit_name: str) -> bool:
        try:
            res = subprocess.run(
                ["systemctl", "is-active", unit_name],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            return res.stdout.strip() == "active"
        except (OSError, subprocess.SubprocessError):
            return False

    def set_receiver_service(self, receiver: str, enabled: bool) -> bool:
        if receiver not in {"uxplay", "dlna"}:
            return False
        if self.is_simulator:
            if receiver == "uxplay":
                self._sim_uxplay = enabled
            else:
                self._sim_dlna = enabled
            return True

        unit = "midio-uxplay.service" if receiver == "uxplay" else "midio-dlna.service"
        action = "start" if enabled else "stop"
        try:
            res = subprocess.run(
                ["sudo", "-n", "/usr/bin/systemctl", action, unit],
                capture_output=True,
                timeout=4.0,
                check=False,
            )
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def status(self) -> dict[str, Any]:
        hdmi = detect_hdmi_displays()
        if self.is_simulator:
            ux_installed, ux_active = True, self._sim_uxplay
            dlna_installed, dlna_active = True, self._sim_dlna
            ytdlp_installed = True
        else:
            ux_installed = shutil.which("uxplay") is not None
            ux_active = ux_installed and self._service_active("midio-uxplay.service")
            dlna_installed = shutil.which("gmediarender") is not None
            dlna_active = dlna_installed and self._service_active("midio-dlna.service")
            ytdlp_installed = bool(self._find_ytdlp())

        return {
            "hdmi": hdmi,
            "max_resolution": "720p H.264 (RPi 3)" if self._low_mem else "1080p60 (RPi 4/5)",
            "paused": self._paused,
            "ytdlp_installed": ytdlp_installed,
            "uxplay": {
                "installed": ux_installed,
                "active": ux_active,
            },
            "dlna": {
                "installed": dlna_installed,
                "active": dlna_active,
            },
        }
