"""Produksjons-backend for Raspberry Pi 4 / 5 (mpv IPC, PipeWire, BlueZ, shairport-sync, librespot)."""

from __future__ import annotations

import base64
import collections
import fcntl
import hashlib
import json
import logging
import os
import pty
import re
import select
import shutil
import signal
import socket
import stat
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from hostd.backends.eq_engine import EqualizerManager, PRESET_LABELS

logger = logging.getLogger("midio.backend.pi")

# Standard lydsynk-konstanter (ms) for samkjøring av HDMI TV, Bluetooth A2DP og OwnTone AirPlay 2
DEFAULT_AUDIO_SYNC: dict[str, int] = {
    "airplay_delay_ms": 2330,  # Fallback-forsinkelse dersom OwnTone FIFO master-synk ikke er tilgjengelig
    "airplay_trim_ms": 0,      # Direkte finjustering (-800..+800 ms) mellom AirPlay 2 og lokal TV/BT
    "bt_latency_ms": 180,      # Typisk Bluetooth A2DP SBC/AAC kodek + radio-latens
    "hdmi_latency_ms": 40,     # Typisk TV HDMI bilde/lyd-prosessering
}

OWNTONE_FIFO_LEAD_MS = 900      # OwnTone FIFO-utgang slipper PCM 900 ms før AirPlay 2 spiller (offset_ms = -900)
OWNTONE_FIFO_PIPELINE_MS = 170  # Fast lokal PipeWire-kjede (pw-cat 120 ms + pw-loopback 30 ms + ALSA ~20 ms)

_F_SETPIPE_SZ = 1031
_INTERNAL_VIRTUAL_SINKS = {"midio_input_bus", "midio_owntone_out"}


def _is_internal_virtual_sink(name: str) -> bool:
    return name in _INTERNAL_VIRTUAL_SINKS or name.startswith("midio_eq_")

_PIPEWIRE_PULSE_LOCAL_TCP_CONF = """# Midio: Lokal TCP 127.0.0.1:4713 for OwnTone Master-synk (HDMI + Bluetooth + AirPlay 2)
pulse.properties = {
    server.address = [
        "unix:native"
        "tcp:127.0.0.1:4713"
    ]
}

pulse.rules = [
    {
        matches = [
            { application.name = "~(?i).*owntone.*" }
            { application.name = "~(?i).*forked-daapd.*" }
        ]
        actions = {
            update-props = {
                target.object = "midio_owntone_out"
            }
        }
    }
]
"""

_PIPEWIRE_QUANTUM_STABILITY_CONF = """# Midio: Lås minimum lydkvante til 1024 frames (21.3 ms @ 48 kHz) så strømming/Widevine aldri utløser kvantehopp eller HDMI-XRUN
context.properties = {
    default.clock.rate          = 48000
    default.clock.allowed-rates = [ 44100 48000 ]
    default.clock.quantum       = 1024
    default.clock.min-quantum   = 1024
    default.clock.max-quantum   = 2048
}
"""

_WIREPLUMBER_ALSA_HEADROOM_CONF = """# Midio: Gi vc4-hdmi / ALSA trygt DMA-headroom (2048 frames) og deaktiver hvile-suspend så TV-lyd aldri faller ut i 0,5 s
monitor.alsa.rules = [
  {
    matches = [
      {
        node.name = "~alsa_output.*"
      }
    ]
    actions = {
      update-props = {
        api.alsa.period-size            = 1024
        api.alsa.headroom               = 2048
        session.suspend-timeout-seconds = 0
      }
    }
  }
]
"""


def compute_sync_delays_ms(
    has_airplay: bool,
    has_bt: bool,
    has_wired_or_hdmi: bool,
    sync_cfg: dict[str, int] | None = None,
    owntone_master_sync: bool = False,
) -> dict[str, int]:
    """Beregner eksakt loopback-forsinkelse (ms) og OwnTone PulseAudio offset_ms så HDMI, BT og AirPlay 2 er i takt."""
    cfg = dict(DEFAULT_AUDIO_SYNC)
    if sync_cfg:
        cfg.update(sync_cfg)
    ap_ms = max(500, min(4000, int(cfg.get("airplay_delay_ms", 2330))))
    trim_ms = max(-800, min(800, int(cfg.get("airplay_trim_ms", 0))))
    bt_ms = max(0, min(800, int(cfg.get("bt_latency_ms", 180))))
    hdmi_ms = max(0, min(800, int(cfg.get("hdmi_latency_ms", 40))))

    # Primærmodus: OwnTone sin innebygde FIFO-utgang (offset_ms = -900) er sample-synkronisert med AirPlay 2
    # sin egen master-klokke (obuf->pts). Ved å slippe PCM 900 ms før AirPlay 2 kan pw-loopback finjustere
    # både HDMI TV og Bluetooth (+/- 500 ms) helt umiddelbart uten å avbryte OwnTone eller AirPlay 2!
    if has_airplay and owntone_master_sync:
        eff_lead = max(0, OWNTONE_FIFO_LEAD_MS - OWNTONE_FIFO_PIPELINE_MS)
        hdmi_delay = max(0, min(2000, eff_lead - hdmi_ms + trim_ms)) if has_wired_or_hdmi else 0
        bt_delay = max(0, min(2000, eff_lead - bt_ms + trim_ms)) if has_bt else 0
        return {
            "hdmi_delay_ms": hdmi_delay,
            "bt_delay_ms": bt_delay,
            "owntone_offset_ms": -OWNTONE_FIFO_LEAD_MS,
            "target_ms": max(0, eff_lead + trim_ms),
        }

    # Sekundærmodus: uten OwnTone Master-synk (kun lokal HDMI+BT, eller fallback hvis PulseAudio TCP er utilgjengelig)
    if has_airplay:
        target_ms = max(500, min(4000, ap_ms + trim_ms))
    elif has_bt and has_wired_or_hdmi:
        target_ms = max(bt_ms, hdmi_ms)
    else:
        return {"hdmi_delay_ms": 0, "bt_delay_ms": 0, "owntone_offset_ms": 0, "target_ms": 0}

    return {
        "hdmi_delay_ms": max(0, target_ms - hdmi_ms) if has_wired_or_hdmi else 0,
        "bt_delay_ms": max(0, target_ms - bt_ms) if has_bt else 0,
        "owntone_offset_ms": 0,
        "target_ms": target_ms,
    }


def solve_calibrated_audio_sync(
    current_cfg: dict[str, int],
    *,
    target: str,
    reference: str,
    measured_delay_ms: int,
    has_airplay: bool,
    has_bt: bool,
    has_hdmi: bool,
    owntone_master_sync: bool,
) -> dict[str, int]:
    """Konverterer akustisk målt forsinkelse (ms) til oppdatert audio_sync-konfigurasjon."""
    cfg = dict(DEFAULT_AUDIO_SYNC)
    if current_cfg:
        cfg.update(current_cfg)
    ap_ms = max(500, min(4000, int(cfg.get("airplay_delay_ms", 2330))))
    trim_ms = max(-800, min(800, int(cfg.get("airplay_trim_ms", 0))))
    bt_ms = max(0, min(800, int(cfg.get("bt_latency_ms", 180))))
    hdmi_ms = max(0, min(800, int(cfg.get("hdmi_latency_ms", 40))))

    if reference == "airplay" and has_airplay:
        d = max(0, min(2000, int(measured_delay_ms)))
        if owntone_master_sync:
            eff_lead = max(0, OWNTONE_FIFO_LEAD_MS - OWNTONE_FIFO_PIPELINE_MS)
            if target == "hdmi":
                if not has_bt:
                    needed_trim = d - (eff_lead - hdmi_ms)
                    if -800 <= needed_trim <= 800:
                        trim_ms = needed_trim
                    else:
                        trim_ms = max(-800, min(800, needed_trim))
                        hdmi_ms = max(0, min(800, eff_lead + trim_ms - d))
                else:
                    cur_bt_delay = max(0, min(2000, eff_lead - bt_ms + trim_ms))
                    cand_hdmi = eff_lead + trim_ms - d
                    if 0 <= cand_hdmi <= 800:
                        hdmi_ms = cand_hdmi
                    else:
                        trim_new = max(-800, min(800, max(d, cur_bt_delay) - eff_lead + 40))
                        trim_ms = trim_new
                        hdmi_ms = max(0, min(800, eff_lead + trim_ms - d))
                        bt_ms = max(0, min(800, eff_lead + trim_ms - cur_bt_delay))
            elif target == "bt":
                if not has_hdmi:
                    cand_bt = eff_lead + trim_ms - d
                    if 0 <= cand_bt <= 800:
                        bt_ms = cand_bt
                    else:
                        trim_ms = max(-800, min(800, d - (eff_lead - bt_ms)))
                        bt_ms = max(0, min(800, eff_lead + trim_ms - d))
                else:
                    cur_hdmi_delay = max(0, min(2000, eff_lead - hdmi_ms + trim_ms))
                    cand_bt = eff_lead + trim_ms - d
                    if 0 <= cand_bt <= 800:
                        bt_ms = cand_bt
                    else:
                        trim_new = max(-800, min(800, max(d, cur_hdmi_delay) - eff_lead + 40))
                        trim_ms = trim_new
                        bt_ms = max(0, min(800, eff_lead + trim_ms - d))
                        hdmi_ms = max(0, min(800, eff_lead + trim_ms - cur_hdmi_delay))
        else:
            cur_target = max(500, min(4000, ap_ms + trim_ms))
            if target == "hdmi":
                wanted_target = max(500, min(4000, d + hdmi_ms))
                needed_trim = wanted_target - ap_ms
                if -800 <= needed_trim <= 800:
                    trim_ms = needed_trim
                else:
                    ap_ms = max(500, min(4000, wanted_target))
                    trim_ms = 0
            elif target == "bt":
                cand_bt = cur_target - d
                if 0 <= cand_bt <= 800:
                    bt_ms = cand_bt
                else:
                    wanted_target = max(500, min(4000, d + bt_ms))
                    needed_trim = wanted_target - ap_ms
                    if -800 <= needed_trim <= 800:
                        trim_ms = needed_trim
                    else:
                        ap_ms = max(500, min(4000, wanted_target))
                        trim_ms = 0
    elif reference == "bt" and target == "hdmi":
        net_diff = max(-800, min(800, int(measured_delay_ms)))
        if net_diff >= 0:
            hdmi_ms = min(hdmi_ms, max(0, 800 - net_diff))
            bt_ms = max(0, min(800, hdmi_ms + net_diff))
        else:
            diff = abs(net_diff)
            bt_ms = min(bt_ms, max(0, 800 - diff))
            hdmi_ms = max(0, min(800, bt_ms + diff))

    return {
        "airplay_delay_ms": ap_ms,
        "airplay_trim_ms": trim_ms,
        "bt_latency_ms": bt_ms,
        "hdmi_latency_ms": hdmi_ms,
    }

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
    "action": {
        "label": "Actionlyd (Kino)",
        "af": "lavfi=[equalizer=f=48:t=q:w=1.0:g=5.0,equalizer=f=320:t=q:w=1.2:g=-1.0,equalizer=f=2600:t=q:w=1.1:g=2.8,equalizer=f=10000:t=q:w=1.4:g=1.8]",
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
        self._audio_device = "auto"
        self._req_seq = 0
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
                "--cache-secs=12",
                "--demuxer-readahead-secs=10",
                "--audio-buffer=0.40",
                "--cdda-device=/dev/sr0",
                "--cdda-paranoia=0",
                "--cdda-sector-size=8",
                f"--audio-device={self._audio_device}",
                "--demuxer-max-bytes=12MiB" if low_mem else "--demuxer-max-bytes=24MiB",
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
            self._req_seq = (self._req_seq % 1_000_000) + 1
            req_id = self._req_seq
            payload = json.dumps({"command": args, "request_id": req_id}) + "\n"
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                    sock.settimeout(5.0)
                    sock.connect(str(self.ipc_sock))
                    sock.sendall(payload.encode("utf-8"))
                    buf = b""
                    for _ in range(32):
                        while b"\n" in buf:
                            raw_line, buf = buf.split(b"\n", 1)
                            line_str = raw_line.decode("utf-8", errors="replace").strip()
                            if not line_str:
                                continue
                            msg = json.loads(line_str)
                            if "error" in msg and msg.get("request_id") in {req_id, None}:
                                return msg
                        chunk = sock.recv(8192)
                        if not chunk:
                            break
                        buf += chunk
            except (OSError, ValueError) as exc:
                return {"error": str(exc)}
            return {"error": "empty_response"}

    def play_url(
        self,
        stream_url: str,
        loop: bool = False,
        start_sec: int = 0,
        af_filter: str = "",
        speed: float = 1.0,
    ) -> bool:
        if stream_url.startswith("cdda://"):
            # Moderne mpv (0.38+/0.40 på Debian Trixie) forventer cdda:///dev/sr0 + start=#<spor_nr> (1-indeksert kapittel)
            raw_rest = stream_url[len("cdda://") :]
            dev_part, _, frag = raw_rest.partition("#")
            if dev_part.isdigit() and not frag:
                track_no = max(1, int(dev_part))
                cd_uri = "cdda:///dev/sr0"
            else:
                cd_dev = dev_part if dev_part.startswith("/dev/") else "/dev/sr0"
                track_no = max(1, int(frag)) if frag.isdigit() else 1
                cd_uri = f"cdda://{cd_dev}"

            # Dersom samme CD allerede er åpen i mpv, bytt kapittel direkte uten å gjenåpne /dev/sr0
            # (forhindrer SCSI/SG_IO-lås på eldre USB-PATA/IDE-broer som Super Top 14cd:6600)
            if self.ipc_sock.exists():
                cur_p = self.command(["get_property", "path"])
                idle_r = self.command(["get_property", "idle-active"])
                if cur_p.get("error") == "success" and cur_p.get("data") == cd_uri and idle_r.get("data") is False:
                    ch_res = self.command(["set_property", "chapter", max(0, track_no - 1)])
                    if ch_res.get("error") == "success":
                        self.command(["set_property", "loop-file", "inf" if loop else "no"])
                        self.command(["set_property", "af", af_filter])
                        self.command(["set_property", "pause", False])
                        return True

            # Sett drevet til stillegående 4x via CDROM_SELECT_SPEED (0x5322) FØR mpv åpner enheten.
            # Fordi --cdda-speed ikke gis til mpv, sender mpv heller aldri 24x (0xBB FFFF) ved kildebytte til radio!
            raw_dev = cd_uri[len("cdda://") :]
            if raw_dev.startswith("/dev/"):
                fd_spd: int | None = None
                try:
                    fd_spd = os.open(raw_dev, os.O_RDONLY | os.O_NONBLOCK)
                    fcntl.ioctl(fd_spd, 0x5322, 4)
                except OSError:
                    pass
                finally:
                    if fd_spd is not None:
                        try:
                            os.close(fd_spd)
                        except OSError:
                            pass

            opts: dict[str, str] = {
                "start": f"#{track_no}",
                "cache-secs": "4",
                "demuxer-readahead-secs": "3",
                "demuxer-max-bytes": "2MiB",
            }
            res = self.command(["loadfile", cd_uri, "replace", -1, opts])
            if res.get("error") != "success":
                res = self.command(["loadfile", cd_uri, "replace", -1, {"start": f"#{track_no}"}])
            if res.get("error") != "success":
                res = self.command(["loadfile", cd_uri, "replace", f"start=#{track_no}"])
        elif start_sec > 0:
            res = self.command(["loadfile", stream_url, "replace", -1, {"start": f"+{int(start_sec)}"}])
            if res.get("error") != "success":
                res = self.command(["loadfile", stream_url, "replace"])
        else:
            res = self.command(["loadfile", stream_url, "replace"])
        clamped_speed = max(0.5, min(2.5, round(float(speed or 1.0), 2)))
        self.command(["set_property", "speed", clamped_speed])
        self.command(["set_property", "loop-file", "inf" if loop else "no"])
        self.command(["set_property", "af", af_filter])
        self.command(["set_property", "pause", False])
        return res.get("error") == "success"

    def set_speed(self, speed: float) -> bool:
        clamped = max(0.5, min(2.5, round(float(speed or 1.0), 2)))
        if not self.ipc_sock.exists():
            return False
        res = self.command(["set_property", "speed", clamped])
        return res.get("error") == "success"

    def seek_absolute(self, target_sec: float) -> bool:
        if not self.ipc_sock.exists():
            return False
        res = self.command(["seek", max(0.0, float(target_sec)), "absolute"])
        return res.get("error") == "success"

    def get_chapter(self) -> int | None:
        if not self.ipc_sock.exists():
            return None
        ch_r = self.command(["get_property", "chapter"])
        if ch_r.get("error") == "success" and isinstance(ch_r.get("data"), int) and ch_r["data"] >= 0:
            return int(ch_r["data"])
        return None

    def get_chapter_progress(self) -> tuple[int, float, float] | None:
        """Returnerer (chapter_idx, rel_pos_sec_float, chapter_dur_sec_float) med CD-sektor-presisjon."""
        if not self.ipc_sock.exists():
            return None
        ch_r = self.command(["get_property", "chapter"])
        pos_r = self.command(["get_property", "time-pos"])
        if (
            ch_r.get("error") != "success"
            or not isinstance(ch_r.get("data"), int)
            or ch_r["data"] < 0
            or pos_r.get("error") != "success"
            or not isinstance(pos_r.get("data"), (int, float))
        ):
            return None
        ch_idx = int(ch_r["data"])
        abs_pos = max(0.0, float(pos_r["data"]))
        cl_r = self.command(["get_property", "chapter-list"])
        cl = cl_r.get("data") if cl_r.get("error") == "success" and isinstance(cl_r.get("data"), list) else []
        if 0 <= ch_idx < len(cl) and isinstance(cl[ch_idx], dict):
            start_t = max(0.0, float(cl[ch_idx].get("time") or 0.0))
            if ch_idx + 1 < len(cl) and isinstance(cl[ch_idx + 1], dict):
                end_t = max(start_t + 1.0, float(cl[ch_idx + 1].get("time") or (start_t + 1.0)))
            else:
                dur_r = self.command(["get_property", "duration"])
                tot_d = float(dur_r["data"]) if dur_r.get("error") == "success" and isinstance(dur_r.get("data"), (int, float)) else (start_t + 180.0)
                end_t = max(start_t + 1.0, tot_d)
            return ch_idx, max(0.0, abs_pos - start_t), max(1.0, end_t - start_t)
        if ch_idx == 0:
            return 0, abs_pos, 0.0
        return None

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

    def set_audio_device(self, audio_device: str) -> None:
        dev = (audio_device or "auto").strip() or "auto"
        with self._lock:
            self._audio_device = dev
            if self.ipc_sock.exists():
                self.command(["set_property", "audio-device", dev])

    def get_icy_title(self) -> str:
        if not self.ipc_sock.exists():
            return ""
        meta = self.command(["get_property", "metadata"])
        data = meta.get("data")
        if isinstance(data, dict):
            for key in ("icy-title", "ICY-TITLE"):
                val = str(data.get(key, "")).strip()
                if val:
                    return val
            artist = str(data.get("artist") or data.get("ARTIST") or "").strip()
            title = str(data.get("title") or data.get("TITLE") or "").strip()
            if artist and title:
                return f"{artist} - {title}"
            if title:
                return title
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
        state_dir: Path | None = None,
    ) -> None:
        self.run_dir = run_dir
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir = state_dir or self.run_dir
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.artwork_dir = self.run_dir / "artwork"
        self.artwork_dir.mkdir(parents=True, exist_ok=True)
        self.fallback_wav_path = fallback_wav_path
        self.on_external_metadata = on_external_metadata
        self.mpv = MpvIpcController(self.run_dir / "mpv.sock")
        self._selected_sink = "auto"
        self._master_volume = 55
        self._master_muted = False
        self._has_remote_airplay = False
        self._use_owntone_sync_bus = False
        self._dsp_profile = "flat"
        self.cec_auto_wake = False
        self._bt_pairing_until = 0.0
        self._bt_timer: threading.Timer | None = None
        self._bt_agent_proc: subprocess.Popen[bytes] | None = None
        self._bt_streaming_active = False
        self._device_alias = os.environ.get("MIDIO_DEVICE_NAME", "Midio").strip() or "Midio"
        self._stop_event = threading.Event()

        # Sanntids PCM-bro fra PipeWire (midio_input_bus) til OwnTone FIFO (for iPhone AirPlay / Spotify / BT -> AirPlay 2 Multi-rom)
        self._bridge_lock = threading.Lock()
        self._bridge_proc: subprocess.Popen[bytes] | None = None
        self._bridge_fd: int = -1
        self._bridge_stop = threading.Event()
        self._bridge_thread: threading.Thread | None = None
        self._bridge_flush_fn: Callable[[], None] | None = None

        # Klokkesynkronisert leser fra OwnTone FIFO-utgang (/var/lib/midio/owntone-cache/midio_sync_out -> midio_owntone_out)
        self._sync_fifo_path = Path(
            os.environ.get("MIDIO_OWNTONE_SYNC_FIFO", "/var/lib/midio/owntone-cache/midio_sync_out")
        )
        self._sync_reader_lock = threading.Lock()
        self._sync_reader_stop = threading.Event()
        self._sync_reader_thread: threading.Thread | None = None
        self._sync_play_proc: subprocess.Popen[bytes] | None = None

        # Utgående Bluetooth-høyttalere (A2DP Sink) med rom-kobling og PipeWire-ruting
        self._bt_lock = threading.RLock()
        self._bt_speakers_file = self.state_dir / "bt_speakers.json"
        self._bt_speakers: dict[str, dict[str, Any]] = {}
        self._boot_selected_bt_macs: list[str] = []
        self._bt_conn_cache: dict[str, bool] = {}
        self._bt_conn_cache_ts = 0.0
        self._bt_loopback_procs: list[subprocess.Popen[bytes]] = []
        self._load_bt_speakers()

        # Utgående HDMI TV-lyd som valgbar høyttaler i Høyttalere / Multi-rom
        self._hdmi_state_file = self.state_dir / "local_hdmi_audio.json"
        self._hdmi_selected = False
        self._hdmi_volume = 65
        self._load_hdmi_audio_state()

        # Synk-forsinkelse mellom HDMI TV, Bluetooth A2DP og AirPlay 2 (OwnTone)
        self._sync_state_file = self.state_dir / "audio_sync.json"
        self._audio_sync: dict[str, int] = dict(DEFAULT_AUDIO_SYNC)
        self._calibration_override: dict[str, Any] | None = None
        self._load_audio_sync_state()

        # 10-bånds grafisk/parametrisk EQ per utgang + automatisk Iso-Loudness (PipeWire biquad + mpv fallback)
        self.eq = EqualizerManager(state_dir=self.state_dir, run_dir=self.run_dir, is_simulator=False)
        self._active_eq_slots: dict[str, str] = {}
        self._pw_sinks_lock = threading.Lock()
        self._pw_sinks_cache: list[dict[str, Any]] | None = None
        self._pw_sinks_cache_ts: float = 0.0

        self._ensure_bluetooth_ready()
        self._ensure_pipewire_pulse_local_tcp()
        self._sync_pipewire_output_routing()
        if self._boot_selected_bt_macs:
            threading.Thread(
                target=self._reconnect_boot_bt_speakers,
                name="bt-boot-reconnect",
                daemon=True,
            ).start()

        self._meta_pipe = Path(os.environ.get("MIDIO_SHAIRPORT_PIPE", str(self.run_dir / "shairport-meta")))
        try:
            os.chmod(self.run_dir, 0o777)
            if not self._meta_pipe.exists():
                os.mkfifo(self._meta_pipe, 0o666)
            os.chmod(self._meta_pipe, 0o666)
        except OSError:
            pass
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

    @staticmethod
    def _hdmi_pct_to_wpctl(pct: int) -> str:
        """Mapper 0..100 % til PipeWire wpctl-skala med naturlig TV/HDMI-volumkurve (wpctl^3 = ((pct/100)^0.5)^3 = (pct/100)^1.5)."""
        p = max(0, min(100, int(pct)))
        if p <= 0:
            return "0.00"
        return f"{(p / 100.0) ** 0.5:.3f}"

    def _is_pipewire_bus_active(self) -> bool:
        if not shutil.which("wpctl") or not shutil.which("pw-loopback"):
            return False
        sinks = self._get_pipewire_audio_sinks()
        return any(s["name"] == "midio_input_bus" for s in sinks)

    def _current_primary_eq_output_key(self) -> str:
        with self._bt_lock:
            if self._hdmi_selected:
                return "hdmi"
            sel_bt = [v for v in self._bt_speakers.values() if v.get("selected")]
            if sel_bt:
                return f"bt:{sel_bt[0]['mac']}"
        sinks = self._get_pipewire_audio_sinks()
        wired = self._pick_target_wired_sink(sinks) if sinks else None
        if wired is not None:
            st = self._classify_sink(wired["name"], wired["desc"])
            if st in {"hdmi", "i2s_dac", "usb_dac", "minijack"}:
                return st
        return "default"

    def _list_known_eq_outputs(self) -> list[dict[str, str]]:
        seen: set[str] = set()
        items: list[dict[str, str]] = []

        def _add(k: str, lbl: str) -> None:
            sk = self.eq.sanitize_output_key(k)
            if sk not in seen:
                seen.add(sk)
                items.append({"key": sk, "label": lbl})

        _add("hdmi", "TV (HDMI)")
        for out in self.list_audio_outputs():
            otype = str(out.get("type") or "")
            if otype in {"i2s_dac", "usb_dac", "minijack", "hdmi"}:
                _add(otype, str(out.get("label") or otype))
        with self._bt_lock:
            for mac, entry in self._bt_speakers.items():
                _add(f"bt:{mac}", f"{entry.get('name') or mac} (BT)")
        _add("default", "Standard lydutgang")
        return items

    def _refresh_eq_runtime(self) -> None:
        out_key = self._current_primary_eq_output_key()
        self.eq.set_active_output_key(out_key)
        if self.eq.has_active_pipewire_filters():
            self.eq.refresh_live_filters(self._master_volume, self._active_eq_slots)
            self.mpv.set_dsp_filter("")
        else:
            self.mpv.set_dsp_filter(self.eq.build_mpv_filter_for_output(out_key, self._master_volume))

    # --- Radio, Podkast, Lydbok, DSP & HDMI-CEC via mpv ---
    def play_stream(
        self,
        url: str,
        volume: int,
        muted: bool,
        loop: bool = False,
        start_sec: int = 0,
        speed: float = 1.0,
    ) -> bool:
        if self.cec_auto_wake:
            self.cec_power(True)
        out_key = self._current_primary_eq_output_key()
        self.eq.set_active_output_key(out_key)
        af_str = "" if self.eq.has_active_pipewire_filters() else self.eq.build_mpv_filter_for_output(out_key, volume)
        ok = self.mpv.play_url(url, loop=loop, start_sec=start_sec, af_filter=af_str, speed=speed)
        # Når PipeWire-bussen (midio_input_bus -> pw-loopback -> HDMI/BT) er aktiv, må mpv holde 100 % unity-gain
        # for å unngå dobbel kubisk volumdemping (vol^3 * hdmi_vol^3 = -15 til -25 dB for lavt på TV!).
        if self._is_pipewire_bus_active():
            self.mpv.set_volume(100, False)
        else:
            self.mpv.set_volume(volume, muted)
        return ok

    def seek_relative(self, delta_sec: int) -> bool:
        return self.mpv.seek_relative(delta_sec)

    def seek_absolute(self, target_sec: float) -> bool:
        return self.mpv.seek_absolute(target_sec)

    def set_playback_speed(self, speed: float) -> bool:
        return self.mpv.set_speed(speed)

    def get_playback_progress(self) -> tuple[int, int]:
        return self.mpv.get_position_and_duration()

    def get_playback_chapter(self) -> int | None:
        return self.mpv.get_chapter()

    def get_playback_chapter_progress(self) -> tuple[int, float, float] | None:
        return self.mpv.get_chapter_progress()

    def set_dsp_profile(self, profile: str) -> bool:
        p = (profile or "").strip().lower()
        if p not in DSP_PROFILES and p not in PRESET_LABELS:
            return False
        self._dsp_profile = p
        out_key = self._current_primary_eq_output_key()
        self.eq.set_preset(p, output_key=out_key)
        self._refresh_eq_runtime()
        return True

    def set_eq_config(
        self,
        *,
        output_key: str | None = None,
        bands: list[Any] | None = None,
        preset: str | None = None,
        loudness_enabled: bool | None = None,
        reset: bool = False,
    ) -> dict[str, Any]:
        target_key = output_key or self._current_primary_eq_output_key()
        self.eq.set_eq_config(
            output_key=target_key,
            bands=bands,
            preset=preset,
            loudness_enabled=loudness_enabled,
            reset=reset,
        )
        cur_preset, _b, _l = self.eq.get_curve_for_output(self._current_primary_eq_output_key())
        self._dsp_profile = cur_preset
        self._refresh_eq_runtime()
        return self.get_dsp_status(output_key=target_key)

    def set_crossover_config(self, cfg: dict[str, Any]) -> dict[str, Any]:
        self.eq.set_crossover_config(cfg)
        self._sync_pipewire_output_routing()
        return self.get_dsp_status()

    def export_eq_profiles(self) -> dict[str, Any]:
        return self.eq.export_all()

    def import_eq_profiles(self, data: dict[str, Any]) -> dict[str, Any]:
        self.eq.import_all(data)
        self._sync_pipewire_output_routing()
        self._refresh_eq_runtime()
        return self.get_dsp_status()

    def get_dsp_status(self, output_key: str | None = None) -> dict[str, Any]:
        active_key = output_key or self._current_primary_eq_output_key()
        if output_key is None:
            self.eq.set_active_output_key(active_key)
        st = self.eq.get_status(
            output_key=active_key,
            volume_pct=self._master_volume,
            known_outputs=self._list_known_eq_outputs(),
        )
        self._dsp_profile = str(st.get("profile") or "flat")
        return st

    def cec_power(self, turn_on: bool) -> bool:
        from hostd.backends.cec_remote import probe_active_cec_adapter

        cec_bin = shutil.which("cec-ctl")
        if not cec_bin:
            return False
        cec_dev, pa = probe_active_cec_adapter()
        dev_args = ["-d", cec_dev] if cec_dev else []
        if turn_on:
            cmd = [cec_bin, *dev_args, "-s", "--image-view-on"]
            if pa and pa != "f.f.f.f":
                cmd.extend(["--active-source", f"phys-addr={pa}"])
            ok = self._run_quiet(cmd)
            self._run_quiet([cec_bin, *dev_args, "-s", "--to", "0", "--menu-status", "menu-state=activated"])
            return ok
        return self._run_quiet([cec_bin, *dev_args, "-s", "--standby", "--to", "0"])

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
        prev_master = self._master_volume
        delta = vol - prev_master
        self._master_volume = vol
        self._master_muted = bool(muted)

        if shutil.which("wpctl"):
            sinks = self._get_pipewire_audio_sinks()
            bus = next((s for s in sinks if s["name"] == "midio_input_bus"), None)
            if bus is not None:
                # Hold mpv og multirom-bussen på 100 % unity-gain (volum og demp styres kun én gang, per fysisk utgang!)
                self.mpv.set_volume(100, False)
                self._run_quiet(["wpctl", "set-volume", str(bus["id"]), "1.00"])
                self._run_quiet(["wpctl", "set-mute", str(bus["id"]), "0"])
                with self._bt_lock:
                    sel_bt = [dict(v) for v in self._bt_speakers.values() if v.get("selected")]
                    hdmi_sel = bool(self._hdmi_selected)
                    cur_hdmi_vol = max(0, min(100, int(self._hdmi_volume)))

                hdmi_sink = self._find_hdmi_pipewire_sink(sinks, activate_profile=False) if hdmi_sel else None
                wired = self._pick_target_wired_sink(sinks)
                if wired is not None and (hdmi_sink is None or wired["id"] != hdmi_sink["id"]):
                    w_val = self._hdmi_pct_to_wpctl(vol) if self._classify_sink(wired["name"], wired["desc"]) == "hdmi" else f"{vol / 100.0:.2f}"
                    self._run_quiet(["wpctl", "set-volume", str(wired["id"]), w_val])
                    self._run_quiet(["wpctl", "set-mute", str(wired["id"]), "1" if muted else "0"])

                if hdmi_sel and hdmi_sink is not None:
                    self._run_quiet(["wpctl", "set-mute", str(hdmi_sink["id"]), "1" if muted else "0"])
                    new_hdmi_vol = cur_hdmi_vol
                    if not sel_bt and not self._has_remote_airplay:
                        new_hdmi_vol = vol
                    elif delta != 0:
                        new_hdmi_vol = max(0, min(100, cur_hdmi_vol + delta))
                    if new_hdmi_vol != cur_hdmi_vol:
                        with self._bt_lock:
                            self._hdmi_volume = new_hdmi_vol
                            self._save_hdmi_audio_state_locked()
                    self._run_quiet(["wpctl", "set-volume", str(hdmi_sink["id"]), self._hdmi_pct_to_wpctl(new_hdmi_vol)])

                bt_changed = False
                for entry in sel_bt:
                    cur_bt_vol = max(0, min(100, int(entry.get("volume", 60))))
                    if len(sel_bt) == 1 and not hdmi_sel and not self._has_remote_airplay:
                        new_bt_vol = vol
                    elif delta != 0:
                        new_bt_vol = max(0, min(100, cur_bt_vol + delta))
                    else:
                        new_bt_vol = cur_bt_vol
                    if new_bt_vol != cur_bt_vol:
                        with self._bt_lock:
                            mac_u = str(entry["mac"]).upper()
                            if mac_u in self._bt_speakers:
                                self._bt_speakers[mac_u]["volume"] = new_bt_vol
                                bt_changed = True
                    bt_sink = self._find_bt_pipewire_sink(entry["mac"], sinks)
                    if bt_sink is not None:
                        self._run_quiet(["wpctl", "set-volume", str(bt_sink["id"]), f"{new_bt_vol / 100.0:.2f}"])
                        self._run_quiet(["wpctl", "set-mute", str(bt_sink["id"]), "1" if muted else "0"])
                if bt_changed:
                    with self._bt_lock:
                        self._save_bt_speakers_locked()
                if delta != 0 and (self.eq.is_loudness_enabled() or not self.eq.has_active_pipewire_filters()):
                    self._refresh_eq_runtime()
                return

            if self.is_inbound_pipe_feeder_active():
                self.mpv.set_volume(100, False)
            else:
                self.mpv.set_volume(vol, muted)
            self._run_quiet(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{vol / 100.0:.2f}"])
            self._run_quiet(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1" if muted else "0"])
            self._refresh_eq_runtime()
        elif shutil.which("pactl"):
            self.mpv.set_volume(vol, muted)
            self._run_quiet(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{vol}%"])
            self._run_quiet(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1" if muted else "0"])
            self._refresh_eq_runtime()
        else:
            self.mpv.set_volume(vol, muted)
            self._refresh_eq_runtime()

    def list_audio_outputs(self) -> list[dict[str, Any]]:
        outputs: list[dict[str, Any]] = []
        sinks = self._get_pipewire_audio_sinks()
        if sinks:
            target_wired = self._pick_target_wired_sink(sinks)
            target_id = target_wired["id"] if target_wired else -1
            for s in sinks:
                low_name = s["name"].lower()
                if _is_internal_virtual_sink(s["name"]) or "bluez" in low_name:
                    continue
                outputs.append({
                    "id": str(s["id"]),
                    "label": s["desc"],
                    "type": self._classify_sink(s["name"], s["desc"]),
                    "active": s["id"] == target_id,
                })
        if not outputs and shutil.which("pactl"):
            raw = self._run_capture(["pactl", "-f", "json", "list", "sinks"])
            default_sink = self._run_capture(["pactl", "get-default-sink"]).strip()
            if raw:
                try:
                    p_sinks = json.loads(raw)
                    for s in p_sinks:
                        name = str(s.get("name", ""))
                        if _is_internal_virtual_sink(name) or "bluez" in name.lower():
                            continue
                        desc = str(s.get("description") or name)
                        outputs.append({
                            "id": name,
                            "label": desc,
                            "type": self._classify_sink(name, desc),
                            "active": name == default_sink or name == self._selected_sink,
                        })
                except ValueError:
                    pass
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
        self._sync_pipewire_output_routing()
        return True

    @staticmethod
    def _classify_sink(name: str, desc: str) -> str:
        combined = f"{name} {desc}".lower()
        if any(k in combined for k in ("hdmi", "vc4hdmi", "fef00700", "fef05700", "107c701400", "107c706400")):
            return "hdmi"
        if any(k in combined for k in ("hifiberry", "iqaudio", "allo", "dac", "i2s")):
            return "i2s_dac"
        if "usb" in combined:
            return "usb_dac"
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
        with self._bt_lock:
            outbound_macs = set(self._bt_speakers.keys())
        devices: list[dict[str, Any]] = []
        if shutil.which("bluetoothctl"):
            raw = self._run_capture(["bluetoothctl", "devices", "Paired"])
            for line in raw.splitlines():
                parts = line.strip().split(" ", 2)
                if len(parts) >= 3 and parts[0] == "Device" and MAC_RE.match(parts[1]):
                    mac = parts[1].upper()
                    if mac in outbound_macs:
                        continue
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

    # --- Utgående Bluetooth-høyttalere (A2DP Sink, Rom-kobling & PipeWire-ruting) ---
    @staticmethod
    def mac_to_speaker_id(mac: str) -> str:
        return "bt_" + mac.upper().replace(":", "_")

    @staticmethod
    def speaker_id_to_mac(speaker_id: str) -> str:
        raw = (speaker_id or "").strip()
        if raw.lower().startswith("bt_"):
            cand = raw[3:].replace("_", ":").upper()
            if MAC_RE.match(cand):
                return cand
        if MAC_RE.match(raw):
            return raw.upper()
        return ""

    def _load_bt_speakers(self) -> None:
        with self._bt_lock:
            self._bt_speakers = {}
            self._boot_selected_bt_macs = []
            if not self._bt_speakers_file.is_file():
                return
            try:
                raw = json.loads(self._bt_speakers_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for k, val in raw.items():
                        mac = str(k).upper()
                        if MAC_RE.match(mac) and isinstance(val, dict):
                            was_sel = bool(val.get("selected", False))
                            if was_sel:
                                self._boot_selected_bt_macs.append(mac)
                            self._bt_speakers[mac] = {
                                "mac": mac,
                                "name": str(val.get("name") or mac)[:80],
                                "selected": False,
                                "volume": max(0, min(100, int(val.get("volume", 60)))),
                                "linked_room_id": str(val.get("linked_room_id") or "")[:80],
                                "linked_room_name": str(val.get("linked_room_name") or "")[:80],
                            }
            except (OSError, ValueError):
                self._bt_speakers = {}

    def _reconnect_boot_bt_speakers(self) -> None:
        """Gjenoppretter automatisk lydtilkobling til sist valgte Bluetooth-høyttalere etter omstart."""
        time.sleep(1.5)
        for mac in list(self._boot_selected_bt_macs):
            if self._stop_event.is_set():
                return
            sid = self.mac_to_speaker_id(mac)
            self.set_bluetooth_speaker_state(sid, selected=True)

    def _save_bt_speakers_locked(self) -> None:
        try:
            tmp = self._bt_speakers_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._bt_speakers, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._bt_speakers_file)
        except OSError as exc:
            logger.warning("Kunne ikke lagre bt_speakers.json: %s", exc)

    def _stop_bt_loopbacks_locked(self) -> None:
        self._active_loopback_sig = ()
        for proc in self._bt_loopback_procs:
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=0.8)
                except (OSError, subprocess.SubprocessError):
                    try:
                        proc.kill()
                    except OSError:
                        pass
        self._bt_loopback_procs = []

    def _get_pipewire_audio_sinks(self, *, force_refresh: bool = False) -> list[dict[str, Any]]:
        if not shutil.which("pw-dump"):
            return []
        cache_lock = getattr(self, "_pw_sinks_lock", None)
        now_m = time.monotonic()
        cached = getattr(self, "_pw_sinks_cache", None)
        cached_ts = float(getattr(self, "_pw_sinks_cache_ts", 0.0) or 0.0)
        if not force_refresh and cached is not None and (now_m - cached_ts) < 4.0:
            return [dict(s) for s in cached]
        if cache_lock is None:
            self._pw_sinks_lock = threading.Lock()
            cache_lock = self._pw_sinks_lock
        with cache_lock:
            now_m = time.monotonic()
            cached = getattr(self, "_pw_sinks_cache", None)
            cached_ts = float(getattr(self, "_pw_sinks_cache_ts", 0.0) or 0.0)
            if not force_refresh and cached is not None and (now_m - cached_ts) < 4.0:
                return [dict(s) for s in cached]
            raw = self._run_capture(["pw-dump", "Node"], timeout=3.5)
            if not raw:
                return []
            try:
                nodes = json.loads(raw)
            except ValueError:
                return []
            sinks: list[dict[str, Any]] = []
            if isinstance(nodes, list):
                for n in nodes:
                    if not isinstance(n, dict):
                        continue
                    props = (n.get("info") or {}).get("props") or {}
                    if props.get("media.class") == "Audio/Sink":
                        node_id = n.get("id")
                        node_name = str(props.get("node.name") or "").strip()
                        desc = str(props.get("node.description") or node_name).strip()
                        if isinstance(node_id, int) and node_name:
                            sinks.append({"id": node_id, "name": node_name, "desc": desc})
            self._pw_sinks_cache = sinks
            self._pw_sinks_cache_ts = time.monotonic()
            return [dict(s) for s in sinks]

    def _load_audio_sync_state(self) -> None:
        with self._bt_lock:
            self._audio_sync = dict(DEFAULT_AUDIO_SYNC)
            if not self._sync_state_file.is_file():
                return
            try:
                raw = json.loads(self._sync_state_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._audio_sync["airplay_delay_ms"] = max(500, min(4000, int(raw.get("airplay_delay_ms", DEFAULT_AUDIO_SYNC["airplay_delay_ms"]))))
                    self._audio_sync["airplay_trim_ms"] = max(-800, min(800, int(raw.get("airplay_trim_ms", DEFAULT_AUDIO_SYNC["airplay_trim_ms"]))))
                    self._audio_sync["bt_latency_ms"] = max(0, min(800, int(raw.get("bt_latency_ms", DEFAULT_AUDIO_SYNC["bt_latency_ms"]))))
                    self._audio_sync["hdmi_latency_ms"] = max(0, min(800, int(raw.get("hdmi_latency_ms", DEFAULT_AUDIO_SYNC["hdmi_latency_ms"]))))
            except (OSError, ValueError):
                pass

    def _save_audio_sync_state_locked(self) -> None:
        try:
            tmp = self._sync_state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._audio_sync, indent=2), encoding="utf-8")
            tmp.replace(self._sync_state_file)
        except OSError as exc:
            logger.warning("Kunne ikke lagre audio_sync.json: %s", exc)

    def get_audio_sync_config(self) -> dict[str, Any]:
        with self._bt_lock:
            cfg = dict(self._audio_sync)
            has_bt = any(bool(v.get("selected")) for v in self._bt_speakers.values())
            has_hdmi = bool(self._hdmi_selected) or (not has_bt and not self._has_remote_airplay)
            use_master = bool(self._use_owntone_sync_bus)
        delays = compute_sync_delays_ms(
            has_airplay=bool(self._has_remote_airplay),
            has_bt=has_bt,
            has_wired_or_hdmi=has_hdmi,
            sync_cfg=cfg,
            owntone_master_sync=use_master,
        )
        return {
            **cfg,
            "mode": "owntone_master" if use_master else "pipewire_local",
            "owntone_offset_ms": delays["owntone_offset_ms"],
            "active_hdmi_delay_ms": delays["hdmi_delay_ms"],
            "active_bt_delay_ms": delays["bt_delay_ms"],
        }

    def set_audio_sync_config(
        self,
        airplay_delay_ms: int | None = None,
        airplay_trim_ms: int | None = None,
        bt_latency_ms: int | None = None,
        hdmi_latency_ms: int | None = None,
        reset: bool = False,
    ) -> dict[str, Any]:
        with self._bt_lock:
            if reset:
                self._audio_sync = dict(DEFAULT_AUDIO_SYNC)
            if airplay_delay_ms is not None:
                self._audio_sync["airplay_delay_ms"] = max(500, min(4000, int(airplay_delay_ms)))
            if airplay_trim_ms is not None:
                self._audio_sync["airplay_trim_ms"] = max(-800, min(800, int(airplay_trim_ms)))
            if bt_latency_ms is not None:
                self._audio_sync["bt_latency_ms"] = max(0, min(800, int(bt_latency_ms)))
            if hdmi_latency_ms is not None:
                self._audio_sync["hdmi_latency_ms"] = max(0, min(800, int(hdmi_latency_ms)))
            self._save_audio_sync_state_locked()
        self._sync_pipewire_output_routing()
        return self.get_audio_sync_config()

    def set_sync_calibration_override(self, override: dict[str, Any] | None) -> dict[str, Any]:
        """Setter eller fjerner midlertidig forsinkelses-overstyring under akustisk mikrofonsynk."""
        with self._bt_lock:
            self._calibration_override = dict(override) if isinstance(override, dict) else None
        self._sync_pipewire_output_routing()
        return self.get_audio_sync_config()

    def apply_calibrated_delay(
        self,
        *,
        target: str,
        reference: str,
        measured_delay_ms: int,
    ) -> dict[str, Any]:
        """Lagrer akustisk målt forsinkelse permanent og fjerner kalibrerings-overstyring."""
        with self._bt_lock:
            self._calibration_override = None
            has_bt = any(bool(v.get("selected")) for v in self._bt_speakers.values())
            has_hdmi = bool(self._hdmi_selected) or (not has_bt and not self._has_remote_airplay)
            use_master = bool(self._use_owntone_sync_bus)
            self._audio_sync = solve_calibrated_audio_sync(
                self._audio_sync,
                target=target,
                reference=reference,
                measured_delay_ms=measured_delay_ms,
                has_airplay=bool(self._has_remote_airplay),
                has_bt=has_bt,
                has_hdmi=has_hdmi,
                owntone_master_sync=use_master,
            )
            self._save_audio_sync_state_locked()
        self._sync_pipewire_output_routing()
        return self.get_audio_sync_config()

    def _load_hdmi_audio_state(self) -> None:
        with self._bt_lock:
            self._hdmi_selected = False
            self._hdmi_volume = 65
            if not self._hdmi_state_file.is_file():
                return
            try:
                raw = json.loads(self._hdmi_state_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._hdmi_selected = bool(raw.get("selected", False))
                    self._hdmi_volume = max(0, min(100, int(raw.get("volume", 65))))
            except (OSError, ValueError):
                pass

    def _save_hdmi_audio_state_locked(self) -> None:
        try:
            tmp = self._hdmi_state_file.with_suffix(".tmp")
            tmp.write_text(
                json.dumps({"selected": self._hdmi_selected, "volume": self._hdmi_volume}, indent=2),
                encoding="utf-8",
            )
            tmp.replace(self._hdmi_state_file)
        except OSError as exc:
            logger.warning("Kunne ikke lagre local_hdmi_audio.json: %s", exc)

    @staticmethod
    def _connected_drm_hdmi_ports() -> list[int]:
        """Returnerer hvilke HDMI-porter (0-indeksert: HDMI-A-1 -> 0, HDMI-A-2 -> 1) som har tilkoblet TV."""
        ports: list[int] = []
        drm_root = Path("/sys/class/drm")
        if not drm_root.is_dir():
            return ports
        for entry in sorted(drm_root.glob("card*-HDMI-*")):
            st_file = entry / "status"
            try:
                if st_file.is_file() and st_file.read_text(encoding="utf-8").strip() == "connected":
                    m = re.search(r"HDMI-[A-Z]-(\d+)$", entry.name)
                    if m:
                        ports.append(max(0, int(m.group(1)) - 1))
                    else:
                        ports.append(0)
            except OSError:
                continue
        return ports

    @staticmethod
    def _hdmi_card_matches_drm_port(device_name: str, port_idx: int) -> bool:
        low = device_name.lower()
        if port_idx == 0:
            return any(tok in low for tok in ("fef00700", "107c701400", "hdmi-0", "hdmi.0", "vc4hdmi0"))
        if port_idx == 1:
            return any(tok in low for tok in ("fef05700", "107c706400", "hdmi-1", "hdmi.1", "vc4hdmi1"))
        return True

    def _activate_hdmi_card_profiles(self, allow_pro_audio_fallback: bool = False) -> None:
        """Aktiverer HDMI-lydprofil i PipeWire/WirePlumber dersom kortet startet som 'off' før TV-ens ELD var klar."""
        need_wp_rescan = False
        conn_ports = self._connected_drm_hdmi_ports()
        pro_fallback_candidates: list[tuple[int, str, int]] = []
        if shutil.which("pw-dump") and shutil.which("wpctl"):
            raw_pw = self._run_capture(["pw-dump"], timeout=3.5)
            if raw_pw:
                try:
                    objs = json.loads(raw_pw)
                except ValueError:
                    objs = []
                if isinstance(objs, list):
                    for o in objs:
                        if not isinstance(o, dict) or o.get("type") != "PipeWire:Interface:Device":
                            continue
                        info = o.get("info") if isinstance(o.get("info"), dict) else {}
                        props = info.get("props") if isinstance(info.get("props"), dict) else {}
                        dname = str(props.get("device.name") or "")
                        ddesc = str(props.get("device.description") or "")
                        if "hdmi" not in f"{dname} {ddesc}".lower():
                            continue
                        if conn_ports and not any(self._hdmi_card_matches_drm_port(dname, p) for p in conn_ports):
                            continue
                        params = info.get("params") if isinstance(info.get("params"), dict) else {}
                        cur_profs = params.get("Profile") if isinstance(params.get("Profile"), list) else []
                        cur_name = str((cur_profs[0] or {}).get("name") or "").lower() if cur_profs and isinstance(cur_profs[0], dict) else ""
                        enum_profs = params.get("EnumProfile") if isinstance(params.get("EnumProfile"), list) else []
                        best_idx: int | None = None
                        pro_idx: int | None = None
                        for ep in enum_profs:
                            if not isinstance(ep, dict):
                                continue
                            ep_name = str(ep.get("name") or "").lower()
                            ep_avail = str(ep.get("available") or "yes").lower()
                            if ep_name == "pro-audio" and ep_avail != "no" and "index" in ep:
                                pro_idx = int(ep["index"])
                            if ep_avail == "no" or not ep_name.startswith("output:") or "hdmi" not in ep_name:
                                continue
                            if "hdmi-stereo" in ep_name:
                                best_idx = int(ep["index"])
                                break
                            if best_idx is None and "index" in ep:
                                best_idx = int(ep["index"])
                        if cur_name and cur_name != "off" and "hdmi" in cur_name:
                            continue
                        if best_idx is not None and o.get("id") is not None:
                            logger.info("Aktiverer PipeWire HDMI-profil #%d på %s", best_idx, dname)
                            self._run_quiet(["wpctl", "set-profile", str(o["id"]), str(best_idx)], timeout=3.0)
                        else:
                            need_wp_rescan = True
                            if pro_idx is not None and o.get("id") is not None and cur_name != "pro-audio":
                                pro_fallback_candidates.append((int(o["id"]), dname, pro_idx))

        # Ved kald oppstart eller mens TV våkner fra standby har WirePlumber kun 'off'/'pro-audio' uten ELD-profil:
        # En rask omstart av wireplumber (mens selve pipewire fortsetter uavbrutt!) laster inn TV-ens HDMI ELD-lyd!
        if need_wp_rescan and conn_ports and shutil.which("systemctl"):
            probe_hook = Path(__file__).resolve().parent.parent / "hooks" / "probe_hdmi.py"
            if probe_hook.is_file():
                self._run_quiet(["sudo", "-n", "/usr/bin/python3", str(probe_hook)], timeout=4.0)
            logger.info("Vekker WirePlumber HDMI ELD-skanning etter kald oppstart/standby...")
            self._run_quiet(["systemctl", "--user", "restart", "wireplumber.service"], timeout=4.5)
            for _ in range(12):
                time.sleep(0.25)
                cur_sinks = self._get_pipewire_audio_sinks(force_refresh=True)
                if any(
                    not _is_internal_virtual_sink(s["name"])
                    and "bluez" not in s["name"].lower()
                    and self._classify_sink(s["name"], s["desc"]) == "hdmi"
                    for s in cur_sinks
                ):
                    self._ensure_input_bus_sink(cur_sinks)
                    return

        # Fallback: hvis TV/skjerm faktisk er fysisk tilkoblet via DRM men bruker treg ELD eller DVI/HDMI-modus,
        # aktiver PipeWire 'pro-audio' på den tilkoblede HDMI-porten slik at MAI PCM HDMI-lyd alltid fungerer.
        if allow_pro_audio_fallback and conn_ports and shutil.which("pw-dump") and shutil.which("wpctl"):
            raw_pw2 = self._run_capture(["pw-dump"], timeout=3.5)
            if raw_pw2:
                try:
                    objs2 = json.loads(raw_pw2)
                except ValueError:
                    objs2 = []
                if isinstance(objs2, list):
                    for o in objs2:
                        if not isinstance(o, dict) or o.get("type") != "PipeWire:Interface:Device":
                            continue
                        info = o.get("info") if isinstance(o.get("info"), dict) else {}
                        props = info.get("props") if isinstance(info.get("props"), dict) else {}
                        dname = str(props.get("device.name") or "")
                        if "hdmi" not in dname.lower() or not any(self._hdmi_card_matches_drm_port(dname, p) for p in conn_ports):
                            continue
                        params = info.get("params") if isinstance(info.get("params"), dict) else {}
                        enum_profs = params.get("EnumProfile") if isinstance(params.get("EnumProfile"), list) else []
                        for ep in enum_profs:
                            if isinstance(ep, dict) and str(ep.get("name") or "").lower() == "pro-audio" and "index" in ep and o.get("id") is not None:
                                logger.info("Aktiverer PipeWire HDMI pro-audio fallback (#%s) på %s", ep["index"], dname)
                                self._run_quiet(["wpctl", "set-profile", str(o["id"]), str(ep["index"])], timeout=3.0)
                                time.sleep(0.3)
                                return

        if not shutil.which("pactl"):
            return
        raw = self._run_capture(["pactl", "-f", "json", "list", "cards"], timeout=3.5)
        if not raw:
            return
        try:
            cards = json.loads(raw)
        except ValueError:
            return
        if not isinstance(cards, list):
            return
        for card in cards:
            if not isinstance(card, dict):
                continue
            cname = str(card.get("name") or "")
            props = card.get("properties") if isinstance(card.get("properties"), dict) else {}
            cdesc = str(props.get("device.description") or props.get("alsa.card_name") or cname)
            if "hdmi" not in f"{cname} {cdesc}".lower():
                continue
            active_prof = str(card.get("active_profile") or "").lower()
            if active_prof and active_prof != "off" and "hdmi" in active_prof:
                continue
            profiles = card.get("profiles") if isinstance(card.get("profiles"), dict) else {}
            chosen_prof = ""
            for p_name, p_meta in profiles.items():
                if "hdmi" not in p_name.lower() or not p_name.lower().startswith("output:"):
                    continue
                avail = str((p_meta or {}).get("available", "yes")).lower() if isinstance(p_meta, dict) else "yes"
                if avail == "no":
                    continue
                if "hdmi-stereo" in p_name.lower():
                    chosen_prof = p_name
                    break
                if not chosen_prof:
                    chosen_prof = p_name
            if chosen_prof:
                logger.info("Aktiverer PipeWire HDMI-lydprofil %s på %s", chosen_prof, cname)
                self._run_quiet(["pactl", "set-card-profile", cname, chosen_prof], timeout=3.0)

    def _find_hdmi_pipewire_sink(
        self,
        sinks: list[dict[str, Any]] | None = None,
        activate_profile: bool = False,
        allow_pro_audio_fallback: bool = False,
    ) -> dict[str, Any] | None:
        all_sinks = sinks if sinks is not None else self._get_pipewire_audio_sinks()
        hdmi_sinks = [
            s for s in all_sinks
            if not _is_internal_virtual_sink(s["name"])
            and "bluez" not in s["name"].lower()
            and self._classify_sink(s["name"], s["desc"]) == "hdmi"
        ]
        if not hdmi_sinks and activate_profile:
            self._activate_hdmi_card_profiles(allow_pro_audio_fallback=allow_pro_audio_fallback)
            time.sleep(0.35)
            all_sinks = self._get_pipewire_audio_sinks(force_refresh=True)
            hdmi_sinks = [
                s for s in all_sinks
                if not _is_internal_virtual_sink(s["name"])
                and "bluez" not in s["name"].lower()
                and self._classify_sink(s["name"], s["desc"]) == "hdmi"
            ]
        if not hdmi_sinks:
            return None
        if len(hdmi_sinks) == 1:
            return hdmi_sinks[0]

        # Hvis Pi 4/5 har både HDMI 0 og HDMI 1, velg porten som faktisk har TV tilkoblet via DRM
        conn_ports = self._connected_drm_hdmi_ports()
        if conn_ports:
            for p in conn_ports:
                for hs in hdmi_sinks:
                    if self._hdmi_card_matches_drm_port(hs["name"], p):
                        return hs
            target_idx = conn_ports[0]
            ordered = sorted(hdmi_sinks, key=lambda x: x["name"].lower())
            if target_idx < len(ordered):
                return ordered[target_idx]
        return hdmi_sinks[0]

    def has_selected_hdmi_speaker(self) -> bool:
        with self._bt_lock:
            return bool(self._hdmi_selected)

    def get_hdmi_volume(self) -> int:
        with self._bt_lock:
            return max(0, min(100, int(self._hdmi_volume)))

    def list_hdmi_speakers(self) -> list[dict[str, Any]]:
        sinks = self._get_pipewire_audio_sinks()
        hdmi_sink = self._find_hdmi_pipewire_sink(sinks, activate_profile=False)
        drm_ports = self._connected_drm_hdmi_ports()
        with self._bt_lock:
            sel = bool(self._hdmi_selected)
            vol = max(0, min(100, int(self._hdmi_volume)))

        if hdmi_sink is None and not drm_ports and not sel:
            return []

        return [{
            "id": "local_hdmi",
            "name": "TV (HDMI)",
            "type": "HDMI TV",
            "selected": sel,
            "connected": bool(hdmi_sink is not None or drm_ports),
            "volume": vol,
            "requires_auth": False,
        }]

    def set_hdmi_speaker_state(
        self,
        selected: bool | None = None,
        volume: int | None = None,
    ) -> tuple[bool, str]:
        with self._bt_lock:
            prev_sel = bool(self._hdmi_selected)
            want_sel = prev_sel if selected is None else bool(selected)
            want_vol = self._hdmi_volume if volume is None else max(0, min(100, int(volume)))

        hdmi_sink: dict[str, Any] | None = None
        cec_woken = False
        if want_sel:
            if not prev_sel and self.cec_auto_wake:
                self.cec_power(True)
                cec_woken = True
            hdmi_sink = self._find_hdmi_pipewire_sink(activate_profile=False)
            if hdmi_sink is None:
                if not cec_woken and self.cec_auto_wake:
                    self.cec_power(True)
                    cec_woken = True
                # Når TV-en vekkes fra standby via CEC kan ELD bruke 1-3 sekunder på å melde seg:
                if cec_woken and self._connected_drm_hdmi_ports():
                    time.sleep(1.1)
                hdmi_sink = self._find_hdmi_pipewire_sink(activate_profile=True, allow_pro_audio_fallback=False)
                if hdmi_sink is None and self._connected_drm_hdmi_ports():
                    time.sleep(1.2)
                    hdmi_sink = self._find_hdmi_pipewire_sink(activate_profile=True, allow_pro_audio_fallback=True)
            if hdmi_sink is None and not self._connected_drm_hdmi_ports():
                return False, "Fant ingen aktiv HDMI-lydutgang. Sjekk at TV-en er koblet til med HDMI-kabel."

        with self._bt_lock:
            self._hdmi_selected = want_sel
            self._hdmi_volume = want_vol
            self._save_hdmi_audio_state_locked()

        # Sømløs volumjustering uten å restarte pw-loopback når kun volumet endres
        if prev_sel == want_sel and want_sel and hdmi_sink is not None and shutil.which("wpctl"):
            self._run_quiet(["wpctl", "set-volume", str(hdmi_sink["id"]), self._hdmi_pct_to_wpctl(want_vol)])
            self._run_quiet(["wpctl", "set-mute", str(hdmi_sink["id"]), "1" if self._master_muted else "0"])
            return True, ""

        self._sync_pipewire_output_routing()
        if want_sel and not cec_woken and self.cec_auto_wake:
            self.cec_power(True)
        return True, ""

    def apply_hdmi_room_preset(self, preset_speakers: list[dict[str, Any]]) -> None:
        entry = next(
            (
                p for p in preset_speakers
                if isinstance(p, dict) and str(p.get("speaker_id") or p.get("id") or "").lower() == "local_hdmi"
            ),
            None,
        )
        if entry is not None:
            vol = entry.get("volume")
            self.set_hdmi_speaker_state(selected=True, volume=(int(vol) if vol is not None else None))
        else:
            with self._bt_lock:
                was_sel = self._hdmi_selected
                self._hdmi_selected = False
                if was_sel:
                    self._save_hdmi_audio_state_locked()
            if was_sel:
                self._sync_pipewire_output_routing()

    def _find_bt_pipewire_sink(self, mac: str, sinks: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
        needle = mac.lower().replace(":", "_")
        all_sinks = sinks if sinks is not None else self._get_pipewire_audio_sinks()
        for s in all_sinks:
            low = s["name"].lower()
            if "bluez" in low and needle in low:
                return s
        return None

    def _pick_target_wired_sink(self, sinks: list[dict[str, Any]]) -> dict[str, Any] | None:
        wired_sinks = [
            s for s in sinks
            if "bluez" not in s["name"].lower() and not _is_internal_virtual_sink(s["name"])
        ]
        if not wired_sinks:
            return None
        if self._selected_sink and self._selected_sink != "auto":
            for s in wired_sinks:
                if str(s["id"]) == self._selected_sink or s["name"] == self._selected_sink:
                    return s
        return wired_sinks[0]

    @staticmethod
    def _is_local_tcp_port_open(port: int) -> bool:
        try:
            with socket.create_connection(("127.0.0.1", int(port)), timeout=0.4):
                return True
        except OSError:
            return False

    def _ensure_pipewire_pulse_local_tcp(self) -> None:
        """Sikrer PipeWire kvantestabilitet (1024 frames), vc4-hdmi ALSA-headroom (null XRUN/suspend) og lokal Pulse TCP 4713."""
        if not shutil.which("systemctl"):
            return
        cfg_root = Path.home() / ".config"
        pw_pulse_file = cfg_root / "pipewire" / "pipewire-pulse.conf.d" / "50-midio-local-tcp.conf"
        pw_quantum_file = cfg_root / "pipewire" / "pipewire.conf.d" / "50-midio-quantum.conf"
        wp_alsa_file = cfg_root / "wireplumber" / "wireplumber.conf.d" / "51-midio-hdmi-alsa.conf"

        pulse_changed = False
        core_or_wp_changed = False
        for target_file, expected_text, is_core in (
            (pw_pulse_file, _PIPEWIRE_PULSE_LOCAL_TCP_CONF, False),
            (pw_quantum_file, _PIPEWIRE_QUANTUM_STABILITY_CONF, True),
            (wp_alsa_file, _WIREPLUMBER_ALSA_HEADROOM_CONF, True),
        ):
            try:
                target_file.parent.mkdir(parents=True, exist_ok=True)
                existing = target_file.read_text(encoding="utf-8") if target_file.is_file() else ""
                if existing != expected_text:
                    target_file.write_text(expected_text, encoding="utf-8")
                    if is_core:
                        core_or_wp_changed = True
                    else:
                        pulse_changed = True
            except OSError as exc:
                logger.debug("Kunne ikke skrive %s: %s", target_file, exc)

        if core_or_wp_changed:
            logger.info("Oppdaterer PipeWire kvantelås (1024) og WirePlumber HDMI ALSA-headroom (2048, null suspend)...")
            self._run_quiet(["systemctl", "--user", "restart", "pipewire.service", "pipewire-pulse.service", "wireplumber.service"], timeout=6.0)
            for _ in range(12):
                if self._is_local_tcp_port_open(4713):
                    break
                time.sleep(0.2)
            self._pw_sinks_cache = None
            return

        if pulse_changed or not self._is_local_tcp_port_open(4713):
            logger.info("Aktiverer lokal PipeWire-Pulse TCP (127.0.0.1:4713) for OwnTone Master-synk...")
            self._run_quiet(["systemctl", "--user", "restart", "pipewire-pulse.service"], timeout=4.0)
            for _ in range(10):
                if self._is_local_tcp_port_open(4713):
                    break
                time.sleep(0.2)

    def _ensure_owntone_out_sink(self, sinks: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
        """Sikrer dedikert virtuell PipeWire-sink (midio_owntone_out) for OwnTone sin synkroniserte lokale utgang (0 feedback)."""
        all_sinks = sinks if sinks is not None else self._get_pipewire_audio_sinks()
        out_bus = next((s for s in all_sinks if s["name"] == "midio_owntone_out"), None)
        if out_bus is None and shutil.which("pw-cli"):
            self._run_quiet([
                "pw-cli",
                "create-node",
                "adapter",
                '{ factory.name=support.null-audio-sink node.name=midio_owntone_out node.description="Midio Synk Utgang" media.class=Audio/Sink object.linger=true audio.position=[FL FR] }',
            ])
            for _ in range(8):
                time.sleep(0.15)
                all_sinks = self._get_pipewire_audio_sinks(force_refresh=True)
                out_bus = next((s for s in all_sinks if s["name"] == "midio_owntone_out"), None)
                if out_bus is not None:
                    break
        if out_bus is not None and shutil.which("wpctl"):
            self._run_quiet(["wpctl", "set-volume", str(out_bus["id"]), "1.00"])
            self._run_quiet(["wpctl", "set-mute", str(out_bus["id"]), "0"])
        return out_bus

    def _ensure_owntone_sync_reader(self) -> bool:
        """Starter lettvekts, 4-byte-justert PCM-leser fra OwnTone sin FIFO-utgang inn til midio_owntone_out."""
        if not shutil.which("pw-cat"):
            return False
        with self._sync_reader_lock:
            if self._sync_reader_thread is not None and self._sync_reader_thread.is_alive():
                return True

            fifo_path = self._sync_fifo_path
            try:
                fifo_path.parent.mkdir(parents=True, exist_ok=True)
                if fifo_path.exists():
                    st = fifo_path.stat()
                    if not stat.S_ISFIFO(st.st_mode):
                        fifo_path.unlink()
                        os.mkfifo(fifo_path, 0o666)
                        try:
                            os.chmod(fifo_path, 0o666)
                        except OSError:
                            pass
                    elif (st.st_mode & 0o666) != 0o666:
                        try:
                            os.chmod(fifo_path, 0o666)
                        except OSError:
                            pass
                else:
                    os.mkfifo(fifo_path, 0o666)
                    try:
                        os.chmod(fifo_path, 0o666)
                    except OSError:
                        pass

                if not os.access(fifo_path, os.R_OK):
                    logger.warning("Ingen lesetilgang til OwnTone synk-FIFO %s", fifo_path)
                    return False
            except OSError as exc:
                logger.warning("Kunne ikke klargjøre OwnTone synk-FIFO %s: %s", fifo_path, exc)
                return False

            stop_ev = threading.Event()
            self._sync_reader_stop = stop_ev

            def _kill_play_proc() -> None:
                proc = self._sync_play_proc
                self._sync_play_proc = None
                if proc is not None:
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

            def _spawn_play_proc() -> subprocess.Popen[bytes] | None:
                _kill_play_proc()
                try:
                    proc = subprocess.Popen(
                        [
                            "pw-cat",
                            "--playback",
                            "--raw",
                            "--media-role=DSP",
                            "--volume=1.0",
                            "--rate=44100",
                            "--channels=2",
                            "--format=s16",
                            "--latency=120ms",
                            "--target",
                            "midio_owntone_out",
                            "-",
                        ],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    if proc.stdin is not None:
                        try:
                            fcntl.fcntl(proc.stdin.fileno(), _F_SETPIPE_SZ, 262144)
                        except OSError:
                            pass
                    self._sync_play_proc = proc
                    return proc
                except OSError as exc:
                    logger.warning("Kunne ikke starte pw-cat for OwnTone Master-synk: %s", exc)
                    return None

            def _reader_loop() -> None:
                fd = -1
                rem = b""
                try:
                    while not stop_ev.is_set():
                        if fd < 0:
                            try:
                                fd = os.open(str(fifo_path), os.O_RDONLY | os.O_NONBLOCK)
                                try:
                                    fcntl.fcntl(fd, _F_SETPIPE_SZ, 524288)
                                except OSError:
                                    try:
                                        fcntl.fcntl(fd, _F_SETPIPE_SZ, 262144)
                                    except OSError:
                                        pass
                            except OSError:
                                stop_ev.wait(0.1)
                                continue

                        try:
                            readable, _, _ = select.select([fd], [], [], 0.2)
                        except (OSError, ValueError):
                            try:
                                os.close(fd)
                            except OSError:
                                pass
                            fd = -1
                            stop_ev.wait(0.05)
                            continue

                        if not readable:
                            continue

                        try:
                            raw = os.read(fd, 8192)
                        except BlockingIOError:
                            continue
                        except OSError:
                            try:
                                os.close(fd)
                            except OSError:
                                pass
                            fd = -1
                            _kill_play_proc()
                            rem = b""
                            stop_ev.wait(0.05)
                            continue

                        if not raw:
                            # OwnTone har lukket FIFO (stopp/pause/skifte av strøm) -> tøm og lukk pw-cat rent!
                            try:
                                os.close(fd)
                            except OSError:
                                pass
                            fd = -1
                            _kill_play_proc()
                            rem = b""
                            stop_ev.wait(0.025)
                            continue

                        combined = rem + raw
                        aligned_n = (len(combined) // 4) * 4
                        rem = combined[aligned_n:]
                        if aligned_n <= 0:
                            continue
                        chunk = combined[:aligned_n]

                        proc = self._sync_play_proc
                        if proc is None or proc.poll() is not None or proc.stdin is None:
                            proc = _spawn_play_proc()
                        if proc is not None and proc.stdin is not None:
                            try:
                                proc.stdin.write(chunk)
                                proc.stdin.flush()
                            except (BrokenPipeError, OSError):
                                _kill_play_proc()
                finally:
                    if fd >= 0:
                        try:
                            os.close(fd)
                        except OSError:
                            pass
                    _kill_play_proc()

            t = threading.Thread(target=_reader_loop, name="midio-owntone-sync-rx", daemon=True)
            self._sync_reader_thread = t
            t.start()
            return True

    def _stop_owntone_sync_reader(self) -> None:
        with self._sync_reader_lock:
            self._sync_reader_stop.set()
            proc = self._sync_play_proc
            self._sync_play_proc = None
            if proc is not None:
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
            t = self._sync_reader_thread
            self._sync_reader_thread = None
        if t is not None and t.is_alive():
            t.join(timeout=0.8)

    def set_owntone_sync_bus_active(self, active: bool) -> bool:
        want = bool(active)
        if want:
            if not self._ensure_owntone_sync_reader():
                if self._use_owntone_sync_bus:
                    self._use_owntone_sync_bus = False
                    self._sync_pipewire_output_routing()
                return False
            if not self._use_owntone_sync_bus:
                self._use_owntone_sync_bus = True
                self._sync_pipewire_output_routing()
            return bool(self._use_owntone_sync_bus)
        if self._use_owntone_sync_bus:
            self._use_owntone_sync_bus = False
            self._sync_pipewire_output_routing()
        else:
            self._stop_owntone_sync_reader()
        return True

    def _ensure_input_bus_sink(self, sinks: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
        """Sikrer at virtuell 100 % unity-gain PipeWire-buss (midio_input_bus) er aktiv som standard sink."""
        all_sinks = sinks if sinks is not None else self._get_pipewire_audio_sinks()
        bus = next((s for s in all_sinks if s["name"] == "midio_input_bus"), None)
        if bus is None and shutil.which("pw-cli"):
            self._run_quiet([
                "pw-cli",
                "create-node",
                "adapter",
                '{ factory.name=support.null-audio-sink node.name=midio_input_bus node.description="Midio Multirom Buss" media.class=Audio/Sink object.linger=true audio.position=[FL FR] }',
            ])
            for _ in range(8):
                time.sleep(0.15)
                all_sinks = self._get_pipewire_audio_sinks(force_refresh=True)
                bus = next((s for s in all_sinks if s["name"] == "midio_input_bus"), None)
                if bus is not None:
                    break

        if bus is not None and shutil.which("wpctl"):
            self._run_quiet(["wpctl", "set-volume", str(bus["id"]), "1.00"])
            self._run_quiet(["wpctl", "set-mute", str(bus["id"]), "0"])
            self._run_quiet(["wpctl", "set-default", str(bus["id"])])
        return bus

    def set_remote_airplay_active(self, active: bool) -> None:
        want = bool(active)
        changed = want != self._has_remote_airplay
        self._has_remote_airplay = want
        if not want:
            with self._bt_lock:
                has_bt = any(bool(v.get("selected")) for v in self._bt_speakers.values())
                if self._hdmi_selected and not has_bt and self._hdmi_volume != self._master_volume:
                    self._hdmi_volume = self._master_volume
                    self._save_hdmi_audio_state_locked()
                    changed = True
        if changed:
            self._sync_pipewire_output_routing()

    def _sync_pipewire_output_routing(self) -> None:
        with self._bt_lock:
            selected_entries = [dict(v) for v in self._bt_speakers.values() if v.get("selected")]
            hdmi_selected = bool(self._hdmi_selected)
            hdmi_vol = max(0, min(100, int(self._hdmi_volume)))

        sinks = self._get_pipewire_audio_sinks(force_refresh=True)
        bus = self._ensure_input_bus_sink(sinks)
        owntone_out = self._ensure_owntone_out_sink(sinks)
        if (bus is not None and not any(s["name"] == "midio_input_bus" for s in sinks)) or (
            owntone_out is not None and not any(s["name"] == "midio_owntone_out" for s in sinks)
        ):
            sinks = self._get_pipewire_audio_sinks(force_refresh=True)

        hdmi_sink: dict[str, Any] | None = None
        if hdmi_selected:
            hdmi_sink = self._find_hdmi_pipewire_sink(sinks, activate_profile=True, allow_pro_audio_fallback=True)
            if hdmi_sink is not None and not any(s["id"] == hdmi_sink["id"] for s in sinks):
                sinks = self._get_pipewire_audio_sinks(force_refresh=True)
            if hdmi_sink is not None and shutil.which("wpctl"):
                self._run_quiet(["wpctl", "set-volume", str(hdmi_sink["id"]), self._hdmi_pct_to_wpctl(hdmi_vol)])
                self._run_quiet(["wpctl", "set-mute", str(hdmi_sink["id"]), "1" if self._master_muted else "0"])

        wired_target = self._pick_target_wired_sink(sinks)
        if wired_target is not None and shutil.which("wpctl") and (hdmi_sink is None or wired_target["id"] != hdmi_sink["id"]):
            w_val = self._hdmi_pct_to_wpctl(self._master_volume) if self._classify_sink(wired_target["name"], wired_target["desc"]) == "hdmi" else f"{self._master_volume / 100.0:.2f}"
            self._run_quiet(["wpctl", "set-volume", str(wired_target["id"]), w_val])
            self._run_quiet(["wpctl", "set-mute", str(wired_target["id"]), "1" if self._master_muted else "0"])

        active_bt_sinks: list[tuple[dict[str, Any], str, int]] = []
        for entry in selected_entries:
            pw_sink = self._find_bt_pipewire_sink(entry["mac"], sinks)
            if pw_sink is not None:
                vol = max(0, min(100, int(entry.get("volume", 60))))
                active_bt_sinks.append((pw_sink, str(entry["mac"]).upper(), vol))
                if shutil.which("wpctl"):
                    self._run_quiet(["wpctl", "set-volume", str(pw_sink["id"]), f"{vol / 100.0:.2f}"])
                    self._run_quiet(["wpctl", "set-mute", str(pw_sink["id"]), "1" if self._master_muted else "0"])

        # Foretrukket PipeWire-buss-arkitektur:
        # - Når OwnTone Master-synk er aktiv (AirPlay 2 + HDMI/BT): fang fra midio_owntone_out (allerede sample-synkronisert med AirPlay 2!)
        # - Ellers (kun lokal HDMI og/eller Bluetooth): fang fra midio_input_bus
        if bus is not None and shutil.which("pw-loopback"):
            self.mpv.set_audio_device("auto")
            # (pw_sink, sync_kind, eq_slot, eq_output_key, eq_vol)
            loop_entries: list[tuple[dict[str, Any], str, str, str, int]] = [
                (
                    s,
                    "bt",
                    "bt_" + mac.lower().replace(":", "_"),
                    f"bt:{mac}",
                    b_vol,
                )
                for s, mac, b_vol in active_bt_sinks
            ]
            if hdmi_sink is not None:
                loop_entries.append((hdmi_sink, "hdmi", "hdmi", "hdmi", hdmi_vol))
            if not loop_entries and not self._has_remote_airplay and wired_target is not None:
                w_type = self._classify_sink(wired_target["name"], wired_target["desc"])
                w_eq_key = w_type if w_type in {"hdmi", "i2s_dac", "usb_dac", "minijack"} else "default"
                loop_entries.append((wired_target, "hdmi", "wired", w_eq_key, self._master_volume))

            use_master_src = bool(self._use_owntone_sync_bus and owntone_out is not None)
            if use_master_src:
                if not self._ensure_owntone_sync_reader():
                    logger.warning("OwnTone synk-leser utilgjengelig; faller tilbake til midio_input_bus for HDMI/BT")
                    self._use_owntone_sync_bus = False
                    use_master_src = False
            else:
                self._stop_owntone_sync_reader()
            capture_bus_name = owntone_out["name"] if use_master_src else bus["name"]

            has_bt_active = bool(active_bt_sinks)
            has_hdmi_active = any(kind == "hdmi" for _, kind, _sl, _ek, _ev in loop_entries)
            with self._bt_lock:
                sync_cfg = dict(self._audio_sync)
                cal_ov = dict(self._calibration_override) if isinstance(self._calibration_override, dict) else None
            delays = compute_sync_delays_ms(
                has_airplay=bool(self._has_remote_airplay),
                has_bt=has_bt_active,
                has_wired_or_hdmi=has_hdmi_active,
                sync_cfg=sync_cfg,
                owntone_master_sync=use_master_src,
            )

            xo_cfg = self.eq.get_crossover_config()
            sub_sink: dict[str, Any] | None = None
            if xo_cfg.get("enabled") and xo_cfg.get("sub_sink_name"):
                want_sub = str(xo_cfg["sub_sink_name"]).strip()
                for cand in sinks:
                    cname = str(cand.get("name") or "")
                    if cname in _INTERNAL_VIRTUAL_SINKS or cname.startswith("midio_eq_"):
                        continue
                    ctype = self._classify_sink(cname, str(cand.get("desc") or ""))
                    if cname == want_sub or str(cand.get("id")) == want_sub or ctype == want_sub:
                        sub_sink = cand
                        break

            main_names_active = {dst["name"] for dst, _k, _sl, _ek, _ev in loop_entries}
            xo_active_now = bool(sub_sink is not None and sub_sink["name"] not in main_names_active)
            if xo_active_now and sub_sink is not None and shutil.which("wpctl"):
                sub_vol_str = (
                    self._hdmi_pct_to_wpctl(self._master_volume)
                    if self._classify_sink(sub_sink["name"], sub_sink["desc"]) == "hdmi"
                    else f"{self._master_volume / 100.0:.2f}"
                )
                self._run_quiet(["wpctl", "set-volume", str(sub_sink["id"]), sub_vol_str])
                self._run_quiet(["wpctl", "set-mute", str(sub_sink["id"]), "1" if self._master_muted else "0"])

            sink_names_set = {s["name"] for s in sinks}
            seen_names: set[str] = set()
            new_eq_slots: dict[str, str] = {}
            desired_loopbacks: list[tuple[str, str, int]] = []
            with self._bt_lock:
                for dst, kind, eq_slot, eq_key, eq_vol in loop_entries:
                    if dst["name"] in seen_names:
                        continue
                    seen_names.add(dst["name"])
                    if cal_ov is not None:
                        ov_target = str(cal_ov.get("target") or "")
                        if cal_ov.get("isolate_local") and ov_target in {"hdmi", "bt"} and kind != ov_target:
                            continue
                        if kind == "hdmi" and cal_ov.get("hdmi_delay_ms") is not None:
                            delay_ms = max(0, min(2000, int(cal_ov["hdmi_delay_ms"])))
                        elif kind == "bt" and cal_ov.get("bt_delay_ms") is not None:
                            delay_ms = max(0, min(2000, int(cal_ov["bt_delay_ms"])))
                        else:
                            delay_ms = delays["bt_delay_ms"] if kind == "bt" else delays["hdmi_delay_ms"]
                    else:
                        delay_ms = delays["bt_delay_ms"] if kind == "bt" else delays["hdmi_delay_ms"]

                    xo_role = "main_hp" if (xo_active_now and xo_cfg.get("highpass_mains", True) and kind == "hdmi") else "full"
                    play_target_name = self.eq.ensure_pipewire_eq_sink(
                        slot_id=eq_slot,
                        output_key=eq_key,
                        target_sink_name=dst["name"],
                        volume_pct=eq_vol,
                        available_sink_names=sink_names_set,
                        crossover_role=xo_role,
                    )
                    if play_target_name.startswith("midio_eq_"):
                        new_eq_slots[eq_slot] = eq_key
                    # Når ekstra romsynk-forsinkelse er 0 ms (vanlig HDMI-TV / strømming / film), bruk synkron 0-delay
                    # direkte i samme PipeWire-graf (node.group på vc4-hdmi-klokken -> 0 % sjanse for ringbuffer-underrun!).
                    # Når multi-rom krever forsinkelse (> 0 ms), hold delay >= 45 ms (> 2x 21 ms kvante).
                    raw_d = int(delay_ms)
                    eff_delay_ms = 0 if raw_d <= 0 else max(45, raw_d)
                    desired_loopbacks.append((capture_bus_name, play_target_name, eff_delay_ms))

                # Dedikert 2.1 Linkwitz-Riley 24 dB/okt Subwoofer-lavpass + fase + TrueRoom sub-EQ
                if xo_active_now and sub_sink is not None and cal_ov is None:
                    sub_play_target = self.eq.ensure_pipewire_eq_sink(
                        slot_id="subwoofer",
                        output_key="subwoofer",
                        target_sink_name=sub_sink["name"],
                        volume_pct=self._master_volume,
                        available_sink_names=sink_names_set,
                        crossover_role="sub_lp",
                    )
                    if sub_play_target.startswith("midio_eq_"):
                        new_eq_slots["subwoofer"] = "subwoofer"
                    raw_sub_d = int(delays["hdmi_delay_ms"]) + int(xo_cfg.get("sub_delay_ms", 0))
                    sub_delay = 0 if raw_sub_d <= 0 else max(45, min(2000, raw_sub_d))
                    desired_loopbacks.append((capture_bus_name, sub_play_target, sub_delay))

                desired_sig = tuple(desired_loopbacks)
                prev_sig = getattr(self, "_active_loopback_sig", ())
                already_healthy = (
                    desired_sig == prev_sig
                    and len(self._bt_loopback_procs) == len(desired_loopbacks)
                    and all(p.poll() is None for p in self._bt_loopback_procs)
                )
                if not already_healthy:
                    self._stop_bt_loopbacks_locked()
                    for cap_src, play_dst, d_ms in desired_loopbacks:
                        cmd = [
                            "pw-loopback",
                            "--latency",
                            "21",
                        ]
                        if d_ms > 0:
                            cmd.extend(["--delay", f"{d_ms / 1000.0:.3f}"])
                        cmd.extend([
                            "--capture-props",
                            "stream.capture.sink=true",
                            "-C",
                            cap_src,
                            "-P",
                            play_dst,
                        ])
                        try:
                            proc = subprocess.Popen(
                                cmd,
                                stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                            )
                            self._bt_loopback_procs.append(proc)
                        except OSError:
                            pass
                    self._active_loopback_sig = desired_sig

            self._active_eq_slots = new_eq_slots
            self.eq.prune_unused_pipewire_slots(set(new_eq_slots.keys()))
            self._refresh_eq_runtime()
            return

        # Reserve-ruting dersom pw-cli / pw-loopback ikke er tilgjengelig
        with self._bt_lock:
            self._stop_bt_loopbacks_locked()
        self._active_eq_slots = {}
        self.eq.stop_all_pipewire_filters()
        fallback_target = hdmi_sink or (active_bt_sinks[0][0] if active_bt_sinks else wired_target)
        if fallback_target is not None:
            if shutil.which("wpctl"):
                self._run_quiet(["wpctl", "set-default", str(fallback_target["id"])])
            self.mpv.set_audio_device(f"pipewire/{fallback_target['name']}" if (hdmi_sink or active_bt_sinks) else "auto")
        else:
            self.mpv.set_audio_device("auto")

    def is_inbound_pipe_feeder_active(self) -> bool:
        with self._bridge_lock:
            return self._bridge_proc is not None and self._bridge_proc.poll() is None

    def start_inbound_pipe_feeder(self, fifo_path: Path) -> bool:
        """Starter herdet sanntids PCM-mating (44.1kHz 16-bit stereo, 512 KB FIFO + 4-byte-justert ringbuffer) til OwnTone."""
        if not shutil.which("pw-record"):
            return False

        with self._bridge_lock:
            if self._bridge_proc is not None and self._bridge_proc.poll() is None:
                return True
            self._stop_inbound_pipe_feeder_locked()

            bus = self._ensure_input_bus_sink()
            target_node = bus["name"] if bus is not None else "@DEFAULT_AUDIO_SINK@"

            try:
                if not fifo_path.exists():
                    fifo_path.parent.mkdir(parents=True, exist_ok=True)
                    os.mkfifo(fifo_path, 0o666)
                    os.chmod(fifo_path, 0o666)
                fd = os.open(str(fifo_path), os.O_RDWR | os.O_NONBLOCK)
            except OSError as exc:
                logger.warning("Kunne ikke åpne OwnTone FIFO %s: %s", fifo_path, exc)
                return False

            # Hold FIFO-buffer til 128 KB (~0.74s) så sporbytte slår igjennom raskt samtidig som Wi-Fi-jitter absorberes
            try:
                fcntl.fcntl(fd, _F_SETPIPE_SZ, 131072)
            except OSError:
                pass

            # Tøm eventuelle gamle bytes i FIFO-bufferen før ny avspilling
            while True:
                try:
                    chunk = os.read(fd, 65536)
                    if not chunk:
                        break
                except BlockingIOError:
                    break
                except OSError:
                    break

            try:
                proc = subprocess.Popen(
                    [
                        "pw-record",
                        "--target",
                        target_node,
                        "-P",
                        "stream.capture.sink=true",
                        "--rate=44100",
                        "--channels=2",
                        "--format=s16",
                        "--raw",
                        "--latency=80ms",
                        "-",
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )
            except OSError as exc:
                os.close(fd)
                logger.warning("Kunne ikke starte pw-record for multirom-bro: %s", exc)
                return False

            stop_ev = threading.Event()
            self._bridge_proc = proc
            self._bridge_fd = fd
            self._bridge_stop = stop_ev

            # Sample-justert (4-byte stereo 16-bit) ringbuffer mellom pw-record og OwnTone FIFO for 0 dropouts og 0 L/R-swap
            pcm_q: collections.deque[bytes] = collections.deque()
            q_bytes = 0
            q_cond = threading.Condition()
            max_q_bytes = 132300  # ~0.75 sek med 44.1 kHz 16-bit stereo (176 400 B/s)
            flush_pending = threading.Event()

            def _flush_live_bridge() -> None:
                nonlocal q_bytes
                # Tøm kun intern 4-byte-justert ringbuffer i Python; les ALDRI fra FIFO-fd samtidig med OwnTone,
                # da konkurrerende read() på samme kjerne-pipe kan gi ujustert ramme eller få OwnTone til å stoppe!
                with q_cond:
                    pcm_q.clear()
                    q_bytes = 0
                    flush_pending.set()
                    q_cond.notify_all()

            self._bridge_flush_fn = _flush_live_bridge

            def _reader_loop() -> None:
                nonlocal q_bytes
                out_stream = proc.stdout
                if out_stream is None:
                    return
                rem = b""
                while not stop_ev.is_set():
                    try:
                        raw = out_stream.read(4096)
                    except OSError:
                        break
                    if not raw:
                        break
                    combined = rem + raw
                    aligned_n = (len(combined) // 4) * 4
                    rem = combined[aligned_n:]
                    if aligned_n <= 0:
                        continue
                    chunk = combined[:aligned_n]
                    with q_cond:
                        pcm_q.append(chunk)
                        q_bytes += aligned_n
                        # Hold latensen bundet hvis OwnTone ikke har åpnet FIFO-en ennå (kast kun eldste hele 4-byte frames)
                        while q_bytes > max_q_bytes and pcm_q:
                            dropped = pcm_q.popleft()
                            q_bytes -= len(dropped)
                        q_cond.notify()
                with q_cond:
                    q_cond.notify_all()

            def _writer_loop() -> None:
                nonlocal q_bytes
                pending = bytearray()
                while not stop_ev.is_set():
                    if flush_pending.is_set():
                        flush_pending.clear()
                        pending.clear()
                    if not pending:
                        with q_cond:
                            while not pcm_q and not stop_ev.is_set() and proc.poll() is None:
                                q_cond.wait(timeout=0.15)
                            while pcm_q and len(pending) < 16384:
                                nxt = pcm_q.popleft()
                                q_bytes -= len(nxt)
                                pending.extend(nxt)
                        if not pending:
                            if proc.poll() is not None:
                                break
                            continue

                    # Skriv kun 4-byte-justerte blokker til FIFO så 16-bit stereo L/R aldri kommer ut av fase
                    try:
                        _, writable, _ = select.select([], [fd], [], 0.2)
                    except (OSError, ValueError):
                        break
                    if not writable:
                        continue

                    aligned_send = (len(pending) // 4) * 4
                    if aligned_send <= 0:
                        continue
                    try:
                        written = os.write(fd, memoryview(pending)[:aligned_send])
                        if written > 0:
                            del pending[:written]
                    except BlockingIOError:
                        continue
                    except OSError:
                        break

            reader_t = threading.Thread(target=_reader_loop, name="midio-airplay-bridge-rx", daemon=True)
            writer_t = threading.Thread(target=_writer_loop, name="midio-airplay-bridge-tx", daemon=True)
            self._bridge_thread = writer_t
            reader_t.start()
            writer_t.start()
            return True

    def flush_inbound_pipe_feeder(self) -> None:
        with self._bridge_lock:
            fn = self._bridge_flush_fn
        if fn is not None:
            try:
                fn()
            except Exception:
                pass

    def _stop_inbound_pipe_feeder_locked(self) -> None:
        self._bridge_stop.set()
        self._bridge_flush_fn = None
        if self._bridge_proc is not None:
            if self._bridge_proc.poll() is None:
                try:
                    self._bridge_proc.terminate()
                    self._bridge_proc.wait(timeout=0.8)
                except (OSError, subprocess.SubprocessError):
                    try:
                        self._bridge_proc.kill()
                    except OSError:
                        pass
            self._bridge_proc = None
        if self._bridge_fd >= 0:
            try:
                while True:
                    if not os.read(self._bridge_fd, 65536):
                        break
            except (BlockingIOError, OSError):
                pass
            try:
                os.close(self._bridge_fd)
            except OSError:
                pass
            self._bridge_fd = -1
        self._bridge_thread = None

    def stop_inbound_pipe_feeder(self) -> None:
        with self._bridge_lock:
            self._stop_inbound_pipe_feeder_locked()

    def has_selected_bluetooth_speakers(self) -> bool:
        with self._bt_lock:
            return any(bool(v.get("selected")) for v in self._bt_speakers.values())

    def _refresh_bt_conn_cache(self, force: bool = False) -> dict[str, bool]:
        now = time.monotonic()
        with self._bt_lock:
            if not force and (now - self._bt_conn_cache_ts) < 3.5 and self._bt_conn_cache:
                return dict(self._bt_conn_cache)
            macs = list(self._bt_speakers.keys())

        fresh: dict[str, bool] = {}
        if macs and shutil.which("bluetoothctl"):
            for mac in macs:
                info = self._run_capture(["bluetoothctl", "info", mac], timeout=2.5)
                fresh[mac] = "Connected: yes" in info
        with self._bt_lock:
            self._bt_conn_cache = fresh
            self._bt_conn_cache_ts = now
            # Hvis en tidligere valgt Bluetooth-høyttaler har slått seg fysisk av, marker den som av
            changed = False
            for mac, entry in self._bt_speakers.items():
                if entry.get("selected") and not fresh.get(mac, False):
                    entry["selected"] = False
                    changed = True
            if changed:
                self._save_bt_speakers_locked()
        if changed:
            self._sync_pipewire_output_routing()
        return fresh

    def list_bluetooth_speakers(self) -> list[dict[str, Any]]:
        conn_map = self._refresh_bt_conn_cache(force=False)
        with self._bt_lock:
            items = [dict(v) for v in self._bt_speakers.values()]
        result: list[dict[str, Any]] = []
        for it in items:
            mac = it["mac"]
            result.append({
                "id": self.mac_to_speaker_id(mac),
                "mac": mac,
                "name": it["name"],
                "type": "Bluetooth",
                "selected": bool(it.get("selected", False)),
                "connected": bool(conn_map.get(mac, False)),
                "volume": max(0, min(100, int(it.get("volume", 60)))),
                "requires_auth": False,
                "linked_room_id": str(it.get("linked_room_id") or ""),
                "linked_room_name": str(it.get("linked_room_name") or ""),
            })
        result.sort(key=lambda x: (not x["selected"], x["name"].lower()))
        return result

    def _resolve_bt_classic_name(self, mac: str) -> str:
        """Henter klassisk BR/EDR-enhetsnavn via Remote Name Request (f.eks. 'AMADEUS GIGA') når EIR mangler."""
        if not shutil.which("hcitool"):
            return ""
        out = self._run_capture(["hcitool", "name", mac], timeout=4.5).strip()
        if out and not out.lower().startswith("can't") and not out.lower().startswith("device is not"):
            return out[:80]
        return ""

    def _run_pty_bredr_discovery(self, duration_sec: int = 8) -> None:
        """Kjører ekte interaktiv BR/EDR-oppdagelse i bluetoothctl via PTY (registrerer enheter i bluetoothd uten BLE-støy)."""
        dur = max(4, min(14, int(duration_sec)))
        master_fd, slave_fd = -1, -1
        proc: subprocess.Popen[bytes] | None = None
        try:
            master_fd, slave_fd = pty.openpty()
            proc = subprocess.Popen(
                ["bluetoothctl"],
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                close_fds=True,
            )
            os.close(slave_fd)
            slave_fd = -1
            fcntl.fcntl(master_fd, fcntl.F_SETFL, os.O_NONBLOCK)

            def _pty_send(cmd_line: str, wait_s: float) -> None:
                try:
                    os.write(master_fd, (cmd_line + "\n").encode("utf-8"))
                except OSError:
                    return
                deadline = time.monotonic() + wait_s
                while time.monotonic() < deadline:
                    time.sleep(0.15)
                    try:
                        os.read(master_fd, 4096)
                    except (BlockingIOError, OSError):
                        pass

            time.sleep(0.45)
            _pty_send("scan.transport bredr", 0.5)
            _pty_send("scan on", float(dur))
            _pty_send("scan off", 0.45)
            _pty_send("quit", 0.2)
        except OSError as exc:
            logger.debug("PTY bluetoothctl BR/EDR-skann feilet: %s", exc)
        finally:
            if slave_fd >= 0:
                try:
                    os.close(slave_fd)
                except OSError:
                    pass
            if master_fd >= 0:
                try:
                    os.close(master_fd)
                except OSError:
                    pass
            if proc is not None:
                try:
                    proc.wait(timeout=2.0)
                except subprocess.SubprocessError:
                    try:
                        proc.kill()
                    except OSError:
                        pass

    def _run_btmgmt_streamed(self, args: list[str], done_markers: tuple[str, ...], max_sec: float = 15.0) -> str:
        """Kjører 'sudo -n /usr/bin/btmgmt ...' og sender 'quit' ved fullført hendelse (håndterer Debian sudo use_pty trygt)."""
        if not Path("/usr/bin/btmgmt").is_file():
            return ""
        cmd = ["sudo", "-n", "/usr/bin/btmgmt", *args]
        proc: subprocess.Popen[str] | None = None
        lines: list[str] = []
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )

            def _send_quit() -> None:
                if proc and proc.poll() is None and proc.stdin:
                    try:
                        proc.stdin.write("quit\n")
                        proc.stdin.flush()
                    except OSError:
                        pass

            guard = threading.Timer(max_sec, _send_quit)
            guard.daemon = True
            guard.start()
            try:
                if proc.stdout:
                    for raw_ln in proc.stdout:
                        clean_ln = raw_ln.rstrip("\r\n")
                        lines.append(clean_ln)
                        if any(mk in clean_ln for mk in done_markers):
                            _send_quit()
                            break
            finally:
                guard.cancel()

            try:
                proc.wait(timeout=2.5)
            except subprocess.SubprocessError:
                try:
                    proc.kill()
                except OSError:
                    pass
        except OSError:
            return ""
        return "\n".join(lines)

    def _parse_btmgmt_find_output(self, mgmt_out: str) -> dict[str, str]:
        """Parser kjernebasert 'btmgmt find -b' (BR/EDR-only MGMT discovery + confirm_name)."""
        discovered: dict[str, str] = {}
        cur_mac = ""
        for raw_line in mgmt_out.splitlines():
            m_dev = re.search(r"dev_found:\s+(([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2})\s+type\s+BR/EDR", raw_line)
            if m_dev:
                cur_mac = m_dev.group(1).upper()
                discovered.setdefault(cur_mac, "")
                continue
            if cur_mac:
                m_name = re.match(r"^\s*name\s+(.+?)\s*$", raw_line)
                if m_name:
                    val = m_name.group(1).strip()
                    if val:
                        discovered[cur_mac] = val[:80]
        return discovered

    def _load_recent_bt_cache(self) -> dict[str, str]:
        cache_f = self.state_dir / "bt_recent_discovered.json"
        if not cache_f.is_file():
            return {}
        try:
            data = json.loads(cache_f.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k).upper(): str(v)[:80] for k, v in data.items() if MAC_RE.match(str(k))}
        except (OSError, ValueError):
            pass
        return {}

    def _save_recent_bt_cache(self, entries: dict[str, str]) -> None:
        cache_f = self.state_dir / "bt_recent_discovered.json"
        try:
            merged = self._load_recent_bt_cache()
            for k, v in entries.items():
                if MAC_RE.match(k) and v:
                    merged[k.upper()] = v[:80]
            cache_f.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def scan_bluetooth_speakers(self, duration_sec: int = 8) -> list[dict[str, Any]]:
        if not shutil.which("bluetoothctl"):
            return []
        dur = max(5, min(14, int(duration_sec)))
        if Path("/usr/sbin/rfkill").is_file():
            self._run_quiet(["sudo", "-n", "/usr/sbin/rfkill", "unblock", "bluetooth"])
        self._run_quiet(["bluetoothctl", "power", "on"])

        # Selvreparasjon hvis RPi 3 BCM43438 HCI-kontrolleren skulle henge i en avbrutt INQUIRY-tilstand
        if shutil.which("hciconfig"):
            hci_state = self._run_capture(["hciconfig", "hci0"], timeout=2.5)
            if "INQUIRY" in hci_state and Path("/usr/bin/hciconfig").is_file():
                self._run_quiet(["sudo", "-n", "/usr/bin/hciconfig", "hci0", "reset"], timeout=4.0)
                time.sleep(0.5)

        # 1. Primærmetode: Offisiell Linux-kjerne MGMT BR/EDR-only discovery ('btmgmt find -b').
        #    Fullfører på ~10.3s med null etterlatte prosesser under sudo use_pty og null BLE-støy!
        mgmt_names: dict[str, str] = {}
        used_btmgmt = False
        if Path("/usr/bin/btmgmt").is_file():
            mgmt_out = self._run_btmgmt_streamed(
                ["find", "-b"],
                done_markers=("discovering off", "Unable to start", "Failed"),
                max_sec=14.5,
            )
            if "Discovery started" in mgmt_out or "dev_found:" in mgmt_out:
                used_btmgmt = True
                mgmt_names = self._parse_btmgmt_find_output(mgmt_out)
                if mgmt_names:
                    self._save_recent_bt_cache(mgmt_names)

        # 2. Fallback dersom sudo btmgmt ikke er tilgjengelig: PTY-styrt bluetoothctl BR/EDR-skann
        if not used_btmgmt:
            self._run_pty_bredr_discovery(duration_sec=max(10, dur))

        # 3. Sjekk også nylig sette BR/EDR-høyttalere som er slått på (svarer på Page Scan) selv om paringslampen sluttet å blinke!
        recent_cache = self._load_recent_bt_cache()
        for r_mac, r_cached_name in recent_cache.items():
            if r_mac not in mgmt_names:
                live_name = self._resolve_bt_classic_name(r_mac)
                if live_name:
                    mgmt_names[r_mac] = live_name

        with self._bt_lock:
            existing_macs = set(self._bt_speakers.keys())

        devs_cmd = ["bluetoothctl", "devices", "Paired"] if used_btmgmt else ["bluetoothctl", "devices"]
        raw_devs = self._run_capture(devs_cmd, timeout=3.0)
        found_by_mac: dict[str, dict[str, Any]] = {}
        raw_mac_like = re.compile(r"^([0-9A-Fa-f]{2}[-:]){5}[0-9A-Fa-f]{2}$")

        for line in raw_devs.splitlines():
            parts = line.strip().split(" ", 2)
            if len(parts) < 3 or parts[0] != "Device" or not MAC_RE.match(parts[1]):
                continue
            mac = parts[1].upper()
            name = mgmt_names.get(mac) or parts[2].strip()
            info = self._run_capture(["bluetoothctl", "info", mac], timeout=2.5)
            low_info = info.lower()
            is_random_ble = "(random)" in low_info.splitlines()[0] if low_info else False

            # Sjekk Bluetooth Major Device Class 0x0400 (Audio/Video) i tillegg til UUID og Icon
            has_av_class = False
            m_cls = re.search(r"class:\s*0x([0-9a-f]{4,8})", low_info)
            if m_cls:
                try:
                    cls_val = int(m_cls.group(1), 16)
                    has_av_class = (cls_val & 0x1F00) == 0x0400 or bool(cls_val & 0x200000)
                except ValueError:
                    has_av_class = False

            has_audio_sink = "0000110b-" in low_info or "audio sink" in low_info
            has_audio_source = "0000110a-" in low_info or "audio source" in low_info
            has_audio_icon = any(ic in low_info for ic in ("icon: audio-", "icon: multimedia-"))
            is_audio_candidate = bool(has_audio_sink or has_audio_icon or has_av_class or mac in mgmt_names)
            paired = "paired: yes" in low_info
            connected = "connected: yes" in low_info

            # Hopp over rene telefoner/PC-er (kun Audio Source uten Audio Sink) og tilfeldige BLE-beacons
            if has_audio_source and not has_audio_sink:
                continue
            if is_random_ble and not (has_audio_sink or has_audio_icon):
                continue
            if raw_mac_like.match(name) and not is_audio_candidate:
                continue

            if raw_mac_like.match(name) and not is_random_ble:
                r_name = self._resolve_bt_classic_name(mac)
                if r_name:
                    name = r_name

            found_by_mac[mac] = {
                "mac": mac,
                "speaker_id": self.mac_to_speaker_id(mac),
                "name": name,
                "is_audio_sink": is_audio_candidate,
                "paired": paired,
                "connected": connected,
                "already_added": mac in existing_macs,
            }

        # Legg til alle BR/EDR-enheter funnet av 'btmgmt find -b' (f.eks. AMADEUS GIGA før første D-Bus-paring)
        for mmac, mname in mgmt_names.items():
            if mmac not in found_by_mac:
                final_name = mname or self._resolve_bt_classic_name(mmac) or mmac
                found_by_mac[mmac] = {
                    "mac": mmac,
                    "speaker_id": self.mac_to_speaker_id(mmac),
                    "name": final_name,
                    "is_audio_sink": True,
                    "paired": mmac in existing_macs,
                    "connected": False,
                    "already_added": mmac in existing_macs,
                }

        found = list(found_by_mac.values())
        found.sort(key=lambda d: (not d["is_audio_sink"], d["already_added"], d["name"].lower()))
        return found

    def _connect_bt_sink_with_pipewire_wait(self, mac: str) -> bool:
        info = self._run_capture(["bluetoothctl", "info", mac], timeout=2.5)
        if "Connected: yes" not in info:
            self._run_capture(["bluetoothctl", "--timeout", "12", "connect", mac], timeout=14.0)
            info = self._run_capture(["bluetoothctl", "info", mac], timeout=2.5)
            if "Connected: yes" not in info:
                # Prøv direkte tilkobling mot A2DP Audio Sink-profilen
                self._run_capture(
                    ["bluetoothctl", "--timeout", "10", "connect", mac, "0000110b-0000-1000-8000-00805f9b34fb"],
                    timeout=12.0,
                )
                info = self._run_capture(["bluetoothctl", "info", mac], timeout=2.5)
                if "Connected: yes" not in info:
                    return False

        # Vent inntil 3.5s på at WirePlumber registrerer bluez_output-noden i PipeWire
        for _ in range(14):
            if self._find_bt_pipewire_sink(mac) is not None:
                return True
            time.sleep(0.25)
        return True

    def pair_bluetooth_speaker(
        self,
        mac: str,
        name: str = "",
        linked_room_id: str = "",
        linked_room_name: str = "",
    ) -> tuple[bool, str]:
        clean_mac = (mac or "").strip().upper()
        if not MAC_RE.match(clean_mac):
            return False, "Ugyldig Bluetooth MAC-adresse."
        if not shutil.which("bluetoothctl"):
            return False, "Bluetooth-verktøy er ikke tilgjengelig på enheten."

        if Path("/usr/sbin/rfkill").is_file():
            self._run_quiet(["sudo", "-n", "/usr/sbin/rfkill", "unblock", "bluetooth"])
        self._run_quiet(["bluetoothctl", "power", "on"])
        self._run_quiet(["bluetoothctl", "pairable", "on"])

        temp_agent: subprocess.Popen[bytes] | None = None
        pin_file = self.run_dir / "bt_legacy_pins.conf"
        if self._bt_agent_proc is None and shutil.which("bt-agent"):
            try:
                pin_file.write_text("* 0000\n", encoding="utf-8")
                os.chmod(pin_file, 0o600)
                temp_agent = subprocess.Popen(
                    ["bt-agent", "--capability=NoInputNoOutput", "--pin", str(pin_file)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError:
                temp_agent = None

        try:
            info = self._run_capture(["bluetoothctl", "info", clean_mac], timeout=3.0)
            if "Paired: yes" not in info and Path("/usr/bin/btmgmt").is_file():
                # Direkte kjerne-MGMT BR/EDR-paring (-c 3 = NoInputNoOutput, -t 0 = BR/EDR) registrerer også noden i bluetoothd!
                self._run_btmgmt_streamed(
                    ["pair", "-c", "3", "-t", "0", clean_mac],
                    done_markers=("Paired with", "Pairing failed", "Already Paired", "status 0x"),
                    max_sec=16.0,
                )
                time.sleep(0.6)
                info = self._run_capture(["bluetoothctl", "info", clean_mac], timeout=3.0)

            if not info or "not available" in info.lower():
                self._run_pty_bredr_discovery(duration_sec=11)
                info = self._run_capture(["bluetoothctl", "info", clean_mac], timeout=3.0)

            if "Paired: yes" not in info:
                self._run_capture(
                    ["bluetoothctl", "--agent", "NoInputNoOutput", "--timeout", "15", "pair", clean_mac],
                    timeout=17.0,
                )
            self._run_quiet(["bluetoothctl", "trust", clean_mac])

            connected_ok = self._connect_bt_sink_with_pipewire_wait(clean_mac)
            info_after = self._run_capture(["bluetoothctl", "info", clean_mac], timeout=3.0)
            if not connected_ok and "Paired: yes" not in info_after:
                return False, "Kunne ikke pare Bluetooth-høyttaleren. Sett høyttaleren i paringsmodus og prøv igjen."

            raw_mac_like = re.compile(r"^([0-9A-Fa-f]{2}[-:]){5}[0-9A-Fa-f]{2}$")
            resolved_name = (name or "").strip()
            if not resolved_name or raw_mac_like.match(resolved_name):
                m_name = re.search(r"^\s*Name:\s*(.+)$", info_after, re.MULTILINE)
                m_alias = re.search(r"^\s*Alias:\s*(.+)$", info_after, re.MULTILINE)
                cand = (m_name.group(1).strip() if m_name else "") or (m_alias.group(1).strip() if m_alias else "")
                if cand and not raw_mac_like.match(cand):
                    resolved_name = cand
                else:
                    classic_name = self._resolve_bt_classic_name(clean_mac)
                    resolved_name = classic_name or cand or clean_mac

            with self._bt_lock:
                prev = self._bt_speakers.get(clean_mac, {})
                self._bt_speakers[clean_mac] = {
                    "mac": clean_mac,
                    "name": resolved_name[:80],
                    "selected": bool(connected_ok),
                    "volume": int(prev.get("volume", 60)),
                    "linked_room_id": (linked_room_id if linked_room_id else str(prev.get("linked_room_id") or ""))[:80],
                    "linked_room_name": (linked_room_name if linked_room_name else str(prev.get("linked_room_name") or ""))[:80],
                }
                self._bt_conn_cache[clean_mac] = bool(connected_ok)
                self._bt_conn_cache_ts = time.monotonic()
                self._save_bt_speakers_locked()

            self._sync_pipewire_output_routing()
            if not connected_ok:
                return False, f"Høyttaleren «{resolved_name}» ble paret, men svarte ikke på lydtilkobling ennå."
            return True, resolved_name
        finally:
            if temp_agent is not None and temp_agent.poll() is None:
                try:
                    temp_agent.terminate()
                except OSError:
                    pass
            if self._bt_pairing_until <= time.time():
                self._run_quiet(["bluetoothctl", "pairable", "off"])

    def set_bluetooth_speaker_state(
        self,
        speaker_id: str,
        selected: bool | None = None,
        volume: int | None = None,
        linked_room_id: str | None = None,
        linked_room_name: str | None = None,
    ) -> tuple[bool, str]:
        mac = self.speaker_id_to_mac(speaker_id)
        if not mac:
            return False, "Ugyldig Bluetooth-høyttaler-ID."

        with self._bt_lock:
            entry = self._bt_speakers.get(mac)
            if not entry:
                return False, "Fant ikke Bluetooth-høyttaleren."
            sp_name = entry["name"]
            if linked_room_id is not None:
                entry["linked_room_id"] = str(linked_room_id).strip()[:80]
            if linked_room_name is not None:
                entry["linked_room_name"] = str(linked_room_name).strip()[:80]
            if volume is not None:
                entry["volume"] = max(0, min(100, int(volume)))
            self._save_bt_speakers_locked()

        if selected is True:
            ok_conn = self._connect_bt_sink_with_pipewire_wait(mac)
            with self._bt_lock:
                if mac in self._bt_speakers:
                    self._bt_speakers[mac]["selected"] = bool(ok_conn)
                    self._bt_conn_cache[mac] = bool(ok_conn)
                    self._bt_conn_cache_ts = time.monotonic()
                    self._save_bt_speakers_locked()
            self._sync_pipewire_output_routing()
            if not ok_conn:
                return False, f"Kunne ikke koble til «{sp_name}» (sjekk at Bluetooth-høyttaleren er slått på)."
            return True, ""

        if selected is False:
            with self._bt_lock:
                if mac in self._bt_speakers:
                    self._bt_speakers[mac]["selected"] = False
                    self._save_bt_speakers_locked()
            self._sync_pipewire_output_routing()
            return True, ""

        if volume is not None:
            pw_sink = self._find_bt_pipewire_sink(mac)
            if pw_sink is not None and shutil.which("wpctl"):
                vol_clamped = max(0, min(100, int(volume)))
                self._run_quiet(["wpctl", "set-volume", str(pw_sink["id"]), f"{vol_clamped / 100.0:.2f}"])
        return True, ""

    def sync_bluetooth_for_airplay_room(
        self,
        room_id: str,
        room_name: str,
        room_selected: bool,
        room_volume: int | None = None,
    ) -> bool:
        """Aktiverer eller deaktiverer automatisk Bluetooth-høyttalere som er knyttet til et AirPlay-rom."""
        rid = (room_id or "").strip()
        rname = (room_name or "").strip().lower()
        with self._bt_lock:
            matching_macs = [
                mac
                for mac, entry in self._bt_speakers.items()
                if (rid and entry.get("linked_room_id") == rid)
                or (rname and str(entry.get("linked_room_name") or "").strip().lower() == rname)
            ]
        if not matching_macs:
            return False

        changed = False
        for mac in matching_macs:
            sid = self.mac_to_speaker_id(mac)
            ok, _ = self.set_bluetooth_speaker_state(
                sid,
                selected=room_selected,
                volume=room_volume if (room_selected and room_volume is not None) else None,
            )
            if ok or not room_selected:
                changed = True
        return changed

    def apply_bluetooth_room_preset(
        self,
        preset_speakers: list[dict[str, Any]],
        active_airplay_speakers: list[dict[str, Any]],
    ) -> None:
        by_id = {str(p.get("speaker_id") or ""): p for p in preset_speakers if isinstance(p, dict)}
        by_name = {str(p.get("name") or "").strip().lower(): p for p in preset_speakers if isinstance(p, dict)}
        active_room_ids = {str(s.get("id") or "") for s in active_airplay_speakers if s.get("selected") and s.get("type") == "AirPlay 2"}
        active_room_names = {str(s.get("name") or "").strip().lower() for s in active_airplay_speakers if s.get("selected") and s.get("type") == "AirPlay 2"}

        with self._bt_lock:
            bt_snapshot = [dict(v) for v in self._bt_speakers.values()]

        for entry in bt_snapshot:
            mac = entry["mac"]
            sid = self.mac_to_speaker_id(mac)
            direct_match = by_id.get(sid) or by_name.get(entry["name"].strip().lower())
            room_linked = (
                bool(entry.get("linked_room_id")) and entry["linked_room_id"] in active_room_ids
            ) or (
                bool(entry.get("linked_room_name")) and entry["linked_room_name"].strip().lower() in active_room_names
            )
            if direct_match is not None:
                vol = max(0, min(100, int(direct_match.get("volume", entry["volume"]))))
                self.set_bluetooth_speaker_state(sid, selected=True, volume=vol)
            elif room_linked:
                self.set_bluetooth_speaker_state(sid, selected=True)
            elif entry.get("selected"):
                self.set_bluetooth_speaker_state(sid, selected=False)

    def remove_bluetooth_speaker(self, speaker_id_or_mac: str) -> bool:
        mac = self.speaker_id_to_mac(speaker_id_or_mac)
        if not mac:
            return False
        with self._bt_lock:
            existed = mac in self._bt_speakers
            self._bt_speakers.pop(mac, None)
            self._bt_conn_cache.pop(mac, None)
            self._save_bt_speakers_locked()
        if shutil.which("bluetoothctl"):
            self._run_quiet(["bluetoothctl", "disconnect", mac])
            self._run_quiet(["bluetoothctl", "remove", mac])
        self._sync_pipewire_output_routing()
        return existed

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

            with self._bt_lock:
                outbound_macs = set(self._bt_speakers.keys())

            is_active = False
            active_tp = ""
            for tp in transport_paths:
                m_dev = re.search(r"/dev_([0-9A-Fa-f_]{17})(?:/|$)", tp)
                if m_dev:
                    tp_mac = m_dev.group(1).replace("_", ":").upper()
                    if tp_mac in outbound_macs:
                        # Dette er vår egen utgående lydstrøm til en Bluetooth-høyttaler – ikke en innkommende telefon/TV!
                        continue
                state_out = self._run_capture([
                    "busctl", "--system", "get-property", "org.bluez", tp,
                    "org.bluez.MediaTransport1", "State",
                ])
                if '"active"' in state_out:
                    is_active = True
                    active_tp = tp
                    break

            if is_active:
                if not self._bt_streaming_active and active_tp:
                    # Løft ny innkommende Bluetooth-kilde (f.eks. TCL Google TV / Android) opp fra BlueZ sin
                    # standard 50 % (Volume=64 -> PipeWire kubisk 0.128 = -18 dB demping!) til 100 % unity-gain.
                    self._run_quiet([
                        "busctl", "--system", "set-property", "org.bluez", active_tp,
                        "org.bluez.MediaTransport1", "Volume", "q", "127",
                    ])
                    try:
                        pw_raw = self._run_capture(["pw-dump"])
                        if pw_raw:
                            for obj in json.loads(pw_raw):
                                props = (obj.get("info") or {}).get("props") or {}
                                if str(props.get("node.name") or "").startswith("bluez_input."):
                                    nid = obj.get("id")
                                    if nid is not None:
                                        self._run_quiet([
                                            "pw-cli", "set-param", str(nid), "Props",
                                            "{ volume: 1.0, channelVolumes: [ 1.0, 1.0 ], mute: false }",
                                        ])
                    except Exception:
                        pass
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
        current: dict[str, str] = {"title": "", "artist": "", "album": "", "user_agent": ""}
        last_airplay_db: float | None = None
        last_vol_push_ts = 0.0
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
                                if code == "snua":
                                    current["user_agent"] = raw.decode("utf-8", errors="replace").strip()[:120]
                                elif code == "minm":
                                    new_title = raw.decode("utf-8", errors="replace")
                                    if new_title != current.get("title", ""):
                                        current["album"] = ""
                                        current["artwork"] = ""
                                    current["title"] = new_title
                                elif code == "asar":
                                    current["artist"] = raw.decode("utf-8", errors="replace")
                                elif code == "asal":
                                    current["album"] = raw.decode("utf-8", errors="replace")
                                elif code == "PICT" and 16 < len(raw) < 4_000_000:
                                    art_file = self.artwork_dir / "airplay_cover.bin"
                                    tmp_art = self.artwork_dir / ".airplay_cover.bin.tmp"
                                    tmp_art.write_bytes(raw)
                                    tmp_art.replace(art_file)
                                    art_hash = hashlib.sha256(raw).hexdigest()[:16]
                                    current["artwork"] = f"airplay_cover.bin?h={art_hash}"
                                elif code in {"abeg", "pbeg"}:
                                    last_airplay_db = None
                                    self.on_external_metadata("airplay", {"_event": "start", **current})
                                elif code == "prsm":
                                    self.on_external_metadata("airplay", {"_event": "start", **current})
                                elif code == "pend":
                                    last_airplay_db = None
                                    current["user_agent"] = ""
                                elif code == "pvol" and raw:
                                    try:
                                        ap_db = float(raw.decode("ascii", errors="ignore").split(",")[0].strip())
                                        now_ts = time.monotonic()
                                        if ap_db <= -140.0:
                                            last_airplay_db = -30.0
                                            self.on_external_metadata("airplay", {"_event": "volume_delta", "mute": "1"})
                                        elif -30.5 <= ap_db <= 0.5:
                                            if last_airplay_db is None:
                                                last_airplay_db = ap_db
                                            elif (now_ts - last_vol_push_ts) >= 0.22:
                                                delta_pct = int(round(((ap_db - last_airplay_db) / 30.0) * 100.0))
                                                if abs(delta_pct) >= 2:
                                                    last_airplay_db = ap_db
                                                    last_vol_push_ts = now_ts
                                                    self.on_external_metadata(
                                                        "airplay",
                                                        {"_event": "volume_delta", "delta": str(delta_pct)},
                                                    )
                                    except (ValueError, IndexError):
                                        pass
                                if code in {"minm", "asar", "asal", "PICT", "snua"}:
                                    try:
                                        self.on_external_metadata("airplay", dict(current))
                                    except Exception as exc:
                                        logger.warning("AirPlay metadata-callback feilet: %s", exc)
                            buf = ""
            except Exception as exc:
                logger.debug("shairport-meta lesefeil: %s", exc)
                time.sleep(1.5)

    @staticmethod
    def _run_quiet(cmd: list[str], timeout: float = 4.0) -> bool:
        try:
            res = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            )
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    @staticmethod
    def _run_capture(cmd: list[str], timeout: float = 4.0) -> str:
        try:
            res = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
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
        self.stop_inbound_pipe_feeder()
        self._stop_owntone_sync_reader()
        with self._bt_lock:
            self._stop_bt_loopbacks_locked()
        self.eq.stop_all_pipewire_filters()
        self.mpv.shutdown()
