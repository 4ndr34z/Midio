#!/usr/bin/env bash
# ==============================================================================
# Midio – Selvstendig OTA-oppgraderingstjeneste med automatisk Rollback
# Kjøres som isolert systemd-enhet (midio-self-update.service) slik at omstart
# av midio-hostd og Docker-containere aldri avbryter selve oppgraderingen.
# ==============================================================================
set -uo pipefail

MIDIO_ROOT="/opt/midio"
STATE_DIR="/var/lib/midio"
STATE_FILE="${STATE_DIR}/update_state.json"
VERSION_FILE="${STATE_DIR}/installed_version.json"
LOG_FILE="${STATE_DIR}/update.log"
BACKUP_DIR="${STATE_DIR}/rollback-snapshot"
ENV_BACKUP="${STATE_DIR}/.env.upgrade.bak"
REPO_URL="https://github.com/4ndr34z/Midio.git"

mkdir -p "${STATE_DIR}"
if [[ "${1:-}" != "--post-fetch" ]]; then
  : >"${LOG_FILE}"
fi
exec >>"${LOG_FILE}" 2>&1

write_state() {
  local running="$1"
  local stage="$2"
  local pct="$3"
  local msg="$4"
  local old_sha="${5:-}"
  local new_sha="${6:-}"
  python3 - "${STATE_FILE}" "${running}" "${stage}" "${pct}" "${msg}" "${old_sha}" "${new_sha}" <<'PY'
import datetime as dt, json, os, sys
path, running, stage, pct, msg, old_sha, new_sha = sys.argv[1:8]
payload = {
    "running": running == "1",
    "stage": stage,
    "percent": int(pct),
    "message": msg,
    "old_sha": old_sha,
    "new_sha": new_sha,
    "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
}
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(payload, f, ensure_ascii=False)
os.replace(tmp, path)
PY
}

get_current_sha() {
  if [[ -d "${MIDIO_ROOT}/.git" ]]; then
    git -C "${MIDIO_ROOT}" rev-parse --short=7 HEAD 2>/dev/null || echo "ukjent"
  elif [[ -f "${VERSION_FILE}" ]]; then
    python3 -c "import json; print(json.load(open('${VERSION_FILE}')).get('sha','ukjent')[:7])" 2>/dev/null || echo "ukjent"
  else
    echo "lokal"
  fi
}

cleanup_docker_build_cache() {
  echo "[$(date -Is)] Sletter gammel Docker build-cache og ubrukte Docker-images..."
  docker builder prune -af 2>&1 || true
  if docker buildx version >/dev/null 2>&1; then
    docker buildx prune -af 2>&1 || true
    if [[ -n "${HOSTD_USER:-}" ]] && id "${HOSTD_USER}" >/dev/null 2>&1; then
      sudo -u "${HOSTD_USER}" docker buildx prune -af >/dev/null 2>&1 || true
    fi
  fi
  docker image prune -af 2>&1 || true
  apt-get clean >/dev/null 2>&1 || true
}

rollback_on_failure() {
  local reason="$1"
  echo "[$(date -Is)] FEIL: ${reason}"
  echo "[$(date -Is)] Starter automatisk tilbakerulling til forrige fungerende versjon (${OLD_SHA})..."
  write_state "1" "rolling_back" "85" "Feil oppdaget – ruller automatisk tilbake til forrige versjon..." "${OLD_SHA}" "${NEW_SHA}"

  if [[ -d "${BACKUP_DIR}" ]]; then
    find "${MIDIO_ROOT}" -mindepth 1 -maxdepth 1 ! -name '.env' ! -name '.git' -exec rm -rf {} + 2>/dev/null || true
    tar -C "${BACKUP_DIR}" -cf - . | tar -C "${MIDIO_ROOT}" -xf -
  fi
  if [[ -f "${ENV_BACKUP}" ]]; then
    cp -f "${ENV_BACKUP}" "${MIDIO_ROOT}/.env"
    chmod 600 "${ENV_BACKUP}"
  fi

  cd "${MIDIO_ROOT}" || exit 1
  if docker compose version >/dev/null 2>&1; then
    docker compose up -d --build || true
  else
    docker-compose up -d --build || true
  fi
  cleanup_docker_build_cache
  systemctl restart midio-hostd.service || true
  write_state "0" "failed" "100" "Oppgradering avbrutt (${reason}). Rullet trygt tilbake til ${OLD_SHA}." "${OLD_SHA}" "${OLD_SHA}"
  exit 1
}

if [[ "${1:-}" != "--post-fetch" ]]; then
  OLD_SHA="$(get_current_sha)"
  NEW_SHA="${OLD_SHA}"

  echo "[$(date -Is)] Starter Midio systemoppgradering (fra ${OLD_SHA})..."
  python3 "${MIDIO_ROOT}/hostd/hooks/boot_splash_fb0.py" --mode=updating 2>/dev/null || true
  write_state "1" "backing_up" "12" "Tar sikkerhetskopi av nåværende versjon og .env..." "${OLD_SHA}" ""

  # --- 1. Sikkerhetskopi for automatisk Rollback ---
  if [[ -f "${MIDIO_ROOT}/.env" ]]; then
    cp -f "${MIDIO_ROOT}/.env" "${ENV_BACKUP}"
    chmod 600 "${ENV_BACKUP}"
  fi

  rm -rf "${BACKUP_DIR}"
  mkdir -p "${BACKUP_DIR}"
  tar -C "${MIDIO_ROOT}" \
    --exclude="./build" \
    --exclude="./node_modules" \
    --exclude="./.git" \
    --exclude="__pycache__" \
    -cf - . | tar -C "${BACKUP_DIR}" -xf -

  # --- 2. Hent siste versjon fra offisielt GitHub-repo ---
  write_state "1" "downloading" "30" "Henter siste versjon fra GitHub (4ndr34z/Midio)..." "${OLD_SHA}" ""
  echo "[$(date -Is)] Henter fra ${REPO_URL} ..."

  if ! command -v git >/dev/null 2>&1; then
    DEBIAN_FRONTEND=noninteractive apt-get update -y >/dev/null 2>&1 || true
    DEBIAN_FRONTEND=noninteractive apt-get install -y git || rollback_on_failure "Kunne ikke installere git"
  fi

  git config --system --add safe.directory "${MIDIO_ROOT}" 2>/dev/null || true

  if [[ ! -d "${MIDIO_ROOT}/.git" ]]; then
    git -C "${MIDIO_ROOT}" init -b main || rollback_on_failure "Kunne ikke initialisere git i /opt/midio"
    git -C "${MIDIO_ROOT}" remote add origin "${REPO_URL}" 2>/dev/null || git -C "${MIDIO_ROOT}" remote set-url origin "${REPO_URL}"
  else
    git -C "${MIDIO_ROOT}" remote set-url origin "${REPO_URL}"
  fi

  if ! git -C "${MIDIO_ROOT}" fetch --depth=25 origin main; then
    rollback_on_failure "Fikk ikke kontakt med GitHub"
  fi

  if ! git -C "${MIDIO_ROOT}" reset --hard origin/main; then
    rollback_on_failure "Kunne ikke pakke ut ny kildekode"
  fi

  # Gjenopprett alltid lokal .env (bevarer SECRET_KEY, POSTGRES_PASSWORD, Admin-PIN og enhetsnavn!)
  if [[ -f "${ENV_BACKUP}" ]]; then
    cp -f "${ENV_BACKUP}" "${MIDIO_ROOT}/.env"
    chmod 600 "${MIDIO_ROOT}/.env"
  fi

  chown -R root:root "${MIDIO_ROOT}/deploy/pi" 2>/dev/null || true
  chmod 0755 "${MIDIO_ROOT}/deploy/pi/"*.sh "${MIDIO_ROOT}/hostd/hooks/"*.py 2>/dev/null || true
  exec bash "${MIDIO_ROOT}/deploy/pi/run_self_update.sh" --post-fetch "${OLD_SHA}"
fi

OLD_SHA="${2:-$(get_current_sha)}"
NEW_SHA="$(git -C "${MIDIO_ROOT}" rev-parse --short=7 HEAD 2>/dev/null || echo "ny")"
FULL_SHA="$(git -C "${MIDIO_ROOT}" rev-parse HEAD 2>/dev/null || echo "${NEW_SHA}")"

# --- 3. Oppdater vertstjenester, maskinvareprofil og midio-hostd ---
write_state "1" "applying_host" "52" "Oppdaterer maskinvareprofil og vertstjenester (${NEW_SHA})..." "${OLD_SHA}" "${NEW_SHA}"
echo "[$(date -Is)] Kjører maskinvareprofilering og vertsoppdatering..."
python3 "${MIDIO_ROOT}/hostd/hooks/boot_splash_fb0.py" --mode=updating 2>/dev/null || true

bash "${MIDIO_ROOT}/deploy/pi/hw_check.sh" --apply-tuning "${MIDIO_ROOT}/.env" || true

# Sikre GStreamer WebRTC-, Hotspot-, WireGuard- og HDMI HUD/Splash-pakker (ffmpeg + fonts-dejavu-core + wireguard-tools)
if ! command -v ffmpeg >/dev/null 2>&1 || ! command -v wg-quick >/dev/null 2>&1 || ! [[ -x /usr/sbin/usbip || -x /usr/bin/usbip ]] || ! dpkg -s fonts-dejavu-core >/dev/null 2>&1 || ! [[ -x /usr/sbin/iw || -x /usr/bin/iw ]] || ! [[ -x /usr/sbin/nft || -x /usr/bin/nft ]] || ! [[ -x /usr/sbin/dnsmasq || -x /usr/bin/dnsmasq ]] || ! dpkg -s python3-gst-1.0 >/dev/null 2>&1 || ! /usr/bin/python3 -c 'import gi; gi.require_version("GstWebRTC","1.0"); from gi.repository import Gst, GstWebRTC, GstSdp; Gst.init(None); assert Gst.ElementFactory.find("webrtcbin") and Gst.ElementFactory.find("nicesrc")' >/dev/null 2>&1; then
  echo "[$(date -Is)] Installerer GStreamer WebRTC-, Hotspot-, WireGuard-, USB/IP- og HDMI HUD-pakker..."
  DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get update -y >/dev/null 2>&1 || true
  DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get install -y \
    ffmpeg fonts-dejavu-core iw nftables dnsmasq-base wireguard-tools usbip \
    gstreamer1.0-nice python3-gi python3-gst-1.0 gir1.2-gstreamer-1.0 \
    gir1.2-gst-plugins-base-1.0 gir1.2-gst-plugins-bad-1.0 >/dev/null 2>&1 || true
fi

# Sikre NAS SMB/CIFS og NFS-verktøy (både klient og innebygd NFS NAS-tjener) isolert
if ! [[ -x /sbin/mount.cifs || -x /usr/sbin/mount.cifs ]] || ! command -v smbclient >/dev/null 2>&1 || ! [[ -x /sbin/mount.nfs || -x /usr/sbin/mount.nfs ]] || ! [[ -x /usr/sbin/exportfs || -x /sbin/exportfs ]]; then
  echo "[$(date -Is)] Installerer cifs-utils, smbclient, nfs-common og nfs-kernel-server for SMB/NFS-deling..."
  DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get -o DPkg::Lock::Timeout=120 update -y >/dev/null 2>&1 || true
  DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get -o DPkg::Lock::Timeout=120 install -y --no-install-recommends cifs-utils smbclient nfs-common nfs-kernel-server exfatprogs ntfs-3g >/dev/null 2>&1 || true
  if [[ ! -f /etc/exports.d/midio-nas.exports ]]; then
    systemctl stop nfs-server.service 2>/dev/null || true
  fi
fi

# Sikre Vinyl-ID (fpcalc), USB CD/DVD-spiller/FLAC-ripper, RTL-SDR DAB+/FM og Squeezelite på verten
if ! command -v fpcalc >/dev/null 2>&1 || ! command -v cdparanoia >/dev/null 2>&1 || ! command -v lsdvd >/dev/null 2>&1 || ! command -v 7z >/dev/null 2>&1 || ! command -v flac >/dev/null 2>&1 || ! command -v rtl_fm >/dev/null 2>&1 || ! command -v squeezelite >/dev/null 2>&1; then
  echo "[$(date -Is)] Installerer Vinyl-ID, USB CD/DVD/FLAC, RTL-SDR DAB+/FM og Squeezelite..."
  DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get update -y >/dev/null 2>&1 || true
  DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get install -y --no-install-recommends \
    libchromaprint-tools cdparanoia lsdvd eject 7zip flac rtl-sdr squeezelite >/dev/null 2>&1 || true
  DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get install -y --no-install-recommends welle.io >/dev/null 2>&1 || true
fi
if ! ls /usr/lib/*/libdvdcss.so.2 >/dev/null 2>&1; then
  echo "libdvd-pkg libdvd-pkg/first-install note" | debconf-set-selections 2>/dev/null || true
  echo "libdvd-pkg libdvd-pkg/post-invoke_hook-install boolean true" | debconf-set-selections 2>/dev/null || true
  DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get update -y >/dev/null 2>&1 || true
  DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get install -y libdvd-pkg >/dev/null 2>&1 || true
  DEBIAN_FRONTEND=noninteractive dpkg-reconfigure -f noninteractive libdvd-pkg >/dev/null 2>&1 || true
fi
if ! command -v wtype >/dev/null 2>&1; then
  DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get update -y >/dev/null 2>&1 || true
  DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get install -y --no-install-recommends wtype >/dev/null 2>&1 || true
fi
if [[ ! -f /opt/WidevineCdm/manifest.json ]]; then
  DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get update -y >/dev/null 2>&1 || true
  DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get install -y --no-install-recommends libwidevinecdm0 >/dev/null 2>&1 || true
fi
if [[ -d /opt/WidevineCdm ]]; then
  for _chr_lib in /usr/lib/chromium /usr/lib/chromium-browser; do
    [[ -d "${_chr_lib}" ]] && ln -sfn /opt/WidevineCdm "${_chr_lib}/WidevineCdm" 2>/dev/null || true
  done
fi
if systemctl is-active --quiet squeezelite.service 2>/dev/null || ! systemctl is-masked --quiet squeezelite.service 2>/dev/null; then
  systemctl stop squeezelite.service 2>/dev/null || true
  systemctl disable squeezelite.service 2>/dev/null || true
  systemctl mask squeezelite.service 2>/dev/null || true
fi
for grp in cdrom plugdev; do
  getent group "${grp}" >/dev/null 2>&1 && usermod -aG "${grp}" pi 2>/dev/null || true
done
if [[ ! -f /etc/modprobe.d/midio-rtlsdr-blacklist.conf ]]; then
  printf "blacklist dvb_usb_rtl28xxu\nblacklist rtl2832\nblacklist rtl2830\n" >/etc/modprobe.d/midio-rtlsdr-blacklist.conf 2>/dev/null || true
  rmmod dvb_usb_rtl28xxu rtl2832 2>/dev/null || true
fi
if [[ ! -f /etc/udev/rules.d/60-midio-rtlsdr.rules ]]; then
  printf 'SUBSYSTEM=="usb", ATTRS{idVendor}=="0bda", ATTRS{idProduct}=="2838", MODE="0666"\nSUBSYSTEM=="usb", ATTRS{idVendor}=="0bda", ATTRS{idProduct}=="2832", MODE="0666"\n' >/etc/udev/rules.d/60-midio-rtlsdr.rules 2>/dev/null || true
  udevadm control --reload-rules 2>/dev/null || true
fi

DISP_NAME="$(grep "^MIDIO_DEVICE_NAME=" "${MIDIO_ROOT}/.env" 2>/dev/null | head -n1 | cut -d= -f2- | tr -d '\r\n"' || true)"
DISP_NAME="${DISP_NAME:-Midio}"
for _nas_mp in /var/lib/midio/owntone-media/SMB /var/lib/midio/audiobooks-nas /var/lib/midio/movies-nas; do
  if grep -qs " ${_nas_mp} " /proc/mounts && ! ls -d "${_nas_mp}" >/dev/null 2>&1; then
    umount -l "${_nas_mp}" 2>/dev/null || true
  fi
done
mkdir -p /run/midio /var/lib/midio/owntone-media /var/lib/midio/owntone-media/SMB /var/lib/midio/owntone-cache /var/lib/midio/audiobooks /var/lib/midio/audiobooks-nas /var/lib/midio/ab-covers /var/lib/midio/movies /var/lib/midio/movies-nas /var/lib/midio/movie-posters
chmod 0777 /var/lib/midio/audiobooks /var/lib/midio/ab-covers /var/lib/midio/movies /var/lib/midio/movie-posters 2>/dev/null || true
if [[ ! -f /var/lib/midio/owntone.conf ]]; then
  cp -f "${MIDIO_ROOT}/deploy/pi/owntone.conf" /var/lib/midio/owntone.conf
  sed -i "s/^airplay \".*\" {/airplay \"${DISP_NAME}\" {/" /var/lib/midio/owntone.conf 2>/dev/null || true
fi
chmod 0777 /run/midio 2>/dev/null || true
[[ -p /run/midio/shairport-meta ]] || mkfifo -m 0666 /run/midio/shairport-meta
chmod 0666 /run/midio/shairport-meta 2>/dev/null || true
if [[ -f /etc/shairport-sync.conf ]]; then
  SHAIRPORT_CHANGED=0
  if grep -q 'pipe_name' /etc/shairport-sync.conf && ! grep -q 'pipe_name = "/run/midio/shairport-meta"' /etc/shairport-sync.conf; then
    sed -i 's|^\([[:space:]]*\)pipe_name[[:space:]]*=.*|\1pipe_name = "/run/midio/shairport-meta";|' /etc/shairport-sync.conf
    SHAIRPORT_CHANGED=1
  fi
  if grep -q 'output_backend = "pipewire"' /etc/shairport-sync.conf; then
    sed -i 's/output_backend = "pipewire"/output_backend = "pulseaudio"/' /etc/shairport-sync.conf
    SHAIRPORT_CHANGED=1
  fi
  if ! grep -q 'ignore_volume_control' /etc/shairport-sync.conf; then
    sed -i '/output_backend = /a \  ignore_volume_control = "yes";' /etc/shairport-sync.conf
    SHAIRPORT_CHANGED=1
  fi
  if ! grep -q 'audio_backend_buffer_desired_length_in_seconds' /etc/shairport-sync.conf; then
    sed -i '/ignore_volume_control = /a \  drift_tolerance_in_seconds = 0.004;\n  resync_threshold_in_seconds = 0.075;\n  audio_backend_buffer_desired_length_in_seconds = 0.35;' /etc/shairport-sync.conf
    SHAIRPORT_CHANGED=1
  fi
  if [[ "${SHAIRPORT_CHANGED}" -eq 1 ]]; then
    systemctl reset-failed shairport-sync 2>/dev/null || true
    systemctl restart shairport-sync 2>/dev/null || true
  fi
fi
[[ -p /var/lib/midio/owntone-media/midio_live_bridge ]] || mkfifo -m 0666 /var/lib/midio/owntone-media/midio_live_bridge
chmod 0666 /var/lib/midio/owntone-media/midio_live_bridge 2>/dev/null || true
[[ -p /var/lib/midio/owntone-cache/midio_sync_out ]] || mkfifo -m 0666 /var/lib/midio/owntone-cache/midio_sync_out
chmod 0666 /var/lib/midio/owntone-cache/midio_sync_out 2>/dev/null || true
chown -R 65534:65534 /var/lib/midio/owntone-cache 2>/dev/null || true
chmod -R 0777 /var/lib/midio/owntone-cache 2>/dev/null || true

HOSTD_USER="$(systemctl show -p User --value midio-hostd.service 2>/dev/null || true)"
HOSTD_USER="${HOSTD_USER:-pi}"
HOSTD_UID="$(id -u "${HOSTD_USER}" 2>/dev/null || echo 1000)"
chown "${HOSTD_USER}:${HOSTD_USER}" /var/lib/midio/owntone.conf 2>/dev/null || true

# Aktiver PipeWire kvantelås (1024), WirePlumber ALSA-headroom (2048, null suspend) og lokal PipeWire-Pulse TCP (127.0.0.1:4713)
PW_SELF_CHANGED=0
mkdir -p /etc/pipewire/pipewire.conf.d /etc/pipewire/pipewire-pulse.conf.d /etc/wireplumber/wireplumber.conf.d
cat >/tmp/50-midio-quantum.conf <<'EOF'
context.properties = {
    default.clock.rate          = 48000
    default.clock.allowed-rates = [ 44100 48000 ]
    default.clock.quantum       = 1024
    default.clock.min-quantum   = 1024
    default.clock.max-quantum   = 2048
}
EOF
if ! cmp -s /tmp/50-midio-quantum.conf /etc/pipewire/pipewire.conf.d/50-midio-quantum.conf; then
  mv -f /tmp/50-midio-quantum.conf /etc/pipewire/pipewire.conf.d/50-midio-quantum.conf
  PW_SELF_CHANGED=1
else
  rm -f /tmp/50-midio-quantum.conf
fi
cat >/tmp/51-midio-hdmi-alsa.conf <<'EOF'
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
EOF
if ! cmp -s /tmp/51-midio-hdmi-alsa.conf /etc/wireplumber/wireplumber.conf.d/51-midio-hdmi-alsa.conf; then
  mv -f /tmp/51-midio-hdmi-alsa.conf /etc/wireplumber/wireplumber.conf.d/51-midio-hdmi-alsa.conf
  PW_SELF_CHANGED=1
else
  rm -f /tmp/51-midio-hdmi-alsa.conf
fi
cat >/tmp/50-midio-local-tcp.conf <<'EOF'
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
EOF
if ! cmp -s /tmp/50-midio-local-tcp.conf /etc/pipewire/pipewire-pulse.conf.d/50-midio-local-tcp.conf; then
  mv -f /tmp/50-midio-local-tcp.conf /etc/pipewire/pipewire-pulse.conf.d/50-midio-local-tcp.conf
  PW_SELF_CHANGED=1
else
  rm -f /tmp/50-midio-local-tcp.conf
fi
if [[ "${PW_SELF_CHANGED}" -eq 1 ]]; then
  XDG_RUNTIME_DIR="/run/user/${HOSTD_UID}" sudo -u "${HOSTD_USER}" XDG_RUNTIME_DIR="/run/user/${HOSTD_UID}" systemctl --user restart pipewire pipewire-pulse wireplumber 2>/dev/null || true
  sleep 0.8
  # shairport-sync mister sin pa_context når pipewire-pulse restartes – koble alltid til på nytt!
  systemctl try-restart shairport-sync.service midio-librespot.service midio-dlna.service midio-uxplay.service 2>/dev/null || true
else
  if systemctl is-active --quiet shairport-sync.service && ! sudo -u "${HOSTD_USER}" XDG_RUNTIME_DIR="/run/user/${HOSTD_UID}" wpctl status 2>/dev/null | grep -q "Shairport Sync"; then
    systemctl restart shairport-sync.service 2>/dev/null || true
  fi
fi

# Sørg for at midio-owntone monterer /var/lib/midio/owntone.conf, rslave for SMB-submount og bruker HTTP healthcheck mot OwnTone API
if ! docker inspect midio-owntone --format '{{json .Mounts}}' 2>/dev/null | grep -q '/var/lib/midio/owntone.conf' || \
   ! docker inspect midio-owntone --format '{{json .Mounts}}' 2>/dev/null | grep -q '"Propagation":"rslave"' || \
   ! docker inspect midio-owntone --format '{{json .Config.Healthcheck}}' 2>/dev/null | grep -q '3689/api/config'; then
  docker stop -t 5 midio-owntone 2>/dev/null || true
  docker rm -f midio-owntone 2>/dev/null || true
  docker run -d \
    --name midio-owntone \
    --restart unless-stopped \
    --network host \
    --security-opt no-new-privileges:true \
    --health-cmd "wget -q -O /dev/null http://127.0.0.1:3689/api/config || exit 1" \
    --health-interval 20s \
    --health-timeout 4s \
    --health-retries 3 \
    --health-start-period 10s \
    -v /var/lib/midio/owntone.conf:/etc/owntone.conf:ro \
    -v /var/lib/midio/owntone-cache:/var/cache/owntone \
    -v /var/lib/midio/owntone-media:/srv/media:ro,rslave \
    -v /run/dbus:/run/dbus:ro \
    -v /run/avahi-daemon:/run/avahi-daemon:ro \
    --entrypoint /usr/sbin/owntone \
    owntone/owntone:latest -f -c /etc/owntone.conf || true
else
  docker restart midio-owntone 2>/dev/null || true
fi

if command -v uxplay >/dev/null 2>&1; then
  chmod +x "${MIDIO_ROOT}/hostd/hooks/run_uxplay.py" "${MIDIO_ROOT}/hostd/hooks/probe_hdmi.py" 2>/dev/null || true
  rm -f /run/midio/uxplayrc 2>/dev/null || true
  cat >/etc/systemd/system/midio-uxplay.service <<EOF
[Unit]
Description=Midio AirPlay Video & Screen Mirroring Receiver (UxPlay)
After=network-online.target avahi-daemon.service midio-hostd.service

[Service]
User=${HOSTD_USER}
Group=video
Environment=XDG_RUNTIME_DIR=/run/user/${HOSTD_UID}
ExecStart=/usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/run_uxplay.py
Restart=on-failure
RestartSec=4

[Install]
WantedBy=multi-user.target
EOF
  MEM_MB_NOW="$(awk '/^MemTotal:/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 1024)"
  for st_f in /sys/class/drm/card*-{HDMI,DP,eDP,DVI,VGA}-*/status; do
    if [[ -r "${st_f}" ]] && [[ "$(cat "${st_f}" 2>/dev/null)" == "connected" ]] && [[ "${MEM_MB_NOW}" -ge 1800 ]]; then
      systemctl enable midio-uxplay.service 2>/dev/null || true
      break
    fi
  done
fi

if [[ -f /etc/systemd/system/midio-hostd.service ]] && ! grep -q "docker.service" /etc/systemd/system/midio-hostd.service; then
  sed -i 's/^After=\(.*\)/After=\1 docker.service/' /etc/systemd/system/midio-hostd.service 2>/dev/null || true
fi

cat >/etc/systemd/system/midio-bootsplash.service <<EOF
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
ExecStart=/usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/boot_splash_fb0.py --mode=boot --title="${DISP_NAME}"
RemainAfterExit=yes

[Install]
WantedBy=sysinit.target multi-user.target
EOF
systemctl enable midio-bootsplash.service 2>/dev/null || true

python3 - <<'PY' || true
from pathlib import Path

for cfg in (Path("/boot/firmware/config.txt"), Path("/boot/config.txt")):
    if cfg.is_file():
        txt = cfg.read_text(encoding="utf-8", errors="replace")
        if "disable_splash=1" not in txt:
            sep = "" if txt.endswith("\n") else "\n"
            cfg.write_text(f"{txt}{sep}\n# Midio stille oppstart (skjul firmware-regnbue)\ndisable_splash=1\n", encoding="utf-8")
        break

for cmd in (Path("/boot/firmware/cmdline.txt"), Path("/boot/cmdline.txt")):
    if cmd.is_file():
        raw = " ".join(cmd.read_text(encoding="utf-8", errors="replace").split())
        if raw and "root=" in raw:
            low_mem = False
            try:
                for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
                    if line.startswith("MemTotal:"):
                        low_mem = int(line.split()[1]) < 1_500_000
                        break
            except Exception:
                pass
            vmode = "1280x720M@60" if low_mem else "1920x1080M@60"
            tokens = [
                ("console=tty3" if t == "console=tty1" else t)
                for t in raw.split(" ")
                if not t.startswith("video=HDMI-A-")
            ]
            for flag in (
                "quiet",
                "loglevel=3",
                "systemd.show_status=false",
                "logo.nologo",
                "vt.global_cursor_default=0",
                f"video=HDMI-A-1:{vmode}",
                f"video=HDMI-A-2:{vmode}",
            ):
                key = flag.split("=", 1)[0]
                if flag.startswith("video="):
                    tokens.append(flag)
                elif not any(t == flag or t.startswith(key + "=") for t in tokens):
                    tokens.append(flag)
            new_line = " ".join(tokens) + "\n"
            if new_line != raw + "\n":
                cmd.write_text(new_line, encoding="utf-8")
        break
PY

chown root:root "${MIDIO_ROOT}/hostd/hooks/probe_hdmi.py" "${MIDIO_ROOT}/hostd/hooks/manage_hotspot.py" "${MIDIO_ROOT}/hostd/hooks/manage_wireguard.py" "${MIDIO_ROOT}/hostd/hooks/manage_usbip.py" "${MIDIO_ROOT}/hostd/hooks/manage_nfs_server.py" "${MIDIO_ROOT}/hostd/hooks/boot_splash_fb0.py" "${MIDIO_ROOT}/hostd/hooks/rename_device.py" "${MIDIO_ROOT}/hostd/hooks/recover_usb_cd.py" "${MIDIO_ROOT}/hostd/hooks/manage_audiobook_nas.py" 2>/dev/null || true
chmod 0755 "${MIDIO_ROOT}/hostd/hooks/probe_hdmi.py" "${MIDIO_ROOT}/hostd/hooks/manage_hotspot.py" "${MIDIO_ROOT}/hostd/hooks/manage_wireguard.py" "${MIDIO_ROOT}/hostd/hooks/manage_usbip.py" "${MIDIO_ROOT}/hostd/hooks/manage_nfs_server.py" "${MIDIO_ROOT}/hostd/hooks/boot_splash_fb0.py" "${MIDIO_ROOT}/hostd/hooks/rename_device.py" "${MIDIO_ROOT}/hostd/hooks/recover_usb_cd.py" "${MIDIO_ROOT}/hostd/hooks/manage_audiobook_nas.py" 2>/dev/null || true

for pol_dir in /etc/chromium/policies/managed /etc/chromium-browser/policies/managed; do
  mkdir -p "${pol_dir}"
  cat >"${pol_dir}/midio-tv-kiosk.json" <<'POLEOF'
{
  "PasswordManagerEnabled": false,
  "PasswordLeakDetectionEnabled": false,
  "AutofillAddressEnabled": false,
  "AutofillCreditCardEnabled": false,
  "TranslateEnabled": false,
  "AutoplayAllowed": true,
  "DefaultGeolocationSetting": 1,
  "DefaultNotificationsSetting": 2,
  "DefaultProtectedMediaIdentifierSetting": 1,
  "NotificationsAllowedForUrls": [
    "https://[*.]nrk.no",
    "https://[*.]netflix.com",
    "https://[*.]primevideo.com",
    "https://[*.]amazon.com",
    "https://[*.]amazon.co.uk",
    "https://[*.]amazon.de",
    "https://[*.]amazon.se",
    "https://[*.]disneyplus.com",
    "https://[*.]disney.com",
    "https://[*.]bamgrid.com",
    "https://[*.]apple.com",
    "https://[*.]icloud.com",
    "http://127.0.0.1",
    "http://localhost"
  ],
  "AutoplayAllowlist": [
    "https://[*.]nrk.no",
    "https://[*.]akamaized.net",
    "https://[*.]netflix.com",
    "https://[*.]nflxvideo.net",
    "https://[*.]primevideo.com",
    "https://[*.]amazon.com",
    "https://[*.]amazon.co.uk",
    "https://[*.]amazon.de",
    "https://[*.]amazon.se",
    "https://[*.]aiv-cdn.net",
    "https://[*.]disneyplus.com",
    "https://[*.]disney.com",
    "https://[*.]bamgrid.com",
    "https://[*.]dssott.com",
    "https://[*.]apple.com",
    "https://[*.]cdn-apple.com",
    "https://[*.]mzstatic.com",
    "https://[*.]applemusic.com",
    "http://127.0.0.1",
    "http://localhost"
  ],
  "PopupsAllowedForUrls": [
    "https://[*.]nrk.no",
    "https://[*.]netflix.com",
    "https://[*.]primevideo.com",
    "https://[*.]amazon.com",
    "https://[*.]amazon.co.uk",
    "https://[*.]amazon.de",
    "https://[*.]amazon.se",
    "https://[*.]disneyplus.com",
    "https://[*.]disney.com",
    "https://[*.]bamgrid.com",
    "https://[*.]apple.com",
    "https://[*.]icloud.com"
  ],
  "CookiesAllowedForUrls": [
    "https://[*.]nrk.no",
    "https://[*.]netflix.com",
    "https://[*.]primevideo.com",
    "https://[*.]amazon.com",
    "https://[*.]amazon.co.uk",
    "https://[*.]amazon.de",
    "https://[*.]amazon.se",
    "https://[*.]amazon.fr",
    "https://[*.]amazon.es",
    "https://[*.]amazon.it",
    "https://[*.]amazon.nl",
    "https://[*.]disneyplus.com",
    "https://[*.]disney.com",
    "https://[*.]bamgrid.com",
    "https://[*.]apple.com",
    "https://[*.]cdn-apple.com",
    "https://[*.]mzstatic.com",
    "https://[*.]applemusic.com",
    "https://[*.]icloud.com",
    "http://127.0.0.1",
    "http://localhost"
  ],
  "ClipboardAllowedForUrls": [
    "https://[*.]nrk.no",
    "https://[*.]netflix.com",
    "https://[*.]primevideo.com",
    "https://[*.]amazon.com",
    "https://[*.]amazon.co.uk",
    "https://[*.]amazon.de",
    "https://[*.]amazon.se",
    "https://[*.]disneyplus.com",
    "https://[*.]disney.com",
    "https://[*.]apple.com",
    "http://127.0.0.1"
  ],
  "LocalFontsAllowedForUrls": [
    "https://[*.]nrk.no",
    "https://[*.]netflix.com",
    "https://[*.]primevideo.com",
    "https://[*.]amazon.com",
    "https://[*.]amazon.co.uk",
    "https://[*.]amazon.de",
    "https://[*.]amazon.se",
    "https://[*.]disneyplus.com",
    "https://[*.]disney.com",
    "https://[*.]apple.com",
    "http://127.0.0.1"
  ],
  "WindowManagementAllowedForUrls": [
    "https://[*.]nrk.no",
    "https://[*.]netflix.com",
    "https://[*.]primevideo.com",
    "https://[*.]amazon.com",
    "https://[*.]amazon.co.uk",
    "https://[*.]amazon.de",
    "https://[*.]amazon.se",
    "https://[*.]disneyplus.com",
    "https://[*.]disney.com",
    "https://[*.]apple.com",
    "http://127.0.0.1"
  ]
}
POLEOF
  chmod 0644 "${pol_dir}/midio-tv-kiosk.json"
done

cat >/etc/sudoers.d/midio-tv.tmp <<EOF
${HOSTD_USER} ALL=(root) NOPASSWD: /usr/bin/systemctl start midio-uxplay.service, /usr/bin/systemctl stop midio-uxplay.service, /usr/bin/systemctl restart midio-uxplay.service, /usr/bin/systemctl start midio-tv-kiosk.service, /usr/bin/systemctl stop midio-tv-kiosk.service, /usr/bin/systemctl restart midio-tv-kiosk.service, /usr/bin/systemctl start midio-dlna.service, /usr/bin/systemctl stop midio-dlna.service, /usr/bin/systemctl restart shairport-sync.service, /usr/bin/systemctl restart midio-librespot.service, /usr/bin/systemctl start --no-block midio-self-update.service, /usr/bin/systemctl start midio-self-update.service, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/probe_hdmi.py, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/recover_usb_cd.py, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/boot_splash_fb0.py *, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/rename_device.py --hostname * --display-name *, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_hotspot.py status, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_hotspot.py stop, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_hotspot.py apply --ssid * --isolate [01], /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_hotspot.py apply --ssid * --isolate [01] --security *, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_wireguard.py status, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_wireguard.py apply, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_wireguard.py stop, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_usbip.py status, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_usbip.py list-remote, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_usbip.py apply-server, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_usbip.py attach, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_usbip.py detach, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_nfs_server.py status, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_nfs_server.py apply, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_nfs_server.py usb-mount, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_nfs_server.py usb-unmount, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_audiobook_nas.py status, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_audiobook_nas.py status --target audiobooks, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_audiobook_nas.py status --target music, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_audiobook_nas.py status --target movies, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_audiobook_nas.py mount, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_audiobook_nas.py unmount, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_audiobook_nas.py unmount --target audiobooks, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_audiobook_nas.py unmount --target music, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_audiobook_nas.py unmount --target movies, /usr/sbin/rfkill unblock bluetooth, /usr/bin/btmgmt find -b, /usr/bin/btmgmt find -l, /usr/bin/btmgmt rm-adv 1, /usr/bin/btmgmt add-adv -d * -g 1, /usr/bin/btmgmt pair -c 3 -t 0 *, /usr/bin/hciconfig hci0 reset
EOF
chmod 440 /etc/sudoers.d/midio-tv.tmp
if visudo -cf /etc/sudoers.d/midio-tv.tmp >/dev/null 2>&1; then
  mv -f /etc/sudoers.d/midio-tv.tmp /etc/sudoers.d/midio-tv
else
  rm -f /etc/sudoers.d/midio-tv.tmp
fi

if [[ -d /etc/dbus-1/system.d ]]; then
  cat >/etc/dbus-1/system.d/midio-wfd.conf <<EOF
<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-BUS Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <policy user="${HOSTD_USER}">
    <allow send_destination="fi.w1.wpa_supplicant1" send_path="/fi/w1/wpa_supplicant1" send_interface="org.freedesktop.DBus.Properties" send_member="Set"/>
    <allow send_destination="org.freedesktop.NetworkManager" send_interface="org.freedesktop.NetworkManager.Device.WifiP2P" send_member="StartFind"/>
  </policy>
</busconfig>
EOF
  systemctl reload dbus 2>/dev/null || true
fi

systemctl daemon-reload
if [[ -d /etc/NetworkManager ]]; then
  mkdir -p /etc/NetworkManager/conf.d
  printf "[keyfile]\nunmanaged-devices=interface-name:veth*;interface-name:docker*;interface-name:br-*;interface-name:midio-wg*\n" >/etc/NetworkManager/conf.d/98-midio-docker-unmanaged.conf
  if command -v nmcli >/dev/null 2>&1; then
    if nmcli -t -f NAME connection show 2>/dev/null | grep -qx "netplan-eth0"; then
      nmcli connection modify "netplan-eth0" connection.interface-name eth0 2>/dev/null || true
    fi
    nmcli general reload 2>/dev/null || true
  fi
fi
systemctl restart midio-hostd.service || rollback_on_failure "midio-hostd startet ikke etter kodeoppdatering"

# --- 4. Bygg og start Docker-containere (midio-web & midio-nginx) ---
write_state "1" "building_containers" "74" "Bygger nytt brukergrensesnitt og web-container (kan ta 20–90 sek)..." "${OLD_SHA}" "${NEW_SHA}"
echo "[$(date -Is)] Kjører docker compose up -d --build ..."

cd "${MIDIO_ROOT}" || rollback_on_failure "Fant ikke /opt/midio"
AVAIL_MB="$(df -Pm "${MIDIO_ROOT}" 2>/dev/null | awk 'NR==2 {print int($4)}' || echo 99999)"
if [[ "${AVAIL_MB:-99999}" -lt 4096 ]]; then
  echo "[$(date -Is)] Lite ledig diskplass (${AVAIL_MB} MB) – frigjør gammel Docker build-cache før bygging..."
  cleanup_docker_build_cache
fi

if docker compose version >/dev/null 2>&1; then
  DOCKER_OK=0
  docker compose up -d --build && DOCKER_OK=1
else
  DOCKER_OK=0
  docker-compose up -d --build && DOCKER_OK=1
fi

if [[ "${DOCKER_OK}" -ne 1 ]]; then
  rollback_on_failure "Docker-bygging av midio-web feilet"
fi

systemctl restart midio-hostd.service || true

# --- 5. Verifiser /healthz (opptil 60 sekunder, ellers automatisk Rollback!) ---
write_state "1" "verifying_health" "90" "Verifiserer at Midio svarer friskt på helsesjekk (/healthz)..." "${OLD_SHA}" "${NEW_SHA}"
echo "[$(date -Is)] Venter på /healthz ..."

HEALTHY=0
for _ in {1..30}; do
  if curl -fsS --max-time 3 http://127.0.0.1/healthz 2>/dev/null | grep -q '"ok":true'; then
    HEALTHY=1
    break
  fi
  sleep 2
done

if [[ "${HEALTHY}" -ne 1 ]]; then
  rollback_on_failure "Web-tjenesten bestod ikke /healthz innen 60 sekunder"
fi

if systemctl is-active --quiet midio-tv-kiosk.service; then
  systemctl restart midio-tv-kiosk.service 2>/dev/null || true
fi

# --- 5b. Slett gammel Docker build-cache, ubrukte images og midlertidig snapshot ---
write_state "1" "cleaning_cache" "96" "Sletter gammel Docker build-cache og ubrukte byggefiler..." "${OLD_SHA}" "${NEW_SHA}"
cleanup_docker_build_cache
rm -rf "${BACKUP_DIR}" 2>/dev/null || true

# --- 6. Lagre versjonsbevis og fullfør ---
python3 - "${VERSION_FILE}" "${FULL_SHA}" <<'PY'
import datetime as dt, json, sys
with open(sys.argv[1], "w", encoding="utf-8") as f:
    json.dump({"sha": sys.argv[2], "installed_at": dt.datetime.now(dt.timezone.utc).isoformat()}, f)
PY

rm -f "${ENV_BACKUP}"
echo "[$(date -Is)] Oppgradering til ${NEW_SHA} er fullført og verifisert!"
write_state "0" "completed" "100" "Oppgradert til versjon ${NEW_SHA} – alle helsesjekker bestått!" "${OLD_SHA}" "${NEW_SHA}"
exit 0
