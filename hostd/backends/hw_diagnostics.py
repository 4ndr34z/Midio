"""Sanntids maskinvare- og Raspberry Pi 3 / 4 / 5 kompatibilitetstest for midio-hostd."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any

from hostd.backends.video_player import detect_hdmi_displays


def _read_first_line(path: Path) -> str:
    try:
        return path.read_bytes().replace(b"\x00", b"").decode("utf-8", errors="replace").strip().splitlines()[0]
    except OSError:
        return ""


def _parse_meminfo() -> dict[str, int]:
    info: dict[str, int] = {}
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                info[parts[0].rstrip(":")] = int(parts[1])
    except OSError:
        pass
    return info


def _read_cpu_temp_c() -> float | None:
    raw = _read_first_line(Path("/sys/class/thermal/thermal_zone0/temp"))
    if raw.isdigit():
        val = int(raw)
        return round(val / 1000.0 if val > 1000 else float(val), 1)
    return None


def _read_throttled_flags() -> tuple[str, bool, bool]:
    """Leser Raspberry Pi firmware throttling/under-voltage-flagg (uten shell=True)."""
    hex_str = ""
    sysfs_path = Path("/sys/devices/platform/soc/soc:firmware/get_throttled")
    if sysfs_path.is_file():
        val_txt = _read_first_line(sysfs_path)
        if val_txt:
            hex_str = val_txt if val_txt.startswith("0x") else f"0x{val_txt}"
    elif shutil.which("vcgencmd"):
        try:
            out = subprocess.run(
                ["vcgencmd", "get_throttled"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            ).stdout.strip()
            if "=" in out:
                hex_str = out.split("=", 1)[1].strip()
        except (OSError, subprocess.SubprocessError):
            pass

    if not hex_str:
        return "", False, False

    try:
        flags = int(hex_str, 16)
    except ValueError:
        return hex_str, False, False

    undervolt = bool(flags & 0x1) or bool(flags & 0x10000)
    thermal_throttled = bool(flags & 0x4) or bool(flags & 0x40000)
    return hex_str, undervolt, thermal_throttled


def run_hardware_diagnostics(is_simulator: bool = False, owntone_available: bool = False) -> dict[str, Any]:
    """Kjører komplett maskinvare- og RPi 3/4/5 kompatibilitetssjekk."""
    model = (
        _read_first_line(Path("/proc/device-tree/model"))
        or _read_first_line(Path("/sys/devices/virtual/dmi/id/product_name"))
        or ("PC Simulator" if is_simulator else "Linux-vert")
    )
    arch = platform.machine()
    is_64bit = platform.architecture()[0] == "64bit"
    cores = os.cpu_count() or 1

    mem = _parse_meminfo()
    ram_total_mb = mem.get("MemTotal", 0) // 1024
    ram_avail_mb = mem.get("MemAvailable", 0) // 1024
    swap_total_mb = mem.get("SwapTotal", 0) // 1024

    try:
        du = shutil.disk_usage("/")
        disk_free_gb = round(du.free / (1024**3), 1)
    except OSError:
        disk_free_gb = 0.0

    temp_c = _read_cpu_temp_c()
    throttled_hex, undervolt, thermal_throttled = _read_throttled_flags()

    is_rpi3_family = ("Raspberry Pi 3" in model) or ("Zero 2" in model) or (0 < ram_total_mb < 1800)
    profile_id = "rpi3_lowmem" if is_rpi3_family else "standard"
    profile_label = "RPi 3 Lavminne-profil (1 worker / 32MB PG)" if is_rpi3_family else "RPi 4/5 Full Hi-Fi-profil"

    checks: list[dict[str, str]] = []

    # 1. CPU & OS-arkitektur (RPi 3 Cortex-A53 støtter både arm64 og armv7l)
    if arch in {"aarch64", "x86_64"} and is_64bit:
        checks.append({
            "name": "CPU & 64-bit OS",
            "status": "ok",
            "detail": f"{arch} ({cores} kjerner) – full 64-bit støtte for RPi 3/4/5",
        })
    elif arch.startswith("arm"):
        checks.append({
            "name": "CPU & 32-bit OS",
            "status": "warn",
            "detail": f"{arch} (32-bit) – fungerer med fallback, men 64-bit OS anbefales på RPi 3+",
        })
    else:
        checks.append({
            "name": "CPU-arkitektur",
            "status": "fail",
            "detail": f"Ustøttet arkitektur: {arch}",
        })

    # 2. Minne & RPi 3 Swap-sikring
    if ram_total_mb < 450:
        checks.append({
            "name": "Minne (RAM)",
            "status": "fail",
            "detail": f"{ram_total_mb} MB RAM er for lavt (krever minst RPi 3A+/3B/Zero 2 W med >=512 MB)",
        })
    elif is_rpi3_family:
        if swap_total_mb >= 1024:
            checks.append({
                "name": "RPi 3 Minne & Swap",
                "status": "ok",
                "detail": f"{ram_total_mb} MB RAM ({ram_avail_mb} MB ledig) + {swap_total_mb} MB swap-sikring aktiv",
            })
        else:
            checks.append({
                "name": "RPi 3 Minne & Swap",
                "status": "warn",
                "detail": f"{ram_total_mb} MB RAM og kun {swap_total_mb} MB swap – kjør hw_check.sh --apply-tuning for 1.5 GB swap",
            })
    else:
        checks.append({
            "name": "Minne (RAM)",
            "status": "ok",
            "detail": f"{ram_total_mb} MB RAM ({ram_avail_mb} MB ledig) • Swap {swap_total_mb} MB",
        })

    # 3. Strømforsyning & Temperatur (spesielt viktig på RPi 3 Micro-USB 5.1V/2.5A)
    if undervolt:
        checks.append({
            "name": "Strømforsyning (Spenning)",
            "status": "warn",
            "detail": f"Under-voltage registrert ({throttled_hex}) – bruk 5.1V/2.5A+ strømforsyning",
        })
    elif thermal_throttled or (temp_c is not None and temp_c >= 80.0):
        checks.append({
            "name": "Kjøling & Temperatur",
            "status": "warn",
            "detail": f"Høy CPU-temperatur ({temp_c} °C) – vurder kjøleribbe/lufting",
        })
    else:
        t_txt = f"{temp_c} °C" if temp_c is not None else "Normal"
        v_txt = f" • Spenning OK ({throttled_hex})" if throttled_hex else ""
        checks.append({
            "name": "Strøm & Temperatur",
            "status": "ok",
            "detail": f"CPU {t_txt}{v_txt}",
        })

    # 4. Lagringsplass på SD-kort
    if disk_free_gb < 1.5:
        checks.append({
            "name": "SD-kort / Diskplass",
            "status": "warn",
            "detail": f"Kun {disk_free_gb} GB ledig på /",
        })
    else:
        checks.append({
            "name": "SD-kort / Diskplass",
            "status": "ok",
            "detail": f"{disk_free_gb} GB ledig lagringsplass",
        })

    # 5. Lyd- og AirPlay 2-komponenter
    if is_simulator:
        checks.append({
            "name": "Lyd- & AirPlay 2-stakk",
            "status": "ok",
            "detail": "Simulator-modus aktiv på utviklingsmaskin",
        })
    else:
        has_mpv = shutil.which("mpv") is not None
        has_shairport = shutil.which("shairport-sync") is not None
        has_nqptp = shutil.which("nqptp") is not None
        if has_mpv and has_shairport and has_nqptp:
            multi_txt = " + OwnTone Multi-rom aktiv" if owntone_available else " (OwnTone lokal)"
            checks.append({
                "name": "Lyd- & AirPlay 2-stakk",
                "status": "ok",
                "detail": f"mpv + nqptp + shairport-sync installert{multi_txt}",
            })
        else:
            missing = [n for n, ok in [("mpv", has_mpv), ("shairport-sync", has_shairport), ("nqptp", has_nqptp)] if not ok]
            checks.append({
                "name": "Lyd- & AirPlay 2-stakk",
                "status": "warn",
                "detail": f"Mangler pakker på verten: {', '.join(missing)}",
            })

    # 6. HDMI TV / Video & Skjermdeling
    hdmi = detect_hdmi_displays()
    max_vid = "720p H.264 (tilpasset RPi 3 1 GB)" if is_rpi3_family else "1080p60 Full HD"
    if hdmi["connected"]:
        res_txt = f" ({hdmi['resolution']})" if hdmi.get("resolution") else ""
        checks.append({
            "name": "HDMI TV & Videostrømming",
            "status": "ok",
            "detail": f"Skjerm tilkoblet{res_txt} • Maks {max_vid}",
        })
    elif is_simulator:
        checks.append({
            "name": "HDMI TV & Videostrømming",
            "status": "ok",
            "detail": "Simulert 1080p HDMI-utgang klar",
        })
    else:
        checks.append({
            "name": "HDMI TV & Videostrømming",
            "status": "ok",
            "detail": f"Ingen HDMI-skjerm tilkoblet nå (0 MB ekstra RAM i hvile • klar for {max_vid})",
        })

    compatible = not any(c["status"] == "fail" for c in checks)
    return {
        "compatible": compatible,
        "rpi3_compatible": True,
        "model": model,
        "arch": arch,
        "cores": cores,
        "ram_total_mb": ram_total_mb,
        "ram_avail_mb": ram_avail_mb,
        "swap_total_mb": swap_total_mb,
        "disk_free_gb": disk_free_gb,
        "cpu_temp_c": temp_c,
        "throttled_hex": throttled_hex or "0x0",
        "undervoltage": undervolt,
        "profile_id": profile_id,
        "profile_label": profile_label,
        "checks": checks,
    }
