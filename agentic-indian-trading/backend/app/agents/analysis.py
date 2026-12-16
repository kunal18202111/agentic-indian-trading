"""Technical analysis snapshot + strategy evaluation + decision ranking + risk + performance agents."""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from sqlalchemy import select

from ..config import TradingConfig
from ..database.models import DecisionRow, SignalRow, StrategyStateRow, TradeRow
from ..database.session import Database
from ..risk.engine import PortfolioState, RiskEngine
from ..strategies import indicators as ind
from ..strategies.base import Strategy
from ..trading.types import MarketContext, Quote, RawSignal, RiskDecision, TradeProposal
from .base import Agent
from .llm import LLM, NullLLM
from . import confirm
from .scanner import Candidate

IST = ZoneInfo("Asia/Kolkata")
BAR = timedelta(minutes=5)


class TechnicalAgent(Agent):
    name = "technical_analysis"

    def snapshot(self, c: Candidate) -> Dict[str, Any]:
        def go():
            d = c.df
            last = d.iloc[-1]
            sup, res = ind.pivots(d)
            pats = [p for p in ("doji", "hammer", "shooting_star", "bull_engulf", "bear_engulf") if bool(last[p])]
            return {"symbol": c.symbol, "close": round(float(last["close"]), 2),
                    "trend": {1: "UP", -1: "DOWN", 0: "FLAT"}[int(last["trend"])],
                    "rsi": round(float(last["rsi"]), 1), "adx": round(float(last["adx"]), 1),
                    "macd_hist": round(float(last["macd_hist"]), 3), "vwap": round(float(last["vwap"]), 2),
                    "ema9": round(float(last["ema9"]), 2), "ema20": round(float(last["ema20"]), 2),
                    "ema50": round(float(last["ema50"]), 2), "supertrend": "UP" if last["st_dir"] == 1 else "DOWN",
                    "bb_pos": round(float((last["close"] - last["bb_lo"]) / (last["bb_up"] - last["bb_lo"])), 2)
                    if last["bb_up"] != last["bb_lo"] else 0.5,
                    "rvol": None if pd.isna(last["rvol"]) else round(float(last["rvol"]), 2),
                    "breakout": bool(last["breakout"]), "breakdown": bool(last["breakdown"]),
                    "momentum_pct": round(float(last["momentum"]), 2), "patterns": pats,
                    "support": sup, "resistance": res}
        return self.run_safely(f"analyse {c.symbol}", go, default={"symbol": c.symbol, "error": "analysis failed"},
                               summarize=lambda s: f"{s.get('trend')} rsi {s.get('rsi')}")


class StrategyAgent(Agent):
    name = "quant_strategy"

    def __init__(self, db: Database, strategies: Dict[str, Strategy]):
        super().__init__(db)
        self.strategies = strategies

    def enabled(self, cfg: TradingConfig, mode: str) -> List[Strategy]:
        out = []
        with self.db.session() as s:
            state = {r.name: r for r in s.scalars(select(StrategyStateRow))}
        for n, strat in self.strategies.items():
            if not cfg.strategies_enabled.get(n, False):
                continue
            if mode == "LIVE_AUTONOMOUS" and not (state.get(n) and state[n].validated and state[n].approved):
                continue                                    # live requires validated + owner-approved strategies
            out.append(strat)
        return out

    def signals(self, cands: List[Candidate], ctx: MarketContext, cfg: TradingConfig, mode: str) -> List[RawSignal]:
        def go():
            sigs: List[RawSignal] = []
            for c in cands:
                for st in self.enabled(cfg, mode):
                    sg = st.evaluate(c.symbol, c.df, ctx, cfg)
                    if sg:
                        sigs.append(sg)
            with self.db.session() as s:
                for g in sigs:
                    s.add(SignalRow(bar_ts=g.bar_ts, symbol=g.symbol, strategy=g.strategy, entry=g.entry,
                                    stop=g.stop, target=g.target, reasons=g.reasons))
            return sigs
        return self.run_safely("evaluate strategies", go, default=[], summarize=lambda x: f"{len(x)} signals")


class DecisionAgent(Agent):
    name = "trading_decision"

    def __init__(self, db: Database, llm: Optional[LLM] = None, analyst=None):
        super().__init__(db)
        self.llm = llm or NullLLM()
        self.analyst = analyst                     # LLMAnalyst: reviews the top proposals (shadow / gate); see agents/llm_analyst.py
        self.review_gate = None                   # (symbol, short, df5, signal) -> hand-review summary; only GO may trade
        self.desk_gate = None                      # (direction) -> (ok, why); set by the app so the trading desk's plan can veto entries
        self.streak: Dict[str, int] = {}          # symbol -> consecutive 5-min cycles on the candidate list (observation time)

    def _validation(self, strategy: str):
        try:
            with self.db.session() as s:
                row = s.get(StrategyStateRow, strategy)
                return row.validation if row else None
        except Exception:
            return None

    @staticmethod
    def data_fresh(c: Candidate, now: datetime) -> bool:
        return now.astimezone(IST) - (c.df.index[-1].to_pydatetime().astimezone(IST) + BAR) <= 2 * BAR

    def decide(self, sigs: List[RawSignal], cands: List[Candidate], ctx: MarketContext, news: Dict[str, dict],
               quotes: Dict[str, Quote], cfg: TradingConfig, now: datetime, mode: str,
               tech: Dict[str, dict]) -> List[dict]:
        """Returns ranked decisions. NO_TRADE if data is missing, stale or contradictory. Deterministic."""
        def go():
            confirm.update_streak(self.streak, [c.symbol for c in cands])      # observation clock runs every cycle
            if not sigs:
                return [self._no_trade("no strategy produced a valid signal", now)]
            if not ctx.data_ok:
                return [self._no_trade("market data unavailable", now)]
            by = {c.symbol: c for c in cands}
            out = []
            for g in sigs:
                c = by[g.symbol]
                n = news.get(g.symbol, {"ok": False, "risk": "UNKNOWN", "sentiment": 0})
                q = quotes.get(g.symbol)
                if not self.data_fresh(c, now):
                    out.append(self._no_trade(f"{g.symbol}: stale bars", now, g)); continue
                if q is None:
                    out.append(self._no_trade(f"{g.symbol}: no live quote", now, g)); continue
                if mode == "LIVE_AUTONOMOUS" and not n.get("ok"):
                    out.append(self._no_trade(f"{g.symbol}: news unavailable (required for live)", now, g)); continue
                if n.get("risk") == "HIGH":
                    out.append(self._no_trade(f"{g.symbol}: high-risk verified news", now, g)); continue
                t = tech.get(g.symbol, {})
                short = g.side == "SHORT"
                if short:
                    if t.get("trend") == "UP" or t.get("supertrend") == "UP":
                        out.append(self._no_trade(f"{g.symbol}: short contradicts the higher-level uptrend", now, g)); continue
                    if mode != "PAPER":
                        out.append(self._no_trade(f"{g.symbol}: short selling is paper-only", now, g)); continue
                elif t.get("trend") == "DOWN" or t.get("supertrend") == "DOWN" and g.strategy != "orb":
                    out.append(self._no_trade(f"{g.symbol}: contradicts higher-level trend", now, g)); continue
                analysis: List[str] = []
                if cfg.desk_gate and self.desk_gate:
                    ok, why = self.desk_gate("DOWN" if short else "UP")
                    if not ok:
                        out.append(self._no_trade(f"{g.symbol} ({g.strategy}): {why}", now, g)); continue
                    analysis.append(why)
                if cfg.observe_cycles:
                    seen = self.streak.get(g.symbol, 0)
                    if seen < cfg.observe_cycles:
                        out.append(self._no_trade(f"{g.symbol} ({g.strategy}): still observing, {seen}/{cfg.observe_cycles} cycles "
                                                  f"({seen * 5} of {cfg.observe_cycles * 5} min) of sustained strength before any entry", now, g)); continue
                    analysis.append(f"observed {seen * 5} min on the scanner's top list")
                if cfg.require_mtf_confirm:
                    rep = confirm.mtf_report(c.df, short)
                    if not rep["passed"]:
                        out.append(self._no_trade(f"{g.symbol} ({g.strategy}): charts do not confirm: " + "; ".join(rep["fails"]), now, g)); continue
                    analysis += rep["lines"]
                if self.review_gate:
                    try:
                        rv = self.review_gate(g.symbol, short, c.df, g)
                    except Exception as e:
                        out.append(self._no_trade(f"{g.symbol} ({g.strategy}): hand review could not run ({type(e).__name__}), no entry", now, g)); continue
                    if rv["verdict"] != "GO":
                        out.append(self._no_trade(f"{g.symbol} ({g.strategy}): hand review {rv['headline']} [review:{rv['id']}]", now, g)); continue
                    analysis.append(f"hand review {rv['headline']} [review:{rv['id']}]")
                if cfg.require_fundamental_check and not short:
                    flines, veto = confirm.fundamental_lines(confirm.fundamentals(g.symbol, now.date()))
                    if veto:
                        out.append(self._no_trade(f"{g.symbol} ({g.strategy}): fundamentals veto, {veto}", now, g)); continue
                    analysis += flines
                if cfg.observe_cycles or cfg.require_mtf_confirm or cfg.require_fundamental_check:
                    analysis += confirm.news_lines(n)
                    analysis.append(confirm.evidence_line(g.strategy, self._validation(g.strategy)))
                score = (min(t.get("adx", 0), 40) / 40 * 20 + min(c.rvol, 3) / 3 * 20 + (20 if ctx.regime == ("BEARISH" if short else "BULLISH") else 8)
                         + (((10 if c.sector in ctx.weak_sectors else -10 if c.sector in ctx.strong_sectors else 0)) if short else
                            (10 if c.sector in ctx.strong_sectors else -10 if c.sector in ctx.weak_sectors else 0))
                         + min(max(-t.get("momentum_pct", 0) if short else t.get("momentum_pct", 0), 0), 2) / 2 * 10 + min(g.rr, 3) / 3 * 10
                         + min(c.avg_turnover_cr, 200) / 200 * 5 + n.get("sentiment", 0) * 3 - (5 if n.get("risk") == "LOW" else 0))
                conf = round(max(0.0, min(score, 100.0)), 1)
                if cfg.require_bullish_regime and not short and ctx.regime != "BULLISH":
                    out.append(self._no_trade(f"{g.symbol} ({g.strategy}): skipped, market regime is {ctx.regime}, need BULLISH", now, g)); continue
                if conf < cfg.min_confidence:
                    out.append(self._no_trade(f"{g.symbol} ({g.strategy}): skipped, score {conf} is below the required {cfg.min_confidence}", now, g)); continue
                reasoning = "; ".join(g.reasons) + f"; regime {ctx.regime}; sector {c.sector}"
                if analysis:
                    reasoning += " || PRE-TRADE ANALYSIS: " + " | ".join(analysis)
                if self.llm:
                    extra = self.llm.explain(f"{g.symbol} {g.strategy}: {reasoning}")
                    reasoning = f"{reasoning}. {extra}" if extra else reasoning
                out.append({"symbol": g.symbol, "exchange": "NSE", "action": "SELL" if short else "BUY", "side": g.side, "entry_price": g.entry,
                            "stop_loss": g.stop, "target": g.target, "quantity": 0, "risk_reward": round(g.rr, 2),
                            "strategy": g.strategy, "confidence": conf, "reasoning": reasoning,
                            "timestamp": now.isoformat(), "_signal": g, "_sector": c.sector,
                            "_turnover": c.avg_turnover_cr, "_news_risk": n.get("risk", "NONE"),
                            "_cand": c, "_tech": t, "_news": n})
            out.sort(key=lambda d: (d["action"] not in ("BUY", "SELL"), -d["confidence"]))
            buys = [d for d in out if d["action"] in ("BUY", "SELL")]
            if buys and self.analyst is not None and cfg.llm_mode != "off":
                buys, vetoed = self._ai_review(buys[:3], ctx, cfg, now, mode)
                if not buys:
                    return vetoed[:3]
                return buys[:3]
            return buys[:3] if buys else out[:3]
        return self.run_safely("rank trades", go, default=[self._no_trade("decision agent failed", now)],
                               summarize=lambda o: ", ".join(f"{d['symbol'] or '-'}:{d['action']}" + (f" ({d['reasoning'][:160]})" if d["action"] == "NO_TRADE" else "") for d in o))

    def _ai_review(self, buys: List[dict], ctx: MarketContext, cfg: TradingConfig, now: datetime, mode: str):
        """Local-LLM review of the top proposals. Shadow: record only. Gate: may veto or shrink, never add or enlarge.
        Returns (kept proposals, NO_TRADE dicts for vetoed ones)."""
        import time as _time
        from .llm_analyst import build_context
        from ..database.models import LLMReviewRow
        gate = cfg.llm_mode == "gate"
        t0, kept, vetoed = _time.monotonic(), [], []
        for i, d in enumerate(buys):
            g, c = d["_signal"], d["_cand"]
            left = cfg.llm_cycle_budget_s - (_time.monotonic() - t0)
            if i >= cfg.llm_max_reviews or left < 5:
                over_limit = i >= cfg.llm_max_reviews
                d["ai"] = {"verdict": "NOT_REVIEWED", "why": "review limit" if over_limit else "AI time budget used up"}
                # gate mode: proposals beyond the review limit are lower-ranked and simply not taken; a time-out follows llm_fail_mode
                if gate and (over_limit or cfg.llm_fail_mode == "block"):
                    vetoed.append(self._no_trade(f"{g.symbol} ({g.strategy}): not reviewed by the AI analyst "
                                                 f"({'review limit ' + str(cfg.llm_max_reviews) + ' per cycle' if over_limit else 'time budget used, llm_fail_mode=block'})", now, g))
                else:
                    kept.append(d)
                continue
            try:
                mtf = confirm.mtf_report(c.df, g.side == "SHORT")
            except Exception:
                mtf = None
            context = build_context(g, c, ctx, d.get("_tech", {}), d.get("_news", {}), mtf, self._validation(g.strategy), d["confidence"], now)
            rv = self.analyst.review(context, timeout_s=min(left, getattr(self.analyst, "timeout_s", left)))
            effect = "none"
            if gate:
                if not rv.ok:
                    effect = "fail_block" if cfg.llm_fail_mode == "block" else "fail_rules"
                elif rv.verdict == "REJECT":
                    effect = "vetoed"
                elif rv.confidence < cfg.llm_min_confidence:
                    effect = "vetoed"
                elif rv.verdict == "REDUCE":
                    effect = "reduced"
                else:
                    effect = "passed"
            d["ai"] = {**rv.public(), "effect": effect, "llm_mode": cfg.llm_mode}
            tag = (f"AI {rv.verdict} ({rv.confidence:.0f}%): {rv.summary}" if rv.ok else f"AI review failed: {rv.error}")
            d["reasoning"] = f"{d['reasoning']} || {tag}" + (" [shadow, no effect]" if not gate else "")
            try:
                with self.db.session() as s:
                    s.add(LLMReviewRow(ts=now, mode=mode, llm_mode=cfg.llm_mode, symbol=g.symbol, strategy=g.strategy, side=g.side, entry=float(g.entry),
                                       ok=rv.ok, verdict=rv.verdict, confidence=rv.confidence, size_multiplier=rv.size_multiplier, effect=effect,
                                       model=rv.model, latency_ms=rv.latency_ms,
                                       review={k: v for k, v in rv.public().items() if k not in ("model", "latency_ms")}, context=context))
            except Exception:
                pass
            if effect in ("vetoed", "fail_block"):
                why = (f"AI analyst veto: {rv.verdict} at {rv.confidence:.0f}% confidence (need {cfg.llm_min_confidence:.0f}%): "
                       f"{'; '.join(rv.reasons_against[:2]) or rv.summary}") if rv.ok else f"AI review unavailable ({rv.error}) and llm_fail_mode=block"
                nt = self._no_trade(f"{g.symbol} ({g.strategy}): {why}", now, g)
                nt["ai"] = d["ai"]
                vetoed.append(nt)
                continue
            if effect == "reduced":
                d["_size_mult"] = rv.size_multiplier
            kept.append(d)
        return kept, vetoed

    @staticmethod
    def _no_trade(reason: str, now: datetime, g: Optional[RawSignal] = None) -> dict:
        return {"symbol": g.symbol if g else "", "exchange": "NSE", "action": "NO_TRADE", "entry_price": 0, "stop_loss": 0,
                "target": 0, "quantity": 0, "risk_reward": 0, "strategy": g.strategy if g else "", "confidence": 0,
                "reasoning": reason, "timestamp": now.isoformat()}

    @staticmethod
    def public(d: dict) -> dict:
        return {k: v for k, v in d.items() if not k.startswith("_")}


class RiskAgent(Agent):
    name = "risk_management"

    def __init__(self, db, engine: Optional[RiskEngine] = None):
        super().__init__(db)
        self.engine = engine or RiskEngine()

    def review(self, decisions: List[dict], quotes: Dict[str, Quote], state: PortfolioState, cfg: TradingConfig,
               now: datetime, kill: bool, live: bool) -> List[tuple[dict, TradeProposal, RiskDecision]]:
        def go():
            out = []
            for d in decisions:
                if d["action"] not in ("BUY", "SELL"):
                    continue
                prop = TradeProposal(d["_signal"], d["_sector"], d["_turnover"], quotes.get(d["symbol"]),
                                     d["confidence"], d["_news_risk"])
                rd = self.engine.decide(prop, state, cfg, now, kill_engaged=kill, live=live)
                mult = d.get("_size_mult")
                if rd.approved and mult is not None and 0 < mult < 1:                 # AI analyst REDUCE (gate mode): shrink only
                    new_qty = int(rd.qty * mult)
                    if new_qty < 1:
                        rd = RiskDecision(False, 0, [f"AI analyst reduced size x{mult} -> 0 shares"])
                    else:
                        rd = RiskDecision(True, new_qty, rd.reasons + [f"AI analyst reduced size x{mult}: {rd.qty} -> {new_qty}"])
                d["quantity"] = rd.qty
                with self.db.session() as s:
                    s.add(DecisionRow(symbol=d["symbol"], action=d["action"], strategy=d["strategy"],
                                      payload=DecisionAgent.public(d), risk_approved=rd.approved, risk_reasons=rd.reasons))
                out.append((d, prop, rd))
                if rd.approved:                         # reserve capacity so a second approval sees this position
                    state.positions.append(_phantom(prop, rd.qty, now))
                    state.cash -= rd.qty * prop.signal.entry
            return out
        return self.run_safely("validate trades", go, default=[],
                               summarize=lambda o: ", ".join(f"{d['symbol']}:{'OK' if r.approved else 'REJECT'}" for d, _, r in o))


def _phantom(prop: TradeProposal, qty: int, now: datetime):
    from ..trading.types import Position
    s = prop.signal
    return Position(s.symbol, s.strategy, qty, s.entry, s.stop, s.target, now, s.stop, prop.sector, last_price=s.entry, side=s.side)


def metrics(trades: List[TradeRow]) -> Dict[str, Any]:
    if not trades:
        return {"trades": 0, "net_pnl": 0.0, "gross_pnl": 0.0, "charges": 0.0, "win_rate": 0.0, "profit_factor": 0.0,
                "expectancy": 0.0, "max_drawdown": 0.0, "avg_win": 0.0, "avg_loss": 0.0}
    net = np.array([t.net_pnl for t in trades])
    wins, losses = net[net > 0], net[net <= 0]
    eq = np.cumsum(net)
    dd = float((eq - np.maximum.accumulate(np.maximum(eq, 0))).min())
    return {"trades": len(net), "net_pnl": round(float(net.sum()), 2), "gross_pnl": round(sum(t.gross_pnl for t in trades), 2),
            "charges": round(sum(t.charges for t in trades), 2), "win_rate": round(len(wins) / len(net) * 100, 1),
            "profit_factor": round(float(wins.sum() / -losses.sum()), 2) if losses.sum() < 0 else None,
            "expectancy": round(float(net.mean()), 2), "max_drawdown": round(dd, 2),
            "avg_win": round(float(wins.mean()), 2) if len(wins) else 0.0,
            "avg_loss": round(float(losses.mean()), 2) if len(losses) else 0.0}


class PerformanceAgent(Agent):
    name = "performance_learning"

    def report(self, mode: str, period: str = "day", now: Optional[datetime] = None) -> Dict[str, Any]:
        """Reporting only: this agent never modifies strategies or configuration."""
        now = (now or datetime.now(IST)).astimezone(IST)
        start = {"day": now.replace(hour=0, minute=0, second=0, microsecond=0),
                 "week": (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0),
                 "month": now.replace(day=1, hour=0, minute=0, second=0, microsecond=0),
                 "all": datetime(2000, 1, 1, tzinfo=IST)}[period]
        def go():
            with self.db.session() as s:
                rows = [t for t in s.scalars(select(TradeRow).where(TradeRow.mode == mode).order_by(TradeRow.exit_ts))
                        if t.exit_ts.astimezone(IST) >= start]
            by = {}
            for t in rows:
                by.setdefault(t.strategy, []).append(t)
            return {"period": period, "mode": mode, "overall": metrics(rows),
                    "by_strategy": {k: metrics(v) for k, v in by.items()},
                    "note": "Strategy parameters are never changed automatically; changes need backtest validation and owner approval."}
        return self.run_safely(f"{period} report", go, default={}, summarize=lambda r: f"{r['overall']['trades']} trades")
