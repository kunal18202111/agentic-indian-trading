"""Background scheduler: 5-minute decision cycles + ~30-second position monitoring during NSE hours (IST).
It only calls TradingSystem methods, which enforce mode, kill switch and risk. Safe to run in any mode."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from ..notifications.notifier import Notifier
from .system import TradingSystem

log = logging.getLogger("runner")
IST = ZoneInfo("Asia/Kolkata")
OPEN, CLOSE = time(9, 15), time(15, 30)
MONITOR_SECS = 30
FAST_MONITOR_SECS = 2
RECONCILE_SECS = 120
TICK_TIMEOUT = 150


def builtin_holidays() -> set[str]:
    """Exchange holidays from data/nse_holidays.txt (re-read when the file changes). Unreadable file = none (never blocks trading)."""
    import os
    from ..config import ROOT
    p = ROOT / "data" / "nse_holidays.txt"
    try:
        m = os.path.getmtime(p)
    except OSError:
        return set()
    if _HOL["mtime"] != m:
        try:
            _HOL["days"] = {ln.strip() for ln in p.read_text().splitlines() if ln.strip() and not ln.lstrip().startswith("#")}
            _HOL["mtime"] = m
        except Exception:
            log.exception("could not read %s", p)
    return _HOL["days"]


_HOL: dict = {"mtime": None, "days": set()}


def is_trading_day(now: datetime, holidays: list[str] | None = None) -> bool:
    d = now.astimezone(IST).date()
    iso = d.isoformat()
    return d.weekday() < 5 and iso not in (holidays or []) and iso not in builtin_holidays()


def market_open(now: datetime, holidays: list[str]) -> bool:
    now = now.astimezone(IST)
    return is_trading_day(now, holidays) and OPEN <= now.time() <= CLOSE


class Runner:
    def __init__(self, system: TradingSystem, notifier: Notifier):
        self.sys, self.notify = system, notifier
        self.task: Optional[asyncio.Task] = None
        self.fast_task: Optional[asyncio.Task] = None
        self.last_boundary: Optional[datetime] = None
        self.last_reconcile = datetime.min.replace(tzinfo=IST)
        self.last_halt_alert = False
        self.running = False
        self.errors = 0

    def start(self) -> None:
        self.running = True
        self.task = asyncio.create_task(self._loop())
        self.fast_task = asyncio.create_task(self._fast_monitor())

    async def stop(self) -> None:
        self.running = False
        for t in (self.task, self.fast_task):
            if t:
                t.cancel()
                try:
                    await t
                except (asyncio.CancelledError, Exception):
                    pass

    async def _loop(self) -> None:
        log.info("runner started")
        while self.running:
            try:
                # a hung data call must never freeze monitoring and the 15:10 square-off: give each tick a hard time limit
                await asyncio.wait_for(asyncio.to_thread(self.tick, datetime.now(IST)), timeout=TICK_TIMEOUT)
                self.errors = 0
            except asyncio.TimeoutError:
                self.errors += 1
                log.error("runner tick exceeded %ss and was abandoned (%d)", TICK_TIMEOUT, self.errors)
            except Exception:
                self.errors += 1
                log.exception("runner tick failed (%d)", self.errors)
                if self.errors == 3:
                    self.notify.send("Trading runner failing", "3 consecutive errors; check logs. New entries remain risk-gated.", "error")
            await asyncio.sleep(MONITOR_SECS)

    async def _fast_monitor(self) -> None:
        """Stops/targets/trailing checked every ~2 s (10 s if the feed is not streaming), independent of the 30 s
        housekeeping tick. Waits for the decision-cycle lock if one is running (never overlaps it)."""
        while self.running:
            try:
                if self.sys.pm.positions and market_open(datetime.now(IST), self.sys.cfg.config.holidays):
                    now = datetime.now(IST)
                    for ev in await asyncio.wait_for(asyncio.to_thread(self.sys.monitor, now), timeout=TICK_TIMEOUT):
                        self._position_update(ev)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("fast monitor failed")
            await asyncio.sleep(FAST_MONITOR_SECS)

    def _position_update(self, ev: str) -> None:
        """Send a position alert, but never the same text twice within 15 minutes (a repeating condition such as
        'no fresh price' must not flood the phone)."""
        import time
        last = self.__dict__.setdefault("_pu_last", {})
        t = time.monotonic()
        if t - last.get(ev, -1e9) < 900:
            return
        last[ev] = t
        self.notify.send("Position update", ev)

    def tick(self, now: datetime) -> None:
        s, cfg = self.sys, self.sys.cfg.config
        if not market_open(now, cfg.holidays):
            # intraday positions must never survive the session (e.g. if the loop was stuck at the 15:10 square-off)
            if s.pm.positions and s.modes.mode in ("PAPER", "LIVE_AUTONOMOUS") and (
                    now.time() >= cfg.t("square_off_time") or now.date() > min(p.entry_ts.date() for p in s.pm.positions.values())):
                n = s.pm.square_off_all("stale intraday position swept after the session", now)
                self.notify.send("Stale positions swept", f"closed {n} intraday position(s) left open after the session", "warn")
            return
        mode = s.modes.mode
        if s.kill.engaged and mode in ("PAPER", "LIVE_AUTONOMOUS"):
            s.modes.force_research("kill switch engaged")
            self.notify.send("KILL SWITCH ENGAGED", "Trading stopped; mode forced to RESEARCH.", "error")
        # 1) monitoring and square-off (always, even if halted: exits reduce risk)
        for ev in s.monitor(now):
            self._position_update(ev)
        if now.time() >= cfg.t("square_off_time") and s.pm.positions:
            n = s.pm.square_off_all("square-off deadline", now)
            if n:
                self.notify.send("Square-off", f"closed {n} position(s) before the deadline", "warn")
            if s.pm.positions:
                self.notify.send("SQUARE-OFF INCOMPLETE", f"still open: {sorted(s.pm.positions)}. Check the broker app NOW.", "error")
        # 2) reconcile with broker
        if mode in ("PAPER", "LIVE_AUTONOMOUS", "LIVE_MONITORING") and (now - self.last_reconcile).total_seconds() > RECONCILE_SECS:
            self.last_reconcile = now
            issue = s.portfolio_agent.reconcile()
            if issue:
                self.notify.send("RECONCILIATION MISMATCH", issue, "error")
            unresolved = s.exec.reconcile_uncertain() if s.exec.uncertain else []
            if unresolved:
                self.notify.send("UNCERTAIN ORDERS", f"{len(unresolved)} order(s) not found at broker; new trading paused.", "error")
        # 3) decision cycle at each 5-minute boundary (+10s for the bar to be published)
        boundary = now.replace(minute=now.minute - now.minute % 5, second=0, microsecond=0)
        if boundary != self.last_boundary and (now - boundary).total_seconds() >= 10 and now.time() < cfg.t("square_off_time"):
            self.last_boundary = boundary
            out = s.cycle(now)
            for ex in out.get("executions", []):
                if ex["status"] in ("FILLED", "PARTIAL"):
                    self.notify.send(f"BUY {ex['symbol']}", f"{ex['filled']} @ {ex['avg_price']:.2f} ({s.modes.mode})")
            if s.pm.day_halted and not self.last_halt_alert:
                self.last_halt_alert = True
                self.notify.send("TRADING HALTED", "A risk limit tripped or reconciliation failed: no new entries today.", "error")
        if now.time() < OPEN:
            self.last_halt_alert = False
