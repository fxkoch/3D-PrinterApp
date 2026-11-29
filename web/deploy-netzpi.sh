#!/usr/bin/env bash
# Spielt MakerSlice Web vom Mac auf netzpi ein (README.md, „Einspielen“).
#
#   web/deploy-netzpi.sh            # kopieren, installieren, Dienst (neu) starten, tailscale serve einrichten
#   web/deploy-netzpi.sh --check    # nur zeigen, was auf dem Pi läuft (ändert nichts)
#
# Fasst nur Folgendes an: /opt/makerslice-web, /etc/systemd/system/makerslice-web.service, das Paket python3-aiohttp
# (ohne Upgrade; MQTT ist ein eigener kleiner Client, python3-paho-mqtt wird nicht gebraucht) und – nur wenn noch keine
# Serve-Konfiguration besteht – „tailscale serve“ auf HTTPS 443. Nie Funnel, keine anderen Dienste, kein /etc/netzpi.
set -euo pipefail

PI=${PI:-felix@192.168.68.76}
DEST=/opt/makerslice-web
UNIT=makerslice-web.service
TARGET=http://127.0.0.1:8095
HERE=$(cd "$(dirname "$0")" && pwd)
STAGE='.makerslice-web-stage'

ssh_pi() { ssh -o BatchMode=yes -o ConnectTimeout=10 "$PI" "$@"; }

if [[ "${1:-}" == "--check" ]]; then
  ssh_pi "systemctl is-active $UNIT || true; sudo -n tailscale serve status 2>&1 | head -20; \
          ps -o rss=,cmd= -C python3 | grep makerslice || true"
  exit 0
fi

echo "› Dateien zum Pi kopieren"
COPYFILE_DISABLE=1 tar -C "$HERE" --exclude='__pycache__' --exclude='.DS_Store' -czf - \
    server static deploy README.md API.md DESIGN.md \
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
rm -rf $DEST.old
[ -d $DEST ] && mv $DEST $DEST.old
mv $DEST.new $DEST
rm -rf $DEST.old ~felix/$STAGE
systemctl daemon-reload
systemctl enable $UNIT >/dev/null 2>&1
systemctl restart $UNIT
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
if ssh_pi "sudo -n tailscale funnel status 2>&1" | grep -qi "funnel on"; then
  echo "WARNUNG: Funnel ist an – MakerSlice Web darf nur im Tailnet erreichbar sein." >&2
fi

ssh_pi "systemctl --no-pager --lines=0 status $UNIT | head -5; ps -o rss=,cmd= -C python3 | grep makerslice || true"
echo "Fertig: https://netzpi.taild99820.ts.net/"
