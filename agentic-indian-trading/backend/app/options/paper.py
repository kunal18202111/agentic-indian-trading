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
from . import analytics

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parents[3]
STATE = ROOT / "data" / "options_paper.json"
_lock = threading.Lock()

# name -> index name, lot size, strike step, expiry weekday (0=Mon), weekly?, IV multiplier vs India VIX
SPECS = {"NIFTY": {"index": "NIFTY 50", "lot": 65, "step": 50, "expiry_weekday": 1, "weekly": True, "iv_mult": 1.0},
         "BANKNIFTY": {"index": "BANK NIFTY", "lot": 30, "step": 100, "expiry_weekday": 1, "weekly": False, "iv_mult": 1.15}}
RISK_FREE = 0.065
DEFAULTS = {"enabled_indices": ["NIFTY", "BANKNIFTY"], "observe_cycles": 2, "stop_pct": 25.0, "target_pct": 50.0,
            "max_loss_rs": 3500.0, "max_trades_per_day": 6, "daily_loss_rs": 7000.0,
            "entry_after": "09:45", "entry_before": "14:00", "square_off": "15:10", "half_spread_pct": 0.6, "min_half_spread": 0.30,
            "capital_rs": 200000.0, "max_open": 2, "max_lots": 4, "max_margin_pct": 80.0, "margin_pct": 9.0,
            "sell_stop_pct": 30.0, "sell_target_pct": 50.0, "sell_vix_min": 18.0}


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
    side: str = "BUY"                                   # BUY = long option, SELL = short (written) option
    analysis: Dict[str, Any] = field(default_factory=dict)
    margin: float = 0.0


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
            exit_px = self._fill(mid, "SELL" if p.side == "BUY" else "BUY")      # long exits at the bid, short covers at the ask
            why = None
            if now.time() >= time.fromisoformat(self.cfg["square_off"]): why = "square-off 15:10"
            elif p.side == "BUY" and exit_px <= p.stop: why = f"stop (premium {exit_px} <= {p.stop})"
            elif p.side == "BUY" and exit_px >= p.target: why = f"target (premium {exit_px} >= {p.target})"
            elif p.side == "SELL" and exit_px >= p.stop: why = f"stop (short premium {exit_px} >= {p.stop})"
            elif p.side == "SELL" and exit_px <= p.target: why = f"target (short premium {exit_px} <= {p.target})"
            if why:
                self._close(p, exit_px, spot, now, why)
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
            self._close(p, self._fill(mid, "SELL" if p.side == "BUY" else "BUY"), spot, now, why)
            n += 1
        self.state["positions"] = []
        self._save()
        return n

    def _close(self, p: OptPos, exit_px: float, spot: float, now: datetime, why: str) -> None:
        qty = p.lot * p.lots
        ch = p.entry_charges + charges(exit_px, qty, "SELL" if p.side == "BUY" else "BUY")
        net = (exit_px - p.entry_premium) * qty * (1 if p.side == "BUY" else -1) - ch
        self.state["trades"].append({**{k: v for k, v in asdict(p).items() if k != "analysis"}, "exit_premium": exit_px, "exit_ts": now.isoformat(), "exit_spot": round(spot, 2),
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

    # ---- entry building (shared by the auto scan, manual orders and the what-if analysis)
    def open_margin(self) -> float:
        return sum(p.get("margin", 0.0) for p in self.state["positions"])

    def build(self, name: str, kind: str, strike: Optional[float], side: str, lots: Optional[int], now: datetime, reason: str) -> Dict[str, Any]:
        """Price the contract, size it by risk, check margin, and attach the analysis. Returns {ok, pos|why, analysis}. Does not mutate state."""
        c = self.cfg
        if name not in SPECS or kind not in ("CE", "PE") or side not in ("BUY", "SELL"):
            return {"ok": False, "why": "index must be NIFTY/BANKNIFTY, kind CE/PE, side BUY/SELL"}
        sp = SPECS[name]; spot = self.spot_fn(name); vix = self.vix_fn()
        k = float(strike) if strike else round(spot / sp["step"]) * sp["step"]
        exp = next_expiry(now.date(), sp["expiry_weekday"], sp["weekly"])
        mid = self.premium(name, kind, k, exp, spot, now, vix)
        fill = self._fill(mid, side)
        if fill < 1.0:
            return {"ok": False, "why": f"premium {fill} is too small to trade (far out of the money)"}
        if side == "BUY":
            stop, target = round(fill * (1 - c["stop_pct"] / 100), 2), round(fill * (1 + c["target_pct"] / 100), 2)
            loss_lot = (fill - stop) * sp["lot"]
        else:
            stop, target = round(fill * (1 + c["sell_stop_pct"] / 100), 2), round(fill * (1 - c["sell_target_pct"] / 100), 2)
            loss_lot = (stop - fill) * sp["lot"]
        if loss_lot > c["max_loss_rs"]:
            return {"ok": False, "why": f"one lot risks Rs {loss_lot:.0f} at the stop, above the Rs {c['max_loss_rs']:.0f} per-trade limit"}
        n = lots if lots else max(1, min(int(c["max_loss_rs"] // loss_lot), int(c["max_lots"])))
        if lots and lots * loss_lot > c["max_loss_rs"]:
            return {"ok": False, "why": f"{lots} lot(s) risk Rs {lots * loss_lot:.0f} at the stop, above the Rs {c['max_loss_rs']:.0f} per-trade limit"}
        if n > c["max_lots"]:
            return {"ok": False, "why": f"max {int(c['max_lots'])} lots per trade"}
        room = c["capital_rs"] * c["max_margin_pct"] / 100 - self.open_margin()
        per_lot = (fill * sp["lot"]) if side == "BUY" else c["margin_pct"] / 100 * spot * sp["lot"]
        if not lots and per_lot * n > room:                      # auto-size also respects the margin budget
            n = int(room // per_lot)
            if n < 1:
                return {"ok": False, "why": f"one lot needs about Rs {per_lot:,.0f} but only Rs {max(room, 0):,.0f} of the margin budget is free"}
        t_ = t_years(now, exp)
        an = analytics.analyze(kind=kind, side=side, spot=spot, strike=k, t=t_, iv=vix / 100 * sp["iv_mult"], entry=fill, lot=sp["lot"], lots=n,
                               stop=stop, target=target, spread_half=abs(fill - mid), margin_pct=c["margin_pct"])
        if self.open_margin() + an["margin"] > c["capital_rs"] * c["max_margin_pct"] / 100:
            return {"ok": False, "why": f"margin Rs {an['margin']:,.0f} would take total use above {c['max_margin_pct']:.0f}% of the Rs {c['capital_rs']:,.0f} capital",
                    "analysis": an}
        pos = OptPos(name, kind, k, exp.isoformat(), sp["lot"], n, fill, now.isoformat(), round(spot, 2), charges(fill, sp["lot"] * n, side),
                     stop, target, f"{reason} | VIX {vix:.1f}, model premium {mid:.2f} (MODEL PRICED)", last_premium=round(mid, 2),
                     side=side, analysis=an, margin=an["margin"])
        return {"ok": True, "pos": pos, "analysis": an}

    def analyze(self, name: str, kind: str, strike: Optional[float], side: str, lots: Optional[int], now: datetime) -> Dict[str, Any]:
        """What-if analysis for the dashboard 'Analyze' button. Places nothing."""
        with _lock:
            r = self.build(name, kind, strike, side, lots, now, "what-if")
        if r.get("pos") is not None:
            p = r.pop("pos")
            r["contract"] = {"index": p.index, "kind": p.kind, "strike": p.strike, "expiry": p.expiry, "side": p.side, "lots": p.lots, "lot": p.lot,
                             "entry_premium": p.entry_premium, "stop": p.stop, "target": p.target, "margin": p.margin}
        return r

    def _commit(self, pos: OptPos, now: datetime, tag: str) -> None:
        self.state["positions"].append(asdict(pos)); self.state["day"]["trades"] += 1
        self._note(f"{tag} {pos.side} {pos.index} {pos.strike:.0f}{pos.kind} x{pos.lots} @ {pos.entry_premium} (model), stop {pos.stop}, target {pos.target}")

    def _gates(self, name: str, now: datetime, manual: bool) -> Optional[str]:
        c, d = self.cfg, self.state["day"]
        if not (time.fromisoformat(c["entry_after"]) <= now.time() < time.fromisoformat(c["entry_before"])):
            return "outside the options entry window"
        if len(self.state["positions"]) >= c["max_open"]:
            return f"max open option positions ({int(c['max_open'])}) reached"
        if any(p["index"] == name for p in self.state["positions"]):
            return f"{name} already has an open option position"
        if d["trades"] >= c["max_trades_per_day"]:
            return "daily trade limit reached"
        if d["pnl"] <= -c["daily_loss_rs"]:
            return "daily loss limit reached"
        return None

    def _maybe_enter(self, name: str, res: Dict[str, Any], now: datetime) -> None:
        c = self.cfg
        why = self._gates(name, now, False)
        if why:
            if "already" not in why and "max open" not in why:
                self._note(f"{name} {res['dir']}: {why}")
            return
        if self.desk_gate:
            ok, why = self.desk_gate(name, res["dir"])
            if not ok:
                self._note(f"{name} {res['dir']}: blocked by the desk ({why})"); return
        vix = self.vix_fn()
        # cheap premium (low VIX): buy the option with the trend; rich premium (high VIX): sell the opposite option, collecting the decay
        sell = vix >= c["sell_vix_min"]
        if sell:
            kind, side = ("PE" if res["dir"] == "UP" else "CE"), "SELL"
        else:
            kind, side = ("CE" if res["dir"] == "UP" else "PE"), "BUY"
        reason = (f"{res['dir']} confirmed on 5m/10m/15m and held {self.watch.get(name, {}).get('count', 0)} cycles | " + " | ".join(res["lines"]) +
                  (f" | VIX {vix:.1f} >= {c['sell_vix_min']:.0f}: premium is rich, so SELL the {kind}" if sell else f" | VIX {vix:.1f}: premium is cheap enough to BUY"))
        r = self.build(name, kind, None, side, None, now, reason)
        if not r["ok"]:
            self._note(f"{name} {side} {kind}: skipped, {r['why']}"); return
        self._commit(r["pos"], now, "ENTER")

    def manual_entry(self, name: str, kind: str, strike: Optional[float], note: str, now: datetime,
                     side: str = "BUY", lots: Optional[int] = None) -> Dict[str, Any]:
        """Owner-requested paper entry that skips the observation wait (it keeps the position, trade-count, loss, margin and
        per-trade risk limits). Tagged MANUAL so it is never mistaken for a system signal."""
        with _lock:
            d = self.state["day"]
            if d["date"] != now.date().isoformat():
                d.update({"date": now.date().isoformat(), "trades": 0, "pnl": 0.0})
            why = self._gates(name, now, True) if name in SPECS else "index must be NIFTY/BANKNIFTY"
            if why:
                return {"ok": False, "why": why}
            r = self.build(name, kind, strike, side, lots, now, f"MANUAL (owner-requested, skips the observation wait): {note}")
            if not r["ok"]:
                return {"ok": False, "why": r["why"], "analysis": r.get("analysis")}
            self._commit(r["pos"], now, "MANUAL ENTER")
            self._save()
            return {"ok": True, "position": asdict(r["pos"]), "analysis": r["analysis"]}

    def close_one(self, index: str, now: datetime, why: str = "owner close") -> bool:
        with _lock:
            vix = self.vix_fn()
            for pd_ in list(self.state["positions"]):
                if pd_["index"] == index:
                    p = OptPos(**pd_)
                    spot = self.spot_fn(p.index)
                    mid = self.premium(p.index, p.kind, p.strike, date.fromisoformat(p.expiry), spot, now, vix)
                    self._close(p, self._fill(mid, "SELL" if p.side == "BUY" else "BUY"), spot, now, why)
                    self.state["positions"] = [x for x in self.state["positions"] if x is not pd_]
                    self._save()
                    return True
        return False

    # ---- dashboard payload
    def _live_positions(self) -> List[Dict[str, Any]]:
        """Open positions re-priced and re-analysed right now (greeks, break-even odds, scenarios move with spot, VIX and time)."""
        out, now = [], datetime.now(IST)
        for pd_ in self.state["positions"]:
            q = {"side": "BUY", "margin": 0.0, **pd_}
            try:
                p = OptPos(**pd_)
                sp = SPECS[p.index]; spot = self.spot_fn(p.index); vix = self.vix_fn(); exp = date.fromisoformat(p.expiry)
                mid = self.premium(p.index, p.kind, p.strike, exp, spot, now, vix)
                exit_px = self._fill(mid, "SELL" if p.side == "BUY" else "BUY")
                qty = p.lot * p.lots
                q.update(last_premium=round(mid, 2), exit_price=exit_px, spot=round(spot, 2),
                         unrealised=round((exit_px - p.entry_premium) * qty * (1 if p.side == "BUY" else -1) - p.entry_charges, 2),
                         live_analysis=analytics.analyze(kind=p.kind, side=p.side, spot=spot, strike=p.strike, t=t_years(now, exp), iv=vix / 100 * sp["iv_mult"],
                                                         entry=p.entry_premium, lot=p.lot, lots=p.lots, stop=p.stop, target=p.target, margin_pct=self.cfg["margin_pct"]))
            except Exception as e:
                q["live_error"] = f"{type(e).__name__}: {str(e)[:80]}"
            out.append(q)
        return out

    def snapshot(self) -> Dict[str, Any]:
        tr = self.state["trades"]
        net = sum(t["net_pnl"] for t in tr)
        w = [t for t in tr if t["net_pnl"] > 0]; l = [t for t in tr if t["net_pnl"] <= 0]
        return {"model_priced": True, "watch": self.watch, "positions": self._live_positions(), "margin_used": round(self.open_margin(), 0), "trades": tr[-30:], "log": self.log[:20],
                "day": self.state["day"], "config": self.cfg,
                "stats": {"trades": len(tr), "net_pnl": round(net, 2), "win_rate": round(len(w) / len(tr) * 100, 1) if tr else 0,
                          "profit_factor": round(sum(t["net_pnl"] for t in w) / -sum(t["net_pnl"] for t in l), 2) if l and sum(t["net_pnl"] for t in l) < 0 else None},
                "disclaimer": "PAPER ONLY. Premiums are Black-Scholes MODEL prices from the index level and India VIX with an assumed spread, not real option quotes. Lot sizes and expiry rules are config: verify with NSE."}
