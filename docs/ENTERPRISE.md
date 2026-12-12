# ModelParachute in the enterprise stack

## The real problem

Enterprises don't fear model switching because routing is hard. Routing is
solved. They fear it because **quality regression is silent**: the new model
answers, the dashboards stay green, and three weeks later support tickets
reveal the agent stopped calling the policy tool, or started refusing valid
refunds, or quietly got worse at JSON. Meanwhile providers deprecate models,
raise prices, and update models under the same name — so "never switch" is
not a strategy either.

A model switch touches four systems that already exist in most enterprises:

| Layer | Who owns it today | What it does well | What it cannot prove |
|---|---|---|---|
| LLM gateway | LiteLLM, Portkey, Kong AI Gateway, Cloudflare AI Gateway, OpenRouter, Bedrock/Azure routers | Routing, fallback, retries, rate limits, virtual keys, cost tracking | That the candidate is *as good* |
| Observability | LangSmith, Langfuse, Arize Phoenix, OTel backends | Traces, feedback, datasets, dashboards | A gated go/no-go decision |
| Evals | LangSmith/Langfuse evaluators, promptfoo, internal harnesses | Scoring outputs | Canary control, rollback, approvals |
| **Migration control plane** | **ModelParachute** | Golden replay, shadow comparison, trajectory gates, canary ramp with auto-rollback, approvals, audit, drift watch | — (it deliberately does not route or trace for you) |

Gateways are the routing layer: one governed API in front of every model,
with fallbacks, budgets and logs
([gateway landscape](https://www.bluenoseanalytics.com/blog/best-llm-gateway-software/),
[seven core gateway features](https://aiengineeringfromscratch.com/learn/infrastructure-and-production/ai-gateways)).
OpenRouter adds a hosted variant: a `models[]` priority array for model
fallbacks plus a `provider` object for which host serves a model — and it
bills the model that actually answered, so fallbacks must be tested like
primaries ([OpenRouter fallbacks](https://learn.openrouter.ai/courses/control-routing/model-fallbacks)).
Observability tools record runs/observations with feedback and export paths
([trace export reality](http://dev.to/tyler007/how-to-fine-tune-a-small-model-on-your-langfuse-or-langsmith-traces-ddi)),
and OpenTelemetry's GenAI semantic conventions give a vendor-neutral span
vocabulary — `chat <model>`, `execute_tool <tool>`, `gen_ai.*` attributes —
still Development status upstream, so importers must tolerate name drift
([OTel GenAI conventions](https://www.dynatrace.com/news/blog/opentelemetry-genai-semantic-conventions/)).

**ModelParachute sits beside gateway + observability, not instead of them.**
It consumes their exports, emits config for them, and owns the one decision
none of them own: *is it safe to move traffic, step by step, and can we prove
it afterwards?*

```
 humans ─┐                              ┌─ legacy model (cloud)
 agents ─┼─► your gateway ──────────────┤
 apps ───┘   (LiteLLM/OpenRouter/...)   └─ candidate (cloud or vLLM in your VPC)
                    │  traces/feedback            ▲ canary weights /
                    ▼                             │ fallback order
             LangSmith / Langfuse / OTel          │
                    │  exports                    │
                    ▼                             │
             ┌────────────────────────────────────┴───────────────┐
             │ ModelParachute — migration control plane           │
             │ golden replay · shadow · trajectory gates · judge  │
             │ canary ramp · approvals · audit · drift · savings  │
             └────────────────────────────────────────────────────┘
```

## Five enterprise scenarios

### (a) Cloud frontier → cheaper provider (cost migration)
Finance wants the support copilot off the flagship model. The risk is not
average quality, it is the long tail: policy answers, JSON contracts, refusal
behaviour. Flow: import LangSmith traces → golden set (PII-redacted) →
`parachute matrix` over 2–4 candidates → shadow behind the existing gateway →
canary 1→10→50→100 with judge gates → `parachute savings` projection attached
to the change request. Rollback is automatic on gate breach.

### (b) Cloud → self-deployed open model (data residency / sovereignty)
Regulated data cannot leave the VPC, so the candidate is Llama/Qwen on vLLM.
Same flow, plus: `provider.data_collection: deny` in the OpenRouter export
where relevant, redaction before traces become golden sets, and the savings
projection must carry GPU infra cost in the candidate price fields — the tool
labels it a projection, not a promise. Shadow traffic stays inside your
network when the candidate endpoint is internal.

### (c) Provider deprecation (forced migration)
The model you depend on gets a sunset date. The golden set you built for (a)
becomes the regression suite for the replacement; drift history proves what
"normal" looked like before the deadline pressure started. Approvals still
apply — forced does not mean ungoverned.

### (d) Agent system migration (tool-calling trajectories)
Agents fail differently: wrong tool, malformed arguments, loops, 40 steps for
a 3-step job, final answer fine but path broken (or unsafe). Output-only
evals miss all of it. Parachute scores trajectories: required tools in order,
forbidden tools, argument schemas, step/tool-call budgets, loop detection,
final-answer checks. Trajectories import from LangSmith tool runs, Langfuse
spans, and OTel `execute_tool` spans.

### (e) Humans + agents, mixed traffic
A human copilot and an autonomous agent share the gateway. Sticky-session
canary keeps a human's conversation on one side of the ramp; agent sessions
bucket by session id the same way. Human thumbs/corrections feed
`parachute feedback`: judge-vs-human agreement tells you whether your judge
rubric can be trusted at all, and production failures grow the golden set so
the same regression can never ship twice.

## Governance model

- **Environments** `dev / staging / prod` with approval thresholds
  (default: prod ramp steps ≥10% and staging ≥50% need a named approver).
- **Named approvers**, optional allowlist, self-approval forbidden by default
  — the migration owner cannot approve their own ramp.
- **Audit export** (JSON/JSONL): every advance/block/rollback with timestamp,
  environment, migration id, models — built for change-management review.
- **Budget cap** per migration; **savings projection** at stated volume.
- **PII redaction** (email, phone, SSN, card, API keys, bearer tokens, IPs)
  applied by default when traces become golden sets. Redaction is a safety
  net, not a compliance guarantee — review golden sets before sharing.
- **Data residency**: candidate endpoints are yours to place; shadow copies
  go only where you point them. Nothing in this tool phones home.

## Drift: the switch never really ends

Providers update models under stable names. `parachute drift record` on a
schedule (cron/CI) re-replays the golden set against the *current* model;
`parachute drift check` compares against baseline and exits non-zero (with
optional webhook) when pass rate or judge dimensions drop. This is the same
gate machinery pointed at time instead of at a candidate.

## Honest integration state

- **Exporters** (LiteLLM YAML, OpenRouter routing body, shadow headers) are
  generated config you review and apply through your change process.
  Parachute never pushes config to a live gateway. OpenRouter routes by
  priority, not percentage — the export says so; canary % is your session
  layer's decision.
- **Importers** (LangSmith runs, Langfuse observations, OTel GenAI spans)
  parse exported files, proven by fixture tests. Live API polling against
  those services is not claimed tested without keys.
- **Judge**: heuristic offline judge is a transparent stand-in; use
  `--judge llm` with a different model family than the candidate for real
  migrations, and check human agreement before trusting gates.
- **Gateway**: the built-in shadow/canary gateway is for teams without one.
  If you run LiteLLM/Kong/Portkey at scale, keep it — export config instead.
