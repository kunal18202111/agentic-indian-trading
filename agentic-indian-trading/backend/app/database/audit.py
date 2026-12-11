"""Hash-chained audit trail: each row commits to the previous one, so edits are detectable."""
from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from .models import AuditRow
from .session import Database


class AuditLog:
    def __init__(self, db: Database):
        self.db = db
        self._lock = threading.Lock()

    def record(self, event: str, payload: Any = None, actor: str = "system") -> None:
        body = json.dumps(payload, default=str, sort_keys=True)
        ts = datetime.now(timezone.utc).isoformat()
        with self._lock, self.db.session() as s:
            last = s.scalars(select(AuditRow).order_by(AuditRow.id.desc()).limit(1)).first()
            prev = last.hash if last else ""
            h = hashlib.sha256(f"{prev}|{ts}|{actor}|{event}|{body}".encode()).hexdigest()
            s.add(AuditRow(ts=ts, actor=actor, event=event, payload=body, prev_hash=prev, hash=h))

    def verify(self) -> bool:
        with self.db.session() as s:
            prev = ""
            for r in s.scalars(select(AuditRow).order_by(AuditRow.id)):
                good = hashlib.sha256(f"{prev}|{r.ts}|{r.actor}|{r.event}|{r.payload}".encode()).hexdigest()
                if r.prev_hash != prev or r.hash != good:
                    return False
                prev = r.hash
        return True

    def recent(self, n: int = 100) -> list[dict]:
        with self.db.session() as s:
            rows = s.scalars(select(AuditRow).order_by(AuditRow.id.desc()).limit(n)).all()
            return [{"ts": r.ts, "actor": r.actor, "event": r.event, "payload": json.loads(r.payload)} for r in rows]
