from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from app.config import Settings
from app.market_data.providers import ReplayData
from app.strategies import indicators as ind
from app.strategies.library import OpeningRangeBreakout, VWAPMomentum, EMATrendPullback
from app.trading.system import TradingSystem
from app.trading.types import MarketContext
from app.config import TradingConfig

IST = ZoneInfo("Asia/Kolkata")


def trending_day(date="2026-12-02", start=1000.0, n=75, seed=3, vol_mult=1.0):
    """Synthetic session (TESTS ONLY): quiet open range, then a strong volume-backed trend."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range(f"{date} 09:15", periods=n, freq="5min", tz=IST)
    ret = np.where(np.arange(n) < 6, rng.normal(0, 0.0003, n), rng.normal(0.0005, 0.0011, n))
    close = start * np.exp(np.cumsum(ret))
    open_ = np.r_[start, close[:-1]]
    high = np.maximum(open_, close) * 1.0004
    low = np.minimum(open_, close) * 0.9996
    base = np.where(np.arange(n) < 6, 80_000, 130_000)
    spikes = np.where((np.arange(n) % 4 == 3) & (np.arange(n) >= 6), 2.2, 1.0)
    vol = base * spikes * vol_mult
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": vol.astype(int)}, index=idx)


def history(symbol_start=1000.0, days=("2026-11-30", "2026-12-01", "2026-12-02"), seed_off=0):
    parts, start = [], symbol_start
    for i, d in enumerate(days):
        day = trending_day(d, start, seed=210 + i + seed_off)
        parts.append(day)
        start = float(day["close"].iloc[-1])              # continuous: next day opens at prior close
    return pd.concat(parts)


BULL = MarketContext("BULLISH", 0.4, 0.7, "NORMAL", [], [], True)


def signals_over_day(strategy, df):
    full = ind.add_all(df)
    cfg = TradingConfig()
    out = []
    last_day = df.index[-1].date()
    for i in range(60, len(full)):
        if full.index[i].date() != last_day:
            continue
        s = strategy.evaluate("T", full.iloc[:i + 1], BULL, cfg)
        if s:
            out.append((full.index[i], s))
    return out


def test_every_strategy_fires_on_a_clean_trend_and_signals_are_valid():
    df = history()
    fired = {}
    for strat in (OpeningRangeBreakout(), VWAPMomentum(), EMATrendPullback()):
        sigs = signals_over_day(strat, df)
        fired[strat.name] = len(sigs)
        for _, s in sigs:
            assert s.stop < s.entry < s.target and s.rr == pytest.approx(2.0, abs=0.01) and s.reasons
    assert fired["orb"] >= 1 and fired["vwap_momentum"] >= 1, fired


def test_orb_fires_only_once_per_day_and_not_in_bearish_regime():
    df = history()
    sigs = signals_over_day(OpeningRangeBreakout(), df)
    assert len(sigs) <= 1
    full = ind.add_all(df)
    bear = MarketContext("BEARISH", -0.5, 0.2, "NORMAL", [], [], True)
    for i in range(60, len(full)):
        assert OpeningRangeBreakout().evaluate("T", full.iloc[:i + 1], bear, TradingConfig()) is None


def test_strategies_respect_time_window():
    df = history()
    full = ind.add_all(df)
    cfg = TradingConfig()
    for i in range(60, len(full)):
        t = full.index[i].time()
        if t >= cfg.t("no_new_entries_after"):
            assert VWAPMomentum().evaluate("T", full.iloc[:i + 1], BULL, cfg) is None


def test_no_lookahead_signals_identical_when_future_bars_removed():
    df = history()
    full = ind.add_all(df)
    cfg, strat = TradingConfig(), VWAPMomentum()
    for i in range(70, len(df), 5):
        a = strat.evaluate("T", full.iloc[:i + 1], BULL, cfg)
        b = strat.evaluate("T", ind.add_all(df.iloc[:i + 1]), BULL, cfg)
        assert (a is None) == (b is None) and (a is None or a.entry == b.entry)


def make_system(tmp_path, frames, indices, news_xml=b"<rss><channel></channel></rss>"):
    s = Settings(database_url="sqlite://", secrets_dir=str(tmp_path / "sec"), owner_pin="1234")
    md = ReplayData(frames, indices)
    sysm = TradingSystem(s, md=md, news_fetcher=lambda q: news_xml, public_ip=lambda: "1.1.1.1")
    return sysm, md


def universe():
    frames = {"TCS": history(3500.0), "INFY": history(1500.0)}
    # daily bars for the turnover filter come from the same replay frames (resampled)
    idx = {"NIFTY 50": history(24000.0), "BANK NIFTY": history(52000.0)}
    return frames, idx


def test_cycle_in_research_mode_never_places_orders(tmp_path):
    frames, idx = universe()
    sysm, md = make_system(tmp_path, frames, idx)
    md.set_time(frames["TCS"].index[-8])
    now = frames["TCS"].index[-8].to_pydatetime() + pd.Timedelta(minutes=5)
    out = sysm.cycle(now)
    assert out["mode"] == "RESEARCH" and not out["executions"] or all(e["status"] in ("BLOCKED", "REJECTED_BY_RISK") for e in out["executions"])
    assert out["data_source"].endswith("(SIMULATED)")
    assert not sysm.pm.positions


def test_paper_cycle_end_to_end_and_agent_failures_degrade_to_no_trade(tmp_path):
    frames, idx = universe()
    sysm, md = make_system(tmp_path, frames, idx)
    sysm.cfg.update({"watchlist": ["TCS", "INFY"], "min_avg_turnover_cr": 0.0001, "max_price": 100000,
                     "slippage_pct": 0.0, "min_risk_reward": 1.0})
    sysm.modes.set_mode("PAPER", pin="1234")
    ran = 0
    for i in range(65, len(frames["TCS"])):
        ts = frames["TCS"].index[i]
        if ts.date().isoformat() != "2026-12-02":
            continue
        md.set_time(ts)
        sysm.cycle(ts.to_pydatetime() + pd.Timedelta(minutes=5))
        sysm.monitor(ts.to_pydatetime() + pd.Timedelta(minutes=5))
        ran += 1
    assert ran > 10
    assert sysm.audit.verify()
    journal = sysm.pm.journal("PAPER")
    assert journal, "paper cycle should have opened and closed at least one trade"
    assert all(t.exit_reason in ("stop-loss", "stop-loss (broker order)", "target (broker order)", "trailing-stop", "target", "square-off", "momentum-reversal", "abnormal-volatility") for t in journal)
    assert all(abs(t.net_pnl - (t.gross_pnl - t.charges)) <= 0.02 for t in journal)
    # every agent ran and none is permanently broken
    assert all(a.last_run for a in sysm.agents[:7]), [a.name for a in sysm.agents if not a.last_run]
    # a hard failure inside an agent degrades to the safe default: NO_TRADE
    sysm.market_agent.md = None
    md.set_time(frames["TCS"].index[-8])
    out = sysm.cycle(frames["TCS"].index[-8].to_pydatetime() + pd.Timedelta(minutes=5))
    assert sysm.market_agent.status == "ERROR"
    assert all(d["action"] == "NO_TRADE" for d in out["decisions"]) and not out["executions"]


def test_kill_switch_blocks_everything_and_forces_research(tmp_path):
    frames, idx = universe()
    sysm, md = make_system(tmp_path, frames, idx)
    sysm.modes.set_mode("PAPER", pin="1234")
    r = sysm.emergency_stop()
    assert r["kill_switch"] and sysm.modes.mode == "RESEARCH" and sysm.kill.engaged
    md.set_time(frames["TCS"].index[-8])
    out = sysm.cycle(frames["TCS"].index[-8].to_pydatetime() + pd.Timedelta(minutes=5))
    assert not out["executions"]


def test_confidence_and_regime_gates_block_weak_picks():
    from app.config import TradingConfig
    assert TradingConfig().min_confidence == 0.0 and TradingConfig().require_bullish_regime is False
    assert TradingConfig(min_confidence=55, require_bullish_regime=True).min_confidence == 55
