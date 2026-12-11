# Deploying to a Mumbai VPS (Step 6)

Live orders must never come from the Mac or the home connection. The code enforces what it can (`DEPLOY_ENV=vps`, non-desktop OS, public IP ==
the IP you registered); the rest is on you and I have not verified it with Groww.

## One-time
1. Region: AWS `ap-south-1` (Mumbai) or any Indian-region VPS. Attach a **static/Elastic IP**. Check Groww's CURRENT API terms for whether they
   require an IP allow-list and algo-ID tagging for API orders; register the IP if so. (Unverified by me.)
2. Hardening: SSH keys only, no password login, `ufw allow 22` from your IP only, backend bound to 127.0.0.1 (reach the dashboard through an
   SSH tunnel or Tailscale), `unattended-upgrades` on, `timedatectl set-ntp true`, TZ Asia/Kolkata.
3. User `trader`; repo in `/opt/agentic-indian-trading`; `python -m venv .venv && pip install -r backend/requirements.txt`.
4. Secrets only in `/etc/trading/env` (mode 600, owner trader): `GROWW_API_KEY`, `GROWW_TOTP_SECRET`, `OWNER_PIN`, `TELEGRAM_BOT_TOKEN`,
   `TELEGRAM_CHAT_ID`, optional `HEALTHCHECK_PING_URL`, `SESSION_MANAGER_ENABLED=true`. Never `OPTIONS_LIVE_ENABLED`.
5. `cp infrastructure/systemd/trading*.service infrastructure/systemd/tradingwatchdog.timer /etc/systemd/system/`
   `systemctl enable --now tradingapp eqrecorder tradingwatchdog.timer` (+ the opt* units if you run the options agent).
6. Backups: nightly `sqlite3 data/trading.db ".backup /var/backups/trading-$(date +%F).db"` + copy off the box; `data/` holds the audit chain.
7. Dead-man switch: create a check at healthchecks.io (or similar) with a 5-minute period; put its URL in `HEALTHCHECK_PING_URL`. The watchdog
   pings it only when healthy, so a dead VPS alerts you from outside.

## Daily 2FA
With `SESSION_MANAGER_ENABLED=true` and a TOTP secret, the app logs in at 08:45 IST on weekdays (max 3 attempts/day), probes the session every
minute and re-logs in after the daily token expiry (06:00 IST is an ASSUMPTION - check Groww). A failed probe or three failed logins ENGAGES THE
KILL SWITCH (no new entries; exits still run) and alerts. Without a TOTP secret the key needs a manual approval each morning: do it before 08:45.
Storing the TOTP secret on the server means whoever owns the box owns the 2FA - that is the trade-off for unattended login.

## Drills (do before any live order; record the date)
- `POST /api/kill` -> entries blocked, alert received. `POST /api/kill/release` -> mode stays RESEARCH.
- Stop `tradingapp` during market hours -> Telegram alert within ~2 min (watchdog) and, with the ping URL, an external alert.
- Wrong TOTP secret -> 3 failed logins, kill engaged, critical alert.
- `python backend/scripts/flatten.py` dry run.
- Reboot the VPS -> app returns, reconciles with the broker, nothing trades until the session is healthy.
