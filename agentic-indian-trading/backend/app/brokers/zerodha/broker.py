"""Zerodha implementation of the Broker interface, composed from the modules in this package."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from ...trading.types import Quote
from ..base import Broker, BrokerError, BrokerOrder, BrokerPosition, OrderRequest
from .zerodha_client import ZerodhaClient
from .zerodha_market_data import ZerodhaMarketData
from .zerodha_orders import ZerodhaOrders
from .zerodha_positions import ZerodhaPositions
from .zerodha_instruments import InstrumentMaster
from .zerodha_websocket import ZerodhaTicker


class ZerodhaBroker(Broker):
    name = "zerodha"
    is_live = True

    def __init__(self, client: ZerodhaClient, instruments: InstrumentMaster, ticker: Optional[ZerodhaTicker] = None):
        self.client, self.instruments, self.ticker = client, instruments, ticker
        self.md = ZerodhaMarketData(client, instruments)
        self._orders = ZerodhaOrders(client)
        self._pos = ZerodhaPositions(client)

    def profile(self): return self._pos.profile()
    def funds(self): return self._pos.funds()

    def quote(self, symbols: List[str]) -> Dict[str, Quote]:
        if self.ticker and self.ticker.healthy():
            got = self.ticker.get(symbols)
            if len(got) == len(symbols):
                return got
        return self.md.quotes(symbols)

    def place_order(self, req: OrderRequest) -> str:
        if not self.instruments.tradable(req.symbol):
            raise BrokerError(f"{req.symbol} is not tradable in NSE EQ")
        return self._orders.place(req)

    def modify_order(self, order_id, price=None, trigger_price=None, qty=None):
        return self._orders.modify(order_id, price, trigger_price, qty)

    def cancel_order(self, order_id): self._orders.cancel(order_id)
    def get_order(self, order_id): return self._orders.get(order_id)
    def orders(self): return self._orders.all()
    def trades(self): return self._orders.trades()
    def positions(self): return self._pos.positions()
    def holdings(self): return self._pos.holdings()
