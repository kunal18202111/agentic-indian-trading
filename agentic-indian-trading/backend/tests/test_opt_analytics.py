from app.options.analytics import analyze, greeks, price, prob_above


def test_greeks_sane_and_put_call_parity():
    s, k, t, sig = 25000.0, 25000.0, 5 / 365, 0.14
    c, p = greeks("CE", s, k, t, sig), greeks("PE", s, k, t, sig)
    assert 0.45 < c["delta"] < 0.58 and -0.58 < p["delta"] < -0.42
    assert abs((c["delta"] - p["delta"]) - 1) < 1e-9
    assert c["theta_day"] < 0 and c["vega"] > 0 and c["gamma"] > 0
    lhs = price("CE", s, k, t, sig) - price("PE", s, k, t, sig)
    assert abs(lhs - (s - k * __import__("math").exp(-0.065 * t))) < 1e-6


def test_theta_matches_one_day_repricing():
    s, k, t, sig = 25000.0, 25100.0, 6 / 365, 0.15
    d = price("CE", s, k, t - 1 / 365, sig) - price("CE", s, k, t, sig)
    assert abs(d - greeks("CE", s, k, t, sig)["theta_day"]) < 0.15 * abs(d)


def test_buy_vs_sell_are_mirror_images():
    kw = dict(kind="CE", spot=25000.0, strike=25000.0, t=4 / 365, iv=0.14, entry=100.0, lot=65, lots=2, stop=75.0, target=150.0)
    b = analyze(side="BUY", **kw)
    s = analyze(side="SELL", **{**kw, "stop": 150.0, "target": 75.0})
    assert b["max_loss"] == 100 * 130 and s["max_loss"] is None
    assert b["position"]["delta"] > 0 > s["position"]["delta"]
    assert b["position"]["theta_day"] < 0 < s["position"]["theta_day"]
    assert abs(b["pop_pct"] + s["pop_pct"] - 100) < 0.2
    assert b["breakeven"] == s["breakeven"] == 25100.0
    zero = [r for r in b["scenarios"] if r["move_pct"] == 0][0]
    zs = [r for r in s["scenarios"] if r["move_pct"] == 0][0]
    assert abs(zero["now"] + zs["now"]) < 1                         # same contract, opposite sign
    assert b["margin"] == 13000 and s["margin"] > 100_000


def test_probability_monotonic_and_warnings():
    assert prob_above(24000, 25000, 0.02, 0.14) > prob_above(26000, 25000, 0.02, 0.14)
    a = analyze(kind="PE", side="BUY", spot=25000.0, strike=25000.0, t=0.5 / 365, iv=0.14, entry=40.0, lot=65, lots=1, stop=30.0, target=60.0, spread_half=0.5)
    assert any("within a day" in n for n in a["notes"])
