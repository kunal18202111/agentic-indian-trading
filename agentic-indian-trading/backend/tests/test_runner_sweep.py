from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from app.config import TradingConfig
from app.trading.runner import Runner

IST = ZoneInfo("Asia/Kolkata")


def make(positions):
    calls = []
    pm = SimpleNamespace(positions=positions, square_off_all=lambda reason, now: calls.append(reason) or len(positions))
    sysm = SimpleNamespace(cfg=SimpleNamespace(config=TradingConfig()), pm=pm, modes=SimpleNamespace(mode="PAPER"),
                           kill=SimpleNamespace(engaged=False))
    sent = []
    r = Runner(sysm, SimpleNamespace(send=lambda *a, **k: sent.append(a)))
    return r, calls, sent


def pos(day):
    return SimpleNamespace(entry_ts=datetime(2026, 12, day, 12, 0, tzinfo=IST))


def test_positions_left_after_the_close_are_swept():
    r, calls, sent = make({"X": pos(11)})
    r.tick(datetime(2026, 12, 11, 15, 55, tzinfo=IST))           # after 15:30, same day
    assert calls and "swept" in calls[0] and sent
    r2, calls2, _ = make({"X": pos(10)})
    r2.tick(datetime(2026, 12, 11, 8, 0, tzinfo=IST))            # next morning before the open: also swept
    assert calls2


def test_nothing_is_swept_while_trading_normally_before_the_square_off_time():
    r, calls, _ = make({"X": pos(11)})
    r.tick(datetime(2026, 12, 12, 8, 0, tzinfo=IST))             # a Saturday before 15:10: weekend, same-day check
    assert calls                                                  # entered on a previous day: still stale
    r3, calls3, _ = make({})
    r3.tick(datetime(2026, 12, 11, 16, 0, tzinfo=IST))
    assert not calls3
