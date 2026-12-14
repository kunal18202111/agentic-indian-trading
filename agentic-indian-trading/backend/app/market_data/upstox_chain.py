"""REAL option chain from Upstox's free market-data API (Analytics token, read-only): per-strike LTP, bid/ask, volume, open interest,
previous-day OI, IV and greeks, plus PCR. This replaces the Black-Scholes model chain whenever the token works.
Endpoints (documented): GET /v2/option/contract?instrument_key=...            -> contracts incl. expiry dates
                        GET /v2/option/chain?instrument_key=...&expiry_date=  -> strike-wise call_options / put_options
Parsing is defensive because the exact payload can change: any strike that does not parse is skipped, and an empty/odd response
sets last_error instead of raising. Never places orders (read-only token)."""
from __future__ import annotations

import threading
import time as _time
from datetime import date, datetime
from typing import Any, Callable, Dict, List, Optional

from .upstox_live import BASE, HttpGet, _default_get

INDEX_KEY = {"NIFTY": "NSE_INDEX|Nifty 50", "BANKNIFTY": "NSE_INDEX|Nifty Bank"}


def _f(x: Any) -> Optional[float]:
    try:
        v = float(x)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def _side(o: Any) -> Dict[str, Any]:
    o = o if isinstance(o, dict) else {}
    md, gk = o.get("market_data") or {}, o.get("option_greeks") or {}
    return {"ltp": _f(md.get("ltp")), "bid": _f(md.get("bid_price")), "ask": _f(md.get("ask_price")), "bid_qty": _f(md.get("bid_qty")),
            "ask_qty": _f(md.get("ask_qty")), "volume": _f(md.get("volume")), "oi": _f(md.get("oi")), "prev_oi": _f(md.get("prev_oi")),
            "close": _f(md.get("close_price")), "iv": _f(gk.get("iv")), "delta": _f(gk.get("delta")), "gamma": _f(gk.get("gamma")),
            "theta": _f(gk.get("theta")), "vega": _f(gk.get("vega")), "pop": _f(gk.get("pop"))}


def normalize(payload: Any) -> Optional[Dict[str, Any]]:
    """Raw /v2/option/chain JSON -> {spot, pcr, rows:[{strike, ce:{...}, pe:{...}}]} (sorted by strike) or None if unusable."""
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list) or not data:
        return None
    rows, spot, pcr = [], None, None
    for it in data:
        if not isinstance(it, dict):
            continue
        k = _f(it.get("strike_price"))
        if k is None:
            continue
        spot = _f(it.get("underlying_spot_price")) or spot
        pcr = _f(it.get("pcr")) if _f(it.get("pcr")) is not None else pcr
        rows.append({"strike": k, "ce": _side(it.get("call_options")), "pe": _side(it.get("put_options"))})
    if not rows or spot is None:
        return None
    rows.sort(key=lambda r: r["strike"])
    return {"spot": spot, "pcr_api": pcr, "rows": rows}


def max_pain(rows: List[Dict[str, Any]]) -> Optional[float]:
    """Strike at which option BUYERS in total lose the most (sellers pay the least) at expiry, from open interest."""
    best, best_k = None, None
    for cand in rows:
        k0 = cand["strike"]
        pain = 0.0
        for r in rows:
            pain += (r["ce"]["oi"] or 0) * max(0.0, k0 - r["strike"]) + (r["pe"]["oi"] or 0) * max(0.0, r["strike"] - k0)
        if best is None or pain < best:
            best, best_k = pain, k0
    return best_k if any((r["ce"]["oi"] or 0) + (r["pe"]["oi"] or 0) for r in rows) else None


def summarize(norm: Dict[str, Any]) -> Dict[str, Any]:
    rows = norm["rows"]
    ce_oi = sum(r["ce"]["oi"] or 0 for r in rows); pe_oi = sum(r["pe"]["oi"] or 0 for r in rows)
    ce_ch = sum((r["ce"]["oi"] or 0) - (r["ce"]["prev_oi"] or 0) for r in rows); pe_ch = sum((r["pe"]["oi"] or 0) - (r["pe"]["prev_oi"] or 0) for r in rows)
    top_ce = max(rows, key=lambda r: r["ce"]["oi"] or 0); top_pe = max(rows, key=lambda r: r["pe"]["oi"] or 0)
    return {"pcr": round(pe_oi / ce_oi, 3) if ce_oi else norm.get("pcr_api"), "total_ce_oi": ce_oi, "total_pe_oi": pe_oi,
            "ce_oi_change": ce_ch, "pe_oi_change": pe_ch, "max_pain": max_pain(rows),
            "resistance": top_ce["strike"] if (top_ce["ce"]["oi"] or 0) else None, "support": top_pe["strike"] if (top_pe["pe"]["oi"] or 0) else None}


class UpstoxChain:
    """Cached fetcher. `get(index, expiry)` returns the normalized chain or None (see last_error)."""

    def __init__(self, token: str, base_url: str = BASE, http_get: Optional[HttpGet] = None, clock: Callable[[], float] = _time.time, ttl: float = 4.0):
        self._tok, self._base, self._get, self._clock, self.ttl = token, base_url.rstrip("/"), http_get or _default_get, clock, ttl
        self._cache: Dict[Any, Any] = {}
        self._lock = threading.Lock()
        self.last_error: Optional[str] = None
        self.last_ok: Optional[float] = None

    @property
    def available(self) -> bool:
        return bool(self._tok)

    def _call(self, path: str, params: Dict[str, str]) -> Any:
        return self._get(self._base + path, {"Authorization": f"Bearer {self._tok}", "Accept": "application/json"}, params)

    def expiries(self, index: str) -> List[date]:
        key = ("exp", index)
        with self._lock:
            hit = self._cache.get(key)
            if hit and self._clock() - hit[0] < 6 * 3600:
                return hit[1]
        out: List[date] = []
        try:
            js = self._call("/v2/option/contract", {"instrument_key": INDEX_KEY[index]})
            for c in (js.get("data") or []):
                e = c.get("expiry") if isinstance(c, dict) else None
                if e:
                    d = datetime.fromisoformat(str(e)[:10]).date()
                    if d not in out:
                        out.append(d)
            out.sort()
            self.last_error = None if out else "Upstox returned no option contracts"
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {str(e)[:160]}"
        if out:
            with self._lock:
                self._cache[key] = (self._clock(), out)
        return out

    def get(self, index: str, expiry: date) -> Optional[Dict[str, Any]]:
        if not self.available or index not in INDEX_KEY:
            return None
        key = (index, expiry)
        with self._lock:
            hit = self._cache.get(key)
            if hit and self._clock() - hit[0] < self.ttl:
                return hit[1]
        try:
            js = self._call("/v2/option/chain", {"instrument_key": INDEX_KEY[index], "expiry_date": expiry.isoformat()})
            norm = normalize(js)
            if norm is None:
                self.last_error = "Upstox returned an empty option chain (market closed, no F&O access, or a wrong expiry)"
                return None
            norm["summary"] = summarize(norm)
            norm["fetched_at"] = self._clock()
            self.last_error, self.last_ok = None, self._clock()
            with self._lock:
                self._cache[key] = (self._clock(), norm)
            return norm
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {str(e)[:160]}"
            return None
