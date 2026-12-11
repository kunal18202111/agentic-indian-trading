"""Backtest + validate the three strategies on real NSE 5-minute data (broker feed).

  python scripts/backtest.py                       default watchlist, all strategies
  python scripts/backtest.py --symbols TCS INFY --strategy orb
  python scripts/backtest.py --store               save validation results (needed before LIVE_AUTONOMOUS)

Results are research evidence, not a promise: the universe is today's liquid names (survivorship bias) and the
history covers one market regime."""
import argparse, json, sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))

from app.backtesting.validation import store_validation, validate
from app.config import Settings
from app.database.audit import AuditLog
from app.database.config_service import ConfigService
from app.database.session import Database
from app.market_data.factory import make_md
from app.strategies.library import default_strategies


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", nargs="*")
    ap.add_argument("--strategy", choices=list(default_strategies()) + ["all"], default="all")
    ap.add_argument("--days", type=int, default=59)
    ap.add_argument("--store", action="store_true")
    ap.add_argument("--json", help="write full results to this file")
    a = ap.parse_args()

    s = Settings()
    db = Database(s.database_url); db.create_all()
    cfg = ConfigService(db, AuditLog(db)).config
    symbols = a.symbols or cfg.watchlist
    md = make_md()
    frames, skipped = {}, []
    for sym in symbols:
        try:
            frames[sym] = md.candles(sym, "5m", a.days)
        except Exception as e:
            skipped.append(f"{sym} ({str(e)[:40]})")
    try:
        idx = md.index_candles("NIFTY 50", "5m", a.days)
    except Exception:
        idx = None
    print(f"{len(frames)} symbols loaded, skipped: {skipped or 'none'}; index data: {'yes' if idx is not None else 'NO'}")
    days = sorted({d for f in frames.values() for d in f.index.date})
    print(f"period {days[0]} .. {days[-1]} ({len(days)} trading days); capital Rs {cfg.capital:,.0f}; "
          f"risk {cfg.risk_per_trade_pct}%/trade; min R:R after costs {cfg.min_risk_reward}\n")

    results = []
    for name, strat in default_strategies().items():
        if a.strategy not in ("all", name):
            continue
        rep = validate(strat, frames, idx, cfg)
        results.append(rep)
        m, st = rep["overall"], rep["stress_2x_slippage"]
        print(f"== {name} ==  {'PASSED' if rep['passed'] else 'REJECTED'}")
        print(f"  trades {m['trades']}  net Rs {m['net_pnl']}  return {m['return_pct']}%  win {m['win_rate']}%  PF {m['profit_factor']}  "
              f"expectancy Rs {m['expectancy']}  Sharpe {m['sharpe']}  Sortino {m['sortino']}  maxDD {m['max_drawdown_pct']}%  costs Rs {m['charges']}")
        print(f"  windows: " + " | ".join(f"{w['from']}..{w['to']}: {w['trades']}t net {w['net_pnl']}" for w in rep["windows"]))
        print(f"  random baseline net {rep['random_baseline_net_mean']} (range {rep['random_baseline_net_range']}); "
              f"2x slippage net {st['net_pnl']}; NIFTY buy&hold {rep['benchmark_buy_and_hold_pct']}%")
        for k, v in rep["checks"].items():
            print(f"    [{'x' if v else ' '}] {k}")
        print()
        if a.store:
            store_validation(db, rep)
    if a.json:
        pathlib.Path(a.json).write_text(json.dumps(results, indent=2, default=str))


if __name__ == "__main__":
    main()
