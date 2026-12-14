#!/usr/bin/env bash
# Starts the login-gated reverse proxy and two free Cloudflare quick tunnels (app + Grafana). URLs change every run.
# Needs: brew install cloudflared caddy; backend on :8000, frontend on :3000, monitoring stack on :3001; .secrets/public_login.txt
set -euo pipefail
cd "$(dirname "$0")/../.."
PW=$(grep ^password= .secrets/public_login.txt | cut -d= -f2-)
export PUBLIC_USER=owner PUBLIC_HASH="$(caddy hash-password --plaintext "$PW")"
pkill -f "caddy run" 2>/dev/null || true; pkill -f "cloudflared tunnel" 2>/dev/null || true
nohup caddy run --config infrastructure/public/Caddyfile > research/reports/caddy.log 2>&1 &
nohup cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8080 > research/reports/tunnel_app.log 2>&1 &
nohup cloudflared tunnel --no-autoupdate --url http://127.0.0.1:3001 > research/reports/tunnel_grafana.log 2>&1 &
for _ in $(seq 1 30); do
  A=$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' research/reports/tunnel_app.log | head -1 || true)
  G=$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' research/reports/tunnel_grafana.log | head -1 || true)
  [ -n "$A" ] && [ -n "$G" ] && break; sleep 2
done
echo "App: $A   (login: user 'owner', password in .secrets/public_login.txt)"; echo "Grafana: $G"
