# Changelog

## 0.2.0 — 2026-12-11
Enterprise rethink: ModelParachute as migration control plane beside your
gateway + observability stack (docs/ENTERPRISE.md — architecture, five
scenarios, governance model).
- Gateway exporters: LiteLLM YAML (weighted canary, fallbacks), OpenRouter
  routing body (models[] priority, data-collection guard, honest canary
  note), shadow headers. Generated config for review — never pushed live.
- Trace importers: LangSmith runs, Langfuse observations, OTel GenAI spans
  → golden sets + agent trajectories, PII-redacted by default.
- Trajectory scoring: tool order, forbidden tools, argument schemas,
  step budgets, loop detection, final-answer checks.
- Multi-model comparison matrix (N candidates vs legacy, recommendation).
- Drift detection: scheduled re-replay history, baseline comparison,
  exit-code + webhook alerts for silent provider updates.
- Human feedback: judge-vs-human agreement, golden-set growth from
  production failures/corrections.
- Governance: environments, named approvers (self-approval forbidden),
  audit export JSON/JSONL, budget caps, projected savings.
- `parachute demo --enterprise`: full offline enterprise scenario.
- 36 tests (was 16), fixture-proven integrations.

## 0.1.0 — 2026-12-11
- Golden-set offline replay with deterministic checks (contains, regex,
  JSON schema, tool calls), judge rubric gates, cost/latency deltas,
  Wilson confidence intervals and sample-size guidance.
- Shadow + canary gateway (OpenAI-compatible): sticky-session routing,
  background shadow copies that never touch the user path, SQLite/JSONL traces.
- Async sampled judge evaluation over shadow traces.
- Canary ramp state machine 0→1→10→50→100 with score gates,
  automatic rollback on breach, audit log.
- Providers: OpenAI-compatible (incl. self-deployed vLLM/Ollama),
  Anthropic, Gemini, deterministic mocks. Keys from env only.
- CLI: init, demo, replay, import, shadow, evaluate, ramp, report.
