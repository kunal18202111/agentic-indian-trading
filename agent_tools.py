"""Tools the agent can call. All numbers come from here, never from the LLM."""
import csv
import json
import os
from datetime import datetime

import config
import backtest as bt
import data
import indicators
import news
import signals

DEMO = os.getenv("STOCK_AGENT_DEMO") == "1"   # fake data for offline testing
PAPER_FILE = "paper_trades.csv"


def _load(symbol: str):
    df = data.demo(symbol) if DEMO else data.fetch(symbol)
    return indicators.add_all(df)


def analyze_stock(symbol: str, capital: float = config.CAPITAL) -> str:
    """Full analysis of one NSE stock: technical score, news score, action
    (BUY/WAIT/AVOID/EXIT), and for BUY the entry, stop-loss, targets and quantity.
    symbol is the NSE ticker without .NS, e.g. TCS."""
    symbol = symbol.upper().replace(".NS", "")
    d = _load(symbol)
    n_score, why, titles = (0, "demo mode", []) if DEMO else news.sentiment(symbol)
    r = signals.analyze(d, n_score, capital)
    last = d.iloc[-1]
    r.update({
        "symbol": symbol, "news_reason": why, "headlines": titles[:5],
        "ema20": round(float(last.ema20), 2), "ema50": round(float(last.ema50), 2),
        "ema200": round(float(last.ema200), 2), "atr": round(float(last.atr), 2),
        "as_of": str(d.index[-1].date()),
    })
    return json.dumps(r, default=str)


def scan_watchlist(symbols: list[str] | None = None) -> str:
    """Scan several stocks (default: the configured watchlist) and rank them by
    score. Use for 'what should I buy today' type questions."""
    out = []
    for s in symbols or config.WATCHLIST:
        try:
            r = json.loads(analyze_stock(s))
            out.append({k: r[k] for k in
                        ("symbol", "action", "total", "close", "trend", "rsi", "plan")})
        except Exception as e:
            out.append({"symbol": s, "error": str(e)})
    out.sort(key=lambda x: x.get("total", -99), reverse=True)
    return json.dumps(out, default=str)


def get_news(symbol: str) -> str:
    """Latest headlines and a sentiment score (-2..+2) for an NSE stock."""
    if DEMO:
        return json.dumps({"note": "demo mode, no news"})
    score, why, titles = news.sentiment(symbol.upper())
    return json.dumps({"score": score, "reason": why, "headlines": titles})


def backtest_stock(symbol: str) -> str:
    """Backtest the technical rules on up to 5 years of history for one stock.
    Returns trade count, win rate and average R (reward multiple) after costs."""
    symbol = symbol.upper()
    df = data.demo(symbol) if DEMO else data.fetch(symbol, period="5y")
    t = bt.run(df)
    if not t:
        return json.dumps({"symbol": symbol, "trades": 0})
    import numpy as np
    a = np.array(t)
    return json.dumps({"symbol": symbol, "trades": len(t),
                       "win_pct": round(float((a > 0).mean() * 100), 1),
                       "avg_R": round(float(a.mean()), 2),
                       "total_R": round(float(a.sum()), 1)})


def paper_trade(symbol: str, price: float, stop_loss: float, target: float,
                qty: int) -> str:
    """Record a PAPER (simulated) long trade. No real order is placed. Only call
    this after the user explicitly says to take the trade."""
    new = not os.path.exists(PAPER_FILE)
    with open(PAPER_FILE, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["time", "symbol", "price", "sl", "target", "qty"])
        w.writerow([datetime.now().isoformat(timespec="seconds"),
                    symbol.upper(), price, stop_loss, target, qty])
    return f"Paper trade saved: BUY {qty} {symbol.upper()} @ {price}, SL {stop_loss}, target {target}"


def list_paper_trades() -> str:
    """Show all recorded paper trades."""
    if not os.path.exists(PAPER_FILE):
        return "No paper trades yet."
    with open(PAPER_FILE) as f:
        return f.read()


TOOLS = [analyze_stock, scan_watchlist, get_news, backtest_stock,
         paper_trade, list_paper_trades]
