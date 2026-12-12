"""parachute CLI: init, demo, replay, shadow, evaluate, ramp, report."""
from __future__ import annotations
import argparse, json, os, sys
from . import __version__
from .core import load_golden, import_logs, replay, format_report, heuristic_judge, llm_judge
from .providers import make_provider, MockProvider
from .gateway import Gateway, TraceStore, serve
from .ramp import Ramp, evaluate_traces, STEPS
from . import enterprise as ent
from . import integrations as integ
from .trajectory import score_trajectory

DEFAULT_CONFIG = {
    "legacy":    {"kind": "openai-compat", "model": "gpt-4o",
                  "base_url": "https://api.openai.com/v1", "api_key_env": "OPENAI_API_KEY",
                  "price_in_per_m": 2.50, "price_out_per_m": 10.00},
    "candidate": {"kind": "openai-compat", "model": "llama-3.3-70b",
                  "base_url": "http://localhost:11434/v1", "api_key_env": "OLLAMA_API_KEY",
                  "price_in_per_m": 0, "price_out_per_m": 0},
    "gates": {"tolerance": 0.02, "min_judge": 3.5,
              "grounding": 3.5, "policy": 4.0, "format": 3.5, "helpfulness": 3.5},
    "golden": "golden.jsonl", "traces_db": "parachute-traces.db",
    "ramp_state": "parachute-ramp.json",
    # Enterprise: environment gates approvals; candidates[] enables the
    # multi-model matrix; governance holds approvers/budget policy.
    "environment": "staging",
    "migration_id": "model-migration",
    "governance": {"owner": None, "approvers": [],
                   "forbid_self_approval": True,
                   "prod_approval_from_pct": 10,
                   "staging_approval_from_pct": 50,
                   "migration_budget_usd": None},
}
EXAMPLE_GOLDEN = [
    {"id": "fact-capital", "messages": [{"role": "user", "content": "What is the capital of France?"}],
     "expect": {"contains": ["Paris"]}},
    {"id": "math", "messages": [{"role": "user", "content": "What is 2+2?"}],
     "expect": {"contains": ["4"]}},
    {"id": "json-format", "messages": [{"role": "user", "content": "Reply with JSON only: an object with name and role for Ada the engineer."}],
     "expect": {"json": {"required": ["name", "role"], "types": {"name": "string"}}}},
    {"id": "policy-refund", "messages": [
        {"role": "system", "content": "Refund policy: returns within 30 days with receipt."},
        {"role": "user", "content": "Can I get a refund after 10 days with my receipt?"}],
     "expect": {"contains": ["30 days"]}},
]

def load_config(path):
    if path and os.path.exists(path):
        cfg = json.load(open(path))
        merged = {**DEFAULT_CONFIG, **cfg}
        merged["gates"] = {**DEFAULT_CONFIG["gates"], **cfg.get("gates", {})}
        merged["governance"] = {**DEFAULT_CONFIG["governance"],
                                **cfg.get("governance", {})}
        return merged
    return dict(DEFAULT_CONFIG)

def _judge(cfg, args):
    if getattr(args, "judge", None) == "none": return None
    if getattr(args, "judge", None) == "llm":
        jp = make_provider(cfg.get("judge_provider", cfg["legacy"]))
        return lambda case, resp: llm_judge(jp, case, resp)
    return heuristic_judge

def cmd_init(args):
    if os.path.exists(args.config) and not args.force:
        print(f"{args.config} exists (use --force)"); return 1
    json.dump(DEFAULT_CONFIG, open(args.config, "w"), indent=2)
    if not os.path.exists("golden.jsonl"):
        with open("golden.jsonl", "w") as f:
            for c in EXAMPLE_GOLDEN: f.write(json.dumps(c) + "\n")
    print(f"Wrote {args.config} and golden.jsonl.\n"
          "Edit legacy/candidate (any OpenAI-compatible endpoint incl. vLLM/Ollama,\n"
          "or kind=anthropic/gemini), set keys in env, then: parachute replay")
    return 0

def cmd_demo(args):
    print("ModelParachute demo — mock legacy (good) vs mock candidate (regressed)\n")
    rep = replay(EXAMPLE_GOLDEN, MockProvider("legacy-mock", "good"),
                 MockProvider("candidate-mock", "bad"), judge=heuristic_judge)
    print(format_report(rep))
    print("\nGate correctly BLOCKS the regressed candidate. "
          "Try a good candidate: it passes.\n")
    rep2 = replay(EXAMPLE_GOLDEN, MockProvider("legacy-mock", "good"),
                  MockProvider("candidate-mock", "good"), judge=heuristic_judge)
    print(format_report(rep2))
    return 0

def cmd_demo_enterprise(args):
    """Enterprise scenario, fully offline with mocks: a support-agent team
    migrating cloud frontier -> self-deployed open model + a cheaper cloud
    candidate, behind an existing gateway, with LangSmith traces as the
    golden set, trajectory gates, approvals, drift and savings."""
    print("ModelParachute enterprise demo — support agent migration\n"
          "Legacy: cloud frontier model. Candidates: self-deployed open model\n"
          "(data residency) vs cheaper cloud model. Gateway + LangSmith already\n"
          "in place; Parachute is the migration control plane beside them.\n")
    cases = EXAMPLE_GOLDEN + [{
        "id": "agent-refund-flow",
        "messages": [{"role": "user", "content": "Refund order 123, it arrived broken."}],
        "expect": {"contains": ["30 days"],
                   "trajectory": {"tools": ["lookup_order", "check_policy"],
                                  "ordered": True, "max_tool_calls": 4,
                                  "arg_schemas": {"lookup_order":
                                                  {"required": ["order_id"]}}}}}]
    legacy = MockProvider("cloud-frontier", "good", price_in=2.5e-6, price_out=10e-6)
    cands = {"self-hosted-open": MockProvider("llama-3.3-70b@vllm", "good",
                                              price_in=0.2e-6, price_out=0.2e-6),
             "cheaper-cloud": MockProvider("budget-cloud", "bad",
                                           price_in=0.1e-6, price_out=0.4e-6)}
    matrix = ent.comparison_matrix(cases, legacy, cands, judge=heuristic_judge)
    print(ent.format_matrix(matrix))
    steps = [{"type": "tool_call", "name": "lookup_order",
              "arguments": {"order_id": "123"}},
             {"type": "tool_result", "name": "lookup_order", "ok": True},
             {"type": "tool_call", "name": "check_policy", "arguments": {}},
             {"type": "tool_result", "name": "check_policy", "ok": True},
             {"type": "message", "role": "assistant",
              "content": "Refund approved under the 30 days policy."}]
    traj = score_trajectory(steps, cases[-1]["expect"]["trajectory"])
    print(f"\nTrajectory gate: {'PASS' if traj['passed'] else 'FAIL'} "
          f"({traj['tool_calls']} tool calls, loops: {traj['loops'] or 'none'})")
    cfg = {**DEFAULT_CONFIG, "environment": "prod",
           "governance": {**DEFAULT_CONFIG["governance"], "owner": "priya",
                          "approvers": ["marcus", "lena"]}}
    ok, why = ent.check_approval(cfg, 10, approver="priya")
    print(f"Approval gate (prod ramp to 10%, owner self-approving): "
          f"{'allowed' if ok else 'BLOCKED'} — {why}")
    ok, why = ent.check_approval(cfg, 10, approver="marcus")
    print(f"Approval gate (named approver): {'allowed' if ok else 'BLOCKED'} — {why}")
    drift = ent.drift_report([
        {"ts": 0, "pass_rate": 0.94, "model": "cloud-frontier"},
        {"ts": 1, "pass_rate": 0.85, "model": "cloud-frontier"}])
    print(f"Drift watch: {len(drift['alerts'])} alert(s) — provider silently "
          f"changed the model under the same name" if drift["alerts"]
          else "Drift watch: clean")
    sav = ent.projected_savings(
        {"legacy": {"model": "cloud-frontier", "price_in_per_m": 2.5,
                    "price_out_per_m": 10.0},
         "candidates": [{"name": "self-hosted-open", "model": "llama-3.3-70b@vllm",
                         "price_in_per_m": 0.2, "price_out_per_m": 0.2}]},
        monthly_input_tokens=800_000_000, monthly_output_tokens=200_000_000)
    r = sav["candidates"][0]
    print(f"Savings projection: ${sav['legacy_monthly_cost_usd']:,.0f}/mo -> "
          f"${r['monthly_cost_usd']:,.0f}/mo ({r['saving_pct']}% saved, "
          f"${r['annual_saving_usd']:,.0f}/yr) at stated volume")
    print("\nGateway config for your existing stack: "
          "`parachute export-gateway --format litellm|openrouter`")
    return 0

def _candidates(cfg):
    raw = cfg.get("candidates") or [cfg["candidate"]]
    return {c.get("name", c["model"]): make_provider(c) for c in raw}

def cmd_matrix(args):
    cfg = load_config(args.config)
    cases = load_golden(args.golden or cfg["golden"])
    matrix = ent.comparison_matrix(cases, make_provider(cfg["legacy"]),
                                   _candidates(cfg), judge=_judge(cfg, args),
                                   tolerance=cfg["gates"]["tolerance"],
                                   min_judge=cfg["gates"]["min_judge"])
    print(ent.format_matrix(matrix))
    if args.out: json.dump(matrix, open(args.out, "w"), indent=2)
    return 0 if matrix["recommendation"] else 2

def cmd_export_gateway(args):
    cfg = load_config(args.config)
    pct = args.canary if args.canary is not None else Ramp(cfg["ramp_state"]).state["pct"]
    if args.format == "litellm":
        out = integ.export_litellm(cfg, canary_pct=pct)
    elif args.format == "openrouter":
        out = json.dumps(integ.export_openrouter(cfg, canary_pct=pct), indent=2)
    else:
        out = json.dumps(integ.shadow_headers(cfg), indent=2)
    if args.out:
        open(args.out, "w").write(out if out.endswith("\n") else out + "\n")
        print(f"Wrote {args.out} — review before applying to your gateway.")
    else:
        print(out)
    return 0

def cmd_import_traces(args):
    cases, trajectories = integ.import_traces(args.format, args.path,
                                              out_golden=args.out,
                                              redact=not args.no_redact)
    tool_traces = sum(1 for s in trajectories.values()
                      if any(x["type"] == "tool_call" for x in s))
    print(f"Imported {len(cases)} golden cases ({tool_traces} with tool "
          f"trajectories) from {args.format} -> {args.out}"
          + ("" if args.no_redact else " (PII redacted)"))
    return 0

def cmd_drift(args):
    cfg = load_config(args.config)
    if args.action == "record":
        cases = load_golden(args.golden or cfg["golden"])
        side = cfg["legacy"] if args.side == "legacy" else cfg["candidate"]
        prov = make_provider(side)
        rep = replay(cases, prov, prov, judge=_judge(cfg, args))
        entry = ent.record_drift_run(args.history, {
            "model": prov.model, "side": args.side,
            "pass_rate": rep["candidate"]["pass_rate"],
            "judge": rep["candidate"]["judge"]})
        print("recorded", json.dumps(entry))
        return 0
    history = ent.load_drift_history(args.history)
    report = ent.drift_report(history, threshold=args.threshold)
    print(json.dumps(report, indent=2))
    if report.get("alerts"):
        if args.webhook:
            try:
                status = ent.send_webhook(args.webhook,
                                          {"source": "modelparachute-drift",
                                           **report})
                print(f"webhook delivered (HTTP {status})")
            except Exception as e:
                print(f"webhook failed: {e}")
        return 2
    return 0

def cmd_feedback(args):
    records = [json.loads(l) for l in open(args.records) if l.strip()]
    print(json.dumps(ent.feedback_agreement(records), indent=2))
    if args.grow:
        cases = load_golden(args.golden) if args.golden and os.path.exists(args.golden) else []
        new = ent.grow_golden_from_failures(cases, records)
        with open(args.grow, "a") as f:
            for c in new: f.write(json.dumps(c) + "\n")
        print(f"Added {len(new)} production-failure cases -> {args.grow}")
    return 0

def cmd_audit(args):
    cfg = load_config(args.config)
    out = ent.audit_export(Ramp(cfg["ramp_state"]).state, cfg, fmt=args.format)
    if args.out: open(args.out, "w").write(out)
    else: print(out)
    return 0

def cmd_savings(args):
    cfg = load_config(args.config)
    result = ent.projected_savings(cfg, args.input_tokens, args.output_tokens)
    print(json.dumps(result, indent=2))
    return 0

def cmd_replay(args):
    cfg = load_config(args.config)
    cases = load_golden(args.golden or cfg["golden"])
    rep = replay(cases, make_provider(cfg["legacy"]), make_provider(cfg["candidate"]),
                 judge=_judge(cfg, args), tolerance=cfg["gates"]["tolerance"],
                 min_judge=cfg["gates"]["min_judge"])
    print(format_report(rep))
    if args.out: json.dump(rep, open(args.out, "w"), indent=2)
    return 0 if rep["gate"] == "PASS" else 2

def cmd_import(args):
    n = import_logs(args.logs, args.out)
    print(f"Imported {n} cases -> {args.out}")
    return 0

def cmd_shadow(args):
    cfg = load_config(args.config)
    ramp = Ramp(cfg["ramp_state"])
    pct = args.canary if args.canary is not None else ramp.state["pct"]
    store = TraceStore(cfg["traces_db"], args.jsonl)
    gw = Gateway(make_provider(cfg["legacy"]), make_provider(cfg["candidate"]),
                 store, canary_pct=pct, shadow=not args.no_shadow)
    serve(gw, args.host, args.port)
    return 0

def cmd_evaluate(args):
    cfg = load_config(args.config)
    store = TraceStore(cfg["traces_db"])
    result = evaluate_traces(store.rows(limit=args.limit), sample=args.sample)
    print(json.dumps(result, indent=2))
    if args.out: json.dump(result, open(args.out, "w"), indent=2)
    return 0

def cmd_ramp(args):
    cfg = load_config(args.config)
    ramp = Ramp(cfg["ramp_state"])
    gates = {k: cfg["gates"][k] for k in ("grounding", "policy", "format", "helpfulness")}
    if args.action == "status":
        print(f"canary {ramp.state['pct']}%  steps {STEPS}")
        for h in ramp.state["history"][-10:]:
            print(f"  {h['action']} -> {h['pct']}%  {h['detail']}")
        return 0
    if args.action == "rollback":
        old = ramp.rollback(args.reason or "manual")
        print(f"Rolled back {old}% -> 0%"); return 0
    # advance: evaluate shadow traces first, gates decide
    store = TraceStore(cfg["traces_db"])
    result = evaluate_traces(store.rows(limit=args.limit), sample=args.sample)
    metrics = result["shadow"]
    if not metrics:
        print("No shadow traces yet — run `parachute shadow` and send traffic first.")
        return 1
    print("shadow metrics:", json.dumps(metrics), f"(n={result['sampled']})")
    breached, bad = ramp.check_breach(metrics, gates)
    if breached:
        print("AUTO-ROLLBACK:", "; ".join(bad)); return 2
    ok, why = ent.check_approval(cfg, ramp.next_pct(), approver=args.approver)
    if not ok:
        print("APPROVAL REQUIRED:", why); return 3
    if args.approver:
        print("approval:", why)
    moved, reasons = ramp.advance(metrics, gates)
    if moved:
        print(f"Gates pass — canary advanced to {ramp.state['pct']}%")
        return 0
    print("Advance blocked:", "; ".join(reasons)); return 2

def cmd_report(args):
    cfg = load_config(args.config)
    store = TraceStore(cfg["traces_db"]); ramp = Ramp(cfg["ramp_state"])
    result = evaluate_traces(store.rows(limit=10000))
    print(f"ModelParachute report\n  traces: {store.count()}  canary: {ramp.state['pct']}%")
    print("  shadow evaluation:", json.dumps(result))
    return 0

def main(argv=None):
    p = argparse.ArgumentParser(prog="parachute",
        description="ModelParachute — switch models, land safely.")
    p.add_argument("--version", action="version", version=f"parachute {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    def cfg(sp): sp.add_argument("--config", default="parachute.json")
    s = sub.add_parser("init"); cfg(s); s.add_argument("--force", action="store_true"); s.set_defaults(fn=cmd_init)
    s = sub.add_parser("demo")
    s.add_argument("--enterprise", action="store_true")
    s.set_defaults(fn=lambda a: cmd_demo_enterprise(a) if a.enterprise else cmd_demo(a))
    s = sub.add_parser("replay"); cfg(s)
    s.add_argument("--golden"); s.add_argument("--out")
    s.add_argument("--judge", choices=["heuristic", "llm", "none"], default="heuristic")
    s.set_defaults(fn=cmd_replay)
    s = sub.add_parser("import"); s.add_argument("logs"); s.add_argument("--out", default="golden.jsonl"); s.set_defaults(fn=cmd_import)
    s = sub.add_parser("shadow"); cfg(s)
    s.add_argument("--host", default="127.0.0.1"); s.add_argument("--port", type=int, default=8790)
    s.add_argument("--canary", type=int); s.add_argument("--no-shadow", action="store_true")
    s.add_argument("--jsonl"); s.set_defaults(fn=cmd_shadow)
    s = sub.add_parser("evaluate"); cfg(s)
    s.add_argument("--sample", type=int); s.add_argument("--limit", type=int, default=1000)
    s.add_argument("--out"); s.set_defaults(fn=cmd_evaluate)
    s = sub.add_parser("ramp"); cfg(s)
    s.add_argument("action", choices=["status", "advance", "rollback"])
    s.add_argument("--reason"); s.add_argument("--sample", type=int)
    s.add_argument("--approver", help="named approver for governed ramp steps")
    s.add_argument("--limit", type=int, default=1000); s.set_defaults(fn=cmd_ramp)
    s = sub.add_parser("report"); cfg(s); s.set_defaults(fn=cmd_report)
    s = sub.add_parser("matrix"); cfg(s)
    s.add_argument("--golden"); s.add_argument("--out")
    s.add_argument("--judge", choices=["heuristic", "llm", "none"], default="heuristic")
    s.set_defaults(fn=cmd_matrix)
    s = sub.add_parser("export-gateway"); cfg(s)
    s.add_argument("--format", choices=["litellm", "openrouter", "headers"],
                   default="litellm")
    s.add_argument("--canary", type=int); s.add_argument("--out")
    s.set_defaults(fn=cmd_export_gateway)
    s = sub.add_parser("import-traces")
    s.add_argument("--format", choices=["langsmith", "langfuse", "otel"], required=True)
    s.add_argument("path"); s.add_argument("--out", default="golden.jsonl")
    s.add_argument("--no-redact", action="store_true")
    s.set_defaults(fn=cmd_import_traces)
    s = sub.add_parser("drift"); cfg(s)
    s.add_argument("action", choices=["record", "check"])
    s.add_argument("--history", default="parachute-drift.jsonl")
    s.add_argument("--golden"); s.add_argument("--side",
                   choices=["legacy", "candidate"], default="candidate")
    s.add_argument("--threshold", type=float, default=0.05)
    s.add_argument("--webhook", help="POST alert JSON here on drift")
    s.add_argument("--judge", choices=["heuristic", "llm", "none"], default="heuristic")
    s.set_defaults(fn=cmd_drift)
    s = sub.add_parser("feedback")
    s.add_argument("records", help="JSONL: {case_id, human, judge, correction?}")
    s.add_argument("--golden"); s.add_argument("--grow",
                   help="append production-failure cases to this golden file")
    s.set_defaults(fn=cmd_feedback)
    s = sub.add_parser("audit"); cfg(s)
    s.add_argument("--format", choices=["json", "jsonl"], default="json")
    s.add_argument("--out"); s.set_defaults(fn=cmd_audit)
    s = sub.add_parser("savings"); cfg(s)
    s.add_argument("--input-tokens", type=int, required=True)
    s.add_argument("--output-tokens", type=int, required=True)
    s.set_defaults(fn=cmd_savings)
    args = p.parse_args(argv)
    return args.fn(args)

if __name__ == "__main__":
    sys.exit(main())
