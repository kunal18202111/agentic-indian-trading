"""Angel One SmartAPI market data: live quotes (dashboard + paper fills) and candles (research, strategies, paper).

Free with an Angel One account (API key + TOTP; daily session, handled here). Orders still go through Groww; Angel is used
for DATA ONLY. Day change comes from the exchange feed (`netChange`/`percentChange`, previous close in `close`), the same
basis as every broker screen.

Failure policy matches groww_live: nothing here raises into the trading loop from the quote path. Candle calls raise
`DataUnavailable` so a strategy never trades on invented data.

UNVERIFIED against a live account (no network from the build sandbox): token resolution from the public scrip master,
response field names (taken from Angel's docs and forum examples) and rate limits. Run scripts/angel_data_check.py first.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Deque, Dict, Iterable, List, Optional, Tuple
from zoneinfo import ZoneInfo

import pandas as pd

from ..trading.types import Quote
from .groww_live import Snap, _num

log = logging.getLogger("angel_live")
IST = ZoneInfo("Asia/Kolkata")
SCRIP_MASTER_URL = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"

# display name -> (exchange, scrip-master symbol candidates). Tokens are looked up in the master, never hard-coded.
INDEX_SYMBOLS: Dict[str, Tuple[str, List[str]]] = {
    "NIFTY 50": ("NSE", ["Nifty 50"]), "BANK NIFTY": ("NSE", ["Nifty Bank"]), "NIFTY BANK": ("NSE", ["Nifty Bank"]),
    "SENSEX": ("BSE", ["SENSEX"]), "INDIA VIX": ("NSE", ["India VIX"]), "NIFTY IT": ("NSE", ["Nifty IT"]),
    "NIFTY AUTO": ("NSE", ["Nifty Auto"]), "NIFTY PHARMA": ("NSE", ["Nifty Pharma"]),
    "NIFTY FMCG": ("NSE", ["Nifty FMCG"]), "NIFTY METAL": ("NSE", ["Nifty Metal"]),
}
FALLBACK_TOKENS = {"NIFTY 50": ("NSE", "99926000"), "BANK NIFTY": ("NSE", "99926009"), "NIFTY BANK": ("NSE", "99926009")}
INTERVALS = {"1m": "ONE_MINUTE", "5m": "FIVE_MINUTE", "15m": "FIFTEEN_MINUTE", "1h": "ONE_HOUR", "1d": "ONE_DAY"}
# Angel One limits (docs + support, Dec 2026): getMarketData 50 tokens/request at 1 request/s; getCandleData 3/s but cut to
# 120/min and 5000/h. We stay below: quotes >=1.1 s apart (<=50/min), candles >=0.5 s apart (<=100/min). Order APIs are the
# only ones tied to a registered static IP; quotes and candles work from any IP.
GAP = {"getMarketData": 1.1, "getCandleData": 0.5}
BUDGET = {"getMarketData": 50, "getCandleData": 100}
CANDLE_TTL = {"1m": 25.0, "5m": 45.0, "15m": 120.0, "1h": 300.0, "1d": 6 * 3600.0}
QUOTE_BATCH = 50


def login(settings: Any) -> Any:
    """Angel One SmartAPI session (TOTP login). Official flow only; secrets are read from settings, never logged."""
    import pyotp
    from SmartApi import SmartConnect
    g = SmartConnect(api_key=settings.angel_api_key)
    d = g.generateSession(settings.angel_client_id, settings.angel_pin, pyotp.TOTP(settings.angel_totp_secret).now())
    if not isinstance(d, dict) or not d.get("status"):
        raise RuntimeError(f"angel login failed: {(d or {}).get('message', 'unknown')}")
    return g


from .groww_live import DataUnavailable  # noqa: E402  (shared type)


def _feed_time(row: Dict[str, Any], now: datetime) -> datetime:
    for k in ("exchFeedTime", "exchTradeTime"):
        v = row.get(k)
        if isinstance(v, str) and v:
            for fmt in ("%d-%b-%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
                try:
                    return datetime.strptime(v, fmt).replace(tzinfo=IST)
                except ValueError:
                    continue
    return now


def parse_angel_quote(row: Dict[str, Any], now: Optional[datetime] = None) -> Optional[Snap]:
    now = now or datetime.now(IST)
    if not isinstance(row, dict):
        return None
    last = _num(row.get("ltp"))
    if last is None or last <= 0:
        return None
    change, pct, close = _num(row.get("netChange")), _num(row.get("percentChange")), _num(row.get("close"))
    prev = last - change if change is not None and last - change > 0 else (close if close and close > 0 else None)
    if pct is None and prev:
        pct = (last / prev - 1) * 100
    if change is None and prev:
        change = last - prev
    return Snap(last, prev, change, pct, _feed_time(row, now), source="angel-live")


class ScripMaster:
    """Symbol -> token map from Angel's public instrument file; cached on disk for the day."""

    def __init__(self, cache_dir: Optional[str] = None, fetch: Optional[Callable[[], List[Dict[str, Any]]]] = None):
        self._rows: Optional[List[Dict[str, Any]]] = None
        self._eq: Dict[str, Tuple[str, str]] = {}
        self._idx: Dict[Tuple[str, str], str] = {}
        self._fetch = fetch or self._download
        self._cache = Path(cache_dir) / f"angel_scrips_{datetime.now(IST):%Y%m%d}.json" if cache_dir else None
        self._lock = threading.Lock()

    @staticmethod
    def _download() -> List[Dict[str, Any]]:
        import requests
        r = requests.get(SCRIP_MASTER_URL, timeout=60)
        r.raise_for_status()
        return r.json()

    def _load(self) -> None:
        with self._lock:
            if self._rows is not None:
                return
            rows = None
            if self._cache and self._cache.exists():
                try:
                    rows = json.loads(self._cache.read_text())
                except Exception:
                    rows = None
            if rows is None:
                rows = self._fetch()
                if self._cache:
                    try:
                        self._cache.parent.mkdir(parents=True, exist_ok=True)
                        self._cache.write_text(json.dumps(rows))
                    except Exception:
                        pass
            for r in rows:
                seg, sym = r.get("exch_seg"), str(r.get("symbol", ""))
                if seg == "NSE" and sym.endswith("-EQ"):
                    self._eq[sym[:-3]] = ("NSE", str(r.get("token")))
                if r.get("instrumenttype") in ("AMXIDX", "INDEX") or str(r.get("token", "")).startswith("999"):
                    self._idx[(seg, sym.lower())] = str(r.get("token"))
            self._rows = rows

    def equity(self, symbol: str) -> Optional[Tuple[str, str]]:
        self._load()
        return self._eq.get(symbol)

    def index(self, name: str) -> Optional[Tuple[str, str]]:
        spec = INDEX_SYMBOLS.get(name)
        try:
            self._load()
        except Exception as e:
            log.warning("angel scrip master unavailable: %s", e)
            return FALLBACK_TOKENS.get(name)
        if spec:
            ex, cands = spec
            for c in cands:
                tok = self._idx.get((ex, c.lower()))
                if tok:
                    return ex, tok
        return FALLBACK_TOKENS.get(name)


class AngelLive:
    """Thread-safe, budgeted reader (same surface as GrowwLive: index_snaps / stock_snaps / quotes / recently_ok)."""
    source = "angel-live"

    def __init__(self, api_factory: Callable[[], Any], scrips: Optional[ScripMaster] = None, retry_secs: float = 60.0,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        self._factory, self._retry, self._clock, self._sleep = api_factory, retry_secs, clock, sleep
        self.scrips = scrips or ScripMaster()
        self._g: Any = None
        self._next_try = 0.0
        self._lock = threading.RLock()
        self._calls: Dict[str, Deque[float]] = {m: deque() for m in BUDGET}
        self._last_call: Dict[str, float] = {m: -1e9 for m in BUDGET}
        self._candle_cache: Dict[tuple, Tuple[float, pd.DataFrame]] = {}
        self.last_error: Optional[str] = None
        self.last_ok: Optional[float] = None

    # ---- connection / budget ----
    def _api(self) -> Any:
        with self._lock:
            if self._g is not None:
                return self._g
            if self._clock() < self._next_try:
                return None
            try:
                self._g = self._factory()
                self.last_error = None
            except Exception as e:
                self.last_error = f"connect failed: {str(e)[:120]}"
                self._next_try = self._clock() + self._retry
                log.warning("angel data unavailable: %s", e)
            return self._g

    def _budget_ok(self, method: str, wait: float = 0.0) -> bool:
        """Per-endpoint call budget over a rolling minute. With `wait`, sleeps (up to that long) for room instead of failing."""
        deadline = self._clock() + wait
        while True:
            with self._lock:
                now = self._clock()
                q = self._calls[method]
                while q and now - q[0] > 60:
                    q.popleft()
                if len(q) < BUDGET[method]:
                    q.append(now)
                    return True
                sleep_for = 60 - (now - q[0]) + 0.05
            if self._clock() + sleep_for > deadline:
                return False
            self._sleep(sleep_for)

    def _call(self, method: str, *args: Any, wait_budget: float = 0.0) -> Any:
        g = self._api()
        if g is None or not self._budget_ok(method, wait_budget):
            return None
        with self._lock:                                       # respect each endpoint's per-second limit
            wait = GAP[method] - (self._clock() - self._last_call[method])
            if wait > 0:
                self._sleep(wait)
            self._last_call[method] = self._clock()
        try:
            r = getattr(g, method)(*args)
        except Exception as e:
            self.last_error = f"{method}: {type(e).__name__}: {str(e)[:100]}"
            return None
        if isinstance(r, dict) and r.get("status") is False:
            msg = f"{r.get('errorcode', '')} {r.get('message', '')}".strip()
            self.last_error = f"{method}: {msg[:100]}"
            if "token" in msg.lower() or "AG8001" in msg or "AB1010" in msg:      # session expired: reconnect after cool-down
                with self._lock:
                    self._g, self._next_try = None, self._clock() + self._retry
            return None
        if isinstance(r, str) and "exceeding" in r.lower():
            self.last_error = f"{method}: rate limited"
            return None
        self.last_ok = self._clock()
        return r

    @property
    def recently_ok(self) -> bool:
        return self.last_ok is not None and self._clock() - self.last_ok < 120

    # ---- quotes ----
    def _fetch(self, pairs: List[Tuple[str, str]]) -> Dict[Tuple[str, str], Snap]:
        """pairs: (exchange, token). Returns snaps keyed by (exchange, token)."""
        out: Dict[Tuple[str, str], Snap] = {}
        now = datetime.now(IST)
        by_ex: Dict[str, List[str]] = {}
        for ex, tok in pairs:
            by_ex.setdefault(ex, []).append(tok)
        for ex, toks in by_ex.items():
            for i in range(0, len(toks), QUOTE_BATCH):
                chunk = toks[i:i + QUOTE_BATCH]
                r = self._call("getMarketData", "FULL", {ex: chunk})
                rows = ((r or {}).get("data") or {}).get("fetched") or []
                for row in rows:
                    sn = parse_angel_quote(row, now)
                    tok = str(row.get("symbolToken", ""))
                    if sn and tok:
                        out[(ex, tok)] = sn
        return out

    def index_snaps(self, names: Iterable[str]) -> Dict[str, Snap]:
        want: Dict[str, Tuple[str, str]] = {}
        for n in names:
            p = self.scrips.index(n)
            if p:
                want[n] = p
        got = self._fetch(list(dict.fromkeys(want.values()))) if want else {}
        return {n: got[p] for n, p in want.items() if p in got}

    def stock_snaps(self, symbols: Iterable[str]) -> Dict[str, Snap]:
        want: Dict[str, Tuple[str, str]] = {}
        try:
            for s in symbols:
                p = self.scrips.equity(s)
                if p:
                    want[s] = p
        except Exception as e:
            self.last_error = f"scrip master: {str(e)[:100]}"
            return {}
        got = self._fetch(list(dict.fromkeys(want.values()))) if want else {}
        return {s: got[p] for s, p in want.items() if p in got}

    def quotes(self, symbols: List[str]) -> Dict[str, Quote]:
        return {s: Quote(s, sn.last, sn.ts, source=self.source) for s, sn in self.stock_snaps(symbols).items()}

    # ---- candles ----
    def candles(self, exchange: str, token: str, interval: str, days: int) -> pd.DataFrame:
        if interval not in INTERVALS:
            raise DataUnavailable(f"unsupported interval {interval}")
        now = datetime.now(IST)
        params = {"exchange": exchange, "symboltoken": token, "interval": INTERVALS[interval],
                  "fromdate": (now - timedelta(days=max(1, days) + 1)).strftime("%Y-%m-%d 09:00"),
                  "todate": now.strftime("%Y-%m-%d %H:%M")}
        key = (exchange, token, interval, days)
        hit = self._candle_cache.get(key)
        if hit and self._clock() - hit[0] < CANDLE_TTL[interval]:
            return hit[1]
        r = self._call("getCandleData", params, wait_budget=75.0)
        rows = (r or {}).get("data") if isinstance(r, dict) else None
        if not rows:
            raise DataUnavailable(f"no candles ({self.last_error or 'empty response'})")
        df = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"])
        df.index = pd.to_datetime(df.pop("ts"), utc=True).dt.tz_convert(IST)
        df = df.astype(float).dropna(subset=["close"])
        self._candle_cache[key] = (self._clock(), df)
        return df
