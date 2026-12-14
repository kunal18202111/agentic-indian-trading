"""Paper-trial report: is the system ready to trade real money after the 20-30 day paper test?

It answers three questions from the PAPER trade journal:
  1. Progress   - trading days and trades so far vs the target (TradingConfig.paper_min_days / paper_min_trades).
  2. Edge       - net P&L after all charges, profit factor, win rate, expectancy, drawdown, and the lower 95% confidence bound of the
                  per-trade expectancy in R (the same statistic the go-live gate uses). Days alone prove nothing; a positive lower
                  bound is the evidence that the edge is not luck.
  3. AI value   - every paper trade is matched to the AI-analyst review that preceded it. Comparing the P&L of trades the AI approved
                  with those it would have rejected (shadow mode) shows whether the LLM actually improves results before you let it gate.

Pure read-only: nothing here changes a mode, a limit or a trade."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import select

from ..agents.analysis import metrics
from ..database.models import LLMReviewRow, TradeRow

IST = ZoneInfo("Asia/Kolkata")
MATCH_WINDOW = timedelta(minutes=20)        # a review must precede the entry by at most this much


def _as_ist(ts: datetime) -> datetime:
    return (ts if ts.tzinfo else ts.replace(tzinfo=ZoneInfo("UTC"))).astimezone(IST)


def match_reviews(trades: List[TradeRow], reviews: List[LLMReviewRow]) -> Dict[int, Optional[LLMReviewRow]]:
    """trade.id -> the latest review of the same symbol+strategy made within MATCH_WINDOW before the entry (or None)."""
    by_key: Dict[tuple, List[LLMReviewRow]] = {}
    for r in reviews:
        by_key.setdefault((r.symbol, r.strategy), []).append(r)
    out: Dict[int, Optional[LLMReviewRow]] = {}
    for t in trades:
        e = _as_ist(t.entry_ts)
        best = None
        for r in by_key.get((t.symbol, t.strategy), []):
            rt = _as_ist(r.ts)
            if e - MATCH_WINDOW <= rt <= e + timedelta(minutes=1) and (best is None or rt > _as_ist(best.ts)):
                best = r
        out[t.id] = best
    return out


def ai_attribution(trades: List[TradeRow], reviews: List[LLMReviewRow], min_conf: float) -> Dict[str, Any]:
    m = match_reviews(trades, reviews)
    groups: Dict[str, List[TradeRow]] = {"APPROVE": [], "REDUCE": [], "REJECT": [], "LOW_CONFIDENCE": [], "NOT_REVIEWED": []}
    for t in trades:
        r = m.get(t.id)
        if r is None or not r.ok:
            groups["NOT_REVIEWED"].append(t)
        elif r.verdict == "REJECT":
            groups["REJECT"].append(t)
        elif r.confidence < min_conf:
            groups["LOW_CONFIDENCE"].append(t)
        else:
            groups[r.verdict].append(t)
    by = {k: {**metrics(v), "trades": len(v)} for k, v in groups.items()}
    kept = groups["APPROVE"] + groups["REDUCE"] + groups["NOT_REVIEWED"]
    blocked = groups["REJECT"] + groups["LOW_CONFIDENCE"]
    all_net = round(sum(t.net_pnl for t in trades), 2)
    with_gate = round(sum(t.net_pnl for t in kept), 2)
    reviewed = len(trades) - len(groups["NOT_REVIEWED"])
    verdict = "not enough data"
    if len(blocked) >= 10 and reviewed >= 20:
        verdict = ("AI veto is helping: the trades it would have blocked lost money" if sum(t.net_pnl for t in blocked) < 0
                   else "AI veto is HURTING: the trades it would have blocked made money; keep it in shadow mode")
    return {"by_verdict": by, "net_all_trades": all_net, "net_if_ai_gate_was_on": with_gate,
            "difference": round(with_gate - all_net, 2), "trades_ai_would_block": len(blocked), "reviewed_trades": reviewed,
            "verdict": verdict,
            "note": "Shadow-mode comparison. Exits of the remaining trades are assumed unchanged; capital freed by a veto is not re-used."}


def report(db, cfg, golive=None, now: Optional[datetime] = None) -> Dict[str, Any]:
    now = (now or datetime.now(IST)).astimezone(IST)
    with db.session() as s:
        trades = list(s.scalars(select(TradeRow).where(TradeRow.mode == "PAPER", TradeRow.strategy != "manual_demo")
                                .order_by(TradeRow.exit_ts)))
        reviews = list(s.scalars(select(LLMReviewRow).where(LLMReviewRow.mode == "PAPER")))
        for x in trades + reviews:
            s.expunge(x)
    days = sorted({_as_ist(t.exit_ts).date() for t in trades})
    m = metrics(trades)
    r_mult = []
    for t in trades:
        risk = abs(t.entry_price - t.stop) * t.qty
        if risk > 0:
            r_mult.append(t.net_pnl / risk)
    ci = None
    if len(r_mult) >= 5:
        from ..validation.stats import expectancy_ci
        c = expectancy_ci(r_mult)
        ci = {"mean_r": round(c.mean_r, 3), "lower_95": round(c.lo, 3), "upper_95": round(c.hi, 3)} if c else None
    from .golive import PAPER_DAYS_FLOOR, PAPER_TRADES_FLOOR
    target_days, target_trades = max(cfg.paper_min_days, PAPER_DAYS_FLOOR), max(cfg.paper_min_trades, PAPER_TRADES_FLOOR)
    checks = [
        {"name": "trading days", "ok": len(days) >= target_days, "detail": f"{len(days)} of {target_days}"},
        {"name": "trades", "ok": m["trades"] >= target_trades, "detail": f"{m['trades']} of {target_trades}"},
        {"name": "net P&L after charges > 0", "ok": m["net_pnl"] > 0, "detail": f"Rs {m['net_pnl']:,.2f}"},
        {"name": f"profit factor >= {cfg.paper_min_profit_factor}", "ok": (m["profit_factor"] or 0) >= cfg.paper_min_profit_factor,
         "detail": str(m["profit_factor"])},
        {"name": "edge is statistically positive (lower 95% CI of expectancy > 0R)", "ok": bool(ci and ci["lower_95"] > 0),
         "detail": f"{ci['mean_r']}R, lower bound {ci['lower_95']}R" if ci else "needs at least 5 trades"},
    ]
    gl = None
    if golive is not None:
        try:
            gl = golive.report()
        except Exception as e:
            gl = {"error": str(e)[:120]}
    by_strategy: Dict[str, Any] = {}
    for t in trades:
        by_strategy.setdefault(t.strategy, []).append(t)
    return {
        "as_of": now.isoformat(),
        "started": days[0].isoformat() if days else None, "last_trade_day": days[-1].isoformat() if days else None,
        "trading_days": len(days), "target_days": target_days, "target_trades": target_trades,
        "progress_pct": round(min(100.0, 100 * min(len(days) / max(target_days, 1), m["trades"] / max(target_trades, 1))), 1),
        "metrics": m, "expectancy_ci": ci, "checks": checks, "ready_for_live_1_share": all(c["ok"] for c in checks),
        "by_strategy": {k: metrics(v) for k, v in by_strategy.items()},
        "ai": ai_attribution(trades, reviews, cfg.llm_min_confidence),
        "ai_reviews_total": len(reviews),
        "golive": gl,
        "honest_note": ("Passing these checks is necessary, not sufficient. 20-30 trading days is one market regime; a strategy that "
                        "fails its backtest (see Strategies page) should not go live even if a short paper run looks good."),
    }
