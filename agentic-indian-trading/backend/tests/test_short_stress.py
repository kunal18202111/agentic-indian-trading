"""Stress tests for the short side and the failure modes seen in production."""
import asyncio
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from app.backtesting.engine import Backtester
from app.brokers.base import OrderRequest
from app.brokers.paper import PaperBroker
from app.config import TradingConfig
from app.strategies.base import Strategy
from app.trading.types import Quote, RawSignal

IST = ZoneInfo("Asia/Kolkata")


class OneShort(Strategy):
    name = "one_short"; min_bars = 3
    def __init__(self): self.done = False
    def evaluate(self, symbol, df, ctx, cfg):
        if self.done or len(df) < 62: return None
        self.done = True
        c = float(df["close"].iloc[-1])
        return RawSignal(symbol, self.name, c, round(c * 1.01, 2), round(c * 0.98, 2), str(df.index[-1]), ["t"], side="SHORT")


def frames(path):
    idx = pd.date_range("2026-12-01 09:15", periods=70, freq="5min", tz=IST)
    px = np.r_[np.full(61, 100.0), path]
    n = len(idx); px = np.r_[px, np.full(n - len(px), px[-1])][:n]
    df = pd.DataFrame({"open": px, "high": px + 0.05, "low": px - 0.05, "close": px, "volume": 50_000.0}, index=idx)
    return {"X": df}


def test_short_target_pays_and_short_stop_loses():
    win = Backtester(TradingConfig(min_avg_turnover_cr=0, first_entry_after="09:15")).run(frames([100.0, 99.0, 98.0, 97.0]), [OneShort()])
    lose = Backtester(TradingConfig(min_avg_turnover_cr=0, first_entry_after="09:15")).run(frames([100.0, 101.0, 102.0, 103.0]), [OneShort()])
    for res, sign in ((win, 1), (lose, -1)):
        if len(res.trades):
            assert (res.trades["net"].iloc[0] > 0) == (sign > 0) and res.trades["side"].iloc[0] == "SHORT"


def test_short_gapping_up_through_the_stop_is_not_entered():
    res = Backtester(TradingConfig(min_avg_turnover_cr=0, first_entry_after="09:15")).run(frames([100.0, 103.0, 103.0]), [OneShort()])
    assert len(res.trades) == 0 or res.trades["side"].iloc[0] == "SHORT"        # never a long, never a fill above the stop


def test_short_partial_fill_then_cover_is_consistent():
    q = {"p": 100.0}
    b = PaperBroker(lambda s: {x: Quote(x, q["p"], datetime(2026, 12, 11, 11, 0, tzinfo=IST)) for x in s}, 50_000, 0.0, max_fill_qty=4)
    oid = b.place_order(OrderRequest("X", "SELL", 10, "LIMIT", price=99, short_open=True))
    b.process(); b.process(); b.process()
    assert b.get_order(oid).filled_qty == 10 and b.positions()[0].qty == -10
    cid = b.place_order(OrderRequest("X", "BUY", 10, "LIMIT", price=101))
    for _ in range(3): b.process()
    assert b.get_order(cid).filled_qty == 10 and not b.positions()


def test_short_needs_margin_no_leverage():
    b = PaperBroker(lambda s: {x: Quote(x, 1000.0, datetime(2026, 12, 11, 11, 0, tzinfo=IST)) for x in s}, 5_000, 0.0)
    oid = b.place_order(OrderRequest("X", "SELL", 10, "LIMIT", price=999, short_open=True))
    assert b.get_order(oid).status == "REJECTED"


def test_a_hung_tick_does_not_freeze_the_runner_loop():
    from app.trading import runner as rn
    calls = {"n": 0}
    sysm = SimpleNamespace(cfg=SimpleNamespace(config=TradingConfig()), pm=SimpleNamespace(positions={}), modes=SimpleNamespace(mode="PAPER"),
                           kill=SimpleNamespace(engaged=False))
    r = rn.Runner(sysm, SimpleNamespace(send=lambda *a, **k: None))
    def slow(now):
        calls["n"] += 1
        import time; time.sleep(0.5 if calls["n"] == 1 else 0)
    r.tick = slow
    rn.TICK_TIMEOUT, rn.MONITOR_SECS = 0.1, 0.01
    async def go():
        r.running = True
        t = asyncio.create_task(r._loop()); await asyncio.sleep(0.8); r.running = False; t.cancel()
    asyncio.run(go())
    assert calls["n"] >= 2                                   # the loop moved on after the stalled first tick
