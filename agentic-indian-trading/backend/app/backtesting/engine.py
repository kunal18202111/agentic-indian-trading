"""Event-driven intraday backtester on 5-minute bars.

Shares code with live trading: the SAME Strategy classes, RiskEngine (sizing and all limits), exit rules and cost model.
No look-ahead: signals use completed bars only (indicators are causal), entries fill at the NEXT bar's open plus
slippage, and when a stop and a target fall inside one bar the STOP is assumed to hit first.
Survivorship caveat: the universe is today's liquid names, so results are optimistic; treat them as upper bounds."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from ..config import TradingConfig
from ..market_data.sectors import sector_of
from ..portfolio.exit_rules import evaluate_exit
from ..risk.engine import PortfolioState, RiskEngine
from ..strategies import indicators as ind
from ..strategies.base import Strategy
from ..trading import costs
from ..trading.types import MarketContext, Position, Quote, RawSignal, TradeProposal

IST = ZoneInfo("Asia/Kolkata")
BAR = timedelta(minutes=5)


class RandomEntry(Strategy):
    """Baseline: enters at random in the allowed window with the same stop/target structure. If a real strategy
    cannot beat this on the same data, it has no demonstrated edge."""
    name = "random"
    min_bars = 30

    def __init__(self, prob: float, seed: int, stop_pcts=None):
        self.prob, self.rng = prob, np.random.default_rng(seed)
        self.stop_pcts = list(stop_pcts or [])          # stop distances (% of price) sampled from the real strategy

    def evaluate(self, symbol, df, ctx, cfg):
        bar = self._ready(df, ctx, cfg)
        if bar is None or self.rng.random() > self.prob:
            return None
        px = float(bar["close"])
        stop = px * (1 - float(self.rng.choice(self.stop_pcts)) / 100) if self.stop_pcts else px - 1.5 * float(bar["atr"])
        return self._build(symbol, df, stop, ["random baseline"])


@dataclass
class BacktestResult:
    trades: pd.DataFrame
    daily: pd.Series
    config: TradingConfig
    days: int
    metrics: Dict[str, float] = field(default_factory=dict)


def regime_from_index(idx_df: Optional[pd.DataFrame], ts: pd.Timestamp, breadth: float) -> MarketContext:
    if idx_df is None:
        return MarketContext("SIDEWAYS", 0.0, breadth, data_ok=True)
    d = idx_df[idx_df.index <= ts]
    day = d[d.index.date == ts.date()]
    if len(day) < 6:
        return MarketContext("SIDEWAYS", 0.0, breadth, data_ok=True)
    vwap = ind.session_vwap(day).iloc[-1]
    e9, e20 = ind.ema(d["close"], 9).iloc[-1], ind.ema(d["close"], 20).iloc[-1]
    c = float(day["close"].iloc[-1]); chg = (c / float(day["open"].iloc[0]) - 1) * 100
    if c > vwap and e9 > e20 and chg > 0.1 and breadth >= 0.45:
        reg = "BULLISH"
    elif c < vwap and e9 < e20 and chg < -0.1 and breadth <= 0.55:
        reg = "BEARISH"
    else:
        reg = "SIDEWAYS"
    return MarketContext(reg, chg, breadth, data_ok=True)


class Backtester:
    def __init__(self, cfg: TradingConfig, risk: Optional[RiskEngine] = None):
        self.cfg, self.risk = cfg, risk or RiskEngine()

    def run(self, frames: Dict[str, pd.DataFrame], strategies: List[Strategy], index_df: Optional[pd.DataFrame] = None,
            slippage_mult: float = 1.0, on_close=None, cost_mult: float = 1.0) -> BacktestResult:
        cfg = self.cfg                                   # the risk gate always uses the configured assumptions
        data = {s: ind.add_all(df) for s, df in frames.items()}
        turnover = {s: float((df["close"] * df["volume"]).groupby(df.index.date).sum().mean() / 1e7) for s, df in frames.items()}
        stamps = sorted(set().union(*[set(d.index) for d in data.values()]))
        slip = cfg.slippage_pct * slippage_mult / 100      # stress multiplies FILL slippage only
        positions: Dict[str, Position] = {}
        pending: Dict[str, tuple] = {}
        trades: List[dict] = []
        cum_net, peak, realized_today, realized_week = 0.0, cfg.capital, 0.0, 0.0
        day = week = None
        halted = False

        def state(now) -> PortfolioState:
            invested = sum(p.qty * p.entry for p in positions.values())
            return PortfolioState(cash=cfg.capital + cum_net - invested, positions=list(positions.values()),
                                  realized_today=realized_today, realized_week=realized_week, peak_equity=peak,
                                  day_halted=halted)

        def close(pos: Position, px: float, ts, reason: str):
            nonlocal cum_net, peak, realized_today, realized_week
            px = px * (1 + slip) if pos.short else px * (1 - slip)          # a short buys back (pays up); a long sells (gives up)
            gross = ((pos.entry - px) if pos.short else (px - pos.entry)) * pos.qty
            ch = pos.entry_charges + costs.charges("BUY" if pos.short else "SELL", pos.qty, px) * cost_mult
            net = gross - ch
            cum_net += net; realized_today += net; realized_week += net
            peak = max(peak, cfg.capital + cum_net)
            trades.append({"symbol": pos.symbol, "strategy": pos.strategy, "entry_ts": pos.entry_ts, "exit_ts": ts,
                           "qty": pos.qty, "entry": pos.entry, "exit": px, "gross": gross, "charges": ch, "net": net,
                           "reason": reason, "notional": pos.qty * pos.entry, "side": pos.side,
                           "risk": pos.qty * pos.r, "r": (net / (pos.qty * pos.r)) if pos.r > 0 and pos.qty else None})   # R = net result / initial risk
            positions.pop(pos.symbol, None)
            if on_close:                                   # lets a learner see each closed trade before later entries
                on_close(trades[-1])

        for ts in stamps:
            end = (ts + BAR).to_pydatetime()
            if day != ts.date():
                day, realized_today, halted = ts.date(), 0.0, False
                wk = (ts - pd.Timedelta(days=ts.weekday())).date()
                if wk != week:
                    week, realized_week = wk, 0.0
            # --- 1. fills of entries decided on the previous bar ---
            for sym in list(pending):
                if ts not in data[sym].index:
                    continue
                sig, qty = pending.pop(sym)
                bar = data[sym].loc[ts]
                short = sig.side == "SHORT"
                fill = float(bar["open"]) * (1 - slip if short else 1 + slip)
                gapped = (fill >= sig.stop or fill < sig.entry * 0.995) if short else (fill <= sig.stop or fill > sig.entry * 1.005)
                if halted or gapped or sym in positions:
                    continue                                    # gapped through the stop / chased: skip
                positions[sym] = Position(sym, sig.strategy, qty, fill, sig.stop, sig.target, ts.to_pydatetime(), sig.stop,
                                          sector_of(sym), "; ".join(sig.reasons), last_price=fill, high_water=fill,
                                          entry_charges=costs.charges("SELL" if short else "BUY", qty, fill) * cost_mult, side=sig.side)
            # --- 2. manage open positions on this (completed) bar ---
            for sym, pos in list(positions.items()):
                if ts not in data[sym].index:
                    continue
                bar = data[sym].loc[ts]
                if pos.short:
                    if bar["high"] >= pos.stop:
                        close(pos, max(float(bar["open"]), pos.stop), end, "stop-loss" if pos.stop > pos.entry else "trailing-stop"); continue
                    if bar["low"] <= pos.target:
                        close(pos, min(float(bar["open"]), pos.target), end, "target"); continue
                elif bar["low"] <= pos.stop:
                    close(pos, min(float(bar["open"]), pos.stop), end, "stop-loss" if pos.stop < pos.entry else "trailing-stop"); continue
                elif bar["high"] >= pos.target:
                    close(pos, max(float(bar["open"]), pos.target), end, "target"); continue
                pos.last_price = float(bar["close"])
                d = evaluate_exit(pos, float(bar["close"]), end.astimezone(IST), cfg, bar)
                if d.exit:
                    close(pos, float(bar["close"]), end, d.reason)
                elif d.new_stop and ((d.new_stop < pos.stop) if pos.short else (d.new_stop > pos.stop)):
                    pos.stop = d.new_stop
            # --- 3. new signals on bars that just closed ---
            if halted or end.astimezone(IST).time() >= cfg.t("no_new_entries_after"):
                pass
            else:
                bars_now = [s for s in data if ts in data[s].index]
                up = sum(1 for s in bars_now if data[s].loc[ts]["close"] > data[s][data[s].index.date == ts.date()]["open"].iloc[0])
                ctx = regime_from_index(index_df, ts, up / len(bars_now) if bars_now else 0.5)
                found = []
                for sym in bars_now:
                    if sym in positions or sym in pending:
                        continue
                    df = data[sym]
                    i = df.index.get_loc(ts)
                    for st in strategies:
                        sg = st.evaluate(sym, df.iloc[:i + 1], ctx, cfg)
                        if sg:
                            row = df.iloc[i]
                            found.append((float(row["adx"]) / 40 + float(row["rvol"] or 0), sg))
                for _, sg in sorted(found, key=lambda x: -x[0]):
                    st_ = state(end)
                    q = Quote(sg.symbol, sg.entry, end.astimezone(IST), source="backtest")
                    rd = self.risk.decide(TradeProposal(sg, sector_of(sg.symbol), turnover[sg.symbol], q), st_, cfg,
                                          end.astimezone(IST))
                    if rd.halt:
                        halted = True
                    if rd.approved:
                        # reserve the slot so later signals this bar respect max positions / cash
                        pending[sg.symbol] = (sg, rd.qty)
                        positions[f"__r_{sg.symbol}"] = Position(sg.symbol, sg.strategy, rd.qty, sg.entry, sg.stop, sg.target,
                                                                  end, sg.stop, sector_of(sg.symbol), side=sg.side)
                for k in [k for k in positions if k.startswith("__r_")]:
                    positions.pop(k)
        # anything still open at the end of data is closed at its last price (should not happen: square-off)
        for sym, pos in list(positions.items()):
            close(pos, pos.last_price or pos.entry, stamps[-1].to_pydatetime(), "end-of-data")
        df = pd.DataFrame(trades)
        days = len({t.date() for t in stamps})
        daily = (df.groupby(pd.to_datetime(df["exit_ts"]).dt.date)["net"].sum() if len(df) else pd.Series(dtype=float))
        res = BacktestResult(df, daily, cfg, days)
        res.metrics = compute_metrics(res)
        return res


def compute_metrics(r: BacktestResult) -> Dict[str, float]:
    cap, t = r.config.capital, r.trades
    if t.empty:
        return {"trades": 0, "net_pnl": 0.0, "return_pct": 0.0, "win_rate": 0.0, "profit_factor": 0.0, "expectancy": 0.0,
                "sharpe": 0.0, "sortino": 0.0, "max_drawdown_pct": 0.0, "charges": 0.0, "turnover": 0.0, "avg_win": 0.0,
                "avg_loss": 0.0, "cagr_pct": 0.0, "days": r.days}
    net = t["net"].values
    wins, losses = net[net > 0], net[net <= 0]
    all_days = pd.Series(0.0, index=pd.Index(sorted({d for d in r.daily.index}), name="d"))
    daily = r.daily.reindex(all_days.index).fillna(0.0)
    eq = cap + np.cumsum(daily.values)
    peak = np.maximum.accumulate(np.concatenate([[cap], eq]))[1:]
    dd = float(((eq - peak) / peak).min() * 100)
    sd = float(daily.std(ddof=1)) if len(daily) > 1 else 0.0
    down = daily[daily < 0].std(ddof=1) if (daily < 0).sum() > 1 else 0.0
    total_ret = net.sum() / cap
    cagr = ((1 + total_ret) ** (252 / max(r.days, 1)) - 1) * 100 if total_ret > -1 else -100.0
    return {"trades": int(len(net)), "net_pnl": round(float(net.sum()), 2), "return_pct": round(total_ret * 100, 2),
            "win_rate": round(len(wins) / len(net) * 100, 1),
            "profit_factor": round(float(wins.sum() / -losses.sum()), 2) if losses.sum() < 0 else float("inf"),
            "expectancy": round(float(net.mean()), 2),
            "sharpe": round(float(daily.mean() / sd * math.sqrt(252)), 2) if sd > 0 else 0.0,
            "sortino": round(float(daily.mean() / down * math.sqrt(252)), 2) if down else 0.0,
            "max_drawdown_pct": round(dd, 2), "charges": round(float(t["charges"].sum()), 2),
            "turnover": round(float(t["notional"].sum()), 0), "avg_win": round(float(wins.mean()), 2) if len(wins) else 0.0,
            "avg_loss": round(float(losses.mean()), 2) if len(losses) else 0.0, "cagr_pct": round(cagr, 1), "days": r.days}
