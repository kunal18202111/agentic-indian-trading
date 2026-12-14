import json
from app.llm_data.fewshot import FewShotBank
from app.llm_data.regex_eval import check_extraction, check_review, score_extraction, score_reviews, strip_wrappers
from app.llm_data.dataset import split

TYPES = ["RESULTS", "FRAUD", "BOARD_MEETING"]
SRC = "SEBI has passed an interim order restraining the company and its promoters."


def good():
    return json.dumps([{"event_type": "FRAUD", "direction": "DOWN", "severity": 3, "confidence": 0.9,
                        "evidence_quote": "SEBI has passed an interim order restraining the company"}])


def test_valid_extraction_passes_every_regex_check():
    c = check_extraction(good(), SRC, TYPES)
    assert c["format_ok"] and c["types"] == ["FRAUD"] and c["max_severity"] == 3


def test_fabricated_quote_unknown_type_and_bad_ranges_fail():
    bad = json.dumps([{"event_type": "MOON", "direction": "UP", "severity": 7, "confidence": 4, "evidence_quote": "company will triple"}])
    c = check_extraction(bad, SRC, TYPES)["checks"]
    assert not c["types_allowed"] and not c["severity_ok"] and not c["confidence_ok"] and not c["quote_verbatim"]


def test_think_tags_and_code_fences_are_stripped():
    assert strip_wrappers("<think>hmm</think>```json\n[1]\n```") == "[1]"
    assert check_extraction("<think>x</think>" + good(), SRC, TYPES)["format_ok"]


def test_empty_array_is_valid_for_noise():
    assert check_extraction("[]", "Routine intimation.", TYPES)["format_ok"]


def test_review_format_and_hindsight_agreement():
    ok = json.dumps({"verdict": "REJECT", "confidence": 80, "size_multiplier": 1.0, "reasons_for": [], "reasons_against": ["x"], "risk_flags": [], "summary": "Weak breadth."})
    assert check_review(ok)["format_ok"] and check_review('{"verdict": "MAYBE"}')["verdict"] is None
    s = score_reviews([{"hindsight": "REJECT"}, {"hindsight": "APPROVE"}], [ok, ok])
    assert s["hindsight_agreement"] == 0.5 and s["format_valid_rate"] == 1.0


def test_score_extraction_recall_and_false_veto():
    rows = [{"id": "a", "text": SRC, "expected_types": ["FRAUD"], "expected_action": "VETO"},
            {"id": "b", "text": "Routine intimation.", "expected_types": [], "expected_action": "NONE"}]
    s = score_extraction(rows, [good(), "[]"], TYPES)
    assert s["veto_recall"] == 1.0 and s["false_veto_rate"] == 0.0 and s["format_valid_rate"] == 1.0


def test_fewshot_retrieves_similar_labelled_examples_only():
    bank = FewShotBank([{"text": "SEBI interim order restraining promoters", "expected_types": ["FRAUD"], "expected_action": "VETO"},
                        {"text": "Board meeting to approve quarterly results", "expected_types": ["RESULTS"], "expected_action": "VETO"}], k=1)
    b = bank.block("SEBI order against the company and promoters")
    assert "FRAUD" in b and "Board meeting" not in b
    assert bank.block("zzz qqq") == ""


def test_split_is_chronological_not_random():
    tr, te = split([{"i": i} for i in range(10)], 0.3)
    assert [r["i"] for r in te] == [7, 8, 9] and len(tr) == 7


def test_event_guard_is_wired_and_flags_a_severe_headline_through_the_graph(tmp_path):
    """Regression: sys.event_guard used to be read by the news node but never created, so Step-5 vetoes were dormant."""
    from app.config import Settings
    from app.trading.system import TradingSystem
    import inspect
    assert "_wire_event_guard" in inspect.getsource(TradingSystem)
    from app.intel.extract import AnnouncementExtractor, EventGuard
    from datetime import date
    g, ex = EventGuard(), AnnouncementExtractor(None)
    g.add(ex.extract("ABC", "SEBI has passed an interim order restraining the company and its promoters from accessing the securities market pending investigation.", 1, date.today()), date.today())
    out = g.overlay({"ABC": {"ok": True, "risk": "NONE", "sentiment": 0}}, date.today())
    assert out["ABC"]["risk"] == "HIGH"


def test_price_pages_and_listicles_are_filtered_but_real_news_is_not():
    from app.intel.extract import is_noise_title as n
    for t in ["ICICI Bank Share Price, ICICI Bank Stock Price, ICICI Bank Ltd. Stock Quote - scanx.trade",
              "SBIN Share Price Today - State Bank of India on NSE/BSE", "Stocks to watch: Sun Pharma, BHEL, NTPC Green Energy",
              "Ambuja Cements Ltd. Share Price Today - Stock Price Live"]:
        assert n(t), t
    for t in ["SEBI bars promoter of XYZ in fraud case", "Biocon revises preferential issue price to Rs 376.41 per share",
              "Resignation of the Statutory Auditor of the Company", "TCS Q2 results: net profit rises 8%"]:
        assert not n(t), t
