"""LangGraph orchestration of the 10-agent cycle. The graph only routes data between agents; every trade still
passes the deterministic RiskEngine and the ExecutionService gates, which no node can bypass."""
from __future__ import annotations

import logging
from typing import Any, Dict, List, TypedDict

from langgraph.graph import END, StateGraph

log = logging.getLogger("trading_graph")

from ..intel.extract import is_noise_title


class CycleState(TypedDict, total=False):
    now: Any
    mode: str
    ctx: Any
    candidates: list
    breadth: float
    tech: Dict[str, dict]
    news: Dict[str, dict]
    quotes: Dict[str, Any]
    signals: list
    decisions: List[dict]
    reviewed: list
    executions: List[dict]
    events: List[str]
    skipped_reason: str


def build_graph(sys):                 # sys: TradingSystem (agents + services)
    cfg = lambda: sys.cfg.config

    def market(st: CycleState):
        ctx = sys.market_agent.assess(st.get("breadth", 0.5))
        return {"ctx": ctx}

    def can_trade(st: CycleState) -> str:
        if sys.kill.engaged:
            return "portfolio"
        if st["mode"] in ("RESEARCH", "LIVE_MONITORING", "PAPER", "LIVE_AUTONOMOUS") and sys.pm.day_halted:
            return "portfolio"
        return "scan"

    def scan(st: CycleState):
        syms = list(dict.fromkeys(list(cfg().watchlist) + list(getattr(sys, "extra_symbols", []) or [])))
        cands, breadth = sys.scanner.scan(syms, cfg(), st["ctx"], index_change=st["ctx"].index_change_pct,
                                      short_n=6 if cfg().strategies_enabled.get("breakdown_short") else 0)
        # second pass: now that breadth is known, refresh the market regime with it
        if st["ctx"].data_ok:
            st["ctx"] = sys.market_agent.assess(breadth)
        return {"candidates": cands, "breadth": breadth, "ctx": st["ctx"]}

    def technical(st: CycleState):
        return {"tech": {c.symbol: sys.tech_agent.snapshot(c) for c in st["candidates"]}}

    def news(st: CycleState):
        news = sys.news_agent.assess([c.symbol for c in st["candidates"]], st["now"])
        guard = getattr(sys, "event_guard", None)            # Step 5: extracted announcement events can only RAISE news risk (RiskEngine rejects HIGH)
        if guard is not None:
            llm_budget = 4                                    # LLM-read headlines per cycle; the rest go through the fast rules extractor
            for sym, v in news.items():
                for it in (v.get("items") or []):
                    key = (sym, it.get("title"))
                    if not it.get("title") or key in sys._seen_news:
                        continue
                    if int(it.get("tier", 3)) > 1 and is_noise_title(it["title"]):
                        sys._seen_news.add(key)
                        continue
                    sys._seen_news.add(key)
                    ex = sys.extractor_llm if (sys.extractor_llm is not None and llm_budget > 0) else sys.extractor_rules
                    llm_budget -= 1 if ex is sys.extractor_llm else 0
                    try:
                        guard.add(ex.extract(sym, it["title"], int(it.get("tier", 3)), st["now"].date()), st["now"].date())
                    except Exception:
                        log.exception("event extraction failed for %s", sym)
            return {"news": guard.overlay(news, st["now"].date())}
        return {"news": news}

    def strategy(st: CycleState):
        sigs = sys.strategy_agent.signals(st["candidates"], st["ctx"], cfg(), st["mode"])
        quotes = sys.quotes([s.symbol for s in sigs]) if sigs else {}
        return {"signals": sigs, "quotes": quotes}

    def decision(st: CycleState):
        return {"decisions": sys.decision_agent.decide(st["signals"], st["candidates"], st["ctx"], st["news"], st["quotes"],
                                                       cfg(), st["now"], st["mode"], st["tech"])}

    def has_buys(st: CycleState) -> str:
        return "risk" if any(d["action"] in ("BUY", "SELL") for d in st["decisions"]) else "portfolio"

    def risk(st: CycleState):
        state = sys.pm.state(st["now"])
        # re-read quotes right before risk: the AI review can take tens of seconds, and the RiskEngine must judge staleness and the
        # ">0.5% away from the signal price" rule on the price as it is NOW, not as it was before the review
        live_syms = [d["symbol"] for d in st["decisions"] if d["action"] in ("BUY", "SELL")]
        fresh = sys.quotes(live_syms) if live_syms else {}
        quotes = {**st.get("quotes", {}), **fresh}
        reviewed = sys.risk_agent.review(st["decisions"], quotes, state, cfg(), st["now"], sys.kill.engaged,
                                         live=st["mode"] == "LIVE_AUTONOMOUS")
        if any(rd.halt for _, _, rd in reviewed):
            if not sys.pm.day_halted:
                sys.pm.incident("loss-limit / risk halt")
            sys.pm.day_halted = True
            sys.audit.record("trading_halted", {"reasons": [r for _, _, rd in reviewed for r in rd.reasons][:5]})
        return {"reviewed": reviewed}

    def after_risk(st: CycleState) -> str:
        return "execute" if any(rd.approved for _, _, rd in st["reviewed"]) else "portfolio"

    def execute(st: CycleState):
        return {"executions": sys.exec_agent.execute(st["reviewed"], sys.pm.state(st["now"]), st["now"])}

    def portfolio(st: CycleState):
        ev = sys.portfolio_agent.monitor(sys.quotes(list(sys.pm.positions)), st["now"]) if sys.pm.positions else []
        return {"events": ev}

    def perf(st: CycleState):
        sys.pm.snapshot_equity()
        return {}

    g = StateGraph(CycleState)
    for name, fn in [("market", market), ("scan", scan), ("technical", technical), ("news", news), ("strategy", strategy),
                     ("decision", decision), ("risk", risk), ("execute", execute), ("portfolio", portfolio),
                     ("performance", perf)]:
        g.add_node(name, fn)
    g.set_entry_point("market")
    g.add_conditional_edges("market", can_trade, {"scan": "scan", "portfolio": "portfolio"})
    g.add_edge("scan", "technical"); g.add_edge("technical", "news"); g.add_edge("news", "strategy")
    g.add_edge("strategy", "decision")
    g.add_conditional_edges("decision", has_buys, {"risk": "risk", "portfolio": "portfolio"})
    g.add_conditional_edges("risk", after_risk, {"execute": "execute", "portfolio": "portfolio"})
    g.add_edge("execute", "portfolio"); g.add_edge("portfolio", "performance"); g.add_edge("performance", END)
    return g.compile()
