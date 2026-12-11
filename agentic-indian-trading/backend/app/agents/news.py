"""News & sentiment: headlines with source, timestamp, reliability tier and a verified/unverified flag.
Only VERIFIED (reputable-source) items can raise news risk or move sentiment; everything else is labelled a rumour."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Callable, Dict, List, Optional
from urllib.parse import quote_plus

from .base import Agent

TIER1 = ("nse", "bse", "sebi", "rbi", "pib")                     # exchanges / regulators / government
TIER2 = ("reuters", "bloomberg", "economic times", "moneycontrol", "business standard", "livemint", "mint",
         "financial express", "cnbc", "ndtv profit", "the hindu businessline", "hindu businessline", "press trust")
SEVERE = ("fraud", "probe", "sebi order", "raid", "default", "insolvency", "bankruptcy", "resigns", "resignation",
          "downgrade", "ban", "penalty", "arrest", "scam", "investigation", "forensic", "pledge", "halt", "suspend",
          "profit warning", "delist", "cbi", "enforcement directorate")
POS = ("beats", "surge", "record profit", "wins order", "order win", "upgrade", "strong results", "buyback", "dividend",
       "rallies", "jumps", "bags", "approval", "growth")
NEG = ("falls", "slump", "plunge", "misses", "cuts", "loss", "weak results", "drops", "tumbles", "concern", "lawsuit")


@dataclass
class NewsItem:
    symbol: str
    title: str
    source: str
    published: Optional[str]
    link: str
    tier: int                 # 1 exchange/regulator, 2 reputable media, 3 unverified
    verified: bool
    sentiment: int            # -1 / 0 / +1 (verified items only)
    severe: bool


def fetch_google_news(query: str, timeout: float = 8.0) -> bytes:
    import httpx
    url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-IN&gl=IN&ceid=IN:en"
    r = httpx.get(url, timeout=timeout, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    return r.content


def classify(title: str, source: str) -> tuple[int, bool, int, bool]:
    s, t = source.lower(), title.lower()
    tier = 1 if any(k in s for k in TIER1) else 2 if any(k in s for k in TIER2) else 3
    verified = tier <= 2
    severe = any(re.search(rf"\b{re.escape(k)}\b", t) for k in SEVERE)
    pos, neg = sum(k in t for k in POS), sum(k in t for k in NEG)
    sent = (1 if pos > neg else -1 if neg > pos else 0) if verified else 0
    if severe and verified:
        sent = -1
    return tier, verified, sent, severe


def parse_rss(xml: bytes, symbol: str, now: datetime, max_age_h: float = 24) -> List[NewsItem]:
    items = []
    for it in ET.fromstring(xml).iter("item"):
        title = (it.findtext("title") or "").strip()
        src = (it.findtext("source") or "").strip() or title.rsplit(" - ", 1)[-1]
        pub = it.findtext("pubDate")
        try:
            ts = parsedate_to_datetime(pub) if pub else None
        except Exception:
            ts = None
        if ts is None or now - ts.astimezone(timezone.utc) > timedelta(hours=max_age_h):
            continue                                   # no timestamp or stale: ignored
        tier, ok, sent, severe = classify(title, src)
        items.append(NewsItem(symbol, title, src, ts.astimezone(timezone.utc).isoformat(), it.findtext("link") or "",
                              tier, ok, sent, severe))
    return items


class NewsAgent(Agent):
    name = "news_sentiment"

    def __init__(self, db, fetcher: Callable[[str], bytes] = fetch_google_news):
        super().__init__(db)
        self.fetch = fetcher
        self.cache: Dict[str, tuple[datetime, List[NewsItem]]] = {}

    def for_symbol(self, symbol: str, now: datetime) -> List[NewsItem]:
        hit = self.cache.get(symbol)
        if hit and now - hit[0] < timedelta(minutes=15):
            return hit[1]
        items = parse_rss(self.fetch(f"{symbol} NSE stock India"), symbol, now.astimezone(timezone.utc))
        self.cache[symbol] = (now, items)
        return items

    def assess(self, symbols: List[str], now: datetime) -> Dict[str, dict]:
        def go():
            out: Dict[str, dict] = {}
            for s in symbols:
                try:
                    items = self.for_symbol(s, now)
                except Exception as e:
                    out[s] = {"ok": False, "risk": "UNKNOWN", "sentiment": 0, "items": [], "error": str(e)}
                    continue
                verified = [i for i in items if i.verified]
                hard = [i for i in verified if i.severe]
                rumours = [i for i in items if not i.verified and any(k in i.title.lower() for k in SEVERE)]
                risk = "HIGH" if hard else ("LOW" if rumours else "NONE")
                out[s] = {"ok": True, "risk": risk, "sentiment": sum(i.sentiment for i in verified),
                          "items": [asdict(i) for i in items[:8]],
                          "rumours_ignored": len(rumours)}
            return out
        return self.run_safely("assess news", go, default={}, summarize=lambda o: f"{len(o)} symbols, "
                               f"{sum(1 for v in o.values() if v['risk'] == 'HIGH')} high-risk")
