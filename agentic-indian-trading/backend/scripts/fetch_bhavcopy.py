"""Download NSE cash bhavcopy files for a date range into data/bhavcopy/. RUN BY THE OWNER - nothing else in this repo calls nseindia.com.
   python scripts/fetch_bhavcopy.py --from 2016-01-01 --to 2026-12-10 --i-understand-this-contacts-nseindia
Polite by design: one request per ~1.5 s, skips days already stored, stops after 10 consecutive failures, never retries a 403/404 in a loop.
Check NSE's current terms of use for automated downloads before running it. The two URL layouts below are the ones I believe NSE uses and
are UNVERIFIED: if a layout has changed the parser raises instead of guessing, and nothing is stored.
Weekends are skipped; exchange holidays simply return 404 and are logged as 'no file'."""
import argparse, sys, time, urllib.request, urllib.error, zipfile, io
from datetime import date, timedelta
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import ROOT
from app.data.bhavcopy import BhavStore, parse_bhavcopy

UA = {"User-Agent": "Mozilla/5.0 (personal research script)"}


def urls(d: date):
    if d >= date(2024, 7, 8):          # UDiFF layout (UNVERIFIED cut-over date)
        yield f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{d:%Y%m%d}_F_0000.csv.zip"
    yield f"https://nsearchives.nseindia.com/content/historical/EQUITIES/{d.year}/{d.strftime('%b').upper()}/cm{d.strftime('%d%b%Y').upper()}bhav.csv.zip"


def get(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        z = zipfile.ZipFile(io.BytesIO(r.read()))
        return z.read(z.namelist()[0])


ap = argparse.ArgumentParser()
ap.add_argument("--from", dest="a", required=True); ap.add_argument("--to", dest="b", required=True)
ap.add_argument("--i-understand-this-contacts-nseindia", action="store_true")
a = ap.parse_args()
if not a.i_understand_this_contacts_nseindia:
    sys.exit("refusing: add --i-understand-this-contacts-nseindia (this downloads from nseindia.com)")
store = BhavStore(ROOT / "data" / "bhavcopy")
d, end, fails, have = date.fromisoformat(a.a), date.fromisoformat(a.b), 0, set(store.days())
while d <= end and fails < 10:
    if d.weekday() < 5 and d not in have:
        got = False
        for u in urls(d):
            try:
                df = parse_bhavcopy(get(u)); store.save(df); got = True; fails = 0; print("saved", d, len(df), flush=True); break
            except urllib.error.HTTPError as e:
                if e.code not in (403, 404): print("HTTP", e.code, u); fails += 1
            except Exception as e:
                print("failed", d, type(e).__name__, str(e)[:100]); fails += 1
            time.sleep(1.5)
        if not got: print("no file", d, flush=True)
        time.sleep(1.5)
    d += timedelta(days=1)
if fails >= 10: print("stopped after 10 consecutive failures")
