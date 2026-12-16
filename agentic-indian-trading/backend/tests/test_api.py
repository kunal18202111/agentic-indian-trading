import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.api.app import create_app
from app.config import Settings
from app.market_data.providers import ReplayData
from app.notifications.notifier import Notifier
from app.trading.system import TradingSystem
from tests.test_workflow import universe

PIN = {"X-Owner-Pin": "1234"}


@pytest.fixture
def client(tmp_path):
    frames, idx = universe()
    s = Settings(database_url="sqlite://", secrets_dir=str(tmp_path / "sec"), owner_pin="1234")
    md = ReplayData(frames, idx)
    md.set_time(frames["TCS"].index[-8])
    system = TradingSystem(s, md=md, news_fetcher=lambda q: b"<rss><channel></channel></rss>", public_ip=lambda: "1.1.1.1")
    app = create_app(system, s, run_background=False, notifier=Notifier(desktop=False))
    with TestClient(app) as c:
        c.system = system
        yield c


def test_health_and_boot_mode_is_research(client):
    h = client.get("/api/health").json()
    assert h["status"] == "ok" and h["mode"] == "RESEARCH" and h["simulated_data"] is True and h["audit_intact"]
    assert client.get("/api/mode").json()["mode"] == "RESEARCH"


def test_config_edit_requires_pin_and_enforces_ceilings(client):
    assert client.put("/api/config", json={"capital": 80000}).status_code == 401
    assert client.put("/api/config", json={"capital": 80000}, headers=PIN).json()["capital"] == 80000
    assert client.put("/api/config", json={"capital": 500000}, headers=PIN).status_code == 422
    assert client.put("/api/config", json={"leverage_enabled": True}, headers=PIN).status_code == 422
    assert client.get("/api/config").json()["capital"] == 80000


def test_mode_changes_need_pin_and_live_is_gated(client):
    assert client.post("/api/mode", json={"mode": "PAPER"}).status_code == 401
    assert client.post("/api/mode", json={"mode": "PAPER"}, headers=PIN).json()["mode"] == "PAPER"
    r = client.post("/api/mode", json={"mode": "LIVE_AUTONOMOUS", "confirm": "ENABLE LIVE TRADING"}, headers=PIN)
    assert r.status_code == 403 and "live gate failed" in r.json()["detail"]
    assert client.post("/api/mode", json={"mode": "LIVE_MONITORING"}, headers=PIN).status_code == 403   # no broker
    assert client.get("/api/mode").json()["mode"] == "PAPER"
    assert client.get("/api/live-gate").json()["can_enable_live"] is False


def test_kill_switch_needs_no_pin_and_blocks(client):
    client.post("/api/mode", json={"mode": "PAPER"}, headers=PIN)
    r = client.post("/api/kill", json={"flatten": True})
    assert r.status_code == 200 and r.json()["kill_switch"]
    assert client.get("/api/mode").json()["mode"] == "RESEARCH"
    assert client.get("/api/risk").json()["kill_switch"]
    assert client.post("/api/mode", json={"mode": "PAPER"}, headers=PIN).status_code in (200, 403)
    client.post("/api/kill/release", headers=PIN)
    assert not client.get("/api/health").json()["kill_switch"]


def test_cycle_endpoints_and_read_models(client):
    client.put("/api/config", json={"watchlist": ["TCS", "INFY"], "min_avg_turnover_cr": 0.0001, "max_price": 100000}, headers=PIN)
    out = client.post("/api/cycle/run", headers=PIN).json()
    assert out["mode"] == "RESEARCH" and "decisions" in out
    for path in ("/api/status", "/api/market", "/api/research", "/api/signals", "/api/positions", "/api/orders",
                 "/api/trades", "/api/performance?period=week", "/api/equity", "/api/risk", "/api/agents", "/api/audit",
                 "/api/strategies", "/api/compliance", "/api/notifications", "/api/broker/status"):
        r = client.get(path)
        assert r.status_code == 200, (path, r.text[:200])
    assert client.get("/api/performance?period=bogus").status_code == 422
    assert "trading_equity_inr" in client.get("/metrics").text


def test_strategy_approval_requires_validation(client):
    assert client.post("/api/strategies/orb/approve", headers=PIN).status_code == 409
    assert client.post("/api/strategies/orb/approve").status_code == 401


def test_compliance_attestation_flow(client):
    assert client.post("/api/compliance/attest", json={"name": "personal_use"}).status_code == 401
    r = client.post("/api/compliance/attest", json={"name": "personal_use", "note": "yes"}, headers=PIN)
    assert r.status_code == 200
    assert client.post("/api/compliance/attest", json={"name": "static_ip_registered"}, headers=PIN).status_code == 422
    items = {c["name"]: c for c in client.get("/api/compliance").json()["checks"]}
    assert items["personal_use"]["ok"] and not items["zerodha_api_access"]["ok"]


def test_websocket_pushes_snapshot(client):
    with client.websocket_connect("/ws") as ws:
        msg = ws.receive_json()
    assert msg["status"]["mode"] == "RESEARCH" and "agents" in msg and len(msg["agents"]) == 10


def test_zerodha_login_url_without_credentials_fails_cleanly(client):
    assert client.get("/api/broker/zerodha/login-url").status_code == 400
    assert client.get("/api/broker/zerodha/callback?request_token=x").status_code == 400
    assert client.post("/api/broker/zerodha/reconnect", headers=PIN).status_code == 409


def test_candles_endpoint(client):
    r = client.get("/api/candles/TCS?bars=20").json()
    assert len(r["bars"]) == 20 and r["simulated"] is True and r["bars"][0]["vwap"] is not None
    assert client.get("/api/candles/NOPE").status_code == 404


def test_manual_buys_are_locked_while_autopilot_runs(client, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from app import config
    marker = config.ROOT / "research" / "reports" / ".autopilot_day"
    old = marker.read_text() if marker.exists() else None
    marker.parent.mkdir(parents=True, exist_ok=True)
    try:
        marker.write_text(datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat())
        for path, body in (("/api/paper/demo-buy", {"symbol": "TCS", "qty": 1}), ("/api/options/manual", {"index": "NIFTY", "kind": "CE"})):
            r = client.post(path, json=body, headers=PIN)
            assert r.status_code == 423 and "disabled while autopilot" in r.json()["detail"], (path, r.status_code, r.text)
        marker.write_text("2000-01-01")                       # an old marker = autopilot not running today: lock is off
        assert client.post("/api/paper/demo-buy", json={"symbol": "TCS", "qty": 1}, headers=PIN).status_code != 423
    finally:
        marker.write_text(old) if old is not None else marker.unlink(missing_ok=True)
