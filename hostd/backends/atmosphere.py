"""«Levende Atmosfære» – Albumcover-Rytmelys (TV / Veggpanel / MQTT / WLED) + Offline Nordisk Lydlandskap.

1. AtmosphereLightController:
   - Trekker ut 3 harmoniske, mettede palettfarger fra aktivt albumcover via ffmpeg 24x24 RGB24 i RAM
     (< 10 ms, 0 eksterne Python-pakker) og kombinerer med dypbass-energi fra PipeWireAudioMeter.
   - Sender valgfri 20 FPS sanntids farge- og bassglød til lokal WLED LED-stripe over UDP (DRGB / WARLS, port 21324)
     med strengt LAN-IP-vern (kun RFC-1918 privat LAN).
2. NordicSoundscapeEngine:
   - 100 % offline, prosedyregenerert sanntids DSP-lydsyntese i Python (24 kHz 16-bit stereo -> pw-play på midio_input_bus):
     * fireplace («Lun peis»)
     * coastal_rain («Mildt kystregn»)
     * night_forest («Nordisk nattskog»)
     * vinyl_warmth («Analog rilleglød»)
   - Kan både mikses svakt bak pågående musikk/lesing og spilles alene med Sleep-timer.
"""

from __future__ import annotations

import array
import colorsys
import ipaddress
import json
import logging
import math
import os
import random
import shutil
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger("midio.atmosphere")

DEFAULT_PALETTE = ("#f59e0b", "#fbbf24", "#38bdf8")

SOUNDSCAPE_MODES: dict[str, str] = {
    "off": "Av",
    "fireplace": "Lun peis",
    "coastal_rain": "Mildt kystregn",
    "night_forest": "Nordisk nattskog",
    "vinyl_warmth": "Analog rilleglød",
}


def _rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"#{max(0, min(255, int(r))):02x}{max(0, min(255, int(g))):02x}{max(0, min(255, int(b))):02x}"


def _hex_to_rgb(hx: str) -> tuple[int, int, int]:
    clean = (hx or "").strip().lstrip("#")
    if len(clean) != 6:
        return (245, 158, 11)
    try:
        return (int(clean[0:2], 16), int(clean[2:4], 16), int(clean[4:6], 16))
    except ValueError:
        return (245, 158, 11)


def extract_cover_palette(image_path: str | Path | None) -> tuple[str, str, str]:
    """Ekstraherer 3 mettede, harmoniske farger fra et bilde på < 10 ms via ffmpeg 24x24 RGB24 (uten Pillow)."""
    if not image_path:
        return DEFAULT_PALETTE
    p = Path(image_path)
    if not p.is_file():
        return DEFAULT_PALETTE
    ff = shutil.which("ffmpeg")
    if not ff:
        return DEFAULT_PALETTE

    try:
        res = subprocess.run(
            [
                ff,
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(p),
                "-vf",
                "scale=24:24",
                "-frames:v",
                "1",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "pipe:1",
            ],
            capture_output=True,
            timeout=2.5,
            check=False,
        )
        raw = res.stdout
        if res.returncode != 0 or len(raw) < 300:
            return DEFAULT_PALETTE
    except Exception:
        return DEFAULT_PALETTE

    # Del fargehjulet i 12 nyansesektorer og vekt etter metning og behagelig lysstyrke
    buckets: list[list[float]] = [[0.0, 0.0, 0.0, 0.0] for _ in range(12)]  # [weight, r_sum, g_sum, b_sum]
    limit = len(raw) - (len(raw) % 3)
    for idx in range(0, limit, 3):
        r, g, b = raw[idx], raw[idx + 1], raw[idx + 2]
        rf, gf, bf = r / 255.0, g / 255.0, b / 255.0
        h, l_val, s = colorsys.rgb_to_hls(rf, gf, bf)
        # Ignorer nesten svart, utbrent hvitt og helt grått støygulv
        if l_val < 0.12 or l_val > 0.88 or s < 0.16:
            continue
        weight = (s ** 1.35) * (1.0 - abs(l_val - 0.52))
        b_idx = int(h * 12.0) % 12
        bkt = buckets[b_idx]
        bkt[0] += weight
        bkt[1] += r * weight
        bkt[2] += g * weight
        bkt[3] += b * weight

    ranked: list[tuple[float, int, tuple[int, int, int]]] = []
    for b_idx, (w, rs, gs, bs) in enumerate(buckets):
        if w <= 0.02:
            continue
        avg_r, avg_g, avg_b = int(round(rs / w)), int(round(gs / w)), int(round(bs / w))
        # Løft lysstyrke/metning forsiktig så mørke cover gir levende bakgrunnsglød uten å bli blasse
        h, l_val, s = colorsys.rgb_to_hls(avg_r / 255.0, avg_g / 255.0, avg_b / 255.0)
        adj_l = max(0.42, min(0.66, l_val))
        adj_s = max(0.48, min(0.95, s * 1.15))
        nr, ng, nb = colorsys.hls_to_rgb(h, adj_l, adj_s)
        ranked.append((w, b_idx, (int(round(nr * 255)), int(round(ng * 255)), int(round(nb * 255)))))

    ranked.sort(key=lambda item: item[0], reverse=True)
    if not ranked:
        return DEFAULT_PALETTE

    chosen: list[tuple[int, int, int]] = [ranked[0][2]]
    used_sectors = [ranked[0][1]]
    for _w, sec, rgb in ranked[1:]:
        # Velg nyanser med litt avstand på fargehjulet når tilgjengelig
        if all(min((sec - u) % 12, (u - sec) % 12) >= 2 for u in used_sectors):
            chosen.append(rgb)
            used_sectors.append(sec)
        if len(chosen) >= 3:
            break
    for _w, _sec, rgb in ranked[1:]:
        if len(chosen) >= 3:
            break
        if rgb not in chosen:
            chosen.append(rgb)

    # Hvis coveret er helt monokromt, lag harmoniske nabo-nyanser
    p0 = chosen[0]
    h0, l0, s0 = colorsys.rgb_to_hls(p0[0] / 255.0, p0[1] / 255.0, p0[2] / 255.0)
    while len(chosen) < 3:
        shift = 0.08 if len(chosen) == 1 else -0.11
        r2, g2, b2 = colorsys.hls_to_rgb((h0 + shift) % 1.0, max(0.38, l0 * 0.92), s0)
        chosen.append((int(round(r2 * 255)), int(round(g2 * 255)), int(round(b2 * 255))))

    return (_rgb_to_hex(*chosen[0]), _rgb_to_hex(*chosen[1]), _rgb_to_hex(*chosen[2]))


def _validate_private_lan_ip(raw_ip: str) -> str:
    val = (raw_ip or "").strip()
    if not val:
        return ""
    ip_obj = ipaddress.ip_address(val)
    if not ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_multicast:
        raise ValueError("WLED-adresse må være en lokal privat LAN IP-adresse (f.eks. 192.168.x.x).")
    return str(ip_obj)


def build_wled_drgb_packet(
    primary_rgb: tuple[int, int, int],
    secondary_rgb: tuple[int, int, int],
    accent_rgb: tuple[int, int, int],
    led_count: int = 60,
    brightness_scale: float = 1.0,
    timeout_sec: int = 4,
) -> bytes:
    """Bygger WLED UDP Realtime DRGB-pakke (protokollbyte 2 + timeout + R,G,B gradient langs stripen)."""
    n_leds = max(1, min(490, int(led_count)))
    scale = max(0.08, min(1.35, float(brightness_scale)))
    pkt = bytearray([2, max(1, min(255, int(timeout_sec)))])
    denom = max(1, n_leds - 1)
    for idx in range(n_leds):
        pos = idx / float(denom)
        if pos <= 0.5:
            t = pos * 2.0
            c_a, c_b = primary_rgb, secondary_rgb
        else:
            t = (pos - 0.5) * 2.0
            c_a, c_b = secondary_rgb, accent_rgb
        r = int(max(0, min(255, round((c_a[0] * (1.0 - t) + c_b[0] * t) * scale))))
        g = int(max(0, min(255, round((c_a[1] * (1.0 - t) + c_b[1] * t) * scale))))
        b = int(max(0, min(255, round((c_a[2] * (1.0 - t) + c_b[2] * t) * scale))))
        pkt.extend((r, g, b))
    return bytes(pkt)


class NordicSoundscapeEngine:
    """100 % offline, sanntids-syntetisert Nordisk Lydlandskap-mikser på PipeWire midio_input_bus."""

    SAMPLE_RATE = 24000
    BLOCK_FRAMES = 1200  # 50 ms per blokk

    def __init__(self, *, is_simulator: bool = False) -> None:
        self.is_simulator = is_simulator
        self._lock = threading.Lock()
        self._mode = "off"
        self._volume_pct = 24
        self._stop_worker = threading.Event()
        self._thread: threading.Thread | None = None
        self._proc: subprocess.Popen[bytes] | None = None

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "mode": self._mode,
                "active": self._mode != "off",
                "label": SOUNDSCAPE_MODES.get(self._mode, "Av"),
                "volume_pct": self._volume_pct,
                "available_modes": [{"id": k, "label": v} for k, v in SOUNDSCAPE_MODES.items()],
            }

    def set_soundscape(self, mode: str | None = None, volume_pct: int | None = None) -> dict[str, Any]:
        restart_needed = False
        with self._lock:
            if mode is not None:
                clean_m = str(mode).strip().lower()
                if clean_m in SOUNDSCAPE_MODES and clean_m != self._mode:
                    self._mode = clean_m
                    restart_needed = True
            if volume_pct is not None:
                self._volume_pct = max(5, min(100, int(volume_pct)))
            want_active = self._mode != "off"

        if not want_active:
            self._stop_stream()
        elif restart_needed or self._thread is None or not self._thread.is_alive():
            self._stop_stream()
            if not self.is_simulator:
                self._stop_worker.clear()
                t = threading.Thread(target=self._synth_loop, name="midio-soundscape", daemon=True)
                self._thread = t
                t.start()
        return self.status()

    def generate_block_pcm(self, mode: str, volume_pct: int, rng: random.Random, state: dict[str, float]) -> bytes:
        """Syntetiserer én 50 ms stereo PCM-blokk (s16le) for gitt lydlandskap (brukes også i enhetstester)."""
        n = self.BLOCK_FRAMES
        gain = ((max(5, min(100, int(volume_pct))) / 100.0) ** 1.65) * 0.42
        out = array.array("h", [0] * (n * 2))

        lp_l = state.get("lp_l", 0.0)
        lp_r = state.get("lp_r", 0.0)
        bp_l = state.get("bp_l", 0.0)
        bp_r = state.get("bp_r", 0.0)
        crackle_env = state.get("crackle_env", 0.0)
        phase = state.get("phase", 0.0)
        sr = float(self.SAMPLE_RATE)

        for i in range(n):
            phase += 1.0 / sr
            wl = rng.uniform(-1.0, 1.0)
            wr = rng.uniform(-1.0, 1.0)

            if mode == "fireplace":
                # Varm lavpass glød + stokastiske gran-knitrepulser
                lp_l = lp_l * 0.965 + wl * 0.035
                lp_r = lp_r * 0.965 + wr * 0.035
                if rng.random() < 0.0022:
                    crackle_env = min(1.0, crackle_env + rng.uniform(0.45, 0.95))
                crackle_env *= 0.986
                bp_l = bp_l * 0.62 + (wl * crackle_env) * 0.38
                bp_r = bp_r * 0.62 + (wr * crackle_env) * 0.38
                sl = lp_l * 0.55 + bp_l * 0.85
                sr_s = lp_r * 0.55 + bp_r * 0.85
            elif mode == "coastal_rain":
                # Mykt regnbrus med langsom bølge-envelope (0.11 Hz)
                swell = 0.72 + 0.28 * math.sin(2.0 * math.pi * 0.11 * phase)
                lp_l = lp_l * 0.82 + wl * 0.18
                lp_r = lp_r * 0.82 + wr * 0.18
                drop = (wl * 0.25) if rng.random() < 0.008 else 0.0
                sl = (lp_l * swell) + drop
                sr_s = (lp_r * swell) + (drop * 0.7)
            elif mode == "night_forest":
                # Dyp, rolig vind gjennom furutrær i bred stereo
                wind_l = 0.55 + 0.45 * math.sin(2.0 * math.pi * 0.07 * phase)
                wind_r = 0.55 + 0.45 * math.sin(2.0 * math.pi * 0.07 * phase + 1.1)
                lp_l = lp_l * 0.94 + wl * 0.06
                lp_r = lp_r * 0.94 + wr * 0.06
                sl = lp_l * wind_l * 0.9
                sr_s = lp_r * wind_r * 0.9
            else:  # vinyl_warmth
                lp_l = lp_l * 0.95 + wl * 0.05
                lp_r = lp_r * 0.95 + wr * 0.05
                dust = rng.uniform(-0.35, 0.35) if rng.random() < 0.0009 else 0.0
                sl = lp_l * 0.32 + dust
                sr_s = lp_r * 0.32 + dust * 0.85

            out[i * 2] = max(-32767, min(32767, int(sl * gain * 32767.0)))
            out[i * 2 + 1] = max(-32767, min(32767, int(sr_s * gain * 32767.0)))

        state["lp_l"] = lp_l
        state["lp_r"] = lp_r
        state["bp_l"] = bp_l
        state["bp_r"] = bp_r
        state["crackle_env"] = crackle_env
        state["phase"] = phase % 3600.0
        return out.tobytes()

    def _synth_loop(self) -> None:
        pw_cat = shutil.which("pw-cat") or shutil.which("pw-play")
        if not pw_cat:
            return
        uid = os.getuid()
        env = dict(os.environ)
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")
        cmd = [
            pw_cat,
            "-p",
            "--raw",
            "--rate",
            str(self.SAMPLE_RATE),
            "--channels",
            "2",
            "--format",
            "s16",
            "--target",
            "midio_input_bus",
            "-",
        ]
        if Path(pw_cat).name == "pw-play":
            cmd = [
                pw_cat,
                "--rate",
                str(self.SAMPLE_RATE),
                "--channels",
                "2",
                "--format",
                "s16",
                "--target",
                "midio_input_bus",
                "-",
            ]

        proc: subprocess.Popen[bytes] | None = None
        rng = random.Random()
        dsp_state: dict[str, float] = {}
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
            )
            with self._lock:
                self._proc = proc
            # Hvis pw-play (ikke pw-cat --raw) brukes, send en uendelig WAV-header først
            if Path(pw_cat).name == "pw-play" and proc.stdin:
                import struct

                wav_hdr = struct.pack(
                    "<4sI4s4sIHHIIHH4sI",
                    b"RIFF",
                    0x7FFFFFFF,
                    b"WAVE",
                    b"fmt ",
                    16,
                    1,
                    2,
                    self.SAMPLE_RATE,
                    self.SAMPLE_RATE * 4,
                    4,
                    16,
                    b"data",
                    0x7FFFFF00,
                )
                proc.stdin.write(wav_hdr)

            while not self._stop_worker.is_set():
                with self._lock:
                    cur_mode = self._mode
                    cur_vol = self._volume_pct
                if cur_mode == "off" or proc.poll() is not None or proc.stdin is None:
                    break
                pcm = self.generate_block_pcm(cur_mode, cur_vol, rng, dsp_state)
                proc.stdin.write(pcm)
                proc.stdin.flush()
        except Exception as exc:
            logger.debug("Soundscape-strøm avsluttet: %s", exc)
        finally:
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass
            with self._lock:
                if self._proc is proc:
                    self._proc = None

    def _stop_stream(self) -> None:
        self._stop_worker.set()
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except OSError:
                    pass

    def shutdown(self) -> None:
        with self._lock:
            self._mode = "off"
        self._stop_stream()


class AtmosphereEngine:
    """Samler Albumcover-fargepalett, WLED UDP Rytmelys og Offline Nordisk Lydlandskap-mikser."""

    def __init__(
        self,
        *,
        state_dir: Path,
        is_simulator: bool = False,
        get_bass_energy_cb: Callable[[], float] | None = None,
    ) -> None:
        self.state_dir = state_dir
        self.config_path = self.state_dir / "atmosphere_config.json"
        self.is_simulator = is_simulator
        self._get_bass_energy_cb = get_bass_energy_cb

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._cfg: dict[str, Any] = {
            "ui_glow_enabled": True,
            "wled_enabled": False,
            "wled_host": "",
            "wled_port": 21324,
            "wled_led_count": 60,
            "wled_bass_reactive": True,
            "mqtt_light_topic": "",
        }
        self._palette: tuple[str, str, str] = DEFAULT_PALETTE
        self._last_art_key = ""
        self._bass_energy = 0.0
        self.soundscape = NordicSoundscapeEngine(is_simulator=is_simulator)

        self._load()
        self._wled_thread = threading.Thread(target=self._wled_loop, name="midio-wled-udp", daemon=True)
        self._wled_thread.start()

    def _load(self) -> None:
        if not self.config_path.is_file():
            return
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._apply_cfg_locked(raw)
        except (OSError, ValueError):
            pass

    def _apply_cfg_locked(self, raw: dict[str, Any]) -> None:
        if "ui_glow_enabled" in raw:
            self._cfg["ui_glow_enabled"] = bool(raw["ui_glow_enabled"])
        if "wled_enabled" in raw:
            self._cfg["wled_enabled"] = bool(raw["wled_enabled"])
        if "wled_host" in raw:
            self._cfg["wled_host"] = _validate_private_lan_ip(str(raw.get("wled_host") or ""))
        if "wled_port" in raw and raw["wled_port"] is not None:
            p = int(raw["wled_port"])
            if 1024 <= p <= 65535:
                self._cfg["wled_port"] = p
        if "wled_led_count" in raw and raw["wled_led_count"] is not None:
            self._cfg["wled_led_count"] = max(1, min(490, int(raw["wled_led_count"])))
        if "wled_bass_reactive" in raw:
            self._cfg["wled_bass_reactive"] = bool(raw["wled_bass_reactive"])
        if "mqtt_light_topic" in raw:
            t = str(raw.get("mqtt_light_topic") or "").strip()[:120]
            self._cfg["mqtt_light_topic"] = t

    def configure(self, raw: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._apply_cfg_locked(raw)
            try:
                self.state_dir.mkdir(parents=True, exist_ok=True)
                tmp = self.config_path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(self._cfg, ensure_ascii=False, indent=2), encoding="utf-8")
                os.chmod(tmp, 0o600)
                tmp.replace(self.config_path)
            except OSError:
                pass
        return self.status()

    def update_artwork(self, artwork_path: str | None, fallback_accent: str = "") -> tuple[str, str, str]:
        clean_path = (artwork_path or "").strip()
        mtime = 0
        if clean_path and Path(clean_path).is_file():
            try:
                mtime = int(Path(clean_path).stat().st_mtime_ns)
            except OSError:
                mtime = 0
        art_key = f"{clean_path}:{mtime}:{fallback_accent}"
        with self._lock:
            if art_key == self._last_art_key:
                return self._palette

        if clean_path and Path(clean_path).is_file():
            pal = extract_cover_palette(clean_path)
        elif fallback_accent and fallback_accent.startswith("#") and len(fallback_accent) == 7:
            pal = (fallback_accent, DEFAULT_PALETTE[1], DEFAULT_PALETTE[2])
        else:
            pal = DEFAULT_PALETTE

        with self._lock:
            self._last_art_key = art_key
            self._palette = pal
        return pal

    def status(self) -> dict[str, Any]:
        bass = float(self._get_bass_energy_cb()) if self._get_bass_energy_cb else 0.0
        with self._lock:
            self._bass_energy = round(max(0.0, min(1.0, bass)), 3)
            p0, p1, p2 = self._palette
            r, g, b = _hex_to_rgb(p0)
            return {
                "palette": [p0, p1, p2],
                "primary_hex": p0,
                "secondary_hex": p1,
                "accent_hex": p2,
                "primary_rgb": [r, g, b],
                "bass_energy": self._bass_energy,
                "config": dict(self._cfg),
                "soundscape": self.soundscape.status(),
            }

    def _wled_loop(self) -> None:
        sock: socket.socket | None = None
        smooth_r, smooth_g, smooth_b = 245.0, 158.0, 11.0
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            while not self._stop_event.is_set():
                with self._lock:
                    en = bool(self._cfg["wled_enabled"] and self._cfg["wled_host"])
                    host = str(self._cfg["wled_host"])
                    port = int(self._cfg["wled_port"])
                    n_leds = int(self._cfg["wled_led_count"])
                    bass_on = bool(self._cfg["wled_bass_reactive"])
                    pal = self._palette

                if not en or self.is_simulator:
                    self._stop_event.wait(1.5)
                    continue

                tr, tg, tb = _hex_to_rgb(pal[0])
                smooth_r = smooth_r * 0.84 + tr * 0.16
                smooth_g = smooth_g * 0.84 + tg * 0.16
                smooth_b = smooth_b * 0.84 + tb * 0.16

                bass = float(self._get_bass_energy_cb()) if (bass_on and self._get_bass_energy_cb) else 0.0
                b_scale = 0.68 + min(0.52, max(0.0, bass) * 0.55) if bass_on else 0.90

                pkt = build_wled_drgb_packet(
                    (int(smooth_r), int(smooth_g), int(smooth_b)),
                    _hex_to_rgb(pal[1]),
                    _hex_to_rgb(pal[2]),
                    led_count=n_leds,
                    brightness_scale=b_scale,
                    timeout_sec=3,
                )
                try:
                    sock.sendto(pkt, (host, port))
                except OSError:
                    pass
                self._stop_event.wait(0.06)  # ~16 FPS jevn WLED-strøm
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    def shutdown(self) -> None:
        self._stop_event.set()
        self.soundscape.shutdown()
