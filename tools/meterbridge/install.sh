#!/bin/sh
# Installs the meter bridge on a Raspberry Pi (Raspberry Pi OS or Debian) over ssh and starts it.
#   ./install.sh pi@192.168.68.80                 values from Tibber's live subscription
#   ./install.sh pi@192.168.68.80 tibber-bridge http://192.168.68.55    values from the Tibber Bridge on the LAN
# The secrets are NOT set here: the owner writes them on the Pi (see README.md). Port 80 must be free on the Pi.
set -eu
TARGET=${1:?Aufruf: ./install.sh benutzer@pi [tibber-live|tibber-bridge] [Adresse der Tibber-Bridge]}
SOURCE=${2:-tibber-live}
BRIDGE=${3:-}
case "$SOURCE" in tibber-live|tibber-bridge) ;; *) echo "Quelle: tibber-live oder tibber-bridge" >&2; exit 2 ;; esac
HERE=$(dirname "$0")
scp -q "$HERE/meterbridge.py" "$HERE/meterbridge.service" "$TARGET:/tmp/"
ssh "$TARGET" "sudo sh -eu -s -- '$SOURCE' '$BRIDGE'" <<'REMOTE'
SOURCE=$1
BRIDGE=${2:-}
if ss -ltn 2>/dev/null | grep -q ':80 ' && ! systemctl is-active -q meterbridge; then
  echo "Auf diesem Rechner ist Port 80 schon belegt – die Brücke braucht ihn." >&2; exit 3
fi
export DEBIAN_FRONTEND=noninteractive
apt-get install -y -q python3-aiohttp avahi-daemon avahi-utils >/dev/null
id meterbridge >/dev/null 2>&1 || useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin meterbridge
install -d -m 755 /opt/meterbridge
install -d -m 700 /etc/meterbridge
install -m 644 /tmp/meterbridge.py /opt/meterbridge/meterbridge.py
for f in tibber bridge; do [ -e /etc/meterbridge/$f ] || install -m 600 /dev/null /etc/meterbridge/$f; done
sed -e "s|^Environment=MB_SOURCE=.*|Environment=MB_SOURCE=$SOURCE|" /tmp/meterbridge.service > /etc/systemd/system/meterbridge.service
[ -z "$BRIDGE" ] || sed -i "s|^#Environment=MB_BRIDGE_URL=.*|Environment=MB_BRIDGE_URL=$BRIDGE|" /etc/systemd/system/meterbridge.service
rm -f /tmp/meterbridge.py /tmp/meterbridge.service
systemctl daemon-reload
systemctl enable -q meterbridge
systemctl restart meterbridge
sleep 3
systemctl is-active meterbridge
journalctl -u meterbridge -n 6 --no-pager -o cat
REMOTE
