"""Multi-leg option/futures strategies: presets, payoff curves, break-evens, probability of profit, net greeks and margin.
Pure functions (no I/O). Legs are dicts {kind: CE|PE|FUT, side: BUY|SELL, strike, lots, entry}. All values are MODEL based."""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from . import analytics

FUT_MARGIN_PCT = 12.0


def _sgn(leg: Dict[str, Any]) -> int:
    return 1 if leg["side"] == "BUY" else -1


def preset(name: str, atm: float, step: float, lots: int = 1, em: Optional[float] = None) -> List[Dict[str, Any]]:
    """Common strategies around the at-the-money strike. `em` = expected 1-sd move (points) to expiry: short strikes of strangles /
    condors go to about 0.8 sd so they are not absurdly tight; wings sit 3 strikes beyond."""
    def L(kind, side, k): return {"kind": kind, "side": side, "strike": float(k), "lots": lots}
    a, s = atm, step
    o = max(2, round(0.8 * em / step)) if em else 2          # short-strike distance in steps
    w = o + 3                                               # wing distance in steps
    P = {
        "long_call": [L("CE", "BUY", a)], "long_put": [L("PE", "BUY", a)],
        "short_call": [L("CE", "SELL", a)], "short_put": [L("PE", "SELL", a)],
        "long_straddle": [L("CE", "BUY", a), L("PE", "BUY", a)],
        "short_straddle": [L("CE", "SELL", a), L("PE", "SELL", a)],
        "long_strangle": [L("CE", "BUY", a + o * s), L("PE", "BUY", a - o * s)],
        "short_strangle": [L("CE", "SELL", a + o * s), L("PE", "SELL", a - o * s)],
        "bull_call_spread": [L("CE", "BUY", a), L("CE", "SELL", a + 3 * s)],
        "bear_put_spread": [L("PE", "BUY", a), L("PE", "SELL", a - 3 * s)],
        "bull_put_spread": [L("PE", "SELL", a - s), L("PE", "BUY", a - (1 + 3) * s)],          # credit spread
        "bear_call_spread": [L("CE", "SELL", a + s), L("CE", "BUY", a + 4 * s)],         # credit spread
        "iron_condor": [L("PE", "BUY", a - w * s), L("PE", "SELL", a - o * s), L("CE", "SELL", a + o * s), L("CE", "BUY", a + w * s)],
        "iron_butterfly": [L("PE", "BUY", a - 4 * s), L("PE", "SELL", a), L("CE", "SELL", a), L("CE", "BUY", a + 4 * s)],
        "long_future": [{"kind": "FUT", "side": "BUY", "strike": 0.0, "lots": lots}],
        "short_future": [{"kind": "FUT", "side": "SELL", "strike": 0.0, "lots": lots}],
        "protective_put": [{"kind": "FUT", "side": "BUY", "strike": 0.0, "lots": lots}, L("PE", "BUY", a - 2 * s)],
    }
    if name not in P:
        raise KeyError(name)
    return P[name]


PRESET_NAMES = ["long_call", "long_put", "short_call", "short_put", "long_straddle", "short_straddle", "long_strangle", "short_strangle",
                "bull_call_spread", "bear_put_spread", "bull_put_spread", "bear_call_spread", "iron_condor", "iron_butterfly",
                "long_future", "short_future", "protective_put"]


def leg_value(leg: Dict[str, Any], s: float, t: float, iv: float, fut_t: float) -> float:
    """Value of one unit of the leg's instrument at index level s and time-to-expiry t."""
    if leg["kind"] == "FUT":
        from .chain import fut_fair
        return fut_fair(s, fut_t)
    return analytics.price(leg["kind"], s, leg["strike"], t, iv)


def payoff(legs: List[Dict[str, Any]], lot: int, s: float, t: float, iv: float, fut_t: float) -> float:
    """Strategy P&L in Rs (before charges) at index level s with t years left (t=0 -> expiry intrinsic)."""
    tot = 0.0
    for lg in legs:
        qty = lg["lots"] * lot
        if lg["kind"] == "FUT" and t == 0:
            v = s                                                    # a future settles at the index at expiry
        else:
            v = leg_value(lg, s, t, iv, fut_t if t > 0 else 0.0)
        tot += _sgn(lg) * (v - lg["entry"]) * qty
    return tot


def analyze(legs: List[Dict[str, Any]], *, spot: float, lot: int, t: float, iv: float, fut_t: float, margin_pct: float = 9.0,
            width_pct: float = 12.0, n: int = 241) -> Dict[str, Any]:
    lo, hi = spot * (1 - width_pct / 100), spot * (1 + width_pct / 100)
    xs = [lo + (hi - lo) * i / (n - 1) for i in range(n)]
    exp = [payoff(legs, lot, x, 0.0, iv, fut_t) for x in xs]
    now = [payoff(legs, lot, x, t, iv, fut_t) for x in xs]
    # unbounded tails: compare far away points
    far_hi, far_lo = payoff(legs, lot, spot * 4, 0.0, iv, fut_t), payoff(legs, lot, spot * 0.05, 0.0, iv, fut_t)
    mid_hi = payoff(legs, lot, spot * 2, 0.0, iv, fut_t)
    up_unbounded_profit = far_hi > mid_hi + 1 and far_hi > max(exp)
    up_unbounded_loss = far_hi < mid_hi - 1 and far_hi < min(exp)
    dn_unbounded_profit = far_lo > max(exp) + 1
    dn_unbounded_loss = far_lo < min(exp) - 1
    max_p = None if (up_unbounded_profit or dn_unbounded_profit) else round(max(max(exp), far_hi, far_lo), 0)
    max_l = None if (up_unbounded_loss or dn_unbounded_loss) else round(-min(min(exp), far_hi, far_lo), 0)
    be: List[float] = []
    for i in range(1, n):
        a, b = exp[i - 1], exp[i]
        if a == 0 and i - 1 > 0 or (a < 0 < b) or (a > 0 > b):
            be.append(round(xs[i - 1] + (xs[i] - xs[i - 1]) * (0 - a) / (b - a), 1) if b != a else round(xs[i], 1))
    be = sorted(set(be))
    # probability of profit: risk-neutral lognormal mass where the expiry P&L is positive (cell-wise on a finer grid)
    pop = 0.0
    if t > 0 and iv > 0:
        m = 1200
        gx = [spot * 0.5 + (spot * 1.5) * i / m for i in range(m + 1)]
        cdf = [analytics._cdf((math.log(x / spot) - (analytics.RISK_FREE - iv * iv / 2) * t) / (iv * math.sqrt(t))) for x in gx]
        for i in range(m):
            if payoff(legs, lot, (gx[i] + gx[i + 1]) / 2, 0.0, iv, fut_t) > 0:
                pop += cdf[i + 1] - cdf[i]
    net_prem = sum(-_sgn(lg) * lg["entry"] * lg["lots"] * lot for lg in legs if lg["kind"] != "FUT")     # + credit / - debit
    gd = gg = gt = gv = 0.0
    for lg in legs:
        qty, sg = lg["lots"] * lot, _sgn(lg)
        if lg["kind"] == "FUT":
            gd += sg * qty
        else:
            g = analytics.greeks(lg["kind"], spot, lg["strike"], t, iv)
            gd += sg * g["delta"] * qty; gg += sg * g["gamma"] * qty; gt += sg * g["theta_day"] * qty; gv += sg * g["vega"] * qty
    # margin: futures -> exchange-style % of notional (+ premium of any long options); options only: defined risk -> the worst loss,
    # undefined -> approximate exchange margin on the net naked short exposure
    has_fut = any(lg["kind"] == "FUT" for lg in legs)
    if has_fut:
        margin = sum(lg["lots"] * lot * spot * FUT_MARGIN_PCT / 100 for lg in legs if lg["kind"] == "FUT") + \
            sum(lg["entry"] * lg["lots"] * lot for lg in legs if lg["kind"] != "FUT" and lg["side"] == "BUY")
    elif max_l is not None:
        margin = max_l
    else:
        naked = sum(lg["lots"] for lg in legs if lg["side"] == "SELL") - sum(lg["lots"] for lg in legs if lg["side"] == "BUY")
        margin = max(naked, 0) * lot * spot * margin_pct / 100
    notes: List[str] = []
    if max_l is None:
        notes.append("Loss is theoretically UNLIMITED: a stop-loss is your only protection and can be skipped on a gap.")
    if max_p is None:
        notes.append("Profit is unlimited on one side.")
    if be:
        notes.append("Break-even at expiry: " + ", ".join(f"{b:,.0f}" for b in be) + f". The model gives about {pop * 100:.0f}% chance of finishing profitable.")
    if gt > 0:
        notes.append(f"Time works for you: about Rs {gt:,.0f} per day of decay if nothing moves.")
    elif gt < 0:
        notes.append(f"Time works against you: about Rs {-gt:,.0f} per day of decay if nothing moves.")
    if abs(gd) < 0.1 * lot * sum(lg["lots"] for lg in legs):
        notes.append("Roughly delta-neutral: it profits from the index staying in a range (if short) or from a big move either way (if long), not from direction.")
    if t * 365 < 1:
        notes.append("Expiry is within a day: gamma risk is extreme.")
    return {"xs": [round(x, 1) for x in xs], "expiry_pnl": [round(v, 0) for v in exp], "now_pnl": [round(v, 0) for v in now],
            "spot": round(spot, 2), "max_profit": max_p, "max_loss": max_l, "breakevens": be, "pop_pct": round(pop * 100, 1),
            "net_premium": round(net_prem, 0), "net_credit": net_prem > 0,
            "greeks": {"delta": round(gd, 1), "gamma": round(gg, 3), "theta_day": round(gt, 0), "vega_per_iv_pt": round(gv, 0)},
            "margin": round(margin, 0), "reward_risk": round(max_p / max_l, 2) if max_p and max_l else None, "notes": notes,
            "model": "Black-Scholes, flat IV from India VIX; probability is a risk-neutral model estimate, not a forecast"}
