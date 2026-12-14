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
