"""Emergency flatten. Depends ONLY on a broker object - not on the app, the database, the agent or any state file - so it still works when
everything else is broken. Default is a DRY RUN that prints exactly what it would do. Closing orders are aggressive limits (sells at one
tick, buys at a wide cap) because in an emergency getting flat matters more than the price; the slippage can be large."""
from __future__ import annotations

from typing import Any, Dict, List

from ..brokers.base import OrderRequest

TICK = 0.05


def flatten_plan(broker: Any) -> List[Dict[str, Any]]:
    acts: List[Dict[str, Any]] = []
    for o in broker.orders():
        if not o.terminal:
            acts.append({"do": "cancel_order", "id": o.order_id, "symbol": o.symbol, "side": o.side, "qty": o.qty})
    lister = getattr(broker, "active_protections", None)
    for pid in (lister() if lister else []):
        acts.append({"do": "cancel_protection", "id": pid})
    for p in broker.positions():
        if p.qty == 0 or not p.symbol.endswith(("CE", "PE")):
            continue
        acts.append({"do": "close", "symbol": p.symbol, "side": "SELL" if p.qty > 0 else "BUY", "qty": abs(p.qty)})
    # buy back shorts BEFORE selling longs, so a long hedge is never removed while a short is still open
    acts.sort(key=lambda a: {"cancel_order": 0, "cancel_protection": 0, "close": 1}[a["do"]] + (0.5 if a.get("side") == "SELL" else 0))
    return acts


def flatten(broker: Any, execute: bool = False, buy_cap: float = 100000.0) -> Dict[str, Any]:
    acts = flatten_plan(broker)
    if not execute:
        return {"executed": False, "actions": acts}
    results = []
    for a in acts:
        try:
            if a["do"] == "cancel_order":
                broker.cancel_order(a["id"])
            elif a["do"] == "cancel_protection":
                broker.cancel_protection(a["id"])
            else:
                price = TICK if a["side"] == "SELL" else buy_cap
                oid = broker.place_order(OrderRequest(a["symbol"], a["side"], a["qty"], "LIMIT", price=price, tag=f"flat{a['symbol'][-8:]}{a['side'][0]}"))
                a = {**a, "order_id": oid}
            results.append({**a, "ok": True})
        except Exception as e:                                   # keep going: one failure must not stop the rest
            results.append({**a, "ok": False, "error": str(e)[:200]})
    left = [p for p in broker.positions() if p.qty and p.symbol.endswith(("CE", "PE"))]
    return {"executed": True, "results": results, "positions_left": [(p.symbol, p.qty) for p in left]}
