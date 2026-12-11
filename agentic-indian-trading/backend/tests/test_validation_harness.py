import json
import math
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from app.brokers.base import OrderRequest
from app.optionsagent.forward import FillRecord, go_live_report, slippage_report
from app.optionsagent.replay import BtCfg, ReplayBroker, Snap, make_snap, run_backtest
from app.optionsagent.study import run_study
from app.optionsagent.synthetic import SynthMarket
from app.validation.stats import TrialLog, deflated_sharpe, expected_max_sharpe, expectancy_ci, gate, pbo_cscv, purged_splits

IST = ZoneInfo("Asia/Kolkata")
T0 = datetime(2026, 12, 4, 10, 0, tzinfo=IST)


# ---------------- statistics ----------------
def test_expectancy_ci_brackets_the_truth_and_flags_noise():
    rng = np.random.default_rng(0)
    e = expectancy_ci(rng.normal(0.3, 1.0, 400))
    assert e.lo > 0 and e.lo < 0.3 < e.hi
    z = expectancy_ci(rng.normal(0.0, 1.0, 400))
    assert z.lo < 0 < z.hi
    assert expectancy_ci([1.0]).lo == -math.inf                      # one trade proves nothing


def test_deflated_sharpe_penalises_many_trials():
    rng = np.random.default_rng(1)
    x = rng.normal(0.12, 1, 300)
    one, many = deflated_sharpe(x, 1), deflated_sharpe(x, 500, trial_sharpes=rng.normal(0, 0.06, 500))
    assert one["dsr"] > many["dsr"] and many["sr0"] > 0.1
    assert expected_max_sharpe(1, 1.0) == 0.0 and expected_max_sharpe(1000, 0.01) > expected_max_sharpe(10, 0.01)
    assert deflated_sharpe([1, 2, 3], 1)["dsr"] == 0.0               # too few observations


def test_pbo_about_half_on_noise_and_near_zero_with_a_real_edge():
    rng = np.random.default_rng(2)
    noise = np.mean([pbo_cscv(rng.normal(0, 1, (320, 30)), 8)["pbo"] for _ in range(30)])
    assert 0.3 < noise < 0.7
    P = rng.normal(0, 1, (320, 30)); P[:, 3] += 0.3
    assert pbo_cscv(P, 8)["pbo"] < 0.1
    assert math.isnan(pbo_cscv(np.zeros((4, 3)), 8)["pbo"])


def test_purged_walk_forward_never_leaks_across_the_boundary():
    n, purge, emb = 200, 10, 5
    seen = set()
    for train, test in purged_splits(n, 5, purge, emb):
        assert not set(train) & set(test)
        assert all(not (test[0] - purge <= j < test[0]) for j in train) and all(not (test[-1] < j <= test[-1] + emb) for j in train)
        seen |= set(test)
    assert seen == set(range(n))


def test_trial_log_counts_every_variant_and_detects_edits(tmp_path):
    t = TrialLog(tmp_path / "trials.jsonl")
    assert t.count() == 0
    for i in range(5):
        assert t.register_once(f"v{i}", {"x": i}) == (i + 1, True)
    assert t.register_once("v0", {"x": 0}) == (1, False)              # re-running an identical variant is not a new trial
    for i in range(5):
        t.register(f"v{i}:result", {"x": i}, {"sharpe": 0.1 * i})     # results annotate trials; they are not trials
    assert t.count() == 5 and t.verify() and len(t.sharpes()) == 5
    lines = (tmp_path / "trials.jsonl").read_text().splitlines()
    d = json.loads(lines[2]); d["metrics"]["sharpe"] = 9.9; lines[2] = json.dumps(d)
    (tmp_path / "trials.jsonl").write_text("\n".join(lines) + "\n")
    assert not t.verify()                                            # a cherry-picked / edited history is caught


def test_gate_requires_everything_and_history():
    good = list(np.random.default_rng(3).normal(0.5, 1, 400))
    g = gate(good, good, 3, [0.1, 0.2, 0.3], history_days=800, regimes=3, pbo=0.2)
    assert g.passed, g.failing()
    assert "history_days" in gate(good, good, 3, [0.1, 0.2], 90, 3, 0.2).failing()
    assert "expectancy_1.5x_costs_ci_low>0" in gate(good, list(np.zeros(400) - 0.1), 3, [0.1, 0.2], 800, 3, 0.2).failing()
    assert "pbo" in gate(good, good, 3, [0.1, 0.2], 800, 3, None).failing()


# ---------------- replay broker ----------------
def snaps_for(seq):
    out = []
    for i, (b, a) in enumerate(seq):
        ch = type("C", (), {})()
        out.append(Snap(T0 + timedelta(minutes=i), {}, {"OPT": (b, a)}, {"NIFTY": 24000.0}))
    return out


def test_fills_only_at_quoted_touch_never_mid_and_latency_uses_a_later_quote():
    sn = snaps_for([(99.0, 101.0), (110.0, 112.0)])
    b = ReplayBroker(sn, 100_000, latency=0)
    o = b.get_order(b.place_order(OrderRequest("OPT", "BUY", 65, "LIMIT", price=102.0)))
    assert o.avg_price == 101.0 and o.status == "COMPLETE"            # the ask, not the 100 mid, not the 102 limit
    b2 = ReplayBroker(sn, 100_000, latency=1)
    assert b2.get_order(b2.place_order(OrderRequest("OPT", "BUY", 65, "LIMIT", price=102.0))).status == "OPEN"     # price ran away: no fill
    assert b2.get_order(b2.place_order(OrderRequest("OPT", "SELL", 65, "LIMIT", price=109.0))).avg_price == 110.0


def test_stress_widens_the_spread_both_ways():
    sn = snaps_for([(99.0, 101.0)])
    for stress, buy, sell in ((1.0, 101.0, 99.0), (1.5, 101.5, 98.5)):
        b = ReplayBroker(sn, 1e6, latency=0, stress=stress)
        assert b.get_order(b.place_order(OrderRequest("OPT", "BUY", 1, "LIMIT", price=200.0))).avg_price == pytest.approx(buy)
        assert b.get_order(b.place_order(OrderRequest("OPT", "SELL", 1, "LIMIT", price=1.0))).avg_price == pytest.approx(sell)


def test_oco_stop_is_a_stop_limit_that_does_not_fill_through_a_gap():
    sn = snaps_for([(100.0, 101.0), (97.8, 98.5), (60.0, 61.0)])
    b = ReplayBroker(sn, 1e6, latency=0)
    b.place_order(OrderRequest("OPT", "BUY", 65, "LIMIT", price=101.0))
    pid = b.place_protection("OPT", "SELL", 65, 98.0, 130.0)
    b.advance(1)
    assert b.get_protection(pid).status == "COMPLETE" and b.get_protection(pid).avg_price == pytest.approx(97.8)     # triggered, limit 97.51 is marketable
    b.pos["OPT"] = 65
    pid2 = b.place_protection("OPT", "SELL", 65, 98.0, 130.0)
    b.advance(2)                                                       # gapped to 60, far below the 97.51 stop limit
    assert b.get_protection(pid2).status == "TRIGGER PENDING"          # the exchange stop did NOT save us


# ---------------- end-to-end harness ----------------
@pytest.fixture(scope="module")
def noise_study(tmp_path_factory):
    m = SynthMarket(days=8, trend=0.0, seed=5)
    sn = m.snapshots()
    tl = TrialLog(tmp_path_factory.mktemp("t") / "trials.jsonl")
    rep = run_study("noise", {"trend": 0.0}, sn, m.master, m.bars_fn, m.iv_hist_fn, BtCfg(), None, tl, history_days=8, regimes=1)
    return m, sn, tl, rep


def test_study_registers_the_trial_first_and_never_passes_on_noise_or_short_history(noise_study):
    m, sn, tl, rep = noise_study
    assert tl.count() == 1 and rep["trial_log_intact"] and rep["variant"] == 1
    assert rep["gate"]["passed"] is False and "history_days" in rep["gate"]["failing"] and "trades" in rep["gate"]["failing"]
    assert any("not replayed" in n for n in rep["notes"])


def test_backtest_accounting_identity_cash_equals_booked_gross(noise_study):
    m, sn, _, _ = noise_study
    r = run_backtest(sn, m.master, m.bars_fn, m.iv_hist_fn, BtCfg())
    assert r.cash_delta == pytest.approx(sum(t["gross"] for t in r.trades) + r.unwind_gross, abs=0.05)      # every rupee is accounted for
    assert r.pnl == pytest.approx(sum(t["pnl"] for t in r.trades) + r.unwind_pnl, abs=0.05)


def test_harness_has_no_lookahead_in_bars(noise_study):
    m, *_ = noise_study
    now = m.days[3] and datetime.combine(m.days[3], datetime.min.time().replace(hour=11, minute=0), tzinfo=IST)
    daily, m15, m5 = m.bars_fn("NIFTY", now)
    assert m5.index[-1] < now and m15.index[-1] < now and daily.index[-1].date() < now.date()


# ---------------- forward test / go-live ----------------
def test_slippage_is_measured_against_the_model():
    f = [FillRecord(date(2026, 12, 1), "A", "BUY", 65, 100.0, 101.0), FillRecord(date(2026, 12, 1), "A", "SELL", 65, 120.0, 119.0)]
    s = slippage_report(f)
    assert s["n"] == 2 and s["mean_slip"] == 1.0 and s["total_rs"] == 130.0


def test_go_live_report_is_all_or_nothing_and_never_enables_anything():
    d0 = date(2026, 1, 1)
    r = list(np.random.default_rng(4).normal(0.4, 1, 80))
    fills = [FillRecord(d0, "A", "BUY", 65, 100.0, 100.5)] * 10
    ok = go_live_report(True, r, d0, d0 + timedelta(days=60), fills, model_slip_pct=0.6, halts_unresolved=0, reconcile_mismatches_last_30d=0)
    assert ok.ready_for_one_lot_live
    for kw in (dict(validation_gate_passed=False), dict(forward_last=d0 + timedelta(days=30)), dict(halts_unresolved=1),
               dict(reconcile_mismatches_last_30d=2), dict(model_slip_pct=0.2), dict(forward_r=list(np.random.default_rng(4).normal(0.0, 1, 80)))):
        args = dict(validation_gate_passed=True, forward_r=r, forward_first=d0, forward_last=d0 + timedelta(days=60), fills=fills, model_slip_pct=0.6,
                    halts_unresolved=0, reconcile_mismatches_last_30d=0); args.update(kw)
        assert not go_live_report(**args).ready_for_one_lot_live, kw
