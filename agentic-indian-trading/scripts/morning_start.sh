#!/bin/bash
# Weekday 09:15: make sure the backend is running, then put it in PAPER mode (never LIVE: live needs a human).
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 1
mkdir -p research/reports
LOG=research/reports/morning_start.log
echo "== $(date) ==" >> "$LOG"
if ! curl -s -m 3 localhost:8000/api/health >/dev/null; then
  source .venv/bin/activate
  (cd backend && nohup uvicorn app.main:app --host 127.0.0.1 --port 8000 >> "$ROOT/research/reports/backend.log" 2>&1 &)
fi
if ! curl -s -m 3 -o /dev/null localhost:3000; then
  (cd frontend && nohup npx next start -p 3000 >> "$ROOT/research/reports/frontend.log" 2>&1 &)
fi
for i in $(seq 1 30); do curl -s -m 3 localhost:8000/api/health >/dev/null && break; sleep 2; done
PIN=$(grep '^OWNER_PIN=' .env | cut -d= -f2-)
curl -s -m 20 -X POST -H "X-Owner-Pin: $PIN" -H 'Content-Type: application/json' \
  -d '{"mode":"PAPER","confirm":""}' localhost:8000/api/mode >> "$LOG" 2>&1
echo >> "$LOG"
open http://localhost:3000 2>/dev/null
