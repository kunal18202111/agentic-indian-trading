import math
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from app.brokers.groww.fno import Chain, InstrumentMaster, OptionContract
from app.optionsagent.costs import OptionCosts
from app.optionsagent.research import ResearchVerdict
from app.optionsagent.structure import OptCfg, discipline, iv_rank, naked_short, select, size
from app.optionsagent.technical import TechView

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 9, 11, 3, tzinfo=IST)
EXP = (NOW.date() + timedelta(days=7)).isoformat()
N = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))
n = lambda x: math.exp(-x * x / 2) / math.sqrt(2 * math.pi)


def bs(kind, S, K, t, iv):
    d1 = (math.log(S / K) + 0.5 * iv * iv * t) / (iv * math.sqrt(t)); d2 = d1 - iv * math.sqrt(t)
    px = S * N(d1) - K * N(d2) if kind == "CE" else K * N(-d2) - S * N(-d1)
    return px, (N(d1) if kind == "CE" else N(d1) - 1), n(d1) / (S * iv * math.sqrt(t))


def make_chain(spot=24000.0, iv=0.14, spread=0.006, oi=50_000, vol=20_000, exp=EXP, dte=7, step=50):
    cs = []
    for k in range(int(spot - 1500), int(spot + 1500) + 1, step):
        for kind in ("CE", "PE"):
            px, d, g = bs(kind, spot, k, dte / 365, iv)
            if px < 1:
                continue
            h = max(px * spread / 2, 0.05)
            cs.append(OptionContract(f"NIFTY{exp}{k}{kind}", kind, float(k), ltp=round(px, 2), bid=round(px - h, 2), ask=round(px + h, 2),
                                     oi=oi, volume=vol, iv=iv * 100, delta=d, gamma=g))
    return Chain("NIFTY", exp, spot, cs, NOW.astimezone(timezone.utc))


MASTER = InstrumentMaster(pd.DataFrame([dict(exchange="NSE", trading_symbol="X", underlying_symbol="NIFTY", instrument_type="CE", segment="FNO",
                                             expiry_date=EXP, strike_price=24000, lot_size=65, tick_size=0.05, freeze_quantity=1801,
                                             buy_allowed=1, sell_allowed=1, is_reserved=0)]))
OK = ResearchVerdict(underlying="NIFTY", blocked=False)


def view(direction="UP", spot=24000.0, inv=23900.0, move=400.0):
    return TechView(direction, 70, inv if direction != "RANGE" else None, expected_move=move, spot=spot, trigger="breakout")


def sel(v=None, ivr=20.0, chains=None, cfg=None, verdict=OK):
    cfg = cfg or OptCfg(min_rr_after_costs=1.0)
    return select(v or view(), verdict, chains or {EXP: make_chain()}, NOW, cfg, ivr, MASTER), cfg


def test_defaults_to_no_trade_on_every_upstream_refusal():
    assert "NO_TRADE" in sel(view("NO_TRADE"))[0].rejections[0]
    blocked = ResearchVerdict(underlying="NIFTY", blocked=True, reasons=["ban"])
    assert "research gate" in sel(verdict=blocked)[0].rejections[0]
    assert "IV rank unavailable" in sel(ivr=None)[0].rejections[0]
    assert "no-trade band" in sel(ivr=47.0)[0].rejections[0]
    assert sel(view("RANGE"), ivr=20.0)[0].plan is None


def test_low_iv_up_picks_a_liquid_call_in_the_delta_band_with_derived_stop():
    d, _ = sel()
    p = d.plan
    assert p and p.structure == "LONG_OPTION" and p.legs[0].kind == "CE" and 0.45 <= p.legs[0].delta <= 0.65
    assert p.legs[0].side == "BUY" and p.legs[0].price >= p.entry_net - 0.05            # pays the ask
    assert p.stop_net < p.entry_net < p.target_net and p.target_net - p.entry_net == pytest.approx(2 * (p.entry_net - p.stop_net), abs=0.02)
    assert p.dte == 7 and p.lot == 65


def test_down_view_uses_puts():
    p = sel(view("DOWN", inv=24100.0))[0].plan
    assert p.legs[0].kind == "PE" and -0.65 <= p.legs[0].delta <= -0.45


def test_high_iv_directional_is_a_defined_risk_debit_spread():
    p = sel(ivr=80.0)[0].plan
    assert p.structure == "DEBIT_SPREAD" and [l.side for l in p.legs] == ["BUY", "SELL"]
    assert p.legs[1].strike > p.legs[0].strike and p.max_loss_per_lot > 0 and p.max_profit_per_lot > 0


def test_range_high_iv_condor_has_long_wings_or_is_refused():
    d, cfg = sel(view("RANGE"), ivr=80.0, cfg=OptCfg(min_rr_after_costs=0.0))
    p = d.plan
    assert p and p.structure == "IRON_CONDOR" and sorted(l.side for l in p.legs) == ["BUY", "BUY", "SELL", "SELL"]
    buys = [l for l in p.legs if l.side == "BUY"]; sells = [l for l in p.legs if l.side == "SELL"]
    assert min(l.strike for l in buys) < min(l.strike for l in sells) and max(l.strike for l in buys) > max(l.strike for l in sells)


def test_condors_rarely_clear_the_1_5_reward_to_risk_gate():
    d, _ = sel(view("RANGE"), ivr=80.0, cfg=OptCfg())            # default gate 1.5
    assert d.plan is None and "reward:risk" in d.rejections[0]


def test_illiquid_or_wide_spread_or_greeks_missing_is_rejected():
    wide = make_chain(spread=0.2)
    assert sel(chains={EXP: wide})[0].plan is None
    thin = make_chain(oi=100)
    assert sel(chains={EXP: thin})[0].plan is None
    nog = make_chain()
    for c in nog.contracts: c.delta = 0.0
    assert sel(chains={EXP: nog})[0].plan is None


def test_too_close_expiry_and_stale_chain_are_refused():
    near = (NOW.date() + timedelta(days=1)).isoformat()
    assert "days to expiry" in sel(chains={near: make_chain(exp=near, dte=1)})[0].rejections[0]
    old = make_chain(); old.ts = NOW.astimezone(timezone.utc) - timedelta(seconds=30)
    assert "older than 5s" in sel(chains={EXP: old})[0].rejections[0]


def test_unreachable_target_vs_expected_move_is_refused():
    assert "expected move" in sel(view(move=15.0))[0].rejections[0]


def test_reward_risk_gate_uses_costs_and_spread():
    cheap, _ = sel(cfg=OptCfg(min_rr_after_costs=0.0))
    harsh, _ = sel(cfg=OptCfg(min_rr_after_costs=0.0, costs=OptionCosts().scaled(1.5)))
    assert harsh.plan.rr_after_costs < cheap.plan.rr_after_costs
    wide = make_chain(spread=0.03)
    w = sel(chains={EXP: wide}, cfg=OptCfg(min_rr_after_costs=0.0))[0].plan
    assert w and w.rr_after_costs < cheap.plan.rr_after_costs


def test_sizing_never_exceeds_budget_and_never_rounds_up():
    cfg = OptCfg(min_rr_after_costs=0.0, capital=1_500_000)
    p = sel(cfg=cfg)[0].plan
    ok = lambda plan, lots: {"ok": True, "required": 5000.0}
    r = size(p, cfg, 1_500_000, ok)
    assert r.plan and r.plan.lots == 1 and r.plan.max_loss_per_lot * r.plan.lots <= r.plan.risk_budget + 1e-6
    tiny = OptCfg(min_rr_after_costs=0.0, capital=50_000)       # the user's Rs 50k: 1% = Rs 500, one NIFTY lot risks ~Rs 14k worst-case
    p2 = sel(cfg=tiny)[0].plan
    assert size(p2, tiny, 50_000, ok).plan is None and "budget" in size(p2, tiny, 50_000, ok).rejections[0]
    two = OptCfg(min_rr_after_costs=0.0, capital=50_000, risk_pct=2.0)
    assert size(sel(cfg=two)[0].plan, two, 50_000, ok).plan is None          # even at the 2% ceiling
    big = OptCfg(min_rr_after_costs=0.0, capital=3_000_000, max_lots=1)
    assert size(sel(cfg=big)[0].plan, big, 3_000_000, ok).plan.lots == 1          # capped by max_lots, not by budget


def test_sizing_fails_closed_on_margin_cash_and_missing_check():
    cfg = OptCfg(min_rr_after_costs=0.0, capital=1_500_000)
    p = sel(cfg=cfg)[0].plan
    assert "margin" in size(p, cfg, 1_500_000, lambda a, b: {"ok": False, "reason": "insufficient margin"}).rejections[0]
    assert "cash" in size(p, cfg, 100.0, lambda a, b: {"ok": True}).rejections[0]
    assert "not provided" in size(p, cfg, 1_500_000, None).rejections[0]
    assert "freeze" in size(p, cfg, 1_500_000, lambda a, b: {"ok": True}, max_order_qty=10).rejections[0]


def test_risk_ceiling_is_enforced_in_config():
    with pytest.raises(ValueError):
        OptCfg(risk_pct=2.5)
    with pytest.raises(ValueError):
        OptCfg(risk_pct=0)


def test_naked_short_is_refused_by_default_and_without_every_condition():
    assert "refused" in naked_short().rejections[0]
    assert "typed confirmation" in naked_short(enabled=True, margin_ok=True, max_loss_cap=5000).rejections[0]


def test_iv_rank():
    h = [10 + i * 0.1 for i in range(100)]
    assert iv_rank(15.0, h) == pytest.approx(50.5, abs=1) and iv_rank(15.0, h[:10]) is None and iv_rank(0, h) is None


def test_discipline_blocks_adding_revenge_and_loss_streaks():
    t = lambda pnl, mins: {"underlying": "NIFTY", "pnl": pnl, "closed_at": NOW - timedelta(minutes=mins)}
    assert discipline("NIFTY", NOW, ["NIFTY"], [])[0].startswith("already positioned")
    assert "cooling off" in discipline("NIFTY", NOW, [], [t(-500, 10)])[0]
    assert discipline("NIFTY", NOW, [], [t(-500, 120)]) == []
    assert any("consecutive" in w for w in discipline("BANKNIFTY", NOW, [], [t(-1, 200), t(-1, 150)]))
    assert discipline("NIFTY", NOW, [], [t(300, 10)]) == []
