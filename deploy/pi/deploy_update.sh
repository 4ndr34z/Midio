#!/usr/bin/env bash
# ==============================================================================
# Midio – Rask utrulling av kodeoppdateringer og OwnTone AirPlay 2 Multi-rom
# til kjørende Raspberry Pi over SSH (beholder database, kanaler og HomeKit-paring).
#
# Bruk:
#   bash deploy/pi/deploy_update.sh [pi@192.168.16.74]
# ==============================================================================
set -euo pipefail

MIDIO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TARGET_HOST="${1:-pi@192.168.16.74}"

echo "==> Overfører oppdaterte Midio-filer til ${TARGET_HOST} ..."
tar -C "${MIDIO_ROOT}" \
  --exclude="./build" \
  --exclude="./node_modules" \
  --exclude="./.git" \
  --exclude="./.env" \
  --exclude="./.venv" \
  --exclude="__pycache__" \
  -czf - . | ssh -o StrictHostKeyChecking=accept-new "${TARGET_HOST}" '
    set -euo pipefail
    sudo mkdir -p /opt/midio
    sudo tar -C /opt/midio -xzf -
    sudo chmod +x /opt/midio/deploy/pi/*.sh /opt/midio/hostd/hooks/*.py

    echo "==> Kjører maskinvare- og RPi 3/4/5 kompatibilitetstest..."
    sudo bash /opt/midio/deploy/pi/hw_check.sh --apply-tuning /opt/midio/.env

    echo "==> Sikrer v2 maskinvarepakker (HDMI-CEC v4l-utils, GPIO gpiod og input-tilgang)..."
    if ! command -v cec-ctl >/dev/null 2>&1 || ! command -v gpiomon >/dev/null 2>&1; then
      sudo DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get update -y >/dev/null 2>&1 || true
      sudo DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get install -y v4l-utils gpiod || true
    fi
    PI_U="$(whoami)"
    for grp in docker audio bluetooth input gpio video; do
      getent group "${grp}" >/dev/null 2>&1 && sudo usermod -aG "${grp}" "${PI_U}" || true
    done

    echo "==> Starter OwnTone AirPlay 2 Multi-rom-motor (127.0.0.1:3689)..."
    sudo mkdir -p /var/lib/midio/owntone-cache /var/lib/midio/owntone-media
    sudo python3 /opt/midio/hostd/assets/generate_fallback_wav.py >/dev/null 2>&1 || true
    if [[ -z "$(ls -A /var/lib/midio/owntone-media 2>/dev/null || true)" ]] && [[ -f /opt/midio/hostd/assets/fallback_alarm.wav ]]; then
      sudo cp /opt/midio/hostd/assets/fallback_alarm.wav /var/lib/midio/owntone-media/Midio_HiFi_Testakkord.wav
    fi
    sudo chmod 777 /var/lib/midio/owntone-cache /var/lib/midio/owntone-media
    sudo docker rm -f midio-owntone 2>/dev/null || true
    sudo docker run -d \
      --name midio-owntone \
      --restart unless-stopped \
      --network host \
      --security-opt no-new-privileges:true \
      -v /opt/midio/deploy/pi/owntone.conf:/etc/owntone.conf:ro \
      -v /var/lib/midio/owntone-cache:/var/cache/owntone \
      -v /var/lib/midio/owntone-media:/srv/media:ro \
      -v /run/dbus:/run/dbus:ro \
      -v /run/avahi-daemon:/run/avahi-daemon:ro \
      --entrypoint /usr/sbin/owntone \
      owntone/owntone:latest -f -c /etc/owntone.conf

    echo "==> Restarter midio-hostd og oppdaterer midio-web container..."
    sudo systemctl restart midio-hostd.service
    cd /opt/midio
    if sudo docker compose version >/dev/null 2>&1; then
      sudo docker compose up -d --build
    else
      sudo docker-compose up -d --build
    fi
    sudo systemctl restart midio-hostd.service
    echo "==> Ferdig! AirPlay 2 Multi-rom er nå aktiv på Midio."
  '
