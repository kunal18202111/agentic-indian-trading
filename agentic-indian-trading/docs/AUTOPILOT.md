# Autopilot: hands-free paper trading while you are in office calls (added 14 Dec 2026)

## Gaps found
| # | Gap | Effect | Fix |
|---|---|---|---|
| 1 | launchd 09:15 job lives in ~/Downloads; macOS blocks it (`Operation not permitted` in launchd.err) | The auto-start NEVER ran; every PAPER start in morning_start.log was manual | `scripts/install_autopilot.sh` refuses protected folders and prints the one `mv` to fix it |
| 2 | Start at 09:15 = at the open | Desk observation, caches, Ollama not warm at the bell | Start 08:40 |
| 3 | Backend crash -> nothing restarts it, and it boots in RESEARCH | Paper trading silently stops for the day | Watchdog every 5 min: restart + alert; restores PAPER only after its own restart, never over a kill switch, never above PAPER |
| 4 | Mac idle-sleeps | Everything stops mid-session | `caffeinate -i -s` until 15:45; optional `pmset` wake at 08:35 |
| 5 | TELEGRAM_BOT_TOKEN / CHAT_ID empty | Alerts only as Mac banners nobody sees | `scripts/telegram_setup.py` |
| 6 | No way to act from the phone | Could not stop or check the system during a call | Telegram commands: /status /positions /pnl /report /pause /flatten (owner chat only; can only reduce risk) |
| 7 | No end-of-day summary | You had to open the dashboard | 15:35 report to Telegram; 15:40 check that nothing is left open |
| 8 | Kill switch froze open paper option positions (their stop/target/15:10 square-off ran only in PAPER) | Options left unmanaged after a stop | Option exits now run in every mode; entries stay gated |
| 9 | Emergency stop with flatten closed equity only | Options book stayed open | Also flattens options; flatten no longer depends on the VIX feed when nothing is open |
| 10 | Holiday list empty | System "trades" on exchange holidays | `data/nse_holidays.txt` (2026-12-25 in; add 2027 when NSE publishes it) |
| 11 | Ollama not started by anything | AI analyst / news LLM offline after a reboot | Autopilot starts it and re-checks it |

## One-time setup (Mac)
1. Phone: Telegram -> @BotFather -> /newbot -> copy token -> send "hi" to your bot -> `python3 scripts/telegram_setup.py <TOKEN>`
2. Move the project out of Downloads and install (the installer prints the exact commands):
   `scripts/install_autopilot.sh`
3. Optional: `sudo pmset repeat wakeorpoweron MTWRF 08:35:00`. Keep the Mac on the charger, lid open.
4. Test: `scripts/autopilot.sh start` -> a Telegram "Autopilot ready" message. Log: `research/reports/autopilot.log`.

## What still needs you (not automatable here)
* LIVE trading stays locked: no strategy has passed validation, and live orders are refused from a Mac by design (VPS with a registered static IP needed).
* Data feed is Yahoo (unofficial, delayed). Angel One / Upstox keys are not set.
* Options agent service (OPTIONS_AGENT_ENABLED) needs GROWW_TOTP_SECRET + a Groww session; the paper options engine runs without it.
* Releasing a kill switch or raising the mode needs the dashboard + PIN (deliberately not possible from Telegram).

## Permanent dashboard address (Tailscale Funnel)
`https://kunals-macbook-air.tail7df38a.ts.net` serves the full UI + API behind the login in `.secrets/public_login.txt` (user `owner`). Funnel is set once with `tailscale funnel --bg 8080` and persists in the Tailscale app; autopilot starts the login-gated Caddy proxy on :8080. Works while the Mac is on and signed in to Tailscale. The old quick-tunnel scripts are no longer needed.
