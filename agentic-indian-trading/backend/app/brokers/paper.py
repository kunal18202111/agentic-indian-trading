"""PaperBroker: independent simulator. Never touches a real account. Fills use a supplied price feed
(real quotes or a replay), apply slippage and the same charges model as live. Supports partial fills,
rejections, SL orders and idempotency by tag."""
from __future__ import annotations

import itertools
import threading
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from ..trading import costs
from ..trading.types import Quote
from .base import Broker, BrokerOrder, BrokerPosition, OrderRejected, OrderRequest


class PaperBroker(Broker):
    name = "paper"
    is_live = False

    def __init__(self, price_feed: Callable[[List[str]], Dict[str, Quote]], capital: float = 50_000.0,
                 slippage_pct: float = 0.05, max_fill_qty: Optional[int] = None,
                 max_fill_per_order: Optional[int] = None):
        self._feed = price_feed
        self.cash = capital
        self.start_capital = capital
        self.slip = slippage_pct / 100
        self.max_fill_per_order = max_fill_per_order   # total liquidity available per order (simulates thin books)
        self.max_fill_qty = max_fill_qty            # simulate partial fills per processing step
        self._orders: Dict[str, BrokerOrder] = {}
        self._oco: Dict[str, Optional[str]] = {}            # protection id (the stop leg's order id) -> target leg order id
        self._leg_of: Dict[str, str] = {}                   # either leg's order id -> protection id
        self._pos: Dict[str, BrokerPosition] = {}
        self._trades: List[Dict[str, Any]] = []
        self._ids = itertools.count(1)
        self._lock = threading.RLock()
        self.charges_paid = 0.0
        self.realized = 0.0

    def restore(self, cash: float, positions: List[Any]) -> Dict[str, str]:
        """Rebuild the simulated account after a restart: set cash, re-create each open position and re-place its protective
        stop. Returns {symbol: new stop order id}. Without this, a restart leaves positions with no broker-side stop."""
        ids: Dict[str, str] = {}
        with self._lock:
            self.cash = cash
            for p in positions:
                self._pos[p.symbol] = BrokerPosition(p.symbol, -p.qty if p.short else p.qty, p.entry, p.last_price or p.entry)
                ids[p.symbol] = self.place_protection(p.symbol, "BUY" if p.short else "SELL", p.qty, p.stop, p.target)
        return ids

    # --- account ---
    def profile(self): return {"broker": "paper", "user": "paper-account"}
    def funds(self): return self.cash
    def quote(self, symbols): return self._feed(symbols)
    def holdings(self): return []
    def trades(self): return list(self._trades)

    # --- orders ---
    def place_order(self, req: OrderRequest, _leg: bool = False) -> str:
        with self._lock:
            if req.tag:
                for o in self._orders.values():
                    if o.tag == req.tag:
                        return o.order_id                     # idempotent: same tag -> same order
            if req.qty <= 0:
                raise OrderRejected("quantity must be positive")
            if req.product != "MIS":
                raise OrderRejected("only intraday MIS is allowed")
            oid = f"P{next(self._ids):06d}"
            o = BrokerOrder(oid, req.symbol, req.side, req.qty, "OPEN", tag=req.tag, order_type=req.order_type,
                            price=req.price, trigger_price=req.trigger_price, ts=datetime.now(timezone.utc))
            held = self._pos.get(req.symbol)
            covering = req.side == "BUY" and held is not None and held.qty < 0
            opening_short = req.side == "SELL" and req.short_open and (held is None or held.qty <= 0)
            if req.side == "BUY" and not covering and req.qty * (req.price or self._ltp(req.symbol) or 0) > self.cash + 1e-6:
                o.status, o.message = "REJECTED", "insufficient funds (no leverage)"
            elif opening_short and req.qty * (req.price or self._ltp(req.symbol) or 0) > self.cash + 1e-6:
                o.status, o.message = "REJECTED", "insufficient margin for the short (no leverage)"
            elif req.side == "SELL" and not opening_short and not _leg and not self._can_sell(req):
                o.status, o.message = "REJECTED", "no long position to sell (shorting needs an explicit short entry)"
            elif req.order_type in ("SL", "SL-M"):
                o.status = "TRIGGER PENDING"
            self._orders[oid] = o
            if o.status == "OPEN":
                self._try_fill(o)
            return oid

    # --- protection: stop leg + target leg, one-cancels-other (mirrors Groww OCO) ---
    def place_protection(self, symbol, side, qty, stop, target=None, tag=""):
        with self._lock:
            buf = 1.005 if side == "BUY" else 0.995
            sl = self.place_order(OrderRequest(symbol, side, qty, "SL", price=round(stop * buf, 2), trigger_price=round(stop, 2),
                                               tag=f"{tag}S" if tag else ""), _leg=True)
            tg = None
            if target:
                tg = self.place_order(OrderRequest(symbol, side, qty, "LIMIT", price=round(target, 2), tag=f"{tag}T" if tag else ""), _leg=True)
            self._oco[sl] = tg
            self._leg_of[sl] = sl
            if tg:
                self._leg_of[tg] = sl
            return sl

    def get_protection(self, pid):
        with self._lock:
            sl, tg = self._orders[pid], self._orders.get(self._oco.get(pid) or "")
            for leg in (sl, tg):
                if leg is not None and leg.status == "COMPLETE":
                    return leg
            return sl

    def modify_protection(self, pid, stop=None, target=None, side="SELL"):
        with self._lock:
            if stop is not None:
                buf = 1.005 if side == "BUY" else 0.995
                self.modify_order(pid, price=round(stop * buf, 2), trigger_price=stop)
            tg = self._oco.get(pid)
            if target is not None and tg:
                self.modify_order(tg, price=round(target, 2))
            return pid

    def cancel_protection(self, pid):
        with self._lock:
            for oid in (pid, self._oco.get(pid)):
                if oid and oid in self._orders:
                    self.cancel_order(oid)

    def _can_sell(self, req: OrderRequest) -> bool:
        held = self._pos.get(req.symbol)
        pending = sum(x.qty - x.filled_qty for x in self._orders.values()
                      if x.symbol == req.symbol and x.side == "SELL" and not x.terminal)
        return bool(held and held.qty - pending >= req.qty)

    def _ltp(self, symbol: str) -> Optional[float]:
        q = self._feed([symbol]).get(symbol)
        return q.ltp if q else None

    def process(self) -> None:
        """Advance the simulation: try to fill working orders and trigger stops. Call on every price update."""
        with self._lock:
            for o in list(self._orders.values()):
                if o.terminal:
                    continue
                if o.status == "TRIGGER PENDING":
                    p = self._ltp(o.symbol)
                    if p is not None and o.trigger_price is not None and (
                            (o.side == "SELL" and p <= o.trigger_price) or (o.side == "BUY" and p >= o.trigger_price)):
                        o.status = "OPEN"
                if o.status == "OPEN":
                    self._try_fill(o)

    def _try_fill(self, o: BrokerOrder) -> None:
        p = self._ltp(o.symbol)
        if p is None:
            return
        px = p * (1 + self.slip) if o.side == "BUY" else p * (1 - self.slip)
        if o.order_type == "LIMIT" and o.price is not None:
            if (o.side == "BUY" and px > o.price) or (o.side == "SELL" and px < o.price):
                return                                        # not marketable yet
        if o.order_type == "SL" and o.price is not None and (
                (o.side == "SELL" and px < o.price) or (o.side == "BUY" and px > o.price)):
            return
        remaining = o.qty - o.filled_qty
        if self.max_fill_per_order is not None:
            remaining = min(remaining, self.max_fill_per_order - o.filled_qty)
            if remaining <= 0:
                return
        take = min(remaining, self.max_fill_qty) if self.max_fill_qty else remaining
        self._fill(o, take, px)

    def _fill(self, o: BrokerOrder, qty: int, px: float) -> None:
        fee = costs.charges(o.side, qty, px)
        self.charges_paid += fee
        total = o.avg_price * o.filled_qty + px * qty
        o.filled_qty += qty
        o.avg_price = total / o.filled_qty
        pos = self._pos.get(o.symbol)
        if o.side == "BUY" and pos is not None and pos.qty < 0:
            # buying back a short: release the margin held at the short's average price, book the gain or loss
            cover = min(qty, -pos.qty)
            self.cash += cover * pos.avg_price + (pos.avg_price - px) * cover - fee
            self.realized += (pos.avg_price - px) * cover - fee
            pos.qty += cover
            if pos.qty == 0:
                del self._pos[o.symbol]
        elif o.side == "BUY":
            self.cash -= qty * px + fee
            self.realized -= fee
            if pos:
                new_qty = pos.qty + qty
                pos.avg_price = (pos.avg_price * pos.qty + px * qty) / new_qty
                pos.qty = new_qty
            else:
                self._pos[o.symbol] = BrokerPosition(o.symbol, qty, px, px)
        elif pos is None or pos.qty <= 0:
            # opening / adding to a short: margin = notional, no leverage
            self.cash -= qty * px + fee
            self.realized -= fee
            if pos:
                new_qty = -pos.qty + qty
                pos.avg_price = (pos.avg_price * -pos.qty + px * qty) / new_qty
                pos.qty = -new_qty
            else:
                self._pos[o.symbol] = BrokerPosition(o.symbol, -qty, px, px)
        else:
            self.cash += qty * px - fee
            self.realized += (px - pos.avg_price) * qty - fee
            pos.qty -= qty
            if pos.qty == 0:
                del self._pos[o.symbol]
        self._trades.append({"order_id": o.order_id, "symbol": o.symbol, "side": o.side, "qty": qty,
                             "price": round(px, 2), "charges": round(fee, 4),
                             "ts": datetime.now(timezone.utc).isoformat()})
        o.status = "COMPLETE" if o.filled_qty >= o.qty else "OPEN"
        pid = self._leg_of.get(o.order_id)
        if pid and o.status == "COMPLETE":                   # one leg executed: cancel the other
            for oid in (pid, self._oco.get(pid)):
                if oid and oid != o.order_id and oid in self._orders and not self._orders[oid].terminal:
                    self._orders[oid].status = "CANCELLED"

    def modify_order(self, order_id, price=None, trigger_price=None, qty=None):
        with self._lock:
            o = self._orders[order_id]
            if o.terminal:
                raise OrderRejected("order already final")
            if price is not None: o.price = price
            if trigger_price is not None: o.trigger_price = trigger_price
            if qty is not None: o.qty = max(qty, o.filled_qty)
            return order_id

    def cancel_order(self, order_id):
        with self._lock:
            o = self._orders[order_id]
            if not o.terminal:
                o.status = "CANCELLED"

    def get_order(self, order_id): return self._orders[order_id]
    def orders(self): return list(self._orders.values())

    def positions(self):
        out = []
        for p in self._pos.values():
            lp = self._ltp(p.symbol) or p.avg_price
            out.append(BrokerPosition(p.symbol, p.qty, p.avg_price, lp, "MIS", (lp - p.avg_price) * p.qty))
        return out
