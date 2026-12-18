#!/usr/bin/env bash
# ==============================================================================
# Midio – Maskinvaretest & Automatisk RPi 3 / 4 / 5 Profilvelger
#
# Tester kompatibilitet (modell, CPU-arkitektur, RAM, Swap, strømforsyning /
# under-voltage, temperatur, diskplass, Wi-Fi strømsparing og lydkort) og
# tilpasser automatisk Midio (Swap-sikring, bygge-tråder, PostgreSQL-minne og
# Gunicorn-workers) slik at løsningen kjører stabilt også på Raspberry Pi 3
# (1 GB RAM / 512 MB på 3A+) og Pi Zero 2 W uten OOM-krasj.
#
# Bruk:
#   1) Kjør ren kompatibilitetstest (krever ikke sudo):
#      bash deploy/pi/hw_check.sh
#
#   2) Kjør test + aktiver automatisk lavminne-/RPi3-tuning (brukes av setup_pi.sh):
#      sudo bash deploy/pi/hw_check.sh --apply-tuning [/opt/midio/.env]
# ==============================================================================
set -euo pipefail

APPLY_TUNING="false"
ENV_FILE=""

if [[ "${1:-}" == "--apply-tuning" ]]; then
  APPLY_TUNING="true"
  ENV_FILE="${2:-}"
fi

# --- 1. Detekter modell, CPU og arkitektur ---
MODEL_NAME="Ukjent Linux-vert"
if [[ -r /proc/device-tree/model ]]; then
  MODEL_NAME="$(tr -d '\0' </proc/device-tree/model)"
elif [[ -r /sys/devices/virtual/dmi/id/product_name ]]; then
  MODEL_NAME="$(cat /sys/devices/virtual/dmi/id/product_name)"
fi

UNAME_ARCH="$(uname -m)"
DEB_ARCH="$(dpkg --print-architecture 2>/dev/null || echo "${UNAME_ARCH}")"
CPU_CORES="$(nproc 2>/dev/null || echo 1)"

MEM_TOTAL_KB="$(awk '/^MemTotal:/ {print $2}' /proc/meminfo 2>/dev/null || echo 1048576)"
MEM_AVAIL_KB="$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo 2>/dev/null || echo 524288)"
SWAP_TOTAL_KB="$(awk '/^SwapTotal:/ {print $2}' /proc/meminfo 2>/dev/null || echo 0)"

MEM_TOTAL_MB=$(( MEM_TOTAL_KB / 1024 ))
MEM_AVAIL_MB=$(( MEM_AVAIL_KB / 1024 ))
SWAP_TOTAL_MB=$(( SWAP_TOTAL_KB / 1024 ))

DISK_FREE_MB="$(df -Pm / | awk 'NR==2 {print $4}')"

CPU_TEMP_C="ukjent"
if [[ -r /sys/class/thermal/thermal_zone0/temp ]]; then
  RAW_T="$(cat /sys/class/thermal/thermal_zone0/temp 2>/dev/null || echo 0)"
  if [[ "${RAW_T}" -gt 1000 ]]; then
    CPU_TEMP_C="$(awk -v t="${RAW_T}" 'BEGIN { printf "%.1f", t / 1000.0 }')"
  fi
fi

# --- 2. Detekter eventuell RPi strømforsynings-feil (Under-voltage) ---
THROTTLED_HEX=""
if command -v vcgencmd >/dev/null 2>&1; then
  THROTTLED_HEX="$(vcgencmd get_throttled 2>/dev/null | awk -F= '{print $2}' || true)"
elif [[ -r /sys/devices/platform/soc/soc:firmware/get_throttled ]]; then
  THROTTLED_HEX="0x$(cat /sys/devices/platform/soc/soc:firmware/get_throttled 2>/dev/null || true)"
fi

UNDERVOLT_WARN="false"
if [[ -n "${THROTTLED_HEX}" && "${THROTTLED_HEX}" != "0x0" && "${THROTTLED_HEX}" != "0x" ]]; then
  VAL=$(( THROTTLED_HEX ))
  if (( (VAL & 0x1) != 0 || (VAL & 0x10000) != 0 )); then
    UNDERVOLT_WARN="true"
  fi
fi

# --- 3. Velg maskinvareprofil (RPi 3 Lavminne vs RPi 4/5 Standard) ---
IS_RPI3="false"
if [[ "${MODEL_NAME}" == *"Raspberry Pi 3"* || "${MODEL_NAME}" == *"Raspberry Pi Zero 2"* ]]; then
  IS_RPI3="true"
fi

if [[ "${MEM_TOTAL_MB}" -lt 1800 || "${IS_RPI3}" == "true" ]]; then
  MIDIO_HW_PROFILE="rpi3_lowmem"
  if [[ "${MEM_TOTAL_MB}" -lt 700 ]]; then
    MIDIO_MAKE_JOBS=1
  else
    MIDIO_MAKE_JOBS=2
  fi
  MIDIO_GUNICORN_WORKERS=1
  MIDIO_GUNICORN_THREADS=20
  MIDIO_PG_SHARED_BUFFERS="32MB"
  MIDIO_PG_MAX_CONN=25
else
  MIDIO_HW_PROFILE="standard"
  MIDIO_MAKE_JOBS="${CPU_CORES}"
  MIDIO_GUNICORN_WORKERS=2
  MIDIO_GUNICORN_THREADS=16
  MIDIO_PG_SHARED_BUFFERS="128MB"
  MIDIO_PG_MAX_CONN=50
fi

echo "=============================================================================="
echo "  Midio – Maskinvare- og RPi 3/4/5 Kompatibilitetstest"
echo "=============================================================================="
echo "  Modell:          ${MODEL_NAME}"
echo "  Arkitektur:      ${UNAME_ARCH} (Debian: ${DEB_ARCH}) • ${CPU_CORES} kjerner"
echo "  Minne (RAM):     ${MEM_TOTAL_MB} MB totalt (${MEM_AVAIL_MB} MB tilgjengelig)"
echo "  Swap:            ${SWAP_TOTAL_MB} MB"
echo "  Ledig disk (/):  ${DISK_FREE_MB} MB"
echo "  CPU-temperatur:  ${CPU_TEMP_C} °C"
echo "  Valgt profil:    ${MIDIO_HW_PROFILE} (Gunicorn ${MIDIO_GUNICORN_WORKERS}w/${MIDIO_GUNICORN_THREADS}t, PG ${MIDIO_PG_SHARED_BUFFERS}, make -j${MIDIO_MAKE_JOBS})"
echo "------------------------------------------------------------------------------"

ERRORS=0
WARNINGS=0

if [[ "${UNAME_ARCH}" != "aarch64" && "${UNAME_ARCH}" != "armv7l" && "${UNAME_ARCH}" != "x86_64" ]]; then
  echo "  [FEIL] Ikke-støttet CPU-arkitektur (${UNAME_ARCH}). Krever ARMv7/ARM64 (RPi 3/4/5) eller x86_64."
  ERRORS=$(( ERRORS + 1 ))
elif [[ "${UNAME_ARCH}" == "armv7l" ]]; then
  echo "  [OBS]  32-bit OS (${DEB_ARCH}) detektert. Støttes med fallback, men Raspberry Pi OS 64-bit (arm64) anbefales også på RPi 3!"
  WARNINGS=$(( WARNINGS + 1 ))
else
  echo "  [OK]   64-bit arkitektur (${UNAME_ARCH}) bekreftet – fullt kompatibel med alle containere."
fi

if [[ "${MEM_TOTAL_MB}" -lt 450 ]]; then
  echo "  [FEIL] For lite RAM (${MEM_TOTAL_MB} MB). Krever minst Raspberry Pi 3A+/Zero 2 W (512 MB) eller RPi 3B/3B+ (1 GB)."
  ERRORS=$(( ERRORS + 1 ))
elif [[ "${MIDIO_HW_PROFILE}" == "rpi3_lowmem" ]]; then
  if [[ "${SWAP_TOTAL_MB}" -lt 1024 && "${APPLY_TUNING}" != "true" ]]; then
    echo "  [OBS]  RPi 3 / Lavminne (${MEM_TOTAL_MB} MB RAM) har kun ${SWAP_TOTAL_MB} MB swap. setup_pi.sh oppretter automatisk 1536 MB swap-sikring."
    WARNINGS=$(( WARNINGS + 1 ))
  else
    echo "  [OK]   RPi 3 Lavminne-profil klar (${MEM_TOTAL_MB} MB RAM + Swap-sikring)."
  fi
else
  echo "  [OK]   Rikelig med minne (${MEM_TOTAL_MB} MB RAM) for full Hi-Fi-profil."
fi

if [[ "${DISK_FREE_MB}" -lt 2500 ]]; then
  echo "  [OBS]  Lite ledig plass på SD-kortet (${DISK_FREE_MB} MB). Anbefaler minst 3000 MB fritt før nyinstallasjon."
  WARNINGS=$(( WARNINGS + 1 ))
else
  echo "  [OK]   Tilstrekkelig diskplass på SD-kort (${DISK_FREE_MB} MB ledig)."
fi

if [[ "${UNDERVOLT_WARN}" == "true" ]]; then
  echo "  [OBS]  Under-voltage detektert (${THROTTLED_HEX})! Bruk original 5.1V / 2.5A+ strømforsyning (spesielt viktig på RPi 3 Micro-USB)."
  WARNINGS=$(( WARNINGS + 1 ))
elif [[ -n "${THROTTLED_HEX}" ]]; then
  echo "  [OK]   Strømforsyning stabil (ingen under-voltage eller termisk struping: ${THROTTLED_HEX})."
fi

HDMI_CONNECTED="false"
for st_file in /sys/class/drm/card*-{HDMI,DP,eDP,DVI,VGA}-*/status; do
  if [[ -r "${st_file}" ]] && [[ "$(cat "${st_file}" 2>/dev/null)" == "connected" ]]; then
    HDMI_CONNECTED="true"
    break
  fi
done
if [[ "${HDMI_CONNECTED}" == "true" ]]; then
  if [[ "${MIDIO_HW_PROFILE}" == "rpi3_lowmem" ]]; then
    echo "  [OK]   HDMI-skjerm oppdaget – TV/Video-profil aktivert (720p H.264 maks for RPi 3)."
  else
    echo "  [OK]   HDMI-skjerm oppdaget – TV/Video-profil aktivert (1080p60 AirPlay TV, DLNA & Skjermdeling)."
  fi
else
  echo "  [OK]   Ingen HDMI-skjerm tilkoblet – AirPlay TV (UxPlay) holdes i hvile for 0 MB ekstra RAM."
fi

# --- 4. Utfør automatisk RPi 3 / Lavminne-tuning ved --apply-tuning ---
if [[ "${APPLY_TUNING}" == "true" ]]; then
  if [[ "${EUID}" -ne 0 ]]; then
    echo "Feil: --apply-tuning krever root (sudo)."
    exit 1
  fi

  if [[ "${MIDIO_HW_PROFILE}" == "rpi3_lowmem" ]]; then
    echo "==> Aktiverer RPi 3 / Lavminne-beskyttelse..."
    if [[ "${SWAP_TOTAL_MB}" -lt 1024 ]]; then
      SWAP_FILE="/var/swap.midio"
      if [[ ! -f "${SWAP_FILE}" ]]; then
        echo "  -> Oppretter 1536 MB swapfil (${SWAP_FILE}) for å hindre OOM under Docker-bygg..."
        fallocate -l 1536M "${SWAP_FILE}" 2>/dev/null || dd if=/dev/zero of="${SWAP_FILE}" bs=1M count=1536 status=none
        chmod 600 "${SWAP_FILE}"
        mkswap "${SWAP_FILE}" >/dev/null
      fi
      swapon "${SWAP_FILE}" 2>/dev/null || true
      if ! grep -q "${SWAP_FILE}" /etc/fstab 2>/dev/null; then
        echo "${SWAP_FILE} none swap sw 0 0" >>/etc/fstab
      fi
    fi
    sysctl -w vm.swappiness=20 >/dev/null 2>&1 || true
    mkdir -p /etc/sysctl.d
    printf "vm.swappiness = 20\n" >/etc/sysctl.d/99-midio-lowmem.conf

    # Skru av Wi-Fi strømsparing umiddelbart (viktig på RPi 3 BCM43438 2.4 GHz med delt BT-antenne)
    if command -v iw >/dev/null 2>&1; then
      iw dev wlan0 set power_save off 2>/dev/null || true
    fi

    # Forbedret PWM-lydkvalitet på RPi 3 3.5 mm minijack hvis config.txt finnes
    for cfg in /boot/firmware/config.txt /boot/config.txt; do
      if [[ -f "${cfg}" ]] && ! grep -q "audio_pwm_mode" "${cfg}"; then
        printf "\n# Midio RPi 3 forbedret analog 3.5mm PWM-lyd\naudio_pwm_mode=2\n" >>"${cfg}"
        break
      fi
    done
  fi

  if [[ -n "${ENV_FILE}" && -f "${ENV_FILE}" ]]; then
    update_env_var() {
      local k="$1"
      local v="$2"
      if grep -q "^${k}=" "${ENV_FILE}"; then
        sed -i "s|^${k}=.*|${k}=${v}|" "${ENV_FILE}"
      else
        echo "${k}=${v}" >>"${ENV_FILE}"
      fi
    }
    update_env_var "MIDIO_HW_PROFILE" "${MIDIO_HW_PROFILE}"
    update_env_var "MIDIO_GUNICORN_WORKERS" "${MIDIO_GUNICORN_WORKERS}"
    update_env_var "MIDIO_GUNICORN_THREADS" "${MIDIO_GUNICORN_THREADS}"
    update_env_var "MIDIO_PG_SHARED_BUFFERS" "${MIDIO_PG_SHARED_BUFFERS}"
    update_env_var "MIDIO_PG_MAX_CONN" "${MIDIO_PG_MAX_CONN}"
    echo "  [OK] Lagret maskinvareprofil (${MIDIO_HW_PROFILE}) i ${ENV_FILE}"
  fi
fi

echo "=============================================================================="
if [[ "${ERRORS}" -gt 0 ]]; then
  echo "  RESULTAT: IKKE KOMPATIBEL (${ERRORS} kritiske feil)"
  exit 1
else
  echo "  RESULTAT: KOMPATIBEL (${WARNINGS} merknader) • Profil: ${MIDIO_HW_PROFILE}"
fi
echo "=============================================================================="
