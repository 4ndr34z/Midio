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

if [[ "${1:-}" == "--generate-boot-configs" ]]; then
  MODE="configs_only"
  CONFIG_OUT_DIR="${2:-${MIDIO_ROOT}/build/sd-boot-configs}"
elif [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  sed -n '2,23p' "${BASH_SOURCE[0]}"
  exit 0
else
  INPUT_IMAGE="${1:-}"
fi

if [[ "${MODE}" == "image" && "${EUID}" -ne 0 ]]; then
  echo "Feil: Montering og klargjøring av .img-fil krever sudo."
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

if [[ "${MODE}" == "image" ]]; then
  for cmd in losetup xz mount umount lsblk dd; do
    if ! command -v "${cmd}" >/dev/null 2>&1; then
      echo "Mangler påkrevd verktøy på PC-en: ${cmd}"
      exit 1
    fi
  done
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

# --- 2. Nettverksinnstillinger (DHCP eller Statisk IP) & Vertsnavn ---
read -r -p "Vertsnavn på nettverket [midio]: " PI_HOSTNAME
PI_HOSTNAME="${PI_HOSTNAME:-midio}"
PI_HOSTNAME="${PI_HOSTNAME,,}"
if ! validate_hostname "${PI_HOSTNAME}"; then
  echo "Ugyldig vertsnavn '${PI_HOSTNAME}'. Bruker 'midio'."
  PI_HOSTNAME="midio"
fi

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
country = "NO"

[locale]
keymap = "no"
timezone = "Europe/Oslo"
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
timezone: Europe/Oslo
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
  - [ raspi-config, nonint, do_wifi_country, NO ]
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
      regulatory-domain: "NO"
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
      regulatory-domain: "NO"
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

DISPLAY_DEVICE_NAME="${PI_HOSTNAME^}"

cat >"${MNT_ROOT}/opt/midio/.env" <<EOF
MIDIO_DEVICE_NAME=${DISPLAY_DEVICE_NAME}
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

mkdir -p "${MNT_ROOT}/etc/systemd/system/multi-user.target.wants"
ln -sf /etc/systemd/system/midio-firstboot.service \
  "${MNT_ROOT}/etc/systemd/system/multi-user.target.wants/midio-firstboot.service"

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
echo "    - Wi-Fi SSID:       ${WIFI_SSID} (256-bit WPA-PSK, landskode NO)"
echo "    - IP-modus:         $( [[ "${USE_STATIC_IP}" == "true" ]] && echo "Statisk (${STATIC_IP_CIDR})" || echo "DHCP" )"
echo "    - Adresse på LAN:   http://${PI_HOSTNAME}.local"
echo "    - SSH-innlogging:   ssh ${PI_USERNAME}@${PI_HOSTNAME}.local"
echo "    - Auto-install:     Midio ligger i /opt/midio og settes opp automatisk ved første oppstart!"
echo ""

echo "Tilkoblede flyttbare disker / SD-kort akkurat nå:"
lsblk -d -o NAME,SIZE,MODEL,RM,TRAN | awk 'NR==1 || $4=="1" || $1 ~ /^mmcblk/'
echo ""

read -r -p "Vil du skrive bildet direkte til et tilkoblet SD-kort nå? [j/N]: " FLASH_NOW
if [[ "${FLASH_NOW,,}" == "j" || "${FLASH_NOW,,}" == "ja" ]]; then
  read -r -p "Oppgi enhetssti til SD-kortet (f.eks. /dev/mmcblk0 eller /dev/sdb): " SD_DEV
  if [[ ! -b "${SD_DEV}" ]]; then
    echo "Avbrutt: '${SD_DEV}' er ikke en gyldig blokkenhet."
    exit 1
  fi
  # Sikkerhetssperre: nekt å overskrive systemdisken!
  ROOT_DISK="/dev/$(lsblk -no PKNAME "$(findmnt -n -o SOURCE /)" | head -n1)"
  if [[ "${SD_DEV}" == "${ROOT_DISK}" || "${SD_DEV}" == "${ROOT_DISK}"* ]]; then
    echo "KRITISK SIKKERHETSSPERRE: '${SD_DEV}' er PC-ens egen systemdisk! Avbryter."
    exit 1
  fi
  echo ""
  echo "ADVARSEL: ALT INNHOLD PÅ ${SD_DEV} VIL BLI SLETTET:"
  lsblk "${SD_DEV}"
  read -r -p "Skriv 'SKRIV' med store bokstaver for å bekrefte skriving til ${SD_DEV}: " CONFIRM_WORD
  if [[ "${CONFIRM_WORD}" == "SKRIV" ]]; then
    # Avmonter eventuelle automatisk monterte partisjoner på SD-kortet
    for part in "${SD_DEV}"*; do
      [[ "${part}" != "${SD_DEV}" ]] && umount "${part}" 2>/dev/null || true
    done
    echo "==> Skriver ${OUTPUT_IMAGE} til ${SD_DEV} ..."
    dd if="${OUTPUT_IMAGE}" of="${SD_DEV}" bs=4M status=progress conv=fsync
    sync
    echo "==> Ferdig skrevet! Du kan nå flytte SD-kortet til Raspberry Pi-en og sette i strøm."
  else
    echo "Skriving avbrutt. Bildet ligger klart i: ${OUTPUT_IMAGE}"
  fi
else
  echo "Du kan når som helst skrive filen til SD-kortet med f.eks. GNOME Disks, Raspberry Pi Imager ('Use custom') eller:"
  echo "  sudo dd if=${OUTPUT_IMAGE} of=/dev/<ditt-sdkort> bs=4M status=progress conv=fsync"
fi
