"""Canary ramp state machine with score gates and automatic rollback."""
from __future__ import annotations
import json, os, random, time
from .core import RUBRIC, heuristic_judge, wilson_ci

STEPS = [0, 1, 10, 50, 100]

class Ramp:
    """State persisted to JSON; every transition audit-logged.
    advance() only when gates pass; breach() rolls straight back to 0%."""
    def __init__(self, state_path="parachute-ramp.json"):
        self.state_path = state_path
        if os.path.exists(state_path):
            self.state = json.load(open(state_path))
        else:
            self.state = {"pct": 0, "history": []}
    def save(self):
        json.dump(self.state, open(self.state_path, "w"), indent=2)
    def _log(self, action, detail):
        self.state["history"].append({"ts": time.time(), "action": action,
                                      "pct": self.state["pct"], "detail": detail})
        self.save()
    def next_pct(self):
        for s in STEPS:
            if s > self.state["pct"]: return s
        return 100
    def advance(self, metrics: dict, gates: dict):
        """metrics: {dimension: avg score}, gates: {dimension: minimum}.
        Returns (moved, reasons)."""
        reasons = [f"{k}={metrics.get(k)} < gate {v}"
                   for k, v in gates.items() if metrics.get(k, 0) < v]
        if reasons:
            self._log("advance_blocked", reasons)
            return False, reasons
        self.state["pct"] = self.next_pct()
        self._log("advance", metrics)
        return True, []
    def rollback(self, reason):
        old = self.state["pct"]
        self.state["pct"] = 0
        self._log("rollback", {"from": old, "reason": reason})
        return old
    def check_breach(self, metrics: dict, gates: dict):
        """Auto-rollback if live metrics breach gates while ramped."""
        bad = [f"{k}={metrics.get(k)} < gate {v}"
               for k, v in gates.items() if metrics.get(k, 0) < v]
        if bad and self.state["pct"] > 0:
            self.rollback("; ".join(bad))
            return True, bad
        return False, bad

def evaluate_traces(rows, judge=heuristic_judge, sample=None, seed=7):
    """Judge shadow responses from traces (sampled). Returns per-dimension
    averages for candidate vs legacy sides, counts, and a pass-rate CI."""
    usable = [r for r in rows if r.get("shadow_response") is not None]
    if sample and len(usable) > sample:
        usable = random.Random(seed).sample(usable, sample)
    sums = {"served": {k: 0.0 for k in RUBRIC}, "shadow": {k: 0.0 for k in RUBRIC}}
    wins = 0
    for r in usable:
        req = json.loads(r["request"]) if isinstance(r["request"], str) else r["request"]
        case = {"id": r.get("id"), "messages": req.get("messages", []), "expect": {}}
        class R:  # minimal response shim
            def __init__(s, text): s.text, s.tool_calls = text, []
        served = judge(case, R(r["response"] or ""))
        shadow = judge(case, R(r["shadow_response"] or ""))
        for k in RUBRIC:
            sums["served"][k] += served[k]; sums["shadow"][k] += shadow[k]
        if sum(shadow.values()) >= sum(served.values()): wins += 1
    n = len(usable)
    avg = lambda d: {k: round(v/n, 3) for k, v in d.items()} if n else {}
    lo, hi = wilson_ci(wins, n)
    return {"sampled": n, "served": avg(sums["served"]), "shadow": avg(sums["shadow"]),
            "shadow_win_rate": round(wins/n, 4) if n else 0,
            "shadow_win_rate_ci95": [round(lo, 4), round(hi, 4)]}
