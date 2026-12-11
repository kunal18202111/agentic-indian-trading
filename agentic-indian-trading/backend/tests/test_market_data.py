from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd

from app.market_data.providers import drop_forming_bar

IST = ZoneInfo("Asia/Kolkata")


def bars():
    idx = pd.date_range("2026-12-08 11:35", periods=4, freq="5min", tz=IST)      # 11:35, 11:40, 11:45, 11:50
    return pd.DataFrame({"open": 1, "high": 1, "low": 1, "close": 1, "volume": [200, 190, 180, 30]}, index=idx)


def test_forming_bar_is_dropped():
    out = drop_forming_bar(bars(), "5m", datetime(2026, 12, 8, 11, 52, tzinfo=IST))
    assert out.index[-1].strftime("%H:%M") == "11:45"             # the 11:50 bar is still forming


def test_completed_bar_is_kept():
    out = drop_forming_bar(bars(), "5m", datetime(2026, 12, 8, 11, 55, 10, tzinfo=IST))
    assert out.index[-1].strftime("%H:%M") == "11:50"


def test_daily_bars_untouched():
    d = bars()
    assert len(drop_forming_bar(d, "1d")) == len(d)
