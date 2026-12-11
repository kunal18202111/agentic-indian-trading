"""Groww Trade API wrapper (pip install growwapi pyotp).

Built from Groww's public SDK docs. Anything the docs did not show is resolved
defensively and printed, so check the first run with ONE share before trusting it.
Default is DRY RUN: nothing is sent to Groww unless GROWW_LIVE=1.
"""
from __future__ import annotations

import os
import re
import time
from datetime import datetime, timedelta

import pandas as pd

import config


def login():
    """Read-only login. Credentials come from environment variables on YOUR server:
    GROWW_API_KEY  plus either  GROWW_API_SECRET  (needs daily approval on Groww)
                          or    GROWW_TOTP_SECRET (TOTP flow, no daily approval)."""
    from growwapi import GrowwAPI
    key = os.environ["GROWW_API_KEY"]
    if os.getenv("GROWW_TOTP_SECRET"):
        import pyotp
        code = pyotp.TOTP(os.environ["GROWW_TOTP_SECRET"]).now()
        token = GrowwAPI.get_access_token(api_key=key, totp=code)
    else:
        token = GrowwAPI.get_access_token(api_key=key,
                                          secret=os.environ["GROWW_API_SECRET"])
    return GrowwAPI(token)


def _daily_interval(g):
    names = [n for n in dir(g) if n.startswith("CANDLE_INTERVAL")]
    for n in names:
        u = n.upper()
        if "DAY" in u and "1" not in u.replace("CANDLE_INTERVAL", "").replace("DAY", "") \
                and "WEEK" not in u and "MONTH" not in u:
            return getattr(g, n)
    for n in names:
        if "DAY" in n.upper():
            return getattr(g, n)
    raise RuntimeError(f"No daily candle constant found. Available: {names}")


def fetch_daily(g, symbol: str, days: int = 800) -> pd.DataFrame:
    """Daily candles, fetched in 170-day windows (API limit is 180 for 1 day)."""
    interval = _daily_interval(g)
    end = datetime.now()
    start = end - timedelta(days=days)
    rows, cur = [], start
    while cur < end:
        nxt = min(cur + timedelta(days=170), end)
        resp = g.get_historical_candles(
            exchange=g.EXCHANGE_NSE, segment=g.SEGMENT_CASH,
            groww_symbol=f"NSE-{symbol}",
            start_time=cur.strftime("%Y-%m-%d %H:%M:%S"),
            end_time=nxt.strftime("%Y-%m-%d %H:%M:%S"),
            candle_interval=interval)
        rows += resp.get("candles", [])
        cur = nxt
        time.sleep(0.15)          # stay far below the 10/sec live-data limit
    if not rows:
        raise ValueError(f"No candles for {symbol}")
    df = pd.DataFrame(rows).iloc[:, :6]
    df.columns = ["time", "open", "high", "low", "close", "volume"]
    df["time"] = pd.to_datetime(df["time"])
    df = df.drop_duplicates("time").set_index("time").sort_index()
    df.index = df.index.normalize()
    return df.astype(float)


def _ref(symbol: str) -> str:
    """Order reference id: 8-20 alphanumeric characters."""
    clean = re.sub(r"[^A-Za-z0-9]", "", symbol)[:6]
    return f"{clean}{int(time.time() * 10) % 10**12}"[:20].ljust(8, "0")


def _tick(x: float) -> float:
    return round(round(x / 0.05) * 0.05, 2)


class Broker:
    def __init__(self, g, live: bool | None = None, product: str = "CNC"):
        self.g = g
        self.product = product          # "CNC" (delivery) or "MIS" (intraday)
        self.live = (os.getenv("GROWW_LIVE") == "1") if live is None else live

    def _prod(self):
        return getattr(self.g, "PRODUCT_" + self.product)

    def ltp(self, symbol: str) -> float:
        key = f"NSE_{symbol}"
        r = self.g.get_ltp(segment=self.g.SEGMENT_CASH, exchange_trading_symbols=key)
        v = r[key]
        return float(v["ltp"] if isinstance(v, dict) else v)

    def buy_limit(self, symbol: str, qty: int, price: float) -> str:
        price = _tick(price)
        if not self.live:
            print(f"[DRY RUN] BUY {qty} {symbol} LIMIT {price} CNC")
            return "DRY-" + _ref(symbol)
        g = self.g
        r = g.place_order(
            trading_symbol=symbol, quantity=qty, validity=g.VALIDITY_DAY,
            exchange=g.EXCHANGE_NSE, segment=g.SEGMENT_CASH, product=self._prod(),
            order_type=g.ORDER_TYPE_LIMIT, transaction_type=g.TRANSACTION_TYPE_BUY,
            price=price, order_reference_id=_ref(symbol))
        print("place_order response:", r)
        return r["groww_order_id"]

    def wait_fill(self, order_id: str, timeout=120) -> str:
        """Returns 'FILLED', 'REJECTED' or 'PENDING'. Raw status is always printed."""
        if order_id.startswith("DRY-"):
            return "FILLED"
        t0 = time.time()
        status = ""
        while time.time() - t0 < timeout:
            r = self.g.get_order_status(groww_order_id=order_id,
                                        segment=self.g.SEGMENT_CASH)
            status = str(r.get("order_status", "")).upper()
            print("order status:", status)
            if any(k in status for k in ("EXEC", "COMPLETE", "FILLED")):
                return "FILLED"
            if any(k in status for k in ("REJECT", "CANCEL", "FAIL")):
                return "REJECTED"
            time.sleep(3)
        return "PENDING"

    def cancel(self, order_id: str):
        if self.live and not order_id.startswith("DRY-"):
            return self.g.cancel_order(segment=self.g.SEGMENT_CASH,
                                       groww_order_id=order_id)

    def stop_loss_gtt(self, symbol: str, qty: int, sl: float) -> str:
        """GTT sell: when price falls to `sl`, a LIMIT sell goes in a little lower
        (buffer in config). In a big gap-down it may not fill: that is a real risk."""
        trig = _tick(sl)
        limit = _tick(sl * (1 - config.SL_LIMIT_BUFFER_PCT / 100))
        if not self.live:
            print(f"[DRY RUN] GTT SL {symbol} qty {qty} trigger {trig} limit {limit}")
            return "DRY-GTT-" + _ref(symbol)
        g = self.g
        r = g.create_smart_order(
            smart_order_type=g.SMART_ORDER_TYPE_GTT, reference_id=_ref(symbol),
            segment=g.SEGMENT_CASH, trading_symbol=symbol, exchange=g.EXCHANGE_NSE,
            quantity=qty, product_type=self._prod(), duration=g.VALIDITY_DAY,
            trigger_price=str(trig), trigger_direction=g.TRIGGER_DIRECTION_DOWN,
            order={"order_type": g.ORDER_TYPE_LIMIT, "price": str(limit),
                   "transaction_type": g.TRANSACTION_TYPE_SELL})
        print("create_smart_order response:", r)
        return r["smart_order_id"]

    def cancel_gtt(self, smart_order_id: str):
        if self.live and not smart_order_id.startswith("DRY-"):
            g = self.g
            return g.cancel_smart_order(segment=g.SEGMENT_CASH,
                                        smart_order_type=g.SMART_ORDER_TYPE_GTT,
                                        smart_order_id=smart_order_id)

    def sell_limit(self, symbol: str, qty: int, price: float) -> str:
        price = _tick(price)
        if not self.live:
            print(f"[DRY RUN] SELL {qty} {symbol} LIMIT {price} CNC")
            return "DRY-" + _ref(symbol)
        g = self.g
        r = g.place_order(
            trading_symbol=symbol, quantity=qty, validity=g.VALIDITY_DAY,
            exchange=g.EXCHANGE_NSE, segment=g.SEGMENT_CASH, product=self._prod(),
            order_type=g.ORDER_TYPE_LIMIT, transaction_type=g.TRANSACTION_TYPE_SELL,
            price=price, order_reference_id=_ref(symbol))
        print("place_order response:", r)
        return r["groww_order_id"]


def _interval_15m(g):
    names = [n for n in dir(g) if n.startswith("CANDLE_INTERVAL")]
    for n in names:
        u = n.upper()
        if "15" in u and "MIN" in u:
            return getattr(g, n)
    raise RuntimeError(f"No 15-minute candle constant found. Available: {names}")


def fetch_15m(g, symbol: str, days: int = 7) -> pd.DataFrame:
    """Recent 15-minute candles (naive IST timestamps -> localized by caller)."""
    end = datetime.now()
    resp = g.get_historical_candles(
        exchange=g.EXCHANGE_NSE, segment=g.SEGMENT_CASH,
        groww_symbol=f"NSE-{symbol}",
        start_time=(end - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S"),
        end_time=end.strftime("%Y-%m-%d %H:%M:%S"),
        candle_interval=_interval_15m(g))
    rows = resp.get("candles", [])
    if not rows:
        raise ValueError(f"No 15m candles for {symbol}")
    df = pd.DataFrame(rows).iloc[:, :6]
    df.columns = ["time", "open", "high", "low", "close", "volume"]
    df["time"] = pd.to_datetime(df["time"])
    return df.drop_duplicates("time").set_index("time").sort_index().astype(float)


def my_holdings(g) -> dict:
    """{SYMBOL: {'qty', 'avg'}} from your Groww demat holdings (read-only)."""
    out = {}
    r = g.get_holdings_for_user()
    for h in (r.get("holdings", []) if isinstance(r, dict) else r):
        sym = h.get("trading_symbol") or h.get("tradingSymbol")
        qty = float(h.get("quantity", 0) or 0)
        if sym and qty > 0:
            out[sym.upper()] = {"qty": qty, "avg": float(h.get("average_price", 0) or 0)}
    return out
