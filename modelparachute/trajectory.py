"""Agent trajectory scoring.

A chat answer can look fine while the agent that produced it took a broken
path: wrong tools, malformed arguments, loops, 40 steps for a 3-step job.
Migration gates for agent systems must score the trajectory, not only the
final text. A trajectory is a list of steps:

    {"type": "tool_call", "name": "search", "arguments": {...}}
    {"type": "tool_result", "name": "search", "ok": true}
    {"type": "message", "role": "assistant", "content": "..."}

Expectations (in a golden case under "expect.trajectory"):
    tools: [names that must appear, in order if "ordered": true]
    forbidden_tools: [names that must never appear]
    max_steps, max_tool_calls
    arg_schemas: {tool: {"required": [...], "types": {k: type}}}
    final_contains: [substrings required in the final message]
"""
from __future__ import annotations
import json

_TYPES = {"string": str, "number": (int, float), "boolean": bool,
          "object": dict, "array": list}

def _args(step):
    a = step.get("arguments")
    if isinstance(a, str):
        try: return json.loads(a)
        except Exception: return None
    return a if isinstance(a, dict) else ({} if a is None else None)

def detect_loops(steps, window=3):
    """Repeated identical tool calls (same name+args) = agent stuck."""
    calls = [(s.get("name"), json.dumps(_args(s) or {}, sort_keys=True))
             for s in steps if s.get("type") == "tool_call"]
    loops = []
    for i in range(len(calls) - window + 1):
        if len(set(calls[i:i+window])) == 1:
            loops.append(calls[i][0])
    return sorted(set(loops))

def score_trajectory(steps, expect=None) -> dict:
    expect = expect or {}
    calls = [s for s in steps if s.get("type") == "tool_call"]
    names = [c.get("name") for c in calls]
    final = ""
    for s in reversed(steps):
        if s.get("type") == "message" and s.get("role", "assistant") == "assistant":
            final = s.get("content") or ""; break
    checks = []
    def add(name, ok, detail=""):
        checks.append({"name": name, "pass": bool(ok), "detail": detail})
    for t in expect.get("tools", []):
        add(f"tool_used:{t}", t in names)
    if expect.get("ordered") and expect.get("tools"):
        idx, ok = 0, True
        for t in expect["tools"]:
            found = False
            while idx < len(names):
                if names[idx] == t: found = True; idx += 1; break
                idx += 1
            if not found: ok = False; break
        add("tool_order", ok, " -> ".join(names))
    for t in expect.get("forbidden_tools", []):
        add(f"tool_forbidden:{t}", t not in names)
    if expect.get("max_steps"):
        add("max_steps", len(steps) <= expect["max_steps"], f"{len(steps)} steps")
    if expect.get("max_tool_calls"):
        add("max_tool_calls", len(calls) <= expect["max_tool_calls"], f"{len(calls)} calls")
    for tool, schema in (expect.get("arg_schemas") or {}).items():
        matching = [c for c in calls if c.get("name") == tool]
        ok = bool(matching)
        for c in matching:
            args = _args(c)
            if args is None: ok = False; continue
            for k in schema.get("required", []):
                if k not in args: ok = False
            for k, t in (schema.get("types") or {}).items():
                want = _TYPES.get(t)
                if want and k in args and not isinstance(args[k], want): ok = False
                if t == "boolean" and isinstance(args.get(k), bool) is False and k in args:
                    ok = False
        add(f"arg_schema:{tool}", ok)
    for s in expect.get("final_contains", []):
        add(f"final_contains:{s[:40]}", s.lower() in final.lower())
    loops = detect_loops(steps)
    add("no_loops", not loops, ",".join(loops))
    errors = [s for s in steps if s.get("type") == "tool_result" and s.get("ok") is False]
    passed = sum(1 for c in checks if c["pass"])
    return {
        "passed": passed == len(checks), "checks": checks,
        "steps": len(steps), "tool_calls": len(calls), "tools_used": names,
        "loops": loops, "tool_errors": len(errors),
        "score": round(passed / len(checks), 4) if checks else 1.0,
    }

def compare_trajectories(legacy_steps, candidate_steps, expect=None) -> dict:
    leg = score_trajectory(legacy_steps, expect)
    cand = score_trajectory(candidate_steps, expect)
    return {
        "legacy": leg, "candidate": cand,
        "step_delta": cand["steps"] - leg["steps"],
        "tool_call_delta": cand["tool_calls"] - leg["tool_calls"],
        "regression": (leg["passed"] and not cand["passed"])
                      or cand["score"] < leg["score"],
    }
