"""Live tick stream via KiteTicker with reconnect, last-tick timestamps for staleness checks, and a bounded
subscription list. Ticks are the source for 1-minute execution monitoring."""
from __future__ import annotations

import logging
import threading
from datetime import datetime
from typing import Callable, Dict, List, Optional
from zoneinfo import ZoneInfo

from ...trading.types import Quote

log = logging.getLogger("zerodha.ws")
IST = ZoneInfo("Asia/Kolkata")
MAX_SUBSCRIPTIONS = 200


class ZerodhaTicker:
    def __init__(self, api_key: str, access_token: str, token_to_symbol: Dict[int, str],
                 ticker_factory: Optional[Callable] = None):
        from kiteconnect import KiteTicker
        factory = ticker_factory or KiteTicker
        self.t = factory(api_key, access_token, reconnect=True, reconnect_max_tries=50, reconnect_max_delay=60)
        self.map = token_to_symbol
        self.quotes: Dict[str, Quote] = {}
        self.connected = False
        self.last_error: Optional[str] = None
        self.reconnects = 0
        self._lock = threading.Lock()
        self._wanted: List[int] = []
        self.t.on_connect = self._on_connect
        self.t.on_ticks = self._on_ticks
        self.t.on_close = self._on_close
        self.t.on_error = self._on_error
        self.t.on_reconnect = self._on_reconnect

    def start(self, tokens: List[int]) -> None:
        self._wanted = tokens[:MAX_SUBSCRIPTIONS]
        self.t.connect(threaded=True)

    def stop(self) -> None:
        try:
            self.t.close()
        except Exception:
            pass

    def _on_connect(self, ws, response) -> None:
        self.connected = True
        ws.subscribe(self._wanted)
        ws.set_mode(ws.MODE_FULL, self._wanted)
        log.info("ticker connected, %d instruments", len(self._wanted))

    def _on_ticks(self, ws, ticks) -> None:
        now = datetime.now(IST)
        with self._lock:
            for tk in ticks:
                sym = self.map.get(tk["instrument_token"])
                if not sym or not tk.get("last_price"):
                    continue
                depth = tk.get("depth") or {}
                bid = (depth.get("buy") or [{}])[0].get("price") or None
                ask = (depth.get("sell") or [{}])[0].get("price") or None
                self.quotes[sym] = Quote(sym, float(tk["last_price"]), now, bid=bid, ask=ask,
                                         volume=tk.get("volume_traded"), source="zerodha-ws")

    def _on_close(self, ws, code, reason) -> None:
        self.connected = False
        log.warning("ticker closed %s %s", code, reason)

    def _on_error(self, ws, code, reason) -> None:
        self.last_error = f"{code}: {reason}"
        log.error("ticker error %s", self.last_error)

    def _on_reconnect(self, ws, attempts) -> None:
        self.reconnects = attempts

    def get(self, symbols: List[str]) -> Dict[str, Quote]:
        with self._lock:
            return {s: self.quotes[s] for s in symbols if s in self.quotes}

    def healthy(self, max_age_s: float = 20.0) -> bool:
        if not self.connected or not self.quotes:
            return False
        newest = max(q.ts for q in self.quotes.values())
        return (datetime.now(IST) - newest).total_seconds() <= max_age_s
