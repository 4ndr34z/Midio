"""USB CD-spiller («Sett inn CD -> Spill direkte til hele huset eller Rip automatisk til FLAC»)."""

from __future__ import annotations

import array
import base64
import collections
import ctypes
import errno
import fcntl
import hashlib
import ipaddress
import json
import logging
import mmap
import os
import random
import re
import select
import shutil
import socket
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger("midio.usb_cd")

# Linux CD-ROM ioctl-konstanter (<linux/cdrom.h>)
_CDROMREADTOCHDR = 0x5305
_CDROMREADTOCENTRY = 0x5306
_CDROMREADAUDIO = 0x530E
_CDROM_SELECT_SPEED = 0x5322
_CDROM_MEDIA_CHANGED = 0x5325
_CDROM_DRIVE_STATUS = 0x5326
_CDROM_DISC_STATUS = 0x5327
_CDROM_LOCKDOOR = 0x5329
_CDROM_LBA = 0x01
_CDROM_LEADOUT = 0xAA
_CDS_NO_DISC = 1
_CDS_TRAY_OPEN = 2
_CDS_DRIVE_NOT_READY = 3
_CDS_DISC_OK = 4
_CDS_AUDIO = 100
_CDS_MIXED = 105
_CD_FRAMESIZE_RAW = 2352
_F_SETPIPE_SZ = 1031
_SG_IO = 0x2285
_SG_DXFER_FROM_DEV = -3


class _SgIoHdr(ctypes.Structure):
    """Linux <scsi/sg.h> sg_io_hdr_t for direkte 12-byte MMC READ CD (0xBE) utenom cdrom.c CDDA_OLD-feilmodus."""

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

_USER_AGENT = "Midio-HiFi/2.1 (+https://github.com/4ndr34z/Midio)"
_SAFE_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def _sanitize_fs_component(raw: str, fallback: str) -> str:
    cleaned = _SAFE_FILENAME_RE.sub(" ", (raw or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")[:96]
    return cleaned or fallback


def compute_musicbrainz_discid(first_track: int, last_track: int, leadout_offset: int, track_offsets: list[int]) -> str:
    """Beregner offisiell MusicBrainz DiscID (SHA-1 over hex-TOC med . _ - base64-alfabet).

    Alle offsets er Red Book rammer (LBA + 150, 75 rammer/sek).
    """
    sha = hashlib.sha1()
    sha.update(f"{first_track:02X}".encode("ascii"))
    sha.update(f"{last_track:02X}".encode("ascii"))
    sha.update(f"{leadout_offset:08X}".encode("ascii"))
    for idx in range(99):
        off = track_offsets[idx] if idx < len(track_offsets) else 0
        sha.update(f"{off:08X}".encode("ascii"))
    b64 = base64.b64encode(sha.digest()).decode("ascii")
    return b64.replace("+", ".").replace("/", "_").replace("=", "-")


def _is_safe_https(url: str) -> bool:
    try:
        sp = urllib.parse.urlsplit(url)
        if sp.scheme != "https" or not sp.hostname:
            return False
        for info in socket.getaddrinfo(sp.hostname, sp.port or 443, type=socket.SOCK_STREAM):
            ip_obj = ipaddress.ip_address(info[4][0])
            if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved:
                return False
        return True
    except (OSError, ValueError):
        return False


class UsbCdController:
    """Overvåker USB CD-drev (/dev/sr0), slår opp MusicBrainz + Cover Art og støtter avspilling og tapsfri FLAC-ripping."""

    def __init__(
        self,
        *,
        run_dir: Path,
        state_dir: Path,
        library_root: Path | None = None,
        is_simulator: bool = False,
        on_disc_inserted_cb: Callable[[dict[str, Any], str], None] | None = None,
        on_rip_finished_cb: Callable[[dict[str, Any]], None] | None = None,
        on_state_change_cb: Callable[[], None] | None = None,
        is_busy_cb: Callable[[], bool] | None = None,
        dev_io_lock: threading.Lock | threading.RLock | None = None,
    ) -> None:
        self.run_dir = run_dir
        self.state_dir = state_dir
        self.library_root = library_root or Path("/var/lib/midio/owntone-media")
        self.is_simulator = is_simulator
        self._on_disc_inserted_cb = on_disc_inserted_cb
        self._on_rip_finished_cb = on_rip_finished_cb
        self._on_state_change_cb = on_state_change_cb
        self._is_busy_cb = is_busy_cb

        self.config_path = self.state_dir / "usb_cd_config.json"
        self.disc_cache_path = self.state_dir / "cd_disc_cache.json"
        self.resume_cache_path = self.state_dir / "cd_resume_state.json"
        self.cover_cache_dir = self.state_dir / "cd_covers"
        self.cover_path = self.run_dir / "cd_cover.jpg"
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._cancel_rip_event = threading.Event()

        self._cfg: dict[str, Any] = {
            "device": "/dev/sr0",
            "auto_action": "ask",  # ask | play | rip
            "auto_eject_after_rip": True,
            "shuffle": False,
            "repeat": "off",  # off | one | all
        }
        self._resume_map: dict[str, dict[str, Any]] = {}
        self._last_resume_disk_save_mono = 0.0
        self._load_config()
        self._load_resume_cache()

        self._drive_present = False
        self._drive_model = "Simulator CD-ROM" if is_simulator else ""
        self._disc_present = False
        self._power_warning = False
        self._power_stall_until = 0.0
        self._probe_inflight = False
        self._force_reprobe = False
        self._idle_toc_verify_ticks = 0
        self._current_disc: dict[str, Any] | None = None
        self._active_device: str = str(self._cfg["device"])
        self._cover_bytes: bytes | None = None
        self._rip_state: dict[str, Any] = {
            "active": False,
            "track_num": 0,
            "total_tracks": 0,
            "percent": 0,
            "current_title": "",
            "dest_dir": "",
            "error": "",
            "completed_at": 0.0,
        }

        # Dedikert stillegående CDDA -> tmpfs RAM-buffer -> PipeWire (midio_input_bus) PCM-motor
        # (leser hvert spor uavbrutt til RAM på ~12-15s uten pipe-backpressure, hvoretter CD-drevet spinner helt ned!)
        self._dev_io_lock: threading.Lock | threading.RLock = dev_io_lock or threading.RLock()
        self._last_vbus_recover_mono = 0.0
        self._play_lock = threading.Lock()
        self._play_cd_proc: subprocess.Popen[bytes] | None = None
        self._play_cd_thread: threading.Thread | None = None
        self._play_pw_proc: subprocess.Popen[bytes] | None = None
        self._play_stop_ev = threading.Event()
        self._play_session_seq = 0
        self._play_active = False
        self._cd_rip_active = False
        self._resume_play_on_next_disc_until = 0.0
        self._play_cur_track_idx = 0
        self._play_cur_track_offset_sec = 0.0
        self._play_cur_track_bytes = 0
        self._play_started_mono = 0.0
        self._play_disc_snapshot: dict[str, Any] | None = None
        self._ducked = False
        self._cleanup_stale_pcm_cache()

        self._thread = threading.Thread(target=self._poll_loop, name="midio-usb-cd", daemon=True)
        self._thread.start()

    def _load_config(self) -> None:
        if not self.config_path.is_file():
            return
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                act = str(data.get("auto_action") or "ask").strip().lower()
                if act in {"ask", "play", "rip"}:
                    self._cfg["auto_action"] = act
                self._cfg["auto_eject_after_rip"] = bool(data.get("auto_eject_after_rip", True))
                dev = str(data.get("device") or "/dev/sr0").strip()
                if re.fullmatch(r"/dev/(?:sr[0-3]|cdrom)", dev):
                    self._cfg["device"] = dev
                if "shuffle" in data:
                    self._cfg["shuffle"] = bool(data.get("shuffle"))
                rep = str(data.get("repeat") or "off").strip().lower()
                if rep in {"off", "one", "all"}:
                    self._cfg["repeat"] = rep
        except (OSError, ValueError):
            pass

    def set_ducked(self, ducked: bool) -> None:
        self._ducked = bool(ducked)

    def _load_resume_cache(self) -> None:
        if not self.resume_cache_path.is_file():
            return
        try:
            raw = json.loads(self.resume_cache_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                with self._lock:
                    self._resume_map = {str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)}
        except (OSError, ValueError):
            pass

    def _persist_resume_cache_locked(self) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            if len(self._resume_map) > 120:
                oldest = sorted(self._resume_map.items(), key=lambda kv: float(kv[1].get("updated_ts", 0.0)))
                for k_old, _ in oldest[:-100]:
                    self._resume_map.pop(k_old, None)
            tmp = self.resume_cache_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._resume_map, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.resume_cache_path)
            self._last_resume_disk_save_mono = time.monotonic()
        except OSError:
            pass

    def save_current_resume_position(self, force_disk: bool = False) -> None:
        prog = self.get_playback_progress()
        if prog is None:
            return
        cur_idx, rel_pos, dur_f = prog
        with self._lock:
            disc = self._play_disc_snapshot or self._current_disc
            if not disc:
                return
            discid = str(disc.get("discid") or "").strip()
            if not discid:
                return
            tracks = list(disc.get("tracks") or [])
            if not tracks or cur_idx >= len(tracks):
                return
            tr = tracks[cur_idx]
            t_no = int(tr.get("num") or (cur_idx + 1))
            if t_no <= 1 and rel_pos < 8.0:
                return
            if cur_idx == len(tracks) - 1 and rel_pos >= max(8.0, dur_f - 4.0):
                self._resume_map.pop(discid, None)
            else:
                mm, ss = int(rel_pos) // 60, int(rel_pos) % 60
                self._resume_map[discid] = {
                    "track_num": t_no,
                    "offset_sec": round(rel_pos, 1),
                    "mmss": f"{mm:02d}:{ss:02d}",
                    "title": str(tr.get("title") or f"Spor {t_no:02d}")[:120],
                    "album": str(disc.get("album") or "Lyd-CD")[:120],
                    "updated_ts": round(time.time(), 1),
                }
            if force_disk or (time.monotonic() - self._last_resume_disk_save_mono) >= 12.0:
                self._persist_resume_cache_locked()

    def clear_disc_resume(self, discid: str) -> None:
        if not discid:
            return
        with self._lock:
            if discid in self._resume_map:
                self._resume_map.pop(discid, None)
                self._persist_resume_cache_locked()

    def get_disc_resume(self, discid: str = "") -> dict[str, Any] | None:
        with self._lock:
            did = (discid or str((self._current_disc or {}).get("discid") or "")).strip()
            if not did:
                return None
            entry = self._resume_map.get(did)
            return dict(entry) if isinstance(entry, dict) else None

    def set_play_modes(self, shuffle: bool | None = None, repeat: str | None = None) -> dict[str, Any]:
        with self._lock:
            if shuffle is not None:
                self._cfg["shuffle"] = bool(shuffle)
            if repeat is not None:
                rep = str(repeat or "off").strip().lower()
                if rep in {"off", "one", "all"}:
                    self._cfg["repeat"] = rep
            self._save_config_locked()
        self._notify_state_changed()
        return self.status()

    def _save_config_locked(self) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.config_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            os.chmod(tmp, 0o600)
            tmp.replace(self.config_path)
        except OSError as exc:
            logger.warning("Kunne ikke lagre usb_cd_config.json: %s", exc)

    def configure(self, raw: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if "auto_action" in raw:
                act = str(raw.get("auto_action") or "ask").strip().lower()
                if act in {"ask", "play", "rip"}:
                    self._cfg["auto_action"] = act
            if "auto_eject_after_rip" in raw and raw["auto_eject_after_rip"] is not None:
                self._cfg["auto_eject_after_rip"] = bool(raw["auto_eject_after_rip"])
            if "device" in raw:
                dev = str(raw.get("device") or "/dev/sr0").strip()
                if re.fullmatch(r"/dev/(?:sr[0-3]|cdrom)", dev):
                    self._cfg["device"] = dev
            self._save_config_locked()
        return self.status()

    def _is_external_busy(self) -> bool:
        """Sann når DVD-motoren (eller lyd-CD) eier det optiske drevet – blokkerer TOC-probe og VBUS-reset."""
        if self._is_busy_cb is not None:
            try:
                if bool(self._is_busy_cb()):
                    return True
            except Exception:
                pass
        return False

    def _try_auto_vbus_recover(self, force: bool = False) -> bool:
        """Kaldstarter USB VBUS via godkjent root-hook dersom PATA/USB-broen har frosset etter over-current."""
        if self.is_simulator:
            return False
        # ALDRI ta strømmen på USB-huben mens MovieEngine leser, strømmer eller holder en DVD-film i /dev/sr0!
        if self._is_external_busy():
            dev_chk = self._resolve_device_path()
            if Path(dev_chk).exists() or not force:
                return False
        now_m = time.monotonic()
        min_gap = 10.0 if force else 60.0
        with self._lock:
            if self._last_vbus_recover_mono > 0.0 and (now_m - self._last_vbus_recover_mono) < min_gap:
                return False
            self._last_vbus_recover_mono = now_m
        hook = Path(__file__).resolve().parent.parent / "hooks" / "recover_usb_cd.py"
        if not hook.is_file():
            return False
        logger.warning("USB CD-drev svarer ikke – kjører automatisk VBUS-kaldstart (%s)...", hook)
        try:
            res = subprocess.run(
                ["sudo", "-n", "/usr/bin/python3", str(hook)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=14.0,
                check=False,
            )
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    @staticmethod
    def _has_orphan_usb_cd_bridge() -> bool:
        """Sjekker om en kjent USB PATA/optisk bro (f.eks. Super Top 14cd:6600) står i USB-treet uten /dev/sr*."""
        usb_root = Path("/sys/bus/usb/devices")
        if not usb_root.is_dir():
            return False
        for entry in usb_root.iterdir():
            vid_f = entry / "idVendor"
            pid_f = entry / "idProduct"
            prod_f = entry / "product"
            if not (vid_f.is_file() and pid_f.is_file()):
                continue
            try:
                vid = vid_f.read_text(encoding="utf-8").strip().lower()
                pid = pid_f.read_text(encoding="utf-8").strip().lower()
                prod = prod_f.read_text(encoding="utf-8", errors="ignore").strip().lower() if prod_f.is_file() else ""
                if (vid == "14cd" and pid == "6600") or any(k in prod for k in ("ide device", "cd-rom", "dvd", "optical")):
                    return True
            except OSError:
                continue
        return False

    def _resolve_device_path(self) -> str:
        with self._lock:
            pref = str(self._cfg["device"])
        if Path(pref).exists():
            return pref
        for cand in ("/dev/sr0", "/dev/sr1", "/dev/sr2", "/dev/sr3", "/dev/cdrom"):
            if Path(cand).exists():
                return cand
        return pref

    def status(self) -> dict[str, Any]:
        resume_info = self.get_disc_resume()
        with self._lock:
            return {
                "drive_present": bool(self._drive_present or self.is_simulator),
                "drive_model": str(self._drive_model or ("USB CD-ROM" if self._drive_present else "")),
                "disc_present": bool(self._disc_present),
                "power_warning": bool(self._power_warning),
                "probing": bool(self._probe_inflight),
                "device": str(self._active_device or self._cfg["device"]),
                "config": dict(self._cfg),
                "shuffle": bool(self._cfg.get("shuffle", False)),
                "repeat": str(self._cfg.get("repeat", "off")),
                "resume": resume_info,
                "disc": json.loads(json.dumps(self._current_disc)) if self._current_disc else None,
                "rip": dict(self._rip_state),
                "tools": {
                    "cdparanoia": bool(shutil.which("cdparanoia") or self.is_simulator),
                    "ffmpeg": bool(shutil.which("ffmpeg") or self.is_simulator),
                    "eject": bool(shutil.which("eject") or self.is_simulator),
                },
            }

    def rescan_now(self) -> dict[str, Any]:
        self.stop_playback()
        dev = self._resolve_device_path()
        if not self.is_simulator and not Path(dev).exists() and self._has_orphan_usb_cd_bridge():
            self._try_auto_vbus_recover(force=True)
        with self._lock:
            self._power_stall_until = 0.0
            self._power_warning = False
            self._force_reprobe = True
        self._wake_event.set()
        deadline = time.monotonic() + 6.5
        while time.monotonic() < deadline:
            time.sleep(0.3)
            with self._lock:
                if not self._force_reprobe and not self._probe_inflight:
                    break
        return self.status()

    def get_current_disc(self) -> dict[str, Any] | None:
        with self._lock:
            return json.loads(json.dumps(self._current_disc)) if self._current_disc else None

    def _handle_hot_eject(self, was_playing: bool = True) -> None:
        now_m = time.monotonic()
        with self._lock:
            if was_playing:
                self._resume_play_on_next_disc_until = now_m + 180.0
            self._disc_present = False
            self._current_disc = None
            self._cover_bytes = None
            self._power_stall_until = 0.0
            self._power_warning = False
        self._notify_state_changed()
        self._wake_event.set()

    def eject_disc(self) -> bool:
        was_playing = self.is_playing() or bool(self._is_busy_cb() if self._is_busy_cb is not None else False)
        self.stop_playback()
        self._cancel_rip_event.set()
        if self.is_simulator:
            self._handle_hot_eject(was_playing=was_playing)
            return True
        ej = shutil.which("eject")
        if not ej:
            return False
        dev = self._resolve_device_path()
        try:
            res = subprocess.run([ej, dev], capture_output=True, timeout=6.0, check=False)
            if res.returncode == 0:
                self._handle_hot_eject(was_playing=was_playing)
                return True
        except (OSError, subprocess.SubprocessError):
            pass
        return False

    def simulate_insert_disc(self) -> dict[str, Any]:
        """Simulerer innsetting av en klassisk lyd-CD for automatisert testing og dev-modus."""
        disc = {
            "discid": "sim_radka_toneff_fairytales",
            "artist": "Radka Toneff & Steve Dobrogosz",
            "album": "Fairytales",
            "year": "1982",
            "artwork_file": "",
            "track_count": 3,
            "total_duration_sec": 742,
            "tracks": [
                {"num": 1, "title": "The Moon Is a Harsh Mistress", "artist": "Radka Toneff & Steve Dobrogosz", "duration_sec": 192},
                {"num": 2, "title": "Nature Boy", "artist": "Radka Toneff & Steve Dobrogosz", "duration_sec": 248},
                {"num": 3, "title": "Lost in the Stars", "artist": "Radka Toneff & Steve Dobrogosz", "duration_sec": 302},
            ],
        }
        with self._lock:
            self._drive_present = True
            self._disc_present = True
            self._current_disc = disc
            auto_act = str(self._cfg["auto_action"])
        if self._on_disc_inserted_cb is not None and auto_act in {"play", "rip"}:
            self._on_disc_inserted_cb(dict(disc), auto_act)
        return self.status()

    def start_rip_to_flac(
        self,
        *,
        storage: str = "local",
        target_root: Path | None = None,
    ) -> tuple[bool, str]:
        clean_storage = "nas" if str(storage or "local").strip().lower() == "nas" else "local"
        base_root = (target_root if (clean_storage == "nas" and target_root is not None) else self.library_root)
        if clean_storage == "nas":
            if target_root is None or not target_root.is_dir():
                return False, "NAS-musikkmappe er ikke tilkoblet. Koble til delt mappe under Innstillinger → Lagring først."
            if not os.access(target_root, os.W_OK):
                return False, "NAS-musikkmappen er skrivebeskyttet på nettverksserveren."
        try:
            free_b = shutil.disk_usage(base_root).free
            if free_b < 450 * 1024 * 1024:
                return False, "For lite ledig lagringsplass på valgt mål (krever minst 450 MB ledig)."
        except OSError:
            pass

        dev = self._resolve_device_path()
        with self._lock:
            if self._rip_state.get("active"):
                return False, "CD-ripping pågår allerede."
            if not self._disc_present or not self._current_disc:
                return False, "Ingen lyd-CD er satt inn i CD-spilleren."
            disc = json.loads(json.dumps(self._current_disc))
            auto_eject = bool(self._cfg["auto_eject_after_rip"])
            cover_bytes = self._cover_bytes
            self._cancel_rip_event.clear()
            self._rip_state = {
                "active": True,
                "storage": clean_storage,
                "track_num": 1,
                "total_tracks": len(disc.get("tracks") or []),
                "percent": 2,
                "current_title": str((disc.get("tracks") or [{}])[0].get("title") or "Spor 1"),
                "dest_dir": "",
                "error": "",
                "completed_at": 0.0,
            }

        self.stop_playback()
        t = threading.Thread(
            target=self._rip_worker,
            args=(disc, dev, auto_eject, cover_bytes, base_root, clean_storage),
            name="midio-cd-ripper",
            daemon=True,
        )
        t.start()
        where_lbl = "NAS (nettverkslagring)" if clean_storage == "nas" else "lokal lagring"
        return True, f"Ripper lyd-CD tapsfritt til FLAC på {where_lbl}..."

    def cancel_rip(self) -> dict[str, Any]:
        self._cancel_rip_event.set()
        return self.status()

    def _pcm_cache_dir(self) -> Path:
        for cand in (Path("/run/midio"), Path("/dev/shm")):
            try:
                if cand.is_dir() and os.access(cand, os.W_OK):
                    st = os.statvfs(cand)
                    if (st.f_bavail * st.f_frsize) >= 140 * 1024 * 1024:
                        return cand
            except OSError:
                continue
        self.state_dir.mkdir(parents=True, exist_ok=True)
        return self.state_dir

    def _cleanup_stale_pcm_cache(self, keep_name: str = "") -> None:
        for cand in (Path("/run/midio"), Path("/dev/shm"), self.state_dir):
            try:
                if not cand.is_dir():
                    continue
                for f in cand.glob("cd_stream_*.pcm"):
                    if f.name != keep_name:
                        f.unlink(missing_ok=True)
            except OSError:
                continue

    def _stop_playback_locked(self) -> None:
        if self._play_active:
            try:
                self.save_current_resume_position(force_disk=True)
            except Exception:
                pass
        self._play_stop_ev.set()
        with self._lock:
            self._play_active = False
        cd_thr = self._play_cd_thread
        p_cd = self._play_cd_proc
        p_pw = self._play_pw_proc
        self._play_cd_thread = None
        self._play_cd_proc = None
        self._play_pw_proc = None
        if cd_thr is not None and cd_thr.is_alive() and cd_thr is not threading.current_thread():
            cd_thr.join(timeout=1.6)
        for p in (p_cd, p_pw):
            if p is not None and p.poll() is None:
                try:
                    p.terminate()
                except OSError:
                    pass
        for p in (p_cd, p_pw):
            if p is not None and p.poll() is None:
                try:
                    p.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    try:
                        p.kill()
                        p.wait(timeout=0.6)
                    except (OSError, subprocess.SubprocessError):
                        pass
        self._cleanup_stale_pcm_cache()

    def stop_playback(self) -> None:
        with self._play_lock:
            self._stop_playback_locked()

    def is_playing(self) -> bool:
        with self._lock:
            return bool(self._play_active)

    @staticmethod
    def _read_track_lba_span_from_fd(fd: int, trk_num: int) -> tuple[int, int, str] | None:
        drv_st = fcntl.ioctl(fd, _CDROM_DRIVE_STATUS, 0)
        if drv_st != _CDS_DISC_OK:
            return None
        hdr_buf = bytearray(2)
        fcntl.ioctl(fd, _CDROMREADTOCHDR, hdr_buf)
        first_trk, last_trk = struct.unpack("BB", hdr_buf)
        if first_trk < 1 or last_trk < first_trk or last_trk > 99:
            return None

        def _lba(t: int) -> int:
            buf = bytearray(struct.pack("BBBiB", t, 0, _CDROM_LBA, 0, 0))
            fcntl.ioctl(fd, _CDROMREADTOCENTRY, buf)
            _t, _ac, _fmt, val, _dm = struct.unpack("BBBiB", buf)
            return int(val)

        track_lbas = [_lba(t) for t in range(first_trk, last_trk + 1)]
        leadout_lba = _lba(_CDROM_LEADOUT)
        mb_offsets = [0] * 99
        for idx, lba in enumerate(track_lbas):
            tr_no = first_trk + idx
            if 1 <= tr_no <= 99:
                mb_offsets[tr_no - 1] = lba + 150
        live_discid = compute_musicbrainz_discid(first_trk, last_trk, leadout_lba + 150, mb_offsets)
        if trk_num < first_trk or trk_num > last_trk:
            return -1, -1, live_discid
        rel_i = trk_num - first_trk
        start_lba = track_lbas[rel_i]
        end_lba = track_lbas[rel_i + 1] if (rel_i + 1) < len(track_lbas) else leadout_lba
        return start_lba, max(start_lba + 1, end_lba), live_discid

    def start_playback(self, track_num: int = 1, start_offset_sec: float = 0.0) -> tuple[bool, str]:
        """Leser Red Book CDDA direkte med kjerne-ioctl (CDROMREADAUDIO @ musestille 2x uten libcdda 24x close-spike)
        til tmpfs RAM-buffer, og strømmer atomisk til PipeWire midio_input_bus."""
        with self._lock:
            if self._rip_state.get("active"):
                return False, "Kan ikke spille av mens FLAC-ripping pågår."
            disc = json.loads(json.dumps(self._current_disc)) if self._current_disc else None
        if not disc:
            return False, "Ingen lyd-CD er satt inn i CD-spilleren."

        tracks = list(disc.get("tracks") or [])
        if not tracks:
            return False, "Fant ingen lydspor på CD-platen."
        t_idx = max(0, min(len(tracks) - 1, int(track_num) - 1))
        tr_dur = max(1.0, float(tracks[t_idx].get("dur_exact_sec") or tracks[t_idx].get("duration_sec") or 1))
        off_s = max(0.0, min(tr_dur - 0.5, float(start_offset_sec)))

        with self._play_lock:
            self._stop_playback_locked()

            if self.is_simulator:
                with self._lock:
                    self._play_disc_snapshot = disc
                    self._play_cur_track_idx = t_idx
                    self._play_cur_track_offset_sec = off_s
                    self._play_cur_track_bytes = 0
                    self._play_started_mono = time.monotonic()
                    self._play_active = True
                return True, ""

            pw_cat = shutil.which("pw-cat") or shutil.which("pw-play")
            ffmpeg = shutil.which("ffmpeg")
            if not pw_cat and not ffmpeg:
                return False, "Mangler PipeWire pw-cat på verten."

            dev = self._resolve_device_path()
            if not Path(dev).exists() and self._has_orphan_usb_cd_bridge():
                self._try_auto_vbus_recover(force=True)
                dev = self._resolve_device_path()
            if not Path(dev).exists():
                return False, f"Fant ikke CD-drev ({dev})."

            if pw_cat and pw_cat.endswith("pw-cat"):
                sink_cmd = [
                    pw_cat,
                    "-p",
                    "--raw",
                    "--media-role",
                    "DSP",
                    "--volume",
                    "1.0",
                    "--target",
                    "midio_input_bus",
                    "--rate",
                    "44100",
                    "--channels",
                    "2",
                    "--format",
                    "s16",
                    "--latency",
                    "100ms",
                    "-",
                ]
            else:
                sink_cmd = [
                    ffmpeg or "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "s16le",
                    "-ar",
                    "44100",
                    "-ac",
                    "2",
                    "-i",
                    "pipe:0",
                    "-f",
                    "pulse",
                    "midio_input_bus",
                ]

            self._play_session_seq += 1
            session_id = self._play_session_seq
            stop_ev = threading.Event()
            self._play_stop_ev = stop_ev
            self._play_pw_proc = None
            self._play_cd_proc = None
            self._play_cd_thread = None

            with self._lock:
                self._play_disc_snapshot = disc
                self._play_cur_track_idx = t_idx
                self._play_cur_track_offset_sec = off_s
                self._play_cur_track_bytes = 0
                self._play_started_mono = time.monotonic()
                self._play_active = True

            cache_dir = self._pcm_cache_dir()
            pcm_file = cache_dir / f"cd_stream_{session_id}.pcm"

            def _kill_pw(proc: subprocess.Popen[bytes] | None) -> None:
                if proc is None:
                    return
                try:
                    if proc.stdin:
                        proc.stdin.close()
                except OSError:
                    pass
                if proc.poll() is None:
                    try:
                        proc.terminate()
                        proc.wait(timeout=0.5)
                    except (OSError, subprocess.SubprocessError):
                        try:
                            proc.kill()
                        except OSError:
                            pass

            def _spawn_pw() -> tuple[subprocess.Popen[bytes] | None, int]:
                if stop_ev.is_set():
                    return None, -1
                try:
                    proc = subprocess.Popen(
                        sink_cmd,
                        stdin=subprocess.PIPE,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        bufsize=0,
                    )
                except OSError:
                    return None, -1
                if proc.stdin is None:
                    _kill_pw(proc)
                    return None, -1
                pw_fd = proc.stdin.fileno()
                try:
                    fcntl.fcntl(pw_fd, _F_SETPIPE_SZ, 262144)
                except OSError:
                    pass
                try:
                    os.set_blocking(pw_fd, False)
                except OSError:
                    pass
                with self._play_lock:
                    if stop_ev.is_set():
                        _kill_pw(proc)
                        return None, -1
                    old_pw = self._play_pw_proc
                    self._play_pw_proc = proc
                if old_pw is not None and old_pw is not proc:
                    _kill_pw(old_pw)
                return proc, pw_fd

            expected_discid = str(disc.get("discid") or "")

            def _cdda_rip_track(cur_t_no: int, cur_off: float, target_pcm: Path, rip_done: threading.Event) -> None:
                fd: int | None = None
                wfd: int | None = None
                mm_buf: mmap.mmap | None = None
                c_page: Any = None
                ejected_hot = False
                disc_swapped_hot = False
                with self._lock:
                    self._cd_rip_active = True
                try:
                    span: tuple[int, int, str] | None = None
                    for attempt in range(3):
                        if stop_ev.is_set():
                            return
                        cur_dev = self._resolve_device_path()
                        if not Path(cur_dev).exists():
                            self._try_auto_vbus_recover(force=True)
                            cur_dev = self._resolve_device_path()
                            if not Path(cur_dev).exists():
                                stop_ev.wait(0.4)
                                continue
                        try:
                            with self._dev_io_lock:
                                fd = os.open(cur_dev, os.O_RDONLY | os.O_NONBLOCK)
                                try:
                                    # Hold alltid fysisk Eject-knapp ulåst så man kan bytte CD i fart når som helst!
                                    fcntl.ioctl(fd, _CDROM_LOCKDOOR, 0)
                                except OSError:
                                    pass
                                try:
                                    # Musestille 2x lesefart (<250 mA) – og os.close(fd) sender ALDRI 24x restore-spike!
                                    fcntl.ioctl(fd, _CDROM_SELECT_SPEED, 2)
                                except OSError:
                                    pass
                                span = self._read_track_lba_span_from_fd(fd, cur_t_no)
                                if span is None:
                                    drv_now = fcntl.ioctl(fd, _CDROM_DRIVE_STATUS, 0)
                                    if drv_now in {_CDS_NO_DISC, _CDS_TRAY_OPEN}:
                                        ejected_hot = True
                            if ejected_hot:
                                stop_ev.set()
                                break
                            if span is not None:
                                if expected_discid and span[2] != expected_discid:
                                    disc_swapped_hot = True
                                    stop_ev.set()
                                break
                        except OSError:
                            span = None
                        if fd is not None:
                            try:
                                os.close(fd)
                            except OSError:
                                pass
                            fd = None
                        if attempt == 1:
                            self._try_auto_vbus_recover(force=True)
                        else:
                            stop_ev.wait(0.4)
                    else:
                        return

                    if fd is None or span is None or ejected_hot or disc_swapped_hot or span[0] < 0:
                        return
                    start_lba, end_lba, _live_id = span
                    cur_lba = min(end_lba - 1, start_lba + int(round(cur_off * 75.0)))
                    wfd = os.open(str(target_pcm), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)

                    # 4096-byte sidejustert mmap-buffer (addr % 4096 == 0) + direkte SG_IO MMC READ CD (0xBE, 1 sektor = 2352 B):
                    # 1) Garanterer phys_seg=1 i Linux blk_rq_map_user (ingen SG-sidegrense-frys på Super Top 14cd:6600).
                    # 2) Omgår Linux cdrom.c CDROMREADAUDIO fullstendig, slik at kjernen ALDRI kan falle ned til
                    #    CDDA_OLD (READ_10 med 2352 B) som låser ATAPI/PATA-broen ved midlertidig sense=4!
                    mm_buf = mmap.mmap(-1, 4096)
                    c_page = (ctypes.c_uint8 * _CD_FRAMESIZE_RAW).from_buffer(mm_buf)
                    page_addr = ctypes.addressof(c_page)
                    cdb = (ctypes.c_ubyte * 12)(0xBE, 0x04, 0, 0, 0, 0, 0, 0, 1, 0x10, 0, 0)
                    sense = (ctypes.c_ubyte * 32)()
                    hdr = _SgIoHdr()
                    hdr.interface_id = ord("S")
                    hdr.dxfer_direction = _SG_DXFER_FROM_DEV
                    hdr.cmd_len = 12
                    hdr.mx_sb_len = 32
                    hdr.dxfer_len = _CD_FRAMESIZE_RAW
                    hdr.dxferp = page_addr
                    hdr.cmdp = ctypes.addressof(cdb)
                    hdr.sbp = ctypes.addressof(sense)

                    zero_sector = b"\x00" * _CD_FRAMESIZE_RAW
                    out_chunk = bytearray()
                    consec_bridge_timeouts = 0
                    spinup_retries = 0
                    sector_retries = 0
                    vbus_recoveries = 0

                    def _reopen_after_vbus_recover() -> bool:
                        nonlocal fd, ejected_hot, disc_swapped_hot
                        if fd is not None:
                            try:
                                os.close(fd)
                            except OSError:
                                pass
                            fd = None
                        if not self._try_auto_vbus_recover(force=True):
                            stop_ev.wait(0.8)
                        for _r in range(6):
                            if stop_ev.is_set():
                                return False
                            r_dev = self._resolve_device_path()
                            if not Path(r_dev).exists():
                                stop_ev.wait(0.45)
                                continue
                            try:
                                with self._dev_io_lock:
                                    fd = os.open(r_dev, os.O_RDONLY | os.O_NONBLOCK)
                                    try:
                                        fcntl.ioctl(fd, _CDROM_LOCKDOOR, 0)
                                    except OSError:
                                        pass
                                    try:
                                        fcntl.ioctl(fd, _CDROM_SELECT_SPEED, 2)
                                    except OSError:
                                        pass
                                    sp_chk = self._read_track_lba_span_from_fd(fd, cur_t_no)
                                    if sp_chk is None:
                                        drv_chk = fcntl.ioctl(fd, _CDROM_DRIVE_STATUS, 0)
                                        if drv_chk in {_CDS_NO_DISC, _CDS_TRAY_OPEN}:
                                            ejected_hot = True
                                            stop_ev.set()
                                            return False
                                    elif expected_discid and sp_chk[2] != expected_discid:
                                        disc_swapped_hot = True
                                        stop_ev.set()
                                        return False
                                    elif sp_chk is not None:
                                        return True
                            except OSError:
                                pass
                            if fd is not None:
                                try:
                                    os.close(fd)
                                except OSError:
                                    pass
                                fd = None
                            stop_ev.wait(0.45)
                        return False

                    while cur_lba < end_lba and not stop_ev.is_set():
                        cdb[2] = (cur_lba >> 24) & 0xFF
                        cdb[3] = (cur_lba >> 16) & 0xFF
                        cdb[4] = (cur_lba >> 8) & 0xFF
                        cdb[5] = cur_lba & 0xFF
                        sense[0] = 0
                        sense[2] = 0
                        sense[12] = 0
                        sense[13] = 0
                        hdr.status = 0
                        hdr.masked_status = 0
                        hdr.host_status = 0
                        hdr.driver_status = 0
                        hdr.sb_len_wr = 0
                        hdr.timeout = 4500

                        try:
                            fcntl.ioctl(fd, _SG_IO, hdr)
                        except OSError as exc:
                            if out_chunk:
                                os.write(wfd, out_chunk)
                                out_chunk.clear()
                            if exc.errno == errno.ENODEV or stop_ev.is_set():
                                if not stop_ev.is_set() and vbus_recoveries < 1 and _reopen_after_vbus_recover():
                                    vbus_recoveries += 1
                                    continue
                                break
                            hdr.host_status = 0x07

                        if hdr.status == 0 and hdr.host_status == 0 and (hdr.driver_status & 0x0F) == 0:
                            consec_bridge_timeouts = 0
                            spinup_retries = 0
                            sector_retries = 0
                            out_chunk.extend(ctypes.string_at(page_addr, _CD_FRAMESIZE_RAW))
                            cur_lba += 1
                            if len(out_chunk) >= 16 * _CD_FRAMESIZE_RAW or cur_lba >= end_lba:
                                os.write(wfd, out_chunk)
                                out_chunk.clear()
                            continue

                        if out_chunk:
                            os.write(wfd, out_chunk)
                            out_chunk.clear()

                        # 1) USB/SCSI bro-tidsavbrudd eller buss-reset (selv om /dev/sr0 fortsatt finnes i /dev!)
                        if hdr.host_status != 0:
                            consec_bridge_timeouts += 1
                            if consec_bridge_timeouts >= 2 and vbus_recoveries < 2:
                                vbus_recoveries += 1
                                consec_bridge_timeouts = 0
                                logger.warning(
                                    "USB CD-bro svarte med host_status=0x%02x på LBA %d – kjører automatisk VBUS-gjenoppretting...",
                                    hdr.host_status,
                                    cur_lba,
                                )
                                if _reopen_after_vbus_recover():
                                    continue
                                break
                            stop_ev.wait(0.25)
                            if consec_bridge_timeouts >= 4:
                                break
                            continue

                        # 2) Tolk SCSI Sense Key / ASC / ASCQ fra ATAPI-drevet
                        resp_code = sense[0] & 0x7E
                        if resp_code == 0x72:
                            s_key = sense[1] & 0x0F
                            asc = sense[2]
                        else:
                            s_key = sense[2] & 0x0F
                            asc = sense[12]

                        # Skuff åpnet / plate tatt ut i fart (NOT READY + MEDIUM NOT PRESENT 0x3A)
                        if s_key == 0x02 and asc == 0x3A:
                            stop_ev.wait(0.22)
                            try:
                                drv_st2 = fcntl.ioctl(fd, _CDROM_DRIVE_STATUS, 0)
                            except OSError:
                                drv_st2 = _CDS_TRAY_OPEN
                            if drv_st2 in {_CDS_NO_DISC, _CDS_TRAY_OPEN}:
                                ejected_hot = True
                                stop_ev.set()
                                break

                        # Spindelmotor spinner opp fra hvile (0x02/0x04) eller SCSI Unit Attention (0x06)
                        if (s_key == 0x02 and asc == 0x04) or s_key == 0x06:
                            if s_key == 0x06 and asc == 0x28:
                                try:
                                    sp_now = self._read_track_lba_span_from_fd(fd, cur_t_no)
                                    if sp_now is not None and expected_discid and sp_now[2] != expected_discid:
                                        disc_swapped_hot = True
                                        stop_ev.set()
                                        break
                                except OSError:
                                    pass
                            if spinup_retries < 12:
                                spinup_retries += 1
                                stop_ev.wait(0.30)
                                continue

                        # Ripe på enkeltsammenhengende sektor (0x03 Medium Error / 0x04 Servo Error): prøv én gang til, hopp ellers over 1 sektor
                        if sector_retries < 1:
                            sector_retries += 1
                            stop_ev.wait(0.05)
                            continue
                        sector_retries = 0
                        os.write(wfd, zero_sector)
                        cur_lba += 1
                except OSError:
                    pass
                finally:
                    hdr_ref = locals().get("hdr")
                    if hdr_ref is not None:
                        hdr_ref.dxferp = None
                        hdr_ref.cmdp = None
                        hdr_ref.sbp = None
                    del c_page
                    if mm_buf is not None:
                        try:
                            mm_buf.close()
                        except (OSError, BufferError):
                            pass
                    if wfd is not None:
                        try:
                            os.close(wfd)
                        except OSError:
                            pass
                    if fd is not None:
                        try:
                            os.close(fd)
                        except OSError:
                            pass
                    with self._lock:
                        self._cd_rip_active = False
                    rip_done.set()
                    if ejected_hot:
                        self._handle_hot_eject(was_playing=True)
                    elif disc_swapped_hot:
                        with self._lock:
                            self._resume_play_on_next_disc_until = time.monotonic() + 180.0
                            self._force_reprobe = True
                        self._wake_event.set()

            def _session_worker() -> None:
                p_pw: subprocess.Popen[bytes] | None = None
                pw_fd = -1
                played_in_cycle: set[int] = set()
                cur_idx = t_idx
                first_step = True
                try:
                    while 0 <= cur_idx < len(tracks) and not stop_ev.is_set():
                        cur_tr = tracks[cur_idx]
                        cur_t_no = int(cur_tr.get("num") or (cur_idx + 1))
                        cur_off = off_s if first_step else 0.0
                        played_in_cycle.add(cur_idx)

                        with self._lock:
                            if stop_ev.is_set():
                                break
                            self._play_cur_track_idx = cur_idx
                            self._play_cur_track_offset_sec = cur_off
                            self._play_cur_track_bytes = 0
                        if not first_step:
                            self.save_current_resume_position(force_disk=True)
                            self._notify_state_changed()
                        first_step = False

                        pcm_file.unlink(missing_ok=True)
                        rip_done = threading.Event()
                        cd_thr = threading.Thread(
                            target=_cdda_rip_track,
                            args=(cur_t_no, cur_off, pcm_file, rip_done),
                            name="midio-cd-ioctl-read",
                            daemon=True,
                        )
                        with self._play_lock:
                            if stop_ev.is_set():
                                break
                            self._play_cd_thread = cd_thr
                        cd_thr.start()

                        rfd: int | None = None
                        try:
                            # 1) Pre-buffring: ~0.35s (61 740 B) er nok til øyeblikkelig lydstart siden CD leses 3–15x raskere enn sanntid
                            prebuf_bytes = 61_740
                            last_sz = 0
                            last_growth_m = time.monotonic()
                            while not stop_ev.is_set():
                                if rfd is None and pcm_file.is_file():
                                    try:
                                        rfd = os.open(str(pcm_file), os.O_RDONLY)
                                    except OSError:
                                        rfd = None
                                sz = os.fstat(rfd).st_size if rfd is not None else 0
                                if sz > last_sz:
                                    last_sz = sz
                                    last_growth_m = time.monotonic()
                                if sz >= prebuf_bytes or rip_done.is_set():
                                    break
                                if (time.monotonic() - last_growth_m) > 38.0:
                                    break
                                stop_ev.wait(0.04)

                            if rfd is None and pcm_file.is_file():
                                try:
                                    rfd = os.open(str(pcm_file), os.O_RDONLY)
                                except OSError:
                                    rfd = None
                            if rfd is None:
                                break

                            # 2) Strøm atomiske 4096-byte (<= PIPE_BUF) PCM-blokker fra tmpfs til PipeWire.
                            #    Dersom PipeWire skifter buss-driver midt i avspillingen (f.eks. ved bytte av rom),
                            #    fanger select-vakthunden dette på 1.5s og respawner pw-cat uten å miste ett eneste sample!
                            read_pos = 0
                            while not stop_ev.is_set():
                                sz = os.fstat(rfd).st_size
                                if sz > last_sz:
                                    last_sz = sz
                                    last_growth_m = time.monotonic()

                                avail = ((sz - read_pos) // 4) * 4
                                if avail > 0:
                                    if p_pw is None or p_pw.poll() is not None or pw_fd < 0:
                                        p_pw, pw_fd = _spawn_pw()
                                        if p_pw is None or pw_fd < 0:
                                            stop_ev.wait(0.15)
                                            continue

                                    chunk = os.pread(rfd, min(4096, avail), read_pos)
                                    if not chunk:
                                        continue
                                    send_chunk = chunk
                                    if self._ducked and (len(chunk) % 2) == 0:
                                        arr_d = array.array("h", chunk)
                                        for i_d in range(len(arr_d)):
                                            arr_d[i_d] = (arr_d[i_d] * 15) // 100
                                        send_chunk = arr_d.tobytes()
                                    try:
                                        _, writable, _ = select.select([], [pw_fd], [], 1.5)
                                    except (OSError, ValueError):
                                        writable = []
                                    if not writable or p_pw.poll() is not None:
                                        p_pw, pw_fd = _spawn_pw()
                                        continue

                                    try:
                                        written = os.write(pw_fd, send_chunk)
                                    except BlockingIOError:
                                        stop_ev.wait(0.015)
                                        continue
                                    except (BrokenPipeError, OSError):
                                        p_pw, pw_fd = _spawn_pw()
                                        continue

                                    if written > 0:
                                        read_pos += written
                                        with self._lock:
                                            if not stop_ev.is_set():
                                                self._play_cur_track_bytes = read_pos
                                    continue

                                if rip_done.is_set():
                                    final_sz = os.fstat(rfd).st_size
                                    if ((final_sz - read_pos) // 4) * 4 <= 0:
                                        break
                                    continue

                                if (time.monotonic() - last_growth_m) > 38.0:
                                    break
                                stop_ev.wait(0.03)

                            if read_pos == 0 and not stop_ev.is_set():
                                break
                        finally:
                            if rfd is not None:
                                try:
                                    os.close(rfd)
                                except OSError:
                                    pass
                            cd_thr.join(timeout=1.5)
                            pcm_file.unlink(missing_ok=True)

                        if stop_ev.is_set():
                            break
                        with self._lock:
                            shuf_on = bool(self._cfg.get("shuffle", False))
                            rep_mode = str(self._cfg.get("repeat", "off"))
                        if rep_mode == "one":
                            continue
                        if shuf_on and len(tracks) > 1:
                            remaining = [i for i in range(len(tracks)) if i not in played_in_cycle]
                            if not remaining:
                                if rep_mode == "all":
                                    played_in_cycle.clear()
                                    remaining = [i for i in range(len(tracks)) if i != cur_idx] or [0]
                                else:
                                    self.clear_disc_resume(expected_discid)
                                    break
                            cur_idx = random.choice(remaining)
                        else:
                            if (cur_idx + 1) < len(tracks):
                                cur_idx += 1
                            elif rep_mode == "all":
                                cur_idx = 0
                            else:
                                self.clear_disc_resume(expected_discid)
                                break
                except OSError:
                    pass
                finally:
                    pcm_file.unlink(missing_ok=True)
                    _kill_pw(p_pw)
                    with self._lock:
                        if self._play_stop_ev is stop_ev:
                            self._play_active = False

            threading.Thread(target=_session_worker, name="midio-cd-ram-stream", daemon=True).start()
            return True, ""

    def get_playback_progress(self) -> tuple[int, float, float] | None:
        """Returnerer (active_track_idx, rel_pos_sec_float, track_dur_sec_float) synkronisert med PCM-klokken."""
        with self._lock:
            if not self._play_active or not self._play_disc_snapshot:
                return None
            disc = self._play_disc_snapshot
            cur_idx = self._play_cur_track_idx
            cur_off = self._play_cur_track_offset_sec
            cur_bytes = self._play_cur_track_bytes
            sim_started = self._play_started_mono

        tracks = list(disc.get("tracks") or [])
        if not tracks or cur_idx >= len(tracks):
            return None

        if self.is_simulator:
            rem = cur_off + max(0.0, time.monotonic() - sim_started)
            for idx in range(cur_idx, len(tracks)):
                tr = tracks[idx]
                dur_f = max(1.0, float(tr.get("dur_exact_sec") or tr.get("duration_sec") or 1))
                if rem < dur_f or idx == len(tracks) - 1:
                    return idx, min(dur_f, max(0.0, rem)), dur_f
                rem -= dur_f

        tr = tracks[cur_idx]
        dur_f = max(1.0, float(tr.get("dur_exact_sec") or tr.get("duration_sec") or 1))
        rel_pos = min(dur_f, max(0.0, cur_off + (cur_bytes / 176400.0)))
        return cur_idx, rel_pos, dur_f

    def seek_relative(self, delta_sec: int) -> bool:
        prog = self.get_playback_progress()
        with self._lock:
            disc = self._play_disc_snapshot or self._current_disc
        if prog is None or not disc:
            return False
        tracks = list(disc.get("tracks") or [])
        cur_idx, rel_pos, _dur = prog
        new_rel = rel_pos + float(delta_sec)
        target_idx = cur_idx
        while new_rel < 0.0 and target_idx > 0:
            target_idx -= 1
            prev_d = max(1.0, float(tracks[target_idx].get("dur_exact_sec") or tracks[target_idx].get("duration_sec") or 1))
            new_rel += prev_d
        new_rel = max(0.0, new_rel)
        while target_idx < len(tracks) - 1:
            cur_d = max(1.0, float(tracks[target_idx].get("dur_exact_sec") or tracks[target_idx].get("duration_sec") or 1))
            if new_rel < cur_d:
                break
            new_rel -= cur_d
            target_idx += 1
        t_no = int(tracks[target_idx].get("num") or (target_idx + 1))
        ok, _ = self.start_playback(track_num=t_no, start_offset_sec=new_rel)
        return ok

    def shutdown(self) -> None:
        self.stop_playback()
        self._stop_event.set()
        self._wake_event.set()
        self._cancel_rip_event.set()

    @staticmethod
    def _read_sysfs_drive_model(dev: str) -> str:
        try:
            real_name = Path(dev).resolve().name
            sys_dev = Path("/sys/class/block") / real_name / "device"
            vendor = (sys_dev / "vendor").read_text(encoding="utf-8", errors="ignore").strip() if (sys_dev / "vendor").is_file() else ""
            model = (sys_dev / "model").read_text(encoding="utf-8", errors="ignore").strip() if (sys_dev / "model").is_file() else ""
            label = re.sub(r"\s+", " ", f"{vendor} {model}").strip()
            return label[:72] or "USB CD/DVD-drev"
        except OSError:
            return "USB CD/DVD-drev"

    @staticmethod
    def _check_recent_usb_overcurrent() -> bool:
        """Sjekker om Linux-kjernen nettopp rapporterte USB over-current eller gjentatt USB-reset på bussen."""
        try:
            up_txt = Path("/proc/uptime").read_text(encoding="utf-8").split()[0]
            uptime_sec = float(up_txt)
        except (OSError, ValueError, IndexError):
            return False
        try:
            res = subprocess.run(["dmesg"], capture_output=True, text=True, timeout=1.8, check=False)
            if res.returncode != 0 or not res.stdout:
                return False
            cutoff = max(0.0, uptime_sec - 120.0)
            for line in res.stdout.splitlines()[-80:]:
                if "over-current change" not in line and "reset high-speed USB device" not in line:
                    continue
                m = re.match(r"^\[\s*([0-9]+(?:\.[0-9]+)?)\]", line)
                if m and float(m.group(1)) >= cutoff:
                    return True
        except Exception:
            return False
        return False

    def _rip_worker(
        self,
        disc: dict[str, Any],
        dev: str,
        auto_eject: bool,
        cover_bytes: bytes | None,
        base_root: Path | None = None,
        storage: str = "local",
    ) -> None:
        artist_dir = _sanitize_fs_component(str(disc.get("artist") or ""), "Ukjent Artist")
        album_dir = _sanitize_fs_component(str(disc.get("album") or ""), "Lyd-CD")
        root_dir = base_root if base_root is not None else self.library_root
        dest_folder = root_dir / "CD" / artist_dir / album_dir
        tracks = list(disc.get("tracks") or [])
        total = max(1, len(tracks))

        try:
            dest_folder.mkdir(parents=True, exist_ok=True)
            with self._lock:
                self._rip_state["dest_dir"] = str(dest_folder)
            if cover_bytes:
                try:
                    (dest_folder / "cover.jpg").write_bytes(cover_bytes)
                except OSError:
                    pass

            if self.is_simulator:
                for idx, tr in enumerate(tracks, start=1):
                    if self._cancel_rip_event.is_set():
                        raise RuntimeError("Avbrutt av bruker.")
                    with self._lock:
                        self._rip_state["track_num"] = idx
                        self._rip_state["current_title"] = str(tr.get("title") or f"Spor {idx}")
                        self._rip_state["percent"] = int(round(((idx - 0.3) / total) * 100))
                    time.sleep(0.15)
            else:
                cdparanoia = shutil.which("cdparanoia")
                ffmpeg = shutil.which("ffmpeg")
                if not cdparanoia or not ffmpeg:
                    raise RuntimeError("Mangler cdparanoia eller ffmpeg på verten.")

                for idx, tr in enumerate(tracks, start=1):
                    if self._cancel_rip_event.is_set() or self._stop_event.is_set():
                        raise RuntimeError("CD-ripping ble avbrutt.")
                    t_num = int(tr.get("num") or idx)
                    t_title = str(tr.get("title") or f"Spor {t_num:02d}")
                    t_artist = str(tr.get("artist") or disc.get("artist") or "Ukjent Artist")
                    with self._lock:
                        self._rip_state["track_num"] = idx
                        self._rip_state["current_title"] = t_title
                        self._rip_state["percent"] = max(3, int(round(((idx - 1) / total) * 100)))

                    safe_track_fn = f"{t_num:02d} - {_sanitize_fs_component(t_title, f'Spor {t_num:02d}')}.flac"
                    out_flac = dest_folder / safe_track_fn
                    tmp_flac = dest_folder / f".{safe_track_fn}.tmp.flac"

                    cur_dev = self._resolve_device_path()
                    with self._dev_io_lock:
                        p_cd = subprocess.Popen(
                            [cdparanoia, "-q", "-Z", "-S", "4", "-d", cur_dev, str(t_num), "-"],
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL,
                        )
                    ff_cmd = [
                        ffmpeg,
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-y",
                        "-f",
                        "wav",
                        "-i",
                        "pipe:0",
                        "-c:a",
                        "flac",
                        "-compression_level",
                        "8",
                        "-metadata",
                        f"TITLE={t_title}",
                        "-metadata",
                        f"ARTIST={t_artist}",
                        "-metadata",
                        f"ALBUM={disc.get('album') or 'Lyd-CD'}",
                        "-metadata",
                        f"ALBUMARTIST={disc.get('artist') or t_artist}",
                        "-metadata",
                        f"TRACK={t_num}/{total}",
                    ]
                    if disc.get("year"):
                        ff_cmd.extend(["-metadata", f"DATE={disc['year']}"])
                    ff_cmd.append(str(tmp_flac))

                    p_ff = subprocess.Popen(
                        ff_cmd,
                        stdin=p_cd.stdout,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.PIPE,
                    )
                    if p_cd.stdout:
                        p_cd.stdout.close()

                    while p_ff.poll() is None:
                        if self._cancel_rip_event.is_set() or self._stop_event.is_set():
                            p_cd.terminate()
                            p_ff.terminate()
                            tmp_flac.unlink(missing_ok=True)
                            raise RuntimeError("CD-ripping ble avbrutt.")
                        time.sleep(0.3)

                    p_cd.wait(timeout=3.0)
                    if p_ff.returncode != 0 or not tmp_flac.is_file():
                        tmp_flac.unlink(missing_ok=True)
                        raise RuntimeError(f"Feil ved FLAC-koding av spor {t_num}.")
                    tmp_flac.replace(out_flac)

            with self._lock:
                self._rip_state["active"] = False
                self._rip_state["percent"] = 100
                self._rip_state["completed_at"] = time.time()
                self._rip_state["error"] = ""

            if self._on_rip_finished_cb is not None:
                self._on_rip_finished_cb({"dest_dir": str(dest_folder), "disc": disc})
            if auto_eject:
                self.eject_disc()
        except Exception as exc:
            logger.warning("CD-ripping feilet: %s", exc)
            with self._lock:
                self._rip_state["active"] = False
                self._rip_state["error"] = str(exc)[:180]

    def _read_disc_toc(self, dev: str) -> dict[str, Any] | None:
        """Leser Red Book lyd-CD TOC via Linux ioctl uten å kreve eksterne Python-pakker."""
        if self._is_external_busy():
            return None
        with self._dev_io_lock:
            if self._is_external_busy():
                return None
            with self._lock:
                if self._cd_rip_active or self._rip_state.get("active"):
                    return None
            fd: int | None = None
            try:
                fd = os.open(dev, os.O_RDONLY | os.O_NONBLOCK)
                try:
                    fcntl.ioctl(fd, _CDROM_LOCKDOOR, 0)
                except OSError:
                    pass
                drv_status = fcntl.ioctl(fd, _CDROM_DRIVE_STATUS, 0)
                if drv_status != _CDS_DISC_OK:
                    return None
                disc_type = fcntl.ioctl(fd, _CDROM_DISC_STATUS, 0)
                if disc_type not in {_CDS_AUDIO, _CDS_MIXED}:
                    return None

                hdr_buf = bytearray(2)
                fcntl.ioctl(fd, _CDROMREADTOCHDR, hdr_buf)
                first_trk, last_trk = struct.unpack("BB", hdr_buf)
                if first_trk < 1 or last_trk < first_trk or last_trk > 99:
                    return None

                def _read_lba(trk_num: int) -> int:
                    # struct cdrom_tocentry: u8 cdte_track, u8 adr_ctrl, u8 cdte_format, [pad], i32 lba, u8 datamode
                    buf = bytearray(struct.pack("BBBiB", trk_num, 0, _CDROM_LBA, 0, 0))
                    fcntl.ioctl(fd, _CDROMREADTOCENTRY, buf)
                    _t, _ac, _fmt, lba, _dm = struct.unpack("BBBiB", buf)
                    return int(lba)

                track_lbas: list[int] = []
                for t in range(first_trk, last_trk + 1):
                    track_lbas.append(_read_lba(t))
                leadout_lba = _read_lba(_CDROM_LEADOUT)
            except OSError:
                return None
            finally:
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass

        # MusicBrainz bruker Red Book-rammeoffset = LBA + 150 (2 sek lead-in)
        mb_offsets = [0] * 99
        for idx, lba in enumerate(track_lbas):
            tr_no = first_trk + idx
            if 1 <= tr_no <= 99:
                mb_offsets[tr_no - 1] = lba + 150
        leadout_offset = leadout_lba + 150
        discid = compute_musicbrainz_discid(first_trk, last_trk, leadout_offset, mb_offsets)

        tracks: list[dict[str, Any]] = []
        total_sec = 0
        for idx, lba in enumerate(track_lbas):
            next_lba = track_lbas[idx + 1] if idx + 1 < len(track_lbas) else leadout_lba
            exact_sec = round(max(1.0, max(0, next_lba - lba) / 75.0), 3)
            dur_sec = max(1, int(round(exact_sec)))
            total_sec += dur_sec
            tr_no = first_trk + idx
            tracks.append(
                {
                    "num": tr_no,
                    "title": f"Spor {tr_no:02d}",
                    "artist": "Lyd-CD",
                    "duration_sec": dur_sec,
                    "dur_exact_sec": exact_sec,
                }
            )
        return {
            "discid": discid,
            "artist": "Lyd-CD",
            "album": f"Lyd-CD ({len(tracks)} spor)",
            "year": "",
            "artwork_file": "",
            "track_count": len(tracks),
            "total_duration_sec": total_sec,
            "tracks": tracks,
        }

    def _load_cached_disc(self, discid: str) -> dict[str, Any] | None:
        try:
            if not self.disc_cache_path.is_file():
                return None
            raw = json.loads(self.disc_cache_path.read_text(encoding="utf-8"))
            entry = raw.get(discid) if isinstance(raw, dict) else None
            return dict(entry) if isinstance(entry, dict) and entry.get("album") else None
        except (OSError, ValueError):
            return None

    def _save_cached_disc(self, discid: str, disc: dict[str, Any], cover_img: bytes | None) -> None:
        if not discid or disc.get("artist") == "Lyd-CD":
            return
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            cache: dict[str, Any] = {}
            if self.disc_cache_path.is_file():
                loaded = json.loads(self.disc_cache_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    cache = loaded
            cache[discid] = {
                "artist": disc.get("artist", ""),
                "album": disc.get("album", ""),
                "year": disc.get("year", ""),
                "tracks": disc.get("tracks", []),
            }
            if len(cache) > 250:
                for old_k in list(cache.keys())[:-250]:
                    cache.pop(old_k, None)
            tmp = self.disc_cache_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.disc_cache_path)
            if cover_img:
                self.cover_cache_dir.mkdir(parents=True, exist_ok=True)
                safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", discid)[:64]
                (self.cover_cache_dir / f"{safe_id}.jpg").write_bytes(cover_img)
        except (OSError, ValueError):
            pass

    def _enrich_from_musicbrainz(self, disc: dict[str, Any]) -> dict[str, Any]:
        discid = str(disc.get("discid") or "").strip()
        if not discid:
            return disc

        cached = self._load_cached_disc(discid)
        if cached:
            disc["artist"] = str(cached.get("artist") or disc["artist"])[:140]
            disc["album"] = str(cached.get("album") or disc["album"])[:160]
            disc["year"] = str(cached.get("year") or "")[:4]
            c_tracks = cached.get("tracks") if isinstance(cached.get("tracks"), list) else []
            for idx, ct in enumerate(c_tracks):
                if idx < len(disc["tracks"]) and isinstance(ct, dict):
                    if ct.get("title"):
                        disc["tracks"][idx]["title"] = str(ct["title"])[:160]
                    if ct.get("artist"):
                        disc["tracks"][idx]["artist"] = str(ct["artist"])[:140]
            safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", discid)[:64]
            cached_cov = self.cover_cache_dir / f"{safe_id}.jpg"
            if cached_cov.is_file():
                try:
                    img = cached_cov.read_bytes()
                    if img:
                        self.run_dir.mkdir(parents=True, exist_ok=True)
                        self.cover_path.write_bytes(img)
                        disc["artwork_file"] = str(self.cover_path)
                        with self._lock:
                            self._cover_bytes = img
                except OSError:
                    pass
            return disc

        url = f"https://musicbrainz.org/ws/2/discid/{urllib.parse.quote(discid)}?fmt=json&inc=artists+recordings+release-groups"
        if not _is_safe_https(url):
            return disc
        data: Any = None
        for attempt in range(3):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT, "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=8.0) as resp:
                    data = json.loads(resp.read(1_500_000).decode("utf-8", errors="replace"))
                break
            except urllib.error.HTTPError as he:
                if he.code in {429, 503} and attempt < 2:
                    time.sleep(1.35 * (attempt + 1))
                    continue
                return disc
            except Exception:
                if attempt < 1:
                    time.sleep(1.0)
                    continue
                return disc

        releases = data.get("releases") if isinstance(data, dict) else None
        if not isinstance(releases, list) or not releases:
            return disc
        rel = releases[0]
        if not isinstance(rel, dict):
            return disc

        ac = rel.get("artist-credit") or []
        album_artist = "".join(
            f"{a.get('name') or (a.get('artist') or {}).get('name', '')}{a.get('joinphrase', '')}"
            for a in ac
            if isinstance(a, dict)
        ).strip()
        if album_artist:
            disc["artist"] = album_artist[:140]
        if rel.get("title"):
            disc["album"] = str(rel["title"]).strip()[:160]
        date_raw = str(rel.get("date") or "").strip()
        if len(date_raw) >= 4:
            disc["year"] = date_raw[:4]

        # Match medium som inneholder denne discid-en
        for med in rel.get("media") or []:
            if not isinstance(med, dict):
                continue
            med_discs = med.get("discs") or []
            if med_discs and not any(isinstance(d, dict) and d.get("id") == discid for d in med_discs):
                continue
            mb_tracks = med.get("tracks") or []
            for idx, mbt in enumerate(mb_tracks):
                if idx >= len(disc["tracks"]) or not isinstance(mbt, dict):
                    continue
                rec = mbt.get("recording") if isinstance(mbt.get("recording"), dict) else {}
                title = str(mbt.get("title") or rec.get("title") or "").strip()
                if title:
                    disc["tracks"][idx]["title"] = title[:160]
                t_ac = mbt.get("artist-credit") or rec.get("artist-credit") or []
                t_art = "".join(
                    f"{a.get('name') or (a.get('artist') or {}).get('name', '')}{a.get('joinphrase', '')}"
                    for a in t_ac
                    if isinstance(a, dict)
                ).strip()
                disc["tracks"][idx]["artist"] = (t_art or disc["artist"])[:140]
            break

        # Hent CD-cover fra Cover Art Archive
        rel_id = str(rel.get("id") or "").strip()
        rg_id = str((rel.get("release-group") or {}).get("id") or "").strip()
        saved_img: bytes | None = None
        for candidate_url in (
            f"https://coverartarchive.org/release/{rel_id}/front-500" if rel_id else "",
            f"https://coverartarchive.org/release-group/{rg_id}/front-500" if rg_id else "",
        ):
            if not candidate_url or not _is_safe_https(candidate_url):
                continue
            try:
                creq = urllib.request.Request(candidate_url, headers={"User-Agent": _USER_AGENT, "Accept": "image/*"})
                with urllib.request.urlopen(creq, timeout=6.5) as cresp:
                    if str(cresp.headers.get("Content-Type") or "").lower().startswith("image/"):
                        img = cresp.read(3_500_000)
                        if img:
                            self.run_dir.mkdir(parents=True, exist_ok=True)
                            tmp = self.cover_path.with_suffix(".jpg.tmp")
                            tmp.write_bytes(img)
                            tmp.replace(self.cover_path)
                            disc["artwork_file"] = str(self.cover_path)
                            saved_img = img
                            with self._lock:
                                self._cover_bytes = img
                            break
            except Exception:
                continue

        self._save_cached_disc(discid, disc, saved_img)
        return disc

    def _notify_state_changed(self) -> None:
        if self._on_state_change_cb is not None:
            try:
                self._on_state_change_cb()
            except Exception:
                pass

    def _probe_toc_with_timeout(self, dev: str, timeout_sec: float = 5.5) -> tuple[dict[str, Any] | None, bool]:
        """Leser CD-TOC uten å låse poll-tråden dersom USB-drevet får strømfall (31 s xhci_hcd reset)."""
        with self._lock:
            if self._probe_inflight:
                return None, True
            self._probe_inflight = True

        box: dict[str, Any] = {"toc": None, "done": False}

        def _runner() -> None:
            try:
                box["toc"] = self._read_disc_toc(dev)
            finally:
                box["done"] = True
                with self._lock:
                    self._probe_inflight = False

        t = threading.Thread(target=_runner, name="midio-cd-toc-probe", daemon=True)
        t.start()
        t.join(timeout=timeout_sec)
        if not box["done"]:
            return None, True
        return box["toc"], False

    def _check_loaded_disc_state(self, dev: str, prev_discid: str, verify_toc: bool = False) -> str:
        """Sjekker om platen fortsatt sitter i ('same'), er tatt ut ('ejected') eller er byttet ('changed')."""
        with self._lock:
            if self._cd_rip_active or self._rip_state.get("active"):
                return "same"
        with self._dev_io_lock:
            with self._lock:
                if self._cd_rip_active or self._rip_state.get("active"):
                    return "same"
            fd: int | None = None
            try:
                fd = os.open(dev, os.O_RDONLY | os.O_NONBLOCK)
                try:
                    fcntl.ioctl(fd, _CDROM_LOCKDOOR, 0)
                except OSError:
                    pass
                drv_status = fcntl.ioctl(fd, _CDROM_DRIVE_STATUS, 0)
                if drv_status in {_CDS_NO_DISC, _CDS_TRAY_OPEN}:
                    return "ejected"
                if drv_status != _CDS_DISC_OK:
                    return "same"
                try:
                    if fcntl.ioctl(fd, _CDROM_MEDIA_CHANGED, 0) == 1:
                        # Verifiser TOC-discid direkte på fd så en eventuell SCSI unit-attention aldri feiltolkes som platebytte
                        span_chk = self._read_track_lba_span_from_fd(fd, 1)
                        if span_chk is None:
                            return "ejected"
                        if not prev_discid or span_chk[2] != prev_discid:
                            return "changed"
                except OSError:
                    pass
            except OSError:
                return "ejected"
            finally:
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass

        # udevd (cdrom_id) kan lese og tømme CDROM_MEDIA_CHANGED-flagget når skuffen lukkes;
        # verifiser derfor også TOC-discid fra drevets SRAM i hvile så raske platebytter alltid fanges
        if verify_toc and prev_discid and not self.is_playing():
            toc, timed_out = self._probe_toc_with_timeout(dev, timeout_sec=3.0)
            if not timed_out and not self.is_playing():
                if toc is None:
                    return "ejected"
                if str(toc.get("discid") or "") != prev_discid:
                    return "changed"
        return "same"

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            wait_sec = 3.0
            if not self.is_simulator:
                changed = False
                daemon_cd_busy = bool(self._is_busy_cb()) if self._is_busy_cb is not None else False
                dev = self._resolve_device_path()
                with self._lock:
                    self._active_device = dev
                    was_drive = self._drive_present
                    was_disc = self._disc_present
                    was_pwr = self._power_warning
                    prev_discid = str((self._current_disc or {}).get("discid") or "")
                    rip_busy = bool(self._rip_state.get("active"))
                    play_active = bool(self._play_active)
                    cd_rip_active = bool(self._cd_rip_active)
                    stalled = time.monotonic() < self._power_stall_until
                    force_reprobe = self._force_reprobe
                    if force_reprobe and not cd_rip_active and not rip_busy:
                        self._force_reprobe = False

                hw_io_busy = bool(rip_busy or cd_rip_active)
                play_busy = bool(daemon_cd_busy or play_active)
                if play_busy or not was_disc:
                    wait_sec = 1.8

                drive_exists = Path(dev).exists()
                model_str = self._read_sysfs_drive_model(dev) if drive_exists else ""
                with self._lock:
                    self._drive_present = drive_exists
                    self._drive_model = model_str
                    if drive_exists != was_drive:
                        changed = True
                        if not drive_exists:
                            self._power_warning = False
                            self._power_stall_until = 0.0

                # Bakgrunnsberikelse fra MusicBrainz uten disk-I/O dersom første oppslag feilet midlertidig
                if play_busy and not rip_busy:
                    with self._lock:
                        unriched = (
                            json.loads(json.dumps(self._current_disc))
                            if (self._current_disc and self._current_disc.get("artist") == "Lyd-CD")
                            else None
                        )
                    if unriched:
                        enriched_bg = self._enrich_from_musicbrainz(unriched)
                        if enriched_bg.get("artist") != "Lyd-CD":
                            with self._lock:
                                if self._current_disc and self._current_disc.get("discid") == enriched_bg.get("discid"):
                                    self._current_disc = enriched_bg
                                    if self._play_disc_snapshot and self._play_disc_snapshot.get("discid") == enriched_bg.get("discid"):
                                        self._play_disc_snapshot = json.loads(json.dumps(enriched_bg))
                                    changed = True

                if hw_io_busy:
                    # Aktiv sektorlesing pågår på /dev/sr* (fysisk Eject er ulåst og fanges på <100ms i _cdda_rip_track)
                    pass
                elif not drive_exists:
                    if not play_busy:
                        with self._lock:
                            if self._disc_present:
                                changed = True
                            self._disc_present = False
                            self._current_disc = None
                            self._cover_bytes = None
                        if self._has_orphan_usb_cd_bridge():
                            up_sec = 999.0
                            try:
                                up_sec = float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0])
                            except (OSError, ValueError, IndexError):
                                pass
                            if up_sec >= 30.0:
                                self._try_auto_vbus_recover()
                elif was_disc and not stalled and not force_reprobe:
                    # Selv mens en CD spiller fra RAM (/dev/sr* er lukket og i hvile!), overvåkes skuff/platebytte i fart!
                    self._idle_toc_verify_ticks = (self._idle_toc_verify_ticks + 1) % 2
                    disc_state = self._check_loaded_disc_state(
                        dev,
                        prev_discid,
                        verify_toc=(not play_busy and self._idle_toc_verify_ticks == 0),
                    )
                    if disc_state == "ejected":
                        if play_busy:
                            self.stop_playback()
                            self._handle_hot_eject(was_playing=True)
                            play_busy = False
                            was_disc = False
                            changed = False
                        else:
                            with self._lock:
                                self._disc_present = False
                                self._current_disc = None
                                self._cover_bytes = None
                                changed = True
                            was_disc = False
                    elif disc_state == "changed":
                        if play_busy:
                            with self._lock:
                                self._resume_play_on_next_disc_until = time.monotonic() + 180.0
                            self.stop_playback()
                            play_busy = False
                        force_reprobe = True

                if drive_exists and not hw_io_busy and (not play_busy or force_reprobe) and not stalled and (not was_disc or force_reprobe):
                    try:
                        from hostd.backends.video_player import _lock_optical_dvd_speed

                        _lock_optical_dvd_speed(dev, rate_kb=2077)
                    except Exception:
                        pass
                    t0 = time.monotonic()
                    toc, timed_out = self._probe_toc_with_timeout(dev, timeout_sec=14.0)
                    dt_probe = time.monotonic() - t0
                    # Merk: Dobbeltlags DVD-Video (eller pågående libdvdcss-nøkkeloppslag i MovieEngine) kan bruke >12 s.
                    # Dersom MovieEngine eier DVD-drevet nå, må vi ALDRI tolke dette som USB-brownout / VBUS-reset!
                    dvd_claimed_now = self._is_external_busy()
                    usb_brownout = toc is None and timed_out and not dvd_claimed_now

                    if usb_brownout and toc is None:
                        self._try_auto_vbus_recover()
                        with self._lock:
                            self._power_warning = True
                            self._power_stall_until = time.monotonic() + 60.0
                            if not was_pwr:
                                changed = True
                                logger.warning(
                                    "USB CD-drev (%s på %s) svarte ikke innen %.1fs – pauser automatisk spin-up i 60s.",
                                    model_str,
                                    dev,
                                    dt_probe,
                                )
                    elif toc is None:
                        with self._lock:
                            if self._power_warning:
                                self._power_warning = False
                                changed = True
                            if was_disc:
                                self._disc_present = False
                                self._current_disc = None
                                self._cover_bytes = None
                                changed = True
                    else:
                        with self._lock:
                            if self._power_warning:
                                self._power_warning = False
                                changed = True
                            self._power_stall_until = 0.0
                        if not was_disc or toc["discid"] != prev_discid:
                            if play_busy:
                                with self._lock:
                                    self._resume_play_on_next_disc_until = time.monotonic() + 180.0
                                self.stop_playback()
                            with self._lock:
                                self._cover_bytes = None
                            enriched = self._enrich_from_musicbrainz(toc)
                            with self._lock:
                                self._disc_present = True
                                self._current_disc = enriched
                                auto_act = str(self._cfg["auto_action"])
                                resume_hot_swap = time.monotonic() < self._resume_play_on_next_disc_until
                                if resume_hot_swap:
                                    self._resume_play_on_next_disc_until = 0.0
                            changed = True
                            eff_act = "play (bytte i fart)" if (resume_hot_swap and auto_act != "rip") else auto_act
                            logger.info(
                                "USB CD oppdaget: %s – %s (%d spor, handling=%s)",
                                enriched["artist"],
                                enriched["album"],
                                enriched["track_count"],
                                eff_act,
                            )
                            if auto_act == "rip":
                                self.start_rip_to_flac()
                            elif (auto_act == "play" or resume_hot_swap) and self._on_disc_inserted_cb is not None:
                                self._on_disc_inserted_cb(dict(enriched), "play")

                if changed:
                    self._notify_state_changed()

            self._wake_event.wait(wait_sec)
            self._wake_event.clear()
