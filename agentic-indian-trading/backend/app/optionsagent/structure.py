"""Phase D: structure selector + position sizing for the options agent. Deterministic; no LLM. Output is a PLAN or a list of rejection
reasons - never an order. NO_TRADE is the default.

Structure from view x IV:
  UP/DOWN + low IV  -> long ATM/slightly-ITM option, |delta| 0.45-0.65
  UP/DOWN + high IV -> debit spread (long |delta|~0.55 leg, short ~0.30 leg)
  RANGE   + high IV -> defined-risk credit spread / iron condor (long wings always)
  RANGE   + low IV  -> NO_TRADE
  NAKED short       -> code path present but REFUSES unless explicit flag + margin ok + rupee cap + typed confirmation.
Gates: liquidity (spread %, OI, volume), min days to expiry, plausibility of the target vs the ATR expected move, reward:risk AFTER costs
and real-spread slippage >= 1.5, lots = floor(risk budget / worst-case loss per lot) capped by max_lots, margin API + cash check.
Sizing uses the WORST-CASE loss (full premium / width - credit), not the stop distance, because stops gap.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Callable, Dict, List, Optional

from ..brokers.groww.fno import Chain, InstrumentMaster, OptionContract
from .costs import OptionCosts
from .research import ResearchVerdict
from .technical import TechView


@dataclass
class OptCfg:
    capital: float = 50_000.0
    risk_pct: float = 1.0                  # of capital per trade
    max_lots: int = 1                      # stays 1 until the forward-test gates pass (manual config change only)
    min_dte: int = 3
    low_iv_rank: float = 40.0              # rank < this = "low IV"
    high_iv_rank: float = 55.0             # rank >= this = "high IV" (the band between is a no-trade zone, not a coin flip)
    max_spread_pct: float = 3.0            # (ask-bid)/mid, %
    min_oi: float = 5_000
    min_volume: float = 1_000
    long_delta: tuple = (0.45, 0.65)
    short_leg_delta: tuple = (0.20, 0.35)
    condor_delta: tuple = (0.10, 0.22)
    premium_stop_pct: float = 30.0
    target_r: float = 2.0                  # target = entry + target_r * (entry - stop)
    min_rr_after_costs: float = 1.5
    spread_stop_frac: float = 0.5          # debit spread: stop at 50% of the debit
    spread_target_frac: float = 0.8        # ...target at 80% of max profit
    credit_target_frac: float = 0.5         # credit: take 50% of the credit
    credit_stop_mult: float = 1.0          # ...stop when the loss equals 1x the credit
    wing_strikes: int = 2
    time_stop_bars: int = 12
    allow_naked: bool = False
    costs: OptionCosts = field(default_factory=OptionCosts)

    def __post_init__(self):
        if not 0 < self.risk_pct <= 2.0:
            raise ValueError("risk_pct must be in (0, 2.0]: 2% is the hard ceiling")
        if self.max_lots < 1:
            raise ValueError("max_lots >= 1")


@dataclass
class Leg:
    symbol: str
    side: str            # BUY / SELL
    kind: str
    strike: float
    price: float         # marketable limit (ask for buys, bid for sells)
    delta: float = 0.0


@dataclass
class Plan:
    structure: str                        # LONG_OPTION | DEBIT_SPREAD | CREDIT_SPREAD | IRON_CONDOR
    underlying: str
    expiry: str
    dte: int
    direction: str
    legs: List[Leg]
    lot: int
    lots: int = 0
    max_loss_per_lot: float = 0.0        # worst case incl. round-trip costs and spread
    max_profit_per_lot: float = 0.0
    entry_net: float = 0.0               # + debit paid / - credit received, per unit
    stop_net: float = 0.0                # net-premium level that triggers the stop
    target_net: float = 0.0
    underlying_invalidation: Optional[float] = None
    rr_after_costs: float = 0.0
    risk_budget: float = 0.0
    margin_required: Optional[float] = None
    time_stop_bars: int = 12
    reasons: List[str] = field(default_factory=list)


@dataclass
class Decision:
    plan: Optional[Plan] = None
    rejections: List[str] = field(default_factory=list)


def iv_rank(current: float, history: List[float], min_points: int = 60) -> Optional[float]:
    h = [x for x in history if x and x > 0]
    if current is None or current <= 0 or len(h) < min_points:
        return None                                    # not enough history: unknown, and unknown fails closed
    lo, hi = min(h), max(h)
    return 100.0 * (current - lo) / (hi - lo) if hi > lo else 50.0


def _liquid(c: OptionContract, cfg: OptCfg) -> Optional[str]:
    if c.bid <= 0 or c.ask <= 0 or c.ask < c.bid:
        return "no valid two-sided quote"
    if c.spread_pct > cfg.max_spread_pct:
        return f"spread {c.spread_pct:.1f}% > {cfg.max_spread_pct}%"
    if c.oi < cfg.min_oi:
        return f"OI {c.oi:.0f} < {cfg.min_oi:.0f}"
    if c.volume < cfg.min_volume:
        return f"volume {c.volume:.0f} < {cfg.min_volume:.0f}"
    if c.delta == 0 or c.iv <= 0:
        return "Greeks missing"
    return None


def _pick(cs: List[OptionContract], lo: float, hi: float, target: float, cfg: OptCfg, why: List[str]) -> Optional[OptionContract]:
    band = [c for c in cs if lo <= abs(c.delta) <= hi]
    ok = []
    for c in sorted(band, key=lambda c: abs(abs(c.delta) - target)):
        r = _liquid(c, cfg)
        if r is None:
            ok.append(c)
        else:
            why.append(f"{c.symbol or c.strike}: {r}")
    return ok[0] if ok else None


def _prem_at(c: OptionContract, spot: float, new_spot: float) -> float:
    d = new_spot - spot
    return max(c.ltp + c.delta * d + 0.5 * c.gamma * d * d, 0.0)


def _tick(x: float, tick: float, up: bool) -> float:
    n = x / tick
    return round((math.ceil(n - 1e-9) if up else math.floor(n + 1e-9)) * tick, 2)


def select(view: TechView, verdict: ResearchVerdict, chains: Dict[str, Chain], now: datetime, cfg: OptCfg, ivr: Optional[float],
           master: Optional[InstrumentMaster] = None) -> Decision:
    rej: List[str] = []
    if verdict.blocked:
        return Decision(rejections=["research gate: " + "; ".join(verdict.reasons)])
    if view.direction == "NO_TRADE":
        return Decision(rejections=["technical view: NO_TRADE (" + view.no_trade_reason + ")"])
    if ivr is None:
        return Decision(rejections=["IV rank unavailable (not enough IV history): refusing to guess"])
    low, high = ivr < cfg.low_iv_rank, ivr >= cfg.high_iv_rank
    if not (low or high):
        return Decision(rejections=[f"IV rank {ivr:.0f} is in the no-trade band ({cfg.low_iv_rank:.0f}-{cfg.high_iv_rank:.0f})"])
    if view.direction == "RANGE" and low:
        return Decision(rejections=["RANGE view with low IV: nothing to sell, nothing to buy"])
    if verdict.risk_off_score >= 3:
        return Decision(rejections=["risk-off context score 3: stand aside"])

    # expiry: first one with enough time whose chain we have
    today = now.date()
    chosen = None
    for e in sorted(chains):
        dte = (date.fromisoformat(e) - today).days
        if dte >= cfg.min_dte:
            chosen = (e, dte); break
    if chosen is None:
        return Decision(rejections=[f"no expiry with >= {cfg.min_dte} days to expiry in the supplied chains"])
    exp, dte = chosen
    ch = chains[exp]
    spot = ch.spot
    if ch.ts is not None and abs((now - ch.ts).total_seconds()) > 5:
        rej.append("chain snapshot older than 5s")
        return Decision(rejections=rej)
    lot = master.lot(ch.underlying) if master else None
    if not lot:
        return Decision(rejections=["lot size unknown from the instrument master"])

    kind = "CE" if view.direction == "UP" else "PE"
    same = [c for c in ch.contracts if c.kind == kind]
    why: List[str] = []
    plan: Optional[Plan] = None

    if view.direction in ("UP", "DOWN"):
        long_leg = _pick(same, *cfg.long_delta, 0.55, cfg, why)
        if long_leg is None:
            return Decision(rejections=["no liquid contract with |delta| in %s: %s" % (cfg.long_delta, "; ".join(why[:3]))])
        if low:
            plan = _long_option(long_leg, view, ch, exp, dte, lot, cfg)
        else:
            far = [c for c in same if (c.strike > long_leg.strike if kind == "CE" else c.strike < long_leg.strike)]
            short_leg = _pick(far, *cfg.short_leg_delta, 0.28, cfg, why)
            if short_leg is None:
                return Decision(rejections=["no liquid short leg for the debit spread: " + "; ".join(why[:3])])
            plan = _debit_spread(long_leg, short_leg, view, ch, exp, dte, lot, cfg)
    else:                                             # RANGE + high IV
        puts = [c for c in ch.contracts if c.kind == "PE" and c.strike < spot]
        calls = [c for c in ch.contracts if c.kind == "CE" and c.strike > spot]
        sp = _pick(puts, *cfg.condor_delta, 0.16, cfg, why); sc = _pick(calls, *cfg.condor_delta, 0.16, cfg, why)
        if sp is None or sc is None:
            return Decision(rejections=["no liquid short strikes for the condor: " + "; ".join(why[:3])])
        step = _step(ch)
        lp = next((c for c in puts if abs(c.strike - (sp.strike - cfg.wing_strikes * step)) < 1e-6 and _liquid(c, cfg) is None), None)
        lc = next((c for c in calls if abs(c.strike - (sc.strike + cfg.wing_strikes * step)) < 1e-6 and _liquid(c, cfg) is None), None)
        if lp is None or lc is None:
            return Decision(rejections=["wing strikes missing or illiquid: refusing an unhedged short"])
        plan = _condor(sp, lp, sc, lc, view, ch, exp, dte, lot, cfg, step)

    if isinstance(plan, str):
        return Decision(rejections=[plan])
    return Decision(plan=plan)


def _step(ch: Chain) -> float:
    ks = sorted({c.strike for c in ch.contracts})
    d = [b - a for a, b in zip(ks, ks[1:]) if b > a]
    return min(d) if d else 50.0


def _rr(reward_gross: float, risk_gross: float, costs: float) -> float:
    risk = risk_gross + costs
    return (reward_gross - costs) / risk if risk > 0 else 0.0


def _long_option(c: OptionContract, view: TechView, ch: Chain, exp: str, dte: int, lot: int, cfg: OptCfg):
    entry = c.ask                                           # marketable: pay the ask
    stop_pct = entry * (1 - cfg.premium_stop_pct / 100)
    inv = _prem_at(c, ch.spot, view.invalidation) if view.invalidation else 0.0
    stop = max(stop_pct, inv) if inv > 0 else stop_pct      # tighter of premium stop and underlying-invalidation stop
    if stop >= entry:
        return "invalidation level is too close: derived stop is not below entry"
    target = entry + cfg.target_r * (entry - stop)
    need_move = (target - entry) / max(abs(c.delta), 1e-6)
    if view.expected_move is not None and need_move > view.expected_move:
        return f"target needs a {need_move:.0f}-pt underlying move; ATR expected move to the close is {view.expected_move:.0f}"
    spread = c.ask - c.bid
    exit_stop = max(stop - spread / 2, 0.05)                # a stop fills through the bid
    costs = cfg.costs.order("BUY", lot, entry) + cfg.costs.order("SELL", lot, exit_stop)
    risk, reward = (entry - exit_stop) * lot, (target - entry) * lot
    rr = _rr(reward, risk, costs)
    worst = entry * lot + cfg.costs.order("BUY", lot, entry) + cfg.costs.order("SELL", lot, 0.05)       # premium goes to ~0
    leg = Leg(c.symbol, "BUY", c.kind, c.strike, _tick(entry, 0.05, True), c.delta)
    p = Plan("LONG_OPTION", ch.underlying, exp, dte, view.direction, [leg], lot, entry_net=entry, stop_net=round(stop, 2),
             target_net=round(target, 2), underlying_invalidation=view.invalidation, rr_after_costs=round(rr, 2),
             max_loss_per_lot=round(worst, 2), max_profit_per_lot=round(reward - costs, 2), time_stop_bars=cfg.time_stop_bars,
             reasons=[f"{view.direction} view + low IV: long {c.kind} {c.strike:.0f} delta {c.delta:+.2f}, {dte}d to expiry"])
    return _gate(p, cfg)


def _debit_spread(lg: OptionContract, sh: OptionContract, view: TechView, ch: Chain, exp: str, dte: int, lot: int, cfg: OptCfg):
    debit = lg.ask - sh.bid
    width = abs(sh.strike - lg.strike)
    if debit <= 0 or debit >= width:
        return "debit spread prices are inconsistent (debit <= 0 or >= width)"
    maxp = width - debit
    stop_debit = debit * (1 - cfg.spread_stop_frac)
    target_val = debit + cfg.spread_target_frac * maxp
    slip = (lg.ask - lg.bid) / 2 + (sh.ask - sh.bid) / 2
    costs = sum(cfg.costs.order(s, lot, px) for s, px in (("BUY", lg.ask), ("SELL", sh.bid), ("SELL", lg.bid), ("BUY", sh.ask)))
    risk, reward = (debit - stop_debit + slip) * lot, (target_val - debit) * lot
    rr = _rr(reward, risk, costs)
    worst = debit * lot + costs
    legs = [Leg(lg.symbol, "BUY", lg.kind, lg.strike, _tick(lg.ask, 0.05, True), lg.delta),
            Leg(sh.symbol, "SELL", sh.kind, sh.strike, _tick(sh.bid, 0.05, False), sh.delta)]
    p = Plan("DEBIT_SPREAD", ch.underlying, exp, dte, view.direction, legs, lot, entry_net=debit, stop_net=round(stop_debit, 2),
             target_net=round(target_val, 2), underlying_invalidation=view.invalidation, rr_after_costs=round(rr, 2),
             max_loss_per_lot=round(worst, 2), max_profit_per_lot=round(maxp * lot - costs, 2), time_stop_bars=cfg.time_stop_bars,
             reasons=[f"{view.direction} view + high IV: debit spread {lg.strike:.0f}/{sh.strike:.0f}"])
    return _gate(p, cfg)


def _condor(sp, lp, sc, lc, view, ch, exp, dte, lot, cfg, step):
    credit = (sp.bid - lp.ask) + (sc.bid - lc.ask)
    width = max(sp.strike - lp.strike, lc.strike - sc.strike)
    if credit <= 0 or credit >= width:
        return "condor prices are inconsistent"
    slip = sum((c.ask - c.bid) / 2 for c in (sp, lp, sc, lc))
    costs = sum(cfg.costs.order(s, lot, px) for s, px in (("SELL", sp.bid), ("BUY", lp.ask), ("SELL", sc.bid), ("BUY", lc.ask),
                                                          ("BUY", sp.ask), ("SELL", lp.bid), ("BUY", sc.ask), ("SELL", lc.bid)))
    reward = cfg.credit_target_frac * credit * lot
    risk = (cfg.credit_stop_mult * credit + slip) * lot
    rr = _rr(reward, risk, costs)
    worst = (width - credit) * lot + costs
    legs = [Leg(lp.symbol, "BUY", "PE", lp.strike, _tick(lp.ask, 0.05, True), lp.delta), Leg(lc.symbol, "BUY", "CE", lc.strike, _tick(lc.ask, 0.05, True), lc.delta),
            Leg(sp.symbol, "SELL", "PE", sp.strike, _tick(sp.bid, 0.05, False), sp.delta), Leg(sc.symbol, "SELL", "CE", sc.strike, _tick(sc.bid, 0.05, False), sc.delta)]
    p = Plan("IRON_CONDOR", ch.underlying, exp, dte, "RANGE", legs, lot, entry_net=-credit, stop_net=round(credit * (1 + cfg.credit_stop_mult), 2),
             target_net=round(credit * (1 - cfg.credit_target_frac), 2), rr_after_costs=round(rr, 2), max_loss_per_lot=round(worst, 2),
             max_profit_per_lot=round(credit * lot - costs, 2), time_stop_bars=cfg.time_stop_bars,
             reasons=[f"RANGE view + high IV: iron condor {lp.strike:.0f}/{sp.strike:.0f}-{sc.strike:.0f}/{lc.strike:.0f}, wings long (defined risk)"])
    return _gate(p, cfg)


def _gate(p: Plan, cfg: OptCfg):
    if p.rr_after_costs < cfg.min_rr_after_costs:
        return f"reward:risk after costs and spread is {p.rr_after_costs:.2f} < {cfg.min_rr_after_costs} ({p.structure})"
    return p


# ---- sizing ----
def size(plan: Plan, cfg: OptCfg, available_cash: float, margin_fn: Optional[Callable[[Plan, int], Dict]] = None,
         max_order_qty: Optional[int] = None) -> Decision:
    """lots = floor(risk budget / worst-case loss per lot), capped at cfg.max_lots; then cash and the broker margin check. Never rounds up:
    if one lot's worst case exceeds the budget the trade is rejected, not shrunk below one lot."""
    budget = cfg.capital * cfg.risk_pct / 100
    plan.risk_budget = round(budget, 2)
    if plan.max_loss_per_lot <= 0:
        return Decision(rejections=["max loss per lot is not positive: refusing"])
    lots = min(int(budget // plan.max_loss_per_lot), cfg.max_lots)
    if lots < 1:
        return Decision(rejections=[f"one lot risks Rs {plan.max_loss_per_lot:.0f} worst-case > budget Rs {budget:.0f} ({cfg.risk_pct}% of Rs {cfg.capital:.0f})"])
    if max_order_qty is not None and lots * plan.lot > max_order_qty:
        return Decision(rejections=["order size exceeds the exchange freeze quantity"])
    debit_cash = max(plan.entry_net, 0) * plan.lot * lots
    if debit_cash > available_cash:
        return Decision(rejections=[f"cash Rs {available_cash:.0f} < premium Rs {debit_cash:.0f}"])
    plan.lots = lots
    if margin_fn is None:
        return Decision(rejections=["margin check not provided: refusing"])
    m = margin_fn(plan, lots)
    plan.margin_required = m.get("required")
    if not m.get("ok"):
        return Decision(rejections=["margin: " + str(m.get("reason") or "insufficient")])
    return Decision(plan=plan)


def naked_short(*_a, enabled: bool = False, margin_ok: bool = False, max_loss_cap: Optional[float] = None, typed_confirmation: str = "", **_k) -> Decision:
    """Exists so the decision is explicit; refuses unless EVERY condition holds. Never reachable by default config."""
    need = []
    if not enabled: need.append("allow_naked flag is off")
    if not margin_ok: need.append("margin API check not passed")
    if not max_loss_cap or max_loss_cap <= 0: need.append("no rupee max-loss cap")
    if typed_confirmation != "I ACCEPT UNLIMITED RISK ON THIS ORDER": need.append("typed confirmation missing")
    return Decision(rejections=["naked short refused: " + "; ".join(need)] if need else ["naked short: executor path not implemented (by design)"])


# ---- discipline: no averaging down, no adding after a loss, no revenge trades ----
def discipline(underlying: str, now: datetime, open_underlyings: List[str], todays_closed: List[Dict], cooldown_min: int = 60,
               max_consecutive_losses: int = 2) -> List[str]:
    why = []
    if underlying in open_underlyings:
        why.append(f"already positioned in {underlying}: no adding, no averaging down")
    mine = [t for t in todays_closed if t.get("underlying") == underlying]
    if mine and mine[-1]["pnl"] < 0:
        mins = (now - mine[-1]["closed_at"]).total_seconds() / 60
        if mins < cooldown_min:
            why.append(f"{underlying} lost {mine[-1]['pnl']:.0f} {mins:.0f} min ago: cooling off for {cooldown_min} min")
    streak = 0
    for t in reversed(todays_closed):
        if t["pnl"] < 0: streak += 1
        else: break
    if streak >= max_consecutive_losses:
        why.append(f"{streak} consecutive losses today: done for the day")
    return why
