"""Score the configured LLM against the owner's labelled data with regex checks (no LLM judge).
  python scripts/eval_llm.py                 -> extraction (rules vs LLM vs LLM+few-shot) and, if reviews exist, analyst format/hindsight
  python scripts/eval_llm.py --export        -> also write data/llm_train/{extract_train,extract_test,review}.jsonl
Needs the Ollama server running for the LLM rows; without it only the rules baseline is reported."""
import argparse, json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT / "backend"))
from app.config import Settings
settings = Settings()
from app.llm_data.dataset import export_jsonl, load_extraction, split
from app.llm_data.fewshot import FewShotBank
from app.llm_data.regex_eval import score_extraction
from app.intel.extract import PROMPT, EventType, AnnouncementExtractor, RunLog

ap = argparse.ArgumentParser(); ap.add_argument("--export", action="store_true"); ap.add_argument("--k", type=int, default=3)
a = ap.parse_args()
rows = load_extraction(ROOT / "research/intel/eval_seed.jsonl")
train, test = split(rows, 0.35)
print(f"labelled extraction rows: {len(rows)} (train/bank {len(train)}, held-out test {len(test)})")
types = [e.value for e in EventType]
out = {}
from app.agents.llm import make_llm
llm = make_llm(settings.anthropic_api_key, settings.llm_model, settings.llm_provider, settings.llm_base_url, settings.llm_oss_model, settings.llm_reasoning_effort, settings.llm_timeout_s)
def run(bank, label):
    raws = []
    for r in test:
        p = (bank.block(r["text"]) if bank else "") + PROMPT % ("|".join(types), r["symbol"], r["text"][:3000].replace("<", " "))
        try: raws.append(llm.complete(p, system="You are a precise information-extraction engine. Output JSON only.", max_tokens=800, name="eval_extract"))
        except Exception as e: raws.append(None)
    out[label] = score_extraction(test, raws, types)
if getattr(llm, "complete", None) and settings.llm_provider not in ("", "none"):
    run(None, "llm_zero_shot"); run(FewShotBank(train, k=a.k), "llm_few_shot")
else:
    print("LLM provider is 'none': skipping LLM rows")
ex = AnnouncementExtractor(None, RunLog(ROOT / "research/intel/runs_rules.jsonl"), "rules")
rank = {"NONE": 0, "FLAG": 1, "VETO": 2}
got = [max([rank[i.action.value] for i in ex.extract(r["symbol"], r["text"], r["tier"])], default=0) for r in test]
veto = [g for g, r in zip(got, test) if r["expected_action"] == "VETO"]
out["rules_baseline"] = {"n": len(test), "veto_recall": sum(g == 2 for g in veto) / max(len(veto), 1)}
print(json.dumps(out, indent=1))
if a.export:
    d = ROOT / "data/llm_train"
    print("exported", export_jsonl(train, d / "extract_train.jsonl"), export_jsonl(test, d / "extract_test.jsonl"))
