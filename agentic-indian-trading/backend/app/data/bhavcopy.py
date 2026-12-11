"""NSE cash-market bhavcopy: parser (old and new UDiFF layouts), append-only store, corporate-action adjustment, point-in-time universe.

NO network code runs from here. Downloading is done by scripts/fetch_bhavcopy.py, which the OWNER runs (it needs an explicit flag):
nseindia.com is not fetched by anything in this repo on its own. Everything below works on files you already have.

Adjustment: bhavcopy prices are NOT adjusted. NSE's PREVCLOSE on an ex-date is the corporate-action-adjusted reference, so
prev_close[t] / close[t-1] != 1 flags a split/bonus (and big special dividends). Moves under `min_jump` (2%) are treated as ordinary
dividends/noise and NOT adjusted, so this is a PRICE series: it omits dividends (~1.2-1.5%/yr for large caps). Compare it to a TRI with that in mind.
"""
from __future__ import annotations

import gzip
import io
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, Iterable, List, Optional

import numpy as np
import pandas as pd

from ..state_store import atomic_write_bytes

OLD = {"SYMBOL": "symbol", "SERIES": "series", "OPEN": "open", "HIGH": "high", "LOW": "low", "CLOSE": "close", "PREVCLOSE": "prev_close",
       "TOTTRDQTY": "volume", "TOTTRDVAL": "value", "TIMESTAMP": "date"}
NEW = {"TckrSymb": "symbol", "SctySrs": "series", "OpnPric": "open", "HghPric": "high", "LwPric": "low", "ClsPric": "close",
       "PrvsClsgPric": "prev_close", "TtlTradgVol": "volume", "TtlTrfVal": "value", "TradDt": "date"}
COLS = ["date", "symbol", "open", "high", "low", "close", "prev_close", "volume", "value"]


def parse_bhavcopy(raw: bytes | str) -> pd.DataFrame:
    """Return EQ-series rows with a normalised schema. Raises ValueError on an unrecognised layout or an empty EQ set (never guesses)."""
    text = raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw
    df = pd.read_csv(io.StringIO(text), skipinitialspace=True)
    df.columns = [c.strip() for c in df.columns]
    m = OLD if set(OLD) <= set(df.columns) else NEW if set(NEW) <= set(df.columns) else None
    if m is None:
        raise ValueError(f"unrecognised bhavcopy layout: {list(df.columns)[:8]}")
    df = df[list(m)].rename(columns=m)
    df["series"] = df["series"].astype(str).str.strip()
    df = df[df["series"] == "EQ"].copy()
    df["symbol"] = df["symbol"].astype(str).str.strip()
    df["date"] = pd.to_datetime(df["date"], format="mixed", dayfirst=True).dt.date
    for c in ("open", "high", "low", "close", "prev_close", "volume", "value"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["close", "prev_close"])
    df = df[(df["close"] > 0) & (df["prev_close"] > 0)]
    if df.empty:
        raise ValueError("no valid EQ rows")
    if df["date"].nunique() != 1:
        raise ValueError("a bhavcopy file must hold exactly one trading date")
    if df["symbol"].duplicated().any():
        df = df.drop_duplicates("symbol", keep="last")
    return df[COLS].reset_index(drop=True)


class BhavStore:
    def __init__(self, root: Path):
        self.root = Path(root)

    def path(self, d: date) -> Path:
        return self.root / f"{d.isoformat()}.csv.gz"

    def save(self, df: pd.DataFrame) -> Optional[Path]:
        d = df["date"].iloc[0]
        p = self.path(d)
        if p.exists():
            return None                                       # history is never rewritten
        buf = io.BytesIO()
        with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as z:
            z.write(df.to_csv(index=False).encode())
        atomic_write_bytes(p, buf.getvalue())
        return p

    def days(self) -> List[date]:
        return sorted(date.fromisoformat(p.name[:10]) for p in self.root.glob("*.csv.gz")) if self.root.exists() else []

    def panel(self, start: Optional[date] = None, end: Optional[date] = None) -> Dict[str, pd.DataFrame]:
        frames = [pd.read_csv(self.path(d), parse_dates=["date"]) for d in self.days() if (not start or d >= start) and (not end or d <= end)]
        if not frames:
            return {k: pd.DataFrame() for k in ("close", "prev_close", "volume", "value", "open", "high", "low")}
        big = pd.concat(frames, ignore_index=True)
        return {k: big.pivot(index="date", columns="symbol", values=k).sort_index() for k in ("close", "prev_close", "volume", "value", "open", "high", "low")}

    def missing_days(self, start: date, end: date, holidays: Iterable[date] = ()) -> List[date]:
        have, hol, out, d = set(self.days()), set(holidays), [], start
        while d <= end:
            if d.weekday() < 5 and d not in hol and d not in have:
                out.append(d)
            d += timedelta(days=1)
        return out


def adjustment_factors(close: pd.DataFrame, prev_close: pd.DataFrame, min_jump: float = 0.02) -> pd.DataFrame:
    """Per-day factor f[t] = prev_close[t] / close[t-1] where |f-1| > min_jump, else 1. Needs consecutive trading rows."""
    f = prev_close / close.shift(1)
    f = f.where((f - 1).abs() > min_jump, 1.0)
    return f.fillna(1.0)


def adjusted_close(close: pd.DataFrame, prev_close: pd.DataFrame, min_jump: float = 0.02) -> pd.DataFrame:
    """Back-adjusted close: every price before an ex-date is multiplied by that day's factor (and later ones), so returns are continuous."""
    f = adjustment_factors(close, prev_close, min_jump)
    m = f[::-1].cumprod()[::-1].shift(-1).fillna(1.0)         # product of factors strictly AFTER t
    return close * m


class PITUniverse:
    """Who was investable on a date, using ONLY data before it: the top `n` by median traded value over `lookback` days, with at least
    `min_days` of trading history. Names that later delisted are included while they traded (no survivorship). It is a LIQUIDITY universe,
    not the official index membership at the time (that needs NSE's historical constituent files)."""

    def __init__(self, close: pd.DataFrame, value: pd.DataFrame):
        self.close, self.value = close, value

    def at(self, d: pd.Timestamp, n: int = 200, lookback: int = 120, min_days: int = 100) -> List[str]:
        i = self.value.index.searchsorted(pd.Timestamp(d), side="left")           # rows strictly before d
        w = self.value.iloc[max(0, i - lookback):i]
        if len(w) < min_days:
            return []
        ok = w.notna().sum() >= min_days
        med = w.median()[ok].dropna().sort_values(ascending=False)
        last = self.close.iloc[i - 1]
        return [s for s in med.index if not np.isnan(last.get(s, np.nan))][:n]
