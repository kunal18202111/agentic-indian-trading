# Options agent runbook

Personal use only, one Groww account. **Research software. Nothing here is a profit guarantee; options can lose the entire premium and
the paper results below are not evidence of future profit.** The agent runs in PAPER unless every item in `LIVE_CHECKLIST.md` is green.

## Daily (09:00 - 09:20 IST)
1. Groww token: approve the API key / TOTP flow for the day (the key without a TOTP secret needs a manual approval every morning).
2. Update `data/research_inputs.json` (F&O ban list, ASM/GSM, results dates, macro dates). **If it is missing or older than 36 h the research
   gate blocks every entry** - that is intended. Nothing is scraped from NSE; you maintain the file.
3. `curl localhost:8000/api/optagent/status` - `health.ok` must be true, `halted` null, `risk_halt` null.
4. Check the recorder produced yesterday's data: `python scripts/record_chain.py --once` prints a quality report when run during the session.

## During the day
* Alerts arrive on Telegram/desktop. **CONFIRM TRADE?** carries a token: approve with
  `POST /api/optagent/confirm/<token>` (header `x-owner-pin`). It expires in 120 s and is bound to the exact legs/prices/lots.
* Multi-leg structures (spreads/condors) have NO exchange-side stop - this process is the only stop. If the agent or the machine dies with one
  open, flatten by hand (below).

## Emergency
| Situation | Action |
|---|---|
| Anything looks wrong | `python scripts/flatten.py` (dry run) then `python scripts/flatten.py --yes`. Works without the app. Then check the Groww app by hand. |
| App is up | `POST /api/optagent/flatten` (owner PIN) or engage the kill switch (blocks entries; exits still run) |
| `executor halted: position mismatch` | The ledger and Groww disagree. Look at the Groww positions first. Fix the cause, then `POST /api/optagent/reset-halt`. Never reset to "make it go away". |
| `risk_halt` (daily 2% / weekly 4% / drawdown 10%) | Trading is latched off. Review the trades. Reset needs the phrase `I HAVE REVIEWED THE HALT`. |
| Health alert "heartbeat stale" | `systemctl status optagent`; `journalctl -u optagent -n 200`. Restart is safe (state is reconciled on start). |
| Exit incomplete (CRITICAL alert) | Protection was re-armed on the remainder. Check the Groww order book; flatten if unsure. |

## Install on the VPS (Mumbai, e.g. AWS ap-south-1 with an Elastic IP)
1. Create user `trader`; clone the repo to `/opt/agentic-indian-trading`; `python -m venv .venv && pip install -r backend/requirements.txt`.
2. Secrets: `/etc/trading/env` (mode 600). **Never** in the repo or `.env` on a shared box. Needs `GROWW_API_KEY`, `GROWW_TOTP_SECRET` (or the
   API secret), `OWNER_PIN`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`. Keep `OPTIONS_LIVE_ENABLED` unset.
3. Copy `infrastructure/systemd/*` to `/etc/systemd/system/`; `systemctl enable --now optagent optrecorder opthealth.timer`.
4. Register the VPS static IP with Groww **if Groww requires an IP allow-list for API orders** - check Groww's current API terms; I have not
   verified their rule. The home/Mac IP must not be used for live orders.
5. Check whether Groww requires an algo ID / order tag for API orders under the current SEBI retail-algo framework. If so, add it before any live order.
6. Clock: `timedatectl set-ntp true` (quote-age checks depend on it).

## What the agent will NOT do
Raise its own limits or parameters, trade without research data, hold a naked short, retry an order whose state is unknown, average down,
trade after 2 consecutive losses in a day, or go live by itself.
