#!/usr/bin/env bash
# ==============================================================================
# Midio – Klargjøring av Raspberry Pi SD-kort-bilde (.img) FØR skriving til kort
#
# Funksjoner:
#  - Setter Wi-Fi-nettverk (SSID), Wi-Fi-passord (lagres kun som 256-bit WPA-PSK
#    hex-hash via wpa_passphrase), landskode (NO) og DHCP eller Statisk IP.
#  - Setter vertsnavn (standard: midio -> http://midio.local), SSH-bruker med
#    SHA-512-hashet passord (openssl passwd -6) og valgfri SSH-nøkkel.
#  - Støtter automatisk BÅDE Raspberry Pi OS Trixie (cloud-init: user-data +
#    network-config) OG Bookworm (custom.toml + NetworkManager).
#  - Baker hele Midio inn i /opt/midio i .img-filen + midio-firstboot.service,
#    slik at Pi-en installerer og starter Midio helt automatisk første gang den
#    får strøm på Wi-Fi (100 % headless, null skjerm/tastatur/kabel nødvendig).
#
# Bruk:
#   1) Klargjør komplett .img-fil (laster ned Raspberry Pi OS 64-bit ved behov):
#      sudo bash deploy/pi/prepare_sd_image.sh [sti/til/raspios-lite-arm64.img.xz]
#
#   2) Kun generer oppstartsfiler (custom.toml + cloud-init) i en mappe (uten sudo):
#      bash deploy/pi/prepare_sd_image.sh --generate-boot-configs ./sd-boot-filer
# ==============================================================================
set -euo pipefail

MIDIO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
RASPIOS_LATEST_URL="https://downloads.raspberrypi.com/raspios_lite_arm64_latest"

MODE="image"
INPUT_IMAGE=""
CONFIG_OUT_DIR=""
ALLOW_LARGE_DRIVE="0"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --generate-boot-configs)
      MODE="configs_only"
      CONFIG_OUT_DIR="${2:-${MIDIO_ROOT}/build/sd-boot-configs}"
      shift $(( $# >= 2 ? 2 : 1 ))
      ;;
    --flash-only)
      MODE="flash_only"
      INPUT_IMAGE="${2:-${MIDIO_ROOT}/build/midio-sdcard-ready.img}"
      shift $(( $# >= 2 ? 2 : 1 ))
      ;;
    --allow-large-drive)
      ALLOW_LARGE_DRIVE="1"
      shift
      ;;
    -h|--help)
      sed -n '2,23p' "${BASH_SOURCE[0]}"
      echo "#   3) Kun skriv ferdigbygget .img med 7-lags sikkerhetssperre:"
      echo "#      sudo bash deploy/pi/prepare_sd_image.sh --flash-only [build/midio-sdcard-ready.img]"
      exit 0
      ;;
    *)
      INPUT_IMAGE="$1"
      shift
      ;;
  esac
done

if [[ "${MODE}" != "configs_only" && "${EUID}" -ne 0 ]]; then
  echo "Feil: Montering og/eller sikker skriving til SD-kort krever sudo."
  echo "Kjør: sudo bash deploy/pi/prepare_sd_image.sh ${INPUT_IMAGE}"
  echo "(Eller bruk --generate-boot-configs <mappe> uten sudo for kun konfigfiler.)"
  exit 1
fi

for cmd in wpa_passphrase openssl python3; do
  if ! command -v "${cmd}" >/dev/null 2>&1; then
    echo "Mangler påkrevd verktøy på PC-en: ${cmd}"
    exit 1
  fi
done

if [[ "${MODE}" != "configs_only" ]]; then
  for cmd in losetup xz mount umount lsblk dd findmnt; do
    if ! command -v "${cmd}" >/dev/null 2>&1; then
      echo "Mangler påkrevd verktøy på PC-en: ${cmd}"
      exit 1
    fi
  done
fi

# ==============================================================================
# 7-LAGS SIKKERHETSSPERRE FOR SKRIVING TIL SD-KORT (Linux)
# ==============================================================================
scan_disks_json() {
  local work_path="${1:-${MIDIO_ROOT}}"
  local allow_large="${2:-0}"
  python3 - "${work_path}" "${allow_large}" <<'PY'
import json, os, subprocess, sys

work_path = os.path.realpath(sys.argv[1])
allow_large = sys.argv[2] == "1"
MAX_BYTES = (2048 if allow_large else 256) * (1024 ** 3)
MIN_BYTES = int(3.5 * (1024 ** 3))

CRITICAL_MOUNTS = {"/", "/boot", "/boot/efi", "/home", "/var", "/usr", "/opt", "/srv", "/tmp", "[SWAP]"}
PROTECTED_FSTYPES = {"LVM2_member", "linux_raid_member", "crypto_LUKS", "zfs_member", "BitLocker"}
INTERNAL_BUSES = {"nvme", "sata", "ata", "sas", "iscsi", "fc", "virtio", "ide"}

# Finn hvilken blokkenhet arbeidsmappen / .img-filen ligger på
work_src = ""
try:
    work_src = subprocess.check_output(
        ["findmnt", "-n", "-o", "SOURCE", "--target", work_path],
        text=True, stderr=subprocess.DEVNULL
    ).strip()
except Exception:
    pass

raw = subprocess.check_output(
    ["lsblk", "-J", "-b", "-o", "NAME,PATH,SIZE,TYPE,RM,RO,TRAN,VENDOR,MODEL,SERIAL,FSTYPE,LABEL,MOUNTPOINTS"],
    text=True
)
tree = json.loads(raw).get("blockdevices", [])

def flatten_nodes(node):
    items = [node]
    for ch in node.get("children") or []:
        items.extend(flatten_nodes(ch))
    return items

candidates = []
blocked = []

for dev in tree:
    if dev.get("type") != "disk":
        continue
    name = str(dev.get("name") or "")
    path = str(dev.get("path") or f"/dev/{name}")
    if name.startswith(("loop", "ram", "zram", "dm-", "md", "sr", "mtd")) or "boot" in name:
        continue

    size_b = int(dev.get("size") or 0)
    size_gb = round(size_b / (1024 ** 3), 1)
    rm = bool(dev.get("rm"))
    ro = bool(dev.get("ro"))
    tran = str(dev.get("tran") or "").strip().lower()
    vendor = str(dev.get("vendor") or "").strip()
    model = str(dev.get("model") or "").strip()
    serial = str(dev.get("serial") or "").strip()
    hw_desc = " ".join(x for x in (vendor, model) if x).strip() or "Ukjent kortleser/medie"

    all_nodes = flatten_nodes(dev)
    mounts = []
    labels = []
    fstypes = set()
    holds_workspace = False

    for n in all_nodes:
        n_path = str(n.get("path") or "")
        if work_src and (n_path == work_src or work_src.startswith(n_path)):
            holds_workspace = True
        fst = str(n.get("fstype") or "").strip()
        if fst:
            fstypes.add(fst)
        lbl = str(n.get("label") or "").strip()
        if lbl:
            labels.append(f"{lbl} ({fst or 'ukjent'})")
        elif fst and n != dev:
            labels.append(fst)
        for mp in (n.get("mountpoints") or []):
            if mp:
                mounts.append(str(mp))

    reasons = []
    crit_hit = [
        m for m in mounts
        if m in CRITICAL_MOUNTS
        or not m.startswith(("/media/", "/run/media/"))
    ]
    if crit_hit:
        reasons.append(f"Aktiv system-/datamappe ({', '.join(crit_hit[:2])})")
    if holds_workspace:
        reasons.append("Inneholder Midio/.img-arbeidsmappe")
    prot_fs = fstypes & PROTECTED_FSTYPES
    if prot_fs:
        reasons.append(f"Beskyttet volum ({', '.join(sorted(prot_fs))})")
    if tran in INTERNAL_BUSES:
        reasons.append(f"Intern buss ({tran.upper()})")
    is_mmc_card = name.startswith("mmcblk") or tran == "mmc"
    if not rm and not is_mmc_card:
        reasons.append("Fastmontert ikke-flyttbar disk (RM=0)")
    if size_b == 0:
        reasons.append("Tom kortleser (intet SD-kort satt inn)")
    elif size_b < MIN_BYTES:
        reasons.append(f"For liten ({size_gb} GB < 4 GB)")
    elif size_b > MAX_BYTES:
        reasons.append(f"Størrelsessperre ({size_gb} GB > 256 GB – beskytter ekstern backup-disk)")
    if ro:
        reasons.append("Skrivebeskyttet (fysisk LOCK-bryter på SD-kortet)")

    entry = {
        "name": name,
        "path": path,
        "size_bytes": size_b,
        "size_gb": size_gb,
        "tran": (tran or ("mmc" if is_mmc_card else "ukjent")).upper(),
        "model": hw_desc,
        "serial": serial,
        "partitions": ", ".join(labels[:4]) if labels else "Tom / Uformatert",
        "mounts": mounts,
        "reasons": reasons,
    }
    if reasons:
        blocked.append(entry)
    else:
        candidates.append(entry)

print(json.dumps({"candidates": candidates, "blocked": blocked}, ensure_ascii=False))
PY
}

safe_flash_image() {
  local img_file="$1"
  if [[ ! -f "${img_file}" ]]; then
    echo "Feil: Fant ikke bildefilen '${img_file}'."
    exit 1
  fi
  local img_size
  img_size="$(stat -c '%s' "${img_file}")"

  while true; do
    local scan_json
    scan_json="$(scan_disks_json "${img_file}" "${ALLOW_LARGE_DRIVE}")"

    echo "------------------------------------------------------------------------------"
    echo "  7-LAGS SIKKERHETSSJEKK AV DISKER"
    echo "------------------------------------------------------------------------------"
    python3 - "${scan_json}" <<'PY'
import json, sys
data = json.loads(sys.argv[1])
if data["blocked"]:
    print("  Beskyttede enheter (automatisk LÅST for skriving):")
    for b in data["blocked"]:
        print(f"    [LÅST] {b['path']:<14} {b['size_gb']:>6} GB  {b['model'][:28]:<28} -> {'; '.join(b['reasons'])}")
    print("")
if not data["candidates"]:
    print("  Ingen godkjente flyttbare SD-kort (4–256 GB) funnet akkurat nå.")
else:
    print("  Godkjente flyttbare SD-kort som kan velges:")
    for idx, c in enumerate(data["candidates"], 1):
        ser = f" | SN: {c['serial']}" if c["serial"] else ""
        print(f"    [{idx}] {c['path']:<14} {c['size_gb']:>6} GB  ({c['tran']})  {c['model']}{ser}")
        print(f"        Eksisterende innhold: {c['partitions']}")
print("")
print("    [D] Oppdag SD-kort ved å ta det ut og sette det inn på nytt (ANBEFALT)")
print("    [O] Oppdater listen")
print("    [A] Avbryt (behold kun ferdig .img-fil)")
PY
    echo "------------------------------------------------------------------------------"
    read -r -p "Velg nummer [1..N], [D]eteksjon ved innsetting, [O]ppdater eller [A]vbryt: " CHOICE

    if [[ "${CHOICE,,}" == "a" || -z "${CHOICE}" ]]; then
      echo "Skriving avbrutt. Ferdig bildefil ligger trygt i: ${img_file}"
      return 0
    elif [[ "${CHOICE,,}" == "o" ]]; then
      continue
    elif [[ "${CHOICE,,}" == "d" ]]; then
      echo ""
      read -r -p "  1) TA UT SD-kortet fra PC-en nå, og trykk Enter... " _
      sleep 1
      local before_json
      before_json="$(scan_disks_json "${img_file}" "${ALLOW_LARGE_DRIVE}")"
      read -r -p "  2) SETT INN SD-kortet i PC-en igjen nå, vent 2 sek, og trykk Enter... " _
      sleep 2
      local after_json
      after_json="$(scan_disks_json "${img_file}" "${ALLOW_LARGE_DRIVE}")"
      local detected_idx
      detected_idx="$(python3 - "${before_json}" "${after_json}" <<'PY'
import json, sys
before_paths = {c["path"] for c in json.loads(sys.argv[1])["candidates"]}
after_cands = json.loads(sys.argv[2])["candidates"]
new_hits = [i for i, c in enumerate(after_cands, 1) if c["path"] not in before_paths]
print(new_hits[0] if len(new_hits) == 1 else "")
PY
)"
      if [[ -z "${detected_idx}" ]]; then
        echo "  -> Fant ikke nøyaktig ett nytt godkjent SD-kort (sjekk at kortet er 4–256 GB og ikke låst)."
        continue
      fi
      scan_json="${after_json}"
      CHOICE="${detected_idx}"
      echo "  -> [NYTT SD-KORT VERIFISERT] Valgte automatisk kandidat [${CHOICE}]!"
    fi

    if [[ ! "${CHOICE}" =~ ^[0-9]+$ ]]; then
      echo "  -> Ugyldig valg '${CHOICE}'."
      continue
    fi

    local selected_info
    selected_info="$(python3 - "${scan_json}" "${CHOICE}" <<'PY'
import json, sys
cands = json.loads(sys.argv[1])["candidates"]
idx = int(sys.argv[2]) - 1
if idx < 0 or idx >= len(cands):
    sys.exit(1)
c = cands[idx]
print(f"{c['path']}\t{c['name']}\t{c['size_bytes']}\t{c['size_gb']}\t{c['model']}\t{c['serial']}\t{c['partitions']}")
PY
)" || { echo "  -> Nummeret er utenfor listen."; continue; }

    local SD_DEV SD_NAME SD_BYTES SD_GB SD_MODEL SD_SERIAL SD_PARTS
    IFS=$'\t' read -r SD_DEV SD_NAME SD_BYTES SD_GB SD_MODEL SD_SERIAL SD_PARTS <<<"${selected_info}"

    if (( SD_BYTES < img_size )); then
      echo "  -> Avbrutt: SD-kortet (${SD_BYTES} byte) er mindre enn bildefilen (${img_size} byte)!"
      continue
    fi

    echo ""
    echo "=============================================================================="
    echo "  BEKREFT SKRIVING TIL SD-KORT (ALT PÅ KORTET SLETTES PERMANENT)"
    echo "=============================================================================="
    echo "  Enhet:        ${SD_DEV} (${SD_NAME})"
    echo "  Størrelse:    ${SD_GB} GB (${SD_BYTES} byte)"
    echo "  Maskinvare:   ${SD_MODEL}${SD_SERIAL:+ (SN: ${SD_SERIAL})}"
    echo "  Nåværende:    ${SD_PARTS}"
    echo "=============================================================================="
    local EXPECTED_PHRASE="SKRIV ${SD_NAME}"
    read -r -p "Skriv nøyaktig '${EXPECTED_PHRASE}' med store bokstaver for å starte: " CONFIRM_PHRASE
    if [[ "${CONFIRM_PHRASE}" != "${EXPECTED_PHRASE}" ]]; then
      echo "  -> Bekreftelse stemte ikke ('${CONFIRM_PHRASE}' != '${EXPECTED_PHRASE}'). Ingen data ble skrevet."
      return 0
    fi

    # Lag 6: TOCTOU-sjekk – verifiser at enheten ikke har endret størrelse/identitet mens vi ventet
    local live_bytes
    live_bytes="$(lsblk -b -dn -o SIZE "${SD_DEV}" 2>/dev/null | tr -d '[:space:]')"
    if [[ "${live_bytes}" != "${SD_BYTES}" ]]; then
      echo "KRITISK SIKKERHETSAVBRUDD: Enheten ${SD_DEV} endret størrelse/status før skriving! Avbryter."
      exit 1
    fi

    # Lag 7: 5 sekunders nødbrems-nedtelling før første sektor berøres
    echo ""
    echo "Starter skriving til ${SD_DEV} (${SD_MODEL}, ${SD_GB} GB) om 5 sekunder – trykk Ctrl+C for å avbryte!"
    for sec in 5 4 3 2 1; do
      printf "  %d...\r" "${sec}"
      sleep 1
    done
    echo "  Starter skriving nå!                                "

    # Avmonter eventuelle automatisk monterte partisjoner på SD-kortet
    for part in $(lsblk -ln -o PATH "${SD_DEV}" | tail -n +2); do
      umount "${part}" 2>/dev/null || true
    done

    dd if="${img_file}" of="${SD_DEV}" bs=4M status=progress conv=fsync
    sync
    echo ""
    echo "==> FERDIG SKREVET OG SYNKRONISERT! Du kan nå ta ut SD-kortet og sette det i Raspberry Pi-en."
    return 0
  done
}

if [[ "${MODE}" == "flash_only" ]]; then
  if [[ -f "${INPUT_IMAGE}" ]]; then
    BAKED_INFO="$(python3 - "${INPUT_IMAGE}" <<'PY' 2>/dev/null || true
import mmap, re, sys
with open(sys.argv[1], "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
    m_h = re.search(rb'export MIDIO_HOSTNAME="([a-z0-9-]+)"', mm)
    m_d = re.search(rb'export MIDIO_DEVICE_NAME="([^\n"]+)"', mm)
    if m_h:
        h = m_h.group(1).decode("utf-8", "replace")
        d = m_d.group(1).decode("utf-8", "replace") if m_d else h.capitalize()
        print(f"{h}.local (Visningsnavn: {d})")
PY
)"
    if [[ -n "${BAKED_INFO}" ]]; then
      echo "==> Bildefil (${INPUT_IMAGE}) har innbakt vertsnavn: http://${BAKED_INFO}"
    fi
  fi
  safe_flash_image "${INPUT_IMAGE}"
  exit 0
fi

# --- Hjelpefunksjoner for trygg streng-escaping ---
yaml_escape() {
  python3 -c 'import json, sys; print(json.dumps(sys.argv[1]))' "$1"
}

validate_hostname() {
  [[ "$1" =~ ^[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?$ ]]
}

validate_username() {
  [[ "$1" =~ ^[a-z_][a-z0-9_-]{0,30}$ ]]
}

validate_cidr_ip() {
  python3 - "$1" <<'PY'
import ipaddress, sys
try:
    iface = ipaddress.IPv4Interface(sys.argv[1])
    if iface.network.prefixlen < 8 or iface.network.prefixlen > 30:
        sys.exit(1)
except ValueError:
    sys.exit(1)
PY
}

validate_ipv4() {
  python3 - "$1" <<'PY'
import ipaddress, sys
try:
    ipaddress.IPv4Address(sys.argv[1])
except ValueError:
    sys.exit(1)
PY
}

echo "=============================================================================="
echo "  Midio – Forhåndskonfigurasjon av Wi-Fi, Nettverk og Headless SD-kort-bilde"
echo "=============================================================================="
echo "  TIPS OM WI-FI PÅ RASPBERRY PI:"
echo "   - RPi 3 Model B (uten +) og Pi Zero 2 W støtter KUN 2,4 GHz (Wi-Fi 4) + WPA2!"
echo "   - RPi 3B+, RPi 4 og RPi 5 støtter både 2,4 GHz og 5 GHz (Wi-Fi 5 / 802.11ac),"
echo "     men IKKE 6 GHz eller ren WPA3-only. Bruk gjerne et SSID med 2,4 GHz + WPA2."
echo "------------------------------------------------------------------------------"

# --- 1. Wi-Fi SSID og Passord ---
WIFI_SSID=""
while [[ -z "${WIFI_SSID}" ]]; do
  read -r -p "Wi-Fi-nettverksnavn (SSID): " WIFI_SSID
  if [[ -z "${WIFI_SSID}" || "${#WIFI_SSID}" -gt 32 ]]; then
    echo "  -> SSID må være mellom 1 og 32 tegn."
    WIFI_SSID=""
  fi
done

read -r -p "Er Wi-Fi-nettverket skjult (hidden SSID)? [j/N]: " WIFI_HIDDEN_ANS
WIFI_HIDDEN="false"
if [[ "${WIFI_HIDDEN_ANS,,}" == "j" || "${WIFI_HIDDEN_ANS,,}" == "ja" || "${WIFI_HIDDEN_ANS,,}" == "y" ]]; then
  WIFI_HIDDEN="true"
fi

WIFI_PSK_HEX=""
while [[ -z "${WIFI_PSK_HEX}" ]]; do
  read -r -s -p "Wi-Fi-passord (8–63 tegn, vises ikke): " WIFI_PASS_1
  echo ""
  read -r -s -p "Bekreft Wi-Fi-passord:                 " WIFI_PASS_2
  echo ""
  if [[ "${WIFI_PASS_1}" != "${WIFI_PASS_2}" ]]; then
    echo "  -> Passordene var ikke like. Prøv igjen."
    continue
  fi
  if [[ "${#WIFI_PASS_1}" -lt 8 || "${#WIFI_PASS_1}" -gt 63 ]]; then
    echo "  -> WPA2/WPA3-passord må være mellom 8 og 63 tegn."
    continue
  fi
  # Beregn 256-bit WPA-PSK via stdin (unngår lekkasje i prosessliste og på FAT32)
  WIFI_PSK_HEX="$(printf '%s\n' "${WIFI_PASS_1}" | wpa_passphrase "${WIFI_SSID}" 2>/dev/null | awk -F= '/^[[:space:]]*psk=[0-9a-f]{64}$/{print $2}')"
  unset WIFI_PASS_1 WIFI_PASS_2
  if [[ "${#WIFI_PSK_HEX}" -ne 64 ]]; then
    echo "  -> Kunne ikke beregne WPA-PSK for oppgitt SSID/passord. Prøv igjen."
    WIFI_PSK_HEX=""
  fi
done
echo "  [OK] Wi-Fi-passord konvertert til 256-bit WPA-PSK hash."

# --- 2. Nettverksinnstillinger (DHCP eller Statisk IP), Vertsnavn & Visningsnavn ---
# Tøm eventuelle ekstra tastetrykk (Enter) fra tastaturbufferen etter skjult passord-input
while read -r -t 0.05 -n 1000 _; do :; done 2>/dev/null || true

PI_HOSTNAME=""
while [[ -z "${PI_HOSTNAME}" ]]; do
  read -r -p "Vertsnavn på nettverket (f.eks. kieran -> http://kieran.local) [midio]: " RAW_PI_HOSTNAME
  CLEAN_HOST="${RAW_PI_HOSTNAME,,}"
  CLEAN_HOST="${CLEAN_HOST#https://}"
  CLEAN_HOST="${CLEAN_HOST#http://}"
  CLEAN_HOST="${CLEAN_HOST%%/*}"
  CLEAN_HOST="${CLEAN_HOST%.local}"
  CLEAN_HOST="${CLEAN_HOST%.lan}"
  CLEAN_HOST="${CLEAN_HOST//[ _]/-}"
  # Trim ledende/etterfølgende bindestreker
  while [[ "${CLEAN_HOST}" == -* ]]; do CLEAN_HOST="${CLEAN_HOST#-}"; done
  while [[ "${CLEAN_HOST}" == *- ]]; do CLEAN_HOST="${CLEAN_HOST%-}"; done
  CLEAN_HOST="${CLEAN_HOST:-midio}"
  if validate_hostname "${CLEAN_HOST}"; then
    PI_HOSTNAME="${CLEAN_HOST}"
  else
    echo "  -> Ugyldig vertsnavn '${RAW_PI_HOSTNAME}'. Bruk kun bokstaver (a-z), tall (0-9) og bindestrek (-), f.eks. 'kieran'."
  fi
done

DEFAULT_DISPLAY_NAME="${PI_HOSTNAME^}"
read -r -p "Visningsnavn for AirPlay, Web & TV [${DEFAULT_DISPLAY_NAME}]: " RAW_DISPLAY_NAME
CLEAN_DISP="$(printf '%s' "${RAW_DISPLAY_NAME}" | tr -d '\r\n"`$\\' | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')"
DISPLAY_DEVICE_NAME="${CLEAN_DISP:-${DEFAULT_DISPLAY_NAME}}"
echo "  [OK] Enheten blir tilgjengelig på http://${PI_HOSTNAME}.local (Visningsnavn: ${DISPLAY_DEVICE_NAME})."

read -r -p "IP-oppsett – bruk automatisk DHCP (anbefalt) eller Statisk IP? [D/s]: " NET_MODE_ANS
USE_STATIC_IP="false"
STATIC_IP_CIDR=""
STATIC_GW=""
STATIC_DNS="1.1.1.1,9.9.9.9"

if [[ "${NET_MODE_ANS,,}" == "s" || "${NET_MODE_ANS,,}" == "statisk" ]]; then
  USE_STATIC_IP="true"
  while true; do
    read -r -p "Statisk IPv4 med prefiks (f.eks. 192.168.1.50/24): " STATIC_IP_CIDR
    if validate_cidr_ip "${STATIC_IP_CIDR}"; then break; fi
    echo "  -> Ugyldig format. Eksempel: 192.168.1.50/24"
  done
  while true; do
    read -r -p "Ruter / Gateway IPv4 (f.eks. 192.168.1.1):         " STATIC_GW
    if validate_ipv4 "${STATIC_GW}"; then break; fi
    echo "  -> Ugyldig IPv4-adresse."
  done
  read -r -p "DNS-servere kommaseparert [1.1.1.1,9.9.9.9]:       " DNS_INPUT
  if [[ -n "${DNS_INPUT}" ]]; then
    STATIC_DNS="${DNS_INPUT// /}"
  fi
fi

# --- 3. SSH-bruker, Passord og SSH-nøkkel ---
CALLING_USER="${SUDO_USER:-${USER:-pi}}"
read -r -p "Linux/SSH-brukernavn på Pi-en [pi]: " PI_USERNAME
PI_USERNAME="${PI_USERNAME:-pi}"
if ! validate_username "${PI_USERNAME}"; then
  echo "Ugyldig brukernavn. Bruker 'pi'."
  PI_USERNAME="pi"
fi

USER_SHADOW_HASH=""
while [[ -z "${USER_SHADOW_HASH}" ]]; do
  read -r -s -p "SSH-passord for '${PI_USERNAME}' (minst 6 tegn, vises ikke): " UPASS_1
  echo ""
  read -r -s -p "Bekreft SSH-passord:                                 " UPASS_2
  echo ""
  if [[ "${UPASS_1}" != "${UPASS_2}" ]]; then
    echo "  -> Passordene var ikke like. Prøv igjen."
    continue
  fi
  if [[ "${#UPASS_1}" -lt 6 ]]; then
    echo "  -> Passordet må være minst 6 tegn."
    continue
  fi
  USER_SHADOW_HASH="$(printf '%s\n' "${UPASS_1}" | openssl passwd -6 -stdin)"
  unset UPASS_1 UPASS_2
done
echo "  [OK] SSH-brukerpassord kryptert med SHA-512 (\$6\$)."

CALLER_HOME="$(getent passwd "${CALLING_USER}" | cut -d: -f6 || echo "${HOME}")"
DETECTED_SSH_KEY=""
for key_candidate in "${CALLER_HOME}/.ssh/id_ed25519.pub" "${CALLER_HOME}/.ssh/id_rsa.pub"; do
  if [[ -f "${key_candidate}" ]]; then
    DETECTED_SSH_KEY="$(head -n 1 "${key_candidate}" | tr -d '\r\n')"
    break
  fi
done

SSH_PUBKEY=""
if [[ -n "${DETECTED_SSH_KEY}" ]]; then
  read -r -p "Legg inn din lokale SSH-nøkkel (${CALLER_HOME}/.ssh/*.pub) for passordfri SSH? [J/n]: " ADD_KEY_ANS
  if [[ "${ADD_KEY_ANS,,}" != "n" && "${ADD_KEY_ANS,,}" != "nei" ]]; then
    SSH_PUBKEY="${DETECTED_SSH_KEY}"
  fi
fi

# --- 4. Midio Admin-PIN for Web-grensesnittet ---
MIDIO_PIN=""
while [[ -z "${MIDIO_PIN}" ]]; do
  read -r -s -p "Velg Admin-PIN for Midio web-grensesnittet (minst 4 tegn): " PIN_1
  echo ""
  read -r -s -p "Bekreft Midio Admin-PIN:                                   " PIN_2
  echo ""
  if [[ "${PIN_1}" != "${PIN_2}" ]]; then
    echo "  -> PIN-kodene var ikke like."
    continue
  fi
  if [[ "${#PIN_1}" -lt 4 || "${#PIN_1}" -gt 64 ]]; then
    echo "  -> PIN må være mellom 4 og 64 tegn."
    continue
  fi
  MIDIO_PIN="${PIN_1}"
  unset PIN_1 PIN_2
done

# --- 4b. Landkode for Radiokanaler, Wi-Fi-frekvenser & Tidssone ---
read -r -p "Landkode for radiokatalog og Wi-Fi (f.eks. NO, GB, US, AU, CA, SE, DK, DE) [NO]: " RAW_COUNTRY
MIDIO_COUNTRY="${RAW_COUNTRY:-NO}"
MIDIO_COUNTRY="${MIDIO_COUNTRY^^}"
[[ "${MIDIO_COUNTRY}" == "UK" ]] && MIDIO_COUNTRY="GB"
if [[ ! "${MIDIO_COUNTRY}" =~ ^[A-Z]{2}$ ]]; then
  echo "  -> Ugyldig kode, bruker NO."
  MIDIO_COUNTRY="NO"
fi
case "${MIDIO_COUNTRY}" in
  NO) PI_TIMEZONE="Europe/Oslo"; PI_KEYMAP="no" ;;
  GB) PI_TIMEZONE="Europe/London"; PI_KEYMAP="gb" ;;
  IE) PI_TIMEZONE="Europe/Dublin"; PI_KEYMAP="gb" ;;
  US) PI_TIMEZONE="America/New_York"; PI_KEYMAP="us" ;;
  CA) PI_TIMEZONE="America/Toronto"; PI_KEYMAP="us" ;;
  AU) PI_TIMEZONE="Australia/Sydney"; PI_KEYMAP="us" ;;
  NZ) PI_TIMEZONE="Pacific/Auckland"; PI_KEYMAP="us" ;;
  SE) PI_TIMEZONE="Europe/Stockholm"; PI_KEYMAP="se" ;;
  DK) PI_TIMEZONE="Europe/Copenhagen"; PI_KEYMAP="dk" ;;
  DE) PI_TIMEZONE="Europe/Berlin"; PI_KEYMAP="de" ;;
  *)  PI_TIMEZONE="UTC"; PI_KEYMAP="us" ;;
esac
echo "  [OK] Land satt til ${MIDIO_COUNTRY} (tidssone: ${PI_TIMEZONE})."

# --- Funksjon som skriver både custom.toml (Bookworm) og cloud-init (Trixie) ---
write_custom_toml() {
  local target_file="$1"
  local ssid_escaped
  ssid_escaped="$(yaml_escape "${WIFI_SSID}")"
  local hash_escaped
  hash_escaped="$(yaml_escape "${USER_SHADOW_HASH}")"

  cat >"${target_file}" <<EOF
config_version = 1

[system]
hostname = "${PI_HOSTNAME}"

[user]
name = "${PI_USERNAME}"
password = ${hash_escaped}
password_encrypted = true

[ssh]
enabled = true
password_authentication = true
EOF

  if [[ -n "${SSH_PUBKEY}" ]]; then
    local key_escaped
    key_escaped="$(yaml_escape "${SSH_PUBKEY}")"
    cat >>"${target_file}" <<EOF
authorized_keys = [${key_escaped}]
EOF
  fi

  cat >>"${target_file}" <<EOF

[wlan]
ssid = ${ssid_escaped}
password = "${WIFI_PSK_HEX}"
password_encrypted = true
hidden = ${WIFI_HIDDEN}
country = "${MIDIO_COUNTRY}"

[locale]
keymap = "${PI_KEYMAP}"
timezone = "${PI_TIMEZONE}"
EOF
}

write_cloud_init_files() {
  local boot_dir="$1"
  local include_firstboot_cmd="$2"
  local ssid_escaped
  ssid_escaped="$(yaml_escape "${WIFI_SSID}")"
  local hash_escaped
  hash_escaped="$(yaml_escape "${USER_SHADOW_HASH}")"

  cat >"${boot_dir}/meta-data" <<EOF
instance-id: ${PI_HOSTNAME}-01
local-hostname: ${PI_HOSTNAME}
EOF

  cat >"${boot_dir}/user-data" <<EOF
#cloud-config
hostname: ${PI_HOSTNAME}
manage_etc_hosts: true
timezone: ${PI_TIMEZONE}
enable_ssh: true
ssh_pwauth: true
chpasswd:
  expire: false

users:
  - name: ${PI_USERNAME}
    passwd: ${hash_escaped}
    lock_passwd: false
    shell: /bin/bash
    sudo: ALL=(ALL) NOPASSWD:ALL
    groups: [adm, dialout, cdrom, audio, video, plugdev, users, netdev, gpio, i2c, spi]
EOF

  if [[ -n "${SSH_PUBKEY}" ]]; then
    local key_escaped
    key_escaped="$(yaml_escape "${SSH_PUBKEY}")"
    cat >>"${boot_dir}/user-data" <<EOF
    ssh_authorized_keys:
      - ${key_escaped}
EOF
  fi

  cat >>"${boot_dir}/user-data" <<EOF

runcmd:
  - [ timedatectl, set-timezone, ${PI_TIMEZONE} ]
  - [ raspi-config, nonint, do_wifi_country, ${MIDIO_COUNTRY} ]
  - [ rfkill, unblock, wifi ]
  - [ systemctl, enable, --now, ssh ]
EOF

  if [[ "${include_firstboot_cmd}" == "true" ]]; then
    # Bruk --no-block så cloud-final.service ikke venter på en enhet som har After=cloud-final.service
    cat >>"${boot_dir}/user-data" <<EOF
  - [ systemctl, start, --no-block, midio-firstboot.service ]
EOF
  fi

  # Skriv Netplan / cloud-init network-config
  if [[ "${USE_STATIC_IP}" == "true" ]]; then
    local dns_yaml="[${STATIC_DNS}]"
    cat >"${boot_dir}/network-config" <<EOF
network:
  version: 2
  ethernets:
    eth0:
      dhcp4: true
      optional: true
  wifis:
    wlan0:
      dhcp4: false
      regulatory-domain: "${MIDIO_COUNTRY}"
      addresses:
        - ${STATIC_IP_CIDR}
      routes:
        - to: default
          via: ${STATIC_GW}
      nameservers:
        addresses: ${dns_yaml}
      access-points:
        ${ssid_escaped}:
          password: "${WIFI_PSK_HEX}"
          hidden: ${WIFI_HIDDEN}
EOF
  else
    cat >"${boot_dir}/network-config" <<EOF
network:
  version: 2
  ethernets:
    eth0:
      dhcp4: true
      optional: true
  wifis:
    wlan0:
      dhcp4: true
      regulatory-domain: "${MIDIO_COUNTRY}"
      access-points:
        ${ssid_escaped}:
          password: "${WIFI_PSK_HEX}"
          hidden: ${WIFI_HIDDEN}
EOF
  fi
}

# --- Hurtigmodus: Kun generer oppstartsfiler uten å montere .img ---
if [[ "${MODE}" == "configs_only" ]]; then
  mkdir -p "${CONFIG_OUT_DIR}/bookworm" "${CONFIG_OUT_DIR}/trixie-cloud-init"
  chmod 700 "${CONFIG_OUT_DIR}"
  write_custom_toml "${CONFIG_OUT_DIR}/bookworm/custom.toml"
  write_cloud_init_files "${CONFIG_OUT_DIR}/trixie-cloud-init" "false"
  chmod 600 "${CONFIG_OUT_DIR}/bookworm/custom.toml" "${CONFIG_OUT_DIR}/trixie-cloud-init/"*
  unset MIDIO_PIN
  echo ""
  echo "Ferdig! Genererte krypterte oppstartsfiler i: ${CONFIG_OUT_DIR}"
  echo "  - For Bookworm SD-kort: kopier bookworm/custom.toml til bootfs-partisjonen."
  echo "  - For Trixie SD-kort:   kopier trixie-cloud-init/* til bootfs-partisjonen."
  exit 0
fi

# --- Standardmodus: Klargjør en komplett, oppstartsklar .img-fil ---
BUILD_DIR="${MIDIO_ROOT}/build"
mkdir -p "${BUILD_DIR}"
chown "${CALLING_USER}:${CALLING_USER}" "${BUILD_DIR}" || true

if [[ -z "${INPUT_IMAGE}" ]]; then
  CACHED_XZ="${BUILD_DIR}/raspios-lite-arm64.img.xz"
  if [[ -f "${CACHED_XZ}" ]]; then
    read -r -p "Fant tidligere nedlastet ${CACHED_XZ}. Bruk denne? [J/n]: " USE_CACHED
    if [[ "${USE_CACHED,,}" != "n" ]]; then
      INPUT_IMAGE="${CACHED_XZ}"
    fi
  fi
fi

if [[ -z "${INPUT_IMAGE}" ]]; then
  echo ""
  echo "Ingen lokal .img / .img.xz-fil ble oppgitt."
  read -r -p "Vil du laste ned offisiell Raspberry Pi OS Lite (64-bit) nå? [J/n]: " DL_ANS
  if [[ "${DL_ANS,,}" == "n" || "${DL_ANS,,}" == "nei" ]]; then
    read -r -p "Oppgi full sti til din lokale .img eller .img.xz-fil: " INPUT_IMAGE
  else
    INPUT_IMAGE="${BUILD_DIR}/raspios-lite-arm64.img.xz"
    echo "==> Laster ned Raspberry Pi OS Lite (64-bit) fra downloads.raspberrypi.com..."
    curl -fL --progress-bar "${RASPIOS_LATEST_URL}" -o "${INPUT_IMAGE}"
    chown "${CALLING_USER}:${CALLING_USER}" "${INPUT_IMAGE}" || true
  fi
fi

if [[ ! -f "${INPUT_IMAGE}" ]]; then
  echo "Feil: Fant ikke bildefilen '${INPUT_IMAGE}'."
  exit 1
fi

OUTPUT_IMAGE="${BUILD_DIR}/midio-sdcard-ready.img"
echo "==> Klargjør arbeidsbilde: ${OUTPUT_IMAGE} ..."
if [[ "${INPUT_IMAGE}" == *.xz ]]; then
  xz -dc "${INPUT_IMAGE}" >"${OUTPUT_IMAGE}"
else
  cp -f "${INPUT_IMAGE}" "${OUTPUT_IMAGE}"
fi

LOOP_DEV=""
MNT_BOOT=""
MNT_ROOT=""

cleanup() {
  set +e
  if [[ -n "${MNT_BOOT}" ]] && mountpoint -q "${MNT_BOOT}"; then umount "${MNT_BOOT}"; fi
  if [[ -n "${MNT_ROOT}" ]] && mountpoint -q "${MNT_ROOT}"; then umount "${MNT_ROOT}"; fi
  [[ -n "${MNT_BOOT}" ]] && rmdir "${MNT_BOOT}" 2>/dev/null
  [[ -n "${MNT_ROOT}" ]] && rmdir "${MNT_ROOT}" 2>/dev/null
  if [[ -n "${LOOP_DEV}" ]]; then losetup -d "${LOOP_DEV}" 2>/dev/null; fi
}
trap cleanup EXIT

LOOP_DEV="$(losetup -Pf --show "${OUTPUT_IMAGE}")"
MNT_BOOT="$(mktemp -d /tmp/midio-boot.XXXXXX)"
MNT_ROOT="$(mktemp -d /tmp/midio-root.XXXXXX)"

# Vent et øyeblikk på at kjernen oppretter partisjonsnoder (p1 / p2)
partprobe "${LOOP_DEV}" 2>/dev/null || true
sleep 1

mount "${LOOP_DEV}p1" "${MNT_BOOT}"
mount "${LOOP_DEV}p2" "${MNT_ROOT}"

echo "==> Detekterer oppstartssystem i Raspberry Pi OS-bildet..."
if [[ -f "${MNT_BOOT}/user-data" || -d "${MNT_ROOT}/etc/cloud" ]]; then
  echo "  -> Detektert: Raspberry Pi OS med cloud-init (Trixie/nyere). Skriver user-data & network-config..."
  write_cloud_init_files "${MNT_BOOT}" "true"
  touch "${MNT_BOOT}/ssh"
else
  echo "  -> Detektert: Raspberry Pi OS Bookworm (imager_custom). Skriver custom.toml..."
  write_custom_toml "${MNT_BOOT}/custom.toml"
  touch "${MNT_BOOT}/ssh"

  # Hvis statisk IP ble valgt på Bookworm, legg inn ferdig NetworkManager-profil i rootfs
  if [[ "${USE_STATIC_IP}" == "true" && -d "${MNT_ROOT}/etc/NetworkManager/system-connections" ]]; then
    NM_UUID="$(python3 -c 'import uuid; print(uuid.uuid4())')"
    NM_DNS="${STATIC_DNS//,/;};"
    NM_FILE="${MNT_ROOT}/etc/NetworkManager/system-connections/midio-static.nmconnection"
    cat >"${NM_FILE}" <<EOF
[connection]
id=midio-wifi
uuid=${NM_UUID}
type=wifi
autoconnect=true
autoconnect-priority=10

[wifi]
mode=infrastructure
ssid=${WIFI_SSID}
hidden=${WIFI_HIDDEN}

[wifi-security]
key-mgmt=wpa-psk
psk=${WIFI_PSK_HEX}

[ipv4]
method=manual
address1=${STATIC_IP_CIDR},${STATIC_GW}
dns=${NM_DNS}

[ipv6]
method=auto
EOF
    chmod 600 "${NM_FILE}"
    chown 0:0 "${NM_FILE}"
  fi
fi

# Sørg for at Wi-Fi ikke er blokkert av rfkill ved første oppstart
if [[ -d "${MNT_ROOT}/var/lib/systemd/rfkill" ]]; then
  for rf in "${MNT_ROOT}/var/lib/systemd/rfkill/"*; do
    [[ -f "${rf}" ]] && echo "0" >"${rf}"
  done
fi

echo "==> Baker Midio-applikasjonen og automatisk førstegangs-oppsett inn i /opt/midio..."
mkdir -p "${MNT_ROOT}/opt/midio"
tar -C "${MIDIO_ROOT}" \
  --exclude="./build" \
  --exclude="./node_modules" \
  --exclude="./.git" \
  --exclude="./.env" \
  --exclude="./.venv" \
  --exclude="__pycache__" \
  -cf - . | tar -C "${MNT_ROOT}/opt/midio" -xf -

RAND_SECRET="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
RAND_DBPASS="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"

cat >"${MNT_ROOT}/opt/midio/.env" <<EOF
MIDIO_DEVICE_NAME=${DISPLAY_DEVICE_NAME}
MIDIO_COUNTRY=${MIDIO_COUNTRY}
SECRET_KEY=${RAND_SECRET}
POSTGRES_DB=midio
POSTGRES_USER=midio
POSTGRES_PASSWORD=${RAND_DBPASS}
MIDIO_ADMIN_PIN=${MIDIO_PIN}
MIDIO_COOKIE_SECURE=0
MIDIO_HTTP_BIND=0.0.0.0
EOF
chmod 600 "${MNT_ROOT}/opt/midio/.env"
unset MIDIO_PIN

cat >"${MNT_ROOT}/usr/local/sbin/midio-firstboot-run.sh" <<EOF
#!/usr/bin/env bash
set -euo pipefail
exec >/var/log/midio-firstboot.log 2>&1
echo "[\$(date -Is)] Starter Midio automatisk førstegangs-installasjon..."
/usr/bin/python3 /opt/midio/hostd/hooks/boot_splash_fb0.py --mode=firstboot --title="${DISPLAY_DEVICE_NAME}" 2>/dev/null || true

# Vent til Wi-Fi har internett-tilkobling (opptil 3 minutter)
for i in {1..90}; do
  if getent hosts deb.debian.org >/dev/null 2>&1 || getent hosts github.com >/dev/null 2>&1; then
    break
  fi
  sleep 2
done

# Fjern eventuelle oppstarts-Wi-Fi-filer fra ukryptert FAT32 boot-partisjon nå som OS har importert dem
rm -f /boot/firmware/custom.toml /boot/custom.toml

export MIDIO_PI_USER="${PI_USERNAME}"
export MIDIO_HOSTNAME="${PI_HOSTNAME}"
export MIDIO_DEVICE_NAME="${DISPLAY_DEVICE_NAME}"
bash /opt/midio/deploy/pi/setup_pi.sh

systemctl disable midio-firstboot.service || true
touch /var/lib/midio/.firstboot_complete
echo "[\$(date -Is)] Midio førstegangs-installasjon fullført!"
EOF
chmod 750 "${MNT_ROOT}/usr/local/sbin/midio-firstboot-run.sh"

cat >"${MNT_ROOT}/etc/systemd/system/midio-firstboot.service" <<EOF
[Unit]
Description=Midio Unattended First-Boot Provisioning
After=network-online.target cloud-final.service
Wants=network-online.target
ConditionPathExists=!/var/lib/midio/.firstboot_complete

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/midio-firstboot-run.sh
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF

chmod +x "${MNT_ROOT}/opt/midio/deploy/pi/"*.sh "${MNT_ROOT}/opt/midio/hostd/hooks/"*.py 2>/dev/null || true

cat >"${MNT_ROOT}/etc/systemd/system/midio-bootsplash.service" <<EOF
[Unit]
Description=Midio HDMI Framebuffer Boot Splash
DefaultDependencies=no
After=local-fs.target systemd-udevd.service
Before=getty@tty1.service eph0-boot-splash.service eph0-room-signage.service midio-hostd.service
ConditionPathExists=/dev/fb0
ConditionPathExists=!/etc/systemd/system/eph0-boot-splash.service

[Service]
Type=oneshot
User=root
ExecStart=/usr/bin/python3 /opt/midio/hostd/hooks/boot_splash_fb0.py --mode=boot --title="${DISPLAY_DEVICE_NAME}"
RemainAfterExit=yes

[Install]
WantedBy=sysinit.target multi-user.target
EOF

mkdir -p "${MNT_ROOT}/etc/systemd/system/sysinit.target.wants" "${MNT_ROOT}/etc/systemd/system/multi-user.target.wants"
ln -sf /etc/systemd/system/midio-bootsplash.service \
  "${MNT_ROOT}/etc/systemd/system/sysinit.target.wants/midio-bootsplash.service"
ln -sf /etc/systemd/system/midio-firstboot.service \
  "${MNT_ROOT}/etc/systemd/system/multi-user.target.wants/midio-firstboot.service"

# Stille kjerneoppstart (skjul firmware-regnbue og konsolltekst på TV-en så Midio-logo vises rent fra sekund 1)
python3 - "${MNT_BOOT}" <<'PY' || true
import sys
from pathlib import Path

boot = Path(sys.argv[1])
cfg = boot / "config.txt"
if cfg.is_file():
    txt = cfg.read_text(encoding="utf-8", errors="replace")
    if "disable_splash=1" not in txt:
        sep = "" if txt.endswith("\n") else "\n"
        cfg.write_text(f"{txt}{sep}\n# Midio stille oppstart\ndisable_splash=1\n", encoding="utf-8")

cmd = boot / "cmdline.txt"
if cmd.is_file():
    raw = " ".join(cmd.read_text(encoding="utf-8", errors="replace").split())
    if raw and "root=" in raw:
        tokens = [("console=tty3" if t == "console=tty1" else t) for t in raw.split(" ")]
        for flag in ("quiet", "loglevel=3", "systemd.show_status=false", "logo.nologo", "vt.global_cursor_default=0"):
            key = flag.split("=", 1)[0]
            if not any(t == flag or t.startswith(key + "=") for t in tokens):
                tokens.append(flag)
        cmd.write_text(" ".join(tokens) + "\n", encoding="utf-8")
PY

# Tving SSH-tjenesten aktiv fra aller første sekund ved oppstart (uavhengig av OS-versjon)
if [[ -f "${MNT_ROOT}/usr/lib/systemd/system/ssh.service" ]]; then
  ln -sf /usr/lib/systemd/system/ssh.service \
    "${MNT_ROOT}/etc/systemd/system/multi-user.target.wants/ssh.service"
elif [[ -f "${MNT_ROOT}/lib/systemd/system/ssh.service" ]]; then
  ln -sf /lib/systemd/system/ssh.service \
    "${MNT_ROOT}/etc/systemd/system/multi-user.target.wants/ssh.service"
fi

sync
umount "${MNT_BOOT}"
umount "${MNT_ROOT}"
losetup -d "${LOOP_DEV}"
LOOP_DEV=""

chown "${CALLING_USER}:${CALLING_USER}" "${OUTPUT_IMAGE}" || true

echo ""
echo "=============================================================================="
echo "  FERDIG! Oppstartsklar bildefil er bygget:"
echo "  -> ${OUTPUT_IMAGE}"
echo "=============================================================================="
echo "  Innbakt konfigurasjon:"
echo "    - Wi-Fi SSID:       ${WIFI_SSID} (256-bit WPA-PSK, landskode ${MIDIO_COUNTRY})"
echo "    - IP-modus:         $( [[ "${USE_STATIC_IP}" == "true" ]] && echo "Statisk (${STATIC_IP_CIDR})" || echo "DHCP" )"
echo "    - Adresse på LAN:   http://${PI_HOSTNAME}.local"
echo "    - SSH-innlogging:   ssh ${PI_USERNAME}@${PI_HOSTNAME}.local"
echo "    - Auto-install:     Midio ligger i /opt/midio og settes opp automatisk ved første oppstart!"
echo ""

read -r -p "Vil du skrive bildet til et tilkoblet SD-kort nå (med 7-lags sikkerhetssperre)? [j/N]: " FLASH_NOW
if [[ "${FLASH_NOW,,}" == "j" || "${FLASH_NOW,,}" == "ja" ]]; then
  safe_flash_image "${OUTPUT_IMAGE}"
else
  echo "Du kan når som helst skrive filen trygt til SD-kortet senere med:"
  echo "  sudo bash deploy/pi/prepare_sd_image.sh --flash-only ${OUTPUT_IMAGE}"
fi
