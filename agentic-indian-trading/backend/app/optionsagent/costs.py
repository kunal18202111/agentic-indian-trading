"""Option transaction costs (NSE F&O options, per order). Rates are PARAMETERS, not facts: the STT rate on option sales in particular
was reported as 0.15% of premium from 1 Apr 2026 - VERIFY against the current Finance Act and your Groww contract note, then set it.
Every number here defaults to the conservative (higher) side. Slippage is NOT in here: it comes from the real bid/ask spread."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class OptionCosts:
    brokerage_per_order: float = 20.0          # Groww flat fee per executed F&O order (verify)
    stt_sell_pct: float = 0.15                 # % of premium on SELL (UNVERIFIED: reported 0.15% from 1 Apr 2026)
    exch_txn_pct: float = 0.0350               # NSE options transaction charge, % of premium (verify)
    sebi_per_crore: float = 10.0
    stamp_buy_pct: float = 0.003               # on BUY premium
    gst_pct: float = 18.0                      # on brokerage + exchange + SEBI

    def order(self, side: str, qty: int, price: float) -> float:
        v = qty * price
        exch = v * self.exch_txn_pct / 100
        sebi = v * self.sebi_per_crore / 1e7
        stt = v * self.stt_sell_pct / 100 if side.upper() == "SELL" else 0.0
        stamp = v * self.stamp_buy_pct / 100 if side.upper() == "BUY" else 0.0
        gst = self.gst_pct / 100 * (self.brokerage_per_order + exch + sebi)
        return round(self.brokerage_per_order + exch + sebi + stt + stamp + gst, 4)

    def scaled(self, k: float) -> "OptionCosts":
        """Stress: k x every percentage/flat charge (the validation gate runs at 1.5x)."""
        return OptionCosts(self.brokerage_per_order * k, self.stt_sell_pct * k, self.exch_txn_pct * k, self.sebi_per_crore * k,
                           self.stamp_buy_pct * k, self.gst_pct)
