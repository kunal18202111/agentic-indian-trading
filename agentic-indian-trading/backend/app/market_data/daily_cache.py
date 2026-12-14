"""Disk cache for DAILY bars. Daily candles change once a day, yet the rotation page used to re-fetch ~2 years for ~70 symbols (hundreds of
Groww calls) every few minutes and tripped the broker's rate limit, leaving the page blank. Now each symbol is stored once and only the missing
tail is fetched (usually 0-1 call per symbol per day). If the feed fails, the stored bars are served and flagged STALE - never nothing, never invented.
Storage: one gzip CSV per symbol under data/daily/. Index names are stored under their display name."""
from __future__ import annotations

import logging
from datetime import date, datetime, time as dtime
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple
from zoneinfo import ZoneInfo

import pandas as pd

from ..state_store import atomic_write_bytes

IST = ZoneInfo("Asia/Kolkata")
log = logging.getLogger("dailycache")
CLOSE_SETTLED = dtime(15, 45)           # daily bar for today is final after the close


def last_settled_session(now: datetime) -> date:
    """Most recent weekday whose daily bar is final (today after 15:45 IST, else the previous weekday). Holidays are not known here:
    on a holiday we simply try once and the feed returns nothing new."""
    n = now.astimezone(IST)
    d = n.date() if n.time() >= CLOSE_SETTLED else n.date() - pd.Timedelta(days=1)
    d = pd.Timestamp(d)
    while d.weekday() >= 5:
        d -= pd.Timedelta(days=1)
    return d.date()


class DailyBarCache:
    def __init__(self, root: Path, retry_after_s: float = 900.0, clock: Callable[[], datetime] = lambda: datetime.now(IST)):
        self.root, self.retry_after_s, self.clock = Path(root), retry_after_s, clock
        self._failed_at: Dict[str, float] = {}
        self.stale: Dict[str, str] = {}                      # name -> last error, for names served from disk because the feed failed

    def _path(self, name: str) -> Path:
        return self.root / (name.replace(" ", "_").replace("/", "_") + ".csv.gz")

    def read(self, name: str) -> Optional[pd.DataFrame]:
        p = self._path(name)
        if not p.exists():
            return None
        try:
            df = pd.read_csv(p, index_col=0, parse_dates=True)
            return df if len(df) else None
        except Exception as e:
            log.warning("daily cache unreadable %s: %s", p, e)
            return None

    def _write(self, name: str, df: pd.DataFrame) -> None:
        import gzip, io
        buf = io.BytesIO()
        with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as z:
            z.write(df.to_csv().encode())
        atomic_write_bytes(self._path(name), buf.getvalue())

    @staticmethod
    def _norm(df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        idx = pd.to_datetime(out.index)
        out.index = (idx.tz_localize(None) if idx.tz is None else idx.tz_convert(IST).tz_localize(None)).normalize()
        out = out[~out.index.duplicated(keep="last")].sort_index()
        return out[["open", "high", "low", "close", "volume"]].astype(float).dropna(subset=["close"])

    def get(self, name: str, fetch: Callable[[int], pd.DataFrame], days: int = 730) -> Tuple[Optional[pd.DataFrame], bool]:
        """Returns (bars, is_stale). `fetch(days)` is the live call (days = how far back to ask). Never raises."""
        now = self.clock()
        have = self.read(name)
        need = last_settled_session(now)
        if have is not None and have.index[-1].date() >= need:
            self.stale.pop(name, None)
            return have, False
        import time as _t
        if name in self._failed_at and self._failed_at[name] + self.retry_after_s > _t.monotonic():          # recently failed: do not hammer a rate-limited feed
            return have, have is not None
        gap = days if have is None else max(5, (need - have.index[-1].date()).days + 5)
        try:
            new = self._norm(fetch(gap))
            if new.empty:
                raise RuntimeError("feed returned no bars")
            if have is None:
                df = new
            else:                                              # APPEND ONLY: never rewrite stored history (a different price basis would create a seam)
                tail = new[new.index > have.index[-1]]
                if tail.empty:
                    raise RuntimeError("feed returned no bars newer than the stored ones")
                df = pd.concat([have, tail])
            self._write(name, df)
            self.stale.pop(name, None)
            return df, False
        except Exception as e:
            self._failed_at[name] = _t.monotonic()
            self.stale[name] = f"{type(e).__name__}: {str(e)[:100]}"
            log.warning("daily fetch failed for %s: %s", name, e)
            return have, have is not None
