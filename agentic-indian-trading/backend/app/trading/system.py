"""TradingSystem: wires every component (dependency injection root) and exposes cycle()/monitor()/status()."""
from __future__ import annotations

import logging
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import pandas as pd

from ..agents.analysis import DecisionAgent, PerformanceAgent, RiskAgent, StrategyAgent, TechnicalAgent
from ..agents.llm import make_llm
from ..agents.market_intel import MarketIntelligenceAgent
from ..agents.news import NewsAgent
from ..agents.ops import ExecutionAgent, PortfolioAgent
from ..agents.scanner import ScannerAgent
from ..brokers.base import Broker
from ..brokers.paper import PaperBroker
from ..compliance.live_gate import LiveGate, ModeController
from ..compliance.preflight import ComplianceService
from ..config import Settings
from ..database.audit import AuditLog
from ..database.config_service import ConfigService
from ..database.session import Database
from ..market_data.providers import MarketData
from ..portfolio.manager import PortfolioManager
from ..strategies.library import default_strategies
from ..trading.execution import ExecutionService
from ..trading.killswitch import KillSwitch
from ..trading.types import Quote
from ..workflows.trading_graph import build_graph

log = logging.getLogger("system")
IST = ZoneInfo("Asia/Kolkata")


def _public_ip() -> Optional[str]:
    try:
        import httpx
        return httpx.get("https://api.ipify.org", timeout=5).text.strip()
    except Exception:
        return None


def _connect_redis(url: Optional[str]):
    """Optional shared flag store. If configured but unreachable we log it and fall back to the file flag."""
    if not url:
        return None
    try:
        import redis
        r = redis.Redis.from_url(url, socket_timeout=2)
        r.ping()
        return r
    except Exception as e:
        log.warning("Redis unavailable (%s); using the file-based kill switch only", e)
        return None


class TradingSystem:
    def __init__(self, settings: Settings, md: Optional[MarketData] = None, news_fetcher=None,
                 public_ip=_public_ip, redis_client=None):
        self.settings = settings
        self.db = Database(settings.database_url)
        self.db.create_all()
        self.audit = AuditLog(self.db)
        self.cfg = ConfigService(self.db, self.audit)
        redis_client = redis_client or _connect_redis(settings.redis_url)
        self.kill = KillSwitch(f"{settings.secrets_dir}/KILL", redis_client)
        self.live_feed = None
        if md is None:
            from ..market_data.factory import build_feed
            self.live_feed, md = build_feed(settings)       # no delayed fallback: without a feed the app says so
        self.md: MarketData = md
        self.live_broker: Optional[Broker] = None  # the connected live broker (Groww or Zerodha), once authenticated
        self._paper: Optional[PaperBroker] = None
        self.compliance = ComplianceService(self.db, self.audit, lambda: self.cfg.config, public_ip)
        self.gate = LiveGate(self.db, self.audit, self.compliance, self.kill, lambda: self.cfg.config, lambda: self.live_broker)
        from ..compliance.golive import GoLive
        self.golive = GoLive(self.db, self.audit, lambda: self.cfg.config, settings.owner_pin)
        self.gate.golive = self.golive
        self.gate.md = self.md
        self.modes = ModeController(self.gate, self.audit, settings.owner_pin, self.kill, lambda: self.live_broker)
        self.exec = ExecutionService(self.db, self.audit, self.kill, lambda: self.cfg.config, self.get_broker,
                                     lambda: self.modes.mode)
        self.pm = PortfolioManager(self.db, self.audit, self.exec, lambda: self.cfg.config, lambda: self.modes.mode, self.get_broker)
        self.pm.golive = self.golive
        llm = make_llm(settings.anthropic_api_key, settings.llm_model, settings.llm_provider, settings.llm_base_url,
                       settings.llm_oss_model, settings.llm_reasoning_effort, settings.llm_timeout_s)
        self.market_agent = MarketIntelligenceAgent(self.db, self.md)
        self.scanner = ScannerAgent(self.db, self.md)
        self.tech_agent = TechnicalAgent(self.db)
        self.news_agent = NewsAgent(self.db, news_fetcher) if news_fetcher else NewsAgent(self.db)
        self.strategy_agent = StrategyAgent(self.db, default_strategies())
        from ..agents.llm_analyst import LLMAnalyst
        model_name = settings.llm_oss_model if (settings.llm_provider or "").lower() == "openai_compat" else settings.llm_model
        self.llm = llm
        self.analyst = LLMAnalyst(llm, model_name, settings.llm_timeout_s)      # reviews proposals; cannot create/enlarge trades
        self.decision_agent = DecisionAgent(self.db, llm, self.analyst)
        self._wire_event_guard(llm, settings)
        self.risk_agent = RiskAgent(self.db)
        self.exec_agent = ExecutionAgent(self.db, self.exec, self.pm)
        self.portfolio_agent = PortfolioAgent(self.db, self.pm)
        self.perf_agent = PerformanceAgent(self.db)
        self.agents = [self.market_agent, self.scanner, self.tech_agent, self.news_agent, self.strategy_agent,
                       self.decision_agent, self.risk_agent, self.exec_agent, self.portfolio_agent, self.perf_agent]
        self.graph = build_graph(self)
        self.last_cycle: Dict[str, Any] = {}
        self.last_tech: Dict[str, Any] = {}
        self.last_news: Dict[str, Any] = {}
        self.lock = threading.Lock()

    def _wire_event_guard(self, llm, settings) -> None:
        """Step 5 event guard: headlines -> structured events (rules always; LLM when configured, with the owner's labelled examples as
        in-context shots) -> news-risk overlay. It can only RAISE risk; the RiskEngine still makes the final decision."""
        from ..config import ROOT
        from ..intel.extract import AnnouncementExtractor, EventGuard, RunLog, make_complete, make_complete_oss
        from ..llm_data.dataset import load_extraction
        from ..llm_data.fewshot import FewShotBank
        self.event_guard = EventGuard()
        self._seen_news: set = set()
        prov = (settings.llm_provider or "").lower()
        complete = make_complete_oss(llm) if prov == "openai_compat" else (make_complete(settings.anthropic_api_key, settings.llm_model) if prov == "anthropic" else None)
        bank = None
        try:
            rows = load_extraction(ROOT / "research" / "intel" / "eval_seed.jsonl")
            bank = FewShotBank(rows[: max(0, int(len(rows) * 0.65))], k=3) if rows else None      # same train part the eval scores against
        except Exception:
            log.exception("few-shot bank not loaded")
        log_ = RunLog(ROOT / "research" / "intel" / "runs_live.jsonl")
        self.extractor_rules = AnnouncementExtractor(None, log_, "rules")
        self.extractor_llm = AnnouncementExtractor(complete, log_, settings.llm_oss_model if prov == "openai_compat" else settings.llm_model, fewshot=bank) if complete else None

    # ---- broker selection by mode ----
    def get_broker(self) -> Optional[Broker]:
        mode = self.modes.mode
        if mode == "PAPER":
            if self._paper is None:
                self._paper = PaperBroker(lambda syms: self.md.quotes(list(syms)), self.cfg.config.capital,
                                          self.cfg.config.slippage_pct)
                try:
                    self.pm.restore_paper(self._paper)
                except Exception:
                    log.exception("could not restore paper positions into the simulated broker")
            return self._paper
        if mode in ("LIVE_MONITORING", "LIVE_AUTONOMOUS"):
            return self.live_broker
        return None

    def startup_reconcile(self, broker: Optional[Broker] = None) -> Dict[str, Any]:
        """Trust the broker over memory: sync in-flight orders and compare positions. Call after a restart or a (re)connect."""
        from .startup import startup_reconcile
        return startup_reconcile(self, broker)

    def quotes(self, symbols: List[str]) -> Dict[str, Quote]:
        try:
            if self.modes.mode.startswith("LIVE") and self.live_broker is not None:
                return self.live_broker.quote(symbols)
            return self.md.quotes(symbols)
        except Exception as e:
            log.warning("quote fetch failed: %s", e)
            return {}

    # ---- operations ----
    def cycle(self, now: Optional[datetime] = None) -> Dict[str, Any]:
        """One 5-minute decision cycle (the LangGraph run)."""
        now = (now or datetime.now(IST)).astimezone(IST)
        from ..strategies import base as _sb
        _sb.MIN_STOP_PCT, _sb.MIN_RR = self.cfg.config.min_stop_pct, self.cfg.config.min_target_rr
        with self.lock:
            if self.kill.engaged and self.modes.mode in ("PAPER", "LIVE_AUTONOMOUS"):
                self.modes.force_research("kill switch engaged")
            out = self.graph.invoke({"now": now, "mode": self.modes.mode, "breadth": 0.5})
        self.last_tech, self.last_news = out.get("tech", {}), out.get("news", {})
        self.last_cycle = {
            "at": now.isoformat(), "mode": self.modes.mode, "regime": getattr(out.get("ctx"), "regime", "UNKNOWN"),
            "market_notes": getattr(out.get("ctx"), "notes", []),
            "candidates": [c.symbol for c in out.get("candidates", [])],
            "decisions": [DecisionAgent.public(d) for d in out.get("decisions", [])],
            "risk": [{"symbol": d["symbol"], "approved": rd.approved, "qty": rd.qty, "reasons": rd.reasons}
                     for d, _, rd in out.get("reviewed", [])],
            "executions": out.get("executions", []), "events": out.get("events", []),
            "data_source": self.md.source + (" (SIMULATED)" if self.md.simulated else "")}
        return self.last_cycle

    def monitor(self, now: Optional[datetime] = None) -> List[str]:
        """~1-minute execution monitoring: stops, targets, trailing, square-off, broker reconciliation."""
        now = (now or datetime.now(IST)).astimezone(IST)
        if not self.pm.positions:
            return []
        with self.lock:
            broker = self.get_broker()
            if hasattr(broker, "process"):
                broker.process()
            quotes = self.quotes(list(self.pm.positions))
            return self.portfolio_agent.monitor(quotes, now)

    def emergency_stop(self, flatten: bool = False) -> Dict[str, Any]:
        """Kill switch: block new orders, cancel pending orders, optionally flatten. Never needs the LLM."""
        self.kill.engage("emergency stop")
        cancelled, errors = 0, []
        broker = self.get_broker()
        if broker is not None:
            try:
                for o in broker.orders():
                    if not o.terminal and o.status != "TRIGGER PENDING":
                        broker.cancel_order(o.order_id); cancelled += 1
            except Exception as e:
                errors.append(str(e))
        flat = self.pm.square_off_all("emergency stop") if flatten else 0
        self.audit.record("emergency_stop", {"cancelled": cancelled, "flattened": flat, "errors": errors}, actor="owner")
        self.modes.force_research("emergency stop")
        return {"kill_switch": True, "cancelled_orders": cancelled, "flattened": flat, "errors": errors}

    def status(self) -> Dict[str, Any]:
        cfg = self.cfg.config
        st = self.pm.state()
        return {"mode": self.modes.mode, "kill_switch": self.kill.info(), "capital": cfg.capital,
                "cash": round(st.cash, 2), "invested": round(st.invested(), 2),
                "today_pnl": round(st.realized_today + st.unrealised(), 2),
                "week_pnl": round(st.realized_week + st.unrealised(), 2), "equity": round(st.equity(), 2),
                "open_positions": len(self.pm.positions), "halted": self.pm.day_halted,
                "data_source": self.md.source, "simulated_data": self.md.simulated,
                "broker_connected": self.live_broker is not None, "audit_intact": self.audit.verify()}
