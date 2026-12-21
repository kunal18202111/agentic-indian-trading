"""Configuration.

Two layers, and ONLY these two (no other file holds capital/risk numbers):
  * Settings        - secrets and infrastructure from environment / .env (never editable from the UI).
  * TradingConfig   - financial parameters. Single source of truth, stored in the database,
                      editable from the dashboard through ConfigService (validated, audited).
"""
from __future__ import annotations

from datetime import time
from pathlib import Path
from functools import lru_cache
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Hard ceilings the dashboard cannot exceed (defence against a typo or a compromised UI).
CAPITAL_CEILING = 200_000.0
MAX_RISK_PER_TRADE_CEILING = 1.0
MAX_DEPLOYMENT_CEILING = 50.0
MAX_POSITIONS_CEILING = 5
MAX_ORDERS_PER_MIN_CEILING = 10      # stay under the exchange order-rate threshold for retail algos


ROOT = Path(__file__).resolve().parents[2]          # project root (agentic-indian-trading/)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(ROOT / ".env"), env_file_encoding="utf-8", extra="ignore")

    database_url: str = f"sqlite:///{ROOT}/data/trading.db"
    redis_url: Optional[str] = None
    primary_broker: str = "groww"
    session_manager_enabled: bool = False     # unattended daily Groww TOTP login + session probe (VPS). Off by default.
    options_agent_enabled: bool = False       # runs the options agent service (PAPER). Off by default.
    options_live_enabled: bool = False        # owner flag; live ALSO needs LIVE mode, F&O readiness and a green go-live checklist                 # the one live adapter to develop and test first; Kite stays an optional second adapter
    groww_api_key: Optional[str] = None
    groww_api_secret: Optional[str] = None
    groww_totp_secret: Optional[str] = None
    upstox_access_token: Optional[str] = None  # Upstox ANALYTICS token (read-only, 1 year) - free market data; cannot place orders
    upstox_base_url: str = "https://api.upstox.com"
    upstox_stream_enabled: bool = True        # real-time WebSocket ticks (Market Data Feed V3); REST polling stays as the fallback
    live_data_provider: str = "auto"          # auto = Upstox if UPSTOX_ACCESS_TOKEN is set, else Groww (paid data plan), else Angel One; or "upstox" / "groww" / "angel" / "yahoo" (free, no account, ~2 s delayed, unofficial: paper + display only)
    angel_api_key: Optional[str] = None        # free market data: Angel One SmartAPI (orders still go via Groww)
    angel_client_id: Optional[str] = None
    angel_pin: Optional[str] = None
    angel_totp_secret: Optional[str] = None
    kite_api_key: Optional[str] = None
    kite_api_secret: Optional[str] = None
    kite_redirect_url: str = "http://127.0.0.1:8000/api/broker/zerodha/callback"
    secrets_dir: str = str(ROOT / ".secrets")
    owner_pin: Optional[str] = None            # required for mode changes / config edits / attestations
    anthropic_api_key: Optional[str] = None    # optional; LLM only writes explanations, never decides
    llm_model: str = "claude-haiku-5-5"
    # LLM backend: "anthropic" (needs ANTHROPIC_API_KEY), "openai_compat" (Ollama / vLLM / any OpenAI-style server; default model gpt-oss), or "none".
    llm_provider: str = "none"
    llm_base_url: str = "http://127.0.0.1:11434/v1"       # Ollama's OpenAI-compatible endpoint
    llm_oss_model: str = "gpt-oss:20b"
    llm_reasoning_effort: str = "medium"                   # gpt-oss: low/medium/high thinking. Qwen3.x: anything but "off" turns thinking on
    langfuse_public_key: Optional[str] = None                # LLM tracing (self-host: docker compose --profile observability)
    langfuse_secret_key: Optional[str] = None
    langfuse_host: str = "http://127.0.0.1:3002"
    llm_timeout_s: float = 45.0                            # per AI-analyst call; a cycle also has a total budget (TradingConfig.llm_cycle_budget_s)
    telegram_bot_token: Optional[str] = None
    telegram_chat_id: Optional[str] = None
    log_level: str = "INFO"
    manual_buys_allowed: bool = False                      # MANUAL_BUYS_ALLOWED=true lets hand-placed buys through while autopilot is running
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"


@lru_cache
def get_settings() -> Settings:
    return Settings()


class TradingConfig(BaseModel):
    # --- capital and risk (percent values are in percent, e.g. 0.5 == 0.5%) ---
    capital: float = Field(50_000.0, gt=0)
    max_deployment_pct: float = Field(50.0, gt=0)
    risk_per_trade_pct: float = Field(0.5, gt=0)
    daily_loss_pct: float = Field(1.0, gt=0)
    weekly_loss_pct: float = Field(2.0, gt=0)
    max_drawdown_pct: float = Field(8.0, gt=0)
    max_positions: int = Field(2, ge=1)
    max_sector_exposure_pct: float = Field(60.0, gt=0, le=100)
    min_risk_reward: float = Field(1.5, ge=1.0)
    # --- trade shape (defaults keep the original behaviour; tuned values are set via the settings API) ---
    min_confidence: float = Field(0.0, ge=0.0, le=100.0)       # decision score (0-100) a pick must reach, else NO_TRADE
    require_bullish_regime: bool = False                      # only open new longs when the market regime is BULLISH
    observe_cycles: int = Field(0, ge=0, le=12)                # a pick must stay on the candidate list this many 5-min cycles before entry
    require_mtf_confirm: bool = False                          # 15m + 10m charts must agree and the 5m bar must break its 30-min high
    desk_gate: bool = True                                    # the trading desk's plan must allow the direction (and no entries 09:15-09:45)
    require_fundamental_check: bool = False                    # veto loss-making companies (soft-fails when data is missing)
    min_stop_pct: float = Field(0.0, ge=0.0, le=1.5)          # widen stops tighter than this % of price (tiny stops lose to costs)
    min_target_rr: float = Field(2.0, ge=1.0, le=5.0)         # minimum target as a multiple of risk
    target_stop_only: bool = True                             # owner rule: a stock trade ends ONLY at its original target or stop-loss (or the 15:10 intraday square-off); no breakeven / trailing stop, no early momentum or volatility exit
    momentum_reversal_exit: bool = True                       # early exit when price slips under VWAP with EMA9<EMA20
    # --- AI analyst (local open-source LLM). It can only veto or shrink a rules-generated trade; it never creates or enlarges one ---
    llm_mode: str = "shadow"                                  # off | shadow (record only, no effect) | gate (REJECT blocks, REDUCE shrinks)
    llm_min_confidence: float = Field(55.0, ge=0.0, le=100.0) # gate mode: an APPROVE/REDUCE below this confidence is treated as a veto
    llm_fail_mode: str = "rules"                              # gate mode, model down/slow/garbled: "rules" = trade on rules alone, "block" = no trade
    llm_max_reviews: int = Field(2, ge=0, le=5)               # reviews per 5-minute cycle (top-ranked proposals first)
    llm_cycle_budget_s: float = Field(75.0, ge=5.0, le=110.0) # total AI time per cycle, so a slow model never delays stop monitoring for long
    leverage_enabled: bool = False          # must stay False; validator enforces
    overnight_enabled: bool = False         # must stay False; validator enforces

    # --- liquidity / quality filters ---
    min_avg_turnover_cr: float = 25.0       # average daily traded value, Rs crore
    min_price: float = 50.0
    max_price: float = 5000.0
    max_spread_pct: float = 0.15
    min_rel_volume: float = 1.2
    blocked_symbols: List[str] = Field(default_factory=list)   # surveillance / manually blocked

    # --- session (IST, "HH:MM") ---
    first_entry_after: str = "09:30"
    no_new_entries_after: str = "14:30"
    square_off_time: str = "15:10"
    holidays: List[str] = Field(default_factory=list)          # ISO dates the exchange is closed

    # --- execution safety ---
    max_orders_per_min: int = Field(6, ge=1)
    paper_quote_stale_secs: float = 20.0                      # looser freshness limit for PAPER only (feed lags 30-90s); live keeps quote_stale_secs
    quote_stale_secs: float = Field(20.0, gt=0)
    order_timeout_secs: float = Field(25.0, gt=0)
    entry_limit_buffer_pct: float = Field(0.10, ge=0)
    slippage_pct: float = Field(0.05, ge=0)

    # --- strategies ---
    strategies_enabled: Dict[str, bool] = Field(
        default_factory=lambda: {"orb": True, "vwap_momentum": True, "ema_pullback": True})
    watchlist: List[str] = Field(default_factory=lambda: [
        "RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK", "SBIN", "BHARTIARTL", "ITC", "LT",
        "AXISBANK", "KOTAKBANK", "MARUTI", "SUNPHARMA", "TITAN", "ONGC", "NTPC", "TATASTEEL",
        "BAJFINANCE", "HCLTECH", "WIPRO"])

    # --- index options (paper only, model priced). One config source: these used to live in a private dict in options/paper.py ---
    opt_enabled_indices: List[str] = Field(default_factory=lambda: ["NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY", "NIFTYIT", "NIFTYAUTO", "NIFTYPHARMA", "NIFTYFMCG", "NIFTYMETAL"])
    opt_conf_risk_mult: float = Field(1.0, ge=1.0, le=3.0)   # per-trade risk budget multiplier when the hand review scores >= 85 (1.0 = off)
    opt_daily_min_trade: bool = False                         # if no option trade by opt_daily_min_after, take the best-aligned setup at 1 lot, tagged FORCED (paper data every day)
    opt_intrabar_entry: bool = False                          # forming-candle entry: take the 5m breakout when price crosses the level, not at the 5m close (off until replay-proven)
    opt_intrabar_secs: int = 10
    opt_daily_min_after: str = "11:30"
    opt_observe_cycles: int = Field(2, ge=1)
    opt_stop_pct: float = Field(25.0, gt=0, lt=100)
    opt_target_pct: float = Field(50.0, gt=0)
    opt_max_loss_rs: float = Field(3500.0, gt=0)
    opt_max_trades_per_day: int = Field(6, ge=1)
    opt_daily_loss_rs: float = Field(7000.0, gt=0)
    opt_entry_after: str = "09:45"
    opt_entry_before: str = "14:00"
    opt_square_off: str = "15:10"
    opt_half_spread_pct: float = Field(0.6, ge=0)
    opt_min_half_spread: float = Field(0.30, ge=0)
    opt_capital_rs: float = Field(200000.0, gt=0)          # paper capital the options book may use
    opt_max_open: int = Field(2, ge=1)                     # concurrent option positions (one per index)
    opt_max_lots: int = Field(4, ge=1)
    opt_max_margin_pct: float = Field(80.0, gt=0, le=90)   # of opt_capital_rs: premium paid + estimated margin on shorts
    opt_margin_pct: float = Field(9.0, gt=0)              # rough margin on a short index option, % of contract value (real SPAN differs)
    opt_sell_stop_pct: float = Field(30.0, gt=0)           # short: stop when the premium rises this much
    opt_sell_target_pct: float = Field(50.0, gt=0, lt=100) # short: take profit when the premium has fallen this much
    opt_max_packages: int = Field(2, ge=1)                 # concurrent multi-leg strategies
    opt_sell_vix_min: float = Field(18.0, gt=0)            # auto-entry sells (instead of buys) when India VIX is at least this

    def options_view(self) -> Dict[str, Any]:
        """The options module's settings, keyed the way it reads them (prefix stripped)."""
        return {k[4:]: v for k, v in self.model_dump().items() if k.startswith("opt_")}

    # --- live-trading gate: paper validation requirements ---
    paper_min_days: int = 25                 # trading days of paper evidence before LIVE_1SHARE (your 20-30 day trial); trade count + edge CI still apply
    paper_min_trades: int = 50
    golive_small_qty_cap: int = 5            # shares per order at stage LIVE_SMALL; raising it is a manual edit, never automatic
    paper_min_profit_factor: float = 1.1

    @field_validator("first_entry_after", "no_new_entries_after", "square_off_time", "opt_entry_after", "opt_entry_before", "opt_square_off", "opt_daily_min_after")
    @classmethod
    def _hhmm(cls, v: str) -> str:
        h, m = v.split(":")
        time(int(h), int(m))
        return v

    @field_validator("llm_mode")
    @classmethod
    def _llm_mode(cls, v: str) -> str:
        v = (v or "off").strip().lower()
        if v not in ("off", "shadow", "gate"):
            raise ValueError("llm_mode must be off, shadow or gate")
        return v

    @field_validator("llm_fail_mode")
    @classmethod
    def _llm_fail(cls, v: str) -> str:
        v = (v or "rules").strip().lower()
        if v not in ("rules", "block"):
            raise ValueError("llm_fail_mode must be rules or block")
        return v

    @field_validator("watchlist", "blocked_symbols")
    @classmethod
    def _upper(cls, v: List[str]) -> List[str]:
        return sorted({s.strip().upper() for s in v if s.strip()})

    @model_validator(mode="after")
    def _ceilings(self) -> "TradingConfig":
        if self.leverage_enabled:
            raise ValueError("leverage is disabled in this system")
        if self.overnight_enabled:
            raise ValueError("overnight positions are disabled in this system")
        if self.capital > CAPITAL_CEILING:
            raise ValueError(f"capital above ceiling Rs {CAPITAL_CEILING:,.0f}")
        if self.risk_per_trade_pct > MAX_RISK_PER_TRADE_CEILING:
            raise ValueError("risk per trade above ceiling")
        if self.max_deployment_pct > MAX_DEPLOYMENT_CEILING:
            raise ValueError("deployment above ceiling")
        if self.max_positions > MAX_POSITIONS_CEILING:
            raise ValueError("too many concurrent positions")
        if self.max_orders_per_min > MAX_ORDERS_PER_MIN_CEILING:
            raise ValueError("order rate above ceiling")
        if not (self.first_entry_after < self.no_new_entries_after < self.square_off_time):
            raise ValueError("session times must satisfy first_entry < no_new_entries < square_off")
        if self.square_off_time > "15:15":
            raise ValueError("square-off must be before 15:15 (broker auto square-off window)")
        return self

    def t(self, name: str) -> time:
        h, m = getattr(self, name).split(":")
        return time(int(h), int(m))
