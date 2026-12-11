"""Hard risk limits. The LLM and the strategy cannot bypass these."""
import json
import os
from datetime import date

import config

STATE = "state.json"        # open positions + per-day counters
KILL = "KILL"               # create this file to stop all new orders


def load() -> dict:
    s = json.load(open(STATE)) if os.path.exists(STATE) else {}
    s.setdefault("positions", {})
    if s.get("day") != str(date.today()):
        s["day"], s["new_today"] = str(date.today()), 0
    return s


def save(s: dict):
    json.dump(s, open(STATE, "w"), indent=2)


def check_new_order(s: dict, symbol: str, qty: int, price: float, planned: float):
    """Returns (ok, reason)."""
    if os.path.exists(KILL):
        return False, "KILL file present"
    if qty < 1:
        return False, "quantity is 0"
    if symbol in s["positions"]:
        return False, "already holding this stock"
    if s["new_today"] >= config.MAX_NEW_PER_DAY:
        return False, f"max {config.MAX_NEW_PER_DAY} new trades per day reached"
    if len(s["positions"]) >= config.MAX_OPEN:
        return False, f"max {config.MAX_OPEN} open positions reached"
    if abs(price - planned) / planned * 100 > config.MAX_DRIFT_PCT:
        return False, f"price moved more than {config.MAX_DRIFT_PCT}% from plan"
    exposure = sum(p["qty"] * p["entry"] for p in s["positions"].values())
    if exposure + qty * price > config.CAPITAL * config.MAX_TOTAL_EXPOSURE_PCT / 100:
        return False, "total exposure limit"
    if qty * price > config.CAPITAL * config.MAX_POSITION_PCT / 100 * 1.01:
        return False, "position size limit"
    return True, "ok"


def daily_loss_hit(s: dict, ltp: dict) -> bool:
    """Unrealised loss on open positions beyond the daily cap -> stop trading."""
    pnl = sum((ltp.get(k, p["entry"]) - p["entry"]) * p["qty"]
              for k, p in s["positions"].items())
    return pnl <= -config.CAPITAL * config.DAILY_LOSS_PCT / 100
