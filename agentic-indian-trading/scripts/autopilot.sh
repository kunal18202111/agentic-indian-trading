#!/bin/bash
# Hands-free trading day on the Mac (PAPER only - this script can never enable live trading).
#   autopilot.sh start     ~08:40 weekdays: Ollama + backend + dashboard up, Mac kept awake to 15:45, PAPER mode (if kill switch clear)
#   autopilot.sh watchdog  every 5 min (launchd): backend/Ollama dead -> restart + phone alert; restores PAPER only after ITS OWN restart
#   autopilot.sh eod       ~15:40: checks nothing is left open, alerts if the backend missed the end-of-day report
# Alerts go to Telegram directly with curl, so they still arrive when the backend itself is down.
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:$PATH"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 1
mkdir -p research/reports
LOG=research/reports/autopilot.log
API=http://127.0.0.1:8000
CMD="${1:-start}"
log() { echo "$(date '+%F %T') [$CMD] $*" >> "$LOG"; }
envv() { grep -E "^$1=" .env 2>/dev/null | tail -1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"; }
TG_TOKEN=$(envv TELEGRAM_BOT_TOKEN); TG_CHAT=$(envv TELEGRAM_CHAT_ID); PIN=$(envv OWNER_PIN)
tg() {   # tg "text" : phone alert (silently skipped if Telegram is not configured)
  log "ALERT: $1"
  [ -n "$TG_TOKEN" ] && [ -n "$TG_CHAT" ] && curl -s -m 10 "https://api.telegram.org/bot$TG_TOKEN/sendMessage" \
    --data-urlencode "chat_id=$TG_CHAT" --data-urlencode "text=$1" >/dev/null 2>&1
  osascript -e "display notification \"${1//\"/\'}\" with title \"Trading autopilot\"" >/dev/null 2>&1
  return 0
}
detach() {   # run "$@" in its own session: launchd kills a job's process group when the job's script exits
  nohup "$ROOT/.venv/bin/python" -c 'import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])' "$@"
}
hhmm() { date +%H%M | sed 's/^0*//'; }
trading_day() {
  [ "$(date +%u)" -le 5 ] || return 1
  grep -qx "$(date +%F)" data/nse_holidays.txt 2>/dev/null && return 1
  return 0
}
hc() { local u; u=$(envv HEALTHCHECK_URL); [ -n "$u" ] && curl -s -m 10 -o /dev/null "$u"; return 0; }   # free dead-man ping (healthchecks.io): silence for 10 min = alert
healthy() { curl -s -m 5 "$API/api/health" >/dev/null; }
jfield() { python3 -c "import sys,json; d=json.load(sys.stdin); print(eval(sys.argv[1]))" "$1" 2>/dev/null; }
start_backend() {
  log "starting backend"
  ( ulimit -n 65536 2>/dev/null || ulimit -n 10240 2>/dev/null; cd backend && detach "$ROOT/.venv/bin/python" -m uvicorn app.main:app --host 127.0.0.1 --port 8000 >> "$ROOT/research/reports/backend.log" 2>&1 & )   # python -m: survives moving the folder
  for _ in $(seq 1 45); do healthy && return 0; sleep 2; done
  return 1
}
start_frontend() {
  curl -s -m 3 -o /dev/null http://127.0.0.1:3000 && return 0
  log "starting dashboard"
  ( cd frontend && detach npx next start -p 3000 >> "$ROOT/research/reports/frontend.log" 2>&1 & )
}
ensure_proxy() {   # login-gated reverse proxy on :8080; Tailscale Funnel (permanent https address) forwards to it. Funnel itself persists in tailscaled.
  curl -s -m 3 -o /dev/null http://127.0.0.1:8080 && return 0
  [ -f .secrets/public_login.txt ] && command -v caddy >/dev/null || return 0
  log "starting login-gated proxy"
  local pw; pw=$(grep ^password= .secrets/public_login.txt | cut -d= -f2-)
  ( export PUBLIC_USER=owner PUBLIC_HASH="$(caddy hash-password --plaintext "$pw")"; detach "$(command -v caddy)" run --config infrastructure/public/Caddyfile >> "$ROOT/research/reports/caddy.log" 2>&1 & )
}
ensure_ollama() {
  [ "$(envv LLM_PROVIDER)" = "openai_compat" ] || return 0
  case "$(envv LLM_BASE_URL)" in *127.0.0.1:11434*|*localhost:11434*) ;; *) return 0;; esac
  curl -s -m 3 http://127.0.0.1:11434/api/tags >/dev/null && return 0
  log "starting Ollama"
  if [ -d /Applications/Ollama.app ]; then open -g -a Ollama; else detach ollama serve >> research/reports/ollama.log 2>&1 & fi
  for _ in $(seq 1 20); do curl -s -m 3 http://127.0.0.1:11434/api/tags >/dev/null && return 0; sleep 2; done
  tg "Ollama did not start - AI analyst/news LLM offline (rules still run)."; return 1
}
keep_awake() {   # no idle/system sleep until 15:45 (macOS only: a Linux server never sleeps)
  command -v caffeinate >/dev/null || return 0
  # no idle/system sleep until 15:45 (needs the charger for -s; closing the lid still sleeps the Mac)
  pgrep -f "caffeinate -i -s -t" >/dev/null && return 0
  local end secs; end=$(date -j -f "%H:%M" "15:45" +%s 2>/dev/null || date -d "15:45" +%s); secs=$(( end - $(date +%s) ))
  [ "$secs" -gt 60 ] && detach caffeinate -i -s -t "$secs" >/dev/null 2>&1 &
}
paper_if_clear() {   # never overrides a kill switch; never goes above PAPER
  local st ks mode
  st=$(curl -s -m 10 "$API/api/status")
  ks=$(echo "$st" | jfield 'bool(d.get("kill_switch"))'); mode=$(echo "$st" | jfield 'd.get("mode")')
  if [ "$ks" = "True" ]; then tg "Kill switch is ON - staying in RESEARCH. Release it from the dashboard if you want paper trading today."; return 1; fi
  [ "$mode" = "PAPER" ] && return 0
  [ "$mode" = "RESEARCH" ] || return 0          # LIVE_* modes are never touched by this script
  curl -s -m 20 -X POST -H "X-Owner-Pin: $PIN" -H 'Content-Type: application/json' -d '{"mode":"PAPER","confirm":""}' "$API/api/mode" >> "$LOG" 2>&1
  echo >> "$LOG"
}

case "$CMD" in
start)
  trading_day || { log "not a trading day"; exit 0; }
  log "=== autopilot start ==="
  keep_awake
  ensure_ollama
  healthy || start_backend || { tg "AUTOPILOT: backend did not start. Nothing is trading today. See research/reports/backend.log"; exit 1; }
  start_frontend; ensure_proxy
  paper_if_clear
  date +%F > research/reports/.autopilot_day
  st=$(curl -s -m 10 "$API/api/status")
  tg "Autopilot ready: mode $(echo "$st" | jfield 'd.get("mode")'), feed $(echo "$st" | jfield 'd.get("data_source")'). Reply /help for commands."
  ;;
watchdog)
  if [ -f research/reports/.restart_backend ]; then          # requested restart (e.g. after a code update): any day, any time
    rm -f research/reports/.restart_backend
    log "restart requested"
    pkill -f "uvicorn app.main:app" 2>/dev/null; sleep 4
    if start_backend; then
      t=$(hhmm); trading_day && [ "$t" -ge 840 ] && [ "$t" -lt 1505 ] && paper_if_clear
      tg "Backend restarted with the latest code at $(date +%H:%M). Mode: $(curl -s -m 5 "$API/api/status" | jfield 'd.get("mode")'). Send /status to test."
    else
      tg "Requested backend restart FAILED - see research/reports/backend.log"
    fi
    exit 0
  fi
  trading_day || exit 0
  t=$(hhmm); { [ "$t" -ge 845 ] && [ "$t" -le 1535 ]; } || exit 0
  if [ "$(cat research/reports/.autopilot_day 2>/dev/null)" != "$(date +%F)" ]; then     # the 08:40 start was missed (Mac asleep/off)
    log "morning start was missed - running it now"; exec "$0" start
  fi
  keep_awake
  ensure_ollama >/dev/null; ensure_proxy
  if ! healthy; then
    sleep 20; healthy && exit 0                                                           # ride out a slow response
    tg "Backend DOWN at $(date +%H:%M) - restarting it. Open positions are not being watched until it is back."
    pkill -f "uvicorn app.main:app" 2>/dev/null; sleep 3
    if start_backend; then
      [ "$t" -lt 1505 ] && paper_if_clear
      tg "Backend back up at $(date +%H:%M); positions reloaded from the database. Mode: $(curl -s -m 5 "$API/api/status" | jfield 'd.get("mode")')"
    else
      tg "Backend restart FAILED. Nothing is managing positions - check the broker app / dashboard."
    fi
  fi
  healthy && hc
  ;;
eod)
  trading_day || exit 0
  if ! healthy; then tg "End of day: backend is DOWN - check that nothing is left open."; exit 0; fi
  st=$(curl -s -m 10 "$API/api/status")
  n=$(echo "$st" | jfield 'd.get("open_positions", 0)')
  [ "${n:-0}" != "0" ] && tg "End of day: $n equity position(s) still open after the session. Check the dashboard."
  sent=$(curl -s -m 5 "$API/api/telegram" | jfield 'd.get("eod_sent")')
  [ "$sent" = "$(date +%F)" ] || tg "End of day: $(echo "$st" | jfield '"mode %s, equity today Rs %+.0f" % (d.get("mode"), d.get("today_pnl", 0))')"
  log "eod done"
  ;;
*) echo "usage: $0 start|watchdog|eod"; exit 2;;
esac
