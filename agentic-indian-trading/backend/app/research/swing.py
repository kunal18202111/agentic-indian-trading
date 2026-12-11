"""Step 4: daily/swing research. Long-only, delivery (CNC), signals at the close, entry at the NEXT open, stops checked on daily lows (gap-aware: a gap
through the stop fills at the open, not the stop). Rules are fixed in code; variants are enumerated by the caller and logged in a TrialLog.
R = net P&L per share / initial risk per share (entry - stop), after delivery costs and slippage on both sides.
Event-risk filter: `blocked(symbol, date)` (owner-supplied calendar: results dates, ex-dates, policy days). It FAILS CLOSED when a calendar is
required but absent. Volatility-scaled sizing: qty = floor(risk_pct*equity / (entry-stop)), capped by cash per slot."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

import numpy as np
import pandas as pd

from .rotation_bt import Costs


@dataclass(frozen=True)
class SwingCfg:
    kind: str = "breakout"            # breakout | pullback
    n: int = 55                       # breakout lookback; pullback exit-high lookback fixed 5
    atr_mult: float = 2.0
    exit_n: int = 20                  # breakout trailing-low exit
    max_hold: int = 60
    regime: bool = True
    event_days: int = 3
    require_calendar: bool = False
    costs: Costs = Costs()


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    pc = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)
    return tr.rolling(n).mean()


def size_position(equity: float, risk_pct: float, entry: float, stop: float, cash_slot: float) -> int:
    risk = entry - stop
    if risk <= 0 or entry <= 0:
        return 0
    return int(max(0, min(equity * risk_pct / risk, cash_slot / entry)))          # floor; never rounds up


def symbol_trades(sym: str, df: pd.DataFrame, up: pd.Series, cfg: SwingCfg, blocked: Optional[Callable[[str, pd.Timestamp], bool]] = None,
                  entry_mask: Optional[pd.Series] = None) -> List[Dict]:
    d = df.dropna(subset=["open", "high", "low", "close"]).copy()
    if len(d) < 260:
        return []
    c, a = d["close"], atr(d)
    sma200 = c.rolling(200).mean()
    if cfg.kind == "breakout":
        sig = (c > c.shift(1).rolling(cfg.n).max()) & (c > sma200)
        trail = c.shift(1).rolling(cfg.exit_n).min()
    else:
        sig = (c > sma200) & (c < c.shift(1)) & (c.shift(1) < c.shift(2)) & (c.shift(2) < c.shift(3))
        trail = None
    if entry_mask is not None:
        sig = entry_mask.reindex(d.index).fillna(False) & (c > sma200)
    upd = up.reindex(d.index).ffill().astype(bool) if cfg.regime else pd.Series(True, index=d.index)
    o, h, l = d["open"].values, d["high"].values, d["low"].values
    out, i, N = [], 200, len(d)
    idx = d.index
    while i < N - 2:
        if not (bool(sig.iloc[i]) and bool(upd.iloc[i]) and not np.isnan(a.iloc[i])):
            i += 1; continue
        if cfg.require_calendar and blocked is None:
            return []
        if blocked is not None and any(blocked(sym, idx[min(i + 1 + k, N - 1)]) for k in range(cfg.event_days + 1)):
            i += 1; continue
        ei = i + 1; entry = o[ei]; stop = entry - cfg.atr_mult * a.iloc[i]
        if stop <= 0 or entry <= stop:
            i += 1; continue
        px, j, why = None, ei, "time"
        while j < N:
            if o[j] <= stop and j > ei:
                px, why = o[j], "gap_stop"; break
            if l[j] <= stop:
                px, why = stop, "stop"; break
            if cfg.kind == "breakout" and j > ei and c.iloc[j] < trail.iloc[j]:
                px, why = c.iloc[j], "trail"; break
            if cfg.kind == "pullback" and j > ei and c.iloc[j] > d["high"].shift(1).rolling(5).max().iloc[j]:
                px, why = c.iloc[j], "bounce"; break
            if j - ei >= cfg.max_hold:
                px = c.iloc[j]; break
            j += 1
        if px is None:
            break                                              # still open at the end of data: excluded, not marked
        k = cfg.costs
        buy_fee = k.order("BUY", entry * 100) + k.slip(entry * 100)
        sell_fee = k.order("SELL", px * 100) + k.slip(px * 100)
        net_ps = (px - entry) - (buy_fee + sell_fee) / 100
        out.append({"sym": sym, "entry_date": idx[ei], "exit_date": idx[j], "entry": float(entry), "stop": float(stop), "exit": float(px), "why": why,
                    "r": float(net_ps / (entry - stop)), "net_ps": float(net_ps), "hold": int(j - ei)})
        i = j + 1
    return out


def clustered_ci(trades: List[Dict], n_boot: int = 3000, seed: int = 11) -> Dict[str, float]:
    """Bootstrap resampling entry-MONTHS (trades in one month share the market's fate), so the CI is not overconfident."""
    if not trades:
        return {"mean": float("nan"), "lo": float("nan"), "hi": float("nan"), "n": 0}
    df = pd.DataFrame(trades); df["m"] = pd.to_datetime(df["entry_date"]).dt.to_period("M")
    g = [x["r"].values for _, x in df.groupby("m")]
    rng = np.random.default_rng(seed); means = []
    for _ in range(n_boot):
        pick = rng.integers(0, len(g), len(g)); means.append(np.concatenate([g[k] for k in pick]).mean())
    return {"mean": float(df["r"].mean()), "lo": float(np.percentile(means, 2.5)), "hi": float(np.percentile(means, 97.5)), "n": len(df), "months": len(g)}


def portfolio(trades: List[Dict], capital: float = 50_000.0, risk_pct: float = 0.01, max_pos: int = 5) -> Dict[str, float]:
    """Chronological portfolio replay with volatility-scaled sizing. Realised P&L only (marks nothing open)."""
    ts = sorted(trades, key=lambda t: t["entry_date"])
    eq, open_, taken, skipped, curve = capital, [], 0, 0, []
    for t in ts:
        for o in [o for o in open_ if o["exit_date"] <= t["entry_date"]]:
            eq += o["pnl"]; open_.remove(o); curve.append(eq)
        if len(open_) >= max_pos:
            skipped += 1; continue
        qty = size_position(eq, risk_pct, t["entry"], t["stop"], eq / max_pos)
        if qty < 1:
            skipped += 1; continue
        open_.append({"exit_date": t["exit_date"], "pnl": qty * t["net_ps"]}); taken += 1
    for o in sorted(open_, key=lambda x: x["exit_date"]):
        eq += o["pnl"]; curve.append(eq)
    c = np.array(curve or [capital])
    dd = float(((c / np.maximum.accumulate(c)) - 1).min() * 100)
    return {"final": float(eq), "ret_pct": (eq / capital - 1) * 100, "taken": taken, "skipped": skipped, "max_dd_pct": dd}
