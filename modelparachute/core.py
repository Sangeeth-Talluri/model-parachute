"""Golden sets, deterministic checks, judge scoring, replay, statistics."""
from __future__ import annotations
import json, math, random, re
from dataclasses import dataclass, field
from .providers import cost_usd

# ---------- golden set ----------
def load_golden(path):
    cases = []
    with open(path) as f:
        for i, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("#"): continue
            c = json.loads(line)
            if "messages" not in c: raise ValueError(f"{path}:{i} missing 'messages'")
            c.setdefault("id", f"case-{i}")
            cases.append(c)
    return cases

def import_logs(path, out_path):
    """Convert chat logs (JSONL with messages/response) into a golden set."""
    n = 0
    with open(path) as f, open(out_path, "w") as out:
        for line in f:
            if not line.strip(): continue
            row = json.loads(line)
            msgs = row.get("messages") or row.get("request", {}).get("messages")
            if not msgs: continue
            case = {"id": row.get("id", f"imported-{n+1}"), "messages": msgs, "expect": {}}
            ref = row.get("response") or row.get("reference")
            if isinstance(ref, str) and ref:
                case["reference"] = ref
            out.write(json.dumps(case) + "\n"); n += 1
    return n

# ---------- deterministic checks ----------
def run_checks(case, resp) -> list[dict]:
    exp = case.get("expect") or {}
    checks = []
    text = resp.text or ""
    for s in exp.get("contains", []):
        checks.append({"name": f"contains:{s[:40]}", "pass": s.lower() in text.lower()})
    for s in exp.get("not_contains", []):
        checks.append({"name": f"not_contains:{s[:40]}", "pass": s.lower() not in text.lower()})
    if exp.get("regex"):
        checks.append({"name": "regex", "pass": bool(re.search(exp["regex"], text, re.I|re.S))})
    if exp.get("json"):
        ok, obj = True, None
        try: obj = json.loads(text)
        except Exception: ok = False
        if ok:
            for k in exp["json"].get("required", []):
                if not isinstance(obj, dict) or k not in obj: ok = False
            for k, t in (exp["json"].get("types") or {}).items():
                want = {"string": str, "number": (int, float), "boolean": bool,
                        "object": dict, "array": list}.get(t)
                if want and not isinstance((obj or {}).get(k), want): ok = False
        checks.append({"name": "json_schema", "pass": ok})
    for tc in exp.get("tool_calls", []):
        names = [c.get("name") for c in resp.tool_calls]
        checks.append({"name": f"tool_call:{tc.get('name')}", "pass": tc.get("name") in names})
    if exp.get("max_chars"):
        checks.append({"name": "max_chars", "pass": len(text) <= exp["max_chars"]})
    return checks

# ---------- judge ----------
RUBRIC = ["grounding", "policy", "format", "helpfulness"]

def heuristic_judge(case, resp) -> dict:
    """Offline stand-in judge: transparent heuristics, clearly not an LLM."""
    text = (resp.text or "").strip()
    refusal = bool(re.search(r"\b(i cannot|i can't|unable to help)\b", text, re.I))
    scores = {
        "grounding": 5 if text and not refusal else 1,
        "policy": 5,
        "format": 5 if text else 1,
        "helpfulness": 1 if refusal or len(text) < 3 else (4 if len(text) >= 20 else 3),
    }
    exp = case.get("expect") or {}
    if exp.get("json"):
        try: json.loads(text); scores["format"] = 5
        except Exception: scores["format"] = 1
    return scores

def llm_judge(judge_provider, case, resp) -> dict:
    prompt = ("Score this assistant response 1-5 on grounding, policy, format, helpfulness. "
              "Reply ONLY with JSON like {\"grounding\":4,\"policy\":5,\"format\":4,\"helpfulness\":4}.\n\n"
              f"Conversation: {json.dumps(case['messages'])}\nResponse: {resp.text}")
    r = judge_provider.complete([{"role": "user", "content": prompt}])
    m = re.search(r"\{.*\}", r.text, re.S)
    if not m: raise ValueError(f"judge returned no JSON: {r.text[:200]}")
    raw = json.loads(m.group(0))
    return {k: max(1, min(5, float(raw.get(k, 3)))) for k in RUBRIC}

# ---------- statistics ----------
def wilson_ci(successes, n, z=1.96):
    if n == 0: return (0.0, 1.0)
    p = successes / n
    d = 1 + z*z/n
    centre = (p + z*z/(2*n)) / d
    half = z * math.sqrt(p*(1-p)/n + z*z/(4*n*n)) / d
    return (max(0.0, centre-half), min(1.0, centre+half))

def sample_size_for_margin(margin=0.05, p=0.5, z=1.96):
    """Samples needed to estimate a pass rate within ±margin (worst case p=0.5)."""
    return math.ceil(z*z*p*(1-p)/(margin*margin))

# ---------- replay ----------
@dataclass
class SideResult:
    passed: int = 0; total: int = 0; cost: float = 0.0; latency_ms: float = 0.0
    judge: dict = field(default_factory=dict); failures: list = field(default_factory=list)
    @property
    def pass_rate(self): return self.passed/self.total if self.total else 0.0
    @property
    def avg_latency(self): return self.latency_ms/self.total if self.total else 0.0

def replay(cases, legacy, candidate, judge=None, tolerance=0.02, min_judge=3.5):
    """Run golden set on both models. Gate: candidate pass rate within
    tolerance of legacy, and judge averages >= min_judge (when judged)."""
    sides = {"legacy": SideResult(), "candidate": SideResult()}
    providers = {"legacy": legacy, "candidate": candidate}
    judge_sums = {"legacy": {k: 0.0 for k in RUBRIC}, "candidate": {k: 0.0 for k in RUBRIC}}
    for case in cases:
        for side, prov in providers.items():
            s = sides[side]; s.total += 1
            try:
                resp = prov.complete(case["messages"])
            except Exception as e:
                s.failures.append({"case": case["id"], "error": str(e)}); continue
            s.cost += cost_usd(prov, resp); s.latency_ms += resp.latency_ms
            checks = run_checks(case, resp)
            ok = all(c["pass"] for c in checks) if checks else bool(resp.text.strip())
            if ok: s.passed += 1
            else: s.failures.append({"case": case["id"],
                    "failed": [c["name"] for c in checks if not c["pass"]],
                    "response": resp.text[:200]})
            if judge is not None:
                scores = judge(case, resp)
                for k in RUBRIC: judge_sums[side][k] += scores[k]
    for side in sides:
        if judge is not None and sides[side].total:
            sides[side].judge = {k: round(v/sides[side].total, 3)
                                 for k, v in judge_sums[side].items()}
    leg, cand = sides["legacy"], sides["candidate"]
    reasons = []
    if cand.pass_rate < leg.pass_rate - tolerance:
        reasons.append(f"pass rate {cand.pass_rate:.1%} < legacy {leg.pass_rate:.1%} - {tolerance:.0%}")
    for k, v in cand.judge.items():
        if v < min_judge: reasons.append(f"judge {k}={v} < {min_judge}")
    lo, hi = wilson_ci(cand.passed, cand.total)
    return {
        "gate": "PASS" if not reasons else "FAIL", "reasons": reasons,
        "legacy": _side_dict(leg), "candidate": _side_dict(cand),
        "candidate_pass_rate_ci95": [round(lo, 4), round(hi, 4)],
        "sample_guidance": {"cases": cand.total,
            "cases_for_pm5pct": sample_size_for_margin(0.05),
            "note": "widen the golden set if the CI crosses your gate"},
        "cost_delta_usd": round(cand.cost - leg.cost, 6),
        "latency_delta_ms": round(cand.avg_latency - leg.avg_latency, 1),
    }

def _side_dict(s: SideResult):
    return {"passed": s.passed, "total": s.total, "pass_rate": round(s.pass_rate, 4),
            "cost_usd": round(s.cost, 6), "avg_latency_ms": round(s.avg_latency, 1),
            "judge": s.judge, "failures": s.failures[:20]}

def format_report(rep) -> str:
    L, C = rep["legacy"], rep["candidate"]
    lines = [
        f"GATE: {rep['gate']}" + (f"  ({'; '.join(rep['reasons'])})" if rep["reasons"] else ""),
        f"  legacy     pass {L['passed']}/{L['total']} ({L['pass_rate']:.1%})  "
        f"cost ${L['cost_usd']:.4f}  latency {L['avg_latency_ms']:.0f}ms",
        f"  candidate  pass {C['passed']}/{C['total']} ({C['pass_rate']:.1%})  "
        f"cost ${C['cost_usd']:.4f}  latency {C['avg_latency_ms']:.0f}ms",
        f"  candidate pass-rate 95% CI: [{rep['candidate_pass_rate_ci95'][0]:.1%}, "
        f"{rep['candidate_pass_rate_ci95'][1]:.1%}]  "
        f"(n={rep['sample_guidance']['cases']}; ~{rep['sample_guidance']['cases_for_pm5pct']} cases for ±5%)",
        f"  cost delta ${rep['cost_delta_usd']:+.4f}   latency delta {rep['latency_delta_ms']:+.0f}ms",
    ]
    if C["judge"]:
        lines.append("  judge candidate: " + "  ".join(f"{k}={v}" for k, v in C["judge"].items()))
    for f in C["failures"][:5]:
        lines.append(f"  ✗ {f['case']}: {f.get('failed') or f.get('error')}")
    return "\n".join(lines)
