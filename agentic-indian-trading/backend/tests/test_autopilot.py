"""Hands-free operation: Telegram phone control (owner-only, risk-reducing only, no stale replays), end-of-day report,
exchange-holiday file, and the API wiring (kill+flatten closes options too; /api/telegram)."""
import io
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.notifications.telegram_control import TelegramControl, build_eod_report
from app.trading import runner as rn

IST = ZoneInfo("Asia/Kolkata")


class FakeTG:
    def __init__(self, updates):
        self.updates, self.sent = updates, []

    def __call__(self, url, body, timeout=0):
        method = url.rsplit("/", 1)[-1]
        params = dict(x.split("=", 1) for x in body.decode().split("&")) if body else {}
        if method == "getUpdates":
            out, self.updates = self.updates, []
            return io.BytesIO(json.dumps({"ok": True, "result": out}).encode())
        self.sent.append(params)
        return io.BytesIO(b'{"ok": true}')


def upd(i, chat, text, date):
    return {"update_id": i, "message": {"chat": {"id": chat}, "text": text, "date": date}}


def test_only_owner_chat_runs_commands_and_backlog_is_never_replayed():
    calls = []
    fake = FakeTG([upd(1, 999, "/flatten", 2000),          # stranger
                   upd(2, 42, "/flatten", 900),            # owner, but sent before the bot started (stale)
                   upd(3, 42, "/flatten", 2000)])          # owner, fresh
    tg = TelegramControl("tok", "42", {"flatten": lambda: calls.append(1) or "flat"}, opener=fake, clock=lambda: 1000.0)
    assert tg.poll_once(0) == 1
    assert calls == [1]
    assert tg.offset == 4
    assert [m["chat_id"] for m in fake.sent] == ["42"]


def test_unknown_command_gets_help_and_errors_are_reported_not_raised():
    fake = FakeTG([upd(1, 42, "/buy RELIANCE", 2000), upd(2, 42, "/status", 2000)])
    tg = TelegramControl("tok", "42", {"status": lambda: 1 / 0}, opener=fake, clock=lambda: 1000.0)
    tg.poll_once(0)
    texts = [m["text"] for m in fake.sent]
    assert "Unknown+command" in texts[0] or "Unknown command" in texts[0]
    assert "failed" in texts[1]


def test_disabled_without_token_or_chat():
    assert not TelegramControl("", "42", {}).enabled
    assert TelegramControl("", "42", {}).poll_once() == 0


def test_eod_report_content():
    st = {"mode": "PAPER", "equity": 200500, "capital": 200000, "week_pnl": 500, "open_positions": 0, "halted": False, "kill_switch": None}
    txt = build_eod_report(st, [{"symbol": "INFY", "strategy": "orb", "net_pnl": 700.0}, {"symbol": "TCS", "strategy": "orb", "net_pnl": -200.0}],
                           {"closed_today": 1, "today": -150.0, "open_positions": 0}, datetime(2026, 12, 14, 15, 35, tzinfo=IST))
    assert "2 trade(s), 1 win / 1 loss" in txt and "Rs +500" in txt and "Options: 1 closed" in txt
    st["open_positions"], st["kill_switch"] = 1, {"reason": "x"}
    txt = build_eod_report(st, [], None, datetime(2026, 12, 14, 15, 35, tzinfo=IST))
    assert "WARNING" in txt and "Kill switch is ON" in txt


def test_holiday_file_closes_the_market(tmp_path, monkeypatch):
    import app.config as cfg
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "nse_holidays.txt").write_text("# comment\n2026-12-25\n")
    monkeypatch.setattr(cfg, "ROOT", tmp_path)
    monkeypatch.setattr(rn, "_HOL", {"mtime": None, "days": set()})
    assert not rn.market_open(datetime(2026, 12, 25, 11, 0, tzinfo=IST), [])
    assert rn.market_open(datetime(2026, 12, 24, 11, 0, tzinfo=IST), [])
    assert not rn.is_trading_day(datetime(2026, 12, 26, 11, 0, tzinfo=IST))        # Saturday


def test_missing_holiday_file_never_blocks(tmp_path, monkeypatch):
    import app.config as cfg
    monkeypatch.setattr(cfg, "ROOT", tmp_path)
    monkeypatch.setattr(rn, "_HOL", {"mtime": None, "days": set()})
    assert rn.market_open(datetime(2026, 12, 24, 11, 0, tzinfo=IST), [])


@pytest.fixture
def client(tmp_path):
    from fastapi.testclient import TestClient
    from app.api.app import create_app
    from app.config import Settings
    from app.market_data.providers import ReplayData
    from app.notifications.notifier import Notifier
    from app.trading.system import TradingSystem
    from tests.test_workflow import universe
    frames, idx = universe()
    s = Settings(database_url="sqlite://", secrets_dir=str(tmp_path / "sec"), owner_pin="1234")
    md = ReplayData(frames, idx)
    md.set_time(frames["TCS"].index[-8])
    system = TradingSystem(s, md=md, news_fetcher=lambda q: b"<rss><channel></channel></rss>", public_ip=lambda: "1.1.1.1")
    app = create_app(system, s, run_background=False, notifier=Notifier(desktop=False))
    with TestClient(app) as c:
        c.system = system
        yield c


def test_telegram_status_endpoint_reports_disabled_without_keys(client):
    r = client.get("/api/telegram").json()
    assert r["enabled"] is False and "eod_sent" in r


def test_kill_with_flatten_also_reports_options_flatten(client):
    r = client.post("/api/kill", json={"flatten": True}).json()
    assert r["kill_switch"] is True and "options_flattened" in r
    assert client.get("/api/mode").json()["mode"] == "RESEARCH"


def test_poll_not_ok_raises_so_the_loop_backs_off():
    import json, pytest
    from app.notifications.telegram_control import TelegramControl
    class R:
        def __enter__(s): return s
        def __exit__(s, *a): return False
        def read(s): return json.dumps({"ok": False, "error_code": 409, "description": "Conflict: terminated by other getUpdates request"}).encode()
    tg = TelegramControl("tok", "42", {}, opener=lambda *a, **k: R(), clock=lambda: 1000.0)
    with pytest.raises(RuntimeError):
        tg.poll_once(1)
    assert "409" in tg.last_error


def test_logs_never_contain_a_telegram_bot_token():
    import logging
    from app.monitoring.logging_setup import JsonFormatter
    fake = "bot" + "1234567890" + ":" + "FAKE" * 8
    rec = logging.LogRecord("httpx", logging.INFO, "x", 1, f'POST https://api.telegram.org/{fake}/getUpdates "200"', None, None)
    out = JsonFormatter().format(rec)
    assert "FAKEFAKE" not in out and "bot***" in out


def test_option_events_alert_and_a_broken_alert_never_breaks_trading():
    from app.options.paper import OptionsPaper
    o = OptionsPaper.__new__(OptionsPaper)
    seen = []
    o.on_event = lambda t, x: seen.append((t, x))
    o._emit("a", "b"); assert seen == [("a", "b")]
    o.on_event = lambda t, x: 1 / 0
    o._emit("a", "b")                       # must not raise
    o.on_event = None
    o._emit("a", "b")
