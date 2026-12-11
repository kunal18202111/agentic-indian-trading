"""Step 3 (data): equity recorder. Groww serves only ~3 months of intraday history, so every session's 1-minute bars and bid/ask quotes
for the universe are stored by us (append-only gzip parts via recording.recorder.Store; every row has `cap_ts` = when WE saw it).
Quotes matter more than bars: backtests that fill at the touch need the spread that actually existed. Bad quotes are KEPT and flagged.
Read-only: market-data calls only; never raises into its host; never places orders."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pandas as pd

from ..state_store import atomic_write_json
from .recorder import CLOSE, IST, OPEN, BarRecorder, Store

log = logging.getLogger("eqrecorder")
QUOTE_COLS = ["cap_ts", "symbol", "ltp", "bid", "ask", "volume", "quote_ts", "flag"]


def load_universe(path: Path) -> List[str]:
    out = []
    for line in Path(path).read_text().splitlines():
        s = line.split("#")[0].strip().upper()
        if s:
            out.append(s)
    return list(dict.fromkeys(out))


def flag_quote(q: Any, cap: datetime, max_age_s: float = 120.0) -> str:
    f = []
    bid, ask, ltp = (q.bid or 0.0), (q.ask or 0.0), (q.ltp or 0.0)
    if ltp <= 0: f.append("noltp")
    if bid <= 0 or ask <= 0: f.append("noquote")
    elif ask < bid: f.append("crossed")
    try:
        if (cap - q.ts).total_seconds() > max_age_s: f.append("stale")
    except Exception:
        f.append("nots")
    return "|".join(f)


@dataclass
class EquityRecorder:
    store: Store
    get_quotes: Callable[[List[str]], Dict[str, Any]]      # symbols -> {symbol: Quote}
    get_bars: Callable[[str], pd.DataFrame]                # symbol -> 1m OHLCV
    symbols: List[str]
    quote_every_s: int = 30
    bar_every_s: int = 60
    flush_every_s: int = 300
    batch: int = 50
    _qbuf: List[Dict[str, Any]] = field(default_factory=list)
    _last_q: Optional[datetime] = None
    _last_b: Optional[datetime] = None
    _last_flush: Optional[datetime] = None
    stats: Dict[str, Any] = field(default_factory=lambda: {"quote_rows": 0, "bar_rows": 0, "errors": 0, "last_error": None})

    def __post_init__(self):
        self.bars = BarRecorder(self.store, self.get_bars, self.symbols)

    @staticmethod
    def in_session(now: datetime) -> bool:
        n = now.astimezone(IST)
        return n.weekday() < 5 and OPEN <= n.time() <= CLOSE

    def record_quotes(self, now: datetime) -> int:
        cap = now.astimezone(IST); n = 0
        for i in range(0, len(self.symbols), self.batch):
            chunk = self.symbols[i:i + self.batch]
            try:
                qs = self.get_quotes(chunk)
            except Exception as e:
                self._err(f"quotes {chunk[0]}..: {e}"); continue
            for s in chunk:
                q = qs.get(s)
                if q is None:
                    continue
                self._qbuf.append({"cap_ts": cap.isoformat(timespec="seconds"), "symbol": s, "ltp": q.ltp, "bid": q.bid, "ask": q.ask,
                                   "volume": q.volume, "quote_ts": q.ts.astimezone(IST).isoformat(timespec="seconds") if q.ts else None,
                                   "flag": flag_quote(q, cap)})
                n += 1
        self.stats["quote_rows"] += n
        return n

    def flush(self, now: datetime) -> Optional[Path]:
        self._last_flush = now
        if not self._qbuf:
            return None
        try:
            p = self.store.write("quotes", now.astimezone(IST).date(), f"eq_{now.astimezone(IST):%H%M%S}", pd.DataFrame(self._qbuf, columns=QUOTE_COLS))
            self._qbuf = []
            return p
        except Exception as e:
            self._err(f"flush: {e}"); return None

    def tick(self, now: datetime, force: bool = False) -> None:
        try:
            if force or (self.in_session(now) and (self._last_q is None or (now - self._last_q).total_seconds() >= self.quote_every_s)):
                self._last_q = now; self.record_quotes(now)
            if force or (self.in_session(now) and (self._last_b is None or (now - self._last_b).total_seconds() >= self.bar_every_s)):
                self._last_b = now; self.stats["bar_rows"] += self.bars.record(now); self.stats["errors"] += 0
            eod = now.astimezone(IST).time() >= CLOSE
            if self._qbuf and (force or eod or self._last_flush is None or (now - self._last_flush).total_seconds() >= self.flush_every_s):
                self.flush(now)
        except Exception as e:
            self._err(f"tick: {e}")

    def heartbeat(self, path: Path, now: datetime) -> None:
        """Liveness + progress for the external watchdog. `progress_at` only moves when new quote rows were actually captured."""
        try:
            n = now.astimezone(IST)
            if self.stats["quote_rows"] != getattr(self, "_hb_rows", -1):
                self._hb_rows, self._progress_at = self.stats["quote_rows"], n.isoformat(timespec="seconds")
            atomic_write_json(path, {"at": n.isoformat(timespec="seconds"), "in_session": self.in_session(now), "quote_rows": self.stats["quote_rows"],
                                     "bar_rows": self.stats["bar_rows"], "errors": self.stats["errors"], "last_error": self.stats["last_error"],
                                     "progress_at": getattr(self, "_progress_at", None), "symbols": len(self.symbols)})
        except Exception as e:
            log.warning("heartbeat: %s", e)

    def _err(self, msg: str) -> None:
        self.stats["errors"] += 1; self.stats["last_error"] = msg[:200]
        log.warning("eqrecorder: %s", msg)


def equity_quality_report(store: Store, day: date, symbols: List[str], quote_every_s: int = 30) -> Dict[str, Any]:
    """Is the day usable? Bars per symbol vs 375 expected 1m bars; quote coverage vs expected snapshots; crossed / missing-side / stale shares."""
    rep: Dict[str, Any] = {"date": day.isoformat(), "symbols": len(symbols), "ok": False}
    bars, q = store.read("bars", day), store.read("quotes", day)
    if bars.empty and q.empty:
        rep["problem"] = "nothing recorded"; return rep
    exp_bars = int((datetime.combine(day, CLOSE) - datetime.combine(day, OPEN)).total_seconds() // 60)
    if not bars.empty:
        bars = bars.drop_duplicates(["ts"] + (["symbol"] if "symbol" in bars.columns else []))
        per = {}
        for s in symbols:
            sub = store.read("bars", day, prefix=s.replace(" ", "_") + "_")
            per[s] = int(sub["ts"].nunique()) if not sub.empty else 0
        have = [s for s, n in per.items() if n >= 0.8 * exp_bars]
        rep["bars"] = {"expected_per_symbol": exp_bars, "symbols_80pct": len(have), "missing": [s for s, n in per.items() if n == 0][:20],
                       "median_bars": int(pd.Series(list(per.values())).median())}
    exp_snaps = int((datetime.combine(day, CLOSE) - datetime.combine(day, OPEN)).total_seconds() // quote_every_s)
    if not q.empty:
        q["cap_ts"] = pd.to_datetime(q["cap_ts"]); snaps = q["cap_ts"].nunique()
        ts = sorted(q["cap_ts"].unique()); gaps = pd.Series(ts).diff().dt.total_seconds().dropna()
        fl = q["flag"].fillna("")
        rep["quotes"] = {"rows": int(len(q)), "snapshots": int(snaps), "coverage": round(snaps / exp_snaps, 3), "max_gap_s": float(gaps.max()) if len(gaps) else 0.0,
                         "crossed_pct": round(fl.str.contains("crossed").mean() * 100, 2), "noquote_pct": round(fl.str.contains("noquote").mean() * 100, 2),
                         "stale_pct": round(fl.str.contains("stale").mean() * 100, 2)}
    b, qq = rep.get("bars"), rep.get("quotes")
    rep["ok"] = bool(b and qq and b["symbols_80pct"] >= 0.9 * len(symbols) and qq["coverage"] >= 0.85 and qq["crossed_pct"] < 2 and qq["noquote_pct"] < 20 and qq["stale_pct"] < 10)
    return rep


def load_quotes(store: Store, start: date, end: date) -> pd.DataFrame:
    frames, d = [], start
    while d <= end:
        x = store.read("quotes", d)
        if not x.empty:
            frames.append(x)
        d += timedelta(days=1)
    if not frames:
        return pd.DataFrame(columns=QUOTE_COLS)
    out = pd.concat(frames, ignore_index=True); out["cap_ts"] = pd.to_datetime(out["cap_ts"])
    return out.sort_values(["cap_ts", "symbol"]).reset_index(drop=True)
