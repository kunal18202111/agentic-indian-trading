"""Market data. Real data via yfinance (NSE = SYMBOL.NS). Demo data for testing."""
import zlib

import numpy as np
import pandas as pd


def fetch(symbol: str, period="2y", interval="1d") -> pd.DataFrame:
    import yfinance as yf
    df = yf.download(f"{symbol}.NS", period=period, interval=interval,
                     auto_adjust=True, progress=False)
    if df is None or df.empty:
        raise ValueError(f"No data for {symbol}")
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]]
    return df.dropna()


def demo(symbol: str, n=500) -> pd.DataFrame:
    """Synthetic random-walk data. For testing code only, NOT real prices."""
    rng = np.random.default_rng(zlib.crc32(symbol.encode()))
    ret = rng.normal(0.0004, 0.015, n)
    close = 1000 * np.exp(np.cumsum(ret))
    high = close * (1 + rng.uniform(0, 0.01, n))
    low = close * (1 - rng.uniform(0, 0.01, n))
    open_ = np.r_[close[0], close[:-1]]
    vol = rng.integers(1_000_000, 5_000_000, n) * (1 + (np.abs(ret) > 0.02))
    idx = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=n)
    return pd.DataFrame({"open": open_, "high": high, "low": low,
                         "close": close, "volume": vol}, index=idx)
