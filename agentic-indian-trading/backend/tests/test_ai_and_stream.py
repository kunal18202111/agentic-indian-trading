"""Tests for the real-time Upstox stream, the AI analyst (shadow / gate), the paper-trial report and NaN-safe JSON."""
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd

from app.agents.llm import OpenAICompatLLM
from app.agents.llm_analyst import LLMAnalyst, parse_review
from app.market_data.upstox_stream import UpstoxStream, parse_feed
from app.market_data.upstox_live import UpstoxLive

from test_upstox_live import MASTER, quote
from test_workflow import make_system, universe

IST = ZoneInfo("Asia/Kolkata")
T0 = 1765510200000            # a millisecond epoch (IST session time)


def feed(key, ltp, cp=None, bid=None, ask=None, vtt=None, ltt=T0, index=False):
    body = {"ltpc": {"ltp": ltp, "ltt": str(ltt), "cp": cp}}
    if bid:
        body["marketLevel"] = {"bidAskQuote": [{"bidP": bid, "askP": ask, "bidQ": "5", "askQ": "5"}]}
    if vtt is not None:
        body["vtt"] = str(vtt)
    return {"type": "live_feed", "feeds": {key: {"fullFeed": {("indexFF" if index else "marketFF"): body}}}, "currentTs": str(ltt)}


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


# ---------------------------------------------------------------- stream
def test_parse_feed_reads_full_index_and_ltpc_shapes_and_skips_garbage():
    t = parse_feed(feed("NSE_EQ|A", 101.5, 100.0, 101.4, 101.6, 5000), 1.0)[0]
    assert (t.ltp, t.prev_close, t.bid, t.ask, t.vtt) == (101.5, 100.0, 101.4, 101.6, 5000) and round(t.change_pct, 6) == 1.5
    assert t.ltt.tzinfo is not None
    ix = parse_feed(feed("NSE_INDEX|Nifty 50", 24000.0, 23900.0, index=True), 1.0)[0]
    assert ix.key == "NSE_INDEX|Nifty 50" and ix.ltp == 24000.0
    plain = parse_feed({"feeds": {"NSE_EQ|B": {"ltpc": {"ltp": 50, "cp": 49}}}}, 1.0)[0]
    assert plain.ltp == 50
    assert parse_feed({"feeds": {"X": {"ltpc": {"ltp": 0}}, "Y": "junk"}}, 1.0) == [] and parse_feed({"type": "market_info"}, 1.0) == []


def test_stream_ticks_expire_when_socket_is_silent_and_bars_build_from_ticks():
    clk = Clock()
    st = UpstoxStream("tok", decoder=lambda b: {}, clock=clk)
    st.connected = True
    st.on_decoded(feed("NSE_EQ|A", 100.0, 99.0, vtt=1000))
    assert st.tick("NSE_EQ|A", 5).ltp == 100.0
    clk.t += 3
    st.on_decoded(feed("NSE_EQ|A", 101.0, 99.0, vtt=1600, ltt=T0 + 20_000))
    st.on_decoded(feed("NSE_EQ|A", 99.5, 99.0, vtt=1900, ltt=T0 + 70_000))      # next minute
    bars = st.minute_bars("NSE_EQ|A")
    assert len(bars) == 2 and (bars[0].open, bars[0].high, bars[0].close) == (100.0, 101.0, 101.0) and bars[0].volume == 600
    clk.t += 30                                                                   # no messages for 30 s: stream unhealthy
    assert not st.healthy() and st.tick("NSE_EQ|A") is None
    st.connected = False
    assert st.status()["connected"] is False


def test_stream_disabled_without_decoder_never_raises():
    st = UpstoxStream("tok", decoder=None)
    st._decode = None
    st.ensure(["NSE_EQ|A"])                      # no thread, no error
    assert not st.enabled and st.tick("NSE_EQ|A") is None


def test_upstox_live_prefers_fresh_stream_ticks_and_falls_back_to_rest():
    clk = Clock()
    st = UpstoxStream("tok", decoder=lambda b: {}, clock=clk)
    st.ensure = lambda keys: None                # no real socket in tests
    st.connected = True
    calls = []

    def get(url, headers, params):
        calls.append(params)
        return {"data": {"NSE_EQ:TCS": quote(3500.0, 35.0, tok="NSE_EQ|INE467B01029")}}

    live = UpstoxLive("tok", http_get=get, fetch_bytes=lambda u: MASTER, stream=st, clock=clk)
    st.on_decoded(feed("NSE_EQ|INE002A01018", 1400.0, 1380.0, 1399.9, 1400.1))
    q = live.quotes(["RELIANCE", "TCS"])
    assert q["RELIANCE"].source == "upstox-stream" and q["RELIANCE"].ltp == 1400.0 and q["RELIANCE"].bid == 1399.9
    assert q["TCS"].source == "upstox-live" and len(calls) == 1 and "INE002A01018" not in calls[0]["instrument_key"]
    assert live.refresh_interval(50) == 1.0 and live.stream_status()["healthy"]


def test_candles_merge_history_with_todays_intraday_bars():
    def bars(day, n):
        idx = pd.date_range(f"{day} 09:15", periods=n, freq="5min", tz=IST)
        return [[ts.isoformat(), 10, 11, 9, 10.5, 100, 0] for ts in reversed(idx)]
    urls = []

    def get(url, headers, params):
        urls.append(url)
        return {"data": {"candles": bars("2026-12-12", 6) if "/intraday/" in url else bars("2026-12-11", 75)}}

    live = UpstoxLive("tok", http_get=get, fetch_bytes=lambda u: MASTER)
    df = live.candles("NSE", "RELIANCE", "5m", 5)
    assert df.index[-1].date().isoformat() == "2026-12-12" and len(df) == 81 and df.index.is_monotonic_increasing
    assert any("/intraday/" in u for u in urls)
    live._candle_cache = {k: v for k, v in live._candle_cache.items() if k[0] == "hist"}   # expire the merged entry only
    urls.clear()
    live.candles("NSE", "RELIANCE", "5m", 5)
    assert len(urls) == 1 and "/intraday/" in urls[0]                                      # history served from its long cache


# ---------------------------------------------------------------- AI analyst
def test_parse_review_handles_think_blocks_fences_and_clamps_authority():
    r = parse_review('<think>let me see {"verdict":"APPROVE"}</think>```json\n{"verdict":"reduce","confidence":0.7,"size_multiplier":5,'
                     '"reasons_for":["trend"],"reasons_against":"late","risk_flags":[],"summary":"ok"}\n```', "m", 10)
    assert r.ok and r.verdict == "REDUCE" and r.confidence == 70.0 and r.size_multiplier == 0.9 and r.reasons_against == ["late"]
    assert parse_review('{"verdict":"APPROVE","confidence":80,"size_multiplier":0.1}').size_multiplier == 1.0   # approve = full size
    assert parse_review('{"verdict":"REJECT","confidence":90}').size_multiplier == 0.0
    assert not parse_review('{"verdict":"BUY MORE"}').ok and not parse_review("no json here").ok and not parse_review(None).ok
    assert parse_review('{"verdict":"APPROVE","confidence":"NaN"}').confidence == 0.0


def test_openai_compat_sends_json_mode_and_reasoning_effort_only_to_gpt_oss():
    seen = []

    def post(url, body, timeout):
        seen.append((body, timeout))
        return {"choices": [{"message": {"content": '{"verdict":"REJECT","confidence":60}'}}]}
    llm = OpenAICompatLLM("http://x/v1", "gpt-oss:20b", "medium", post=post)
    assert LLMAnalyst(llm, "gpt-oss:20b").review({"proposal": {}}, timeout_s=7).verdict == "REJECT"
    body, timeout = seen[0]
    assert body["reasoning_effort"] == "medium" and body["response_format"] == {"type": "json_object"} and timeout == 7
    OpenAICompatLLM("http://x/v1", "mistral:7b", post=post).complete("hi", json_mode=False)
    assert "reasoning_effort" not in seen[1][0] and "response_format" not in seen[1][0]


class FakeLLM:
    def __init__(self, reply):
        self.reply, self.calls, self.last_error = reply, 0, None

    def explain(self, prompt):
        return None

    def complete(self, prompt, system="", max_tokens=600, json_mode=False, timeout_s=None):
        self.calls += 1
        assert json.loads(prompt.split("\n", 1)[1])["proposal"]["symbol"]      # the model sees the proposal as JSON
        return self.reply


def _run_paper_day(sysm, md, frames):
    for i in range(65, len(frames["TCS"])):
        ts = frames["TCS"].index[i]
        if ts.date().isoformat() != "2026-12-02":
            continue
        md.set_time(ts)
        sysm.cycle(ts.to_pydatetime() + timedelta(minutes=5))
        sysm.monitor(ts.to_pydatetime() + timedelta(minutes=5))


def _setup(tmp_path, reply, llm_mode):
    frames, idx = universe()
    sysm, md = make_system(tmp_path, frames, idx)
    sysm.cfg.update({"watchlist": ["TCS", "INFY"], "min_avg_turnover_cr": 0.0001, "max_price": 100000, "slippage_pct": 0.0,
                     "min_risk_reward": 1.0, "llm_mode": llm_mode})
    fake = FakeLLM(reply)
    sysm.analyst.llm, sysm.analyst.model_name = fake, "fake-model"
    sysm.modes.set_mode("PAPER", pin="1234")
    return sysm, md, frames, fake


def test_gate_mode_reject_blocks_every_entry_and_is_recorded(tmp_path):
    from app.database.models import LLMReviewRow
    sysm, md, frames, fake = _setup(tmp_path, '{"verdict":"REJECT","confidence":90,"size_multiplier":0,"reasons_against":["fighting VWAP"],"summary":"no"}', "gate")
    _run_paper_day(sysm, md, frames)
    assert fake.calls > 0 and not sysm.pm.journal("PAPER") and not sysm.pm.positions
    with sysm.db.session() as s:
        rows = s.query(LLMReviewRow).all()
        assert rows and all(r.effect == "vetoed" and r.verdict == "REJECT" and r.context["proposal"]["entry"] for r in rows)


def test_shadow_mode_records_but_never_changes_trades(tmp_path):
    sysm, md, frames, fake = _setup(tmp_path, '{"verdict":"REJECT","confidence":95,"size_multiplier":0,"summary":"would block"}', "shadow")
    _run_paper_day(sysm, md, frames)
    assert fake.calls > 0 and sysm.pm.journal("PAPER"), "shadow mode must not block the rules' trades"
    from app.compliance.paper_trial import report
    rep = report(sysm.db, sysm.cfg.config)
    assert rep["metrics"]["trades"] == len(sysm.pm.journal("PAPER")) and rep["ai"]["trades_ai_would_block"] >= 1
    blocked = rep["ai"]["by_verdict"]["REJECT"]["net_pnl"] + rep["ai"]["by_verdict"]["LOW_CONFIDENCE"]["net_pnl"]
    assert abs(rep["ai"]["net_if_ai_gate_was_on"] - (rep["ai"]["net_all_trades"] - blocked)) < 0.02
    assert [c["name"] for c in rep["checks"]][0] == "trading days" and rep["ready_for_live_1_share"] is False


def test_gate_failure_falls_back_to_rules_or_blocks_per_config(tmp_path):
    sysm, md, frames, fake = _setup(tmp_path, None, "gate")              # model down: returns nothing
    _run_paper_day(sysm, md, frames)
    assert sysm.pm.journal("PAPER"), "llm_fail_mode=rules must keep trading on the rules"
    sysm2, md2, frames2, _ = _setup(tmp_path / "b", None, "gate")
    sysm2.cfg.update({"llm_fail_mode": "block"})
    _run_paper_day(sysm2, md2, frames2)
    assert not sysm2.pm.journal("PAPER")


def test_reduce_only_shrinks_quantity(tmp_path):
    import re
    from app.database.models import DecisionRow
    sysm, md, frames, _ = _setup(tmp_path, '{"verdict":"REDUCE","confidence":90,"size_multiplier":0.5}', "gate")
    _run_paper_day(sysm, md, frames)
    with sysm.db.session() as s:
        notes = [r for d in s.query(DecisionRow).filter(DecisionRow.risk_approved.is_(True)).all() for r in d.risk_reasons
                 if "AI analyst reduced size" in r]
    assert notes, "a REDUCE verdict must shrink approved quantities"
    for n in notes:
        a, b = map(int, re.search(r": (\d+) -> (\d+)", n).groups())
        assert b == int(a * 0.5) and b < a
    assert sysm.pm.journal("PAPER")


# ---------------------------------------------------------------- JSON safety
def test_api_responses_never_fail_on_nan():
    from app.api.app import SafeJSONResponse, json_safe
    import numpy as np
    body = SafeJSONResponse({"a": float("nan"), "b": [1.0, float("inf")], "c": np.float64("nan"), "d": np.int64(3)}).body
    assert json.loads(body) == {"a": None, "b": [1.0, None], "c": None, "d": 3}
    assert json_safe({"x": (1, float("-inf"))}) == {"x": [1, None]}


def test_paper_day_target_has_a_floor_even_if_stored_config_is_lower(tmp_path):
    from app.compliance.paper_trial import report
    frames, idx = universe()
    sysm, _ = make_system(tmp_path, frames, idx)
    sysm.cfg.update({"paper_min_days": 10, "paper_min_trades": 5})
    rep = report(sysm.db, sysm.cfg.config, sysm.golive)
    assert rep["target_days"] == 20 and rep["target_trades"] == 30
    ev = {e["name"]: e["detail"] for e in rep["golive"]["evidence"]}
    assert "need 28 / 20" in ev["paper_span"] and "need 30" in ev["paper_trades"]
