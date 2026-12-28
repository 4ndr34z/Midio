"""HDMI TV-, Video- og Møteromsmotor for Midio:
- Møteromsmodus vs. Hjemmemodus med roterende 4-sifret Rom-PIN og OLED-sikret HDMI-velkomstskjerm (Standby HUD)
- Apple AirPlay TV (UxPlay DRM/KMS + fast port 7000 + PIN-synkronisering) + Bluetooth LE Nærhetsfyr (0x004C)
- Windows 10/11 (Win+K) & Linux GNOME Trådløs Skjerm via MS-MICE (TCP 7250 + _display._tcp + Wi-Fi P2P IE + WFD RTSP M1-M7)
- Universell 1-klikks Nettleser-skjermdeling (/cast med H.264 maskinvaredekoding), YouTube/HLS (yt-dlp) og lokale filmer.
"""

from __future__ import annotations

import ctypes
import datetime as dt
import fcntl
import json
import logging
import mmap
import os
import queue
import secrets
import select
import shutil
import signal
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from hostd.backends.ble_proximity import AirPlayBleProximityBeacon, detect_primary_lan_ipv4
from hostd.backends.hdmi_hud import (
    DEFAULT_CONFERENCE_TEXTS,
    build_channel_strip_band_svg,
    build_now_playing_viz_card_svg,
    compute_oled_pixel_shift,
    render_qr_svg,
    sanitize_conference_texts,
    write_conference_hud_atomic,
    write_now_playing_hud_atomic,
)
from hostd.backends.mice_miracast import MiceMiracastReceiver
from hostd.backends.usb_hotspot import UsbHotspotManager
from hostd.tv_widgets import TvWidgetsManager

logger = logging.getLogger("midio.video")

VIDEO_EXTENSIONS = {".mp4", ".mkv", ".mov", ".m4v", ".webm"}
# UxPlay -p 7050 bruker TCP 7050 for H.264 mirroring (raop_rtp_mirror) og TCP 7051 for RTSP kontroll (0 kollisjon med shairport-sync på :7000)
AIRPLAY_VIDEO_PORT = 7050
AIRPLAY_MIRROR_PORT = 7050
AIRPLAY_RTSP_PORT = 7051
_PROBE_HDMI_HOOK = Path(__file__).resolve().parent.parent / "hooks" / "probe_hdmi.py"
_WEBRTC_RECEIVER_HOOK = Path(__file__).resolve().parent.parent / "hooks" / "webrtc_receiver.py"
_last_hdmi_probe_ts = 0.0
_hdmi_probe_lock = threading.Lock()


def _lock_optical_dvd_speed(dev_path: str, rate_kb: int = 2077) -> None:
    """Låser fysisk USB DVD-drev til stillegående ~1.5x (2077 kB/s = 16.6 Mbps) via SCSI MMC SET STREAMING (0xB6) og SET CD SPEED (0xBB).

    Forhindrer både 8x spin-up strømsjokk (>1.2 A) som utløser USB over-current på Raspberry Pi 4,
    og unngår Linux CDROM_SELECT_SPEED (0x5322) som feilaktig multipliserer med 177 kB/s (CD 1x = 354 kB/s -> hakking på DVD!).
    Bruker 4096-byte sidejustert mmap-buffer for SG_IO så USB/PATA-broer (f.eks. Super Top 14cd:6600) aldri fryser ved sidegrenser.
    """
    if not dev_path or not dev_path.startswith("/dev/"):
        return
    clamped_kb = max(1385, min(2770, int(rate_kb or 2077)))

    class _DvdSgIoHdr(ctypes.Structure):
        _fields_ = [
            ("interface_id", ctypes.c_int),
            ("dxfer_direction", ctypes.c_int),
            ("cmd_len", ctypes.c_ubyte),
            ("mx_sb_len", ctypes.c_ubyte),
            ("iovec_count", ctypes.c_ushort),
            ("dxfer_len", ctypes.c_uint),
            ("dxferp", ctypes.c_void_p),
            ("cmdp", ctypes.c_void_p),
            ("sbp", ctypes.c_void_p),
            ("timeout", ctypes.c_uint),
            ("flags", ctypes.c_uint),
            ("pack_id", ctypes.c_int),
            ("usr_ptr", ctypes.c_void_p),
            ("status", ctypes.c_ubyte),
            ("masked_status", ctypes.c_ubyte),
            ("msg_status", ctypes.c_ubyte),
            ("sb_len_wr", ctypes.c_ubyte),
            ("host_status", ctypes.c_ushort),
            ("driver_status", ctypes.c_ushort),
            ("resid", ctypes.c_int),
            ("duration", ctypes.c_uint),
            ("info", ctypes.c_uint),
        ]

    fd = -1
    mm_buf: mmap.mmap | None = None
    c_desc: Any = None
    try:
        try:
            fd = os.open(dev_path, os.O_RDWR | os.O_NONBLOCK)
        except OSError:
            fd = os.open(dev_path, os.O_RDONLY | os.O_NONBLOCK)

        # 1) SCSI MMC SET CD SPEED (0xBB) med eksplisitt kB/s i big-endian (2077 kB/s = 16.6 Mbps)
        try:
            hi_b = (clamped_kb >> 8) & 0xFF
            lo_b = clamped_kb & 0xFF
            cdb_spd = (ctypes.c_ubyte * 12)(0xBB, 0x00, hi_b, lo_b, 0xFF, 0xFF, 0, 0, 0, 0, 0, 0)
            sense_spd = (ctypes.c_ubyte * 32)()
            hdr_spd = _DvdSgIoHdr()
            hdr_spd.interface_id = ord("S")
            hdr_spd.dxfer_direction = -1  # SG_DXFER_NONE
            hdr_spd.cmd_len = 12
            hdr_spd.mx_sb_len = 32
            hdr_spd.dxfer_len = 0
            hdr_spd.dxferp = 0
            hdr_spd.cmdp = ctypes.addressof(cdb_spd)
            hdr_spd.sbp = ctypes.addressof(sense_spd)
            hdr_spd.timeout = 3500
            fcntl.ioctl(fd, 0x2285, hdr_spd)
        except OSError:
            pass

        # 2) SCSI MMC SET STREAMING (0xB6) i 4096-byte sidejustert mmap-buffer (phys_seg=1)
        mm_buf = mmap.mmap(-1, 4096)
        mm_buf[:28] = b"\x00" * 28
        mm_buf[4:28] = struct.pack(">IIIIII", 0, 0x7FFFFFFF, clamped_kb, 1000, clamped_kb, 1000)
        c_desc = (ctypes.c_ubyte * 28).from_buffer(mm_buf)
        cdb = (ctypes.c_ubyte * 12)(0xB6, 0, 0, 0, 0, 0, 0, 0, 0, 0, 28, 0)
        sense = (ctypes.c_ubyte * 32)()
        hdr = _DvdSgIoHdr()
        hdr.interface_id = ord("S")
        hdr.dxfer_direction = -2  # SG_DXFER_TO_DEV
        hdr.cmd_len = 12
        hdr.mx_sb_len = 32
        hdr.dxfer_len = 28
        hdr.dxferp = ctypes.addressof(c_desc)
        hdr.cmdp = ctypes.addressof(cdb)
        hdr.sbp = ctypes.addressof(sense)
        hdr.timeout = 4000
        fcntl.ioctl(fd, 0x2285, hdr)
    except OSError:
        pass
    finally:
        del c_desc
        if mm_buf is not None:
            try:
                mm_buf.close()
            except (OSError, BufferError):
                pass
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def probe_hdmi_hotplug(force: bool = False) -> None:
    """Vekker DDC/EDID på Raspberry Pi vc4 når micro-HDMI-overgang eller 4K-TV ikke holder HPD høy."""
    global _last_hdmi_probe_ts
    drm_root = Path("/sys/class/drm")
    if not drm_root.is_dir() or not _PROBE_HDMI_HOOK.is_file():
        return
    now = time.monotonic()
    with _hdmi_probe_lock:
        if not force and (now - _last_hdmi_probe_ts) < 12.0:
            return
        _last_hdmi_probe_ts = now
    try:
        subprocess.run(
            ["sudo", "-n", "/usr/bin/python3", str(_PROBE_HDMI_HOOK)],
            capture_output=True,
            timeout=3.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def _choose_safe_drm_mode(modes: list[str], low_mem: bool = False) -> tuple[str, str]:
    """Velger stabil 1080p60 (eller 720p60 på RPi 3) slik at 4K@60Hz / 1080p@120Hz ikke avvises av vc4-kjernen."""
    if not modes:
        return "", ""
    target_res = "1280x720" if low_mem else "1920x1080"
    fallback_res = "1920x1080" if low_mem else "1280x720"
    clean_modes = [m.strip() for m in modes if m.strip()]
    if target_res in clean_modes:
        return target_res, f"{target_res}@60"
    if fallback_res in clean_modes:
        return fallback_res, f"{fallback_res}@60"
    for cand in clean_modes:
        if "i" in cand:
            continue
        parts = cand.split("x", 1)
        if len(parts) == 2 and parts[0].isdigit() and int(parts[0]) <= 1920:
            return cand, f"{cand}@60"
    return clean_modes[0], clean_modes[0]


_PHYSICAL_DRM_PREFIXES = ("HDMI", "DP", "eDP", "DVI", "VGA")


def _drm_connector_priority(conn_name: str) -> int:
    for idx, pfx in enumerate(_PHYSICAL_DRM_PREFIXES):
        if conn_name.startswith(pfx):
            return idx
    return 99


def detect_hdmi_displays(allow_probe: bool = False) -> dict[str, Any]:
    """Leser tilkoblede skjermer (HDMI, DP, eDP, DVI, VGA) direkte fra Linux DRM sysfs (/sys/class/drm)."""
    drm_root = Path("/sys/class/drm")
    connectors: list[dict[str, str]] = []
    connected_any = False
    preferred_mode = ""
    drm_device = ""
    drm_connector = ""
    safe_drm_mode = ""
    low_mem = _is_low_memory_board()

    def _scan() -> None:
        nonlocal connectors, connected_any, preferred_mode, drm_device, drm_connector, safe_drm_mode
        connectors = []
        connected_any = False
        preferred_mode = ""
        drm_device = ""
        drm_connector = ""
        safe_drm_mode = ""
        if not drm_root.is_dir():
            return
        candidates: list[Path] = []
        for entry in drm_root.glob("card*-*"):
            if not entry.is_dir() or "-" not in entry.name:
                continue
            _card, conn_p = entry.name.split("-", 1)
            if conn_p.startswith(_PHYSICAL_DRM_PREFIXES):
                candidates.append(entry)
        candidates.sort(key=lambda p: (_drm_connector_priority(p.name.split("-", 1)[1]), p.name))

        for entry in candidates:
            status_file = entry / "status"
            modes_file = entry / "modes"
            try:
                st = status_file.read_text(encoding="utf-8").strip() if status_file.is_file() else "unknown"
            except OSError:
                st = "unknown"
            lines: list[str] = []
            if modes_file.is_file():
                try:
                    lines = [m.strip() for m in modes_file.read_text(encoding="utf-8").splitlines() if m.strip()]
                except OSError:
                    pass
            top_mode = lines[0] if lines else ""
            disp_res, mpv_mode = _choose_safe_drm_mode(lines, low_mem=low_mem)
            if st == "connected":
                connected_any = True
                if not drm_connector and "-" in entry.name:
                    card_part, conn_part = entry.name.split("-", 1)
                    dev_candidate = f"/dev/dri/{card_part}"
                    if Path(dev_candidate).exists():
                        drm_device = dev_candidate
                        drm_connector = conn_part
                        safe_drm_mode = mpv_mode
                if not preferred_mode:
                    if disp_res and top_mode and disp_res != top_mode:
                        preferred_mode = f"{disp_res} @ 60Hz ({top_mode} TV)"
                    else:
                        preferred_mode = disp_res or top_mode
            connectors.append({
                "port": entry.name,
                "status": st,
                "mode": disp_res or top_mode,
            })

    _scan()
    if allow_probe and connectors and not connected_any:
        probe_hdmi_hotplug(force=False)
        _scan()

    return {
        "connected": connected_any,
        "resolution": preferred_mode or ("1920x1080 (Simulert)" if not connectors else ""),
        "drm_device": drm_device,
        "drm_connector": drm_connector,
        "safe_drm_mode": safe_drm_mode,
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


def _is_bcm2712_board() -> bool:
    """Sjekker om verten er Raspberry Pi 5 (BCM2712 med dedikert rpi-hevc-dec uten eldre v4l2m2m-feil)."""
    try:
        compat = Path("/proc/device-tree/compatible").read_bytes().lower()
        return b"bcm2712" in compat
    except OSError:
        return False


def _has_established_tcp_on_port(local_port: int) -> bool:
    """Lynrask (0.08 ms, null subprosesser) sjekk av eksterne AirPlay TCP-tilkoblinger på port 7000."""
    hex_port = f"{int(local_port):04X}"
    for proc_file in ("/proc/net/tcp", "/proc/net/tcp6"):
        p = Path(proc_file)
        if not p.is_file():
            continue
        try:
            for line in p.read_text(encoding="utf-8", errors="ignore").splitlines()[1:]:
                cols = line.split()
                if len(cols) >= 4 and cols[3] == "01":  # 01 = TCP_ESTABLISHED
                    loc = cols[1]
                    rem = cols[2]
                    if ":" not in loc or ":" not in rem:
                        continue
                    loc_ip_hex, loc_p_hex = loc.split(":", 1)
                    rem_ip_hex, _rem_p_hex = rem.split(":", 1)
                    if loc_p_hex.upper() != hex_port:
                        continue
                    # Ignorer lokale helsesjekker/OwnTone-prober fra samme boks eller loopback (0100007F)
                    if loc_ip_hex == rem_ip_hex or rem_ip_hex.upper().endswith("0100007F"):
                        continue
                    return True
        except OSError:
            continue
    return False


class _ScreencastBridge:
    """Sikker UNIX-socket (/run/midio/screencast.sock) -> lokal 127.0.0.1 HTTP-strøm for mpv (/cast).

    Omgår Linux fs.protected_fifos mellom Docker non-root (UID 10001) og hostd,
    unngår 64 KB FIFO partial-write korrupsjon, og bufrer WebM-header-chunk til mpv kobler til.
    """

    def __init__(self, sock_path: Path) -> None:
        self.sock_path = sock_path
        self._stop = threading.Event()
        self._queue: queue.Queue[bytes | None] = queue.Queue(maxsize=20)
        self._header_chunk: bytes = b""
        self._header_lock = threading.Lock()
        self._unix_srv: socket.socket | None = None
        self._tcp_srv: socket.socket | None = None
        self._active_mpv_conn: socket.socket | None = None
        self._conn_lock = threading.Lock()
        self._path_token = secrets.token_hex(12)
        self._stream_url = ""
        self.last_rx_mono = time.monotonic()

    def queued_chunks(self) -> int:
        return self._queue.qsize()

    def start(self) -> str:
        self.sock_path.parent.mkdir(parents=True, exist_ok=True)
        if self.sock_path.exists():
            try:
                self.sock_path.unlink()
            except OSError:
                pass

        unix_srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        unix_srv.bind(str(self.sock_path))
        os.chmod(self.sock_path, 0o666)
        unix_srv.listen(16)
        unix_srv.settimeout(0.5)
        self._unix_srv = unix_srv

        tcp_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        tcp_srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        # Begrens loopback TCP-buffer kraftig (Linux lo auto-tuner ellers til 2.5+ MB = flere sekunder kø!)
        try:
            tcp_srv.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 32_768)
            tcp_srv.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 32_768)
        except OSError:
            pass
        tcp_srv.bind(("127.0.0.1", 0))
        tcp_port = int(tcp_srv.getsockname()[1])
        tcp_srv.listen(4)
        tcp_srv.settimeout(0.5)
        self._tcp_srv = tcp_srv

        self._stream_url = f"http://127.0.0.1:{tcp_port}/{self._path_token}.webm"
        threading.Thread(target=self._unix_accept_loop, name="midio-cast-unix", daemon=True).start()
        threading.Thread(target=self._http_serve_loop, name="midio-cast-http", daemon=True).start()
        return self._stream_url

    def _unix_accept_loop(self) -> None:
        while not self._stop.is_set():
            srv = self._unix_srv
            if srv is None:
                break
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                conn.settimeout(2.5)
                parts: list[bytes] = []
                total = 0
                while total < 3_000_000:
                    data = conn.recv(65536)
                    if not data:
                        break
                    parts.append(data)
                    total += len(data)
                if parts:
                    self.last_rx_mono = time.monotonic()
                    payload = b"".join(parts)
                    with self._header_lock:
                        if not self._header_chunk:
                            self._header_chunk = payload
                    try:
                        self._queue.put(payload, timeout=0.5)
                    except queue.Full:
                        # Slipp enkeltpakke kun dersom mpv er midlertidig overbelastet
                        pass
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def _http_serve_loop(self) -> None:
        expected_path = f"/{self._path_token}.webm"
        served_once = False
        while not self._stop.is_set():
            srv = self._tcp_srv
            if srv is None:
                break
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break

            with self._conn_lock:
                self._active_mpv_conn = conn
            try:
                try:
                    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    conn.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 32_768)
                except OSError:
                    pass
                conn.settimeout(3.0)
                req_buf = b""
                while b"\r\n\r\n" not in req_buf and len(req_buf) < 4096:
                    part = conn.recv(1024)
                    if not part:
                        break
                    req_buf += part
                first_line = req_buf.split(b"\r\n", 1)[0].decode("ascii", errors="replace")
                tokens = first_line.split()
                method = tokens[0].upper() if tokens else "GET"
                req_path = tokens[1].split("?", 1)[0] if len(tokens) > 1 else ""
                if req_path != expected_path:
                    conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                    continue

                conn.sendall(
                    b"HTTP/1.1 200 OK\r\n"
                    b"Content-Type: video/webm\r\n"
                    b"Cache-Control: no-store\r\n"
                    b"Connection: close\r\n\r\n"
                )
                if method == "HEAD":
                    continue

                conn.settimeout(5.0)
                if served_once:
                    with self._header_lock:
                        hdr = self._header_chunk
                    if hdr:
                        conn.sendall(hdr)
                served_once = True

                while not self._stop.is_set():
                    try:
                        chunk = self._queue.get(timeout=0.4)
                    except queue.Empty:
                        continue
                    if chunk is None:
                        break
                    conn.sendall(chunk)
            except OSError:
                pass
            finally:
                with self._conn_lock:
                    if self._active_mpv_conn is conn:
                        self._active_mpv_conn = None
                try:
                    conn.close()
                except OSError:
                    pass

    def stop(self) -> None:
        self._stop.set()
        for sock_attr in ("_unix_srv", "_tcp_srv"):
            s = getattr(self, sock_attr, None)
            setattr(self, sock_attr, None)
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass
        with self._conn_lock:
            c = self._active_mpv_conn
            self._active_mpv_conn = None
        if c is not None:
            try:
                c.close()
            except OSError:
                pass
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        if self.sock_path.exists():
            try:
                self.sock_path.unlink()
            except OSError:
                pass


class VideoController:
    """Styrer HDMI-video, Møteroms-velkomstskjerm (HUD), /cast, UxPlay + BLE-nærhet, MS-MICE/Miracast og DLNA."""

    def __init__(
        self,
        run_dir: Path,
        media_dir: Path,
        is_simulator: bool = False,
        state_dir: Path | None = None,
        device_name: str = "Midio",
        on_miracast_start: Callable[[str], None] | None = None,
        on_miracast_stop: Callable[[], None] | None = None,
        on_webrtc_stop: Callable[[], None] | None = None,
        on_video_stop: Callable[[], None] | None = None,
        get_now_playing_summary: Callable[[], str] | None = None,
        get_now_playing_display: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.run_dir = run_dir
        self.state_dir = state_dir or run_dir
        self.media_dir = media_dir
        self.is_simulator = is_simulator
        self.device_name = (device_name or "Midio").strip() or "Midio"
        self.on_miracast_start = on_miracast_start
        self.on_miracast_stop = on_miracast_stop
        self.on_webrtc_stop = on_webrtc_stop
        self.on_video_stop = on_video_stop
        self.get_now_playing_summary = get_now_playing_summary
        self.get_now_playing_display = get_now_playing_display

        self.ipc_sock = self.run_dir / "mpv-video.sock"
        self.mpv_log_path = self.run_dir / "mpv-video.log"
        self.webrtc_log_path = self.run_dir / "webrtc-cast.log"
        self.screencast_pipe = self.run_dir / "screencast.pipe"
        self.screencast_sock = self.run_dir / "screencast.sock"
        self.hud_svg_path = self.run_dir / "conference_hud.svg"
        self.uxplay_cfg_path = self.run_dir / "uxplay_config.json"
        self.uxplay_rc_path = self.run_dir / "uxplayrc"
        self.config_path = self.state_dir / "conference_config.json"

        self._lock = threading.RLock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._webrtc_proc: subprocess.Popen[bytes] | None = None
        self._pipe_keepalive_fd: int | None = None
        self._screencast_bridge: _ScreencastBridge | None = None
        self._paused = False
        self._live_speed = 1.0
        self._active_media_kind = "idle"  # idle | hud | video | screencast | webrtc | miracast
        self._sim_playing = False
        self._sim_uxplay = True
        self._sim_dlna = True
        self._low_mem = _is_low_memory_board()
        self._stop_event = threading.Event()
        self._hud_dirty_event = threading.Event()
        self._hud_last_dirty_ts = 0.0
        self._hud_display_mode = "conference"  # "conference" | "now_playing"

        # Møteroms- og nærhetskonfigurasjon
        self._mode = "home"  # "home" (ingen PIN) | "conference" (4-sifret roterende PIN + HUD)
        self._tv_ui_mode = "classic"  # "classic" (/dev/fb0 HUD) | "webapp" (interaktiv Wayland/Chromium TV-app)
        self._show_standby_hud = True
        self._hud_user_set = False
        self._ble_enabled = True
        self._mice_enabled = True
        self._room_name = f"{self.device_name} TV"
        self._custom_texts: dict[str, str] = dict(DEFAULT_CONFERENCE_TEXTS)
        self._pin_code = self._generate_pin()
        self._active_cast_token = ""
        self._last_hud_signature = ""
        self._uxplay_client_connected = False
        self._uxplay_connected_since = 0.0
        self._uxplay_paused_for_mpv = False
        self._tv_kiosk_paused_for_drm = False
        self._sim_tv_kiosk = False
        self._last_cinema_osd_state: dict[str, Any] | None = None
        self._osd_ipc_lock = threading.Lock()
        self._osd_ipc_sock: socket.socket | None = None
        self._osd_ipc_req_id = 100
        self._hdmi_was_connected = False
        self._webrtc_started_mono = 0.0
        self._video_started_mono = 0.0
        self._video_ever_loaded = False
        self._video_is_dvd = False
        self._dvd_audio_idx: int | None = None
        self._dvd_audio_synced = False
        self._play_seq = 0
        self._public_cast_url = os.environ.get("MIDIO_PUBLIC_CAST_URL", "").strip()
        self._cast_display_url = os.environ.get("MIDIO_CAST_DISPLAY_URL", "").strip()
        self._channel_strip: dict[str, Any] | None = None
        self._channel_strip_until = 0.0
        self._pending_strip_blit: dict[str, Any] | None = None
        self._pending_strip_clear = False
        self._strip_blit_event = threading.Event()
        self._announcement_banner: dict[str, Any] | None = None
        self._announcement_until = 0.0
        self._fb0_blit_lock = threading.Lock()
        self._saved_fb0_strip_bg: tuple[int, bytes] | None = None
        self._saved_fb0_viz_bg: tuple[tuple[int, int, int, int, int], bytes] | None = None
        self._full_hud_rendering = False
        self._last_np_meta: dict[str, str] = {"source": "radio", "accent_color": ""}
        self._fast_svg_libs: tuple[Any, Any, Any] | None | bool = None
        self._live_viz_snapshot: dict[str, Any] = {}

        if not self.is_simulator:
            probe_hdmi_hotplug(force=True)

        self._load_config()

        if not self.is_simulator:
            with self._lock:
                self._terminate_mpv_locked()

        self.ble_beacon = AirPlayBleProximityBeacon(
            airplay_port=AIRPLAY_RTSP_PORT,
            is_simulator=self.is_simulator,
        )
        self.mice_receiver = MiceMiracastReceiver(
            run_dir=self.run_dir,
            device_name=self.device_name,
            low_mem=self._low_mem,
            is_simulator=self.is_simulator,
            on_stream_start=self._handle_miracast_stream_start,
            on_stream_stop=self._handle_miracast_stream_stop,
        )
        self.usb_hotspot = UsbHotspotManager(
            state_dir=self.state_dir,
            device_name=self.device_name,
            is_simulator=self.is_simulator,
            on_state_change=self.notify_media_state_changed,
        )
        self.tv_widgets = TvWidgetsManager(
            state_dir=self.state_dir,
            is_simulator=self.is_simulator,
        )

        self._write_uxplayrc()
        self._reconcile_proximity_services()
        if self._tv_ui_mode == "webapp":
            threading.Thread(
                target=self._reconcile_tv_kiosk_service,
                name="midio-tv-kiosk-boot",
                daemon=True,
            ).start()

        self._hud_thread = threading.Thread(
            target=self._hud_and_drm_watchdog_loop,
            name="midio-hdmi-hud-drm",
            daemon=True,
        )
        self._hud_thread.start()

        self._strip_thread = threading.Thread(
            target=self._strip_blit_worker_loop,
            name="midio-strip-blitter",
            daemon=True,
        )
        self._strip_thread.start()

    @staticmethod
    def _generate_pin() -> str:
        return f"{secrets.randbelow(9000) + 1000:04d}"

    def _load_config(self) -> None:
        if not self.config_path.is_file():
            # Aktiver velkomstskjerm, BLE og MICE som standard når HDMI er tilkoblet eller i simulator
            hdmi = detect_hdmi_displays()
            has_tv = bool(hdmi.get("connected") or self.is_simulator)
            self._show_standby_hud = True
            self._ble_enabled = has_tv
            self._mice_enabled = has_tv
            return
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                mode = str(raw.get("mode") or "home").strip().lower()
                self._mode = "conference" if mode == "conference" else "home"
                ui_m = str(raw.get("tv_ui_mode") or "classic").strip().lower()
                self._tv_ui_mode = "webapp" if ui_m == "webapp" else "classic"
                if self.is_simulator and self._tv_ui_mode == "webapp":
                    self._sim_tv_kiosk = True
                self._hud_user_set = bool(raw.get("hud_user_set", False))
                if self._hud_user_set:
                    self._show_standby_hud = bool(raw.get("show_standby_hud", True))
                else:
                    # Vis alltid velkomstskjerm når TV er tilkoblet med mindre bruker eksplisitt har skrudd den av
                    self._show_standby_hud = True
                self._ble_enabled = bool(raw.get("ble_proximity", True))
                self._mice_enabled = bool(raw.get("mice_enabled", True))
                rname = str(raw.get("room_name") or "").strip()[:48]
                if rname:
                    self._room_name = rname
                cast_u = str(raw.get("cast_url") or "").strip()[:180]
                if cast_u.startswith(("http://", "https://")):
                    self._public_cast_url = cast_u
                cast_disp = str(raw.get("cast_display_url") or "").strip()[:96]
                if cast_disp:
                    self._cast_display_url = cast_disp
                if isinstance(raw.get("texts"), dict):
                    self._custom_texts = sanitize_conference_texts(raw.get("texts"))
        except (OSError, ValueError):
            pass

    def _save_config_locked(self) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "mode": self._mode,
                "tv_ui_mode": self._tv_ui_mode,
                "show_standby_hud": self._show_standby_hud,
                "hud_user_set": self._hud_user_set,
                "ble_proximity": self._ble_enabled,
                "mice_enabled": self._mice_enabled,
                "room_name": self._room_name,
                "cast_url": self._public_cast_url,
                "cast_display_url": self._cast_display_url,
                "texts": self._custom_texts,
            }
            tmp = self.config_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.config_path)
        except OSError as exc:
            logger.warning("Kunne ikke lagre conference_config.json: %s", exc)

    def _write_uxplayrc(self) -> None:
        """Skriver JSON-konfigurasjon for hostd/hooks/run_uxplay.py (håndterer mellomrom i navn og PIN trygt)."""
        try:
            self.run_dir.mkdir(parents=True, exist_ok=True)
            if self.uxplay_rc_path.exists():
                try:
                    self.uxplay_rc_path.unlink()
                except OSError:
                    pass
            clean_name = self._room_name.replace("\n", " ").replace("\r", " ").strip() or f"{self.device_name} TV"
            payload = {
                "room_name": clean_name,
                "port": AIRPLAY_VIDEO_PORT,
                "require_pin": self._mode == "conference",
                "pin_code": self._pin_code if (self._mode == "conference" and len(self._pin_code) == 4) else "",
            }
            tmp = self.uxplay_cfg_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.uxplay_cfg_path)
        except OSError as exc:
            logger.debug("Kunne ikke skrive uxplay_config.json: %s", exc)

    def _restart_uxplay_if_active(self) -> None:
        if self.is_simulator or not shutil.which("uxplay"):
            return
        with self._lock:
            if (
                self._uxplay_paused_for_mpv
                or self._uxplay_client_connected
                or self._active_media_kind in {"webrtc", "screencast", "miracast", "video"}
            ):
                # Beskytt pågående presentasjon/video mot at UxPlay stjeler DRM Master midt under visning
                return
        if self._service_active("midio-uxplay.service"):
            try:
                subprocess.run(
                    ["sudo", "-n", "/usr/bin/systemctl", "restart", "midio-uxplay.service"],
                    capture_output=True,
                    timeout=4.0,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                pass

    def _reconcile_proximity_services(self) -> None:
        with self._lock:
            want_ble = self._ble_enabled
            want_mice = self._mice_enabled
            rname = self._room_name

        self.mice_receiver.device_name = rname[:-3].strip() if rname.endswith(" TV") else rname
        if want_ble:
            self.ble_beacon.start()
        else:
            self.ble_beacon.stop()

        if want_mice:
            self.mice_receiver.start()
        else:
            self.mice_receiver.stop()

    def rotate_pin(self, restart_uxplay: bool = True) -> str:
        with self._lock:
            new_pin = self._generate_pin()
            while new_pin == self._pin_code:
                new_pin = self._generate_pin()
            self._pin_code = new_pin
            self._last_hud_signature = ""
            self._write_uxplayrc()
            need_ux_restart = restart_uxplay and (self._mode == "conference")
        if need_ux_restart:
            threading.Thread(target=self._restart_uxplay_if_active, daemon=True).start()
        return new_pin

    def verify_room_pin(self, candidate: str) -> bool:
        with self._lock:
            if self._mode != "conference":
                return True
            expected = self._pin_code
        cleaned = "".join(ch for ch in (candidate or "").strip() if ch.isdigit())
        if len(cleaned) != 4 or len(expected) != 4:
            return False
        return secrets.compare_digest(cleaned, expected)

    def verify_cast_token(self, candidate: str) -> bool:
        tok = (candidate or "").strip()
        if not tok:
            return False
        with self._lock:
            active_tok = self._active_cast_token
            is_cast = self._active_media_kind in {"screencast", "webrtc"}
        if not is_cast or not active_tok:
            return False
        return secrets.compare_digest(tok, active_tok)

    def fast_access_state(self, cast_token: str = "") -> dict[str, bool]:
        """Lynrask (0 subprosesser) tilgangssjekk for aktiv /cast (WebRTC og HTTP)."""
        tok = (cast_token or "").strip()
        with self._lock:
            require_pin = self._mode == "conference"
            ux_streaming = self._uxplay_client_connected
            active_tok = self._active_cast_token
            is_cast = self._active_media_kind in {"screencast", "webrtc"}
        owns_cast = bool(tok and is_cast and active_tok and secrets.compare_digest(tok, active_tok))
        return {
            "require_pin": require_pin,
            "uxplay_streaming": ux_streaming,
            "owns_cast": owns_cast,
        }

    def configure_conference(
        self,
        mode: str | None = None,
        show_standby_hud: bool | None = None,
        ble_proximity: bool | None = None,
        mice_enabled: bool | None = None,
        room_name: str | None = None,
        rotate_pin_now: bool = False,
        texts: dict[str, Any] | None = None,
        reset_texts: bool = False,
        cast_url: str | None = None,
        cast_display_url: str | None = None,
        tv_ui_mode: str | None = None,
    ) -> dict[str, Any]:
        uxplay_needs_reload = False
        auto_enable_uxplay = False
        ui_mode_changed = False

        with self._lock:
            prev_mode = self._mode
            prev_name = self._room_name
            prev_ui_mode = self._tv_ui_mode

            if tv_ui_mode is not None:
                clean_ui = str(tv_ui_mode).strip().lower()
                if clean_ui in {"classic", "webapp"}:
                    self._tv_ui_mode = clean_ui
                    if self._tv_ui_mode != prev_ui_mode:
                        ui_mode_changed = True

            if mode is not None:
                clean_m = str(mode).strip().lower()
                self._mode = "conference" if clean_m == "conference" else "home"
                if self._mode != prev_mode:
                    uxplay_needs_reload = True
                    if self._mode == "conference":
                        # Møteromsmodus slår automatisk på ny PIN, velkomstskjerm og nærhetsmottakere
                        self._pin_code = self._generate_pin()
                        if show_standby_hud is None:
                            self._show_standby_hud = True
                        if ble_proximity is None:
                            self._ble_enabled = True
                        if mice_enabled is None:
                            self._mice_enabled = True
                        auto_enable_uxplay = True
                    elif show_standby_hud is None and not self._hud_user_set:
                        self._show_standby_hud = True

            if show_standby_hud is not None:
                self._show_standby_hud = bool(show_standby_hud)
                self._hud_user_set = True
            if ble_proximity is not None:
                self._ble_enabled = bool(ble_proximity)
            if mice_enabled is not None:
                self._mice_enabled = bool(mice_enabled)
            if room_name is not None:
                cleaned_r = str(room_name).strip()[:48]
                if cleaned_r and cleaned_r != prev_name:
                    self._room_name = cleaned_r
                    uxplay_needs_reload = True
            if rotate_pin_now:
                self._pin_code = self._generate_pin()
                if self._mode == "conference":
                    uxplay_needs_reload = True
            if reset_texts:
                self._custom_texts = dict(DEFAULT_CONFERENCE_TEXTS)
            elif isinstance(texts, dict):
                merged = dict(self._custom_texts)
                merged.update(texts)
                self._custom_texts = sanitize_conference_texts(merged)
            if cast_url is not None:
                clean_cu = str(cast_url).strip()[:180]
                if not clean_cu:
                    self._public_cast_url = (os.environ.get("PUBLIC_CAST_URL") or "").strip()[:180]
                elif clean_cu.startswith(("http://", "https://")):
                    self._public_cast_url = clean_cu
            if cast_display_url is not None:
                clean_cd = str(cast_display_url).strip()[:96]
                self._cast_display_url = clean_cd

            self._last_hud_signature = ""
            self._save_config_locked()
            self._write_uxplayrc()
            want_hud = self._show_standby_hud
            cur_kind = self._active_media_kind

        self._reconcile_proximity_services()

        if auto_enable_uxplay:
            if self.is_simulator:
                self._sim_uxplay = True
            elif shutil.which("uxplay") and not self._service_active("midio-uxplay.service"):
                self.set_receiver_service("uxplay", True)
                uxplay_needs_reload = False

        if uxplay_needs_reload and not ui_mode_changed:
            threading.Thread(target=self._restart_uxplay_if_active, daemon=True).start()

        if ui_mode_changed:
            self._reconcile_tv_kiosk_service()
        elif not want_hud and cur_kind == "hud":
            with self._lock:
                self._terminate_mpv_locked()
                self._active_media_kind = "idle"
            self._clear_fb0_black()
        elif want_hud and cur_kind in {"idle", "hud"} and self._tv_ui_mode != "webapp":
            self._refresh_standby_hud_if_idle(force=True)

        return self.status(include_pin=True)

    def get_tv_ui_mode(self) -> str:
        with self._lock:
            return self._tv_ui_mode

    def _is_tv_kiosk_installed(self) -> bool:
        if self.is_simulator:
            return True
        has_comp = bool(shutil.which("labwc") or shutil.which("cage"))
        has_browser = bool(shutil.which("chromium") or shutil.which("chromium-browser"))
        return has_comp and has_browser

    def _is_tv_kiosk_active(self) -> bool:
        if self.is_simulator:
            return bool(self._sim_tv_kiosk)
        return self._service_active("midio-tv-kiosk.service")

    def set_tv_ui_mode(self, tv_ui_mode: str) -> tuple[bool, str, dict[str, Any]]:
        clean = str(tv_ui_mode or "").strip().lower()
        if clean not in {"classic", "webapp"}:
            return False, "Ugyldig TV-visningsmodus (bruk 'classic' eller 'webapp').", self.status(include_pin=False)
        if clean == "webapp" and not self._is_tv_kiosk_installed():
            return (
                False,
                "Interaktiv TV-nettleser (labwc + chromium) er ikke installert på denne enheten ennå. Kjør systemoppdatering.",
                self.status(include_pin=False),
            )
        with self._lock:
            changed = self._tv_ui_mode != clean
            self._tv_ui_mode = clean
            self._last_hud_signature = ""
            self._save_config_locked()
        if changed or (clean == "webapp" and not self._is_tv_kiosk_active()):
            self._reconcile_tv_kiosk_service()
        return True, "", self.status(include_pin=False)

    def _wait_for_wayland_socket(self, timeout_sec: float = 2.4) -> bool:
        if self.is_simulator:
            return True
        uid = os.getuid()
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            for base in (os.environ.get("XDG_RUNTIME_DIR") or "", f"/run/user/{uid}", f"/tmp/midio-xdg-{uid}"):
                if not base:
                    continue
                bpath = Path(base)
                if bpath.is_dir() and any(not p.name.endswith(".lock") for p in bpath.glob("wayland-*")):
                    return True
            time.sleep(0.12)
        return False

    def _reconcile_tv_kiosk_service(self) -> None:
        with self._lock:
            want_webapp = self._tv_ui_mode == "webapp"
            drm_busy = self._active_media_kind in {"video", "webrtc", "screencast", "miracast"}
            if want_webapp and self._active_media_kind == "hud":
                self._terminate_mpv_locked()
                self._active_media_kind = "idle"
            if want_webapp and drm_busy:
                self._tv_kiosk_paused_for_drm = True

        if self.is_simulator:
            self._sim_tv_kiosk = bool(want_webapp and not drm_busy)
            if not want_webapp:
                self._refresh_standby_hud_if_idle(force=True)
            return

        if want_webapp:
            if drm_busy or not self._is_tv_kiosk_installed():
                return
            hdmi = detect_hdmi_displays()
            if not hdmi.get("connected"):
                return
            self.clear_channel_strip()
            was_kiosk_running = self._service_active("midio-tv-kiosk.service")
            wayland_ready = self._wait_for_wayland_socket(timeout_sec=0.25) if was_kiosk_running else False
            if not was_kiosk_running or not wayland_ready:
                was_ux_active = shutil.which("uxplay") is not None and self._service_active("midio-uxplay.service")
                if was_ux_active:
                    try:
                        subprocess.run(
                            ["sudo", "-n", "/usr/bin/systemctl", "stop", "midio-uxplay.service"],
                            capture_output=True,
                            timeout=5.0,
                            check=False,
                        )
                    except (OSError, subprocess.SubprocessError):
                        pass
                    dl_ux = time.monotonic() + 2.0
                    while time.monotonic() < dl_ux:
                        if not self._service_active("midio-uxplay.service"):
                            break
                        time.sleep(0.1)
                    time.sleep(0.15)
                try:
                    subprocess.run(
                        ["sudo", "-n", "/usr/bin/systemctl", "restart", "midio-tv-kiosk.service"],
                        capture_output=True,
                        timeout=8.0,
                        check=False,
                    )
                except (OSError, subprocess.SubprocessError):
                    pass
                wl_ok = self._wait_for_wayland_socket(timeout_sec=5.5)
                if was_ux_active and wl_ok:
                    self._write_uxplayrc()
                    try:
                        subprocess.run(
                            ["sudo", "-n", "/usr/bin/systemctl", "restart", "midio-uxplay.service"],
                            capture_output=True,
                            timeout=4.0,
                            check=False,
                        )
                    except (OSError, subprocess.SubprocessError):
                        pass
        else:
            self._tv_kiosk_paused_for_drm = False
            if self._service_active("midio-tv-kiosk.service"):
                try:
                    subprocess.run(
                        ["sudo", "-n", "/usr/bin/systemctl", "stop", "midio-tv-kiosk.service"],
                        capture_output=True,
                        timeout=6.0,
                        check=False,
                    )
                except (OSError, subprocess.SubprocessError):
                    pass
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    if not self._service_active("midio-tv-kiosk.service"):
                        break
                    time.sleep(0.1)
                time.sleep(0.15)
                if shutil.which("uxplay") and self._service_active("midio-uxplay.service"):
                    self._restart_uxplay_if_active()
            self._refresh_standby_hud_if_idle(force=True)

    def get_cast_qr_svg(self, base_url: str = "", include_pin: bool = False) -> str:
        with self._lock:
            require_pin = self._mode == "conference"
            pin = self._pin_code
        target_url = (base_url or self._default_cast_url()).rstrip("/")
        if include_pin and require_pin and len(pin) == 4:
            sep = "&" if "?" in target_url else "?"
            target_url = f"{target_url}{sep}pin={pin}"
        return render_qr_svg(target_url, size_px=240)

    def get_hotspot_qr_svg(self) -> str:
        hs_info = self.usb_hotspot.hud_display_info()
        st = self.usb_hotspot.status(include_secret=True)
        ssid = str(st.get("ssid") or "Midio Wi-Fi")
        pw = str(st.get("password") or "")
        sec = str(st.get("security_type") or "wpa_psk")
        from hostd.backends.usb_hotspot import build_wifi_qr_payload

        payload = hs_info.get("qr_payload") or build_wifi_qr_payload(ssid, pw, security_type=sec)
        return render_qr_svg(str(payload), size_px=240)

    def configure_hotspot(
        self,
        enabled: bool | None = None,
        ssid: str | None = None,
        password: str | None = None,
        isolate_lan: bool | None = None,
        regenerate_password: bool = False,
        security_type: str | None = None,
    ) -> tuple[bool, str, dict[str, Any]]:
        kw: dict[str, Any] = {
            "enabled": enabled,
            "ssid": ssid,
            "password": password,
            "isolate_lan": isolate_lan,
            "regenerate_password": regenerate_password,
        }
        if security_type is not None:
            kw["security_type"] = security_type
        try:
            ok, err_msg, _hs = self.usb_hotspot.configure(**kw)
        except TypeError:
            # Bakoverkompatibilitet når eph0-MDM runtime-overlay monkeypatcher configure() uten security_type
            kw.pop("security_type", None)
            ok, err_msg, _hs = self.usb_hotspot.configure(**kw)
        with self._lock:
            self._last_hud_signature = ""
        self._refresh_standby_hud_if_idle(force=True)
        return ok, err_msg, self.status(include_pin=True)

    def _default_cast_url(self) -> str:
        if self._public_cast_url.startswith("https://"):
            return self._public_cast_url
        host = socket.gethostname().split(".")[0].strip() or "midio"
        return f"https://{host}.local/cast"

    def _find_ytdlp(self) -> str:
        for candidate in ("/opt/midio-hostd-venv/bin/yt-dlp", shutil.which("yt-dlp") or ""):
            if candidate and Path(candidate).is_file():
                return candidate
        return ""

    def notify_media_state_changed(self) -> None:
        """Utløser rask oppdatering av HDMI-skjermen ved kanalbytte, nytt albumcover eller stopp."""
        self._hud_last_dirty_ts = time.monotonic()
        self._hud_dirty_event.set()

    def _load_fast_svg_libs(self) -> tuple[Any, Any, Any] | None:
        if self._fast_svg_libs is False:
            return None
        if isinstance(self._fast_svg_libs, tuple):
            return self._fast_svg_libs
        try:
            cairo = ctypes.CDLL("libcairo.so.2")
            rsvg = ctypes.CDLL("librsvg-2.so.2")
            gobj = ctypes.CDLL("libgobject-2.0.so.0")
            cairo.cairo_image_surface_create.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
            cairo.cairo_image_surface_create.restype = ctypes.c_void_p
            cairo.cairo_create.argtypes = [ctypes.c_void_p]
            cairo.cairo_create.restype = ctypes.c_void_p
            cairo.cairo_image_surface_get_data.argtypes = [ctypes.c_void_p]
            cairo.cairo_image_surface_get_data.restype = ctypes.c_void_p
            cairo.cairo_image_surface_get_stride.argtypes = [ctypes.c_void_p]
            cairo.cairo_image_surface_get_stride.restype = ctypes.c_int
            cairo.cairo_surface_flush.argtypes = [ctypes.c_void_p]
            cairo.cairo_surface_mark_dirty.argtypes = [ctypes.c_void_p]
            cairo.cairo_scale.argtypes = [ctypes.c_void_p, ctypes.c_double, ctypes.c_double]
            cairo.cairo_set_source_surface.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_double, ctypes.c_double]
            cairo.cairo_paint.argtypes = [ctypes.c_void_p]
            cairo.cairo_destroy.argtypes = [ctypes.c_void_p]
            cairo.cairo_surface_destroy.argtypes = [ctypes.c_void_p]
            rsvg.rsvg_handle_new_from_data.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p]
            rsvg.rsvg_handle_new_from_data.restype = ctypes.c_void_p
            rsvg.rsvg_handle_render_cairo.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            rsvg.rsvg_handle_render_cairo.restype = ctypes.c_int
            gobj.g_object_unref.argtypes = [ctypes.c_void_p]
            self._fast_svg_libs = (cairo, rsvg, gobj)
            return self._fast_svg_libs
        except OSError:
            self._fast_svg_libs = False
            return None

    def _fast_blit_strip_to_fb0(self, strip_obj: dict[str, Any]) -> bool:
        """Tegner KUN spor-/kanalstripen nederst på /dev/fb0 in-process på ~25 ms (1080p RSVG + NEON 2x på 4K + mmap)."""
        if self.is_simulator or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
            return False
        if self._full_hud_rendering:
            return False
        with self._lock:
            if (
                self._tv_ui_mode == "webapp"
                or not self._show_standby_hud
                or self._active_media_kind not in {"idle", "hud"}
                or self._uxplay_client_connected
            ):
                return False
        geom = self._read_fb0_geometry()
        if geom is None:
            return False
        fb_w, fb_h, pix_fmt = geom
        if pix_fmt not in {"rgb565le", "bgra"}:
            return False
        libs = self._load_fast_svg_libs()
        if libs is None:
            return False
        svg_str = build_channel_strip_band_svg(strip_obj)
        if not svg_str:
            return False
        svg_bytes = svg_str.encode("utf-8")

        cairo, rsvg, gobj = libs
        cairo_fmt = 4 if pix_fmt == "rgb565le" else 0
        bpp = 2 if pix_fmt == "rgb565le" else 4
        try:
            fb_stride = int(Path("/sys/class/graphics/fb0/stride").read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            fb_stride = fb_w * bpp

        band_y = max(0, int(round(fb_h * (844.0 / 1080.0))))
        band_h = max(32, min(fb_h - band_y, int(round(fb_h * (196.0 / 1080.0)))))
        row_bytes = min(fb_stride, fb_w * bpp)

        with self._fb0_blit_lock:
            if self._full_hud_rendering:
                return False
            surf = cairo.cairo_image_surface_create(cairo_fmt, fb_w, band_h)
            if not surf:
                return False
            small_surf = None
            small_cr = None
            cr = None
            h = None
            try:
                ptr = cairo.cairo_image_surface_get_data(surf)
                surf_stride = int(cairo.cairo_image_surface_get_stride(surf))
                if not ptr or surf_stride <= 0:
                    return False

                h = rsvg.rsvg_handle_new_from_data(svg_bytes, len(svg_bytes), None)
                if not h:
                    return False

                if fb_w > 2200:
                    # 4K-panel: rasteriser 1920x196 (4,26x færre piksler!) og skaler via Cairo ARM NEON på ~25 ms
                    rw = 1920
                    rh = 196
                    small_surf = cairo.cairo_image_surface_create(cairo_fmt, rw, rh)
                    small_cr = cairo.cairo_create(small_surf)
                    rsvg.rsvg_handle_render_cairo(h, small_cr)
                    cairo.cairo_surface_flush(small_surf)
                    cr = cairo.cairo_create(surf)
                    cairo.cairo_scale(cr, fb_w / float(rw), band_h / float(rh))
                    cairo.cairo_set_source_surface(cr, small_surf, 0.0, 0.0)
                    cairo.cairo_paint(cr)
                else:
                    cr = cairo.cairo_create(surf)
                    cairo.cairo_scale(cr, fb_w / 1920.0, band_h / 196.0)
                    rsvg.rsvg_handle_render_cairo(h, cr)
                cairo.cairo_surface_flush(surf)

                byte_offset = band_y * fb_stride
                band_total_bytes = band_h * fb_stride
                map_size = fb_h * fb_stride
                fb_fd = os.open("/dev/fb0", os.O_RDWR)
                try:
                    mm = mmap.mmap(fb_fd, map_size, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE)
                    try:
                        fb_arr = (ctypes.c_uint8 * map_size).from_buffer(mm)
                        fb_base = ctypes.addressof(fb_arr)
                        if self._saved_fb0_strip_bg is None:
                            bg_buf = (ctypes.c_uint8 * band_total_bytes)()
                            ctypes.memmove(ctypes.addressof(bg_buf), fb_base + byte_offset, band_total_bytes)
                            self._saved_fb0_strip_bg = (byte_offset, bytes(bg_buf))

                        if surf_stride == fb_stride:
                            ctypes.memmove(fb_base + byte_offset, ptr, band_total_bytes)
                        else:
                            copy_b = min(row_bytes, surf_stride)
                            for r in range(band_h):
                                ctypes.memmove(fb_base + byte_offset + r * fb_stride, ptr + r * surf_stride, copy_b)
                        del fb_arr
                    finally:
                        mm.close()
                finally:
                    os.close(fb_fd)
                return True
            except OSError:
                return False
            finally:
                if h:
                    gobj.g_object_unref(h)
                if small_cr:
                    cairo.cairo_destroy(small_cr)
                if small_surf:
                    cairo.cairo_surface_destroy(small_surf)
                if cr:
                    cairo.cairo_destroy(cr)
                if surf:
                    cairo.cairo_surface_destroy(surf)

    def _restore_fb0_strip_bg(self) -> bool:
        with self._fb0_blit_lock:
            saved = self._saved_fb0_strip_bg
            self._saved_fb0_strip_bg = None
            if saved is None:
                return False
            byte_offset, bg_bytes = saved
            try:
                fb_fd = os.open("/dev/fb0", os.O_WRONLY)
                try:
                    os.pwrite(fb_fd, bg_bytes, byte_offset)
                finally:
                    os.close(fb_fd)
                return True
            except OSError:
                return False

    def _fast_blit_viz_card_to_fb0(
        self,
        viz_mode: str,
        viz_data: dict[str, Any],
        accent_color: str = "",
        source: str = "radio",
    ) -> bool:
        """Tegner KUN 568x568-visualiseringskortet (Analog VU, 24-bånds RTA eller 3D Spektrum) direkte til /dev/fb0 (~25–45 ms)."""
        if self.is_simulator or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
            return False
        if self._full_hud_rendering:
            return False
        with self._lock:
            if (
                self._tv_ui_mode == "webapp"
                or not self._show_standby_hud
                or self._active_media_kind != "hud"
                or self._hud_display_mode != "now_playing"
                or self._uxplay_client_connected
            ):
                return False
        geom = self._read_fb0_geometry()
        if geom is None:
            return False
        fb_w, fb_h, pix_fmt = geom
        if pix_fmt not in {"rgb565le", "bgra"}:
            return False
        libs = self._load_fast_svg_libs()
        if libs is None:
            return False
        svg_str = build_now_playing_viz_card_svg(viz_mode, viz_data, accent_color=accent_color, source=source)
        if not svg_str:
            return False
        svg_bytes = svg_str.encode("utf-8")

        cairo, rsvg, gobj = libs
        cairo_fmt = 4 if pix_fmt == "rgb565le" else 0
        bpp = 2 if pix_fmt == "rgb565le" else 4
        try:
            fb_stride = int(Path("/sys/class/graphics/fb0/stride").read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            fb_stride = fb_w * bpp

        shift_x, shift_y = compute_oled_pixel_shift()
        ux = 116 + shift_x
        uy = 236 + shift_y
        uw = 568
        uh = 568
        box_x = max(0, int(round(fb_w * (ux / 1920.0))))
        box_y = max(0, int(round(fb_h * (uy / 1080.0))))
        box_w = max(64, min(fb_w - box_x, int(round(fb_w * (uw / 1920.0)))))
        box_h = max(64, min(fb_h - box_y, int(round(fb_h * (uh / 1080.0)))))
        copy_row_bytes = min(fb_stride - box_x * bpp, box_w * bpp)
        if copy_row_bytes <= 0:
            return False

        with self._fb0_blit_lock:
            if self._full_hud_rendering:
                return False
            surf = cairo.cairo_image_surface_create(cairo_fmt, box_w, box_h)
            if not surf:
                return False
            small_surf = None
            small_cr = None
            cr = None
            h = None
            try:
                surf_ptr = cairo.cairo_image_surface_get_data(surf)
                surf_stride = int(cairo.cairo_image_surface_get_stride(surf))
                if not surf_ptr or surf_stride <= 0:
                    return False
                copy_bytes = min(copy_row_bytes, surf_stride)
                map_size = fb_h * fb_stride
                fb_fd = os.open("/dev/fb0", os.O_RDWR)
                try:
                    mm = mmap.mmap(fb_fd, map_size, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE)
                    try:
                        fb_arr = (ctypes.c_uint8 * map_size).from_buffer(mm)
                        fb_base = ctypes.addressof(fb_arr)
                        bg_key = (box_x, box_y, box_w, box_h, surf_stride)
                        if self._saved_fb0_viz_bg is None or self._saved_fb0_viz_bg[0] != bg_key:
                            bg_buf = (ctypes.c_uint8 * (box_h * surf_stride))()
                            bg_addr = ctypes.addressof(bg_buf)
                            for r in range(box_h):
                                ctypes.memmove(
                                    bg_addr + r * surf_stride,
                                    fb_base + (box_y + r) * fb_stride + box_x * bpp,
                                    copy_bytes,
                                )
                            self._saved_fb0_viz_bg = (bg_key, bytes(bg_buf))

                        saved_bg_bytes = self._saved_fb0_viz_bg[1]
                        ctypes.memmove(surf_ptr, saved_bg_bytes, len(saved_bg_bytes))
                        cairo.cairo_surface_mark_dirty(surf)

                        h = rsvg.rsvg_handle_new_from_data(svg_bytes, len(svg_bytes), None)
                        if not h:
                            del fb_arr
                            return False

                        if box_w > 760:
                            # 4K-panel: rasteriser vektor/gradient i 1080p ARGB32 med alfa og komponer via NEON 2x på <90 ms
                            rw = max(284, box_w // 2)
                            rh = max(284, box_h // 2)
                            small_surf = cairo.cairo_image_surface_create(0, rw, rh)
                            small_cr = cairo.cairo_create(small_surf)
                            cairo.cairo_scale(small_cr, rw / float(uw), rh / float(uh))
                            rsvg.rsvg_handle_render_cairo(h, small_cr)
                            cairo.cairo_surface_flush(small_surf)
                            cr = cairo.cairo_create(surf)
                            cairo.cairo_scale(cr, box_w / float(rw), box_h / float(rh))
                            cairo.cairo_set_source_surface(cr, small_surf, 0.0, 0.0)
                            cairo.cairo_paint(cr)
                        else:
                            cr = cairo.cairo_create(surf)
                            cairo.cairo_scale(cr, box_w / float(uw), box_h / float(uh))
                            rsvg.rsvg_handle_render_cairo(h, cr)
                        cairo.cairo_surface_flush(surf)

                        dst_row0 = fb_base + box_y * fb_stride + box_x * bpp
                        for r in range(box_h):
                            ctypes.memmove(
                                dst_row0 + r * fb_stride,
                                surf_ptr + r * surf_stride,
                                copy_bytes,
                            )
                        del fb_arr
                    finally:
                        mm.close()
                finally:
                    os.close(fb_fd)
                return True
            except OSError:
                return False
            finally:
                if h:
                    gobj.g_object_unref(h)
                if small_cr:
                    cairo.cairo_destroy(small_cr)
                if small_surf:
                    cairo.cairo_surface_destroy(small_surf)
                if cr:
                    cairo.cairo_destroy(cr)
                if surf:
                    cairo.cairo_surface_destroy(surf)

    def blit_live_visualizer_frame(self, viz_snap: dict[str, Any]) -> bool:
        """Oppdaterer aktiv TV-visualisering (VU, 24-bånds RTA eller 3D Spektrum) med ~10–14 FPS uten fullskjerms ffmpeg."""
        np_viz_mode = self.tv_widgets.get_now_playing_viz()
        if np_viz_mode not in {"vu", "spectrum", "spectrum3d"}:
            return False
        with self._lock:
            if self._pending_strip_blit is not None or self._pending_strip_clear:
                return False
            self._live_viz_snapshot = dict(viz_snap)
            meta = dict(self._last_np_meta)
        return self._fast_blit_viz_card_to_fb0(
            np_viz_mode,
            viz_snap,
            accent_color=meta.get("accent_color", ""),
            source=meta.get("source", "radio"),
        )

    def _strip_blit_worker_loop(self) -> None:
        """Asynkron 'siste valg vinner'-tråd for TV-fjernkontrollstripen (0 ms blokkering på CEC-tråden!)."""
        while not self._stop_event.is_set():
            self._strip_blit_event.wait(0.5)
            if self._stop_event.is_set():
                return
            self._strip_blit_event.clear()
            while not self._stop_event.is_set():
                with self._lock:
                    snap = self._pending_strip_blit
                    want_clear = self._pending_strip_clear
                    self._pending_strip_blit = None
                    self._pending_strip_clear = False
                if want_clear and snap is None:
                    if not self._restore_fb0_strip_bg():
                        with self._lock:
                            self._last_hud_signature = ""
                        self._hud_last_dirty_ts = time.monotonic() - 0.35
                        self._hud_dirty_event.set()
                elif snap is not None:
                    if not self._fast_blit_strip_to_fb0(snap):
                        if not self._full_hud_rendering:
                            with self._lock:
                                self._last_hud_signature = ""
                            self._hud_last_dirty_ts = time.monotonic() - 0.35
                            self._hud_dirty_event.set()
                else:
                    break

    def is_channel_strip_open(self) -> bool:
        with self._lock:
            return bool(self._channel_strip and time.monotonic() < self._channel_strip_until)

    def show_channel_strip(
        self,
        items: list[dict[str, Any]],
        selected_index: int,
        duration_sec: float = 6.0,
        hint: str = "",
    ) -> None:
        """Viser en 6-sekunders visuell favorittkanal-/sporstripe nederst på TV-en (ikke-blokkerende ~25 ms fb0-blit)."""
        if not items:
            return
        strip_snap = {
            "items": list(items),
            "selected_index": int(selected_index),
            "hint": str(hint or ""),
        }
        with self._lock:
            self._channel_strip = strip_snap
            self._channel_strip_until = time.monotonic() + max(2.0, float(duration_sec))
            self._pending_strip_clear = False
            self._pending_strip_blit = strip_snap
        self._strip_blit_event.set()

    def show_announcement_banner(self, message: str, title: str = "KUNNGJØRING", duration_sec: float = 8.0) -> None:
        clean_msg = (message or "").strip()[:88]
        if not clean_msg:
            return
        with self._lock:
            self._announcement_banner = {
                "title": (title or "KUNNGJØRING").strip()[:36],
                "message": clean_msg,
            }
            self._announcement_until = time.monotonic() + max(3.0, float(duration_sec))
            self._last_hud_signature = ""
        threading.Thread(
            target=self._refresh_standby_hud_if_idle,
            kwargs={"force": True},
            name="tv-ann-banner",
            daemon=True,
        ).start()

    def clear_channel_strip(self) -> bool:
        with self._lock:
            was_open = bool(self._channel_strip is not None)
            self._channel_strip = None
            self._channel_strip_until = 0.0
            self._pending_strip_blit = None
            if was_open:
                self._pending_strip_clear = True
        if was_open:
            self._strip_blit_event.set()
        return was_open

    def _pause_uxplay_for_exclusive_drm(self) -> None:
        """Frigir DRM Master fra UxPlay og ev. TV-kiosk når mpv skal spille aktiv video (/cast, Miracast, YouTube eller lokal film)."""
        if self.is_simulator:
            if self._tv_ui_mode == "webapp":
                self._tv_kiosk_paused_for_drm = True
                self._sim_tv_kiosk = False
            return
        if self._service_active("midio-uxplay.service"):
            self._uxplay_paused_for_mpv = True
            try:
                subprocess.run(
                    ["sudo", "-n", "/usr/bin/systemctl", "stop", "midio-uxplay.service"],
                    capture_output=True,
                    timeout=5.0,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                pass
        if self._service_active("midio-tv-kiosk.service"):
            self._tv_kiosk_paused_for_drm = True
            try:
                subprocess.run(
                    ["sudo", "-n", "/usr/bin/systemctl", "stop", "midio-tv-kiosk.service"],
                    capture_output=True,
                    timeout=6.0,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                pass
        # Vent til UxPlay og/eller Wayland-kompositør faktisk har sluppet DRM Master før mpv åpner /dev/dri/card*
        if self._uxplay_paused_for_mpv or self._tv_kiosk_paused_for_drm:
            deadline = time.monotonic() + 2.2
            while time.monotonic() < deadline:
                ux_running = self._uxplay_paused_for_mpv and self._service_active("midio-uxplay.service")
                kiosk_running = self._tv_kiosk_paused_for_drm and self._service_active("midio-tv-kiosk.service")
                if not ux_running and not kiosk_running:
                    break
                time.sleep(0.1)
            time.sleep(0.15)

    def _resume_uxplay_after_drm(self) -> None:
        if self.is_simulator:
            if self._tv_kiosk_paused_for_drm or self._tv_ui_mode == "webapp":
                self._tv_kiosk_paused_for_drm = False
                self._sim_tv_kiosk = self._tv_ui_mode == "webapp"
            return
        need_kiosk = self._tv_kiosk_paused_for_drm or (self._tv_ui_mode == "webapp" and self._is_tv_kiosk_installed())
        self._tv_kiosk_paused_for_drm = False
        wl_ready_for_ux = True
        if need_kiosk and self._tv_ui_mode == "webapp":
            hdmi = detect_hdmi_displays()
            if hdmi.get("connected"):
                try:
                    subprocess.run(
                        ["sudo", "-n", "/usr/bin/systemctl", "restart", "midio-tv-kiosk.service"],
                        capture_output=True,
                        timeout=8.0,
                        check=False,
                    )
                except (OSError, subprocess.SubprocessError):
                    pass
                wl_ready_for_ux = self._wait_for_wayland_socket(timeout_sec=5.5)
        if not self._uxplay_paused_for_mpv or not wl_ready_for_ux:
            return
        self._uxplay_paused_for_mpv = False
        if shutil.which("uxplay"):
            self._write_uxplayrc()
            try:
                subprocess.run(
                    ["sudo", "-n", "/usr/bin/systemctl", "restart", "midio-uxplay.service"],
                    capture_output=True,
                    timeout=4.0,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                pass

    @staticmethod
    def _read_fb0_geometry() -> tuple[int, int, str] | None:
        fb_dev = Path("/dev/fb0")
        fb_sys = Path("/sys/class/graphics/fb0")
        if not fb_dev.exists() or not os.access(fb_dev, os.W_OK) or not fb_sys.is_dir():
            return None
        try:
            vsize = (fb_sys / "virtual_size").read_text(encoding="utf-8").strip()
            bpp = int((fb_sys / "bits_per_pixel").read_text(encoding="utf-8").strip())
            w_str, h_str = vsize.split(",", 1)
            fb_w, fb_h = int(w_str), int(h_str)
            if fb_w <= 0 or fb_h <= 0:
                return None
        except (OSError, ValueError):
            return None
        if bpp == 16:
            pix_fmt = "rgb565le"
        elif bpp == 24:
            pix_fmt = "bgr24"
        else:
            pix_fmt = "bgra"
        return fb_w, fb_h, pix_fmt

    def _clear_fb0_black(self) -> None:
        geom = self._read_fb0_geometry()
        if geom is None:
            return
        fb_w, fb_h, pix_fmt = geom
        bytes_per_px = 2 if pix_fmt == "rgb565le" else (3 if pix_fmt == "bgr24" else 4)
        total_bytes = fb_w * fb_h * bytes_per_px
        try:
            with open("/dev/fb0", "wb") as fb_out:
                chunk = b"\x00" * min(65536, total_bytes)
                written = 0
                while written < total_bytes:
                    to_write = min(len(chunk), total_bytes - written)
                    fb_out.write(chunk[:to_write])
                    written += to_write
        except OSError:
            pass

    def _render_hud_to_fb0(self, hdmi_info: dict[str, Any]) -> bool:
        """Tegner velkomstskjermen direkte til /dev/fb0 (0 % CPU i hvile, null DRM-konflikt med UxPlay på :7000)."""
        if self.is_simulator or not shutil.which("ffmpeg"):
            return False
        geom = self._read_fb0_geometry()
        if geom is None:
            return False
        fb_w, fb_h, pix_fmt = geom

        # Dersom HDMI CRTC ikke er aktivert ennå (f.eks. rett etter kald oppstart), lås 1080p60/720p60 med 1 mpv-frame
        drm_dev = str(hdmi_info.get("drm_device") or "").strip()
        drm_conn = str(hdmi_info.get("drm_connector") or "").strip()
        drm_mode = str(hdmi_info.get("safe_drm_mode") or "").strip()
        if drm_dev and drm_conn and shutil.which("mpv"):
            card_name = Path(drm_dev).name
            enabled_file = Path(f"/sys/class/drm/{card_name}-{drm_conn}/enabled")
            is_enabled = True
            if enabled_file.is_file():
                try:
                    is_enabled = enabled_file.read_text(encoding="utf-8").strip() == "enabled"
                except OSError:
                    pass
            if not is_enabled:
                was_ux_active = self._service_active("midio-uxplay.service")
                if was_ux_active:
                    self._pause_uxplay_for_exclusive_drm()
                boot_cmd = [
                    "mpv",
                    "--no-config",
                    "--no-terminal",
                    "--vo=gpu,drm",
                    "--gpu-context=drm",
                    f"--drm-device={drm_dev}",
                    f"--drm-connector={drm_conn}",
                    "--no-audio",
                    "--frames=1",
                    str(self.hud_svg_path),
                ]
                if drm_mode:
                    boot_cmd.insert(-3, f"--drm-mode={drm_mode}")
                try:
                    subprocess.run(boot_cmd, capture_output=True, timeout=5.0, check=False)
                except (OSError, subprocess.SubprocessError):
                    pass
                if was_ux_active:
                    self._resume_uxplay_after_drm()

        def _nice_low() -> None:
            try:
                os.nice(19)
            except OSError:
                pass

        self._full_hud_rendering = True
        try:
            res = subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-threads",
                    "1",
                    "-f",
                    "svg_pipe",
                    "-i",
                    str(self.hud_svg_path),
                    "-vf",
                    f"scale={fb_w}:{fb_h}",
                    "-pix_fmt",
                    pix_fmt,
                    "-frames:v",
                    "1",
                    "-f",
                    "rawvideo",
                    "/dev/fb0",
                ],
                capture_output=True,
                text=True,
                timeout=12.0,
                check=False,
                preexec_fn=_nice_low,
            )
            if res.returncode != 0:
                logger.warning("HUD-rendering til /dev/fb0 feilet (rc=%d): %s", res.returncode, (res.stderr or "").strip()[:240])
                return False
            with self._fb0_blit_lock:
                self._saved_fb0_strip_bg = None
                self._saved_fb0_viz_bg = None
            return True
        except subprocess.TimeoutExpired:
            logger.warning("HUD-rendering til /dev/fb0 fikk tidsavbrudd (12s)")
            return False
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("HUD-rendering til /dev/fb0 feilet: %s", exc)
            return False
        finally:
            self._full_hud_rendering = False

    def _ensure_mpv_video(self, low_latency: bool = False, static_image: bool = False, raw_mpegts: bool = False) -> bool:
        if self.is_simulator:
            return True
        if not shutil.which("mpv"):
            return False

        if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            self._pause_uxplay_for_exclusive_drm()

        with self._lock:
            if (
                not low_latency
                and not static_image
                and not raw_mpegts
                and self._proc is not None
                and self._proc.poll() is None
                and self.ipc_sock.exists()
                and self._active_media_kind == "video"
            ):
                return True
            if (
                static_image
                and self._proc is not None
                and self._proc.poll() is None
                and self.ipc_sock.exists()
                and self._active_media_kind == "hud"
            ):
                return True

            self._terminate_mpv_locked()

            self.run_dir.mkdir(parents=True, exist_ok=True)
            if self.ipc_sock.exists():
                try:
                    self.ipc_sock.unlink()
                except OSError:
                    pass

            max_h = 720 if self._low_mem else 1080
            ytdl_fmt = (
                f"bestvideo[height<={max_h}][vcodec^=avc]+bestaudio/"
                f"best[height<={max_h}][vcodec^=avc]/best[height<={max_h}]/best"
            )

            headless_drm = not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY")
            is_vc4 = Path("/sys/module/vc4").is_dir()
            drm_dev = ""
            drm_conn = ""
            drm_mode = ""
            if headless_drm:
                hdmi_info = detect_hdmi_displays(allow_probe=True)
                drm_dev = str(hdmi_info.get("drm_device") or "").strip()
                drm_conn = str(hdmi_info.get("drm_connector") or "").strip()
                drm_mode = str(hdmi_info.get("safe_drm_mode") or "").strip()

            def _build_mpv_cmd(force_plain_drm: bool = False) -> list[str]:
                # På RPi 4 vc4 (BCM2711) unngår --hwdec=no v4l2m2m DMA_DRM-krasj under lav-latens Miracast/RTP,
                # mens vanlige filmer (.mkv/.mp4) bruker Broadcom V4L2 M2M H.264-maskinvaredekoder (v4l2m2m-copy,
                # ~31 % CPU mot >200 % i software!) og RPi 5 (BCM2712) bruker drm-copy for HEVC.
                extra_hwdec_args: list[str] = []
                if headless_drm and is_vc4:
                    if low_latency:
                        hwdec_arg = "--hwdec=no"
                    elif _is_bcm2712_board():
                        hwdec_arg = "--hwdec=drm-copy"
                    else:
                        hwdec_arg = "--hwdec=v4l2m2m-copy"
                        extra_hwdec_args.append("--hwdec-codecs=h264")
                else:
                    hwdec_arg = "--hwdec=auto-safe"
                vo_arg = "--vo=drm" if force_plain_drm else "--vo=gpu,drm"
                built = [
                    "mpv",
                    "--no-config",
                    "--input-terminal=no",
                    "--msg-level=all=warn",
                    "--idle=yes",
                    "--fs",
                    hwdec_arg,
                    *extra_hwdec_args,
                    vo_arg,
                    f"--input-ipc-server={self.ipc_sock}",
                ]
                if not static_image:
                    built.extend([
                        "--ao=pipewire,pulse,alsa",
                        "--audio-channels=stereo",
                    ])
                if headless_drm and drm_dev and drm_conn:
                    if not force_plain_drm:
                        built.append("--gpu-context=drm")
                    built.extend([
                        f"--drm-device={drm_dev}",
                        f"--drm-connector={drm_conn}",
                    ])
                    if drm_mode:
                        built.append(f"--drm-mode={drm_mode}")
                if static_image:
                    built.extend([
                        "--no-audio",
                        "--keep-open=yes",
                        "--image-display-duration=inf",
                    ])
                elif low_latency:
                    # NB: --profile=low-latency setter vd-lavc-threads=1 som gjør at software H.264-dekoding
                    # på Raspberry Pi faller bakpå. Vi overstyrer til flertrådet low-delay-dekoding + tvinger
                    # --demuxer=lavf med nobuffer/flush_packets (ellers ignorerer mpv sin interne demux_mkv
                    # lavf-opsjonene på /cast WebM!) og knøttliten demuxer-buffer + framedrop.
                    built.extend([
                        "--keep-open=no",
                        "--profile=low-latency",
                        "--cache=no",
                        "--stream-buffer-size=4KiB",
                        "--demuxer=lavf",
                        "--demuxer-readahead-secs=0",
                        "--demuxer-max-bytes=64KiB",
                        "--demuxer-max-back-bytes=0",
                        "--demuxer-lavf-probesize=32768",
                        "--demuxer-lavf-analyzeduration=0.08",
                        "--vd-lavc-threads=2" if self._low_mem else "--vd-lavc-threads=4",
                        "--vd-lavc-fast",
                        "--vd-lavc-o=flags=low_delay",
                        "--framedrop=decoder+vo",
                        "--video-latency-hacks=yes",
                        "--audio-buffer=0.02",
                        "--audio-pitch-correction=yes",
                    ])
                    if raw_mpegts:
                        built.extend([
                            "--demuxer-lavf-format=mpegts",
                            "--demuxer-lavf-o=fflags=+nobuffer+discardcorrupt+flush_packets,flags=low_delay,max_delay=0",
                        ])
                    else:
                        built.extend([
                            "--demuxer-lavf-o=fflags=+nobuffer+flush_packets,flags=low_delay,max_delay=0",
                            "--untimed",
                        ])
                else:
                    # Jevn film- og DVD-avspilling på HDMI-TV (spesielt store Blu-ray-rip .mkv over Wi-Fi/SMB NAS):
                    # - --profile=fast fjerner tunge GLSL-oppskalerings-/dithering-shadere på RPi V3D GPU (<3 ms VO).
                    # - 1 MiB sekvensiell lesebuffer + 30s / 160 MiB demuxer-cache + cache-pause-initial forhåndsbufrer
                    #   1.5s før start/etter hopp så Wi-Fi/SMB-topper og DTS 5.1 + ASS-undertekster aldri sulter dekoderen.
                    # - --autosync=30 + --audio-pitch-correction=yes låser bilde-PTS tett til PipeWire-lydklokken.
                    built.extend([
                        "--keep-open=no",
                        "--profile=fast",
                        "--vd-lavc-threads=2" if self._low_mem else "--vd-lavc-threads=4",
                        "--vd-lavc-dr=yes",
                        "--framedrop=vo",
                        "--hr-seek-framedrop=yes",
                        "--audio-pitch-correction=yes",
                        "--audio-buffer=0.35",
                        "--volume-max=150",
                        "--ad-lavc-ac3drc=0.75",
                        "--af=lavfi=[volume=6.5dB,alimiter=limit=0.95:level=false:attack=5:release=60]",
                        "--stream-buffer-size=256KiB" if self._low_mem else "--stream-buffer-size=1MiB",
                        "--cache=yes",
                        "--cache-secs=10" if self._low_mem else "--cache-secs=30",
                        "--demuxer-readahead-secs=8" if self._low_mem else "--demuxer-readahead-secs=30",
                        "--demuxer-max-bytes=32MiB" if self._low_mem else "--demuxer-max-bytes=160MiB",
                        "--demuxer-max-back-bytes=8MiB" if self._low_mem else "--demuxer-max-back-bytes=32MiB",
                        "--cache-pause=yes",
                        "--cache-pause-initial=yes",
                        "--cache-pause-wait=1.5",
                        f"--ytdl-format={ytdl_fmt}",
                    ])
                    ytdlp_bin = self._find_ytdlp()
                    if ytdlp_bin:
                        built.append(f"--script-opts=ytdl_hook-ytdl_path={ytdlp_bin}")
                return built

            attempts = [False, True] if headless_drm else [False]
            for force_drm in attempts:
                self._terminate_mpv_locked()
                cmd = _build_mpv_cmd(force_plain_drm=force_drm)
                log_fh = None
                try:
                    log_fh = open(self.mpv_log_path, "wb")
                except OSError:
                    log_fh = None
                try:
                    self._proc = subprocess.Popen(
                        cmd,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=log_fh if log_fh is not None else subprocess.DEVNULL,
                    )
                finally:
                    if log_fh is not None:
                        try:
                            log_fh.close()
                        except OSError:
                            pass

                for _ in range(45):
                    if self._proc.poll() is not None:
                        break
                    if self.ipc_sock.exists():
                        return True
                    time.sleep(0.1)

                if self.ipc_sock.exists() and self._proc is not None and self._proc.poll() is None:
                    return True

                err_tail = ""
                if self.mpv_log_path.is_file():
                    try:
                        err_tail = self.mpv_log_path.read_text(encoding="utf-8", errors="replace").strip()[-400:]
                    except OSError:
                        pass
                logger.warning(
                    "mpv video-oppstart feilet (vo=%s, rc=%s): %s",
                    "drm" if force_drm else "gpu,drm",
                    self._proc.poll() if self._proc is not None else "?",
                    err_tail or "ingen stderr",
                )
            return False

    def _send_webrtc_cmd_locked(self, payload: dict[str, Any]) -> bool:
        proc = self._webrtc_proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            return False
        try:
            proc.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
            proc.stdin.flush()
            return True
        except OSError:
            return False

    def _terminate_mpv_locked(self) -> None:
        self._live_speed = 1.0
        if self._webrtc_proc is not None:
            wproc = self._webrtc_proc
            self._webrtc_proc = None
            if wproc.poll() is None:
                try:
                    if wproc.stdin is not None:
                        wproc.stdin.write(b'{"cmd":"stop"}\n')
                        wproc.stdin.flush()
                        wproc.stdin.close()
                except OSError:
                    pass
                try:
                    wproc.wait(timeout=1.5)
                except (OSError, subprocess.SubprocessError):
                    try:
                        wproc.terminate()
                        wproc.wait(timeout=1.0)
                    except (OSError, subprocess.SubprocessError):
                        try:
                            wproc.kill()
                        except OSError:
                            pass
            if wproc.stdout is not None:
                try:
                    wproc.stdout.close()
                except OSError:
                    pass
        if self._screencast_bridge is not None:
            try:
                self._screencast_bridge.stop()
            except Exception:
                pass
            self._screencast_bridge = None
        if self._pipe_keepalive_fd is not None:
            try:
                os.close(self._pipe_keepalive_fd)
            except OSError:
                pass
            self._pipe_keepalive_fd = None
        self._close_osd_ipc_sock()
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

    def _close_osd_ipc_sock(self) -> None:
        with self._osd_ipc_lock:
            sock = self._osd_ipc_sock
            self._osd_ipc_sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _osd_ipc_cmd(self, args: list[Any]) -> dict[str, Any]:
        """Sender osd-overlay IPC-kommando over en persistent UNIX-socket.

        I mpv slettes osd-overlay-lag automatisk idet IPC-klienten som opprettet dem kobler fra.
        Derfor holdes denne forbindelsen åpen så lenge mpv-video kjører.
        """
        if self.is_simulator:
            return {"error": "success"}
        if not self.ipc_sock.exists():
            self._close_osd_ipc_sock()
            return {"error": "not_running"}

        with self._osd_ipc_lock:
            for attempt in range(2):
                sock = self._osd_ipc_sock
                if sock is None:
                    try:
                        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                        sock.settimeout(2.0)
                        sock.connect(str(self.ipc_sock))
                        self._osd_ipc_sock = sock
                    except OSError as exc:
                        if sock is not None:
                            try:
                                sock.close()
                            except OSError:
                                pass
                        self._osd_ipc_sock = None
                        if attempt == 0:
                            continue
                        return {"error": str(exc)}

                try:
                    sock.setblocking(False)
                    while True:
                        drained = sock.recv(16384)
                        if not drained:
                            raise ConnectionResetError("mpv IPC lukket")
                except BlockingIOError:
                    pass
                except OSError:
                    try:
                        sock.close()
                    except OSError:
                        pass
                    self._osd_ipc_sock = None
                    continue

                self._osd_ipc_req_id += 1
                req_id = self._osd_ipc_req_id
                payload = json.dumps({"command": args, "request_id": req_id}) + "\n"
                try:
                    sock.settimeout(2.0)
                    sock.sendall(payload.encode("utf-8"))
                    buf = b""
                    deadline = time.monotonic() + 2.0
                    while time.monotonic() < deadline:
                        chunk = sock.recv(4096)
                        if not chunk:
                            raise ConnectionResetError("mpv IPC EOF")
                        buf += chunk
                        while b"\n" in buf:
                            raw_line, buf = buf.split(b"\n", 1)
                            line_str = raw_line.decode("utf-8", errors="replace").strip()
                            if not line_str:
                                continue
                            try:
                                parsed = json.loads(line_str)
                            except json.JSONDecodeError:
                                continue
                            if isinstance(parsed, dict) and parsed.get("request_id") == req_id and "error" in parsed:
                                return parsed
                    return {"error": "timeout"}
                except OSError as exc:
                    try:
                        sock.close()
                    except OSError:
                        pass
                    self._osd_ipc_sock = None
                    if attempt == 1:
                        return {"error": str(exc)}
        return {"error": "empty"}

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

    def _video_startup_grace_sec(self) -> float:
        return 28.0 if self._video_is_dvd else 12.0

    def _apply_dvd_audio_idx_from_tracklist(self, audio_idx: int) -> bool:
        """Velger riktig DVD-lydspor via MPEG-PS substream src-id (0x80=128 er hovedfilm, 0x83/0x84 er kommentarspor).

        mpv sin MPEG-PS-demukser nummererer aid (1..N) i den tilfeldige rekkefølgen pakkene dukker opp i VOB-strømmen
        (ofte baklengs: 132, 131, 130, 129, 128), mens DVD IFO og ffprobe sorterer stigende på substream-ID (128..).
        """
        tr_res = self._ipc_cmd(["get_property", "track-list"])
        if tr_res.get("error") != "success" or not isinstance(tr_res.get("data"), list):
            return False
        audio_tracks = [
            t
            for t in tr_res["data"]
            if isinstance(t, dict) and t.get("type") == "audio" and isinstance(t.get("id"), int)
        ]
        if not audio_tracks:
            return False
        has_src_ids = any(isinstance(t.get("src-id"), int) for t in audio_tracks)
        if has_src_ids:
            audio_tracks.sort(
                key=lambda t: (
                    int(t["src-id"]) if isinstance(t.get("src-id"), int) else 99999,
                    int(t["id"]),
                )
            )
        idx_clamped = max(0, min(int(audio_idx), len(audio_tracks) - 1))
        chosen = audio_tracks[idx_clamped]
        target_aid = int(chosen["id"])
        if not chosen.get("selected"):
            ok_set = self._ipc_cmd(["set_property", "aid", target_aid]).get("error") == "success"
            if ok_set and len(audio_tracks) > idx_clamped:
                with self._lock:
                    self._dvd_audio_synced = True
                    self._dvd_audio_synced_count = len(audio_tracks)
            return ok_set
        with self._lock:
            self._dvd_audio_synced = True
            self._dvd_audio_synced_count = len(audio_tracks)
        return True

    def play_video(self, target: str, volume: int = 65, muted: bool = False) -> bool:
        """Starter avspilling av offentlig video-URL eller lokal filmfil på HDMI."""
        return self.play_movie_target(target, volume=volume, muted=muted)

    def play_movie_target(
        self,
        target: str,
        *,
        extra_targets: list[str] | None = None,
        dvd_device: str = "",
        start_sec: int = 0,
        mpv_aid: int | None = None,
        mpv_sid: int | str | None = None,
        ext_sub_path: str = "",
        audio_delay_sec: float = 0.0,
        bus_latency_comp_sec: float = 0.0,
        volume: int = 75,
        muted: bool = False,
    ) -> bool:
        """Starter avspilling av filmfil (.mkv/.avi/.mpg/.mp4/.iso), DVD-mappe eller fysisk DVD (dvd://N) på HDMI."""
        if not target or target.startswith("-"):
            return False
        self.mice_receiver.abort_active_session()
        self._paused = False
        seek_start = max(0, int(start_sec or 0))
        a_delay = max(-5.0, min(3.0, round(float(audio_delay_sec or 0.0), 3)))
        bus_comp = max(-0.5, min(0.5, round(float(bus_latency_comp_sec or 0.0), 3)))
        self._bus_latency_comp_sec = bus_comp

        if self.is_simulator:
            with self._lock:
                self._active_cast_token = ""
                self._sim_playing = True
                self._active_media_kind = "video"
                self._sim_pos_sec = float(seek_start)
                self._sim_aid = int(mpv_aid or 1)
                self._sim_sid = mpv_sid if mpv_sid is not None else "no"
                self._sim_audio_delay = a_delay
            return True

        eff_mpv_delay = round(a_delay + (bus_comp if abs(a_delay) < 0.01 else 0.0), 3)

        is_dvd = target.startswith("dvd://")
        want_a_idx = max(0, int(mpv_aid) - 1) if (mpv_aid is not None and int(mpv_aid) >= 1) else 0
        with self._lock:
            self._active_cast_token = ""
            if not self._ensure_mpv_video(low_latency=False):
                return False
            self._active_media_kind = "video"
            self._video_started_mono = time.monotonic()
            self._video_ever_loaded = False
            self._video_is_dvd = is_dvd
            self._dvd_audio_idx = want_a_idx if is_dvd else None
            self._dvd_audio_synced = False
            self._dvd_audio_synced_count = 0
            self._dvd_track_recheck_tick = 0
            self._play_seq += 1
            cur_seq = self._play_seq

        if dvd_device:
            if str(dvd_device).startswith("/dev/"):
                _lock_optical_dvd_speed(str(dvd_device), rate_kb=2077)
            self._ipc_cmd(["set_property", "dvd-device", str(dvd_device)])
        if seek_start > 0:
            self._ipc_cmd(["set_property", "start", f"+{seek_start}"])
        else:
            self._ipc_cmd(["set_property", "start", "none"])

        if is_dvd and str(dvd_device).startswith("/dev/"):
            # Skånsom 24 MiB / 12s lesebuffer + 1.5x (2077 kB/s = 16.6 Mbps, <350 mA) SET STREAMING for fysisk USB DVD-ROM
            dvd_opts = {
                "cache-secs": "12",
                "demuxer-readahead-secs": "10",
                "demuxer-max-bytes": "24MiB",
                "cache-pause-initial": "no",
            }
            res = self._ipc_cmd(["loadfile", target, "replace", -1, dvd_opts])
            if res.get("error") != "success":
                res = self._ipc_cmd(["loadfile", target, "replace"])
        else:
            res = self._ipc_cmd(["loadfile", target, "replace"])
            for extra_p in (extra_targets or []):
                clean_ext = str(extra_p or "").strip()
                if clean_ext and not clean_ext.startswith("-"):
                    self._ipc_cmd(["loadfile", clean_ext, "append"])
        self._ipc_cmd(["set_property", "volume", max(0, min(100, int(volume)))])
        self._ipc_cmd(["set_property", "mute", bool(muted)])
        self._ipc_cmd(["set_property", "audio-delay", eff_mpv_delay])
        self._ipc_cmd(["set_property", "pause", False])

        if is_dvd:
            def _sync_dvd_tracks_worker(seq_expected: int) -> None:
                # Når libdvdcss/libdvdnav åpner VOB-strømmen dukker AC3-undersporene (0x80..0x84) opp asynkront
                for wait_s in (0.4, 0.7, 1.0, 1.3, 1.8, 2.5, 3.5):
                    if self._stop_event.wait(wait_s):
                        return
                    with self._lock:
                        if self._play_seq != seq_expected or self._active_media_kind != "video":
                            return
                        a_idx_now = self._dvd_audio_idx
                    if a_idx_now is not None:
                        self._apply_dvd_audio_idx_from_tracklist(a_idx_now)

            threading.Thread(
                target=_sync_dvd_tracks_worker,
                args=(cur_seq,),
                name="midio-dvd-aid-sync",
                daemon=True,
            ).start()
        elif mpv_aid is not None and int(mpv_aid) >= 1:
            self._ipc_cmd(["set_property", "aid", int(mpv_aid)])
        if ext_sub_path:
            # Liten pause så mpv rekker å åpne beholderen før ekstern .srt/.vtt legges til
            time.sleep(0.18)
            self._ipc_cmd(["sub-add", str(ext_sub_path), "select"])
        elif mpv_sid is not None:
            self._ipc_cmd(["set_property", "sid", mpv_sid])

        return res.get("error") == "success"

    def start_screencast_receiver(self, volume: int = 75, muted: bool = False) -> tuple[bool, str, str]:
        """Starter UNIX-socket-bro (/run/midio/screencast.sock) og lav-latens mpv for trådløs skjermdeling (/cast)."""
        self.mice_receiver.abort_active_session()
        self.run_dir.mkdir(parents=True, exist_ok=True)
        new_token = secrets.token_urlsafe(24)
        stream_url = ""
        with self._lock:
            self._terminate_mpv_locked()
            self._active_cast_token = ""
            if self.screencast_pipe.exists():
                try:
                    self.screencast_pipe.unlink()
                except OSError:
                    pass
            self._paused = False
            if self.is_simulator:
                self._sim_playing = True
                self._active_media_kind = "screencast"
                self._active_cast_token = new_token
                return True, str(self.screencast_sock), new_token

            if not self._ensure_mpv_video(low_latency=True):
                return False, "", ""

            bridge = _ScreencastBridge(self.screencast_sock)
            try:
                stream_url = bridge.start()
            except OSError as exc:
                logger.warning("Kunne ikke opprette screencast-socket %s: %s", self.screencast_sock, exc)
                bridge.stop()
                self._terminate_mpv_locked()
                return False, "", ""

            self._screencast_bridge = bridge
            self._active_media_kind = "screencast"
            self._active_cast_token = new_token

        res = self._ipc_cmd(["loadfile", stream_url, "replace"])
        self._ipc_cmd(["set_property", "volume", max(0, min(100, int(volume)))])
        self._ipc_cmd(["set_property", "mute", bool(muted)])
        self._ipc_cmd(["set_property", "pause", False])
        if res.get("error") != "success":
            logger.warning("mpv loadfile feilet for /cast (%s): %s", stream_url, res)
            with self._lock:
                self._terminate_mpv_locked()
                self._active_media_kind = "idle"
                self._active_cast_token = ""
            return False, "", ""
        return True, str(self.screencast_sock), new_token

    def start_webrtc_receiver(self, offer_sdp: str, volume: int = 75, muted: bool = False) -> dict[str, Any]:
        """Starter sanntids LAN WebRTC-mottaker (GStreamer webrtcbin -> HDMI/PipeWire) for /cast."""
        if not offer_sdp or "m=video" not in offer_sdp:
            return {"ok": False, "unavailable": False, "error": "Ugyldig WebRTC-tilbud (SDP)."}

        if self.is_simulator:
            return {
                "ok": False,
                "unavailable": True,
                "error": "WebRTC krever Raspberry Pi GStreamer (faller tilbake til HTTP-strøm).",
            }

        sys_py = "/usr/bin/python3" if Path("/usr/bin/python3").is_file() else (shutil.which("python3") or "python3")
        if not _WEBRTC_RECEIVER_HOOK.is_file():
            return {"ok": False, "unavailable": True, "error": "webrtc_receiver.py mangler på verten."}

        self.mice_receiver.abort_active_session()
        if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            self._pause_uxplay_for_exclusive_drm()

        self.run_dir.mkdir(parents=True, exist_ok=True)
        new_token = secrets.token_urlsafe(24)

        with self._lock:
            self._terminate_mpv_locked()
            self._active_cast_token = ""
            self._paused = False

            log_fh = None
            try:
                log_fh = open(self.webrtc_log_path, "wb")
            except OSError:
                log_fh = None

            try:
                proc = subprocess.Popen(
                    [sys_py, str(_WEBRTC_RECEIVER_HOOK)],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=log_fh if log_fh is not None else subprocess.DEVNULL,
                )
            except OSError as exc:
                if log_fh is not None:
                    log_fh.close()
                self._resume_uxplay_after_drm()
                return {"ok": False, "unavailable": True, "error": f"Kunne ikke starte WebRTC-mottaker: {exc}"}
            finally:
                if log_fh is not None:
                    try:
                        log_fh.close()
                    except OSError:
                        pass

            self._webrtc_proc = proc

        # Send offer og les answer-JSON uten å holde _lock under ICE-gathering (~20–300 ms på LAN)
        resp_obj: dict[str, Any] = {}
        try:
            assert proc.stdin is not None and proc.stdout is not None
            init_payload = json.dumps(
                {
                    "cmd": "offer",
                    "sdp": offer_sdp,
                    "volume": max(0, min(100, int(volume))),
                    "muted": bool(muted),
                },
                ensure_ascii=False,
            )
            proc.stdin.write((init_payload + "\n").encode("utf-8"))
            proc.stdin.flush()

            ready, _, _ = select.select([proc.stdout], [], [], 8.0)
            if ready:
                raw_line = proc.stdout.readline()
                if raw_line:
                    resp_obj = json.loads(raw_line.decode("utf-8", errors="replace").strip())
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            resp_obj = {"ok": False, "unavailable": False, "error": f"WebRTC-signalering feilet: {exc}"}

        if resp_obj.get("ok") and isinstance(resp_obj.get("sdp"), str) and resp_obj["sdp"].strip():
            with self._lock:
                if self._webrtc_proc is proc and proc.poll() is None:
                    self._active_media_kind = "webrtc"
                    self._active_cast_token = new_token
                    self._webrtc_started_mono = time.monotonic()
                    logger.info("WebRTC /cast-mottaker aktivert (lav-latens GStreamer webrtcbin)")
                    return {
                        "ok": True,
                        "type": "answer",
                        "sdp": resp_obj["sdp"],
                        "cast_token": new_token,
                    }

        err_msg = str(resp_obj.get("error") or "WebRTC-mottaker svarte ikke i tide.")
        unavailable = bool(resp_obj.get("unavailable", False))
        logger.info("WebRTC /cast utilgjengelig/feilet (%s) – klient faller tilbake til HTTP", err_msg)
        with self._lock:
            if self._webrtc_proc is proc:
                self._terminate_mpv_locked()
                if self._active_media_kind == "webrtc":
                    self._active_media_kind = "idle"
                self._active_cast_token = ""
        self._resume_uxplay_after_drm()
        return {"ok": False, "unavailable": unavailable, "error": err_msg}

    def _handle_miracast_stream_start(self, client_name: str, media_source: str | Path) -> bool:
        """Kalles når en Windows (Win+K) eller Linux (GNOME) maskin starter MS-MICE/Miracast-strøm."""
        target = str(media_source)
        logger.info("Starter HDMI-dekoding av Miracast-strøm fra «%s» (%s)", client_name, target)
        started_ok = False
        with self._lock:
            self._active_cast_token = ""
            self._paused = False
            if self.is_simulator:
                self._sim_playing = True
                self._active_media_kind = "miracast"
                started_ok = True
            else:
                if self._ensure_mpv_video(low_latency=True, raw_mpegts=True):
                    self._active_media_kind = "miracast"
                    res = self._ipc_cmd(["loadfile", target, "replace"])
                    self._ipc_cmd(["set_property", "pause", False])
                    started_ok = res.get("error") == "success"
                    if not started_ok:
                        logger.warning("mpv loadfile feilet for Miracast (%s): %s", target, res)
                        self._terminate_mpv_locked()
                        self._active_media_kind = "idle"

        if not started_ok:
            self._resume_uxplay_after_drm()
            self._refresh_standby_hud_if_idle(force=True)
            return False

        if self.on_miracast_start is not None:
            try:
                self.on_miracast_start(client_name)
            except Exception as exc:
                logger.debug("on_miracast_start callback-feil: %s", exc)
        return True

    def _handle_miracast_stream_stop(self) -> None:
        was_miracast = False
        need_pin_rotate = False
        with self._lock:
            if self._active_media_kind == "miracast":
                was_miracast = True
                self._terminate_mpv_locked()
                self._active_media_kind = "idle"
                self._sim_playing = False
                need_pin_rotate = self._mode == "conference"

        if need_pin_rotate:
            self.rotate_pin(restart_uxplay=False)
        self._resume_uxplay_after_drm()
        if was_miracast and self.on_miracast_stop is not None:
            try:
                self.on_miracast_stop()
            except Exception:
                pass
        self._refresh_standby_hud_if_idle(force=True)

    def _refresh_standby_hud_if_idle(self, force: bool = False) -> None:
        with self._lock:
            if self._tv_ui_mode == "webapp":
                return
            if not self._show_standby_hud:
                return
            if self._active_media_kind not in {"idle", "hud"}:
                return
            if self._uxplay_client_connected:
                return
            room_name = self._room_name
            pin_code = self._pin_code
            require_pin = self._mode == "conference"
            custom_texts = dict(self._custom_texts)
            ble_on = self.ble_beacon.status().get("active", False)
            mice_on = self.mice_receiver.status().get("enabled", False)

        hdmi = detect_hdmi_displays()
        if not self.is_simulator and not hdmi.get("connected"):
            return

        ux_on = self._sim_uxplay if self.is_simulator else (shutil.which("uxplay") is not None and self._service_active("midio-uxplay.service"))
        hs_hud = self.usb_hotspot.hud_display_info()
        hs_open = bool(hs_hud.get("security_type") == "open")
        lan_ip = detect_primary_lan_ipv4()
        host_short = socket.gethostname().split(".")[0].strip() or "midio"
        host_local = f"{host_short}.local"
        cast_url = self._default_cast_url()
        with self._lock:
            cast_disp_url = self._cast_display_url

        np_display: dict[str, Any] = {}
        if self.get_now_playing_display is not None:
            try:
                np_display = self.get_now_playing_display() or {}
            except Exception:
                np_display = {}

        now_playing = ""
        if not np_display.get("active") and self.get_now_playing_summary is not None:
            try:
                now_playing = self.get_now_playing_summary() or ""
            except Exception:
                now_playing = ""

        fb_target_w = 0
        fb_target_h = 0
        if not self.is_simulator and not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            geom = self._read_fb0_geometry()
            if geom is not None:
                fb_target_w, fb_target_h, _ = geom

        minute_key = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
        texts_sig = json.dumps(custom_texts, sort_keys=True, ensure_ascii=False)
        hs_sig = f"{hs_hud.get('active')}|{hs_hud.get('ssid')}|{hs_hud.get('password')}|{hs_hud.get('band_label')}|{hs_open}"

        widgets_bundle = self.tv_widgets.get_hud_overlay_bundle()
        w_info = widgets_bundle.get("weather")
        c_info = widgets_bundle.get("calendar")
        photo_uri = str(widgets_bundle.get("photo_data_uri") or "")
        np_viz_mode = str(widgets_bundle.get("now_playing_viz") or "cover")
        nd_opacity = float(widgets_bundle.get("night_dim_opacity") or 0.0)
        w_sig = f"{w_info.get('place','')}:{w_info.get('temp_c','')}:{w_info.get('symbol','')}:{len(w_info.get('hourly') or [])}" if isinstance(w_info, dict) else ""
        c_sig = f"{c_info.get('status_label','')}:{c_info.get('headline','')}:{len(c_info.get('upcoming') or [])}" if isinstance(c_info, dict) else ""
        p_sig = f"{len(photo_uri)}:{photo_uri[-32:]}" if photo_uri else ""

        with self._lock:
            if self._announcement_banner and time.monotonic() < self._announcement_until:
                active_ann: dict[str, Any] | None = dict(self._announcement_banner)
            else:
                self._announcement_banner = None
                active_ann = None
        ann_sig = f"{active_ann.get('title','')}:{active_ann.get('message','')}" if active_ann else ""
        nd_sig = f"{nd_opacity:.2f}"

        is_live_viz = np_viz_mode in {"vu", "spectrum", "spectrum3d"}
        can_fast_blit = bool(
            not self.is_simulator
            and not os.environ.get("DISPLAY")
            and not os.environ.get("WAYLAND_DISPLAY")
            and self._load_fast_svg_libs() is not None
        )
        with self._lock:
            viz_snap = dict(self._live_viz_snapshot) if is_live_viz else {}
            viz_seq = 0 if can_fast_blit else (int(viz_snap.get("seq", 0)) // 18 if is_live_viz else 0)
            if self._channel_strip and time.monotonic() < self._channel_strip_until:
                active_strip: dict[str, Any] | None = dict(self._channel_strip)
            else:
                self._channel_strip = None
                active_strip = None
        # Når hurtig fb0-blitting er aktiv, håndteres stripen 100 % in-process (~25 ms tegning / ~5 ms gjenoppretting) uten å trigge 2,7s ffmpeg!
        svg_strip = None if can_fast_blit else active_strip
        strip_sig = (
            ""
            if can_fast_blit
            else (
                f"{active_strip.get('selected_index')}:{len(active_strip.get('items') or [])}:{active_strip.get('hint','')}"
                if active_strip
                else ""
            )
        )

        tv_lyrics_on = bool(widgets_bundle.get("tv_lyrics_enabled", True))
        raw_lyrics = np_display.get("lyrics_info") if (tv_lyrics_on or np_viz_mode == "lyrics") else None
        lyrics_info = dict(raw_lyrics) if isinstance(raw_lyrics, dict) else None
        jukebox_info = dict(np_display["jukebox_info"]) if isinstance(np_display.get("jukebox_info"), dict) else None
        lyr_sig = f"{lyrics_info.get('index',-1)}:{lyrics_info.get('current','')[:24]}" if lyrics_info else ""
        jb_sig = (
            f"{jukebox_info.get('enabled')}:{jukebox_info.get('pin','')}:{jukebox_info.get('queue_count',0)}:{jukebox_info.get('next_label','')[:20]}"
            if jukebox_info
            else ""
        )

        show_now_playing = bool(np_display.get("active"))
        if show_now_playing:
            with self._lock:
                self._last_np_meta = {
                    "source": str(np_display.get("source") or "radio"),
                    "accent_color": str(np_display.get("accent_color") or ""),
                }
            # Når sanntids 12 FPS visualisering kjører direkte på fb0, oppdater fullskjerms-fremdrift roligere (15s vs 5s)
            pos_div = 15 if (is_live_viz and can_fast_blit) else 5
            pos_bucket = (int(np_display.get("position_sec") or 0) // pos_div) * pos_div
            dur_val = int(np_display.get("duration_sec") or 0)
            sig = (
                f"np|{minute_key}|{room_name}|{pin_code}|{require_pin}|{cast_url}|"
                f"{np_display.get('source','')}|{np_display.get('title','')}|{np_display.get('artist','')}|"
                f"{np_display.get('album','')}|{np_display.get('program_title','')}|{np_display.get('station_name','')}|"
                f"{np_display.get('codec','')}|{np_display.get('bitrate',0)}|{np_display.get('accent_color','')}|"
                f"{np_display.get('artwork_sig','')}|{np_display.get('station_logo_path','')}|"
                f"{pos_bucket}/{dur_val}|{np_display.get('volume',55)}|{np_display.get('muted',False)}|"
                f"{np_display.get('multiroom_label','')}|{w_sig}|{c_sig}|{strip_sig}|{np_viz_mode}:{viz_seq}|{lyr_sig}|{jb_sig}|{nd_sig}|{ann_sig}|{fb_target_w}x{fb_target_h}"
            )
        else:
            sig = (
                f"conf|{minute_key}|{room_name}|{pin_code}|{require_pin}|{cast_url}|{cast_disp_url}|"
                f"{lan_ip}|{ble_on}|{mice_on}|{ux_on}|{now_playing}|{hs_sig}|{texts_sig}|"
                f"{w_sig}|{c_sig}|{p_sig}|{strip_sig}|{jb_sig}|{nd_sig}|{ann_sig}|{fb_target_w}x{fb_target_h}"
            )

        with self._lock:
            if not force and sig == self._last_hud_signature and self._active_media_kind == "hud":
                return

            if show_now_playing:
                ok_svg = write_now_playing_hud_atomic(
                    self.hud_svg_path,
                    room_name=room_name,
                    source=str(np_display.get("source") or "radio"),
                    title=str(np_display.get("title") or ""),
                    artist=str(np_display.get("artist") or ""),
                    album=str(np_display.get("album") or ""),
                    program_title=str(np_display.get("program_title") or ""),
                    station_name=str(np_display.get("station_name") or ""),
                    codec=str(np_display.get("codec") or ""),
                    bitrate=int(np_display.get("bitrate") or 0),
                    accent_color=str(np_display.get("accent_color") or ""),
                    artwork_path=str(np_display.get("artwork_path") or ""),
                    station_logo_path=str(np_display.get("station_logo_path") or ""),
                    position_sec=int(np_display.get("position_sec") or 0),
                    duration_sec=int(np_display.get("duration_sec") or 0),
                    volume=int(np_display.get("volume") or 55),
                    muted=bool(np_display.get("muted", False)),
                    multiroom_label=str(np_display.get("multiroom_label") or ""),
                    cast_url=cast_url,
                    pin_code=pin_code,
                    require_pin=require_pin,
                    hostname_local=host_local,
                    low_res=self._low_mem,
                    target_w=fb_target_w,
                    target_h=fb_target_h,
                    weather_info=w_info,
                    calendar_info=c_info,
                    channel_strip=svg_strip,
                    viz_mode=np_viz_mode,
                    viz_data=viz_snap,
                    lyrics_info=lyrics_info,
                    jukebox_info=jukebox_info,
                    night_dim_opacity=nd_opacity,
                    announcement_banner=active_ann,
                )
            else:
                ok_svg = write_conference_hud_atomic(
                    self.hud_svg_path,
                    room_name=room_name,
                    cast_url=cast_url,
                    pin_code=pin_code,
                    require_pin=require_pin,
                    lan_ip="" if lan_ip.startswith("127.") else lan_ip,
                    hostname_local=host_local,
                    ble_active=bool(ble_on),
                    mice_active=bool(mice_on),
                    uxplay_active=bool(ux_on),
                    now_playing_text=now_playing,
                    low_res=self._low_mem,
                    target_w=fb_target_w,
                    target_h=fb_target_h,
                    custom_texts=custom_texts,
                    hotspot_active=bool(hs_hud.get("active")),
                    hotspot_ssid=str(hs_hud.get("ssid") or ""),
                    hotspot_password=str(hs_hud.get("password") or ""),
                    hotspot_qr_payload=str(hs_hud.get("qr_payload") or ""),
                    hotspot_band_label=str(hs_hud.get("band_label") or ""),
                    hotspot_open=hs_open,
                    cast_display_url=cast_disp_url,
                    weather_info=w_info,
                    calendar_info=c_info,
                    photo_data_uri=photo_uri,
                    channel_strip=svg_strip,
                    jukebox_info=jukebox_info,
                    night_dim_opacity=nd_opacity,
                    announcement_banner=active_ann,
                )
            if not ok_svg:
                return

            self._hud_display_mode = "now_playing" if show_now_playing else "conference"
            if self.is_simulator:
                self._last_hud_signature = sig
                self._active_media_kind = "hud"
                return

            if self._active_media_kind not in {"idle", "hud"} or self._uxplay_client_connected:
                return

        # Primærvei på Raspberry Pi (KMS/fbdev): skriv direkte til /dev/fb0 slik at UxPlay kan beholde DRM Master på :7050.
        # Unntak: Dersom kjernens /dev/fb0 står låst i ustabil 4K (> 1920x1080, f.eks. 4096x2160@24 før reboot med cmdline video=),
        # bruk mpv DRM i safe_drm_mode (1920x1080@60) så TV-en garantert får stabilt 1080p60-bilde med én gang!
        if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            fb_geom = self._read_fb0_geometry()
            fb_oversized_4k = bool(fb_geom is not None and (fb_geom[0] > 1920 or fb_geom[1] > 1080))
            if not fb_oversized_4k:
                if self._render_hud_to_fb0(hdmi):
                    reblit_strip = False
                    with self._lock:
                        self._last_hud_signature = sig
                        if self._active_media_kind in {"idle", "hud"}:
                            self._active_media_kind = "hud"
                        latest_viz = dict(self._live_viz_snapshot)
                        if self._channel_strip and time.monotonic() < self._channel_strip_until:
                            self._pending_strip_blit = dict(self._channel_strip)
                            reblit_strip = True
                    if reblit_strip:
                        self._strip_blit_event.set()
                    if show_now_playing and is_live_viz and latest_viz:
                        self._fast_blit_viz_card_to_fb0(
                            np_viz_mode,
                            latest_viz,
                            accent_color=str(np_display.get("accent_color") or ""),
                            source=str(np_display.get("source") or "radio"),
                        )
                    return
                if fb_geom is not None:
                    # /dev/fb0 (<=1080p) er tilgjengelig, men ffmpeg feilet midlertidig – ikke start konkurrerende mpv over UxPlay DRM
                    return

        with self._lock:
            if not self._ensure_mpv_video(static_image=True):
                return
            self._last_hud_signature = sig
            self._active_media_kind = "hud"

        self._ipc_cmd(["set_property", "image-display-duration", "inf"])
        self._ipc_cmd(["loadfile", str(self.hud_svg_path), "replace"])
        self._ipc_cmd(["set_property", "pause", False])

    def _hud_and_drm_watchdog_loop(self) -> None:
        """Overvåker aktiv AirPlay-skjermdeling (:7001), oppdager HDMI hotplug og holder velkomstskjermen på /dev/fb0 oppdatert."""
        ticks = 0
        while not self._stop_event.is_set():
            time.sleep(0.25)
            ticks += 1

            # Lukk utløpt kanal-/sporstripe lynraskt (~5 ms bakgrunns-restore) uten fullskjerms ffmpeg
            with self._lock:
                strip_expired = bool(self._channel_strip is not None and time.monotonic() >= self._channel_strip_until)
                ann_expired = bool(self._announcement_banner is not None and time.monotonic() >= self._announcement_until)
                if ann_expired:
                    self._announcement_banner = None
                    self._last_hud_signature = ""
            if strip_expired:
                self.clear_channel_strip()
            if ann_expired:
                self._refresh_standby_hud_if_idle(force=True)

            # 0. Oppdag nylig tilkoblet HDMI-TV passivt via sysfs hvert 5. sekund, og kjør aktiv DDC/EDID-vekking
            #    kun ved oppstart (tick 3 / 120) og hvert 10. minutt ved manglende HPD (unngår sudo/ELD-støy hvert 15. sek på headless Pi).
            if ticks == 3 or (ticks % 20 == 0 and not self._hdmi_was_connected):
                try:
                    do_active_probe = (not self.is_simulator) and (ticks in (3, 120) or ticks % 2400 == 0)
                    hdmi = detect_hdmi_displays(allow_probe=do_active_probe)
                    now_conn = bool(hdmi.get("connected") or self.is_simulator)
                    if now_conn and not self._hdmi_was_connected:
                        self._hdmi_was_connected = True
                        if self.get_tv_ui_mode() == "webapp":
                            self._reconcile_tv_kiosk_service()
                        else:
                            # Tegn velkomstskjerm og lås 1080p60 CRTC først, start deretter UxPlay med kmssink
                            self._refresh_standby_hud_if_idle(force=True)
                            if not self.is_simulator and shutil.which("uxplay"):
                                self._write_uxplayrc()
                                try:
                                    subprocess.run(
                                        ["sudo", "-n", "/usr/bin/systemctl", "restart", "midio-uxplay.service"],
                                        capture_output=True,
                                        timeout=4.0,
                                        check=False,
                                    )
                                except (OSError, subprocess.SubprocessError):
                                    pass
                                self._refresh_standby_hud_if_idle(force=True)
                    elif not now_conn:
                        self._hdmi_was_connected = False
                except Exception as exc:
                    logger.debug("HDMI-hotplug-sjekk feilet: %s", exc)

            # 1. Følg aktiv AirPlay Screen Mirroring-strøm på port 7050 (ignorerer passive /info-oppslag på port 7051)
            if not self.is_simulator:
                ap_mirroring = _has_established_tcp_on_port(AIRPLAY_MIRROR_PORT)
                if ap_mirroring and not self._uxplay_client_connected:
                    self._uxplay_client_connected = True
                    self._uxplay_connected_since = time.monotonic()
                    logger.info("Aktiv AirPlay-skjermdeling startet på :%d", AIRPLAY_MIRROR_PORT)
                elif not ap_mirroring and self._uxplay_client_connected:
                    session_dur = time.monotonic() - self._uxplay_connected_since
                    self._uxplay_client_connected = False
                    logger.info("AirPlay-skjermdeling avsluttet – gjenoppretter møteromsvisning på HDMI")
                    # Roter PIN etter fullført AirPlay-presentasjon i møteromsmodus
                    if session_dur >= 1.5 and self._mode == "conference":
                        self.rotate_pin(restart_uxplay=False)
                    # Restart UxPlay slik at kmssink umiddelbart slipper DRM-planet og kjernen restaurerer fb0 i fullskjerm
                    self._restart_uxplay_if_active()
                    self._refresh_standby_hud_if_idle(force=True)

            # 1b. Overvåk at mpv ikke har avsluttet uventet under aktiv Miracast-økt
            if not self.is_simulator and ticks % 8 == 0:
                mpv_died = False
                with self._lock:
                    if self._active_media_kind == "miracast" and self._proc is not None and self._proc.poll() is not None:
                        mpv_died = True
                if mpv_died:
                    err_tail = ""
                    if self.mpv_log_path.is_file():
                        try:
                            err_tail = self.mpv_log_path.read_text(encoding="utf-8", errors="replace").strip()[-400:]
                        except OSError:
                            pass
                    logger.warning("mpv avsluttet uventet under Miracast – avbryter økt og gjenoppretter HDMI: %s", err_tail or "ingen logg")
                    self.mice_receiver.abort_active_session()

            # 1b-webrtc. Oppdag dersom WebRTC-klienten koblet fra / lukket fanen
            if not self.is_simulator and ticks % 4 == 0:
                webrtc_ended = False
                need_pin_rotate = False
                with self._lock:
                    if self._active_media_kind == "webrtc" and (self._webrtc_proc is None or self._webrtc_proc.poll() is not None):
                        webrtc_ended = True
                        session_dur = (time.monotonic() - self._webrtc_started_mono) if self._webrtc_started_mono > 0.0 else 999.0
                        self._webrtc_started_mono = 0.0
                        self._active_cast_token = ""
                        self._terminate_mpv_locked()
                        self._active_media_kind = "idle"
                        # Ikke roter PIN dersom WebRTC-oppsettet (ICE/DTLS) feilet under 8.0 sek,
                        # slik at brukeren kan prøve igjen med samme PIN uten å taste på nytt.
                        need_pin_rotate = (self._mode == "conference") and (session_dur >= 8.0)
                if webrtc_ended:
                    logger.info("WebRTC /cast-økt avsluttet – gjenoppretter HDMI-visning")
                    if need_pin_rotate:
                        self.rotate_pin(restart_uxplay=False)
                    self._resume_uxplay_after_drm()
                    if self.on_webrtc_stop is not None:
                        try:
                            self.on_webrtc_stop()
                        except Exception:
                            pass
                    self._refresh_standby_hud_if_idle(force=True)

            # 1b-video. Oppdag når TV-video er ferdigspilt (EOF / mpv idle-active) og gjenopprett HUD + UxPlay
            if not self.is_simulator and ticks % 8 == 0:
                check_video_idle = False
                video_finished = False
                with self._lock:
                    if self._active_media_kind == "video" and (time.monotonic() - self._video_started_mono) >= 4.5:
                        if self._proc is None or self._proc.poll() is not None:
                            video_finished = True
                        else:
                            check_video_idle = True
                if check_video_idle:
                    idle_res = self._ipc_cmd(["get_property", "idle-active"])
                    if idle_res.get("error") == "success":
                        if idle_res.get("data") is False:
                            with self._lock:
                                self._video_ever_loaded = True
                        elif idle_res.get("data") is True:
                            with self._lock:
                                grace_expired = self._video_ever_loaded or (
                                    (time.monotonic() - self._video_started_mono) >= self._video_startup_grace_sec()
                                )
                            if grace_expired:
                                video_finished = True
                if video_finished:
                    cleaned_video = False
                    with self._lock:
                        if self._active_media_kind == "video":
                            self._terminate_mpv_locked()
                            self._active_media_kind = "idle"
                            self._paused = False
                            self._video_started_mono = 0.0
                            self._video_ever_loaded = False
                            cleaned_video = True
                    if cleaned_video:
                        logger.info("TV-video ferdigspilt – gjenoppretter møteromsvisning på HDMI")
                        self._resume_uxplay_after_drm()
                        if self.on_video_stop is not None:
                            try:
                                self.on_video_stop()
                            except Exception:
                                pass
                        self._refresh_standby_hud_if_idle(force=True)

            # 1b-screencast. Oppdag dødt HTTP-chunk screencast-fallback (> 16s uten data når ikke pauset)
            if not self.is_simulator and ticks % 12 == 0:
                sc_stale = False
                need_sc_rotate = False
                with self._lock:
                    if (
                        self._active_media_kind == "screencast"
                        and not self._paused
                        and self._screencast_bridge is not None
                        and (time.monotonic() - self._screencast_bridge.last_rx_mono) > 16.0
                    ):
                        sc_stale = True
                        self._active_cast_token = ""
                        self._terminate_mpv_locked()
                        self._active_media_kind = "idle"
                        need_sc_rotate = self._mode == "conference"
                if sc_stale:
                    logger.info("Screencast uten pakker i >16s – avslutter økt og gjenoppretter HDMI")
                    if need_sc_rotate:
                        self.rotate_pin(restart_uxplay=False)
                    self._resume_uxplay_after_drm()
                    if self.on_webrtc_stop is not None:
                        try:
                            self.on_webrtc_stop()
                        except Exception:
                            pass
                    self._refresh_standby_hud_if_idle(force=True)

            # 1c. Aktiv live catch-up (hvert 0.5 s) for Miracast og /cast: spoler mykt inn oppstarts- og nettverkskø
            if not self.is_simulator and ticks % 2 == 0:
                with self._lock:
                    live_kind = self._active_media_kind
                    live_paused = self._paused
                    live_bridge = self._screencast_bridge
                    cur_speed = self._live_speed
                if live_kind in {"miracast", "screencast"} and not live_paused:
                    queued = live_bridge.queued_chunks() if (live_kind == "screencast" and live_bridge is not None) else 0
                    cache_res = self._ipc_cmd(["get_property", "demuxer-cache-duration"])
                    raw_dur = cache_res.get("data") if cache_res.get("error") == "success" else None
                    cache_dur = float(raw_dur) if isinstance(raw_dur, (int, float)) else 0.0

                    if cache_dur > 1.5 or queued >= 8:
                        target_speed = 1.5
                    elif cache_dur > 0.55 or queued >= 4:
                        target_speed = 1.25
                    elif cache_dur > 0.20 or queued >= 2:
                        target_speed = 1.10
                    elif cache_dur <= 0.12 and queued <= 1:
                        target_speed = 1.0
                    else:
                        target_speed = cur_speed

                    if target_speed != cur_speed:
                        res_spd = self._ipc_cmd(["set_property", "speed", target_speed])
                        if res_spd.get("error") == "success":
                            with self._lock:
                                self._live_speed = target_speed

            # 2. Oppdater HDMI umiddelbart ved medie-/låt-/coverendring (med 0.35s debounce), ellers hvert 5./10. sekund
            strip_expired = False
            with self._lock:
                if self._channel_strip is not None and time.monotonic() >= self._channel_strip_until:
                    self._channel_strip = None
                    self._channel_strip_until = 0.0
                    strip_expired = True
            if strip_expired:
                if self._restore_fb0_strip_bg():
                    strip_expired = False
                else:
                    with self._lock:
                        self._last_hud_signature = ""
            dirty_ready = strip_expired or (self._hud_dirty_event.is_set() and (time.monotonic() - self._hud_last_dirty_ts) >= 0.35)
            periodic_tick = (ticks % 20 == 0) if self._hud_display_mode == "now_playing" else (ticks % 40 == 0)
            if dirty_ready or periodic_tick:
                if dirty_ready:
                    self._hud_dirty_event.clear()
                try:
                    self._refresh_standby_hud_if_idle(force=False)
                except Exception as exc:
                    logger.debug("HUD-oppdatering feilet: %s", exc)

    def toggle_pause(self) -> bool:
        self._paused = not self._paused
        if not self.is_simulator:
            with self._lock:
                if self._active_media_kind == "webrtc":
                    self._send_webrtc_cmd_locked({"cmd": "pause", "paused": self._paused})
                    return self._paused
            self._ipc_cmd(["set_property", "pause", self._paused])
        return self._paused

    def seek_relative(self, delta_sec: int) -> bool:
        if self.is_simulator:
            self._sim_pos_sec = max(0.0, float(getattr(self, "_sim_pos_sec", 0.0)) + float(delta_sec))
            return True
        res = self._ipc_cmd(["seek", int(delta_sec), "relative"])
        return res.get("error") == "success"

    def seek_absolute(self, pos_sec: float) -> bool:
        clamped = max(0.0, float(pos_sec or 0.0))
        if self.is_simulator:
            self._sim_pos_sec = clamped
            return True
        res = self._ipc_cmd(["seek", round(clamped, 2), "absolute"])
        return res.get("error") == "success"

    def cycle_subtitles(self) -> bool:
        if self.is_simulator:
            return True
        return self._ipc_cmd(["cycle", "sub"]).get("error") == "success"

    def cycle_audio_track(self) -> bool:
        if self.is_simulator:
            return True
        return self._ipc_cmd(["cycle", "audio"]).get("error") == "success"

    def set_audio_track(self, mpv_aid: int) -> bool:
        aid_i = max(1, int(mpv_aid or 1))
        if self.is_simulator:
            self._sim_aid = aid_i
            return True
        with self._lock:
            is_dvd = bool(self._video_is_dvd and self._active_media_kind == "video")
            if is_dvd:
                self._dvd_audio_idx = aid_i - 1
                self._dvd_audio_synced = False
        if is_dvd and self._apply_dvd_audio_idx_from_tracklist(aid_i - 1):
            return True
        return self._ipc_cmd(["set_property", "aid", aid_i]).get("error") == "success"

    def set_subtitle_track(self, mpv_sid: int | str, ext_sub_path: str = "") -> bool:
        if self.is_simulator:
            self._sim_sid = ext_sub_path or mpv_sid
            return True
        if ext_sub_path:
            return self._ipc_cmd(["sub-add", str(ext_sub_path), "select"]).get("error") == "success"
        if str(mpv_sid).lower() in {"no", "off", "0", ""}:
            return self._ipc_cmd(["set_property", "sid", "no"]).get("error") == "success"
        try:
            return self._ipc_cmd(["set_property", "sid", int(mpv_sid)]).get("error") == "success"
        except (TypeError, ValueError):
            return False

    def step_chapter(self, delta: int) -> bool:
        step = 1 if int(delta) >= 0 else -1
        if self.is_simulator:
            return True
        return self._ipc_cmd(["add", "chapter", step]).get("error") == "success"

    def set_audio_delay(self, delay_sec: float, *, bus_latency_comp_sec: float | None = None) -> bool:
        clamped = max(-5.0, min(3.0, round(float(delay_sec or 0.0), 3)))
        if bus_latency_comp_sec is not None:
            self._bus_latency_comp_sec = max(-0.5, min(0.5, round(float(bus_latency_comp_sec), 3)))
        if self.is_simulator:
            self._sim_audio_delay = clamped
            return True
        bus_comp = float(getattr(self, "_bus_latency_comp_sec", 0.0) or 0.0)
        eff_mpv_delay = round(clamped + (bus_comp if abs(clamped) < 0.01 else 0.0), 3)
        return self._ipc_cmd(["set_property", "audio-delay", eff_mpv_delay]).get("error") == "success"

    def get_playback_progress(self) -> dict[str, Any]:
        """Henter sanntids avspillingsposisjon, varighet, kapittel og lyd-/tekstvalg fra mpv IPC."""
        if self.is_simulator:
            with self._lock:
                active = bool(self._sim_playing and self._active_media_kind == "video")
            return {
                "active": active,
                "paused": bool(self._paused),
                "position_sec": int(round(float(getattr(self, "_sim_pos_sec", 0.0)))),
                "duration_sec": 0,
                "chapter": 0,
                "chapters": 0,
                "audio_delay_sec": float(getattr(self, "_sim_audio_delay", 0.0)),
            }

        with self._lock:
            is_vid = self._active_media_kind == "video" and self._proc is not None and self._proc.poll() is None
        if not is_vid:
            return {
                "active": False,
                "paused": False,
                "position_sec": 0,
                "duration_sec": 0,
                "chapter": 0,
                "chapters": 0,
                "audio_delay_sec": 0.0,
            }

        def _prop(name: str, default: Any) -> Any:
            r = self._ipc_cmd(["get_property", name])
            return r.get("data", default) if r.get("error") == "success" else default

        idle_res = self._ipc_cmd(["get_property", "idle-active"])
        idle_active = bool(idle_res.get("data") is True) if idle_res.get("error") == "success" else False
        if idle_res.get("error") == "success" and idle_res.get("data") is False:
            with self._lock:
                self._video_ever_loaded = True
        with self._lock:
            grace_expired = self._video_ever_loaded or (
                (time.monotonic() - self._video_started_mono) > self._video_startup_grace_sec()
            )
            dvd_a_idx = None
            if self._video_is_dvd and self._dvd_audio_idx is not None:
                self._dvd_track_recheck_tick = int(getattr(self, "_dvd_track_recheck_tick", 0)) + 1
                # Sjekk også periodisk (hvert ~7.5s eller ved <2 spor) i tilfelle DVD gikk fra 1-spors studio-intro til 5-spors hovedfilm!
                if (
                    not self._dvd_audio_synced
                    or int(getattr(self, "_dvd_audio_synced_count", 0)) <= 1
                    or (self._dvd_track_recheck_tick % 3 == 0)
                ):
                    dvd_a_idx = self._dvd_audio_idx
        if idle_active and grace_expired:
            return {
                "active": False,
                "eof": True,
                "paused": False,
                "position_sec": 0,
                "duration_sec": 0,
                "chapter": 0,
                "chapters": 0,
                "audio_delay_sec": 0.0,
            }
        if not idle_active and dvd_a_idx is not None:
            self._apply_dvd_audio_idx_from_tracklist(dvd_a_idx)

        pos_raw = _prop("time-pos", 0.0)
        dur_raw = _prop("duration", 0.0)
        paused_raw = _prop("pause", self._paused)
        chap_raw = _prop("chapter", 0)
        chaps_raw = _prop("chapters", 0)
        adelay_raw = _prop("audio-delay", 0.0)
        self._paused = bool(paused_raw)
        try:
            pos_i = max(0, int(round(float(pos_raw or 0.0))))
        except (TypeError, ValueError):
            pos_i = 0
        try:
            dur_i = max(0, int(round(float(dur_raw or 0.0))))
        except (TypeError, ValueError):
            dur_i = 0
        return {
            "active": True,
            "paused": bool(paused_raw),
            "position_sec": pos_i,
            "duration_sec": dur_i,
            "chapter": max(0, int(chap_raw or 0)),
            "chapters": max(0, int(chaps_raw or 0)),
            "audio_delay_sec": round(float(adelay_raw or 0.0), 2),
        }

    def set_volume(self, volume: int, muted: bool = False) -> None:
        if self.is_simulator:
            return
        vol_i = max(0, min(100, int(volume)))
        with self._lock:
            if self._active_media_kind == "hud":
                return
            if self._active_media_kind == "webrtc":
                self._send_webrtc_cmd_locked({"cmd": "volume", "volume": vol_i, "muted": bool(muted)})
                return
        self._ipc_cmd(["set_property", "volume", vol_i])
        self._ipc_cmd(["set_property", "mute", bool(muted)])

    @staticmethod
    def _ass_escape(text: str) -> str:
        clean = str(text or "").replace("\r", " ").replace("\n", " ").replace("\\", "/")
        return clean.replace("{", "(").replace("}", ")")

    @staticmethod
    def _fmt_hms(seconds: int) -> str:
        s = max(0, int(seconds))
        hh = s // 3600
        mm = (s % 3600) // 60
        ss = s % 60
        if hh > 0:
            return f"{hh}:{mm:02d}:{ss:02d}"
        return f"{mm:02d}:{ss:02d}"

    def build_cinema_osd_ass(self, hud: dict[str, Any]) -> str:
        """Bygger 1920x1080 ASS vektorgrafikk og typografi for interaktiv Kino-HUD oppå aktiv HDMI-video i mpv."""
        title = self._ass_escape(str(hud.get("title") or "Midio Kino"))[:54]
        paused = bool(hud.get("paused", False))
        pos_sec = max(0, int(hud.get("position_sec") or 0))
        dur_sec = max(0, int(hud.get("duration_sec") or 0))
        dsp_label = self._ass_escape(str(hud.get("dsp_label") or "Flat"))[:18]
        vol_label = self._ass_escape(str(hud.get("vol_label") or "55%"))[:14]
        clock_str = self._ass_escape(str(hud.get("clock") or dt.datetime.now().strftime("%H:%M")))[:8]
        hint_text = self._ass_escape(str(hud.get("hint") or ""))[:132]
        buttons = list(hud.get("buttons") or [])
        sel_idx = int(hud.get("selected_idx") or 0)
        if buttons:
            sel_idx = sel_idx % len(buttons)

        lines: list[str] = []
        fn = "\\fnDejaVu Sans"

        # 1. Mørk, høy-kontrast hovedboks nederst på skjermen (x=72..1848, y=756..1046) + himmelblå toppstripe
        lines.append("{\\an7\\pos(0,0)\\p1\\bord0\\shad0\\1c&H18100C&\\1a&H12&}m 72 756 l 1848 756 1848 1046 72 1046{\\p0}")
        lines.append("{\\an7\\pos(0,0)\\p1\\bord0\\shad0\\1c&HF8BD38&\\1a&H28&}m 72 756 l 1848 756 1848 760 72 760{\\p0}")

        # 2. Tittel + Status øverst i HUD-en
        badge_col = "&H0B9EF5&" if paused else "&H81B910&"
        badge_txt = "PAUSE" if paused else "SPILLER"
        lines.append(
            f"{{\\an7\\pos(108,778){fn}\\b1\\fs22\\bord0\\shad0\\1c{badge_col}}}{badge_txt}"
            f"{{\\1c&HFFFFFF&\\fs28}}   {title}"
        )
        summary_right = f"LYDMODUS: {dsp_label.upper()}   •   VOLUM: {vol_label}   •   {clock_str}"
        lines.append(f"{{\\an9\\pos(1812,784){fn}\\b1\\fs19\\bord0\\shad0\\1c&HD4D4D8&}}{summary_right}")

        # 3. Tidslinje og fremdriftsbar (x=242..1516, y=840..856)
        pos_txt = self._fmt_hms(pos_sec)
        if dur_sec > 0:
            rem_sec = max(0, dur_sec - pos_sec)
            pct = max(0.0, min(1.0, float(pos_sec) / float(dur_sec)))
            right_time_txt = f"{self._fmt_hms(dur_sec)}   (-{self._fmt_hms(rem_sec)})"
        else:
            pct = 0.0
            right_time_txt = "DIREKTE / UKJENT LENGDE"

        lines.append(f"{{\\an4\\pos(108,848){fn}\\b1\\fs21\\bord0\\shad0\\1c&HFFFFFF&}}{pos_txt}")
        bar_x0, bar_x1 = 204, 1580
        bar_w = bar_x1 - bar_x0
        fill_x1 = bar_x0 + max(6, int(round(bar_w * pct))) if (dur_sec > 0 and pos_sec > 0) else bar_x0
        lines.append(
            f"{{\\an7\\pos(0,0)\\p1\\bord0\\shad0\\1c&H382A26&\\1a&H00&}}m {bar_x0} 840 l {bar_x1} 840 {bar_x1} 856 {bar_x0} 856{{\\p0}}"
        )
        if fill_x1 > bar_x0:
            lines.append(
                f"{{\\an7\\pos(0,0)\\p1\\bord0\\shad0\\1c&HF8BD38&\\1a&H00&}}m {bar_x0} 840 l {fill_x1} 840 {fill_x1} 856 {bar_x0} 856{{\\p0}}"
            )
            knob_x0 = max(bar_x0, fill_x1 - 4)
            knob_x1 = min(bar_x1 + 4, fill_x1 + 5)
            lines.append(
                f"{{\\an7\\pos(0,0)\\p1\\bord0\\shad0\\1c&HFFFFFF&\\1a&H00&}}m {knob_x0} 836 l {knob_x1} 836 {knob_x1} 860 {knob_x0} 860{{\\p0}}"
            )
        lines.append(f"{{\\an6\\pos(1812,848){fn}\\b1\\fs20\\bord0\\shad0\\1c&HA8A29E&}}{right_time_txt}")

        # 4. Interaktiv knapperekke (9 tydelige 10-fots valg)
        if buttons:
            n_btns = len(buttons)
            total_w = 1704
            gap = 10
            btn_w = max(120, (total_w - gap * (n_btns - 1)) // n_btns)
            start_x = 108
            y0, y1 = 886, 976
            for idx, btn in enumerate(buttons):
                bx0 = start_x + idx * (btn_w + gap)
                bx1 = bx0 + btn_w
                cx = (bx0 + bx1) // 2
                is_sel = idx == sel_idx
                cat_lbl = self._ass_escape(str(btn.get("label") or ""))[:16]
                val_lbl = self._ass_escape(str(btn.get("value") or ""))[:18]

                if is_sel:
                    # Kritthvit ytre fokusramme + dyp himmelblå aktiv bakgrunn
                    lines.append(
                        f"{{\\an7\\pos(0,0)\\p1\\bord0\\shad0\\1c&HF8BD38&\\1a&H20&}}m {bx0 - 4} {y0 - 4} l {bx1 + 4} {y0 - 4} {bx1 + 4} {y1 + 4} {bx0 - 4} {y1 + 4}{{\\p0}}"
                    )
                    lines.append(
                        f"{{\\an7\\pos(0,0)\\p1\\bord0\\shad0\\1c&HFFFFFF&\\1a&H00&}}m {bx0 - 2} {y0 - 2} l {bx1 + 2} {y0 - 2} {bx1 + 2} {y1 + 2} {bx0 - 2} {y1 + 2}{{\\p0}}"
                    )
                    lines.append(
                        f"{{\\an7\\pos(0,0)\\p1\\bord0\\shad0\\1c&H583810&\\1a&H00&}}m {bx0 + 1} {y0 + 1} l {bx1 - 1} {y0 + 1} {bx1 - 1} {y1 - 1} {bx0 + 1} {y1 - 1}{{\\p0}}"
                    )
                    cat_col = "&HFDE68A&"
                    val_col = "&HFFFFFF&"
                else:
                    lines.append(
                        f"{{\\an7\\pos(0,0)\\p1\\bord0\\shad0\\1c&H2A201B&\\1a&H08&}}m {bx0} {y0} l {bx1} {y0} {bx1} {y1} {bx0} {y1}{{\\p0}}"
                    )
                    cat_col = "&HA1A1AA&"
                    val_col = "&HE4E4E7&"

                lines.append(f"{{\\an8\\pos({cx},{y0 + 12}){fn}\\b1\\fs16\\bord0\\shad0\\1c{cat_col}}}{cat_lbl}")
                lines.append(f"{{\\an2\\pos({cx},{y1 - 12}){fn}\\b1\\fs21\\bord0\\shad0\\1c{val_col}}}{val_lbl}")

        # 5. Kontekst- og fargetasthint nederst
        if hint_text:
            lines.append(f"{{\\an5\\pos(960,1014){fn}\\b1\\fs17\\bord0\\shad0\\1c&H7DD3FC&}}{hint_text}")

        return "\n".join(lines)

    def render_video_osd_hud(self, hud_state: dict[str, Any]) -> bool:
        """Tegner eller oppdaterer interaktiv Kino-HUD oppå aktiv HDMI-video via persistent mpv osd-overlay."""
        ass_data = self.build_cinema_osd_ass(hud_state)
        with self._lock:
            self._last_cinema_osd_state = dict(hud_state)
            is_vid = self._active_media_kind == "video"
        if self.is_simulator:
            return is_vid
        if not is_vid:
            return False
        res = self._osd_ipc_cmd(["osd-overlay", 1, "ass-events", ass_data, 1920, 1080, 10])
        return res.get("error") == "success"

    def clear_video_osd_hud(self) -> None:
        """Skjuler Kino-HUD i mpv umiddelbart."""
        with self._lock:
            self._last_cinema_osd_state = None
            is_vid = self._active_media_kind == "video"
        if self.is_simulator or not is_vid:
            return
        self._osd_ipc_cmd(["osd-overlay", 1, "none", ""])

    def stop(self) -> None:
        self._paused = False
        self._sim_playing = False
        self.mice_receiver.abort_active_session()
        rotate_after_cast = False
        with self._lock:
            self._active_cast_token = ""
            prev_kind = self._active_media_kind
            webrtc_dur = (time.monotonic() - self._webrtc_started_mono) if self._webrtc_started_mono > 0.0 else 999.0
            self._webrtc_started_mono = 0.0
            self._video_started_mono = 0.0
            if prev_kind in {"screencast", "miracast"} and self._mode == "conference":
                rotate_after_cast = True
            elif prev_kind == "webrtc" and self._mode == "conference" and webrtc_dur >= 8.0:
                rotate_after_cast = True
            self._terminate_mpv_locked()
            self._active_media_kind = "idle"
            if self.screencast_pipe.exists():
                try:
                    self.screencast_pipe.unlink()
                except OSError:
                    pass

        if rotate_after_cast:
            self.rotate_pin(restart_uxplay=False)
        self._resume_uxplay_after_drm()
        # Vis møteroms-velkomstskjerm igjen dersom den er aktivert
        self._refresh_standby_hud_if_idle(force=True)

    def shutdown(self) -> None:
        self._stop_event.set()
        self.usb_hotspot.shutdown()
        self.ble_beacon.stop()
        self.mice_receiver.stop()
        with self._lock:
            self._terminate_mpv_locked()
            self._active_media_kind = "idle"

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

    # --- AirPlay TV (UxPlay), DLNA, MS-MICE/Miracast & BLE Nærhetsfyr ---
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
        rec = (receiver or "").strip().lower()
        if rec == "mice":
            self.configure_conference(mice_enabled=bool(enabled))
            return True
        if rec == "ble":
            self.configure_conference(ble_proximity=bool(enabled))
            return True
        if rec not in {"uxplay", "dlna"}:
            return False

        if rec == "uxplay":
            self._write_uxplayrc()
            if enabled:
                with self._lock:
                    drm_busy = (
                        self._uxplay_paused_for_mpv
                        or self._uxplay_client_connected
                        or self._active_media_kind in {"webrtc", "screencast", "miracast", "video"}
                    )
                    if drm_busy and self._active_media_kind in {"webrtc", "screencast", "miracast", "video"}:
                        self._uxplay_paused_for_mpv = True
                if drm_busy:
                    # Ikke start UxPlay mens WebRTC/mpv eier DRM Master – den gjenopptas automatisk når økten slutter
                    if self._ble_enabled:
                        self.ble_beacon.start()
                    return True

        if self.is_simulator:
            if rec == "uxplay":
                self._sim_uxplay = enabled
            else:
                self._sim_dlna = enabled
            self._refresh_standby_hud_if_idle(force=True)
            return True

        unit = "midio-uxplay.service" if rec == "uxplay" else "midio-dlna.service"
        # Bruk 'restart' ved påslåing av uxplay slik at også en tidligere feilet systemd-enhet tilbakestilles rent
        action = ("restart" if rec == "uxplay" else "start") if enabled else "stop"
        try:
            res = subprocess.run(
                ["sudo", "-n", "/usr/bin/systemctl", action, unit],
                capture_output=True,
                timeout=5.0,
                check=False,
            )
            ok = res.returncode == 0
            if ok and enabled:
                time.sleep(0.55)
                ok = self._service_active(unit)
            if ok and rec == "uxplay":
                if enabled and self._ble_enabled:
                    self.ble_beacon.start()
                self._refresh_standby_hud_if_idle(force=True)
            return ok
        except (OSError, subprocess.SubprocessError):
            return False

    def status(self, include_pin: bool = False) -> dict[str, Any]:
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

        kiosk_installed = self._is_tv_kiosk_installed()
        kiosk_active = kiosk_installed and self._is_tv_kiosk_active()
        ble_st = self.ble_beacon.status()
        mice_st = self.mice_receiver.status()
        hotspot_st = self.usb_hotspot.status(include_secret=include_pin)
        with self._lock:
            mode = self._mode
            tv_ui_mode = self._tv_ui_mode
            show_hud = self._show_standby_hud
            room_name = self._room_name
            custom_texts = dict(self._custom_texts)
            pin_val = self._pin_code if include_pin else ""
            media_kind = self._active_media_kind
            hud_mode = self._hud_display_mode
            ux_connected = self._uxplay_client_connected

        disp_state = (
            "airplay_tv"
            if ux_connected
            else ("webapp" if (tv_ui_mode == "webapp" and media_kind in {"idle", "hud"}) else media_kind)
        )
        return {
            "hdmi": hdmi,
            "max_resolution": "720p H.264 (RPi 3)" if self._low_mem else "1080p60 (RPi 4/5)",
            "paused": self._paused,
            "active_display_state": disp_state,
            "tv_ui_mode": tv_ui_mode,
            "tv_kiosk": {
                "installed": kiosk_installed,
                "active": kiosk_active,
                "low_memory_warning": self._low_mem,
            },
            "ytdlp_installed": ytdlp_installed,
            "uxplay": {
                "installed": ux_installed,
                "active": ux_active,
                "streaming": ux_connected,
                "port": AIRPLAY_RTSP_PORT,
            },
            "dlna": {
                "installed": dlna_installed,
                "active": dlna_active,
            },
            "mice": mice_st,
            "ble_beacon": ble_st,
            "hotspot": hotspot_st,
            "widgets": self.tv_widgets.status(include_locations=False, refresh_network=False),
            "conference": {
                "mode": mode,
                "tv_ui_mode": tv_ui_mode,
                "require_pin": mode == "conference",
                "show_standby_hud": show_hud,
                "hud_displaying": media_kind == "hud" and tv_ui_mode != "webapp",
                "hud_mode": hud_mode,
                "room_name": room_name,
                "cast_path": "/cast",
                "cast_url": self._default_cast_url(),
                "cast_display_url": self._cast_display_url,
                "pin_code": pin_val,
                "texts": custom_texts,
                "default_texts": dict(DEFAULT_CONFERENCE_TEXTS),
            },
        }
