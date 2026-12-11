"""Structured (JSON) logging to stdout; secrets are never logged."""
from __future__ import annotations

import json
import logging
import re
import sys
from datetime import datetime, timezone

_SECRET = re.compile(r"(access_token|api_secret|request_token|owner_pin|x-owner-pin)(\W+)([A-Za-z0-9_\-]{6,})", re.I)


class JsonFormatter(logging.Formatter):
    def format(self, r: logging.LogRecord) -> str:
        msg = _SECRET.sub(r"\1\2***", r.getMessage())
        d = {"ts": datetime.now(timezone.utc).isoformat(), "level": r.levelname, "logger": r.name, "msg": msg}
        if r.exc_info:
            d["exc"] = _SECRET.sub(r"\1\2***", self.formatException(r.exc_info))
        return json.dumps(d)


def setup_logging(level: str = "INFO") -> None:
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [h]
    root.setLevel(level.upper())
