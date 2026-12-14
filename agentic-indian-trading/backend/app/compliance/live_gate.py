"""Every condition for LIVE_AUTONOMOUS, evaluated by code. The LLM/agents have no reference to this module's
mutators; only the API (behind the owner PIN) can change the mode."""
from __future__ import annotations

import hmac
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import select

from ..brokers.base import Broker, OrderRequest
from ..brokers.paper import PaperBroker
from ..config import TradingConfig
from ..database.audit import AuditLog
from ..database.models import StrategyStateRow, TradeRow
from ..database.session import Database
from ..risk.engine import PortfolioState, RiskEngine
from ..trading.killswitch import KillSwitch
from ..trading.types import Quote, RawSignal, TradeProposal
from .preflight import Check, ComplianceService

IST = ZoneInfo("Asia/Kolkata")
MODES = ("RESEARCH", "PAPER", "LIVE_MONITORING", "LIVE_AUTONOMOUS")
CONFIRM_PHRASE = "ENABLE LIVE TRADING"


def risk_self_test() -> Check:
    """Known-answer tests of the risk engine, run at the moment of enabling live mode."""
    eng, cfg = RiskEngine(), TradingConfig()
    now = datetime(2026, 12, 2, 10, 30, tzinfo=IST)

    def prop(stop=495.0):
        sig = RawSignal("TCS", "orb", 500.0, stop, 512.0, "b", ["t"])
        return TradeProposal(sig, "IT", 500, Quote("TCS", 500.0, now, 499.9, 500.1, source="selftest"), 0, "NONE", 600, 400)

    st = PortfolioState(cash=cfg.capital, peak_equity=cfg.capital, qty_cap=10**9)       # sizing known-answer, cap tested below
    good = eng.decide(prop(), st, cfg, now, live=True)
    checks = [good.approved and good.qty == 50,
              eng.decide(prop(), PortfolioState(cash=cfg.capital, peak_equity=cfg.capital), cfg, now, live=True).qty == 1,
              not eng.decide(prop(stop=0), st, cfg, now, live=True).approved,
              not eng.decide(prop(), st, cfg, now, kill_engaged=True, live=True).approved,
              not eng.decide(prop(), PortfolioState(cash=cfg.capital, peak_equity=cfg.capital, realized_today=-cfg.capital),
                             cfg, now, live=True).approved]
    return Check("risk_engine_self_test", all(checks), f"{sum(checks)}/{len(checks)} known-answer cases passed")


def reconciliation_self_test() -> Check:
    """Place and close an order on the PaperBroker and verify positions, cash and fills reconcile exactly."""
    px = {"T": 100.0}
    now = datetime.now(IST)
    b = PaperBroker(lambda s: {k: Quote(k, px[k], now, source="selftest") for k in s if k in px}, 10_000, slippage_pct=0)
    b.place_order(OrderRequest("T", "BUY", 10, "LIMIT", price=101, tag="r1"))
    ok1 = b.positions()[0].qty == 10 and abs(b.cash - (10_000 - 1000 - b.charges_paid)) < 1e-6
    b.place_order(OrderRequest("T", "SELL", 10, "LIMIT", price=99, tag="r2"))
    ok2 = not b.positions() and abs(b.cash - (10_000 - b.charges_paid)) < 1e-6
    return Check("order_reconciliation_self_test", ok1 and ok2, "paper ledger reconciles with positions and cash")


def paper_stats(db: Database, cfg: TradingConfig) -> dict:
    with db.session() as s:
        rows = s.scalars(select(TradeRow).where(TradeRow.mode == "PAPER", TradeRow.strategy != "manual_demo")).all()
    days = {r.exit_ts.astimezone(IST).date() for r in rows}
    wins = sum(r.net_pnl for r in rows if r.net_pnl > 0)
    loss = -sum(r.net_pnl for r in rows if r.net_pnl < 0)
    return {"trades": len(rows), "days": len(days), "net": round(sum(r.net_pnl for r in rows), 2),
            "profit_factor": round(wins / loss, 2) if loss else (float("inf") if wins else 0.0)}


class LiveGate:
    def __init__(self, db: Database, audit: AuditLog, compliance: ComplianceService, kill: KillSwitch,
                 get_cfg: Callable[[], TradingConfig], broker_probe: Callable[[], Optional[Broker]]):
        self.db, self.audit, self.compliance, self.kill = db, audit, compliance, kill
        self.get_cfg, self.broker_probe = get_cfg, broker_probe

    def broker_auth(self) -> Check:
        b = self.broker_probe()
        if b is None or not getattr(b, "is_live", False):
            return Check("broker_authenticated", False, "no authenticated Zerodha session")
        try:
            p = b.profile()
            return Check("broker_authenticated", True, f"profile ok ({p.get('user_id', '?')})")
        except Exception as e:
            return Check("broker_authenticated", False, f"profile call failed: {e}")

    def paper_validation(self) -> Check:
        cfg, st = self.get_cfg(), None
        st = paper_stats(self.db, cfg)
        ok = (st["days"] >= cfg.paper_min_days and st["trades"] >= cfg.paper_min_trades
              and st["profit_factor"] >= cfg.paper_min_profit_factor and st["net"] > 0)
        return Check("paper_trading_validated", ok,
                     f"{st['trades']} trades / {st['days']} days, PF {st['profit_factor']}, net {st['net']} "
                     f"(need {cfg.paper_min_trades}/{cfg.paper_min_days}d, PF>={cfg.paper_min_profit_factor}, net>0)")

    def strategies_approved(self) -> Check:
        cfg = self.get_cfg()
        with self.db.session() as s:
            rows = {r.name: r for r in s.scalars(select(StrategyStateRow))}
        enabled = [n for n, on in cfg.strategies_enabled.items() if on]
        bad = [n for n in enabled if not (rows.get(n) and rows[n].validated and rows[n].approved)]
        return Check("strategies_validated_and_approved", bool(enabled) and not bad,
                     "all enabled strategies validated and owner-approved" if not bad else f"not approved: {bad}")

    def golive_stage(self) -> Check:
        gl = getattr(self, "golive", None)
        st = gl.stage() if gl is not None else "PAPER"
        return Check("golive_stage_promoted", st != "PAPER", f"stage {st}: live needs the owner-promoted LIVE_1SHARE stage (see /api/golive)")

    def data_feed(self) -> Check:
        src = str(getattr(getattr(self, "md", None), "source", "") or "")
        ok = not src.startswith("yahoo")
        return Check("official_data_feed", ok, f"data source {src or 'unknown'}" + ("" if ok else ": Yahoo is delayed/unofficial, paper and display only"))

    def evaluate(self, include_broker: bool = True) -> List[Check]:
        checks = [Check("kill_switch_clear", not self.kill.engaged, "kill switch not engaged")]
        checks += self.compliance.preflight()
        if include_broker:
            checks.append(self.broker_auth())
        checks += [risk_self_test(), reconciliation_self_test(), self.paper_validation(), self.strategies_approved(), self.golive_stage(), self.data_feed()]
        return checks

    def report(self) -> dict:
        checks = self.evaluate()
        return {"can_enable_live": all(c.ok for c in checks), "checks": [asdict(c) for c in checks]}


class ModeController:
    """The only object that can change the trading mode. Always boots into RESEARCH."""

    def __init__(self, gate: LiveGate, audit: AuditLog, owner_pin: Optional[str], kill: KillSwitch,
                 broker_probe: Callable[[], Optional[Broker]]):
        self.gate, self.audit, self.pin, self.kill, self.broker_probe = gate, audit, owner_pin, kill, broker_probe
        self._mode = "RESEARCH"

    @property
    def mode(self) -> str:
        return self._mode

    def _pin_ok(self, pin: Optional[str]) -> bool:
        return bool(self.pin and pin and hmac.compare_digest(self.pin.encode(), pin.encode()))

    def set_mode(self, target: str, pin: Optional[str] = None, confirm: Optional[str] = None) -> dict:
        if target not in MODES:
            raise ValueError(f"unknown mode {target}")
        order = {m: i for i, m in enumerate(MODES)}
        if target == self._mode:
            return {"mode": self._mode}
        downgrade = order[target] < order[self._mode]
        if not downgrade:
            if not self.pin:
                raise PermissionError("OWNER_PIN is not configured; upgrading the mode is disabled")
            if not self._pin_ok(pin):
                self.audit.record("mode_change_denied", {"target": target, "reason": "bad pin"})
                raise PermissionError("owner PIN required")
        if target == "LIVE_MONITORING":
            c = self.gate.broker_auth()
            if not c.ok:
                raise PermissionError(c.detail)
        if target == "LIVE_AUTONOMOUS":
            if confirm != CONFIRM_PHRASE:
                raise PermissionError(f"type the confirmation phrase exactly: {CONFIRM_PHRASE}")
            failed = [c for c in self.gate.evaluate() if not c.ok]
            if failed:
                self.audit.record("mode_change_denied", {"target": target, "failed": [c.name for c in failed]})
                raise PermissionError("live gate failed: " + "; ".join(f"{c.name}: {c.detail}" for c in failed))
        prev, self._mode = self._mode, target
        self.audit.record("mode_change", {"from": prev, "to": target}, actor="owner" if not downgrade else "owner-or-system")
        return {"mode": self._mode}

    def force_research(self, reason: str) -> None:
        """System-initiated downgrade (kill switch, broker failure). Never needs a PIN."""
        if self._mode != "RESEARCH":
            self.audit.record("mode_forced_down", {"from": self._mode, "reason": reason}, actor="system")
        self._mode = "RESEARCH"
