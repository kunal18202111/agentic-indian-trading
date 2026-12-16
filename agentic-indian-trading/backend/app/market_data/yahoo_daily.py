"""DISPLAY-ONLY daily bars from Yahoo Finance (via the `yfinance` package) for the rotation research page when the broker feed is unavailable.
This is an UNOFFICIAL, unlicensed, possibly delayed source: it is never used for quotes, paper fills, indicators, strategy signals or the risk
engine - only for end-of-day closes on a page that places no orders. Prices are NOT adjusted for dividends here (auto_adjust=False); splits are
adjusted by Yahoo. Every row is real vendor data; on any error nothing is returned (the caller falls back to the stored cache)."""
from __future__ import annotations

import logging
from typing import Callable, Optional

import pandas as pd

log = logging.getLogger("yahoo_daily")
INDEX_TICKERS = {"NIFTY 50": "^NSEI", "BANK NIFTY": "^NSEBANK", "INDIA VIX": "^INDIAVIX", "SENSEX": "^BSESN", "NIFTY FIN SERVICE": "NIFTY_FIN_SERVICE.NS", "NIFTY IT": "^CNXIT", "NIFTY AUTO": "^CNXAUTO", "NIFTY PHARMA": "^CNXPHARMA", "NIFTY FMCG": "^CNXFMCG", "NIFTY METAL": "^CNXMETAL"}


# NSE symbols Yahoo lists under a new name (LTIMindtree became "LTM Limited")
YAHOO_ALIASES = {"LTIM": "LTM"}


def ticker_for(name: str) -> str:
    n = name.strip().upper()
    return INDEX_TICKERS.get(name) or f"{YAHOO_ALIASES.get(n, n)}.NS"


def fetch_daily(name: str, days: int, history: Optional[Callable[..., pd.DataFrame]] = None) -> pd.DataFrame:
    """OHLCV frame with a datetime index. `history` is injectable for tests; the default calls yfinance."""
    if history is None:
        import yfinance as yf
        history = lambda t, **kw: yf.Ticker(t).history(**kw)
    period = "1y" if days <= 330 else "2y" if days <= 700 else "5y"
    df = history(ticker_for(name), period=period, interval="1d", auto_adjust=False, timeout=15)
    if df is None or len(df) == 0:
        raise RuntimeError(f"yahoo returned no bars for {ticker_for(name)}")
    df = df.rename(columns=str.lower)
    for c in ("open", "high", "low", "close", "volume"):
        if c not in df.columns:
            raise RuntimeError(f"yahoo response missing {c}")
    return df[["open", "high", "low", "close", "volume"]]
