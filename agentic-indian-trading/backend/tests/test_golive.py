from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import pytest
from app.compliance.golive import GoLive, PHRASE
from app.config import TradingConfig
from app.database.models import FillSlipRow, TradeRow
from app.risk.engine import PortfolioState, RiskEngine
from app.trading.types import Quote, RawSignal, TradeProposal
from tests.test_execution_portfolio import World

IST = ZoneInfo("Asia/Kolkata")

def world(tmp_path):
    w = World(tmp_path, mode="RESEARCH")
    return w, GoLive(w.db, w.audit, lambda: w.cfg.config, "1234")

def add_paper(w, days=45, per_day=2, win=True, slip_bps=4.0, fills=30):
    base = datetime(2026, 9, 1, 11, 0, tzinfo=IST)
    with w.db.session() as s:
        n = 0
        for d in range(days):
            for k in range(per_day):
                ts = base + timedelta(days=d + (d // 5) * 2, minutes=k)
                pnl = 150.0 if (n % 5) else -60.0; n += 1                      # ~+0.2R-ish winners
                s.add(TradeRow(mode="PAPER", symbol="TCS", strategy="orb", qty=10, entry_ts=ts, exit_ts=ts, entry_price=100, exit_price=101,
                               stop=95, target=110, exit_reason="t", gross_pnl=pnl, charges=0, net_pnl=pnl if win else -abs(pnl)))
        for i in range(fills):
            s.add(FillSlipRow(mode="PAPER", symbol="TCS", ts=base, signal_px=100, fill_px=100.04, adverse_bps=slip_bps))

def test_starts_at_paper_with_cap_one(tmp_path):
    w, g = world(tmp_path)
    assert g.stage() == "PAPER" and g.qty_cap() == 1 and not g.report()["can_promote"]

def test_promotion_needs_evidence_pin_and_exact_phrase(tmp_path):
    w, g = world(tmp_path)
    with pytest.raises(PermissionError, match="evidence"):
        g.promote("1234", PHRASE["LIVE_1SHARE"])
    add_paper(w)
    assert g.report()["can_promote"], [c for c in g.report()["evidence"] if not c["ok"]]
    with pytest.raises(PermissionError, match="PIN"):
        g.promote("bad", PHRASE["LIVE_1SHARE"])
    with pytest.raises(PermissionError, match="phrase"):
        g.promote("1234", "yes")
    assert g.promote("1234", PHRASE["LIVE_1SHARE"])["stage"] == "LIVE_1SHARE" and g.qty_cap() == 1

def test_losing_or_slippy_paper_cannot_promote(tmp_path):
    w, g = world(tmp_path); add_paper(w, win=False)
    assert not g.report()["can_promote"]
    w2, g2 = world(tmp_path / "b"); add_paper(w2, slip_bps=15.0)               # model is 5 bps (0.05%): 3x
    ev = {c["name"]: c["ok"] for c in g2.report()["evidence"]}
    assert not ev["paper_slippage_vs_model"]

def test_short_paper_history_fails(tmp_path):
    w, g = world(tmp_path); add_paper(w, days=20)
    assert not {c["name"]: c["ok"] for c in g.report()["evidence"]}["paper_span"]

def test_incident_demotes_one_stage_and_never_below_paper(tmp_path):
    w, g = world(tmp_path); add_paper(w); g.promote("1234", PHRASE["LIVE_1SHARE"])
    assert g.record_incident("mismatch") == "PAPER" and g.stage() == "PAPER" and g.record_incident("again") is None

def test_small_stage_cap_comes_from_config_only(tmp_path):
    w, g = world(tmp_path)
    g._save({"stage": "LIVE_SMALL", "since": None, "history": []})
    assert g.qty_cap() == TradingConfig().golive_small_qty_cap == 5

def test_live_risk_engine_caps_to_one_share_by_default():
    now = datetime(2026, 12, 2, 10, 30, tzinfo=IST); cfg = TradingConfig(); eng = RiskEngine()
    sig = RawSignal("TCS", "orb", 500.0, 495.0, 512.0, "b", ["t"])
    p = TradeProposal(sig, "IT", 500, Quote("TCS", 500.0, now, 499.9, 500.1, source="t"), 0, "NONE", 600, 400)
    assert eng.decide(p, PortfolioState(cash=cfg.capital, peak_equity=cfg.capital), cfg, now, live=True).qty == 1
    assert eng.decide(p, PortfolioState(cash=cfg.capital, peak_equity=cfg.capital, qty_cap=5), cfg, now, live=True).qty == 5
    assert eng.decide(p, PortfolioState(cash=cfg.capital, peak_equity=cfg.capital), cfg, now, live=False).qty == 50
