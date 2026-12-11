"""Step 1(e): paper/backtest cost parity and execution fault injection."""
from datetime import datetime, timedelta

import pytest

from app.brokers.base import OrderRequest, UncertainOrder
from app.trading import costs
from app.trading.types import Quote, RiskDecision
from tests.test_execution_portfolio import World, NOW, IST


def test_paper_broker_charges_equal_backtester_cost_model(tmp_path):
    """One cost model: a round trip through PaperBroker books exactly costs.round_trip (intraday MIS), same as the backtester."""
    w = World(tmp_path)
    b = w.broker
    b.place_order(OrderRequest("TCS", "BUY", 10, "LIMIT", price=500.0))
    b.place_order(OrderRequest("TCS", "SELL", 10, "LIMIT", price=500.0))
    assert b.charges_paid == pytest.approx(costs.round_trip(10, 500.0, 500.0), abs=1e-6)
    assert b.realized == pytest.approx(-costs.round_trip(10, 500.0, 500.0), abs=1e-6)


def test_unfilled_sell_keeps_position_protected(tmp_path):
    """An exit limit that never fills must not close the ledger position, and protection must be re-armed."""
    w = World(tmp_path)
    p = w.proposal(); r = w.exec.enter(p, RiskDecision(True, 10), None)
    w.pm.open_position(p, r.filled_qty, r.avg_price, NOW)
    w.px["TCS"] = 400.0                                   # market gaps far below the exit limit set from last_price
    w.pm.positions["TCS"].last_price = 500.0
    w.cfg.update({"order_timeout_secs": 1.0})
    w.pm.square_off_all("test", NOW)
    assert "TCS" in w.pm.positions                       # not closed in the ledger
    assert w.pm.positions["TCS"].stop_order_id           # protection re-armed
    assert w.broker.positions()[0].qty == 10             # the broker still holds it


def test_partial_exit_fill_reduces_ledger_and_rearms(tmp_path):
    w = World(tmp_path, max_fill_per_order=4)
    p = w.proposal(); r = w.exec.enter(p, RiskDecision(True, 4), None)
    assert r.filled_qty == 4
    w.pm.open_position(p, 4, r.avg_price, NOW)
    w.broker.max_fill_per_order = 2                      # only 2 of 4 can be sold
    w.cfg.update({"order_timeout_secs": 1.0})
    w.pm.square_off_all("test", NOW)
    held = w.broker.positions()[0].qty
    assert held == 2 and w.pm.positions["TCS"].qty == 2 and w.pm.positions["TCS"].stop_order_id


def test_broker_timeout_on_exit_leaves_position_and_freezes(tmp_path):
    w = World(tmp_path)
    p = w.proposal(); r = w.exec.enter(p, RiskDecision(True, 10), None)
    w.pm.open_position(p, r.filled_qty, r.avg_price, NOW)
    real = w.broker.place_order
    def boom(req, *a, **k):
        if req.side == "SELL":
            raise UncertainOrder("timeout")
        return real(req, *a, **k)
    w.broker.place_order = boom
    w.pm.square_off_all("test", NOW)
    assert "TCS" in w.pm.positions and w.exec.uncertain  # never assume the sell filled


def test_duplicate_exit_is_not_sent_twice(tmp_path):
    w = World(tmp_path)
    p = w.proposal(); r = w.exec.enter(p, RiskDecision(True, 10), None)
    pos = w.pm.open_position(p, r.filled_qty, r.avg_price, NOW)
    first = w.exec.exit(pos, "x")
    n = len([t for t in w.broker.trades() if t["side"] == "SELL"])
    second = w.exec.exit(pos, "x")
    n2 = len([t for t in w.broker.trades() if t["side"] == "SELL"])
    assert first.status == "FILLED" and n == 1 and n2 == 1


def test_stale_quote_blocks_entry(tmp_path):
    from app.risk.engine import RiskEngine
    w = World(tmp_path)
    p = w.proposal()
    p.quote = Quote("TCS", 500.0, NOW - timedelta(seconds=600), source="test")
    d = RiskEngine().decide(p, w.pm.state(NOW), w.cfg.config, NOW)
    assert not d.approved and any("stale" in x for x in d.reasons)


def test_startup_expires_stale_paper_orders_instead_of_matching_reused_ids(tmp_path):
    from app.trading.startup import reconcile_orders
    from app.database.models import OrderRow
    from sqlalchemy import select
    w = World(tmp_path)
    p = w.proposal(); w.exec.enter(p, RiskDecision(True, 10), None)
    with w.db.session() as s:
        row = s.scalars(select(OrderRow)).first(); row.status, row.broker_order_id = "SENT", "P000001"
    rep = reconcile_orders(w.db, w.audit, w.broker)
    assert rep["expired_paper_rows"] and not rep["updated"]
    with w.db.session() as s:
        assert s.scalars(select(OrderRow)).first().status == "EXPIRED"
