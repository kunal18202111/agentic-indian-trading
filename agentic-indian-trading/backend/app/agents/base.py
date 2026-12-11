from __future__ import annotations

import logging
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Callable, Deque, Dict, Optional

from ..database.models import AgentEventRow
from ..database.session import Database

log = logging.getLogger("agents")


class Agent:
    """Base class: tracks status/errors/history for the monitoring page and persists every run.
    An agent failure never crashes the cycle; it reports `ok=False` and the safe default is NO_TRADE."""
    name = "agent"

    def __init__(self, db: Database):
        self.db = db
        self.status = "IDLE"
        self.task = ""
        self.last_run: Optional[datetime] = None
        self.last_error: Optional[str] = None
        self.history: Deque[Dict[str, Any]] = deque(maxlen=50)

    def run_safely(self, task: str, fn: Callable[[], Any], default: Any = None, summarize: Callable[[Any], str] = str) -> Any:
        self.status, self.task = "RUNNING", task
        t0 = time.monotonic()
        err = None
        try:
            out = fn()
            summary = summarize(out)
        except Exception as e:                   # isolated: a failing agent degrades to the safe default
            log.exception("%s failed", self.name)
            out, err, summary = default, f"{type(e).__name__}: {e}", ""
        self.last_run = datetime.now(timezone.utc)
        self.last_error = err
        self.status = "ERROR" if err else "OK"
        ms = int((time.monotonic() - t0) * 1000)
        self.history.appendleft({"ts": self.last_run.isoformat(), "task": task, "summary": summary[:300], "error": err, "ms": ms})
        try:
            with self.db.session() as s:
                s.add(AgentEventRow(agent=self.name, status=self.status, summary=f"{task}: {summary[:500]}", error=err, duration_ms=ms))
        except Exception:
            log.exception("could not persist agent event")
        return out

    def info(self) -> Dict[str, Any]:
        return {"name": self.name, "status": self.status, "task": self.task,
                "last_run": self.last_run.isoformat() if self.last_run else None,
                "last_error": self.last_error, "history": list(self.history)[:10]}
