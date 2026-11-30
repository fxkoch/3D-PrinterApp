#!/bin/bash
# Brings multiACE (github.com/decay71/multiACE) back onto the Snapmaker U1 after a Snapmaker firmware update.
#
#   tools/multiace/u1-multiace-restore.sh check   [U1-IP]   what is on the printer now (nothing is changed)
#   tools/multiace/u1-multiace-restore.sh restore [U1-IP]   back up the settings, install multiACE again, reboot
#
# Run it on the Mac in the home network (or over Tailscale). It needs SSH as root on the printer.
#
# Why not simply "uninstall, then install" as the multiACE README says? That order is meant for BEFORE an update. After
# an update the backups multiACE made of the stock Klipper files (*_pre_multiace.py, mcu.py.pre_multiace) belong to the
# OLD firmware: the uninstaller would copy them over the new firmware's files, and the installer would keep them as the
# "stock" copy. So this script first replaces those backups with the new firmware's files, then runs the installer
# without the uninstaller. The installer keeps ace.cfg (it merges your values into the new defaults), and ace_vars.cfg
# (spools, head assignment) is not touched. A copy of both goes to the Mac first anyway.
#
#   MULTIACE_TAG=v1.94 tools/multiace/u1-multiace-restore.sh restore   install that release instead of the latest one
set -euo pipefail

CMD=${1:-check}
HOST=${2:-192.168.68.57}
REPO=decay71/multiACE
SSH_OPTS=(-o ConnectTimeout=8 -o ServerAliveInterval=10)
# Tests point these at a fake printer.
SSH_CMD=${SSH_CMD:-ssh}
MOONRAKER=${MOONRAKER:-http://$HOST:7125}
ROOT=${U1_ROOT:-}

remote() { "$SSH_CMD" "${SSH_OPTS[@]}" "root@$HOST" "$@"; }

# Shell code that runs on the printer. $R is a path prefix for tests (empty on the printer).
read -r -d '' REMOTE_LIB <<'EOF' || true
R="${R:-}"
EXTRAS=$R/home/lava/klipper/klippy/extras
KIN=$R/home/lava/klipper/klippy/kinematics
CFG=$R/home/lava/printer_data/config
# Lower (firmware) layer of the root overlay: the new firmware's own files, even where an old multiACE file shadows them.
lower() {
  [ -n "$R" ] && { [ -d "$R/lower" ] && echo "$R/lower"; return 0; }
  awk '$2 == "/" && $3 == "overlay" { n = split($4, o, ","); for (i = 1; i <= n; i++) if (o[i] ~ /^lowerdir=/) { sub(/^lowerdir=/, "", o[i]); split(o[i], l, ":"); print l[1] } }' /proc/mounts | head -1
}
same() { [ -f "$1" ] && [ -f "$2" ] && cmp -s "$1" "$2"; }
EOF

check() {
  remote "R='$ROOT'; $REMOTE_LIB"'
    echo "--- Firmware"
    cat $R/etc/os-release 2>/dev/null | grep -i -E "^(VERSION|PRETTY_NAME|BUILD)" || echo "(keine /etc/os-release)"
    echo "--- Root-Zugang / Overlay"
    [ -e $R/oem/.debug ] && echo "/oem/.debug vorhanden (Änderungen bleiben nach Neustart)" || echo "/oem/.debug FEHLT: multiACE wäre nach einem Neustart wieder weg"
    L=$(lower); echo "Firmware-Schicht: ${L:-nicht gefunden}"
    echo "--- multiACE"
    if [ -f $EXTRAS/ace.py ]; then grep -m1 "^MULTIACE_VERSION" $EXTRAS/ace.py; else echo "ace.py fehlt (multiACE-Module weg)"; fi
    grep -q "extended/ace.cfg" $CFG/printer.cfg 2>/dev/null && echo "printer.cfg bindet ace.cfg ein" || echo "printer.cfg bindet ace.cfg NICHT ein"
    [ -f $CFG/extended/ace.cfg ] && echo "ace.cfg vorhanden" || echo "ace.cfg fehlt"
    [ -f $CFG/extended/multiace/ace_vars.cfg ] && echo "ace_vars.cfg (Spulen, Köpfe) vorhanden" || echo "ace_vars.cfg fehlt"
    for f in $EXTRAS/filament_feed $EXTRAS/filament_switch_sensor $KIN/extruder; do
      n=$(basename $f)
      if same $f.py ${f}_ace.py; then s="multiACE-Version"; elif [ -n "$L" ] && same $f.py "$L${f#$R}.py"; then s="Firmware-Original"; else s="weder noch (Mischzustand)"; fi
      b=""; [ -f ${f}_pre_multiace.py ] && b=", Sicherung vorhanden"
      echo "$n.py: $s$b"
    done
    [ -f $R/home/lava/klipper/klippy/mcu.py.pre_multiace ] && echo "mcu.py.pre_multiace vorhanden (alte Sicherung)"
    [ -d $R/home/lava/multiace_web ] && echo "Web-Oberfläche installiert" || echo "Web-Oberfläche fehlt"
    tail -n 400 $R/home/lava/printer_data/logs/klippy.log 2>/dev/null | grep -i -E "error|not a valid config section" | tail -3 | sed "s/^/klippy.log: /" || true
  '
}

# The new firmware's files become the "stock" backups the installer keeps, so a later uninstall restores the right ones.
refresh_backups() {
  remote "R='$ROOT'; $REMOTE_LIB"'
    L=$(lower)
    for f in $EXTRAS/filament_feed $EXTRAS/filament_switch_sensor $KIN/extruder; do
      n=$(basename $f).py
      if [ -n "$L" ] && [ -f "$L${f#$R}.py" ]; then
        cp "$L${f#$R}.py" ${f}_pre_multiace.py && echo "  $n: Sicherung aus der neuen Firmware"
      elif [ -f $f.py ] && ! same $f.py ${f}_ace.py; then
        cp $f.py ${f}_pre_multiace.py && echo "  $n: Sicherung aus der aktuellen Datei (neue Firmware)"
      elif [ -f ${f}_pre_multiace.py ]; then
        echo "  $n: WARNUNG – nur die alte Sicherung gefunden, sie bleibt"
      fi
      chmod 644 ${f}_pre_multiace.py 2>/dev/null || true
    done
    M=$R/home/lava/klipper/klippy/mcu.py
    if [ -f $M.pre_multiace ]; then
      if [ -n "$L" ] && [ -f "$L/home/lava/klipper/klippy/mcu.py" ]; then
        cp "$L/home/lava/klipper/klippy/mcu.py" $M
      else
        echo "  mcu.py: alte Sicherung, aktuelle Datei bleibt"
      fi
      rm -f $M.pre_multiace
    fi
  '
}

latest_tag() {
  curl -fsSL "https://api.github.com/repos/$REPO/releases/latest" | grep -m1 '"tag_name"' | sed -E 's/.*"tag_name": *"([^"]+)".*/\1/'
}

case "$CMD" in
check)
  check
  ;;
restore)
  state=$(curl -fsS -m 8 "$MOONRAKER/printer/objects/query?print_stats=state" 2>/dev/null \
    | grep -Eo '"state": *"[a-z]+"' | head -1 | sed -E 's/.*"([a-z]+)"$/\1/' || true)
  case "$state" in
    printing|paused) echo "Der Drucker druckt gerade ($state). Erst danach noch einmal."; exit 1 ;;
  esac

  ts=$(date +%Y%m%d-%H%M%S)
  backup="u1-multiace-backup-$ts.tgz"
  echo "1/4 Sichere die Einstellungen (ace.cfg, Spulen, Kopf-Zuordnung, printer.cfg) nach $backup"
  remote "cd '$ROOT/home/lava/printer_data/config' && tar czf - printer.cfg \$(ls -d extended 2>/dev/null)" > "$backup"

  tag=${MULTIACE_TAG:-$(latest_tag)}
  [ -n "$tag" ] || { echo "Neueste multiACE-Version nicht gefunden; setze MULTIACE_TAG, z. B. MULTIACE_TAG=v1.97"; exit 1; }
  echo "2/4 Lade multiACE $tag und kopiere es nach /tmp/multiace auf dem Drucker"
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  curl -fsSL "https://codeload.github.com/$REPO/tar.gz/refs/tags/$tag" | tar xzf - -C "$tmp" --strip-components=1
  [ -f "$tmp/multiace/install_multiace.sh" ] || { echo "Im Download fehlt multiace/install_multiace.sh"; exit 1; }
  # Plain tar options only (the printer's tar is BusyBox); no macOS extra files.
  COPYFILE_DISABLE=1 tar czf - -C "$tmp" multiace | remote "rm -rf '$ROOT/tmp/multiace' && mkdir -p '$ROOT/tmp' && tar xzf - -C '$ROOT/tmp'"

  echo "3/4 Ersetze die Sicherungen der alten Firmware durch die Dateien der neuen"
  refresh_backups

  echo "4/4 Installiere multiACE mit Web-Oberfläche (ace.cfg bleibt erhalten)"
  remote "bash '$ROOT/tmp/multiace/install_multiace.sh' --install-web"

  if [ "${NO_REBOOT:-0}" != "1" ]; then
    printf "\nDrucker jetzt neu starten? Erst danach läuft multiACE. [j/N] "
    read -r answer || answer=""
    case "$answer" in
      j|J|y|Y) remote "sync; reboot" || true; echo "Startet neu. Danach: $0 check $HOST" ;;
      *) echo "Bitte den Drucker selbst neu starten." ;;
    esac
  fi
  echo "Einstellungen gesichert in $(pwd)/$backup"
  ;;
*)
  echo "Unbekannt: $CMD (check | restore)"; exit 2 ;;
esac
