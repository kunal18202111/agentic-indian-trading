"""Real-time ticks from the Upstox Market Data Feed V3 WebSocket (free; works with the read-only Analytics Token).

Why: the REST quote endpoint is polled, and the old fallback (Yahoo) is ~15 minutes late. The stream pushes every trade, so the board,
paper fills and risk checks see prices that are about a second old.

Design
  * Our own websocket-client connection with normal TLS verification (the SDK's feeder disables certificate checks, so it is not used).
  * Connection URL comes from the documented authorize endpoint: GET /v3/feed/market-data-feed/authorize -> authorized_redirect_uri.
  * Frames are protobuf; they are decoded with the proto module that ships in `upstox-python-sdk` (only the generated _pb2, no network code).
  * Subscribe requests are JSON sent as BINARY frames (documented requirement).
  * Ticks land in an in-memory table. Readers ask for a tick no older than `max_age`; anything older is treated as missing, so callers fall
    back to REST instead of trusting a dead stream.
  * Reconnects with exponential backoff forever. Never raises into the trading loop.
  * Builds 1-minute bars from ticks (open/high/low/close, volume from the cumulative traded volume `vtt`) for display and the forming bar.
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Optional
from zoneinfo import ZoneInfo

log = logging.getLogger("upstox_stream")
IST = ZoneInfo("Asia/Kolkata")
AUTHORIZE_URL = "https://api.upstox.com/v3/feed/market-data-feed/authorize"
MAX_KEYS_FULL = 1500            # documented combined limit for "full" mode; we stay well below it


@dataclass
class Tick:
    key: str
    ltp: float
    prev_close: Optional[float]
    ltt: datetime                                   # exchange last-trade time
    received: float                                 # monotonic time we got it
    bid: Optional[float] = None
    ask: Optional[float] = None
    vtt: Optional[int] = None                       # cumulative volume traded today
    atp: Optional[float] = None                     # average traded price (VWAP) today
    day_open: Optional[float] = None
    day_high: Optional[float] = None
    day_low: Optional[float] = None

    @property
    def change_pct(self) -> Optional[float]:
        return (self.ltp / self.prev_close - 1) * 100 if self.prev_close else None


@dataclass
class MinuteBar:
    start: datetime
    open: float
    high: float
    low: float
    close: float
    vol_start: Optional[int] = None
    vol_end: Optional[int] = None

    @property
    def volume(self) -> float:
        if self.vol_start is None or self.vol_end is None:
            return 0.0
        return float(max(0, self.vol_end - self.vol_start))


def _f(v: Any) -> Optional[float]:
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def _ms(v: Any) -> Optional[datetime]:
    try:
        x = float(v)
        return datetime.fromtimestamp(x / 1000.0, IST) if x > 1e11 else None
    except (TypeError, ValueError):
        return None


def parse_feed(msg: Dict[str, Any], received: float) -> List[Tick]:
    """Decoded FeedResponse (dict, camelCase as produced by protobuf json_format) -> ticks. Unknown shapes are skipped, never guessed."""
    out: List[Tick] = []
    feeds = msg.get("feeds") if isinstance(msg, dict) else None
    if not isinstance(feeds, dict):
        return out
    for key, feed in feeds.items():
        if not isinstance(feed, dict):
            continue
        body: Dict[str, Any] = {}
        if "fullFeed" in feed and isinstance(feed["fullFeed"], dict):
            ff = feed["fullFeed"]
            body = ff.get("marketFF") or ff.get("indexFF") or {}
        elif "firstLevelWithGreeks" in feed:
            body = feed["firstLevelWithGreeks"] or {}
        ltpc = body.get("ltpc") if body else feed.get("ltpc")
        if not isinstance(ltpc, dict):
            continue
        ltp = _f(ltpc.get("ltp"))
        if ltp is None or ltp <= 0:
            continue
        cp = _f(ltpc.get("cp"))
        ltt = _ms(ltpc.get("ltt")) or _ms(msg.get("currentTs")) or datetime.now(IST)
        t = Tick(key=key, ltp=ltp, prev_close=cp if cp and cp > 0 else None, ltt=ltt, received=received)
        if body:
            quotes = ((body.get("marketLevel") or {}).get("bidAskQuote") or []) if isinstance(body.get("marketLevel"), dict) else []
            if not quotes and isinstance(body.get("firstDepth"), dict):
                quotes = [body["firstDepth"]]
            if quotes and isinstance(quotes[0], dict):
                b, a = _f(quotes[0].get("bidP")), _f(quotes[0].get("askP"))
                t.bid, t.ask = (b if b and b > 0 else None), (a if a and a > 0 else None)
            vtt = _f(body.get("vtt"))
            t.vtt = int(vtt) if vtt is not None else None
            t.atp = _f(body.get("atp"))
            for o in ((body.get("marketOHLC") or {}).get("ohlc") or []) if isinstance(body.get("marketOHLC"), dict) else []:
                if isinstance(o, dict) and o.get("interval") == "1d":
                    t.day_open, t.day_high, t.day_low = _f(o.get("open")), _f(o.get("high")), _f(o.get("low"))
        out.append(t)
    return out


def _default_decoder() -> Optional[Callable[[bytes], Dict[str, Any]]]:
    try:
        from google.protobuf import json_format
        from upstox_client.feeder.proto import MarketDataFeedV3_pb2 as pb
    except Exception as e:                                       # SDK not installed: stream disabled, REST keeps working
        log.warning("upstox stream disabled: protobuf decoder unavailable (%s). pip install upstox-python-sdk", e)
        return None

    def decode(buf: bytes) -> Dict[str, Any]:
        return json_format.MessageToDict(pb.FeedResponse.FromString(buf))
    return decode


def _default_authorize(token: str) -> str:
    import httpx
    r = httpx.get(AUTHORIZE_URL, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"}, timeout=10.0)
    if r.status_code in (401, 403):
        raise PermissionError(f"Upstox rejected the token for the market feed (HTTP {r.status_code})")
    r.raise_for_status()
    d = r.json().get("data") or {}
    uri = d.get("authorized_redirect_uri") or d.get("authorizedRedirectUri")
    if not uri:
        raise RuntimeError("authorize response had no authorized_redirect_uri")
    return uri


class UpstoxStream:
    """Thread-safe tick table fed by one WebSocket connection. Start with `ensure(keys)`; read with `tick(key, max_age)`."""

    def __init__(self, token: str, authorize: Optional[Callable[[str], str]] = None,
                 decoder: Optional[Callable[[bytes], Dict[str, Any]]] = None, ws_factory: Optional[Callable[..., Any]] = None,
                 mode: str = "full", clock: Callable[[], float] = time.monotonic, max_backoff_s: float = 60.0):
        self._tok, self._authorize = token, authorize or _default_authorize
        self._decode = decoder if decoder is not None else _default_decoder()
        self._ws_factory, self.mode, self._clock, self._max_backoff = ws_factory, mode, clock, max_backoff_s
        self._lock = threading.RLock()
        self._ticks: Dict[str, Tick] = {}
        self._bars: Dict[str, List[MinuteBar]] = {}
        self._wanted: set[str] = set()
        self._subscribed: set[str] = set()
        self._ws = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self.connected = False
        self.last_msg_at: Optional[float] = None
        self.last_error: Optional[str] = None
        self.messages = 0
        self.reconnects = 0

    # ---------------- public ----------------
    @property
    def enabled(self) -> bool:
        return bool(self._tok) and self._decode is not None

    def ensure(self, keys: Iterable[str]) -> None:
        """Make sure these instrument keys are streamed. Starts the connection on first use. Never raises."""
        if not self.enabled:
            return
        new = {k for k in keys if k} - self._wanted
        with self._lock:
            if len(self._wanted | new) > MAX_KEYS_FULL:
                new = set(list(new)[: max(0, MAX_KEYS_FULL - len(self._wanted))])
            self._wanted |= new
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="upstox-stream", daemon=True)
            self._thread.start()
        elif new and self.connected:
            self._send_sub(sorted(new))

    def tick(self, key: str, max_age_s: float = 5.0) -> Optional[Tick]:
        """Latest tick if it arrived within `max_age_s` (receipt time) and the socket is up; else None (caller falls back to REST).
        A quiet instrument keeps its last tick valid while the connection itself is alive and recently active."""
        with self._lock:
            t = self._ticks.get(key)
        if t is None or not self.healthy():
            return None
        if self._clock() - t.received <= max_age_s:
            return t
        # illiquid names may not trade for a while: accept the last trade while the stream is demonstrably alive (≤ 60 s)
        return t if self._clock() - t.received <= 60.0 else None

    def healthy(self, max_silence_s: float = 15.0) -> bool:
        return self.connected and self.last_msg_at is not None and self._clock() - self.last_msg_at <= max_silence_s

    def minute_bars(self, key: str) -> List[MinuteBar]:
        with self._lock:
            return list(self._bars.get(key, []))

    def status(self) -> Dict[str, Any]:
        age = None if self.last_msg_at is None else round(self._clock() - self.last_msg_at, 1)
        return {"enabled": self.enabled, "connected": self.connected, "healthy": self.healthy(), "subscribed": len(self._subscribed),
                "wanted": len(self._wanted), "messages": self.messages, "reconnects": self.reconnects,
                "last_message_age_s": age, "error": self.last_error}

    def stop(self) -> None:
        self._stop.set()
        try:
            if self._ws is not None:
                self._ws.close()
        except Exception:
            pass

    # ---------------- ingestion (also used directly by tests) ----------------
    def on_decoded(self, msg: Dict[str, Any]) -> int:
        now = self._clock()
        self.last_msg_at = now
        self.messages += 1
        ticks = parse_feed(msg, now)
        with self._lock:
            for t in ticks:
                self._ticks[t.key] = t
                self._bar_update(t)
        return len(ticks)

    def _bar_update(self, t: Tick) -> None:
        start = t.ltt.replace(second=0, microsecond=0)
        bars = self._bars.setdefault(t.key, [])
        if bars and bars[-1].start == start:
            b = bars[-1]
            b.high, b.low, b.close = max(b.high, t.ltp), min(b.low, t.ltp), t.ltp
            if t.vtt is not None:
                b.vol_end = t.vtt
        elif not bars or start > bars[-1].start:
            prev_end = bars[-1].vol_end if bars else None
            bars.append(MinuteBar(start, t.ltp, t.ltp, t.ltp, t.ltp, vol_start=prev_end if prev_end is not None else t.vtt, vol_end=t.vtt))
            if len(bars) > 400:                                  # one session of 1-minute bars
                del bars[:-400]

    # ---------------- connection ----------------
    def _send_sub(self, keys: List[str]) -> None:
        if not keys or self._ws is None:
            return
        try:
            import websocket
            for i in range(0, len(keys), 100):
                chunk = keys[i:i + 100]
                req = {"guid": uuid.uuid4().hex, "method": "sub", "data": {"mode": self.mode, "instrumentKeys": chunk}}
                self._ws.send(json.dumps(req).encode("utf-8"), opcode=websocket.ABNF.OPCODE_BINARY)
                self._subscribed |= set(chunk)
        except Exception as e:
            self.last_error = f"subscribe failed: {type(e).__name__}: {str(e)[:100]}"
            log.warning("upstox stream %s", self.last_error)

    def _run(self) -> None:
        backoff = 2.0
        while not self._stop.is_set():
            try:
                url = self._authorize(self._tok)
                self._connect(url)                                  # blocks until the socket closes
                backoff = 2.0 if self.messages else backoff
            except PermissionError as e:
                self.last_error = str(e)
                backoff = 300.0                                    # bad token: do not hammer
            except Exception as e:
                self.last_error = f"{type(e).__name__}: {str(e)[:120]}"
            self.connected = False
            self._subscribed.clear()
            if self._stop.is_set():
                break
            self.reconnects += 1
            log.warning("upstox stream down (%s); reconnecting in %.0fs", self.last_error, backoff)
            self._stop.wait(backoff)
            backoff = min(self._max_backoff if backoff < 300 else 300.0, backoff * 2)

    def _connect(self, url: str) -> None:
        if self._ws_factory is None:
            import websocket                                       # websocket-client; TLS certificates ARE verified (default)
            factory = websocket.WebSocketApp
        else:
            factory = self._ws_factory

        def on_open(ws):
            self.connected, self.last_error = True, None
            self.last_msg_at = self._clock()
            self._subscribed.clear()
            self._send_sub(sorted(self._wanted))

        def on_message(ws, data):
            if isinstance(data, (bytes, bytearray)) and self._decode is not None:
                try:
                    self.on_decoded(self._decode(bytes(data)))
                except Exception as e:
                    self.last_error = f"decode: {str(e)[:100]}"

        def on_error(ws, err):
            self.last_error = f"{type(err).__name__}: {str(err)[:120]}"

        def on_close(ws, *a):
            self.connected = False

        self._ws = factory(url, on_open=on_open, on_message=on_message, on_error=on_error, on_close=on_close)
        self._ws.run_forever(ping_interval=20, ping_timeout=10)
