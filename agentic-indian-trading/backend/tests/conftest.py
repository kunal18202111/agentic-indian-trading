import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import numpy as np
import pandas as pd
import pytest

IST = "Asia/Kolkata"


@pytest.fixture(autouse=True)
def _hermetic_env(monkeypatch):
    """Tests must never reach a real LLM server or market-data feed just because the developer's .env enables them."""
    monkeypatch.setenv("LLM_PROVIDER", "none")
    monkeypatch.setenv("LIVE_DATA_PROVIDER", "auto")
    for k in ("UPSTOX_ACCESS_TOKEN", "GROWW_API_KEY", "ANGEL_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        monkeypatch.setenv(k, "")


def make_day(date="2026-12-01", n=75, start=1000.0, drift=0.0, vol=0.001, seed=1, base_vol=100_000):
    """Synthetic 5-minute session for TESTS ONLY (never used in trading paths)."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range(f"{date} 09:15", periods=n, freq="5min", tz=IST)
    ret = rng.normal(drift, vol, n)
    close = start * np.exp(np.cumsum(ret))
    open_ = np.r_[start, close[:-1]]
    high = np.maximum(open_, close) * (1 + rng.uniform(0, 0.0008, n))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, 0.0008, n))
    volume = (base_vol * rng.uniform(0.8, 1.2, n)).astype(int)
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": volume}, index=idx)


@pytest.fixture
def day():
    return make_day()
