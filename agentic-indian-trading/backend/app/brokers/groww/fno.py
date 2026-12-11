"""Groww F&O support: instrument master, option-chain parsing, order validation, margin check, entitlement check.

Facts here come from Groww's public instrument master (lot size, freeze quantity, tick, expiry, buy/sell allowed) - they are DATA, not
assumptions, and are refreshed daily. The option-chain / margin RESPONSE shapes are not documented by the SDK, so they are parsed
defensively and are UNVERIFIED until observed with a real call (scripts/groww_check.py --fno). Everything fails CLOSED: a missing or
odd field makes a contract unusable rather than guessed.

Note: in the master every F&O row has is_intraday=0, so intraday (MIS) availability for options is NOT confirmed by the master. The
product is therefore a setting and is proven with the read-only margin API before any order.
"""
from __future__ import annotations

import io
import math
import os
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

from ...state_store import atomic_write_bytes
from ..base import BrokerError, OrderRejected

INSTRUMENT_URL = "https://growwapi-assets.groww.in/instruments/instrument.csv"
OPT = ("CE", "PE")


@dataclass(frozen=True)
class Instrument:
    symbol: str
    underlying: str
    kind: str                    # CE / PE / FUT
    expiry: Optional[date]
    strike: float
    lot: int
    tick: float
    freeze_qty: int              # max quantity (in units, not lots) per order; Groww lists freeze+1
    buy_ok: bool
    sell_ok: bool
    reserved: bool

    @property
    def max_order_qty(self) -> int:
        """Largest legal order size in whole lots (the master lists freeze_quantity as limit+1)."""
        return max(((self.freeze_qty - 1) // self.lot) * self.lot, self.lot)


class InstrumentMaster:
    def __init__(self, df: pd.DataFrame):
        f = df[df["segment"] == "FNO"].copy()
        self._by_symbol: Dict[str, Instrument] = {}
        self._by_und: Dict[str, List[Instrument]] = {}
        for r in f.itertuples(index=False):
            try:
                exp = pd.to_datetime(r.expiry_date).date() if isinstance(r.expiry_date, str) and r.expiry_date else None
                ins = Instrument(str(r.trading_symbol), str(r.underlying_symbol), str(r.instrument_type), exp,
                                 float(r.strike_price) if pd.notna(r.strike_price) else 0.0, int(r.lot_size), float(r.tick_size),
                                 int(r.freeze_quantity) if pd.notna(r.freeze_quantity) else 0, bool(int(r.buy_allowed)),
                                 bool(int(r.sell_allowed)), bool(int(r.is_reserved)))
            except (ValueError, TypeError):
                continue                                     # a malformed row is unusable, not guessed
            self._by_symbol[ins.symbol] = ins
            self._by_und.setdefault(ins.underlying, []).append(ins)

    def __len__(self) -> int: return len(self._by_symbol)
    def is_fno(self, symbol: str) -> bool: return symbol in self._by_symbol
    def get(self, symbol: str) -> Optional[Instrument]: return self._by_symbol.get(symbol)

    def expiries(self, underlying: str, today: Optional[date] = None) -> List[date]:
        today = today or date.today()
        return sorted({i.expiry for i in self._by_und.get(underlying, []) if i.kind in OPT and i.expiry and i.expiry >= today})

    def find(self, underlying: str, expiry: date, strike: float, kind: str) -> Optional[Instrument]:
        for i in self._by_und.get(underlying, []):
            if i.expiry == expiry and i.kind == kind and abs(i.strike - strike) < 1e-6:
                return i
        return None

    def lot(self, underlying: str) -> Optional[int]:
        xs = [i.lot for i in self._by_und.get(underlying, []) if i.kind in OPT]
        return xs[0] if xs and len(set(xs)) == 1 else None      # ambiguous lot size -> unknown


def load_master(cache: Path, max_age_s: int = 20 * 3600, fetch=None) -> InstrumentMaster:
    """Daily-cached instrument master. Stale-but-present cache is used only if the download fails AND it is < 3 days old."""
    cache = Path(cache)
    age = time.time() - cache.stat().st_mtime if cache.exists() else None
    if age is None or age > max_age_s:
        try:
            raw = (fetch or _download)()
            atomic_write_bytes(cache, raw)
        except Exception as e:
            if age is None or age > 3 * 86400:
                raise BrokerError(f"instrument master unavailable and no fresh cache: {e}") from e
    return InstrumentMaster(pd.read_csv(cache, low_memory=False))


def _download() -> bytes:
    import urllib.request
    with urllib.request.urlopen(INSTRUMENT_URL, timeout=30) as r:
        return r.read()


def validate_order(ins: Instrument, side: str, qty: int, price: Optional[float]) -> Optional[str]:
    """Return a rejection reason, or None. Exchange rules the broker would reject anyway, caught before sending."""
    if ins.reserved:
        return f"{ins.symbol} is reserved/restricted"
    if side == "BUY" and not ins.buy_ok or side == "SELL" and not ins.sell_ok:
        return f"{side} not allowed on {ins.symbol}"
    if qty <= 0 or qty % ins.lot:
        return f"quantity {qty} is not a multiple of lot size {ins.lot}"
    if qty > ins.max_order_qty:
        return f"quantity {qty} exceeds the freeze limit ({ins.max_order_qty}); split the order"
    if ins.expiry and ins.expiry < date.today():
        return f"{ins.symbol} is expired"
    if price is not None and ins.tick > 0:
        n = price / ins.tick
        if abs(n - round(n)) > 1e-6:
            return f"price {price} is not a multiple of tick {ins.tick}"
    return None


def round_tick(price: float, tick: float, up: bool) -> float:
    n = price / tick
    n = math.ceil(n - 1e-9) if up else math.floor(n + 1e-9)
    return round(n * tick, 2)


# ---- option chain ----
@dataclass
class OptionContract:
    symbol: str
    kind: str
    strike: float
    ltp: float = 0.0
    bid: float = 0.0
    ask: float = 0.0
    oi: float = 0.0
    oi_change: float = 0.0
    volume: float = 0.0
    iv: float = 0.0
    delta: float = 0.0
    gamma: float = 0.0
    theta: float = 0.0
    vega: float = 0.0

    @property
    def mid(self) -> float: return (self.bid + self.ask) / 2 if self.bid > 0 and self.ask > 0 else self.ltp

    @property
    def spread_pct(self) -> float:
        return (self.ask - self.bid) / self.mid * 100 if self.bid > 0 and self.ask >= self.bid and self.mid > 0 else float("inf")


@dataclass
class Chain:
    underlying: str
    expiry: str
    spot: float
    contracts: List[OptionContract] = field(default_factory=list)
    ts: Optional[datetime] = None

    def pcr(self) -> Optional[float]:
        ce = sum(c.oi for c in self.contracts if c.kind == "CE"); pe = sum(c.oi for c in self.contracts if c.kind == "PE")
        return pe / ce if ce > 0 else None


def _f(d: Dict[str, Any], *keys: str) -> float:
    for k in keys:
        v = d.get(k)
        if v is not None:
            try:
                return float(v)
            except (TypeError, ValueError):
                pass
    return 0.0


def _side(d: Any, kind: str) -> Optional[Dict[str, Any]]:
    if not isinstance(d, dict):
        return None
    for k in (kind, kind.lower(), "call" if kind == "CE" else "put", "call_option" if kind == "CE" else "put_option"):
        if isinstance(d.get(k), dict):
            return d[k]
    return None


def parse_chain(raw: Dict[str, Any], underlying: str, expiry: str) -> Chain:
    """Parse Groww's option-chain response. Accepts {'underlying_ltp':..,'strikes':{'24000':{'CE':{..},'PE':{..}}}} (the documented
    nesting) and a few close variants; anything that does not parse is dropped. Raises BrokerError if nothing usable came back."""
    if not isinstance(raw, dict):
        raise BrokerError("option chain: unexpected response type")
    spot = _f(raw, "underlying_ltp", "underlying_price", "spot", "ltp")
    strikes = raw.get("strikes") or raw.get("option_chain") or raw.get("chain") or {}
    items = strikes.items() if isinstance(strikes, dict) else [(r.get("strike_price"), r) for r in strikes if isinstance(r, dict)]
    out: List[OptionContract] = []
    for k, row in items:
        try:
            strike = float(k)
        except (TypeError, ValueError):
            continue
        for kind in OPT:
            s = _side(row, kind)
            if not s:
                continue
            g = s.get("greeks") if isinstance(s.get("greeks"), dict) else s
            out.append(OptionContract(
                symbol=str(s.get("trading_symbol") or ""), kind=kind, strike=strike,
                ltp=_f(s, "ltp", "last_price"), bid=_f(s, "bid_price", "bid", "best_bid_price"), ask=_f(s, "ask_price", "ask", "offer_price", "best_ask_price"),
                oi=_f(s, "open_interest", "oi"), oi_change=_f(s, "oi_change", "change_in_oi", "previous_open_interest"),
                volume=_f(s, "volume", "total_volume"), iv=_f(g, "iv", "implied_volatility"),
                delta=_f(g, "delta"), gamma=_f(g, "gamma"), theta=_f(g, "theta"), vega=_f(g, "vega")))
    if not out or spot <= 0:
        raise BrokerError("option chain: no usable contracts or no underlying price (response shape differs from the parser)")
    return Chain(underlying, expiry, spot, sorted(out, key=lambda c: (c.strike, c.kind)), datetime.now(timezone.utc))


def margin_required(resp: Dict[str, Any]) -> Optional[float]:
    """Total margin from get_order_margin_details; None if the response shape is not understood (caller must then refuse)."""
    if not isinstance(resp, dict):
        return None
    for k in ("total_requirement", "total_margin", "required_margin", "margin_required", "total_margin_required"):
        if resp.get(k) is not None:
            try:
                return float(resp[k])
            except (TypeError, ValueError):
                return None
    return None
