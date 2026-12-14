"""Global cues for the Indian open: US close (S&P 500, Nasdaq, Dow), Asia (Nikkei, Hang Seng, Shanghai), Europe (FTSE, DAX),
US 10-year yield, Brent crude, USD/INR, dollar index, gold. Free Yahoo data. India is an oil importer, so higher crude, a weaker rupee,
a stronger dollar and higher US yields are headwinds. This describes the backdrop; it does not predict the day."""
from __future__ import annotations

import threading
import time as _time
from typing import Any, Callable, Dict, List, Optional

TICKERS = [("S&P 500", "^GSPC", "us"), ("Nasdaq", "^IXIC", "us"), ("Dow", "^DJI", "us"),
           ("Nikkei 225", "^N225", "asia"), ("Hang Seng", "^HSI", "asia"), ("Shanghai", "000001.SS", "asia"),
           ("FTSE 100", "^FTSE", "eu"), ("DAX", "^GDAXI", "eu"),
           ("US 10Y yield", "^TNX", "yield"), ("Brent crude", "BZ=F", "oil"), ("USD/INR", "INR=X", "fx"),
           ("Dollar index", "DX-Y.NYB", "dxy"), ("Gold", "GC=F", "gold")]
_cache: Dict[str, Any] = {"at": 0.0, "val": None}
_lock = threading.Lock()


def _grp_avg(rows: List[Dict[str, Any]], grp: str) -> Optional[float]:
    v = [r["chg_pct"] for r in rows if r["group"] == grp and r.get("chg_pct") is not None]
    return sum(v) / len(v) if v else None


def score(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    pts, why = 0, []

    def add(p: int, text: str) -> None:
        nonlocal pts
        pts += p
        why.append(f"{p:+d}  {text}")

    for grp, label, w in (("us", "US markets (last session)", 2), ("asia", "Asian markets", 1), ("eu", "European markets", 1)):
        a = _grp_avg(rows, grp)
        if a is None:
            continue
        if a >= 1.0: add(w * 2 if w == 1 else 3, f"{label} {a:+.2f}% (strong)")
        elif a >= 0.4: add(w, f"{label} {a:+.2f}%")
        elif a <= -1.0: add(-(w * 2 if w == 1 else 3), f"{label} {a:+.2f}% (weak)")
        elif a <= -0.4: add(-w, f"{label} {a:+.2f}%")
    by = {r["name"]: r for r in rows if r.get("chg_pct") is not None}
    if "Brent crude" in by:
        c = by["Brent crude"]["chg_pct"]
        if c >= 1.5: add(-1, f"Brent crude {c:+.2f}%: India imports oil, a headwind")
        elif c <= -1.5: add(1, f"Brent crude {c:+.2f}%: cheaper oil helps India")
    if "USD/INR" in by:
        c = by["USD/INR"]["chg_pct"]
        if c >= 0.3: add(-1, f"rupee weaker (USD/INR {c:+.2f}%): foreign outflow pressure")
        elif c <= -0.3: add(1, f"rupee firmer (USD/INR {c:+.2f}%)")
    if "Dollar index" in by and by["Dollar index"]["chg_pct"] >= 0.4:
        add(-1, f"dollar index {by['Dollar index']['chg_pct']:+.2f}%: strong dollar draws money out of emerging markets")
    if "US 10Y yield" in by:
        c = by["US 10Y yield"]["chg_pct"]
        if c >= 2.0: add(-1, f"US 10Y yield up {c:+.1f}%: tighter global liquidity")
        elif c <= -2.0: add(1, f"US 10Y yield down {c:+.1f}%")
    bias = "BULLISH" if pts >= 2 else "BEARISH" if pts <= -2 else "NEUTRAL"
    return {"score": pts, "bias": bias, "strong": abs(pts) >= 4, "reasons": why}


def fetch(history: Optional[Callable[[str], Any]] = None) -> Dict[str, Any]:
    """Latest change vs previous close for every ticker. `history(ticker)` returns a Close series (injectable for tests)."""
    if history is None:
        import yfinance as yf

        def history(t: str):                                            # type: ignore[misc]
            return yf.Ticker(t).history(period="7d")["Close"].dropna()
    rows: List[Dict[str, Any]] = []
    for name, tk, grp in TICKERS:
        try:
            h = history(tk)
            last, prev = float(h.iloc[-1]), float(h.iloc[-2])
            rows.append({"name": name, "ticker": tk, "group": grp, "last": round(last, 2), "chg_pct": round((last / prev - 1) * 100, 2), "as_of": str(h.index[-1])[:10]})
        except Exception as e:
            rows.append({"name": name, "ticker": tk, "group": grp, "last": None, "chg_pct": None, "error": f"{type(e).__name__}"})
    ok = [r for r in rows if r["chg_pct"] is not None]
    out = {"rows": rows, "ok_count": len(ok), **score(ok)}
    out["summary"] = f"Global backdrop {out['bias']} (score {out['score']:+d}, {len(ok)}/{len(rows)} feeds). " + "; ".join(r.split("  ", 1)[1] for r in out["reasons"][:4])
    return out


def get(ttl: float = 600.0, history: Optional[Callable[[str], Any]] = None) -> Dict[str, Any]:
    with _lock:
        if _cache["val"] is not None and _time.time() - _cache["at"] < ttl and history is None:
            return _cache["val"]
    v = fetch(history)
    if history is None and v["ok_count"] >= 5:
        with _lock:
            _cache.update(at=_time.time(), val=v)
    elif history is None and _cache["val"] is not None:
        return _cache["val"]                                           # keep the last good one when the fetch mostly failed
    return v
