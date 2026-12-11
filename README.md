# Stock Agent MVP (alerts only, no auto-trading)

Scans NSE stocks, scores them with technical rules, adds a small news-sentiment
nudge, and prints BUY / WAIT / AVOID with entry, stop-loss, targets and quantity.

## Setup
    pip install -r requirements.txt
    # optional, for Claude news sentiment:
    export ANTHROPIC_API_KEY=...
    # optional, for phone alerts:
    export TELEGRAM_BOT_TOKEN=... TELEGRAM_CHAT_ID=...

## Run
    python scan.py                       # live data + news, watchlist in config.py
    python scan.py --symbols TCS INFY
    python scan.py --telegram            # send BUY alerts to Telegram
    python backtest.py                   # test the rules on 5y history first

Test without internet: `python scan.py --demo --no-news` (fake prices).

## How decisions are made
- Technical score (trend, EMA cross, RSI, MACD, volume, breakout): about -7..+7
- News score from -2..+2 (nudge only)
- BUY if total >= 5. Stop-loss = entry - 1.5 x ATR. Targets = 2R and 3R.
- Quantity = 1% of capital risk / (entry - SL), capped at 20% of capital.
- The LLM never places or decides trades. Rules and risk limits do.

## Before real money
1. Run backtest.py on real data. Need positive avg R after costs.
2. Paper trade 1 to 2 months and compare to backtest.
3. Only then connect a broker API (Zerodha Kite Connect, Dhan, etc.) with
   manual confirmation per order. Check current SEBI/exchange retail algo rules.

Not financial advice. You can lose money.

## The agent (chat)
    export ANTHROPIC_API_KEY=...
    python agent.py
Ask: "what should I buy today?", "analyse TCS with SL and target", "backtest INFY",
"take the TCS trade" (saves a PAPER trade to paper_trades.csv, no real order).
The LLM only calls the tools and explains. All prices, SL, targets and quantity
come from the rule engine. Offline test: `STOCK_AGENT_DEMO=1 python scan.py --demo`.

## Groww live workflow (swing trades, delivery/CNC)
Setup on YOUR server (static IP registered with Groww; keys never leave it):
    export GROWW_API_KEY=...            # plus ONE of:
    export GROWW_API_SECRET=...         #   key+secret (daily approval on Groww)
    export GROWW_TOTP_SECRET=...        #   TOTP flow (no daily approval)
Daily routine:
    python live.py scan       # after 4 PM: proposals.json
    python live.py execute    # ~9:20 AM: shows each trade, you type yes
    python live.py monitor    # every few minutes; alerts, daily-loss kill switch
    python live.py exit TCS   # cancel SL and sell
    touch KILL                # stop all new orders
It is DRY RUN until you `export GROWW_LIVE=1`.

Limits in config.py (enforced in risk.py): 2 new trades/day, 5 open max, 80% max
exposure, 2% daily loss cap, skip if price moved >1% from plan.

First live day: set CAPITAL small so qty is 1 share. Check in the Groww app that
(1) the buy filled, (2) the stop-loss GTT exists, (3) the GTT cancels on exit.
Known unknowns (docs did not show): daily candle constant name (auto-detected),
order status strings, and whether a CNC GTT sell works right after a same-day buy.
Gap-downs can skip a limit stop-loss. Tests: tests/run_live_test.py (fake client).

## Screener (finds the stocks for you)
    python live.py scan --screen            # screens universe.txt, then BUY rules on the top 25
    python live.py scan --screen --top 15
Filters: avg traded value >= Rs 50 cr/day, price > 50-day > 200-day average, not
more than 15% above the 50-day, RSI < 80. Ranked by 3 and 6 month momentum versus
the rest of the universe. Edit universe.txt (use NSE's Nifty 100/200 list) and the
SCREEN_* values in config.py. The demo test used fake prices, so only the code path
is verified, not the picks.
