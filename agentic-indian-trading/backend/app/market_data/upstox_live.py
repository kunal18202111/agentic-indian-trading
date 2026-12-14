"""Live quotes, index levels and candles from the Upstox API - the FREE option for display/paper data.

Auth: an Upstox *Analytics Token* (read-only, long-lived, created on the Developer Apps page; it can only call GET data endpoints, cannot place
orders, and per Upstox's docs market-data calls need no static IP). Put it in UPSTOX_ACCESS_TOKEN. A normal daily access token also works.
Scope is deliberately the same as groww_live: quotes/candles for the dashboard board, paper fills and the rotation page. It holds no order capability.

Everything below follows Upstox's public docs but has NOT been run against a real account here: response shapes (field names, the
`NSE_EQ:SYMBOL` response keys, candle ordering) are UNVERIFIED. The parsers are defensive: anything unexpected yields "no data" for that
symbol, never a guess. Run `python scripts/upstox_check.py` once with your token to see what resolved.
Call budget: one batched /market-quote/quotes request covers up to 100 symbols, so a 70-name watchlist is 1 call per refresh.
Failure policy: any error returns nothing for the affected call (callers show 'unavailable'); rate-limit/auth errors trigger exponential backoff.
"""
from __future__ import annotations

import gzip
import io
import json
import logging
import threading
import time
from collections import deque
from datetime import datetime
from typing import Any, Callable, Deque, Dict, Iterable, List, Optional, Tuple
from zoneinfo import ZoneInfo

import pandas as pd

from ..trading.types import Quote
from .groww_live import DataUnavailable, Snap, _num

log = logging.getLogger("upstox_live")
IST = ZoneInfo("Asia/Kolkata")

BASE = "https://api.upstox.com"
INSTRUMENTS_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
BATCH = 100                                   # instrument keys per quotes call (docs allow more; stay conservative)
CALLS_PER_MIN_BUDGET = 120
HIST_TTL = 4 * 3600.0                          # cache for completed-session candles
CANDLE_TTL = {"1m": 25.0, "5m": 45.0, "15m": 120.0, "30m": 180.0, "1h": 300.0, "1d": 6 * 3600.0}
# our interval -> (unit, interval) of the V3 historical endpoint
INTERVALS = {"1m": ("minutes", 1), "5m": ("minutes", 5), "15m": ("minutes", 15), "30m": ("minutes", 30), "1h": ("hours", 1), "1d": ("days", 1)}
# index display name -> instrument key (documented format SEGMENT|NAME). UNVERIFIED: the master file is consulted first.
INDEX_KEYS: Dict[str, List[str]] = {
    "NIFTY 50": ["NSE_INDEX|Nifty 50"], "BANK NIFTY": ["NSE_INDEX|Nifty Bank"], "INDIA VIX": ["NSE_INDEX|India VIX"],
    "SENSEX": ["BSE_INDEX|SENSEX"], "NIFTY IT": ["NSE_INDEX|Nifty IT"], "NIFTY AUTO": ["NSE_INDEX|Nifty Auto"],
    "NIFTY PHARMA": ["NSE_INDEX|Nifty Pharma"], "NIFTY FMCG": ["NSE_INDEX|Nifty FMCG"], "NIFTY METAL": ["NSE_INDEX|Nifty Metal"],
}

HttpGet = Callable[[str, Dict[str, str], Dict[str, str]], Any]        # (url, headers, params) -> parsed JSON; raises on HTTP error


def _default_get(url: str, headers: Dict[str, str], params: Dict[str, str]) -> Any:
    import httpx
    r = httpx.get(url, headers=headers, params=params or None, timeout=10.0)
    if r.status_code == 429:
        raise RuntimeError("rate limit exceeded (HTTP 429)")
    if r.status_code in (401, 403):
        raise PermissionError(f"Upstox rejected the token (HTTP {r.status_code}): regenerate it on the Developer Apps page")
    r.raise_for_status()
    return r.json()


def _default_bytes(url: str) -> bytes:
    import httpx
    r = httpx.get(url, timeout=60.0, follow_redirects=True)
    r.raise_for_status()
    return r.content


def parse_instruments(raw: bytes) -> Tuple[Dict[str, str], Dict[str, str]]:
    """NSE.json.gz -> ({SYMBOL: instrument_key} for NSE_EQ equities, {UPPER index name: instrument_key}). Tolerates a missing trading_symbol."""
    try:
        data = json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)
    except Exception as e:
        raise DataUnavailable(f"instrument master unreadable: {e}")
    eq: Dict[str, str] = {}
    idx: Dict[str, str] = {}
    for r in data if isinstance(data, list) else []:
        if not isinstance(r, dict):
            continue
        key, seg = r.get("instrument_key"), r.get("segment")
        sym = (r.get("trading_symbol") or r.get("tradingsymbol") or r.get("symbol") or "").strip().upper()
        if not key:
            continue
        if seg == "NSE_EQ" and (r.get("instrument_type") in (None, "EQ")) and sym:
            eq[sym] = key
        elif seg == "NSE_INDEX":
            nm = (r.get("name") or r.get("short_name") or sym or "").strip().upper()
            if nm:
                idx[nm] = key
    return eq, idx


def parse_quote(raw: Dict[str, Any], now: Optional[datetime] = None) -> Optional[Tuple[Snap, Optional[float], Optional[float]]]:
    """One entry of /market-quote/quotes -> (Snap, best_bid, best_ask). Day change is vs the previous close (ohlc.close of the prior session / net_change)."""
    now = now or datetime.now(IST)
    if not isinstance(raw, dict):
        return None
    last = _num(raw.get("last_price"))
    if last is None or last <= 0:
        return None
    net = _num(raw.get("net_change"))
    prev = last - net if net is not None and last - net > 0 else None
    if prev is None:
        prev = _num((raw.get("ohlc") or {}).get("close")) if isinstance(raw.get("ohlc"), dict) else None
        if prev is not None and abs(prev - last) < 1e-9 and net is None:
            prev = None                                   # ohlc.close is the live bar close, not the previous session: unusable
    change = (last - prev) if prev else None
    pct = (change / prev * 100) if prev and change is not None else None
    ts = now
    t = raw.get("last_trade_time") or raw.get("timestamp")
    try:
        v = float(t)
        if v > 1e11:
            ts = datetime.fromtimestamp(v / 1000.0, IST)
    except (TypeError, ValueError):
        pass
    depth = raw.get("depth") if isinstance(raw.get("depth"), dict) else {}
    def best(side: str) -> Optional[float]:
        lv = depth.get(side)
        return _num(lv[0].get("price")) if isinstance(lv, list) and lv and isinstance(lv[0], dict) else None
    bid, ask = best("buy"), best("sell")
    return Snap(last, prev, change, pct, ts, "upstox"), (bid if bid and bid > 0 else None), (ask if ask and ask > 0 else None)


def parse_candles(payload: Any) -> pd.DataFrame:
    """V3 historical/intraday response -> OHLCV frame (IST index, ascending). Rows: [ts, o, h, l, c, v, oi]; Upstox returns newest first."""
    rows = ((payload or {}).get("data") or {}).get("candles") if isinstance(payload, dict) else None
    if not rows:
        raise DataUnavailable("no candles in response")
    df = pd.DataFrame([r[:6] for r in rows if isinstance(r, list) and len(r) >= 6], columns=["ts", "open", "high", "low", "close", "volume"])
    ts = pd.to_datetime(df.pop("ts"))
    df.index = ts.dt.tz_localize(IST) if ts.dt.tz is None else ts.dt.tz_convert(IST)
    return df[~df.index.duplicated()].sort_index().astype(float).dropna(subset=["close"])


class UpstoxLive:
    """Same public surface as GrowwLive (stock_snaps / index_snaps / quotes / candles / refresh_interval / available / recently_ok / last_error)."""
    source = "upstox-live"

    def __init__(self, token: str, base_url: str = BASE, http_get: Optional[HttpGet] = None, fetch_bytes: Optional[Callable[[str], bytes]] = None,
                 retry_secs: float = 60.0, clock: Callable[[], float] = time.monotonic, stream: Any = None):
        self._tok, self._base, self._get = token, base_url.rstrip("/"), http_get or _default_get
        self._bytes, self._retry, self._clock = fetch_bytes or _default_bytes, retry_secs, clock
        self._lock = threading.RLock()
        self._calls: Deque[float] = deque()
        self._eq: Optional[Dict[str, str]] = None
        self._idx: Dict[str, str] = {}
        self._next_try, self._fails = 0.0, 0
        self._candle_cache: Dict[tuple, Tuple[float, pd.DataFrame]] = {}
        self.last_error: Optional[str] = None
        self.last_ok: Optional[float] = None
        self.last_bid_ask: Dict[str, Tuple[Optional[float], Optional[float]]] = {}
        self.stream = stream                      # UpstoxStream (WebSocket ticks). REST below is the fallback when a tick is missing/old.
        self.stream_max_age_s = 5.0

    # ---- plumbing ----
    def _budget_ok(self) -> bool:
        with self._lock:
            now = self._clock()
            while self._calls and now - self._calls[0] > 60:
                self._calls.popleft()
            if len(self._calls) >= CALLS_PER_MIN_BUDGET:
                return False
            self._calls.append(now)
            return True

    def _request(self, path: str, params: Optional[Dict[str, str]] = None) -> Any:
        if not self._tok:
            self.last_error = "UPSTOX_ACCESS_TOKEN not set"
            return None
        if self._clock() < self._next_try or not self._budget_ok():
            return None
        try:
            r = self._get(self._base + path, {"Authorization": f"Bearer {self._tok}", "Accept": "application/json"}, params or {})
            self.last_ok, self._fails, self.last_error = self._clock(), 0, None
            return r
        except Exception as e:
            self._fails += 1
            self.last_error = f"{type(e).__name__}: {str(e)[:120]}"
            limited = "rate limit" in str(e).lower() or "429" in str(e)
            auth = isinstance(e, PermissionError)
            delay = min(900.0, self._retry * (2 ** (self._fails - 1)))
            self._next_try = self._clock() + (max(delay, 300.0) if (limited or auth) else delay)
            log.warning("upstox call failed (%s): %s", path.split("?")[0], self.last_error)
            return None

    @property
    def available(self) -> bool:
        with self._lock:
            return bool(self._tok) and (self._clock() >= self._next_try or self.recently_ok)

    @property
    def recently_ok(self) -> bool:
        if self.stream is not None and self.stream.healthy():
            return True
        return self.last_ok is not None and self._clock() - self.last_ok < 120

    def stream_status(self) -> Dict[str, Any]:
        return self.stream.status() if self.stream is not None else {"enabled": False, "connected": False, "healthy": False}

    def refresh_interval(self, n_instruments: int) -> float:
        if self.stream is not None and self.stream.healthy():
            return 1.0                            # ticks are pushed; the board only re-reads memory
        return max(2.0, (n_instruments / BATCH + 1) * 60.0 / CALLS_PER_MIN_BUDGET + 0.5)

    def _load_master(self) -> bool:
        if self._eq is not None:
            return True
        if self._clock() < self._next_try:
            return False
        try:
            self._eq, self._idx = parse_instruments(self._bytes(INSTRUMENTS_URL))
            return True
        except Exception as e:
            self.last_error = f"instrument master: {str(e)[:120]}"
            self._next_try = self._clock() + self._retry
            return False

    def _index_key(self, name: str) -> Optional[str]:
        if self._load_master():
            for cand in (name.upper(), name.upper().replace("BANK NIFTY", "NIFTY BANK")):
                if cand in self._idx:
                    return self._idx[cand]
        c = INDEX_KEYS.get(name)
        return c[0] if c else None

    # ---- quotes ----
    def _snaps_for(self, keys: Dict[str, str]) -> Dict[str, Snap]:
        """keys: our name -> instrument_key. One batched call per BATCH names."""
        out: Dict[str, Snap] = {}
        if self.stream is not None and keys:
            self.stream.ensure(keys.values())
            missing: Dict[str, str] = {}
            for name, ik in keys.items():
                t = self.stream.tick(ik, self.stream_max_age_s)
                if t is None:
                    missing[name] = ik
                    continue
                chg = (t.ltp - t.prev_close) if t.prev_close else None
                out[name] = Snap(t.ltp, t.prev_close, chg, t.change_pct, t.ltt, "upstox-stream")
                self.last_bid_ask[name] = (t.bid, t.ask)
            keys = missing
            if not keys:
                return out
        rev = {v: k for k, v in keys.items()}
        items = list(keys.items())
        now = datetime.now(IST)
        for i in range(0, len(items), BATCH):
            chunk = items[i:i + BATCH]
            r = self._request("/v2/market-quote/quotes", {"instrument_key": ",".join(k for _, k in chunk)})
            data = r.get("data") if isinstance(r, dict) else None
            if not isinstance(data, dict):
                continue
            for resp_key, raw in data.items():
                ik = (raw.get("instrument_token") if isinstance(raw, dict) else None) or resp_key
                name = rev.get(ik) or rev.get(str(resp_key).replace(":", "|", 1))
                if name is None:                                  # response keyed SEGMENT:SYMBOL - match by symbol
                    sym = str(resp_key).split(":")[-1].upper()
                    name = next((n for n in keys if n.upper() == sym), None)
                parsed = parse_quote(raw, now)
                if name and parsed:
                    out[name] = parsed[0]
                    self.last_bid_ask[name] = (parsed[1], parsed[2])
        return out

    def stock_snaps(self, symbols: Iterable[str]) -> Dict[str, Snap]:
        if not self._load_master():
            return {}
        syms = list(dict.fromkeys(s.upper() for s in symbols))
        return self._snaps_for({s: self._eq[s] for s in syms if self._eq and s in self._eq})

    def index_snaps(self, names: Iterable[str]) -> Dict[str, Snap]:
        keys = {n: k for n in names if (k := self._index_key(n))}
        return self._snaps_for(keys)

    def quotes(self, symbols: List[str]) -> Dict[str, Quote]:
        out: Dict[str, Quote] = {}
        for s, sn in self.stock_snaps(symbols).items():
            bid, ask = self.last_bid_ask.get(s, (None, None))
            out[s] = Quote(s, sn.last, sn.ts, bid, ask, source=sn.source if sn.source == "upstox-stream" else self.source)
        return out

    # ---- candles ----
    def candles(self, exchange: str, symbol: str, interval: str, days: int, key: Optional[str] = None) -> pd.DataFrame:
        if interval not in INTERVALS:
            raise DataUnavailable(f"unsupported interval {interval}")
        if key is None:
            if not self._load_master():
                raise DataUnavailable(f"upstox not ready ({self.last_error})")
            key = (self._eq or {}).get(symbol.upper())
            if key is None:
                raise DataUnavailable(f"unknown NSE symbol {symbol}")
        ck = (key, interval, days)
        hit = self._candle_cache.get(ck)
        if hit and self._clock() - hit[0] < CANDLE_TTL[interval]:
            return hit[1]
        unit, n = INTERVALS[interval]
        end = datetime.now(IST)
        start = end - pd.Timedelta(days=max(1, days) + 1)
        enc = key.replace('|', '%7C')
        frames = []
        hk = ("hist",) + ck                                  # completed sessions: they do not change during the day, so cache for hours
        hit = self._candle_cache.get(hk)
        if hit and self._clock() - hit[0] < HIST_TTL:
            frames.append(hit[1])
        else:
            r = self._request(f"/v3/historical-candle/{enc}/{unit}/{n}/{end:%Y-%m-%d}/{start:%Y-%m-%d}")
            if r is not None:
                try:
                    h = parse_candles(r)
                    self._candle_cache[hk] = (self._clock(), h)
                    frames.append(h)
                except DataUnavailable:
                    pass
            elif hit:
                frames.append(hit[1])                         # keep serving the last good history rather than nothing
        # The historical endpoint returns completed sessions only; TODAY's bars come from the intraday endpoint. Without this every
        # intraday strategy saw yesterday's last bar and the decision agent rejected everything as "stale bars".
        if unit in ("minutes", "hours") or (unit == "days" and days <= 5):
            ri = self._request(f"/v3/historical-candle/intraday/{enc}/{unit}/{n}")
            if ri is not None:
                try:
                    frames.append(parse_candles(ri))
                except DataUnavailable:
                    pass
        if not frames:
            raise DataUnavailable(f"no candles ({self.last_error or 'empty response'})")
        df = pd.concat(frames)
        df = df[~df.index.duplicated(keep="last")].sort_index()
        self._candle_cache[ck] = (self._clock(), df)
        return df

    def index_candles(self, name: str, interval: str, days: int) -> pd.DataFrame:
        k = self._index_key(name)
        if not k:
            raise DataUnavailable(f"unknown index {name}")
        return self.candles("NSE", name, interval, days, key=k)
