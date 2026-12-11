import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import auto, groww_broker as gb, risk, store
from fake_groww import FakeGroww


def test_buy_stop_and_mis(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    g = FakeGroww()
    b = gb.Broker(g, live=True, product="MIS")
    monkeypatch.setattr(b, "ltp", lambda s: 1500.0)
    a = auto.Agent(b, ["TCS"], "TEST")
    plan = {"entry": 1500, "sl": 1470, "t1": 1545, "t2": 1575, "qty": 10, "risk_inr": 300}
    a.try_buy("TCS", plan)
    assert risk.load()["positions"]["TCS"]["qty"] == 10
    orders = [k for n, k in g.calls if n == "place_order"]
    assert orders[0]["product"] == "MIS"
    monkeypatch.setattr(b, "ltp", lambda s: 1469.0)
    a.manage()
    assert "TCS" not in risk.load()["positions"]
    assert [k for n, k in g.calls if n == "place_order"][-1]["transaction_type"] == "SELL"
    assert store.audit_ok()


def test_daily_loss_cap_halts(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    b = gb.Broker(FakeGroww(), live=False, product="MIS")
    a = auto.Agent(b, ["TCS"], "TEST")
    a.realised = -10_000
    monkeypatch.setattr(b, "ltp", lambda s: 1500.0)
    a.manage()
    assert a.halted and os.path.exists("KILL")
