# 🪂 ModelParachute

**Switch models. Land safely.**

Every team wants to switch LLM providers — a cheaper model, a deprecation
deadline, an open model on your own GPUs. Nobody wants to find out from
users that quality quietly fell off a cliff.

ModelParachute is the migration confidence system: prove the new model on
your own conversations *before* it serves a single user, then ramp traffic
with gates that roll back automatically if quality slips.

```
  golden set ──► offline replay ──► gate? ──► shadow live traffic
  (your real        both models,      │        legacy answers users,
   conversations)   scored            │        candidate answers silently
                                      ▼
                              async judge evaluation
                              grounding · policy · format · helpfulness
                                      │
                                      ▼
                              canary 1% → 10% → 50% → 100%
                              sticky sessions · auto-rollback on breach
```

## 60-second try (no API keys)

```bash
pip install modelparachute   # or: git clone + python3 -m modelparachute
parachute demo
```

The demo runs a mock legacy model against a mock *regressed* candidate.
Watch the gate block it — then pass an equal candidate. That's the whole
idea in one screen.

## Real migration in 4 commands

```bash
parachute init                 # writes parachute.json + golden.jsonl
# edit parachute.json: legacy = current model, candidate = the new one
parachute replay               # 1. offline: golden set on both, scored, gated
parachute shadow               # 2. gateway: users on legacy, candidate in shadow
parachute evaluate             # 3. judge the shadow traces (sampled, async)
parachute ramp advance         # 4. gates decide: 1% → 10% → 50% → 100%
```

Point your app at `http://localhost:8790/v1` (OpenAI-compatible) during
shadow/canary. The shadow copy runs in the background — it can never slow
or break a user response. If live metrics breach your gates,
`parachute ramp advance` rolls back to 0% and audit-logs why.

## Works with the model you actually want to move to

| Candidate | Config |
|---|---|
| OpenAI / Groq / OpenRouter / Together | `kind: openai-compat`, provider base URL |
| **Self-deployed open models** (vLLM, Ollama, LM Studio) | `kind: openai-compat`, `base_url: http://localhost:11434/v1` |
| Anthropic | `kind: anthropic` |
| Gemini | `kind: gemini` |

Keys come from environment variables only — never config files, never logs.

## What gets scored

- **Deterministic checks** per golden case: `contains`, `not_contains`,
  regex, JSON schema (required keys + types), expected tool calls, length.
- **Judge rubric** (LLM-as-judge with your chosen judge model, or the
  built-in transparent heuristic offline): grounding, policy, format,
  helpfulness — each 1–5, each with its own gate.
- **Cost & latency deltas** side by side, from your configured prices.
- **Statistics, not vibes:** pass-rate 95% confidence intervals and
  sample-size guidance (~385 cases for ±5%). If the CI crosses your gate,
  the report tells you to widen the golden set instead of guessing.

## Golden set format

One JSON object per line — full multi-turn conversations:

```json
{"id": "refund-policy", "messages": [{"role": "system", "content": "Returns within 30 days with receipt."}, {"role": "user", "content": "Refund after 10 days with receipt?"}], "expect": {"contains": ["30 days"]}}
```

Already have chat logs? `parachute import logs.jsonl` converts them.

## How is this different?

- **Eval tools** score a model in a lab. ModelParachute scores the
  *migration*: legacy vs candidate, on your traffic, with a go/no-go gate.
- **Gateways/routers** switch traffic. ModelParachute decides *whether*
  switching is safe, ramps it, and rolls it back — the gateway is one
  small piece, not the product.
- **Feature flags** ramp percentages. ModelParachute ramps percentages
  *guarded by quality scores*, with sticky sessions so users don't flip
  models mid-conversation.

## Part of an open agent stack

By [Sangeeth Talluri](https://github.com/Sangeeth-Talluri) — alongside
[OpenAgentHarness](https://github.com/Sangeeth-Talluri/open-agent-harness)
(run agents), [OpenSoftwareFactory](https://github.com/Sangeeth-Talluri/open-software-factory)
(build software spec-gated), and OpenAgentEval (labelled eval claims).
ModelParachute guards the model swap underneath all of them.

## Roadmap

- Streaming pass-through in the gateway
- Pairwise judge mode (candidate vs legacy head-to-head)
- Drift alerts on a schedule (re-replay weekly, catch silent provider changes)
- Postgres trace store + hosted dashboard
- Prompt-variant migrations (same model, new prompt — same gates)

## Honest limits

- The heuristic judge is a transparent offline stand-in, not an LLM —
  use `--judge llm` for real migrations.
- Gateway is single-process; put it behind your load balancer for scale.
- A golden set is only as representative as the conversations in it.

MIT licensed. Issues and PRs welcome — especially golden-set recipes for
real workloads (support, RAG, agents with tools).
