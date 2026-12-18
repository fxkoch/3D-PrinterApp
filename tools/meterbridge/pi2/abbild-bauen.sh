#!/bin/bash
# Baut das SD-Karten-Abbild für den Pi 2 auf dem Mac: offizielles Raspberry Pi OS Lite (32 Bit, für Pi 2) + die
# Einrichtung in diesem Ordner (cloud-init beim ersten Start: Benutzer mit SSH-Schlüssel, Zähler-Brücke).
#   tools/meterbridge/pi2/abbild-bauen.sh <Datum des Abbilds, z. B. 2026-12-18> <Zielordner>
set -euo pipefail
DAY=${1:?Datum des Raspberry-Pi-OS-Abbilds}; OUT=${2:?Zielordner}
HERE=$(cd "$(dirname "$0")" && pwd)
URL=https://downloads.raspberrypi.com/raspios_lite_armhf/images/raspios_lite_armhf-$DAY/$DAY-raspios-trixie-armhf-lite.img.xz
mkdir -p "$OUT/download"
curl -fsS -o "$OUT/download/raspios.img.xz" "$URL"
want=$(curl -fsS "${URL%.img.xz}.os.json" | python3 -c "import json,sys;print(json.load(sys.stdin)['image_download_sha256'])")
[ "$(shasum -a 256 "$OUT/download/raspios.img.xz" | cut -d' ' -f1)" = "$want" ] || { echo "Prüfsumme falsch" >&2; exit 1; }
xz -dc "$OUT/download/raspios.img.xz" > "$OUT/pi2.img"
dev=$(hdiutil attach -imagekey diskimage-class=CRawDiskImage -nomount "$OUT/pi2.img" | awk 'NR==1{print $1}')
mnt=$(mktemp -d); diskutil mount -mountPoint "$mnt" "${dev}s1" >/dev/null
mkdir -p "$mnt/pi2"
cp "$HERE/../meterbridge.py" "$HERE/einrichten.sh" "$HERE/schluessel-setzen.sh" "$HERE/bridgecode-setzen.sh" "$mnt/pi2/"
sed -e 's|^Environment=MB_SOURCE=tibber-live|Environment=MB_SOURCE=tibber-live\nEnvironment=MB_MAC=BA36C4E91088\nEnvironment=MB_SERIAL=9584cc35d758|' \
    "$HERE/../meterbridge.service" > "$mnt/pi2/meterbridge.service"
sed -e "s|SSH_PUBLIC_KEY|$(cat ~/.ssh/id_rsa.pub)|" "$HERE/user-data" > "$mnt/user-data"
cp "$HERE/network-config" "$mnt/network-config"
dot_clean -m "$mnt"; diskutil unmount "${dev}s1" >/dev/null; hdiutil detach "$dev" >/dev/null
xz -T0 -6 "$OUT/pi2.img"; rm -rf "$OUT/download"
echo "Fertig: $OUT/pi2.img.xz"
