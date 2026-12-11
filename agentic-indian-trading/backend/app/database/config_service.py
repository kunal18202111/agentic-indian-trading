"""The ONLY reader/writer of TradingConfig. Validated, ceilinged and audited."""
from __future__ import annotations

import threading
from typing import Any, Dict

from pydantic import ValidationError

from .audit import AuditLog
from .models import Setting
from .session import Database
from ..config import TradingConfig


class ConfigService:
    KEY = "trading"

    def __init__(self, db: Database, audit: AuditLog):
        self.db, self.audit = db, audit
        self._lock = threading.Lock()
        self._cfg = self._load()

    def _load(self) -> TradingConfig:
        with self.db.session() as s:
            row = s.get(Setting, self.KEY)
            if row is None:
                cfg = TradingConfig()
                s.add(Setting(key=self.KEY, value=cfg.model_dump()))
                return cfg
            return TradingConfig(**row.value)

    @property
    def config(self) -> TradingConfig:
        return self._cfg

    def update(self, changes: Dict[str, Any], actor: str = "owner") -> TradingConfig:
        """Raises ValueError (pydantic) if the merged config violates any rule; nothing is saved then."""
        with self._lock:
            merged = {**self._cfg.model_dump(), **changes}
            try:
                new = TradingConfig(**merged)
            except ValidationError as e:
                raise ValueError(str(e)) from e
            with self.db.session() as s:
                row = s.get(Setting, self.KEY)
                row.value = new.model_dump()
            diff = {k: [getattr(self._cfg, k), v] for k, v in changes.items() if getattr(self._cfg, k, None) != v}
            self._cfg = new
            self.audit.record("config_update", diff, actor=actor)
            return new
