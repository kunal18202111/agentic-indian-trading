"""LIVE_DATA_PROVIDER=yahoo opts in to the free account-less Yahoo feed (paper/display only; never chosen by auto).
One place that builds the market-data provider. Order for LIVE_DATA_PROVIDER=auto: Upstox (free; real-time WebSocket + REST) if
UPSTOX_ACCESS_TOKEN is set, else Groww (needs its paid data plan, otherwise "Access forbidden"), else Angel One, else NoData (fails loudly).
There is no delayed/unofficial fallback for trading decisions."""
from __future__ import annotations

from typing import Optional

from ..config import Settings
from .providers import AngelData, GrowwData, MarketData, NoData, UpstoxData, YahooData


def build_feed(s: Settings):
    """Returns (live_reader, MarketData) or (None, NoData). 'auto' prefers Groww (same prices as the Groww app, one login)."""
    want = (s.live_data_provider or "auto").lower()
    if want in ("auto", "upstox") and s.upstox_access_token:          # free, read-only token: preferred for display/paper data when configured
        from .upstox_live import UpstoxLive
        from .upstox_stream import UpstoxStream
        stream = UpstoxStream(s.upstox_access_token) if getattr(s, "upstox_stream_enabled", True) else None
        live = UpstoxLive(s.upstox_access_token, s.upstox_base_url, stream=stream)   # WebSocket ticks first, REST as fallback
        return live, UpstoxData(live)
    if want == "yahoo":                                                # explicit opt-in only: free, no account, ~2 s late, paper/display only
        from .yahoo_live import YahooLive
        live = YahooLive()
        return live, YahooData(live)
    if want in ("auto", "groww") and s.groww_api_key:
        from ..brokers.groww.broker import login as groww_login
        from .groww_live import GrowwLive
        live = GrowwLive(lambda: groww_login(s.groww_api_key, s.groww_totp_secret or "", s.groww_api_secret or ""))
        return live, GrowwData(live)
    if want in ("auto", "angel") and s.angel_api_key and s.angel_client_id and s.angel_pin and s.angel_totp_secret:
        from .angel_live import AngelLive, ScripMaster, login
        live = AngelLive(lambda: login(s), ScripMaster(s.secrets_dir))
        return live, AngelData(live)
    return None, NoData()


def make_md(settings: Optional[Settings] = None) -> MarketData:
    return build_feed(settings or Settings())[1]
