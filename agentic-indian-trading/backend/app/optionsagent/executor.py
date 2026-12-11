"""Phase E: option position lifecycle - entry order sets, exchange-side protection, monitored exits, trailing, reconciliation.

Rules this module enforces (each has a fault-injection test):
  * A fill is never assumed: every order is polled to a terminal state; on timeout it is cancelled and re-read. An order whose state cannot
    be established freezes the book (state UNCERTAIN, `halted`) - nothing is retried blindly.
  * Multi-leg sets: long (hedge) legs go first. Whatever is not hedged afterwards is unwound (short buy-backs first, then excess longs).
    A naked short is never left standing.
  * Protection is placed immediately after the entry fill. A single option gets an exchange-side OCO (stop leg + target leg). Multi-leg
    structures cannot use a single-leg OCO without breaking the hedge, so they are MONITORED by this process and an alert says so. If
    protection cannot be placed on a single option, the position is flattened at once.
  * Exits: cancel protection -> buy back shorts -> sell longs, re-pricing up to N times, finally a sweep (1 tick sell / wide buy). If an exit
    still does not complete, protection is re-armed on the remainder with a FRESH key and a CRITICAL alert is raised.
  * Exits are never blocked by the kill switch or the halt flag. Entries are.
Intraday only unless `overnight=True`; hard square-off at `square_off` (default 15:15).
"""
from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time as dtime
from typing import Any, Callable, Dict, List, Optional
from zoneinfo import ZoneInfo

from ..brokers.base import BrokerError, BrokerOrder, OrderRejected, OrderRequest, UncertainOrder
from .costs import OptionCosts
from .structure import Plan

IST = ZoneInfo("Asia/Kolkata")
log = logging.getLogger("optexec")
TICK = 0.05


@dataclass
class ExecCfg:
    square_off: dtime = dtime(15, 15)
    overnight: bool = False
    theta_guard_dte: int = 1               # exit when this close to expiry (if held beyond the day)
    time_stop_bars: int = 12               # 5m bars
    time_stop_min_progress_r: float = 0.5
    be_after_r: float = 1.0                # trail to breakeven after +1R
    trail_atr_mult: float = 1.0            # then trail by this x ATR(underlying) x |delta|
    fill_timeout_s: float = 8.0
    entry_buffer_pct: float = 1.0          # marketable buffer on entry limits (BUY above / SELL below the quote); you still fill at the touch
    poll_s: float = 0.5
    exit_attempts: int = 4
    reconcile_every_s: float = 300.0
    trail_mode: str = "modify"             # "modify" (in place, never unprotected) | "recreate" (cancel then create, as originally specified)
    costs: OptionCosts = field(default_factory=OptionCosts)


@dataclass
class Fill:
    symbol: str; side: str; kind: str; strike: float
    qty: int = 0                           # units currently held (long +, short counted as positive qty with side SELL)
    entry_px: float = 0.0
    exit_px: float = 0.0
    exit_qty: int = 0
    delta: float = 0.0


@dataclass
class OptPosition:
    id: str
    underlying: str
    structure: str
    expiry: str
    direction: str
    lot: int
    lots: int
    legs: List[Fill]
    entry_net: float                       # per unit: + debit paid / - credit received (from ACTUAL fills)
    stop_net: float
    target_net: float
    invalidation: Optional[float]
    entry_ts: str
    state: str = "OPEN"                    # OPEN | CLOSING | CLOSED | UNCERTAIN
    protection_id: Optional[str] = None
    protection_mode: str = "MONITORED"     # OCO | MONITORED
    peak_progress_r: float = 0.0
    bars_held: int = 0
    be_done: bool = False
    exit_reason: str = ""
    exit_ts: str = ""
    pnl: float = 0.0
    costs: float = 0.0
    seq: int = 0
    r0: float = 0.0                        # initial risk per unit (1R), fixed at entry: the stop moves, R must not
    notes: List[str] = field(default_factory=list)

    @property
    def is_credit(self) -> bool: return self.entry_net < 0
    @property
    def units(self) -> int: return self.lots * self.lot


class OptionExecutor:
    def __init__(self, broker: Any, cfg: Optional[ExecCfg] = None, store: Any = None, notify: Optional[Callable[[str, str], None]] = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 kill_fn: Callable[[], bool] = lambda: False, audit: Optional[Callable[[str, dict], None]] = None,
                 throttle: Callable[[], None] = lambda: None):
        self.b, self.cfg, self.store = broker, cfg or ExecCfg(), store
        self.notify = notify or (lambda lvl, msg: log.warning("[%s] %s", lvl, msg))
        self.sleep, self.clock, self.kill_fn, self.audit = sleep, clock, kill_fn, audit or (lambda k, d: None)
        self.throttle = throttle                      # blocks until the order-rate limit allows one more order (entries AND exits are delayed, never dropped)
        self.positions: Dict[str, OptPosition] = {}
        self.fill_records: List[Dict[str, Any]] = []      # model price vs actual fill, for the forward-test slippage report
        self.closed: List[Dict[str, Any]] = []
        self.halted: Optional[str] = None
        self._seq = 0
        self._last_reconcile = 0.0
        self._load()

    # ---- persistence ----
    def _load(self) -> None:
        st = self.store.load(None) if self.store else None
        if not st:
            return
        for p in st.get("positions", []):
            p["legs"] = [Fill(**f) for f in p["legs"]]
            self.positions[p["id"]] = OptPosition(**p)
        self.closed, self.halted, self._seq = st.get("closed", []), st.get("halted"), st.get("seq", 0)

    def _save(self) -> None:
        if self.store:
            self.store.save({"positions": [asdict(p) for p in self.positions.values()], "closed": self.closed[-500:], "halted": self.halted, "seq": self._seq})

    def _halt(self, why: str) -> None:
        self.halted = why
        self.notify("CRITICAL", f"TRADING HALTED: {why}")
        self.audit("opt_halt", {"why": why}); self._save()

    def _tag(self, pos_id: str, what: str, attempt: int = 0) -> str:
        self._seq += 1
        return f"{pos_id}{what}{attempt}x{self._seq}"[-20:]

    # ---- order primitives ----
    def _send(self, symbol: str, side: str, qty: int, price: float, tag: str) -> BrokerOrder:
        """Place a LIMIT order and drive it to a terminal state. Never retries a placement; resolves UncertainOrder via the tag."""
        req = OrderRequest(symbol, side, qty, "LIMIT", price=round(price, 2), tag=tag)
        self.throttle()
        try:
            oid = self.b.place_order(req)
        except UncertainOrder:
            o = self.b.find_by_tag(tag)
            if o is None:
                raise
            oid = o.order_id
        deadline = self.clock() + self.cfg.fill_timeout_s
        o = self.b.get_order(oid)
        while not o.terminal and self.clock() < deadline:
            self.sleep(self.cfg.poll_s)
            o = self.b.get_order(oid)
        if not o.terminal:
            try:
                self.b.cancel_order(oid)
            except BrokerError:
                pass
            for _ in range(3):
                o = self.b.get_order(oid)
                if o.terminal:
                    break
                self.sleep(self.cfg.poll_s)
            else:
                raise UncertainOrder(f"order {oid} not terminal after cancel")
        return o

    # ---- entry ----
    def enter(self, plan: Plan, now: datetime) -> Optional[OptPosition]:
        if self.halted:
            self.notify("WARN", f"entry refused: halted ({self.halted})"); return None
        if self.kill_fn():
            self.notify("WARN", "entry refused: kill switch"); return None
        if plan.lots < 1:
            return None
        self._seq += 1
        pid = f"o{now:%d%H%M%S}{self._seq % 100:02d}"
        units = plan.lots * plan.lot
        legs = [Fill(l.symbol, l.side, l.kind, l.strike, delta=l.delta) for l in plan.legs]
        order = sorted(range(len(legs)), key=lambda i: 0 if legs[i].side == "BUY" else 1)      # hedges first
        filled: Dict[int, int] = {}
        try:
            for i in order:
                l, pl = legs[i], plan.legs[i]
                buf = max(pl.price * self.cfg.entry_buffer_pct / 100, 2 * TICK)
                lim = round(round((pl.price + buf if l.side == "BUY" else max(pl.price - buf, TICK)) / TICK) * TICK, 2)
                o = self._send(l.symbol, l.side, units, lim, self._tag(pid, f"e{i}"))
                l.qty, l.entry_px = o.filled_qty, (o.avg_price or pl.price)
                if o.filled_qty:
                    self.fill_records.append(dict(day=now.date().isoformat(), symbol=l.symbol, side=l.side, qty=o.filled_qty, model_px=pl.price, fill_px=l.entry_px))
                filled[i] = o.filled_qty
                if o.filled_qty == 0:
                    break                                   # a leg that did not fill: stop sending, unwind what is already on
        except (UncertainOrder, BrokerError) as e:
            self._flatten(pid, legs, now, "entry order state unknown")
            self._halt(f"entry order uncertain for {plan.underlying}: {e}")
            return None
        # hedge accounting: the set size is limited by the smallest leg (all legs trade the same quantity)
        n_set = min((legs[i].qty for i in range(len(legs))), default=0)
        n_set = (n_set // plan.lot) * plan.lot
        self._unwind_excess(pid, legs, n_set, now)
        if n_set == 0:
            self.notify("WARN", f"{plan.underlying}: entry not completed (no full lot hedged); flattened")
            return None
        for l in legs:
            l.qty = n_set
        lots = n_set // plan.lot
        entry_net = sum((l.entry_px if l.side == "BUY" else -l.entry_px) for l in legs)
        pos = OptPosition(pid, plan.underlying, plan.structure, plan.expiry, plan.direction, plan.lot, lots, legs, round(entry_net, 4),
                          plan.stop_net, plan.target_net, plan.underlying_invalidation, now.isoformat(),
                          costs=sum(self.cfg.costs.order(l.side, n_set, l.entry_px) for l in legs))
        if (not pos.is_credit and not plan.stop_net < pos.entry_net) or (pos.is_credit and not plan.stop_net > -pos.entry_net):
            self._flatten_pos(pos, now, "fills left the stop on the wrong side of entry"); return None
        pos.r0 = (pos.stop_net - (-pos.entry_net)) if pos.is_credit else (pos.entry_net - pos.stop_net)
        self.positions[pid] = pos
        self._protect(pos, now)
        self._save()
        self.audit("opt_entry", {"id": pid, "u": plan.underlying, "structure": plan.structure, "lots": lots, "entry_net": pos.entry_net})
        return pos

    def _unwind_excess(self, pid: str, legs: List[Fill], keep: int, now: datetime) -> None:
        """Bring every leg down to `keep` units: buy back excess shorts first, then sell excess longs. Never leaves a short unhedged."""
        for want in ("SELL", "BUY"):                          # a SELL leg is a short -> closed by a BUY
            for l in legs:
                if l.side != want:
                    continue
                extra = l.qty - keep
                if extra <= 0:
                    continue
                self._close_leg(pid, l, extra, "unwind", now)
                done = l.exit_qty
                gross = ((l.exit_px - l.entry_px) if l.side == "BUY" else (l.entry_px - l.exit_px)) * done
                cost = self.cfg.costs.order(l.side, done, l.entry_px) + (self.cfg.costs.order("SELL" if l.side == "BUY" else "BUY", done, l.exit_px) if done else 0)
                if done:                                    # the round trip on unwound quantity is a real loss: book it, do not hide it
                    self.closed.append({"id": pid, "underlying": "", "structure": "UNWIND", "pnl": round(gross - cost, 2), "reason": "unwind " + l.symbol,
                                        "closed_at": now, "gross": round(gross, 2), "costs": round(cost, 2)})
                l.qty -= extra
                l.exit_qty, l.exit_px = 0, 0.0

    def _flatten(self, pid: str, legs: List[Fill], now: datetime, why: str) -> None:
        self.notify("WARN", f"{pid}: flattening partial entry ({why})")
        self._unwind_excess(pid, legs, 0, now)

    def _flatten_pos(self, pos: OptPosition, now: datetime, why: str) -> None:
        self._unwind_excess(pos.id, pos.legs, 0, now)
        self.notify("WARN", f"{pos.id}: flattened ({why})")

    # ---- protection ----
    def _protect(self, pos: OptPosition, now: datetime) -> None:
        if len(pos.legs) == 1:
            l = pos.legs[0]
            try:
                pos.protection_id = self.b.place_protection(l.symbol, "SELL", pos.units, round(pos.stop_net, 2), round(pos.target_net, 2),
                                                            tag=self._tag(pos.id, "p"))
                pos.protection_mode = "OCO"
                return
            except (OrderRejected, UncertainOrder, BrokerError) as e:
                self.notify("CRITICAL", f"{pos.id}: could not place exchange-side protection ({e}); flattening")
                self.close(pos, "protection-failed", now, {})
                return
        pos.protection_mode = "MONITORED"
        self.notify("WARN", f"{pos.id} {pos.structure}: no exchange-side stop possible on a multi-leg set; this process is the only stop - "
                            f"keep it running or flatten manually")

    def _rearm(self, pos: OptPosition) -> None:
        if len(pos.legs) != 1 or pos.state == "CLOSED":
            return
        l = pos.legs[0]
        try:
            pos.protection_id = self.b.place_protection(l.symbol, "SELL", l.qty - l.exit_qty, round(pos.stop_net, 2), round(pos.target_net, 2),
                                                        tag=self._tag(pos.id, "r"))
            pos.protection_mode = "OCO"
        except Exception as e:
            pos.protection_id, pos.protection_mode = None, "MONITORED"
            self.notify("CRITICAL", f"{pos.id}: protection could not be re-armed ({e}); position is monitored by software only")

    # ---- valuation ----
    @staticmethod
    def value(pos: OptPosition, q: Dict[str, Dict[str, float]]) -> Optional[float]:
        """Net premium per unit if closed now at the touch. Debit sets: what we would RECEIVE. Credit sets: what we would PAY."""
        tot = 0.0
        for l in pos.legs:
            x = q.get(l.symbol)
            if not x or x.get("bid", 0) <= 0 or x.get("ask", 0) <= 0:
                return None
            if pos.is_credit:
                tot += x["ask"] if l.side == "SELL" else -x["bid"]
            else:
                tot += x["bid"] if l.side == "BUY" else -x["ask"]
        return tot

    def progress_r(self, pos: OptPosition, val: float) -> float:
        risk = pos.r0
        if risk <= 0:
            return 0.0
        return ((-pos.entry_net - val) if pos.is_credit else (val - pos.entry_net)) / risk

    # ---- monitor ----
    def tick(self, now: datetime, quotes: Dict[str, Dict[str, float]], spot: Dict[str, float], atr: Optional[Dict[str, float]] = None,
             new_5m_bar: bool = False) -> List[str]:
        ev: List[str] = []
        for pos in list(self.positions.values()):
            if pos.state in ("CLOSED", "UNCERTAIN"):
                continue
            if new_5m_bar:
                pos.bars_held += 1
            # 0) did the exchange-side protection already fire?
            if pos.protection_id and pos.protection_mode == "OCO":
                try:
                    po = self.b.get_protection(pos.protection_id)
                except BrokerError:
                    po = None
                if po is not None and po.status == "COMPLETE" and po.filled_qty > 0:
                    self._book_protection_fill(pos, po, now); ev.append(f"{pos.id}: exchange-side exit filled at {po.avg_price:.2f}"); continue
                if po is not None and po.status in ("CANCELLED", "REJECTED"):
                    self.notify("WARN", f"{pos.id}: protective order is {po.status}; re-arming"); self._rearm(pos)
            val = self.value(pos, quotes)
            s = spot.get(pos.underlying)
            reason = self._exit_reason(pos, val, s, now)
            if reason:
                ok = self.close(pos, reason, now, quotes)
                ev.append(f"{pos.id}: exit {reason} -> {'done' if ok else 'INCOMPLETE'}")
                continue
            if val is not None:
                r = self.progress_r(pos, val)
                pos.peak_progress_r = max(pos.peak_progress_r, r)
                msg = self._trail(pos, val, (atr or {}).get(pos.underlying), r)
                if msg:
                    ev.append(msg)
        if self.clock() - self._last_reconcile >= self.cfg.reconcile_every_s and self.positions:
            self._last_reconcile = self.clock()
            rec = self.reconcile()
            if rec:
                ev.append("reconcile: " + "; ".join(rec))
        self._save()
        return ev

    def _exit_reason(self, pos: OptPosition, val: Optional[float], spot: Optional[float], now: datetime) -> str:
        n = now.astimezone(IST)
        if n.time() >= self.cfg.square_off and not self.cfg.overnight:
            return "square-off"
        dte = (date.fromisoformat(pos.expiry) - n.date()).days
        if dte <= self.cfg.theta_guard_dte and (self.cfg.overnight or dte <= 0):
            return "theta-guard"
        if pos.invalidation is not None and spot is not None:
            if (pos.direction == "UP" and spot <= pos.invalidation) or (pos.direction == "DOWN" and spot >= pos.invalidation):
                return "underlying-invalidation"
        if val is None:
            return ""                                       # no usable quote: hold on the exchange-side stop; never exit blind
        if pos.is_credit:
            if val >= pos.stop_net: return "stop"
            if val <= pos.target_net: return "target"
        else:
            if val <= pos.stop_net: return "stop"
            if val >= pos.target_net: return "target"
        if pos.bars_held >= self.cfg.time_stop_bars and self.progress_r(pos, val) < self.cfg.time_stop_min_progress_r:
            return "time-stop"
        return ""

    def _trail(self, pos: OptPosition, val: float, atr: Optional[float], r: float) -> str:
        new = None
        if pos.is_credit:
            return ""                                       # credit sets: fixed stop/target, no trailing
        be = pos.entry_net + (pos.costs / pos.units if pos.units else 0)            # breakeven net of entry+exit costs (approx)
        if r >= self.cfg.be_after_r and not pos.be_done and be > pos.stop_net:
            new, pos.be_done = be, True
        if pos.be_done and atr and len(pos.legs) == 1:
            trail = val - self.cfg.trail_atr_mult * atr * abs(pos.legs[0].delta or 0.5)
            if trail > max(new or 0, pos.stop_net):
                new = trail
        if new is None or new <= pos.stop_net + 1e-9:
            return ""
        new = min(round(new - new % TICK, 2), round(val - TICK, 2))          # stop must stay below the market
        if new <= pos.stop_net:
            return ""
        old, pos.stop_net = pos.stop_net, new
        if pos.protection_id and pos.protection_mode == "OCO":
            try:
                if self.cfg.trail_mode == "recreate":
                    self.b.cancel_protection(pos.protection_id)
                    pos.protection_id = None
                    self._rearm(pos)
                else:
                    pos.protection_id = self.b.modify_protection(pos.protection_id, stop=new, target=round(pos.target_net, 2), side="SELL")
            except Exception as e:
                self.notify("WARN", f"{pos.id}: stop trail at broker failed ({e}); software stop at {new}")
                if not pos.protection_id:
                    self._rearm(pos)
        return f"{pos.id}: stop {old:.2f} -> {new:.2f}"

    # ---- exit ----
    def _close_leg(self, pid: str, l: Fill, qty: int, why: str, now: datetime, q: Optional[Dict[str, Dict[str, float]]] = None) -> int:
        """Close `qty` units of a leg (BUY back a short, SELL a long). Re-prices each attempt; last attempt sweeps. Returns units closed."""
        closing = "BUY" if l.side == "SELL" else "SELL"
        done, px_sum = 0, 0.0
        quote = (q or {}).get(l.symbol, {})
        for att in range(self.cfg.exit_attempts):
            rem = qty - done
            if rem <= 0:
                break
            last = att == self.cfg.exit_attempts - 1
            ref = quote.get("bid" if closing == "SELL" else "ask") or l.entry_px
            widen = 0.02 * (att + 1)
            if closing == "SELL":
                px = TICK if last else max(round(round(ref * (1 - widen) / TICK) * TICK, 2), TICK)
            else:
                px = round(round(ref * (1 + (0.5 if last else widen)) / TICK) * TICK, 2)
            try:
                o = self._send(l.symbol, closing, rem, px, self._tag(pid, "x", att))
            except (UncertainOrder, BrokerError) as e:
                self._halt(f"exit order for {l.symbol} uncertain: {e}")
                break
            done += o.filled_qty; px_sum += o.filled_qty * (o.avg_price or px)
            if o.filled_qty and quote.get("bid" if closing == "SELL" else "ask"):
                self.fill_records.append(dict(day=now.date().isoformat(), symbol=l.symbol, side=closing, qty=o.filled_qty,
                                              model_px=quote["bid" if closing == "SELL" else "ask"], fill_px=o.avg_price or px))
        if done:
            l.exit_px = (l.exit_px * l.exit_qty + px_sum) / (l.exit_qty + done) if l.exit_qty else px_sum / done
            l.exit_qty += done
        return done

    def close(self, pos: OptPosition, reason: str, now: datetime, quotes: Dict[str, Dict[str, float]]) -> bool:
        """Exits are never blocked by the kill switch or the halt flag."""
        if pos.state == "CLOSED":
            return True
        pos.state = "CLOSING"
        if pos.protection_id and pos.protection_mode == "OCO":
            try:
                self.b.cancel_protection(pos.protection_id)
            except Exception as e:
                self.notify("WARN", f"{pos.id}: could not cancel protection ({e})")
            pos.protection_id = None
        for want in ("SELL", "BUY"):                         # shorts first
            for l in pos.legs:
                if l.side == want and l.qty - l.exit_qty > 0:
                    self._close_leg(pos.id, l, l.qty - l.exit_qty, reason, now, quotes)
        left = [(l.symbol, l.qty - l.exit_qty) for l in pos.legs if l.qty - l.exit_qty > 0]
        if left:
            pos.state = "OPEN" if not self.halted else "UNCERTAIN"
            pos.notes.append(f"exit incomplete ({reason}): {left}")
            self.notify("CRITICAL", f"{pos.id}: EXIT INCOMPLETE ({reason}); remaining {left}. Manual action may be required.")
            self._rearm(pos)
            self._save()
            return False
        self._finish(pos, reason, now)
        return True

    def _book_protection_fill(self, pos: OptPosition, po: BrokerOrder, now: datetime) -> None:
        l = pos.legs[0]
        l.exit_px, l.exit_qty = po.avg_price, min(po.filled_qty, l.qty)
        if l.exit_qty < l.qty:                               # partial: the rest is still open; keep monitoring, protect the remainder
            pos.notes.append(f"protection partially filled {po.filled_qty}/{l.qty}"); pos.protection_id = None
            self._rearm(pos); self._save(); return
        self._finish(pos, "stop/target (exchange)", now)

    def _finish(self, pos: OptPosition, reason: str, now: datetime) -> None:
        gross = sum(((l.exit_px - l.entry_px) if l.side == "BUY" else (l.entry_px - l.exit_px)) * l.exit_qty for l in pos.legs)
        exit_costs = sum(self.cfg.costs.order("SELL" if l.side == "BUY" else "BUY", l.exit_qty, l.exit_px) for l in pos.legs if l.exit_qty)
        pos.costs += exit_costs
        pos.pnl = round(gross - pos.costs, 2)
        pos.state, pos.exit_reason, pos.exit_ts = "CLOSED", reason, now.isoformat()
        self.closed.append({"id": pos.id, "underlying": pos.underlying, "structure": pos.structure, "pnl": pos.pnl, "reason": reason,
                            "closed_at": now, "gross": round(gross, 2), "costs": round(pos.costs, 2),
                            "risk": round(pos.r0 * pos.units, 2), "r": round(pos.pnl / (pos.r0 * pos.units), 4) if pos.r0 > 0 else None})
        self.positions.pop(pos.id, None)
        self.audit("opt_exit", {"id": pos.id, "reason": reason, "pnl": pos.pnl})
        self._save()

    def todays_closed(self, day: date) -> List[Dict[str, Any]]:
        out = []
        for c in self.closed:
            t = c["closed_at"]
            t = datetime.fromisoformat(t) if isinstance(t, str) else t
            if t.date() == day:
                out.append({**c, "closed_at": t})
        return out

    # ---- reconciliation ----
    def reconcile(self) -> List[str]:
        """Broker positions vs our ledger. Any mismatch halts new entries (exits stay allowed)."""
        mine: Dict[str, int] = {}
        for p in self.positions.values():
            for l in p.legs:
                n = l.qty - l.exit_qty
                mine[l.symbol] = mine.get(l.symbol, 0) + (n if l.side == "BUY" else -n)
        theirs = {x.symbol: x.qty for x in self.b.positions() if x.qty != 0 and self._is_option(x.symbol)}
        issues = []
        for s in sorted(set(mine) | set(theirs)):
            if mine.get(s, 0) != theirs.get(s, 0):
                issues.append(f"{s}: ledger {mine.get(s, 0)} != broker {theirs.get(s, 0)}")
        if issues:
            self._halt("position mismatch - " + "; ".join(issues))
        return issues

    def _is_option(self, symbol: str) -> bool:
        return symbol.endswith(("CE", "PE"))

    def clear_halt(self, who: str) -> None:
        """Manual reset only (owner action). Never called by the agent itself."""
        self.audit("opt_halt_cleared", {"by": who}); self.halted = None; self._save()
