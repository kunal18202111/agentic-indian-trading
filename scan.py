"""Scanner. Usage:
  python scan.py                      scan watchlist with live data + news
  python scan.py --symbols TCS INFY   specific stocks
  python scan.py --demo --no-news     test without internet (fake data)
  python scan.py --telegram           also send BUY alerts to Telegram
"""
import argparse
import json
import os
import urllib.parse
import urllib.request

import pandas as pd

import config
import data
import indicators
import news
import signals


def send_telegram(text: str):
    tok, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not tok or not chat:
        print("Telegram env vars missing (TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID)")
        return
    body = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
    urllib.request.urlopen(
        f"https://api.telegram.org/bot{tok}/sendMessage", body, timeout=10)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", nargs="*", default=config.WATCHLIST)
    ap.add_argument("--capital", type=float, default=config.CAPITAL)
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--no-news", action="store_true")
    ap.add_argument("--telegram", action="store_true")
    a = ap.parse_args()

    rows, alerts = [], []
    for sym in a.symbols:
        try:
            df = data.demo(sym) if a.demo else data.fetch(sym)
            d = indicators.add_all(df)
            n_score, why, _ = (0, "", []) if a.no_news else news.sentiment(sym)
            r = signals.analyze(d, n_score, a.capital)
        except Exception as e:
            print(f"{sym}: skipped ({e})")
            continue
        p = r["plan"] or {}
        rows.append({
            "symbol": sym, "action": r["action"], "price": r["close"],
            "trend": r["trend"], "rsi": r["rsi"], "tech": r["tech"],
            "news": r["news"], "total": r["total"],
            "sl": p.get("sl"), "t1": p.get("t1"), "t2": p.get("t2"),
            "qty": p.get("qty"), "risk_inr": p.get("risk_inr"),
        })
        if r["action"] == "BUY":
            alerts.append(
                f"BUY {sym} @ {p['entry']}  SL {p['sl']}  T1 {p['t1']}  "
                f"T2 {p['t2']}  Qty {p['qty']}  (score {r['total']:.0f}; {why})")

    if not rows:
        print("No results.")
        return
    out = pd.DataFrame(rows).sort_values("total", ascending=False)
    pd.set_option("display.width", 200)
    print(out.to_string(index=False))
    out.to_csv("last_scan.csv", index=False)
    print("\nSaved last_scan.csv. Not financial advice. Paper trade first.")
    if alerts:
        print("\nALERTS:\n" + "\n".join(alerts))
        if a.telegram:
            send_telegram("\n".join(alerts))


if __name__ == "__main__":
    main()
