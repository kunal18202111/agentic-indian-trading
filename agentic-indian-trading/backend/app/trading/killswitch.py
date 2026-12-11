"""Emergency stop. Persisted (file, plus Redis when configured) so it survives restarts and is
visible to every process. Engaging it blocks all new orders; it never auto-clears."""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from typing import Optional


class KillSwitch:
    def __init__(self, path: str = ".secrets/KILL", redis_client=None):
        self.path, self.redis = path, redis_client
        self._mem = False
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)

    @property
    def engaged(self) -> bool:
        if self._mem or os.path.exists(self.path):
            return True
        try:
            return bool(self.redis and self.redis.get("trading:kill"))
        except Exception:
            return True          # cannot read the flag store: fail closed

    def engage(self, reason: str = "manual") -> None:
        with self._lock:
            self._mem = True
            with open(self.path, "w") as f:
                json.dump({"reason": reason, "at": datetime.now(timezone.utc).isoformat()}, f)
            try:
                if self.redis:
                    self.redis.set("trading:kill", reason)
            except Exception:
                pass

    def release(self) -> None:
        with self._lock:
            self._mem = False
            if os.path.exists(self.path):
                os.remove(self.path)
            try:
                if self.redis:
                    self.redis.delete("trading:kill")
            except Exception:
                pass

    def info(self) -> Optional[dict]:
        if os.path.exists(self.path):
            try:
                return json.load(open(self.path))
            except Exception:
                return {"reason": "unreadable"}
        return {"reason": "in-memory"} if self._mem else None
