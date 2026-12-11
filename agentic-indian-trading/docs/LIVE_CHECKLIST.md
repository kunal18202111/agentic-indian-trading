# Live checklist (all must be true; the agent only REPORTS this, you flip the switches)

**Status today: NOT READY.** There is no recorded option history, no 8-week forward test, and the Groww F&O response shapes have never been
observed with a real account. No amount of code review replaces those.

## A. Verification with the real account (read-only, no orders)
- [ ] Groww API key approved; F&O segment active; paid data plan active
- [ ] `python scripts/groww_fno_check.py` prints a parsed option chain with Greeks, a margin number for MIS and for NRML (tells us if MIS works on options)
- [ ] `python scripts/record_chain.py --once` writes rows; `quality_report` ok for a full session
- [ ] STT / exchange / stamp rates in `optionsagent/costs.py` checked against a Groww contract note
- [ ] Price-band / circuit source identified (the risk gate rejects every LIVE order while the band is unknown)

## B. Evidence
- [ ] Recorded history >= 750 trading days and >= 2 regimes (validation gate) **or** you consciously accept a weaker bar in writing (I will not weaken it)
- [ ] `data/research/options_validation.json` shows `gate.passed = true` (lower CI of expectancy > 0 after 1.5x costs, DSR >= 0.95, PBO <= 0.5)
- [ ] Paper forward test >= 56 days and >= 50 trades, lower CI of expectancy > 0, measured slippage <= 1.25 x model
- [ ] No unresolved halts; reconciliation clean for 30 days

## C. Account / infrastructure
- [ ] Capital sized so ONE lot fits the 1% budget (NIFTY lot 65: roughly Rs 3.3 lakh on stop-loss risk, Rs 14 lakh on whole-premium risk)
- [ ] Mumbai VPS per `DEPLOY_VPS.md`: `DEPLOY_ENV=vps`, static IP registered with Groww if required, algo-ID tagging done if required
- [ ] Drills in `DEPLOY_VPS.md` done and dated (kill, app-down alert, bad-TOTP lockout, flatten dry run, reboot)
- [ ] Telegram alerts tested; health timer firing; `flatten.py` dry-run tested; kill switch tested
- [ ] First live order is ONE lot with per-order confirmation ON; the first real OCO is inspected in the Groww app

## D. The switches (you, not the agent)
`OPTIONS_LIVE_ENABLED=true` + platform mode LIVE_MONITORING via the dashboard (owner PIN + typed phrase + compliance attestations).
Scaling beyond one lot, relaxing any limit, or turning `autonomous` on is a manual config change and a new decision each time.
