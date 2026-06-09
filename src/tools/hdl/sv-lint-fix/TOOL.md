---
name: sv-lint-fix
description: "LangGraph workflow that autonomously repairs SystemVerilog lint errors — lint, LLM-repair, re-lint loop with cycle detection, iteration budget, and fail-loudly escalation."
domain: testing
subdomain: hdl
action: automator
type: internal
tags: [systemverilog, verilator, lint, langgraph, repair-loop, fail-loudly]
---

# sv-lint-fix

A LangGraph `StateGraph` that drives the autonomous lint-repair loop. Ships its own code
(`sv_lint_fix_graph.py`) — this is an **internal** tool: the graph orchestration is
deterministic and unit-testable; only the `repair` node delegates judgment to an LLM.

## Graph

```
START → lint → assess ─┬─ clean ───────────► END
                       ├─ repair → lint  (loop)
                       └─ escalate → notify → END
```

- **lint** — runs `sv-lint-run` (Verilator `--lint-only`) → structured error list
- **assess** — done? / budget exhausted? / cycle (no net progress for N iters)? Sets routing flag + escalation payload. (All bookkeeping lives here because LangGraph routers cannot mutate state.)
- **repair** — calls the `sv-lint-repair-agent` prompt via the Anthropic API → patched file
- **escalate** — emits an `sv-fail-loudly` FATAL payload via `sv-notify`

## Dependency seams (injected via `Deps`)

| Seam | Backed by | ai-synapse artifact |
|---|---|---|
| `lint`   | `verilator_lint`          | tool `sv-lint-run` |
| `repair` | `make_anthropic_repair`   | agent `sv-lint-repair-agent` (its system prompt) |
| `diff`   | `diff_errors`             | tool `sv-diff-errors` |
| `notify` | `stdout_notify`           | tool `sv-notify` + protocol `sv-fail-loudly` |

Because every side effect is injected, `./cortex test` runs the graph with mocks — no
Verilator install and no API key required (see the `__main__` demo).

## Invoke

```python
from sv_lint_fix_graph import run_lint_fix, Deps, verilator_lint, diff_errors, stdout_notify, make_anthropic_repair

deps = Deps(
    lint=verilator_lint,
    repair=make_anthropic_repair(model="claude-sonnet-4-6"),
    diff=diff_errors,
    notify=stdout_notify,
)
result = run_lint_fix("hw/ip/foo/rtl/foo.sv", open("foo.sv").read(), deps, max_iterations=8)
# result["status"] in {"clean", "escalated"}; result["content"] is the repaired source
```

## Config

- `max_iterations` (default 8) — hard budget; escalates `LINT_BUDGET_EXHAUSTED`
- `max_stall` (default 2) — consecutive non-improving iterations before `LINT_CYCLE`
- repair `model` — default `claude-sonnet-4-6` (lint repair is well-scoped; no need for a frontier model)

## Requires

`langgraph>=0.2`, and for the real repair node `langchain-anthropic` + `ANTHROPIC_API_KEY`.
