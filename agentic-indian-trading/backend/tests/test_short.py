from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from app.brokers.base import OrderRequest
from app.brokers.paper import PaperBroker
from app.config import TradingConfig
from app.portfolio.exit_rules import evaluate_exit
from app.risk.engine import PortfolioState, RiskEngine
from app.trading.types import Position, Quote, RawSignal, TradeProposal

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 10, 11, 0, tzinfo=IST)


def feed(px):
    return lambda syms: {s: Quote(s, px["p"], NOW) for s in syms}


def test_paper_broker_short_then_cover_profits_when_price_falls():
    px = {"p": 100.0}
    b = PaperBroker(feed(px), capital=50_000, slippage_pct=0)
    b.place_order(OrderRequest("X", "SELL", 10, "LIMIT", price=99, short_open=True))
    assert b.positions()[0].qty == -10
    px["p"] = 98.0
    b.place_order(OrderRequest("X", "BUY", 10, "LIMIT", price=99))
    assert not b.positions()
    assert b.realized > 15 and b.cash > 50_000          # sold 100, bought back 98 -> +20 less charges


def test_stray_sell_cannot_open_a_short():
    b = PaperBroker(feed({"p": 100.0}), capital=50_000, slippage_pct=0)
    oid = b.place_order(OrderRequest("X", "SELL", 5, "LIMIT", price=99))
    assert b.get_order(oid).status == "REJECTED" and not b.positions()


def test_short_stop_buys_back_when_price_rises():
    px = {"p": 100.0}
    b = PaperBroker(feed(px), capital=50_000, slippage_pct=0)
    b.place_order(OrderRequest("X", "SELL", 10, "LIMIT", price=99, short_open=True))
    sid = b.place_order(OrderRequest("X", "BUY", 10, "SL", price=101.5, trigger_price=101))
    px["p"] = 101.2; b.process()
    assert b.get_order(sid).status == "COMPLETE" and not b.positions() and b.realized < 0


def test_short_position_math_and_exit_rules():
    p = Position("X", "breakdown_short", 10, 100.0, 101.0, 98.0, NOW, 101.0, side="SHORT", last_price=99.0, high_water=100.0)
    assert p.unrealised() == 10.0 and p.r == 1.0
    cfg = TradingConfig(target_stop_only=False)               # the legacy trailing rules, still available behind the flag
    assert evaluate_exit(p, 97.9, NOW, cfg).reason == "target"
    assert evaluate_exit(p, 101.1, NOW, cfg).reason == "stop-loss"
    d = evaluate_exit(p, 98.9, NOW, cfg)                      # +1.1R in favour -> stop moves down to breakeven
    assert not d.exit and d.new_stop == 100.0
    d = evaluate_exit(p, 98.9, NOW, TradingConfig())          # default: the stop never moves
    assert not d.exit and d.new_stop is None


def test_risk_engine_sizes_and_validates_shorts():
    sig = RawSignal("X", "breakdown_short", 100.0, 101.0, 97.0, "b", ["t"], side="SHORT")
    q = Quote("X", 100.0, NOW)
    cfg = TradingConfig(min_avg_turnover_cr=0)
    rd = RiskEngine().decide(TradeProposal(sig, quote=q, avg_turnover_cr=100), PortfolioState(cash=50_000), cfg, NOW)
    assert rd.approved and rd.qty > 0
    bad = RawSignal("X", "breakdown_short", 100.0, 99.0, 97.0, "b", ["t"], side="SHORT")   # stop below entry
    assert not RiskEngine().decide(TradeProposal(bad, quote=q, avg_turnover_cr=100), PortfolioState(cash=50_000), cfg, NOW).approved
    live = RiskEngine().decide(TradeProposal(sig, quote=q, avg_turnover_cr=100), PortfolioState(cash=50_000), cfg, NOW, live=True)
    assert not live.approved


def test_breakdown_strategy_fires_on_a_breakdown():
    from app.strategies.library import BreakdownShort
    from app.trading.types import MarketContext
    idx = pd.date_range(end="2026-12-10 13:00", periods=70, freq="5min", tz="Asia/Kolkata")
    close = np.r_[np.full(69, 100.0), 98.8]
    df = pd.DataFrame({"open": close + 0.1, "high": close + 0.2, "low": close - 0.2, "close": close, "volume": 1000.0,
                       "atr": 0.5, "vwap": 100.0, "ema9": np.r_[np.full(69, 100.0), 99.4], "ema20": 99.9, "ema50": 100.0,
                       "rsi": 35.0, "adx": 25.0, "rvol": 2.0}, index=idx)
    sig = BreakdownShort().evaluate("X", df, MarketContext("SIDEWAYS", data_ok=True), TradingConfig())
    assert sig and sig.side == "SHORT" and sig.stop > sig.entry > sig.target and sig.rr >= 2.0
    assert BreakdownShort().evaluate("X", df, MarketContext("BULLISH", data_ok=True), TradingConfig()) is None
    weak = df.copy(); weak["rvol"] = 0.8                      # no volume behind the break -> no short
    assert BreakdownShort().evaluate("X", weak, MarketContext("SIDEWAYS", data_ok=True), TradingConfig()) is None


def test_paper_broker_restore_recreates_positions_and_stops():
    px = {"p": 100.0}
    b = PaperBroker(feed(px), capital=50_000, slippage_pct=0)
    pos = [Position("L", "s", 10, 100.0, 99.0, 103.0, NOW, 99.0, last_price=100.0),
           Position("S", "s", 5, 100.0, 101.0, 97.0, NOW, 101.0, side="SHORT", last_price=100.0)]
    ids = b.restore(40_000, pos)
    assert {p.symbol: p.qty for p in b.positions()} == {"L": 10, "S": -5} and len(ids) == 2
    px["p"] = 98.5; b.process()
    assert b.get_order(ids["L"]).status == "COMPLETE"          # long stop at 99 triggers
    assert b.get_order(ids["S"]).status != "COMPLETE"


def test_paper_allows_older_quotes_but_live_does_not():
    sig = RawSignal("X", "breakdown_short", 100.0, 101.0, 97.0, "b", ["t"], side="SHORT")
    q = Quote("X", 100.0, datetime(2026, 12, 10, 10, 57, 0, tzinfo=IST))           # 3 minutes old: too stale even for paper
    cfg = TradingConfig(min_avg_turnover_cr=0)
    prop = TradeProposal(sig, quote=q, avg_turnover_cr=100)
    assert RiskEngine().decide(prop, PortfolioState(cash=50_000), cfg, NOW).approved is False
    q2 = Quote("X", 100.0, datetime(2026, 12, 10, 10, 59, 0, tzinfo=IST))           # 60s old: stale for paper AND live now
    for live in (False, True):
        d = RiskEngine().decide(TradeProposal(sig, quote=q2, avg_turnover_cr=100), PortfolioState(cash=50_000), cfg, NOW, live=live)
        assert not d.approved and any("stale" in r for r in d.reasons)
    q3 = Quote("X", 100.0, datetime(2026, 12, 10, 10, 59, 45, tzinfo=IST))          # 15s old: fine
    assert RiskEngine().decide(TradeProposal(sig, quote=q3, avg_turnover_cr=100), PortfolioState(cash=50_000), cfg, NOW).approved
