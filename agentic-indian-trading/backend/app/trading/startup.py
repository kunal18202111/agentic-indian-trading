"""Startup reconciliation: after a restart (or a reconnect) trust the BROKER, not memory.

Orders   : every order the database still shows as in flight (SENT / UNCERTAIN / OPEN) is looked up at the broker and its status and
           fills are written back. An ENTRY order still working at the broker is cancelled (it must not fill unattended later).
Positions: the broker's net positions are compared with the ledger. A position the ledger does not know about, or one it holds that
           the broker does not, is a discrepancy: new entries are halted until a human resolves it. Nothing is adopted automatically.
Returns a report that is also written to the audit log."""
from __future__ import annotations

import logging
from typing import Any, Dict, List

from sqlalchemy import select

from ..brokers.base import Broker
from ..database.models import OrderRow

log = logging.getLogger("startup")
IN_FLIGHT = ("SENT", "UNCERTAIN", "OPEN", "PENDING", "TRIGGER PENDING")


def reconcile_orders(db, audit, broker: Broker, cancel_stale_entries: bool = True) -> Dict[str, Any]:
    updated, cancelled, unknown, orphan_fills, expired = [], [], [], [], []
    with db.session() as s:
        rows = list(s.scalars(select(OrderRow).where(OrderRow.status.in_(IN_FLIGHT), OrderRow.broker == broker.name)))
        if broker.name == "paper":
            # The paper broker lives in memory and its order ids restart at P000001 on every boot, so a stored id can point at a
            # DIFFERENT order now. Never look them up: close the stale rows. Open positions are rebuilt from the ledger separately.
            for row in rows:
                row.status = "EXPIRED"
                expired.append(row.idem_key)
            rows = []
        for row in rows:
            o = None
            try:
                if row.broker_order_id:
                    o = broker.get_protection(row.broker_order_id) if row.purpose == "STOP" else broker.get_order(row.broker_order_id)
                else:
                    o = broker.find_by_tag(row.idem_key)
            except Exception as e:
                log.warning("order lookup failed for %s: %s", row.idem_key, e)
            if o is None:
                unknown.append(row.idem_key)
                continue
            if o.status != row.status or o.filled_qty != row.filled_qty:
                updated.append({"key": row.idem_key, "symbol": row.symbol, "from": row.status, "to": o.status, "filled": o.filled_qty})
            row.status, row.broker_order_id, row.filled_qty, row.avg_price = o.status, o.order_id, o.filled_qty, o.avg_price
            if row.purpose == "ENTRY" and o.filled_qty > 0:
                orphan_fills.append({"symbol": row.symbol, "filled": o.filled_qty, "avg": o.avg_price})
            if cancel_stale_entries and row.purpose == "ENTRY" and not o.terminal:
                try:
                    broker.cancel_order(o.order_id)
                    row.status = "CANCELLED"
                    cancelled.append(row.symbol)
                except Exception as e:
                    log.warning("could not cancel stale entry %s: %s", o.order_id, e)
    return {"updated": updated, "cancelled_stale_entries": cancelled, "not_found_at_broker": unknown, "entry_fills_seen": orphan_fills,
            "expired_paper_rows": expired}


def reconcile_positions(pm, broker: Broker) -> Dict[str, Any]:
    theirs = {p.symbol: p.qty for p in broker.positions() if p.qty != 0}
    mine = {s: (-p.qty if p.short else p.qty) for s, p in pm.positions.items()}
    return {"mine": mine, "broker": theirs,
            "unknown_at_ledger": sorted(s for s in theirs if s not in mine),
            "missing_at_broker": sorted(s for s in mine if s not in theirs),
            "qty_mismatch": sorted(s for s in mine if s in theirs and mine[s] != theirs[s])}


def startup_reconcile(system, broker: Broker | None = None) -> Dict[str, Any]:
    broker = broker or system.get_broker()
    if broker is None:
        return {"skipped": "no broker for this mode"}
    report: Dict[str, Any] = {"broker": broker.name}
    try:
        report["orders"] = reconcile_orders(system.db, system.audit, broker)
        report["positions"] = reconcile_positions(system.pm, broker)
    except Exception as e:                                       # cannot verify: fail closed
        report["error"] = f"{type(e).__name__}: {e}"[:200]
        system.pm.day_halted = True
        system.audit.record("startup_reconcile_failed", report)
        return report
    p = report["positions"]
    issues: List[str] = [f"{k}: {p[k]}" for k in ("unknown_at_ledger", "missing_at_broker", "qty_mismatch") if p[k]]
    report["issues"] = issues
    if issues:
        system.pm.day_halted = True                              # halt new entries until a human resolves it
        system.pm.incident("startup reconcile issues")
    system.audit.record("startup_reconcile", report)
    return report
