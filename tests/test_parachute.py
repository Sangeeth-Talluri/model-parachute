import json, os, sys, tempfile, threading, time, unittest, urllib.request
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from modelparachute.providers import MockProvider, make_provider, Response
from modelparachute.core import (load_golden, import_logs, run_checks, replay,
    heuristic_judge, wilson_ci, sample_size_for_margin)
from modelparachute.gateway import Gateway, TraceStore, sticky_bucket
from modelparachute.ramp import Ramp, evaluate_traces
from modelparachute.cli import EXAMPLE_GOLDEN, main

class TestChecks(unittest.TestCase):
    def test_contains_and_json(self):
        case = EXAMPLE_GOLDEN[2]
        good = MockProvider(quality="good").complete(case["messages"])
        bad = MockProvider(quality="bad").complete(case["messages"])
        self.assertTrue(all(c["pass"] for c in run_checks(case, good)))
        self.assertFalse(all(c["pass"] for c in run_checks(case, bad)))
    def test_tool_call_check(self):
        case = {"id": "t", "messages": [], "expect": {"tool_calls": [{"name": "search"}]}}
        r = Response(text="", model="m", tool_calls=[{"name": "search"}])
        self.assertTrue(run_checks(case, r)[0]["pass"])
        r2 = Response(text="", model="m", tool_calls=[])
        self.assertFalse(run_checks(case, r2)[0]["pass"])
    def test_regex_and_not_contains(self):
        case = {"id": "t", "messages": [], "expect": {"regex": r"\d+", "not_contains": ["secret"]}}
        self.assertTrue(all(c["pass"] for c in run_checks(case, Response("42", "m"))))
        self.assertFalse(all(c["pass"] for c in run_checks(case, Response("secret", "m"))))

class TestReplay(unittest.TestCase):
    def test_gate_blocks_regression(self):
        rep = replay(EXAMPLE_GOLDEN, MockProvider(quality="good"),
                     MockProvider(quality="bad"), judge=heuristic_judge)
        self.assertEqual(rep["gate"], "FAIL")
        self.assertEqual(rep["candidate"]["passed"], 0)
    def test_gate_passes_equal(self):
        rep = replay(EXAMPLE_GOLDEN, MockProvider(quality="good"),
                     MockProvider(quality="good"), judge=heuristic_judge)
        self.assertEqual(rep["gate"], "PASS")
    def test_provider_error_is_failure_not_crash(self):
        class Boom(MockProvider):
            def complete(self, m, **k): raise RuntimeError("down")
        rep = replay(EXAMPLE_GOLDEN[:1], MockProvider(), Boom(), judge=None)
        self.assertEqual(rep["gate"], "FAIL")
        self.assertIn("down", rep["candidate"]["failures"][0]["error"])

class TestStats(unittest.TestCase):
    def test_wilson(self):
        lo, hi = wilson_ci(50, 100)
        self.assertLess(lo, 0.5); self.assertGreater(hi, 0.5)
        self.assertEqual(wilson_ci(0, 0), (0.0, 1.0))
    def test_sample_size(self):
        self.assertEqual(sample_size_for_margin(0.05), 385)
        self.assertLess(sample_size_for_margin(0.10), 385)

class TestGoldenIO(unittest.TestCase):
    def test_load_and_import(self):
        with tempfile.TemporaryDirectory() as d:
            logs = os.path.join(d, "logs.jsonl"); out = os.path.join(d, "g.jsonl")
            with open(logs, "w") as f:
                f.write(json.dumps({"messages": [{"role": "user", "content": "hi"}],
                                    "response": "hello"}) + "\n")
                f.write(json.dumps({"nope": 1}) + "\n")
            self.assertEqual(import_logs(logs, out), 1)
            cases = load_golden(out)
            self.assertEqual(cases[0]["reference"], "hello")

class TestGateway(unittest.TestCase):
    def _gw(self, d, pct=0):
        store = TraceStore(os.path.join(d, "t.db"))
        return Gateway(MockProvider("legacy", "good"), MockProvider("cand", "good"),
                       store, canary_pct=pct), store
    def test_shadow_traced_user_gets_legacy(self):
        with tempfile.TemporaryDirectory() as d:
            gw, store = self._gw(d, 0)
            out = gw.handle({"messages": [{"role": "user", "content": "capital of France?"}]}, "s1")
            self.assertEqual(out["parachute"]["route"], "legacy")
            self.assertIn("Paris", out["choices"][0]["message"]["content"])
            for _ in range(50):
                if store.count(): break
                time.sleep(0.05)
            rows = store.rows()
            self.assertEqual(rows[0]["shadow_model"], "cand")
            self.assertIn("Paris", rows[0]["shadow_response"])
    def test_canary_sticky(self):
        self.assertEqual(sticky_bucket("abc"), sticky_bucket("abc"))
        with tempfile.TemporaryDirectory() as d:
            gw, _ = self._gw(d, 100)
            self.assertEqual(gw.route("anyone"), "candidate")
            gw2, _ = self._gw(d, 0)
            self.assertEqual(gw2.route("anyone"), "legacy")
    def test_shadow_failure_never_breaks_user(self):
        class Boom(MockProvider):
            def complete(self, m, **k): raise RuntimeError("shadow down")
        with tempfile.TemporaryDirectory() as d:
            store = TraceStore(os.path.join(d, "t.db"))
            gw = Gateway(MockProvider("legacy", "good"), Boom("cand"), store, canary_pct=0)
            out = gw.handle({"messages": [{"role": "user", "content": "2+2?"}]}, "s")
            self.assertIn("4", out["choices"][0]["message"]["content"])
            for _ in range(50):
                if store.count(): break
                time.sleep(0.05)
            self.assertIn("shadow down", store.rows()[0]["shadow_error"])

class TestRamp(unittest.TestCase):
    GATES = {"grounding": 3.5, "policy": 4.0, "format": 3.5, "helpfulness": 3.5}
    def test_advance_block_rollback(self):
        with tempfile.TemporaryDirectory() as d:
            r = Ramp(os.path.join(d, "r.json"))
            moved, _ = r.advance({k: 5 for k in self.GATES}, self.GATES)
            self.assertTrue(moved); self.assertEqual(r.state["pct"], 1)
            moved, reasons = r.advance({k: 1 for k in self.GATES}, self.GATES)
            self.assertFalse(moved); self.assertEqual(r.state["pct"], 1)
            breached, _ = r.check_breach({k: 1 for k in self.GATES}, self.GATES)
            self.assertTrue(breached); self.assertEqual(r.state["pct"], 0)
            actions = [h["action"] for h in r.state["history"]]
            self.assertEqual(actions, ["advance", "advance_blocked", "rollback"])
    def test_evaluate_traces(self):
        rows = [{"id": 1, "request": json.dumps({"messages": [{"role": "user", "content": "capital of France?"}]}),
                 "response": "The capital of France is Paris.",
                 "shadow_response": "I cannot help with that."}]
        out = evaluate_traces(rows)
        self.assertEqual(out["sampled"], 1)
        self.assertEqual(out["shadow_win_rate"], 0.0)
        self.assertLess(out["shadow"]["helpfulness"], out["served"]["helpfulness"])

class TestProvidersAndCLI(unittest.TestCase):
    def test_make_provider_kinds(self):
        self.assertIsInstance(make_provider({"kind": "mock", "model": "m"}), MockProvider)
        p = make_provider({"kind": "openai-compat", "model": "llama",
                           "base_url": "http://localhost:11434/v1/"})
        self.assertEqual(p.base_url, "http://localhost:11434/v1")
    def test_cli_demo_and_init(self):
        self.assertEqual(main(["demo"]), 0)
        with tempfile.TemporaryDirectory() as d:
            cwd = os.getcwd(); os.chdir(d)
            try:
                self.assertEqual(main(["init"]), 0)
                self.assertTrue(os.path.exists("parachute.json"))
                self.assertTrue(os.path.exists("golden.jsonl"))
                self.assertEqual(main(["ramp", "status"]), 0)
            finally:
                os.chdir(cwd)

if __name__ == "__main__":
    unittest.main()
