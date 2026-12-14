"""Pre-trade and live analysis of an index option position: greeks, break-even, probability of profit, expected move,
risk/reward, margin, a P&L scenario grid, and plain-language consequences. Everything is MODEL based (Black-Scholes from the
index level and India VIX) because no real option chain is available. Probabilities are risk-neutral lognormal estimates,
not forecasts: they say what the model prices in, not what will happen."""
from __future__ import annotations

import math
from typing import Any, Dict, List

RISK_FREE = 0.065
SQRT2PI = math.sqrt(2 * math.pi)


def _cdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _pdf(x: float) -> float:
    return math.exp(-x * x / 2) / SQRT2PI


def price(kind: str, s: float, k: float, t: float, sig: float, r: float = RISK_FREE) -> float:
    if t <= 0 or sig <= 0:
        return max(0.0, (s - k) if kind == "CE" else (k - s))
    d1 = (math.log(s / k) + (r + sig * sig / 2) * t) / (sig * math.sqrt(t))
    d2 = d1 - sig * math.sqrt(t)
    if kind == "CE":
        return s * _cdf(d1) - k * math.exp(-r * t) * _cdf(d2)
    return k * math.exp(-r * t) * _cdf(-d2) - s * _cdf(-d1)


def greeks(kind: str, s: float, k: float, t: float, sig: float, r: float = RISK_FREE) -> Dict[str, float]:
    """Per one unit of the underlying: delta; gamma per 1 index point; theta per calendar day (premium points);
    vega per 1 volatility point (1% IV)."""
    if t <= 0 or sig <= 0:
        itm = (s > k) if kind == "CE" else (s < k)
        return {"delta": (1.0 if kind == "CE" else -1.0) if itm else 0.0, "gamma": 0.0, "theta_day": 0.0, "vega": 0.0}
    st = sig * math.sqrt(t)
    d1 = (math.log(s / k) + (r + sig * sig / 2) * t) / st
    d2 = d1 - st
    delta = _cdf(d1) if kind == "CE" else _cdf(d1) - 1
    gamma = _pdf(d1) / (s * st)
    base = -s * _pdf(d1) * sig / (2 * math.sqrt(t))
    theta = base - r * k * math.exp(-r * t) * _cdf(d2) if kind == "CE" else base + r * k * math.exp(-r * t) * _cdf(-d2)
    vega = s * _pdf(d1) * math.sqrt(t) / 100
    return {"delta": delta, "gamma": gamma, "theta_day": theta / 365, "vega": vega}


def prob_above(level: float, s: float, t: float, sig: float, r: float = RISK_FREE) -> float:
    """Risk-neutral P(S_T > level)."""
    if t <= 0 or sig <= 0:
        return 1.0 if s > level else 0.0
    d2 = (math.log(s / level) + (r - sig * sig / 2) * t) / (sig * math.sqrt(t))
    return _cdf(d2)


def analyze(*, kind: str, side: str, spot: float, strike: float, t: float, iv: float, entry: float, lot: int, lots: int,
            stop: float, target: float, spread_half: float = 0.0, margin_pct: float = 9.0, hours_ahead: float = 2.0) -> Dict[str, Any]:
    """side is BUY (long option) or SELL (short option). `entry` is the fill premium. P&L figures are in Rs, before charges."""
    qty = lot * lots
    sgn = 1 if side == "BUY" else -1
    g = greeks(kind, spot, strike, t, iv)
    pos_delta, pos_theta, pos_vega, pos_gamma = (sgn * g["delta"] * qty, sgn * g["theta_day"] * qty, sgn * g["vega"] * qty, sgn * g["gamma"] * qty)
    be = strike + entry if kind == "CE" else strike - entry
    p_be = prob_above(be, spot, t, iv)
    p_ce_win = p_be if kind == "CE" else 1 - p_be                  # P(finishing beyond break-even, in the option's favour)
    pop = p_ce_win if side == "BUY" else 1 - p_ce_win              # seller wins when it does NOT get there
    exp_move = spot * iv * math.sqrt(max(t, 0))
    day_move = spot * iv * math.sqrt(1 / 365)
    loss_at_stop = (entry - stop) * qty if side == "BUY" else (stop - entry) * qty
    gain_at_target = (target - entry) * qty if side == "BUY" else (entry - target) * qty
    rr = gain_at_target / loss_at_stop if loss_at_stop > 0 else None
    margin = entry * qty if side == "BUY" else margin_pct / 100 * spot * qty
    max_loss = entry * qty if side == "BUY" else None             # None = theoretically unlimited
    # scenario grid: index move x (now | after `hours_ahead` hours) x IV shift
    t2 = max(t - hours_ahead / (365 * 24), 0)
    rows: List[Dict[str, Any]] = []
    def pnl(s2: float, t2_: float, iv2: float) -> float:
        return round((price(kind, s2, strike, t2_, max(iv2, 0.01)) - entry) * sgn * qty, 0)
    for mv in (-2.0, -1.0, -0.5, 0.0, 0.5, 1.0, 2.0):
        s2 = spot * (1 + mv / 100)
        rows.append({"move_pct": mv, "spot": round(s2, 1), "now": pnl(s2, t, iv), f"after_{int(hours_ahead)}h": pnl(s2, t2, iv),
                     "iv_down_3": pnl(s2, t, iv - 0.03), "iv_up_3": pnl(s2, t, iv + 0.03)})
    notes: List[str] = []
    days = t * 365
    if side == "BUY":
        notes.append(f"You pay Rs {entry * qty:,.0f} and that is the most you can lose. You need the index beyond {be:,.0f} at expiry to profit "
                     f"(model chance {pop * 100:.0f}%); before expiry you profit sooner if it moves fast in your direction.")
        notes.append(f"Time decay costs about Rs {abs(pos_theta):,.0f} per day (about Rs {abs(pos_theta) / 6.25:,.0f} per trading hour) if nothing moves.")
    else:
        notes.append(f"You collect about Rs {entry * qty:,.0f} of premium. The profit is capped at that, but the loss is theoretically unlimited: "
                     f"the stop at {stop} limits it to about Rs {loss_at_stop:,.0f} only if the market trades through it (gaps can skip it).")
        notes.append(f"Time decay earns you about Rs {abs(pos_theta):,.0f} per day if nothing moves; model chance the option expires without value to you "
                     f"losing is {pop * 100:.0f}%.")
        notes.append(f"Estimated margin blocked Rs {margin:,.0f} (approximation, the real SPAN + exposure margin differs).")
    if days < 1.0:
        notes.append("Expiry is within a day: gamma is extreme and the premium can move 30-50% on a small index move. Treat it as a gamble, not a trade.")
    elif days < 3:
        notes.append("Few days to expiry: decay is fast and moves are amplified.")
    if spread_half and entry > 0 and spread_half / entry > 0.02:
        notes.append(f"The bid-ask spread costs about {spread_half / entry * 100:.1f}% of the premium on each side; you start the trade that far down.")
    if rr is not None and rr < 1.5:
        notes.append(f"Reward:risk is only {rr:.2f}. With a model win chance near {pop * 100:.0f}% this needs luck, not edge.")
    notes.append(f"A 1-standard-deviation move to expiry is about {exp_move:,.0f} points ({exp_move / spot * 100:.1f}%); about {day_move:,.0f} per day.")
    return {"side": side, "kind": kind, "strike": strike, "days_to_expiry": round(days, 2), "iv_pct": round(iv * 100, 2),
            "per_unit": {k: round(v, 5) for k, v in g.items()},
            "position": {"delta": round(pos_delta, 1), "gamma": round(pos_gamma, 3), "theta_day": round(pos_theta, 0), "vega_per_iv_pt": round(pos_vega, 0)},
            "breakeven": round(be, 1), "pop_pct": round(pop * 100, 1), "expected_move": round(exp_move, 1), "expected_day_move": round(day_move, 1),
            "loss_at_stop": round(loss_at_stop, 0), "gain_at_target": round(gain_at_target, 0), "reward_risk": round(rr, 2) if rr else None,
            "max_loss": round(max_loss, 0) if max_loss is not None else None, "margin": round(margin, 0),
            "scenarios": rows, "scenario_hours": int(hours_ahead), "notes": notes,
            "model": "Black-Scholes from index level and India VIX; probabilities are risk-neutral model estimates, not forecasts"}
