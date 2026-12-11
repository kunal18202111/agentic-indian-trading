# Multi-Agent Trading Platform for India: Architecture (Phase 1)

Status: design only. Default mode is RESEARCH, then PAPER. Live trading stays off until the Section 8 gates pass.
Facts about brokers, data vendors, fees and SEBI rules change often. Items marked **[verify]** must be re-checked against the vendor or regulator before you rely on them.

## 0. Design principles

1. **Rules decide, LLMs explain and read text.** Entries, exits, sizing and risk are deterministic code that can be backtested. LLMs are used only where text is the input (news, filings, announcements) and to write the trade report. This is already how `signals.py` works, and it is the right call: an LLM-only trading decision cannot be backtested or audited.
2. **The Risk Manager is a hard-coded gate, not an agent that can be talked out of a veto.** It can be an LLM-free service. An LLM may write its rejection explanation, never its decision.
3. **Fail closed.** Stale price, unhealthy broker, missing stop-loss, data gap or any unhandled exception means no order.
4. **Every decision is reproducible.** Each signal stores its input snapshot, code version, agent outputs and evidence, so it can be replayed.
5. **NO TRADE is a valid and common output.**
6. **Honest expectations.** No design here guarantees profit. Most retail algo strategies lose after costs. The backtest and paper gates exist to catch that before real money does.

## 1. System architecture

```mermaid
flowchart TB
  subgraph Ingest[Ingestion services]
    MD[Market data<br/>ticks + candles] --> TS[(TimescaleDB / Postgres)]
    NW[News + filings<br/>NSE/BSE/SEBI/RBI + licensed feeds] --> TS
    FD[Fundamentals<br/>filings + vendor] --> TS
    MC[Macro / global<br/>GIFT, USDINR, crude, VIX, FII/DII] --> TS
  end
  TS --> R[(Redis: live state, locks, queues)]

  subgraph Graph[LangGraph supervisor]
    A1[1 Market Intelligence] --> SUP
    A2[2 News Research] --> SUP
    A3[3 Technical] --> SUP
    A4[4 Fundamental] --> SUP
    A5[5 Sentiment] --> SUP
    SUP[10 Chief Supervisor<br/>conflict resolution] --> A6[6 Quant Strategy]
    A6 --> A7{7 Risk Manager<br/>veto, no LLM}
    A7 -- rejected --> LOG
    A7 -- approved --> GATE{Mode gate<br/>RESEARCH / PAPER / LIVE}
    GATE -- RESEARCH --> LOG
    GATE -- PAPER --> SIM[Paper broker]
    GATE -- LIVE + human approval --> A8[8 Execution]
    A8 --> BRK[Broker API]
    SIM --> A9
    A8 --> A9[9 Portfolio Manager]
    A9 --> SUP
  end

  R --> Graph
  Graph --> LOG[(Audit log + decisions)]
  LOG --> API[FastAPI + WebSocket]
  API --> UI[Next.js dashboard]
  STOP[Global STOP] -.-> A8
  Graph -.-> OBS[Prometheus / Grafana / Langfuse]
```

### Agent responsibilities and boundaries

| # | Agent | Input | Output (Pydantic model) | LLM? |
|---|-------|-------|-------------------------|------|
| 1 | Market Intelligence | indices, GIFT NIFTY, USDINR, crude, yields, VIX, breadth, calendar | `MarketRegime{direction, regime, risk_level, sector_tilts, events}` | Regime from rules (trend, VIX, breadth); LLM only summarises RBI/macro text |
| 2 | News Research | licensed feeds, exchange filings | `NewsItem{source, ts, symbol, sentiment, impact, reliability, priced_in}` | Yes (extraction, classification), with source-tier reliability prior |
| 3 | Technical | multi-timeframe OHLCV | `TechView{trend, momentum, volume, levels, patterns, mtf_alignment}` | No |
| 4 | Fundamental | filings + vendor fundamentals | `FundView{quality, growth, valuation, balance_sheet, red_flags}` | LLM only for filing/management-commentary text; ratios are code |
| 5 | Sentiment | news aggregate, FII/DII, breadth, VIX, delivery % | `SentimentView{score, drivers}` | Partly |
| 6 | Quant Strategy | views 1-5 + strategy library | `TradeProposal{entry, sl, t1-t3, rr, size, horizon, confidence, reasons_for/against}` | No |
| 7 | Risk Manager | proposal + portfolio + market health | `RiskDecision{approved, reasons, adjusted_size}` | **No** |
| 8 | Execution | approved proposal | `OrderEvent` stream | No |
| 9 | Portfolio Manager | positions, quotes, new news | `PortfolioAction{hold/trim/exit, why}` | No (LLM only for news-triggered review) |
| 10 | Supervisor | everything | final decision + report | LLM for narration; routing is the graph |

**Conflict resolution (Supervisor), not score-averaging.** Explicit precedence rules:
- A hard negative from News (fraud allegation, regulatory action, trading halt, pledge invocation) or Fundamental (red flag) blocks a long, regardless of technical score.
- Technical sets timing; fundamentals and news only gate or filter. Positional trades require a fundamentals pass; intraday trades ignore fundamentals but respect news blocks.
- Market regime `RISK_OFF` shrinks size or blocks new longs. It does not flip signals.
- Disagreement between agents lowers confidence and is written to the report under "Reasons against".

**Confidence and probability.** "Probability" is shown only if a calibration curve from the strategy's own backtest and paper history supports it (bucket confidence versus realised hit rate). Until then show a rank-based confidence labelled as uncalibrated.

## 2. Strategy, timeframes, modes

| Strategy | Bars used for signal | Higher-TF filter | Holding | Product |
|----------|---------------------|------------------|---------|---------|
| Intraday | 5m / 15m | 1h trend, daily levels | same day, forced exit 15:15 | MIS |
| Swing | daily | weekly trend | 2-20 days | CNC |
| Positional | daily + weekly | fundamentals pass | 1-6 months | CNC |

Multi-timeframe rule: a signal needs agreement of at least the signal TF and the next higher TF, plus at least 3 independent evidence families (trend, momentum, volume or structure). Indicators in the same family (RSI, Stoch RSI, CCI, Williams %R) count as one vote. Options and futures stay off (config flag, separate validation).

Existing code: `intraday.py` (15m rules, charts, alerts, confirm-to-trade) and `signals.py`/`screener.py` (daily) become the first Technical and Strategy implementations. Do not rewrite them; wrap them behind the agent interfaces.

## 3. Technology selection and justification

| Layer | Choice | Why | Alternative |
|-------|--------|-----|-------------|
| Language | Python 3.12 | Ecosystem for data, broker SDKs, LangGraph | n/a |
| API | FastAPI + WebSocket | Async, Pydantic-native, easy streaming to UI | n/a |
| Orchestration | LangGraph | Explicit state graph, checkpointing, human-in-the-loop interrupt (needed for per-order approval) | plain asyncio state machine (simpler, fewer deps) |
| DB | PostgreSQL + TimescaleDB extension | One system for relational + time-series; compression for candles | plain Postgres partitioned by month |
| Cache/state | Redis | Live quotes, idempotency keys, locks, STOP flag | n/a |
| Jobs | Celery + Redis (or Arq/Dramatiq) | Scheduled ingestion, nightly screens, backtests | APScheduler for single-node |
| Indicators | pandas + pandas-ta (TA-Lib optional) | Pure-Python install is painless; TA-Lib needs a C library | TA-Lib for speed |
| Backtest | vectorbt for research sweeps; own event-driven engine for cost/slippage-faithful validation | Vectorised is fast but hides execution detail | backtesting.py for small tests |
| LLM | Claude with structured output (Pydantic schemas). A small, cheap model (Haiku class) for bulk news tagging; a stronger model for filings and the report | Cost control at news volume | n/a |
| Frontend | Next.js + lightweight-charts (TradingView's open-source library) | Free, no licence issue. The full TradingView widgets have licensing limits for commercial use **[verify]** | TradingView Advanced Charts (licence needed) |
| Infra | Docker Compose first; AWS ap-south-1 (Mumbai) later (ECS or EC2, RDS, ElastiCache) | Mumbai region for latency and data residency; broker static-IP rule (Section 7) is easier on a fixed Elastic IP | n/a |
| Observability | Prometheus + Grafana (system), Langfuse (LLM traces and cost). Phoenix is optional and overlaps Langfuse, so pick one | Avoid duplicate tooling | n/a |

Keep it one deployable monorepo of modules at first, not microservices. Split a service out only when it needs independent scaling (ingestion is the likely first one).

## 4. Database schema (PostgreSQL)

```sql
-- reference
CREATE TABLE instruments (
  id BIGSERIAL PRIMARY KEY, symbol TEXT NOT NULL, exchange TEXT NOT NULL,   -- NSE/BSE
  isin TEXT, name TEXT, sector TEXT, industry TEXT, lot_size INT,
  segment TEXT, listed_on DATE, delisted_on DATE,          -- delisted_on avoids survivorship bias
  UNIQUE (exchange, symbol));
CREATE TABLE index_membership (index_name TEXT, instrument_id BIGINT REFERENCES instruments,
  from_date DATE, to_date DATE);                           -- point-in-time constituents

-- market data (TimescaleDB hypertables)
CREATE TABLE candles (instrument_id BIGINT, tf TEXT, ts TIMESTAMPTZ, o NUMERIC, h NUMERIC,
  l NUMERIC, c NUMERIC, v BIGINT, delivery_qty BIGINT, adj_factor NUMERIC DEFAULT 1,
  PRIMARY KEY (instrument_id, tf, ts));
CREATE TABLE quotes (instrument_id BIGINT, ts TIMESTAMPTZ, ltp NUMERIC, bid NUMERIC, ask NUMERIC,
  volume BIGINT, source TEXT, PRIMARY KEY (instrument_id, ts));
CREATE TABLE indicators (instrument_id BIGINT, tf TEXT, ts TIMESTAMPTZ, name TEXT, params JSONB,
  value NUMERIC, PRIMARY KEY (instrument_id, tf, ts, name));   -- or compute on the fly, cache hot ones

-- fundamentals (as-reported, versioned by announcement date: point-in-time)
CREATE TABLE fundamentals (instrument_id BIGINT, period_end DATE, period_type TEXT,
  announced_at TIMESTAMPTZ, data JSONB, source TEXT,
  PRIMARY KEY (instrument_id, period_end, period_type, announced_at));

-- news
CREATE TABLE news_articles (id BIGSERIAL PRIMARY KEY, source TEXT, source_tier SMALLINT, url TEXT UNIQUE,
  title TEXT, body_hash TEXT, published_at TIMESTAMPTZ, fetched_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE news_tags (article_id BIGINT REFERENCES news_articles, instrument_id BIGINT,
  sentiment SMALLINT, impact TEXT, reliability NUMERIC, priced_in BOOLEAN, model TEXT, tagged_at TIMESTAMPTZ);
CREATE TABLE sentiment_scores (scope TEXT, scope_id BIGINT, ts TIMESTAMPTZ, score NUMERIC, drivers JSONB);

-- agent outputs and decisions
CREATE TABLE runs (id UUID PRIMARY KEY, started_at TIMESTAMPTZ, mode TEXT, code_version TEXT, config JSONB);
CREATE TABLE agent_analyses (id BIGSERIAL PRIMARY KEY, run_id UUID REFERENCES runs, agent TEXT,
  instrument_id BIGINT, output JSONB, evidence JSONB, model TEXT, tokens INT, created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE signals (id UUID PRIMARY KEY, run_id UUID REFERENCES runs, instrument_id BIGINT,
  strategy TEXT, side TEXT, entry NUMERIC, sl NUMERIC, t1 NUMERIC, t2 NUMERIC, t3 NUMERIC, rr NUMERIC,
  qty INT, confidence NUMERIC, reasons_for JSONB, reasons_against JSONB, data_ts TIMESTAMPTZ,
  risk_decision JSONB, status TEXT);        -- PROPOSED/REJECTED/APPROVED/EXPIRED/EXECUTED

-- execution
CREATE TABLE orders (id UUID PRIMARY KEY, signal_id UUID REFERENCES signals,
  idempotency_key TEXT UNIQUE NOT NULL, broker TEXT, broker_order_id TEXT, mode TEXT,
  side TEXT, product TEXT, order_type TEXT, qty INT, price NUMERIC, trigger_price NUMERIC,
  status TEXT, approved_by TEXT, approved_at TIMESTAMPTZ, created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE executions (id BIGSERIAL PRIMARY KEY, order_id UUID REFERENCES orders, ts TIMESTAMPTZ,
  qty INT, price NUMERIC, fees JSONB);
CREATE TABLE positions (id BIGSERIAL PRIMARY KEY, instrument_id BIGINT, mode TEXT, qty INT, avg_price NUMERIC,
  sl NUMERIC, targets JSONB, strategy TEXT, opened_at TIMESTAMPTZ, closed_at TIMESTAMPTZ,
  realised_pnl NUMERIC, broker_synced_at TIMESTAMPTZ);
CREATE TABLE portfolio_snapshots (ts TIMESTAMPTZ, mode TEXT, equity NUMERIC, cash NUMERIC,
  exposure JSONB, unrealised_pnl NUMERIC, realised_pnl NUMERIC);
CREATE TABLE risk_metrics (ts TIMESTAMPTZ, mode TEXT, daily_pnl NUMERIC, weekly_dd NUMERIC, max_dd NUMERIC,
  sector_exposure JSONB, breaches JSONB, new_trades_enabled BOOLEAN);

-- validation + governance
CREATE TABLE backtest_results (id UUID PRIMARY KEY, strategy TEXT, params JSONB, universe TEXT,
  period_start DATE, period_end DATE, segment TEXT,      -- in_sample / out_of_sample / walk_forward
  metrics JSONB, equity_curve_ref TEXT, code_version TEXT, created_at TIMESTAMPTZ);
CREATE TABLE audit_log (id BIGSERIAL PRIMARY KEY, ts TIMESTAMPTZ DEFAULT now(), actor TEXT, event TEXT,
  payload JSONB, prev_hash TEXT, hash TEXT);               -- hash-chained, append-only
```

Notes: `fundamentals.announced_at` and `index_membership` dates are what make backtests point-in-time (no look-ahead, no survivorship). `audit_log` is append-only (revoke UPDATE/DELETE; hash chain detects tampering).

## 5. Market data provider comparison

Pricing and terms change. Treat all of this as **[verify]**.

| Source | Real-time | Historical intraday | Cost / terms | Fit |
|--------|-----------|---------------------|--------------|-----|
| **Broker API (Zerodha / Upstox / Angel / Dhan / Groww)** | Yes, websocket | Yes, limited depth per call | Mostly free with an account; some brokers charge for data or API (Zerodha has charged for Kite Connect data) | Best first choice: same source as execution, no extra vendor |
| yfinance (Yahoo) - REMOVED from the platform | Delayed, unofficial | ~60 days of 15m | Free, no SLA, ToS grey for commercial use | OK for prototypes only. **Not for live execution decisions** |
| NSE/BSE official data (via a distributor) | Yes | Yes | Licensed through authorised vendors; redistribution restricted | Needed if you ever show data to others |
| Global Datafeeds / TrueData / Truedata-type vendors | Yes | Yes, years of tick/1m | Paid monthly | Good paid upgrade for deep intraday history and backtests |
| NSE bhavcopy, bulk/block deals, FII/DII, delivery % | End-of-day | Daily | Free public files, format changes occasionally | Use for delivery data, breadth, bulk deals |
| Screener.in / Trendlyne / Tickertape-type | n/a | n/a | Paid or scrape-restricted | Fundamentals; check ToS. Primary source is exchange XBRL filings (free) |
| News: exchange announcement feeds, RBI, SEBI | Yes | Yes | Free | Tier-1 reliability, ingest first |
| News: Reuters, Bloomberg, ET, Moneycontrol, etc. | Via licence | n/a | Licensed. Scraping paywalled sites breaks ToS | Start with RSS/API terms each publisher allows plus exchange filings; add a licensed aggregator later |

**Recommendation:** Phase 2 uses your broker's data API as the live source, with a second independent price (another broker or vendor) used only as a sanity cross-check ("price within 0.5% or halt"). Buy a historical-data vendor only when backtesting needs it.

## 6. Broker API comparison

All **[verify]** current pricing, rate limits and approval requirements.

| Broker | API | Orders (CNC/MIS/SL/GTT) | Data | Notes |
|--------|-----|-------------------------|------|-------|
| **Groww** | Trade API (already integrated in `groww_broker.py`) | Yes, incl. smart orders/GTT | Quotes + historical candles | Newer API, fewer community examples. Already working in this repo's code path (untested live) |
| **Zerodha Kite Connect** | Mature, widest community support | Yes, incl. GTT, AMO | Websocket + historical (data may be a paid add-on) | Daily login token flow; strong docs. Good "reference" integration |
| **Upstox** | Free API, v2/v3 | Yes | Websocket, historical | Free data; OAuth daily token |
| **Angel One SmartAPI** | Free | Yes | Websocket, historical | TOTP login, usable fully automated; API quality varies |
| **Dhan** | Free trading API; data API fees may apply | Yes, incl. super orders | Websocket, historical, option chain | Good for later F&O work |

Design: a `Broker` interface (`login, quote, candles, place, modify, cancel, order_status, positions, holdings, funds, gtt`) with one adapter per broker and a `PaperBroker` implementing the same interface. Start with Groww (existing) plus PaperBroker; add Kite as the second adapter so the abstraction is proven.

## 7. Regulatory and compliance checklist

I am not a lawyer and rules have been changing. Confirm each item with your broker's compliance page and SEBI/NSE circulars **[verify]**.

**Algo access (retail API use)**
- [ ] Read SEBI's retail algo-trading framework (circular of Feb 2025 and later exchange implementation circulars) and your broker's published policy for API users.
- [ ] Static IP whitelisting: brokers have been required to accept API orders only from registered static IPs. Plan a fixed Elastic IP or a static-IP host, not your home connection.
- [ ] Order-rate threshold: orders per second above the exchange limit require the strategy to be registered with the exchange via the broker. Stay far below it, and rate-limit in code.
- [ ] Algo tagging: orders from API carry an exchange algo ID assigned through the broker. Make sure the adapter supports it.
- [ ] Use only the broker's official API, official SDK and authentication. No browser automation, no credential sharing.
- [ ] Do not offer this to other people (tips, copy trading, managed signals). That would require SEBI registration (Investment Adviser / Research Analyst / Portfolio Manager). Personal use of your own capital is the scope of this design.

**Account and trading rules**
- [ ] Verify MIS square-off times and product rules with your broker (auto-square-off around 15:15-15:20).
- [ ] Circuit limits, price bands, T2T/ASM/GSM stock lists: Risk Manager must block or flag them.
- [ ] Margin and peak-margin rules: never size past available funds.
- [ ] Short selling in cash is intraday-only. No overnight shorts without F&O.
- [ ] Taxes: STCG/LTCG rules; intraday is speculative business income. Keep an export of all trades for filing. Consult a CA.

**Data and licensing**
- [ ] Exchange data redistribution is restricted. Do not show live NSE/BSE prices to third parties without a vendor licence.
- [ ] News and chart-widget licences (Section 5, Section 3) before any public deployment.

**Operational safeguards (our own controls)**
- [ ] Mode defaults to RESEARCH. LIVE needs an explicit config flag **and** per-order human approval initially.
- [ ] Global STOP: sets a Redis flag read by Execution before every order, cancels open orders where the broker allows it.
- [ ] Immutable audit log of every decision, order and approval, kept at least 5 years (matches typical record-retention practice) **[verify]**.
- [ ] Secrets in a secret manager; API tokens never in logs or git.
- [ ] Credentials are for your own account only.

## 8. Go-live gates (all required, in order)

1. **Backtest pass** per strategy: out-of-sample and walk-forward, point-in-time universe, all costs (brokerage, STT, GST, exchange fees, stamp duty, SEBI fee, slippage model), and a positive expectancy that survives +50% costs. Reject any strategy whose out-of-sample Sharpe is far below in-sample.
2. **Paper trading** against live data for at least 8-12 weeks and 50+ trades per strategy, with realised slippage compared to the model.
3. Risk limits configured and tested with fault injection (stale feed, broker down, duplicate order, partial fill).
4. Broker adapter verified with 1-share orders; reconciliation between internal and broker positions matches.
5. Compliance checklist (Section 7) done.
6. You enable LIVE explicitly. Start with a small fraction of capital and per-order approval. Raise limits only after a clean period.

## 9. Risk manager rules (defaults, all configurable)

Per trade risk 0.5% of capital; daily loss 1.5%; weekly drawdown 3%; portfolio drawdown 8%; minimum R:R 1:2 **after costs**; mandatory stop-loss; no averaging down; no size increase after losses; sector concentration cap; correlation cap (e.g. reject if 20-day return correlation with an open position exceeds a threshold); liquidity check (order under a small percentage of average daily volume); circuit and price-band check; slippage estimate subtracted from R:R; funds check; stale-data check (quote older than N seconds means reject); market-health check (feed or broker unhealthy means halt new trades). Breaching a drawdown limit sets `new_trades_enabled = false` until you reset it manually.

Sizing: `qty = floor(capital * risk_pct / (entry - sl))`, then reduced by volatility (ATR percentile), regime, liquidity cap and funds. Note the existing config uses 1% per trade; the spec's 0.5% should become the new default.

## 10. Trade report format

The report template in your spec maps one-to-one onto the `signals` row plus the linked `agent_analyses`. Three additions: `Data Timestamp` is mandatory and a stale one invalidates the report; every claim in News Analysis links to a `news_articles.url`; the header states the mode (RESEARCH / PAPER / LIVE) so a research conclusion is never mistaken for a placed order.

## 11. Development roadmap

Each phase ends with unit tests, integration tests, documented API, logging, and a written exit check. Do not start a phase until the previous one passes.

| Phase | Deliverable | Reuses existing code | Exit check |
|-------|-------------|----------------------|------------|
| 1 | This document, repo layout, config system, CI, Docker Compose (Postgres, Redis) | none | Stack boots; schema migrates |
| 2 | Market data ingestion: broker adapter + PaperBroker, candle store, quote cache, health checks, second-source cross-check | `groww_broker.py`, `data.py` | 30 days of candles for NIFTY 500 stored; gaps detected; stale feed halts |
| 3 | Technical engine: full indicator set, multi-timeframe, levels, patterns, relative strength | `indicators.py`, `intraday.py` | Indicators match a reference library within tolerance |
| 4 | Fundamentals: filings/XBRL ingest, ratios, point-in-time store | none | Ratios reconcile to company filings for a sample of 20 stocks |
| 5 | News and sentiment: exchange feeds first, licensed feeds next, LLM tagging with source tiers and dedupe | `news.py` | Tagged-news precision measured on a hand-labelled set of at least 200 items |
| 6 | LangGraph orchestration, Pydantic contracts, supervisor rules, replayable runs | `agent.py`, `agent_tools.py` | A run replays to identical output given stored inputs |
| 7 | Strategy library and proposal builder, calibration tracking | `signals.py`, `screener.py` | Every strategy emits the full proposal schema or NO TRADE |
| 8 | Risk manager service, cost model, fault-injection tests | `risk.py` | All rules covered by tests; a vetoed trade can never reach Execution |
| 9 | Backtest engine (event-driven, costs, walk-forward) and paper trading | `backtest.py` | Gates 1 and 2 of Section 8 |
| 10 | FastAPI + Next.js dashboard, WebSocket, STOP button, evidence drill-down | none | All 17 dashboard sections wired to real data |
| 11 | Broker live adapter hardening: idempotency, reconciliation, order state machine, per-order approval UI | `live.py`, `groww_broker.py` | 1-share live test passes |
| 12 | Compliance review, runbook, monitoring alerts, controlled live rollout | none | Section 7 and 8 complete |

**Suggested first milestone (about 2 weeks):** Phases 1-3 in paper/research mode on NIFTY 50, with the existing 15m rules wrapped as the first Technical agent and results stored in Postgres. That gives you something working while the slower pieces (fundamentals, licensed news) are decided.

## 12. Decisions (answered 2026-12-07)

1. First live adapter: **Groww** (Kite later, to prove the abstraction).
2. Capital **Rs 2,00,000**. Risk limits: the spec defaults (0.5% per trade, 1.5% daily, 3% weekly, 8% drawdown, min R:R 1:2), now in `config.py`.
3. Strategies: intraday, swing and positional, all.
4. Data: free sources first (broker API, exchange files, RSS/filings); paid vendors only if a gap shows up.
5. Runs on the user's **Mac** (no AWS). Consequence: SQLite now instead of Postgres/Docker; the static-IP rule for broker API orders still applies to LIVE, so check the home-IP situation with Groww before Phase 11.
6. **Personal use only.**

## 13. Implementation status

- Done: `intraday.py` (15m rules, charts, alerts, confirm-to-trade), `paper.py` (paper broker with costs and slippage), `store.py` (signals, orders, hash-chained audit log, duplicate-order guard), mode and risk defaults in `config.py`. Run: `python intraday.py --paper`.
- Next (Phase 2-3): candle store, quote health and second-source cross-check, full indicator set and multi-timeframe views, daily/weekly swing and positional agents.
