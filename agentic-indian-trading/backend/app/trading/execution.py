"""Execution service: the only code that sends orders. Gatekeepers, in order:
  mode (must allow orders) -> kill switch -> risk decision (must be approved) -> idempotency -> broker.
An order is never assumed filled: we poll the broker's order status and fills. Uncertain outcomes are NOT retried;
they freeze new trading until reconciliation finds the order."""
from __future__ import annotations

import hashlib
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, List, Optional

from sqlalchemy import select

from ..brokers.base import Broker, BrokerError, OrderRejected, OrderRequest, UncertainOrder, SessionExpired
from ..config import TradingConfig
from ..database.audit import AuditLog
from ..database.models import OrderRow
from ..database.session import Database
from ..risk.engine import PortfolioState
from ..trading.killswitch import KillSwitch
from ..trading.types import Position, RiskDecision, TradeProposal

log = logging.getLogger("execution")


@dataclass
class ExecResult:
    status: str                       # FILLED / PARTIAL / NOT_FILLED / BLOCKED / REJECTED / UNCERTAIN / DUPLICATE
    filled_qty: int = 0
    avg_price: float = 0.0
    order_id: Optional[str] = None
    message: str = ""


def idem_key(symbol: str, strategy: str, bar_ts: str, side: str, purpose: str) -> str:
    return hashlib.sha1(f"{symbol}|{strategy}|{bar_ts}|{side}|{purpose}".encode()).hexdigest()[:20]


class ExecutionService:
    def __init__(self, db: Database, audit: AuditLog, kill: KillSwitch, get_cfg: Callable[[], TradingConfig],
                 get_broker: Callable[[], Optional[Broker]], get_mode: Callable[[], str],
                 sleep: Callable[[float], None] = time.sleep):
        self.db, self.audit, self.kill, self.get_cfg, self.get_broker, self.get_mode = db, audit, kill, get_cfg, get_broker, get_mode
        self.sleep = sleep
        self.uncertain: List[str] = []              # idempotency keys awaiting reconciliation
        self.order_times: List[datetime] = []

    # ---- gates ----
    def _orders_allowed(self) -> Optional[str]:
        mode = self.get_mode()
        if mode not in ("PAPER", "LIVE_AUTONOMOUS"):
            return f"mode {mode} does not place orders"
        if self.get_broker() is None:
            return "no broker connected"
        return None

    def _save(self, key, req: OrderRequest, status, broker, mode, purpose, oid=None, filled=0, avg=0.0, msg=""):
        with self.db.session() as s:
            row = s.scalars(select(OrderRow).where(OrderRow.idem_key == key)).first()
            if row is None:
                row = OrderRow(idem_key=key, mode=mode, broker=broker.name, symbol=req.symbol, side=req.side,
                               qty=req.qty, order_type=req.order_type, price=req.price,
                               trigger_price=req.trigger_price, status=status, purpose=purpose)
                s.add(row)
            row.status, row.broker_order_id, row.filled_qty, row.avg_price = status, oid, filled, avg
            row.message = msg

    def _seen(self, key: str) -> Optional[OrderRow]:
        with self.db.session() as s:
            return s.scalars(select(OrderRow).where(OrderRow.idem_key == key)).first()

    # ---- core ----
    def _send_and_confirm(self, req: OrderRequest, key: str, purpose: str, wait: bool = True) -> ExecResult:
        cfg, broker, mode = self.get_cfg(), self.get_broker(), self.get_mode()
        req.tag = key
        try:
            oid = broker.place_order(req)
        except OrderRejected as e:
            self._save(key, req, "REJECTED", broker, mode, purpose, msg=str(e))
            self.audit.record("order_rejected", {"key": key, "symbol": req.symbol, "err": str(e)})
            return ExecResult("REJECTED", message=str(e))
        except (UncertainOrder, SessionExpired, BrokerError) as e:
            # We do not know whether the order reached the exchange. Do NOT resend.
            found = self._reconcile_tag(key)
            if found is None:
                self.uncertain.append(key)
                self._save(key, req, "UNCERTAIN", broker, mode, purpose, msg=str(e))
                self.audit.record("order_uncertain", {"key": key, "symbol": req.symbol, "err": str(e)})
                return ExecResult("UNCERTAIN", message=str(e))
            oid = found.order_id
        self._save(key, req, "SENT", broker, mode, purpose, oid=oid)
        self.audit.record("order_sent", {"key": key, "id": oid, "symbol": req.symbol, "side": req.side, "qty": req.qty,
                                         "type": req.order_type, "price": req.price, "trigger": req.trigger_price})
        if not wait:
            return ExecResult("PENDING", order_id=oid)
        return self._confirm(req, key, oid, purpose, cfg.order_timeout_secs)

    def _confirm(self, req, key, oid, purpose, timeout) -> ExecResult:
        broker, mode = self.get_broker(), self.get_mode()
        deadline = time.monotonic() + timeout
        o = None
        while True:
            if hasattr(broker, "process"):
                broker.process()
            try:
                o = broker.get_order(oid)
            except Exception as e:
                log.warning("status poll failed: %s", e)
            if o is not None and o.terminal:
                break
            if time.monotonic() >= deadline:
                break
            self.sleep(0.5)
        if o is None:
            self.uncertain.append(key)
            self._save(key, req, "UNCERTAIN", broker, mode, purpose, oid=oid, msg="status unknown after timeout")
            return ExecResult("UNCERTAIN", order_id=oid, message="status unknown")
        if not o.terminal:                              # timed out while working: cancel the remainder, then re-read
            try:
                broker.cancel_order(oid)
                self.sleep(0.2)
                o = broker.get_order(oid)
            except Exception as e:
                log.warning("cancel failed: %s", e)
        status = "FILLED" if o.status == "COMPLETE" and o.filled_qty >= req.qty else (
            "PARTIAL" if o.filled_qty > 0 else ("REJECTED" if o.status == "REJECTED" else "NOT_FILLED"))
        self._save(key, req, o.status, broker, mode, purpose, oid=oid, filled=o.filled_qty, avg=o.avg_price, msg=o.message)
        self.audit.record("order_result", {"key": key, "id": oid, "status": o.status, "filled": o.filled_qty, "avg": o.avg_price})
        return ExecResult(status, o.filled_qty, o.avg_price, oid, o.message)

    def _reconcile_tag(self, key: str):
        try:
            return self.get_broker().find_by_tag(key)
        except Exception:
            return None

    # ---- public API ----
    def enter(self, proposal: TradeProposal, decision: RiskDecision, state: PortfolioState) -> ExecResult:
        why = self._orders_allowed()
        if why:
            return ExecResult("BLOCKED", message=why)
        if self.kill.engaged:
            return ExecResult("BLOCKED", message="kill switch engaged")
        if self.uncertain:
            return ExecResult("BLOCKED", message="unreconciled orders pending")
        if not decision.approved or decision.qty < 1:
            return ExecResult("BLOCKED", message="risk manager did not approve")   # defence in depth
        sig, cfg = proposal.signal, self.get_cfg()
        short = sig.side == "SHORT"
        if short and self.get_mode() != "PAPER":
            return ExecResult("BLOCKED", message="short selling is paper-only")
        side = "SELL" if short else "BUY"
        key = idem_key(sig.symbol, sig.strategy, sig.bar_ts, side, "ENTRY")
        if self._seen(key):
            return ExecResult("DUPLICATE", message="this signal was already submitted")
        buf = cfg.entry_limit_buffer_pct / 100
        limit = round(sig.entry * (1 - buf if short else 1 + buf), 2)
        req = OrderRequest(sig.symbol, side, decision.qty, "LIMIT", price=limit, short_open=short)
        self.order_times.append(datetime.now(timezone.utc))
        return self._send_and_confirm(req, key, "ENTRY")

    def place_stop(self, pos: Position, qty: int, stamp: str = "") -> ExecResult:
        """Arm broker-side protection for an open position: a stop leg and a target leg (one-cancels-other where the broker has it)."""
        why = self._orders_allowed()
        if why:
            return ExecResult("BLOCKED", message=why)
        side = "BUY" if pos.short else "SELL"           # a short's protection buys it back
        key = idem_key(pos.symbol, pos.strategy, pos.entry_ts.isoformat() + f"|{qty}|{round(pos.stop, 2)}" + (f"|{stamp}" if stamp else ""), side, "STOP")
        if self._seen(key):
            return ExecResult("DUPLICATE")
        broker, mode = self.get_broker(), self.get_mode()
        req = OrderRequest(pos.symbol, side, qty, "SL", price=round(pos.stop, 2), trigger_price=round(pos.stop, 2), tag=key)
        try:
            pid = broker.place_protection(pos.symbol, side, qty, round(pos.stop, 2), round(pos.target, 2), tag=key)
        except OrderRejected as e:
            self._save(key, req, "REJECTED", broker, mode, "STOP", msg=str(e))
            return ExecResult("REJECTED", message=str(e))
        except (UncertainOrder, SessionExpired, BrokerError) as e:
            self.uncertain.append(key)
            self._save(key, req, "UNCERTAIN", broker, mode, "STOP", msg=str(e))
            self.audit.record("order_uncertain", {"key": key, "symbol": pos.symbol, "err": str(e), "purpose": "STOP"})
            return ExecResult("UNCERTAIN", message=str(e))
        self._save(key, req, "SENT", broker, mode, "STOP", oid=pid)
        self.audit.record("order_sent", {"key": key, "id": pid, "symbol": pos.symbol, "side": side, "qty": qty, "type": "PROTECTION",
                                         "stop": pos.stop, "target": pos.target})
        return ExecResult("PENDING", order_id=pid)

    def move_stop(self, pos: Position) -> Optional[str]:
        """Trail the broker-side stop to pos.stop. Returns the protection id to keep (it changes if the adapter had to recreate it)."""
        if not pos.stop_order_id or self._orders_allowed():
            return pos.stop_order_id
        try:
            return self.get_broker().modify_protection(pos.stop_order_id, stop=round(pos.stop, 2), target=round(pos.target, 2),
                                                       side="BUY" if pos.short else "SELL")
        except Exception as e:
            log.warning("could not move the stop for %s: %s", pos.symbol, e)
            self.audit.record("stop_modify_failed", {"symbol": pos.symbol, "err": str(e)[:120]})
            return pos.stop_order_id

    def exit(self, pos: Position, reason: str, qty: Optional[int] = None, stamp: str = "") -> ExecResult:
        """Exits are allowed even when the kill switch is engaged (flattening is risk-reducing)."""
        why = self._orders_allowed()
        if why:
            return ExecResult("BLOCKED", message=why)
        broker = self.get_broker()
        if pos.stop_order_id:
            try:
                broker.cancel_protection(pos.stop_order_id)
            except Exception as e:
                log.warning("could not cancel stop %s: %s", pos.stop_order_id, e)
            pos.stop_order_id = None                      # the caller re-arms protection if this exit does not complete
        q = qty or pos.qty
        side = "BUY" if pos.short else "SELL"
        key = idem_key(pos.symbol, pos.strategy, pos.entry_ts.isoformat() + stamp, side, "EXIT")
        if self._seen(key):
            return ExecResult("DUPLICATE")
        px = (pos.last_price or pos.entry) * (1.005 if pos.short else 0.995)
        req = OrderRequest(pos.symbol, side, q, "LIMIT", price=round(px, 2))
        self.order_times.append(datetime.now(timezone.utc))
        return self._send_and_confirm(req, key, "EXIT")

    def reconcile_uncertain(self) -> List[str]:
        """Resolve UNCERTAIN orders from the broker's order book. Returns keys still unresolved."""
        broker = self.get_broker()
        if broker is None:
            return list(self.uncertain)
        still = []
        for key in self.uncertain:
            o = self._reconcile_tag(key)
            if o is None:
                still.append(key)
                continue
            with self.db.session() as s:
                row = s.scalars(select(OrderRow).where(OrderRow.idem_key == key)).first()
                if row:
                    row.status, row.broker_order_id, row.filled_qty, row.avg_price = o.status, o.order_id, o.filled_qty, o.avg_price
            self.audit.record("order_reconciled", {"key": key, "id": o.order_id, "status": o.status, "filled": o.filled_qty})
        self.uncertain = still
        return still
