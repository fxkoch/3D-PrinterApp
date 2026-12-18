#!/bin/sh
# Erster Start des Pi 2 (von cloud-init aufgerufen): Zähler-Brücke einrichten. Der Tibber-Schlüssel kommt später
# nach /etc/meterbridge/tibber; bis dahin wartet die Brücke still und kündigt sich nicht im Netz an.
set -eu
SRC=/boot/firmware/pi2
id meterbridge >/dev/null 2>&1 || useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin meterbridge
install -d -m 755 /opt/meterbridge
install -d -m 700 /etc/meterbridge
install -m 644 "$SRC/meterbridge.py" /opt/meterbridge/meterbridge.py
for f in tibber bridge; do [ -e /etc/meterbridge/$f ] || install -m 600 /dev/null /etc/meterbridge/$f; done
install -m 644 "$SRC/meterbridge.service" /etc/systemd/system/meterbridge.service
install -m 755 "$SRC/schluessel-setzen.sh" /usr/local/sbin/meterbridge-schluessel
install -m 755 "$SRC/bridgecode-setzen.sh" /usr/local/sbin/meterbridge-bridgecode
systemctl daemon-reload
systemctl enable --now meterbridge
systemctl enable --now ssh
echo "Pi 2 eingerichtet: $(date)" > /var/log/pi2-eingerichtet.txt
