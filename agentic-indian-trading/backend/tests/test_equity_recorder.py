from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import pandas as pd
from app.recording.equity import EquityRecorder, equity_quality_report, flag_quote, load_quotes, load_universe
from app.recording.recorder import Store
from app.trading.types import Quote

IST = ZoneInfo("Asia/Kolkata")
T = datetime(2026, 12, 9, 10, 0, tzinfo=IST)           # Wednesday

def mk(tmp_path, quotes=None, fail=False):
    def gq(syms):
        if fail: raise RuntimeError("boom")
        return {s: (quotes or {}).get(s, Quote(s, 100.0, T, 99.9, 100.1)) for s in syms}
    def gb(s):
        idx = pd.date_range("2026-12-09 09:15", periods=6, freq="1min", tz=IST)
        return pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1}, index=idx)
    return EquityRecorder(Store(tmp_path), gq, gb, ["AAA", "BBB"])

def test_records_quotes_bars_and_reads_back(tmp_path):
    r = mk(tmp_path); r.tick(T); r.tick(T + timedelta(minutes=6), force=True)
    q = load_quotes(Store(tmp_path), T.date(), T.date())
    assert set(q.symbol) == {"AAA", "BBB"} and (q[q.cap_ts == q.cap_ts.min()].flag.fillna("") == "").all()
    assert (q[q.cap_ts > q.cap_ts.min()].flag == "stale").all()          # the same quote 6 minutes later is correctly flagged stale
    assert r.stats["bar_rows"] == 10                                  # 5 closed bars per symbol; the forming bar is skipped

def test_outside_session_records_nothing_and_errors_never_raise(tmp_path):
    r = mk(tmp_path); r.tick(datetime(2026, 12, 12, 10, 0, tzinfo=IST))      # Saturday
    assert r.stats["quote_rows"] == 0
    r2 = mk(tmp_path / "b", fail=True); r2.tick(T)
    assert r2.stats["errors"] >= 1 and r2.stats["quote_rows"] == 0

def test_bad_quotes_are_kept_and_flagged(tmp_path):
    bad = {"AAA": Quote("AAA", 100.0, T, 100.5, 100.0), "BBB": Quote("BBB", 100.0, T - timedelta(minutes=10), None, None)}
    r = mk(tmp_path, bad); r.tick(T, force=True)
    q = load_quotes(Store(tmp_path), T.date(), T.date()).set_index("symbol")
    assert "crossed" in q.loc["AAA", "flag"] and "noquote" in q.loc["BBB", "flag"] and "stale" in q.loc["BBB", "flag"]

def test_quality_report_needs_coverage(tmp_path):
    r = mk(tmp_path); r.tick(T, force=True)
    rep = equity_quality_report(Store(tmp_path), T.date(), ["AAA", "BBB"])
    assert not rep["ok"] and rep["quotes"]["coverage"] < 0.85
    assert equity_quality_report(Store(tmp_path / "empty"), T.date(), ["AAA"])["problem"] == "nothing recorded"

def test_universe_loader(tmp_path):
    p = tmp_path / "u.txt"; p.write_text("# c\nabc\nDEF # x\n\nabc\n")
    assert load_universe(p) == ["ABC", "DEF"]

def test_heartbeat_and_watchdog_rules(tmp_path):
    import importlib.util, json
    r = mk(tmp_path); hb = tmp_path / "hb.json"
    r.tick(T); r.heartbeat(hb, T)
    d = json.loads(hb.read_text()); assert d["quote_rows"] == 2 and d["progress_at"] and d["in_session"]
    spec = importlib.util.spec_from_file_location("wd", "scripts/watchdog.py"); wd = importlib.util.module_from_spec(spec); spec.loader.exec_module(wd)
    assert wd.evaluate_recorder(d, T + timedelta(seconds=30)) == []
    assert any("heartbeat" in x for x in wd.evaluate_recorder(d, T + timedelta(minutes=5)))               # stale heartbeat
    r.heartbeat(hb, T + timedelta(minutes=20)); d2 = json.loads(hb.read_text())                           # alive, but no new quotes
    assert any("no quotes" in x for x in wd.evaluate_recorder(d2, T + timedelta(minutes=20, seconds=5)))
    assert wd.evaluate_recorder(None, T)
