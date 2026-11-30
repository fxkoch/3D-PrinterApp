#!/bin/sh
# Root helper of makerslice-web (API.md 17.4). Started by makerslice-funnel.path whenever the unprivileged service
# rewrites its wanted state. Reads at most 8 bytes; only "on"/"off" count, anything else changes nothing.
#   on  -> tailscale funnel --bg --https=8443 http://127.0.0.1:8096
#   off -> tailscale funnel --https=8443 off
# It touches ONLY the public Funnel on HTTPS 8443 – never 443/serve, never "serve reset" – checks the result with
# "tailscale funnel status --json" and writes it to /run/makerslice-funnel/state (0644) for the service to read back.
set -u
umask 022

WANTED=/var/lib/private/makerslice-web/funnel/wanted
STATE=/run/makerslice-funnel/state
TARGET=http://127.0.0.1:8096
TS=$(command -v tailscale || echo /usr/bin/tailscale)
PY=/usr/bin/python3

read_wanted() {
  [ -f "$WANTED" ] || { echo missing; return; }
  v=$(head -c 8 "$WANTED" 2>/dev/null | tr -d '\r\n ')
  case "$v" in on|off) echo "$v" ;; *) echo invalid ;; esac
}

# on | off | unknown – "on" only when 8443 is funneled AND proxies to the viewer listener.
applied() {
  "$TS" funnel status --json 2>/dev/null | "$PY" -I -c '
import json, sys
try:
    c = json.load(sys.stdin)
except ValueError:
    print("unknown")
    raise SystemExit(0)
allow = c.get("AllowFunnel") or {}
web = c.get("Web") or {}
funnel = any(k.endswith(":8443") and v is True for k, v in allow.items())
proxy = any(k.endswith(":8443") and (((h or {}).get("Handlers") or {}).get("/") or {}).get("Proxy") == sys.argv[1]
            for k, h in web.items())
print("on" if funnel and proxy else "off")' "$TARGET"
}

write_state() {  # wanted applied ok(1/0) message
  "$PY" -I -c '
import json, os, sys, time
w, a, ok, msg = sys.argv[1:5]
d = {"wanted": w if w in ("on", "off") else None, "applied": a if a in ("on", "off") else None,
     "ok": ok == "1", "at": int(time.time()), "message": "".join(ch for ch in msg if ch.isprintable())[:300] or None}
p = sys.argv[5]
t = p + ".tmp"
with open(t, "w", encoding="utf-8") as f:
    json.dump(d, f, ensure_ascii=False)
os.chmod(t, 0o644)
os.replace(t, p)' "$1" "$2" "$3" "$4" "$STATE"
}

round=0
while [ "$round" -lt 3 ]; do
  round=$((round + 1))
  want=$(read_wanted)
  case "$want" in
    on)  out=$("$TS" funnel --bg --https=8443 "$TARGET" 2>&1) ;;
    off) out=$("$TS" funnel --https=8443 off 2>&1) ;;
    *)   write_state "" "$(applied)" 0 "Ungültiger Wunschzustand ($want) – nichts geändert."; exit 0 ;;
  esac
  now=$(applied)
  if [ "$now" = "$want" ]; then
    write_state "$want" "$now" 1 ""
  else
    write_state "$want" "$now" 0 "$(printf '%s' "$out" | tail -n 1)"
  fi
  [ "$(read_wanted)" = "$want" ] && break
done
exit 0
