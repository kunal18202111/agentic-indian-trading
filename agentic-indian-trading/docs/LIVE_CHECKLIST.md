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

## E. Staged go-live (Step 7) - `GET /api/golive` shows the evidence; promotion is `POST /api/golive/promote` (owner PIN + typed phrase)
1. **PAPER** (default): >= 56 calendar days / 40 trading days, >= 50 trades, lower 95% CI of expectancy > 0 (R), >= 20 measured fills with entry slippage <= 1.25x the model. -> phrase `PROMOTE TO LIVE 1 SHARE`
2. **LIVE_1SHARE**: every live order is capped at 1 share by the risk engine (also the default whenever a live stage is unknown). Needs >= 15 live days, >= 20 live trades, slippage <= 1.25x model, net not worse than -1% of capital, no incident. -> phrase `PROMOTE TO LIVE SMALL`
3. **LIVE_SMALL**: cap = `golive_small_qty_cap` (default 5). Raising it, loosening any limit or enabling autonomy is a manual config edit and a new decision.
Automatic demotion by one stage: reconciliation mismatch, startup-reconcile issues, loss-limit halt, or live slippage > 1.5x model. Nothing promotes automatically.
Limitations: only ENTRY slippage is compared (exit slippage is not); the paper broker fills at modelled prices, so paper slippage mostly validates the plumbing - the real comparison starts at stage 2.
