#!/bin/bash
# Keeps the public quick-tunnel link alive. Every 60 s it checks that the public URL still resolves and answers; if not, it restarts
# cloudflared (over HTTP/2, because QUIC is blocked on some networks) and writes the NEW address to .secrets/public_url_app.txt.
# A quick tunnel's address is random and changes on every restart; for a permanent address use a named tunnel / ngrok static domain / Tailscale Funnel.
# Usage: scripts/tunnel_watchdog.sh   (run in the background; stop with kill)
cd "$(dirname "$0")/.."
URLF=.secrets/public_url_app.txt; LOG=${TMPDIR:-/tmp}/cf_app_watchdog.log; PORT=${PUBLIC_PORT:-8080}
caffeinate -i -w $$ &                       # no idle sleep while this runs (a sleeping Mac drops the tunnel)
start() {
  pkill -f "cloudflared tunnel --no-autoupdate --protocol http2 --url http://127.0.0.1:$PORT" 2>/dev/null
  pkill -f "cloudflared tunnel --no-autoupdate --url http://127.0.0.1:$PORT" 2>/dev/null; sleep 2
  : > "$LOG"; nohup cloudflared tunnel --no-autoupdate --protocol http2 --url "http://127.0.0.1:$PORT" > "$LOG" 2>&1 &
  for _ in $(seq 1 30); do U=$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' "$LOG" | head -1); [ -n "$U" ] && break; sleep 2; done
  [ -n "$U" ] && { echo "$U" > "$URLF"; echo "$(date '+%F %T') new public URL: $U"; return 0; }
  echo "$(date '+%F %T') could not get a tunnel ($(grep -o 'status [0-9]*' "$LOG" | head -1)); backing off 10 minutes (Cloudflare rate-limits quick tunnels)"; return 1
}
while true; do
  U=$(cat "$URLF" 2>/dev/null)
  CODE=$(curl -s -m 15 -o /dev/null -w '%{http_code}' "$U" 2>/dev/null)
  if [ -z "$U" ] || [ "$CODE" = "000" ] || [ "$CODE" -ge 500 ] 2>/dev/null; then echo "$(date '+%F %T') public link down (code ${CODE:-none}), restarting tunnel"; start || sleep 600; sleep 10; fi
  sleep 60
done
