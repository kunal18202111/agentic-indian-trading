"""Prometheus text-format metrics (no extra dependency).

Two kinds:
  * gauges computed at scrape time from the live system (equity, P&L, feed health, tick lag, options, agents...)
  * counters / histograms recorded as things happen (HTTP latency, LLM calls and latency) via `observe_*` below.
Everything is cheap and in-process; /metrics never touches the network."""
from __future__ import annotations

import threading
import time
from typing import Dict, List, Optional, Tuple

_lock = threading.Lock()
_BUCKETS = (0.005, 0.025, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120)


class _Hist:
    def __init__(self):
        self.counts = [0] * len(_BUCKETS)
        self.sum = 0.0
        self.n = 0

    def add(self, v: float) -> None:
        self.sum += v
        self.n += 1
        for i, b in enumerate(_BUCKETS):
            if v <= b:
                self.counts[i] += 1
                break


_hists: Dict[Tuple[str, Tuple[Tuple[str, str], ...]], _Hist] = {}
_counters: Dict[Tuple[str, Tuple[Tuple[str, str], ...]], float] = {}


def _key(name: str, labels: Dict[str, str]):
    return name, tuple(sorted(labels.items()))


def inc(name: str, labels: Optional[Dict[str, str]] = None, by: float = 1.0) -> None:
    with _lock:
        k = _key(name, labels or {})
        _counters[k] = _counters.get(k, 0.0) + by


def observe(name: str, seconds: float, labels: Optional[Dict[str, str]] = None) -> None:
    with _lock:
        _hists.setdefault(_key(name, labels or {}), _Hist()).add(seconds)


def observe_llm(outcome: str, seconds: float, model: str) -> None:
    inc("trading_llm_calls_total", {"outcome": outcome, "model": model})
    observe("trading_llm_latency_seconds", seconds, {"model": model})


def _lbl(t: Tuple[Tuple[str, str], ...], extra: str = "") -> str:
    parts = [f'{k}="{v}"' for k, v in t] + ([extra] if extra else [])
    return "{" + ",".join(parts) + "}" if parts else ""


def _render_recorded() -> List[str]:
    out: List[str] = []
    with _lock:
        for (name, lt), v in sorted(_counters.items()):
            out.append(f"{name}{_lbl(lt)} {v}")
        for (name, lt), h in sorted(_hists.items()):
            cum = 0
            for b, c in zip(_BUCKETS, h.counts):
                cum += c
                le = 'le="%s"' % b
                out.append(f"{name}_bucket{_lbl(lt, le)} {cum}")
            out.append(f"{name}_bucket{_lbl(lt, 'le=' + chr(34) + '+Inf' + chr(34))} {h.n}")
            out.append(f"{name}_sum{_lbl(lt)} {h.sum}")
            out.append(f"{name}_count{_lbl(lt)} {h.n}")
    return out


def render(system, glive=None, options=None) -> str:
    st = system.status()
    lines: List[str] = []

    def g(name, val, help_="", labels=""):
        if help_:
            lines.append(f"# HELP {name} {help_}")
        try:
            lines.append(f"{name}{labels} {float(val)}")
        except (TypeError, ValueError):
            pass

    g("trading_equity_inr", st["equity"], "Equity (capital + realised + unrealised)")
    g("trading_capital_inr", st["capital"], "Configured paper capital")
    g("trading_cash_inr", st["cash"])
    g("trading_invested_inr", st["invested"])
    g("trading_today_pnl_inr", st["today_pnl"])
    g("trading_week_pnl_inr", st["week_pnl"])
    g("trading_open_positions", st["open_positions"])
    g("trading_kill_switch", 1 if st["kill_switch"] else 0)
    g("trading_halted", 1 if st["halted"] else 0)
    g("trading_audit_intact", 1 if st["audit_intact"] else 0)
    lines.append(f'trading_mode{{mode="{st["mode"]}"}} 1')
    lines.append(f'trading_data_source{{source="{st["data_source"]}"}} 1')
    for a in system.agents:
        lines.append(f'trading_agent_error{{agent="{a.name}"}} {1 if a.status == "ERROR" else 0}')
    lc = getattr(system, "last_cycle", None) or {}
    if lc.get("at"):
        try:
            from datetime import datetime
            from zoneinfo import ZoneInfo
            age = (datetime.now(ZoneInfo("Asia/Kolkata")) - datetime.fromisoformat(lc["at"])).total_seconds()
            g("trading_last_cycle_age_seconds", max(0.0, age), "Seconds since the last 5-minute decision cycle")
        except Exception:
            pass
    if glive is not None:
        ss = glive.stream_status() if hasattr(glive, "stream_status") else {}
        g("trading_feed_stream_healthy", 1 if ss.get("healthy") else 0, "1 when the push feed delivered a tick in the last 20 s")
        g("trading_feed_stream_connected", 1 if ss.get("connected") else 0)
        g("trading_feed_messages_total", ss.get("messages") or 0)
        g("trading_feed_reconnects_total", ss.get("reconnects") or 0)
        g("trading_feed_subscribed_symbols", ss.get("subscribed") or 0)
        if ss.get("last_msg_age_s") is not None:
            g("trading_feed_last_message_age_seconds", ss["last_msg_age_s"])
        ticks = getattr(getattr(glive, "stream", None), "ticks", None)
        if ticks:
            from datetime import datetime
            from zoneinfo import ZoneInfo
            now = datetime.now(ZoneInfo("Asia/Kolkata"))
            lags = [(now - t.ts).total_seconds() for k, t in list(ticks.items()) if not k.startswith("^BSE")]
            if lags:
                g("trading_feed_tick_lag_seconds", min(lags), "Seconds between the freshest exchange trade time and now (feed delay)")
    if options is not None:
        try:
            snap = options.snapshot()
            g("trading_options_open_positions", len(snap.get("positions", [])))
            g("trading_options_net_pnl_inr", (snap.get("stats") or {}).get("net_pnl") or 0, "Closed paper option trades, net of charges")
            g("trading_options_today_pnl_inr", (snap.get("day") or {}).get("pnl") or 0)
        except Exception:
            pass
    g("trading_scrape_timestamp_seconds", time.time())
    return "\n".join(lines + _render_recorded()) + "\n"
