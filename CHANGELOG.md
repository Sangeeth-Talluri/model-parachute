# Changelog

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
