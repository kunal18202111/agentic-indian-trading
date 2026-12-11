"""The options agent as a running service (paper by default). Wires Pipeline + OptionExecutor + RiskGate to real feeds, persists state,
writes a heartbeat, raises alerts and exposes status / confirm / flatten / halt-reset for the API.

LIVE is refused here unless ALL of: the owner flag options_live_enabled, the platform is already in a LIVE mode (owner PIN + typed phrase +
compliance attestations are handled by the existing ModeController - this module cannot change the mode), the broker reports F&O ready,
the go-live checklist is fully green, and the kill switch is released. Otherwise orders go to a paper broker that fills at the REAL quotes.
No research inputs = the research gate blocks every entry (fail closed); inputs come from a file the owner maintains - nothing is scraped.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import pandas as pd

from ..state_store import DbJsonStore, atomic_write_json, read_json
from . import emergency
from .executor import ExecCfg, OptionExecutor
from .forward import FillRecord, go_live_report
from .pipeline import CycleResult, Pipeline
from .replay import ReplayBroker, Snap
from .research import ResearchInputs, ResearchVerdict, evaluate
from .riskgate import RiskGate, RiskLimits
from .structure import OptCfg

IST = ZoneInfo("Asia/Kolkata")
log = logging.getLogger("optagent")
INDEX_NAME = {"NIFTY": "NIFTY 50", "BANKNIFTY": "BANK NIFTY"}


def json_safe(o: Any) -> Any:
    """inf/nan are not valid JSON (the dashboard would fail to parse the response): report them as null."""
    if isinstance(o, float) and (o != o or o in (float("inf"), float("-inf"))):
        return None
    if isinstance(o, dict):
        return {k: json_safe(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [json_safe(v) for v in o]
    return o


class LivePaperBroker(ReplayBroker):
    """Paper execution against the CURRENT real quotes: fills at the touch, OCO as stop-limit, exactly like the replay broker."""
    name = "paper-options"

    def __init__(self, capital: float):
        super().__init__([Snap(datetime.now(IST), {}, {}, {})], capital, latency=0)

    def update(self, quotes: Dict[str, Tuple[float, float]], now: datetime) -> None:
        self.snaps = [Snap(now, {}, dict(quotes), {})]
        self.advance(0)


def load_research_file(path: Path, vix: Optional[float], vix_chg: Optional[float], now: datetime) -> ResearchInputs:
    """Owner-maintained JSON: {"updated_at": iso, "ban_list": [...], "asm_gsm": [...], "results_dates": {"TCS": "2026-12-12"},
    "macro_dates": {"2026-12-10": "RBI policy"}, "announcements": [{"symbol","text","url","tier","date"}]}. Missing file => nothing known."""
    d = read_json(path, None)
    if not d or "updated_at" not in d:
        return ResearchInputs(vix=vix, vix_change_pct=vix_chg, stamps={"vix": now} if vix is not None else {})
    ts = datetime.fromisoformat(d["updated_at"])
    ts = ts if ts.tzinfo else ts.replace(tzinfo=IST)
    return ResearchInputs(
        announcements=d.get("announcements", []), ban_list=set(d["ban_list"]) if "ban_list" in d else None,
        asm_gsm=set(d["asm_gsm"]) if "asm_gsm" in d else None,
        results_dates={k: date.fromisoformat(v) for k, v in d["results_dates"].items()} if "results_dates" in d else None,
        macro_dates={date.fromisoformat(k): v for k, v in d.get("macro_dates", {}).items()}, vix=vix, vix_change_pct=vix_chg,
        stamps={"ban_list": ts, "results_dates": ts, **({"vix": now} if vix is not None else {})})


@dataclass
class ServiceDeps:
    root: Path
    db: Any
    data_broker: Callable[[], Optional[Any]]       # GrowwBroker with master (chains/quotes) or None
    master: Callable[[], Optional[Any]]
    platform_mode: Callable[[], str]               # RESEARCH | PAPER | LIVE_MONITORING | LIVE_AUTONOMOUS
    kill_engaged: Callable[[], bool]
    md: Any                                        # MarketData for index bars and VIX
    notify: Callable[[str, str, str], None]        # (title, message, level)
    audit: Callable[[str, dict], None]
    live_broker: Callable[[], Optional[Any]] = lambda: None
    now: Callable[[], datetime] = lambda: datetime.now(IST)
    underlyings: Tuple[str, ...] = ("NIFTY",)
    capital: float = 50_000.0
    live_enabled: bool = False                     # owner flag; default OFF
    autonomous: bool = False


class OptionsAgentService:
    def __init__(self, d: ServiceDeps, opt: Optional[OptCfg] = None, limits: Optional[RiskLimits] = None, exec_cfg: Optional[ExecCfg] = None):
        self.d = d
        self.opt = opt or OptCfg(capital=d.capital)
        self.limits = limits or RiskLimits(capital=d.capital, autonomous=d.autonomous)
        self.paper = LivePaperBroker(d.capital)
        self.recent: Deque[Dict[str, Any]] = deque(maxlen=200)
        self.pending: Dict[str, Tuple[Any, datetime]] = {}
        self.gate = RiskGate(self.limits, DbJsonStore(d.db, "optagent_gate"), d.audit)
        self.exec = OptionExecutor(self._exec_broker(), exec_cfg or ExecCfg(), DbJsonStore(d.db, "optagent_exec"),
                                   notify=lambda lvl, msg: d.notify("Options agent " + lvl, msg, lvl.lower()), kill_fn=d.kill_engaged,
                                   audit=d.audit, throttle=self._throttle)
        self.last_cycle: Optional[datetime] = None
        self.last_error: Optional[str] = None
        self._pipe: Optional[Pipeline] = None

    # ---- broker selection (live is never the default) ----
    def live_blockers(self) -> List[str]:
        d, why = self.d, []
        if not d.live_enabled: why.append("options_live_enabled is off (owner flag)")
        if not d.platform_mode().startswith("LIVE"): why.append(f"platform mode is {d.platform_mode()}, not LIVE_*")
        if d.kill_engaged(): why.append("kill switch engaged")
        b = d.live_broker()
        if b is None: why.append("no live broker connected")
        else:
            try:
                why += b.fno_ready()
            except Exception as e:
                why.append(f"F&O readiness check failed: {e}")
        gl = self.go_live()
        why += [f"go-live check failed: {k}" for k, v in gl.checks.items() if not v["ok"]]
        return why

    def live_allowed(self) -> bool:
        return not self.live_blockers()

    def _exec_broker(self):
        return self.paper

    def _throttle(self) -> None:
        import time
        self.gate.rate.throttle(time.monotonic, time.sleep)

    # ---- feeds ----
    def _bars(self, u: str, now: datetime):
        name = INDEX_NAME.get(u, u)
        m5 = self.d.md.index_candles(name, "5m", 5)
        m15 = self.d.md.index_candles(name, "15m", 10)
        daily = self.d.md.index_candles(name, "1d", 200)[["open", "high", "low", "close"]].dropna()
        return daily, m15, m5

    def _vix(self) -> Tuple[Optional[float], Optional[float]]:
        try:
            c = self.d.md.index_candles("INDIA VIX", "1d", 15)["close"].dropna()
            cur = float(self.d.md.index_candles("INDIA VIX", "5m", 2)["close"].dropna().iloc[-1])
            return cur, (cur / float(c.iloc[-2]) - 1) * 100 if len(c) > 1 else None
        except Exception:
            return None, None

    def _research(self, u: str, now: datetime) -> ResearchVerdict:
        vix, chg = self._vix()
        inputs = load_research_file(self.d.root / "data" / "research_inputs.json", vix, chg, now)
        return evaluate(u, now, inputs)

    def _iv_hist(self, u: str) -> List[float]:
        try:
            return [float(x) for x in self.d.md.index_candles("INDIA VIX", "1d", 400)["close"].dropna()]
        except Exception:
            return []

    def _equity(self) -> float:
        unreal = 0.0
        q = {s: {"bid": b, "ask": a} for s, (b, a) in (self.paper.snaps[0].quotes if self.paper.snaps else {}).items()}
        for p in self.exec.positions.values():
            v = self.exec.value(p, q)
            if v is not None:
                unreal += ((-p.entry_net - v) if p.is_credit else (v - p.entry_net)) * p.units
        return self.d.capital + sum(c["pnl"] for c in self.exec.closed) + unreal

    def _pipeline(self) -> Pipeline:
        if self._pipe is None:
            def confirm(token: str, plan) -> bool:           # park the plan; a human confirms through the API
                self.pending[token] = (plan, self.d.now())
                self.d.notify("Options agent: CONFIRM TRADE?", f"{plan.structure} {plan.underlying} {[(l.side, l.strike, l.kind) for l in plan.legs]} "
                              f"worst-case Rs {plan.max_loss_per_lot * plan.lots:.0f}. token {token} (expires {self.limits.confirm_ttl_s}s)", "warn")
                return False
            self._pipe = Pipeline(self.exec, self.gate, self.opt, self.d.master(), research_fn=self._research, bars_fn=self._bars,
                                  iv_history_fn=self._iv_hist, equity_fn=self._equity, cash_fn=lambda: self.paper.cash,
                                  margin_fn=self._margin, live=False, kill_fn=self.d.kill_engaged, confirm_fn=confirm,
                                  price_band_fn=lambda plan: (0.05, 1e9))                        # paper only; live needs a real band (see checklist)
        return self._pipe

    def _margin(self, plan, lots) -> Dict[str, Any]:
        b = self.d.data_broker()
        legs = [{"symbol": l.symbol, "side": l.side, "qty": lots * plan.lot, "price": l.price} for l in plan.legs]
        if b is not None and hasattr(b, "margin_check") and self.live_allowed():
            return b.margin_check(legs)
        need = max(plan.entry_net, 0) * plan.lot * lots if plan.entry_net > 0 else plan.max_loss_per_lot * lots
        return {"ok": need <= self.paper.cash, "required": need, "reason": "paper margin model"}

    # ---- loops ----
    def monitor_tick(self, now: Optional[datetime] = None) -> List[str]:
        now = now or self.d.now()
        ev: List[str] = []
        try:
            b = self.d.data_broker()
            if self.exec.positions and b is not None:
                syms = [l.symbol for p in self.exec.positions.values() for l in p.legs]
                quotes = self._touch(b, syms)
                self.paper.update({**self.paper.snaps[0].quotes, **quotes}, now)
                spot = self._spots(b)
                q = {s: {"bid": v[0], "ask": v[1]} for s, v in quotes.items()}
                ev = self.exec.tick(now, q, spot, atr=None, new_5m_bar=(now.minute % 5 == 0 and now.second < 10))
            self.gate.update_equity(now, self._equity())
            self.last_error = None
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {e}"[:200]
            log.exception("monitor tick failed")
            self.d.notify("Options agent ERROR", f"monitor tick failed: {self.last_error}", "error")
        self._heartbeat(now)
        return ev

    def _touch(self, b, syms: List[str]) -> Dict[str, Tuple[float, float]]:
        q: Dict[str, Tuple[float, float]] = {}
        seen = set()
        for p in self.exec.positions.values():
            ex = p.expiry
            if ex in seen:
                continue
            seen.add(ex)
            ch = b.option_chain(p.underlying, ex)
            for c in ch.contracts:
                if c.symbol in syms and c.bid > 0 and c.ask > 0:
                    q[c.symbol] = (c.bid, c.ask)
        return q

    def _spots(self, b) -> Dict[str, float]:
        out = {}
        for p in self.exec.positions.values():
            try:
                out[p.underlying] = float(b.option_chain(p.underlying, p.expiry).spot)
            except Exception:
                pass
        return out

    def decision_tick(self, now: Optional[datetime] = None) -> List[CycleResult]:
        now = now or self.d.now()
        out: List[CycleResult] = []
        if self.d.platform_mode() == "RESEARCH" and not self.d.live_enabled:
            return out                                                    # RESEARCH mode never trades, even on paper
        b, master = self.d.data_broker(), self.d.master()
        if b is None or master is None:
            self._note("data", "no broker data feed / instrument master: failing closed")
            return out
        why = b.fno_ready()
        if why:
            self._note("data", "F&O data not ready: " + "; ".join(why)); return out
        try:
            for u in self.d.underlyings:
                exps = master.expiries(u, now.date())[:2]
                chains = {e.isoformat(): b.option_chain(u, e.isoformat()) for e in exps}
                self.paper.update({**self.paper.snaps[0].quotes, **{c.symbol: (c.bid, c.ask) for ch in chains.values() for c in ch.contracts if c.symbol and c.bid > 0 and c.ask > 0}}, now)
                res = self._pipeline().cycle(now, u, chains, chains[min(chains)].ts or now, chains[min(chains)].ts or now)
                out.append(res)
                self._note(res.stage, "; ".join(res.reasons)[:200], u)
            self.last_cycle = now
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {e}"[:200]
            log.exception("decision tick failed")
            self.d.notify("Options agent ERROR", f"decision tick failed: {self.last_error}", "error")
        return out

    def _note(self, stage: str, msg: str, u: str = "") -> None:
        self.recent.appendleft({"ts": self.d.now().isoformat(timespec="seconds"), "underlying": u, "stage": stage, "msg": msg})

    # ---- owner actions ----
    def confirm(self, token: str, who: str) -> Dict[str, Any]:
        item = self.pending.pop(token, None)
        if not item:
            return {"ok": False, "reason": "unknown or already-used token"}
        plan, _ = item
        now = self.d.now()
        if not self.gate.confirm(token, plan, who, now):
            return {"ok": False, "reason": "confirmation expired or the plan changed"}
        pos = self.exec.enter(plan, now)
        return {"ok": bool(pos), "position": pos.id if pos else None}

    def flatten_all(self, reason: str = "owner flatten") -> Dict[str, Any]:
        """Close everything we hold. Exits ignore the kill switch and halts."""
        now = self.d.now()
        b = self.d.data_broker()
        quotes: Dict[str, Dict[str, float]] = {}
        try:
            if b is not None and self.exec.positions:
                quotes = {s: {"bid": v[0], "ask": v[1]} for s, v in self._touch(b, [l.symbol for p in self.exec.positions.values() for l in p.legs]).items()}
        except Exception:
            pass
        res = {p.id: self.exec.close(p, reason, now, quotes) for p in list(self.exec.positions.values())}
        self.d.audit("optagent_flatten", {"reason": reason, "result": res})
        self.d.notify("Options agent", f"flatten requested ({reason}): {res}", "warn")
        return {"closed": res, "left": list(self.exec.positions)}

    def reset_halt(self, who: str, acknowledge: str) -> Dict[str, Any]:
        ok = self.gate.reset(who, acknowledge, self.d.now(), self._equity())
        if ok:
            self.exec.clear_halt(who)
        return {"ok": ok}

    # ---- reporting ----
    def go_live(self):
        recs = [FillRecord(date.fromisoformat(f["day"]), f["symbol"], f["side"], f["qty"], f["model_px"], f["fill_px"]) for f in self.exec.fill_records]
        r = [c["r"] for c in self.exec.closed if c.get("r") is not None]
        days = sorted({date.fromisoformat(f["day"]) for f in self.exec.fill_records})
        v = read_json(self.d.root / "data" / "research" / "options_validation.json", {}) or {}
        return go_live_report(bool(v.get("gate", {}).get("passed")), r, days[0] if days else None, days[-1] if days else None, recs, model_slip_pct=0.6,
                              halts_unresolved=1 if (self.exec.halted or self.gate.state.get("halt")) else 0, reconcile_mismatches_last_30d=0)

    def health(self) -> Dict[str, Any]:
        now = self.d.now()
        free_gb = shutil.disk_usage(self.d.root).free / 1e9
        checks = {
            "data_feed": {"ok": self.d.data_broker() is not None},
            "executor_not_halted": {"ok": not self.exec.halted, "detail": self.exec.halted},
            "risk_not_halted": {"ok": not self.gate.state.get("halt"), "detail": (self.gate.state.get("halt") or {}).get("reason")},
            "no_errors": {"ok": self.last_error is None, "detail": self.last_error},
            "disk_free_gb>1": {"ok": free_gb > 1, "value": round(free_gb, 1)},
            "decision_loop_recent": {"ok": self.last_cycle is not None and (now - self.last_cycle).total_seconds() < 600 or not self._in_session(now),
                                     "detail": self.last_cycle.isoformat() if self.last_cycle else None},
        }
        return {"ok": all(v["ok"] for v in checks.values()), "checks": checks}

    @staticmethod
    def _in_session(now: datetime) -> bool:
        n = now.astimezone(IST)
        return n.weekday() < 5 and (9, 15) <= (n.hour, n.minute) <= (15, 30)

    def status(self) -> Dict[str, Any]:
        gl = self.go_live()
        return json_safe({"mode": "LIVE" if self.live_allowed() else "PAPER", "live_blockers": self.live_blockers(), "halted": self.exec.halted,
                "risk_halt": self.gate.state.get("halt"), "positions": [{"id": p.id, "underlying": p.underlying, "structure": p.structure, "lots": p.lots,
                                                                         "stop": p.stop_net, "target": p.target_net, "mode": p.protection_mode} for p in self.exec.positions.values()],
                "pending_confirmations": [{"token": t, "structure": pl.structure, "underlying": pl.underlying} for t, (pl, _) in self.pending.items()],
                "recent": list(self.recent)[:30], "go_live": {k: v for k, v in gl.checks.items()}, "ready_for_one_lot_live": gl.ready_for_one_lot_live,
                "health": self.health(), "limits_fingerprint": self.limits.fingerprint(),
                "disclaimer": "Research software. No profit guarantee; options can lose the whole premium."})

    def _heartbeat(self, now: datetime) -> None:
        try:
            atomic_write_json(self.d.root / "data" / "optagent_heartbeat.json",
                              {"ts": now.isoformat(), "positions": len(self.exec.positions), "halted": self.exec.halted, "error": self.last_error})
        except Exception:
            pass
