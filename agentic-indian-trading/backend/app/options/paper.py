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
import time as time_mod
from dataclasses import dataclass, field, asdict
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from zoneinfo import ZoneInfo

import pandas as pd

from ..agents import confirm
from ..state_store import atomic_write_json, read_json
from ..strategies import indicators as ind
from . import analytics, chain as chainmod, strategies as strat

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parents[3]
STATE = ROOT / "data" / "options_paper.json"
_lock = threading.Lock()

# name -> index name, lot size, strike step, expiry weekday (0=Mon), weekly?, IV multiplier vs India VIX
SPECS = {"NIFTY": {"index": "NIFTY 50", "lot": 65, "step": 50, "expiry_weekday": 1, "weekly": True, "iv_mult": 1.0},
         "BANKNIFTY": {"index": "BANK NIFTY", "lot": 30, "step": 100, "expiry_weekday": 1, "weekly": False, "iv_mult": 1.15},
         # paper-only specs; lot sizes / expiry days are modelling assumptions (exchanges revise them), never used for live orders
         "SENSEX": {"index": "SENSEX", "lot": 20, "step": 100, "expiry_weekday": 3, "weekly": True, "iv_mult": 1.0},
         "FINNIFTY": {"index": "NIFTY FIN SERVICE", "lot": 60, "step": 50, "expiry_weekday": 1, "weekly": False, "iv_mult": 1.1},
         # Sector indices have NO exchange-listed options. They are simulated here (model premium, assumed lot / IV / expiry) so the
         # analysis can be exercised on more charts; they can never be promoted to live. `listed: False` marks them everywhere.
         "NIFTYIT": {"index": "NIFTY IT", "lot": 20, "step": 100, "expiry_weekday": 3, "weekly": False, "iv_mult": 1.25, "listed": False},
         "NIFTYAUTO": {"index": "NIFTY AUTO", "lot": 25, "step": 100, "expiry_weekday": 3, "weekly": False, "iv_mult": 1.2, "listed": False},
         "NIFTYPHARMA": {"index": "NIFTY PHARMA", "lot": 25, "step": 100, "expiry_weekday": 3, "weekly": False, "iv_mult": 1.15, "listed": False},
         "NIFTYFMCG": {"index": "NIFTY FMCG", "lot": 20, "step": 100, "expiry_weekday": 3, "weekly": False, "iv_mult": 1.1, "listed": False},
         "NIFTYMETAL": {"index": "NIFTY METAL", "lot": 40, "step": 50, "expiry_weekday": 3, "weekly": False, "iv_mult": 1.5, "listed": False}}
RISK_FREE = 0.065
DEFAULTS = {"enabled_indices": ["NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY", "NIFTYIT", "NIFTYAUTO", "NIFTYPHARMA", "NIFTYFMCG", "NIFTYMETAL"], "observe_cycles": 2, "stop_pct": 25.0, "target_pct": 50.0,
            "max_loss_rs": 3500.0, "max_trades_per_day": 6, "daily_loss_rs": 7000.0,
            "entry_after": "09:45", "entry_before": "14:00", "square_off": "15:10", "half_spread_pct": 0.6, "min_half_spread": 0.30,
            "capital_rs": 200000.0, "max_open": 2, "max_lots": 4, "max_margin_pct": 80.0, "margin_pct": 9.0,
            "daily_min_trade": False, "intrabar_entry": False, "intrabar_secs": 10, "daily_min_after": "11:30", "conf_risk_mult": 1.0, "sell_stop_pct": 30.0, "sell_target_pct": 50.0, "sell_vix_min": 18.0, "max_packages": 2}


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
    return {"dir": None, "lines": up["lines"][:2] + [f"no consistent direction: bullish fails = {'; '.join(up['fails'])}"]}


def alignment(done: pd.DataFrame) -> Dict[str, Any]:
    """Forming-candle mode: the part of direction() that does NOT depend on the candle still forming. `done` = COMPLETED 5m bars only.
    Returns {"dir": UP/DOWN/None, "level": the prior 30-min high (UP) or low (DOWN) that price must cross, "lines": [...]}."""
    if len(done) < 8:
        return {"dir": None, "level": None, "lines": ["not enough completed bars"]}
    st = {}
    for short in (False, True):
        ok, lines = True, []
        for m in (15, 10):
            r = confirm.tf_state(confirm.resample_complete(done, m), short)
            ok = ok and r["ok"]
            lines.append(f"{m}m: {'bearish' if short else 'bullish'} (EMA9/EMA20/VWAP agree)" if r["ok"] else f"{m}m: NOT {'bearish' if short else 'bullish'}")
        st[short] = (ok, lines)
    if st[False][0]:
        return {"dir": "UP", "level": float(done["high"].iloc[-6:].max()), "lines": st[False][1]}
    if st[True][0]:
        return {"dir": "DOWN", "level": float(done["low"].iloc[-6:].min()), "lines": st[True][1]}
    return {"dir": None, "level": None, "lines": st[False][1]}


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
        self.real_chain: Any = None                 # UpstoxChain (real option data) or None -> model prices
        self.review_fn: Optional[Callable[[str, str, datetime], Dict[str, Any]]] = None   # (index, "UP"/"DOWN", now) -> hand-review summary; only GO may trade
        self.desk_gate: Optional[Callable[[str, str], tuple]] = None      # (index, "UP"/"DOWN") -> (ok, why)
        # Pre-trade research gate: (index, direction UP/DOWN/NEUTRAL, instrument, analysis, stop_rs, now) -> readiness report
        self.readiness_fn: Optional[Callable[..., Dict[str, Any]]] = None
        self.on_event: Optional[Callable[[str, str], None]] = None        # (title, text): phone alert for every autonomous entry/exit; must never break trading
        self.watch: Dict[str, Dict[str, Any]] = {}
        self.last_boundary: Optional[datetime] = None
        self._ib_last = 0.0; self._ib_align: Dict[str, Any] = {}; self._ib_fired: set = set()
        self.log: List[str] = []
        self.state = self._load()

    @property
    def cfg(self) -> Dict[str, Any]:
        src = self._cfg_src() if callable(self._cfg_src) else (self._cfg_src or {})
        return {**DEFAULTS, **src}

    # ---- persistence
    EMPTY = {"positions": [], "packages": [], "trades": [], "day": {"date": None, "trades": 0, "pnl": 0.0}}

    def _load(self) -> Dict[str, Any]:
        if self.store is not None:
            v = self.store.load(None)
        else:
            v = read_json(STATE)
        if isinstance(v, dict) and "positions" in v:
            v.setdefault("packages", [])
            return v
        return json.loads(json.dumps(self.EMPTY))

    def _save(self) -> None:
        if self.store is not None:
            self.store.save(self.state)
        else:
            atomic_write_json(STATE, self.state)

    def _note(self, msg: str) -> None:
        self.log = ([f"{datetime.now(IST).strftime('%H:%M:%S')} {msg}"] + self.log)[:40]

    # ---- pricing
    def _real_rows(self, index: str, expiry: date) -> Optional[Dict[str, Any]]:
        rc = self.real_chain
        if rc is None or not rc.available:
            return None
        try:
            return rc.get(index, expiry)
        except Exception:
            return None

    def _rq(self, index: str, kind: str, strike: float, expiry: date) -> Optional[Dict[str, float]]:
        """Real quote for one contract from the live chain, or None (then the model prices it)."""
        n = self._real_rows(index, expiry)
        if not n:
            return None
        for r in n["rows"]:
            if abs(r["strike"] - strike) < 1e-6:
                q = r["ce" if kind == "CE" else "pe"]
                bid, ask, ltp = q.get("bid"), q.get("ask"), q.get("ltp")
                if bid and ask and 0 < bid <= ask and (ask - bid) <= 0.25 * ask:
                    return {"bid": bid, "ask": ask, "mid": (bid + ask) / 2, "ltp": ltp or (bid + ask) / 2}
                if ltp and ltp > 0:
                    return {"bid": None, "ask": None, "mid": ltp, "ltp": ltp}
        return None

    def premium(self, p_index: str, kind: str, strike: float, expiry: date, spot: float, now: datetime, vix: float) -> float:
        q = self._rq(p_index, kind, strike, expiry)
        if q:
            return q["mid"]
        sp = SPECS[p_index]
        return bs_price(kind, spot, strike, t_years(now, expiry), vix / 100 * sp["iv_mult"])

    def fill_for(self, index: str, kind: str, strike: float, expiry: date, mid: float, side: str) -> float:
        """Entry/exit price: the REAL ask (buy) / bid (sell) when the live chain has a usable two-sided quote, else mid +/- the modelled spread."""
        q = self._rq(index, kind, strike, expiry)
        if q and q["bid"] and q["ask"]:
            return round(q["ask"] if side == "BUY" else q["bid"], 2)
        return self._fill(mid, side)

    def price_source(self) -> str:
        n = self.real_chain is not None and self.real_chain.available and self.real_chain.last_ok and (time_mod.time() - self.real_chain.last_ok) < 30
        return "REAL quotes (Upstox)" if n else "MODEL PRICED"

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
        self._manage_packages(now)
        if not self.state["positions"]:
            return
        vix = self.vix_fn()
        keep = []
        for pd_ in self.state["positions"]:
            p = OptPos(**pd_)
            spot = self.spot_fn(p.index)
            mid = self.premium(p.index, p.kind, p.strike, date.fromisoformat(p.expiry), spot, now, vix)
            p.last_premium = round(mid, 2)
            exit_px = self.fill_for(p.index, p.kind, p.strike, date.fromisoformat(p.expiry), mid, "SELL" if p.side == "BUY" else "BUY")      # long exits at the bid, short covers at the ask
            why = None
            if p.entry_ts[:10] < now.date().isoformat(): why = f"carry-over square-off (opened {p.entry_ts[:10]}; intraday only, the host was down at the 15:10 square-off)"
            elif now.time() >= time.fromisoformat(self.cfg["square_off"]): why = "square-off 15:10"
            elif p.side == "BUY" and exit_px <= p.stop: why = f"stop (premium {exit_px} <= {p.stop})"
            elif p.side == "BUY" and exit_px >= p.target: why = f"target (premium {exit_px} >= {p.target})"
            elif p.side == "SELL" and exit_px >= p.stop: why = f"stop (short premium {exit_px} >= {p.stop})"
            elif p.side == "SELL" and exit_px <= p.target: why = f"target (short premium {exit_px} <= {p.target})"
            if why:
                self._close(p, exit_px, spot, now, why)
            else:
                keep.append(asdict(p))
        self.state["positions"] = keep

    def intrabar_scan(self, now: datetime) -> None:
        """OPTIONAL forming-candle entry (cfg intrabar_entry, default OFF). The 15m/10m alignment is read from COMPLETED candles; the 5m breakout of the
        prior 30-min high/low is taken the moment price crosses it instead of waiting for the 5m close. Everything after that (desk gate, hand review,
        research gate, risk limits, sizing) is unchanged. Called every few seconds; at most one try per index per 5m candle."""
        c = self.cfg
        if not c.get("intrabar_entry"):
            return
        if not (time.fromisoformat(c["entry_after"]) <= now.time() < time.fromisoformat(c["entry_before"])):
            return
        if time_mod.time() - self._ib_last < c["intrabar_secs"]:
            return
        self._ib_last = time_mod.time()
        boundary = now.replace(minute=now.minute - now.minute % 5, second=0, microsecond=0)
        with _lock:
            open_idx = {p["index"] for p in self.state["positions"]}
            for name in c["enabled_indices"]:
                key = (name, boundary)
                if name in open_idx or key in self._ib_fired:
                    continue
                try:
                    al = self._ib_align.get(name)
                    if not al or al["boundary"] != boundary:
                        df = self.bars_fn(name)
                        done = df[df.index < boundary]
                        al = {**alignment(done), "boundary": boundary}
                        self._ib_align[name] = al
                    if not al["dir"]:
                        continue
                    spot = float(self.spot_fn(name))
                    crossed = spot > al["level"] if al["dir"] == "UP" else spot < al["level"]
                    if not crossed:
                        continue
                    self._ib_fired.add(key)
                    res = {"dir": al["dir"], "lines": al["lines"] + [f"INTRABAR: spot {spot:.2f} crossed the prior 30-min {'high' if al['dir'] == 'UP' else 'low'} {al['level']:.2f} inside the forming 5m candle"]}
                    self.watch[name] = {"dir": al["dir"], "count": c["observe_cycles"], "lines": res["lines"], "as_of": now.isoformat()}
                    self._note(f"{name}: INTRABAR {al['dir']} break at {spot:.2f}; running the gates")
                    self._maybe_enter(name, res, now)
                except Exception as e:
                    self._note(f"{name}: intrabar check failed ({type(e).__name__})")
            self._ib_fired = {k for k in self._ib_fired if k[1] >= boundary}
            self._save()

    def monitor(self, now: datetime) -> None:
        """Fast path (every ~2 s): stop / target / square-off for open positions and strategies. No scanning, no new entries."""
        if not self.state["positions"] and not self.state.setdefault("packages", []):
            return
        with _lock:
            before = (len(self.state["positions"]), len(self.state["packages"]))
            self._manage(now)
            if before != (len(self.state["positions"]), len(self.state["packages"])):
                self._save()

    def totals(self, now: Optional[datetime] = None, pos: Optional[List[Dict[str, Any]]] = None, pk: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """One consistent P&L view of the whole options book (positions + strategies), same definition as the per-position numbers:
        realised = closed trades net of all charges; unrealised = net if everything were closed right now."""
        now = now or datetime.now(IST)
        today = now.date().isoformat()
        tr = self.state["trades"]
        real_today = sum(x["net_pnl"] for x in tr if str(x.get("exit_ts", ""))[:10] == today)
        pos = pos if pos is not None else self._live_positions(now); pk = pk if pk is not None else self._live_packages(now)
        un_pos = sum(p.get("unrealised", 0.0) for p in pos); un_pk = sum(p.get("unrealised", 0.0) for p in pk)
        return {"realised_today": round(real_today, 2), "realised_all": round(sum(x["net_pnl"] for x in tr), 2),
                "unrealised_positions": round(un_pos, 2), "unrealised_strategies": round(un_pk, 2),
                "unrealised": round(un_pos + un_pk, 2), "today": round(real_today + un_pos + un_pk, 2),
                "open_positions": len(pos), "open_strategies": len(pk), "margin_used": round(self.open_margin(), 0), "trades_today": self.state["day"]["trades"],
                "closed_today": sum(1 for x in tr if str(x.get("exit_ts", ""))[:10] == today)}

    def flatten(self, now: datetime, why: str = "owner close (chat)") -> int:
        """Close every open paper option position (and strategy package) at the current model prices."""
        if not self.state.get("positions") and not self.state.get("packages"):
            return 0                                     # nothing open: do not depend on the VIX feed (it may be the thing that is down)
        n, vix = 0, self.vix_fn()
        for k in list(self.state.setdefault("packages", [])):
            self._close_package(k, now, why); n += 1
        self.state["packages"] = []
        for pd_ in list(self.state["positions"]):
            p = OptPos(**pd_)
            spot = self.spot_fn(p.index)
            mid = self.premium(p.index, p.kind, p.strike, date.fromisoformat(p.expiry), spot, now, vix)
            self._close(p, self.fill_for(p.index, p.kind, p.strike, date.fromisoformat(p.expiry), mid, "SELL" if p.side == "BUY" else "BUY"), spot, now, why)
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
        self._emit(f"Paper option EXIT {p.index} {p.strike:.0f}{p.kind}", f"{why}; net Rs {net:+.0f} after charges")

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
        try:
            self._daily_minimum(now)
        except Exception as e:
            self._note(f"daily-minimum entry failed ({type(e).__name__}: {str(e)[:80]})")

    # Charts that must agree with the trade even for a FORCED entry: it still goes WITH the trend, never against it.
    FORCED_MUST_PASS = ("Trend stack", "VWAP", "Supertrend", "15m confirmation")

    def _daily_minimum(self, now: datetime) -> None:
        """Paper-testing aid: if the strict gates produced no trade by `daily_min_after`, take the best-scoring, trend-aligned setup at ONE lot, tagged FORCED.
        Room-to-run, reward:risk, swing structure, candles etc. may fail here; trend stack, VWAP, Supertrend and the 15m chart may not. All risk limits still apply."""
        c = self.cfg
        if not c.get("daily_min_trade") or not self.review_fn:
            return
        if not (time.fromisoformat(c["daily_min_after"]) <= now.time() < time.fromisoformat(c["entry_before"])):
            return
        if self.state["day"]["trades"] > 0 or self.state["positions"]:
            return
        best = None
        for name in c["enabled_indices"]:
            if not SPECS[name].get("listed", True):
                continue                                  # forced entries only on exchange-listed options; sector indices are simulated
            if self._gates(name, now, False):
                continue
            for d in ("UP", "DOWN"):
                try:
                    rv = self.review_fn(name, d, now)
                except Exception:
                    continue
                fails = {x["check"] for x in rv.get("checks", []) if x["status"] == "FAIL"}
                if fails & set(self.FORCED_MUST_PASS):
                    continue
                if best is None or rv["score"] > best[0]:
                    best = (rv["score"], name, d, rv)
        if best is None:
            self._note("daily minimum: no setup with trend stack, VWAP, Supertrend and 15m all agreeing; no forced trade")
            return
        score, name, d, rv = best
        vix = self.vix_fn()
        sell = vix >= c["sell_vix_min"]
        kind, side = (("PE" if d == "UP" else "CE"), "SELL") if sell else (("CE" if d == "UP" else "PE"), "BUY")
        weak = [x["check"] for x in rv["checks"] if x["status"] == "FAIL"]
        reason = (f"FORCED DAILY ENTRY (no strict-gate trade by {c['daily_min_after']}; best trend-aligned setup, 1 lot) | {d} | hand review "
                  f"{rv['headline']} | accepted weak checks: {', '.join(weak) or 'none'} [review:{rv['id']}] | VIX {vix:.1f}")
        if not SPECS[name].get("listed", True):
            reason += " | NOTE: no exchange-listed option exists on this index; simulated, paper-only"
        r = self.build(name, kind, None, side, 1, now, reason)
        if not r["ok"]:
            self._note(f"daily minimum {name} {side} {kind}: skipped, {r['why']}"); return
        self._commit(r["pos"], now, "ENTER (FORCED)")

    # ---- entry building (shared by the auto scan, manual orders and the what-if analysis)
    def open_margin(self) -> float:
        return sum(p.get("margin", 0.0) for p in self.state["positions"]) + sum(k.get("margin", 0.0) for k in self.state.get("packages", []))

    def build(self, name: str, kind: str, strike: Optional[float], side: str, lots: Optional[int], now: datetime, reason: str,
              risk_mult: float = 1.0) -> Dict[str, Any]:
        """Price the contract, size it by risk, check margin, and attach the analysis. Returns {ok, pos|why, analysis}. Does not mutate state."""
        c = self.cfg
        if name not in SPECS or kind not in ("CE", "PE") or side not in ("BUY", "SELL"):
            return {"ok": False, "why": "index must be one of " + "/".join(SPECS) + ", kind CE/PE, side BUY/SELL"}
        sp = SPECS[name]; spot = self.spot_fn(name); vix = self.vix_fn()
        k = float(strike) if strike else round(spot / sp["step"]) * sp["step"]
        exp = next_expiry(now.date(), sp["expiry_weekday"], sp["weekly"])
        mid = self.premium(name, kind, k, exp, spot, now, vix)
        fill = self.fill_for(name, kind, k, exp, mid, side)
        if fill < 1.0:
            return {"ok": False, "why": f"premium {fill} is too small to trade (far out of the money)"}
        if side == "BUY":
            stop, target = round(fill * (1 - c["stop_pct"] / 100), 2), round(fill * (1 + c["target_pct"] / 100), 2)
            loss_lot = (fill - stop) * sp["lot"]
        else:
            stop, target = round(fill * (1 + c["sell_stop_pct"] / 100), 2), round(fill * (1 - c["sell_target_pct"] / 100), 2)
            loss_lot = (stop - fill) * sp["lot"]
        cap = c["max_loss_rs"] * max(1.0, risk_mult)             # a high-confidence hand review may use a larger per-trade risk budget (conf_risk_mult, off at 1.0)
        if loss_lot > c["max_loss_rs"]:
            return {"ok": False, "why": f"one lot risks Rs {loss_lot:.0f} at the stop, above the Rs {c['max_loss_rs']:.0f} per-trade limit"}
        n = lots if lots else max(1, min(int(cap // loss_lot), int(c["max_lots"])))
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
                     stop, target, f"{reason} | VIX {vix:.1f}, premium {mid:.2f} ({self.price_source()})", last_premium=round(mid, 2),
                     side=side, analysis=an, margin=an["margin"])
        return {"ok": True, "pos": pos, "analysis": an}

    def _ready(self, name: str, direction: str, instrument: str, analysis: Dict[str, Any], stop_rs: float, now: datetime) -> Optional[Dict[str, Any]]:
        if self.readiness_fn is None:
            return None
        try:
            return self.readiness_fn(name, direction, instrument, analysis, stop_rs, now)
        except Exception as e:                                     # a broken research feed must block, never silently pass
            return {"verdict": "NO", "checks": [], "fails": 1, "warns": 0, "passes": 0, "headline": f"NO: the research gate failed to run ({type(e).__name__}: {str(e)[:100]})"}

    def _ready_single(self, pos: "OptPos", now: datetime) -> Optional[Dict[str, Any]]:
        qty = pos.lot * pos.lots
        mid = pos.last_premium or pos.entry_premium
        cost = 2 * abs(pos.entry_premium - mid) * qty + charges(pos.entry_premium, qty, pos.side) + charges(pos.entry_premium, qty, "SELL" if pos.side == "BUY" else "BUY")
        loss = abs(pos.entry_premium - pos.stop) * qty
        a = dict(pos.analysis); a["entry_cost"] = round(cost, 0)
        if pos.side == "BUY":
            up = pos.kind == "CE"; inst = "long_premium"
        else:
            up = pos.kind == "PE"; inst = "short_premium"
        return self._ready(pos.index, "UP" if up else "DOWN", inst, a, loss, now)

    def _block(self, rep: Optional[Dict[str, Any]], force: bool, what: str) -> Optional[Dict[str, Any]]:
        """None to proceed, else the refusal. WAIT and NO both stop the trade; `force` is the owner's explicit, logged override."""
        if rep is None or rep["verdict"] == "GO":
            return None
        if force:
            self._note(f"OWNER OVERRIDE of research verdict on {what}: {rep['headline']}")
            return None
        return {"ok": False, "why": f"Research gate says {rep['headline']}", "readiness": rep}

    def analyze(self, name: str, kind: str, strike: Optional[float], side: str, lots: Optional[int], now: datetime) -> Dict[str, Any]:
        """What-if analysis for the dashboard 'Analyze' button. Places nothing."""
        with _lock:
            r = self.build(name, kind, strike, side, lots, now, "what-if")
        if r.get("pos") is not None:
            p = r.pop("pos")
            r["contract"] = {"index": p.index, "kind": p.kind, "strike": p.strike, "expiry": p.expiry, "side": p.side, "lots": p.lots, "lot": p.lot,
                             "entry_premium": p.entry_premium, "stop": p.stop, "target": p.target, "margin": p.margin}
            r["readiness"] = self._ready_single(p, now)
        return r

    def _commit(self, pos: OptPos, now: datetime, tag: str) -> None:
        self.state["positions"].append(asdict(pos)); self.state["day"]["trades"] += 1
        self._note(f"{tag} {pos.side} {pos.index} {pos.strike:.0f}{pos.kind} x{pos.lots} @ {pos.entry_premium} (model), stop {pos.stop}, target {pos.target}")
        self._emit(f"Paper option {pos.side} {pos.index} {pos.strike:.0f}{pos.kind}",
                   f"x{pos.lots} @ {pos.entry_premium} (model), stop {pos.stop}, target {pos.target}. Why: {str(pos.reason)[:300]}")

    def _emit(self, title: str, text: str) -> None:
        if self.on_event:
            try:
                self.on_event(title, text)
            except Exception:
                pass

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
        rv = None
        if self.review_fn:                                      # the hand review: read the chart, indicators and levels, draw it, and only a GO may trade
            try:
                rv = self.review_fn(name, res["dir"], now)
            except Exception as e:
                self._note(f"{name} {res['dir']}: hand review could not run ({type(e).__name__}: {str(e)[:80]}), no entry"); return
            if rv["verdict"] != "GO":
                self._note(f"{name} {res['dir']}: hand review {rv['headline']} [review:{rv['id']}]"); return
        vix = self.vix_fn()
        # cheap premium (low VIX): buy the option with the trend; rich premium (high VIX): sell the opposite option, collecting the decay
        sell = vix >= c["sell_vix_min"]
        if sell:
            kind, side = ("PE" if res["dir"] == "UP" else "CE"), "SELL"
        else:
            kind, side = ("CE" if res["dir"] == "UP" else "PE"), "BUY"
        reason = (f"{res['dir']} confirmed on 5m/10m/15m and held {self.watch.get(name, {}).get('count', 0)} cycles | " + " | ".join(res["lines"]) +
                  (f" | VIX {vix:.1f} >= {c['sell_vix_min']:.0f}: premium is rich, so SELL the {kind}" if sell else f" | VIX {vix:.1f}: premium is cheap enough to BUY"))
        if rv:
            reason += f" | hand review {rv['headline']} [review:{rv['id']}]"
        if not SPECS[name].get("listed", True):
            reason += " | NOTE: no exchange-listed option exists on this index; simulated, paper-only"
        mult = float(c.get("conf_risk_mult", 1.0)) if (rv and rv.get("score", 0) >= 85) else 1.0
        soft = bool(rv and rv.get("soft"))
        if soft:
            reason += " | LOWER-BAR ENTRY (reward:risk below 1:1, everything else agreed): normal size (replay: PF 2.5 on listed indices)"
        r = self.build(name, kind, None, side, None, now, reason, risk_mult=mult)
        if not r["ok"]:
            self._note(f"{name} {side} {kind}: skipped, {r['why']}"); return
        rep = self._ready_single(r["pos"], now)
        if rep is not None and rep["verdict"] != "GO":
            self._note(f"{name} {side} {kind}: research gate {rep['headline']}"); return
        self._commit(r["pos"], now, "ENTER")

    def manual_entry(self, name: str, kind: str, strike: Optional[float], note: str, now: datetime,
                     side: str = "BUY", lots: Optional[int] = None, force: bool = False) -> Dict[str, Any]:
        """Owner-requested paper entry that skips the observation wait (it keeps the position, trade-count, loss, margin and
        per-trade risk limits). Tagged MANUAL so it is never mistaken for a system signal."""
        with _lock:
            d = self.state["day"]
            if d["date"] != now.date().isoformat():
                d.update({"date": now.date().isoformat(), "trades": 0, "pnl": 0.0})
            why = self._gates(name, now, True) if name in SPECS else "unsupported index"
            if why:
                return {"ok": False, "why": why}
            r = self.build(name, kind, strike, side, lots, now, f"MANUAL (owner-requested, skips the observation wait): {note}")
            if not r["ok"]:
                return {"ok": False, "why": r["why"], "analysis": r.get("analysis")}
            rep = self._ready_single(r["pos"], now)
            blocked = self._block(rep, force, f"{name} {side} {kind}")
            if blocked:
                return {**blocked, "analysis": r["analysis"]}
            self._commit(r["pos"], now, "MANUAL ENTER")
            self._save()
            return {"ok": True, "position": asdict(r["pos"]), "analysis": r["analysis"], "readiness": rep}

    def close_one(self, index: str, now: datetime, why: str = "owner close") -> bool:
        with _lock:
            vix = self.vix_fn()
            for pd_ in list(self.state["positions"]):
                if pd_["index"] == index:
                    p = OptPos(**pd_)
                    spot = self.spot_fn(p.index)
                    mid = self.premium(p.index, p.kind, p.strike, date.fromisoformat(p.expiry), spot, now, vix)
                    self._close(p, self.fill_for(p.index, p.kind, p.strike, date.fromisoformat(p.expiry), mid, "SELL" if p.side == "BUY" else "BUY"), spot, now, why)
                    self.state["positions"] = [x for x in self.state["positions"] if x is not pd_]
                    self._save()
                    return True
        return False

    # ---- strategies (multi-leg packages incl. futures)
    FUT_HALF_SPREAD = 0.0002           # 2 bp each side on the model future

    def fno_context(self, name: str, now: datetime) -> Dict[str, Any]:
        sp = SPECS[name]; spot = self.spot_fn(name); vix = self.vix_fn()
        exp = next_expiry(now.date(), sp["expiry_weekday"], sp["weekly"])
        fexp = next_expiry(now.date(), sp["expiry_weekday"], False)
        rc = self.real_chain
        if rc is not None and rc.available:                       # the exchange's own expiry list beats our weekday rule
            try:
                ex = [d for d in rc.expiries(name) if d >= now.date()]
                if ex:
                    exp = ex[0]
            except Exception:
                pass
        return {"index": name, "spec": sp, "spot": spot, "vix": vix, "iv": vix / 100 * sp["iv_mult"], "expiry": exp, "t": t_years(now, exp),
                "fut_expiry": fexp, "fut_t": t_years(now, fexp)}

    def chain(self, name: str, now: datetime, each_side: int = 10) -> Dict[str, Any]:
        c = self.fno_context(name, now)
        out = chainmod.build_chain(spot=c["spot"], iv=c["iv"], t=c["t"], step=c["spec"]["step"], lot=c["spec"]["lot"], expiry=c["expiry"],
                                   fill=self._fill, each_side=each_side)
        self._overlay_real(out, name, c, each_side)
        fv = chainmod.fut_fair(c["spot"], c["fut_t"])
        out["future"] = {"expiry": c["fut_expiry"].isoformat(), "fair_value": round(fv, 2), "basis": round(fv - c["spot"], 2),
                         "basis_pct": round((fv / c["spot"] - 1) * 100, 3), "days": round(c["fut_t"] * 365, 1), "lot": c["spec"]["lot"],
                         "margin_est": round(c["spot"] * c["spec"]["lot"] * strat.FUT_MARGIN_PCT / 100, 0), "model": True}
        out["iv_stats"] = chainmod.iv_stats(c["vix"])
        out["vix"] = round(c["vix"], 2)
        return out

    def _overlay_real(self, out: Dict[str, Any], name: str, c: Dict[str, Any], each_side: int) -> None:
        """Replace the model rows with the real Upstox chain (bid/ask/LTP/OI/volume/IV/greeks, PCR, max pain, skew) when it is available."""
        rc = self.real_chain
        out["source"] = "model"
        if rc is None or not rc.available:
            out["real_error"] = "no UPSTOX_ACCESS_TOKEN: showing the Black-Scholes model chain"
            return
        n = rc.get(name, c["expiry"])
        if not n:
            out["real_error"] = f"real chain unavailable ({rc.last_error or 'unknown'}): showing the model chain"
            return
        rows = n["rows"]
        spot = n["spot"] or c["spot"]
        i0 = min(range(len(rows)), key=lambda i: abs(rows[i]["strike"] - spot))
        sel = rows[max(0, i0 - each_side): i0 + each_side + 1]
        def side(q: Dict[str, Any], model: Dict[str, Any], itm: bool) -> Dict[str, Any]:
            ltp, bid, ask = q["ltp"], q["bid"], q["ask"]
            mid = ((bid + ask) / 2 if bid and ask else ltp) or model["mid"]
            return {"mid": round(mid, 2), "ltp": ltp, "bid": bid, "ask": ask, "iv_pct": q["iv"], "delta": q["delta"], "gamma": q["gamma"],
                    "theta_day": q["theta"], "vega": q["vega"], "oi": q["oi"], "oi_change": (q["oi"] or 0) - (q["prev_oi"] or 0) if q["oi"] is not None else None,
                    "volume": q["volume"], "pop": q["pop"], "itm": itm}
        new_rows = []
        for r in sel:
            k = r["strike"]
            m = next((x for x in out["rows"] if abs(x["strike"] - k) < 1e-6), None) or {"ce": {"mid": 0}, "pe": {"mid": 0}}
            new_rows.append({"strike": k, "atm": abs(k - spot) <= c["spec"]["step"] / 2 + 1e-6, "ce": side(r["ce"], m["ce"], spot > k), "pe": side(r["pe"], m["pe"], spot < k)})
        out["rows"] = new_rows
        out["spot"] = round(spot, 2)
        out["source"] = "upstox"
        s = n["summary"]
        out["oi_summary"] = s
        atm = next((r for r in new_rows if r["atm"]), new_rows[len(new_rows) // 2])
        out["atm"] = atm["strike"]
        if atm["ce"]["mid"] and atm["pe"]["mid"]:
            out["atm_straddle"] = round(atm["ce"]["mid"] + atm["pe"]["mid"], 2)
            out["implied_move_pct"] = round(out["atm_straddle"] / spot * 100, 2)
        ivs = [(r["strike"], r["pe"]["iv_pct"] if r["strike"] < spot else r["ce"]["iv_pct"]) for r in new_rows]
        ivs = [(k, v) for k, v in ivs if v]
        out["skew"] = [{"strike": k, "iv_pct": v} for k, v in ivs]
        if atm["ce"]["iv_pct"]:
            out["iv_pct"] = round((atm["ce"]["iv_pct"] + (atm["pe"]["iv_pct"] or atm["ce"]["iv_pct"])) / 2, 2)
        out["unavailable"] = []
        out["note"] = "REAL option chain from Upstox (read-only market data). Greeks and IV are the exchange-data vendor's; the strategy analysis still uses its own flat-IV model for payoff curves."
        out["fetched_ago_s"] = round(time_mod.time() - n["fetched_at"], 1)

    def _leg_fill(self, lg: Dict[str, Any], c: Dict[str, Any], now: datetime, closing: bool = False) -> float:
        side = lg["side"] if not closing else ("SELL" if lg["side"] == "BUY" else "BUY")
        if lg["kind"] == "FUT":
            fv = chainmod.fut_fair(c["spot"], c["fut_t"])
            return round(fv * (1 + self.FUT_HALF_SPREAD if side == "BUY" else 1 - self.FUT_HALF_SPREAD), 2)
        mid = analytics.price(lg["kind"], c["spot"], lg["strike"], c["t"], c["iv"])
        return self.fill_for(c["index"], lg["kind"], lg["strike"], c["expiry"], mid, side)

    def _normalize_legs(self, name: str, legs: List[Dict[str, Any]], c: Dict[str, Any], now: datetime) -> List[Dict[str, Any]]:
        out = []
        for lg in legs:
            kind, side = str(lg.get("kind", "")).upper(), str(lg.get("side", "")).upper()
            lots = int(lg.get("lots") or 1)
            if kind not in ("CE", "PE", "FUT") or side not in ("BUY", "SELL") or not 1 <= lots <= int(self.cfg["max_lots"]):
                raise ValueError(f"bad leg {lg}: kind CE/PE/FUT, side BUY/SELL, lots 1-{int(self.cfg['max_lots'])}")
            k = float(lg.get("strike") or 0.0)
            if kind != "FUT":
                step = c["spec"]["step"]
                if k <= 0 or abs(k - round(k / step) * step) > 1e-6 or abs(k / c["spot"] - 1) > 0.25:
                    raise ValueError(f"strike {k} must be a multiple of {step:g} within 25% of the index")
            leg = {"kind": kind, "side": side, "strike": k, "lots": lots}
            leg["entry"] = self._leg_fill(leg, c, now)
            if kind != "FUT" and leg["entry"] < 0.5:
                raise ValueError(f"{kind} {k:g} is worth almost nothing (far out of the money)")
            out.append(leg)
        if not 1 <= len(out) <= 6:
            raise ValueError("a strategy needs 1-6 legs")
        return out

    def strategy_analyze(self, name: str, legs: List[Dict[str, Any]], now: datetime) -> Dict[str, Any]:
        if name not in SPECS:
            return {"ok": False, "why": "index must be NIFTY/BANKNIFTY"}
        c = self.fno_context(name, now)
        try:
            ls = self._normalize_legs(name, legs, c, now)
        except ValueError as e:
            return {"ok": False, "why": str(e)}
        a = strat.analyze(ls, spot=c["spot"], lot=c["spec"]["lot"], t=c["t"], iv=c["iv"], fut_t=c["fut_t"], margin_pct=self.cfg["margin_pct"])
        stop = min(a["max_loss"], self.cfg["max_loss_rs"]) if a["max_loss"] else self.cfg["max_loss_rs"]
        target = round(0.6 * a["max_profit"], 0) if a["max_profit"] else round(stop * 1.5, 0)
        # What the trade costs the instant it is opened: entry at the ask/bid, immediate exit at the opposite side, plus charges both ways.
        lot = c["spec"]["lot"]; cost = 0.0
        for lg in ls:
            px = self._leg_fill(lg, c, now, closing=True); qty = lg["lots"] * lot
            cost += -((px - lg["entry"]) * qty * (1 if lg["side"] == "BUY" else -1))
            cost += self._pkg_charges(lg, lg["entry"], lot, lg["side"]) + self._pkg_charges(lg, px, lot, "SELL" if lg["side"] == "BUY" else "BUY")
        a["entry_cost"] = round(cost, 0)
        a["stop_room"] = round(stop - cost, 0)
        d = abs(a["greeks"]["delta"])
        a["stop_room_points"] = round(a["stop_room"] / d, 1) if d > 1 else None
        a["cost_points"] = round(cost / d, 1) if d > 1 else None
        if cost > 0.15 * stop:
            a["notes"].append(f"COST WARNING: the trade starts about Rs {cost:,.0f} down (spread + charges both ways)" +
                              (f", equal to {a['cost_points']} index points" if a["cost_points"] else "") + f". The Rs {stop:,.0f} stop leaves only Rs {a['stop_room']:,.0f}"
                              + (f" (about {a['stop_room_points']} index points)" if a["stop_room_points"] else "") + " of real room before it triggers.")
        from ..desk import readiness as _rd
        a.setdefault("days_to_expiry", round(c["t"] * 365, 2))
        rep = self._ready(name, _rd.direction_of(a, ls), _rd.instrument_of(ls), a, stop, now)
        return {"ok": True, "legs": ls, "analysis": a, "stop_pnl": -round(stop, 0), "target_pnl": target, "lot": c["spec"]["lot"],
                "expiry": c["expiry"].isoformat(), "fut_expiry": c["fut_expiry"].isoformat(), "readiness": rep}

    def _pkg_charges(self, lg: Dict[str, Any], px: float, lot: int, side: str) -> float:
        qty = lg["lots"] * lot
        if lg["kind"] == "FUT":
            turn = px * qty
            return round(20 + turn * 0.0000173 + 0.18 * (20 + turn * 0.0000173) + (turn * 0.0002 if side == "SELL" else 0) + (turn * 0.00002 if side == "BUY" else 0), 2)
        return charges(px, qty, side)

    def strategy_place(self, name: str, legs: List[Dict[str, Any]], note: str, now: datetime, label: str = "custom", force: bool = False) -> Dict[str, Any]:
        with _lock:
            c0, d = self.cfg, self.state["day"]
            if d["date"] != now.date().isoformat():
                d.update({"date": now.date().isoformat(), "trades": 0, "pnl": 0.0})
            if not (time.fromisoformat(c0["entry_after"]) <= now.time() < time.fromisoformat(c0["entry_before"])):
                return {"ok": False, "why": "outside the options entry window"}
            if len(self.state.setdefault("packages", [])) >= int(c0["max_packages"]):
                return {"ok": False, "why": f"max open strategies ({int(c0['max_packages'])}) reached"}
            if d["trades"] >= c0["max_trades_per_day"]: return {"ok": False, "why": "daily trade limit reached"}
            if d["pnl"] <= -c0["daily_loss_rs"]: return {"ok": False, "why": "daily loss limit reached"}
            r = self.strategy_analyze(name, legs, now)
            if not r["ok"]:
                return r
            a = r["analysis"]
            blocked = self._block(r.get("readiness"), force, f"{name} {label}")
            if blocked:
                return {**blocked, "analysis": a}
            if a["margin"] + self.open_margin() > c0["capital_rs"] * c0["max_margin_pct"] / 100:
                return {"ok": False, "why": f"needs margin about Rs {a['margin']:,.0f}; only Rs {max(c0['capital_rs'] * c0['max_margin_pct'] / 100 - self.open_margin(), 0):,.0f} of the budget is free", "analysis": a}
            lot = r["lot"]; ec = sum(self._pkg_charges(lg, lg["entry"], lot, lg["side"]) for lg in r["legs"])
            c = self.fno_context(name, now)
            pkg = {"id": f"{name[:3]}{now.strftime('%H%M%S')}", "index": name, "label": label, "legs": r["legs"], "lot": lot,
                   "expiry": r["expiry"], "fut_expiry": r["fut_expiry"], "entry_ts": now.isoformat(), "entry_spot": round(c["spot"], 2),
                   "entry_charges": round(ec, 2), "margin": a["margin"], "stop_pnl": r["stop_pnl"], "target_pnl": r["target_pnl"],
                   "reason": f"MANUAL strategy '{label}': {note} | VIX {c['vix']:.1f} ({self.price_source()})", "last_pnl": 0.0, "analysis": {k: a[k] for k in ("max_profit", "max_loss", "breakevens", "pop_pct", "greeks", "net_premium")}}
            self.state.setdefault("packages", []).append(pkg); d["trades"] += 1
            self._note(f"STRATEGY {label} {name}: {len(pkg['legs'])} legs, margin Rs {pkg['margin']:,.0f}, stop {pkg['stop_pnl']:,.0f}, target {pkg['target_pnl']:,.0f}")
            self._save()
            return {"ok": True, "package": pkg, "analysis": a}

    def _pkg_pnl(self, pkg: Dict[str, Any], now: datetime) -> float:
        """Net P&L if closed right now (model exit prices) after all charges."""
        c = self.fno_context(pkg["index"], now)
        # the context uses the *current* expiry; for a package opened earlier the expiry may differ, so price at its own expiry
        c = {**c, "expiry": date.fromisoformat(pkg["expiry"]), "t": t_years(now, date.fromisoformat(pkg["expiry"])), "fut_t": t_years(now, date.fromisoformat(pkg["fut_expiry"]))}
        tot, ch = 0.0, pkg["entry_charges"]
        for lg in pkg["legs"]:
            px = self._leg_fill(lg, c, now, closing=True)
            qty = lg["lots"] * pkg["lot"]
            tot += (px - lg["entry"]) * qty * (1 if lg["side"] == "BUY" else -1)
            ch += self._pkg_charges(lg, px, pkg["lot"], "SELL" if lg["side"] == "BUY" else "BUY")
        return round(tot - ch, 2)

    def _close_package(self, pkg: Dict[str, Any], now: datetime, why: str) -> None:
        pnl = self._pkg_pnl(pkg, now)
        self.state["trades"].append({"index": pkg["index"], "strike": 0, "kind": pkg["label"], "side": "STRAT", "lots": len(pkg["legs"]),
                                     "entry_premium": pkg["analysis"].get("net_premium"), "entry_ts": pkg["entry_ts"], "exit_premium": None,
                                     "exit_ts": now.isoformat(), "exit_reason": why, "charges": pkg["entry_charges"], "net_pnl": pnl, "legs": pkg["legs"]})
        self.state["day"]["pnl"] = round(self.state["day"]["pnl"] + pnl, 2)
        self._note(f"EXIT strategy {pkg['label']} {pkg['index']}: {why}, net Rs {pnl:.0f}")

    def _manage_packages(self, now: datetime) -> None:
        if not self.state.setdefault("packages", []):
            return
        keep = []
        for pkg in self.state.setdefault("packages", []):
            try:
                pnl = self._pkg_pnl(pkg, now); pkg["last_pnl"] = pnl
                why = None
                if pkg["entry_ts"][:10] < now.date().isoformat(): why = f"carry-over square-off (opened {pkg['entry_ts'][:10]}; intraday only)"
                elif now.time() >= time.fromisoformat(self.cfg["square_off"]): why = "square-off 15:10"
                elif pnl <= pkg["stop_pnl"]: why = f"stop (P&L {pnl:,.0f} <= {pkg['stop_pnl']:,.0f})"
                elif pnl >= pkg["target_pnl"]: why = f"target (P&L {pnl:,.0f} >= {pkg['target_pnl']:,.0f})"
                if why: self._close_package(pkg, now, why)
                else: keep.append(pkg)
            except Exception as e:
                self._note(f"package {pkg.get('id')} monitor error {type(e).__name__}; kept open"); keep.append(pkg)
        self.state["packages"] = keep

    def close_package(self, pid: str, now: datetime, why: str = "owner close") -> bool:
        with _lock:
            for pkg in list(self.state.setdefault("packages", [])):
                if pkg["id"] == pid:
                    self._close_package(pkg, now, why)
                    self.state["packages"] = [k for k in self.state.setdefault("packages", []) if k is not pkg]
                    self._save()
                    return True
        return False

    # ---- dashboard payload
    def _live_packages(self, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
        out, now = [], now or datetime.now(IST)
        for pkg in self.state.setdefault("packages", []):
            q = dict(pkg)
            try:
                q["unrealised"] = self._pkg_pnl(pkg, now)
            except Exception as e:
                q["live_error"] = f"{type(e).__name__}"
            out.append(q)
        return out

    def _live_positions(self, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """Open positions re-priced and re-analysed right now (greeks, break-even odds, scenarios move with spot, VIX and time)."""
        out, now = [], now or datetime.now(IST)
        for pd_ in self.state["positions"]:
            q = {"side": "BUY", "margin": 0.0, **pd_}
            try:
                p = OptPos(**pd_)
                sp = SPECS[p.index]; spot = self.spot_fn(p.index); vix = self.vix_fn(); exp = date.fromisoformat(p.expiry)
                mid = self.premium(p.index, p.kind, p.strike, exp, spot, now, vix)
                exit_px = self.fill_for(p.index, p.kind, p.strike, exp, mid, "SELL" if p.side == "BUY" else "BUY")
                qty = p.lot * p.lots
                sg = 1 if p.side == "BUY" else -1
                exit_ch = charges(exit_px, qty, "SELL" if p.side == "BUY" else "BUY")
                q.update(last_premium=round(mid, 2), exit_price=exit_px, spot=round(spot, 2),
                         mark_pnl=round((mid - p.entry_premium) * qty * sg, 2),                 # at the mid price, before any charges
                         exit_charges_est=round(exit_ch, 2),
                         # THE number shown everywhere: what you would net if you closed right now (exit at bid/ask, entry + exit charges)
                         unrealised=round((exit_px - p.entry_premium) * qty * sg - p.entry_charges - exit_ch, 2),
                         live_analysis=analytics.analyze(kind=p.kind, side=p.side, spot=spot, strike=p.strike, t=t_years(now, exp), iv=vix / 100 * sp["iv_mult"],
                                                         entry=p.entry_premium, lot=p.lot, lots=p.lots, stop=p.stop, target=p.target, margin_pct=self.cfg["margin_pct"]))
            except Exception as e:
                q["live_error"] = f"{type(e).__name__}: {str(e)[:80]}"
            out.append(q)
        return out

    def snapshot(self, now: Optional[datetime] = None) -> Dict[str, Any]:
        pos, pk = self._live_positions(now), self._live_packages(now)          # priced ONCE so every number in this payload agrees
        tr = self.state["trades"]
        net = sum(t["net_pnl"] for t in tr)
        w = [t for t in tr if t["net_pnl"] > 0]; l = [t for t in tr if t["net_pnl"] <= 0]
        return {"model_priced": True, "watch": self.watch, "positions": pos, "margin_used": round(self.open_margin(), 0), "packages": pk, "totals": self.totals(now, pos=pos, pk=pk), "trades": tr[-30:], "log": self.log[:20],
                "day": self.state["day"], "config": self.cfg,
                "stats": {"trades": len(tr), "net_pnl": round(net, 2), "win_rate": round(len(w) / len(tr) * 100, 1) if tr else 0,
                          "profit_factor": round(sum(t["net_pnl"] for t in w) / -sum(t["net_pnl"] for t in l), 2) if l and sum(t["net_pnl"] for t in l) < 0 else None},
                "disclaimer": "PAPER ONLY. Premiums are Black-Scholes MODEL prices from the index level and India VIX with an assumed spread, not real option quotes. Lot sizes and expiry rules are config: verify with NSE."}
