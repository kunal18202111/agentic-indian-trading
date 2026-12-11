"""Technical indicators in plain pandas. All are causal (value at bar t uses data up to t only)."""
from __future__ import annotations

import numpy as np
import pandas as pd


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n).mean()


def rsi(s: pd.Series, n: int = 14) -> pd.Series:
    d = s.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return (100 - 100 / (1 + up / dn.replace(0, np.nan))).fillna(50)


def macd(s: pd.Series, fast: int = 12, slow: int = 26, sig: int = 9):
    line = ema(s, fast) - ema(s, slow)
    signal = ema(line, sig)
    return line, signal, line - signal


def true_range(df: pd.DataFrame) -> pd.Series:
    pc = df["close"].shift()
    return pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    return true_range(df).ewm(alpha=1 / n, adjust=False).mean()


def adx(df: pd.DataFrame, n: int = 14) -> pd.Series:
    up, dn = df["high"].diff(), -df["low"].diff()
    plus = np.where((up > dn) & (up > 0), up, 0.0)
    minus = np.where((dn > up) & (dn > 0), dn, 0.0)
    a = atr(df, n)
    pdi = 100 * pd.Series(plus, index=df.index).ewm(alpha=1 / n, adjust=False).mean() / a
    mdi = 100 * pd.Series(minus, index=df.index).ewm(alpha=1 / n, adjust=False).mean() / a
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return dx.ewm(alpha=1 / n, adjust=False).mean().fillna(0)


def bollinger(s: pd.Series, n: int = 20, k: float = 2.0):
    mid = sma(s, n)
    sd = s.rolling(n).std()
    return mid + k * sd, mid, mid - k * sd


def supertrend(df: pd.DataFrame, n: int = 10, mult: float = 3.0):
    """Returns (line, direction) with direction +1 up-trend / -1 down-trend."""
    a = atr(df, n).values
    hl2 = ((df["high"] + df["low"]) / 2).values
    close = df["close"].values
    ub, lb = hl2 + mult * a, hl2 - mult * a
    fub, flb = ub.copy(), lb.copy()
    st = np.full(len(df), np.nan)
    direction = np.ones(len(df))
    for i in range(1, len(df)):
        fub[i] = ub[i] if (ub[i] < fub[i - 1] or close[i - 1] > fub[i - 1]) else fub[i - 1]
        flb[i] = lb[i] if (lb[i] > flb[i - 1] or close[i - 1] < flb[i - 1]) else flb[i - 1]
        if direction[i - 1] == 1:
            direction[i] = -1 if close[i] < flb[i] else 1
        else:
            direction[i] = 1 if close[i] > fub[i] else -1
        st[i] = flb[i] if direction[i] == 1 else fub[i]
    return pd.Series(st, index=df.index), pd.Series(direction, index=df.index)


def session_vwap(df: pd.DataFrame) -> pd.Series:
    tp = (df["high"] + df["low"] + df["close"]) / 3
    day = pd.Series(df.index.date, index=df.index)
    vwap = (tp * df["volume"]).groupby(day).cumsum() / df["volume"].groupby(day).cumsum().replace(0, np.nan)
    # Indices (e.g. the NIFTY index) carry zero volume, which made VWAP NaN and the market regime permanently SIDEWAYS.
    # Fall back to the equal-weighted session mean of the typical price when there is no volume.
    return vwap.fillna(tp.groupby(day).expanding().mean().reset_index(level=0, drop=True))


def relative_volume(df: pd.DataFrame, n: int = 20) -> pd.Series:
    return df["volume"] / df["volume"].rolling(n).mean().shift()


def pivots(df: pd.DataFrame, k: int = 3, lookback: int = 150):
    """Swing-high / swing-low support and resistance, nearest first, relative to the last close."""
    x = df.tail(lookback)
    hi, lo = x["high"].values, x["low"].values
    res, sup = [], []
    for i in range(k, len(x) - k):
        if hi[i] == hi[i - k:i + k + 1].max():
            res.append(float(hi[i]))
        if lo[i] == lo[i - k:i + k + 1].min():
            sup.append(float(lo[i]))
    px = float(df["close"].iloc[-1])
    return (sorted({round(v, 2) for v in sup if v < px}, reverse=True)[:3],
            sorted({round(v, 2) for v in res if v > px})[:3])


def candle_patterns(df: pd.DataFrame) -> pd.DataFrame:
    o, h, l, c = df["open"], df["high"], df["low"], df["close"]
    body = (c - o).abs()
    rng = (h - l).replace(0, np.nan)
    upper, lower = h - np.maximum(o, c), np.minimum(o, c) - l
    out = pd.DataFrame(index=df.index)
    out["doji"] = body / rng < 0.1
    out["hammer"] = (lower > 2 * body) & (upper < body) & (body / rng < 0.4)
    out["shooting_star"] = (upper > 2 * body) & (lower < body) & (body / rng < 0.4)
    out["bull_engulf"] = (c > o) & (c.shift() < o.shift()) & (c >= o.shift()) & (o <= c.shift())
    out["bear_engulf"] = (c < o) & (c.shift() > o.shift()) & (c <= o.shift()) & (o >= c.shift())
    return out.fillna(False)


def add_all(df: pd.DataFrame) -> pd.DataFrame:
    """Full indicator set used by the strategies, scanner and dashboard."""
    d = df.copy()
    c = d["close"]
    for n in (9, 20, 50):
        d[f"ema{n}"] = ema(c, n)
    d["sma50"], d["sma200"] = sma(c, 50), sma(c, 200)
    d["rsi"] = rsi(c)
    d["macd"], d["macd_sig"], d["macd_hist"] = macd(c)
    d["atr"] = atr(d)
    d["adx"] = adx(d)
    d["bb_up"], d["bb_mid"], d["bb_lo"] = bollinger(c)
    d["st_line"], d["st_dir"] = supertrend(d)
    d["vwap"] = session_vwap(d)
    d["rvol"] = relative_volume(d)
    d["vwap_slope"] = d["vwap"].diff(6)
    pat = candle_patterns(d)
    for col in pat.columns:
        d[col] = pat[col]
    d["hh12"] = d["high"].rolling(12).max().shift()
    d["ll12"] = d["low"].rolling(12).min().shift()
    d["breakout"] = c > d["high"].rolling(20).max().shift()
    d["breakdown"] = c < d["low"].rolling(20).min().shift()
    d["momentum"] = c.pct_change(6) * 100
    d["trend"] = np.where((c > d["ema50"]) & (d["ema20"] > d["ema50"]), 1,
                          np.where((c < d["ema50"]) & (d["ema20"] < d["ema50"]), -1, 0))
    return d
