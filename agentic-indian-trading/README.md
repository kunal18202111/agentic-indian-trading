# Agentic Indian Trading (NSE intraday, Zerodha Kite Connect)

> ## ⚠️ Disclaimer — read first
> This is a personal research and **paper-trading** project. It generates its own **BUY / SELL / WAIT recommendations** (Desk page, `/api/recommendations`, chat) from transparent rules, with entry, stop, targets and the reasons behind each. It is the system's opinion for its owner, built by an individual; it is **not a SEBI-registered investment adviser**, and the calls can be wrong.
> - **No edge is claimed or proven.** Paper results so far do not show a profitable strategy; past or simulated performance does not predict future results.
> - Option premiums in paper mode are **model prices** (Black-Scholes), not real quotes. The free Yahoo data feed is unofficial, about 1–2 s delayed, and unsuitable for real money.
> - Trading in equities and derivatives can lose more than you invest. If you enable live trading you do so entirely **at your own risk**; the authors accept no liability for any loss.
> - You are responsible for complying with SEBI/exchange rules, your broker's API terms and data-licensing terms.
> - Never expose the dashboard publicly with a weak login, and never commit `.env` or broker keys.
> - Licensed under the [MIT License](../LICENSE) — provided "as is", without warranty.


A personal multi-agent platform that researches NSE stocks, generates deterministic intraday signals, sizes and
risk-checks trades, simulates them (paper) and, only after a hard gate, can place live orders through Zerodha.

**It always boots in RESEARCH mode. Live autonomous trading is disabled until you complete every item in the live gate.**
Nothing here guarantees profit. See "Current validation status" below before trusting any signal with money.

> Latest audit and upgrade (real-time Upstox feed, local AI analyst, paper-trial report): see `docs/AUDIT_AND_UPGRADE_2026-12-12.md`.

## Architecture
```
Market Intelligence ─┐
Stock Scanner ───────┤                      ┌─ Risk Manager (deterministic, no LLM, veto)
Technical Analysis ──┼─► Quant Strategies ─►│
News & Sentiment ────┘   Decision (ranks)   └─► Execution (mode gate → kill switch → idempotency → broker)
                                                        └─► Portfolio Mgr (stops, trailing, square-off, reconcile) ─► Journal/Performance
```
* Orchestration: LangGraph (`backend/app/workflows/trading_graph.py`). Agents analyse and propose; they cannot change mode or override risk.
* LLM (optional, `ANTHROPIC_API_KEY`) only writes trade explanations. Every decision is rule-based and backtestable.
* Strategies (5-minute bars, long-only): Opening Range Breakout, VWAP Momentum, EMA Trend Pullback (`strategies/library.py`).
* Exits are shared between live and backtest (`portfolio/exit_rules.py`): stop, target, breakeven/ATR trailing, momentum reversal, abnormal volatility, square-off at 15:10 (the system never relies on broker auto square-off).
* Data: broker feed in live modes; Angel One SmartAPI (free exchange feed, data only) for research/paper/dashboard. Every screen labels its data source; replay data is labelled SIMULATED.

## Modes
| Mode | Orders | Data | Needs |
|---|---|---|---|
| RESEARCH | none | any | nothing (default at every boot) |
| PAPER | simulated `PaperBroker` | live/delayed | owner PIN |
| LIVE_MONITORING | none, reads your real Zerodha account | Zerodha | PIN + Zerodha login |
| LIVE_AUTONOMOUS | **real orders** | Zerodha | PIN + typed phrase + the whole live gate |

Live gate (`GET /api/live-gate`): kill switch clear · owner attestations (Zerodha API access, static IP registered and matching your current IP, current algo requirements checked, hosting risk accepted, personal use) · Zerodha session authenticated · risk-engine known-answer self-test · order-reconciliation self-test · paper validation (default ≥30 trades over ≥10 days, profit factor ≥1.1, net > 0) · every enabled strategy passed the backtest gate AND you approved it.
Only the API (behind the PIN) can change the mode. The emergency stop never needs the PIN; downgrades never need it.

## Install and run (macOS/Linux)
Requirements: Python 3.12 (`uv` recommended), Node 20+.
```bash
cd agentic-indian-trading
python3 scripts/setup.py          # venv, deps, .env (random OWNER_PIN), DB migrations
$EDITOR .env                      # add KITE_API_KEY / KITE_API_SECRET when you have them
make test                         # full backend test suite
make backend                      # API on http://127.0.0.1:8000  (docs at /docs)
make frontend                     # dashboard on http://127.0.0.1:3000   (or: cd frontend && npm run build && npm start)
```
Docker (Postgres + Redis + Prometheus + Grafana + nightly backup): `make up` (needs Docker running; binds to localhost).
Without Docker the app uses SQLite (`data/trading.db`) and an in-memory/file kill switch.

Dashboard → Settings → enter the `OWNER_PIN` from `.env` to change settings/modes.

## Zerodha setup (official login only)
1. Create a Kite Connect app at https://developers.kite.trade ; set the redirect URL to `http://127.0.0.1:8000/api/broker/zerodha/callback`.
2. Put the key/secret in `.env`. Restart the backend.
3. Dashboard → Broker & Live Gate → "Log in to Zerodha". You sign in on Zerodha's page; the token is stored at `.secrets/kite_token.json` (0600) and expires ~06:00 IST, so repeat each trading day. There is no automated/headless login and none should be added.
4. Historical candles on Kite are a paid add-on; without it live candle fetches fail and the system returns NO_TRADE.
5. **Regulatory:** check Zerodha's and the exchange's *current* retail algo requirements (static IP registration, algo registration/tagging, order-rate thresholds) yourself. The app records your attestations and compares your public IP to the one you registered, but it cannot know the rules for you. `Broker & Live Gate` lists each item.

## Backtesting and validation
```bash
make backtest        # 5-minute feed data, costs + slippage, walk-forward windows, random baseline, 2x slippage stress
```
A strategy is "validated" only if it has ≥30 trades, PF ≥1.2, positive expectancy, a profitable out-of-sample window, ≥2 of 3 profitable windows, drawdown within limit, beats a random-entry baseline using the same exits and costs, and survives 2× slippage. Results are saved to the DB and shown on the Strategies page. Approving for live is a separate owner action and is revoked automatically if re-validation fails.
Caveats: today's liquid universe (survivorship bias) and ~60 days of history (one market regime).

## Current validation status (run on real data, 20 liquid NSE names, 9 Sep to 7 Dec 2026, capital ₹50,000)
See `research/reports/backtest_latest.txt` (regenerate with `make backtest`). The first full run rejected all three strategies (net-negative after costs; NIFTY buy-and-hold was +9.9% over the same window). **No strategy is validated, so live autonomous trading is correctly locked.** Treat the platform as a research and paper-trading tool until a strategy passes.

## Configuration
All capital/risk numbers live in `TradingConfig` (`backend/app/config.py`), stored in the DB, edited from the dashboard. Hard ceilings in code: capital ≤ ₹1,00,000, risk ≤1%/trade, deployment ≤50%, ≤5 positions, ≤10 orders/min; leverage and overnight positions cannot be enabled. Defaults: capital ₹50,000, 0.5% risk/trade, 1% daily loss, 2% weekly, 8% drawdown, 2 positions.

## Safety properties (all covered by tests)
Mode gate, kill switch, risk approval and idempotency checked before any order · uncertain order outcomes are never retried (new trading pauses until the order book proves the state) · partial fills cancel the remainder · broker-side stop fills are booked once (no double sell) · positions persist across restarts and are reconciled with the broker (mismatch halts entries) · quotes older than 20 s and unknown circuit limits (live) are rejected · hash-chained audit log · secrets only from env, redacted in logs.

## Layout
`backend/app/{agents,api,brokers(zerodha),market_data,strategies,risk,backtesting,portfolio,trading,compliance,workflows,notifications,monitoring,database}` · `frontend/` (Next.js, 12 pages) · `infrastructure/` · `scripts/` · `research/`.
Tests: `backend/tests` (unit, integration with a mocked Kite SDK, replay-driven end-to-end cycles, API, WebSocket).

## Known limits
* Zerodha integration is tested against a mocked SDK only; it has not run against a real account. Do a 1-share live test with live gate and per-day supervision before any scale.
* News comes from Google News RSS and keyword rules (reputable sources are "verified", others are treated as rumours and ignored). Exchange announcement feeds are not integrated.
* Fundamental analysis, F&O, multi-timeframe (1m/15m/30m/1h/weekly) and sector-exposure data beyond a static sector map are not implemented yet.
* Personal use only; providing signals to others requires SEBI registration.
