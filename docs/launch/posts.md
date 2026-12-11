# Launch posts (drafts — owner posts, not auto-posted)

## X / Twitter
Switching LLM providers shouldn't feel like jumping without a parachute. 🪂

ModelParachute: golden-set replay → shadow traffic → judge gates →
canary 1→10→50→100% with auto-rollback. Works with self-hosted open
models (vLLM/Ollama) too.

`parachute demo` — 60 seconds, no API keys.
github.com/Sangeeth-Talluri/model-parachute

## Hacker News (Show HN)
Show HN: ModelParachute – switch LLM providers with a parachute

Teams fear model migrations because quality can regress silently.
ModelParachute replays your golden conversations on legacy vs candidate,
shadows live traffic (background copy, never slows users), judges the
shadow traces on grounding/policy/format/helpfulness, then ramps canary
traffic with sticky sessions and automatic rollback when gates breach.
Stdlib-first Python, MIT, demo runs offline with mock providers.

## LinkedIn
Every platform team I know has a model migration they're afraid to ship:
cheaper model, deprecation deadline, or open model on their own GPUs.
The fear isn't the switch — it's silent quality regression.

I built ModelParachute to make the switch provable: offline replay on
your real conversations, shadow traffic, judge-scored gates, and a
canary ramp that rolls itself back. Open source, MIT.
