"""Monthly momentum rotation: research shortlist + a VIRTUAL paper portfolio (no orders, never touches the trading engine).
Rule (from scripts/momentum_sim.py): rank liquid large-caps by 12-1 month return (skip the latest month), hold the top N
equal-weight; go to cash when NIFTY is below its 200-day EMA. Rebalance on the first refresh of each calendar month.
Backtest on the 68 large-caps: ~10-14% CAGR, about NIFTY's return with a smaller worst drawdown. NOT a promise, NOT advice."""
from __future__ import annotations

import json
from ..state_store import atomic_write_json
import threading
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

ROOT = Path(__file__).resolve().parents[3]          # agentic-indian-trading/
STATE = ROOT / "data" / "rotation_paper.json"
UNIVERSE = ROOT / "universe" / "universe.txt"
TOP_N, LOOKBACK, SKIP, COST_PER_SIDE, START_CAPITAL = 10, 252, 21, 0.0015, 50_000.0
_lock = threading.Lock()


def universe() -> List[str]:
    return [l.strip() for l in open(UNIVERSE) if l.strip() and not l.startswith("#")]


def fetch_prices(symbols: List[str], md, cache=None, fallback=None) -> tuple[pd.DataFrame, pd.Series, Dict[str, str]]:
    """Daily closes (about 2 years). Order of preference per symbol: on-disk cache (only the missing tail is fetched) <- the configured live feed
    <- a DISPLAY-ONLY fallback (Yahoo, unofficial) when the feed refuses. After the feed fails once in a refresh it is not asked again for the rest
    of that refresh. Names that could only be served from old disk bars are returned in the third value (name -> reason) so the page can say 'stale'."""
    from ..market_data.daily_cache import DailyBarCache
    from ..market_data.yahoo_daily import fetch_daily
    cache = cache or DailyBarCache(ROOT / "data" / "daily")
    fallback = fetch_daily if fallback is None else fallback
    live = {"ok": True, "err": ""}
    used = {"yahoo": 0}

    def getter(name: str, live_fn):
        def fetch(days: int):
            if live["ok"]:
                try:
                    return live_fn(days)
                except Exception as e:                       # feed refused/unavailable: stop asking it for this refresh
                    live["ok"], live["err"] = False, f"{type(e).__name__}: {str(e)[:100]}"
            df = fallback(name, days)
            used["yahoo"] += 1
            return df
        return fetch

    cols: Dict[str, pd.Series] = {}
    for sym in symbols:
        df, _ = cache.get(sym, getter(sym, lambda d, s=sym: md.candles(s, "1d", d)))
        if df is not None:
            cols[sym] = df["close"]
    nf, _ = cache.get("NIFTY 50", getter("NIFTY 50", lambda d: md.index_candles("NIFTY 50", "1d", d)))
    if nf is None:
        raise RuntimeError("no NIFTY 50 daily bars: not cached and no source is available")
    stale = dict(cache.stale)
    if used["yahoo"]:
        stale = {**stale, "_source": f"{used['yahoo']} series from Yahoo Finance (unofficial, display only) because the broker feed refused: {live['err']}"}
    df = pd.DataFrame(cols)
    return df.sort_index().ffill().dropna(how="all"), nf["close"].dropna(), stale


def rank(prices: pd.DataFrame, top_n: int = TOP_N) -> List[Dict[str, Any]]:
    if len(prices) < LOOKBACK + 1:
        return []
    mom = (prices.iloc[-1 - SKIP] / prices.iloc[-1 - LOOKBACK] - 1).dropna().sort_values(ascending=False) * 100
    m6 = (prices.iloc[-1 - SKIP] / prices.iloc[-127] - 1) * 100
    return [{"symbol": s, "mom_12_1": round(float(v), 1), "mom_6_1": round(float(m6[s]), 1), "price": round(float(prices[s].iloc[-1]), 2)}
            for s, v in mom.head(top_n).items()]


def market_filter(nifty: pd.Series) -> Dict[str, Any]:
    e = nifty.ewm(span=200, adjust=False).mean()
    return {"nifty": round(float(nifty.iloc[-1]), 2), "ema200": round(float(e.iloc[-1]), 2), "on": bool(nifty.iloc[-1] > e.iloc[-1])}


def _equity(st: Dict[str, Any], px: pd.Series) -> float:
    return st["cash"] + sum(h["qty"] * float(px.get(s, h["entry"])) for s, h in st["holdings"].items())


def rebalance(st: Dict[str, Any], picks: List[Dict[str, Any]], px: pd.Series, filt_on: bool, today: str, reason: str) -> Dict[str, Any]:
    eq = _equity(st, px)
    targets = [p["symbol"] for p in picks] if filt_on else []
    per = eq / len(targets) if targets else 0.0
    new_hold, traded = {}, 0.0
    for s in set(targets) | set(st["holdings"]):
        p = float(px[s]); old = st["holdings"].get(s, {}).get("qty", 0.0)
        new = per / p if s in targets else 0.0
        traded += abs(new - old) * p
        if new > 0:
            keep = st["holdings"].get(s)
            new_hold[s] = {"qty": new, "entry": keep["entry"] if keep and s in targets else p}
    eq -= traded * COST_PER_SIDE
    per = eq / len(targets) if targets else 0.0
    st["holdings"] = {s: {"qty": per / float(px[s]), "entry": h["entry"]} for s, h in new_hold.items()}
    st["cash"] = eq - sum(h["qty"] * float(px[s]) for s, h in st["holdings"].items())
    st["last_rebalance"] = today
    st["history"].append({"date": today, "reason": reason, "holdings": sorted(st["holdings"]), "equity": round(eq, 2), "cost": round(traded * COST_PER_SIDE, 2)})
    return st


def update(prices: pd.DataFrame, nifty: pd.Series, today: Optional[date] = None) -> Dict[str, Any]:
    """Load/initialise the virtual portfolio, rebalance if a new month began, and return the full dashboard payload."""
    today_s = (today or prices.index[-1].date()).isoformat()
    px = prices.iloc[-1]
    picks, filt = rank(prices), market_filter(nifty)
    with _lock:
        st = json.load(open(STATE)) if STATE.exists() else None
        if st is None:
            st = {"start": today_s, "start_equity": START_CAPITAL, "start_nifty": float(nifty.iloc[-1]), "cash": START_CAPITAL,
                  "holdings": {}, "history": [], "last_rebalance": None}
            st = rebalance(st, picks, px, filt["on"], today_s, "initial")
        elif st["last_rebalance"][:7] != today_s[:7]:
            st = rebalance(st, picks, px, filt["on"], today_s, "monthly")
        atomic_write_json(STATE, st)
    eq = _equity(st, px)
    held = [{"symbol": s, "qty": round(h["qty"], 3), "entry": round(h["entry"], 2), "price": round(float(px[s]), 2),
             "pnl_pct": round((float(px[s]) / h["entry"] - 1) * 100, 2), "value": round(h["qty"] * float(px[s]), 2)} for s, h in st["holdings"].items()]
    return {"as_of": str(prices.index[-1].date()), "filter": filt, "picks": picks,
            "portfolio": {"start": st["start"], "start_equity": st["start_equity"], "equity": round(eq, 2), "cash": round(st["cash"], 2),
                          "return_pct": round((eq / st["start_equity"] - 1) * 100, 2),
                          "nifty_return_pct": round((float(nifty.iloc[-1]) / st["start_nifty"] - 1) * 100, 2),
                          "holdings": held, "last_rebalance": st["last_rebalance"], "history": st["history"][-12:]},
            "note": "Virtual paper portfolio. No orders are placed. Monthly rebalance. Research only, not advice; the backtest edge over NIFTY is small."}
