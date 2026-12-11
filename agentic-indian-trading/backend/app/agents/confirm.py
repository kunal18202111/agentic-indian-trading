"""Pre-trade analysis: multi-timeframe confirmation (5m/10m/15m), breakout check, fundamentals and setup evidence.
Pure functions where possible; every verdict comes with human-readable lines that are attached to the decision so each trade
(and each refusal) has a written analysis. Nothing here predicts profit: it only filters out setups that disagree with the
higher timeframes, are not breaking out, or sit on a loss-making company."""
from __future__ import annotations

from datetime import date
from typing import Any, Dict, List, Optional

import pandas as pd

from ..strategies import indicators as ind


def update_streak(streak: Dict[str, int], symbols: List[str]) -> Dict[str, int]:
    """Consecutive decision cycles each symbol has stayed on the candidate list (5 min per cycle). Missing symbols reset to 0."""
    new = {s: streak.get(s, 0) + 1 for s in symbols}
    streak.clear(); streak.update(new)
    return streak


def resample_complete(df5: pd.DataFrame, minutes: int) -> pd.DataFrame:
    """Aggregate 5m bars (columns open/high/low/close/volume) into `minutes` bars, keeping only COMPLETE bars."""
    need = minutes // 5
    g = df5[["open", "high", "low", "close", "volume"]].resample(f"{minutes}min", origin="start")
    out = g.agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    cnt = g["close"].count()
    return out[cnt >= need].dropna()


def tf_state(df_tf: pd.DataFrame, short: bool = False) -> Dict[str, Any]:
    if len(df_tf) < 25:
        return {"ok": False, "why": "not enough bars"}
    c = df_tf["close"]
    e9, e20 = ind.ema(c, 9).iloc[-1], ind.ema(c, 20).iloc[-1]
    vwap = ind.session_vwap(df_tf).iloc[-1]
    px = float(c.iloc[-1])
    if short:
        checks = {"close<EMA20": px < e20, "EMA9<EMA20": e9 < e20, "close<VWAP": bool(pd.notna(vwap) and px < vwap)}
    else:
        checks = {"close>EMA20": px > e20, "EMA9>EMA20": e9 > e20, "close>VWAP": bool(pd.notna(vwap) and px > vwap)}
    return {"ok": all(checks.values()), "checks": checks, "close": px, "ema9": float(e9), "ema20": float(e20), "vwap": None if pd.isna(vwap) else float(vwap)}


def mtf_report(df5: pd.DataFrame, short: bool = False) -> Dict[str, Any]:
    """Require the 15m and 10m charts to agree with the 5m entry, and the 5m bar to be breaking its recent 30-minute high
    (or, for a short, its 30-minute low)."""
    lines, fails = [], []
    word = "bearish" if short else "bullish"
    for m in (15, 10):
        st = tf_state(resample_complete(df5, m), short)
        if not st["ok"]:
            bad = [k for k, v in st.get("checks", {}).items() if not v] or [st.get("why", "no data")]
            fails.append(f"{m}m chart not {word} ({', '.join(bad)})")
            lines.append(f"{m}m: NOT confirmed ({', '.join(bad)})")
        else:
            lines.append(f"{m}m: {word} (close<EMA20, EMA9<EMA20, below VWAP)" if short else f"{m}m: bullish (close>EMA20, EMA9>EMA20, above VWAP)")
    last = df5.iloc[-1]
    if short:
        prior_low = float(df5["low"].iloc[-7:-1].min()) if len(df5) >= 8 else float("nan")
        brk = bool(pd.notna(prior_low) and float(last["close"]) <= prior_low)
        lines.append(f"5m: {'breaking' if brk else 'NOT breaking'} the prior 30-min low {prior_low:.2f}")
        if not brk:
            fails.append("5m close is not below the prior 30-minute low (no breakdown)")
        return {"passed": not fails, "fails": fails, "lines": lines}
    prior_high = float(df5["high"].iloc[-7:-1].max()) if len(df5) >= 8 else float("nan")
    brk = bool(pd.notna(prior_high) and float(last["close"]) >= prior_high)
    lines.append(f"5m: {'breaking' if brk else 'NOT breaking'} the prior 30-min high {prior_high:.2f}")
    if not brk:
        fails.append("5m close is not above the prior 30-minute high (no breakout)")
    return {"passed": not fails, "fails": fails, "lines": lines}


_FUND_CACHE: Dict[tuple, Dict[str, Any]] = {}


def fundamentals(symbol: str, today: Optional[date] = None) -> Dict[str, Any]:
    """Fundamental snapshot. No free official feed is wired in, so this reports unavailable and never blocks a trade."""
    key = (symbol, today or date.today())
    if key in _FUND_CACHE:
        return _FUND_CACHE[key]
    out: Dict[str, Any] = {"ok": False, "error": "no fundamentals feed configured"}   # no delayed feed; never used to decide
    _FUND_CACHE[key] = out
    return out


def fundamental_lines(f: Dict[str, Any]) -> tuple[List[str], Optional[str]]:
    """Returns (lines, veto_reason). Veto only when the company is demonstrably loss-making."""
    if not f.get("ok"):
        return ["fundamentals: unavailable (not used to decide)"], None
    bits = []
    if f.get("pe") is not None: bits.append(f"PE {f['pe']:.1f}")
    if f.get("margin") is not None: bits.append(f"net margin {f['margin'] * 100:.1f}%")
    if f.get("rev_growth") is not None: bits.append(f"revenue growth {f['rev_growth'] * 100:.1f}%")
    if f.get("debt_to_equity") is not None: bits.append(f"debt/equity {f['debt_to_equity']:.0f}")
    veto = "loss-making company (negative net margin)" if (f.get("margin") is not None and f["margin"] < 0) else None
    return ["fundamentals: " + (", ".join(bits) or "no ratios available")], veto


def news_lines(n: Dict[str, Any]) -> List[str]:
    if not n or not n.get("ok"):
        return ["news: unavailable"]
    items = n.get("items", [])
    head = f"; latest: \"{items[0]['title'][:80]}\"" if items else ""
    return [f"news: risk {n.get('risk')}, verified sentiment {n.get('sentiment', 0):+d}, {len(items)} headline(s) in 24h{head}"]


def evidence_line(strategy: str, validation: Optional[dict]) -> str:
    """Honest evidence for the setup from its stored backtest, so the log never implies a proven edge."""
    o = (validation or {}).get("overall") if validation else None
    if not o:
        return f"evidence: no backtest on record for '{strategy}'"
    return (f"evidence: backtest of '{strategy}' = {o.get('trades')} trades, win {o.get('win_rate')}%, profit factor {o.get('profit_factor')} "
            f"({'NOT validated, paper only' if not (validation or {}).get('passed') else 'validated'})")
