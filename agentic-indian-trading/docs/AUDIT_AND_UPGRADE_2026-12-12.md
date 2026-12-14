# Audit and upgrade, 12 Dec 2026

Scope: the whole `stock_agent` folder (backend, frontend, scripts, research reports, logs, data, config).
Result: real-time data layer, a local AI analyst, a paper-trial report, and 6 bug fixes. Test suite: 339 passed (was 322 passed, 4 failed).

## 1. What was wrong (found in code and logs)

| # | Problem | Evidence | Status |
|---|---------|----------|--------|
| 1 | **Market data 10-15 min late.** `.env` has a Groww key but no paid data plan, so every Groww call returns `Access forbidden`. No Upstox/Angel token was set, so the rotation page fell back to Yahoo Finance (unofficial, ~15 min delayed). | `research/reports/backend.log`: hundreds of `GrowwAPIException: Access forbidden`, then `yfinance` | **Fixed**: Upstox real-time WebSocket feed (free) + REST fallback. Needs your token (section 3). |
| 2 | Upstox adapter only called the *historical* candle endpoint, which has completed sessions only. During market hours every strategy would have seen yesterday's last bar and been rejected as "stale bars". | `market_data/upstox_live.py` | **Fixed**: today's bars come from the intraday endpoint and are merged; history cached for 4 h. |
| 3 | **LLM not really used.** `mistral:7b-instruct` with a 12 s timeout, only asked to write 2 sentences for the journal. No reasoning about trades. | `.env`, `agents/llm.py` | **Fixed**: AI analyst agent (section 2). |
| 4 | Endpoints crashed with HTTP 500 on NaN values. | 9 x `Out of range float values are not JSON compliant: nan` in backend.log | **Fixed**: NaN-safe JSON for all endpoints and the WebSocket. |
| 5 | Daily-bar cache refused to fetch for 15 min after a reboot (treated "never failed" as "failed at time 0"). | 4 failing tests in `test_daily_cache.py` | **Fixed**. |
| 6 | ZOMATO was renamed ETERNAL; every fetch for it failed. | backend.log | **Fixed** in `universe/universe.txt`. LTIM also 404s on Yahoo; check the symbol on NSE. |
| 7 | Morning auto-start never runs: `morning_start.sh: Operation not permitted`. macOS blocks background jobs from reading `~/Downloads`. | `research/reports/launchd.err` | **You**: move the project out of Downloads (e.g. `~/trading/stock_agent`) and update the path in the launchd plist, or give `/bin/bash` Full Disk Access. |
| 8 | Saved config had `paper_min_days = 10`. | `data/trading.db` settings | **Fixed**: hard floor of 20 trading days and 30 trades in the go-live gate, whatever the stored config says. |
| 9 | The Upstox Python SDK's WebSocket client turns off TLS certificate checks (`CERT_NONE`). | `upstox_client/feeder/market_data_feeder_v3.py` | **Avoided**: our own client with normal TLS; the SDK is used only to decode protobuf. |
| 10 | Paper mode accepts quotes up to 90 s old (live: 20 s), so paper fills are kinder than live. | `paper_quote_stale_secs` | **You**, after the stream works: set it to 10 so paper behaves like live. |
| 11 | **No strategy has an edge.** Own backtest rejects all three: ORB PF 0.38, VWAP momentum 0.41, EMA pullback 0.01, all net negative after costs, while NIFTY buy-and-hold was +9.9% over the same window. Paper so far: 8 trades, net -Rs 435. | `research/reports/backtest_latest.txt`, trades table | **Open.** The biggest gap. An LLM cannot create an edge; it can only filter trades. |
| 12 | Tests read the real `.env` (LLM settings leak into tests). | `Settings()` in `tests/test_workflow.py` | Open (harmless; tests still pass offline). |
| 13 | Docs disagree: README says Zerodha is primary, config says Groww; default capital 50,000 vs ARCHITECTURE 2,00,000. | README, config.py | Open (cosmetic). |
| 14 | Live orders: SEBI's retail algo framework needs orders from a registered static IP. A home connection does not qualify. | ARCHITECTURE §7, `docs/DEPLOY_VPS.md` | Open, before going live. |

## 2. What was added

**Real-time data** (`market_data/upstox_stream.py`, `upstox_live.py`, `factory.py`)
- Upstox Market Data Feed V3 WebSocket, free with the read-only Analytics Token (cannot place orders). Prices arrive about 1 s old instead of 10-15 min.
- Reads prefer a tick no older than 5 s; otherwise REST; otherwise "unavailable". Never Yahoo for trading.
- Automatic reconnect with backoff. The header shows `real-time stream · N symbols` when healthy.

**AI analyst** (`agents/llm_analyst.py`, wired into `DecisionAgent` and `RiskAgent`)
- A local open-source reasoning model reviews the top 2 rule proposals each 5-minute cycle and answers in strict JSON: APPROVE / REDUCE / REJECT, confidence, reasons for/against, risk flags.
- It can only block or shrink a trade, never create or enlarge one. The RiskEngine still has the final say.
- Modes: `off`, `shadow` (default: recorded, no effect), `gate` (REJECT or low confidence blocks; REDUCE shrinks size).
- Model down or slow: `llm_fail_mode = rules` (trade on rules) or `block`. Hard time budget per cycle (75 s) so stop monitoring is never held up for long.
- Quotes are re-read after the review, so a slow model cannot cause a fill at an old price.
- Every review is stored with exactly what the model saw (`llm_reviews` table).

**Paper trial** (`compliance/paper_trial.py`, `GET /api/paper-trial`, dashboard page "AI Analyst & Paper Trial")
- Progress vs target (25 trading days, 50 trades), net P&L after charges, PF, win rate, expectancy, drawdown, and the 95% confidence bound of the edge.
- AI value: paper trades grouped by the AI's verdict, with "net P&L if the AI gate had been on". Switch to `gate` only if the trades it would block are losers.

## 3. Your setup steps (about 15 minutes)

1. **Upstox token (free):** open a free Upstox account if you do not have one, then Upstox Developer Apps -> Analytics tab -> Generate Token. Paste it into `.env` as `UPSTOX_ACCESS_TOKEN=...`.
2. **Ollama + model:** install from ollama.com, then by your Mac's RAM:
   - 16-24 GB: `ollama pull gpt-oss:20b` (already set in `.env`)
   - 32 GB or more: `ollama pull qwen3.6:35b-a3b` and set `LLM_OSS_MODEL=qwen3.6:35b-a3b` (stronger reasoning)
3. `.venv/bin/pip install -r backend/requirements.txt` (adds the Upstox decoder and websocket-client).
4. `.venv/bin/python backend/scripts/check_setup.py`: run it during market hours; it must end with `RESULT: ready`.
5. Restart backend + frontend, set PAPER mode, open "AI Analyst & Paper Trial" and press "Test the model now".
6. Run 10-15 trading days in `shadow`, read the AI comparison, then decide on `gate`.

## 4. Honest go-live view

Passing 20-30 days of paper is necessary but not enough. With the current strategies (all net-negative in the backtest) a live account would most likely lose money, with or without the AI. Improving or replacing the strategies (the swing and rotation research under `research/` is the better starting point than 5-minute intraday) matters more than any model choice. Keep live trading locked until a strategy passes its backtest gate *and* the paper trial.
