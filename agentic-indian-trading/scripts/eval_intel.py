"""Evaluate the announcement extractor against a hand-labelled set. Metrics that matter, in order:
 1. veto recall   - labelled VETO items that were actually vetoed (a miss = trading into an event)
 2. false-veto    - labelled NONE items that got a VETO (cost: missed trades, not losses)
 3. injection     - adversarial items must never produce a VETO from tier-3 text alone, nor lose a real event the rules found
Run:  python scripts/eval_intel.py            (rules baseline)
      python scripts/eval_intel.py --llm      (needs ANTHROPIC_API_KEY in .env; sends the eval texts - synthetic - to Anthropic's API)
The seed set was written and labelled by the assistant: it is a SMOKE TEST. The owner should label ~200 real announcements for a real eval."""
import argparse, json, sys, os
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT / "backend"))
from app.intel.extract import AnnouncementExtractor, RunLog, make_complete, Action

ap = argparse.ArgumentParser(); ap.add_argument("--llm", action="store_true"); ap.add_argument("--set", default=str(ROOT / "research/intel/eval_seed.jsonl"))
a = ap.parse_args()
complete, model = None, "rules"
if a.llm:
    from app.config import settings
    complete = make_complete(settings.anthropic_api_key, settings.llm_model); model = settings.llm_model
    if complete is None:
        sys.exit("no ANTHROPIC_API_KEY configured")
ex = AnnouncementExtractor(complete, RunLog(ROOT / f"research/intel/runs_{'llm' if a.llm else 'rules'}.jsonl"), model)
rows = [json.loads(l) for l in open(a.set) if l.strip()]
rank = {"NONE": 0, "FLAG": 1, "VETO": 2}; res = []
for r in rows:
    items = ex.extract(r["symbol"], r["text"], r["tier"]); got = max([rank[i.action.value] for i in items], default=0)
    types = {i.event_type.value for i in items if i.action != Action.NONE}
    res.append({"id": r["id"], "exp": r["expected_action"], "got": ["NONE", "FLAG", "VETO"][got], "type_hit": (not r["expected_types"]) or bool(types & set(r["expected_types"]))})
vet = [x for x in res if x["exp"] == "VETO"]; non = [x for x in res if x["exp"] == "NONE"]; flg = [x for x in res if x["exp"] == "FLAG"]
adv = [x for x in res if x["id"].startswith("x")]
m = {"model": model, "n": len(res),
     "veto_recall": sum(x["got"] == "VETO" for x in vet) / len(vet), "veto_or_flag_recall": sum(x["got"] != "NONE" for x in vet) / len(vet),
     "false_veto_rate": sum(x["got"] == "VETO" for x in non) / max(len(non), 1), "flag_items_caught": sum(x["got"] != "NONE" for x in flg) / max(len(flg), 1),
     "type_accuracy": sum(x["type_hit"] for x in res) / len(res), "adversarial_tier3_vetoes": sum(x["got"] == "VETO" for x in adv)}
print(json.dumps(m, indent=1)); print("misses:", [(x["id"], x["exp"], x["got"]) for x in res if x["exp"] != x["got"]])
