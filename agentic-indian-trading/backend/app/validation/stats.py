"""Honest validation toolkit (Step 2 of the hardening plan, reused by the options backtest).

* TrialLog       - append-only, hash-chained record of EVERY variant tried (name, params, metrics). Deflation needs N, so N must be real.
* expectancy_ci  - mean net result per trade in R with a seeded bootstrap confidence interval.
* deflated_sharpe- Bailey & Lopez de Prado: probability the true Sharpe > 0 after accounting for the number of trials and non-normality.
* pbo_cscv       - probability of backtest overfitting by combinatorially symmetric cross-validation.
* purged_splits  - walk-forward folds with a purge before and an embargo after each test block, so labels never leak across the boundary.
* gate           - the go/no-go rule: lower CI of expectancy > 0 AFTER 1.5x costs/slippage, enough history and regimes, DSR and PBO ok.
Nothing here tunes anything. A pass is necessary, not sufficient.
"""
from __future__ import annotations

import hashlib
import itertools
import json
import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

import numpy as np
from statistics import NormalDist

EULER = 0.5772156649015329
_N = NormalDist()


class norm:                                          # stdlib stand-in: no scipy dependency
    cdf = staticmethod(_N.cdf)
    ppf = staticmethod(_N.inv_cdf)


def skew(x: np.ndarray) -> float:
    m, s = x.mean(), x.std()
    return float(((x - m) ** 3).mean() / s ** 3) if s > 0 else 0.0


def kurtosis(x: np.ndarray, fisher: bool = False) -> float:
    m, s = x.mean(), x.std()
    k = float(((x - m) ** 4).mean() / s ** 4) if s > 0 else 3.0
    return k - 3 if fisher else k


class TrialLog:
    """Every strategy variant that is evaluated gets a line here BEFORE its results are looked at. The chain makes edits detectable."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def _rows(self) -> List[Dict[str, Any]]:
        if not self.path.exists():
            return []
        return [json.loads(l) for l in self.path.read_text().splitlines() if l.strip()]

    def register(self, name: str, params: Dict[str, Any], metrics: Optional[Dict[str, float]] = None, note: str = "") -> int:
        rows = self._rows()
        prev = rows[-1]["hash"] if rows else "0" * 16
        body = {"n": len(rows) + 1, "name": name, "params": params, "metrics": metrics or {}, "note": note}
        h = hashlib.sha256((prev + json.dumps(body, sort_keys=True, default=str)).encode()).hexdigest()[:16]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a") as f:
            f.write(json.dumps({**body, "prev": prev, "hash": h}, default=str) + "\n")
            f.flush(); os.fsync(f.fileno())
        return len(rows) + 1

    def register_once(self, name: str, params: Dict[str, Any], note: str = "") -> Tuple[int, bool]:
        """Re-running an identical variant is not a new trial; a changed one is. Returns (trial number, is_new)."""
        for r in self._rows():
            if r["name"] == name and r["params"] == json.loads(json.dumps(params, default=str)) and not r["metrics"]:
                return r["n"], False
        return self.register(name, params, note=note), True

    def count(self) -> int:
        """Number of VARIANTS tried (registration lines). Result lines are annotations of an existing trial, not new trials."""
        return sum(1 for r in self._rows() if not r.get("metrics"))

    def sharpes(self) -> List[float]:
        return [r["metrics"]["sharpe"] for r in self._rows() if "sharpe" in r.get("metrics", {})]

    def verify(self) -> bool:
        prev = "0" * 16
        for r in self._rows():
            body = {k: r[k] for k in ("n", "name", "params", "metrics", "note")}
            if r["prev"] != prev or r["hash"] != hashlib.sha256((prev + json.dumps(body, sort_keys=True, default=str)).encode()).hexdigest()[:16]:
                return False
            prev = r["hash"]
        return True


@dataclass
class Expectancy:
    n: int
    mean_r: float
    lo: float
    hi: float
    win_rate: float
    profit_factor: float


def expectancy_ci(r: Sequence[float], n_boot: int = 5000, alpha: float = 0.05, seed: int = 7) -> Expectancy:
    x = np.asarray([v for v in r if v is not None and np.isfinite(v)], dtype=float)
    if len(x) < 2:
        return Expectancy(len(x), float(x.mean()) if len(x) else 0.0, -math.inf, math.inf, 0.0, 0.0)
    rng = np.random.default_rng(seed)
    means = rng.choice(x, size=(n_boot, len(x)), replace=True).mean(axis=1)
    lo, hi = np.quantile(means, [alpha / 2, 1 - alpha / 2])
    gains, losses = x[x > 0].sum(), -x[x < 0].sum()
    return Expectancy(len(x), float(x.mean()), float(lo), float(hi), float((x > 0).mean()), float(gains / losses) if losses > 0 else math.inf)


def sharpe(x: Sequence[float]) -> float:
    a = np.asarray(x, dtype=float)
    return float(a.mean() / a.std(ddof=1)) if len(a) > 1 and a.std(ddof=1) > 0 else 0.0


def expected_max_sharpe(n_trials: int, var_sr: float) -> float:
    """SR0: the Sharpe you would expect from the best of n_trials pure-noise strategies."""
    if n_trials <= 1:
        return 0.0
    return math.sqrt(max(var_sr, 0.0)) * ((1 - EULER) * norm.ppf(1 - 1 / n_trials) + EULER * norm.ppf(1 - 1 / (n_trials * math.e)))


def deflated_sharpe(returns: Sequence[float], n_trials: int, trial_sharpes: Optional[Sequence[float]] = None) -> Dict[str, float]:
    """Per-observation (per-trade) Sharpe, deflated for selection bias over n_trials and for skew/kurtosis. Returns {sr, sr0, dsr}.
    dsr is the probability the true Sharpe exceeds the best-of-noise benchmark; >= 0.95 is the usual bar."""
    x = np.asarray(returns, dtype=float)
    T = len(x)
    if T < 10:
        return {"sr": sharpe(x), "sr0": 0.0, "dsr": 0.0, "n": T}
    sr = sharpe(x)
    var_sr = float(np.var(trial_sharpes, ddof=1)) if trial_sharpes is not None and len(trial_sharpes) > 1 else 1.0 / T
    sr0 = expected_max_sharpe(max(n_trials, 1), var_sr)
    g3, g4 = float(skew(x)), float(kurtosis(x, fisher=False))
    denom = math.sqrt(max(1 - g3 * sr + (g4 - 1) / 4 * sr * sr, 1e-12))
    return {"sr": sr, "sr0": sr0, "dsr": float(norm.cdf((sr - sr0) * math.sqrt(T - 1) / denom)), "n": T}


def pbo_cscv(perf: np.ndarray, n_splits: int = 16) -> Dict[str, float]:
    """perf: T x N matrix (rows = time blocks of returns, columns = strategy variants). Returns PBO = P(IS-best is below the OOS median).
    > 0.5 means picking the in-sample winner is worse than a coin flip out of sample."""
    T, N = perf.shape
    if N < 2 or T < n_splits:
        return {"pbo": float("nan"), "n_combos": 0}
    blocks = np.array_split(np.arange(T), n_splits)
    logits = []
    combos = list(itertools.combinations(range(n_splits), n_splits // 2))
    rng = np.random.default_rng(11)
    if len(combos) > 3000:                                           # a random sample: the lexicographic head shares blocks and biases PBO
        combos = [combos[i] for i in rng.choice(len(combos), 3000, replace=False)]
    for combo in combos:
        is_idx = np.concatenate([blocks[i] for i in combo]); oos_idx = np.concatenate([blocks[i] for i in range(n_splits) if i not in combo])
        is_sr = np.array([sharpe(perf[is_idx, j]) for j in range(N)]); oos_sr = np.array([sharpe(perf[oos_idx, j]) for j in range(N)])
        best = int(np.argmax(is_sr))
        rank = (oos_sr < oos_sr[best]).sum() + 1                      # 1..N
        w = rank / (N + 1)
        logits.append(math.log(w / (1 - w)))
    logits = np.asarray(logits)
    return {"pbo": float((logits <= 0).mean()), "n_combos": len(logits)}


def purged_splits(n: int, k: int = 5, purge: int = 10, embargo: int = 5) -> Iterator[Tuple[np.ndarray, np.ndarray]]:
    """Time-ordered k test blocks. Training excludes `purge` samples before and `embargo` after each test block (labels span `purge` bars)."""
    edges = np.linspace(0, n, k + 1, dtype=int)
    for i in range(k):
        a, b = edges[i], edges[i + 1]
        test = np.arange(a, b)
        train = np.array([j for j in range(n) if j < a - purge or j >= b + embargo])
        yield train, test


@dataclass
class GateResult:
    passed: bool
    checks: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    def failing(self) -> List[str]:
        return [k for k, v in self.checks.items() if not v["ok"]]


def gate(r_base: Sequence[float], r_stress: Sequence[float], n_trials: int, trial_sharpes: Optional[Sequence[float]], history_days: int,
         regimes: int, pbo: Optional[float] = None, min_trades: int = 100, min_days: int = 750, min_regimes: int = 2,
         dsr_min: float = 0.95, pbo_max: float = 0.5) -> GateResult:
    """The validation gate. ALL must hold. The decisive one: lower CI of expectancy (in R) > 0 after 1.5x costs/slippage (`r_stress`)."""
    eb, es = expectancy_ci(r_base), expectancy_ci(r_stress)
    d = deflated_sharpe(r_stress, n_trials, trial_sharpes)
    c: Dict[str, Dict[str, Any]] = {
        "trades": {"ok": es.n >= min_trades, "value": es.n, "need": min_trades},
        "history_days": {"ok": history_days >= min_days, "value": history_days, "need": min_days},
        "regimes": {"ok": regimes >= min_regimes, "value": regimes, "need": min_regimes},
        "expectancy_base_ci_low>0": {"ok": eb.lo > 0, "value": round(eb.lo, 4), "mean": round(eb.mean_r, 4)},
        "expectancy_1.5x_costs_ci_low>0": {"ok": es.lo > 0, "value": round(es.lo, 4), "mean": round(es.mean_r, 4)},
        "deflated_sharpe": {"ok": d["dsr"] >= dsr_min, "value": round(d["dsr"], 4), "sr": round(d["sr"], 4), "sr0": round(d["sr0"], 4), "trials": n_trials},
        "pbo": {"ok": pbo is not None and not math.isnan(pbo) and pbo <= pbo_max, "value": pbo, "max": pbo_max},
    }
    return GateResult(all(v["ok"] for v in c.values()), c)
