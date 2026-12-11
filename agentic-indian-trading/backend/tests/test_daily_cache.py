from datetime import datetime
from zoneinfo import ZoneInfo
import pandas as pd
from app.market_data.daily_cache import DailyBarCache, last_settled_session
from app.market_data.groww_live import GrowwLive

IST = ZoneInfo("Asia/Kolkata")

def bars(start, n):
    idx = pd.bdate_range(start, periods=n, tz=IST)
    return pd.DataFrame({"open": 1.0, "high": 2.0, "low": 0.5, "close": range(1, n + 1), "volume": 10}, index=idx)

def test_settled_session():
    assert last_settled_session(datetime(2026, 12, 11, 10, 0, tzinfo=IST)).isoformat() == "2026-12-10"      # Friday morning -> Thursday
    assert last_settled_session(datetime(2026, 12, 11, 16, 0, tzinfo=IST)).isoformat() == "2026-12-11"      # after close -> today
    assert last_settled_session(datetime(2026, 12, 12, 12, 0, tzinfo=IST)).isoformat() == "2026-12-11"      # Saturday -> Friday

def test_fetches_once_then_serves_from_disk_and_only_asks_for_the_gap(tmp_path):
    now = datetime(2026, 12, 11, 16, 0, tzinfo=IST); calls = []
    c = DailyBarCache(tmp_path, clock=lambda: now)
    def fetch(days): calls.append(days); return bars("2026-11-02", 30)
    df, stale = c.get("TCS", fetch); assert not stale and calls == [730] and df.index[-1].date().isoformat() == "2026-12-11"
    df2, stale2 = c.get("TCS", fetch); assert not stale2 and calls == [730]                         # up to date: zero calls
    later = datetime(2026, 12, 14, 16, 0, tzinfo=IST); c.clock = lambda: later
    c.get("TCS", lambda d: (calls.append(d), bars("2026-12-09", 4))[1]); assert calls[-1] < 30        # small tail request

def test_feed_failure_serves_stale_disk_copy_not_nothing(tmp_path):
    now = datetime(2026, 12, 11, 16, 0, tzinfo=IST); c = DailyBarCache(tmp_path, clock=lambda: now)
    c.get("TCS", lambda d: bars("2026-11-02", 25))                      # last bar 2026-12-04 -> out of date by 12-11
    def boom(d): raise RuntimeError("The rate limit for the Groww API has been exceeded.")
    df, stale = c.get("TCS", boom)
    assert stale and df is not None and "rate limit" in c.stale["TCS"]
    n = []; c.get("TCS", lambda d: (n.append(1), boom(d))[1]); assert n == []                        # cool-down: does not hammer the feed
    assert c.get("NEVER", boom) == (None, False)

def test_connect_backoff_grows_and_rate_limit_floors_at_five_minutes():
    t = {"now": 0.0}
    def factory(): raise RuntimeError("The rate limit for the Groww API has been exceeded.")
    g = GrowwLive(factory, retry_secs=60.0, clock=lambda: t["now"])
    assert g._api() is None and g._next_try >= 300.0
    t["now"] = g._next_try + 1; g._api(); assert g._next_try - t["now"] >= 300.0 and g._fails == 2
    g2 = GrowwLive(lambda: (_ for _ in ()).throw(RuntimeError("network")), retry_secs=60.0, clock=lambda: t["now"])
    g2._api(); d1 = g2._next_try - t["now"]; t["now"] = g2._next_try + 1; g2._api(); d2 = g2._next_try - t["now"]
    assert d2 == 2 * d1
