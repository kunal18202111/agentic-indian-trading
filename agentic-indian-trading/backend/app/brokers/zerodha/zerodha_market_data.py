"""Live quotes and historical candles from Kite. Historical data is a separate paid add-on on Zerodha;
if it is not enabled for your app, `candles` raises BrokerError and callers fall back to NO_TRADE."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Dict, List
from zoneinfo import ZoneInfo

import pandas as pd

from ...trading.types import Quote
from ..base import BrokerError
from .zerodha_client import ZerodhaClient
from .zerodha_instruments import InstrumentMaster

IST = ZoneInfo("Asia/Kolkata")
INTERVALS = {"1m": "minute", "5m": "5minute", "15m": "15minute", "1d": "day"}


class ZerodhaMarketData:
    source = "zerodha"

    def __init__(self, client: ZerodhaClient, instruments: InstrumentMaster):
        self.client, self.instruments = client, instruments

    def quotes(self, symbols: List[str]) -> Dict[str, Quote]:
        keys = [f"NSE:{s}" for s in symbols]
        raw = self.client.read("quote", keys)
        out: Dict[str, Quote] = {}
        for s in symbols:
            r = raw.get(f"NSE:{s}")
            if not r or not r.get("last_price"):
                continue
            depth = r.get("depth") or {}
            bid = (depth.get("buy") or [{}])[0].get("price") or None
            ask = (depth.get("sell") or [{}])[0].get("price") or None
            ts = r.get("last_trade_time") or r.get("timestamp") or datetime.now(IST)
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=IST)
            out[s] = Quote(s, float(r["last_price"]), ts, bid=bid, ask=ask, volume=r.get("volume"), source="zerodha")
        return out

    def candles(self, symbol: str, interval: str = "5m", days: int = 5) -> pd.DataFrame:
        token = self.instruments.token(symbol)
        if token is None:
            raise BrokerError(f"{symbol}: not in NSE EQ instrument master")
        end = datetime.now(IST)
        rows = self.client.read("historical_data", token, end - timedelta(days=days), end, INTERVALS[interval])
        if not rows:
            raise BrokerError(f"{symbol}: no candles")
        df = pd.DataFrame(rows).rename(columns={"date": "ts"}).set_index("ts")[["open", "high", "low", "close", "volume"]]
        df.index = pd.DatetimeIndex(df.index)
        df.index = df.index.tz_convert(IST) if df.index.tz else df.index.tz_localize(IST)
        return df.astype(float)
