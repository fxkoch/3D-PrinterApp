#!/bin/sh
# Liest den Tibber-Zugangsschlüssel von der Standardeingabe (nie als Argument, nie auf dem Bildschirm) und startet
# die Brücke neu. Aufruf: … | sudo meterbridge-schluessel
set -eu
umask 077
tmp=$(mktemp /etc/meterbridge/.tibber.XXXXXX)
cat > "$tmp"
[ -s "$tmp" ] || { rm -f "$tmp"; echo "leer – nichts geändert" >&2; exit 2; }
mv "$tmp" /etc/meterbridge/tibber
systemctl restart meterbridge
echo "Schlüssel gesetzt, Brücke neu gestartet"
