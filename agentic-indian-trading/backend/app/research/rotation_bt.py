"""Momentum rotation backtest with a point-in-time universe, a delivery cost model, Indian capital-gains tax and a random-selection control.

Rule (fixed before looking at results): at each month-end rank the universe by (price[t-skip] / price[t-lookback] - 1), hold the top N
equal weight; names that stay in the top N are NOT traded (no churn). Optional market filter: benchmark below its 200-day EMA -> all cash.
Signals use data up to the rebalance close; trades happen at THAT close plus slippage (a daily-bar simplification: a real order would fill
next session - run with `exec_lag=1` for the next-close variant).
Costs are per executed order and PARAMETERS (verify against a Groww contract note). Tax rates are PARAMETERS for the 2024-25 regime
(STCG 20%, LTCG 12.5% over Rs 1.25 lakh/FY, +4% cess) and are UNVERIFIED for later years. Losses: short-term losses offset short- then
long-term gains; long-term losses offset long-term gains only; NO carry-forward (conservative). Tax is deducted from the portfolio at each
financial-year end. Dividends are not modelled (price series) and cash earns `cash_yield`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class Costs:
    brokerage_per_order: float = 20.0
    stt_pct: float = 0.10                 # delivery: both sides
    stamp_buy_pct: float = 0.015
    exch_pct: float = 0.00297
    sebi_per_crore: float = 10.0
    gst_pct: float = 18.0
    dp_charge_sell: float = 15.93         # per scrip sold (13.5 + GST), approx
    slip_pct: float = 0.10                # each side
    k: float = 1.0                        # stress multiplier on everything above

    def order(self, side: str, value: float) -> float:
        b = self.brokerage_per_order * self.k
        ex = value * self.exch_pct / 100 * self.k
        sebi = value * self.sebi_per_crore / 1e7 * self.k
        stt = value * self.stt_pct / 100 * self.k
        stamp = value * self.stamp_buy_pct / 100 * self.k if side == "BUY" else 0.0
        dp = self.dp_charge_sell * self.k if side == "SELL" else 0.0
        return b + ex + sebi + stt + stamp + dp + self.gst_pct / 100 * (b + ex + sebi)

    def slip(self, value: float) -> float:
        return value * self.slip_pct / 100 * self.k


@dataclass(frozen=True)
class Tax:
    enabled: bool = True
    stcg: float = 0.20
    ltcg: float = 0.125
    ltcg_exempt: float = 125_000.0
    cess: float = 0.04
    long_days: int = 365


@dataclass(frozen=True)
class RotCfg:
    top_n: int = 20
    lookback: int = 252
    skip: int = 21
    use_filter: bool = True
    capital: float = 1_000_000.0
    cash_yield: float = 0.0
    universe_n: int = 200
    exec_lag: int = 0
    costs: Costs = field(default_factory=Costs)
    tax: Tax = field(default_factory=Tax)


@dataclass
class RotResult:
    equity_pre_tax: pd.Series
    equity: pd.Series                      # after costs AND tax
    monthly_ret: pd.Series                 # after costs and tax
    stats: Dict[str, float]
    log: List[Dict]


def month_ends(idx: pd.DatetimeIndex) -> List[pd.Timestamp]:
    s = pd.Series(idx, index=idx)
    return list(s.groupby([idx.year, idx.month]).last().values)


def fy_of(d: pd.Timestamp) -> int:
    return d.year if d.month >= 4 else d.year - 1


def tax_for_year(realised: List[Tuple[float, bool]], t: Tax) -> float:
    """realised: [(gain, is_long_term)] for ONE financial year."""
    if not t.enabled:
        return 0.0
    st = sum(g for g, lt in realised if not lt); lt_ = sum(g for g, lt in realised if lt)
    if st < 0:                                           # short-term loss offsets long-term gains too
        lt_ += st; st = 0.0
    lt_ = max(lt_, 0.0) if lt_ < 0 else lt_
    base_lt = max(lt_ - t.ltcg_exempt, 0.0)
    return (max(st, 0.0) * t.stcg + base_lt * t.ltcg) * (1 + t.cess)


def run_rotation(prices: pd.DataFrame, universe_fn: Callable[[pd.Timestamp], List[str]], bench: pd.Series, cfg: RotCfg,
                 picker: Optional[Callable[[pd.Timestamp, List[str], int], List[str]]] = None, start: Optional[pd.Timestamp] = None,
                 end: Optional[pd.Timestamp] = None) -> RotResult:
    px = prices.sort_index().ffill()
    idx = px.index
    bench = bench.reindex(idx).ffill()
    up = bench > bench.ewm(span=200, adjust=False).mean()
    reb = [d for d in month_ends(idx) if (start is None or d >= start) and (end is None or d <= end)]
    reb_set = {idx[min(idx.get_loc(d) + cfg.exec_lag, len(idx) - 1)]: d for d in reb}      # execution date -> signal date
    cash, lots, log = cfg.capital, {}, []                  # lots: sym -> [[qty, cost_per_share, buy_date]]
    realised: Dict[int, List[Tuple[float, bool]]] = {}
    tax_paid_total, costs_total, turnover = 0.0, 0.0, 0.0
    eq_pre, eq = {}, {}
    cum_tax = 0.0
    first = None
    days = [d for d in idx if (start is None or d >= start) and (end is None or d <= end)]
    last_fy = fy_of(days[0]) if days else None
    daily_y = (1 + cfg.cash_yield) ** (1 / 252) - 1

    def value(d) -> float:
        return cash + sum(q * px.at[d, s] for s, ls in lots.items() for q, _, _ in ls if not np.isnan(px.at[d, s]))

    for d in days:
        fy = fy_of(d)
        if fy != last_fy:                                  # a financial year closed: settle its tax from cash (or by trimming nothing: cash can go negative = a liability)
            tx = tax_for_year(realised.pop(last_fy, []), cfg.tax)
            cash -= tx; tax_paid_total += tx; cum_tax += tx; last_fy = fy
        cash *= 1 + daily_y if cash > 0 else 1
        if d in reb_set:
            sig = reb_set[d]
            i = idx.get_loc(sig)
            if i >= cfg.lookback:
                uni = [s for s in universe_fn(sig) if s in px.columns]
                lb, sk = idx[i - cfg.lookback], idx[i - cfg.skip]
                mom = (px.loc[sk, uni] / px.loc[lb, uni] - 1).replace([np.inf, -np.inf], np.nan).dropna()
                if cfg.use_filter and not bool(up.loc[sig]):
                    target: List[str] = []
                elif picker is not None:
                    target = picker(sig, list(mom.index), cfg.top_n)
                else:
                    target = list(mom.sort_values(ascending=False).index[:cfg.top_n])
                held = set(lots)
                for s in sorted(held - set(target)):                        # sell what dropped out
                    p = float(px.at[d, s]); qty = sum(q for q, _, _ in lots[s])
                    v = qty * p; fee = cfg.costs.order("SELL", v) + cfg.costs.slip(v)
                    proceeds = v - fee
                    left, basis_total = proceeds, 0.0
                    for q, c, bd in lots[s]:
                        share = q / qty
                        gain = proceeds * share - q * c
                        realised.setdefault(fy_of(d), []).append((gain, (d - bd).days > cfg.tax.long_days))
                    cash += proceeds; costs_total += fee; turnover += v; lots.pop(s)
                new = [s for s in target if s not in lots]
                if new:
                    equity_now = value(d)
                    per = equity_now / max(cfg.top_n, 1)
                    for s in new:
                        p = float(px.at[d, s])
                        if np.isnan(p) or p <= 0:
                            continue
                        spend = min(per, cash)
                        qty = int(spend / (p * (1 + cfg.costs.slip_pct / 100 * cfg.costs.k) * 1.003))
                        if qty <= 0:
                            continue
                        v = qty * p; fee = cfg.costs.order("BUY", v) + cfg.costs.slip(v)
                        if v + fee > cash:
                            continue
                        cash -= v + fee; costs_total += fee; turnover += v
                        lots[s] = [[qty, (v + fee) / qty, d]]
                log.append({"date": str(d.date()), "hold": sorted(lots), "cash": round(cash), "n": len(lots)})
        v = value(d)
        eq[d] = v
        eq_pre[d] = v + cum_tax                          # same path with the tax paid so far added back (pre-tax approximation)
    eq_s, eq_p = pd.Series(eq), pd.Series(eq_pre)
    # taxes for the final, still-open FY are NOT deducted (unrealised); realised gains in it are settled so the end value is comparable
    tx_last = tax_for_year(realised.get(last_fy, []), cfg.tax)
    if len(eq_s):
        eq_s.iloc[-1] -= tx_last; tax_paid_total += tx_last
    m = eq_s.resample("ME").last().pct_change().dropna()
    yrs = max((eq_s.index[-1] - eq_s.index[0]).days / 365.25, 1e-9) if len(eq_s) > 1 else 1.0
    b = bench.reindex(eq_s.index).ffill()
    stats = {"final": float(eq_s.iloc[-1]) if len(eq_s) else cfg.capital, "cagr_pct": ((eq_s.iloc[-1] / eq_s.iloc[0]) ** (1 / yrs) - 1) * 100 if len(eq_s) > 1 else 0.0,
             "max_dd_pct": float(((eq_s / eq_s.cummax()) - 1).min() * 100) if len(eq_s) else 0.0,
             "cagr_pre_tax_pct": ((eq_p.iloc[-1] / eq_p.iloc[0]) ** (1 / yrs) - 1) * 100 if len(eq_p) > 1 else 0.0,
             "bench_cagr_pct": ((b.iloc[-1] / b.iloc[0]) ** (1 / yrs) - 1) * 100 if len(b) > 1 else 0.0,
             "bench_max_dd_pct": float(((b / b.cummax()) - 1).min() * 100) if len(b) else 0.0,
             "costs_total": costs_total, "tax_total": tax_paid_total, "turnover_per_year_pct": turnover / cfg.capital / yrs * 100, "years": yrs}
    return RotResult(eq_p, eq_s, m, stats, log)


def random_control(prices, universe_fn, bench, cfg: RotCfg, seeds: int = 30, **kw) -> List[float]:
    """Same universe, costs, tax, filter and turnover mechanics, but the N names are drawn at random. If momentum cannot beat THIS,
    the ranking adds nothing and the 'strategy' is just being long Indian equities with extra fees."""
    out = []
    for sd in range(seeds):
        rng = np.random.default_rng(sd)
        pick = lambda sig, names, n, rng=rng: list(rng.choice(names, size=min(n, len(names)), replace=False)) if names else []
        out.append(run_rotation(prices, universe_fn, bench, cfg, picker=pick, **kw).stats["cagr_pct"])
    return out
