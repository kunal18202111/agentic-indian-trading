from __future__ import annotations

from typing import Any, Dict, List

from ..base import BrokerPosition
from .zerodha_client import ZerodhaClient


class ZerodhaPositions:
    def __init__(self, client: ZerodhaClient):
        self.c = client

    def profile(self) -> Dict[str, Any]:
        return self.c.read("profile")

    def funds(self) -> float:
        m = self.c.read("margins", "equity")
        return float(m["available"]["live_balance"])

    def positions(self) -> List[BrokerPosition]:
        day = self.c.read("positions").get("day", [])
        return [BrokerPosition(p["tradingsymbol"], int(p["quantity"]), float(p["average_price"]),
                               float(p.get("last_price") or 0), p.get("product", "MIS"), float(p.get("pnl") or 0))
                for p in day if int(p["quantity"]) != 0 or p.get("product") == "MIS" and p.get("pnl")]

    def holdings(self) -> List[Dict[str, Any]]:
        return self.c.read("holdings")
