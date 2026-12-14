"""Owner-labelled data for the LLM layer.

What "training" means here, honestly: a 7-20B model is not fine-tuned on a handful of labelled rows (that would memorise them). Instead the
labelled rows are (a) the test set that every prompt/model change is scored against, and (b) a bank of in-context examples retrieved per
input (see fewshot.py). Both come from this module.

Sources
  extraction : research/intel/eval_seed.jsonl plus any rows you add (text, tier, expected_action, expected_types)
  review     : every stored AI-analyst review joined to the trade that followed it; HINDSIGHT label = APPROVE if the trade made money net of
               charges else REJECT. That label is noisy (a good trade can lose), so it is reported as "weak" and never used as ground truth
               for anything except measuring whether the analyst's verdicts correlate with outcomes.
Splits are by time/order (oldest -> train, newest -> test), never random, so the test set is genuinely unseen."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Tuple


def load_extraction(path: Path) -> List[Dict[str, Any]]:
    rows = []
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip():
                rows.append(json.loads(line))
    return rows


def review_examples(db) -> List[Dict[str, Any]]:
    """Joined review -> outcome rows, oldest first. Only trades that have a matching review are included."""
    from sqlalchemy import select
    from ..compliance.paper_trial import match_reviews
    from ..database.models import LLMReviewRow, TradeRow
    with db.session() as s:
        trades = list(s.scalars(select(TradeRow).where(TradeRow.mode == "PAPER", TradeRow.strategy != "manual_demo").order_by(TradeRow.id)))
        reviews = list(s.scalars(select(LLMReviewRow).where(LLMReviewRow.mode == "PAPER")))
        m = match_reviews(trades, reviews)
        out = []
        for t in trades:
            r = m.get(t.id)
            if r is None or not r.ok:
                continue
            out.append({"id": f"t{t.id}", "symbol": t.symbol, "strategy": t.strategy, "context": r.context, "model_verdict": r.verdict,
                        "model_confidence": r.confidence, "net_pnl": t.net_pnl, "hindsight": "APPROVE" if t.net_pnl > 0 else "REJECT",
                        "label_quality": "weak-hindsight"})
        return out


def split(rows: List[Dict[str, Any]], test_frac: float = 0.3) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    n_test = max(1, int(round(len(rows) * test_frac))) if len(rows) >= 4 else 0
    return rows[: len(rows) - n_test], rows[len(rows) - n_test:]


def export_jsonl(rows: List[Dict[str, Any]], path: Path) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, default=str) + "\n" for r in rows))
    return len(rows)
