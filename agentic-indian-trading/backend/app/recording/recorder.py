"""Phase B: own data recorder. Groww only serves ~3 months of intraday history, so history has to be recorded by us, every day.

What is recorded (append-only, gzip CSV parts, written atomically; nothing is ever edited in place):
  chain/date=D/<UNDERLYING>_<EXPIRY>_<HHMMSS>.csv.gz  one part per flush: every snapshot taken since the last flush
  bars/date=D/<SYMBOL>_<HHMMSS>.csv.gz                1-minute bars (new bars only, de-duplicated by timestamp)
  master/D.csv.gz                                     the F&O instrument master AS IT WAS that day (lot sizes, expiries, freeze
                                                      limits) = the point-in-time expiry calendar / universe for later backtests
Every row carries the capture time `cap_ts` (when WE saw it) - backtests must only use data with cap_ts <= decision time.
Crossed/zero quotes are KEPT and flagged, never silently dropped: the quality report counts them so a bad day is visible, not hidden.
The recorder never raises into its caller, never places orders, and holds no broker write capability.
"""
from __future__ import annotations

import gzip
import io
import logging
import os
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional
from zoneinfo import ZoneInfo

import pandas as pd

from ..state_store import atomic_write_bytes

IST = ZoneInfo("Asia/Kolkata")
log = logging.getLogger("recorder")
OPEN, CLOSE = dtime(9, 15), dtime(15, 30)
CHAIN_COLS = ["cap_ts", "underlying", "expiry", "spot", "symbol", "kind", "strike", "ltp", "bid", "ask", "oi", "oi_change", "volume",
              "iv", "delta", "gamma", "theta", "vega", "flag"]


class Store:
    def __init__(self, root: Path):
        self.root = Path(root)

    def write(self, kind: str, day: date, name: str, df: pd.DataFrame) -> Path:
        p = self.root / kind / f"date={day.isoformat()}" / f"{name}.csv.gz"
        buf = io.BytesIO()
        with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as z:
            z.write(df.to_csv(index=False).encode())
        atomic_write_bytes(p, buf.getvalue())
        return p

    def read(self, kind: str, day: date, prefix: str = "") -> pd.DataFrame:
        d = self.root / kind / f"date={day.isoformat()}"
        parts = sorted(d.glob(f"{prefix}*.csv.gz")) if d.exists() else []
        frames = [pd.read_csv(p) for p in parts]
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()

    def write_master(self, day: date, df: pd.DataFrame) -> Optional[Path]:
        p = self.root / "master" / f"{day.isoformat()}.csv.gz"
        if p.exists():
            return None                                   # first capture of the day wins; history is never rewritten
        buf = io.BytesIO()
        with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as z:
            z.write(df.to_csv(index=False).encode())
        atomic_write_bytes(p, buf.getvalue())
        return p


def flag_row(r: Dict[str, Any]) -> str:
    f = []
    if r["bid"] > 0 and r["ask"] > 0 and r["ask"] < r["bid"]:
        f.append("crossed")
    if r["bid"] <= 0 or r["ask"] <= 0:
        f.append("noquote")
    if r["ltp"] <= 0:
        f.append("noltp")
    if r["iv"] <= 0:
        f.append("noiv")
    return "|".join(f)


@dataclass
class ChainRecorder:
    store: Store
    get_chain: Callable[[str, str], Any]               # (underlying, expiry iso) -> fno.Chain
    get_expiries: Callable[[str], List[date]]          # underlying -> sorted future expiries
    underlyings: List[str] = field(default_factory=lambda: ["NIFTY", "BANKNIFTY"])
    n_expiries: int = 2
    interval_s: int = 60
    flush_every_s: int = 300
    _buf: Dict[tuple, List[Dict[str, Any]]] = field(default_factory=dict)
    _last_snap: Optional[datetime] = None
    _last_flush: Optional[datetime] = None
    stats: Dict[str, Any] = field(default_factory=lambda: {"snapshots": 0, "errors": 0, "rows": 0, "last_error": None, "last_ok": None})

    @staticmethod
    def in_session(now: datetime) -> bool:
        n = now.astimezone(IST)
        return n.weekday() < 5 and OPEN <= n.time() <= CLOSE

    def snapshot(self, now: datetime) -> int:
        n_rows = 0
        for u in self.underlyings:
            try:
                exps = self.get_expiries(u)[: self.n_expiries]
            except Exception as e:
                self._err(f"expiries {u}: {e}"); continue
            for e in exps:
                try:
                    ch = self.get_chain(u, e.isoformat())
                except Exception as ex:
                    self._err(f"chain {u} {e}: {ex}"); continue
                rows = []
                for c in ch.contracts:
                    r = dict(cap_ts=now.astimezone(IST).isoformat(timespec="seconds"), underlying=u, expiry=e.isoformat(), spot=ch.spot,
                             symbol=c.symbol, kind=c.kind, strike=c.strike, ltp=c.ltp, bid=c.bid, ask=c.ask, oi=c.oi, oi_change=c.oi_change,
                             volume=c.volume, iv=c.iv, delta=c.delta, gamma=c.gamma, theta=c.theta, vega=c.vega)
                    r["flag"] = flag_row(r)
                    rows.append(r)
                self._buf.setdefault((u, e.isoformat()), []).extend(rows)
                n_rows += len(rows)
        if n_rows:
            self.stats["snapshots"] += 1; self.stats["rows"] += n_rows
            self.stats["last_ok"] = now.astimezone(IST).isoformat(timespec="seconds")
        return n_rows

    def flush(self, now: datetime) -> List[Path]:
        out = []
        for (u, e), rows in list(self._buf.items()):
            if not rows:
                continue
            try:
                out.append(self.store.write("chain", now.astimezone(IST).date(), f"{u}_{e}_{now.astimezone(IST):%H%M%S}",
                                            pd.DataFrame(rows, columns=CHAIN_COLS)))
                self._buf[(u, e)] = []
            except Exception as ex:                      # keep the buffer; try again next flush
                self._err(f"flush {u} {e}: {ex}")
        self._last_flush = now
        return out

    def tick(self, now: datetime, force: bool = False) -> None:
        """Call about once a second/minute. Snapshots on the interval inside the session; flushes on its interval and at the close."""
        try:
            if force or (self.in_session(now) and (self._last_snap is None or (now - self._last_snap).total_seconds() >= self.interval_s)):
                self._last_snap = now
                self.snapshot(now)
            end_of_day = now.astimezone(IST).time() >= CLOSE
            if any(self._buf.values()) and (self._last_flush is None or (now - self._last_flush).total_seconds() >= self.flush_every_s
                                            or end_of_day or force):
                self.flush(now)
        except Exception as e:                           # the recorder must never take its host down
            self._err(f"tick: {e}")

    def _err(self, msg: str) -> None:
        self.stats["errors"] += 1; self.stats["last_error"] = msg[:200]
        log.warning("recorder: %s", msg)


@dataclass
class BarRecorder:
    store: Store
    get_bars: Callable[[str], pd.DataFrame]            # symbol -> 1m OHLCV frame indexed by timestamp
    symbols: List[str]
    _seen: Dict[str, pd.Timestamp] = field(default_factory=dict)
    errors: int = 0

    def record(self, now: datetime) -> int:
        n = 0
        for s in self.symbols:
            try:
                df = self.get_bars(s)
                if df is None or df.empty:
                    continue
                last = self._seen.get(s)
                new = df[df.index > last] if last is not None else df
                new = new.iloc[:-1] if len(new) else new           # the newest bar may still be forming: record it next time
                if new.empty:
                    continue
                out = new.reset_index().rename(columns={new.index.name or "index": "ts"})
                out.insert(0, "cap_ts", now.astimezone(IST).isoformat(timespec="seconds"))
                self.store.write("bars", now.astimezone(IST).date(), f"{s.replace(' ', '_')}_{now.astimezone(IST):%H%M%S}", out)
                self._seen[s] = new.index[-1]
                n += len(new)
            except Exception as e:
                self.errors += 1; log.warning("bar recorder %s: %s", s, e)
        return n


def record_master(store: Store, master_df: pd.DataFrame, day: Optional[date] = None) -> bool:
    d = day or datetime.now(IST).date()
    return store.write_master(d, master_df[master_df["segment"] == "FNO"]) is not None


def quality_report(store: Store, day: date, interval_s: int = 60, underlyings: Iterable[str] = ("NIFTY", "BANKNIFTY")) -> Dict[str, Any]:
    """Is today's recording good enough to backtest on? Counts snapshots vs expected, the longest gap, bad quotes, spot jumps."""
    df = store.read("chain", day)
    rep: Dict[str, Any] = {"date": day.isoformat(), "rows": int(len(df)), "series": {}, "ok": False}
    if df.empty:
        rep["problem"] = "no chain data recorded"
        return rep
    df["cap_ts"] = pd.to_datetime(df["cap_ts"])
    expected = int((datetime.combine(day, CLOSE) - datetime.combine(day, OPEN)).total_seconds() // interval_s)
    ok = True
    for (u, e), g in df.groupby(["underlying", "expiry"]):
        ts = sorted(g["cap_ts"].unique())
        gaps = [(b - a).total_seconds() for a, b in zip(ts, ts[1:])]
        spots = g.groupby("cap_ts")["spot"].first()
        jump = float(spots.pct_change().abs().max()) if len(spots) > 1 else 0.0
        bad = g["flag"].fillna("")
        s = {"snapshots": len(ts), "expected": expected, "coverage": round(len(ts) / expected, 3) if expected else 0.0,
             "max_gap_s": max(gaps) if gaps else None, "crossed_pct": round((bad.str.contains("crossed")).mean() * 100, 2),
             "noquote_pct": round((bad.str.contains("noquote")).mean() * 100, 2), "noiv_pct": round((bad.str.contains("noiv")).mean() * 100, 2),
             "max_spot_jump_pct": round(jump * 100, 2)}
        s["ok"] = s["coverage"] >= 0.85 and (s["max_gap_s"] or 0) <= 10 * interval_s and s["max_spot_jump_pct"] < 2.0 and s["crossed_pct"] < 2.0
        rep["series"][f"{u}_{e}"] = s
        ok &= s["ok"]
    rep["ok"] = bool(ok)
    return rep


def load_chain(store: Store, start: date, end: date) -> pd.DataFrame:
    """Point-in-time reader for backtests: rows ordered by capture time; callers filter cap_ts <= decision time."""
    frames, d = [], start
    while d <= end:
        x = store.read("chain", d)
        if not x.empty:
            frames.append(x)
        d += timedelta(days=1)
    if not frames:
        return pd.DataFrame(columns=CHAIN_COLS)
    out = pd.concat(frames, ignore_index=True)
    out["cap_ts"] = pd.to_datetime(out["cap_ts"])
    return out.sort_values(["cap_ts", "underlying", "expiry", "strike", "kind"]).reset_index(drop=True)
