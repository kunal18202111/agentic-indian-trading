"""Market data providers. Every Quote carries its `source` so the UI can label data honestly:
  zerodha / zerodha-ws : real-time, official (live mode)
  angel-smartapi       : free exchange feed via Angel One SmartAPI (data only), for RESEARCH, PAPER and live display
  replay               : historical bars replayed in tests/backtests (simulated)"""
from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

import pandas as pd

from ..trading.types import Quote

IST = ZoneInfo("Asia/Kolkata")



class MarketData(ABC):
    source = "unknown"
    simulated = False

    @abstractmethod
    def candles(self, symbol: str, interval: str = "5m", days: int = 5) -> pd.DataFrame: ...
    @abstractmethod
    def quotes(self, symbols: List[str]) -> Dict[str, Quote]: ...

    def index_candles(self, name: str, interval: str = "5m", days: int = 5) -> pd.DataFrame:
        raise NotImplementedError


BAR_MINUTES = {"1m": 1, "5m": 5, "15m": 15, "1h": 60}


def drop_forming_bar(df: pd.DataFrame, interval: str, now: Optional[datetime] = None) -> pd.DataFrame:
    """Strategies must only see COMPLETED bars: a bar stamped t is complete at t + interval. A forming bar has partial
    volume (relative volume ~0) and a moving close, which silently corrupts every indicator built on it."""
    mins = BAR_MINUTES.get(interval)
    if mins is None or df.empty:
        return df
    now = (now or datetime.now(IST)).astimezone(IST)
    last = df.index[-1].to_pydatetime().astimezone(IST)
    return df.iloc[:-1] if last + pd.Timedelta(minutes=mins) > now else df


def _tz(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.index = df.index.tz_convert(IST) if df.index.tz else df.index.tz_localize("UTC").tz_convert(IST)
    return df


class ReplayData(MarketData):
    """Serves pre-loaded bars up to a movable cursor. Used by tests, backtests and offline paper runs.
    Clearly simulated: Quote.source == 'replay'."""
    source = "replay"
    simulated = True

    def __init__(self, frames: Dict[str, pd.DataFrame], indices: Optional[Dict[str, pd.DataFrame]] = None):
        self.frames, self.indices = frames, indices or {}
        self.cursor: Optional[pd.Timestamp] = None

    def set_time(self, ts: pd.Timestamp) -> None:
        self.cursor = ts

    def _cut(self, df: pd.DataFrame) -> pd.DataFrame:
        return df if self.cursor is None else df[df.index <= self.cursor]

    def candles(self, symbol, interval="5m", days=5):
        if symbol not in self.frames:
            raise ValueError(f"no data for {symbol}")
        return self._cut(self.frames[symbol])

    def index_candles(self, name, interval="5m", days=5):
        if name not in self.indices:
            raise ValueError(f"no index data for {name}")
        return self._cut(self.indices[name])

    def quotes(self, symbols):
        out = {}
        for s in symbols:
            df = self.frames.get(s)
            if df is None:
                continue
            df = self._cut(df)
            if len(df):
                # a bar's close is only known when the bar ends
                out[s] = Quote(s, float(df["close"].iloc[-1]), (df.index[-1] + pd.Timedelta(minutes=5)).to_pydatetime(),
                               source=self.source)
        return out


class BrokerData(MarketData):
    """Adapter exposing a ZerodhaBroker's market data through the MarketData interface."""
    source = "zerodha"

    def __init__(self, broker):
        self.broker = broker

    def candles(self, symbol, interval="5m", days=5):
        return self.broker.md.candles(symbol, interval, days)

    def quotes(self, symbols):
        return self.broker.quote(symbols)


class AngelData(MarketData):
    """Candles and quotes from Angel One SmartAPI (free, exchange feed). Data only; orders go through the trading broker."""
    source = "angel-smartapi"

    def __init__(self, live):
        self.live = live

    def candles(self, symbol, interval="5m", days=5):
        from .angel_live import DataUnavailable
        p = self.live.scrips.equity(symbol)
        if not p:
            raise DataUnavailable(f"unknown NSE symbol {symbol}")
        return drop_forming_bar(self.live.candles(p[0], p[1], interval, days), interval)

    def index_candles(self, name, interval="5m", days=5):
        from .angel_live import DataUnavailable
        p = self.live.scrips.index(name)
        if not p:
            raise DataUnavailable(f"unknown index {name}")
        return drop_forming_bar(self.live.candles(p[0], p[1], interval, days), interval)

    def quotes(self, symbols):
        return self.live.quotes(list(symbols))


class GrowwData(MarketData):
    """Quotes and candles from the Groww Trade API (needs the paid data plan, Rs 499/month + tax). Same prices as the Groww app."""
    source = "groww-live"

    def __init__(self, live):
        self.live = live

    def candles(self, symbol, interval="5m", days=5):
        return drop_forming_bar(self.live.candles("NSE", symbol, interval, days), interval)

    def index_candles(self, name, interval="5m", days=5):
        from .groww_live import INDEX_CANDIDATES, DataUnavailable
        last = None
        for ex, sym in INDEX_CANDIDATES.get(name, []):
            try:
                return drop_forming_bar(self.live.candles(ex, sym, interval, days), interval)
            except DataUnavailable as e:
                last = e
        raise DataUnavailable(f"no index candles for {name}: {last}")

    def quotes(self, symbols):
        return self.live.quotes(list(symbols))


class UpstoxData(MarketData):
    """Quotes and candles from Upstox (free with an Upstox account; read-only Analytics Token). Data only; it cannot place orders."""
    source = "upstox-live"

    def __init__(self, live):
        self.live = live

    def candles(self, symbol, interval="5m", days=5):
        return drop_forming_bar(self.live.candles("NSE", symbol, interval, days), interval)

    def index_candles(self, name, interval="5m", days=5):
        return drop_forming_bar(self.live.index_candles(name, interval, days), interval)

    def quotes(self, symbols):
        return self.live.quotes(list(symbols))


class YahooData(MarketData):
    """Free, account-less Yahoo feed (push WebSocket + REST). ~2 s behind the exchange, unofficial: PAPER and display only
    (the live-order gate refuses to promote past PAPER while this is the data source)."""
    source = "yahoo-live"

    def __init__(self, live):
        self.live = live

    def candles(self, symbol, interval="5m", days=5):
        return drop_forming_bar(self.live.candles("NSE", symbol, interval, days), interval)

    def index_candles(self, name, interval="5m", days=5):
        return drop_forming_bar(self.live.index_candles(name, interval, days), interval)

    def quotes(self, symbols):
        return self.live.quotes(list(symbols))


class NoData(MarketData):
    """Used when no live feed is configured: fails loudly instead of quietly serving a delayed, unofficial feed."""
    source = "none"

    def _no(self):
        from .groww_live import DataUnavailable
        raise DataUnavailable("no market-data feed configured: set UPSTOX_ACCESS_TOKEN (free), ANGEL_* (free), or GROWW_API_KEY with the paid data plan")

    def candles(self, symbol, interval="5m", days=5):
        self._no()

    def index_candles(self, name, interval="5m", days=5):
        self._no()

    def quotes(self, symbols):
        return {}
