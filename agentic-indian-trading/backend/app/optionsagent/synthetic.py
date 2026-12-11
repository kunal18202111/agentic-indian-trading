"""Synthetic market for testing the HARNESS (not for finding edges): a seeded intraday random walk with optional multi-day trend
regimes, Black-Scholes option chains with a real-looking spread, daily history and a VIX history. If the harness finds an 'edge' in the
trend-free version, the harness is broken - that is exactly what the tests assert."""
from __future__ import annotations

import math
from datetime import date, datetime, time as dtime, timedelta
from typing import Dict, List, Tuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from ..brokers.groww.fno import Chain, InstrumentMaster, OptionContract
from .replay import Snap, make_snap

IST = ZoneInfo("Asia/Kolkata")
N_ = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))
n_ = lambda x: math.exp(-x * x / 2) / math.sqrt(2 * math.pi)


def bs(kind: str, S: float, K: float, t: float, iv: float) -> Tuple[float, float, float]:
    t = max(t, 1e-6)
    d1 = (math.log(S / K) + 0.5 * iv * iv * t) / (iv * math.sqrt(t)); d2 = d1 - iv * math.sqrt(t)
    px = S * N_(d1) - K * N_(d2) if kind == "CE" else K * N_(-d2) - S * N_(-d1)
    return px, (N_(d1) if kind == "CE" else N_(d1) - 1), n_(d1) / (S * iv * math.sqrt(t))


def weekdays_back(end: date, n: int) -> List[date]:
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def next_tuesdays(d: date, k: int = 3) -> List[date]:
    first = d + timedelta(days=(1 - d.weekday()) % 7)
    return [first + timedelta(days=7 * i) for i in range(k)]


def symbol(u: str, exp: date, strike: float, kind: str) -> str:
    return f"{u}{exp:%d%b%y}{int(strike)}{kind}".upper()


class SynthMarket:
    def __init__(self, days: int = 8, hist_days: int = 120, seed: int = 1, trend: float = 0.0, regime_len: int = 15,
                 vol_day: float = 0.008, iv: float = 0.14, spread: float = 0.006, start: float = 24000.0, end: date = date(2026, 12, 4),
                 u: str = "NIFTY"):
        self.u, self.iv0, self.spread = u, iv, spread
        rng = np.random.default_rng(seed)
        all_days = weekdays_back(end, days + hist_days)
        sig_min = vol_day / math.sqrt(375)
        px, rows, sign = start, [], 1.0
        for di, d in enumerate(all_days):
            if di % regime_len == 0:
                sign = rng.choice([-1.0, 1.0])
            drift = sign * trend * 0.3 * vol_day / 375                  # trend=1 -> a persistent 0.3 sigma_day drift per day for the whole regime
            for m in range(375):
                ts = datetime.combine(d, dtime(9, 15), tzinfo=IST) + timedelta(minutes=m)
                r = rng.normal(drift, sig_min)
                o = px; px = px * math.exp(r)
                hi, lo = max(o, px) * (1 + abs(rng.normal(0, sig_min / 4))), min(o, px) * (1 - abs(rng.normal(0, sig_min / 4)))
                rows.append((ts, o, hi, lo, px, 0.0))
        self.m1 = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"]).set_index("ts")
        self.days = all_days[hist_days:]
        self.hist_days = all_days[:hist_days]
        g = self.m1.groupby(self.m1.index.date)
        self.daily = pd.DataFrame({"open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(), "close": g["close"].last()})
        self.daily.index = pd.to_datetime(self.daily.index).tz_localize(IST)
        self.vix_hist = list(np.clip(rng.normal(iv * 100, 2.5, hist_days + 5), 8, 30))
        self.iv_day = {d: float(np.clip(rng.normal(iv * 100, 2.5), 8, 30)) / 100 for d in all_days}      # IV level varies by day -> IV rank varies
        self._cache: Dict[Tuple, Tuple[pd.DataFrame, pd.DataFrame]] = {}
        self.master = self._master()

    def _master(self) -> InstrumentMaster:
        exps = {e for d in self.days for e in next_tuesdays(d)}
        lo, hi = int(self.m1["close"].min() // 50 * 50) - 1500, int(self.m1["close"].max() // 50 * 50) + 1500
        rows = [dict(exchange="NSE", trading_symbol=symbol(self.u, e, k, kind), underlying_symbol=self.u, instrument_type=kind, segment="FNO",
                     expiry_date=e.isoformat(), strike_price=k, lot_size=65, tick_size=0.05, freeze_quantity=1801, buy_allowed=1,
                     sell_allowed=1, is_reserved=0) for e in exps for k in range(lo, hi + 1, 50) for kind in ("CE", "PE")]
        return InstrumentMaster(pd.DataFrame(rows))

    # ---- feeds for the pipeline ----
    def bars_fn(self, u: str, now: datetime):
        key = (now.date(), now.hour, now.minute // 5)
        if key not in self._cache:
            upto = self.m1.loc[:now - timedelta(minutes=1)]
            ohlc = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
            m5 = upto.resample("5min", closed="left", label="left").agg(ohlc).dropna(subset=["close"]).tail(400)
            m15 = upto.resample("15min", closed="left", label="left").agg(ohlc).dropna(subset=["close"]).tail(200)
            self._cache = {key: (m5, m15)}
        m5, m15 = self._cache[key]
        daily = self.daily[self.daily.index.date < now.date()]
        return daily, m15, m5

    def iv_hist_fn(self, u: str) -> List[float]:
        return self.vix_hist

    # ---- chains ----
    def chain(self, now: datetime, exp: date, spot: float) -> Chain:
        t = max(((datetime.combine(exp, dtime(15, 30), tzinfo=IST) - now).total_seconds()) / 86400 / 365, 1e-5)
        step, base = 50, round(spot / 50) * 50
        cs = []
        for k in range(base - 700, base + 701, step):
            for kind in ("CE", "PE"):
                iv = self.iv_day.get(now.date(), self.iv0) * (1 + 0.04 * abs(k - spot) / 500)
                px, d, g = bs(kind, spot, k, t, iv)
                if px < 0.5:
                    continue
                h = max(px * self.spread / 2, 0.05)
                cs.append(OptionContract(symbol(self.u, exp, k, kind), kind, float(k), ltp=round(px, 2), bid=round(max(px - h, 0.05), 2),
                                         ask=round(px + h, 2), oi=80_000, volume=30_000, iv=iv * 100, delta=d, gamma=g))
        return Chain(self.u, exp.isoformat(), spot, cs, now.astimezone(ZoneInfo("UTC")))

    def snapshots(self) -> List[Snap]:
        out = []
        day_set = set(self.days)
        for ts, row in self.m1.iterrows():
            if ts.date() not in day_set:
                continue
            spot = float(row["close"])
            chains = {self.u: {e.isoformat(): self.chain(ts, e, spot) for e in next_tuesdays(ts.date())}}
            out.append(make_snap(ts, chains))
        return out
