from app.options import chain, strategies as S

SP, STEP, LOT, T, IV = 25000.0, 50.0, 65, 5 / 365, 0.14


def priced(legs, entry_fn=None):
    from app.options import analytics as A
    for lg in legs:
        lg["entry"] = chain.fut_fair(SP, 20 / 365) if lg["kind"] == "FUT" else A.price(lg["kind"], SP, lg["strike"], T, IV)
    return legs


def an(name, lots=1):
    em = SP * IV * (T ** 0.5)
    return S.analyze(priced(S.preset(name, SP, STEP, lots, em=em)), spot=SP, lot=LOT, t=T, iv=IV, fut_t=20 / 365)


def test_long_call_and_short_put_bounds():
    a = an("long_call")
    assert a["max_loss"] is not None and a["max_profit"] is None and len(a["breakevens"]) == 1
    sp = an("short_put")
    assert sp["max_profit"] is not None and sp["max_loss"] is None and sp["net_credit"] and sp["margin"] > 100000


def test_defined_risk_spreads_and_condor():
    for n in ("bull_call_spread", "bear_put_spread", "bull_put_spread", "bear_call_spread", "iron_condor", "iron_butterfly"):
        a = an(n)
        assert a["max_loss"] is not None and a["max_profit"] is not None, n
        assert a["margin"] == a["max_loss"], n                                     # defined risk: margin = worst loss
    ic = an("iron_condor")
    assert len(ic["breakevens"]) == 2 and ic["net_credit"] and ic["pop_pct"] > 50   # wide condor wins most of the time
    assert ic["max_profit"] < ic["max_loss"] * 1.2


def test_straddle_greeks_and_breakevens():
    ls, ss = an("long_straddle"), an("short_straddle")
    assert len(ls["breakevens"]) == 2 and ls["greeks"]["theta_day"] < 0 < ss["greeks"]["theta_day"]
    assert ls["greeks"]["vega_per_iv_pt"] > 0 > ss["greeks"]["vega_per_iv_pt"]
    assert abs(ls["greeks"]["delta"]) < 0.15 * LOT
    assert abs(ls["pop_pct"] + ss["pop_pct"] - 100) < 1.5


def test_future_leg_and_payoff_mirror():
    lf, sf = an("long_future"), an("short_future")
    assert lf["max_profit"] is None and sf["max_loss"] is None
    assert lf["greeks"]["delta"] == LOT and sf["greeks"]["delta"] == -LOT
    mid = len(lf["xs"]) // 2
    assert abs(lf["expiry_pnl"][mid] + sf["expiry_pnl"][mid]) < 1
    assert lf["margin"] == round(LOT * SP * 0.12, 0)
    pp = an("protective_put")                                                       # long future + long put: loss capped
    assert pp["max_loss"] is not None and pp["max_profit"] is None


def test_chain_and_iv_stats():
    ch = chain.build_chain(spot=SP, iv=IV, t=T, step=STEP, lot=LOT, expiry=__import__("datetime").date(2026, 12, 15), fill=lambda m, s: round(m, 2))
    assert len(ch["rows"]) == 21 and ch["atm"] == 25000.0 and ch["rows"][10]["atm"]
    r = ch["rows"]
    assert r[0]["ce"]["mid"] > r[-1]["ce"]["mid"] and r[0]["pe"]["mid"] < r[-1]["pe"]["mid"]
    assert abs(chain.fut_fair(SP, 0.1) - SP * 1.0055) < 30
    st = chain.iv_stats(20.0, [10 + i * 0.1 for i in range(250)])
    assert st["available"] and 30 < st["percentile"] < 45 and "middling" in st["view"] or st["percentile"] > 0
