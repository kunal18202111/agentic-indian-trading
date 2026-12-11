"""Edit these values. All money is in INR."""

WATCHLIST = [
    "RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK",
    "SBIN", "BHARTIARTL", "ITC", "LT", "TATAMOTORS",
]

CAPITAL = 200000            # total trading capital (Rs 2 lakh)
RISK_PER_TRADE_PCT = 0.5    # max loss per trade as % of capital
MAX_POSITION_PCT = 20.0     # max capital in one stock
ATR_SL_MULT = 1.5           # stop-loss = entry - 1.5 x ATR

BUY_SCORE = 5               # total score (technical + news) needed for BUY
AVOID_SCORE = -3            # at or below this: avoid / exit

# Screener
SCREEN_TOP = 25                 # how many top-momentum stocks go to the BUY rules
MIN_TURNOVER_CR = 50.0          # min average daily traded value, Rs crore

# Live trading limits (risk.py enforces these)
MAX_NEW_PER_DAY = 2
MAX_OPEN = 5
MAX_TOTAL_EXPOSURE_PCT = 80.0   # of capital
DAILY_LOSS_PCT = 1.5            # stop new orders if open loss passes this
MAX_DRIFT_PCT = 1.0             # skip if price moved >1% from the planned entry
SL_LIMIT_BUFFER_PCT = 1.0       # stop-loss sell limit sits this far below trigger

NEWS_MODEL = "claude-haiku-5-5"   # used only if ANTHROPIC_API_KEY is set

# Platform risk limits (ARCHITECTURE.md section 9)
MODE = "PAPER"                  # RESEARCH | PAPER | LIVE (LIVE also needs GROWW_LIVE=1 and your explicit yes)
MIN_RR = 2.0                    # minimum reward:risk to T2 after costs
WEEKLY_DD_PCT = 3.0
MAX_DD_PCT = 8.0
