"""Model option chain, futures fair value and IV statistics for the F&O page.
What a broker chain shows that this CANNOT: open interest, change in OI, PCR, max pain, real bid/ask and traded volume. They need
the exchange's live option data (a licensed feed). Here every price is Black-Scholes from the index level and India VIX with a flat
IV (no skew), so treat the chain as a teaching/analysis tool and a consistent paper-trading reference, not as market quotes."""
from __future__ import annotations

import math
import time as _time
from datetime import date, datetime
from typing import Any, Callable, Dict, List, Optional

from . import analytics

DIV_YIELD = 0.012          # approximate index dividend yield used for the futures fair value (config-like constant)
_iv_cache: Dict[str, Any] = {"at": 0.0, "vals": None}


def fut_fair(spot: float, t: float, r: float = analytics.RISK_FREE, q: float = DIV_YIELD) -> float:
    """Cost-of-carry fair value of an index future."""
    return spot * math.exp((r - q) * max(t, 0.0))


def build_chain(*, spot: float, iv: float, t: float, step: float, lot: int, expiry: date, fill: Callable[[float, str], float],
                each_side: int = 10) -> Dict[str, Any]:
    atm = round(spot / step) * step
    rows: List[Dict[str, Any]] = []
    for i in range(-each_side, each_side + 1):
        k = atm + i * step
        row: Dict[str, Any] = {"strike": k, "atm": i == 0}
        for kind in ("CE", "PE"):
            mid = analytics.price(kind, spot, k, t, iv)
            g = analytics.greeks(kind, spot, k, t, iv)
            row[kind.lower()] = {"mid": round(mid, 2), "bid": fill(mid, "SELL"), "ask": fill(mid, "BUY"), "iv_pct": round(iv * 100, 2),
                                 "delta": round(g["delta"], 3), "gamma": round(g["gamma"], 6), "theta_day": round(g["theta_day"], 2),
                                 "vega": round(g["vega"], 2), "itm": (spot > k) if kind == "CE" else (spot < k),
                                 "intrinsic": round(max(0.0, (spot - k) if kind == "CE" else (k - spot)), 2)}
        rows.append(row)
    a = next(r for r in rows if r["atm"])
    straddle = a["ce"]["mid"] + a["pe"]["mid"]
    return {"spot": round(spot, 2), "atm": atm, "expiry": expiry.isoformat(), "days_to_expiry": round(t * 365, 2), "iv_pct": round(iv * 100, 2),
            "lot": lot, "step": step, "rows": rows, "atm_straddle": round(straddle, 2),
            "implied_move_pct": round(straddle / spot * 100, 2), "expected_move_1sd": round(spot * iv * math.sqrt(max(t, 0)), 1),
            "unavailable": ["open interest", "change in OI", "PCR", "max pain", "volume", "real bid/ask", "IV skew"],
            "note": "MODEL chain: flat IV from India VIX, Black-Scholes prices, assumed spread. Not exchange quotes."}


def iv_stats(vix_now: float, history: Optional[List[float]] = None) -> Dict[str, Any]:
    """IV rank / percentile of India VIX over the last year (real VIX history from Yahoo, cached 6 h)."""
    vals = history
    if vals is None:
        if _iv_cache["vals"] is None or _time.time() - _iv_cache["at"] > 6 * 3600:
            try:
                import yfinance as yf
                d = yf.download("^INDIAVIX", period="1y", progress=False, auto_adjust=False)
                _iv_cache.update(vals=[float(x) for x in d["Close"].dropna().values.ravel()], at=_time.time())
            except Exception:
                _iv_cache.update(vals=_iv_cache["vals"], at=_time.time() - 5 * 3600)     # retry in an hour
        vals = _iv_cache["vals"]
    if not vals or len(vals) < 30:
        return {"available": False}
    lo, hi = min(vals), max(vals)
    pct = sum(1 for v in vals if v < vix_now) / len(vals) * 100
    rank = (vix_now - lo) / (hi - lo) * 100 if hi > lo else 50.0
    view = ("rich: option premiums are expensive relative to the past year (selling favoured, buying costly)" if pct >= 70 else
            "cheap: premiums are low relative to the past year (buying favoured, selling pays little)" if pct <= 30 else "middling")
    return {"available": True, "vix": round(vix_now, 2), "percentile": round(pct, 1), "rank": round(rank, 1), "low_1y": round(lo, 2),
            "high_1y": round(hi, 2), "days": len(vals), "view": view,
            "caveat": "IV percentile has little predictive power by itself: it describes how expensive options are, not where the index goes."}
