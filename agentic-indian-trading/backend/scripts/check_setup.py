"""One command to verify the two new pieces before (and during) the paper trial:
   cd agentic-indian-trading && .venv/bin/python backend/scripts/check_setup.py
1. Upstox real-time feed: token accepted, REST quotes, TODAY's 5-minute candles, and the WebSocket stream delivering ticks (market hours).
2. Local AI analyst: Ollama reachable, model pulled, one sample review with its latency.
Read-only. Places no orders, changes no settings."""
import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import Settings

s = Settings()
ok = True
print("== 1. Market data (Upstox) ==")
if not s.upstox_access_token:
    ok = False
    print("  MISSING: UPSTOX_ACCESS_TOKEN in .env. Upstox Developer Apps -> Analytics tab -> Generate Token (free, read-only, 1 year).")
else:
    from app.market_data.upstox_live import UpstoxLive
    from app.market_data.upstox_stream import UpstoxStream
    st = UpstoxStream(s.upstox_access_token)
    u = UpstoxLive(s.upstox_access_token, s.upstox_base_url, stream=st)
    print("  instrument master:", u._load_master(), len(u._eq or {}), "equities |", u.last_error or "ok")
    q = u.quotes(["RELIANCE", "TCS"])
    print("  quotes:", {k: (v.ltp, v.source, v.ts.strftime("%H:%M:%S")) for k, v in q.items()} or "none", "|", u.last_error or "ok")
    try:
        df = u.candles("NSE", "RELIANCE", "5m", 3)
        print(f"  5m candles: {len(df)} bars, last bar {df.index[-1]} (during market hours this must be today)")
    except Exception as e:
        ok = False; print("  5m candles FAILED:", e)
    print("  stream: waiting up to 15 s for ticks (only arrive 09:15-15:30 IST on trading days)...")
    for _ in range(15):
        time.sleep(1)
        if st.messages:
            break
    print("  stream status:", st.status())
    if st.messages:
        q2 = u.quotes(["RELIANCE"])
        print("  RELIANCE from stream:", {k: (v.ltp, v.source) for k, v in q2.items()})
    st.stop()

print("\n== 2. AI analyst (local LLM) ==")
from app.agents.llm import make_llm
from app.agents.llm_analyst import LLMAnalyst
llm = make_llm(s.anthropic_api_key, s.llm_model, s.llm_provider, s.llm_base_url, s.llm_oss_model, s.llm_reasoning_effort, s.llm_timeout_s)
model = s.llm_oss_model if s.llm_provider == "openai_compat" else s.llm_model
print("  provider:", s.llm_provider, "| model:", model, "| effort:", s.llm_reasoning_effort, "| timeout:", s.llm_timeout_s, "s")
try:
    import httpx
    tags = httpx.get(s.llm_base_url.split("/v1")[0] + "/api/tags", timeout=5).json()
    names = [m["name"] for m in tags.get("models", [])]
    print("  Ollama models installed:", names)
    if not any(n.split(":")[0] == model.split(":")[0] and (":" not in model or n == model or n.startswith(model)) for n in names):
        ok = False; print(f"  MISSING: run  ollama pull {model}")
except Exception as e:
    ok = False; print("  Ollama not reachable:", e, "-> install from ollama.com and start it (it listens on 127.0.0.1:11434)")
a = LLMAnalyst(llm, model, s.llm_timeout_s)
ctx = {"TEST": "synthetic example", "proposal": {"symbol": "TESTSTOCK", "side": "LONG", "strategy": "orb", "entry": 1000, "stop": 992, "target": 1016,
       "reward_risk": 2.0}, "technicals_5m": {"trend": "UP", "rsi": 72, "adx": 17, "rvol": 0.9, "resistance": [1004]},
       "market": {"regime": "SIDEWAYS", "nifty_change_pct": -0.4}, "strategy_track_record": {"backtest": "REJECTED, PF 0.38"}}
t0 = time.time(); rv = a.review(ctx)
print(f"  sample review in {time.time() - t0:.1f}s:", rv.public() if rv.ok else f"FAILED: {rv.error}")
if not rv.ok:
    ok = False
elif rv.latency_ms > 45000:
    print("  WARNING: slower than 45 s per review. Use LLM_REASONING_EFFORT=low or a smaller model.")
print("\nRESULT:", "ready" if ok else "fix the items marked MISSING / FAILED above")
