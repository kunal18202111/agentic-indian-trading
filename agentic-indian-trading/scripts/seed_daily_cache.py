"""Seed data/daily/ (the rotation page's offline cache) from research/reports/daily.pkl so the page shows the LAST KNOWN prices while the live feed
is unavailable. Rows are real recorded bars (last bar date is printed); the app marks them STALE and fetches only the missing tail once a feed works.
Existing cache files are never overwritten."""
import pickle, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT / "backend"))
from app.market_data.daily_cache import DailyBarCache
frames, nifty = pickle.load(open(ROOT / "research/reports/daily.pkl", "rb"))
c = DailyBarCache(ROOT / "data" / "daily"); n = 0
uni = [l.strip() for l in open(ROOT / "universe/universe.txt") if l.strip() and not l.startswith("#")]
for name, df in [(s, frames[s]) for s in uni if s in frames] + [("NIFTY 50", nifty)]:
    if c.read(name) is None:
        c._write(name, c._norm(df)); n += 1
print(f"seeded {n} files; last bar {nifty.index[-1].date()}")
