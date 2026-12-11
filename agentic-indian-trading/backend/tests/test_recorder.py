from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd

from app.brokers.groww.fno import Chain, OptionContract
from app.recording.recorder import BarRecorder, ChainRecorder, Store, load_chain, quality_report, record_master

IST = ZoneInfo("Asia/Kolkata")
D = date(2026, 12, 9)                                   # a Wednesday
T0 = datetime(2026, 12, 9, 9, 20, tzinfo=IST)
EXP = date(2026, 12, 15)


def chain(spot=24000.0, crossed=False):
    cs = [OptionContract("NIFTYC", "CE", 24000, ltp=100, bid=99, ask=101, oi=10, iv=14, delta=.5),
          OptionContract("NIFTYP", "PE", 24000, ltp=90, bid=(95 if crossed else 89), ask=(90 if crossed else 91), oi=12, iv=15, delta=-.5)]
    return Chain("NIFTY", EXP.isoformat(), spot, cs)


def rec(tmp_path, fail=False, **kw):
    def gc(u, e):
        if fail: raise RuntimeError("403")
        return chain(**kw)
    return ChainRecorder(Store(tmp_path), gc, lambda u: [EXP], underlyings=["NIFTY"], n_expiries=1)


def test_snapshots_flush_and_read_back_point_in_time(tmp_path):
    r = rec(tmp_path)
    for i in range(3):
        r.tick(T0 + timedelta(minutes=i))
    r.tick(T0 + timedelta(minutes=6))                     # >= flush interval -> parts written
    df = load_chain(Store(tmp_path), D, D)
    assert len(df) == 8 and set(df.columns) >= {"cap_ts", "bid", "ask", "iv", "delta", "flag"}
    assert df["cap_ts"].is_monotonic_increasing and df[df.cap_ts <= pd.Timestamp(T0 + timedelta(minutes=1))].shape[0] == 4


def test_outside_session_records_nothing_and_errors_never_raise(tmp_path):
    r = rec(tmp_path)
    r.tick(datetime(2026, 12, 9, 7, 0, tzinfo=IST)); r.tick(datetime(2026, 12, 12, 11, 0, tzinfo=IST))   # pre-open, Saturday
    assert r.stats["snapshots"] == 0
    f = rec(tmp_path, fail=True)
    f.tick(T0)
    assert f.stats["errors"] == 1 and "403" in f.stats["last_error"]


def test_crossed_quotes_are_kept_and_flagged(tmp_path):
    r = rec(tmp_path, crossed=True); r.tick(T0, force=True)
    df = load_chain(Store(tmp_path), D, D)
    assert len(df) == 2 and df["flag"].fillna("").str.contains("crossed").sum() == 1


def test_quality_report_flags_gaps_and_poor_coverage(tmp_path):
    r = rec(tmp_path)
    for m in (0, 1, 2, 40):                              # a 38 minute hole
        r._last_snap = None; r.tick(T0 + timedelta(minutes=m), force=True)
    rep = quality_report(Store(tmp_path), D)
    s = rep["series"][f"NIFTY_{EXP}"]
    assert not rep["ok"] and s["max_gap_s"] == 38 * 60 and s["coverage"] < 0.05
    assert quality_report(Store(tmp_path), date(2026, 1, 1))["problem"] == "no chain data recorded"


def test_bar_recorder_dedupes_and_skips_the_forming_bar(tmp_path):
    idx = pd.date_range("2026-12-09 09:15", periods=5, freq="1min", tz=IST)
    df = pd.DataFrame({"open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "volume": 10}, index=idx)
    br = BarRecorder(Store(tmp_path), lambda s: df, ["NIFTY 50"])
    assert br.record(T0) == 4 and br.record(T0) == 0      # last bar still forming; nothing new second time
    assert len(Store(tmp_path).read("bars", D)) == 4


def test_master_snapshot_is_written_once_per_day(tmp_path):
    m = pd.DataFrame({"segment": ["FNO", "CASH"], "trading_symbol": ["A", "B"], "lot_size": [65, 1]})
    st = Store(tmp_path)
    assert record_master(st, m, D) and not record_master(st, m.assign(lot_size=75), D)
    assert pd.read_csv(tmp_path / "master" / f"{D}.csv.gz")["lot_size"].tolist() == [65]
