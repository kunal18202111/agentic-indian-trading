import json
from app.assistant import playbooks as PB
from app.assistant.agent import AssistantAgent


def fake_ctx():
    stance = lambda v: {"verdict": v, "passes": 8, "warns": 1, "fails": 0 if v == "GO" else 1,
                        "checks": [{"check": "Entry window", "status": "PASS" if v == "GO" else "FAIL", "why": "x"}]}
    research = lambda ix: {"price": 25850.0, "glob": {"summary": "Global backdrop BULLISH"}, "deep": {"tfs": [{"tf": "5m", "state": "BULL"}]},
                           "stances": {"bullish (long call)": stance("GO"), "bearish (long put)": stance("NO"), "range-bound": stance("NO")}}
    return {"desk": lambda: {"status": "ACTIVE", "market": {"bias": "BULLISH", "score": 3, "vix": 15.0, "vix_change_pct": 1.0},
                             "indices": {"NIFTY": {"price": 25850.0, "bias": "BULLISH", "score": 3, "rsi": 55.0, "gap_pct": 0.2}}},
            "research": research, "recs": lambda: {"index_calls": [{"action": "BUY", "headline": "BUY NIFTY 25850 CALL", "confidence": "HIGH"}], "stock_calls": [], "session": None},
            "status": lambda: {"open_positions": 0}, "equity_positions": lambda: [], "options": lambda: {"positions": [{"side": "BUY", "index": "NIFTY", "strike": 25850.0, "kind": "CE", "lots": 1, "unrealised": 500.0}], "packages": []},
            "pnl": lambda: {"total_today": 474.0, "equity_today": -67.0, "total_unrealised": 100.0, "options": {"today": 541.0, "realised_today": 441.0, "closed_today": 2}},
            "opt_cfg": lambda: {"capital_rs": 500000, "max_margin_pct": 80, "max_trades_per_day": 6, "daily_loss_rs": 7000, "max_loss_rs": 3500, "entry_after": "09:45", "entry_before": "14:00"},
            "opt_day": lambda: {"trades": 2, "pnl": 441.0}, "options_totals": lambda: {"margin_used": 100000.0},
            "trades_today": lambda: [{"label": "BUY NIFTY 25850CE", "net_pnl": 441.0, "why": "target"}]}


def test_matching_and_params():
    pbs = PB.load()
    assert PB.match("give me the morning briefing", pbs)["id"] == "morning_briefing"
    assert PB.match("is it a good time to buy BANKNIFTY put", pbs)["id"] == "pre_trade_check"
    assert PB.match("review my portfolio", pbs)["id"] == "portfolio_review"
    assert PB.match("why are we waiting?", pbs)["id"] == "why_wait"
    assert PB.match("how did we do today", pbs)["id"] == "end_of_day_review"
    assert PB.match("what is the weather", pbs) is None
    d = {"index": "NIFTY", "direction": "UP"}
    assert PB.extract_params("should I short banknifty", d) == {"index": "BANKNIFTY", "direction": "DOWN"}
    for text, want in (("sell BANKNIFTY put", "UP"), ("buy NIFTY put", "DOWN"), ("buy NIFTY call", "UP"), ("sell NIFTY call", "DOWN"), ("should I short RELIANCE", "DOWN"), ("go long", "UP")):
        assert PB.extract_params(text, d)["direction"] == want, text


def test_run_playbook_sections_and_speech():
    a = AssistantAgent(fake_ctx())
    r = a.handle("morning briefing please")
    assert r["playbook"] == "morning_briefing" and len(r["sections"]) == 6 and all(s["ok"] for s in r["sections"])
    assert "Market overview" in [s["title"] for s in r["sections"]] and r["speech"] and len(r["speech"]) <= 420
    pre = a.handle("should I buy NIFTY call")
    assert pre["params"]["direction"] == "UP" and "bullish" in pre["sections"][0]["lines"][0] and "GO" in pre["sections"][0]["lines"][0]


def test_failing_tool_does_not_hide_other_sections():
    ctx = fake_ctx(); ctx["pnl"] = lambda: (_ for _ in ()).throw(RuntimeError("down"))
    r = AssistantAgent(ctx).run_id("portfolio_review")
    assert [s["ok"] for s in r["sections"]] == [True, False, True]


def test_unknown_question_without_llm_returns_none_and_with_llm_answers():
    assert AssistantAgent(fake_ctx()).handle("what is the capital of france") is None

    class L:
        def complete(self, prompt, system="", max_tokens=300): return "NIFTY is bullish on the desk."
    r = AssistantAgent(fake_ctx(), L()).handle("what is the capital of france")
    assert r["source"] == "llm" and "bullish" in r["reply"]


def test_custom_playbook_files_load_and_bad_ones_are_rejected(tmp_path):
    (tmp_path / "ok.json").write_text(json.dumps({"id": "my_check", "title": "My check", "triggers": [r"\bmy check\b"], "steps": [{"tool": "risk_status"}]}))
    (tmp_path / "bad_tool.json").write_text(json.dumps({"id": "evil", "title": "x", "triggers": ["x"], "steps": [{"tool": "place_order"}]}))
    (tmp_path / "bad.json").write_text("{not json")
    ids = [p["id"] for p in PB.load(tmp_path)]
    assert "my_check" in ids and "evil" not in ids
    r = AssistantAgent(fake_ctx(), playbook_dir=tmp_path).handle("run my check")
    assert r["playbook"] == "my_check"
    assert PB.validate({"id": "Bad Id", "title": "t", "triggers": [], "steps": []}) is not None


def test_offtopic_questions_never_reach_the_llm():
    class L:
        called = False
        def complete(self, *a, **k): L.called = True; return "x"
    assert AssistantAgent(fake_ctx(), L()).handle("tell me a joke") is None and not L.called
    assert AssistantAgent(fake_ctx(), L()).handle("is the market risky today")["source"] == "llm" and L.called


def test_questions_route_to_playbooks_not_trades():
    from app.chat_intent import parse
    import re
    q = re.compile(r"\s*(is it|is this|is that|should i|can i|could i|would it|do you think|why|how|what if|am i)\b", re.I)
    for t in ("is it a good time to sell BANKNIFTY put", "should I buy NIFTY call", "can I short RELIANCE"):
        assert q.match(t) and PB.match(t, PB.load())["id"] == "pre_trade_check", t
    for t in ("sell BANKNIFTY put", "buy NIFTY call", "close options"):
        assert not q.match(t)
    assert parse("is it a good time to sell BANKNIFTY put")["intent"] == "options_trade"      # the parser alone WOULD trade; the chat route must pre-empt it


def _ctx2():
    c = fake_ctx()
    c["health"] = lambda: {"mode": "PAPER", "runner": True, "kill_switch": False, "last_cycle_age_s": 120, "data_source": "yahoo-live", "simulated_data": False,
                           "database": True, "audit_intact": True, "agents_in_error": []}
    c["golive"] = lambda: {"stage": "PAPER", "next": "LIVE_1SHARE", "qty_cap": 0, "can_promote": False,
                           "evidence": [{"name": "paper days", "ok": False, "detail": "3 of 40"}]}
    c["recs"] = lambda: {"index_calls": [], "session": None, "stock_calls": [{"symbol": "RELIANCE", "action": "BUY", "price": 1300, "stop": 1280, "target_1": 1320, "target_2": 1340, "setup_score": 7, "why": ["trend up"]}]}
    c["recent_closed"] = lambda: [{"label": "BUY NIFTY 25850CE", "when": "14 Dec 11:05", "net_pnl": -800.0, "why": "stop", "entry_reason": "bias"},
                                  {"label": "x", "when": "14 Dec 10:00", "net_pnl": -100.0, "why": "stop"}, {"label": "y", "when": "13 Dec", "net_pnl": 50.0, "why": "target"}]
    return c


def test_new_playbooks_and_health_flags():
    a = AssistantAgent(_ctx2())
    r = a.handle("is everything running ok?")
    assert r["playbook"] == "system_check" and r["sections"][0]["lines"][0] == "All systems normal."
    c = _ctx2(); c["health"] = lambda: {"mode": "PAPER", "runner": False, "database": True, "audit_intact": True, "last_cycle_age_s": 2000, "simulated_data": True}
    bad = AssistantAgent(c).handle("system health check")
    assert bad["sections"][0]["lines"][0].startswith("ATTENTION") and "runner is stopped" in bad["sections"][0]["lines"][0]
    g = a.handle("are we ready to go live?")
    assert g["playbook"] == "golive_readiness" and any("✗ paper days" in l for l in g["sections"][0]["lines"]) and "cannot promote" in g["sections"][0]["lines"][-1]
    s = a.handle("what is the price of reliance")
    assert s["playbook"] == "stock_view" and "BUY RELIANCE" in s["sections"][0]["lines"][0]
    assert "not on today's radar" in a.handle("how is zzzco doing")["sections"][0]["lines"][0]
    lt = a.handle("why did the last trade lose")
    assert lt["playbook"] == "last_trade" and "2 losing trades in a row" in " ".join(lt["sections"][0]["lines"])


def test_follow_up_reuses_previous_playbook():
    a = AssistantAgent(_ctx2())
    first = a.handle("is it a good time to buy NIFTY call")
    assert first["params"] == {"index": "NIFTY", "direction": "UP"}
    fu = a.handle("what about banknifty?")
    assert fu["playbook"] == "pre_trade_check" and fu["params"]["index"] == "BANKNIFTY" and fu["params"]["direction"] == "UP"
    fu2 = a.handle("and the put?")
    assert fu2["playbook"] == "pre_trade_check" and fu2["params"]["direction"] == "DOWN" and fu2["params"]["index"] == "BANKNIFTY"
    assert AssistantAgent(_ctx2()).handle("and banknifty?") is None        # nothing to follow up on


def test_llm_gets_conversation_history():
    seen = []
    class L:
        def complete(self, prompt, system="", max_tokens=0): seen.append(prompt); return "ok answer"
    a = AssistantAgent(_ctx2(), L())
    a.handle("tell me about the market mood"); a.handle("and the vix?")
    assert "Conversation so far" in seen[-1] and "tell me about the market mood" in seen[-1]
