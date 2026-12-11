"""Step 6: daily broker session. Broker API tokens expire daily (Groww: around 06:00 IST - ASSUMPTION, configurable; verify with Groww).
SessionManager owns: scheduled re-login (TOTP, unattended) after `login_after`, a cheap authenticated probe every tick, and the failure policy:
a failed probe or a failed login during the session -> alert, and a kill switch engage (no NEW entries; exits keep trying) - never a silent
retry loop that hammers the broker. Login attempts are capped per day so a bad secret cannot lock the account. All I/O is injected."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import Callable, List, Optional
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


@dataclass
class SessionState:
    logged_in_at: Optional[datetime] = None
    attempts_today: int = 0
    attempts_day: Optional[str] = None
    last_error: str = ""
    healthy: bool = False


@dataclass
class SessionManager:
    login: Callable[[], object]                      # performs the (TOTP) login, returns a broker, raises on failure
    probe: Callable[[object], None]                  # cheap authenticated call; raises if the session is dead
    install: Callable[[object], None]                # puts the fresh broker into service (and reconciles)
    alert: Callable[[str, str, str], None]           # (title, message, level)
    engage_kill: Callable[[str], None]
    login_after: time = time(8, 45)                  # first login of the day, before the 09:15 open
    max_attempts: int = 3
    state: SessionState = field(default_factory=SessionState)
    broker: Optional[object] = None

    def _day(self, now: datetime) -> str:
        return now.astimezone(IST).date().isoformat()

    def needs_login(self, now: datetime) -> bool:
        n = now.astimezone(IST)
        if self.broker is None or self.state.logged_in_at is None:
            return n.time() >= self.login_after
        # a session older than the most recent login_after boundary is from before today's expiry
        boundary = datetime.combine(n.date(), self.login_after, IST)
        if n < boundary:
            boundary -= timedelta(days=1)
        return self.state.logged_in_at < boundary

    def tick(self, now: datetime, weekday_only: bool = True) -> str:
        n = now.astimezone(IST)
        if weekday_only and n.weekday() >= 5:
            return "weekend"
        if self.state.attempts_day != self._day(n):
            self.state.attempts_day, self.state.attempts_today = self._day(n), 0
        if self.needs_login(n):
            if self.state.attempts_today >= self.max_attempts:
                return "login_attempts_exhausted"
            self.state.attempts_today += 1
            try:
                b = self.login(); self.probe(b); self.install(b)
            except Exception as e:
                self.state.healthy, self.state.last_error = False, f"{type(e).__name__}: {str(e)[:160]}"
                self.alert("Broker login FAILED", f"attempt {self.state.attempts_today}/{self.max_attempts}: {self.state.last_error}", "critical")
                if self.state.attempts_today >= self.max_attempts:
                    self.engage_kill("broker login failed repeatedly")
                    self.alert("Kill switch engaged", "no broker session: new entries blocked; check the account by hand", "critical")
                return "login_failed"
            self.broker, self.state.logged_in_at, self.state.healthy, self.state.last_error = b, n, True, ""
            self.alert("Broker session ready", f"logged in {n:%H:%M} IST", "info")
            return "logged_in"
        if self.broker is not None:
            try:
                self.probe(self.broker); self.state.healthy = True; return "ok"
            except Exception as e:
                self.state.healthy, self.state.last_error = False, f"{type(e).__name__}: {str(e)[:160]}"
                self.alert("Broker session DEAD", self.state.last_error, "critical")
                self.engage_kill("broker session probe failed")
                self.broker = None                              # next tick re-logins (bounded by max_attempts)
                return "probe_failed"
        return "idle"
