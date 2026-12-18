#!/bin/bash
# Richtet den Mac als lokalen Slicer der MakerSlice-Website ein (web/API.md 16.7): kopiert den Worker und die
# Orca-Profile nach ~/Library/Application Support/MakerSlice/slice-worker und startet ihn als LaunchAgent (läuft
# weiter und startet nach jedem Anmelden neu). Erneut ausführen = aktualisieren.
#
#   tools/cloudslice/install_mac_worker.sh                     # Profile aus --resources, sonst Download (Orca-Version)
#   tools/cloudslice/install_mac_worker.sh --resources DIR     # Ordner mit profiles/ (Orca-Quellcode resources/)
#   tools/cloudslice/install_mac_worker.sh --uninstall
#
# Log: ~/Library/Logs/MakerSlice/slice-worker.log
set -euo pipefail
LABEL=de.makerslice.slice-worker
SRC=$(cd "$(dirname "$0")" && pwd)
DEST="$HOME/Library/Application Support/MakerSlice/slice-worker"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOGDIR="$HOME/Library/Logs/MakerSlice"
ORCA_APP=/Applications/OrcaSlicer.app
DOMAIN="gui/$(id -u)"

if [ "${1:-}" = "--uninstall" ]; then
  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  rm -f "$PLIST"
  rm -rf "$DEST"
  echo "Mac-Slicer entfernt."
  exit 0
fi
RES=""
if [ "${1:-}" = "--resources" ]; then RES=$2; fi

[ -x "$ORCA_APP/Contents/MacOS/OrcaSlicer" ] || { echo "OrcaSlicer fehlt in /Applications." >&2; exit 1; }
VERSION=$(/usr/bin/plutil -extract CFBundleShortVersionString raw "$ORCA_APP/Contents/Info.plist")
echo "OrcaSlicer $VERSION"
mkdir -p "$DEST" "$LOGDIR" "$HOME/Library/LaunchAgents"
cp "$SRC/mac_worker.py" "$SRC/orca_slice.py" "$SRC/validate_gcode.py" "$SRC/name_plate.py" "$SRC/gcode_thumbs.py" \
   "$SRC/gcode_parts.py" "$DEST/"
mkdir -p "$DEST/templates"      # personalised plates (API.md 16.8): one folder per template, only on this Mac

# Orca's vendor profiles are .opc archives in the app – the JSON profiles come from the source of the same version.
if [ -n "$RES" ]; then
  rsync -a --delete "$RES/profiles/" "$DEST/resources/profiles/"
elif [ "$(cat "$DEST/resources/VERSION" 2>/dev/null)" != "$VERSION" ]; then
  tmp=$(mktemp -d)
  git clone -q --depth 1 --filter=blob:none --sparse --branch "v$VERSION" https://github.com/SoftFever/OrcaSlicer "$tmp/orca"
  git -C "$tmp/orca" sparse-checkout set resources/profiles
  rsync -a --delete "$tmp/orca/resources/profiles/" "$DEST/resources/profiles/"
  rm -rf "$tmp"
fi
echo "$VERSION" > "$DEST/resources/VERSION"

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>/usr/bin/python3</string><string>-u</string><string>$DEST/mac_worker.py</string></array>
  <key>WorkingDirectory</key><string>$DEST</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>$LOGDIR/slice-worker.log</string>
  <key>StandardErrorPath</key><string>$LOGDIR/slice-worker.log</string>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin</string></dict>
</dict>
</plist>
EOF
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
launchctl bootstrap "$DOMAIN" "$PLIST"
echo "Mac-Slicer läuft ($LABEL). Log: $LOGDIR/slice-worker.log"
