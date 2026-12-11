from datetime import datetime
from zoneinfo import ZoneInfo

from app.config import TradingConfig
from app.risk.engine import PortfolioState, RiskEngine
from app.trading.types import Position, Quote, RawSignal, TradeProposal

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 2, 10, 30, tzinfo=IST)     # a Wednesday


def proposal(entry=500.0, stop=495.0, target=512.0, **kw):
    sig = RawSignal("TCS", "orb", entry, stop, target, "bar", ["t"], atr=2.0)
    q = Quote("TCS", entry, NOW, bid=entry - 0.1, ask=entry + 0.1, source="test")
    return TradeProposal(sig, sector="IT", avg_turnover_cr=500, quote=q, **kw)


def state(**kw):
    return PortfolioState(cash=50_000, peak_equity=50_000, **kw)


def test_sizing_uses_risk_amount_and_floor():
    cfg = TradingConfig()
    d = RiskEngine().decide(proposal(), state(), cfg, NOW)
    # risk 0.5% of 50k = 250; per-share risk 5 -> 50 shares; deploy cap 25k/500 = 50
    assert d.approved and d.qty == 50


def test_deployment_cap_limits_qty():
    cfg = TradingConfig()
    d = RiskEngine().decide(proposal(entry=500, stop=499, target=502), state(), cfg, NOW)
    # risk would allow 250 shares but 50% deployment of 50k = 25k -> 50 shares; R:R after costs may reject
    assert d.qty in (0, 50)


def test_rejects_without_valid_stop():
    d = RiskEngine().decide(proposal(stop=500.0), state(), TradingConfig(), NOW)
    assert not d.approved and any("stop" in r for r in d.reasons)


def test_rejects_when_kill_engaged():
    d = RiskEngine().decide(proposal(), state(), TradingConfig(), NOW, kill_engaged=True)
    assert not d.approved and d.halt


def test_daily_loss_limit_halts():
    st = state(realized_today=-600)           # limit is 1% of 50k = 500
    d = RiskEngine().decide(proposal(), st, TradingConfig(), NOW)
    assert not d.approved and d.halt


def test_max_positions_and_duplicate():
    pos = lambda s: Position(s, "orb", 10, 100, 95, 110, NOW, 95, sector="X")
    st = state(positions=[pos("AAA"), pos("BBB")])
    d = RiskEngine().decide(proposal(), st, TradingConfig(), NOW)
    assert not d.approved and any("max concurrent" in r for r in d.reasons)
    st2 = state(positions=[pos("TCS")])
    d2 = RiskEngine().decide(proposal(), st2, TradingConfig(), NOW)
    assert not d2.approved and any("duplicate" in r for r in d2.reasons)


def test_stale_quote_and_wide_spread_and_session():
    p = proposal(); p.quote.ts = datetime(2026, 12, 2, 10, 20, tzinfo=IST)     # 10 minutes old: stale even for paper
    assert not RiskEngine().decide(p, state(), TradingConfig(), NOW).approved
    p2 = proposal(); p2.quote.bid, p2.quote.ask = 499, 502
    assert not RiskEngine().decide(p2, state(), TradingConfig(), NOW).approved
    late = datetime(2026, 12, 2, 14, 45, tzinfo=IST)
    p3 = proposal(); p3.quote.ts = late
    assert not RiskEngine().decide(p3, state(), TradingConfig(), late).approved


def test_weekend_rejected():
    sat = datetime(2026, 12, 5, 10, 30, tzinfo=IST)
    p = proposal(); p.quote.ts = sat
    assert not RiskEngine().decide(p, state(), TradingConfig(), sat).approved


def test_no_funds_means_no_trade():
    st = PortfolioState(cash=100, peak_equity=50_000)
    d = RiskEngine().decide(proposal(), st, TradingConfig(), NOW)
    assert not d.approved


def test_live_requires_circuit_data():
    d = RiskEngine().decide(proposal(), state(), TradingConfig(), NOW, live=True)
    assert not d.approved and any("circuit" in r for r in d.reasons)


def test_poor_reward_risk_after_costs_rejected():
    d = RiskEngine().decide(proposal(entry=500, stop=495, target=503), state(), TradingConfig(), NOW)
    assert not d.approved


def test_config_ceilings():
    import pytest
    for bad in ({"leverage_enabled": True}, {"overnight_enabled": True}, {"capital": 500_000},
                {"square_off_time": "15:20"}):
        with pytest.raises(Exception):
            TradingConfig(**bad)
