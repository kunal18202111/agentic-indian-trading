"""PAPER-ONLY index options module (NIFTY / BANKNIFTY), long ATM calls or puts.
IMPORTANT: no real option quotes are available here, so premiums are MODEL PRICED (Black-Scholes from the index level and India VIX)
plus an assumed bid-ask spread and charges. This tests the decision flow, not real fills. It never places a real order.
Flow: analyse the index on 5m/10m/15m -> direction must hold for N consecutive 5-min cycles (observation) -> buy ATM CE (bullish)
or PE (bearish) -> reprice every minute -> exit on premium stop / target / time (15:10). Lot sizes and expiry rules change over
time: they are CONFIG, verify them with NSE before trusting any number."""
from __future__ import annotations

import json
import math
import threading
from dataclasses import dataclass, field, asdict
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from zoneinfo import ZoneInfo

import pandas as pd

from ..agents import confirm
from ..state_store import atomic_write_json, read_json
from ..strategies import indicators as ind

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parents[3]
STATE = ROOT / "data" / "options_paper.json"
_lock = threading.Lock()

# name -> index name, lot size, strike step, expiry weekday (0=Mon), weekly?, IV multiplier vs India VIX
SPECS = {"NIFTY": {"index": "NIFTY 50", "lot": 65, "step": 50, "expiry_weekday": 1, "weekly": True, "iv_mult": 1.0},
         "BANKNIFTY": {"index": "BANK NIFTY", "lot": 30, "step": 100, "expiry_weekday": 1, "weekly": False, "iv_mult": 1.15}}
RISK_FREE = 0.065
DEFAULTS = {"enabled_indices": ["NIFTY", "BANKNIFTY"], "observe_cycles": 3, "stop_pct": 25.0, "target_pct": 50.0,
            "max_loss_rs": 3500.0, "max_trades_per_day": 2, "daily_loss_rs": 3500.0,
            "entry_after": "09:45", "entry_before": "14:00", "square_off": "15:10", "half_spread_pct": 0.6, "min_half_spread": 0.30}


def _cdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs_price(kind: str, spot: float, strike: float, t_years: float, sigma: float, r: float = RISK_FREE) -> float:
    if t_years <= 0 or sigma <= 0:
        return max(0.0, (spot - strike) if kind == "CE" else (strike - spot))
    d1 = (math.log(spot / strike) + (r + sigma * sigma / 2) * t_years) / (sigma * math.sqrt(t_years))
    d2 = d1 - sigma * math.sqrt(t_years)
    if kind == "CE":
        return spot * _cdf(d1) - strike * math.exp(-r * t_years) * _cdf(d2)
    return strike * math.exp(-r * t_years) * _cdf(-d2) - spot * _cdf(-d1)


def next_expiry(d: date, weekday: int, weekly: bool) -> date:
    """Weekly: next `weekday` on/after d. Monthly: last `weekday` of this month (or next month if already passed)."""
    if weekly:
        return d + timedelta(days=(weekday - d.weekday()) % 7)
    for add in (0, 1):
        y, m = d.year + (d.month + add - 1) // 12, (d.month + add - 1) % 12 + 1
        last = date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)
        e = last - timedelta(days=(last.weekday() - weekday) % 7)
        if e >= d:
            return e
    return d


def t_years(now: datetime, expiry: date) -> float:
    close = datetime.combine(expiry, time(15, 30), tzinfo=IST)
    return max((close - now).total_seconds(), 0) / (365 * 24 * 3600)


def charges(premium: float, qty: int, side: str) -> float:
    turn = premium * qty
    brokerage = 20.0
    txn = turn * 0.0003503
    gst = 0.18 * (brokerage + txn)
    stt = turn * 0.001 if side == "SELL" else 0.0          # STT on option premium, sell side (verify current rate)
    stamp = turn * 0.00003 if side == "BUY" else 0.0
    return round(brokerage + txn + gst + stt + stamp + turn * 1e-6, 2)


def direction(df5: pd.DataFrame) -> Dict[str, Any]:
    """UP if 15m+10m bullish and 5m breaks its prior 30-min high; DOWN for the mirror image; else None. Includes written lines."""
    up = confirm.mtf_report(df5)
    if up["passed"]:
        return {"dir": "UP", "lines": up["lines"]}
    lines, fails = [], []
    for m in (15, 10):
        d = confirm.resample_complete(df5, m)
        if len(d) < 25:
            fails.append(f"{m}m not enough bars"); continue
        c = d["close"]; e9, e20 = ind.ema(c, 9).iloc[-1], ind.ema(c, 20).iloc[-1]; v = ind.session_vwap(d).iloc[-1]
        ok = c.iloc[-1] < e20 and e9 < e20 and pd.notna(v) and c.iloc[-1] < v
        lines.append(f"{m}m: {'bearish (close<EMA20, EMA9<EMA20, below VWAP)' if ok else 'NOT bearish'}")
        if not ok: fails.append(m)
    low = float(df5["low"].iloc[-7:-1].min()) if len(df5) >= 8 else float("nan")
    brk = bool(pd.notna(low) and float(df5["close"].iloc[-1]) <= low)
    lines.append(f"5m: {'breaking down through' if brk else 'NOT breaking'} the prior 30-min low {low:.2f}")
    if not fails and brk:
        return {"dir": "DOWN", "lines": lines}
    return {"dir": None, "lines": up["lines"][:2] + [f"no consistent direction: bullish fails = {'; '.join(up['fails'])[:140]}"]}


@dataclass
class OptPos:
    index: str; kind: str; strike: float; expiry: str; lot: int; lots: int
    entry_premium: float; entry_ts: str; entry_spot: float; entry_charges: float
    stop: float; target: float; reason: str; last_premium: float = 0.0


class OptionsPaper:
    def __init__(self, vix_fn: Callable[[], float], bars_fn: Callable[[str], pd.DataFrame], spot_fn: Callable[[str], float], cfg: Optional[dict] = None,
                 store: Any = None):
        self.store = store                      # a DbJsonStore (SQLite) in the app; None falls back to an atomically written JSON file
        self.vix_fn, self.bars_fn, self.spot_fn = vix_fn, bars_fn, spot_fn
        self._cfg_src = cfg                      # None, a dict of overrides, or a callable returning the live settings (TradingConfig.options_view)
        self.desk_gate: Optional[Callable[[str, str], tuple]] = None      # (index, "UP"/"DOWN") -> (ok, why)
        self.watch: Dict[str, Dict[str, Any]] = {}
        self.last_boundary: Optional[datetime] = None
        self.log: List[str] = []
        self.state = self._load()

    @property
    def cfg(self) -> Dict[str, Any]:
        src = self._cfg_src() if callable(self._cfg_src) else (self._cfg_src or {})
        return {**DEFAULTS, **src}

    # ---- persistence
    EMPTY = {"positions": [], "trades": [], "day": {"date": None, "trades": 0, "pnl": 0.0}}

    def _load(self) -> Dict[str, Any]:
        if self.store is not None:
            v = self.store.load(None)
        else:
            v = read_json(STATE)
        return v if isinstance(v, dict) and "positions" in v else json.loads(json.dumps(self.EMPTY))

    def _save(self) -> None:
        if self.store is not None:
            self.store.save(self.state)
        else:
            atomic_write_json(STATE, self.state)

    def _note(self, msg: str) -> None:
        self.log = ([f"{datetime.now(IST).strftime('%H:%M:%S')} {msg}"] + self.log)[:40]

    # ---- pricing
    def premium(self, p_index: str, kind: str, strike: float, expiry: date, spot: float, now: datetime, vix: float) -> float:
        sp = SPECS[p_index]
        return bs_price(kind, spot, strike, t_years(now, expiry), vix / 100 * sp["iv_mult"])

    def _fill(self, mid: float, side: str) -> float:
        hs = max(self.cfg["min_half_spread"], mid * self.cfg["half_spread_pct"] / 100)
        return round(mid + hs if side == "BUY" else max(mid - hs, 0.05), 2)

    # ---- main loop (called about once a minute)
    def tick(self, now: datetime) -> None:
        with _lock:
            d = self.state["day"]
            if d["date"] != now.date().isoformat():
                self.state["day"] = {"date": now.date().isoformat(), "trades": 0, "pnl": 0.0}
            self._manage(now)
            boundary = now.replace(minute=now.minute - now.minute % 5, second=0, microsecond=0)
            if boundary != self.last_boundary and (now - boundary).total_seconds() >= 15:
                self.last_boundary = boundary
                self._scan(now)
            self._save()

    def _manage(self, now: datetime) -> None:
        if not self.state["positions"]:
            return
        vix = self.vix_fn()
        keep = []
        for pd_ in self.state["positions"]:
            p = OptPos(**pd_)
            spot = self.spot_fn(p.index)
            mid = self.premium(p.index, p.kind, p.strike, date.fromisoformat(p.expiry), spot, now, vix)
            p.last_premium = round(mid, 2)
            bid = self._fill(mid, "SELL")
            why = None
            if now.time() >= time.fromisoformat(self.cfg["square_off"]): why = "square-off 15:10"
            elif bid <= p.stop: why = f"stop (premium {bid} <= {p.stop})"
            elif bid >= p.target: why = f"target (premium {bid} >= {p.target})"
            if why:
                self._close(p, bid, spot, now, why)
            else:
                keep.append(asdict(p))
        self.state["positions"] = keep

    def flatten(self, now: datetime, why: str = "owner close (chat)") -> int:
        """Close every open paper option position at the current model bid."""
        n, vix = 0, self.vix_fn()
        for pd_ in list(self.state["positions"]):
            p = OptPos(**pd_)
            spot = self.spot_fn(p.index)
            mid = self.premium(p.index, p.kind, p.strike, date.fromisoformat(p.expiry), spot, now, vix)
            self._close(p, self._fill(mid, "SELL"), spot, now, why)
            n += 1
        self.state["positions"] = []
        self._save()
        return n

    def _close(self, p: OptPos, exit_px: float, spot: float, now: datetime, why: str) -> None:
        qty = p.lot * p.lots
        ch = p.entry_charges + charges(exit_px, qty, "SELL")
        net = (exit_px - p.entry_premium) * qty - ch
        self.state["trades"].append({**asdict(p), "exit_premium": exit_px, "exit_ts": now.isoformat(), "exit_spot": round(spot, 2),
                                     "exit_reason": why, "charges": round(ch, 2), "net_pnl": round(net, 2)})
        self.state["day"]["pnl"] = round(self.state["day"]["pnl"] + net, 2)
        self._note(f"EXIT {p.index} {p.strike:.0f}{p.kind}: {why}, net Rs {net:.0f}")

    def _scan(self, now: datetime) -> None:
        t = now.time()
        if not (time.fromisoformat(self.cfg["entry_after"]) <= t < time.fromisoformat(self.cfg["entry_before"])):
            self._note(f"outside the entry window {self.cfg['entry_after']}-{self.cfg['entry_before']}; observing only")
        for name in self.cfg["enabled_indices"]:
            try:
                df = self.bars_fn(name)
                res = direction(df)
            except Exception as e:
                self._note(f"{name}: analysis failed ({type(e).__name__})"); continue
            w = self.watch.get(name, {"dir": None, "count": 0})
            w = {"dir": res["dir"], "count": (w["count"] + 1 if res["dir"] and res["dir"] == w["dir"] else (1 if res["dir"] else 0)),
                 "lines": res["lines"], "as_of": now.isoformat()}
            self.watch[name] = w
            if not res["dir"]:
                continue
            if w["count"] < self.cfg["observe_cycles"]:
                self._note(f"{name}: {res['dir']} building, observed {w['count']}/{self.cfg['observe_cycles']} cycles"); continue
            self._maybe_enter(name, res, now)

    def _maybe_enter(self, name: str, res: Dict[str, Any], now: datetime) -> None:
        c, d = self.cfg, self.state["day"]
        if not (time.fromisoformat(c["entry_after"]) <= now.time() < time.fromisoformat(c["entry_before"])): return
        if any(p["index"] == name for p in self.state["positions"]) or len(self.state["positions"]) >= 1: return
        if self.desk_gate:
            ok, why = self.desk_gate(name, res["dir"])
            if not ok:
                self._note(f"{name} {res['dir']}: blocked by the desk ({why})"); return
        if d["trades"] >= c["max_trades_per_day"]: self._note("daily trade limit reached"); return
        if d["pnl"] <= -c["daily_loss_rs"]: self._note("daily loss limit reached: no new options trades"); return
        sp = SPECS[name]; spot = self.spot_fn(name); vix = self.vix_fn()
        kind = "CE" if res["dir"] == "UP" else "PE"
        strike = round(spot / sp["step"]) * sp["step"]
        exp = next_expiry(now.date(), sp["expiry_weekday"], sp["weekly"])
        mid = self.premium(name, kind, strike, exp, spot, now, vix)
        fill = self._fill(mid, "BUY")
        loss_per_lot = (fill - fill * (1 - c["stop_pct"] / 100)) * sp["lot"]
        if loss_per_lot > c["max_loss_rs"]:
            self._note(f"{name} {strike:.0f}{kind}: skipped, one lot risks Rs {loss_per_lot:.0f} at the stop, above the Rs {c['max_loss_rs']:.0f} limit"); return
        pos = OptPos(name, kind, strike, exp.isoformat(), sp["lot"], 1, fill, now.isoformat(), round(spot, 2), charges(fill, sp["lot"], "BUY"),
                     round(fill * (1 - c["stop_pct"] / 100), 2), round(fill * (1 + c["target_pct"] / 100), 2),
                     f"{res['dir']} confirmed on 5m/10m/15m and held {self.watch.get(name, {}).get('count', 0)} cycles | " + " | ".join(res["lines"]) +
                     f" | VIX {vix:.1f}, model premium {mid:.2f} (MODEL PRICED)", last_premium=round(mid, 2))
        self.state["positions"].append(asdict(pos)); d["trades"] += 1
        self._note(f"ENTER {name} {strike:.0f}{kind} @ {fill} (model), stop {pos.stop}, target {pos.target}")

    def manual_entry(self, name: str, kind: str, strike: Optional[float], note: str, now: datetime) -> Dict[str, Any]:
        """Owner-requested paper entry that skips the 3-scan direction wait (it keeps the position, trade-count, loss and
        per-trade risk limits). Tagged MANUAL so it is never mistaken for a system signal."""
        with _lock:
            c, d = self.cfg, self.state["day"]
            if d["date"] != now.date().isoformat():
                d.update({"date": now.date().isoformat(), "trades": 0, "pnl": 0.0})
            if name not in SPECS or kind not in ("CE", "PE"):
                return {"ok": False, "why": "index must be NIFTY/BANKNIFTY and kind CE/PE"}
            if self.state["positions"]: return {"ok": False, "why": "an options position is already open"}
            if d["trades"] >= c["max_trades_per_day"]: return {"ok": False, "why": "daily trade limit reached"}
            if d["pnl"] <= -c["daily_loss_rs"]: return {"ok": False, "why": "daily loss limit reached"}
            if not (time.fromisoformat(c["entry_after"]) <= now.time() < time.fromisoformat(c["entry_before"])):
                return {"ok": False, "why": "outside the options entry window"}
            sp = SPECS[name]; spot = self.spot_fn(name); vix = self.vix_fn()
            k = float(strike) if strike else round(spot / sp["step"]) * sp["step"]
            exp = next_expiry(now.date(), sp["expiry_weekday"], sp["weekly"])
            mid = self.premium(name, kind, k, exp, spot, now, vix)
            fill = self._fill(mid, "BUY")
            loss = fill * c["stop_pct"] / 100 * sp["lot"]
            if loss > c["max_loss_rs"]:
                return {"ok": False, "why": f"one lot risks Rs {loss:.0f} at the stop, above the Rs {c['max_loss_rs']:.0f} limit"}
            pos = OptPos(name, kind, k, exp.isoformat(), sp["lot"], 1, fill, now.isoformat(), round(spot, 2), charges(fill, sp["lot"], "BUY"),
                         round(fill * (1 - c["stop_pct"] / 100), 2), round(fill * (1 + c["target_pct"] / 100), 2),
                         f"MANUAL (owner-requested, skips the 3-scan wait): {note} | VIX {vix:.1f}, model premium {mid:.2f} (MODEL PRICED)",
                         last_premium=round(mid, 2))
            self.state["positions"].append(asdict(pos)); d["trades"] += 1
            self._note(f"MANUAL ENTER {name} {k:.0f}{kind} @ {fill} (model), stop {pos.stop}, target {pos.target}")
            self._save()
            return {"ok": True, "position": asdict(pos)}

    # ---- dashboard payload
    def snapshot(self) -> Dict[str, Any]:
        tr = self.state["trades"]
        net = sum(t["net_pnl"] for t in tr)
        w = [t for t in tr if t["net_pnl"] > 0]; l = [t for t in tr if t["net_pnl"] <= 0]
        return {"model_priced": True, "watch": self.watch, "positions": self.state["positions"], "trades": tr[-30:], "log": self.log[:20],
                "day": self.state["day"], "config": self.cfg,
                "stats": {"trades": len(tr), "net_pnl": round(net, 2), "win_rate": round(len(w) / len(tr) * 100, 1) if tr else 0,
                          "profit_factor": round(sum(t["net_pnl"] for t in w) / -sum(t["net_pnl"] for t in l), 2) if l and sum(t["net_pnl"] for t in l) < 0 else None},
                "disclaimer": "PAPER ONLY. Premiums are Black-Scholes MODEL prices from the index level and India VIX with an assumed spread, not real option quotes. Lot sizes and expiry rules are config: verify with NSE."}
