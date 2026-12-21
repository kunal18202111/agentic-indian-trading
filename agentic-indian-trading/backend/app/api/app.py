"""FastAPI application. Sensitive actions need the owner PIN (X-Owner-Pin header). The emergency stop does not."""
from __future__ import annotations

import asyncio
import hmac
import logging
import os
import threading
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import pandas as pd
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy import select

from ..backtesting.validation import store_validation, validate
from ..brokers.zerodha.zerodha_auth import TokenStore, ZerodhaAuth
from ..brokers.zerodha.zerodha_client import ZerodhaClient
from ..brokers.zerodha.zerodha_instruments import InstrumentMaster
from ..brokers.zerodha.zerodha_websocket import ZerodhaTicker
from ..brokers.zerodha.broker import ZerodhaBroker
from ..brokers.groww.broker import GrowwBroker, GrowwClient, login as groww_login
from ..compliance.preflight import ATTESTATIONS
from ..config import Settings, get_settings
from ..database.models import (AgentEventRow, DecisionRow, EquityRow, OrderRow, SignalRow, StrategyStateRow, TradeRow)
from ..market_data.providers import MarketData
from ..notifications.notifier import Notifier
from ..strategies.library import default_strategies
from ..trading.runner import Runner
from ..trading.system import TradingSystem

log = logging.getLogger("api")
IST = ZoneInfo("Asia/Kolkata")


class DemoReq(BaseModel):
    symbol: str
    qty: int = 10
    stop: Optional[float] = None         # analysis-based levels; default is the tight demo 0.3% / 0.5%
    target: Optional[float] = None
    note: str = ""


class OptReq(BaseModel):
    index: str = "NIFTY"
    kind: str                       # CE or PE
    strike: Optional[float] = None  # default: at the money
    note: str = ""
    side: str = "BUY"               # BUY (long) or SELL (write the option)
    lots: Optional[int] = None      # default: sized by the per-trade risk limit
    force: bool = False             # owner override of a NO/WAIT research verdict (logged)


class LegReq(BaseModel):
    kind: str                       # CE / PE / FUT
    side: str                       # BUY / SELL
    strike: float = 0.0
    lots: int = 1


class StratReq(BaseModel):
    index: str = "NIFTY"
    legs: List[LegReq]
    label: str = "custom"
    note: str = ""
    force: bool = False


class ChatReq(BaseModel):
    text: str


class PlaybookReq(BaseModel):
    playbook: str
    index: Optional[str] = None
    direction: Optional[str] = None


class ModeReq(BaseModel):
    mode: str
    confirm: Optional[str] = None


class AttestReq(BaseModel):
    name: str
    note: str = ""


class KillReq(BaseModel):
    flatten: bool = False


def json_safe(o: Any) -> Any:
    """NaN/inf are not valid JSON and used to crash endpoints with HTTP 500 ("Out of range float values are not JSON compliant").
    Replace them with null, recursively."""
    import math
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {k: json_safe(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [json_safe(v) for v in o]
    try:
        import numpy as _np
        if isinstance(o, _np.floating):
            f = float(o)
            return f if math.isfinite(f) else None
        if isinstance(o, _np.integer):
            return int(o)
    except Exception:
        pass
    return o


from fastapi.responses import JSONResponse as _JSONResponse


class SafeJSONResponse(_JSONResponse):
    def render(self, content: Any) -> bytes:
        from fastapi.encoders import jsonable_encoder
        return super().render(json_safe(jsonable_encoder(json_safe(content))))


def create_app(system: Optional[TradingSystem] = None, settings: Optional[Settings] = None, run_background: bool = True,
               notifier: Optional[Notifier] = None) -> FastAPI:
    settings = settings or get_settings()
    system = system or TradingSystem(settings)
    notifier = notifier or Notifier(settings.telegram_bot_token, settings.telegram_chat_id, desktop=run_background)
    runner = Runner(system, notifier)
    jobs: Dict[str, Dict[str, Any]] = {}
    cache: Dict[str, tuple[float, Any]] = {}

    # Display-only price board: refreshed every PRICE_SECS for open positions + the first watchlist names. It NEVER feeds
    # entries, exits or risk (those use their own data paths), so it cannot change trading behaviour.
    board: Dict[str, Any] = {"prices": {}, "at": None, "indices": {}, "movers": []}
    PRICE_SECS = 15
    LIVE_SECS = 2          # board cadence while Groww live quotes are answering (indices + open positions)

    from ..market_data.groww_live import GrowwLive
    def _groww_api():
        if not settings.groww_api_key:
            raise RuntimeError("GROWW_API_KEY not set")
        return groww_login(settings.groww_api_key, settings.groww_totp_secret or "", settings.groww_api_secret or "")
    # live feed: Angel One SmartAPI (free) when configured, else Groww (needs its paid data plan).
    glive = getattr(system, "live_feed", None) or GrowwLive(_groww_api)
    system.live_feed = glive
    feed_name = getattr(glive, "source", "live")
    regime_at = {"t": 0.0}

    IDX_NAMES = ["NIFTY 50", "SENSEX", "BANK NIFTY", "INDIA VIX", "NIFTY IT", "NIFTY AUTO", "NIFTY PHARMA", "NIFTY FMCG", "NIFTY METAL"]

    def overlay_live():
        """Indices + positions (+ watchlist when the feed can batch it) from the live feed. Same prices and day-change%
        (vs previous close) as the broker app. Display only: never feeds entries, exits or risk."""
        import time as _t
        cfg = system.cfg.config
        snaps = glive.index_snaps(IDX_NAMES)
        for n, sn in snaps.items():
            board["indices"][n] = {"last": round(sn.last, 2), "change_pct": round(sn.change_pct or 0.0, 2),
                                   "as_of": sn.ts.isoformat(), "prev_close": round(sn.prev_close, 2) if sn.prev_close else None,
                                   "source": sn.source}
        syms = list(dict.fromkeys(list(system.pm.positions) + list(cfg.watchlist)))
        stocks = glive.stock_snaps(syms) if syms else {}
        prev = board["prices"]
        for k, sn in stocks.items():
            old = prev.get(k, {})
            board["prices"][k] = {"ltp": round(sn.last, 2), "ts": sn.ts.isoformat(), "chg": round(sn.change_pct or 0.0, 2),
                                  "src": sn.source,
                                  "dir": (0 if "ltp" not in old else (1 if sn.last > old["ltp"] else -1 if sn.last < old["ltp"] else old.get("dir", 0)))}
        if snaps or stocks:
            board["at"] = datetime.now(IST).isoformat()
        srcs = {sn.source for sn in list(snaps.values()) + list(stocks.values())}
        board["live"] = {"source": ("upstox-stream" if "upstox-stream" in srcs else feed_name) if snaps else "none", "ok": bool(snaps),
                         "error": glive.last_error, "stream": glive.stream_status() if hasattr(glive, "stream_status") else None}
        if snaps and _t.monotonic() - regime_at["t"] > 60:          # live regime (same classifier as the backtests), display only
            regime_at["t"] = _t.monotonic()
            try:
                from ..backtesting.engine import regime_from_index
                n5 = system.md.index_candles("NIFTY 50", "5m", 5)
                wl = [v for k, v in board["prices"].items() if k in cfg.watchlist and "chg" in v]
                breadth = sum(1 for v in wl if v["chg"] > 0) / len(wl) if wl else 0.5
                ctx = regime_from_index(n5, n5.index[-1], breadth)
                board["regime"] = {"regime": ctx.regime, "nifty_change_pct": round(getattr(ctx, "index_change_pct", 0.0), 2),
                                   "breadth_pct": round(breadth * 100), "as_of": board["at"]}
            except Exception:
                log.exception("live regime failed")
        return bool(snaps)

    def refresh_board():
        from ..trading.runner import market_open
        now = datetime.now(IST)
        if not market_open(now, system.cfg.config.holidays):
            return
        try:
            if overlay_live():
                return
        except Exception:
            log.exception("live feed overlay failed")
        board["live"] = {"source": "none", "ok": False, "error": glive.last_error}
        syms = list(dict.fromkeys(list(system.pm.positions) + list(system.cfg.config.watchlist)[:8]))
        qs = system.quotes(syms)                      # live broker quotes (LIVE modes) or replay data; never a delayed feed
        if qs:
            prev = board["prices"]
            board["prices"] = {k: {"ltp": round(q.ltp, 2), "ts": q.ts.isoformat(),
                                   "dir": (0 if k not in prev else (1 if q.ltp > prev[k]["ltp"] else -1 if q.ltp < prev[k]["ltp"] else prev[k].get("dir", 0)))}
                               for k, q in qs.items()}
            board["at"] = datetime.now(IST).isoformat()

    async def board_loop():
        while True:
            try:
                await asyncio.to_thread(refresh_board)
            except Exception:
                log.exception("price board refresh failed")
            streaming = getattr(glive, "stream", None) is not None and glive.stream.healthy()
            await asyncio.sleep(0.3 if streaming else LIVE_SECS if glive.recently_ok else PRICE_SECS)

    # ---- PAPER-ONLY index options (model-priced; never places a real order)
    from ..options.paper import OptionsPaper, SPECS as OPT_SPECS
    from ..state_store import DbJsonStore
    from ..config import ROOT as _ROOT
    _ocache: Dict[str, tuple] = {}

    def _y(key: str, ttl: float, fn):
        hit = _ocache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        v = fn(); _ocache[key] = (time.time(), v); return v

    OPT_IDX = {n: sp["index"] for n, sp in OPT_SPECS.items()}

    def opt_bars(name: str):
        return _y("bars" + name, 20, lambda: system.md.index_candles(OPT_IDX[name], "5m", 5))

    def _streaming() -> bool:
        st = getattr(glive, "stream", None)
        try:
            return bool(st is not None and st.healthy())
        except Exception:
            return False

    def idx_last(name: str, ttl: float = 20):
        # With the push stream healthy the index level is read from memory (free), so it is never more than ~1 s old; without it,
        # keep the old cache so the REST fallback is not hammered. VIX moves slowly: 5 s with the stream, else 60 s.
        ttl = (5.0 if name == "INDIA VIX" else 1.0) if _streaming() else ttl
        def go():
            sn = glive.index_snaps([name]).get(name)
            if sn:
                return float(sn.last)
            return float(system.md.index_candles(name, "5m", 1)["close"].iloc[-1])
        return _y("last" + name, ttl, go)

    options = OptionsPaper(lambda: idx_last("INDIA VIX", 60), opt_bars, lambda n: idx_last(OPT_IDX[n]),
                           cfg=lambda: system.cfg.config.options_view())      # live settings: edits in Settings / PUT /api/config apply at once
    if settings.upstox_access_token:                           # real option chain (free Upstox analytics token); otherwise the model chain
        from ..market_data.upstox_chain import UpstoxChain
        options.real_chain = UpstoxChain(settings.upstox_access_token, settings.upstox_base_url)

    def options_tick():
        from ..trading.runner import market_open
        now = datetime.now(IST)
        if system.modes.mode == "PAPER" and not system.kill.engaged and market_open(now, system.cfg.config.holidays):
            options.tick(now)

    def options_fast():
        """Stops / targets / 15:10 square-off for open paper option positions. Runs in ANY mode and even with the kill switch on:
        exits only reduce risk (before, a kill switch froze open option positions with no stop and no square-off)."""
        from ..trading.runner import market_open
        now = datetime.now(IST)
        if market_open(now, system.cfg.config.holidays):
            options.monitor(now)
            if system.modes.mode == "PAPER" and not system.kill.engaged:
                options.intrabar_scan(now)          # no-op unless opt_intrabar_entry is on

    async def options_fast_loop():
        """Option stops / targets / square-off every 2 s (was every ~30 s with a spot up to 20 s old)."""
        while True:
            try:
                await asyncio.wait_for(asyncio.to_thread(options_fast), timeout=30)
            except Exception:
                log.exception("options fast monitor failed")
            await asyncio.sleep(2)

    async def options_loop():
        while True:
            try:
                await asyncio.wait_for(asyncio.to_thread(options_tick), timeout=100)
            except Exception:
                log.exception("options paper tick failed")
            await asyncio.sleep(30)

    # ---- trading desk: observes 09:15-09:45, locks a written plan, then gates what the engines may trade
    from ..desk.plan import Desk, status as desk_status
    from ..agents import news as _news

    def desk_daily(name: str):
        return _y("daily" + name, 1800, lambda: system.md.index_candles(OPT_IDX[name], "1d", 365)[["open", "high", "low", "close"]].dropna())

    def desk_vix():
        closes = _y("vixdaily", 1800, lambda: system.md.index_candles("INDIA VIX", "1d", 15)["close"].dropna())
        now_ = idx_last("INDIA VIX", 60)
        prev = float(closes.iloc[-2] if closes.index[-1].date() == datetime.now(IST).date() and len(closes) > 1 else closes.iloc[-1])
        return now_, (now_ / prev - 1) * 100

    def desk_market_news():
        def go():
            from dataclasses import asdict
            seen, out = set(), []
            now_utc = datetime.now(timezone.utc)
            for q in ("Nifty Sensex stock market today India", "RBI Fed India economy markets", "India VIX Nifty outlook"):
                try:
                    for it in _news.parse_rss(_news.fetch_google_news(q), "MARKET", now_utc, max_age_h=18):
                        if it.title not in seen:
                            seen.add(it.title); out.append(asdict(it))
                except Exception:
                    continue
            out.sort(key=lambda x: (not x["verified"], x["published"] or ""), reverse=False)
            return out
        return _y("marketnews", 600, go)

    desk = Desk(opt_bars, desk_daily, desk_vix, lambda: radar_state["result"],
                lambda syms: system.news_agent.assess(syms, datetime.now(timezone.utc)), desk_market_news,
                lambda: (options.cfg["max_loss_rs"], options.cfg["stop_pct"]))
    options.on_event = lambda title, text: notifier.send(title, text)
    options.desk_gate = lambda idx, d: desk.allows(d, "option", index=idx) if system.cfg.config.desk_gate else (True, "desk gate off")
    system.decision_agent.desk_gate = lambda d: desk.allows(d, "stock")

    # ---- hand review: every entry (option or stock) is first read off the chart and its indicators, drawn, and must come out GO
    from ..review import hand_review as _hr
    _rv_cache: Dict[tuple, tuple] = {}

    def _review(name, direction, df, daily, plan, label, now):
        hit = _rv_cache.get((name, direction))
        if hit and (now - hit[0]).total_seconds() < 240:            # the same chart read minutes ago stays valid; no duplicate drawings
            return hit[1]
        r = _hr.run(name, direction, df, daily, plan, label, now)
        _rv_cache[(name, direction)] = (now, r)
        return r

    options.review_fn = lambda name, d, now: _review(name, d, opt_bars(name), desk_daily(name), None, name, now)
    system.decision_agent.review_gate = lambda sym, short, df, g: _review(
        sym, "DOWN" if short else "UP", df, None, {"entry": g.entry, "stop": g.stop, "target": g.target}, sym, datetime.now(IST))


    # ---- pre-trade research gate: desk plan + multi-timeframe technicals + global cues + heavyweight news + volatility + costs ----
    from ..desk import readiness as _ready, globalcues as _glob
    from ..options import chain as _chain

    def heavy_news(syms):
        # each Google News fetch takes ~10 s; fetch the heavyweights in parallel (the agent caches each for 15 min), then assess from cache
        from concurrent.futures import ThreadPoolExecutor
        now_u = datetime.now(timezone.utc)
        def one(sy):
            try:
                system.news_agent.for_symbol(sy, now_u)
            except Exception:
                pass
        with ThreadPoolExecutor(max_workers=len(syms)) as ex:
            list(ex.map(one, syms))
        return system.news_agent.assess(syms, now_u)

    def research_warm():
        # keep the dossier sources warm so the pre-trade check is instant when an entry is requested
        for ix in OPT_SPECS:
            try:
                research_dossier(ix, datetime.now(IST))
            except Exception:
                pass

    def research_dossier(index: str, now: datetime) -> dict:
        """Everything a trader reads before the first entry: the plan, five timeframes, global markets, heavyweight news, IV."""
        p = desk.plan or {}
        view = (p.get("indices") or {}).get(index, {})
        fresh = bool(p) and p.get("date") == now.date().isoformat() and p.get("as_of") and (now - datetime.fromisoformat(p["as_of"])).total_seconds() <= 900
        dk = {"status": desk_status(now), "plan_ok": bool(fresh), "plan_why": "no fresh desk plan (none today, or older than 15 minutes)" if not fresh else "",
              "bias": view.get("bias") or (p.get("market") or {}).get("bias", "NEUTRAL"), "event_risk": bool(p.get("event_risk")), "levels": view.get("levels") or {}}
        deep = _y("deep" + index, 30, lambda: _ready.deep_technicals(opt_bars(index), desk_daily(index)))
        try:
            glob = _glob.get()
        except Exception:
            glob = None
        try:
            hv = _ready.HEAVY[index]
            news = _y("heavynews" + index, 600, lambda: heavy_news(hv))
        except Exception:
            news = None
        try:
            iv = _chain.iv_stats(idx_last("INDIA VIX", 60))
        except Exception:
            iv = None
        return {"desk": dk, "deep": deep, "glob": glob, "news": news, "iv": iv}

    def readiness_fn(index, direction, instrument, analysis, stop_rs, now):
        d = research_dossier(index, now)
        return _ready.evaluate(direction=direction, instrument=instrument, index=index, now=now.astimezone(IST), desk=d["desk"], deep=d["deep"], glob=d["glob"],
                               news=d["news"], iv=d["iv"], analysis=analysis, stop_rs=stop_rs, entry_before=options.cfg["entry_before"])

    options.readiness_fn = readiness_fn

    import threading as _th
    _th.Thread(target=research_warm, daemon=True).start()

    desk_state = {"tried": datetime.min.replace(tzinfo=IST)}

    def desk_tick():
        from ..trading.runner import market_open
        now = datetime.now(IST)
        last = desk.plan.get("as_of")
        if not last:                    # nothing built yet (restart, weekend, evening): build the last-session plan once so Desk/Research/Recommendations are never blank
            if (now - desk_state["tried"]).total_seconds() < 600:
                return
            desk_state["tried"] = now
            desk.refresh(now)
            research_warm()
            return
        if now.weekday() >= 5 or not ((8, 30) <= (now.hour, now.minute) < (16, 0)):
            return
        boundary = now.replace(minute=now.minute - now.minute % 5, second=0, microsecond=0)
        if last and datetime.fromisoformat(last) >= boundary:
            return
        desk.refresh(now)
        research_warm()

    async def desk_loop():
        while True:
            try:
                await asyncio.wait_for(asyncio.to_thread(desk_tick), timeout=150)
            except Exception:
                log.exception("trading desk refresh failed")
            await asyncio.sleep(45)

    radar_state: Dict[str, Any] = {"result": None, "error": None}
    system.extra_symbols = []

    def radar_tick():
        from ..research import radar as rd
        res = rd.scan(md=system.md)
        radar_state["result"], radar_state["error"] = res, None
        # long breakouts (and near-breakouts) join the next trading scan; the full pre-trade checks still apply to them
        syms = [r["symbol"] for r in (res["breakout_up"] + [n for n in res["near"] if n["near"] == "UP"])][:12]
        if system.cfg.config.strategies_enabled.get("breakdown_short"):
            syms += [r["symbol"] for r in (res["breakdown"] + [n for n in res["near"] if n["near"] == "DOWN"])][:8]
        system.extra_symbols = list(dict.fromkeys(syms))

    async def radar_loop():
        while True:
            try:
                await asyncio.wait_for(asyncio.to_thread(radar_tick), timeout=150)
            except Exception as e:
                radar_state["error"] = str(e)
                log.exception("breakout radar failed")
            await asyncio.sleep(120)

    # ---- options agent service (paper unless every live gate is green; OFF unless OPTIONS_AGENT_ENABLED) ----
    optagent = None
    if settings.options_agent_enabled:
        from ..optionsagent.service import OptionsAgentService, ServiceDeps
        from ..brokers.groww.fno import load_master as _load_master
        from ..config import ROOT as _R

        def _data_broker():
            b = system.live_broker
            if b is None or getattr(b, "name", "") != "groww":
                return None
            if getattr(b, "master", None) is None:
                try:
                    b.master = _load_master(_R / "data" / "instruments.csv")
                except Exception:
                    return None
            return b

        optagent = OptionsAgentService(ServiceDeps(
            root=_R, db=system.db, data_broker=_data_broker, master=lambda: getattr(_data_broker(), "master", None),
            platform_mode=lambda: system.modes.mode, kill_engaged=lambda: system.kill.engaged, md=system.md,
            notify=lambda t, m, lvl="info": notifier.send(t, m, lvl), audit=system.audit.record, live_broker=lambda: system.live_broker,
            capital=system.cfg.config.capital, live_enabled=settings.options_live_enabled))

    async def optagent_loop():
        n = 0
        while True:
            try:
                await asyncio.wait_for(asyncio.to_thread(optagent.monitor_tick), timeout=60)
                n += 1
                if n % 6 == 0:                                   # a decision cycle about every minute; the pipeline/gate enforce the windows
                    await asyncio.wait_for(asyncio.to_thread(optagent.decision_tick), timeout=90)
            except Exception:
                log.exception("options agent loop failed")
            await asyncio.sleep(10)

    session_mgr = None
    if settings.session_manager_enabled and settings.groww_api_key and settings.groww_totp_secret:
        from ..ops.session import SessionManager

        def _login():
            return GrowwBroker(GrowwClient(groww_login(settings.groww_api_key, settings.groww_totp_secret or "", settings.groww_api_secret or "")))

        def _install(b):
            why = b.equity_ready()
            if why:
                raise RuntimeError("; ".join(why))
            system.live_broker = b
            system.startup_reconcile(b)

        session_mgr = SessionManager(login=_login, probe=lambda b: b.funds(), install=_install,
                                     alert=lambda t, m, lvl="info": notifier.send(t, m, lvl), engage_kill=lambda r: system.kill.engage(r))

    async def session_loop():
        while True:
            try:
                await asyncio.wait_for(asyncio.to_thread(session_mgr.tick, datetime.now(IST)), timeout=60)
            except Exception:
                log.exception("session loop failed")
            await asyncio.sleep(60)

    # ---- phone control while the owner is busy: Telegram commands (owner chat only, risk-reducing only) + end-of-day report ----
    from ..notifications.telegram_control import TelegramControl, build_eod_report, rupees as _rs

    def _opt_totals():
        try:
            return options.totals()
        except Exception:
            log.exception("options totals failed")
            return None

    def tg_status() -> str:
        st, ot = system.status(), _opt_totals()
        ks = st.get("kill_switch")
        lc = system.last_cycle.get("at", "never")
        feed = board.get("live", {})
        return (f"Mode {st['mode']}" + (f" | KILL SWITCH ON ({ks.get('reason', '')})" if ks else "") +
                f"\nToday equity {_rs(st['today_pnl'])}, week {_rs(st['week_pnl'])}" +
                (f"\nOptions today {_rs(ot['today'])} ({ot['open_positions']} open)" if ot else "") +
                f"\nOpen equity positions: {', '.join(system.pm.positions) or 'none'}" +
                f"\nLast decision cycle: {str(lc)[11:19] or lc}\nFeed: {feed.get('source', '?')} {'OK' if feed.get('ok') else 'NOT OK ' + str(feed.get('error') or '')}"
                + ("\nRisk halt: no new entries today" if st.get("halted") else ""))

    def tg_positions() -> str:
        lines = []
        q = system.quotes(list(system.pm.positions)) if system.pm.positions else {}
        for sym, p in system.pm.positions.items():
            ltp = getattr(q.get(sym), "ltp", None)
            un = ((p.entry - ltp) if p.short else (ltp - p.entry)) * p.qty if ltp else None
            lines.append(f"{p.side} {sym} {p.qty} @ {p.entry:.2f} stop {p.stop:.2f}" + (f" ltp {ltp:.2f} {_rs(un)}" if un is not None else ""))
        try:
            for o in options._live_positions():
                lines.append(f"{o['side']} {o['index']} {o['strike']:.0f}{o['kind']} {_rs(o.get('unrealised', 0))}")
        except Exception:
            log.exception("option positions failed")
        return "\n".join(lines) or "No open positions."

    def tg_pnl() -> str:
        st, ot = system.status(), _opt_totals()
        return f"Equity today {_rs(st['today_pnl'])}" + (f"\nOptions today {_rs(ot['today'])} (realised {_rs(ot['realised_today'])})" if ot else "")

    def eod_text(now: Optional[datetime] = None) -> str:
        now = now or datetime.now(IST)
        day = now.date()
        rows = [t for t in system.pm.journal(system.modes.mode if system.modes.mode != "RESEARCH" else "PAPER")
                if t.exit_ts and t.exit_ts.astimezone(IST).date() == day]
        trades = [{"symbol": t.symbol, "strategy": t.strategy, "net_pnl": float(t.net_pnl or 0)} for t in rows]
        return build_eod_report(system.status(), trades, _opt_totals(), now)

    def tg_pause(via: str = "Telegram") -> str:
        system.kill.engage(f"paused from {via}")
        system.modes.force_research(f"paused from {via}")
        system.audit.record("kill_engaged", {"via": via.lower()}, actor="owner")
        n = len(system.pm.positions)
        return "Paused: kill switch ON, no new entries. Exits keep running." + (f" {n} equity position(s) still open - /flatten closes them." if n else "")

    def tg_flatten() -> str:
        out = system.emergency_stop(flatten=True)
        try:
            out["options_flattened"] = options.flatten(datetime.now(IST), "flatten from Telegram")
        except Exception as e:
            out.setdefault("errors", []).append(str(e))
        system.audit.record("flatten", {"via": "telegram", **{k: v for k, v in out.items() if k != "errors"}}, actor="owner")
        return (f"Kill switch ON. Closed {out.get('flattened', 0)} equity and {out.get('options_flattened', 0)} option position(s), "
                f"cancelled {out.get('cancelled_orders', 0)} order(s)." + (f" Errors: {out['errors']}" if out.get("errors") else ""))

    tg = TelegramControl(settings.telegram_bot_token, settings.telegram_chat_id,
                         {"status": tg_status, "positions": tg_positions, "pnl": tg_pnl, "report": eod_text,
                          "pause": tg_pause, "stop": tg_pause, "flatten": tg_flatten})

    async def telegram_loop():
        fails = 0
        while True:
            try:
                await asyncio.wait_for(asyncio.to_thread(tg.poll_once, 20), timeout=45)
                fails = 0
            except Exception:
                fails += 1
                if fails in (1, 10):
                    log.exception("telegram poll failed (%d)", fails)
                await asyncio.sleep(min(60, 5 * fails))

    from ..config import ROOT as _ROOT
    _eod_file = _ROOT / "research" / "reports" / ".eod_sent"
    try:
        _eod_prev = _eod_file.read_text().strip() or None
    except OSError:
        _eod_prev = None
    eod_state: Dict[str, Any] = {"sent": _eod_prev}          # persisted: a restart after 15:35 must not send the report again

    def eod_tick():
        from ..trading.runner import is_trading_day
        now = datetime.now(IST)
        if not is_trading_day(now, system.cfg.config.holidays) or not (15 * 60 + 35 <= now.hour * 60 + now.minute < 17 * 60):
            return
        if eod_state["sent"] == now.date().isoformat():
            return
        eod_state["sent"] = now.date().isoformat()
        try:
            _eod_file.parent.mkdir(parents=True, exist_ok=True)
            _eod_file.write_text(eod_state["sent"])
        except OSError:
            log.warning("could not persist the end-of-day marker")
        notifier.send("End of day", eod_text(now), "info")

    async def eod_loop():
        while True:
            try:
                await asyncio.wait_for(asyncio.to_thread(eod_tick), timeout=60)
            except Exception:
                log.exception("end-of-day report failed")
            await asyncio.sleep(60)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        btask = otask = rtask = dtask = atask = ftask = gtask = etask = None
        stask = asyncio.create_task(session_loop()) if (run_background and session_mgr) else None
        if run_background:
            runner.start()
            btask = asyncio.create_task(board_loop())
            otask = asyncio.create_task(options_loop())
            ftask = asyncio.create_task(options_fast_loop())
            rtask = asyncio.create_task(radar_loop())
            dtask = asyncio.create_task(desk_loop())
            atask = asyncio.create_task(optagent_loop()) if optagent else None
            gtask = asyncio.create_task(telegram_loop()) if tg.enabled else None
            etask = asyncio.create_task(eod_loop())
        yield
        for t_ in (btask, otask, ftask, rtask, dtask, atask, stask, gtask, etask):
            if t_:
                t_.cancel()
        await runner.stop()

    app = FastAPI(title="Agentic Indian Trading", version="1.1", lifespan=lifespan, default_response_class=SafeJSONResponse)
    app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in settings.cors_origins.split(",")],
                       allow_methods=["*"], allow_headers=["*"])
    app.state.system, app.state.runner = system, runner
    from ..monitoring.langfuse_trace import tracer as _tracer
    _tracer.configure(settings.langfuse_public_key or "", settings.langfuse_secret_key or "", settings.langfuse_host)

    @app.middleware("http")
    async def _http_metrics(request, call_next):
        from ..monitoring import metrics as _m
        t0 = time.perf_counter()
        status = 500
        try:
            resp = await call_next(request)
            status = resp.status_code
            return resp
        finally:
            route = request.scope.get("route")
            path = getattr(route, "path", None) or "unmatched"        # template, not the raw URL: keeps label cardinality bounded
            if path != "/metrics":
                _m.observe("trading_http_request_seconds", time.perf_counter() - t0, {"path": path, "method": request.method, "status": str(status)})

    def owner(x_owner_pin: Optional[str] = Header(default=None)) -> None:
        if not settings.owner_pin:
            raise HTTPException(403, "OWNER_PIN is not configured on the server; this action is disabled")
        if not x_owner_pin or not hmac.compare_digest(settings.owner_pin.encode(), x_owner_pin.encode()):
            system.audit.record("owner_auth_failed", {})
            raise HTTPException(401, "owner PIN required")

    def cached(key: str, ttl: float, fn):
        hit = cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        val = fn()
        cache[key] = (time.time(), val)
        return val

    # ------------------------------------------------------------------ health / status
    @app.get("/api/health")
    def health():
        ok_db = True
        try:
            with system.db.session() as s:
                s.execute(select(1))
        except Exception:
            ok_db = False
        last = system.last_cycle.get("at")
        age = (datetime.now(IST) - datetime.fromisoformat(last)).total_seconds() if last else None
        return {"status": "ok" if ok_db else "degraded", "database": ok_db, "mode": system.modes.mode,
                "kill_switch": system.kill.engaged, "runner": runner.running, "last_cycle_age_s": age,
                "data_source": system.md.source, "simulated_data": system.md.simulated,
                "broker_connected": system.live_broker is not None, "audit_intact": system.audit.verify(),
                "manual_buys_locked": manual_buys_locked(),
                "agents_in_error": [a.name for a in system.agents if a.status == "ERROR"]}

    @app.get("/metrics")
    def metrics_endpoint():
        from fastapi.responses import PlainTextResponse
        from ..monitoring.metrics import render
        return PlainTextResponse(render(system, glive, options))

    def with_total(st: Dict[str, Any]) -> Dict[str, Any]:
        """ONE portfolio number: equity book + options positions + option strategies, all on the 'net if closed now' definition."""
        try:
            ot = options.totals()
        except Exception as e:
            ot = {"error": f"{type(e).__name__}"}
        eq_today = float(st.get("today_pnl", 0.0))
        opt_today = float(ot.get("today", 0.0)) if "today" in ot else 0.0
        st = dict(st)
        st["options"] = ot
        st["total_today_pnl"] = round(eq_today + opt_today, 2)
        st["total_unrealised"] = round(system.pm.state().unrealised() + float(ot.get("unrealised", 0.0)), 2)
        st["total_open_positions"] = int(st.get("open_positions", 0)) + int(ot.get("open_positions", 0)) + int(ot.get("open_strategies", 0))
        st["pnl_note"] = "total = equity book (realised + unrealised) + options (realised + net-if-closed-now unrealised)"
        return st

    @app.get("/api/status")
    def status():
        return with_total(system.status())

    @app.get("/api/pnl")
    def pnl_summary():
        st = with_total(system.status())
        return {"total_today": st["total_today_pnl"], "total_unrealised": st["total_unrealised"], "equity_today": st["today_pnl"],
                "equity_week": st["week_pnl"], "options": st["options"], "note": st["pnl_note"]}

    # ------------------------------------------------------------------ config / mode / kill
    @app.get("/api/config")
    def get_config():
        return system.cfg.config.model_dump()

    @app.put("/api/config", dependencies=[Depends(owner)])
    def put_config(changes: Dict[str, Any]):
        try:
            return system.cfg.update(changes).model_dump()
        except ValueError as e:
            raise HTTPException(422, str(e))

    @app.get("/api/telegram")
    def telegram_status():
        return {"enabled": tg.enabled, "last_error": tg.last_error, "eod_sent": eod_state["sent"]}

    @app.get("/api/mode")
    def get_mode():
        return {"mode": system.modes.mode, "modes": ["RESEARCH", "PAPER", "LIVE_MONITORING", "LIVE_AUTONOMOUS"]}

    @app.post("/api/mode", dependencies=[Depends(owner)])
    def set_mode(req: ModeReq):
        try:
            out = system.modes.set_mode(req.mode, pin=settings.owner_pin, confirm=req.confirm)   # PIN already verified by the dependency
        except PermissionError as e:
            raise HTTPException(403, str(e))
        except ValueError as e:
            raise HTTPException(422, str(e))
        notifier.send("Mode changed", out["mode"], "warn")
        return out

    @app.post("/api/kill")
    def kill(req: KillReq):
        """Emergency stop: intentionally NOT behind the PIN so it can always be pressed."""
        out = system.emergency_stop(flatten=req.flatten)
        if req.flatten:
            try:
                out["options_flattened"] = options.flatten(datetime.now(IST), "emergency stop")
            except Exception as e:
                out.setdefault("errors", []).append(f"options flatten: {e}")
        notifier.send("EMERGENCY STOP", str(out), "error")
        return out

    @app.get("/api/golive")
    def golive_report():
        system.golive.check_demotion()
        return system.golive.report()

    class PromoteReq(BaseModel):
        phrase: str

    @app.post("/api/golive/promote")
    def golive_promote(req: PromoteReq, x_owner_pin: Optional[str] = Header(default=None)):
        try:
            return system.golive.promote(x_owner_pin, req.phrase)
        except PermissionError as e:
            raise HTTPException(403, str(e))

    @app.post("/api/kill/release", dependencies=[Depends(owner)])
    def kill_release():
        system.kill.release()
        system.pm.day_halted = False
        system.audit.record("kill_released", {}, actor="owner")
        return {"kill_switch": False, "mode": system.modes.mode, "note": "mode remains RESEARCH until you change it"}

    # ------------------------------------------------------------------ compliance / live gate
    @app.get("/api/compliance")
    def compliance():
        return {"checks": system.compliance.report(), "attestations": ATTESTATIONS}

    @app.post("/api/compliance/attest", dependencies=[Depends(owner)])
    def attest(req: AttestReq):
        try:
            system.compliance.attest(req.name, req.note)
        except ValueError as e:
            raise HTTPException(422, str(e))
        return {"checks": system.compliance.report()}

    @app.post("/api/compliance/revoke", dependencies=[Depends(owner)])
    def revoke(req: AttestReq):
        system.compliance.revoke(req.name)
        return {"checks": system.compliance.report()}

    @app.get("/api/live-gate")
    def live_gate():
        return system.gate.report()

    # ------------------------------------------------------------------ market / research
    @app.get("/api/market")
    def market():
        def build():
            out: Dict[str, Any] = {"source": system.md.source, "simulated": system.md.simulated, "indices": {}}
            for name in ("NIFTY 50", "SENSEX", "BANK NIFTY", "INDIA VIX", "NIFTY IT", "NIFTY AUTO", "NIFTY PHARMA",
                         "NIFTY FMCG", "NIFTY METAL"):
                try:
                    df = system.md.index_candles(name, "5m", 5)
                    today_bars = df[df.index.date == df.index[-1].date()]
                    before = df[df.index.date < df.index[-1].date()]
                    base = float(before["close"].iloc[-1]) if len(before) else float(today_bars["open"].iloc[0])
                    out["indices"][name] = {"last": round(float(df["close"].iloc[-1]), 2),
                                            "change_pct": round((float(df["close"].iloc[-1]) / base - 1) * 100, 2),
                                            "as_of": df.index[-1].isoformat(), "prev_close": round(base, 2),
                                            "source": system.md.source}
                except Exception as e:
                    out["indices"][name] = {"available": False, "error": str(e)[:80]}
            return out
        data = cached("market", 30, build)
        fresh = bool(board["at"]) and (datetime.now(IST) - datetime.fromisoformat(board["at"])).total_seconds() < 90
        if fresh and board["indices"]:
            data = {**data, "indices": {**data["indices"], **board["indices"]}}      # live 1-minute index levels
        rv = {u["symbol"]: u.get("rvol") for u in system.scanner.universe}
        uni = (sorted([{"symbol": k, "price": v["ltp"], "change_pct": v["chg"], "rvol": rv.get(k)} for k, v in board["prices"].items() if "chg" in v and k in system.cfg.config.watchlist],
                      key=lambda x: -x["change_pct"]) if fresh else sorted(system.scanner.universe, key=lambda x: -x["change_pct"]))
        adv = sum(1 for u in uni if u["change_pct"] > 0)
        live = board.get("live") or {"source": system.md.source, "ok": False, "error": None}
        return {**data, "feed": {**live, "age_s": (round((datetime.now(IST) - datetime.fromisoformat(board["at"])).total_seconds())
                                                   if board["at"] else None)}, "gainers": uni[:5], "losers": uni[-5:][::-1],
                "breadth": {"advancing": adv, "declining": len(uni) - adv, "universe": len(uni)},
                "regime": (board.get("regime") or {}).get("regime") if fresh and board.get("regime") else system.last_cycle.get("regime"),
                "regime_live": bool(fresh and board.get("regime")),
                "notes": ([f"live: NIFTY {board['indices']['NIFTY 50']['change_pct']:+.2f}% today, {board['regime']['breadth_pct']}% of watchlist advancing"]
                          if fresh and board.get("regime") and "NIFTY 50" in board["indices"] else []) + system.last_cycle.get("market_notes", [])}

    @app.get("/api/options")
    def options_view():
        """PAPER-ONLY, model-priced index options module. Places no real orders."""
        return {**options.snapshot(), "mode": system.modes.mode}

    @app.get("/api/desk")
    def desk_plan():
        """The trading desk's plan: bias, levels, option contracts and triggers, stock ideas with news, headlines. Gate only; no orders."""
        return {**(desk.plan or {"status": desk_status(datetime.now(IST)), "summary": "no plan yet: the desk refreshes every 5 minutes during market hours"}),
                "gate_enabled": system.cfg.config.desk_gate}

    # ---- options agent API ----
    def _need_agent():
        if optagent is None:
            raise HTTPException(404, "options agent is disabled (set OPTIONS_AGENT_ENABLED=true)")
        return optagent

    @app.get("/api/optagent/status")
    def optagent_status():
        return _need_agent().status()

    @app.post("/api/optagent/confirm/{token}", dependencies=[Depends(owner)])
    def optagent_confirm(token: str):
        return _need_agent().confirm(token, "owner")

    @app.post("/api/optagent/flatten", dependencies=[Depends(owner)])
    def optagent_flatten():
        return _need_agent().flatten_all("owner flatten (API)")

    class HaltReset(BaseModel):
        acknowledge: str

    @app.post("/api/optagent/reset-halt", dependencies=[Depends(owner)])
    def optagent_reset(r: HaltReset):
        return _need_agent().reset_halt("owner", r.acknowledge)

    @app.get("/api/radar")
    def radar():
        """Wide-universe breakout radar (up breakouts, breakdowns, near-breakouts). Ranking only; places no orders."""
        return {**(radar_state["result"] or {"scanned": 0, "breakout_up": [], "breakdown": [], "near": []}),
                "error": radar_state["error"], "feeding_trading_scan": system.extra_symbols}

    def manual_buys_locked() -> bool:
        """True while autopilot is running today (its 08:40 start wrote today's date) and MANUAL_BUYS_ALLOWED is not set."""
        if getattr(settings, "manual_buys_allowed", False):
            return False
        from ..config import ROOT as _R
        try:
            day = (_R / "research" / "reports" / ".autopilot_day").read_text().strip()
        except OSError:
            return False
        return day == datetime.now(IST).date().isoformat()

    def block_manual_buys() -> None:
        """Hand-placed BUYS are refused while autopilot runs: they bypass the indicator strategies and the research gate (the paper journal
        showed they were the losing trades). Sells/closes stay open (they reduce risk). Override: MANUAL_BUYS_ALLOWED=true in .env."""
        if manual_buys_locked():
            raise HTTPException(423, "Manual buys are disabled while autopilot is running: the system trades by its own indicator rules. "
                                     "Sells and closes still work. To allow manual buys, set MANUAL_BUYS_ALLOWED=true in .env and restart.")

    @app.post("/api/options/manual", dependencies=[Depends(owner)])
    def options_manual(req: OptReq):
        """Owner-requested PAPER option entry (model-priced). Skips the 3-scan wait but keeps every risk limit."""
        block_manual_buys()
        if system.modes.mode != "PAPER":
            raise HTTPException(409, "manual option trades are PAPER mode only")
        if system.kill.engaged:
            raise HTTPException(409, "kill switch engaged")
        r = options.manual_entry(req.index.upper(), req.kind.upper(), req.strike, req.note, datetime.now(IST),
                                 side=req.side.upper(), lots=req.lots, force=req.force)
        if not r["ok"]:
            raise HTTPException(409, r["why"])
        return r

    @app.get("/api/research/{index}")
    def research_index(index: str):
        """The full pre-trade dossier for NIFTY/BANKNIFTY: desk plan, 5m/10m/15m/1h/daily technicals, global cues, heavyweight news, IV, and a
        readiness verdict for each of the four basic directional / range stances. Read-only."""
        idx = index.upper()
        if idx not in OPT_IDX:
            raise HTTPException(422, "index must be NIFTY or BANKNIFTY")
        now = datetime.now(IST)
        d = research_dossier(idx, now)
        stances = {}
        for lab, direction, inst in (("bullish (long call / long future)", "UP", "long_premium"), ("bearish (long put / short future)", "DOWN", "long_premium"),
                                     ("range-bound (iron condor / short strangle)", "NEUTRAL", "short_premium")):
            stances[lab] = _ready.evaluate(direction=direction, instrument=inst, index=idx, now=now, desk=d["desk"], deep=d["deep"], glob=d["glob"], news=d["news"],
                                           iv=d["iv"], analysis={"entry_cost": 0, "reward_risk": None}, stop_rs=options.cfg["max_loss_rs"], entry_before=options.cfg["entry_before"])
        return {**d, "as_of": now.isoformat(), "stances": stances, "price": d["deep"]["price"]}

    @app.get("/api/recommendations")
    def recommendations():
        """BUY / SELL / WAIT calls for NIFTY, BANKNIFTY and the radar stocks, each with entry, invalidation, targets and the checks behind it.
        A call is only BUY or SELL when the pre-trade research gate says GO. Read-only: it places nothing."""
        from ..desk import recommend as _rec
        now = datetime.now(IST)
        calls = []
        for idx in OPT_SPECS:
            d = research_dossier(idx, now)
            st = {}
            for lab, direction, inst in (("bullish", "UP", "long_premium"), ("bearish", "DOWN", "long_premium"), ("range-bound", "NEUTRAL", "short_premium")):
                st[lab] = _ready.evaluate(direction=direction, instrument=inst, index=idx, now=now, desk=d["desk"], deep=d["deep"], glob=d["glob"], news=d["news"],
                                          iv=d["iv"], analysis={"entry_cost": 0, "reward_risk": None}, stop_rs=options.cfg["max_loss_rs"], entry_before=options.cfg["entry_before"])
            calls.append(_rec.index_call(idx, d, st, ((desk.plan or {}).get("options") or {}).get(idx)))
        p = desk.plan or {}
        return {"as_of": now.isoformat(), "index_calls": calls, "stock_calls": _rec.stock_calls(p.get("stocks", []), (p.get("market") or {}).get("bias", "NEUTRAL")),
                "global": (research_dossier("NIFTY", now)["glob"] or {}).get("summary"), "note": _rec.NOTE,
                "session": None if desk_status(now) in ("ACTIVE", "LOCKED", "OBSERVING") else "Market is closed: these are the setups from the last session. They are re-checked at the next open and may no longer hold."}

    @app.get("/api/options/analyze")
    def options_analyze(index: str = "NIFTY", kind: str = "CE", side: str = "BUY", strike: Optional[float] = None, lots: Optional[int] = None):
        """What-if: price, size, greeks, break-even, odds, margin and a P&L scenario grid for a contract. Places nothing."""
        return options.analyze(index.upper(), kind.upper(), strike, side.upper(), lots, datetime.now(IST))

    @app.get("/api/reviews")
    def reviews(limit: int = Query(60, ge=1, le=300), day: Optional[str] = None):
        return {"reviews": _hr.list_reviews(limit, day)}

    @app.get("/api/reviews/{day}/{rid}")
    def review_detail(day: str, rid: str):
        r = _hr.get_review(f"{day}/{rid}")
        if not r:
            raise HTTPException(404, "no such review")
        return r

    @app.get("/api/reviews/{day}/{rid}/chart.svg")
    def review_chart(day: str, rid: str):
        from fastapi.responses import Response
        p = _hr.chart_path(f"{day}/{rid}")
        if not p:
            raise HTTPException(404, "no such chart")
        return Response(p.read_text(encoding="utf-8"), media_type="image/svg+xml", headers={"Cache-Control": "max-age=3600"})

    @app.get("/api/fno/chain")
    def fno_chain(index: str = "NIFTY", strikes: int = Query(10, ge=3, le=25)):
        """Model option chain + futures fair value + IV percentile. Read-only. (No OI/PCR/max pain: needs a licensed exchange feed.)"""
        if index.upper() not in OPT_SPECS:
            raise HTTPException(422, "index must be one of " + ", ".join(OPT_SPECS))
        return options.chain(index.upper(), datetime.now(IST), strikes)

    @app.get("/api/fno/presets")
    def fno_presets(index: str = "NIFTY", lots: int = Query(1, ge=1, le=10)):
        from ..options import strategies as _st
        from ..options.paper import SPECS
        idx = index.upper()
        if idx not in SPECS:
            raise HTTPException(422, "index must be NIFTY or BANKNIFTY")
        c = options.fno_context(idx, datetime.now(IST))
        atm = round(c["spot"] / c["spec"]["step"]) * c["spec"]["step"]
        em = c["spot"] * c["iv"] * (max(c["t"], 1e-6) ** 0.5)
        return {n: _st.preset(n, atm, c["spec"]["step"], lots, em=em) for n in _st.PRESET_NAMES}

    @app.post("/api/fno/strategy/analyze")
    def fno_analyze(req: StratReq):
        """Payoff curve, break-evens, odds, greeks, margin for a multi-leg strategy. Places nothing."""
        return options.strategy_analyze(req.index.upper(), [l.model_dump() for l in req.legs], datetime.now(IST))

    @app.post("/api/fno/strategy/place", dependencies=[Depends(owner)])
    def fno_place(req: StratReq):
        block_manual_buys()
        if system.modes.mode != "PAPER":
            raise HTTPException(409, "strategies are PAPER mode only")
        if system.kill.engaged:
            raise HTTPException(409, "kill switch engaged")
        r = options.strategy_place(req.index.upper(), [l.model_dump() for l in req.legs], req.note or "dashboard", datetime.now(IST), req.label, force=req.force)
        if not r["ok"]:
            raise HTTPException(409, r["why"])
        return r

    @app.post("/api/fno/strategy/close/{pid}", dependencies=[Depends(owner)])
    def fno_close(pid: str):
        if not options.close_package(pid, datetime.now(IST)):
            raise HTTPException(404, "no such open strategy")
        return {"closed": pid}

    @app.post("/api/options/close/{index}", dependencies=[Depends(owner)])
    def options_close(index: str):
        if not options.close_one(index.upper(), datetime.now(IST)):
            raise HTTPException(404, "no open option position on that index")
        return {"closed": index.upper()}

    @app.get("/api/rotation")
    def rotation():
        """Monthly momentum shortlist + a VIRTUAL paper portfolio. Research only: places no orders, independent of the trading engine."""
        from ..research import rotation as rot
        from ..config import ROOT as _RT
        from ..state_store import atomic_write_json
        last_good = _RT / "data" / "rotation_last_good.json"
        def build():
            px, nifty, stale = rot.fetch_prices(rot.universe(), system.md)
            out = rot.update(px, nifty)
            note = stale.pop("_source", None)
            out["stale_symbols"] = stale
            out["stale"] = bool(stale)
            out["data_source_note"] = note
            atomic_write_json(last_good, out)
            return out
        try:
            return cached("rotation", 600, build)
        except Exception as e:                                  # feed down AND nothing cached: serve the last good payload, clearly marked
            from ..state_store import read_json
            prev = read_json(last_good, None)
            if prev:
                prev.update(stale=True, stale_reason=f"{type(e).__name__}: {str(e)[:140]}")
                return prev
            raise HTTPException(502, f"rotation data unavailable: {type(e).__name__}: {str(e)[:120]}")

    @app.get("/api/research")
    def research():
        lc = system.last_cycle
        return {"as_of": lc.get("at"), "regime": lc.get("regime"), "candidates": lc.get("candidates", []),
                "technical": system.last_tech, "news": system.last_news,
                "rejected": system.scanner.rejected, "data_source": lc.get("data_source")}

    @app.get("/api/candles/{symbol}")
    def candles(symbol: str, bars: int = Query(150, le=500), interval: str = Query("5m", pattern="^(1m|5m|15m|1h)$")):
        from ..strategies import indicators as ind
        sym = symbol.upper()
        days = {"1m": 3, "5m": 5, "15m": 12, "1h": 40}[interval]
        try:
            src = (lambda: system.md.index_candles(OPT_IDX[sym], interval, days)) if sym in OPT_IDX else (lambda: system.md.candles(sym, interval, days))
            df = cached(f"c:{sym}:{interval}", 20, lambda: ind.add_all(src()))
        except Exception as e:
            raise HTTPException(404, f"no data for {sym}: {str(e)[:80]}")
        d = df.tail(bars)
        keys = ("ema9", "ema20", "vwap", "rsi", "macd", "macd_sig", "macd_hist", "bb_up", "bb_lo")

        def f(v):
            return None if pd.isna(v) else round(float(v), 4)

        rows = [{"time": int(ts.timestamp()), "open": float(r.open), "high": float(r.high), "low": float(r.low),
                 "close": float(r.close), "volume": float(r.volume), **{k: f(getattr(r, k)) for k in keys}}
                for ts, r in d.iterrows()]
        sup, res = ind.pivots(df)
        levels = {"support": sup, "resistance": res, "signal": None, "position": None}
        with system.db.session() as s:
            sig = s.scalars(select(SignalRow).where(SignalRow.symbol == sym).order_by(SignalRow.id.desc()).limit(1)).first()
        if sig and sig.ts.date() == datetime.now(IST).date():
            levels["signal"] = {"entry": sig.entry, "stop": sig.stop, "target": sig.target, "strategy": sig.strategy}
        pos = system.pm.positions.get(sym)
        if pos is not None:
            levels["position"] = {"entry": pos.entry, "stop": pos.stop, "target": pos.target}
        return {"symbol": sym, "interval": interval, "source": system.md.source, "simulated": system.md.simulated,
                "bars": rows, "levels": levels}

    # ------------------------------------------------------------------ manual PAPER demo trades (excluded from validation)
    @app.post("/api/paper/demo-buy", dependencies=[Depends(owner)])
    def demo_buy(req: DemoReq):
        """Buy via the normal execution path (mode gate, kill switch, paper broker). PAPER mode only. Strategy 'manual_demo'
        is excluded from the paper-validation statistics."""
        block_manual_buys()
        from ..trading.types import RawSignal, RiskDecision, TradeProposal
        if system.modes.mode != "PAPER":
            raise HTTPException(409, "demo trades are PAPER mode only")
        sym = req.symbol.upper()
        if not 1 <= req.qty <= 200:
            raise HTTPException(422, "qty must be 1-200")
        if sym in system.pm.positions:
            raise HTTPException(409, f"{sym} already has an open position")
        q = system.quotes([sym]).get(sym)
        if q is None:
            raise HTTPException(404, f"no quote for {sym}")
        now = datetime.now(IST)
        stop = req.stop if req.stop is not None else round(q.ltp * 0.997, 2)
        target = req.target if req.target is not None else round(q.ltp * 1.005, 2)
        if not (0 < stop < q.ltp < target):
            raise HTTPException(422, f"need stop < price ({q.ltp}) < target")
        if (q.ltp - stop) / q.ltp * 100 > 2.0:
            raise HTTPException(422, "stop is more than 2% away")
        sig = RawSignal(sym, "manual_demo", q.ltp, stop, target, now.isoformat(),
                        ["manual trade from the dashboard (not a strategy signal)" + (f": {req.note}" if req.note else "")])
        prop = TradeProposal(sig, quote=q)
        r = system.exec.enter(prop, RiskDecision(True, req.qty, ["manual demo"]), system.pm.state(now))
        if r.filled_qty > 0:
            system.pm.open_position(prop, r.filled_qty, r.avg_price, now)
        return {"status": r.status, "filled": r.filled_qty, "avg_price": r.avg_price, "message": r.message,
                "stop": sig.stop, "target": sig.target}

    @app.post("/api/paper/sell/{symbol}", dependencies=[Depends(owner)])
    def paper_sell(symbol: str):
        if system.modes.mode != "PAPER":
            raise HTTPException(409, "PAPER mode only")
        pos = system.pm.positions.get(symbol.upper())
        if pos is None:
            raise HTTPException(404, "no such open position")
        ok = system.pm._do_exit(pos, "manual sell (dashboard)", datetime.now(IST))
        if ok:
            system.pm.positions.pop(symbol.upper(), None)
            system.pm._save()
        return {"sold": ok}

    # ---- assistant: one agent, many playbooks (read-only tools) ----
    from pathlib import Path as _Path
    from ..assistant.agent import AssistantAgent

    def _trades_today():
        today = datetime.now(IST).date().isoformat()
        return [{"label": f"{t.get('side', 'BUY')} {t.get('index', '?')} {float(t.get('strike', 0)):.0f}{t.get('kind', '')}", "net_pnl": t.get("net_pnl", 0.0), "why": t.get("exit_reason", "")}
                for t in options.state["trades"] if str(t.get("exit_ts", ""))[:10] == today]

    def _opt_day():
        d = dict(options.state["day"])
        return d if d.get("date") == datetime.now(IST).date().isoformat() else {"date": "", "trades": 0, "pnl": 0.0}

    def _recent_closed(n: int = 8):
        """Newest-first closed trades across equity and options, for 'why did the last trade lose'."""
        rows = []
        try:
            for t in system.pm.journal(system.modes.mode if system.modes.mode != "RESEARCH" else "PAPER")[-n:]:
                rows.append({"ts": t.exit_ts, "label": f"{t.symbol} ({t.strategy})", "net_pnl": float(t.net_pnl or 0), "why": t.exit_reason, "entry_reason": (t.entry_reason or "")[:200]})
        except Exception:
            log.exception("equity journal for assistant failed")
        for t in options.state["trades"][-n:]:
            try:
                ts = datetime.fromisoformat(str(t.get("exit_ts")))
            except Exception:
                continue
            rows.append({"ts": ts, "label": f"{t.get('side', 'BUY')} {t.get('index', '?')} {float(t.get('strike', 0)):.0f}{t.get('kind', '')}", "net_pnl": float(t.get("net_pnl", 0.0)),
                         "why": t.get("exit_reason", ""), "entry_reason": str(t.get("note", ""))[:200]})
        for r in rows:
            if r["ts"].tzinfo is None:
                r["ts"] = r["ts"].replace(tzinfo=IST)
        rows.sort(key=lambda r: r["ts"], reverse=True)
        return [{**r, "when": r["ts"].astimezone(IST).strftime("%d %b %H:%M")} for r in rows[:n]]

    assistant_ctx = {"status": system.status, "options": options.snapshot, "desk": lambda: desk.plan, "research": lambda ix: research_index(ix), "recs": lambda: recommendations(),
                     "pnl": lambda: pnl_summary(), "equity_positions": lambda: list(system.pm.positions), "opt_cfg": lambda: options.cfg, "opt_day": _opt_day,
                     "options_totals": options.totals, "trades_today": _trades_today,
                     "health": lambda: health(), "golive": lambda: golive_report(), "recent_closed": lambda: _recent_closed()}
    assistant = AssistantAgent(assistant_ctx, getattr(system, "llm", None), _Path(__file__).resolve().parents[2] / "playbooks")

    @app.get("/api/assistant/playbooks")
    def assistant_playbooks():
        return {"playbooks": assistant.listing(), "llm": type(getattr(system, "llm", None)).__name__,
                "add_your_own": "drop a JSON file into backend/playbooks/ (id, title, triggers, steps of read-only tools)"}

    @app.post("/api/assistant/run")
    def assistant_run(req: PlaybookReq):
        prm = {k: v.upper() for k, v in (("index", req.index), ("direction", req.direction)) if v}
        r = assistant.run_id(req.playbook, prm)
        if not r.get("ok"):
            raise HTTPException(404, r["reply"])
        return r

    @app.post("/api/chat", dependencies=[Depends(owner)])
    def chat(req: ChatReq):
        """Chat/voice assistant. Deterministic command parsing (chat_intent.parse), then the SAME guarded handlers the
        dashboard buttons use: PAPER only, kill switch, risk limits, owner PIN. Never touches live mode or the kill switch."""
        from ..chat_intent import parse
        it = parse(req.text)
        kind = it["intent"]
        import re as _re
        asked = bool(_re.match(r"\s*(is it|is this|is that|should i|can i|could i|would it|do you think|why|how|what if|am i)\b", req.text, _re.I))
        # informational questions go to the playbook agent; a question ("should I sell the put?") must never be read as a trade command
        if kind in ("unknown", "status") or (asked and kind in ("options_trade", "equity_buy", "sell", "flatten_options", "pause")):
            ans = assistant.handle(req.text)
            if ans:
                return {"ok": True, "intent": "playbook" if ans.get("playbook") else "answer", **ans}
        def fail(e: HTTPException):
            return {"ok": False, "intent": kind, "reply": f"Not done: {e.detail}"}
        try:
            if kind == "help":
                return {"ok": True, "intent": kind, "reply": "Try: \"take a trade in options\", \"buy NIFTY call\", \"buy BANKNIFTY put 52000\", "
                        "\"buy 10 RELIANCE\", \"sell RELIANCE\", \"close options\", \"show positions\", \"what should I buy?\" (recommendations). Paper mode only; every risk limit still applies."}
            if kind == "recommend":
                rc = recommendations()
                lines = [f"{c['headline']} (confidence {c['confidence']})" for c in rc["index_calls"]]
                top = [x for x in rc["stock_calls"] if x["action"] in ("BUY", "SELL")][:3]
                lines += [f"{x['action']} {x['symbol']} near {x['price']}, stop {x['stop']}, targets {x['target_1']} / {x['target_2']}" for x in top]
                if not top:
                    lines.append("No stock passes the checks as a BUY or SELL right now.")
                return {"ok": True, "intent": kind, "reply": " | ".join(lines) + " | " + rc["note"], "detail": rc}
            if kind == "unsupported":
                return {"ok": False, "intent": kind, "reply": it["why"]}
            if kind == "pause":                    # risk-reducing only, same action as Telegram /pause: no new entries, exits keep running
                msg = tg_pause("chat")
                return {"ok": True, "intent": kind, "reply": msg + " Resuming needs the dashboard and your PIN."}
            if kind == "status":
                st = system.status()
                snap = options.snapshot()
                ops = snap.get("positions") or []
                opl = sum(p.get("unrealised", 0) for p in ops)
                return {"ok": True, "intent": kind, "reply": f"Mode {st['mode']}. Equity Rs {st['equity']:,.0f}, today {st['today_pnl']:+,.0f}. "
                        f"{st['open_positions']} equity position(s): {', '.join(system.pm.positions) or 'none'}. "
                        f"{len(ops)} option position(s)" + (": " + "; ".join(f"{p['side']} {p['index']} {p['strike']:.0f}{p['kind']} {p.get('unrealised', 0):+,.0f}" for p in ops) if ops else "") + "."}
            if kind == "sell":
                r = paper_sell(it["symbol"])
                return {"ok": bool(r["sold"]), "intent": kind, "reply": f"Sold {it['symbol']}." if r["sold"] else f"Could not sell {it['symbol']}."}
            if kind == "flatten_options":
                if it.get("index"):
                    ok = options.close_one(it["index"], datetime.now(IST), "owner close (chat)")
                    return {"ok": ok, "intent": kind, "reply": f"Closed the {it['index']} option position." if ok else f"No open {it['index']} option position."}
                n = options.flatten(datetime.now(IST))
                return {"ok": True, "intent": kind, "reply": f"Closed {n} paper option position(s)."}
            if kind == "equity_buy":
                r = demo_buy(DemoReq(symbol=it["symbol"], qty=it["qty"], note="chat command"))
                return {"ok": r["filled"] > 0, "intent": kind, "reply": f"{r['status']}: bought {r['filled']} {it['symbol']} @ {r['avg_price']} "
                        f"(stop {r['stop']}, target {r['target']}). {r['message'] or ''}".strip()}
            if kind == "options_trade":
                k, why = it["kind"], ""
                if k is None:      # no direction said: follow today's index move (disclosed; this is not an edge)
                    nm = {"NIFTY": "NIFTY 50", "BANKNIFTY": "BANK NIFTY", "SENSEX": "SENSEX"}.get(it["index"], "NIFTY 50")
                    sn = glive.index_snaps([nm]).get(nm)
                    k = "CE" if (sn is None or (sn.change_pct or 0) >= 0) else "PE"
                    why = f" You gave no direction, so I followed today's {it['index']} move ({'up' if k == 'CE' else 'down'}); that is a simple rule, not a proven edge."
                side = it.get("side", "BUY")
                if it.get("analyze_only"):
                    r = options_analyze(it["index"], k, side, it["strike"], it.get("lots"))
                    if not r.get("ok"):
                        return {"ok": False, "intent": kind, "reply": f"Cannot price that: {r.get('why')}"}
                    a = r["analysis"]
                    return {"ok": True, "intent": kind, "detail": r, "reply": f"{side} {it['index']} {r['contract']['strike']:.0f}{k} x{r['contract']['lots']}: "
                            f"break-even {a['breakeven']:,.0f}, model win chance {a['pop_pct']}%, loss at stop Rs {a['loss_at_stop']:,.0f}, "
                            f"gain at target Rs {a['gain_at_target']:,.0f}, margin Rs {a['margin']:,.0f}. {a['notes'][0]} Nothing was placed."}
                r = options_manual(OptReq(index=it["index"], kind=k, strike=it["strike"], note="chat command", side=side, lots=it.get("lots")))
                a, pz = r["analysis"], r["position"]
                return {"ok": True, "intent": kind, "reply": f"Paper trade taken: {side} {it['index']} {pz['strike']:.0f}{k} x{pz['lots']} @ {pz['entry_premium']} "
                        f"(stop {pz['stop']}, target {pz['target']}). Break-even {a['breakeven']:,.0f}, model win chance {a['pop_pct']}%, "
                        f"risk at stop Rs {a['loss_at_stop']:,.0f}. {why}", "detail": r}
        except HTTPException as e:
            return fail(e)
        return {"ok": False, "intent": "unknown", "reply": "I didn't understand that, so I did nothing. " + assistant.fallback_reply()}

    @app.get("/api/signals")
    def signals(limit: int = Query(100, le=500)):
        with system.db.session() as s:
            rows = s.scalars(select(SignalRow).order_by(SignalRow.id.desc()).limit(limit)).all()
            dec = s.scalars(select(DecisionRow).order_by(DecisionRow.id.desc()).limit(limit)).all()
        return {"signals": [{"ts": r.ts.isoformat(), "bar": r.bar_ts, "symbol": r.symbol, "strategy": r.strategy,
                             "entry": r.entry, "stop": r.stop, "target": r.target, "reasons": r.reasons} for r in rows],
                "decisions": [{"ts": r.ts.isoformat(), "symbol": r.symbol, "action": r.action, "strategy": r.strategy,
                               "risk_approved": r.risk_approved, "risk_reasons": r.risk_reasons, **r.payload} for r in dec],
                "last_cycle": system.last_cycle}

    # ------------------------------------------------------------------ portfolio / orders / journal
    @app.get("/api/positions")
    def positions():
        return {"mode": system.modes.mode, "positions": [p.to_dict() for p in system.pm.positions.values()],
                "broker_positions": _broker_positions(system), "reconcile_issue": system.pm.last_reconcile_issue}

    @app.get("/api/orders")
    def orders(limit: int = Query(200, le=1000)):
        with system.db.session() as s:
            rows = s.scalars(select(OrderRow).order_by(OrderRow.id.desc()).limit(limit)).all()
        return [{"id": r.id, "ts": r.ts.isoformat(), "mode": r.mode, "broker": r.broker, "broker_order_id": r.broker_order_id,
                 "symbol": r.symbol, "side": r.side, "qty": r.qty, "type": r.order_type, "price": r.price,
                 "trigger": r.trigger_price, "status": r.status, "filled": r.filled_qty, "avg_price": r.avg_price,
                 "purpose": r.purpose, "message": r.message} for r in rows]

    @app.get("/api/trades")
    def trades(mode: Optional[str] = None, limit: int = Query(500, le=2000)):
        with system.db.session() as s:
            q = select(TradeRow).order_by(TradeRow.id.desc()).limit(limit)
            if mode:
                q = q.where(TradeRow.mode == mode)
            rows = s.scalars(q).all()
        return [{c.name: (getattr(r, c.name).isoformat() if isinstance(getattr(r, c.name), datetime) else getattr(r, c.name))
                 for c in TradeRow.__table__.columns} for r in rows]

    @app.get("/api/performance")
    def performance(period: str = "day", mode: Optional[str] = None):
        if period not in ("day", "week", "month", "all"):
            raise HTTPException(422, "period must be day, week, month or all")
        return system.perf_agent.report(mode or system.modes.mode, period)

    @app.get("/api/equity")
    def equity(limit: int = Query(500, le=5000), mode: Optional[str] = None):
        """Equity curve of the CURRENT mode. Every restart boots RESEARCH and writes a capital-only snapshot there; mixing those
        rows in drew fake spikes on the PAPER curve. Pass mode=ALL for everything."""
        want = (mode or system.modes.mode).upper()
        with system.db.session() as s:
            q = select(EquityRow).order_by(EquityRow.id.desc()).limit(limit)
            if want != "ALL":
                q = select(EquityRow).where(EquityRow.mode == want).order_by(EquityRow.id.desc()).limit(limit)
            rows = s.scalars(q).all()
        rows = list(reversed(rows))                                   # oldest first
        # A capital change (e.g. Rs 50k -> Rs 2L) is not performance. Where equity jumps by >50% between two snapshots, shift the older
        # points by the jump so the curve shows trading P&L only; the unshifted value stays in raw_equity.
        out, off = [], 0.0
        for i in range(len(rows) - 1, -1, -1):
            if i < len(rows) - 1 and rows[i].equity > 0 and abs(rows[i + 1].equity / rows[i].equity - 1) > 0.5:
                off += rows[i + 1].equity - rows[i].equity
            out.append({"ts": rows[i].ts.isoformat(), "equity": round(rows[i].equity + off, 2), "raw_equity": rows[i].equity,
                        "cash": rows[i].cash, "mode": rows[i].mode, "rebased": bool(off)})
        return out[::-1]

    @app.get("/api/risk")
    def risk():
        cfg, st = system.cfg.config, system.pm.state()
        day_loss = cfg.capital * cfg.daily_loss_pct / 100
        peak = max(st.peak_equity, cfg.capital)
        return {"capital": cfg.capital, "daily_loss_limit": round(day_loss, 2), "today_pnl": round(st.realized_today + st.unrealised(), 2),
                "remaining_risk_budget": round(day_loss + min(st.realized_today + st.unrealised(), 0), 2),
                "weekly_loss_limit": round(cfg.capital * cfg.weekly_loss_pct / 100, 2), "week_pnl": round(st.realized_week + st.unrealised(), 2),
                "max_deployment": round(cfg.capital * cfg.max_deployment_pct / 100, 2), "exposure": round(st.invested(), 2),
                "drawdown_pct": round((peak - st.equity()) / peak * 100, 2), "max_drawdown_pct": cfg.max_drawdown_pct,
                "positions": len(st.positions), "max_positions": cfg.max_positions, "halted": system.pm.day_halted,
                "kill_switch": system.kill.info(), "uncertain_orders": len(system.exec.uncertain),
                "reconcile_issue": system.pm.last_reconcile_issue}

    # ------------------------------------------------------------------ agents / audit / strategies
    @app.get("/api/agents")
    def agents():
        with system.db.session() as s:
            ev = s.scalars(select(AgentEventRow).order_by(AgentEventRow.id.desc()).limit(100)).all()
        return {"agents": [a.info() for a in system.agents],
                "events": [{"ts": e.ts.isoformat(), "agent": e.agent, "status": e.status, "summary": e.summary,
                            "error": e.error, "ms": e.duration_ms} for e in ev]}

    @app.get("/api/audit")
    def audit(limit: int = Query(100, le=1000)):
        return {"intact": system.audit.verify(), "entries": system.audit.recent(limit)}

    @app.get("/api/strategies")
    def strategies():
        with system.db.session() as s:
            rows = {r.name: r for r in s.scalars(select(StrategyStateRow))}
        out = []
        for n, st in default_strategies().items():
            r = rows.get(n)
            out.append({"name": n, "description": (st.__doc__ or "").strip(), "enabled": system.cfg.config.strategies_enabled.get(n, False),
                        "validated": bool(r and r.validated), "approved": bool(r and r.approved),
                        "validated_at": r.validated_at.isoformat() if r and r.validated_at else None,
                        "validation": r.validation if r else None})
        return out

    @app.post("/api/strategies/{name}/backtest", dependencies=[Depends(owner)])
    def run_backtest(name: str, days: int = 59):
        strat = default_strategies().get(name)
        if not strat:
            raise HTTPException(404, "unknown strategy")
        jid = uuid.uuid4().hex[:8]
        jobs[jid] = {"status": "RUNNING", "strategy": name}

        def work():
            try:
                md = system.md
                frames = {}
                for sym in system.cfg.config.watchlist:
                    try:
                        frames[sym] = md.candles(sym, "5m", days)
                    except Exception:
                        pass
                try:
                    idx = md.index_candles("NIFTY 50", "5m", days)
                except Exception:
                    idx = None
                if not frames:
                    raise RuntimeError("no market data available")
                rep = validate(strat, frames, idx, system.cfg.config)
                store_validation(system.db, rep)
                system.audit.record("strategy_validated", {"strategy": name, "passed": rep["passed"]})
                jobs[jid] = {"status": "DONE", "strategy": name, "passed": rep["passed"], "metrics": rep["overall"]}
            except Exception as e:
                jobs[jid] = {"status": "ERROR", "strategy": name, "error": str(e)}
        threading.Thread(target=work, daemon=True).start()
        return {"job": jid}

    @app.get("/api/jobs/{jid}")
    def job(jid: str):
        if jid not in jobs:
            raise HTTPException(404, "unknown job")
        return jobs[jid]

    @app.post("/api/strategies/{name}/approve", dependencies=[Depends(owner)])
    def approve(name: str):
        from datetime import timezone
        with system.db.session() as s:
            r = s.get(StrategyStateRow, name)
            if not r or not r.validated:
                raise HTTPException(409, "strategy has not passed independent validation; run and pass the backtest first")
            r.approved, r.approved_at = True, datetime.now(timezone.utc)
        system.audit.record("strategy_approved", {"strategy": name}, actor="owner")
        return {"strategy": name, "approved": True}

    @app.post("/api/strategies/{name}/revoke", dependencies=[Depends(owner)])
    def revoke_strategy(name: str):
        with system.db.session() as s:
            r = s.get(StrategyStateRow, name)
            if r:
                r.approved = False
        system.audit.record("strategy_revoked", {"strategy": name}, actor="owner")
        return {"strategy": name, "approved": False}

    @app.post("/api/cycle/run", dependencies=[Depends(owner)])
    def run_cycle():
        return system.cycle()

    # ------------------------------------------------------------------ Zerodha (official login only)
    store = TokenStore(settings.secrets_dir)
    zauth = ZerodhaAuth(settings.kite_api_key, settings.kite_api_secret, store)

    def connect_zerodha(token: str) -> Dict[str, Any]:
        client = ZerodhaClient(settings.kite_api_key, token, on_session_expired=lambda: _session_expired(system, notifier))
        inst = InstrumentMaster(client, settings.secrets_dir)
        n = inst.load()
        ticker = None
        try:
            wl = [s for s in system.cfg.config.watchlist if inst.token(s)]
            ticker = ZerodhaTicker(settings.kite_api_key, token, {inst.token(s): s for s in wl})
            ticker.start([inst.token(s) for s in wl])
        except Exception as e:
            log.warning("websocket not started: %s", e)
        system.live_broker = ZerodhaBroker(client, inst, ticker)
        system.audit.record("broker_connected", {"broker": "zerodha", "startup_reconcile": system.startup_reconcile(system.live_broker).get("issues")})
        prof = system.live_broker.profile()
        system.audit.record("zerodha_connected", {"user_id": prof.get("user_id"), "instruments": n})
        return {"user_id": prof.get("user_id"), "instruments": n, "websocket": bool(ticker)}

    @app.get("/api/broker/status")
    def broker_status():
        return {"configured": zauth.configured, "connected": system.live_broker is not None,
                "broker": getattr(system.live_broker, "name", None), "primary_broker": settings.primary_broker, "groww_configured": bool(settings.groww_api_key),
                "token_valid_today": store.load() is not None,
                "websocket_healthy": bool(system.live_broker and system.live_broker.ticker and system.live_broker.ticker.healthy()),
                "static_ip_note": "Orders from the API must come from the static IP registered with Zerodha."}

    @app.post("/api/broker/groww/connect", dependencies=[Depends(owner)])
    def groww_connect():
        """Authenticate to Groww with the credentials in .env. Refuses unless the account can trade NSE cash equity."""
        if not settings.groww_api_key:
            raise HTTPException(400, "GROWW_API_KEY is not set in .env")
        try:
            b = GrowwBroker(GrowwClient(groww_login(settings.groww_api_key, settings.groww_totp_secret or "",
                                                    settings.groww_api_secret or "")))
            prof, funds, why = b.profile(), b.funds(), b.equity_ready()
        except Exception as e:
            raise HTTPException(502, f"Groww login failed: {type(e).__name__}: {str(e)[:200]}")
        if why:
            raise HTTPException(409, {"connected": False, "reasons": why, "funds": funds})
        system.live_broker = b
        system.audit.record("groww_connected", {"user_id": prof.get("user_id"), "funds": funds})
        rec = system.startup_reconcile(b)                       # trust the broker over memory before anything can trade
        return {"connected": True, "user_id": prof.get("user_id"), "funds": funds, "reconcile_issues": rec.get("issues", []),
                "halted": system.pm.day_halted}

    @app.get("/api/broker/zerodha/login-url")
    def zerodha_login_url():
        try:
            return {"url": zauth.login_url()}
        except Exception as e:
            raise HTTPException(400, str(e))

    @app.get("/api/broker/zerodha/callback")
    def zerodha_callback(request_token: str, status: str = "success"):
        if status != "success":
            raise HTTPException(400, "login was not completed")
        try:
            zauth.complete_login(request_token)
            return connect_zerodha(store.load())
        except Exception as e:
            raise HTTPException(400, f"login failed: {e}")

    @app.post("/api/broker/zerodha/reconnect", dependencies=[Depends(owner)])
    def zerodha_reconnect():
        tok = store.load()
        if not tok:
            raise HTTPException(409, "no valid token today: log in via the login URL")
        return connect_zerodha(tok)

    @app.post("/api/broker/zerodha/disconnect", dependencies=[Depends(owner)])
    def zerodha_disconnect():
        if system.live_broker and system.live_broker.ticker:
            system.live_broker.ticker.stop()
        system.live_broker = None
        system.modes.force_research("broker disconnected")
        store.clear()
        return {"connected": False}

    # ------------------------------------------------------------------ AI analyst + paper trial
    @app.get("/api/ai")
    def ai_status(limit: int = Query(50, le=500)):
        from ..database.models import LLMReviewRow
        cfg = system.cfg.config
        with system.db.session() as s:
            rows = s.scalars(select(LLMReviewRow).order_by(LLMReviewRow.id.desc()).limit(limit)).all()
            recent = [{"ts": r.ts.isoformat(), "mode": r.mode, "llm_mode": r.llm_mode, "symbol": r.symbol, "strategy": r.strategy,
                       "side": r.side, "entry": r.entry, "ok": r.ok, "verdict": r.verdict, "confidence": r.confidence,
                       "size_multiplier": r.size_multiplier, "effect": r.effect, "model": r.model, "latency_ms": r.latency_ms,
                       "review": r.review} for r in rows]
        return {"provider": settings.llm_provider, "model": system.analyst.model_name, "base_url": settings.llm_base_url,
                "reasoning_effort": settings.llm_reasoning_effort, "timeout_s": settings.llm_timeout_s,
                "llm_mode": cfg.llm_mode, "min_confidence": cfg.llm_min_confidence, "fail_mode": cfg.llm_fail_mode,
                "max_reviews_per_cycle": cfg.llm_max_reviews, "cycle_budget_s": cfg.llm_cycle_budget_s,
                "analyst": system.analyst.info(), "recent": recent}

    @app.post("/api/ai/test", dependencies=[Depends(owner)])
    def ai_test():
        """Sends one synthetic proposal to the model so you can check it is installed, how long it takes and what it answers.
        The result is NOT stored and has no effect on trading."""
        ctx = {"time_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M"), "TEST": "synthetic example, not a real trade",
               "proposal": {"symbol": "TESTSTOCK", "side": "LONG", "strategy": "orb", "entry": 1000.0, "stop": 992.0, "target": 1016.0,
                            "reward_risk": 2.0, "stop_distance_pct": 0.8, "rule_reasons": ["broke the 15-minute opening range high"], "rule_score_0_100": 58},
               "technicals_5m": {"trend": "UP", "rsi": 71.5, "adx": 18.0, "vwap": 996.0, "rvol": 0.9, "resistance": [1004.0]},
               "market": {"regime": "SIDEWAYS", "nifty_change_pct": -0.4, "breadth_advancing_pct": 38},
               "news": {"available": True, "risk": "NONE", "headlines": []},
               "strategy_track_record": {"backtest": "REJECTED: profit factor 0.38 over 42 trades"}}
        rv = system.analyst.review(ctx)
        return {"model": system.analyst.model_name, "review": rv.public(),
                "thinking_preview": (getattr(system.analyst.llm, "last_thinking", "") or "")[:1500]}

    @app.get("/api/paper-trial")
    def paper_trial():
        from ..compliance.paper_trial import report
        return report(system.db, system.cfg.config, system.golive)

    @app.get("/api/notifications")
    def notifications():
        return list(notifier.recent)

    # ------------------------------------------------------------------ websocket
    def _with_live_price(d: dict) -> dict:
        """Display only: show the freshest board price and the matching unrealised P&L for an open position."""
        px = board["prices"].get(d["symbol"])
        if px:
            d["last_price"] = px["ltp"]
            d["unrealised"] = round((px["ltp"] - d["entry"]) * d["qty"] - d.get("entry_charges", 0.0), 2)
        return d

    @app.websocket("/ws")
    async def ws(sock: WebSocket):
        """Full snapshot every second; between those, a light price frame every 250 ms whenever a tick changed anything.
        The client merges frames, so the board moves with the market instead of once a second."""
        await sock.accept()
        last_full, last_sig = 0.0, None
        try:
            while True:
                now = time.monotonic()
                if now - last_full >= 1.0:
                    last_full = now
                    frame = {"ts": datetime.now(IST).isoformat(), "status": await asyncio.to_thread(lambda: with_total(system.status())),
                             "positions": [_with_live_price(p.to_dict()) for p in system.pm.positions.values()],
                             "prices": board["prices"], "prices_at": board["at"],
                             "indices": board["indices"], "feed": board.get("live"),
                             "last_cycle": system.last_cycle,
                             "agents": [{"name": a.name, "status": a.status, "task": a.task} for a in system.agents],
                             "stream": (glive.stream_status() if hasattr(glive, "stream_status") else None),
                             "notifications": list(notifier.recent)[:5]}
                    last_sig = board["at"]
                    await sock.send_json(json_safe(frame))
                elif board["at"] != last_sig:
                    last_sig = board["at"]
                    await sock.send_json(json_safe({"ts": datetime.now(IST).isoformat(), "prices": board["prices"], "prices_at": board["at"],
                                                    "indices": board["indices"], "feed": board.get("live"),
                                                    "positions": [_with_live_price(p.to_dict()) for p in system.pm.positions.values()]}))
                await asyncio.sleep(0.25)
        except (WebSocketDisconnect, RuntimeError):
            return

    return app


def _broker_positions(system: TradingSystem):
    b = system.get_broker()
    if b is None:
        return []
    try:
        return [asdict(p) for p in b.positions()]
    except Exception as e:
        return [{"error": str(e)}]


def _session_expired(system: TradingSystem, notifier: Notifier) -> None:
    system.modes.force_research("Zerodha session expired")
    notifier.send("ZERODHA SESSION EXPIRED", "Log in again via the dashboard. Trading is back in RESEARCH mode.", "error")
