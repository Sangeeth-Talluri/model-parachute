# 🪂 ModelParachute

**Switch models. Land safely.**

Routing is solved — your gateway already switches traffic in one config line.
What nobody can prove is whether the new model is *as good*: on your
conversations, your agent trajectories, your policy answers. Quality
regression is silent, providers deprecate and silently update models, and
"never switch" stopped being a strategy.

ModelParachute is the **migration control plane** that sits beside your LLM
gateway and your observability stack. It owns the decision neither of them
owns: *is it safe to move traffic, step by step — and can we prove it
afterwards?*

```
 humans ─┐                             ┌─ legacy model (cloud)
 agents ─┼─► your gateway ─────────────┤
 apps ───┘   LiteLLM · OpenRouter      └─ candidate (cloud / vLLM in your VPC)
             Portkey · Kong · ...              ▲ canary weights, fallback order
                    │ traces + feedback        │ (exported config, you apply it)
                    ▼                          │
             LangSmith · Langfuse · OTel       │
                    │ exports                  │
                    ▼                          │
   ┌───────────────────────────────────────────┴──────────────────┐
   │ ModelParachute                                               │
   │ golden replay · shadow compare · trajectory gates · judge    │
   │ canary ramp + auto-rollback · approvals · audit · drift      │
   └──────────────────────────────────────────────────────────────┘
```

Full architecture, five enterprise scenarios (cost migration, data-residency
self-host, forced deprecation, agent trajectories, humans+agents), and the
governance model: **[docs/ENTERPRISE.md](docs/ENTERPRISE.md)**.

## 60-second try (no API keys)

```bash
pip install modelparachute   # or: git clone + python3 -m modelparachute
parachute demo               # gate blocks a regressed candidate, passes an equal one
parachute demo --enterprise  # support-agent migration: matrix, trajectory gate,
                             # approval gate, drift alert, savings projection
```

## Enterprise migration flow

```bash
# 1. Production reality becomes the test suite (PII redacted by default)
parachute import-traces --format langsmith runs.jsonl --out golden.jsonl
#    also: --format langfuse | otel   (OTel GenAI spans incl. execute_tool)

# 2. N candidates vs legacy in one gated report
parachute matrix               # pass rate + CI, judge, cost, latency, recommendation

# 3. Config for the gateway you already run — review, apply via change process
parachute export-gateway --format litellm --canary 10 --out litellm.yaml
parachute export-gateway --format openrouter --canary 10

# 4. Governed canary: named approver required in prod, audit-logged
parachute ramp advance --approver marcus
parachute audit --format jsonl --out audit.jsonl

# 5. After the switch: catch silent provider updates forever
parachute drift record         # schedule in cron/CI
parachute drift check --webhook https://hooks.example.com/alerts   # exit 2 on drift

# Human feedback closes the loop
parachute feedback feedback.jsonl --grow golden.jsonl
```

No gateway yet? `parachute shadow` runs a built-in OpenAI-compatible
shadow/canary gateway: users served by legacy, candidate copied in the
background (can never slow or break a response), sticky-session canary,
auto-rollback on gate breach.

## What gets scored

- **Deterministic checks**: contains / not-contains, regex, JSON schema,
  expected tool calls, length — per golden case.
- **Agent trajectories**: required tools in order, forbidden tools, argument
  schemas, step/tool-call budgets, loop detection, final-answer checks.
  Agents fail by path, not just by output.
- **Judge rubric**: grounding, policy, format, helpfulness (LLM judge or
  transparent heuristic offline), each with its own gate — plus
  judge-vs-human agreement so you know whether to trust the judge.
- **Statistics, not vibes**: Wilson confidence intervals, sample-size
  guidance, shadow win-rate with CI.
- **Cost governance**: per-migration budget cap, projected savings at stated
  volume (self-deployed candidates carry infra cost in price fields).

## Governance

Environments (`dev/staging/prod`) with approval thresholds, named approvers
with allowlists, self-approval forbidden by default, audit export for
change-management review, PII redaction before traces become golden sets.
Keys come from environment variables only. Nothing phones home; shadow
copies go only to endpoints you configure.

## Works with the model you actually want to move to

| Candidate | Config |
|---|---|
| OpenAI / Groq / OpenRouter / Together | `kind: openai-compat`, provider base URL |
| **Self-deployed open models** (vLLM, Ollama, LM Studio) | `kind: openai-compat`, your internal `base_url` |
| Anthropic | `kind: anthropic` |
| Gemini | `kind: gemini` |

Multiple candidates: add a `candidates[]` array (each with a `name`) for the
comparison matrix and multi-candidate gateway exports.

## How is this different?

- **Gateways** (LiteLLM, Portkey, Kong, OpenRouter) route and fall back.
  They cannot prove the candidate is as good. Parachute exports config *for*
  them instead of replacing them.
- **Observability** (LangSmith, Langfuse, Phoenix, OTel) traces and scores
  after the fact. Parachute imports their exports and turns them into a
  gated go/no-go decision with rollback.
- **Eval tools** score a model in a lab. Parachute scores the *migration*:
  legacy vs candidates, on your traffic, ramped under guard.

## Honest limits

- Exporters generate config you review and apply; Parachute never pushes to
  a live gateway. OpenRouter routes by priority, not percentage — the export
  says so plainly.
- Importers parse exported files (fixture-tested). Live API polling of
  LangSmith/Langfuse is not claimed tested without keys.
- Heuristic judge is an offline stand-in; use `--judge llm` (different model
  family than the candidate) for real migrations.
- Built-in gateway is single-process — teams at scale keep their gateway and
  use the exporters.
- PII redaction is a safety net, not a compliance guarantee. Review golden
  sets before sharing them.

## Roadmap

- Streaming pass-through in the built-in gateway
- Pairwise judge mode; scheduled drift as a service loop
- Postgres trace store + dashboard; prompt-variant migrations
- Live observability API polling (LangSmith/Langfuse) behind the same gates

## Part of an open agent stack

By [Sangeeth Talluri](https://github.com/Sangeeth-Talluri) — alongside
[OpenAgentHarness](https://github.com/Sangeeth-Talluri/open-agent-harness)
(run agents), [OpenSoftwareFactory](https://github.com/Sangeeth-Talluri/open-software-factory)
(build software spec-gated), and OpenAgentEval (labelled eval claims).
ModelParachute guards the model swap underneath all of them.

MIT licensed. Issues and PRs welcome — especially golden-set recipes and
trajectory expectations for real agent workloads.
