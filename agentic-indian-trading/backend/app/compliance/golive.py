"""Step 7: staged go-live. PAPER -> LIVE_1SHARE -> LIVE_SMALL. Promotion is ONLY by the owner (PIN + typed phrase) and only when the evidence
below is met; demotion is automatic and immediate. Nothing in this module (or any agent) raises a limit by itself. A stage is never skipped,
and LIVE with no recorded stage is 1 share (RiskEngine default).

PAPER -> 1SHARE : >= paper_min_days trading days (default 25, about 35 calendar days) of paper trades, >= paper_min_trades (min 30), lower 95% CI of net expectancy (R) > 0,
                  and >= 20 measured fills whose adverse slippage is <= 1.25x the model.
1SHARE -> SMALL : >= 15 live trading days and >= 20 live trades at 1 share, measured slippage <= 1.25x model (>= 20 fills),
                  live net P&L not worse than -1% of capital, and no incident since the stage began.
Demotion        : slippage > 1.5x model (>= 10 live fills), any reconciliation/position-mismatch incident, a loss-limit halt -> one stage down.
Caps            : 1SHARE = 1 share per order; SMALL = `golive_small_qty_cap` shares (config, default 5). Changing it is a manual config edit.
The slippage test measures ENTRY fills vs the signal price only; exit slippage is not yet compared (stated limitation)."""
from __future__ import annotations

import hmac
import math
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import select

from ..config import TradingConfig
from ..database.audit import AuditLog
from ..database.models import FillSlipRow, Setting, TradeRow
from ..database.session import Database
from ..validation.stats import expectancy_ci
from .preflight import Check

IST = ZoneInfo("Asia/Kolkata")
STAGES = ("PAPER", "LIVE_1SHARE", "LIVE_SMALL")
PHRASE = {"LIVE_1SHARE": "PROMOTE TO LIVE 1 SHARE", "LIVE_SMALL": "PROMOTE TO LIVE SMALL"}
LIVE_MODES = ("LIVE_MONITORING", "LIVE_AUTONOMOUS")
KEY = "golive"
PAPER_DAYS_FLOOR = 20        # hard minimum trading days of paper evidence, whatever the stored config says
PAPER_TRADES_FLOOR = 30      # hard minimum paper trades (below this the expectancy CI is meaningless)


def trade_r(t) -> float:
    risk = abs(t.entry_price - t.stop) * t.qty
    return t.net_pnl / risk if risk > 0 else 0.0


class GoLive:
    def __init__(self, db: Database, audit: AuditLog, get_cfg: Callable[[], TradingConfig], owner_pin: Optional[str]):
        self.db, self.audit, self.get_cfg, self.pin = db, audit, get_cfg, owner_pin

    # ---- state ----
    def _load(self) -> Dict:
        with self.db.session() as s:
            row = s.get(Setting, KEY)
            return dict(row.value) if row else {"stage": "PAPER", "since": None, "history": []}

    def _save(self, d: Dict) -> None:
        with self.db.session() as s:
            row = s.get(Setting, KEY)
            if row is None:
                s.add(Setting(key=KEY, value=d))
            else:
                row.value = d

    def stage(self) -> str:
        return self._load()["stage"]

    def qty_cap(self) -> int:
        st = self.stage()
        return self.get_cfg().golive_small_qty_cap if st == "LIVE_SMALL" else 1            # PAPER/1SHARE/unknown -> 1

    # ---- evidence ----
    def slippage(self, modes: List[str], since: Optional[datetime] = None) -> Dict[str, float]:
        cfg = self.get_cfg()
        with self.db.session() as s:
            q = select(FillSlipRow).where(FillSlipRow.mode.in_(modes))
            if since is not None:
                q = q.where(FillSlipRow.ts >= since)
            rows = list(s.scalars(q))
        model = cfg.slippage_pct * 100                                  # bps
        mean = sum(r.adverse_bps for r in rows) / len(rows) if rows else float("nan")
        return {"n": len(rows), "mean_bps": mean, "model_bps": model, "ratio": mean / model if rows and model > 0 else float("nan")}

    def _trades(self, modes: List[str], since: Optional[datetime] = None):
        with self.db.session() as s:
            q = select(TradeRow).where(TradeRow.mode.in_(modes), TradeRow.strategy != "manual_demo")
            if since is not None:
                q = q.where(TradeRow.exit_ts >= since)
            return list(s.scalars(q.order_by(TradeRow.exit_ts)))

    def paper_evidence(self, now: Optional[datetime] = None) -> List[Check]:
        rows = self._trades(["PAPER"]); out: List[Check] = []
        days = {r.exit_ts.astimezone(IST).date() for r in rows}
        span = (max(days) - min(days)).days + 1 if days else 0
        cfg = self.get_cfg()
        need_days, need_trades = max(cfg.paper_min_days, PAPER_DAYS_FLOOR), max(cfg.paper_min_trades, PAPER_TRADES_FLOOR)   # config can raise, never lower
        need_span = int(need_days * 7 / 5)                                                 # trading days -> calendar days
        out.append(Check("paper_span", span >= need_span and len(days) >= need_days,
                         f"{span} calendar days, {len(days)} trading days (need {need_span} / {need_days})"))
        out.append(Check("paper_trades", len(rows) >= need_trades, f"{len(rows)} trades (need {need_trades})"))
        ci = expectancy_ci([trade_r(r) for r in rows]) if len(rows) >= 5 else None
        out.append(Check("paper_expectancy_ci_low>0", bool(ci and ci.lo > 0), f"mean {ci.mean_r:.3f}R, lower CI {ci.lo:.3f}R" if ci else "too few trades"))
        sl = self.slippage(["PAPER"])
        out.append(Check("paper_slippage_vs_model", sl["n"] >= 20 and sl["ratio"] <= 1.25, f"{sl['n']} fills, {sl['mean_bps']:.1f} bps vs model {sl['model_bps']:.1f} (ratio {sl['ratio']:.2f}, need <= 1.25 with >= 20 fills)"))
        return out

    def live_evidence(self) -> List[Check]:
        d = self._load(); cfg = self.get_cfg()
        since = datetime.fromisoformat(d["since"]) if d.get("since") else None
        rows = self._trades(list(LIVE_MODES), since); days = {r.exit_ts.astimezone(IST).date() for r in rows}
        sl = self.slippage(list(LIVE_MODES), since); net = sum(r.net_pnl for r in rows)
        return [Check("live_days", len(days) >= 15, f"{len(days)} live trading days at this stage (need 15)"),
                Check("live_trades", len(rows) >= 20, f"{len(rows)} live trades (need 20)"),
                Check("live_slippage_vs_model", sl["n"] >= 20 and sl["ratio"] <= 1.25, f"{sl['n']} fills, ratio {sl['ratio']:.2f} (need <= 1.25 with >= 20 fills)"),
                Check("live_net_not_worse_than_-1pct", net >= -cfg.capital * 0.01, f"net {net:.0f} (floor {-cfg.capital * 0.01:.0f})"),
                Check("no_incident_since_stage_start", not d.get("incident_since_stage"), "no reconciliation/halt incident" if not d.get("incident_since_stage") else str(d["incident_since_stage"]))]

    def report(self) -> Dict:
        d = self._load(); st = d["stage"]
        nxt = STAGES[STAGES.index(st) + 1] if st != STAGES[-1] else None
        ev = self.paper_evidence() if st == "PAPER" else self.live_evidence() if nxt else []
        return {"stage": st, "next": nxt, "qty_cap": self.qty_cap(), "since": d.get("since"), "evidence": [vars(c) for c in ev],
                "can_promote": bool(nxt) and all(c.ok for c in ev), "phrase": PHRASE.get(nxt), "history": d["history"][-10:]}

    # ---- transitions ----
    def promote(self, pin: Optional[str], phrase: Optional[str], now: Optional[datetime] = None) -> Dict:
        rep = self.report()
        if not self.pin:
            raise PermissionError("OWNER_PIN is not configured")
        if not (pin and hmac.compare_digest(self.pin.encode(), pin.encode())):
            self.audit.record("golive_denied", {"reason": "bad pin"}); raise PermissionError("owner PIN required")
        if rep["next"] is None:
            raise PermissionError("already at the final stage")
        if phrase != rep["phrase"]:
            raise PermissionError(f"type the phrase exactly: {rep['phrase']}")
        bad = [c for c in rep["evidence"] if not c["ok"]]
        if bad:
            self.audit.record("golive_denied", {"target": rep["next"], "failed": [c["name"] for c in bad]})
            raise PermissionError("evidence not met: " + "; ".join(f"{c['name']}: {c['detail']}" for c in bad))
        return self._move(rep["next"], "owner promotion", (now or datetime.now(timezone.utc)), actor="owner")

    def _move(self, to: str, why: str, now: datetime, actor: str) -> Dict:
        d = self._load(); prev = d["stage"]
        d["history"] = (d.get("history") or []) + [{"at": now.isoformat(), "from": prev, "to": to, "why": why, "by": actor}]
        d.update(stage=to, since=now.isoformat(), incident_since_stage=None)
        self._save(d); self.audit.record("golive_stage", {"from": prev, "to": to, "why": why}, actor=actor)
        return {"stage": to}

    def record_incident(self, what: str, now: Optional[datetime] = None) -> Optional[str]:
        """A reconciliation mismatch / loss-limit halt while live: one stage down immediately (never below PAPER). Returns the new stage."""
        d = self._load(); now = now or datetime.now(timezone.utc)
        if d["stage"] == "PAPER":
            return None
        to = STAGES[STAGES.index(d["stage"]) - 1]
        self._move(to, f"incident: {what}", now, actor="system")
        d2 = self._load(); d2["incident_since_stage"] = what; self._save(d2)
        return to

    def check_demotion(self, now: Optional[datetime] = None) -> Optional[str]:
        d = self._load()
        if d["stage"] == "PAPER":
            return None
        since = datetime.fromisoformat(d["since"]) if d.get("since") else None
        sl = self.slippage(list(LIVE_MODES), since)
        if sl["n"] >= 10 and sl["ratio"] > 1.5:
            return self.record_incident(f"live slippage {sl['ratio']:.2f}x the model", now)
        return None
