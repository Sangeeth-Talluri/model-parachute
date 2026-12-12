"""Enterprise governance: PII redaction, environments + approvals, audit
export, budget/savings, multi-model matrix, drift detection, human feedback.

Design stance: a model switch in an enterprise is a change-management
event, not a config edit. Every ramp step can require a named approver,
every action lands in an audit log, traces are redacted before they
become golden sets, and drift re-replay catches providers silently
updating a model under the same name.
"""
from __future__ import annotations
import json, os, re, time, urllib.request

# ---------------- PII redaction ----------------
_PATTERNS = [
    ("email", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")),
    ("phone", re.compile(r"(?<!\d)(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}(?!\d)")),
    ("ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("credit_card", re.compile(r"\b(?:\d[ -]?){13,16}\b")),
    ("api_key", re.compile(r"\b(?:sk|pk|api|key)[-_][A-Za-z0-9_-]{12,}\b")),
    ("bearer", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._-]{10,}")),
    ("ipv4", re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")),
]

def redact_text(text):
    if not isinstance(text, str): return text
    for name, pat in _PATTERNS:
        text = pat.sub(f"[REDACTED:{name}]", text)
    return text

def redact_obj(obj):
    if isinstance(obj, str): return redact_text(obj)
    if isinstance(obj, list): return [redact_obj(x) for x in obj]
    if isinstance(obj, dict): return {k: redact_obj(v) for k, v in obj.items()}
    return obj

# ---------------- environments + approvals ----------------
ENVIRONMENTS = ["dev", "staging", "prod"]

def approval_required(cfg, to_pct):
    gov = cfg.get("governance") or {}
    env = cfg.get("environment", "staging")
    if env == "prod":
        return to_pct >= gov.get("prod_approval_from_pct", 10)
    if env == "staging":
        return to_pct >= gov.get("staging_approval_from_pct", 50)
    return False

def check_approval(cfg, to_pct, approver=None):
    """Returns (ok, reason). Approver must be named and, if the config
    lists allowed approvers, be one of them. Self-approval by the
    migration owner is rejected when governance.forbid_self_approval."""
    if not approval_required(cfg, to_pct):
        return True, "no approval required at this step/environment"
    if not approver:
        return False, (f"ramp to {to_pct}% in {cfg.get('environment','staging')} "
                       "requires a named approver (--approver name)")
    gov = cfg.get("governance") or {}
    allowed = gov.get("approvers") or []
    if allowed and approver not in allowed:
        return False, f"{approver} is not an allowed approver ({', '.join(allowed)})"
    if gov.get("forbid_self_approval") and approver == gov.get("owner"):
        return False, "migration owner cannot approve their own ramp step"
    return True, f"approved by {approver}"

# ---------------- audit ----------------
def audit_export(ramp_state, cfg=None, fmt="json"):
    cfg = cfg or {}
    events = []
    for h in ramp_state.get("history", []):
        events.append({
            "ts": h.get("ts"),
            "iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(h["ts"]))
                   if h.get("ts") else None,
            "action": h.get("action"), "pct": h.get("pct"),
            "detail": h.get("detail"),
            "environment": cfg.get("environment", "staging"),
            "migration_id": cfg.get("migration_id", "model-migration"),
            "legacy_model": (cfg.get("legacy") or {}).get("model"),
            "candidate_models": [c.get("model") for c in
                                 (cfg.get("candidates") or
                                  ([cfg["candidate"]] if cfg.get("candidate") else []))],
        })
    if fmt == "jsonl":
        return "\n".join(json.dumps(e) for e in events) + ("\n" if events else "")
    return json.dumps({"events": events}, indent=2)

# ---------------- cost governance ----------------
def projected_savings(cfg, monthly_input_tokens, monthly_output_tokens):
    """Projected monthly cost legacy vs each candidate at stated volume.
    Prices come from config (per 1M tokens) — labelled projections, and
    self-deployed candidates should carry infra cost in price fields."""
    def monthly(c):
        return (monthly_input_tokens / 1e6 * c.get("price_in_per_m", 0)
                + monthly_output_tokens / 1e6 * c.get("price_out_per_m", 0))
    legacy_cost = monthly(cfg["legacy"])
    rows = []
    for c in cfg.get("candidates") or [cfg["candidate"]]:
        cost = monthly(c)
        rows.append({
            "candidate": c.get("name", c["model"]), "model": c["model"],
            "monthly_cost_usd": round(cost, 2),
            "monthly_saving_usd": round(legacy_cost - cost, 2),
            "annual_saving_usd": round((legacy_cost - cost) * 12, 2),
            "saving_pct": round(100 * (legacy_cost - cost) / legacy_cost, 1)
                          if legacy_cost else 0.0,
        })
    return {"legacy_model": cfg["legacy"]["model"],
            "legacy_monthly_cost_usd": round(legacy_cost, 2),
            "volume": {"input_tokens": monthly_input_tokens,
                       "output_tokens": monthly_output_tokens},
            "candidates": rows,
            "note": "Projection from config prices at stated volume; "
                    "self-deployed candidates must include infra cost."}

def budget_check(spent_usd, cfg):
    cap = (cfg.get("governance") or {}).get("migration_budget_usd")
    if cap is None:
        return {"ok": True, "spent_usd": round(spent_usd, 4), "cap_usd": None}
    return {"ok": spent_usd <= cap, "spent_usd": round(spent_usd, 4),
            "cap_usd": cap,
            "reason": None if spent_usd <= cap else
                      f"migration spend ${spent_usd:.2f} exceeds budget cap ${cap}"}

# ---------------- multi-model matrix ----------------
def comparison_matrix(cases, legacy, candidates, judge=None,
                      tolerance=0.02, min_judge=3.5):
    """N candidates vs legacy in one report. candidates: {name: provider}."""
    from .core import replay
    rows = {}
    for name, prov in candidates.items():
        rep = replay(cases, legacy, prov, judge=judge,
                     tolerance=tolerance, min_judge=min_judge)
        c = rep["candidate"]
        rows[name] = {
            "model": getattr(prov, "model", name), "gate": rep["gate"],
            "reasons": rep["reasons"], "pass_rate": c["pass_rate"],
            "pass_rate_ci95": rep["candidate_pass_rate_ci95"],
            "cost_usd": c["cost_usd"], "cost_delta_usd": rep["cost_delta_usd"],
            "avg_latency_ms": c["avg_latency_ms"], "judge": c["judge"],
        }
    passing = [n for n, r in rows.items() if r["gate"] == "PASS"]
    ranked = sorted(passing, key=lambda n: (rows[n]["cost_usd"],
                                            rows[n]["avg_latency_ms"]))
    return {"legacy_model": getattr(legacy, "model", "legacy"),
            "cases": len(cases), "candidates": rows,
            "passing": passing,
            "recommendation": ranked[0] if ranked else None,
            "recommendation_basis": "cheapest passing candidate, latency tiebreak"
                                    if ranked else "no candidate passed the gate"}

def format_matrix(matrix) -> str:
    lines = [f"Legacy: {matrix['legacy_model']}  ({matrix['cases']} golden cases)",
             f"{'candidate':<24} {'gate':<5} {'pass':>7} {'cost':>10} {'latency':>9}"]
    for name, r in matrix["candidates"].items():
        lines.append(f"{name:<24} {r['gate']:<5} {r['pass_rate']:>6.1%} "
                     f"${r['cost_usd']:>9.4f} {r['avg_latency_ms']:>7.0f}ms"
                     + (f"  ({'; '.join(r['reasons'])})" if r["reasons"] else ""))
    lines.append(f"Recommendation: {matrix['recommendation'] or 'none — no candidate passed'}"
                 f"  ({matrix['recommendation_basis']})")
    return "\n".join(lines)

# ---------------- drift detection ----------------
def drift_report(history, threshold=0.05):
    """history: [{ts, pass_rate, judge?{dim:avg}, model}] from scheduled
    re-replays. Flags score drops vs the first (baseline) run — the
    signature of a provider silently updating a model, or your own
    prompt/traffic drifting. Returns alerts list."""
    if len(history) < 2:
        return {"runs": len(history), "alerts": [],
                "note": "need >=2 re-replay runs to detect drift"}
    base, latest = history[0], history[-1]
    alerts = []
    drop = base["pass_rate"] - latest["pass_rate"]
    if drop > threshold:
        alerts.append({"kind": "pass_rate_drift", "baseline": base["pass_rate"],
                       "latest": latest["pass_rate"], "drop": round(drop, 4),
                       "model": latest.get("model")})
    for dim, v in (latest.get("judge") or {}).items():
        bv = (base.get("judge") or {}).get(dim)
        if bv is not None and bv - v > 0.3:
            alerts.append({"kind": "judge_drift", "dimension": dim,
                           "baseline": bv, "latest": v,
                           "model": latest.get("model")})
    return {"runs": len(history), "baseline_ts": base.get("ts"),
            "latest_ts": latest.get("ts"), "alerts": alerts,
            "drifted": bool(alerts)}

def record_drift_run(path, entry):
    entry = {"ts": time.time(), **entry}
    with open(path, "a") as f:
        f.write(json.dumps(entry) + "\n")
    return entry

def load_drift_history(path):
    if not os.path.exists(path): return []
    return [json.loads(l) for l in open(path) if l.strip()]

def send_webhook(url, payload, timeout=10):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status

# ---------------- human feedback loop ----------------
def feedback_agreement(records):
    """records: [{human: 'up'|'down'|1..5, judge: 1..5}] — how often the
    judge agrees with humans. Low agreement = fix the rubric before
    trusting gates."""
    pairs = []
    for r in records:
        h = r.get("human")
        if h in ("up", "down"):
            human_good = h == "up"
        elif isinstance(h, (int, float)):
            human_good = h >= 4
        else:
            continue
        if not isinstance(r.get("judge"), (int, float)):
            continue
        pairs.append((human_good, r["judge"] >= 3.5))
    if not pairs:
        return {"n": 0, "agreement": None,
                "note": "no paired human/judge records"}
    agree = sum(1 for h, j in pairs if h == j)
    return {"n": len(pairs), "agreement": round(agree / len(pairs), 4),
            "judge_too_lenient": sum(1 for h, j in pairs if j and not h),
            "judge_too_strict": sum(1 for h, j in pairs if h and not j)}

def grow_golden_from_failures(cases, feedback_records, redact=True):
    """Production failures become golden cases: records with thumbs-down
    or a human correction, matched to cases by id, appended as new
    regression cases (deduplicated)."""
    by_id = {c["id"]: c for c in cases}
    new = []
    for r in feedback_records:
        bad = r.get("human") == "down" or (
            isinstance(r.get("human"), (int, float)) and r["human"] <= 2)
        if not (bad or r.get("correction")):
            continue
        src = by_id.get(r.get("case_id") or r.get("id"))
        messages = (src or {}).get("messages") or r.get("messages")
        if not messages:
            continue
        case = {"id": f"prod-failure-{r.get('case_id') or r.get('id') or len(new)+1}",
                "messages": messages, "expect": dict((src or {}).get("expect") or {}),
                "source": "production-feedback"}
        if r.get("correction"):
            case["reference"] = r["correction"]
        if case["id"] not in by_id and all(c["id"] != case["id"] for c in new):
            new.append(case)
    return redact_obj(new) if redact else new
