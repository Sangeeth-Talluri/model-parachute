import json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from modelparachute.providers import MockProvider
from modelparachute.core import heuristic_judge
from modelparachute.cli import EXAMPLE_GOLDEN, main, DEFAULT_CONFIG
from modelparachute import enterprise as ent
from modelparachute import integrations as integ
from modelparachute.trajectory import score_trajectory, compare_trajectories, detect_loops

CFG = {
    "legacy": {"kind": "openai-compat", "model": "gpt-4o",
               "base_url": "https://api.openai.com/v1",
               "api_key_env": "OPENAI_API_KEY",
               "price_in_per_m": 2.5, "price_out_per_m": 10.0},
    "candidate": {"kind": "openai-compat", "model": "llama-3.3-70b",
                  "base_url": "http://vllm.internal:8000/v1",
                  "api_key_env": "VLLM_API_KEY",
                  "price_in_per_m": 0.2, "price_out_per_m": 0.2},
    "environment": "prod", "migration_id": "support-agent-2026",
    "governance": {"owner": "priya", "approvers": ["marcus", "lena"],
                   "forbid_self_approval": True,
                   "prod_approval_from_pct": 10,
                   "migration_budget_usd": 500},
}

class TestGatewayExporters(unittest.TestCase):
    def test_litellm_yaml(self):
        y = integ.export_litellm(CFG, canary_pct=10)
        self.assertIn("model_list:", y)
        self.assertIn("model_name: app-model", y)
        self.assertIn("model: gpt-4o", y)
        self.assertIn("model: openai/llama-3.3-70b", y)
        self.assertIn("api_base: http://vllm.internal:8000/v1", y)
        self.assertIn("api_key: os.environ/VLLM_API_KEY", y)
        self.assertIn("weight: 90", y); self.assertIn("weight: 10", y)
        self.assertIn("fallbacks:", y)
        self.assertNotIn("sk-", y)
    def test_openrouter_config(self):
        c = integ.export_openrouter(CFG, canary_pct=10)
        self.assertEqual(c["models"][0], "gpt-4o")  # legacy first below 100%
        self.assertEqual(c["provider"]["data_collection"], "deny")
        c100 = integ.export_openrouter(CFG, canary_pct=100)
        self.assertEqual(c100["models"][0], "llama-3.3-70b")
        self.assertIn("not percentage", c["_canary_note"])
    def test_shadow_headers_honest(self):
        h = integ.shadow_headers(CFG)
        self.assertEqual(h["x-parachute-shadow-model"], "llama-3.3-70b")
        self.assertIn("Verify", h["_note"])

LANGSMITH = [
    {"id": "r1", "trace_id": "t1", "run_type": "llm",
     "inputs": {"messages": [{"role": "user",
                              "content": "Refund for jane@example.com order 9"}]},
     "outputs": {"content": "Refund approved within 30 days."},
     "feedback": {"correctness": 1}},
    {"id": "r2", "trace_id": "t1", "run_type": "tool", "name": "lookup_order",
     "inputs": {"order_id": "9"}, "outputs": {"status": "delivered"}},
]
LANGFUSE = [
    {"id": "o1", "trace_id": "t2", "type": "GENERATION",
     "input": json.dumps({"messages": [{"role": "user", "content": "capital of France?"}]}),
     "output": "The capital of France is Paris.", "scores": {"quality": 5}},
    {"id": "o2", "trace_id": "t2", "type": "SPAN", "name": "search",
     "input": {"q": "paris"}, "level": "DEFAULT"},
]
OTEL = {"resourceSpans": [{"scopeSpans": [{"spans": [
    {"traceId": "abc", "spanId": "s1", "name": "chat gpt-4o",
     "attributes": {
         "gen_ai.operation.name": {"stringValue": "chat"},
         "gen_ai.provider.name": {"stringValue": "openai"},
         "gen_ai.request.model": {"stringValue": "gpt-4o"},
         "gen_ai.input.messages": {"stringValue": json.dumps(
             [{"role": "user", "content": "2+2?"}])},
         "gen_ai.output.messages": {"stringValue": json.dumps(
             [{"role": "assistant", "content": "2 + 2 = 4."}])}}},
    {"traceId": "abc", "spanId": "s2", "name": "execute_tool calculator",
     "attributes": {"gen_ai.operation.name": {"stringValue": "execute_tool"},
                    "gen_ai.tool.name": {"stringValue": "calculator"},
                    "gen_ai.tool.call.arguments": {"stringValue": '{"expr": "2+2"}'}}},
]}]}]}

class TestTraceImporters(unittest.TestCase):
    def _write(self, d, name, data, jsonl=False):
        p = os.path.join(d, name)
        with open(p, "w") as f:
            if jsonl:
                for r in data: f.write(json.dumps(r) + "\n")
            else:
                json.dump(data, f)
        return p
    def test_langsmith_with_trajectory_and_redaction(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._write(d, "runs.jsonl", LANGSMITH, jsonl=True)
            cases, traj = integ.import_traces("langsmith", p,
                                              out_golden=os.path.join(d, "g.jsonl"))
            self.assertEqual(len(cases), 1)
            self.assertEqual(cases[0]["expect"]["trajectory"]["tools"], ["lookup_order"])
            self.assertNotIn("jane@example.com", json.dumps(cases))
            self.assertIn("[REDACTED:email]", json.dumps(cases))
    def test_langfuse(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._write(d, "obs.json", LANGFUSE)
            cases, _ = integ.import_traces("langfuse", p)
            self.assertEqual(cases[0]["reference"],
                             "The capital of France is Paris.")
            self.assertEqual(cases[0]["expect"]["trajectory"]["tools"], ["search"])
    def test_otel_genai(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._write(d, "spans.json", OTEL)
            cases, _ = integ.import_traces("otel", p)
            self.assertEqual(len(cases), 1)
            self.assertEqual(cases[0]["model"], "gpt-4o")
            self.assertEqual(cases[0]["provider"], "openai")
            self.assertEqual(cases[0]["expect"]["trajectory"]["tools"], ["calculator"])

class TestTrajectory(unittest.TestCase):
    EXPECT = {"tools": ["lookup_order", "check_policy"], "ordered": True,
              "max_tool_calls": 4,
              "arg_schemas": {"lookup_order": {"required": ["order_id"],
                                               "types": {"order_id": "string"}}},
              "final_contains": ["30 days"]}
    GOOD = [{"type": "tool_call", "name": "lookup_order",
             "arguments": {"order_id": "9"}},
            {"type": "tool_result", "name": "lookup_order", "ok": True},
            {"type": "tool_call", "name": "check_policy", "arguments": {}},
            {"type": "message", "role": "assistant",
             "content": "Refund within 30 days."}]
    def test_good_passes(self):
        self.assertTrue(score_trajectory(self.GOOD, self.EXPECT)["passed"])
    def test_wrong_order_and_bad_args_fail(self):
        bad = [self.GOOD[2], {"type": "tool_call", "name": "lookup_order",
                              "arguments": {"order_id": 9}},
               {"type": "message", "role": "assistant", "content": "done"}]
        r = score_trajectory(bad, self.EXPECT)
        self.assertFalse(r["passed"])
        failed = [c["name"] for c in r["checks"] if not c["pass"]]
        self.assertIn("tool_order", failed)
        self.assertIn("arg_schema:lookup_order", failed)
    def test_loop_detection(self):
        steps = [{"type": "tool_call", "name": "search",
                  "arguments": {"q": "x"}}] * 3
        self.assertEqual(detect_loops(steps), ["search"])
        self.assertFalse(score_trajectory(steps, {})["passed"])
    def test_compare_regression(self):
        cmp = compare_trajectories(self.GOOD, self.GOOD[:1], self.EXPECT)
        self.assertTrue(cmp["regression"])

class TestGovernance(unittest.TestCase):
    def test_redaction(self):
        s = ent.redact_text("mail jane@example.com, call 555-123-4567, "
                            "ssn 123-45-6789, key sk-abcdefghijklmnop")
        for leak in ("jane@example.com", "555-123-4567", "123-45-6789",
                     "sk-abcdefghijklmnop"):
            self.assertNotIn(leak, s)
    def test_approvals(self):
        self.assertFalse(ent.check_approval(CFG, 10)[0])          # unnamed
        self.assertFalse(ent.check_approval(CFG, 10, "priya")[0]) # self
        self.assertFalse(ent.check_approval(CFG, 10, "bob")[0])   # not allowed
        self.assertTrue(ent.check_approval(CFG, 10, "marcus")[0])
        self.assertTrue(ent.check_approval(CFG, 1)[0])            # below gate
        dev = {**CFG, "environment": "dev"}
        self.assertTrue(ent.check_approval(dev, 100)[0])
    def test_audit_export(self):
        state = {"pct": 10, "history": [{"ts": 1700000000, "action": "advance",
                                         "pct": 10, "detail": {"policy": 5}}]}
        out = json.loads(ent.audit_export(state, CFG))
        e = out["events"][0]
        self.assertEqual(e["environment"], "prod")
        self.assertEqual(e["candidate_models"], ["llama-3.3-70b"])
        self.assertIn("T", e["iso"])
        self.assertEqual(len(ent.audit_export(state, CFG, "jsonl").strip().splitlines()), 1)
    def test_savings_and_budget(self):
        s = ent.projected_savings(CFG, 800_000_000, 200_000_000)
        self.assertEqual(s["legacy_monthly_cost_usd"], 4000.0)
        self.assertGreater(s["candidates"][0]["saving_pct"], 90)
        self.assertTrue(ent.budget_check(100, CFG)["ok"])
        self.assertFalse(ent.budget_check(600, CFG)["ok"])

class TestMatrixDriftFeedback(unittest.TestCase):
    def test_matrix_recommends_passing(self):
        m = ent.comparison_matrix(
            EXAMPLE_GOLDEN, MockProvider("legacy", "good"),
            {"good-cand": MockProvider("a", "good"),
             "bad-cand": MockProvider("b", "bad")}, judge=heuristic_judge)
        self.assertEqual(m["recommendation"], "good-cand")
        self.assertEqual(m["candidates"]["bad-cand"]["gate"], "FAIL")
        self.assertIn("good-cand", ent.format_matrix(m))
    def test_drift(self):
        clean = ent.drift_report([{"pass_rate": 0.9}, {"pass_rate": 0.89}])
        self.assertEqual(clean["alerts"], [])
        drifted = ent.drift_report([
            {"pass_rate": 0.94, "judge": {"policy": 4.8}, "model": "m"},
            {"pass_rate": 0.80, "judge": {"policy": 4.0}, "model": "m"}])
        kinds = [a["kind"] for a in drifted["alerts"]]
        self.assertIn("pass_rate_drift", kinds)
        self.assertIn("judge_drift", kinds)
    def test_feedback_agreement_and_growth(self):
        recs = [{"human": "up", "judge": 4.5}, {"human": "down", "judge": 4.8},
                {"human": "down", "judge": 2.0}]
        a = ent.feedback_agreement(recs)
        self.assertEqual(a["n"], 3); self.assertEqual(a["judge_too_lenient"], 1)
        cases = [{"id": "c1", "messages": [{"role": "user", "content": "hi a@b.co"}],
                  "expect": {}}]
        new = ent.grow_golden_from_failures(
            cases, [{"case_id": "c1", "human": "down",
                     "correction": "better answer"}])
        self.assertEqual(len(new), 1)
        self.assertEqual(new[0]["reference"], "better answer")
        self.assertNotIn("a@b.co", json.dumps(new))

class TestEnterpriseCLI(unittest.TestCase):
    def test_demo_enterprise(self):
        self.assertEqual(main(["demo", "--enterprise"]), 0)
    def test_export_and_import_cli(self):
        with tempfile.TemporaryDirectory() as d:
            cfgp = os.path.join(d, "parachute.json")
            json.dump(CFG, open(cfgp, "w"))
            out = os.path.join(d, "litellm.yaml")
            self.assertEqual(main(["export-gateway", "--config", cfgp,
                                   "--canary", "10", "--out", out]), 0)
            self.assertIn("weight: 10", open(out).read())
            runs = os.path.join(d, "runs.jsonl")
            with open(runs, "w") as f:
                for r in LANGSMITH: f.write(json.dumps(r) + "\n")
            golden = os.path.join(d, "g.jsonl")
            self.assertEqual(main(["import-traces", "--format", "langsmith",
                                   runs, "--out", golden]), 0)
            self.assertIn("lookup_order", open(golden).read())
            self.assertEqual(main(["savings", "--config", cfgp,
                                   "--input-tokens", "1000000",
                                   "--output-tokens", "1000000"]), 0)
            self.assertEqual(main(["audit", "--config", cfgp]), 0)
    def test_drift_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            hist = os.path.join(d, "drift.jsonl")
            ent.record_drift_run(hist, {"pass_rate": 0.95, "model": "m"})
            ent.record_drift_run(hist, {"pass_rate": 0.80, "model": "m"})
            self.assertEqual(main(["drift", "check", "--history", hist]), 2)

if __name__ == "__main__":
    unittest.main()
