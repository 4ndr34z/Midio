#!/usr/bin/env bash
# ==============================================================================
# Midio – Hurtigfiks av eksisterende SD-kort (tar 3 sekunder, beholder Wi-Fi og
# allerede nedlastede pakker!)
#
# Bruk:
#   1. Ta strømmen på Pi-en og sett SD-kortet i PC-en.
#   2. Kjør: sudo bash deploy/pi/patch_sdcard.sh [/dev/mmcblk0 eller /dev/sdX]
#   3. Sett SD-kortet tilbake i Pi-en -> SSH (port 22) åpner med en gang, og
#      Midio fullfører resten av installasjonen til port 80 (http://midio.local).
# ==============================================================================
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "Kjør med sudo: sudo bash deploy/pi/patch_sdcard.sh"
  exit 1
fi

MIDIO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SD_DEV="${1:-}"

if [[ -z "${SD_DEV}" ]]; then
  echo "Tilkoblede flyttbare disker / SD-kort:"
  lsblk -d -o NAME,SIZE,MODEL,RM,TRAN | awk 'NR==1 || $4=="1" || $1 ~ /^mmcblk/'
  echo ""
  read -r -p "Oppgi enhetssti til SD-kortet (f.eks. /dev/mmcblk0 eller /dev/sdb): " SD_DEV
fi

if [[ ! -b "${SD_DEV}" ]]; then
  echo "Feil: '${SD_DEV}' er ikke en gyldig blokkenhet."
  exit 1
fi

ROOT_DISK="/dev/$(lsblk -no PKNAME "$(findmnt -n -o SOURCE /)" | head -n1)"
if [[ "${SD_DEV}" == "${ROOT_DISK}" || "${SD_DEV}" == "${ROOT_DISK}"* ]]; then
  echo "KRITISK SIKKERHETSSPERRE: '${SD_DEV}' er PC-ens systemdisk! Avbryter."
  exit 1
fi

if [[ "${SD_DEV}" =~ [0-9]$ ]]; then
  PART_BOOT="${SD_DEV}p1"
  PART_ROOT="${SD_DEV}p2"
else
  PART_BOOT="${SD_DEV}1"
  PART_ROOT="${SD_DEV}2"
fi

# Avmonter hvis skrivebordsmiljøet auto-monterte kortet
umount "${PART_BOOT}" 2>/dev/null || true
umount "${PART_ROOT}" 2>/dev/null || true

MNT_BOOT="$(mktemp -d /tmp/midio-patch-boot.XXXXXX)"
MNT_ROOT="$(mktemp -d /tmp/midio-patch-root.XXXXXX)"

cleanup() {
  set +e
  mountpoint -q "${MNT_BOOT}" && umount "${MNT_BOOT}"
  mountpoint -q "${MNT_ROOT}" && umount "${MNT_ROOT}"
  rmdir "${MNT_BOOT}" "${MNT_ROOT}" 2>/dev/null
}
trap cleanup EXIT

mount "${PART_BOOT}" "${MNT_BOOT}"
mount "${PART_ROOT}" "${MNT_ROOT}"

if [[ -f "${MNT_ROOT}/var/log/midio-firstboot.log" ]]; then
  echo "=== Siste linjer fra /var/log/midio-firstboot.log på SD-kortet ==="
  tail -n 20 "${MNT_ROOT}/var/log/midio-firstboot.log" || true
  echo "=================================================================="
fi

echo "==> 1. Aktiverer SSH (port 22) direkte fra oppstart..."
touch "${MNT_BOOT}/ssh"
mkdir -p "${MNT_ROOT}/etc/systemd/system/multi-user.target.wants"
if [[ -f "${MNT_ROOT}/usr/lib/systemd/system/ssh.service" ]]; then
  ln -sf /usr/lib/systemd/system/ssh.service \
    "${MNT_ROOT}/etc/systemd/system/multi-user.target.wants/ssh.service"
elif [[ -f "${MNT_ROOT}/lib/systemd/system/ssh.service" ]]; then
  ln -sf /lib/systemd/system/ssh.service \
    "${MNT_ROOT}/etc/systemd/system/multi-user.target.wants/ssh.service"
fi

echo "==> 2. Oppdaterer /opt/midio/deploy/pi/setup_pi.sh og Midio Boot-Splash..."
mkdir -p "${MNT_ROOT}/opt/midio/deploy/pi" "${MNT_ROOT}/opt/midio/hostd/hooks" "${MNT_ROOT}/opt/midio/app/static/icons"
cp -f "${MIDIO_ROOT}/deploy/pi/setup_pi.sh" "${MNT_ROOT}/opt/midio/deploy/pi/setup_pi.sh"
cp -f "${MIDIO_ROOT}/deploy/pi/hw_check.sh" "${MNT_ROOT}/opt/midio/deploy/pi/hw_check.sh"
cp -f "${MIDIO_ROOT}/hostd/hooks/"*.py "${MNT_ROOT}/opt/midio/hostd/hooks/"
cp -f "${MIDIO_ROOT}/app/static/icons/"* "${MNT_ROOT}/opt/midio/app/static/icons/"
chmod +x "${MNT_ROOT}/opt/midio/deploy/pi/"*.sh "${MNT_ROOT}/opt/midio/hostd/hooks/"*.py

PATCH_DISP="$(grep "^MIDIO_DEVICE_NAME=" "${MNT_ROOT}/opt/midio/.env" 2>/dev/null | head -n1 | cut -d= -f2- | tr -d '\r\n"' || true)"
PATCH_DISP="${PATCH_DISP:-Midio}"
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
ExecStart=/usr/bin/python3 /opt/midio/hostd/hooks/boot_splash_fb0.py --mode=boot --title="${PATCH_DISP}"
RemainAfterExit=yes

[Install]
WantedBy=sysinit.target multi-user.target
EOF
mkdir -p "${MNT_ROOT}/etc/systemd/system/sysinit.target.wants"
ln -sf /etc/systemd/system/midio-bootsplash.service \
  "${MNT_ROOT}/etc/systemd/system/sysinit.target.wants/midio-bootsplash.service"

echo "==> 3. Re-aktiverer midio-firstboot.service for neste oppstart..."
rm -f "${MNT_ROOT}/var/lib/midio/.firstboot_complete"
ln -sf /etc/systemd/system/midio-firstboot.service \
  "${MNT_ROOT}/etc/systemd/system/multi-user.target.wants/midio-firstboot.service"

sync
echo ""
echo "FERDIG! SD-kortet er oppdatert og trygt avmontert."
echo "Sett kortet tilbake i Raspberry Pi-en og koble til strøm:"
echo "  - Port 22 (SSH) åpner umiddelbart: ssh <bruker>@midio.local"
echo "  - Du kan følge resten av oppsettet live via SSH:"
echo "      sudo tail -f /var/log/midio-firstboot.log"
