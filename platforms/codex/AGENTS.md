## Codex

- The root session uses GPT-6 Astra medium; the user handles root exhaustion. Route every subagent, including read-only research and review, at the chosen model and effort, because an unset agent inherits the root. New native GPT-6 Luna subagents use max for short tasks only; retire each after its result and create a fresh one for the next short task. Use GPT-6.1 Sol medium for longer tasks and reuse its context for feedback and corrections. Never use a generic or model-unset agent, because it can inherit the root model.
- The `scout`, `mechanic` and `builder` agents in `~/.codex/agents/` carry these routes; their descriptions say when to use each.
- A user-named provider or model limits routes to those choices and their named fallbacks. On confirmed quota exhaustion or a verified dead route, switch only inside that set; if none remains, checkpoint and report. Standard speed only; no paid overages, because an overage spends unapproved money.
