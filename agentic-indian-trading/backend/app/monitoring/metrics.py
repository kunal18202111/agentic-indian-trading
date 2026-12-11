"""Prometheus text-format metrics (no extra dependency)."""
from __future__ import annotations


def render(system) -> str:
    st = system.status()
    lines = []
    def g(name, val, help_=""):
        if help_:
            lines.append(f"# HELP {name} {help_}")
        lines.append(f"{name} {float(val)}")
    g("trading_equity_inr", st["equity"], "Equity (capital + realised + unrealised)")
    g("trading_today_pnl_inr", st["today_pnl"])
    g("trading_open_positions", st["open_positions"])
    g("trading_kill_switch", 1 if st["kill_switch"] else 0)
    g("trading_halted", 1 if st["halted"] else 0)
    g("trading_audit_intact", 1 if st["audit_intact"] else 0)
    for a in system.agents:
        lines.append(f'trading_agent_error{{agent="{a.name}"}} {1 if a.status == "ERROR" else 0}')
    return "\n".join(lines) + "\n"
