# Free always-on paper-trading host (no Mac needed)

Cost: Rs 0. Oracle Cloud *Always Free* VM in the Mumbai region (a card is needed only to verify the account; Always Free resources are not charged).
This keeps the **paper** system running every trading day even when the Mac is off. Live trading stays locked; nothing here changes that.

## Steps
1. Create an Oracle Cloud account (home region **India West - Mumbai**). Create a VM: image Ubuntu, shape `VM.Standard.A1.Flex` (1-2 OCPU, 6-12 GB, Always Free) or `VM.Standard.E2.1.Micro`. Save the SSH key. Do NOT open any inbound port except SSH (22).
2. `ssh ubuntu@<ip>` then `bash <(curl -fsSL https://raw.githubusercontent.com/kunal18202111/agentic-indian-trading/main/infrastructure/oracle-free/setup.sh)`  (or clone the repo and run it).
3. In `.env` on the VM set `LLM_PROVIDER=` empty / not `openai_compat` (the local Ollama model does not exist there; the rule engine and hand review run without it).
4. Copy secrets and state from the Mac (never via git):
   `rsync -av .env .secrets trading.db data research/reports/.autopilot_day ubuntu@<ip>:agentic-indian-trading/`
   and the options book: the file named `options_state.json` under `data/` (check `ls data`).  **Stop the Mac's backend first** so two engines never trade the same book.
5. `sudo systemctl start ait-start.service` and send `/status` to the Telegram bot. From then on timers start it at 08:40, watch it every 5 minutes, and check at 15:40.
6. Dashboard (optional, free): install Tailscale on the VM and your phone; open `http://<tailscale-ip>:3000`.

## Free alerting when the whole VM is down
Create a free healthchecks.io check (period 10 min), then add to `.env`:  `HEALTHCHECK_URL=https://hc-ping.com/<uuid>` (the watchdog pings it).

## Known limits (free tier)
* Yahoo data comes from the cloud IP: usually fine, but it can throttle. The replay and the dashboard show a stale-data warning; going live needs a real feed.
* One VM = one point of failure; the Mac can be the cold standby (never run both).
