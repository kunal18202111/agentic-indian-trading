"""Phase F: the deterministic RISK GATE for the options agent - the final veto. No LLM, no learning, no self-adjustment.

* Limits are a FROZEN dataclass; its fingerprint is checked on every decision. There is no setter and no code path that edits a limit; the
  only way to change one is to construct a new config (a manual config change + restart). Tampering is detected and halts.
* Daily loss / weekly loss / drawdown breaches LATCH a halt that survives restarts and only `reset()` (an explicit owner action) clears.
* Missing, stale or non-finite inputs REJECT. "Unknown" is never treated as "fine".
* Order: kill switch -> latched halts -> limits fingerprint -> executor halt/uncertain -> data freshness -> session window -> exposure caps
  -> discipline -> plan sanity (defined risk, risk <= hard ceiling, lots, freeze qty, price band) -> order rate -> confirmation.
Exits are not routed through the gate: closing a position is always allowed.
"""
from __future__ import annotations

import hashlib
import json
import math
import secrets
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time as dtime, timedelta
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Tuple
from zoneinfo import ZoneInfo

from .structure import Plan, discipline

IST = ZoneInfo("Asia/Kolkata")
INDEX_GROUP: FrozenSet[str] = frozenset({"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"})


@dataclass(frozen=True)
class RiskLimits:
    capital: float = 50_000.0
    daily_loss_pct: float = 2.0
    weekly_loss_pct: float = 4.0
    drawdown_pct: float = 10.0
    max_open_positions: int = 2
    max_trades_per_day: int = 3
    max_premium_at_risk_pct: float = 3.0       # sum of worst-case losses of open positions + the new one
    per_trade_hard_ceiling_pct: float = 2.0    # independent of the sizer: the gate re-checks
    max_lots: int = 1
    min_rr_after_costs: float = 1.5
    correlated_groups: Tuple[FrozenSet[str], ...] = (INDEX_GROUP,)
    one_position_per_underlying: bool = True
    entry_window: Tuple[dtime, dtime] = (dtime(9, 30), dtime(14, 30))
    no_entry_on_expiry_day: bool = True
    max_quote_age_live_s: float = 5.0
    max_quote_age_paper_s: float = 90.0
    max_orders_per_sec: int = 3                # Groww allows 10/s; stay far below
    max_orders_per_min: int = 40
    cooldown_after_loss_min: int = 60
    max_consecutive_losses: int = 2
    circuit_margin_pct: float = 0.5            # refuse an underlying within this of its circuit band
    confirm_each_order_live: bool = True       # per-order human confirmation (Telegram/dashboard) in LIVE
    autonomous: bool = False                   # explicit owner flag to skip confirmation in LIVE
    confirm_ttl_s: int = 120
    allow_naked: bool = False

    def fingerprint(self) -> str:
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True, default=lambda o: sorted(o) if isinstance(o, frozenset) else str(o)).encode()).hexdigest()[:16]


@dataclass
class Snapshot:
    """Everything the gate needs, supplied by the caller at decision time. Anything None is a rejection."""
    now: datetime
    live: bool
    equity: Optional[float]                       # capital + realized + unrealized (marked at bid)
    quote_ts: Optional[datetime]                  # time of the chain/quote the plan was built from
    spot_ts: Optional[datetime]
    open_positions: List[Dict[str, Any]]          # [{underlying, max_loss}]
    todays_closed: List[Dict[str, Any]]
    kill_engaged: Optional[bool]
    executor_halted: Optional[str] = None
    uncertain_orders: Optional[int] = 0
    freeze_qty: Optional[int] = None              # max qty per order for the contract
    price_band: Optional[Tuple[float, float]] = None
    underlying_move_pct: Optional[float] = None   # vs previous close
    circuit_band_pct: Optional[float] = None      # e.g. 10/20; None for indices
    is_expiry_day: Optional[bool] = None
    data_ok: Optional[bool] = None                # research gate said the data is fresh/complete


@dataclass
class GateDecision:
    approved: bool
    reasons: List[str] = field(default_factory=list)
    needs_confirmation: bool = False
    token: Optional[str] = None


class RateLimiter:
    def __init__(self, per_sec: int, per_min: int):
        self.per_sec, self.per_min, self.t = per_sec, per_min, deque()

    def _trim(self, now: float) -> None:
        while self.t and now - self.t[0] >= 60:
            self.t.popleft()

    def wait_time(self, now: float) -> float:
        self._trim(now)
        last_sec = [x for x in self.t if now - x < 1.0]
        w = 0.0
        if len(last_sec) >= self.per_sec:
            w = max(w, 1.0 - (now - last_sec[-self.per_sec]))
        if len(self.t) >= self.per_min:
            w = max(w, 60.0 - (now - self.t[0]))
        return max(w, 0.0)

    def record(self, now: float) -> None:
        self._trim(now); self.t.append(now)

    def throttle(self, clock: Callable[[], float], sleep: Callable[[float], None]) -> None:
        """Block until one more order is allowed, then record it. Use for BOTH entries and exits (exits are delayed, never refused)."""
        for _ in range(100):                                # re-evaluate after each sleep: the per-minute cap may bind after the per-second one
            w = self.wait_time(clock())
            if w <= 0:
                break
            sleep(w)
        self.record(clock())


def plan_fp(plan: Plan) -> str:
    return hashlib.sha256(json.dumps([plan.underlying, plan.expiry, plan.structure, plan.lots, [(l.symbol, l.side, l.price) for l in plan.legs]]).encode()).hexdigest()[:16]


class RiskGate:
    def __init__(self, limits: RiskLimits, store: Any = None, audit: Optional[Callable[[str, dict], None]] = None):
        self._limits = limits
        self._fp = limits.fingerprint()
        self.store, self.audit = store, audit or (lambda k, d: None)
        self.rate = RateLimiter(limits.max_orders_per_sec, limits.max_orders_per_min)
        self._pending: Dict[str, Tuple[str, datetime]] = {}
        self.state: Dict[str, Any] = {"peak_equity": None, "day": None, "day_start": None, "week": None, "week_start": None, "halt": None, "trades": {}}
        if store:
            self.state.update(store.load(None) or {})

    @property
    def limits(self) -> RiskLimits:
        return self._limits

    def _save(self) -> None:
        if self.store:
            self.store.save(self.state)

    # ---- equity / latched halts ----
    def update_equity(self, now: datetime, equity: float) -> Optional[str]:
        """Call on every monitor tick with total equity. Latches a halt on a breach and returns its reason."""
        if equity is None or not math.isfinite(equity):
            return None
        d, w = now.date().isoformat(), f"{now.isocalendar()[0]}-{now.isocalendar()[1]}"
        if self.state["day"] != d:
            self.state["day"], self.state["day_start"] = d, equity
        if self.state["week"] != w:
            self.state["week"], self.state["week_start"] = w, equity
        if self.state["peak_equity"] is None or equity > self.state["peak_equity"]:
            self.state["peak_equity"] = equity
        L, cap = self._limits, self._limits.capital
        why = None
        if not self.state["halt"]:
            if (equity - self.state["day_start"]) <= -cap * L.daily_loss_pct / 100:
                why = f"DAILY loss limit {L.daily_loss_pct}% breached ({equity - self.state['day_start']:.0f})"
            elif (equity - self.state["week_start"]) <= -cap * L.weekly_loss_pct / 100:
                why = f"WEEKLY loss limit {L.weekly_loss_pct}% breached ({equity - self.state['week_start']:.0f})"
            elif equity <= self.state["peak_equity"] * (1 - L.drawdown_pct / 100):
                why = f"DRAWDOWN {L.drawdown_pct}% from peak {self.state['peak_equity']:.0f} breached"
            if why:
                self.state["halt"] = {"reason": why, "at": now.isoformat()}
                self.audit("risk_halt", {"reason": why})
        self._save()
        return why

    def reset(self, who: str, acknowledge: str, now: datetime, equity: float) -> bool:
        """Owner-only (the caller authenticates). Re-anchors day/week/peak at current equity so the same breach cannot instantly re-fire."""
        if acknowledge != "I HAVE REVIEWED THE HALT":
            return False
        self.audit("risk_halt_reset", {"by": who, "was": self.state["halt"]})
        self.state.update(halt=None, peak_equity=equity, day_start=equity, week_start=equity, day=now.date().isoformat())
        self._save()
        return True

    # ---- decision ----
    def decide(self, plan: Plan, s: Snapshot) -> GateDecision:
        L, why = self._limits, []
        # 0 integrity of the limits themselves
        if L.fingerprint() != self._fp:
            self.state["halt"] = self.state["halt"] or {"reason": "risk limits were modified at runtime", "at": s.now.isoformat()}
            self._save()
            return GateDecision(False, ["RISK LIMITS TAMPERED: halted"])
        if s.kill_engaged is None or s.kill_engaged:
            return GateDecision(False, ["kill switch engaged or unknown"])
        if self.state["halt"]:
            return GateDecision(False, ["halted until owner reset: " + self.state["halt"]["reason"]])
        if s.executor_halted:
            return GateDecision(False, [f"execution halted: {s.executor_halted}"])
        if s.uncertain_orders is None or s.uncertain_orders > 0:
            return GateDecision(False, ["uncertain/unreconciled orders pending: frozen"])
        # 1 data must be known and fresh
        need = {"equity": s.equity, "quote_ts": s.quote_ts, "spot_ts": s.spot_ts, "freeze_qty": s.freeze_qty,
                "is_expiry_day": s.is_expiry_day, "data_ok": s.data_ok}
        miss = [k for k, v in need.items() if v is None]
        if miss:
            return GateDecision(False, ["required inputs missing: " + ", ".join(miss)])
        if not math.isfinite(s.equity) or s.equity <= 0:
            return GateDecision(False, ["equity not finite/positive"])
        if not s.data_ok:
            return GateDecision(False, ["research/data gate not clean"])
        limit_age = L.max_quote_age_live_s if s.live else L.max_quote_age_paper_s
        for nm, ts in (("option quote", s.quote_ts), ("spot", s.spot_ts)):
            age = (s.now - ts).total_seconds()
            if age > limit_age or age < -2:
                why.append(f"{nm} age {age:.1f}s outside 0..{limit_age:.0f}s")
        # 2 session
        t = s.now.astimezone(IST).time()
        if not (L.entry_window[0] <= t <= L.entry_window[1]):
            why.append(f"outside the entry window {L.entry_window[0]:%H:%M}-{L.entry_window[1]:%H:%M}")
        if s.is_expiry_day and L.no_entry_on_expiry_day:
            why.append("expiry day: no new entries")
        # 3 exposure caps
        if len(s.open_positions) >= L.max_open_positions:
            why.append(f"max open positions {L.max_open_positions}")
        if len(s.todays_closed) + len(s.open_positions) >= L.max_trades_per_day:
            why.append(f"max trades per day {L.max_trades_per_day}")
        open_u = [p["underlying"] for p in s.open_positions]
        if L.one_position_per_underlying and plan.underlying in open_u:
            why.append(f"already positioned in {plan.underlying}")
        for g in L.correlated_groups:
            if plan.underlying in g and any(u in g for u in open_u):
                why.append("a correlated index position is already open")
        total = sum(p["max_loss"] for p in s.open_positions) + plan.max_loss_per_lot * plan.lots
        if total > L.capital * L.max_premium_at_risk_pct / 100:
            why.append(f"total worst-case at risk Rs {total:.0f} > {L.max_premium_at_risk_pct}% of capital")
        why += discipline(plan.underlying, s.now, open_u if not L.one_position_per_underlying else [], s.todays_closed, L.cooldown_after_loss_min, L.max_consecutive_losses)
        # 4 plan sanity: defence in depth against the selector/sizer
        if plan.lots < 1 or plan.lots > L.max_lots:
            why.append(f"lots {plan.lots} outside 1..{L.max_lots}")
        if plan.max_loss_per_lot * plan.lots > L.capital * L.per_trade_hard_ceiling_pct / 100:
            why.append(f"worst-case Rs {plan.max_loss_per_lot * plan.lots:.0f} exceeds the {L.per_trade_hard_ceiling_pct}% hard ceiling")
        if plan.rr_after_costs < L.min_rr_after_costs:
            why.append(f"reward:risk after costs {plan.rr_after_costs:.2f} < {L.min_rr_after_costs}")
        if not self._defined_risk(plan) and not L.allow_naked:
            why.append("naked short leg: not allowed")
        if plan.lots * plan.lot > s.freeze_qty:
            why.append(f"quantity {plan.lots * plan.lot} > freeze quantity {s.freeze_qty}")
        for l in plan.legs:
            if s.price_band is not None and not (s.price_band[0] <= l.price <= s.price_band[1]):
                why.append(f"{l.symbol} limit {l.price} outside the price band {s.price_band}")
        if s.live and s.price_band is None:
            why.append("price band unknown in LIVE")
        if s.circuit_band_pct is not None:
            if s.underlying_move_pct is None or abs(s.underlying_move_pct) >= s.circuit_band_pct - L.circuit_margin_pct:
                why.append("underlying at/near its circuit limit (or move unknown)")
        if why:
            self.audit("risk_reject", {"u": plan.underlying, "why": why})
            return GateDecision(False, why)
        # 5 rate limit is enforced at send time (throttle); 6 confirmation
        if s.live and L.confirm_each_order_live and not L.autonomous:
            tok = secrets.token_hex(4)
            self._pending[tok] = (plan_fp(plan), s.now)
            return GateDecision(True, ["approved; awaiting per-order human confirmation"], True, tok)
        return GateDecision(True, ["approved"])

    @staticmethod
    def _defined_risk(plan: Plan) -> bool:
        """A short leg is defined-risk only if a long leg of the SAME kind (same set, so same expiry) covers it with at least its quantity:
        a long at a farther strike caps the loss at the width (credit spread / condor wing), a long at a nearer strike covers it outright
        (debit spread). A short with no such long is naked."""
        for sh in (l for l in plan.legs if l.side == "SELL"):
            if not any(b.side == "BUY" and b.kind == sh.kind and b.strike != sh.strike for b in plan.legs):
                return False
        return True

    def confirm(self, token: str, plan: Plan, who: str, now: datetime) -> bool:
        """Human approval of THIS plan. One-time, expires, and bound to the exact legs/prices/lots."""
        item = self._pending.pop(token, None)
        if not item:
            return False
        fp, ts = item
        ok = fp == plan_fp(plan) and (now - ts).total_seconds() <= self._limits.confirm_ttl_s
        self.audit("order_confirmed" if ok else "order_confirm_rejected", {"by": who, "token": token})
        return ok
