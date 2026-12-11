"""Instrument master: symbol -> instrument_token, tick size, lot, circuit-relevant flags. Cached once per day."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional

from .zerodha_client import ZerodhaClient


class InstrumentMaster:
    def __init__(self, client: ZerodhaClient, cache_dir: str = ".secrets"):
        self.client = client
        self.cache = Path(cache_dir) / f"instruments_{date.today().isoformat()}.json"
        self._by_symbol: Dict[str, dict] = {}

    def load(self, force: bool = False) -> int:
        if self.cache.exists() and not force:
            rows = json.loads(self.cache.read_text())
        else:
            rows = self.client.read("instruments", "NSE")
            rows = [{k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in r.items()} for r in rows]
            self.cache.parent.mkdir(parents=True, exist_ok=True)
            self.cache.write_text(json.dumps(rows))
        # cash-equity series only; EQ excludes BE (trade-to-trade), SM, etc.
        self._by_symbol = {r["tradingsymbol"]: r for r in rows
                           if r.get("exchange") == "NSE" and r.get("instrument_type") == "EQ"
                           and r.get("segment") == "NSE" and r.get("name")}
        return len(self._by_symbol)

    def token(self, symbol: str) -> Optional[int]:
        r = self._by_symbol.get(symbol)
        return int(r["instrument_token"]) if r else None

    def tradable(self, symbol: str) -> bool:
        return symbol in self._by_symbol

    def tick_size(self, symbol: str) -> float:
        return float(self._by_symbol.get(symbol, {}).get("tick_size", 0.05) or 0.05)

    def symbols(self) -> List[str]:
        return sorted(self._by_symbol)

    def symbol_for_token(self, token: int) -> Optional[str]:
        for s, r in self._by_symbol.items():
            if int(r["instrument_token"]) == token:
                return s
        return None
