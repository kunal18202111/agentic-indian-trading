"""Intraday (MIS) equity charges on NSE, Zerodha-style. Rates are approximations of the published
schedule and can change: verify against Zerodha's brokerage page before trusting P&L to the rupee."""
from __future__ import annotations

BROKERAGE_PCT = 0.03 / 100
BROKERAGE_CAP = 20.0
STT_SELL_PCT = 0.025 / 100
EXCH_TXN_PCT = 0.00297 / 100
SEBI_PCT = 10 / 1e7
STAMP_BUY_PCT = 0.003 / 100
GST_PCT = 0.18


def charges(side: str, qty: int, price: float) -> float:
    v = qty * price
    brokerage = min(BROKERAGE_CAP, v * BROKERAGE_PCT)
    stt = v * STT_SELL_PCT if side.upper() == "SELL" else 0.0
    exch = v * EXCH_TXN_PCT
    sebi = v * SEBI_PCT
    stamp = v * STAMP_BUY_PCT if side.upper() == "BUY" else 0.0
    gst = GST_PCT * (brokerage + exch + sebi)
    return round(brokerage + stt + exch + sebi + stamp + gst, 4)


def round_trip(qty: int, entry: float, exit_: float) -> float:
    return charges("BUY", qty, entry) + charges("SELL", qty, exit_)


def round_trip_short(qty: int, entry: float, exit_: float) -> float:
    return charges("SELL", qty, entry) + charges("BUY", qty, exit_)
