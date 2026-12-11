from datetime import datetime
from zoneinfo import ZoneInfo

from app.market_data.groww_live import GrowwLive, parse_quote

IST = ZoneInfo("Asia/Kolkata")


class FakeG:
    EXCHANGE_NSE, EXCHANGE_BSE, SEGMENT_CASH = "NSE", "BSE", "CASH"

    def __init__(self, quotes=None, fail=None):
        self.quotes, self.fail, self.calls = quotes or {}, fail, 0

    def get_quote(self, exchange, segment, trading_symbol):
        self.calls += 1
        if self.fail:
            raise self.fail
        if (exchange, trading_symbol) not in self.quotes:
            raise ValueError("unknown symbol")
        return self.quotes[(exchange, trading_symbol)]

    def get_ltp(self, segment, exchange_trading_symbols):
        self.ltp_calls = getattr(self, "ltp_calls", 0) + 1
        keys = (exchange_trading_symbols,) if isinstance(exchange_trading_symbols, str) else exchange_trading_symbols
        return {k: 100.0 + i for i, k in enumerate(keys)}


NIFTY = {"last_price": 25921.80, "day_change": 202.35, "day_change_perc": 0.79,
         "ohlc": {"open": 25590.35, "high": 25950.0, "low": 25560.0, "close": 25719.45}, "last_trade_time": 1765440000000}


def test_change_is_vs_previous_close_not_open():
    sn = parse_quote(NIFTY)
    assert round(sn.change_pct, 2) == 0.79 and round(sn.prev_close, 2) == 25719.45
    assert round((25921.80 / 25590.35 - 1) * 100, 2) == 1.30      # the old, wrong "vs open" figure differs


def test_derives_from_prev_close_when_change_fields_missing():
    sn = parse_quote({"last_price": 110.0, "ohlc": {"close": 100.0}})
    assert round(sn.change_pct, 2) == 10.0 and sn.change == 10.0


def test_bad_payloads_return_none():
    assert parse_quote({}) is None and parse_quote({"last_price": 0}) is None and parse_quote(None) is None
    assert parse_quote({"last_price": float("nan")}) is None


def test_index_symbol_fallback_is_remembered():
    g = FakeG({("NSE", "INDIA VIX"): {**NIFTY, "last_price": 14.85, "day_change": 0.33}})   # first candidate INDIAVIX fails
    live = GrowwLive(lambda: g)
    assert "INDIA VIX" in live.index_snaps(["INDIA VIX"])
    before = g.calls
    live.index_snaps(["INDIA VIX"])
    assert g.calls == before                                      # second poll uses ONE get_ltp call, no more get_quote probing


def test_unknown_index_is_skipped_not_hammered():
    g = FakeG({})
    live = GrowwLive(lambda: g)
    assert live.index_snaps(["SENSEX"]) == {}
    n = g.calls
    live.index_snaps(["SENSEX"])
    assert g.calls == n                                           # cooled down


def test_connect_failure_is_contained_and_retried_later():
    t = [0.0]
    attempts = []

    def factory():
        attempts.append(1)
        raise RuntimeError("approval pending")
    live = GrowwLive(factory, retry_secs=60, clock=lambda: t[0])
    assert live.index_snaps(["NIFTY 50"]) == {} and live.quotes(["TCS"]) == {}
    assert len(attempts) == 1 and "approval pending" in live.last_error
    t[0] = 61
    live.index_snaps(["NIFTY 50"])
    assert len(attempts) == 2


def test_api_error_does_not_raise():
    live = GrowwLive(lambda: FakeG(fail=RuntimeError("boom")))
    assert live.stock_snaps(["TCS"]) == {} and "boom" in live.last_error


def test_quotes_batch_and_source_label():
    syms = [f"S{i}" for i in range(60)]
    g = FakeG({("NSE", s): {"last_price": 100.0, "day_change": 1.0, "ohlc": {"close": 99.0}} for s in syms})
    live = GrowwLive(lambda: g)
    assert len(live.quotes(syms)) == 60                           # first pass: one full quote each (learns previous close)
    q = live.quotes(syms)                                         # then ONE get_ltp call per 50 symbols
    assert len(q) == 60 and all(x.source == "groww-live" for x in q.values()) and g.ltp_calls == 2


def test_fast_path_keeps_previous_close_basis():
    g = FakeG({("NSE", "NIFTY"): NIFTY})
    live = GrowwLive(lambda: g)
    live.index_snaps(["NIFTY 50"])
    g.get_ltp = lambda segment, exchange_trading_symbols: {"NSE_NIFTY": 25950.0}
    sn = live.index_snaps(["NIFTY 50"])["NIFTY 50"]
    assert round(sn.change_pct, 2) == round((25950.0 / 25719.45 - 1) * 100, 2)


def test_historical_candles_chunked_and_parsed():
    class H(FakeG):
        CANDLE_INTERVAL_MIN_5 = "5"
        n = 0

        def get_historical_candles(self, **kw):
            H.n += 1
            return {"candles": [["2026-12-10T09:15:00", 1, 2, 0.5, 1.5, 10, None], ["2026-12-10T09:20:00", 1.5, 2, 1, 1.8, 20, None]]}
    live = GrowwLive(lambda: H())
    df = live.candles("NSE", "NIFTY", "5m", 70)                   # 70 days -> 3 requests of <=30 days
    assert H.n == 3 and list(df.columns) == ["open", "high", "low", "close", "volume"] and len(df) == 2


def test_call_budget_is_enforced():
    g = FakeG({("NSE", "NIFTY"): NIFTY})
    live = GrowwLive(lambda: g, clock=lambda: 0.0)
    for _ in range(400):
        live.index_snaps(["NIFTY 50"])
    assert g.calls <= 220
