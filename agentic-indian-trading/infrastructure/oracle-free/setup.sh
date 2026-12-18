#!/bin/bash
# One-time setup of the FREE always-on paper-trading host (Oracle Cloud "Always Free" VM, Mumbai, Ubuntu 22.04/24.04, ARM or x86).
# Run as the default user (ubuntu) on the VM:   bash setup.sh
# PAPER ONLY: nothing here enables live trading. No paid service is used. Secrets are NOT in git: copy your .env across (see README.md).
set -euo pipefail
REPO="${REPO:-https://github.com/kunal18202111/agentic-indian-trading.git}"
DIR="$HOME/agentic-indian-trading"
sudo timedatectl set-timezone Asia/Kolkata
sudo apt-get update -y && sudo apt-get install -y git curl python3 python3-venv python3-pip build-essential
[ -d "$DIR/.git" ] || git clone "$REPO" "$DIR"
cd "$DIR" && git pull --ff-only
python3 -m venv .venv && .venv/bin/pip install --upgrade pip && .venv/bin/pip install -r backend/requirements.txt
# Node only for the dashboard (optional; the trading engine does not need it)
if ! command -v node >/dev/null; then curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash - && sudo apt-get install -y nodejs; fi
(cd frontend && npm ci && npx next build) || echo "dashboard build skipped (trading is unaffected)"
mkdir -p research/reports .secrets data
# systemd timers replace the Mac's launchd jobs: start 08:40, watchdog every 5 min, end-of-day check 15:40 (Mon-Fri; holidays are skipped by autopilot.sh)
for job in start:"Mon..Fri 08:40" watchdog:"*:0/5" eod:"Mon..Fri 15:40"; do
  name="${job%%:*}"; when="${job#*:}"
  sudo tee /etc/systemd/system/ait-$name.service >/dev/null <<UNIT
[Unit]
Description=Trading autopilot $name
[Service]
Type=oneshot
User=$USER
Environment=TZ=Asia/Kolkata
ExecStart=/bin/bash $DIR/scripts/autopilot.sh $name
UNIT
  sudo tee /etc/systemd/system/ait-$name.timer >/dev/null <<UNIT
[Unit]
Description=Trading autopilot $name timer
[Timer]
OnCalendar=$when Asia/Kolkata
Persistent=true
[Install]
WantedBy=timers.target
UNIT
done
sudo systemctl daemon-reload
sudo systemctl enable --now ait-start.timer ait-watchdog.timer ait-eod.timer
# the whole VM may reboot: bring the backend up on boot too
sudo tee /etc/systemd/system/ait-boot.service >/dev/null <<UNIT
[Unit]
Description=Trading autopilot after boot
After=network-online.target
[Service]
Type=oneshot
User=$USER
ExecStart=/bin/bash $DIR/scripts/autopilot.sh watchdog
[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl enable ait-boot.service
echo "Done. Next: copy .env and state from the Mac (README.md step 4), then:  sudo systemctl start ait-start.service"
