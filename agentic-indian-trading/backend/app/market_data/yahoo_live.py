"""Free, account-less live feed for PAPER trading and the dashboard: Yahoo Finance's push WebSocket (the one finance.yahoo.com itself uses)
with a batched REST snapshot as fallback.

Honest limits (measured 2026-12-14 against NSE hours): ticks arrive ~1.5-2.5 s after the exchange time stamp. Nothing free is zero-delay:
NSE licenses its feed and brokers only give it to account holders. This is unofficial and may break without notice, and Yahoo states its
data is "not intended for trading". So: display + paper only. `source` is always "yahoo-stream" or "yahoo-rest" so the UI labels it, and
the live-order gate refuses to promote beyond PAPER while a Yahoo source is in use (see compliance/live_gate.py).

Public surface mirrors GrowwLive/UpstoxLive: stock_snaps, index_snaps, quotes, candles, index_candles, refresh_interval, available,
recently_ok, last_error, stream, stream_status.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Optional
from zoneinfo import ZoneInfo

import pandas as pd

from ..trading.types import Quote
from .groww_live import DataUnavailable, Snap

log = logging.getLogger("yahoo_live")
IST = ZoneInfo("Asia/Kolkata")

INDEX_TICKERS = {
    "NIFTY 50": "^NSEI", "BANK NIFTY": "^NSEBANK", "INDIA VIX": "^INDIAVIX", "SENSEX": "^BSESN", "NIFTY FIN SERVICE": "NIFTY_FIN_SERVICE.NS",
    "NIFTY IT": "^CNXIT", "NIFTY AUTO": "^CNXAUTO", "NIFTY PHARMA": "^CNXPHARMA", "NIFTY FMCG": "^CNXFMCG", "NIFTY METAL": "^CNXMETAL",
}
# interval -> (yahoo interval, longest lookback in days Yahoo serves for it)
INTERVALS = {"1m": ("1m", 7), "5m": ("5m", 60), "15m": ("15m", 60), "1h": ("60m", 730), "1d": ("1d", 3650)}


def ticker_for(symbol: str) -> str:
    from .yahoo_daily import YAHOO_ALIASES
    s = symbol.strip()
    return INDEX_TICKERS.get(s.upper()) or INDEX_TICKERS.get(s) or (s if s.startswith("^") else f"{YAHOO_ALIASES.get(s.upper(), s.upper())}.NS")


@dataclass
class YTick:
    ticker: str
    ltp: float
    prev_close: Optional[float]
    ts: datetime                      # exchange trade time
    received: float                   # monotonic time we got it
    day_volume: Optional[int] = None


class _Quiet:
    """yfinance's socket code raises a websockets DeprecationWarning on every send; that is theirs, so silence it around their calls."""

    def __init__(self, ws):
        self._ws = ws

    def _call(self, name, *a):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            return getattr(self._ws, name)(*a)

    def subscribe(self, t):
        return self._call("subscribe", t)

    def listen(self, h):
        return self._call("listen", h)

    def close(self):
        return self._call("close")


class YahooStream:
    """One background thread holding Yahoo's WebSocket. Reconnects forever with backoff; never raises into callers."""

    def __init__(self, ws_factory: Optional[Callable[[], Any]] = None, clock: Callable[[], float] = time.monotonic):
        self._factory = ws_factory or self._default_factory
        self._clock = clock
        self._lock = threading.RLock()
        self.ticks: Dict[str, YTick] = {}
        self._subs: set = set()
        self._ws: Any = None
        self._thread: Optional[threading.Thread] = None
        self._stop = False
        self.connected = False
        self.reconnects = 0
        self.last_error: Optional[str] = None
        self.last_msg: Optional[float] = None
        self.msgs = 0

    @staticmethod
    def _default_factory():
        import yfinance as yf
        return _Quiet(yf.WebSocket(verbose=False))

    # ---- lifecycle ----
    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop = False
            self._thread = threading.Thread(target=self._run, name="yahoo-stream", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop = True
        try:
            if self._ws is not None:
                self._ws.close()
        except Exception:
            pass

    def subscribe(self, tickers: Iterable[str]) -> None:
        new = [t for t in tickers if t not in self._subs]
        if not new:
            return
        with self._lock:
            self._subs.update(new)
            ws = self._ws
        if ws is not None and self.connected:
            try:
                ws.subscribe(new)
            except Exception as e:
                self.last_error = f"subscribe failed: {type(e).__name__}"
        self.start()

    def _on_message(self, m: Dict[str, Any]) -> None:
        try:
            t, px = m.get("id"), float(m.get("price"))
            if not t or px != px or px <= 0:
                return
            ms = int(m.get("time") or 0)
            ts = datetime.fromtimestamp(ms / 1000, IST) if ms else datetime.now(IST)
            chg = m.get("change")
            prev = (px - float(chg)) if chg is not None else None
            vol = m.get("day_volume")
            with self._lock:
                old = self.ticks.get(t)
                if old and old.ts > ts and old.prev_close:                 # out-of-order frame: keep the newer one
                    return
                self.ticks[t] = YTick(t, px, prev if prev and prev > 0 else (old.prev_close if old else None), ts, self._clock(),
                                      int(vol) if vol else (old.day_volume if old else None))
                self.last_msg = self._clock()
                self.msgs += 1
        except Exception:
            log.debug("bad yahoo frame: %r", m, exc_info=True)

    def _run(self) -> None:
        backoff = 1.0
        while not self._stop:
            try:
                ws = self._factory()
                self._ws = ws
                if self._subs:
                    ws.subscribe(sorted(self._subs))
                self.connected = True
                backoff = 1.0
                ws.listen(self._on_message)               # returns when the socket drops
                self.last_error = "stream closed"
            except Exception as e:
                self.last_error = f"{type(e).__name__}: {str(e)[:120]}"
            finally:
                self.connected = False
                try:
                    if self._ws is not None:
                        self._ws.close()
                except Exception:
                    pass
                self._ws = None
            if self._stop:
                return
            self.reconnects += 1
            time.sleep(backoff)
            backoff = min(30.0, backoff * 2)

    # ---- reads ----
    def tick(self, ticker: str, max_age: float) -> Optional[YTick]:
        with self._lock:
            t = self.ticks.get(ticker)
        return t if t and self._clock() - t.received <= max_age else None

    def healthy(self) -> bool:
        return self.connected and self.last_msg is not None and self._clock() - self.last_msg < 20

    def status(self) -> Dict[str, Any]:
        age = None if self.last_msg is None else round(self._clock() - self.last_msg, 1)
        return {"enabled": True, "connected": self.connected, "healthy": self.healthy(), "last_msg_age_s": age,
                "subscribed": len(self._subs), "messages": self.msgs, "reconnects": self.reconnects, "error": self.last_error}


def _default_download(tickers: List[str], period: str, interval: str) -> pd.DataFrame:
    import yfinance as yf
    return yf.download(tickers, period=period, interval=interval, group_by="ticker", progress=False, threads=True, auto_adjust=False)


class YahooLive:
    source = "yahoo-live"

    def __init__(self, stream: Optional[YahooStream] = None, download: Optional[Callable[..., pd.DataFrame]] = None,
                 history: Optional[Callable[..., pd.DataFrame]] = None, clock: Callable[[], float] = time.monotonic,
                 rest_ttl: float = 4.0):
        self.stream = stream if stream is not None else YahooStream()
        self._download = download or _default_download
        self._history = history or self._default_history
        self._clock, self._rest_ttl = clock, rest_ttl
        self._lock = threading.RLock()
        self._rest: Dict[str, Snap] = {}
        self._rest_at = 0.0
        self._prev: Dict[str, float] = {}               # previous close per ticker (daily bars), for REST day-change
        self._prev_at = 0.0
        self._candles: Dict[tuple, tuple] = {}
        self.last_error: Optional[str] = None
        self.last_ok: Optional[float] = None
        self.stream_max_age_s = 120.0                   # liquid names tick many times a second; a quiet one may not for a minute

    @staticmethod
    def _default_history(ticker: str, **kw) -> pd.DataFrame:
        import yfinance as yf
        return yf.Ticker(ticker).history(**kw)

    # ---- status surface used by the API ----
    @property
    def available(self) -> bool:
        return True

    @property
    def recently_ok(self) -> bool:
        return self.stream.healthy() or (self.last_ok is not None and self._clock() - self.last_ok < 60)

    def stream_status(self) -> Dict[str, Any]:
        return self.stream.status()

    def refresh_interval(self, n_instruments: int) -> float:
        return 0.5 if self.stream.healthy() else 5.0

    # ---- REST fallback: one batched call for every ticker we care about ----
    def _refresh_rest(self, tickers: List[str]) -> None:
        now = self._clock()
        if now - self._rest_at < self._rest_ttl:
            return
        self._rest_at = now
        try:
            if now - self._prev_at > 3600 or any(t not in self._prev for t in tickers):
                d = self._download(tickers, "7d", "1d")
                for t in tickers:
                    c = self._col(d, t, "Close", len(tickers)).dropna()
                    if len(c) >= 2:
                        # last row may be today's partial bar: previous close is the one before today's
                        today = pd.Timestamp.now(IST).date()
                        c2 = c[[ix.date() != today for ix in c.index]]
                        if len(c2):
                            self._prev[t] = float(c2.iloc[-1])
                self._prev_at = now
            m = self._download(tickers, "1d", "1m")
            for t in tickers:
                c = self._col(m, t, "Close", len(tickers)).dropna()
                if not len(c):
                    continue
                last, prev = float(c.iloc[-1]), self._prev.get(t)
                ts = c.index[-1].to_pydatetime()
                ts = ts.astimezone(IST) if ts.tzinfo else ts.replace(tzinfo=IST)
                self._rest[t] = Snap(last, prev, (last - prev) if prev else None, ((last / prev - 1) * 100) if prev else None, ts, "yahoo-rest")
            self.last_ok, self.last_error = self._clock(), None
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {str(e)[:140]}"
            log.warning("yahoo REST snapshot failed: %s", self.last_error)

    @staticmethod
    def _col(df: pd.DataFrame, ticker: str, field: str, n: int) -> pd.Series:
        if df is None or df.empty:
            return pd.Series(dtype=float)
        if isinstance(df.columns, pd.MultiIndex):
            return df[ticker][field] if ticker in df.columns.get_level_values(0) else pd.Series(dtype=float)
        return df[field] if n == 1 else pd.Series(dtype=float)

    def _snaps(self, keys: Dict[str, str]) -> Dict[str, Snap]:
        """keys: our name -> yahoo ticker."""
        if not keys:
            return {}
        tickers = list(dict.fromkeys(keys.values()))
        self.stream.subscribe(tickers)
        out: Dict[str, Snap] = {}
        missing = []
        for name, t in keys.items():
            tk = self.stream.tick(t, self.stream_max_age_s)
            if tk:
                prev = tk.prev_close or self._prev.get(t)
                out[name] = Snap(tk.ltp, prev, (tk.ltp - prev) if prev else None, ((tk.ltp / prev - 1) * 100) if prev else None, tk.ts, "yahoo-stream")
                self.last_ok = self._clock()
            else:
                missing.append(t)
        if missing:                                                  # stream not up yet / quiet symbol: batched REST for the gaps
            self._refresh_rest(missing if len(missing) < len(tickers) else tickers)
            for name, t in keys.items():
                if name not in out and t in self._rest:
                    out[name] = self._rest[t]
        if not out and self.last_error is None:
            self.last_error = "no data from Yahoo yet"
        return out

    def stock_snaps(self, symbols: Iterable[str]) -> Dict[str, Snap]:
        return self._snaps({s.upper(): ticker_for(s) for s in dict.fromkeys(symbols)})

    def index_snaps(self, names: Iterable[str]) -> Dict[str, Snap]:
        return self._snaps({n: INDEX_TICKERS[n] for n in names if n in INDEX_TICKERS})

    def quotes(self, symbols: List[str]) -> Dict[str, Quote]:
        return {s: Quote(s, sn.last, sn.ts, source=sn.source) for s, sn in self.stock_snaps(symbols).items()}

    # ---- candles ----
    def _frame(self, ticker: str, interval: str, days: int) -> pd.DataFrame:
        if interval not in INTERVALS:
            raise DataUnavailable(f"unsupported interval {interval}")
        yi, cap = INTERVALS[interval]
        days = max(1, min(days, cap))
        key = (ticker, interval, days)
        ttl = 10.0 if interval in ("1m", "5m") else 60.0
        hit = self._candles.get(key)
        if hit and self._clock() - hit[0] < ttl:
            return hit[1]
        try:
            df = self._history(ticker, period=f"{days}d", interval=yi, auto_adjust=False, timeout=15)
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {str(e)[:140]}"
            raise DataUnavailable(f"yahoo candles failed for {ticker}: {self.last_error}") from e
        if df is None or len(df) == 0:
            raise DataUnavailable(f"yahoo returned no {interval} bars for {ticker}")
        df = df.rename(columns=str.lower)
        df = df[["open", "high", "low", "close", "volume"]].dropna(subset=["close"])
        df.index = df.index.tz_convert(IST) if df.index.tz else df.index.tz_localize(IST)
        self._candles[key] = (self._clock(), df)
        self.last_ok = self._clock()
        return df

    def candles(self, exchange: str, symbol: str, interval: str, days: int) -> pd.DataFrame:
        return self._frame(ticker_for(symbol), interval, days)

    def index_candles(self, name: str, interval: str, days: int) -> pd.DataFrame:
        if name not in INDEX_TICKERS:
            raise DataUnavailable(f"unknown index {name}")
        return self._frame(INDEX_TICKERS[name], interval, days)
