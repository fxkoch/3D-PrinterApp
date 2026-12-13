#!/usr/bin/env bash
# Spielt MakerSlice Web vom Mac auf netzpi ein (README.md, „Einspielen“).
#
#   web/deploy-netzpi.sh            # kopieren, installieren, Dienst (neu) starten, tailscale serve einrichten
#   web/deploy-netzpi.sh --force    # Neustart sofort, auch wenn gerade ein Cloud-Slice läuft
#   web/deploy-netzpi.sh --check    # nur zeigen, was auf dem Pi läuft (ändert nichts)
#
# Fasst nur Folgendes an: /opt/makerslice-web, /etc/systemd/system/makerslice-web.service und (ab 0.2) die beiden
# Funnel-Units makerslice-funnel.path/.service, das Paket python3-aiohttp (ohne Upgrade; MQTT ist ein eigener kleiner
# Client, python3-paho-mqtt wird nicht gebraucht) und – nur wenn noch keine Serve-Konfiguration besteht – „tailscale
# serve“ auf HTTPS 443. Funnel schaltet nie dieses Skript, sondern nur der Root-Helfer makerslice-funnel.sh, und nur auf
# HTTPS 8443, solange eine Freigabe aktiv ist (API.md 17.4). Keine anderen Dienste, kein /etc/netzpi, nichts im
# Spool-Ordner von netzpi (/var/spool/netzpi-meldungen wird nur geprüft).
set -euo pipefail

PI=${PI:-felix@192.168.68.76}
DEST=/opt/makerslice-web
UNIT=makerslice-web.service
FUNNEL_UNITS="makerslice-funnel.path makerslice-funnel.service makerslice-guest-funnel.path makerslice-guest-funnel.service"
TARGET=http://127.0.0.1:8095
HERE=$(cd "$(dirname "$0")" && pwd)
STAGE='.makerslice-web-stage'
FORCE=0; [[ "${1:-}" == "--force" ]] && FORCE=1   # restart even while a cloud slice runs

ssh_pi() { ssh -o BatchMode=yes -o ConnectTimeout=10 "$PI" "$@"; }

if [[ "${1:-}" == "--check" ]]; then
  ssh_pi "systemctl is-active $UNIT makerslice-funnel.path || true; sudo -n tailscale serve status 2>&1 | head -20; \
          sudo -n tailscale funnel status 2>&1 | head -20; sudo -n cat /run/makerslice-funnel/state 2>/dev/null; echo; \
          stat -c '%A %U %n' /var/spool/netzpi-meldungen 2>/dev/null || echo 'Spool-Ordner fehlt'; \
          ps -o rss=,cmd= -C python3 | grep makerslice || true"
  exit 0
fi

echo "› Dateien zum Pi kopieren"
COPYFILE_DISABLE=1 tar -C "$HERE" --exclude='__pycache__' --exclude='.DS_Store' -czf - \
    server static live guest deploy README.md API.md DESIGN.md \
  | ssh_pi "rm -rf ~/$STAGE && mkdir ~/$STAGE && tar -C ~/$STAGE -xzf -"

echo "› Installieren (sudo auf dem Pi)"
ssh_pi "sudo -n bash -s" <<EOF
set -euo pipefail
missing=""
for p in python3-aiohttp; do dpkg -s "\$p" >/dev/null 2>&1 || missing="\$missing \$p"; done
if [ -n "\$missing" ]; then
  echo "  apt: \$missing"
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-upgrade --no-install-recommends \$missing >/dev/null
fi
rm -rf $DEST.new
mkdir -p $DEST.new
cp -r ~felix/$STAGE/. $DEST.new/
chown -R root:root $DEST.new
chmod -R u=rwX,go=rX $DEST.new
python3 -m compileall -q $DEST.new/server >/dev/null
install -m 0644 -o root -g root $DEST.new/deploy/$UNIT /etc/systemd/system/$UNIT
for u in $FUNNEL_UNITS; do install -m 0644 -o root -g root $DEST.new/deploy/\$u /etc/systemd/system/\$u; done
rm -rf $DEST.old
[ -d $DEST ] && mv $DEST $DEST.old
mv $DEST.new $DEST
rm -rf $DEST.old ~felix/$STAGE
systemctl daemon-reload
systemctl enable makerslice-funnel.path makerslice-guest-funnel.path >/dev/null 2>&1
systemctl restart makerslice-funnel.path makerslice-guest-funnel.path
systemctl enable $UNIT >/dev/null 2>&1
# a restart kills a running cloud slice ("Der Dienst wurde neu gestartet"): wait until it is done (max. 45 min)
if [ "$FORCE" != 1 ]; then
  for i in \$(seq 1 270); do
    [ -f /var/lib/private/makerslice-web/slice-running.json ] || [ -f /var/lib/private/makerslice-web/upload-running ] || break
    [ \$i = 1 ] && echo "  Slice-Job, Übertragung oder Druckerbefehl (z. B. Kalibrieren) läuft – Neustart wartet (--force: sofort)"
    sleep 10
  done
fi
systemctl restart $UNIT
[ -d /var/spool/netzpi-meldungen ] || echo "  Hinweis: /var/spool/netzpi-meldungen fehlt – Meldungen nur im Journal"
EOF

echo "› Warten, bis der Dienst antwortet"
for i in $(seq 1 30); do
  if ssh_pi "curl -fsS -H 'Host: 127.0.0.1:8095' $TARGET/healthz" >/dev/null 2>&1; then ok=1; break; fi
  sleep 2
done
if [[ -z "${ok:-}" ]]; then
  echo "Dienst antwortet nicht. Journal:" >&2
  ssh_pi "sudo -n journalctl -u $UNIT -n 40 --no-pager" >&2
  exit 1
fi

echo "› tailscale serve (nur Tailnet, HTTPS 443)"
serve=$(ssh_pi "sudo -n tailscale serve status 2>&1" || true)
if grep -q "No serve config" <<<"$serve"; then
  ssh_pi "sudo -n tailscale serve --bg --https=443 $TARGET"
elif grep -q "$TARGET" <<<"$serve"; then
  echo "  schon eingerichtet"
else
  echo "Es gibt schon eine andere Serve-Konfiguration – nichts geändert:" >&2
  echo "$serve" >&2
  exit 1
fi
# The hub (443) must never be public; only the viewer on 8443 (active share) and the guest listener on 10000
# (active guest access) may be.
funnel=$(ssh_pi "sudo -n tailscale funnel status --json 2>/dev/null" || true)
if python3 -I -c 'import json,sys; c=json.loads(sys.argv[1] or "{}"); a=c.get("AllowFunnel") or {}; \
    sys.exit(0 if any(v and not (k.endswith(":8443") or k.endswith(":10000")) for k,v in a.items()) else 1)' "$funnel" 2>/dev/null; then
  echo "WARNUNG: Funnel ist auf einem anderen Port als 8443/10000 an – der Hub darf nur im Tailnet erreichbar sein." >&2
fi

ssh_pi "systemctl --no-pager --lines=0 status $UNIT | head -5; ps -o rss=,cmd= -C python3 | grep makerslice || true"
echo "Fertig: https://netzpi.taild99820.ts.net/"
