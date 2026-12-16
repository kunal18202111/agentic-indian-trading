"""Portfolio manager: owns open positions, applies shared exit rules, journals every closed trade,
reconciles with the broker, and squares off before the deadline (never relying on broker auto square-off)."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy import select

from ..brokers.base import Broker
from ..config import TradingConfig
from ..database.audit import AuditLog
from ..database.models import FillSlipRow, EquityRow, Setting, TradeRow
from ..database.session import Database
from ..risk.engine import PortfolioState
from ..trading import costs
from ..trading.execution import ExecutionService
from ..trading.types import Position, Quote, TradeProposal
from .exit_rules import evaluate_exit

log = logging.getLogger("portfolio")
IST = ZoneInfo("Asia/Kolkata")


class PortfolioManager:
    POS_KEY = "open_positions"

    def __init__(self, db: Database, audit: AuditLog, exec_: ExecutionService, get_cfg: Callable[[], TradingConfig],
                 get_mode: Callable[[], str], get_broker: Callable[[], Optional[Broker]]):
        self.db, self.audit, self.exec, self.get_cfg, self.get_mode, self.get_broker = db, audit, exec_, get_cfg, get_mode, get_broker
        self.positions: Dict[str, Position] = {}
        self.day_halted = False
        self.last_reconcile_issue: Optional[str] = None
        self._load()

    # ---- persistence of open positions (survives restarts) ----
    def _save(self) -> None:
        payload = [p.to_dict() for p in self.positions.values()]
        with self.db.session() as s:
            row = s.get(Setting, self.POS_KEY)
            if row is None:
                s.add(Setting(key=self.POS_KEY, value=payload))
            else:
                row.value = payload

    def _load(self) -> None:
        with self.db.session() as s:
            row = s.get(Setting, self.POS_KEY)
            for d in (row.value if row else []):
                d = {k: v for k, v in d.items() if k != "unrealised"}
                d["entry_ts"] = datetime.fromisoformat(d["entry_ts"])
                self.positions[d["symbol"]] = Position(**d)

    # ---- ledger ----
    def journal(self, mode: Optional[str] = None) -> List[TradeRow]:
        with self.db.session() as s:
            q = select(TradeRow)
            if mode:
                q = q.where(TradeRow.mode == mode)
            return list(s.scalars(q.order_by(TradeRow.exit_ts)))

    golive = None                                               # set by TradingSystem: Step 7 stage machine

    def incident(self, what: str) -> None:
        """A live-mode integrity incident demotes the go-live stage by one (never automatic promotion)."""
        if self.golive is not None and self.get_mode().startswith("LIVE"):
            try:
                self.golive.record_incident(what)
            except Exception:
                pass

    def realized(self, since: datetime, mode: str) -> float:
        return sum(t.net_pnl for t in self.journal(mode) if t.exit_ts.astimezone(timezone.utc) >= since.astimezone(timezone.utc))

    def state(self, now: Optional[datetime] = None) -> PortfolioState:
        cfg, mode = self.get_cfg(), self.get_mode()
        now = (now or datetime.now(IST)).astimezone(IST)
        day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
        week0 = day0 - pd.Timedelta(days=day0.weekday())
        total = sum(t.net_pnl for t in self.journal(mode))
        invested = sum(p.qty * p.entry for p in self.positions.values())
        cash = cfg.capital + total - invested
        eq_hist = [cfg.capital + c for c in pd.Series([t.net_pnl for t in self.journal(mode)]).cumsum().tolist()] or [cfg.capital]
        st = PortfolioState(cash=cash, positions=list(self.positions.values()),
                            realized_today=self.realized(day0, mode), realized_week=self.realized(week0, mode),
                            peak_equity=max(eq_hist + [cfg.capital]), day_halted=self.day_halted,
                            uncertain_orders=len(self.exec.uncertain), order_times=list(self.exec.order_times),
                            qty_cap=self.golive.qty_cap() if self.golive is not None else None)
        st.open_order_symbols = set()
        broker = self.get_broker()
        if broker is not None and mode == "LIVE_AUTONOMOUS":
            try:
                st.broker_funds = broker.funds()
            except Exception:
                st.broker_funds = 0.0            # cannot verify funds: fail closed
        return st

    def restore_paper(self, broker) -> None:
        """After a restart the in-memory paper broker is empty while the ledger still holds open positions. Re-create them
        (and their protective stops) so reconcile passes and the stops actually exist."""
        if not self.positions:
            return
        total = sum(t.net_pnl for t in self.journal(self.get_mode()))
        invested = sum(p.qty * p.entry for p in self.positions.values())
        ids = broker.restore(self.get_cfg().capital + total - invested, list(self.positions.values()))
        for sym, oid in ids.items():
            self.positions[sym].stop_order_id = oid
        self._save()
        self.audit.record("paper_positions_restored", {"symbols": list(ids)})

    # ---- lifecycle ----
    def open_position(self, proposal: TradeProposal, qty: int, price: float, now: datetime) -> Position:
        sig = proposal.signal
        pos = Position(sig.symbol, sig.strategy, qty, price, sig.stop, sig.target, now, sig.stop, proposal.sector,
                       "; ".join(sig.reasons), last_price=price, high_water=price,
                       entry_charges=costs.charges("SELL" if sig.side == "SHORT" else "BUY", qty, price), side=sig.side)
        self.positions[sig.symbol] = pos
        try:                                                     # Step 7: entry slippage vs the signal price, for the model-vs-reality comparison
            adverse = ((price - sig.entry) if sig.side != "SHORT" else (sig.entry - price)) / sig.entry * 1e4
            with self.db.session() as s_:
                s_.add(FillSlipRow(mode=self.get_mode(), symbol=sig.symbol, ts=now, signal_px=sig.entry, fill_px=price, adverse_bps=adverse))
        except Exception:
            pass
        res = self.exec.place_stop(pos, qty)
        if res.order_id:
            pos.stop_order_id = res.order_id
        elif res.status not in ("BLOCKED",):
            self.audit.record("stop_order_failed", {"symbol": sig.symbol, "status": res.status, "msg": res.message})
        self._save()
        self.audit.record("position_opened", pos.to_dict())
        return pos

    def _close(self, pos: Position, exit_price: float, qty: int, reason: str, now: datetime) -> None:
        gross = ((pos.entry - exit_price) if pos.short else (exit_price - pos.entry)) * qty
        entry_ch = pos.entry_charges * qty / pos.qty if pos.qty else 0.0
        ch = entry_ch + costs.charges("BUY" if pos.short else "SELL", qty, exit_price)
        with self.db.session() as s:
            s.add(TradeRow(mode=self.get_mode(), symbol=pos.symbol, strategy=pos.strategy, qty=qty,
                           entry_ts=pos.entry_ts, exit_ts=now, entry_price=pos.entry, exit_price=exit_price,
                           stop=pos.initial_stop, target=pos.target, entry_reason=pos.entry_reason,
                           exit_reason=reason, gross_pnl=round(gross, 2), charges=round(ch, 2),
                           net_pnl=round(gross - ch, 2)))
        self.audit.record("trade_closed", {"symbol": pos.symbol, "reason": reason, "qty": qty, "exit": exit_price,
                                           "net": round(gross - ch, 2)})
        pos.qty -= qty
        pos.entry_charges -= entry_ch
        if pos.qty <= 0:
            self.positions.pop(pos.symbol, None)
        self._save()

    def _rearm(self, pos: Position) -> None:
        """Put broker-side protection back on whatever quantity is still open. exit() cancels it first, so an exit that does not
        fully fill (unfilled, partial, timeout) would otherwise leave the remainder with no stop at all."""
        res = self.exec.place_stop(pos, pos.qty, stamp="r" + datetime.now(timezone.utc).strftime("%H%M%S%f"))   # a fresh key: the original STOP key already exists
        if res.order_id:
            pos.stop_order_id = res.order_id
            self.audit.record("protection_rearmed", {"symbol": pos.symbol, "qty": pos.qty, "id": res.order_id})
        else:
            self.audit.record("protection_rearm_failed", {"symbol": pos.symbol, "status": res.status, "msg": res.message})
        self._save()

    def _do_exit(self, pos: Position, reason: str, now: datetime) -> bool:
        res = self.exec.exit(pos, reason, stamp=now.strftime("%H%M%S"))
        if res.filled_qty > 0:
            self._close(pos, res.avg_price, res.filled_qty, reason, now)
        else:
            self.audit.record("exit_not_filled", {"symbol": pos.symbol, "reason": reason, "status": res.status, "msg": res.message})
        if pos.symbol in self.positions and res.status != "BLOCKED":       # still (partly) open: it must not be left unprotected
            self._rearm(pos)
        return res.filled_qty > 0

    def monitor(self, quotes: Dict[str, Quote], now: datetime, bars: Optional[Dict[str, pd.Series]] = None) -> List[str]:
        """Called about every minute with fresh quotes; `bars` carries the just-completed 5m bar per symbol."""
        cfg, events = self.get_cfg(), []
        broker = self.get_broker()
        for sym, pos in list(self.positions.items()):
            # 0) did the broker-side protective stop already execute? Book it; never send a second sell.
            if pos.stop_order_id and broker is not None:
                try:
                    so = broker.get_protection(pos.stop_order_id)
                except Exception:
                    so = None
                if so is not None and so.status == "COMPLETE" and so.filled_qty > 0:
                    hit_target = (so.avg_price <= pos.target) if pos.short else (so.avg_price >= pos.target)
                    moved = (pos.stop >= pos.entry) if not pos.short else (pos.stop <= pos.entry)
                    why = "target (broker order)" if hit_target else ("trailing/breakeven stop (broker order)" if moved else "stop-loss (broker order)")
                    self._close(pos, so.avg_price, so.filled_qty, why, now)
                    events.append(f"{sym}: {why} executed at {so.avg_price:.2f}")
                    continue
                if so is not None and so.status in ("CANCELLED", "REJECTED"):
                    pos.stop_order_id = None
                    self.audit.record("stop_order_lost", {"symbol": sym, "status": so.status})
                    self._rearm(pos)
                    events.append(f"{sym}: protective order was {so.status}; re-armed" if pos.stop_order_id else
                                  f"{sym}: protective order is {so.status} and could not be re-armed; software stop only")
            q = quotes.get(sym)
            if q is None or (now - q.ts.astimezone(IST)).total_seconds() > cfg.quote_stale_secs * 3:
                events.append(f"{sym}: no fresh price, holding stop order only")
                continue
            pos.last_price = q.ltp
            d = evaluate_exit(pos, q.ltp, now.astimezone(IST), cfg, (bars or {}).get(sym))
            if d.exit:
                if self._do_exit(pos, d.reason, now):
                    events.append(f"{sym}: exited ({d.reason})")
            elif d.new_stop and ((round(d.new_stop, 2) < pos.stop) if pos.short else (round(d.new_stop, 2) > pos.stop)):
                # compare at the stored (2-decimal) precision, or a rounded-down stop looks "raisable" every tick
                pos.stop = round(d.new_stop, 2)
                if pos.stop_order_id and self.get_broker() is not None:
                    pos.stop_order_id = self.exec.move_stop(pos)
                events.append(f"{sym}: stop {'lowered' if pos.short else 'raised'} to {pos.stop}")
                self._save()
        return events

    def square_off_all(self, reason: str, now: Optional[datetime] = None) -> int:
        now = now or datetime.now(IST)
        n = 0
        for pos in list(self.positions.values()):
            n += int(self._do_exit(pos, reason, now))
        return n

    def snapshot_equity(self) -> None:
        st = self.state()
        with self.db.session() as s:
            s.add(EquityRow(mode=self.get_mode(), equity=round(st.equity(), 2), cash=round(st.cash, 2)))

    def reconcile(self) -> Optional[str]:
        """Compare internal positions with the broker's. Any mismatch halts new entries until resolved."""
        broker = self.get_broker()
        if broker is None:
            return None
        try:
            theirs = {p.symbol: p.qty for p in broker.positions() if p.qty != 0}
        except Exception as e:
            self.last_reconcile_issue = f"cannot read broker positions: {e}"
            self.day_halted = True
            return self.last_reconcile_issue
        mine = {s: (-p.qty if p.short else p.qty) for s, p in self.positions.items()}
        issue = None if mine == theirs else f"internal {mine} != broker {theirs}"
        self.last_reconcile_issue = issue
        if issue:
            self.day_halted = True
            self.incident("reconcile mismatch")
            self.audit.record("reconcile_mismatch", {"internal": mine, "broker": theirs})
        return issue
