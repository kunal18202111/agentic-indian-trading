# Gap analysis: unattended operation (09:15-15:30) and the path to live (14 Dec 2026)

## Done in this pass
| Area | Gap | Change |
|---|---|---|
| Assistant | Forgot everything between messages; "and banknifty?" failed | Remembers the last playbook; short follow-ups re-run it with the changed index/direction. The LLM now sees the last 4 turns |
| Assistant | Could not answer "is it running?", "why did the last trade lose?", "price/view of RELIANCE", "are we ready to go live?" | New read-only playbooks: system_check (flags stopped runner, simulated feed, stale cycle, broken audit chain), last_trade (with losing-streak note), stock_view, golive_readiness |
| Assistant | No way to stop trading from chat | "pause trading": same risk-reducing action as Telegram /pause (kill switch on, exits keep running). Resuming still needs dashboard + PIN. UI button asks for confirmation |
| Telegram | /status got no reply and nothing was logged | Every received update, command and reply is now logged (INFO) so the cause is visible |

## Still open, in priority order
1. **No strategy has a proven edge.** Paper results are 8 equity trades (PF 0.22) and 2 options trades. Going live in 10-15 days is not supported by evidence: the go-live gate (>= 40 trading days, >= 50 trades, lower CI of expectancy > 0) cannot pass in that time. The gate stays as is; I will not weaken it.
2. **Option P&L is model-priced** (Black-Scholes), not real bid/ask. Needs the Groww F&O chain (account + paid data plan) and recorded history (LIVE_CHECKLIST A/B).
3. **Data feed is Yahoo** (unofficial, 2 s late, BSE ~15 min). Live is refused while it is the source. Needs Angel/Upstox/Groww feed keys.
4. **Live execution path is untested against a real account** (Groww response shapes never observed). First step when you have keys: the read-only checks in LIVE_CHECKLIST A, no orders.
5. **Mac is a single point of failure** (sleep, lid, power, Wi-Fi). For live: Mumbai VPS with static IP (docs/DEPLOY_VPS.md). Autopilot watchdog covers crashes, not a dead machine.
6. **No dead-man alert from outside**: if the Mac itself dies nothing tells you. Add an external heartbeat monitor (e.g. a free uptime service pinging the tunnel URL) before live.
7. Assistant has no tool-calling LLM: it routes by patterns and falls back to a context-only model. A tool-calling model (Claude API) would handle open questions better; needs ANTHROPIC_API_KEY and a decision on sending account text to a cloud model.
8. Holiday list only has 2026; add 2027 when NSE publishes it.
