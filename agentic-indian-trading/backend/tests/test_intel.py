import json
from datetime import date
from app.intel.extract import AnnouncementExtractor, RunLog, EventGuard, Action, decide_action

T1 = "SEBI has passed an interim order restraining the company. Also board meeting to consider unaudited financial results."

def llm(items):
    return lambda p: json.dumps(items)

def test_rules_only_when_no_llm():
    it = AnnouncementExtractor().extract("abc", "Board meeting to consider quarterly results", tier=1)
    assert it and all(i.symbol == "ABC" for i in it) and {i.event_type.value for i in it} >= {"RESULTS"}

def test_llm_event_needs_verbatim_evidence():
    good = {"event_type": "FRAUD", "direction": "DOWN", "severity": 3, "confidence": 0.9, "evidence_quote": "interim order restraining the company"}
    bad = {"event_type": "MERGER", "direction": "UP", "severity": 3, "confidence": 0.9, "evidence_quote": "merger with a big competitor was agreed"}
    it = AnnouncementExtractor(llm([good, bad])).extract("ABC", T1, tier=1)
    types = {i.event_type.value for i in it}
    assert "FRAUD" in types and "MERGER" not in types
    assert next(i for i in it if i.event_type.value == "FRAUD").action == Action.VETO

def test_llm_cannot_lower_or_remove_rule_findings():
    low = {"event_type": "RESULTS", "direction": "NEUTRAL", "severity": 0, "confidence": 0.99, "evidence_quote": "unaudited financial results"}
    it = AnnouncementExtractor(llm([low])).extract("ABC", T1, tier=1)
    r = next(i for i in it if i.event_type.value == "RESULTS")
    assert r.severity >= 2 and r.action == Action.VETO
    assert not AnnouncementExtractor(llm([])).extract("ABC", T1, tier=1) == []

def test_garbage_llm_output_falls_back_to_rules():
    for bad in ["not json", "[1,2,3]", '[{"event_type":"NOPE"}]', ""]:
        it = AnnouncementExtractor(lambda p, b=bad: b).extract("ABC", T1, tier=1)
        assert any(i.event_type.value == "RESULTS" for i in it)
    def boom(p): raise TimeoutError("x")
    assert AnnouncementExtractor(boom).extract("ABC", T1, tier=1)

def test_tier3_llm_only_cannot_veto():
    ev = {"event_type": "FRAUD", "direction": "DOWN", "severity": 3, "confidence": 1.0, "evidence_quote": "a ban on the promoter"}
    it = AnnouncementExtractor(llm([ev])).extract("HIJ", "rumour of a ban on the promoter circulating", tier=3)
    assert it and all(i.action != Action.VETO for i in it)
    assert decide_action(3, 0.9, 3, False) == Action.FLAG and decide_action(3, 0.9, 2, False) == Action.FLAG
    assert decide_action(3, 0.9, 1, False) == Action.VETO and decide_action(3, 0.5, 1, True) == Action.FLAG

def test_log_is_hash_chained_and_tamper_evident(tmp_path):
    lg = RunLog(tmp_path / "r.jsonl"); ex = AnnouncementExtractor(None, lg)
    ex.extract("A", "board meeting", 1); ex.extract("B", "dividend declared", 1)
    assert lg.verify()
    s = (tmp_path / "r.jsonl").read_text().replace("dividend", "dividenD")
    (tmp_path / "r.jsonl").write_text(s)
    assert not lg.verify()

def test_guard_only_raises_risk_and_expires():
    g = EventGuard(veto_days=2)
    g.add(AnnouncementExtractor().extract("ABC", T1, tier=1), date(2026, 12, 10))
    news = {"ABC": {"ok": True, "risk": "NONE", "sentiment": 1}, "XYZ": {"ok": True, "risk": "HIGH", "sentiment": 0}}
    o = g.overlay(news, date(2026, 12, 11))
    assert o["ABC"]["risk"] == "HIGH" and o["XYZ"]["risk"] == "HIGH"
    assert g.overlay(news, date(2026, 12, 20))["ABC"]["risk"] == "NONE"
    g2 = EventGuard(); g2.add(AnnouncementExtractor().extract("XYZ", "dividend", tier=1), date(2026, 12, 11))
    assert g2.overlay({"XYZ": {"risk": "HIGH"}}, date(2026, 12, 11))["XYZ"]["risk"] == "HIGH"       # a flag never lowers a HIGH

def test_gpt_oss_provider_never_raises_and_cools_down():
    from app.agents.llm import OpenAICompatLLM, make_llm, NullLLM
    from app.intel.extract import make_complete_oss
    calls = []
    def ok(url, payload, timeout):
        calls.append(payload); return {"choices": [{"message": {"content": " hi "}}]}
    l = OpenAICompatLLM("http://x/v1", "gpt-oss:20b", post=ok)
    assert l.complete("p") == "hi" and calls[0]["model"] == "gpt-oss:20b" and calls[0]["reasoning_effort"] == "low" and calls[0]["temperature"] == 0
    t = {"n": 0.0}
    def bad(url, payload, timeout): raise TimeoutError("loading")
    b = OpenAICompatLLM("http://x/v1", "m", post=bad, clock=lambda: t["n"], cooldown_s=60)
    assert b.complete("p") is None and b.last_error
    b._post = ok; assert b.complete("p") is None                   # quiet during cool-down
    t["n"] = 61; assert b.complete("p") == "hi"
    assert isinstance(make_llm(None, "m"), NullLLM) and isinstance(make_llm(None, "m", "openai_compat"), OpenAICompatLLM)
    try:
        make_complete_oss(OpenAICompatLLM("http://x/v1", "m", post=bad))("p"); assert False
    except RuntimeError:
        pass
    it = AnnouncementExtractor(make_complete_oss(OpenAICompatLLM("http://x/v1", "m", post=bad))).extract("ABC", T1, tier=1)
    assert any(i.event_type.value == "RESULTS" for i in it)         # server down -> rules only


def test_reasoning_effort_only_sent_to_gpt_oss():
    from app.agents.llm import OpenAICompatLLM
    seen = []
    def post(url, payload, timeout): seen.append(payload); return {"choices": [{"message": {"content": "x"}}]}
    OpenAICompatLLM("http://x/v1", "mistral:7b-instruct-q4_0", post=post).complete("p")
    OpenAICompatLLM("http://x/v1", "gpt-oss:20b", post=post).complete("p")
    assert "reasoning_effort" not in seen[0] and seen[1]["reasoning_effort"] == "low"
