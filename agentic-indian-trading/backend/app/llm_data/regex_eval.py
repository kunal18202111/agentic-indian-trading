"""Regex-based evaluation of LLM output (format AND label agreement). No LLM judge: every check is a deterministic pattern, so a score
change means the model changed, not the grader.

Extraction output  : JSON array of events. Checked: array shape, every event_type in the allowed set, severity 0-3, confidence 0-1,
                     evidence_quote present AND found verbatim in the source text (whitespace/case-insensitive).
Review output      : one JSON object. Checked: verdict in {APPROVE, REDUCE, REJECT}, confidence 0-100, size_multiplier 0.25-1.0,
                     non-empty summary.
Label agreement    : extraction -> did any extracted event_type match an expected type, and is the implied action (severity) right.
                     review -> does the verdict agree with the hindsight label (weak)."""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

RE_ARRAY = re.compile(r"^\s*\[.*\]\s*$", re.S)
RE_OBJECT = re.compile(r"^\s*\{.*\}\s*$", re.S)
RE_SEVERITY = re.compile(r'"severity"\s*:\s*([0-3])\b')
RE_CONF01 = re.compile(r'"confidence"\s*:\s*(0(?:\.\d+)?|1(?:\.0+)?)\b')
RE_VERDICT = re.compile(r'"verdict"\s*:\s*"(APPROVE|REDUCE|REJECT)"')
RE_CONF100 = re.compile(r'"confidence"\s*:\s*(100|[1-9]?\d)(?:\.\d+)?\b')
RE_SIZE = re.compile(r'"size_multiplier"\s*:\s*(0?\.(?:25|[3-9]\d*)|1(?:\.0+)?)\b')
RE_SUMMARY = re.compile(r'"summary"\s*:\s*"[^"]{3,}"')
RE_TYPE = re.compile(r'"event_type"\s*:\s*"([A-Z_]+)"')
RE_QUOTE = re.compile(r'"evidence_quote"\s*:\s*"((?:[^"\\]|\\.)*)"')


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def strip_wrappers(raw: str) -> str:
    raw = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.S | re.I)
    m = re.search(r"```(?:json)?\s*(.*?)```", raw, re.S)
    return (m.group(1) if m else raw).strip()


def check_extraction(raw: Optional[str], source_text: str, allowed_types: Iterable[str]) -> Dict[str, Any]:
    body = strip_wrappers(raw or "")
    allowed = set(allowed_types)
    types = RE_TYPE.findall(body)
    quotes = RE_QUOTE.findall(body)
    n = len(types)
    src = _norm(source_text)
    checks = {
        "is_array": bool(RE_ARRAY.match(body)),
        "types_allowed": all(t in allowed for t in types),
        "severity_ok": len(RE_SEVERITY.findall(body)) == n,
        "confidence_ok": len(RE_CONF01.findall(body)) == n,
        "quote_verbatim": len(quotes) == n and all(_norm(q.encode().decode("unicode_escape", "ignore"))[:200] in src for q in quotes),
    }
    sev = [int(x) for x in RE_SEVERITY.findall(body)]
    return {"format_ok": all(checks.values()), "checks": checks, "types": types, "max_severity": max(sev, default=0)}


def check_review(raw: Optional[str]) -> Dict[str, Any]:
    body = strip_wrappers(raw or "")
    v = RE_VERDICT.search(body)
    checks = {"is_object": bool(RE_OBJECT.match(body)), "verdict_ok": bool(v), "confidence_ok": bool(RE_CONF100.search(body)),
              "size_ok": bool(RE_SIZE.search(body)) or (v is not None and v.group(1) != "REDUCE" and '"size_multiplier"' not in body) or bool(RE_SIZE.search(body)),
              "summary_ok": bool(RE_SUMMARY.search(body))}
    return {"format_ok": all(checks.values()), "checks": checks, "verdict": v.group(1) if v else None}


def action_from_severity(sev: int) -> str:
    return "VETO" if sev >= 3 else "FLAG" if sev == 2 else "NONE"


def score_extraction(rows: List[Dict[str, Any]], outputs: List[Optional[str]], allowed_types: Iterable[str]) -> Dict[str, Any]:
    allowed = list(allowed_types)
    res = []
    for r, raw in zip(rows, outputs):
        c = check_extraction(raw, r["text"], allowed)
        exp = r["expected_types"]
        res.append({"id": r["id"], **c, "type_hit": (not exp and not c["types"]) or bool(set(c["types"]) & set(exp)),
                    "action": action_from_severity(c["max_severity"]), "expected_action": r["expected_action"]})
    n = max(len(res), 1)
    veto = [x for x in res if x["expected_action"] == "VETO"]
    none = [x for x in res if x["expected_action"] == "NONE"]
    return {"n": len(res), "format_valid_rate": sum(x["format_ok"] for x in res) / n, "type_accuracy": sum(x["type_hit"] for x in res) / n,
            "veto_recall": sum(x["action"] == "VETO" for x in veto) / max(len(veto), 1),
            "false_veto_rate": sum(x["action"] == "VETO" for x in none) / max(len(none), 1),
            "quote_verbatim_rate": sum(x["checks"]["quote_verbatim"] for x in res) / n,
            "failures": [{"id": x["id"], "bad": [k for k, v in x["checks"].items() if not v]} for x in res if not x["format_ok"]][:10]}


def score_reviews(rows: List[Dict[str, Any]], outputs: List[Optional[str]]) -> Dict[str, Any]:
    res = [{**check_review(o), "hindsight": r["hindsight"]} for r, o in zip(rows, outputs)]
    n = max(len(res), 1)
    agree = [x for x in res if x["verdict"]]
    # REDUCE counts as agreeing with either label at half weight is NOT used: keep it strict, REJECT/REDUCE = "do not take it at full size"
    def pred(v): return "APPROVE" if v == "APPROVE" else "REJECT"
    return {"n": len(res), "format_valid_rate": sum(x["format_ok"] for x in res) / n,
            "hindsight_agreement": (sum(pred(x["verdict"]) == x["hindsight"] for x in agree) / len(agree)) if agree else None,
            "note": "hindsight labels are weak (a good trade can lose); with few rows this is a sanity check, not evidence"}
