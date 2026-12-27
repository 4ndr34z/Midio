"""Ressurs- og temperaturregulator for bakgrunnsskanning av SMB/NFS-medier på Raspberry Pi.

Sikrer at store førstegangsskanninger av tusenvis av videofiler og lydbøker over SMB/NFS
aldri overbelaster CPU, treffer 85 °C termisk struping (600 MHz), eller blokkerer lydavspilling,
TV-grensesnitt og midio-hostd RPC-kall – selv i vifteløst kabinett bak TV-en.
"""

from __future__ import annotations

import contextlib
import os
import ssl
import threading
import time
from pathlib import Path
from typing import Iterator

# Felles kvote på tvers av MovieEngine og AudiobookEngine:
# - Under 72 °C: opptil 2 samtidige nice +15 ffprobe/ffmpeg-jobber (2 av 4 kjerner helt frie).
# - Over 72 °C (vifteløst kabinett): låser strengt til maks 1 jobb om gangen med aktiv kjølepause inni låsen,
#   slik at SoC holder seg under 80 °C og beholder full 1500 MHz klokkehastighet i stedet for 600 MHz struping.
GLOBAL_MEDIA_PROBE_SEM = threading.BoundedSemaphore(2)
_WARM_SINGLE_FILE_LOCK = threading.Lock()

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


def read_cpu_temp_c(*, force: bool = False) -> float:
    """Leser SoC-temperatur i °C (mellomlagret i 1.5 sek for null sysfs-overhead)."""
    global _CACHED_TEMP_C, _CACHED_TEMP_MONO
    now_m = time.monotonic()
    with _TEMP_LOCK:
        if not force and (now_m - _CACHED_TEMP_MONO) < 1.5:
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
    """Lett pustepause utenfor lås."""
    if is_simulator:
        return
    time.sleep(0.015)


@contextlib.contextmanager
def throttled_media_probe_slot(*, is_simulator: bool = False) -> Iterator[None]:
    """Kontekststyrt skannespor med aktiv termisk duty-cycle for vifteløse Raspberry Pi-enheter."""
    if is_simulator:
        yield
        return

    temp_before = read_cpu_temp_c()
    warm_single_mode = temp_before >= 72.0
    if warm_single_mode:
        _WARM_SINGLE_FILE_LOCK.acquire()
    GLOBAL_MEDIA_PROBE_SEM.acquire()
    try:
        if temp_before >= 81.5:
            # Aktiv nedkjøling under RPi 85 °C-grensen slik at ARM-klokken kommer opp fra 600 MHz til 1500 MHz
            waited = 0.0
            while waited < 4.5 and read_cpu_temp_c(force=True) >= 80.0:
                time.sleep(1.5)
                waited += 1.5
        yield
        temp_after = read_cpu_temp_c()
        if temp_after >= 79.0:
            time.sleep(0.90)
        elif temp_after >= 76.0:
            time.sleep(0.38)
        elif temp_after >= 72.0:
            time.sleep(0.14)
        else:
            time.sleep(0.02)
    finally:
        GLOBAL_MEDIA_PROBE_SEM.release()
        if warm_single_mode:
            _WARM_SINGLE_FILE_LOCK.release()
