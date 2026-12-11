"""Live quotes and index levels from the Groww Trade API, used for the dashboard board and PAPER fill prices.

Why this exists: the old delayed feed was unofficial, and its day-change was measured from today's OPEN. Groww (and
every broker screen) measures day-change from the PREVIOUS CLOSE. This module reads Groww's own `day_change_perc`, so the
paper dashboard shows the same numbers as the Groww app.

Scope (deliberately narrow): it NEVER feeds strategy candles, indicators or the risk engine's decisions. Those keep their own
data path. Only `quotes()` (paper fills / position marks) and the display board use it.

Failure policy: any error (no paid live-data plan, expired token, rate limit, unknown index symbol) makes the affected call
return nothing, and the caller shows that item as unavailable. Nothing here raises into the trading loop.

Groww docs do not pin down every index trading symbol; INDEX_CANDIDATES lists likely ones (UNVERIFIED) and the first one that
answers is remembered. Run `python scripts/groww_data_check.py` to see which resolved on your account.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Deque, Dict, Iterable, List, Optional, Tuple
from zoneinfo import ZoneInfo

import pandas as pd

from ..trading.types import Quote

log = logging.getLogger("groww_live")
IST = ZoneInfo("Asia/Kolkata")

# display name -> candidate (exchange, trading_symbol) pairs, tried in order. UNVERIFIED: confirm with groww_data_check.py
INDEX_CANDIDATES: Dict[str, List[Tuple[str, str]]] = {
    "NIFTY 50": [("NSE", "NIFTY")],
    "BANK NIFTY": [("NSE", "BANKNIFTY"), ("NSE", "NIFTYBANK"), ("NSE", "NIFTY BANK")],
    "SENSEX": [("BSE", "SENSEX")],
    "INDIA VIX": [("NSE", "INDIAVIX"), ("NSE", "INDIA VIX")],
    "NIFTY IT": [("NSE", "NIFTYIT"), ("NSE", "NIFTY IT")],
    "NIFTY AUTO": [("NSE", "NIFTYAUTO"), ("NSE", "NIFTY AUTO")],
    "NIFTY PHARMA": [("NSE", "NIFTYPHARMA"), ("NSE", "NIFTY PHARMA")],
    "NIFTY FMCG": [("NSE", "NIFTYFMCG"), ("NSE", "NIFTY FMCG")],
    "NIFTY METAL": [("NSE", "NIFTYMETAL"), ("NSE", "NIFTY METAL")],
}

CALLS_PER_MIN_BUDGET = 220          # Groww live-data limit is 10/s and 300/min; stay well under
MAX_LTP_BATCH = 50                  # documented limit for get_ltp / get_ohlc
PREV_TTL = 600.0                    # previous close does not change intraday; re-read it every 10 min to be safe
CANDLE_TTL = {"1m": 25.0, "5m": 45.0, "15m": 120.0, "1h": 300.0, "1d": 6 * 3600.0}
CANDLE_CHUNK_DAYS = {"1m": 30, "5m": 30, "15m": 90, "1h": 180, "1d": 180}      # max span per request (Groww docs)
INTERVAL_CONST = {"1m": "CANDLE_INTERVAL_MIN_1", "5m": "CANDLE_INTERVAL_MIN_5", "15m": "CANDLE_INTERVAL_MIN_15",
                  "1h": "CANDLE_INTERVAL_HOUR_1", "1d": "CANDLE_INTERVAL_DAY"}


class DataUnavailable(RuntimeError):
    """No trustworthy data right now. Callers must skip the decision, not guess."""


@dataclass
class Snap:
    """One instrument's live state. change_pct is vs the PREVIOUS CLOSE (same basis as the Groww app)."""
    last: float
    prev_close: Optional[float]
    change: Optional[float]
    change_pct: Optional[float]
    ts: datetime
    source: str = "groww-live"


def _num(v: Any) -> Optional[float]:
    try:
        f = float(v)
        return f if f == f else None             # drop NaN
    except (TypeError, ValueError):
        return None


def _when(ms: Any, now: datetime) -> datetime:
    """`last_trade_time` is epoch milliseconds. Missing or silly values fall back to `now`."""
    v = _num(ms)
    if v and v > 1e11:
        try:
            return datetime.fromtimestamp(v / 1000.0, IST)
        except (OverflowError, OSError, ValueError):
            pass
    return now


def parse_quote(raw: Dict[str, Any], now: Optional[datetime] = None) -> Optional[Snap]:
    """Turn a Groww get_quote response into a Snap. Prefers the broker's own day_change(_perc); derives from ohlc.close
    (previous close) only when those are absent. Returns None when there is no usable last price."""
    now = now or datetime.now(IST)
    if not isinstance(raw, dict):
        return None
    last = _num(raw.get("last_price"))
    if last is None or last <= 0:
        return None
    change, pct = _num(raw.get("day_change")), _num(raw.get("day_change_perc"))
    ohlc = raw.get("ohlc") if isinstance(raw.get("ohlc"), dict) else {}
    prev = _num(ohlc.get("close"))
    if change is not None:
        prev_from_change = last - change
        if prev_from_change > 0:
            prev = prev_from_change                   # authoritative: the broker's own day change
    if pct is None and change is not None and prev:
        pct = change / prev * 100
    if pct is None and prev:
        pct = (last / prev - 1) * 100
        change = last - prev
    if change is None and prev:
        change = last - prev
    return Snap(last, prev, change, pct, _when(raw.get("last_trade_time"), now))


class GrowwLive:
    """Thread-safe, rate-budgeted reader. `api_factory` returns an authenticated GrowwAPI (created lazily, retried with a
    cool-down after failures so a missing plan or expired token never blocks the UI)."""

    source = "groww-live"

    def __init__(self, api_factory: Callable[[], Any], retry_secs: float = 60.0, clock: Callable[[], float] = time.monotonic):
        self._factory, self._retry, self._clock = api_factory, retry_secs, clock
        self._g: Any = None
        self._next_try = 0.0
        self._fails = 0
        self._lock = threading.RLock()
        self._calls: Deque[float] = deque()
        self._resolved: Dict[str, Tuple[str, str]] = {}
        self._dead: Dict[str, float] = {}            # key -> time to retry resolving
        self._prev: Dict[str, Tuple[float, float]] = {}      # key -> (previous close, read at)
        self._candle_cache: Dict[tuple, Tuple[float, pd.DataFrame]] = {}
        self.last_error: Optional[str] = None
        self.last_ok: Optional[float] = None

    # ---- connection ----
    def _api(self) -> Any:
        with self._lock:
            if self._g is not None:
                return self._g
            if self._clock() < self._next_try:
                return None
            try:
                self._g = self._factory()
                self.last_error, self._fails = None, 0
            except Exception as e:                    # no creds, plan missing, approval pending, network, rate limit
                self.last_error = f"connect failed: {str(e)[:120]}"
                self._fails += 1
                limited = "rate limit" in str(e).lower()
                # exponential backoff (a login that is itself rate limited must NOT be retried every minute): 1,2,4,8,15 min; 5 min floor when limited
                delay = min(900.0, self._retry * (2 ** (self._fails - 1)))
                self._next_try = self._clock() + (max(delay, 300.0) if limited else delay)
                log.warning("groww live data unavailable: %s", e)
            return self._g

    def _budget_ok(self, n: int = 1) -> bool:
        with self._lock:
            now = self._clock()
            while self._calls and now - self._calls[0] > 60:
                self._calls.popleft()
            if len(self._calls) + n > CALLS_PER_MIN_BUDGET:
                return False
            self._calls.extend([now] * n)
            return True

    def _call(self, method: str, **kw: Any) -> Any:
        g = self._api()
        if g is None or not self._budget_ok():
            return None
        try:
            r = getattr(g, method)(**kw)
            self.last_ok = self._clock()
            self._fails = 0
            return r
        except Exception as e:
            name = type(e).__name__
            self.last_error = f"{method}: {name}: {str(e)[:100]}"
            if "rate limit" in str(e).lower() or "RateLimit" in name:
                with self._lock:                      # back off hard: more calls only extend the ban window
                    self._next_try = max(self._next_try, self._clock() + 120.0)
                    self._calls.extend([self._clock()] * 40)
            if "Authentication" in name or "Authorisation" in name or "Authorization" in name:
                with self._lock:                      # token expired or plan lacks live data: reconnect later
                    self._g, self._next_try = None, self._clock() + self._retry
            return None

    @property
    def available(self) -> bool:
        """True if recent calls worked (or we have not tried yet and a connection is possible)."""
        with self._lock:
            if self.last_ok is not None and self._clock() - self.last_ok < 120:
                return True
            return self._clock() >= self._next_try

    @property
    def recently_ok(self) -> bool:
        return self.last_ok is not None and self._clock() - self.last_ok < 120

    def refresh_interval(self, n_instruments: int) -> float:
        """Seconds between board refreshes so one-quote-per-instrument stays inside the call budget (min 5 s)."""
        return max(5.0, n_instruments * 60.0 / CALLS_PER_MIN_BUDGET + 0.5)

    # ---- quotes: one full get_quote per instrument per PREV_TTL (gives previous close), then ONE get_ltp call for all ----
    def _quote_raw(self, exchange: str, symbol: str) -> Optional[Dict[str, Any]]:
        g = self._api()
        if g is None:
            return None
        ex = getattr(g, "EXCHANGE_BSE" if exchange == "BSE" else "EXCHANGE_NSE", exchange)
        r = self._call("get_quote", exchange=ex, segment=getattr(g, "SEGMENT_CASH", "CASH"), trading_symbol=symbol)
        return r if isinstance(r, dict) else None

    def _snaps(self, items: Dict[str, List[Tuple[str, str]]]) -> Dict[str, Snap]:
        """items: key -> candidate (exchange, symbol) pairs. Returns key -> Snap."""
        out: Dict[str, Snap] = {}
        now_dt, now = datetime.now(IST), self._clock()
        fast: Dict[str, Tuple[str, str, float]] = {}                 # key -> (exchange, symbol, prev_close)
        slow: Dict[str, List[Tuple[str, str]]] = {}
        for key, cands in items.items():
            if self._dead.get(key, 0) > now:
                continue
            res = self._resolved.get(key)
            pc = self._prev.get(key)
            if res and pc and now - pc[1] < PREV_TTL:
                fast[key] = (res[0], res[1], pc[0])
            else:
                slow[key] = [res] if res else cands
        for key, cands in slow.items():                              # full quote: learns previous close and the working symbol
            for ex, sym in cands:
                sn = parse_quote(self._quote_raw(ex, sym) or {}, now_dt)
                if sn:
                    self._resolved[key] = (ex, sym)
                    if sn.prev_close:
                        self._prev[key] = (sn.prev_close, now)
                    out[key] = sn
                    break
            else:
                if self._g is not None and key not in self._resolved:
                    self._dead[key] = now + 600                      # unknown symbol: stop probing for 10 minutes
        if fast:
            g = self._api()
            keys = list(fast)
            for i in range(0, len(keys), MAX_LTP_BATCH):
                chunk = keys[i:i + MAX_LTP_BATCH]
                r = self._call("get_ltp", segment=getattr(g, "SEGMENT_CASH", "CASH"),
                               exchange_trading_symbols=tuple(f"{fast[k][0]}_{fast[k][1]}" for k in chunk))
                for k in chunk:
                    ex, sym, prev = fast[k]
                    v = r.get(f"{ex}_{sym}") if isinstance(r, dict) else None
                    px = _num(v.get("ltp") if isinstance(v, dict) else v)
                    if px and px > 0:
                        out[k] = Snap(px, prev, px - prev, (px / prev - 1) * 100 if prev else None, now_dt)   # as_of = poll time
                    else:
                        self._prev.pop(k, None)                      # force a full quote next time
        return out

    def stock_snaps(self, symbols: Iterable[str]) -> Dict[str, Snap]:
        return self._snaps({s: [("NSE", s)] for s in symbols})

    def index_snaps(self, names: Iterable[str]) -> Dict[str, Snap]:
        return self._snaps({n: INDEX_CANDIDATES.get(n, []) for n in names})

    def quotes(self, symbols: List[str]) -> Dict[str, Quote]:
        return {s: Quote(s, sn.last, sn.ts, source=self.source) for s, sn in self.stock_snaps(list(dict.fromkeys(symbols))).items()}

    # ---- candles (historical API, same paid plan) ----
    def candles(self, exchange: str, symbol: str, interval: str, days: int) -> pd.DataFrame:
        g = self._api()
        if g is None:
            raise DataUnavailable(f"groww not connected ({self.last_error})")
        const = getattr(g, INTERVAL_CONST.get(interval, ""), None)
        if const is None:
            raise DataUnavailable(f"unsupported interval {interval}")
        key = (exchange, symbol, interval, days)
        hit = self._candle_cache.get(key)
        if hit and self._clock() - hit[0] < CANDLE_TTL[interval]:
            return hit[1]
        end, rows = datetime.now(IST), []
        start = end - pd.Timedelta(days=max(1, days) + 1)
        chunk = pd.Timedelta(days=CANDLE_CHUNK_DAYS[interval])
        cur = start
        while cur < end:
            nxt = min(cur + chunk, end)
            r = self._call("get_historical_candles", exchange=getattr(g, "EXCHANGE_BSE" if exchange == "BSE" else "EXCHANGE_NSE", exchange),
                           segment=getattr(g, "SEGMENT_CASH", "CASH"), groww_symbol=f"{exchange}-{symbol}",
                           start_time=cur.strftime("%Y-%m-%d %H:%M:%S"), end_time=nxt.strftime("%Y-%m-%d %H:%M:%S"),
                           candle_interval=const)
            rows += (r.get("candles") if isinstance(r, dict) else None) or []
            cur = nxt
        if not rows:
            raise DataUnavailable(f"no candles ({self.last_error or 'empty response'})")
        df = pd.DataFrame([x[:6] for x in rows], columns=["ts", "open", "high", "low", "close", "volume"])
        ts = pd.to_datetime(df.pop("ts"))
        df.index = ts.dt.tz_localize(IST) if ts.dt.tz is None else ts.dt.tz_convert(IST)
        df = df[~df.index.duplicated()].sort_index().astype(float).dropna(subset=["close"])
        self._candle_cache[key] = (self._clock(), df)
        return df
