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
import base64
import colorsys
import ipaddress
import json
import logging
import math
import os
import random
import re
import shutil
import socket
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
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

SOUNDSCAPE_PALETTES: dict[str, tuple[str, str, str]] = {
    "fireplace": ("#ea580c", "#f59e0b", "#dc2626"),
    "coastal_rain": ("#0284c7", "#38bdf8", "#0d9488"),
    "night_forest": ("#059669", "#10b981", "#d97706"),
    "vinyl_warmth": ("#d97706", "#f59e0b", "#b45309"),
}

MOOD_PRESETS: dict[str, dict[str, Any]] = {
    "off": {
        "label_nb": "Av",
        "label_en": "Off",
        "soundscape": "off",
        "ss_vol": None,
        "eq_preset": None,
        "loudness": None,
        "brightness_pct": None,
        "bass_reactive": False,
        "follow_album": True,
        "palette": DEFAULT_PALETTE,
    },
    "fireplace": {
        "label_nb": "Peiskveld",
        "label_en": "Fireside",
        "soundscape": "fireplace",
        "ss_vol": 26,
        "eq_preset": "warm",
        "loudness": True,
        "brightness_pct": 48,
        "bass_reactive": False,
        "follow_album": False,
        "palette": ("#ea580c", "#f59e0b", "#dc2626"),
    },
    "rain_calm": {
        "label_nb": "Regn & Ro",
        "label_en": "Rain & Calm",
        "soundscape": "coastal_rain",
        "ss_vol": 24,
        "eq_preset": "warm",
        "loudness": True,
        "brightness_pct": 38,
        "bass_reactive": False,
        "follow_album": False,
        "palette": ("#0284c7", "#38bdf8", "#0d9488"),
    },
    "night_forest": {
        "label_nb": "Nattskog",
        "label_en": "Night Forest",
        "soundscape": "night_forest",
        "ss_vol": 22,
        "eq_preset": "night",
        "loudness": True,
        "brightness_pct": 32,
        "bass_reactive": False,
        "follow_album": False,
        "palette": ("#059669", "#10b981", "#d97706"),
    },
    "vinyl_lounge": {
        "label_nb": "Vinyl & Lounge",
        "label_en": "Vinyl & Lounge",
        "soundscape": "vinyl_warmth",
        "ss_vol": 18,
        "eq_preset": "warm",
        "loudness": True,
        "brightness_pct": 62,
        "bass_reactive": False,
        "follow_album": False,
        "palette": ("#d97706", "#f59e0b", "#b45309"),
    },
    "album_glow": {
        "label_nb": "Albumglød",
        "label_en": "Album Glow",
        "soundscape": "off",
        "ss_vol": None,
        "eq_preset": None,
        "loudness": None,
        "brightness_pct": 72,
        "bass_reactive": False,
        "follow_album": True,
        "palette": DEFAULT_PALETTE,
    },
    "party_pulse": {
        "label_nb": "Fest & Energi",
        "label_en": "Party & Pulse",
        "soundscape": "off",
        "ss_vol": None,
        "eq_preset": "bass",
        "loudness": False,
        "brightness_pct": 92,
        "bass_reactive": True,
        "follow_album": True,
        "palette": ("#ff0055", "#8b5cf6", "#00b4ff"),
    },
}

MOOD_LABEL_TO_ID: dict[str, str] = {}
for _mid, _mdef in MOOD_PRESETS.items():
    MOOD_LABEL_TO_ID[_mid] = _mid
    MOOD_LABEL_TO_ID[str(_mdef["label_nb"]).lower()] = _mid
    MOOD_LABEL_TO_ID[str(_mdef["label_en"]).lower()] = _mid

_HUE_APP_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{8,80}$")
_HUE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_HA_LIGHT_ENTITY_RE = re.compile(r"^light\.[a-z0-9_]{1,64}$")
_HA_TOKEN_RE = re.compile(r"^[A-Za-z0-9._-]{20,1024}$")
_SIGNIFY_MAC_PREFIXES = ("00:17:88:", "ec:b5:fa:", "c4:29:96:")


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Blokkerer alle HTTP-redirects på lokalnettet (Zero Trust SSRF-vern)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, 403, "Redirects er blokkert av sikkerhetshensyn.", headers, fp)


def _rgb_to_hue_xy(r: int, g: int, b: int) -> tuple[float, float]:
    """Konverterer sRGB (0-255) til Philips Hue CIE 1931 (x, y) Wide RGB D65 fargerom."""
    rf = max(0.0, min(1.0, r / 255.0))
    gf = max(0.0, min(1.0, g / 255.0))
    bf = max(0.0, min(1.0, b / 255.0))

    r_lin = ((rf + 0.055) / 1.055) ** 2.4 if rf > 0.04045 else (rf / 12.92)
    g_lin = ((gf + 0.055) / 1.055) ** 2.4 if gf > 0.04045 else (gf / 12.92)
    b_lin = ((bf + 0.055) / 1.055) ** 2.4 if bf > 0.04045 else (bf / 12.92)

    x_val = r_lin * 0.664511 + g_lin * 0.154324 + b_lin * 0.162028
    y_val = r_lin * 0.283881 + g_lin * 0.668433 + b_lin * 0.047685
    z_val = r_lin * 0.000088 + g_lin * 0.072310 + b_lin * 0.986039
    tot = x_val + y_val + z_val
    if tot <= 1e-6:
        return (0.4573, 0.4100)
    cx = round(max(0.0001, min(0.9999, x_val / tot)), 4)
    cy = round(max(0.0001, min(0.9999, y_val / tot)), 4)
    return (cx, cy)


def _rgb_to_hue_ct(r: int, g: int, b: int) -> int:
    """Estimerer behagelig fargetemperatur i mireds (153=kjølig .. 500=varm) for hvit-nyanse Hue-pærer."""
    warmth = (int(r) - int(b)) / 255.0
    ct = int(round(320 + warmth * 145))
    return max(153, min(500, ct))


PARTY_PULSE_COLORS: tuple[str, ...] = (
    "#ff0055",
    "#ff6b00",
    "#00e676",
    "#00b4ff",
    "#8b5cf6",
    "#ffbe00",
)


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


def _vivid_smart_light_rgb(r: int, g: int, b: int) -> tuple[int, int, int]:
    """Konverterer UI/cover sRGB til dyp, mettet LED-farge uten hvitstikk (min(R,G,B)=0 for RGB/RGBW-lys som Twinkly)."""
    rf = max(0.0, min(1.0, int(r) / 255.0))
    gf = max(0.0, min(1.0, int(g) / 255.0))
    bf = max(0.0, min(1.0, int(b) / 255.0))
    h, s, v = colorsys.rgb_to_hsv(rf, gf, bf)
    if s < 0.14 or v < 0.05:
        # Unngå kaldt hvitt på grå/svart-hvite cover – bruk lun gyllen ravglød
        return (255, 110, 0)
    vr, vg, vb = colorsys.hsv_to_rgb(h, 1.0, 1.0)
    return (
        max(0, min(255, int(round((vr ** 1.85) * 255)))),
        max(0, min(255, int(round((vg ** 1.85) * 255)))),
        max(0, min(255, int(round((vb ** 1.85) * 255)))),
    )


def _accent_to_musical_palette(hx: str) -> tuple[str, str, str]:
    """Bygger 3 mettede, harmoniske musikkfarger ut fra en enkelt stasjonsfarge når låtcover ikke finnes."""
    r, g, b = _hex_to_rgb(hx)
    h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
    if s < 0.14 or v < 0.08:
        return ("#ea580c", "#f59e0b", "#d97706")
    shades: list[str] = []
    for shift in (0.0, 0.085, -0.115):
        cr, cg, cb = colorsys.hsv_to_rgb((h + shift) % 1.0, 0.96, 0.96)
        shades.append(_rgb_to_hex(int(round(cr * 255)), int(round(cg * 255)), int(round(cb * 255))))
    return (shades[0], shades[1], shades[2])


class AdaptiveMusicAnalyzer:
    """20 Hz adaptiv auto-gain (AGC) og tromme-/vokaldetektor som trekker ut ekte dynamikk selv fra komprimert radio."""

    def __init__(self) -> None:
        self._b_floor = 0.02
        self._b_ceil = 0.12
        self._m_floor = 0.02
        self._m_ceil = 0.12
        self._h_floor = 0.01
        self._h_ceil = 0.08
        self._prev_bass = 0.0
        self._prev_mid = 0.0
        self._prev_pk_db = -45.0
        self._last_beat_ts = 0.0
        self._last_seq = -1
        self.bass = 0.0
        self.mid = 0.0
        self.high = 0.0
        self.level = 0.0
        self.peak_hold = 0.12
        self.beat_flash = 0.0
        self.beat_hit = False
        self.beat_count = 0
        self.wave_pos = 2.0

    @staticmethod
    def _agc_step(val: float, floor: float, ceil: float, min_span: float) -> tuple[float, float, float]:
        if val < floor:
            floor = floor * 0.65 + val * 0.35
        else:
            floor += (val - floor) * 0.022
        if val > ceil:
            ceil = ceil * 0.30 + val * 0.70
        else:
            ceil -= max(0.0, (ceil - floor)) * 0.014
        span = max(min_span, ceil - floor)
        norm = max(0.0, min(1.0, (val - floor) / span))
        return norm, floor, ceil

    def update(self, snap: dict[str, Any], now: float) -> dict[str, Any]:
        spec = snap.get("spectrum")
        if not isinstance(spec, list) or len(spec) < 4:
            self.bass *= 0.80
            self.mid *= 0.80
            self.high *= 0.80
            self.level *= 0.80
            self.peak_hold = max(self.level, self.peak_hold - 0.025)
            self.beat_flash *= 0.72
            self.beat_hit = False
            self.wave_pos = min(2.0, self.wave_pos + 0.14)
            return self.state_dict()

        n = len(spec)
        b_end = min(4, n)
        m_end = min(13, n)
        # Ekspander logaritmisk 48 dB-spekter tilbake til lineær akustisk energi så komprimert radio får full kontrast
        b_lin = (sum(max(0.0, float(x)) for x in spec[:b_end]) / max(1, b_end)) ** 3.8
        m_lin = (sum(max(0.0, float(x)) for x in spec[b_end:m_end]) / max(1, m_end - b_end)) ** 3.6 if n > b_end else b_lin * 0.7
        h_lin = (sum(max(0.0, float(x)) for x in spec[m_end:]) / max(1, n - m_end)) ** 3.2 if n > m_end else m_lin * 0.5

        nb, self._b_floor, self._b_ceil = self._agc_step(b_lin, self._b_floor, self._b_ceil, 0.016)
        nm, self._m_floor, self._m_ceil = self._agc_step(m_lin, self._m_floor, self._m_ceil, 0.016)
        nh, self._h_floor, self._h_ceil = self._agc_step(h_lin, self._h_floor, self._h_ceil, 0.010)

        pk_l = float(snap.get("peak_l_db") if snap.get("peak_l_db") is not None else -20.0)
        pk_r = float(snap.get("peak_r_db") if snap.get("peak_r_db") is not None else pk_l)
        pk_db = 0.5 * (pk_l + pk_r)
        seq = int(snap.get("seq") or 0)
        is_new_frame = (seq != self._last_seq) or (seq == 0)
        self._last_seq = seq

        bass_flux = max(0.0, nb - self._prev_bass) if is_new_frame else 0.0
        mid_flux = max(0.0, nm - self._prev_mid) if is_new_frame else 0.0
        pk_jump = max(0.0, pk_db - self._prev_pk_db) if is_new_frame else 0.0
        if is_new_frame:
            self._prev_bass = nb
            self._prev_mid = nm
            self._prev_pk_db = pk_db

        # Raskt anslag (attack) og markant fall (release) så pauser mellom slag og stavelser synes tydelig
        self.bass = nb if nb > self.bass else (self.bass * 0.58 + nb * 0.42)
        self.mid = nm if nm > self.mid else (self.mid * 0.60 + nm * 0.40)
        self.high = nh if nh > self.high else (self.high * 0.55 + nh * 0.45)

        raw_lvl = 0.52 * self.bass + 0.35 * self.mid + 0.13 * self.high
        self.level = raw_lvl if raw_lvl > self.level else (self.level * 0.62 + raw_lvl * 0.38)
        self.peak_hold = max(self.level, self.peak_hold - 0.022)

        hit = bool(
            is_new_frame
            and (now - self._last_beat_ts) >= 0.24
            and (
                (bass_flux >= 0.24 and nb >= 0.48)
                or (pk_jump >= 1.10 and (nb >= 0.40 or nm >= 0.52))
                or (mid_flux >= 0.32 and nm >= 0.60 and (now - self._last_beat_ts) >= 0.36)
            )
        )
        self.beat_hit = hit
        if hit:
            self._last_beat_ts = now
            self.beat_flash = 1.0
            self.beat_count += 1
            self.wave_pos = 0.0
        else:
            self.beat_flash *= 0.70
            self.wave_pos = min(2.0, self.wave_pos + 0.13)
        return self.state_dict()

    def state_dict(self) -> dict[str, Any]:
        return {
            "bass": self.bass,
            "mid": self.mid,
            "high": self.high,
            "level": self.level,
            "peak_hold": self.peak_hold,
            "beat_flash": self.beat_flash,
            "beat_hit": self.beat_hit,
            "beat_count": self.beat_count,
            "wave_pos": self.wave_pos,
        }


CINEMA_CALM_PALETTE: tuple[str, str, str] = ("#d97706", "#f59e0b", "#b45309")
CINEMA_EXPLOSION_PEAK_PALETTE: tuple[str, str, str] = ("#fff3c4", "#ff6b00", "#ea580c")
CINEMA_EXPLOSION_TAIL_PALETTE: tuple[str, str, str] = ("#ff5500", "#ea580c", "#b91c1c")
CINEMA_FLASH_PALETTE: tuple[str, str, str] = ("#e0f2fe", "#fde047", "#38bdf8")


class CinemaExplosionDetector:
    """20 Hz filmlyd-analysator som skiller eksplosjoner, skudd, lyn og dype LFE-drønn fra vanlig dialog og filmmusikk."""

    def __init__(self) -> None:
        self._scene_rms_db = -28.0
        self._scene_sub = 0.03
        self._scene_mid = 0.04
        self._scene_high = 0.02
        self._prev_pk_db = -42.0
        self._prev_sub = 0.0
        self._last_hit_ts = 0.0
        self._last_seq = -1

        self.hit = False
        self.hit_count = 0
        self.fx_kind = "calm"  # "calm" | "explosion" | "flash" | "rumble"
        self.flash = 0.0
        self.rumble = 0.0
        self.wave_pos = 2.0
        self.palette: tuple[str, str, str] = CINEMA_CALM_PALETTE

    def trigger_impulse(
        self,
        fx_kind: str = "explosion",
        strength: float = 0.9,
        color_hex: str = "",
        now: float | None = None,
    ) -> dict[str, Any]:
        ts = time.monotonic() if now is None else now
        clean_kind = fx_kind if fx_kind in {"explosion", "flash", "rumble"} else "explosion"
        s = max(0.25, min(1.0, float(strength or 0.85)))
        self._last_hit_ts = ts
        self.hit = True
        self.hit_count += 1
        self.fx_kind = clean_kind
        self.flash = s
        self.rumble = s * (0.85 if clean_kind in {"explosion", "rumble"} else 0.25)
        self.wave_pos = 0.0
        if color_hex and re.match(r"^#[0-9a-fA-F]{6}$", color_hex):
            self.palette = _accent_to_musical_palette(color_hex)
        elif clean_kind == "flash":
            self.palette = CINEMA_FLASH_PALETTE
        elif clean_kind == "rumble":
            self.palette = CINEMA_EXPLOSION_TAIL_PALETTE
        else:
            self.palette = CINEMA_EXPLOSION_PEAK_PALETTE
        return self.state_dict()

    def update(self, snap: dict[str, Any], now: float) -> dict[str, Any]:
        spec = snap.get("spectrum")
        if not isinstance(spec, list) or len(spec) < 8:
            self.hit = False
            self.flash *= 0.62
            self.rumble *= 0.78
            self.wave_pos = min(2.0, self.wave_pos + 0.15)
            if self.flash < 0.04 and self.rumble < 0.06:
                self.fx_kind = "calm"
                self.palette = CINEMA_CALM_PALETTE
            return self.state_dict()

        n = len(spec)
        sub_end = min(4, n)      # ~34..140 Hz (LFE eksplosjonsbølge)
        mid_end = min(14, n)     # ~150..2000 Hz (dialog / brannkule)
        sub_lin = (sum(max(0.0, float(x)) for x in spec[:sub_end]) / max(1, sub_end)) ** 3.2
        mid_lin = (sum(max(0.0, float(x)) for x in spec[sub_end:mid_end]) / max(1, mid_end - sub_end)) ** 3.0
        high_lin = (sum(max(0.0, float(x)) for x in spec[mid_end:]) / max(1, n - mid_end)) ** 2.8 if n > mid_end else 0.0

        pk_l = float(snap.get("peak_l_db") if snap.get("peak_l_db") is not None else -38.0)
        pk_r = float(snap.get("peak_r_db") if snap.get("peak_r_db") is not None else pk_l)
        vu_l = float(snap.get("vu_l_db") if snap.get("vu_l_db") is not None else pk_l - 6.0)
        vu_r = float(snap.get("vu_r_db") if snap.get("vu_r_db") is not None else vu_l)
        pk_db = max(pk_l, pk_r)
        vu_db = 0.5 * (vu_l + vu_r)

        seq = int(snap.get("seq") or 0)
        is_new_frame = (seq != self._last_seq) or (seq == 0)
        self._last_seq = seq

        pk_jump = max(0.0, pk_db - self._prev_pk_db) if is_new_frame else 0.0
        sub_jump = max(0.0, sub_lin - self._prev_sub) if is_new_frame else 0.0
        crest_over_scene = pk_db - self._scene_rms_db
        sub_over_scene = sub_lin - self._scene_sub
        high_over_scene = high_lin - self._scene_high
        mid_over_scene = mid_lin - self._scene_mid

        if is_new_frame:
            self._prev_pk_db = pk_db
            self._prev_sub = sub_lin
            # Langsom tilpasning oppover (så jevn bakgrunnsmusikk absorberes, mens brå drønn stikker tydelig ut!)
            rms_alpha = 0.035 if vu_db > self._scene_rms_db else 0.09
            self._scene_rms_db += rms_alpha * (vu_db - self._scene_rms_db)
            self._scene_sub += (0.03 if sub_lin > self._scene_sub else 0.08) * (sub_lin - self._scene_sub)
            self._scene_mid += (0.04 if mid_lin > self._scene_mid else 0.08) * (mid_lin - self._scene_mid)
            self._scene_high += (0.04 if high_lin > self._scene_high else 0.09) * (high_lin - self._scene_high)

        since_hit = now - self._last_hit_ts
        is_explosion_hit = bool(
            is_new_frame
            and since_hit >= 0.26
            and pk_db >= -14.5
            and (
                (sub_over_scene >= 0.13 and (pk_jump >= 2.4 or crest_over_scene >= 5.0))
                or (sub_jump >= 0.15 and sub_lin >= 0.26 and pk_db >= -12.0)
                or (sub_lin >= 0.46 and crest_over_scene >= 5.8)
            )
        )
        is_sharp_flash = bool(
            is_new_frame
            and not is_explosion_hit
            and since_hit >= 0.22
            and pk_db >= -11.5
            and pk_jump >= 3.4
            and crest_over_scene >= 6.0
            and (high_over_scene >= 0.15 or mid_over_scene >= 0.20)
        )

        self.hit = False
        if is_explosion_hit:
            strength = min(1.0, max(0.55, 0.48 + sub_over_scene * 1.45 + max(0.0, crest_over_scene - 3.5) * 0.05))
            self._last_hit_ts = now
            self.hit = True
            self.hit_count += 1
            self.fx_kind = "explosion"
            self.flash = strength
            self.rumble = max(self.rumble, min(1.0, 0.45 + sub_lin * 0.95))
            self.wave_pos = 0.0
            self.palette = CINEMA_EXPLOSION_PEAK_PALETTE
        elif is_sharp_flash:
            strength = min(1.0, max(0.50, 0.45 + high_over_scene * 1.4 + pk_jump * 0.06))
            self._last_hit_ts = now
            self.hit = True
            self.hit_count += 1
            self.fx_kind = "flash"
            self.flash = strength
            self.rumble = max(self.rumble * 0.5, 0.18)
            self.wave_pos = 0.0
            self.palette = CINEMA_FLASH_PALETTE
        else:
            decay = 0.50 if self.fx_kind == "flash" else 0.72
            self.flash *= decay
            self.wave_pos = min(2.0, self.wave_pos + 0.14)
            # Hold glødende etterdønning oppe så lenge dyp LFE-romling varer (f.eks. stor eksplosjon / jordskjelv / rakett)
            if sub_lin >= 0.30 and vu_db >= -16.0:
                target_rumble = min(0.88, (sub_lin - 0.18) * 1.35)
                self.rumble = max(self.rumble * 0.84, target_rumble)
                if self.flash < 0.28:
                    self.fx_kind = "rumble"
                    self.palette = CINEMA_EXPLOSION_TAIL_PALETTE
            else:
                self.rumble *= 0.76
                if self.flash >= 0.22 and self.fx_kind == "explosion":
                    self.palette = CINEMA_EXPLOSION_TAIL_PALETTE
                elif self.flash < 0.05 and self.rumble < 0.07:
                    self.fx_kind = "calm"
                    self.palette = CINEMA_CALM_PALETTE

        return self.state_dict()

    def state_dict(self) -> dict[str, Any]:
        return {
            "hit": self.hit,
            "hit_count": self.hit_count,
            "fx_kind": self.fx_kind,
            "flash": round(self.flash, 3),
            "rumble": round(self.rumble, 3),
            "wave_pos": round(self.wave_pos, 3),
            "palette": self.palette,
        }


def discover_local_twinkly_devices(timeout: float = 0.65) -> list[dict[str, Any]]:
    """Oppdager lokale Twinkly-kontrollere via UDP 5555 og verifiserer /xled/v1/gestalt med strengt LAN-IP-vern."""
    found_ips: list[str] = []
    sock: socket.socket | None = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(max(0.2, min(1.5, timeout)))
        sock.sendto(b"\x01discover", ("255.255.255.255", 5555))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            sock.settimeout(max(0.05, rem))
            try:
                _data, addr = sock.recvfrom(512)
            except OSError:
                break
            cand_ip = str(addr[0] or "").strip()
            try:
                clean_ip = _validate_private_lan_ip(cand_ip, label="Twinkly-adresse")
            except ValueError:
                continue
            if clean_ip and clean_ip not in found_ips:
                found_ips.append(clean_ip)
    except OSError:
        pass
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    opener = urllib.request.build_opener(_NoRedirectHandler())
    devices: list[dict[str, Any]] = []
    for ip in found_ips[:8]:
        try:
            req = urllib.request.Request(f"http://{ip}/xled/v1/gestalt", method="GET")
            with opener.open(req, timeout=1.8) as resp:
                gest = json.loads(resp.read().decode("utf-8", errors="replace"))
            if not isinstance(gest, dict) or gest.get("product_name") != "Twinkly":
                continue
            n_leds = max(1, min(2000, int(gest.get("number_of_led") or 100)))
            bpl = 4 if (int(gest.get("bytes_per_led") or 3) == 4 or str(gest.get("led_profile") or "").upper() == "RGBW") else 3
            devices.append(
                {
                    "ip": ip,
                    "device_name": str(gest.get("device_name") or "Twinkly").strip(),
                    "number_of_led": n_leds,
                    "bytes_per_led": bpl,
                    "led_profile": "RGBW" if bpl == 4 else "RGB",
                }
            )
        except Exception:
            continue
    return devices


class TwinklyRealtimeSession:
    """Direkte 20 FPS UDP (port 7777 v3) musikk- og rytmemotor for 2D/3D-kartlagte Twinkly-lys (0 ms HTTP-etterslep)."""

    def __init__(self, dev: dict[str, Any]) -> None:
        self.ip = _validate_private_lan_ip(str(dev["ip"]), label="Twinkly-adresse")
        self.device_name = str(dev.get("device_name") or "Twinkly")
        self.num_leds = max(1, min(2000, int(dev.get("number_of_led") or 250)))
        self.bytes_per_led = 4 if int(dev.get("bytes_per_led") or 3) == 4 else 3
        self.tok_str = ""
        self.tok_bytes = b""
        self.coords: list[tuple[float, float]] = [(0.5, i / max(1, self.num_leds - 1)) for i in range(self.num_leds)]
        self._layout_loaded = False
        self._last_verify_ts = 0.0
        self._last_bri_pct = -1
        self._active_rt = False
        self._opener = urllib.request.build_opener(_NoRedirectHandler())

    def _xled_json(self, method: str, path: str, payload: dict[str, Any] | None = None, auth: bool = True, timeout: float = 1.8) -> dict[str, Any]:
        headers = {"Accept": "application/json"}
        raw_body = None
        if payload is not None:
            raw_body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if auth and self.tok_str:
            headers["X-Auth-Token"] = self.tok_str
        req = urllib.request.Request(f"http://{self.ip}{path}", data=raw_body, headers=headers, method=method)
        with self._opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))

    def login_and_enter_rt(self, bri_pct: int) -> bool:
        chal = base64.b64encode(os.urandom(32)).decode("ascii")
        res = self._xled_json("POST", "/xled/v1/login", {"challenge": chal}, auth=False)
        tok = str(res.get("authentication_token") or "")
        tok_b = base64.b64decode(tok)
        if len(tok_b) != 8:
            return False
        self.tok_str = tok
        self.tok_bytes = tok_b
        self._xled_json("POST", "/xled/v1/verify", {"challenge-response": res.get("challenge-response", "")}, auth=True)
        if not self._layout_loaded:
            self._load_layout()
        clamped_bri = max(10, min(100, int(bri_pct)))
        try:
            self._xled_json("POST", "/xled/v1/led/out/brightness", {"mode": "enabled", "type": "A", "value": clamped_bri}, auth=True)
            self._last_bri_pct = clamped_bri
        except Exception:
            pass
        self._xled_json("POST", "/xled/v1/led/mode", {"mode": "rt"}, auth=True)
        self._active_rt = True
        self._last_verify_ts = time.monotonic()
        return True

    def _load_layout(self) -> None:
        try:
            lay = self._xled_json("GET", "/xled/v1/led/layout/full", auth=True, timeout=2.0)
            raw_c = lay.get("coordinates")
            if isinstance(raw_c, list) and len(raw_c) >= self.num_leds:
                xs = [float(c.get("x", 0.5)) for c in raw_c[: self.num_leds]]
                ys = [float(c.get("y", 0.5)) for c in raw_c[: self.num_leds]]
                min_x, max_x = min(xs), max(xs)
                min_y, max_y = min(ys), max(ys)
                span_x = max(0.01, max_x - min_x)
                span_y = max(0.01, max_y - min_y)
                if (max_y - min_y) > 0.05:
                    self.coords = [
                        ((xs[i] - min_x) / span_x, (ys[i] - min_y) / span_y)
                        for i in range(self.num_leds)
                    ]
        except Exception:
            pass
        self._layout_loaded = True

    def ensure_rt_alive(self, bri_pct: int, now: float) -> bool:
        if not self._active_rt or not self.tok_bytes:
            return self.login_and_enter_rt(bri_pct)
        clamped_bri = max(10, min(100, int(bri_pct)))
        if abs(clamped_bri - self._last_bri_pct) >= 4:
            try:
                self._xled_json("POST", "/xled/v1/led/out/brightness", {"mode": "enabled", "type": "A", "value": clamped_bri}, auth=True, timeout=1.2)
                self._last_bri_pct = clamped_bri
            except urllib.error.HTTPError as exc:
                if exc.code == 401:
                    return self.login_and_enter_rt(clamped_bri)
            except Exception:
                pass
        if (now - self._last_verify_ts) >= 4.5:
            self._last_verify_ts = now
            try:
                st = self._xled_json("GET", "/xled/v1/led/mode", auth=True, timeout=1.2)
                if str(st.get("mode") or "") != "rt":
                    self._xled_json("POST", "/xled/v1/led/mode", {"mode": "rt"}, auth=True, timeout=1.2)
            except urllib.error.HTTPError as exc:
                if exc.code == 401:
                    # Home Assistant sin 30s bakgrunnssjekk fornyet token – logg inn sømløst på 20 ms
                    return self.login_and_enter_rt(clamped_bri)
            except Exception:
                pass
        return True

    def send_frame(self, sock: socket.socket, frame_bytes: bytes) -> None:
        if not self.tok_bytes:
            return
        # Max 900 bytes LED-data per UDP v3-fragment (225 RGBW LEDs eller 300 RGB LEDs)
        chunk_sz = 900
        frag_idx = 0
        for off in range(0, len(frame_bytes), chunk_sz):
            hdr = b"\x03" + self.tok_bytes + b"\x00\x00" + bytes([frag_idx])
            sock.sendto(hdr + frame_bytes[off : off + chunk_sz], (self.ip, 7777))
            frag_idx += 1

    def exit_rt(self) -> None:
        if not self._active_rt:
            return
        self._active_rt = False
        try:
            if not self.tok_str:
                chal = base64.b64encode(os.urandom(32)).decode("ascii")
                res = self._xled_json("POST", "/xled/v1/login", {"challenge": chal}, auth=False, timeout=1.5)
                self.tok_str = str(res.get("authentication_token") or "")
                self._xled_json("POST", "/xled/v1/verify", {"challenge-response": res.get("challenge-response", "")}, auth=True, timeout=1.5)
            self._xled_json("POST", "/xled/v1/led/mode", {"mode": "color"}, auth=True, timeout=1.5)
        except Exception:
            pass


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


def _validate_private_lan_ip(raw_ip: str, label: str = "Adresse") -> str:
    val = (raw_ip or "").strip()
    if not val:
        return ""
    try:
        ip_obj = ipaddress.ip_address(val)
    except ValueError as exc:
        raise ValueError(f"{label} må være en gyldig lokal IPv4-adresse (f.eks. 192.168.1.50).") from exc
    if ip_obj.version != 4 or not ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_multicast:
        raise ValueError(f"{label} må være en lokal privat LAN IP-adresse (f.eks. 192.168.x.x).")
    return str(ip_obj)


def _normalize_private_ha_url(raw_url: str) -> str:
    """Validerer og normaliserer lokal Home Assistant URL (støtter også ren IP og auto-oppdager port 8123 vs 80)."""
    import urllib.parse

    val = (raw_url or "").strip().rstrip("/")
    if not val:
        return ""
    had_scheme = val.startswith(("http://", "https://"))
    candidate = val if had_scheme else f"http://{val}"
    parsed = urllib.parse.urlparse(candidate)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Ugyldig Home Assistant-adresse (bruk f.eks. http://192.168.16.170 eller 192.168.16.170:8123).")
    if parsed.username or parsed.password or (parsed.path and parsed.path != "/"):
        raise ValueError("Oppgi kun base-adresse til Home Assistant uten brukernavn eller sti.")

    host_str = parsed.hostname.strip()
    try:
        clean_ip = _validate_private_lan_ip(host_str, label="Home Assistant-adresse")
    except ValueError:
        # Tillat lokalt vertsnavn kun dersom det løses opp til en privat LAN IPv4 (SSRF-vern)
        try:
            infos = socket.getaddrinfo(host_str, None, socket.AF_INET, socket.SOCK_STREAM)
            clean_ip = ""
            for info in infos:
                cand_ip = str(info[4][0] or "").strip()
                try:
                    clean_ip = _validate_private_lan_ip(cand_ip, label="Home Assistant-adresse")
                    if clean_ip:
                        break
                except ValueError:
                    continue
        except socket.gaierror as exc:
            raise ValueError(f"Fant ikke «{host_str}» på lokalnettet.") from exc
        if not clean_ip:
            raise ValueError("Home Assistant-adressen må peke til en lokal privatnett-adresse (LAN).")

    explicit_port = parsed.port
    if explicit_port is not None:
        if explicit_port < 1 or explicit_port > 65535:
            raise ValueError("Ugyldig portnummer for Home Assistant.")
        if (parsed.scheme == "http" and explicit_port == 80) or (parsed.scheme == "https" and explicit_port == 443):
            return f"{parsed.scheme}://{clean_ip}"
        return f"{parsed.scheme}://{clean_ip}:{explicit_port}"

    # Dersom bruker kun skrev inn IP uten port (f.eks. '192.168.16.170'), sjekk om HA svarer på 8123 eller 80
    if not had_scheme:
        try:
            with socket.create_connection((clean_ip, 8123), timeout=0.35):
                return f"http://{clean_ip}:8123"
        except OSError:
            pass
    return f"{parsed.scheme}://{clean_ip}"


def _rgb_to_kelvin(r: int, g: int, b: int) -> int:
    """Konverterer RGB-stemningsfarge til behagelig fargetemperatur (2100K varm peis .. 4200K kjølig kystregn)."""
    warmth = (int(r) - int(b)) / 255.0
    kelvin = int(round(3100 - warmth * 950))
    return max(2000, min(4600, kelvin))


def _ha_api_request(
    ha_url: str,
    token: str,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 3.0,
) -> Any:
    """Utfører et herdet, lokalt REST-kall mot Home Assistant (kun privat LAN, null redirects)."""
    base_url = _normalize_private_ha_url(ha_url)
    clean_tok = (token or "").strip()
    if not base_url or not clean_tok:
        raise ValueError("Mangler Home Assistant-adresse eller tilgangsnøkkel.")
    if not _HA_TOKEN_RE.match(clean_tok):
        raise ValueError("Ugyldig Home Assistant-tilgangsnøkkel (Long-Lived Access Token).")
    if not path.startswith("/api/") or ".." in path or any(ch.isspace() for ch in path):
        raise ValueError("Ugyldig Home Assistant API-sti.")

    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {
        "Authorization": f"Bearer {clean_tok}",
        "Accept": "application/json",
    }
    if body_bytes is not None:
        headers["Content-Type"] = "application/json"

    tls_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    tls_ctx.check_hostname = False
    tls_ctx.verify_mode = ssl.CERT_NONE
    opener = urllib.request.build_opener(_NoRedirectHandler(), urllib.request.HTTPSHandler(context=tls_ctx))

    req = urllib.request.Request(f"{base_url}{path}", data=body_bytes, headers=headers, method=method.upper())
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(524288).decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise PermissionError("Home Assistant avviste tilgangsnøkkelen (401/403). Opprett en ny Long-Lived Access Token.") from exc
        raise ConnectionError(f"Home Assistant svarte med HTTP {exc.code}.") from exc
    except Exception as exc:
        raise ConnectionError(f"Fikk ikke kontakt med Home Assistant på {base_url}.") from exc


def _hue_bridge_request(
    bridge_ip: str,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 2.5,
) -> Any:
    """Utfører et herdet, lokalt API-kall mot Philips Hue Bridge på LAN (HTTPS med HTTP-fallback for eldre broer)."""
    clean_ip = _validate_private_lan_ip(bridge_ip, label="Hue Bridge-adresse")
    if not clean_ip:
        raise ValueError("Mangler IP-adresse til Philips Hue Bridge.")
    if not path.startswith("/api") or ".." in path or any(ch.isspace() for ch in path):
        raise ValueError("Ugyldig Hue API-sti.")

    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if body_bytes is not None:
        headers["Content-Type"] = "application/json"

    # Philips Hue Bridge bruker lokalt selvsignert Signify-sertifikat på LAN IP; redirect er strengt blokkert.
    tls_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    tls_ctx.check_hostname = False
    tls_ctx.verify_mode = ssl.CERT_NONE
    https_opener = urllib.request.build_opener(_NoRedirectHandler(), urllib.request.HTTPSHandler(context=tls_ctx))
    http_opener = urllib.request.build_opener(_NoRedirectHandler())

    last_err: Exception | None = None
    for scheme, opener in (("https", https_opener), ("http", http_opener)):
        url = f"{scheme}://{clean_ip}{path}"
        req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method.upper())
        try:
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read(262144).decode("utf-8", errors="replace")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            # Hvis HTTPS svarer med HTTP-feilkode fra broen, ikke fall tilbake til ukryptert HTTP
            try:
                err_body = exc.read(65536).decode("utf-8", errors="replace")
                if err_body.strip():
                    return json.loads(err_body)
            except Exception:
                pass
            last_err = exc
            if scheme == "https" and exc.code in (400, 401, 403, 404):
                break
        except Exception as exc:
            last_err = exc
            continue

    raise ConnectionError(f"Fikk ikke kontakt med Philips Hue Bridge på {clean_ip}.") from last_err


def _probe_hue_bridge_ip(ip_str: str, timeout: float = 0.85) -> dict[str, str] | None:
    """Verifiserer om en lokal IP faktisk er en Philips Hue Bridge via offentlig /api/config."""
    try:
        clean_ip = _validate_private_lan_ip(ip_str)
    except ValueError:
        return None
    if not clean_ip:
        return None
    try:
        data = _hue_bridge_request(clean_ip, "GET", "/api/config", timeout=timeout)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    bridge_id = str(data.get("bridgeid") or "").strip()
    model_id = str(data.get("modelid") or "").strip()
    name = str(data.get("name") or "").strip()
    is_hue = bool(
        bridge_id
        and (
            model_id.upper().startswith("BSB")
            or "hue" in name.lower()
            or "apiversion" in data
        )
    )
    if not is_hue:
        return None
    return {
        "ip": clean_ip,
        "name": name or "Philips Hue",
        "bridge_id": bridge_id,
        "model": model_id or "Hue Bridge",
    }


def discover_local_hue_bridges() -> list[dict[str, str]]:
    """Finner Philips Hue Bridge på lokalnettet 100 % offline via mDNS (_hue._tcp), SSDP og ARP-nabotabell."""
    priority_ips: list[str] = []
    arp_fallback_ips: list[str] = []

    def _add_candidate(raw_ip: str, high_priority: bool = True) -> None:
        try:
            cip = _validate_private_lan_ip(raw_ip)
        except ValueError:
            return
        if not cip:
            return
        if high_priority:
            if cip not in priority_ips:
                priority_ips.append(cip)
        elif cip not in priority_ips and cip not in arp_fallback_ips:
            arp_fallback_ips.append(cip)

    # 1. mDNS / Avahi (_hue._tcp)
    avahi = shutil.which("avahi-browse")
    if avahi:
        try:
            res = subprocess.run(
                [avahi, "-rtkp", "_hue._tcp"],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            for line in (res.stdout or "").splitlines():
                if not line.startswith("="):
                    continue
                parts = line.split(";")
                if len(parts) >= 8:
                    _add_candidate(parts[7], high_priority=True)
        except Exception:
            pass

    # 2. Lokal SSDP Multicast (239.255.255.250:1900)
    ssdp_sock: socket.socket | None = None
    try:
        ssdp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        ssdp_sock.settimeout(0.35)
        msg = (
            "M-SEARCH * HTTP/1.1\r\n"
            "HOST: 239.255.255.250:1900\r\n"
            'MAN: "ssdp:discover"\r\n'
            "MX: 1\r\n"
            "ST: upnp:rootdevice\r\n\r\n"
        ).encode("ascii")
        ssdp_sock.sendto(msg, ("239.255.255.250", 1900))
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            try:
                pkt, addr = ssdp_sock.recvfrom(4096)
            except socket.timeout:
                break
            txt = pkt.decode("utf-8", errors="ignore").lower()
            if "hue-bridgeid" in txt or "ipbridge" in txt or "philips hue" in txt:
                _add_candidate(addr[0], high_priority=True)
    except Exception:
        pass
    finally:
        if ssdp_sock is not None:
            try:
                ssdp_sock.close()
            except OSError:
                pass

    # 3. ARP-nabotabell (prioriter Signify / Philips Lighting MAC-prefikser først)
    arp_file = Path("/proc/net/arp")
    if arp_file.is_file():
        try:
            for line in arp_file.read_text(encoding="utf-8", errors="ignore").splitlines()[1:]:
                cols = line.split()
                if len(cols) >= 4:
                    ip_col, flags_col, mac_col = cols[0], cols[2], cols[3].lower()
                    if flags_col == "0x0" or mac_col == "00:00:00:00:00:00":
                        continue
                    if mac_col.startswith(_SIGNIFY_MAC_PREFIXES):
                        _add_candidate(ip_col, high_priority=True)
                    else:
                        _add_candidate(ip_col, high_priority=False)
        except OSError:
            pass

    found: dict[str, dict[str, str]] = {}

    def _probe_batch(ips: list[str], timeout_s: float) -> None:
        if not ips:
            return
        with ThreadPoolExecutor(max_workers=min(8, len(ips))) as pool:
            futs = {pool.submit(_probe_hue_bridge_ip, ip, timeout_s): ip for ip in ips}
            for fut in as_completed(futs):
                info = fut.result()
                if info:
                    key = info.get("bridge_id") or info["ip"]
                    found[key] = info

    _probe_batch(priority_ips[:16], 1.1)
    if not found and arp_fallback_ips:
        _probe_batch(arp_fallback_ips[:24], 0.65)

    return sorted(found.values(), key=lambda x: x.get("ip", ""))


def build_wled_cinema_fx_packet(
    calm_rgb: tuple[int, int, int],
    fx: dict[str, Any],
    led_count: int = 60,
    base_bri_pct: int = 18,
    intensity_pct: int = 85,
    timeout_sec: int = 3,
) -> bytes:
    """Bygger 20 FPS WLED DRGB-pakke for film: rolig kinoglød i dialog + utover-ekspanderende sjokkbølge ved eksplosjoner."""
    n_leds = max(1, min(490, int(led_count)))
    pkt = bytearray([2, max(1, min(255, int(timeout_sec)))])
    flash = float(fx.get("flash") or 0.0)
    rumble = float(fx.get("rumble") or 0.0)
    wave = float(fx.get("wave_pos") or 2.0)
    pal = fx.get("palette") or CINEMA_CALM_PALETTE
    fx_scale = max(0.25, min(1.0, int(intensity_pct or 85) / 100.0))
    base_scale = max(0.06, min(0.65, (int(base_bri_pct or 18) / 100.0) * 0.95))

    c_peak = _hex_to_rgb(pal[0])
    c_mid = _hex_to_rgb(pal[1])
    c_tail = _hex_to_rgb(pal[2])
    denom = max(1, n_leds - 1)

    for idx in range(n_leds):
        pos = idx / float(denom)
        dist_center = abs(pos - 0.5) * 2.0  # 0.0 i midten .. 1.0 ytterst
        shock = max(0.0, 1.0 - abs(dist_center - wave) / 0.34) if wave <= 1.45 else 0.0
        core_blast = flash * max(0.25, 1.0 - dist_center * 0.55) * fx_scale
        ember_swell = rumble * (0.55 + 0.45 * (1.0 - dist_center)) * fx_scale
        energy = min(1.0, max(core_blast, shock * flash * fx_scale * 1.1, ember_swell * 0.82))

        if energy <= 0.03:
            r = int(round(calm_rgb[0] * base_scale))
            g = int(round(calm_rgb[1] * base_scale))
            b = int(round(calm_rgb[2] * base_scale))
        else:
            if core_blast >= 0.55 or shock >= 0.55:
                er, eg, eb = c_peak if dist_center < 0.38 else c_mid
            else:
                er, eg, eb = c_mid if energy >= 0.32 else c_tail
            lit = min(1.0, base_scale + energy * (1.0 - base_scale * 0.5))
            r = int(max(0, min(255, round((calm_rgb[0] * (1.0 - energy) + er * energy) * lit))))
            g = int(max(0, min(255, round((calm_rgb[1] * (1.0 - energy) + eg * energy) * lit))))
            b = int(max(0, min(255, round((calm_rgb[2] * (1.0 - energy) + eb * energy) * lit))))
        pkt.extend((r, g, b))
    return bytes(pkt)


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
            if proc is not None:
                if proc.poll() is None:
                    try:
                        proc.terminate()
                    except OSError:
                        pass
                if proc.stdin is not None:
                    try:
                        proc.stdin.close()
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
        if proc is not None:
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=1.0)
                except Exception:
                    try:
                        proc.kill()
                    except OSError:
                        pass
            if proc.stdin is not None:
                try:
                    proc.stdin.close()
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
        get_audio_bands_cb: Callable[[], tuple[float, float, float]] | None = None,
        get_audio_frame_cb: Callable[[], dict[str, Any]] | None = None,
        get_audio_lead_sec_cb: Callable[[], float] | None = None,
        is_playing_cb: Callable[[], bool] | None = None,
    ) -> None:
        self.state_dir = state_dir
        self.config_path = self.state_dir / "atmosphere_config.json"
        self.is_simulator = is_simulator
        self._get_bass_energy_cb = get_bass_energy_cb
        self._get_audio_bands_cb = get_audio_bands_cb
        self._get_audio_frame_cb = get_audio_frame_cb
        self._get_audio_lead_sec_cb = get_audio_lead_sec_cb
        self._is_playing_cb = is_playing_cb

        self._lock = threading.RLock()
        self._music_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._hue_wake_event = threading.Event()
        self._twinkly_wake_event = threading.Event()
        self._cfg: dict[str, Any] = {
            "active_mood": "off",
            "color_lights_mode": "pulse",  # "pulse" (blink i takt) | "calm" (rolig glød)
            "white_lights_mode": "calm",   # "calm" (rolig dempet) | "pulse" (blink i takt)
            "ui_glow_enabled": True,
            "wled_enabled": False,
            "wled_host": "",
            "wled_port": 21324,
            "wled_led_count": 60,
            "wled_bass_reactive": True,
            "mqtt_light_topic": "",
            "hue_enabled": False,
            "hue_bridge_ip": "",
            "hue_app_key": "",
            "hue_bridge_name": "",
            "hue_group_id": "0",
            "hue_group_name": "",
            "hue_brightness_pct": 65,
            "ha_enabled": False,
            "ha_url": "",
            "ha_token": "",
            "ha_entity_ids": [],
            "ha_brightness_pct": 65,
        }
        self._hue_groups: list[dict[str, Any]] = []
        self._hue_light_caps: dict[str, str] = {}  # light_id -> "xy" | "ct" | "bri"
        self._hue_discovered: list[dict[str, str]] = []
        self._hue_last_error = ""
        self._ha_lights: list[dict[str, Any]] = []
        self._ha_light_caps: dict[str, str] = {}  # entity_id -> "rgb" | "rgbw" | "rgbww" | "ct" | "bri" | "onoff"
        self._ha_light_trans: dict[str, bool] = {}  # entity_id -> støtter LightEntityFeature.TRANSITION (bit 32)
        self._ha_last_error = ""
        self._palette: tuple[str, str, str] = DEFAULT_PALETTE
        self._last_art_key = ""
        self._bass_energy = 0.0
        self._music_analyzer = AdaptiveMusicAnalyzer()
        self._music_history: deque[tuple[float, dict[str, Any]]] = deque(maxlen=100)
        self._last_music_sample_ts = 0.0
        self._cinema_fx_detector = CinemaExplosionDetector()
        self._cinema_fx_history: deque[tuple[float, dict[str, Any]]] = deque(maxlen=100)
        self._last_cinema_fx_sample_ts = 0.0
        self._twinkly_active_eids: set[str] = set()
        self._twinkly_discovered: list[dict[str, Any]] = []
        self._twinkly_last_disc_ts = 0.0
        self._cinema_override_active = False
        self._cinema_bri_pct = 18
        self._cinema_fx_enabled = False
        self._cinema_fx_intensity_pct = 85
        self._cinema_fx_paused = False
        self._browser_fx_until = 0.0
        self.soundscape = NordicSoundscapeEngine(is_simulator=is_simulator)

        self._load()
        self._wled_thread = threading.Thread(target=self._wled_loop, name="midio-wled-udp", daemon=True)
        self._wled_thread.start()
        self._hue_thread = threading.Thread(target=self._hue_loop, name="midio-hue-sync", daemon=True)
        self._hue_thread.start()
        self._twinkly_thread = threading.Thread(target=self._twinkly_rt_loop, name="midio-twinkly-rt", daemon=True)
        self._twinkly_thread.start()
        if self._cfg.get("hue_bridge_ip") and self._cfg.get("hue_app_key") and not self.is_simulator:
            threading.Thread(target=self._quiet_boot_refresh_hue, name="midio-hue-init", daemon=True).start()
        if self._cfg.get("ha_url") and self._cfg.get("ha_token") and not self.is_simulator:
            threading.Thread(target=self._quiet_boot_refresh_ha, name="midio-ha-lights-init", daemon=True).start()

    def _quiet_boot_refresh_hue(self) -> None:
        try:
            self.refresh_hue_groups()
        except Exception:
            pass

    def _quiet_boot_refresh_ha(self) -> None:
        try:
            self.refresh_ha_lights()
        except Exception:
            pass

    def _load(self) -> None:
        if not self.config_path.is_file():
            return
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._apply_cfg_locked(raw)
        except (OSError, ValueError):
            pass

    def _save_cfg_locked(self) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.config_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            os.chmod(tmp, 0o600)
            tmp.replace(self.config_path)
        except OSError:
            pass

    def _apply_cfg_locked(self, raw: dict[str, Any]) -> None:
        if "ui_glow_enabled" in raw:
            self._cfg["ui_glow_enabled"] = bool(raw["ui_glow_enabled"])
        if "wled_enabled" in raw:
            self._cfg["wled_enabled"] = bool(raw["wled_enabled"])
        if "wled_host" in raw:
            self._cfg["wled_host"] = _validate_private_lan_ip(str(raw.get("wled_host") or ""), label="WLED-adresse")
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
        if "hue_enabled" in raw:
            self._cfg["hue_enabled"] = bool(raw["hue_enabled"])
        if "hue_bridge_ip" in raw:
            new_ip = _validate_private_lan_ip(str(raw.get("hue_bridge_ip") or ""), label="Hue Bridge-adresse")
            if new_ip != self._cfg.get("hue_bridge_ip") and "hue_app_key" not in raw:
                # Ny Hue Bridge IP uten ny nøkkel -> krev ny paring mot den nye broen
                if self._cfg.get("hue_bridge_ip"):
                    self._cfg["hue_app_key"] = ""
                    self._hue_groups = []
            self._cfg["hue_bridge_ip"] = new_ip
        if "hue_app_key" in raw:
            k = str(raw.get("hue_app_key") or "").strip()
            self._cfg["hue_app_key"] = k if _HUE_APP_KEY_RE.match(k) else ""
        if "hue_bridge_name" in raw:
            self._cfg["hue_bridge_name"] = str(raw.get("hue_bridge_name") or "").strip()[:64]
        if "hue_group_id" in raw:
            gid = str(raw.get("hue_group_id") or "0").strip()
            if _HUE_ID_RE.match(gid):
                self._cfg["hue_group_id"] = gid
                for g in self._hue_groups:
                    if g.get("id") == gid:
                        self._cfg["hue_group_name"] = str(g.get("name") or "")
                        break
        if "hue_group_name" in raw and raw["hue_group_name"] is not None:
            self._cfg["hue_group_name"] = str(raw.get("hue_group_name") or "").strip()[:64]
        if "hue_brightness_pct" in raw and raw["hue_brightness_pct"] is not None:
            self._cfg["hue_brightness_pct"] = max(10, min(100, int(raw["hue_brightness_pct"])))
        if "active_mood" in raw:
            m_key = MOOD_LABEL_TO_ID.get(str(raw.get("active_mood") or "off").strip().lower(), "off")
            self._cfg["active_mood"] = m_key
        if "color_lights_mode" in raw:
            c_mode = str(raw.get("color_lights_mode") or "pulse").strip().lower()
            if c_mode in {"pulse", "calm"}:
                self._cfg["color_lights_mode"] = c_mode
        if "white_lights_mode" in raw:
            w_mode = str(raw.get("white_lights_mode") or "calm").strip().lower()
            if w_mode in {"calm", "pulse"}:
                self._cfg["white_lights_mode"] = w_mode
        if "ha_enabled" in raw:
            self._cfg["ha_enabled"] = bool(raw["ha_enabled"])
        if "ha_brightness_pct" in raw and raw["ha_brightness_pct"] is not None:
            self._cfg["ha_brightness_pct"] = max(10, min(100, int(raw["ha_brightness_pct"])))
        if "ha_url" in raw:
            new_ha_url = _normalize_private_ha_url(str(raw.get("ha_url") or ""))
            old_ha_url = str(self._cfg.get("ha_url") or "")
            raw_tok_in = str(raw.get("ha_token") or "").strip()
            if new_ha_url != old_ha_url and (not raw_tok_in or raw_tok_in == "********"):
                # Ny Home Assistant-adresse uten ny nøkkel -> nullstill nøkkel så den aldri sendes til fremmed vert
                if old_ha_url:
                    self._cfg["ha_token"] = ""
                    self._ha_lights = []
            self._cfg["ha_url"] = new_ha_url
        if "ha_token" in raw and raw.get("ha_token") != "********":
            tok = str(raw.get("ha_token") or "").strip()
            if tok and not _HA_TOKEN_RE.match(tok):
                raise ValueError("Ugyldig Home Assistant-tilgangsnøkkel.")
            self._cfg["ha_token"] = tok
        if "ha_entity_ids" in raw and isinstance(raw["ha_entity_ids"], list):
            clean_eids: list[str] = []
            for item in raw["ha_entity_ids"]:
                eid = str(item or "").strip().lower()
                if _HA_LIGHT_ENTITY_RE.match(eid) and eid not in clean_eids:
                    clean_eids.append(eid)
                if len(clean_eids) >= 16:
                    break
            self._cfg["ha_entity_ids"] = clean_eids

    def configure(self, raw: dict[str, Any], *, allow_ha_credentials: bool = False) -> dict[str, Any]:
        safe_raw = dict(raw)
        if not allow_ha_credentials:
            safe_raw.pop("ha_url", None)
            safe_raw.pop("ha_token", None)
            safe_raw.pop("ha_entity_ids", None)
        with self._lock:
            self._apply_cfg_locked(safe_raw)
            self._save_cfg_locked()
        self._twinkly_wake_event.set()
        self._hue_wake_event.set()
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

        has_valid_accent = bool(fallback_accent and fallback_accent.startswith("#") and len(fallback_accent) == 7)
        if clean_path and Path(clean_path).is_file() and not clean_path.lower().endswith(".svg"):
            pal = extract_cover_palette(clean_path)
            if pal == DEFAULT_PALETTE and has_valid_accent:
                pal = _accent_to_musical_palette(fallback_accent)
        elif has_valid_accent:
            pal = _accent_to_musical_palette(fallback_accent)
        else:
            pal = DEFAULT_PALETTE

        with self._lock:
            self._last_art_key = art_key
            self._palette = pal
        self._hue_wake_event.set()
        return pal

    def set_cinema_override(
        self,
        active: bool,
        *,
        bri_pct: int = 18,
        fx_enabled: bool | None = None,
        fx_intensity_pct: int | None = None,
        paused: bool = False,
    ) -> None:
        """Aktiverer eller avslutter midlertidig Kinomodus (rolig demping + valgfrie eksplosjons-/action-effektlys)."""
        clamped_bri = max(5, min(90, int(bri_pct or 18)))
        with self._lock:
            next_fx = self._cinema_fx_enabled if fx_enabled is None else bool(fx_enabled)
            next_int = (
                self._cinema_fx_intensity_pct
                if fx_intensity_pct is None
                else max(25, min(100, int(fx_intensity_pct)))
            )
            next_paused = bool(paused)
            if not active:
                next_paused = False
            changed = (
                (self._cinema_override_active != bool(active))
                or (self._cinema_bri_pct != clamped_bri)
                or (self._cinema_fx_enabled != next_fx)
                or (self._cinema_fx_intensity_pct != next_int)
                or (self._cinema_fx_paused != next_paused)
            )
            self._cinema_override_active = bool(active)
            self._cinema_bri_pct = clamped_bri
            self._cinema_fx_enabled = next_fx
            self._cinema_fx_intensity_pct = next_int
            self._cinema_fx_paused = next_paused
        if changed:
            self._twinkly_wake_event.set()
            self._hue_wake_event.set()

    def is_cinema_fx_active(self) -> bool:
        """Sann når film-eksplosjonslys (action/LFE-effekter) aktivt lytter eller pulserer."""
        now = time.monotonic()
        with self._lock:
            return bool(
                (self._cinema_override_active and self._cinema_fx_enabled and not self._cinema_fx_paused)
                or (now < self._browser_fx_until)
            )

    def trigger_cinema_fx_impulse(
        self,
        fx_kind: str = "explosion",
        strength: float = 0.85,
        color_hex: str = "",
    ) -> dict[str, Any]:
        """Utløser en umiddelbar eksplosjons-/lynpuls (fra nettleser-kinospiller eller testknapp)."""
        now = time.monotonic()
        with self._lock:
            if not self._cinema_override_active:
                self._browser_fx_until = max(self._browser_fx_until, now + 2.8)
        with self._music_lock:
            fx_snap = self._cinema_fx_detector.trigger_impulse(
                fx_kind=fx_kind,
                strength=strength,
                color_hex=color_hex,
                now=now,
            )
            self._cinema_fx_history.append((now, dict(fx_snap)))
            self._last_cinema_fx_sample_ts = now
        self._twinkly_wake_event.set()
        self._hue_wake_event.set()
        return fx_snap

    def _effective_active_palette_locked(self) -> tuple[tuple[str, str, str], bool, str]:
        """Returnerer (palett, skal_sende_lys, kilde_modus) basert på Kinomodus, Stemning, Nordisk Lydlandskap eller musikk."""
        if self._cinema_override_active or (time.monotonic() < self._browser_fx_until):
            return (CINEMA_CALM_PALETTE, True, "cinema")
        playing = bool(self._is_playing_cb()) if self._is_playing_cb else False
        ss_mode = str(self.soundscape.status().get("mode") or "off")
        mood_id = str(self._cfg.get("active_mood") or "off")
        mood_def = MOOD_PRESETS.get(mood_id)

        if mood_id != "off" and mood_def:
            if not mood_def.get("follow_album"):
                src_tag = "fireplace" if mood_id == "fireplace" else mood_id
                return (tuple(mood_def["palette"]), True, src_tag)
            if playing:
                return (self._palette, True, mood_id)
            return (tuple(mood_def["palette"]), True, mood_id)

        # Hvis et lydlandskap (Lun peis / Kystregn / Nattskog / Rilleglød) står på, skal stemningsfargen alltid gjelde!
        if ss_mode in SOUNDSCAPE_PALETTES:
            return (SOUNDSCAPE_PALETTES[ss_mode], True, ss_mode)
        if playing:
            return (self._palette, True, "media")
        return (self._palette, False, "idle")

    def status(self) -> dict[str, Any]:
        bass = float(self._get_bass_energy_cb()) if self._get_bass_energy_cb else 0.0
        with self._lock:
            self._bass_energy = round(max(0.0, min(1.0, bass)), 3)
            eff_pal, _active, _src_mode = self._effective_active_palette_locked()
            p0, p1, p2 = eff_pal
            r, g, b = _hex_to_rgb(p0)
            pub_cfg = {k: v for k, v in self._cfg.items() if k not in ("hue_app_key", "ha_token")}
            pub_cfg["hue_paired"] = bool(self._cfg.get("hue_app_key") and self._cfg.get("hue_bridge_ip"))
            pub_cfg["ha_paired"] = bool(self._cfg.get("ha_token") and self._cfg.get("ha_url"))
            mood_id = str(self._cfg.get("active_mood") or "off")
            mood_meta = MOOD_PRESETS.get(mood_id, MOOD_PRESETS["off"])
            selected_eids = list(self._cfg.get("ha_entity_ids") or [])
            return {
                "active_mood": "cinema" if self._cinema_override_active else mood_id,
                "active_mood_label": (
                    "Kinomodus + Eksplosjonslys"
                    if (self._cinema_override_active and self._cinema_fx_enabled)
                    else ("Kinomodus" if self._cinema_override_active else str(mood_meta["label_nb"]))
                ),
                "cinema_override_active": self._cinema_override_active,
                "cinema_fx_enabled": self._cinema_fx_enabled,
                "cinema_fx_intensity_pct": self._cinema_fx_intensity_pct,
                "palette": [p0, p1, p2],
                "primary_hex": p0,
                "secondary_hex": p1,
                "accent_hex": p2,
                "primary_rgb": [r, g, b],
                "bass_energy": self._bass_energy,
                "config": pub_cfg,
                "hue": {
                    "paired": bool(pub_cfg["hue_paired"]),
                    "enabled": bool(self._cfg.get("hue_enabled")),
                    "bridge_ip": str(self._cfg.get("hue_bridge_ip") or ""),
                    "bridge_name": str(self._cfg.get("hue_bridge_name") or ""),
                    "group_id": str(self._cfg.get("hue_group_id") or "0"),
                    "group_name": str(self._cfg.get("hue_group_name") or ""),
                    "brightness_pct": int(self._cfg.get("hue_brightness_pct") or 65),
                    "groups": list(self._hue_groups),
                    "discovered": list(self._hue_discovered),
                    "last_error": self._hue_last_error,
                },
                "ha": {
                    "paired": bool(pub_cfg["ha_paired"]),
                    "enabled": bool(self._cfg.get("ha_enabled")),
                    "url": str(self._cfg.get("ha_url") or ""),
                    "entity_ids": selected_eids,
                    "selected_count": len(selected_eids),
                    "brightness_pct": int(self._cfg.get("ha_brightness_pct") or 65),
                    "lights": list(self._ha_lights),
                    "last_error": self._ha_last_error,
                },
                "soundscape": self.soundscape.status(),
            }

    def discover_hue(self) -> dict[str, Any]:
        if self.is_simulator:
            sim_list = [{"ip": "192.168.1.50", "name": "Philips Hue (Simulator)", "bridge_id": "SIMHUE001", "model": "BSB002"}]
            with self._lock:
                self._hue_discovered = sim_list
                if not self._cfg.get("hue_bridge_ip"):
                    self._cfg["hue_bridge_ip"] = "192.168.1.50"
            return {"ok": True, "bridges": sim_list, "atmosphere": self.status()}

        bridges = discover_local_hue_bridges()
        with self._lock:
            self._hue_discovered = bridges
            if bridges and not self._cfg.get("hue_bridge_ip"):
                self._cfg["hue_bridge_ip"] = bridges[0]["ip"]
                self._cfg["hue_bridge_name"] = bridges[0].get("name") or "Philips Hue"
                self._save_cfg_locked()
        return {"ok": True, "bridges": bridges, "atmosphere": self.status()}

    def _fetch_hue_groups_and_caps(self, bridge_ip: str, app_key: str) -> list[dict[str, Any]]:
        if not _HUE_APP_KEY_RE.match(app_key):
            raise ValueError("Ugyldig Hue-applikasjonsnøkkel.")
        lights_raw = _hue_bridge_request(bridge_ip, "GET", f"/api/{app_key}/lights", timeout=2.5)
        caps: dict[str, str] = {}
        if isinstance(lights_raw, dict):
            for lid, lobj in lights_raw.items():
                if not _HUE_ID_RE.match(str(lid)) or not isinstance(lobj, dict):
                    continue
                st = lobj.get("state") or {}
                if isinstance(st, dict):
                    if "xy" in st:
                        caps[str(lid)] = "xy"
                    elif "ct" in st:
                        caps[str(lid)] = "ct"
                    else:
                        caps[str(lid)] = "bri"

        groups_raw = _hue_bridge_request(bridge_ip, "GET", f"/api/{app_key}/groups", timeout=2.5)
        if isinstance(groups_raw, list) and groups_raw and isinstance(groups_raw[0], dict) and "error" in groups_raw[0]:
            desc = str((groups_raw[0].get("error") or {}).get("description") or "Ugyldig nøkkel")
            raise PermissionError(f"Hue Bridge avviste tilgangen ({desc}). Par på nytt.")

        rooms: list[dict[str, Any]] = []
        if isinstance(groups_raw, dict):
            for gid, gobj in groups_raw.items():
                gid_str = str(gid).strip()
                if not _HUE_ID_RE.match(gid_str) or not isinstance(gobj, dict):
                    continue
                gtype = str(gobj.get("type") or "")
                if gtype not in ("Room", "Zone", "LightGroup"):
                    continue
                raw_lights = gobj.get("lights") if isinstance(gobj.get("lights"), list) else []
                clean_lights = [str(x) for x in raw_lights if _HUE_ID_RE.match(str(x))]
                if not clean_lights:
                    continue
                rooms.append(
                    {
                        "id": gid_str,
                        "name": str(gobj.get("name") or f"Rom {gid_str}")[:64],
                        "type": gtype,
                        "lights_count": len(clean_lights),
                        "lights": clean_lights,
                    }
                )

        rooms.sort(key=lambda r: (0 if r["type"] == "Room" else 1, r["name"].lower()))
        all_ids = sorted(caps.keys(), key=lambda x: int(x) if x.isdigit() else 999)
        rooms.append(
            {
                "id": "0",
                "name": "Alle Hue-lys",
                "type": "All",
                "lights_count": len(all_ids),
                "lights": all_ids,
            }
        )

        with self._lock:
            self._hue_light_caps = caps
            self._hue_groups = rooms
            self._hue_last_error = ""
            cur_gid = str(self._cfg.get("hue_group_id") or "0")
            valid_ids = {r["id"] for r in rooms}
            if cur_gid not in valid_ids or (cur_gid == "0" and len(rooms) > 1 and not self._cfg.get("hue_group_name")):
                pick = rooms[0]
                self._cfg["hue_group_id"] = pick["id"]
                self._cfg["hue_group_name"] = pick["name"]
            else:
                for r in rooms:
                    if r["id"] == cur_gid:
                        self._cfg["hue_group_name"] = r["name"]
                        break
            self._save_cfg_locked()
        return rooms

    def pair_hue_bridge(self, raw_ip: str = "") -> dict[str, Any]:
        with self._lock:
            target_ip = _validate_private_lan_ip(raw_ip or str(self._cfg.get("hue_bridge_ip") or ""), label="Hue Bridge-adresse")
        if not target_ip:
            found = discover_local_hue_bridges() if not self.is_simulator else []
            if found:
                target_ip = found[0]["ip"]
            else:
                raise ValueError("Skriv inn IP-adressen til Philips Hue Bridge (eller trykk «Søk» først).")

        if self.is_simulator:
            with self._lock:
                self._cfg["hue_bridge_ip"] = target_ip
                self._cfg["hue_app_key"] = "sim_hue_token_midio_12345"
                self._cfg["hue_bridge_name"] = "Philips Hue (Simulator)"
                self._cfg["hue_enabled"] = True
                self._hue_groups = [{"id": "1", "name": "Stue", "type": "Room", "lights_count": 3, "lights": ["1", "2", "3"]}]
                self._cfg["hue_group_id"] = "1"
                self._cfg["hue_group_name"] = "Stue"
                self._save_cfg_locked()
            return {"ok": True, "paired": True, "atmosphere": self.status()}

        resp = _hue_bridge_request(target_ip, "POST", "/api", payload={"devicetype": "midio#hifi"}, timeout=3.5)
        if isinstance(resp, list) and resp and isinstance(resp[0], dict):
            first = resp[0]
            if "error" in first:
                err_obj = first.get("error") or {}
                if int(err_obj.get("type") or 0) == 101:
                    return {
                        "ok": True,
                        "paired": False,
                        "needs_button_press": True,
                        "message": "Trykk én gang på den runde knappen oppå Philips Hue-boksen, og trykk deretter «Koble til» innen 30 sekunder.",
                        "atmosphere": self.status(),
                    }
                return {
                    "ok": False,
                    "error": f"Hue Bridge svarte: {err_obj.get('description') or 'Ukjent feil'}",
                    "atmosphere": self.status(),
                }
            succ = first.get("success") or {}
            app_key = str(succ.get("username") or "").strip()
            if _HUE_APP_KEY_RE.match(app_key):
                probe = _probe_hue_bridge_ip(target_ip, timeout=1.2)
                with self._lock:
                    self._cfg["hue_bridge_ip"] = target_ip
                    self._cfg["hue_app_key"] = app_key
                    self._cfg["hue_bridge_name"] = (probe or {}).get("name") or "Philips Hue"
                    self._cfg["hue_enabled"] = True
                    self._hue_last_error = ""
                    self._save_cfg_locked()
                try:
                    self._fetch_hue_groups_and_caps(target_ip, app_key)
                except Exception as exc:
                    logger.warning("Kunne ikke hente Hue-rom rett etter paring: %s", exc)
                self._hue_wake_event.set()
                return {"ok": True, "paired": True, "atmosphere": self.status()}

        return {"ok": False, "error": "Uventet svar fra Philips Hue Bridge.", "atmosphere": self.status()}

    def refresh_hue_groups(self) -> dict[str, Any]:
        with self._lock:
            ip = str(self._cfg.get("hue_bridge_ip") or "")
            key = str(self._cfg.get("hue_app_key") or "")
        if not ip or not key:
            raise ValueError("Philips Hue Bridge er ikke paret ennå.")
        if self.is_simulator:
            return {"ok": True, "groups": self._hue_groups, "atmosphere": self.status()}
        groups = self._fetch_hue_groups_and_caps(ip, key)
        return {"ok": True, "groups": groups, "atmosphere": self.status()}

    def unpair_hue_bridge(self) -> dict[str, Any]:
        with self._lock:
            self._cfg["hue_enabled"] = False
            self._cfg["hue_app_key"] = ""
            self._cfg["hue_group_name"] = ""
            self._hue_groups = []
            self._hue_light_caps = {}
            self._hue_last_error = ""
            self._save_cfg_locked()
        return {"ok": True, "atmosphere": self.status()}

    def _push_palette_to_hue(
        self,
        bridge_ip: str,
        app_key: str,
        group_id: str,
        palette: tuple[str, str, str],
        bri_254: int,
        transition_ds: int = 8,
        *,
        only_kind: str = "all",  # "all" | "color" | "white"
        brightness_only: bool = False,
    ) -> None:
        """Fordeler de 3 harmoniske palettfargene på lysene i valgt Hue-rom (eller gruppe-kall for store rom)."""
        if not _HUE_APP_KEY_RE.match(app_key) or not _HUE_ID_RE.match(group_id):
            return
        bri_clamped = max(1, min(254, int(bri_254)))
        with self._lock:
            grp = next((g for g in self._hue_groups if g.get("id") == group_id), None)
            caps = dict(self._hue_light_caps)

        light_ids = list(grp.get("lights") or []) if grp else []
        if only_kind in {"color", "white"} and light_ids:
            filtered = [
                lid
                for lid in light_ids
                if (caps.get(lid, "xy") == "xy") == (only_kind == "color")
            ]
            if not filtered:
                return
            for idx, lid in enumerate(filtered[:10]):
                hx = palette[idx % len(palette)]
                r, g, b = _hex_to_rgb(hx)
                vr, vg, vb = _vivid_smart_light_rgb(r, g, b)
                cap = caps.get(lid, "xy")
                state_body: dict[str, Any] = {"on": True, "bri": bri_clamped, "transitiontime": transition_ds}
                if not brightness_only:
                    if cap == "xy":
                        cx, cy = _rgb_to_hue_xy(vr, vg, vb)
                        state_body["xy"] = [cx, cy]
                    elif cap == "ct":
                        state_body["ct"] = _rgb_to_hue_ct(r, g, b)
                _hue_bridge_request(bridge_ip, "PUT", f"/api/{app_key}/lights/{lid}/state", payload=state_body, timeout=1.8)
            return

        # Hvis rommet har 1-6 lys, gi hver lampe sin nyanse fra 3-fargepaletten (ekte Ambilight/rom-harmoni!)
        if 1 <= len(light_ids) <= 6 and group_id != "0":
            for idx, lid in enumerate(light_ids):
                hx = palette[idx % len(palette)]
                r, g, b = _hex_to_rgb(hx)
                vr, vg, vb = _vivid_smart_light_rgb(r, g, b)
                cap = caps.get(lid, "xy")
                state_body = {"on": True, "bri": bri_clamped, "transitiontime": transition_ds}
                if not brightness_only:
                    if cap == "xy":
                        cx, cy = _rgb_to_hue_xy(vr, vg, vb)
                        state_body["xy"] = [cx, cy]
                    elif cap == "ct":
                        state_body["ct"] = _rgb_to_hue_ct(r, g, b)
                _hue_bridge_request(bridge_ip, "PUT", f"/api/{app_key}/lights/{lid}/state", payload=state_body, timeout=1.8)
        else:
            action_body: dict[str, Any] = {"on": True, "bri": bri_clamped, "transitiontime": transition_ds}
            if not brightness_only:
                r, g, b = _hex_to_rgb(palette[0])
                vr, vg, vb = _vivid_smart_light_rgb(r, g, b)
                cx, cy = _rgb_to_hue_xy(vr, vg, vb)
                action_body["xy"] = [cx, cy]
            _hue_bridge_request(bridge_ip, "PUT", f"/api/{app_key}/groups/{group_id}/action", payload=action_body, timeout=2.0)

    def test_hue_lights(self) -> dict[str, Any]:
        with self._lock:
            ip = str(self._cfg.get("hue_bridge_ip") or "")
            key = str(self._cfg.get("hue_app_key") or "")
            gid = str(self._cfg.get("hue_group_id") or "0")
            bri_pct = int(self._cfg.get("hue_brightness_pct") or 65)
            pal, _act, _mode = self._effective_active_palette_locked()
        if not ip or not key:
            raise ValueError("Philips Hue Bridge er ikke tilkoblet ennå.")
        if not self.is_simulator:
            if not self._hue_groups:
                self._fetch_hue_groups_and_caps(ip, key)
                with self._lock:
                    gid = str(self._cfg.get("hue_group_id") or "0")
            bri_254 = max(15, min(254, int(round((bri_pct / 100.0) * 254))))
            self._push_palette_to_hue(ip, key, gid, pal, bri_254, transition_ds=5)
        return {"ok": True, "atmosphere": self.status()}

    def connect_and_fetch_ha_lights(
        self,
        *,
        ha_url: str = "",
        ha_token: str = "",
        ha_entity_ids: list[str] | None = None,
        ha_enabled: bool | None = None,
    ) -> dict[str, Any]:
        """Lagrer Home Assistant URL/nøkkel (admin) og henter alle tilgjengelige lys og lysgrupper (light.*)."""
        updates: dict[str, Any] = {}
        if ha_url:
            updates["ha_url"] = ha_url
        if ha_token and ha_token != "********":
            updates["ha_token"] = ha_token
        if ha_entity_ids is not None:
            updates["ha_entity_ids"] = ha_entity_ids
        if ha_enabled is not None:
            updates["ha_enabled"] = bool(ha_enabled)
        if updates:
            with self._lock:
                self._apply_cfg_locked(updates)
                self._save_cfg_locked()
        return self.refresh_ha_lights()

    def refresh_ha_lights(self) -> dict[str, Any]:
        with self._lock:
            url = str(self._cfg.get("ha_url") or "")
            tok = str(self._cfg.get("ha_token") or "")
        if not url or not tok:
            raise ValueError("Skriv inn Home Assistant-adresse og tilgangsnøkkel først.")

        if self.is_simulator:
            sim_lights = [
                {"entity_id": "light.stue_tak", "name": "Stue Taklampe", "cap": "rgb", "state": "on", "is_group": True},
                {"entity_id": "light.sofa_led", "name": "Sofa LED-stripe", "cap": "rgb", "state": "on", "is_group": False},
                {"entity_id": "light.leselampe", "name": "Leselampe", "cap": "ct", "state": "off", "is_group": False},
            ]
            with self._lock:
                self._ha_lights = sim_lights
                self._ha_light_caps = {x["entity_id"]: x["cap"] for x in sim_lights}
                self._ha_last_error = ""
                if not self._cfg.get("ha_entity_ids"):
                    self._cfg["ha_entity_ids"] = ["light.stue_tak", "light.sofa_led"]
                self._cfg["ha_enabled"] = True
                self._save_cfg_locked()
            return {"ok": True, "lights": sim_lights, "atmosphere": self.status()}

        states_raw = _ha_api_request(url, tok, "GET", "/api/states", timeout=3.5)
        if not isinstance(states_raw, list):
            raise ConnectionError("Uventet svar fra Home Assistant /api/states.")

        lights: list[dict[str, Any]] = []
        caps: dict[str, str] = {}
        trans_map: dict[str, bool] = {}

        for item in states_raw:
            if not isinstance(item, dict):
                continue
            eid = str(item.get("entity_id") or "").strip().lower()
            if not _HA_LIGHT_ENTITY_RE.match(eid):
                continue
            attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
            st_val = str(item.get("state") or "off").lower()
            sup_modes = {
                str(m).lower()
                for m in (attrs.get("supported_color_modes") or [])
                if isinstance(m, str)
            }
            if sup_modes & {"rgb", "hs", "xy"}:
                cap = "rgb"
            elif "rgbw" in sup_modes:
                cap = "rgbw"
            elif "rgbww" in sup_modes:
                cap = "rgbww"
            elif "color_temp" in sup_modes:
                cap = "ct"
            elif "brightness" in sup_modes:
                cap = "bri"
            else:
                cap = "onoff"
            try:
                sup_feat = int(attrs.get("supported_features") or 0)
            except (TypeError, ValueError):
                sup_feat = 0
            trans_map[eid] = bool(sup_feat & 32)  # LightEntityFeature.TRANSITION
            is_grp = isinstance(attrs.get("entity_id"), list) and len(attrs.get("entity_id") or []) > 1
            fname = str(attrs.get("friendly_name") or eid.replace("light.", "").replace("_", " ").title())[:64]
            caps[eid] = cap
            lights.append(
                {
                    "entity_id": eid,
                    "name": fname,
                    "cap": ("rgb" if cap in ("rgb", "rgbw", "rgbww") else cap),
                    "raw_cap": cap,
                    "state": st_val,
                    "is_group": is_grp,
                }
            )

        lights.sort(
            key=lambda x: (
                1 if x["state"] == "unavailable" else 0,
                0 if x["is_group"] else 1,
                0 if x["cap"] == "rgb" else (1 if x["cap"] == "ct" else 2),
                x["name"].lower(),
            )
        )

        with self._lock:
            self._ha_lights = lights
            self._ha_light_caps = caps
            self._ha_light_trans = trans_map
            self._ha_last_error = ""
            if lights and not self._cfg.get("ha_enabled"):
                self._cfg["ha_enabled"] = True
            self._save_cfg_locked()
        self._hue_wake_event.set()
        return {"ok": True, "lights": lights, "atmosphere": self.status()}

    def unpair_ha_lights(self) -> dict[str, Any]:
        with self._lock:
            self._cfg["ha_enabled"] = False
            self._cfg["ha_token"] = ""
            self._cfg["ha_entity_ids"] = []
            self._ha_lights = []
            self._ha_light_caps = {}
            self._ha_light_trans = {}
            self._ha_last_error = ""
            self._save_cfg_locked()
        return {"ok": True, "atmosphere": self.status()}

    def _push_palette_to_ha(
        self,
        ha_url: str,
        ha_token: str,
        entity_ids: list[str],
        palette: tuple[str, str, str],
        bri_pct: int,
        transition_s: float = 1.1,
        *,
        include_brightness: bool = True,
        brightness_only: bool = False,
        skip_unavailable: bool = True,
    ) -> None:
        if not ha_url or not ha_token or not entity_ids:
            return
        clamped_pct = max(5, min(100, int(bri_pct)))
        with self._lock:
            caps = dict(self._ha_light_caps)
            trans_map = dict(self._ha_light_trans)
            state_map = {
                str(item.get("entity_id") or ""): str(item.get("state") or "")
                for item in self._ha_lights
                if isinstance(item, dict)
            }

        # Grupper identiske Zigbee/HA-nyttelaster i ett samlet API-kall så 9 hvite lamper ikke sendes én og én i kø!
        batched: list[tuple[dict[str, Any], list[str]]] = []
        sig_to_idx: dict[str, int] = {}

        for idx, eid in enumerate(entity_ids[:16]):
            if not _HA_LIGHT_ENTITY_RE.match(eid):
                continue
            if skip_unavailable and state_map.get(eid) == "unavailable":
                continue
            hx = palette[idx % len(palette)]
            r, g, b = _hex_to_rgb(hx)
            vr, vg, vb = _vivid_smart_light_rgb(r, g, b)
            cap = caps.get(eid, "rgb")
            allow_trans = trans_map.get(eid, False)
            params: dict[str, Any] = {}
            if brightness_only:
                if cap != "onoff":
                    params["brightness_pct"] = clamped_pct
            elif cap == "rgb":
                params["rgb_color"] = [vr, vg, vb]
                if include_brightness:
                    params["brightness_pct"] = clamped_pct
            elif cap == "rgbw":
                # Sett hvit-kanalen til 0 og bruk 100 % mettet RGB så RGBW-lys (f.eks. Twinkly) aldri vaskes ut til hvitt!
                params["rgbw_color"] = [vr, vg, vb, 0]
                if include_brightness:
                    params["brightness_pct"] = clamped_pct
            elif cap == "rgbww":
                params["rgbww_color"] = [vr, vg, vb, 0, 0]
                if include_brightness:
                    params["brightness_pct"] = clamped_pct
            elif cap == "ct":
                params["color_temp_kelvin"] = _rgb_to_kelvin(r, g, b)
                params["brightness_pct"] = clamped_pct
            elif cap == "bri":
                params["brightness_pct"] = clamped_pct

            if allow_trans and cap != "onoff":
                if transition_s <= 0.01:
                    # Eksplisitt transition=0 tvinger IKEA TRÅDFRI / Zigbee til øyeblikkelig skift uten 400 ms treg dimming
                    params["transition"] = 0
                else:
                    params["transition"] = round(transition_s, 1)

            sig = json.dumps(params, sort_keys=True)
            if sig in sig_to_idx:
                batched[sig_to_idx[sig]][1].append(eid)
            else:
                sig_to_idx[sig] = len(batched)
                batched.append((params, [eid]))

        for params, bucket_eids in batched:
            svc_body = dict(params)
            svc_body["entity_id"] = bucket_eids[0] if len(bucket_eids) == 1 else bucket_eids
            _ha_api_request(ha_url, ha_token, "POST", "/api/services/light/turn_on", payload=svc_body, timeout=2.5)

    def test_ha_lights(self) -> dict[str, Any]:
        with self._lock:
            url = str(self._cfg.get("ha_url") or "")
            tok = str(self._cfg.get("ha_token") or "")
            eids = list(self._cfg.get("ha_entity_ids") or [])
            bri_pct = int(self._cfg.get("ha_brightness_pct") or 65)
            pal, _act, _mode = self._effective_active_palette_locked()
        if not url or not tok:
            raise ValueError("Home Assistant er ikke koblet til med tilgangsnøkkel ennå.")
        if not eids:
            raise ValueError("Velg minst ett lys i listen først.")
        if not self.is_simulator:
            if not self._ha_light_caps:
                self.refresh_ha_lights()
            self._push_palette_to_ha(url, tok, eids, pal, bri_pct, transition_s=0.8, skip_unavailable=False)
        return {"ok": True, "atmosphere": self.status()}

    def _sample_live_audio_bands(self) -> tuple[float, float, float]:
        if self._get_audio_bands_cb:
            try:
                b_raw, m_raw, h_raw = self._get_audio_bands_cb()
                return (
                    max(0.0, min(1.0, float(b_raw))),
                    max(0.0, min(1.0, float(m_raw))),
                    max(0.0, min(1.0, float(h_raw))),
                )
            except Exception:
                pass
        if self._get_bass_energy_cb:
            try:
                b_val = max(0.0, min(1.0, float(self._get_bass_energy_cb())))
                return (b_val, b_val * 0.75, b_val * 0.45)
            except Exception:
                pass
        return (0.0, 0.0, 0.0)

    def _get_audio_lead_sec(self) -> float:
        if self._get_audio_lead_sec_cb:
            try:
                return max(0.0, min(3.2, float(self._get_audio_lead_sec_cb())))
            except Exception:
                pass
        return 0.0

    def _sample_music_state(self, now: float, delay_sec: float = 0.0) -> dict[str, Any]:
        # KРИTISK: Kall ALDRI eksterne daemon-callbacks mens self._lock eller self._music_lock holdes (unngår AB-BA vranglås)!
        with self._music_lock:
            need_sample = (now - self._last_music_sample_ts) >= 0.025 or not self._music_history

        snap: dict[str, Any] | None = None
        if need_sample:
            if self._get_audio_frame_cb:
                try:
                    cand = self._get_audio_frame_cb()
                    if isinstance(cand, dict):
                        snap = cand
                except Exception:
                    snap = None
            if snap is None:
                b, m, h = self._sample_live_audio_bands()
                snap = {"seq": int(now * 20), "spectrum": [b] * 4 + [m] * 9 + [h] * 11, "peak_l_db": -12.0 + b * 14.0}

        with self._music_lock:
            if snap is not None and ((now - self._last_music_sample_ts) >= 0.020 or not self._music_history):
                fresh = self._music_analyzer.update(snap, now)
                self._music_history.append((now, dict(fresh)))
                self._last_music_sample_ts = now
            if not self._music_history:
                return self._music_analyzer.state_dict()
            if delay_sec <= 0.035 or len(self._music_history) <= 1:
                return dict(self._music_history[-1][1])
            target_ts = now - delay_sec
            best_frame = self._music_history[0][1]
            for ts_item, fr_item in self._music_history:
                if ts_item <= target_ts:
                    best_frame = fr_item
                else:
                    break
            return dict(best_frame)

    def _sample_cinema_fx_state(self, now: float, delay_sec: float = 0.0) -> dict[str, Any]:
        """Henter 20 Hz eksplosjons-/action-analyse med tidsforsinkelse for perfekt leppesynk på AirPlay 2 + HDMI-TV."""
        with self._lock:
            browser_only = (not self._cinema_override_active) and (now < self._browser_fx_until)
        with self._music_lock:
            if browser_only and self._cinema_fx_history:
                # Nettleserpuls avtar mykt uten å overskrives av stille PipeWire-buss på verten
                if (now - self._last_cinema_fx_sample_ts) >= 0.050:
                    decayed = self._cinema_fx_detector.update({"seq": 0, "spectrum": []}, now)
                    self._cinema_fx_history.append((now, dict(decayed)))
                    self._last_cinema_fx_sample_ts = now
                return dict(self._cinema_fx_history[-1][1])
            need_sample = (now - self._last_cinema_fx_sample_ts) >= 0.025 or not self._cinema_fx_history

        snap: dict[str, Any] | None = None
        if need_sample and not browser_only:
            if self._get_audio_frame_cb:
                try:
                    cand = self._get_audio_frame_cb()
                    if isinstance(cand, dict):
                        snap = cand
                except Exception:
                    snap = None
            if snap is None:
                b, m, h = self._sample_live_audio_bands()
                snap = {"seq": int(now * 20), "spectrum": [b] * 4 + [m] * 10 + [h] * 10, "peak_l_db": -18.0 + b * 18.0}

        with self._music_lock:
            if snap is not None and ((now - self._last_cinema_fx_sample_ts) >= 0.020 or not self._cinema_fx_history):
                fresh = self._cinema_fx_detector.update(snap, now)
                self._cinema_fx_history.append((now, dict(fresh)))
                self._last_cinema_fx_sample_ts = now
            if not self._cinema_fx_history:
                return self._cinema_fx_detector.state_dict()
            if delay_sec <= 0.035 or len(self._cinema_fx_history) <= 1:
                return dict(self._cinema_fx_history[-1][1])
            target_ts = now - delay_sec
            best_frame = self._cinema_fx_history[0][1]
            for ts_item, fr_item in self._cinema_fx_history:
                if ts_item <= target_ts:
                    best_frame = fr_item
                else:
                    break
            return dict(best_frame)

    def _match_twinkly_targets(self, ha_eids: list[str], now: float) -> dict[str, dict[str, Any]]:
        """Knytter valgte Home Assistant RGBW/RGB-lys til eventuelle lokale Twinkly-kontrollere på samme LAN."""
        if not ha_eids:
            return {}
        if not self._twinkly_discovered or (now - self._twinkly_last_disc_ts) >= 60.0:
            self._twinkly_discovered = discover_local_twinkly_devices(timeout=0.65)
            self._twinkly_last_disc_ts = now
        if not self._twinkly_discovered:
            return {}

        with self._lock:
            ha_meta = {str(item.get("entity_id") or ""): item for item in self._ha_lights if isinstance(item, dict)}

        matched: dict[str, dict[str, Any]] = {}
        used_ips: set[str] = set()
        for eid in ha_eids:
            meta = ha_meta.get(eid) or {}
            fname = str(meta.get("name") or "").strip().lower()
            eid_tail = eid.split(".", 1)[-1].replace("_", " ").lower()
            for dev in self._twinkly_discovered:
                ip = str(dev.get("ip") or "")
                dname = str(dev.get("device_name") or "").strip().lower()
                if not ip or ip in used_ips:
                    continue
                if dname and (fname == dname or dname in fname or dname in eid_tail):
                    matched[eid] = dev
                    used_ips.add(ip)
                    break

        # Fallback: hvis kun 1 Twinkly finnes på LAN og brukeren har valgt et RGBW-lys (som Twinkly eksponerer i HA)
        if not matched and len(self._twinkly_discovered) == 1:
            dev0 = self._twinkly_discovered[0]
            for eid in ha_eids:
                meta = ha_meta.get(eid) or {}
                if str(meta.get("raw_cap") or "") == "rgbw":
                    matched[eid] = dev0
                    break
        return matched

    @staticmethod
    def _render_twinkly_frame(
        sess: TwinklyRealtimeSession,
        src_mode: str,
        pal: tuple[str, str, str],
        ana: dict[str, Any],
        party_ring: list[str],
        frame_no: int,
    ) -> bytes:
        n = sess.num_leds
        bpl = sess.bytes_per_led
        buf = bytearray(n * bpl)
        coords = sess.coords
        bass = float(ana.get("bass", 0.0))
        mid = float(ana.get("mid", 0.0))
        high = float(ana.get("high", 0.0))
        lvl = float(ana.get("level", 0.0))
        pk_h = float(ana.get("peak_hold", 0.12))
        b_flash = float(ana.get("beat_flash", 0.0))
        b_cnt = int(ana.get("beat_count", 0))
        wave = float(ana.get("wave_pos", 2.0))

        if src_mode == "cinema":
            # Kinomodus med Eksplosjonslys på 2D/3D Twinkly:
            # Stille scener hviler i rolig, dyp ravglød; eksplosjoner og lyn sender ut en 3D-sjokkbølge fra sentrum!
            flash = float(ana.get("flash", 0.0))
            rumble = float(ana.get("rumble", 0.0))
            fx_wave = float(ana.get("wave_pos", 2.0))
            fx_pal = ana.get("palette") or CINEMA_CALM_PALETTE
            fx_kind = str(ana.get("fx_kind") or "calm")
            calm_c = _vivid_smart_light_rgb(*_hex_to_rgb(CINEMA_CALM_PALETTE[0]))
            p_c0 = _vivid_smart_light_rgb(*_hex_to_rgb(fx_pal[0]))
            p_c1 = _vivid_smart_light_rgb(*_hex_to_rgb(fx_pal[1]))
            p_c2 = _vivid_smart_light_rgb(*_hex_to_rgb(fx_pal[2]))
            for i in range(n):
                xn, yn = coords[i]
                rad = math.hypot(xn - 0.5, yn - 0.42) * 1.45
                shock = max(0.0, 1.0 - abs(rad - fx_wave) / 0.28) if fx_wave <= 1.5 else 0.0
                fireball = flash * max(0.18, 1.0 - rad * 0.55)
                ember_col = rumble * max(0.15, 1.0 - yn * 0.65)
                spark = (
                    0.95
                    if (flash > 0.35 and ((i * 67 + frame_no * 13) % 31 == 0))
                    else 0.0
                )
                energy = min(1.0, max(fireball, shock * flash * 1.08, ember_col * 0.85, spark * flash))
                if energy <= 0.04:
                    cr, cg, cb = calm_c
                    lit = 0.14
                else:
                    if spark > 0.5 or (fx_kind == "flash" and flash > 0.3):
                        cr, cg, cb = p_c0
                    elif shock >= fireball and shock > 0.35:
                        cr, cg, cb = p_c1
                    elif energy >= 0.45:
                        cr, cg, cb = p_c0 if rad < 0.35 else p_c1
                    else:
                        cr, cg, cb = p_c2
                    lit = max(0.14, min(1.0, 0.14 + energy * 0.86))
                off = i * bpl
                if bpl == 4:
                    buf[off] = 0
                    buf[off + 1] = int(cr * lit)
                    buf[off + 2] = int(cg * lit)
                    buf[off + 3] = int(cb * lit)
                else:
                    buf[off] = int(cr * lit)
                    buf[off + 1] = int(cg * lit)
                    buf[off + 2] = int(cb * lit)
            return bytes(buf)

        if src_mode == "party_pulse":
            nr = max(1, len(party_ring))
            c0 = _vivid_smart_light_rgb(*_hex_to_rgb(party_ring[b_cnt % nr]))
            c1 = _vivid_smart_light_rgb(*_hex_to_rgb(party_ring[(b_cnt + 2) % nr]))
            c2 = _vivid_smart_light_rgb(*_hex_to_rgb(party_ring[(b_cnt + 4) % nr]))
            pat = b_cnt % 4
            bar_lim = 0.12 + 0.88 * min(1.0, lvl * 1.15 + b_flash * 0.35)
            for i in range(n):
                xn, yn = coords[i]
                if pat == 0:
                    dist = abs(yn - wave)
                elif pat == 1:
                    dist = abs(math.hypot(xn - 0.5, yn - 0.45) * 1.45 - wave)
                elif pat == 2:
                    dist = abs(xn - wave)
                else:
                    dist = abs((1.0 - xn) - wave)
                shock = max(0.0, 1.0 - (dist / 0.22)) if wave <= 1.35 else 0.0
                body = (0.88 * b_flash + 0.52 * bass) * (1.0 if yn <= bar_lim else 0.18)
                sparkle = 0.96 if (high > 0.48 and ((i * 73 + b_cnt * 19 + (frame_no >> 1) * 7) % 29 == 0)) else 0.0
                lit = max(0.03, min(1.0, max(body, shock * 0.96, sparkle)))
                if sparkle > 0.5:
                    cr, cg, cb = c2
                elif shock > body:
                    cr, cg, cb = c1
                else:
                    cr, cg, cb = c0
                off = i * bpl
                if bpl == 4:
                    buf[off] = 0
                    buf[off + 1] = int(cr * lit)
                    buf[off + 2] = int(cg * lit)
                    buf[off + 3] = int(cb * lit)
                else:
                    buf[off] = int(cr * lit)
                    buf[off + 1] = int(cg * lit)
                    buf[off + 2] = int(cb * lit)
            return bytes(buf)

        # Følg musikken (album_glow): Levende 3-bånds VU-søyle opp langs treet (bass nederst, vokal i midten, diskant i toppen)
        c0 = _vivid_smart_light_rgb(*_hex_to_rgb(pal[0]))
        c1 = _vivid_smart_light_rgb(*_hex_to_rgb(pal[1]))
        c2 = _vivid_smart_light_rgb(*_hex_to_rgb(pal[2]))
        bar_h = 0.07 + 0.93 * min(1.0, lvl * 1.12 + b_flash * 0.22)
        crest_h = max(bar_h, min(1.0, 0.07 + 0.93 * pk_h * 1.08))

        for i in range(n):
            _xn, yn = coords[i]
            if yn < 0.36:
                t = yn / 0.36
                cr = int(c0[0] * (1.0 - t) + c1[0] * t)
                cg = int(c0[1] * (1.0 - t) + c1[1] * t)
                cb = int(c0[2] * (1.0 - t) + c1[2] * t)
                band_e = bass
            elif yn < 0.72:
                t = (yn - 0.36) / 0.36
                cr = int(c1[0] * (1.0 - t) + c2[0] * t)
                cg = int(c1[1] * (1.0 - t) + c2[1] * t)
                cb = int(c1[2] * (1.0 - t) + c2[2] * t)
                band_e = mid
            else:
                cr, cg, cb = c2
                band_e = high

            if yn <= bar_h:
                lit = min(1.0, 0.36 + 0.64 * band_e + b_flash * 0.24)
            elif abs(yn - crest_h) <= 0.048:
                cr, cg, cb = c2
                lit = 0.86
            else:
                lit = 0.02

            if wave <= 1.15 and abs(yn - wave) < 0.09:
                lit = min(1.0, lit + 0.45 * (1.0 - abs(yn - wave) / 0.09))
            if high > 0.55 and yn > 0.55 and ((i * 53 + (frame_no >> 1) * 11) % 37 == 0):
                cr, cg, cb = c2
                lit = max(lit, 0.92)

            off = i * bpl
            if bpl == 4:
                buf[off] = 0
                buf[off + 1] = int(cr * lit)
                buf[off + 2] = int(cg * lit)
                buf[off + 3] = int(cb * lit)
            else:
                buf[off] = int(cr * lit)
                buf[off + 1] = int(cg * lit)
                buf[off + 2] = int(cb * lit)
        return bytes(buf)

    def _twinkly_rt_loop(self) -> None:
        """Strømmer 20 FPS sanntids musikk- og rytmelys over UDP 7777 direkte til Twinkly når Følg musikken / Fest & Rytme spiller."""
        sessions: dict[str, TwinklyRealtimeSession] = {}
        udp_sock: socket.socket | None = None
        frame_no = 0
        try:
            udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            while not self._stop_event.is_set():
                with self._lock:
                    ha_en = bool(
                        self._cfg.get("ha_enabled")
                        and self._cfg.get("ha_url")
                        and self._cfg.get("ha_token")
                        and self._cfg.get("ha_entity_ids")
                    )
                    ha_eids = list(self._cfg.get("ha_entity_ids") or [])
                    ha_bri_pct = int(self._cfg.get("ha_brightness_pct") or 72)
                    pal, should_drive, src_mode = self._effective_active_palette_locked()
                    need_ha_caps = ha_en and not self._ha_light_caps
                    cinema_fx_live = (
                        (self._cinema_override_active and self._cinema_fx_enabled and not self._cinema_fx_paused)
                        or (time.monotonic() < self._browser_fx_until)
                    )
                    cinema_fx_int = int(self._cinema_fx_intensity_pct or 85)

                playing_now = bool(self._is_playing_cb()) if self._is_playing_cb else False
                want_rt = bool(
                    not self.is_simulator
                    and ha_en
                    and should_drive
                    and (
                        (playing_now and src_mode in {"album_glow", "party_pulse"})
                        or (src_mode == "cinema" and cinema_fx_live and (playing_now or time.monotonic() < self._browser_fx_until))
                    )
                )

                if not want_rt:
                    if sessions:
                        for sess in sessions.values():
                            sess.exit_rt()
                        sessions.clear()
                        with self._lock:
                            self._twinkly_active_eids.clear()
                        self._hue_wake_event.set()
                    self._twinkly_wake_event.wait(0.6)
                    self._twinkly_wake_event.clear()
                    continue

                if need_ha_caps:
                    try:
                        self.refresh_ha_lights()
                    except Exception:
                        pass

                now = time.monotonic()
                targets = self._match_twinkly_targets(ha_eids, now)
                if not targets:
                    with self._lock:
                        self._twinkly_active_eids.clear()
                    self._twinkly_wake_event.wait(2.0)
                    self._twinkly_wake_event.clear()
                    continue

                # Rydd bort økter for lys som ble fravalgt
                for old_eid in list(sessions.keys()):
                    if old_eid not in targets:
                        sessions[old_eid].exit_rt()
                        del sessions[old_eid]

                active_now: set[str] = set()
                for eid, dev in targets.items():
                    sess = sessions.get(eid)
                    if sess is None or sess.ip != dev.get("ip"):
                        if sess is not None:
                            sess.exit_rt()
                        sess = TwinklyRealtimeSession(dev)
                        sessions[eid] = sess
                    try:
                        rt_bri = max(45, cinema_fx_int) if src_mode == "cinema" else ha_bri_pct
                        if sess.ensure_rt_alive(rt_bri, now):
                            active_now.add(eid)
                    except Exception:
                        pass

                with self._lock:
                    self._twinkly_active_eids = set(active_now)

                if not active_now:
                    self._twinkly_wake_event.wait(1.5)
                    self._twinkly_wake_event.clear()
                    continue

                lead_sec = self._get_audio_lead_sec()
                ana = (
                    self._sample_cinema_fx_state(now, delay_sec=lead_sec)
                    if src_mode == "cinema"
                    else self._sample_music_state(now, delay_sec=lead_sec)
                )
                party_ring: list[str] = []
                for cand in (
                    pal[0],
                    PARTY_PULSE_COLORS[0],
                    PARTY_PULSE_COLORS[3],
                    pal[1],
                    PARTY_PULSE_COLORS[4],
                    PARTY_PULSE_COLORS[2],
                    pal[2],
                    PARTY_PULSE_COLORS[1],
                    PARTY_PULSE_COLORS[5],
                ):
                    if cand and cand not in party_ring:
                        party_ring.append(cand)
                if not party_ring:
                    party_ring = list(PARTY_PULSE_COLORS)

                frame_no += 1
                for eid in active_now:
                    sess = sessions.get(eid)
                    if sess is None:
                        continue
                    try:
                        raw_frame = self._render_twinkly_frame(sess, src_mode, pal, ana, party_ring, frame_no)
                        sess.send_frame(udp_sock, raw_frame)
                    except OSError:
                        pass

                elapsed = time.monotonic() - now
                self._stop_event.wait(max(0.012, 0.050 - elapsed))
        finally:
            for sess in sessions.values():
                try:
                    sess.exit_rt()
                except Exception:
                    pass
            with self._lock:
                self._twinkly_active_eids.clear()
            if udp_sock is not None:
                try:
                    udp_sock.close()
                except OSError:
                    pass

    @staticmethod
    def _build_musical_color_ring(pal: tuple[str, str, str], src_mode: str) -> list[str]:
        """Bygger en distinkt, harmonisk fargering for taktslag slik at hvert slag gir tydelig fargeutslag (null tilfeldig flimring)."""
        if src_mode == "party_pulse":
            raw_candidates = [
                pal[0],
                PARTY_PULSE_COLORS[0],
                PARTY_PULSE_COLORS[3],
                pal[1],
                PARTY_PULSE_COLORS[4],
                PARTY_PULSE_COLORS[2],
                pal[2],
                PARTY_PULSE_COLORS[1],
                PARTY_PULSE_COLORS[5],
            ]
        else:
            raw_candidates = [pal[0], pal[1], pal[2]]
            # Hvis cover-/stasjonsfargene ligger svært tett på fargehjulet (f.eks. tre oransjetoner uten låtcover),
            # legg til to harmoniske kontrastfarger (triadisk/komplementær) så taktslagene blir levende og tydelige.
            hues: list[float] = []
            for hx in raw_candidates:
                r, g, b = _hex_to_rgb(hx)
                h, _s, _v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
                hues.append(h)
            max_dist = 0.0
            for i in range(len(hues)):
                for j in range(i + 1, len(hues)):
                    d = abs(hues[i] - hues[j])
                    max_dist = max(max_dist, min(d, 1.0 - d))
            if max_dist < 0.16:
                base_h = hues[0] if hues else 0.10
                for shift in (0.28, 0.54, 0.80):
                    cr, cg, cb = colorsys.hsv_to_rgb((base_h + shift) % 1.0, 0.96, 0.98)
                    raw_candidates.append(_rgb_to_hex(int(round(cr * 255)), int(round(cg * 255)), int(round(cb * 255))))

        ring: list[str] = []
        for cand in raw_candidates:
            if not cand:
                continue
            if ring:
                r1, g1, b1 = _hex_to_rgb(ring[-1])
                r2, g2, b2 = _hex_to_rgb(cand)
                h1, _s1, _v1 = colorsys.rgb_to_hsv(r1 / 255.0, g1 / 255.0, b1 / 255.0)
                h2, _s2, _v2 = colorsys.rgb_to_hsv(r2 / 255.0, g2 / 255.0, b2 / 255.0)
                hd = abs(h1 - h2)
                if min(hd, 1.0 - hd) < 0.06 and len(raw_candidates) > 3:
                    continue
            if cand not in ring:
                ring.append(cand)
        return ring if ring else list(PARTY_PULSE_COLORS)

    @classmethod
    def _compute_rhythm_actions(
        cls,
        *,
        src_mode: str,
        pal: tuple[str, str, str],
        ana: dict[str, Any],
        playing_now: bool,
        now: float,
        color_mode: str,
        white_mode: str,
        base_bri_pct: int,
        state: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Beregner taktsynkronisert lyspuls (Peak på slag + markant Dip mellom slag) for fargelys og hvite lys."""
        beat_count = int(ana.get("beat_count", 0))
        beat_flash = float(ana.get("beat_flash", 0.0))
        bass = float(ana.get("bass", 0.0))
        prev_bc = int(state.get("last_beat_count", -1))

        if prev_bc < 0:
            state["last_beat_count"] = beat_count
            has_new_beat = bool(playing_now and ana.get("beat_hit"))
        else:
            has_new_beat = bool(
                playing_now
                and ((beat_count > prev_bc and beat_flash >= 0.30) or bool(ana.get("beat_hit")))
            )
            state["last_beat_count"] = beat_count

        color_action: dict[str, Any] | None = None
        white_action: dict[str, Any] | None = None

        # 1. Fargelys (RGB / RGBW / RGBWW / Hue xy)
        if color_mode == "calm":
            calm_c_sig = f"calm:{src_mode}:{pal[0]}:{pal[1]}:{pal[2]}:{base_bri_pct}"
            if state.get("last_color_pal_sig") != calm_c_sig:
                state["last_color_pal_sig"] = calm_c_sig
                state["color_in_peak"] = False
                color_action = {
                    "palette": pal,
                    "bri_pct": base_bri_pct,
                    "transition_s": 0.9,
                    "brightness_only": False,
                    "include_brightness": True,
                }
        else:
            ring = cls._build_musical_color_ring(pal, src_mode)
            nr = max(1, len(ring))
            dip_pct = max(8, min(42, int(round(base_bri_pct * (0.20 if src_mode == "party_pulse" else 0.30)))))
            peak_scale = (0.95 + 0.10 * bass) if src_mode == "party_pulse" else (0.88 + 0.12 * bass)
            peak_pct = min(100, max(dip_pct + 18, int(round(base_bri_pct * peak_scale))))
            last_cb_ts = float(state.get("last_color_beat_ts", 0.0))
            in_peak = bool(state.get("color_in_peak", False))
            pulse_sig = f"pulse:{src_mode}:{pal[0]}:{pal[1]}:{pal[2]}:{base_bri_pct}:{playing_now}"

            if has_new_beat and (now - last_cb_ts) >= 0.34:
                c_idx = (int(state.get("color_idx", 0)) + 1) % nr
                state["color_idx"] = c_idx
                state["color_in_peak"] = True
                state["last_color_beat_ts"] = now
                state["last_color_pal_sig"] = pulse_sig
                beat_pal = (ring[c_idx % nr], ring[(c_idx + 1) % nr], ring[(c_idx + 2) % nr])
                color_action = {
                    "palette": beat_pal,
                    "bri_pct": peak_pct,
                    "transition_s": 0.0,
                    "brightness_only": False,
                    "include_brightness": True,
                }
            elif in_peak and (now - last_cb_ts) >= 0.18:
                c_idx = int(state.get("color_idx", 0)) % nr
                state["color_in_peak"] = False
                beat_pal = (ring[c_idx % nr], ring[(c_idx + 1) % nr], ring[(c_idx + 2) % nr])
                color_action = {
                    "palette": beat_pal,
                    "bri_pct": dip_pct,
                    "transition_s": 0.0,
                    "brightness_only": True,
                    "include_brightness": True,
                }
            elif not in_peak and state.get("last_color_pal_sig") != pulse_sig:
                c_idx = int(state.get("color_idx", 0)) % nr
                state["last_color_pal_sig"] = pulse_sig
                beat_pal = (ring[c_idx % nr], ring[(c_idx + 1) % nr], ring[(c_idx + 2) % nr])
                rest_pct = dip_pct if playing_now else base_bri_pct
                color_action = {
                    "palette": beat_pal,
                    "bri_pct": rest_pct,
                    "transition_s": 0.35,
                    "brightness_only": False,
                    "include_brightness": True,
                }

        # 2. Hvite lys (fargetemperatur ct / dimbare bri)
        ambient_pal = ("#ea580c", "#ea580c", "#ea580c") if src_mode == "party_pulse" else ("#f59e0b", "#f59e0b", "#f59e0b")
        if white_mode == "pulse":
            w_dip = max(8, min(34, int(round(base_bri_pct * (0.18 if src_mode == "party_pulse" else 0.26)))))
            w_peak = min(100, max(w_dip + 22, int(round(base_bri_pct * (0.95 if src_mode == "party_pulse" else 0.86)))))
            last_wb_ts = float(state.get("last_white_beat_ts", 0.0))
            w_in_peak = bool(state.get("white_in_peak", False))
            init_sig = f"pulse_init:{src_mode}:{base_bri_pct}:{playing_now}"
            already_init = state.get("last_white_sig") == init_sig

            if has_new_beat and (now - last_wb_ts) >= 0.42:
                state["white_in_peak"] = True
                state["last_white_beat_ts"] = now
                state["last_white_sig"] = init_sig
                white_action = {
                    "palette": ambient_pal,
                    "bri_pct": w_peak,
                    "transition_s": 0.0,
                    "brightness_only": already_init,
                }
            elif w_in_peak and (now - last_wb_ts) >= 0.20:
                state["white_in_peak"] = False
                white_action = {
                    "palette": ambient_pal,
                    "bri_pct": w_dip,
                    "transition_s": 0.0,
                    "brightness_only": True,
                }
            elif not w_in_peak and not already_init:
                state["last_white_sig"] = init_sig
                white_action = {
                    "palette": ambient_pal,
                    "bri_pct": (w_dip if playing_now else base_bri_pct),
                    "transition_s": 0.35,
                    "brightness_only": False,
                }
        else:
            ambient_pct = (
                max(12, min(38, int(round(base_bri_pct * 0.26))))
                if src_mode == "party_pulse"
                else max(18, min(58, int(round(base_bri_pct * 0.52))))
            )
            calm_w_sig = f"calm:{src_mode}:{ambient_pct}"
            if state.get("last_white_sig") != calm_w_sig:
                state["last_white_sig"] = calm_w_sig
                state["white_in_peak"] = False
                white_action = {
                    "palette": ambient_pal,
                    "bri_pct": ambient_pct,
                    "transition_s": 0.9,
                    "brightness_only": False,
                }

        return color_action, white_action

    @classmethod
    def _compute_cinema_fx_actions(
        cls,
        *,
        fx: dict[str, Any],
        now: float,
        base_bri_pct: int,
        intensity_pct: int,
        state: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Beregner 0 ms eksplosjons-/lynblaff + glødende tilbakevending til dempet Kinomodus for Hue og Home Assistant."""
        hit_cnt = int(fx.get("hit_count", 0))
        prev_hc = int(state.get("last_hit_count", -1))
        flash = float(fx.get("flash", 0.0))
        rumble = float(fx.get("rumble", 0.0))
        fx_kind = str(fx.get("fx_kind") or "calm")
        fx_pal = tuple(fx.get("palette") or CINEMA_EXPLOSION_PEAK_PALETTE)
        fx_scale = max(0.25, min(1.0, int(intensity_pct or 85) / 100.0))

        if prev_hc < 0:
            state["last_hit_count"] = hit_cnt
            has_new_hit = bool(fx.get("hit"))
        else:
            has_new_hit = bool((hit_cnt > prev_hc and flash >= 0.30) or fx.get("hit"))
            state["last_hit_count"] = hit_cnt

        in_blast = bool(state.get("in_blast", False))
        last_blast_ts = float(state.get("last_blast_ts", 0.0))
        calm_sig = f"calm_cinema:{base_bri_pct}"

        # 1. Brå eksplosjon / skudd / lyn -> umiddelbart 0 ms lysglimt!
        if has_new_hit and (now - last_blast_ts) >= 0.28:
            boost = int(round((82 - base_bri_pct) * fx_scale * max(0.65, flash)))
            peak_bri = max(base_bri_pct + 24, min(100, base_bri_pct + boost))
            white_peak = max(base_bri_pct + 18, min(96, int(round(peak_bri * 0.88))))
            state["in_blast"] = True
            state["blast_kind"] = fx_kind
            state["last_blast_ts"] = now
            state["settled_sig"] = ""
            c_act = {
                "palette": fx_pal,
                "bri_pct": peak_bri,
                "transition_s": 0.0,
                "brightness_only": False,
                "include_brightness": True,
            }
            w_pal = ("#e0f2fe", "#e0f2fe", "#e0f2fe") if fx_kind == "flash" else ("#ffedd5", "#ffedd5", "#ffedd5")
            w_act = {
                "palette": w_pal,
                "bri_pct": white_peak,
                "transition_s": 0.0,
                "brightness_only": False,
            }
            return c_act, w_act

        # 2. Etterdønning / tilbakevending til rolig 18 % kinomørke når smellen legger seg
        hold_dur = 0.16 if state.get("blast_kind") == "flash" else (0.48 if rumble >= 0.35 else 0.26)
        if in_blast and (now - last_blast_ts) >= hold_dur:
            if rumble >= 0.42 and not state.get("in_rumble_tail") and (now - last_blast_ts) < 1.35:
                # Mellomtrinn med dyp glødende brannglød under langvarig eksplosjonsromling
                state["in_rumble_tail"] = True
                tail_bri = max(base_bri_pct + 10, min(72, int(round(base_bri_pct + 34 * rumble * fx_scale))))
                return (
                    {
                        "palette": CINEMA_EXPLOSION_TAIL_PALETTE,
                        "bri_pct": tail_bri,
                        "transition_s": 0.3,
                        "brightness_only": False,
                        "include_brightness": True,
                    },
                    {
                        "palette": CINEMA_CALM_PALETTE,
                        "bri_pct": max(base_bri_pct, int(round(tail_bri * 0.7))),
                        "transition_s": 0.3,
                        "brightness_only": True,
                    },
                )
            state["in_blast"] = False
            state["in_rumble_tail"] = False
            state["settled_sig"] = calm_sig
            fade_s = 0.25 if state.get("blast_kind") == "flash" else 0.75
            return (
                {
                    "palette": CINEMA_CALM_PALETTE,
                    "bri_pct": base_bri_pct,
                    "transition_s": fade_s,
                    "brightness_only": False,
                    "include_brightness": True,
                },
                {
                    "palette": CINEMA_CALM_PALETTE,
                    "bri_pct": base_bri_pct,
                    "transition_s": fade_s,
                    "brightness_only": False,
                },
            )

        # 3. Første gangs myk innfading til rolig kinolys (0 trafikk under vanlige dialogscener!)
        if not in_blast and state.get("settled_sig") != calm_sig:
            state["settled_sig"] = calm_sig
            return (
                {
                    "palette": CINEMA_CALM_PALETTE,
                    "bri_pct": base_bri_pct,
                    "transition_s": 0.9,
                    "brightness_only": False,
                    "include_brightness": True,
                },
                {
                    "palette": CINEMA_CALM_PALETTE,
                    "bri_pct": base_bri_pct,
                    "transition_s": 0.9,
                    "brightness_only": False,
                },
            )

        return None, None

    def _hue_loop(self) -> None:
        last_sent_sig = ""
        last_sent_bri = -100
        last_sent_ts = 0.0
        last_ha_sig = ""
        last_ha_bri = -100
        last_ha_ts = 0.0
        ember_phase = 0.0
        last_src_mode = ""
        ha_rhythm_state: dict[str, Any] = {}
        hue_rhythm_state: dict[str, Any] = {}
        last_eids_key = ""
        wait_sec = 0.85

        while not self._stop_event.is_set():
            self._hue_wake_event.wait(wait_sec)
            self._hue_wake_event.clear()
            if self._stop_event.is_set():
                break

            with self._lock:
                hue_en = bool(self._cfg.get("hue_enabled") and self._cfg.get("hue_bridge_ip") and self._cfg.get("hue_app_key"))
                ip = str(self._cfg.get("hue_bridge_ip") or "")
                key = str(self._cfg.get("hue_app_key") or "")
                gid = str(self._cfg.get("hue_group_id") or "0")
                saved_hue_bri_pct = int(self._cfg.get("hue_brightness_pct") or 65)
                ha_en = bool(
                    self._cfg.get("ha_enabled")
                    and self._cfg.get("ha_url")
                    and self._cfg.get("ha_token")
                    and self._cfg.get("ha_entity_ids")
                )
                ha_url = str(self._cfg.get("ha_url") or "")
                ha_tok = str(self._cfg.get("ha_token") or "")
                ha_eids = list(self._cfg.get("ha_entity_ids") or [])
                saved_ha_bri_pct = int(self._cfg.get("ha_brightness_pct") or saved_hue_bri_pct or 65)
                cinema_on = bool(self._cinema_override_active or (time.monotonic() < self._browser_fx_until))
                cinema_bri = int(self._cinema_bri_pct or 18)
                cinema_fx_live = bool(
                    (self._cinema_override_active and self._cinema_fx_enabled and not self._cinema_fx_paused)
                    or (time.monotonic() < self._browser_fx_until)
                )
                cinema_fx_int = int(self._cinema_fx_intensity_pct or 85)
                bri_pct = cinema_bri if cinema_on else saved_hue_bri_pct
                ha_bri_pct = cinema_bri if cinema_on else saved_ha_bri_pct
                bass_on = False if cinema_on else bool(self._cfg.get("wled_bass_reactive"))
                color_mode = "calm" if cinema_on else str(self._cfg.get("color_lights_mode") or "pulse")
                white_mode = "calm" if cinema_on else str(self._cfg.get("white_lights_mode") or "calm")
                pal, should_drive, src_mode = self._effective_active_palette_locked()
                need_groups = hue_en and not self._hue_groups
                need_ha_caps = ha_en and not self._ha_light_caps
                twinkly_active_eids = set(self._twinkly_active_eids)

            prev_src_mode = last_src_mode
            eids_key = f"{gid}:{','.join(ha_eids)}:{','.join(sorted(twinkly_active_eids))}:{int(cinema_fx_live)}"
            mode_just_changed = (src_mode != last_src_mode) or (eids_key != last_eids_key)
            if mode_just_changed:
                last_src_mode = src_mode
                last_eids_key = eids_key
                ha_rhythm_state.clear()
                hue_rhythm_state.clear()
                last_sent_sig = ""
                last_ha_sig = ""

            # Når Kinomodus avsluttes og ingen annen stemning driver lysene videre, løft lyset mykt tilbake til normal styrke!
            if prev_src_mode == "cinema" and src_mode != "cinema" and not should_drive and not self.is_simulator:
                restore_pal = ("#f59e0b", "#d97706", "#fbbf24")
                if hue_en:
                    try:
                        r_bri = max(15, min(254, int(round((saved_hue_bri_pct / 100.0) * 254))))
                        self._push_palette_to_hue(ip, key, gid, restore_pal, r_bri, transition_ds=12, brightness_only=True)
                    except Exception:
                        pass
                if ha_en:
                    try:
                        self._push_palette_to_ha(ha_url, ha_tok, ha_eids, restore_pal, saved_ha_bri_pct, transition_s=1.2, brightness_only=True)
                    except Exception:
                        pass

            playing_now = bool(self._is_playing_cb()) if self._is_playing_cb else False
            is_rhythm_mood = src_mode in {"party_pulse", "album_glow"}
            is_cinema_fx_mode = bool(
                src_mode == "cinema"
                and cinema_fx_live
                and (playing_now or time.monotonic() < self._browser_fx_until)
            )
            wait_sec = (
                0.055
                if (
                    is_cinema_fx_mode
                    or (is_rhythm_mood and playing_now and (color_mode == "pulse" or white_mode == "pulse"))
                )
                else 0.75
            )

            if (not hue_en and not ha_en) or not should_drive or self.is_simulator:
                last_sent_sig = ""
                last_ha_sig = ""
                ha_rhythm_state.clear()
                hue_rhythm_state.clear()
                continue

            now = time.monotonic()
            lead_sec = self._get_audio_lead_sec()
            # Kompenser ~160 ms Zigbee/HTTP-ventetid når lyden har AirPlay 2 / Midio Synk-forsprang, så lampene blinker eksakt på slaget/eksplosjonen!
            zigbee_delay = max(0.0, lead_sec - 0.16)

            if is_cinema_fx_mode:
                fx_state = self._sample_cinema_fx_state(now, delay_sec=zigbee_delay)
                if hue_en:
                    if need_groups:
                        try:
                            self._fetch_hue_groups_and_caps(ip, key)
                            with self._lock:
                                gid = str(self._cfg.get("hue_group_id") or "0")
                        except Exception as exc:
                            with self._lock:
                                self._hue_last_error = str(exc)
                            hue_en = False
                    if hue_en:
                        hue_c_act, hue_w_act = self._compute_cinema_fx_actions(
                            fx=fx_state,
                            now=now,
                            base_bri_pct=bri_pct,
                            intensity_pct=cinema_fx_int,
                            state=hue_rhythm_state,
                        )
                        try:
                            if hue_c_act is not None:
                                c_bri_254 = max(8, min(254, int(round((int(hue_c_act["bri_pct"]) / 100.0) * 254))))
                                c_tds = max(0, int(round(float(hue_c_act["transition_s"]) * 10)))
                                self._push_palette_to_hue(
                                    ip,
                                    key,
                                    gid,
                                    hue_c_act["palette"],
                                    c_bri_254,
                                    transition_ds=c_tds,
                                    only_kind="color",
                                    brightness_only=bool(hue_c_act["brightness_only"]),
                                )
                            if hue_w_act is not None:
                                w_bri_254 = max(8, min(254, int(round((int(hue_w_act["bri_pct"]) / 100.0) * 254))))
                                w_tds = max(0, int(round(float(hue_w_act["transition_s"]) * 10)))
                                self._push_palette_to_hue(
                                    ip,
                                    key,
                                    gid,
                                    hue_w_act["palette"],
                                    w_bri_254,
                                    transition_ds=w_tds,
                                    only_kind="white",
                                    brightness_only=bool(hue_w_act["brightness_only"]),
                                )
                            if hue_c_act is not None or hue_w_act is not None:
                                with self._lock:
                                    self._hue_last_error = ""
                        except Exception as exc:
                            with self._lock:
                                self._hue_last_error = str(exc)

                if ha_en:
                    if need_ha_caps:
                        try:
                            self.refresh_ha_lights()
                        except Exception as exc:
                            with self._lock:
                                self._ha_last_error = str(exc)
                            ha_en = False
                    if ha_en:
                        rest_ha_eids = [e for e in ha_eids if e not in twinkly_active_eids]
                        if rest_ha_eids:
                            with self._lock:
                                caps_now = dict(self._ha_light_caps)
                            color_eids = [e for e in rest_ha_eids if caps_now.get(e, "rgb") in {"rgb", "rgbw", "rgbww"}]
                            white_eids = [e for e in rest_ha_eids if e not in color_eids]
                            ha_c_act, ha_w_act = self._compute_cinema_fx_actions(
                                fx=fx_state,
                                now=now,
                                base_bri_pct=ha_bri_pct,
                                intensity_pct=cinema_fx_int,
                                state=ha_rhythm_state,
                            )
                            if white_eids and ha_w_act is not None:
                                try:
                                    self._push_palette_to_ha(
                                        ha_url,
                                        ha_tok,
                                        white_eids,
                                        ha_w_act["palette"],
                                        int(ha_w_act["bri_pct"]),
                                        transition_s=float(ha_w_act["transition_s"]),
                                        brightness_only=bool(ha_w_act["brightness_only"]),
                                    )
                                except Exception as exc:
                                    with self._lock:
                                        self._ha_last_error = str(exc)
                            if color_eids and ha_c_act is not None:
                                try:
                                    self._push_palette_to_ha(
                                        ha_url,
                                        ha_tok,
                                        color_eids,
                                        ha_c_act["palette"],
                                        int(ha_c_act["bri_pct"]),
                                        transition_s=float(ha_c_act["transition_s"]),
                                        include_brightness=bool(ha_c_act["include_brightness"]),
                                        brightness_only=bool(ha_c_act["brightness_only"]),
                                    )
                                    with self._lock:
                                        self._ha_last_error = ""
                                except Exception as exc:
                                    with self._lock:
                                        self._ha_last_error = str(exc)
                continue

            if is_rhythm_mood:
                ana = self._sample_music_state(now, delay_sec=zigbee_delay)

                if hue_en:
                    if need_groups:
                        try:
                            self._fetch_hue_groups_and_caps(ip, key)
                            with self._lock:
                                gid = str(self._cfg.get("hue_group_id") or "0")
                        except Exception as exc:
                            with self._lock:
                                self._hue_last_error = str(exc)
                            hue_en = False
                    if hue_en:
                        hue_c_act, hue_w_act = self._compute_rhythm_actions(
                            src_mode=src_mode,
                            pal=pal,
                            ana=ana,
                            playing_now=playing_now,
                            now=now,
                            color_mode=color_mode,
                            white_mode=white_mode,
                            base_bri_pct=bri_pct,
                            state=hue_rhythm_state,
                        )
                        try:
                            if hue_c_act is not None:
                                c_bri_254 = max(8, min(254, int(round((int(hue_c_act["bri_pct"]) / 100.0) * 254))))
                                c_tds = max(0, int(round(float(hue_c_act["transition_s"]) * 10)))
                                self._push_palette_to_hue(
                                    ip,
                                    key,
                                    gid,
                                    hue_c_act["palette"],
                                    c_bri_254,
                                    transition_ds=c_tds,
                                    only_kind="color",
                                    brightness_only=bool(hue_c_act["brightness_only"]),
                                )
                            if hue_w_act is not None:
                                w_bri_254 = max(8, min(254, int(round((int(hue_w_act["bri_pct"]) / 100.0) * 254))))
                                w_tds = max(0, int(round(float(hue_w_act["transition_s"]) * 10)))
                                self._push_palette_to_hue(
                                    ip,
                                    key,
                                    gid,
                                    hue_w_act["palette"],
                                    w_bri_254,
                                    transition_ds=w_tds,
                                    only_kind="white",
                                    brightness_only=bool(hue_w_act["brightness_only"]),
                                )
                            if hue_c_act is not None or hue_w_act is not None:
                                with self._lock:
                                    self._hue_last_error = ""
                        except Exception as exc:
                            with self._lock:
                                self._hue_last_error = str(exc)

                if ha_en:
                    if need_ha_caps:
                        try:
                            self.refresh_ha_lights()
                        except Exception as exc:
                            with self._lock:
                                self._ha_last_error = str(exc)
                            ha_en = False
                    if ha_en:
                        rest_ha_eids = [e for e in ha_eids if e not in twinkly_active_eids]
                        if rest_ha_eids:
                            with self._lock:
                                caps_now = dict(self._ha_light_caps)
                            color_eids = [e for e in rest_ha_eids if caps_now.get(e, "rgb") in {"rgb", "rgbw", "rgbww"}]
                            white_eids = [e for e in rest_ha_eids if e not in color_eids]
                            ha_c_act, ha_w_act = self._compute_rhythm_actions(
                                src_mode=src_mode,
                                pal=pal,
                                ana=ana,
                                playing_now=playing_now,
                                now=now,
                                color_mode=color_mode,
                                white_mode=white_mode,
                                base_bri_pct=ha_bri_pct,
                                state=ha_rhythm_state,
                            )
                            if white_eids and ha_w_act is not None:
                                try:
                                    self._push_palette_to_ha(
                                        ha_url,
                                        ha_tok,
                                        white_eids,
                                        ha_w_act["palette"],
                                        int(ha_w_act["bri_pct"]),
                                        transition_s=float(ha_w_act["transition_s"]),
                                        brightness_only=bool(ha_w_act["brightness_only"]),
                                    )
                                except Exception as exc:
                                    with self._lock:
                                        self._ha_last_error = str(exc)
                            if color_eids and ha_c_act is not None:
                                try:
                                    self._push_palette_to_ha(
                                        ha_url,
                                        ha_tok,
                                        color_eids,
                                        ha_c_act["palette"],
                                        int(ha_c_act["bri_pct"]),
                                        transition_s=float(ha_c_act["transition_s"]),
                                        include_brightness=bool(ha_c_act["include_brightness"]),
                                        brightness_only=bool(ha_c_act["brightness_only"]),
                                    )
                                    with self._lock:
                                        self._ha_last_error = ""
                                except Exception as exc:
                                    with self._lock:
                                        self._ha_last_error = str(exc)
                continue

            # Ikke-rytmiske stemninger (Peiskveld, Kystregn, Nattskog, Vinyl & Lounge, osv.)
            bass_factor = 1.0
            ember_wave = 1.0
            target_pal = pal
            transition_ds = 9
            if src_mode == "media" and bass_on:
                bass_v, _mid_v, _high_v = self._sample_live_audio_bands()
                bass_factor = 0.85 + bass_v * 0.25
                transition_ds = 5
            elif src_mode == "fireplace":
                ember_phase += 0.7
                ember_wave = 0.88 + 0.16 * math.sin(ember_phase) + random.uniform(-0.05, 0.05)
                if int(ember_phase) % 2 == 1:
                    target_pal = (pal[1], pal[0], pal[2])
                transition_ds = 10

            dyn_scale = bass_factor * ember_wave
            min_hue_interval = 0.85
            min_ha_interval = 1.1

            if hue_en:
                if need_groups:
                    try:
                        self._fetch_hue_groups_and_caps(ip, key)
                        with self._lock:
                            gid = str(self._cfg.get("hue_group_id") or "0")
                    except Exception as exc:
                        with self._lock:
                            self._hue_last_error = str(exc)
                        hue_en = False

                if hue_en:
                    base_bri = max(10, min(254, int(round((bri_pct / 100.0) * 254))))
                    target_bri = max(8, min(254, int(round(base_bri * dyn_scale))))
                    sig = f"{gid}:{target_pal[0]}:{target_pal[1]}:{target_pal[2]}"
                    bri_delta = abs(target_bri - last_sent_bri)
                    should_send = (
                        sig != last_sent_sig
                        or (bri_delta >= 14 and (now - last_sent_ts) >= min_hue_interval)
                        or (src_mode == "fireplace" and (now - last_sent_ts) >= 2.2 and bri_delta >= 5)
                    )
                    if should_send:
                        try:
                            self._push_palette_to_hue(ip, key, gid, target_pal, target_bri, transition_ds=transition_ds)
                            last_sent_sig = sig
                            last_sent_bri = target_bri
                            last_sent_ts = now
                            with self._lock:
                                self._hue_last_error = ""
                        except Exception as exc:
                            with self._lock:
                                self._hue_last_error = str(exc)

            if ha_en:
                if need_ha_caps:
                    try:
                        self.refresh_ha_lights()
                    except Exception as exc:
                        with self._lock:
                            self._ha_last_error = str(exc)
                        ha_en = False

                if ha_en:
                    rest_ha_eids = [e for e in ha_eids if e not in twinkly_active_eids]
                    if rest_ha_eids:
                        target_ha_pct = max(5, min(100, int(round(ha_bri_pct * dyn_scale))))
                        ha_sig = f"{','.join(rest_ha_eids)}:{target_pal[0]}:{target_pal[1]}:{target_pal[2]}"
                        ha_delta = abs(target_ha_pct - last_ha_bri)
                        should_send_ha = (
                            mode_just_changed
                            or ha_sig != last_ha_sig
                            or (ha_delta >= 6 and (now - last_ha_ts) >= min_ha_interval)
                            or (src_mode == "fireplace" and (now - last_ha_ts) >= 2.5 and ha_delta >= 3)
                        )
                        if should_send_ha:
                            try:
                                self._push_palette_to_ha(
                                    ha_url,
                                    ha_tok,
                                    rest_ha_eids,
                                    target_pal,
                                    target_ha_pct,
                                    transition_s=round(transition_ds / 10.0, 1),
                                )
                                last_ha_sig = ha_sig
                                last_ha_bri = target_ha_pct
                                last_ha_ts = now
                                with self._lock:
                                    self._ha_last_error = ""
                            except Exception as exc:
                                with self._lock:
                                    self._ha_last_error = str(exc)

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
                    color_mode = str(self._cfg.get("color_lights_mode") or "pulse")
                    pal, should_drive, src_mode = self._effective_active_palette_locked()
                    cinema_bri = int(self._cinema_bri_pct or 18)
                    cinema_fx_int = int(self._cinema_fx_intensity_pct or 85)
                    cinema_fx_live = bool(
                        (self._cinema_override_active and self._cinema_fx_enabled and not self._cinema_fx_paused)
                        or (time.monotonic() < self._browser_fx_until)
                    )

                if not en or not should_drive or self.is_simulator:
                    self._stop_event.wait(1.5)
                    continue

                now = time.monotonic()
                playing_now = bool(self._is_playing_cb()) if self._is_playing_cb else False
                if src_mode == "cinema" and cinema_fx_live and (playing_now or now < self._browser_fx_until):
                    fx_st = self._sample_cinema_fx_state(now, delay_sec=self._get_audio_lead_sec())
                    pkt = build_wled_cinema_fx_packet(
                        _hex_to_rgb(CINEMA_CALM_PALETTE[0]),
                        fx_st,
                        led_count=n_leds,
                        base_bri_pct=cinema_bri,
                        intensity_pct=cinema_fx_int,
                        timeout_sec=3,
                    )
                elif playing_now and (bass_on or src_mode in {"album_glow", "party_pulse"}) and color_mode == "pulse":
                    ana = self._sample_music_state(now, delay_sec=self._get_audio_lead_sec())
                    ring = self._build_musical_color_ring(pal, src_mode)
                    b_cnt = int(ana.get("beat_count", 0))
                    b_flash = float(ana.get("beat_flash", 0.0))
                    bass_e = float(ana.get("bass", 0.0))
                    nr = max(1, len(ring))
                    c0 = _hex_to_rgb(ring[b_cnt % nr])
                    c1 = _hex_to_rgb(ring[(b_cnt + 1) % nr])
                    c2 = _hex_to_rgb(ring[(b_cnt + 2) % nr])
                    b_scale = max(0.16, min(1.30, 0.24 + 0.72 * b_flash + 0.34 * bass_e))
                    pkt = build_wled_drgb_packet(
                        c0,
                        c1,
                        c2,
                        led_count=n_leds,
                        brightness_scale=b_scale,
                        timeout_sec=3,
                    )
                else:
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
                self._stop_event.wait(0.05)  # 20 FPS jevn WLED-strøm
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    def shutdown(self) -> None:
        self._stop_event.set()
        self._twinkly_wake_event.set()
        self._hue_wake_event.set()
        self.soundscape.shutdown()
