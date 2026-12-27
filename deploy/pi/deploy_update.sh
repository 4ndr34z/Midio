#!/usr/bin/env bash
# ==============================================================================
# Midio – Rask utrulling av kodeoppdateringer og OwnTone AirPlay 2 Multi-rom
# til kjørende Raspberry Pi over SSH (beholder database, kanaler og HomeKit-paring).
#
# Bruk:
#   bash deploy/pi/deploy_update.sh [pi@midio.local]
# ==============================================================================
set -euo pipefail

MIDIO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TARGET_HOST="${1:-pi@midio.local}"
LOCAL_HEAD_SHA="$(git -C "${MIDIO_ROOT}" rev-parse HEAD 2>/dev/null || echo "")"

echo "==> Overfører oppdaterte Midio-filer til ${TARGET_HOST} ..."
tar -C "${MIDIO_ROOT}" \
  --exclude="./build" \
  --exclude="./node_modules" \
  --exclude="./.git" \
  --exclude="./.env" \
  --exclude="./.venv" \
  --exclude="__pycache__" \
  -czf - . | ssh -o StrictHostKeyChecking=accept-new "${TARGET_HOST}" "sudo mkdir -p /opt/midio /var/lib/midio && sudo tar -C /opt/midio -xzf -"

ssh -o StrictHostKeyChecking=accept-new "${TARGET_HOST}" "LOCAL_HEAD_SHA='${LOCAL_HEAD_SHA}' bash -s" <<'REMOTE_EOF'
    set -euo pipefail
    sudo chmod +x /opt/midio/deploy/pi/*.sh /opt/midio/hostd/hooks/*.py
    sudo python3 /opt/midio/hostd/hooks/boot_splash_fb0.py --mode=updating 2>/dev/null || true
    if [[ -n "${LOCAL_HEAD_SHA:-}" ]]; then
      sudo python3 - "${LOCAL_HEAD_SHA}" <<'PY'
import datetime as dt, json, sys
with open("/var/lib/midio/installed_version.json", "w", encoding="utf-8") as f:
    json.dump({"sha": sys.argv[1], "installed_at": dt.datetime.now(dt.timezone.utc).isoformat()}, f)
PY
    fi

    echo "==> Kjører maskinvare- og RPi 3/4/5 kompatibilitetstest..."
    sudo bash /opt/midio/deploy/pi/hw_check.sh --apply-tuning /opt/midio/.env

    # Lås KMS/fb0 til stabil 1080p60 (720p60 på RPi 3) når TV er tilkoblet, slik at vc4 aldri velger 4096x2160@24 (297 MHz)
    sudo python3 - <<'PY' 2>/dev/null || true
from pathlib import Path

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

    # Hindre at NetworkManager / Trixie netplan-eth0 kaprer Docker veth*-porter når eth0 ikke er tilkoblet
    if [[ -d /etc/NetworkManager ]]; then
      sudo mkdir -p /etc/NetworkManager/conf.d
      printf "[keyfile]\nunmanaged-devices=interface-name:veth*;interface-name:docker*;interface-name:br-*;interface-name:midio-wg*\n" | sudo tee /etc/NetworkManager/conf.d/98-midio-docker-unmanaged.conf >/dev/null
      if command -v nmcli >/dev/null 2>&1; then
        if nmcli -t -f NAME connection show 2>/dev/null | grep -qx "netplan-eth0"; then
          sudo nmcli connection modify "netplan-eth0" connection.interface-name eth0 2>/dev/null || true
        fi
        sudo nmcli general reload 2>/dev/null || true
      fi
    fi

    echo "==> Sikrer v2 + TV/Video/WebRTC/Hotspot/WireGuard/HUD maskinvarepakker (ffmpeg, fonter, HDMI-CEC, GPIO, UxPlay, DLNA, WebRTC, Hotspot, WireGuard, yt-dlp)..."
    if ! command -v ffmpeg >/dev/null 2>&1 || ! command -v wg-quick >/dev/null 2>&1 || ! [[ -x /usr/sbin/usbip || -x /usr/bin/usbip ]] || ! dpkg -s fonts-dejavu-core >/dev/null 2>&1 || ! command -v cec-ctl >/dev/null 2>&1 || ! command -v gpiomon >/dev/null 2>&1 || ! command -v uxplay >/dev/null 2>&1 || ! command -v gmediarender >/dev/null 2>&1 || ! [[ -x /usr/sbin/iw || -x /usr/bin/iw ]] || ! [[ -x /usr/sbin/nft || -x /usr/bin/nft ]] || ! [[ -x /usr/sbin/dnsmasq || -x /usr/bin/dnsmasq ]] || ! dpkg -s python3-gst-1.0 >/dev/null 2>&1 || ! /usr/bin/python3 -c 'import gi; gi.require_version("GstWebRTC","1.0"); from gi.repository import Gst, GstWebRTC, GstSdp; Gst.init(None); assert Gst.ElementFactory.find("webrtcbin") and Gst.ElementFactory.find("nicesrc")' >/dev/null 2>&1; then
      sudo DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get update -y >/dev/null 2>&1 || true
      sudo DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get install -y \
        ffmpeg fonts-dejavu-core v4l-utils gpiod uxplay gmediarender iw nftables dnsmasq-base wireguard-tools usbip \
        gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-plugins-bad \
        gstreamer1.0-libav gstreamer1.0-alsa gstreamer1.0-pipewire gstreamer1.0-nice \
        python3-gi python3-gst-1.0 gir1.2-gstreamer-1.0 gir1.2-gst-plugins-base-1.0 gir1.2-gst-plugins-bad-1.0 || true
      sudo systemctl disable --now gmediarender.service 2>/dev/null || true
    fi
    if [[ -x /opt/midio-hostd-venv/bin/pip ]] && [[ ! -x /opt/midio-hostd-venv/bin/yt-dlp ]]; then
      sudo /opt/midio-hostd-venv/bin/pip install --quiet yt-dlp || true
    fi
    if ! command -v espeak-ng >/dev/null 2>&1; then
      sudo DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get install -y espeak-ng >/dev/null 2>&1 || true
    fi
    if ! dpkg -s cifs-utils >/dev/null 2>&1 || ! dpkg -s nfs-common >/dev/null 2>&1 || ! command -v smbclient >/dev/null 2>&1 || ! [[ -x /usr/sbin/exportfs || -x /sbin/exportfs ]] || ! command -v cdparanoia >/dev/null 2>&1 || ! command -v lsdvd >/dev/null 2>&1 || ! command -v eject >/dev/null 2>&1 || ! command -v 7z >/dev/null 2>&1; then
      sudo DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get -o DPkg::Lock::Timeout=120 update -y >/dev/null 2>&1 || true
      sudo DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get -o DPkg::Lock::Timeout=120 install -y cifs-utils smbclient nfs-common nfs-kernel-server exfatprogs ntfs-3g cdparanoia lsdvd eject 7zip >/dev/null 2>&1 || true
      if [[ ! -f /etc/exports.d/midio-nas.exports ]]; then
        sudo systemctl stop nfs-server.service 2>/dev/null || true
      fi
    fi
    if { ! command -v labwc >/dev/null 2>&1 && ! command -v cage >/dev/null 2>&1; } || ! command -v wlr-randr >/dev/null 2>&1 || ! command -v wtype >/dev/null 2>&1 || { ! command -v chromium >/dev/null 2>&1 && ! command -v chromium-browser >/dev/null 2>&1; }; then
      sudo DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get update -y >/dev/null 2>&1 || true
      sudo DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get install -y --no-install-recommends labwc wlr-randr wtype chromium >/dev/null 2>&1 \
        || sudo DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get install -y --no-install-recommends cage wlr-randr wtype chromium-browser >/dev/null 2>&1 || true
    fi
    if [[ ! -f /opt/WidevineCdm/manifest.json ]]; then
      sudo DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get update -y >/dev/null 2>&1 || true
      sudo DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get install -y --no-install-recommends libwidevinecdm0 >/dev/null 2>&1 || true
    fi
    if [[ -d /opt/WidevineCdm ]]; then
      for _chr_lib in /usr/lib/chromium /usr/lib/chromium-browser; do
        [[ -d "${_chr_lib}" ]] && sudo ln -sfn /opt/WidevineCdm "${_chr_lib}/WidevineCdm" 2>/dev/null || true
      done
    fi
    if ! ls /usr/lib/*/libdvdcss.so.2 >/dev/null 2>&1; then
      echo "libdvd-pkg libdvd-pkg/first-install note" | sudo debconf-set-selections 2>/dev/null || true
      echo "libdvd-pkg libdvd-pkg/post-invoke_hook-install boolean true" | sudo debconf-set-selections 2>/dev/null || true
      sudo DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get update -y >/dev/null 2>&1 || true
      sudo DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get install -y libdvd-pkg >/dev/null 2>&1 || true
      sudo DEBIAN_FRONTEND=noninteractive dpkg-reconfigure -f noninteractive libdvd-pkg >/dev/null 2>&1 || true
    fi
    if [[ -x /opt/midio-hostd-venv/bin/pip ]] && [[ ! -x /opt/midio-hostd-venv/bin/piper ]]; then
      sudo /opt/midio-hostd-venv/bin/pip install --quiet piper-tts || true
    fi
    if [[ ! -s /var/lib/midio/tts/no_NO-talesyntese-medium.onnx ]]; then
      sudo mkdir -p /var/lib/midio/tts
      sudo curl -fsSL -o /var/lib/midio/tts/no_NO-talesyntese-medium.onnx \
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/no/no_NO/talesyntese/medium/no_NO-talesyntese-medium.onnx" || true
      sudo curl -fsSL -o /var/lib/midio/tts/no_NO-talesyntese-medium.onnx.json \
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/no/no_NO/talesyntese/medium/no_NO-talesyntese-medium.onnx.json" || true
      sudo chown -R "$(whoami)":"$(whoami)" /var/lib/midio/tts || true
    fi
    PI_U="$(whoami)"
    PI_ID="$(id -u "${PI_U}")"
    DISP_NAME="$(sudo grep "^MIDIO_DEVICE_NAME=" /opt/midio/.env 2>/dev/null | head -n1 | cut -d= -f2- | tr -d "\r\n\"" || true)"
    DISP_NAME="${DISP_NAME:-Midio}"
    for grp in docker audio bluetooth input gpio video render tty cdrom plugdev; do
      getent group "${grp}" >/dev/null 2>&1 && sudo usermod -aG "${grp}" "${PI_U}" || true
    done

    if command -v uxplay >/dev/null 2>&1; then
      sudo chmod +x /opt/midio/hostd/hooks/run_uxplay.py 2>/dev/null || true
      sudo rm -f /run/midio/uxplayrc 2>/dev/null || true
      sudo tee /etc/systemd/system/midio-uxplay.service >/dev/null <<EOF
[Unit]
Description=Midio AirPlay Video & Screen Mirroring Receiver (UxPlay)
After=network-online.target avahi-daemon.service midio-hostd.service

[Service]
User=${PI_U}
Group=video
Environment=XDG_RUNTIME_DIR=/run/user/${PI_ID}
ExecStart=/usr/bin/python3 /opt/midio/hostd/hooks/run_uxplay.py
Restart=on-failure
RestartSec=4

[Install]
WantedBy=multi-user.target
EOF
    fi
    if command -v gmediarender >/dev/null 2>&1 && [[ ! -f /etc/systemd/system/midio-dlna.service ]]; then
      sudo tee /etc/systemd/system/midio-dlna.service >/dev/null <<EOF
[Unit]
Description=Midio DLNA / UPnP Media & Video Renderer (Android / Windows Cast)
After=network-online.target

[Service]
User=${PI_U}
Group=video
Environment=XDG_RUNTIME_DIR=/run/user/${PI_ID}
ExecStart=$(command -v gmediarender) -f "${DISP_NAME} TV (DLNA)" --gstout-audiosink=pipewiresink
Restart=on-failure
RestartSec=4

[Install]
WantedBy=multi-user.target
EOF
    fi
    sudo chmod +x /opt/midio/hostd/hooks/run_tv_kiosk.py 2>/dev/null || true
    for pol_dir in /etc/chromium/policies/managed /etc/chromium-browser/policies/managed; do
      sudo mkdir -p "${pol_dir}"
      sudo tee "${pol_dir}/midio-tv-kiosk.json" >/dev/null <<'POLEOF'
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
      sudo chmod 0644 "${pol_dir}/midio-tv-kiosk.json"
    done
    sudo tee /etc/systemd/system/midio-tv-kiosk.service >/dev/null <<EOF
[Unit]
Description=Midio Interactive TV Web App Kiosk (Wayland + Chromium)
After=network-online.target systemd-user-sessions.service systemd-logind.service docker.service midio-hostd.service

[Service]
User=${PI_U}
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
Environment=XDG_RUNTIME_DIR=/run/user/${PI_ID}
Environment=XDG_SESSION_TYPE=wayland
Environment=LIBSEAT_BACKEND=logind
Environment=WLR_LIBINPUT_NO_DEVICES=1
Environment=XKB_DEFAULT_LAYOUT=no
ExecStartPre=+/usr/bin/chvt 7
ExecStart=/usr/bin/python3 /opt/midio/hostd/hooks/run_tv_kiosk.py
Restart=on-failure
RestartSec=4

[Install]
WantedBy=multi-user.target
EOF

    sudo tee /etc/systemd/system/midio-self-update.service >/dev/null <<EOF
[Unit]
Description=Midio Self-Update & Rollback Runner
After=network-online.target docker.service

[Service]
Type=oneshot
User=root
ExecStart=/opt/midio/deploy/pi/run_self_update.sh
EOF

    sudo tee /etc/systemd/system/midio-bootsplash.service >/dev/null <<EOF
[Unit]
Description=Midio HDMI Framebuffer Boot Splash
DefaultDependencies=no
After=systemd-udev-settle.service local-fs.target
Before=sysinit.target multi-user.target midio-hostd.service getty@tty1.service
ConditionPathExists=/dev/fb0

[Service]
Type=oneshot
User=root
ExecStart=/usr/bin/python3 /opt/midio/hostd/hooks/boot_splash_fb0.py --mode=boot --title="${DISP_NAME}"
RemainAfterExit=yes

[Install]
WantedBy=sysinit.target
EOF
    sudo systemctl enable midio-bootsplash.service 2>/dev/null || true

    if [[ -f /etc/systemd/system/midio-hostd.service ]] && ! grep -q "docker.service" /etc/systemd/system/midio-hostd.service; then
      sudo sed -i 's/^After=\(.*\)/After=\1 docker.service/' /etc/systemd/system/midio-hostd.service 2>/dev/null || true
    fi

    sudo chown root:root /opt/midio/hostd/hooks/probe_hdmi.py /opt/midio/hostd/hooks/manage_hotspot.py /opt/midio/hostd/hooks/manage_wireguard.py /opt/midio/hostd/hooks/manage_usbip.py /opt/midio/hostd/hooks/manage_nfs_server.py /opt/midio/hostd/hooks/boot_splash_fb0.py /opt/midio/hostd/hooks/recover_usb_cd.py /opt/midio/hostd/hooks/manage_audiobook_nas.py 2>/dev/null || true
    sudo chmod 0755 /opt/midio/hostd/hooks/probe_hdmi.py /opt/midio/hostd/hooks/manage_hotspot.py /opt/midio/hostd/hooks/manage_wireguard.py /opt/midio/hostd/hooks/manage_usbip.py /opt/midio/hostd/hooks/manage_nfs_server.py /opt/midio/hostd/hooks/boot_splash_fb0.py /opt/midio/hostd/hooks/recover_usb_cd.py /opt/midio/hostd/hooks/manage_audiobook_nas.py 2>/dev/null || true

    sudo tee /etc/sudoers.d/midio-tv.tmp >/dev/null <<EOF
${PI_U} ALL=(root) NOPASSWD: /usr/bin/systemctl start midio-uxplay.service, /usr/bin/systemctl stop midio-uxplay.service, /usr/bin/systemctl restart midio-uxplay.service, /usr/bin/systemctl start midio-tv-kiosk.service, /usr/bin/systemctl stop midio-tv-kiosk.service, /usr/bin/systemctl restart midio-tv-kiosk.service, /usr/bin/systemctl start midio-dlna.service, /usr/bin/systemctl stop midio-dlna.service, /usr/bin/systemctl restart shairport-sync.service, /usr/bin/systemctl restart midio-librespot.service, /usr/bin/systemctl start --no-block midio-self-update.service, /usr/bin/systemctl start midio-self-update.service, /usr/bin/python3 /opt/midio/hostd/hooks/probe_hdmi.py, /usr/bin/python3 /opt/midio/hostd/hooks/recover_usb_cd.py, /usr/bin/python3 /opt/midio/hostd/hooks/boot_splash_fb0.py *, /usr/bin/python3 /opt/midio/hostd/hooks/rename_device.py --hostname * --display-name *, /usr/bin/python3 /opt/midio/hostd/hooks/manage_hotspot.py status, /usr/bin/python3 /opt/midio/hostd/hooks/manage_hotspot.py stop, /usr/bin/python3 /opt/midio/hostd/hooks/manage_hotspot.py apply --ssid * --isolate [01], /usr/bin/python3 /opt/midio/hostd/hooks/manage_hotspot.py apply --ssid * --isolate [01] --security *, /usr/bin/python3 /opt/midio/hostd/hooks/manage_wireguard.py status, /usr/bin/python3 /opt/midio/hostd/hooks/manage_wireguard.py apply, /usr/bin/python3 /opt/midio/hostd/hooks/manage_wireguard.py stop, /usr/bin/python3 /opt/midio/hostd/hooks/manage_usbip.py status, /usr/bin/python3 /opt/midio/hostd/hooks/manage_usbip.py list-remote, /usr/bin/python3 /opt/midio/hostd/hooks/manage_usbip.py apply-server, /usr/bin/python3 /opt/midio/hostd/hooks/manage_usbip.py attach, /usr/bin/python3 /opt/midio/hostd/hooks/manage_usbip.py detach, /usr/bin/python3 /opt/midio/hostd/hooks/manage_nfs_server.py status, /usr/bin/python3 /opt/midio/hostd/hooks/manage_nfs_server.py apply, /usr/bin/python3 /opt/midio/hostd/hooks/manage_nfs_server.py usb-mount, /usr/bin/python3 /opt/midio/hostd/hooks/manage_nfs_server.py usb-unmount, /usr/bin/python3 /opt/midio/hostd/hooks/manage_audiobook_nas.py status, /usr/bin/python3 /opt/midio/hostd/hooks/manage_audiobook_nas.py status --target audiobooks, /usr/bin/python3 /opt/midio/hostd/hooks/manage_audiobook_nas.py status --target music, /usr/bin/python3 /opt/midio/hostd/hooks/manage_audiobook_nas.py status --target movies, /usr/bin/python3 /opt/midio/hostd/hooks/manage_audiobook_nas.py mount, /usr/bin/python3 /opt/midio/hostd/hooks/manage_audiobook_nas.py unmount, /usr/bin/python3 /opt/midio/hostd/hooks/manage_audiobook_nas.py unmount --target audiobooks, /usr/bin/python3 /opt/midio/hostd/hooks/manage_audiobook_nas.py unmount --target music, /usr/bin/python3 /opt/midio/hostd/hooks/manage_audiobook_nas.py unmount --target movies, /usr/sbin/rfkill unblock bluetooth, /usr/bin/btmgmt find -b, /usr/bin/btmgmt find -l, /usr/bin/btmgmt rm-adv 1, /usr/bin/btmgmt add-adv -d * -g 1, /usr/bin/btmgmt pair -c 3 -t 0 *, /usr/bin/hciconfig hci0 reset
EOF
    sudo chmod 440 /etc/sudoers.d/midio-tv.tmp
    sudo visudo -cf /etc/sudoers.d/midio-tv.tmp >/dev/null && sudo mv -f /etc/sudoers.d/midio-tv.tmp /etc/sudoers.d/midio-tv || sudo rm -f /etc/sudoers.d/midio-tv.tmp

    PW_CFG_CHANGED=0
    sudo mkdir -p /etc/wireplumber/wireplumber.conf.d
    sudo tee /tmp/50-midio-headless-bluetooth.conf >/dev/null <<'WPEOF'
wireplumber.profiles = {
  main = {
    monitor.bluez.seat-monitoring = disabled
  }
}
WPEOF
    if ! sudo cmp -s /tmp/50-midio-headless-bluetooth.conf /etc/wireplumber/wireplumber.conf.d/50-midio-headless-bluetooth.conf; then
      sudo mv -f /tmp/50-midio-headless-bluetooth.conf /etc/wireplumber/wireplumber.conf.d/50-midio-headless-bluetooth.conf
      PW_CFG_CHANGED=1
    else
      sudo rm -f /tmp/50-midio-headless-bluetooth.conf
    fi
    sudo tee /tmp/51-midio-hdmi-alsa.conf >/dev/null <<'WPAEOF'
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
WPAEOF
    if ! sudo cmp -s /tmp/51-midio-hdmi-alsa.conf /etc/wireplumber/wireplumber.conf.d/51-midio-hdmi-alsa.conf; then
      sudo mv -f /tmp/51-midio-hdmi-alsa.conf /etc/wireplumber/wireplumber.conf.d/51-midio-hdmi-alsa.conf
      PW_CFG_CHANGED=1
    else
      sudo rm -f /tmp/51-midio-hdmi-alsa.conf
    fi
    sudo mkdir -p /etc/pipewire/pipewire.conf.d
    sudo tee /tmp/50-midio-quantum.conf >/dev/null <<'PWQEOF'
context.properties = {
    default.clock.rate          = 48000
    default.clock.allowed-rates = [ 44100 48000 ]
    default.clock.quantum       = 1024
    default.clock.min-quantum   = 1024
    default.clock.max-quantum   = 2048
}
PWQEOF
    if ! sudo cmp -s /tmp/50-midio-quantum.conf /etc/pipewire/pipewire.conf.d/50-midio-quantum.conf; then
      sudo mv -f /tmp/50-midio-quantum.conf /etc/pipewire/pipewire.conf.d/50-midio-quantum.conf
      PW_CFG_CHANGED=1
    else
      sudo rm -f /tmp/50-midio-quantum.conf
    fi
    if [[ -f /etc/bluetooth/main.conf ]]; then
      sudo sed -i "s/^#\?Class *=.*/Class = 0x200414/" /etc/bluetooth/main.conf
      sudo sed -i "s/^#\?JustWorksRepairing *=.*/JustWorksRepairing = always/" /etc/bluetooth/main.conf
      grep -q "^Class = " /etc/bluetooth/main.conf || sudo sed -i "/^\[General\]/a Class = 0x200414" /etc/bluetooth/main.conf
      grep -q "^JustWorksRepairing = " /etc/bluetooth/main.conf || sudo sed -i "/^\[General\]/a JustWorksRepairing = always" /etc/bluetooth/main.conf
    fi
    sudo /usr/sbin/rfkill unblock bluetooth 2>/dev/null || true
    sudo systemctl enable --now bluetooth.service 2>/dev/null || true
    sudo mkdir -p /etc/pipewire/pipewire-pulse.conf.d
    sudo tee /tmp/50-midio-local-tcp.conf >/dev/null <<'PWE'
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
PWE
    if ! sudo cmp -s /tmp/50-midio-local-tcp.conf /etc/pipewire/pipewire-pulse.conf.d/50-midio-local-tcp.conf; then
      sudo mv -f /tmp/50-midio-local-tcp.conf /etc/pipewire/pipewire-pulse.conf.d/50-midio-local-tcp.conf
      PW_CFG_CHANGED=1
    else
      sudo rm -f /tmp/50-midio-local-tcp.conf
    fi
    if [[ "${PW_CFG_CHANGED}" -eq 1 ]]; then
      XDG_RUNTIME_DIR="/run/user/${PI_ID}" systemctl --user restart pipewire pipewire-pulse wireplumber 2>/dev/null || true
      sleep 0.8
      # shairport-sync (audio_pa) mister pa_context hvis pipewire-pulse restartes – koble alltid til på nytt!
      sudo systemctl try-restart shairport-sync.service midio-librespot.service midio-dlna.service midio-uxplay.service 2>/dev/null || true
    elif systemctl is-active --quiet shairport-sync.service && ! XDG_RUNTIME_DIR="/run/user/${PI_ID}" wpctl status 2>/dev/null | grep -q "Shairport Sync"; then
      sudo systemctl restart shairport-sync.service 2>/dev/null || true
    fi
    sudo systemctl daemon-reload

    echo "==> Starter OwnTone AirPlay 2 Multi-rom-motor (127.0.0.1:3689)..."
    for _nas_mp in /var/lib/midio/owntone-media/SMB /var/lib/midio/audiobooks-nas /var/lib/midio/movies-nas; do
      if grep -qs " ${_nas_mp} " /proc/mounts && ! sudo ls -d "${_nas_mp}" >/dev/null 2>&1; then
        sudo umount -l "${_nas_mp}" 2>/dev/null || true
      fi
    done
    sudo mkdir -p /var/lib/midio/owntone-cache /var/lib/midio/owntone-media /var/lib/midio/owntone-media/SMB /var/lib/midio/audiobooks /var/lib/midio/audiobooks-nas /var/lib/midio/ab-covers /var/lib/midio/movies /var/lib/midio/movies-nas /var/lib/midio/movie-posters /var/lib/midio/shared /media/midio
    sudo chown "${PI_U}:${PI_U}" /var/lib/midio/shared 2>/dev/null || true
    sudo chmod 0775 /var/lib/midio/shared 2>/dev/null || true
    sudo chmod 0777 /var/lib/midio/audiobooks /var/lib/midio/ab-covers /var/lib/midio/movies /var/lib/midio/movie-posters 2>/dev/null || true
    sudo python3 /opt/midio/hostd/assets/generate_fallback_wav.py >/dev/null 2>&1 || true
    if [[ -z "$(ls -A /var/lib/midio/owntone-media 2>/dev/null || true)" ]] && [[ -f /opt/midio/hostd/assets/fallback_alarm.wav ]]; then
      sudo cp /opt/midio/hostd/assets/fallback_alarm.wav /var/lib/midio/owntone-media/Midio_HiFi_Testakkord.wav
    fi
    sudo sh -c '[ -p /var/lib/midio/owntone-media/midio_live_bridge ] || mkfifo -m 0666 /var/lib/midio/owntone-media/midio_live_bridge; chmod 0666 /var/lib/midio/owntone-media/midio_live_bridge 2>/dev/null || true'
    sudo sh -c '[ -p /var/lib/midio/owntone-cache/midio_sync_out ] || mkfifo -m 0666 /var/lib/midio/owntone-cache/midio_sync_out; chmod 0666 /var/lib/midio/owntone-cache/midio_sync_out 2>/dev/null || true'
    sudo chmod 777 /var/lib/midio/owntone-cache /var/lib/midio/owntone-media
    sudo chown -R 65534:65534 /var/lib/midio/owntone-cache 2>/dev/null || true
    sudo chmod -R 0777 /var/lib/midio/owntone-cache 2>/dev/null || true
    DISP_NAME="$(sudo grep "^MIDIO_DEVICE_NAME=" /opt/midio/.env 2>/dev/null | head -n1 | cut -d= -f2- | tr -d "\r\n\"" || true)"
    DISP_NAME="${DISP_NAME:-Midio}"
    if [[ ! -f /var/lib/midio/owntone.conf ]]; then
      sudo cp -f /opt/midio/deploy/pi/owntone.conf /var/lib/midio/owntone.conf
      sudo sed -i "s/^airplay \".*\" {/airplay \"${DISP_NAME}\" {/" /var/lib/midio/owntone.conf 2>/dev/null || true
    fi
    sudo chown "${PI_U}:${PI_U}" /var/lib/midio/owntone.conf 2>/dev/null || true
    # Ta vare på aktive AirPlay 2-høyttalervolumer fra kjørende OwnTone før containeren stoppes/erstattes
    sudo python3 - <<'PY' 2>/dev/null || true
import json, pathlib, time, urllib.request
vf = pathlib.Path("/var/lib/midio/speaker_volumes.json")
try:
    with urllib.request.urlopen("http://127.0.0.1:3689/api/outputs", timeout=2.0) as resp:
        outs = json.loads(resp.read().decode("utf-8", errors="replace")).get("outputs") or []
except Exception:
    outs = []
if outs and not vf.is_file():
    by_id, by_name = {}, {}
    for o in outs:
        if not isinstance(o, dict):
            continue
        ot = str(o.get("type") or "").strip().lower()
        if ot in {"fifo", "rcp", "chromecast", "alsa", "pulse", "pulseaudio", "pipewire"}:
            continue
        sid = str(o.get("id") or "").strip()
        nm = " ".join(str(o.get("name") or "").strip().lower().split())
        vol = max(0, min(100, int(o.get("volume", 50))))
        if sid:
            by_id[sid] = vol
        if nm:
            by_name[nm] = vol
    if by_id:
        vf.write_text(json.dumps({
            "master_volume": None,
            "muted": False,
            "speakers_by_id": by_id,
            "speakers_by_name": by_name,
            "updated_at": int(time.time()),
        }, ensure_ascii=False, indent=2), encoding="utf-8")
PY
    sudo chown "${PI_U}:${PI_U}" /var/lib/midio/speaker_volumes.json 2>/dev/null || true
    if ! sudo docker inspect midio-owntone --format '{{json .Mounts}}' 2>/dev/null | grep -q '/var/lib/midio/owntone.conf' || \
       ! sudo docker inspect midio-owntone --format '{{json .Mounts}}' 2>/dev/null | grep -q '"Propagation":"rslave"' || \
       ! sudo docker inspect midio-owntone --format '{{json .Config.Healthcheck}}' 2>/dev/null | grep -q '3689/api/config'; then
      sudo docker stop -t 5 midio-owntone 2>/dev/null || true
      sudo docker rm -f midio-owntone 2>/dev/null || true
      sudo docker run -d \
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
    elif ! curl -fsS --max-time 2 http://127.0.0.1:3689/api/player 2>/dev/null | grep -q '"state"[[:space:]]*:[[:space:]]*"play"'; then
      sudo docker restart -t 5 midio-owntone >/dev/null 2>&1 || true
    fi

    echo "==> Restarter midio-hostd og oppdaterer midio-web container..."
    sudo systemctl restart midio-hostd.service
    cd /opt/midio
    for _nas_mp in /var/lib/midio/owntone-media/SMB /var/lib/midio/audiobooks-nas /var/lib/midio/movies-nas; do
      if grep -qs " ${_nas_mp} " /proc/mounts && ! sudo ls -d "${_nas_mp}" >/dev/null 2>&1; then
        sudo umount -l "${_nas_mp}" 2>/dev/null || true
      fi
    done
    if sudo docker compose version >/dev/null 2>&1; then
      sudo docker compose up -d --build
    else
      sudo docker-compose up -d --build
    fi
    echo "==> Sletter gammel Docker build-cache og ubrukte Docker-images..."
    sudo docker builder prune -af || true
    if sudo docker buildx version >/dev/null 2>&1; then
      sudo docker buildx prune -af >/dev/null 2>&1 || true
      docker buildx prune -af >/dev/null 2>&1 || true
    fi
    sudo docker image prune -af || true
    sudo apt-get clean >/dev/null 2>&1 || true
    sudo systemctl restart midio-hostd.service
    if sudo systemctl is-active --quiet midio-tv-kiosk.service; then
      sudo systemctl restart midio-tv-kiosk.service 2>/dev/null || true
    fi
    echo "==> Ferdig! AirPlay 2 Multi-rom og Oppgraderingstjenesten er nå aktiv på Midio."
REMOTE_EOF
