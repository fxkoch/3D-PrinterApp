#!/bin/sh
# Liest den Code der Tibber Bridge (Aufkleber) von der Standardeingabe – nie als Argument, nie auf dem Bildschirm –
# und startet die Brücke neu. Aufruf: … | sudo meterbridge-bridgecode
set -eu
umask 077
tmp=$(mktemp /etc/meterbridge/.bridge.XXXXXX)
cat > "$tmp"
[ -s "$tmp" ] || { rm -f "$tmp"; echo "leer – nichts geändert" >&2; exit 2; }
mv "$tmp" /etc/meterbridge/bridge
systemctl restart meterbridge
echo "Bridge-Code gesetzt, Brücke neu gestartet"
