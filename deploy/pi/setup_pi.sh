#!/usr/bin/env bash
# ==============================================================================
# Midio – Idempotent Oppsettsskript for Raspberry Pi 4 / 5 (Raspberry Pi OS 64-bit)
# Konfigurerer: PipeWire, BlueZ A2DP, Avahi (midio.local), AirPlay 2 (nqptp +
# shairport-sync), Spotify Connect (librespot), Apple HomeKit (HAP-python),
# midio-hostd systemd-tjeneste og herdet Docker Compose (Flask + PostgreSQL + Nginx).
# ==============================================================================
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "Kjør dette skriptet med sudo: sudo bash deploy/pi/setup_pi.sh"
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive
export NEEDRESTART_MODE=l
export NEEDRESTART_SUSPEND=1
MIDIO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DETECTED_USER="$(awk -F: '$3 >= 1000 && $3 < 60000 {print $1; exit}' /etc/passwd || true)"
PI_USER="${MIDIO_PI_USER:-${SUDO_USER:-${DETECTED_USER:-pi}}}"
PI_UID="$(id -u "${PI_USER}")"
CURRENT_HOST="$(hostname -s 2>/dev/null | tr -d ' \r\n' || true)"
if [[ -z "${CURRENT_HOST}" || "${CURRENT_HOST}" == "raspberrypi" || "${CURRENT_HOST}" == "localhost" ]]; then
  CURRENT_HOST="midio"
fi
RAW_HOST="${MIDIO_HOSTNAME:-${CURRENT_HOST}}"
ENV_DEV_NAME="$(grep "^MIDIO_DEVICE_NAME=" "${MIDIO_ROOT}/.env" 2>/dev/null | head -n1 | cut -d= -f2- | tr -d '\r\n"' || true)"
DISPLAY_NAME="${MIDIO_DEVICE_NAME:-${ENV_DEV_NAME:-${RAW_HOST^}}}"
DEB_ARCH="$(dpkg --print-architecture 2>/dev/null || echo arm64)"
MEM_MB="$(awk '/^MemTotal:/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 1024)"
if [[ "${MEM_MB}" -lt 700 ]]; then
  MAKE_JOBS=1
elif [[ "${MEM_MB}" -lt 1800 ]]; then
  MAKE_JOBS=2
else
  MAKE_JOBS="$(nproc)"
fi

echo "==> [0/7] Kjører maskinvaretest og aktiverer RPi 3 / 4 / 5 tilpasning..."
chmod +x "${MIDIO_ROOT}/hostd/hooks/"*.py 2>/dev/null || true
python3 "${MIDIO_ROOT}/hostd/hooks/boot_splash_fb0.py" --mode=firstboot --title="${DISPLAY_NAME}" 2>/dev/null || true
bash "${MIDIO_ROOT}/deploy/pi/hw_check.sh" --apply-tuning "${MIDIO_ROOT}/.env"

# Aktiver SSH umiddelbart, skru av Wi-Fi strømsparing og hindre at NetworkManager/netplan-eth0 kaprer Docker veth*-porter
systemctl enable --now ssh 2>/dev/null || systemctl enable --now sshd 2>/dev/null || true
if [[ -d /etc/NetworkManager ]]; then
  mkdir -p /etc/NetworkManager/conf.d
  printf "[connection]\nwifi.powersave = 2\n" >/etc/NetworkManager/conf.d/99-midio-wifi-powersave-off.conf
  printf "[keyfile]\nunmanaged-devices=interface-name:veth*;interface-name:docker*;interface-name:br-*;interface-name:midio-wg*\n" >/etc/NetworkManager/conf.d/98-midio-docker-unmanaged.conf
  if command -v nmcli >/dev/null 2>&1; then
    if nmcli -t -f NAME connection show 2>/dev/null | grep -qx "netplan-eth0"; then
      nmcli connection modify "netplan-eth0" connection.interface-name eth0 2>/dev/null || true
    fi
    nmcli general reload 2>/dev/null || true
  fi
fi

# Sikre at Docker-nettverk alltid bruker 172.24.0.0/14 og aldri kolliderer med 192.168.x.0/24 LAN
mkdir -p /etc/docker
if [[ ! -f /etc/docker/daemon.json ]]; then
  cat >/etc/docker/daemon.json <<'JSON'
{
  "default-address-pools": [
    { "base": "172.24.0.0/14", "size": 24 }
  ]
}
JSON
fi

APT_OPTS=(-y -o DPkg::Lock::Timeout=180 -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold")

echo "==> [1/7] Installerer systempakker (PipeWire, Bluetooth, mpv, Avahi, byggeverktøy)..."
apt-get -o DPkg::Lock::Timeout=180 update -y
apt-get install "${APT_OPTS[@]}" \
  avahi-daemon avahi-utils \
  pipewire pipewire-audio-client-libraries pipewire-pulse wireplumber libspa-0.2-bluetooth \
  bluez bluez-tools \
  mpv ffmpeg fonts-dejavu-core v4l-utils gpiod iw nftables dnsmasq-base wireguard-tools usbip python3-venv python3-dev \
  uxplay gmediarender \
  gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-plugins-bad \
  gstreamer1.0-libav gstreamer1.0-alsa gstreamer1.0-nice \
  python3-gi python3-gst-1.0 gir1.2-gstreamer-1.0 gir1.2-gst-plugins-base-1.0 gir1.2-gst-plugins-bad-1.0 \
  build-essential git autoconf automake libtool pkg-config \
  libpopt-dev libconfig-dev libasound2-dev libpulse-dev libpipewire-0.3-dev \
  libavahi-client-dev libssl-dev libsoxr-dev libplist-dev libplist-utils \
  libsodium-dev libavutil-dev libavcodec-dev libavformat-dev uuid-dev \
  libgcrypt-dev xxd libglib2.0-dev xmltoman libsystemd-dev

# Debian Trixie flyttet systemd.pc til en egen pakke 'systemd-dev'
apt-get install "${APT_OPTS[@]}" systemd-dev gstreamer1.0-pipewire 2>/dev/null || true
apt-get install "${APT_OPTS[@]}" --no-install-recommends cifs-utils smbclient nfs-common nfs-kernel-server exfatprogs ntfs-3g 2>/dev/null || true
systemctl stop nfs-server.service 2>/dev/null || true
apt-get install "${APT_OPTS[@]}" --no-install-recommends \
  libchromaprint-tools cdparanoia lsdvd eject 7zip flac rtl-sdr squeezelite 2>/dev/null || true
apt-get install "${APT_OPTS[@]}" --no-install-recommends labwc wlr-randr wtype chromium 2>/dev/null \
  || apt-get install "${APT_OPTS[@]}" --no-install-recommends cage wlr-randr wtype chromium-browser 2>/dev/null || true
apt-get install "${APT_OPTS[@]}" --no-install-recommends libwidevinecdm0 2>/dev/null || true
if [[ -d /opt/WidevineCdm ]]; then
  for _chr_lib in /usr/lib/chromium /usr/lib/chromium-browser; do
    [[ -d "${_chr_lib}" ]] && ln -sfn /opt/WidevineCdm "${_chr_lib}/WidevineCdm" 2>/dev/null || true
  done
fi
if ! ls /usr/lib/*/libdvdcss.so.2 >/dev/null 2>&1; then
  echo "libdvd-pkg libdvd-pkg/first-install note" | debconf-set-selections 2>/dev/null || true
  echo "libdvd-pkg libdvd-pkg/post-invoke_hook-install boolean true" | debconf-set-selections 2>/dev/null || true
  DEBIAN_FRONTEND=noninteractive apt-get install "${APT_OPTS[@]}" libdvd-pkg 2>/dev/null || true
  DEBIAN_FRONTEND=noninteractive dpkg-reconfigure -f noninteractive libdvd-pkg >/dev/null 2>&1 || true
fi
apt-get install "${APT_OPTS[@]}" --no-install-recommends welle.io 2>/dev/null || true
systemctl stop squeezelite.service 2>/dev/null || true
systemctl disable squeezelite.service 2>/dev/null || true
systemctl mask squeezelite.service 2>/dev/null || true
printf "blacklist dvb_usb_rtl28xxu\nblacklist rtl2832\nblacklist rtl2830\n" >/etc/modprobe.d/midio-rtlsdr-blacklist.conf 2>/dev/null || true
printf 'SUBSYSTEM=="usb", ATTRS{idVendor}=="0bda", ATTRS{idProduct}=="2838", MODE="0666"\nSUBSYSTEM=="usb", ATTRS{idVendor}=="0bda", ATTRS{idProduct}=="2832", MODE="0666"\n' >/etc/udev/rules.d/60-midio-rtlsdr.rules 2>/dev/null || true

echo "==> Kontrollerer Docker Engine & Docker Compose (støtter både Debian Trixie og Bookworm)..."
if ! command -v docker >/dev/null 2>&1; then
  apt-get install "${APT_OPTS[@]}" docker.io
fi
if ! docker compose version >/dev/null 2>&1 && ! command -v docker-compose >/dev/null 2>&1; then
  apt-get install "${APT_OPTS[@]}" docker-compose \
    || apt-get install "${APT_OPTS[@]}" docker-compose-plugin
fi
systemctl enable --now docker
for grp in docker audio bluetooth input gpio video render tty cdrom plugdev; do
  getent group "${grp}" >/dev/null 2>&1 && usermod -aG "${grp}" "${PI_USER}" || true
done
loginctl enable-linger "${PI_USER}" || true

echo "==> [2/7] Konfigurerer Avahi mDNS (http://${RAW_HOST}.local), SSH og Bluetooth Zero-Trust..."
echo "${RAW_HOST}" >/etc/hostname
hostnamectl set-hostname "${RAW_HOST}" || hostname "${RAW_HOST}" || true
if grep -q '^127\.0\.1\.1' /etc/hosts 2>/dev/null; then
  sed -i "s/^127\.0\.1\.1.*/127.0.1.1\t${RAW_HOST}/" /etc/hosts
else
  printf "127.0.1.1\t%s\n" "${RAW_HOST}" >>/etc/hosts
fi
systemctl enable --now avahi-daemon
systemctl restart avahi-daemon 2>/dev/null || true
systemctl enable --now ssh || true

if [[ -f /etc/bluetooth/main.conf ]]; then
  sed -i 's/^#*DiscoverableTimeout.*/DiscoverableTimeout = 120/' /etc/bluetooth/main.conf
  sed -i 's/^#*PairableTimeout.*/PairableTimeout = 120/' /etc/bluetooth/main.conf
fi
systemctl enable --now bluetooth
bluetoothctl discoverable off || true
bluetoothctl pairable off || true

echo "==> [3/7] Bygger og installerer nqptp + shairport-sync (AirPlay 2)..."
if ! command -v nqptp >/dev/null 2>&1; then
  rm -rf /tmp/nqptp-build
  git clone --depth 1 https://github.com/mikebrady/nqptp.git /tmp/nqptp-build
  pushd /tmp/nqptp-build
  autoreconf -fi
  ./configure --with-systemd-startup
  make -j"${MAKE_JOBS}"
  make install
  popd
  rm -rf /tmp/nqptp-build
fi
systemctl enable --now nqptp

if ! shairport-sync -V 2>/dev/null | grep -q "AirPlay2"; then
  rm -rf /tmp/shairport-build
  git clone --depth 1 https://github.com/mikebrady/shairport-sync.git /tmp/shairport-build
  pushd /tmp/shairport-build
  autoreconf -fi
  ./configure --sysconfdir=/etc --with-alsa --with-pipewire --with-pulseaudio --with-avahi \
    --with-ssl=openssl --with-soxr --with-metadata --with-dbus-interface \
    --with-airplay-2 --with-systemd-startup
  make -j"${MAKE_JOBS}"
  make install
  popd
  rm -rf /tmp/shairport-build
fi

mkdir -p /run/midio /var/lib/midio
chmod 0777 /run/midio
[[ -p /run/midio/shairport-meta ]] || mkfifo -m 0666 /run/midio/shairport-meta
chmod 0666 /run/midio/shairport-meta || true
chmod +x "${MIDIO_ROOT}/hostd/hooks/shairport_event.py" "${MIDIO_ROOT}/hostd/hooks/librespot_event.py"

cat >/etc/shairport-sync.conf <<EOF
general = {
  name = "${DISPLAY_NAME}";
  output_backend = "pulseaudio";
  ignore_volume_control = "yes";
  drift_tolerance_in_seconds = 0.004;
  resync_threshold_in_seconds = 0.075;
  audio_backend_buffer_desired_length_in_seconds = 0.35;
};
sessioncontrol = {
  run_this_before_entering_active_state = "${MIDIO_ROOT}/hostd/hooks/shairport_event.py start";
  run_this_after_exiting_active_state = "${MIDIO_ROOT}/hostd/hooks/shairport_event.py stop";
  allow_session_interruption = "yes";
};
metadata = {
  enabled = "yes";
  include_cover_art = "yes";
  pipe_name = "/run/midio/shairport-meta";
};
diagnostics = {
  log_verbosity = 0;
};
EOF

if [[ -f /etc/dbus-1/system.d/shairport-sync-dbus.conf ]] && ! grep -q "user=\"${PI_USER}\"" /etc/dbus-1/system.d/shairport-sync-dbus.conf; then
  sed -i "/<policy user=\"root\">/i \  <policy user=\"${PI_USER}\"><allow own_prefix=\"org.gnome.ShairportSync\"/></policy>" /etc/dbus-1/system.d/shairport-sync-dbus.conf
  systemctl reload dbus 2>/dev/null || true
fi

systemctl --machine="${PI_USER}@" --user enable --now pipewire pipewire-pulse wireplumber 2>/dev/null || true

mkdir -p /etc/systemd/system/shairport-sync.service.d
cat >/etc/systemd/system/shairport-sync.service.d/midio.conf <<EOF
[Service]
User=${PI_USER}
Group=audio
Environment=XDG_RUNTIME_DIR=/run/user/${PI_UID}
EOF
systemctl daemon-reload
systemctl reset-failed shairport-sync 2>/dev/null || true
systemctl enable --now shairport-sync

echo "==> [4/7] Setter opp Spotify Connect (librespot) og OwnTone (AirPlay 2 Multi-rom Utsender)..."
mkdir -p /var/lib/midio/owntone-cache /var/lib/midio/owntone-media /var/lib/midio/audiobooks /var/lib/midio/audiobooks-nas /var/lib/midio/ab-covers /var/lib/midio/movies /var/lib/midio/movies-nas /var/lib/midio/movie-posters
chmod 777 /var/lib/midio/audiobooks /var/lib/midio/ab-covers /var/lib/midio/movies /var/lib/midio/movie-posters 2>/dev/null || true
python3 "${MIDIO_ROOT}/hostd/assets/generate_fallback_wav.py" || true
if [[ -z "$(ls -A /var/lib/midio/owntone-media 2>/dev/null || true)" ]] && [[ -f "${MIDIO_ROOT}/hostd/assets/fallback_alarm.wav" ]]; then
  cp "${MIDIO_ROOT}/hostd/assets/fallback_alarm.wav" /var/lib/midio/owntone-media/Midio_HiFi_Testakkord.wav
fi
[[ -p /var/lib/midio/owntone-media/midio_live_bridge ]] || mkfifo -m 0666 /var/lib/midio/owntone-media/midio_live_bridge
chmod 0666 /var/lib/midio/owntone-media/midio_live_bridge || true
[[ -p /var/lib/midio/owntone-cache/midio_sync_out ]] || mkfifo -m 0666 /var/lib/midio/owntone-cache/midio_sync_out
chmod 0666 /var/lib/midio/owntone-cache/midio_sync_out || true
chmod 777 /var/lib/midio/owntone-cache /var/lib/midio/owntone-media

# Initialiser redigerbar /var/lib/midio/owntone.conf (oppdateres automatisk av midio-hostd med RAOP for andre Midio-bokser)
cp -f "${MIDIO_ROOT}/deploy/pi/owntone.conf" /var/lib/midio/owntone.conf
sed -i "s/^airplay \".*\" {/airplay \"${DISPLAY_NAME}\" {/" /var/lib/midio/owntone.conf 2>/dev/null || true
chown "${PI_USER}:${PI_USER}" /var/lib/midio/owntone.conf 2>/dev/null || true

docker rm -f midio-owntone 2>/dev/null || true
if [[ "${DEB_ARCH}" == "armhf" ]]; then
  # 32-bit OS fallback på eldre RPi 3-installasjoner (bruker Debian sin innebygde owntone-pakke)
  apt-get install "${APT_OPTS[@]}" owntone || true
  cp -f /var/lib/midio/owntone.conf /etc/owntone.conf
  sed -i 's|/srv/media|/var/lib/midio/owntone-media|g' /etc/owntone.conf
  systemctl enable --now owntone || true
else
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
    owntone/owntone:latest -f -c /etc/owntone.conf
fi

if ! command -v librespot >/dev/null 2>&1; then
  RASPOTIFY_ARCH_SUFFIX="${DEB_ARCH}.deb"
  DEB_URL="$(curl -fsSL https://api.github.com/repos/dtcooper/raspotify/releases/latest | python3 -c "import json,sys; d=json.load(sys.stdin); print(next((a['browser_download_url'] for a in d.get('assets',[]) if 'raspotify' in a['name'] and '${RASPOTIFY_ARCH_SUFFIX}' in a['name']), ''))" || true)"
  if [[ -n "${DEB_URL}" ]]; then
    curl -fsSL "${DEB_URL}" -o "/tmp/raspotify_${DEB_ARCH}.deb"
    apt-get install "${APT_OPTS[@]}" "/tmp/raspotify_${DEB_ARCH}.deb" || true
    systemctl disable --now raspotify.service 2>/dev/null || true
    rm -f "/tmp/raspotify_${DEB_ARCH}.deb"
  fi
fi

if command -v librespot >/dev/null 2>&1; then
  cat >/etc/systemd/system/midio-librespot.service <<EOF
[Unit]
Description=Midio Spotify Connect (librespot)
After=network-online.target sound.target

[Service]
User=${PI_USER}
Environment=XDG_RUNTIME_DIR=/run/user/${PI_UID}
Environment=MIDIO_HOSTD_SOCK=/run/midio/hostd.sock
ExecStart=$(command -v librespot) --name "${DISPLAY_NAME}" --backend pulseaudio --bitrate 320 --device-type speaker --onevent ${MIDIO_ROOT}/hostd/hooks/librespot_event.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable --now midio-librespot.service
fi

echo "==> [5/7] Oppretter Python-miljø for midio-hostd, yt-dlp (TV/Video) og Apple HomeKit (HAP-python)..."
python3 -m venv /opt/midio-hostd-venv
/opt/midio-hostd-venv/bin/pip install --upgrade pip
/opt/midio-hostd-venv/bin/pip install "HAP-python[QRCode]" yt-dlp piper-tts
apt-get install -y espeak-ng >/dev/null 2>&1 || true
mkdir -p /var/lib/midio/tts
curl -fsSL -o /var/lib/midio/tts/no_NO-talesyntese-medium.onnx \
  "https://huggingface.co/rhasspy/piper-voices/resolve/main/no/no_NO/talesyntese/medium/no_NO-talesyntese-medium.onnx" || true
curl -fsSL -o /var/lib/midio/tts/no_NO-talesyntese-medium.onnx.json \
  "https://huggingface.co/rhasspy/piper-voices/resolve/main/no/no_NO/talesyntese/medium/no_NO-talesyntese-medium.onnx.json" || true

# Konfigurer AirPlay TV / Skjermdeling (UxPlay) og DLNA/UPnP-mottaker (gmediarender)
systemctl disable --now gmediarender.service 2>/dev/null || true

if command -v uxplay >/dev/null 2>&1; then
  chmod +x "${MIDIO_ROOT}/hostd/hooks/run_uxplay.py" "${MIDIO_ROOT}/hostd/hooks/run_tv_kiosk.py" "${MIDIO_ROOT}/hostd/hooks/probe_hdmi.py" 2>/dev/null || true
  cat >/etc/systemd/system/midio-uxplay.service <<EOF
[Unit]
Description=Midio AirPlay Video & Screen Mirroring Receiver (UxPlay)
After=network-online.target avahi-daemon.service midio-hostd.service

[Service]
User=${PI_USER}
Group=video
Environment=XDG_RUNTIME_DIR=/run/user/${PI_UID}
ExecStart=/usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/run_uxplay.py
Restart=on-failure
RestartSec=4

[Install]
WantedBy=multi-user.target
EOF
fi

chmod +x "${MIDIO_ROOT}/hostd/hooks/run_tv_kiosk.py" 2>/dev/null || true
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
cat >/etc/systemd/system/midio-tv-kiosk.service <<EOF
[Unit]
Description=Midio Interactive TV Web App Kiosk (Wayland + Chromium)
After=network-online.target systemd-user-sessions.service systemd-logind.service docker.service midio-hostd.service

[Service]
User=${PI_USER}
Group=video
SupplementaryGroups=render input tty audio
PAMName=login
TTYPath=/dev/tty7
TTYReset=yes
TTYVHangup=yes
TTYVTDisallocate=yes
StandardInput=tty-force
StandardOutput=journal
StandardError=journal
Environment=XDG_RUNTIME_DIR=/run/user/${PI_UID}
Environment=XDG_SESSION_TYPE=wayland
Environment=LIBSEAT_BACKEND=logind
Environment=WLR_LIBINPUT_NO_DEVICES=1
Environment=XKB_DEFAULT_LAYOUT=no
ExecStartPre=+/usr/bin/chvt 7
ExecStart=/usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/run_tv_kiosk.py
Restart=on-failure
RestartSec=4

[Install]
WantedBy=multi-user.target
EOF

if command -v gmediarender >/dev/null 2>&1; then
  cat >/etc/systemd/system/midio-dlna.service <<EOF
[Unit]
Description=Midio DLNA / UPnP Media & Video Renderer (Android / Windows Cast)
After=network-online.target

[Service]
User=${PI_USER}
Group=video
Environment=XDG_RUNTIME_DIR=/run/user/${PI_UID}
ExecStart=$(command -v gmediarender) -f "${DISPLAY_NAME} TV (DLNA)" --gstout-audiosink=pipewiresink
Restart=on-failure
RestartSec=4

[Install]
WantedBy=multi-user.target
EOF
fi

# Innebygd OTA-oppgraderingstjeneste (kjører uavhengig av midio-hostd og Docker-containere)
chmod +x "${MIDIO_ROOT}/deploy/pi/run_self_update.sh" 2>/dev/null || true
cat >/etc/systemd/system/midio-self-update.service <<EOF
[Unit]
Description=Midio Self-Update & Rollback Runner
After=network-online.target docker.service

[Service]
Type=oneshot
User=root
ExecStart=${MIDIO_ROOT}/deploy/pi/run_self_update.sh
EOF

# Tidlig HDMI /dev/fb0 Boot-Splash med Midio-logo + stille kjerneoppstart (uten regnbuefirkant og tekstskred)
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
ExecStart=/usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/boot_splash_fb0.py --mode=boot --title="${DISPLAY_NAME}"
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

# Smal sudoers-regel (med POSIX-ankret regex) og avgrenset D-Bus-policy for TV-mottakere, HDMI/EDID-probe, BLE-fyr, WFD/MICE, enhetsnavn, WireGuard og OTA
chown root:root "${MIDIO_ROOT}/hostd/hooks/probe_hdmi.py" "${MIDIO_ROOT}/hostd/hooks/manage_hotspot.py" "${MIDIO_ROOT}/hostd/hooks/manage_wireguard.py" "${MIDIO_ROOT}/hostd/hooks/manage_usbip.py" "${MIDIO_ROOT}/hostd/hooks/manage_nfs_server.py" "${MIDIO_ROOT}/hostd/hooks/boot_splash_fb0.py" "${MIDIO_ROOT}/hostd/hooks/rename_device.py" "${MIDIO_ROOT}/hostd/hooks/recover_usb_cd.py" "${MIDIO_ROOT}/hostd/hooks/manage_audiobook_nas.py" 2>/dev/null || true
chmod 0755 "${MIDIO_ROOT}/hostd/hooks/probe_hdmi.py" "${MIDIO_ROOT}/hostd/hooks/manage_hotspot.py" "${MIDIO_ROOT}/hostd/hooks/manage_wireguard.py" "${MIDIO_ROOT}/hostd/hooks/manage_usbip.py" "${MIDIO_ROOT}/hostd/hooks/manage_nfs_server.py" "${MIDIO_ROOT}/hostd/hooks/boot_splash_fb0.py" "${MIDIO_ROOT}/hostd/hooks/rename_device.py" "${MIDIO_ROOT}/hostd/hooks/recover_usb_cd.py" "${MIDIO_ROOT}/hostd/hooks/manage_audiobook_nas.py" 2>/dev/null || true

cat >/etc/sudoers.d/midio-tv.tmp <<EOF
${PI_USER} ALL=(root) NOPASSWD: /usr/bin/systemctl start midio-uxplay.service, /usr/bin/systemctl stop midio-uxplay.service, /usr/bin/systemctl restart midio-uxplay.service, /usr/bin/systemctl start midio-tv-kiosk.service, /usr/bin/systemctl stop midio-tv-kiosk.service, /usr/bin/systemctl restart midio-tv-kiosk.service, /usr/bin/systemctl start midio-dlna.service, /usr/bin/systemctl stop midio-dlna.service, /usr/bin/systemctl restart shairport-sync.service, /usr/bin/systemctl restart midio-librespot.service, /usr/bin/systemctl start --no-block midio-self-update.service, /usr/bin/systemctl start midio-self-update.service, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/probe_hdmi.py, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/recover_usb_cd.py, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/boot_splash_fb0.py *, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/rename_device.py --hostname * --display-name *, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_hotspot.py status, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_hotspot.py stop, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_hotspot.py apply --ssid * --isolate [01], /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_hotspot.py apply --ssid * --isolate [01] --security *, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_wireguard.py status, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_wireguard.py apply, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_wireguard.py stop, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_usbip.py status, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_usbip.py list-remote, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_usbip.py apply-server, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_usbip.py attach, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_usbip.py detach, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_nfs_server.py status, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_nfs_server.py apply, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_nfs_server.py usb-mount, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_nfs_server.py usb-unmount, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_audiobook_nas.py status, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_audiobook_nas.py status --target audiobooks, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_audiobook_nas.py status --target music, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_audiobook_nas.py status --target movies, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_audiobook_nas.py mount, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_audiobook_nas.py unmount, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_audiobook_nas.py unmount --target audiobooks, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_audiobook_nas.py unmount --target music, /usr/bin/python3 ${MIDIO_ROOT}/hostd/hooks/manage_audiobook_nas.py unmount --target movies, /usr/sbin/rfkill unblock bluetooth, /usr/bin/btmgmt find -b, /usr/bin/btmgmt find -l, /usr/bin/btmgmt rm-adv 1, /usr/bin/btmgmt add-adv -d * -g 1, /usr/bin/btmgmt pair -c 3 -t 0 *, /usr/bin/hciconfig hci0 reset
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
  <policy user="${PI_USER}">
    <allow send_destination="fi.w1.wpa_supplicant1" send_path="/fi/w1/wpa_supplicant1" send_interface="org.freedesktop.DBus.Properties" send_member="Set"/>
    <allow send_destination="org.freedesktop.NetworkManager" send_interface="org.freedesktop.NetworkManager.Device.WifiP2P" send_member="StartFind"/>
  </policy>
</busconfig>
EOF
  systemctl reload dbus 2>/dev/null || true
fi

# Aktiver lokal PipeWire-Pulse TCP (127.0.0.1:4713) og ruting til midio_owntone_out for <2 ms OwnTone Master-synk (HDMI + BT + AirPlay 2)
mkdir -p /etc/pipewire/pipewire-pulse.conf.d
cat >/etc/pipewire/pipewire-pulse.conf.d/50-midio-local-tcp.conf <<'EOF'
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

mkdir -p /etc/pipewire/pipewire.conf.d
cat >/etc/pipewire/pipewire.conf.d/50-midio-quantum.conf <<'EOF'
context.properties = {
    default.clock.rate          = 48000
    default.clock.allowed-rates = [ 44100 48000 ]
    default.clock.quantum       = 1024
    default.clock.min-quantum   = 1024
    default.clock.max-quantum   = 2048
}
EOF

# Konfigurer Headless Bluetooth A2DP Lydmottaker (WirePlumber uten fysisk skjerm-innlogging + BlueZ Høyttalerklasse) + HDMI ALSA-headroom
mkdir -p /etc/wireplumber/wireplumber.conf.d
cat >/etc/wireplumber/wireplumber.conf.d/50-midio-headless-bluetooth.conf <<'EOF'
wireplumber.profiles = {
  main = {
    monitor.bluez.seat-monitoring = disabled
  }
}
EOF
cat >/etc/wireplumber/wireplumber.conf.d/51-midio-hdmi-alsa.conf <<'EOF'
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

if [[ -f /etc/bluetooth/main.conf ]]; then
  sed -i 's/^#\?Class *=.*/Class = 0x200414/' /etc/bluetooth/main.conf
  sed -i 's/^#\?JustWorksRepairing *=.*/JustWorksRepairing = always/' /etc/bluetooth/main.conf
  grep -q '^Class = ' /etc/bluetooth/main.conf || sed -i '/^\[General\]/a Class = 0x200414' /etc/bluetooth/main.conf
  grep -q '^JustWorksRepairing = ' /etc/bluetooth/main.conf || sed -i '/^\[General\]/a JustWorksRepairing = always' /etc/bluetooth/main.conf
fi
/usr/sbin/rfkill unblock bluetooth 2>/dev/null || true
systemctl enable --now bluetooth.service 2>/dev/null || true
systemctl restart bluetooth.service 2>/dev/null || true
XDG_RUNTIME_DIR="/run/user/${PI_UID}" sudo -u "${PI_USER}" XDG_RUNTIME_DIR="/run/user/${PI_UID}" systemctl --user restart pipewire pipewire-pulse wireplumber 2>/dev/null || true
sleep 0.8
systemctl try-restart shairport-sync.service midio-librespot.service midio-dlna.service 2>/dev/null || true

# Auto-aktiver TV-mottakerne ved oppstart KUN dersom en skjerm faktisk er koblet til (0 MB ekstra RAM uten skjerm!)
HDMI_PRESENT="false"
for st_f in /sys/class/drm/card*-{HDMI,DP,eDP,DVI,VGA}-*/status; do
  if [[ -r "${st_f}" ]] && [[ "$(cat "${st_f}" 2>/dev/null)" == "connected" ]]; then
    HDMI_PRESENT="true"
    break
  fi
done
systemctl daemon-reload
if [[ "${HDMI_PRESENT}" == "true" ]]; then
  [[ "${MEM_MB}" -ge 1800 ]] && systemctl enable --now midio-uxplay.service 2>/dev/null || true
  systemctl enable --now midio-dlna.service 2>/dev/null || true
fi

cat >/etc/tmpfiles.d/midio.conf <<EOF
d /run/midio 0775 ${PI_USER} ${PI_USER} -
p /run/midio/shairport-meta 0664 ${PI_USER} ${PI_USER} -
EOF
systemd-tmpfiles --create /etc/tmpfiles.d/midio.conf
find /var/lib/midio -mindepth 1 -maxdepth 1 ! -name 'owntone-cache' -exec chown -R "${PI_USER}:${PI_USER}" {} +
chown "${PI_USER}:${PI_USER}" /var/lib/midio
chmod -R 0777 /var/lib/midio/owntone-cache 2>/dev/null || true

cat >/etc/systemd/system/midio-hostd.service <<EOF
[Unit]
Description=Midio Host Audio, Bluetooth & HomeKit Daemon
After=network-online.target bluetooth.service avahi-daemon.service docker.service

[Service]
User=${PI_USER}
Group=${PI_USER}
WorkingDirectory=${MIDIO_ROOT}
Environment=MIDIO_ENV=prod
Environment=MIDIO_DEVICE_NAME=${DISPLAY_NAME}
Environment=MIDIO_RUN_DIR=/run/midio
Environment=MIDIO_STATE_DIR=/var/lib/midio
Environment=MIDIO_HOSTD_SOCK=/run/midio/hostd.sock
Environment=XDG_RUNTIME_DIR=/run/user/${PI_UID}
ExecStart=/opt/midio-hostd-venv/bin/python ${MIDIO_ROOT}/hostd/daemon.py
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF

loginctl enable-linger "${PI_USER}" || true

# Aktiver BCM2711/BCM2835 maskinvare-watchdog (automatisk omstart ved 5V USB-strømfall/frys),
# 32 MB begrenset persistent journald (så journalctl -b -1 alltid er tilgjengelig uten å fylle SD-kortet),
# og Wi-Fi selvreparasjon dersom wlan0 mister ruter/aksesspunkt om natten.
mkdir -p /etc/systemd/system.conf.d /etc/systemd/journald.conf.d /var/log/journal
cat >/etc/systemd/system.conf.d/midio-watchdog.conf <<'EOF'
[Manager]
RuntimeWatchdogSec=15s
RebootWatchdogSec=2min
EOF

cat >/etc/systemd/journald.conf.d/midio.conf <<'EOF'
[Journal]
Storage=persistent
SystemMaxUse=32M
RuntimeMaxUse=32M
MaxRetentionSec=14day
EOF
systemd-tmpfiles --create --prefix /var/log/journal 2>/dev/null || true
systemctl restart systemd-journald 2>/dev/null || true

cat >/usr/local/sbin/midio-wifi-watchdog.sh <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
# Hopp over dersom kablet Ethernet har aktiv link
if [[ -f /sys/class/net/eth0/carrier ]] && [[ "$(cat /sys/class/net/eth0/carrier 2>/dev/null || echo 0)" == "1" ]]; then
  exit 0
fi
[[ -d /sys/class/net/wlan0 ]] || exit 0
GW="$(ip -4 route show default dev wlan0 2>/dev/null | awk '/default/ {print $3; exit}')"
if [[ -n "${GW}" ]] && ping -c 1 -W 2 "${GW}" >/dev/null 2>&1; then
  exit 0
fi
sleep 5
GW="$(ip -4 route show default dev wlan0 2>/dev/null | awk '/default/ {print $3; exit}')"
if [[ -n "${GW}" ]] && ping -c 1 -W 3 "${GW}" >/dev/null 2>&1; then
  exit 0
fi
logger -t midio-wifi-watchdog "wlan0 mistet kontakt med gateway (${GW:-ingen}) – kobler til Wi-Fi på nytt..."
ip link set wlan0 up 2>/dev/null || true
if command -v nmcli >/dev/null 2>&1; then
  nmcli device connect wlan0 >/dev/null 2>&1 || { nmcli networking off && sleep 1 && nmcli networking on; } || true
fi
EOF
chmod 0755 /usr/local/sbin/midio-wifi-watchdog.sh

cat >/etc/systemd/system/midio-wifi-watchdog.service <<'EOF'
[Unit]
Description=Midio Wi-Fi Gateway Self-Healing Check
After=network-online.target NetworkManager.service

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/midio-wifi-watchdog.sh
EOF

cat >/etc/systemd/system/midio-wifi-watchdog.timer <<'EOF'
[Unit]
Description=Run Midio Wi-Fi Gateway Watchdog every 60s

[Timer]
OnBootSec=90s
OnUnitActiveSec=60s
AccuracySec=10s

[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload
systemctl daemon-reexec || true
systemctl enable --now midio-wifi-watchdog.timer midio-hostd.service

echo "==> [6/7] Klargjør .env med kryptografiske nøkler..."
if [[ ! -f "${MIDIO_ROOT}/.env" ]]; then
  RAND_SECRET="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
  RAND_DBPASS="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
  cat >"${MIDIO_ROOT}/.env" <<EOF
MIDIO_DEVICE_NAME=Midio
SECRET_KEY=${RAND_SECRET}
POSTGRES_DB=midio
POSTGRES_USER=midio
POSTGRES_PASSWORD=${RAND_DBPASS}
MIDIO_ADMIN_PIN=1234
MIDIO_COOKIE_SECURE=0
MIDIO_HTTP_BIND=0.0.0.0
EOF
  chmod 600 "${MIDIO_ROOT}/.env"
  chown "${PI_USER}:${PI_USER}" "${MIDIO_ROOT}/.env"
fi
# Oppdater .env med maskinvareprofilens Gunicorn- og PostgreSQL-grenser (RPi 3 vs RPi 4/5)
bash "${MIDIO_ROOT}/deploy/pi/hw_check.sh" --apply-tuning "${MIDIO_ROOT}/.env" >/dev/null

echo "==> [7/7] Bygger og starter herdet Docker Compose-stakk (Flask, PostgreSQL, Nginx)..."
pushd "${MIDIO_ROOT}"
if docker compose version >/dev/null 2>&1; then
  docker compose up -d --build
else
  docker-compose up -d --build
fi
popd
# Rydd gamle byggefiler og ubrukte Docker-images så SD-kortet aldri fylles opp
docker builder prune -af >/dev/null 2>&1 || true
if docker buildx version >/dev/null 2>&1; then
  docker buildx prune -af >/dev/null 2>&1 || true
fi
docker image prune -af >/dev/null 2>&1 || true
apt-get clean >/dev/null 2>&1 || true
# Restart midio-hostd én gang etter første DB-seed slik at favorittkanaler lastes inn i HomeKit-broen
systemctl restart midio-hostd.service || true

echo "=============================================================================="
echo "Midio er ferdig installert og kjører!"
echo "  Web-grensesnitt (Mobil/PC): http://midio.local"
echo "  Standard Admin-PIN:         1234 (bytt under Admin -> Sikkerhet)"
echo "  HomeKit Paringskode:        Se Admin -> Lyd, BT & HomeKit"
echo "=============================================================================="
