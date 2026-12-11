"""parachute CLI: init, demo, replay, shadow, evaluate, ramp, report."""
from __future__ import annotations
import argparse, json, os, sys
from . import __version__
from .core import load_golden, import_logs, replay, format_report, heuristic_judge, llm_judge
from .providers import make_provider, MockProvider
from .gateway import Gateway, TraceStore, serve
from .ramp import Ramp, evaluate_traces, STEPS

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
    s = sub.add_parser("demo"); s.set_defaults(fn=cmd_demo)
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
    s.add_argument("--limit", type=int, default=1000); s.set_defaults(fn=cmd_ramp)
    s = sub.add_parser("report"); cfg(s); s.set_defaults(fn=cmd_report)
    args = p.parse_args(argv)
    return args.fn(args)

if __name__ == "__main__":
    sys.exit(main())
