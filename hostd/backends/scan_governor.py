"""Ressurs- og temperaturregulator for bakgrunnsskanning av SMB/NFS-medier på Raspberry Pi.

Sikrer at store førstegangsskanninger av tusenvis av videofiler og lydbøker over SMB/NFS
aldri overbelaster CPU, treffer 85 °C termisk struping, eller blokkerer lydavspilling,
TV-grensesnitt og midio-hostd RPC-kall.
"""

from __future__ import annotations

import os
import ssl
import threading
import time
from pathlib import Path

# Felles kvote på tvers av MovieEngine og AudiobookEngine: maks 2 samtidige ffprobe/ffmpeg-bakgrunnsjobber
# på en 4-kjerners Raspberry Pi, slik at 2 hele CPU-kjerner alltid er 100 % ledige til lyd, UI og nettverk.
GLOBAL_MEDIA_PROBE_SEM = threading.BoundedSemaphore(2)

# Én ferdiglastet, trådsikker SSLContext per prosess (unngår gjentatt OpenSSL-parsing av 220 KB ca-certificates.crt).
SHARED_PUBLIC_SSL_CTX = ssl.create_default_context()

_THERMAL_ZONE_PATH = Path("/sys/class/thermal/thermal_zone0/temp")
_TEMP_LOCK = threading.Lock()
_CACHED_TEMP_C: float = 45.0
_CACHED_TEMP_MONO: float = 0.0


def low_priority_subprocess_preexec() -> None:
    """Setter lav CPU-prioritet (nice +15) på ffprobe/ffmpeg-barneprosesser."""
    try:
        os.nice(15)
    except OSError:
        pass


def read_cpu_temp_c() -> float:
    """Leser SoC-temperatur i °C (mellomlagret i 2 sek for null sysfs-overhead)."""
    global _CACHED_TEMP_C, _CACHED_TEMP_MONO
    now_m = time.monotonic()
    with _TEMP_LOCK:
        if (now_m - _CACHED_TEMP_MONO) < 2.0:
            return _CACHED_TEMP_C
    temp_c = _CACHED_TEMP_C
    try:
        if _THERMAL_ZONE_PATH.is_file():
            raw = _THERMAL_ZONE_PATH.read_text(encoding="utf-8").strip()
            if raw:
                val = float(raw)
                temp_c = (val / 1000.0) if val > 200.0 else val
    except (OSError, ValueError):
        pass
    with _TEMP_LOCK:
        _CACHED_TEMP_C = temp_c
        _CACHED_TEMP_MONO = now_m
    return temp_c


def adaptive_scan_pace_sleep(*, is_simulator: bool = False) -> None:
    """Gir jevn pustepause mellom tunge SMB-prober slik at GIL, nettverk og temperatur holdes lave."""
    if is_simulator:
        return
    temp_c = read_cpu_temp_c()
    if temp_c >= 80.0:
        time.sleep(0.60)
    elif temp_c >= 76.0:
        time.sleep(0.24)
    elif temp_c >= 70.0:
        time.sleep(0.08)
    else:
        time.sleep(0.015)
