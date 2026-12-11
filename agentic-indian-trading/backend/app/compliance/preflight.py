"""Compliance preflight. A local Python program is NOT automatically permitted to send automated orders.
Items that only the account owner can know (broker approval, static IP registration, exchange algo registration/
tagging) are recorded as ATTESTATIONS by the owner, expire after 30 days, and are re-checked where code can check.
Until every item is verified, live order placement stays disabled. This module does not decide what SEBI/NSE/Zerodha
require today: the checklist text below must be reviewed against their current circulars."""
from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional

from ..config import TradingConfig, MAX_ORDERS_PER_MIN_CEILING
from ..database.audit import AuditLog
from ..database.models import Setting
from ..database.session import Database

ATTESTATION_TTL = timedelta(days=30)

ATTESTATIONS: Dict[str, str] = {
    "zerodha_api_access": "I have an active API app/subscription on MY OWN Groww account (or Zerodha if that is the connected "
                          "broker), and I use only the broker's official API and login.",
    "static_ip_registered": "My order-placing IP address is registered with my broker for API orders, as the broker's current "
                            "rules require. Enter that IP as the note.",
    "algo_requirements": "I have checked my broker's and the exchange's CURRENT requirements for client-developed "
                         "algos (registration / algo-ID tagging / order-rate thresholds) and this setup satisfies them.",
    "hosting_ack": "Live orders come ONLY from my Mumbai VPS with the registered static IP, never from my Mac or home connection; "
                   "I accept that VPS downtime can leave positions unmanaged and I have the watchdog and flatten script set up.",
    "personal_use": "This system trades only my own account, and I will not provide signals or run it for anyone else.",
}


@dataclass
class Check:
    name: str
    ok: bool
    detail: str


class ComplianceService:
    KEY = "compliance"

    def __init__(self, db: Database, audit: AuditLog, get_cfg: Callable[[], TradingConfig],
                 public_ip: Callable[[], Optional[str]] = lambda: None, host_probe: Optional[Callable[[], dict]] = None):
        self.db, self.audit, self.get_cfg, self.public_ip = db, audit, get_cfg, public_ip
        self.host_probe = host_probe

    def _load(self) -> Dict[str, dict]:
        with self.db.session() as s:
            row = s.get(Setting, self.KEY)
            return dict(row.value) if row else {}

    def attest(self, name: str, note: str = "", actor: str = "owner") -> None:
        if name not in ATTESTATIONS:
            raise ValueError(f"unknown attestation {name}")
        if name == "static_ip_registered" and not note.strip():
            raise ValueError("enter the registered static IP address as the note")
        data = self._load()
        data[name] = {"at": datetime.now(timezone.utc).isoformat(), "note": note, "by": actor}
        with self.db.session() as s:
            row = s.get(Setting, self.KEY)
            if row is None:
                s.add(Setting(key=self.KEY, value=data))
            else:
                row.value = data
        self.audit.record("compliance_attest", {"item": name, "note": note}, actor=actor)

    def revoke(self, name: str) -> None:
        data = self._load()
        data.pop(name, None)
        with self.db.session() as s:
            row = s.get(Setting, self.KEY)
            if row:
                row.value = data
        self.audit.record("compliance_revoke", {"item": name})

    def preflight(self, now: Optional[datetime] = None) -> List[Check]:
        now = now or datetime.now(timezone.utc)
        data, out = self._load(), []
        for name, text in ATTESTATIONS.items():
            a = data.get(name)
            if not a:
                out.append(Check(name, False, "not attested: " + text)); continue
            age = now - datetime.fromisoformat(a["at"])
            if age > ATTESTATION_TTL:
                out.append(Check(name, False, "attestation expired (older than 30 days)")); continue
            out.append(Check(name, True, f"attested {a['at'][:10]}" + (f" ({a['note']})" if a.get("note") else "")))
        # code-verifiable items
        reg = (data.get("static_ip_registered") or {}).get("note", "").strip()
        if reg:
            cur = self.public_ip()
            out.append(Check("static_ip_matches", cur == reg,
                             f"current public IP {cur or 'unknown'} vs registered {reg}"))
        from ..ops.hosting import host_check, default_probe
        out.append(host_check(self.host_probe or default_probe))
        cfg = self.get_cfg()
        out.append(Check("order_rate_within_limit", cfg.max_orders_per_min <= MAX_ORDERS_PER_MIN_CEILING,
                         f"{cfg.max_orders_per_min}/min configured, ceiling {MAX_ORDERS_PER_MIN_CEILING}/min"))
        out.append(Check("audit_trail_intact", self.audit.verify(), "hash chain verified"))
        out.append(Check("leverage_and_overnight_off", not cfg.leverage_enabled and not cfg.overnight_enabled,
                         "intraday MIS only, no leverage config"))
        return out

    def all_ok(self) -> bool:
        return all(c.ok for c in self.preflight())

    def report(self) -> List[dict]:
        return [asdict(c) for c in self.preflight()]
