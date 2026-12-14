from app.chat_intent import parse


def test_options_commands():
    assert parse("take a trade in options")["intent"] == "options_trade"
    r = parse("Buy BANK NIFTY put 52000")
    assert (r["index"], r["kind"], r["strike"]) == ("BANKNIFTY", "PE", 52000.0)
    r = parse("take a trade in options")
    assert r["kind"] is None and r["index"] == "NIFTY"
    assert parse("buy nifty call")["kind"] == "CE"


def test_equity_and_close():
    assert parse("buy 5 RELIANCE") == {"intent": "equity_buy", "symbol": "RELIANCE", "qty": 5}
    assert parse("buy TCS")["qty"] == 10
    assert parse("sell RELIANCE") == {"intent": "sell", "symbol": "RELIANCE"}
    assert parse("close options")["intent"] == "flatten_options"
    assert parse("show my positions")["intent"] == "status"


def test_refuses_dangerous_or_unknown():
    assert parse("go live with real money")["intent"] == "unsupported"
    assert parse("hit the kill switch")["intent"] == "unsupported"
    assert parse("what is the weather")["intent"] == "unknown"
    assert parse("")["intent"] == "unknown"


def test_option_sell_analyze_lots_and_close_by_index():
    r = parse("sell nifty call")
    assert (r["intent"], r["side"], r["kind"], r["index"]) == ("options_trade", "SELL", "CE", "NIFTY")
    r = parse("sell 2 lots banknifty put 52000")
    assert (r["side"], r["lots"], r["kind"], r["strike"], r["index"]) == ("SELL", 2, "PE", 52000.0, "BANKNIFTY")
    assert parse("analyze nifty put")["analyze_only"] is True and parse("buy nifty call")["analyze_only"] is False
    assert parse("close nifty options") == {"intent": "flatten_options", "index": "NIFTY"}
    assert parse("sell RELIANCE")["intent"] == "sell"


def test_chat_recommendation_intent():
    from app.chat_intent import parse
    for t in ("what should I buy today", "give me a recommendation", "any ideas?", "need advice on nifty"):
        assert parse(t)["intent"] == "recommend", t


def test_pause_intent():
    for t in ("pause trading", "stop trading", "halt everything", "pause", "stop new entries"):
        assert parse(t)["intent"] == "pause", t
    assert parse("kill")["intent"] == "unsupported"
