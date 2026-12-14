"""Read-only tools the assistant agent can call. Every tool takes the context (a dict of callables wired in by the API) plus its arguments and
returns {"title", "lines", "data"}. None of them places, changes or cancels anything: the assistant can look and explain, never trade by itself."""
from __future__ import annotations

from typing import Any, Callable, Dict, List

Tool = Callable[[Dict[str, Callable], Dict[str, Any]], Dict[str, Any]]


def _inr(x: float) -> str:
    return f"Rs {x:,.0f}" if x >= 0 else f"-Rs {abs(x):,.0f}"


def market_overview(ctx, a):
    p = ctx["desk"]() or {}
    m = p.get("market") or {}
    lines = []
    if m:
        lines.append(f"Desk is {p.get('status', '?')}. Market bias {m.get('bias')} (score {m.get('score', 0):+d}), India VIX {m.get('vix')} ({m.get('vix_change_pct', 0):+.2f}% today).")
    else:
        lines.append("The desk has no plan yet today.")
    if p.get("event_risk"):
        lines.append("EVENT RISK: verified severe news, no new entries.")
    for n, v in (p.get("indices") or {}).items():
        if "error" not in v:
            lines.append(f"{n} {v['price']:,.0f}: {v['bias'].lower()} (score {v['score']:+d}), RSI {v['rsi']}, gap {v['gap_pct']:+.2f}%.")
    g = (ctx["research"]("NIFTY") or {}).get("glob")
    if g:
        lines.append(g["summary"])
    return {"title": "Market overview", "lines": lines, "data": {"market": m}}


def index_research(ctx, a):
    idx = str(a.get("index", "NIFTY")).upper()
    r = ctx["research"](idx)
    lines = [f"{idx} {r['price']:,.2f}. " + " · ".join(f"{t['tf']} {t['state']}" for t in r["deep"]["tfs"])]
    for k, v in r["stances"].items():
        why = [c for c in v["checks"] if c["status"] != "PASS"]
        lines.append(f"{k}: {v['verdict']}" + (f" ({'; '.join(c['check'] + ': ' + c['why'] for c in why[:2])})" if why else " (all checks pass)"))
    return {"title": f"{idx} research", "lines": lines, "data": {"stances": {k: v["verdict"] for k, v in r["stances"].items()}}}


def recommendations(ctx, a):
    rc = ctx["recs"]()
    lines = [f"{c['headline']} (confidence {c['confidence']})" for c in rc["index_calls"]]
    for s in [x for x in rc["stock_calls"] if x["action"] in ("BUY", "SELL")][:4]:
        lines.append(f"{s['action']} {s['symbol']} near {s['price']}, stop {s['stop']}, targets {s['target_1']} / {s['target_2']} (setup {s['setup_score']})")
    if rc.get("session"):
        lines.append(rc["session"])
    return {"title": "Recommendations", "lines": lines, "data": {"calls": [c["action"] for c in rc["index_calls"]]}}


def positions(ctx, a):
    st, snap = ctx["status"](), ctx["options"]()
    lines = [f"{st['open_positions']} equity position(s): {', '.join(ctx['equity_positions']()) or 'none'}."]
    for p in snap.get("positions") or []:
        lines.append(f"{p['side']} {p['index']} {p['strike']:.0f}{p['kind']} x{p.get('lots', 1)}: {_inr(p.get('unrealised', 0))} net if closed now.")
    for k in snap.get("packages") or []:
        lines.append(f"Strategy {k.get('label', '')} on {k.get('index', '')}: {_inr(k.get('unrealised', 0))} net if closed now.")
    if len(lines) == 1 and not (snap.get("positions") or snap.get("packages")):
        lines.append("No option positions or strategies open.")
    return {"title": "Open positions", "lines": lines, "data": {}}


def pnl_today(ctx, a):
    p = ctx["pnl"]()
    o = p.get("options") or {}
    lines = [f"Total today {_inr(p['total_today'])} (equity {_inr(p['equity_today'])}, options {_inr(o.get('today', 0))}); unrealised {_inr(p['total_unrealised'])}.",
             f"Options realised today {_inr(o.get('realised_today', 0))} over {o.get('closed_today', 0)} closed trade(s)."]
    return {"title": "P&L today", "lines": lines, "data": {"total_today": p["total_today"]}}


def risk_status(ctx, a):
    c, d, t = ctx["opt_cfg"](), ctx["opt_day"](), ctx["options_totals"]()
    used = t.get("margin_used", 0.0)
    budget = c["capital_rs"] * c["max_margin_pct"] / 100
    lines = [f"Trades today {d['trades']} of {int(c['max_trades_per_day'])}; options day P&L {_inr(d['pnl'])} against a daily loss limit of {_inr(-c['daily_loss_rs'])}.",
             f"Margin in use {_inr(used)} of a {_inr(budget)} budget ({used / budget * 100 if budget else 0:.0f}%). Per-trade loss limit {_inr(c['max_loss_rs'])}.",
             f"Entry window {c['entry_after']}-{c['entry_before']}, square-off {c.get('square_off', '15:10')}."]
    if d["pnl"] <= -c["daily_loss_rs"]:
        lines.append("DAILY LOSS LIMIT HIT: no new entries today.")
    return {"title": "Risk status", "lines": lines, "data": {"margin_pct": round(used / budget * 100, 1) if budget else 0}}


def trade_log_today(ctx, a):
    rows = ctx["trades_today"]()
    lines = [f"{r['label']}: {_inr(r['net_pnl'])} ({r['why']})" for r in rows] or ["No closed options trades today."]
    if rows:
        wins = sum(1 for r in rows if r["net_pnl"] > 0)
        lines.insert(0, f"{len(rows)} closed trade(s), {wins} winner(s), net {_inr(sum(r['net_pnl'] for r in rows))}.")
    return {"title": "Trades today", "lines": lines, "data": {"n": len(rows)}}


def check_trade(ctx, a):
    idx, way = str(a.get("index", "NIFTY")).upper(), str(a.get("direction", "UP")).upper()
    r = ctx["research"](idx)
    key = "bullish" if way == "UP" else "bearish"
    rep = next(v for k, v in r["stances"].items() if k.startswith(key))
    lines = [f"{idx} {'bullish (call / long)' if way == 'UP' else 'bearish (put / short)'}: {rep['verdict']}. {rep['passes']} pass, {rep['warns']} warn, {rep['fails']} fail."]
    lines += [f"{'✓' if c['status'] == 'PASS' else '⚠' if c['status'] == 'WARN' else '✗'} {c['check']}: {c['why']}" for c in rep["checks"]]
    return {"title": f"Pre-trade check: {idx} {way}", "lines": lines, "data": {"verdict": rep["verdict"]}}


def system_health(ctx, a):
    """Is the machine doing its job? Feed, runner, last cycle, kill switch, mode, broker, LLM: the first thing to ask while away from the desk."""
    h = ctx["health"]()
    lines, bad = [], []
    lines.append(f"Mode {h.get('mode')}; runner {'running' if h.get('runner') else 'STOPPED'}; kill switch {'ON' if h.get('kill_switch') else 'off'}.")
    age = h.get("last_cycle_age_s")
    lines.append("No decision cycle has run yet today." if age is None else f"Last decision cycle {age / 60:.0f} min ago.")
    lines.append(f"Data feed: {h.get('data_source')}{' (SIMULATED)' if h.get('simulated_data') else ''}; database {'ok' if h.get('database') else 'DOWN'}; audit log {'intact' if h.get('audit_intact') else 'BROKEN'}.")
    if not h.get("runner"):
        bad.append("the runner is stopped, so nothing is being monitored")
    if h.get("simulated_data"):
        bad.append("the data feed is simulated")
    if not h.get("database"):
        bad.append("the database is down")
    if not h.get("audit_intact"):
        bad.append("the audit chain failed verification")
    if h.get("agents_in_error"):
        bad.append("agents in error: " + ", ".join(h["agents_in_error"]))
    if age is not None and age > 900 and h.get("mode") in ("PAPER", "LIVE_AUTONOMOUS"):
        bad.append(f"no decision cycle for {age / 60:.0f} minutes")
    lines.insert(0, "ATTENTION: " + "; ".join(bad) + "." if bad else "All systems normal.")
    return {"title": "System health", "lines": lines, "data": {"ok": not bad, "problems": bad}}


def golive_readiness(ctx, a):
    """Where the go-live evidence stands. Reports only: promotion needs the owner PIN and a typed phrase on the dashboard."""
    r = ctx["golive"]()
    lines = [f"Stage {r['stage']}" + (f", next {r['next']}" if r.get("next") else ", final stage") + f"; quantity cap {r.get('qty_cap')}."]
    for c in r.get("evidence") or []:
        lines.append(f"{'✓' if c['ok'] else '✗'} {c['name']}: {c['detail']}")
    lines.append("Evidence met: promotion is possible from the dashboard (owner PIN + typed phrase)." if r.get("can_promote")
                 else "Not ready to promote. I cannot promote for you; that needs your PIN and the typed phrase on the dashboard.")
    return {"title": "Go-live readiness", "lines": lines, "data": {"stage": r["stage"], "can_promote": bool(r.get("can_promote"))}}


def stock_view(ctx, a):
    sym = str(a.get("symbol", "")).upper()
    if sym in ("NIFTY", "NIFTY50", "BANKNIFTY", "BANK"):
        return index_research(ctx, {"index": "BANKNIFTY" if sym in ("BANKNIFTY", "BANK") else "NIFTY"})
    calls = (ctx["recs"]().get("stock_calls") or [])
    c = next((x for x in calls if str(x.get("symbol", "")).upper() == sym), None)
    if c is None:
        names = ", ".join(sorted({str(x.get("symbol")) for x in calls})[:12])
        return {"title": f"{sym or 'Stock'} view", "lines": [f"{sym or 'That stock'} is not on today's radar, so I have no checked view of it." + (f" On the radar: {names}." if names else "")], "data": {}}
    lines = [f"{c['action']} {sym} near {c.get('price')}" + (f", stop {c.get('stop')}, targets {c.get('target_1')} / {c.get('target_2')}" if c["action"] in ("BUY", "SELL") else "") + f" (setup score {c.get('setup_score')})."]
    for k in ("why", "reasons", "checks"):
        v = c.get(k)
        if isinstance(v, list):
            lines += [str(x if not isinstance(x, dict) else x.get("why") or x.get("check")) for x in v[:5]]
            break
        if isinstance(v, str):
            lines.append(v)
            break
    return {"title": f"{sym} view", "lines": lines, "data": {"action": c["action"]}}


def last_trade(ctx, a):
    """The most recent closed trade (equity or options) with its exit reason: answers 'why did that lose?'."""
    rows = ctx["recent_closed"]()
    if not rows:
        return {"title": "Last trade", "lines": ["No closed trades yet."], "data": {}}
    t = rows[0]
    lines = [f"{t['label']} closed {t['when']}: net {_inr(t['net_pnl'])}, exit reason: {t['why'] or 'not recorded'}."]
    if t.get("entry_reason"):
        lines.append(f"Entry reason: {t['entry_reason']}")
    streak = 0
    for r in rows:
        if r["net_pnl"] < 0:
            streak += 1
        else:
            break
    if streak >= 2:
        lines.append(f"That is {streak} losing trades in a row.")
    return {"title": "Last trade", "lines": lines, "data": {"net_pnl": t["net_pnl"]}}


TOOLS: Dict[str, Tool] = {"system_health": system_health, "golive_readiness": golive_readiness, "stock_view": stock_view, "last_trade": last_trade, "market_overview": market_overview, "index_research": index_research, "recommendations": recommendations, "positions": positions,
                          "pnl_today": pnl_today, "risk_status": risk_status, "trade_log_today": trade_log_today, "check_trade": check_trade}
