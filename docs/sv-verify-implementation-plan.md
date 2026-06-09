# SV-Verify: SystemVerilog Coverage Automation — Implementation Plan

An autonomous system that raises the test coverage of a SystemVerilog design toward a
target (≥ 90%) with no human in the loop: it lints the RTL, fixes lint errors with an LLM,
runs simulation, measures coverage gaps, generates new tests to close them, re-simulates,
and repeats — escalating loudly if it gets stuck. Built as a suite of artifacts on the
**AI-Synapse** framework.

- **Target design:** OpenTitan RTL (a Verilator-simulable block first)
- **Coverage target (MVP):** ≥ 90% line + branch + toggle; SVA `cover property` as the functional proxy
- **Simulator (MVP):** open-source Verilator
- **Simulator (future):** VCS / Questa / Xcelium — required for UVM + covergroup functional coverage
- **Framework repos:** `github.com/JuanSync7/ai-synapse` (framework) · `github.com/JuanSync7/juansync-synapse` (adopter, reference style)

---

## 1. Framework primer (read first)

AI-Synapse organises work into four artifact types (a "kitchen" metaphor). Knowing the
difference is essential because every item below is one of these:

| Type | Metaphor | What it is | Judgment? | Key files |
|---|---|---|---|---|
| **Tool** | Equipment | Mechanical capability — a script/CLI wrapper/workflow. Deterministic. | None | `TOOL.md` + script |
| **Agent** | Cook | An LLM with a persona doing one focused reasoning task. Dispatched by skills; not user-invocable. | Yes | `<name>.md` (a prompt) |
| **Skill** | Recipe | A procedure that orchestrates tools and agents. Usually user-invocable (`/name`). | Procedural | `SKILL.md` + `EVAL.md` |
| **Protocol** | Kitchen rules | A cross-cutting contract everyone obeys (e.g. a failure schema). | — | `<name>.md` |

Rule of thumb when deciding a type: *deterministic mechanism* → tool; *the unit of
judgment* → agent; *the know-how that strings them together* → skill; *a shared convention*
→ protocol. A LangGraph workflow counts as a **tool** even though one of its nodes calls an
LLM — the graph itself is deterministic orchestration; the judgment is delegated to the
agent prompt inside that node.

Artifacts live under `src/<type>/<domain>/`. They are discovered via symlinks, validated by
a pre-commit hook (structural) and a gatekeeper skill (quality), and registered in
`registry/*_REGISTRY.md`. The `cortex` CLI drives scaffolding, validation, and testing.

---

## 2. Repository setup

Stand up a **new adopter repo** by bootstrapping from the framework, then add a hardware
verification domain. Do this once.

```bash
# Bootstrap from the framework (inherits cortex, scaffold, validate, gatekeeper, taxonomy, pre-commit)
git clone https://github.com/JuanSync7/ai-synapse.git sv-verify
cd sv-verify
git remote rename origin upstream          # keep ai-synapse upstream for framework updates
git remote add origin <your-new-repo-url>
make init                                   # git hooks + submodules

# Port the one reusable artifact: the autonomous iteration loop.
# Copy juansync-synapse/src/skills/optimization/auto-research/  ->  src/skills/optimization/auto-research/
```

Add the new domain to the taxonomy so the pre-commit hook accepts your artifacts:

- **`taxonomy/SKILL_TAXONOMY.md`** — add domains: `hdl`, `hdl.lint`, `hdl.coverage`, `hdl.testgen`. (Intents `debug`, `analyze`, `generate`, `improve`, `validate` already exist — reuse them.)
- **`taxonomy/TOOL_TAXONOMY.md`** — no change needed. Use existing domains `testing` ("test generation, scoring, coverage analysis") and `analysis`, with subdomain `hdl`, existing actions (`parser`, `validator`, `reporter`, `generator`, `automator`) and types (`wrapper`, `internal`).

Bundle the whole suite as `pathways/sv-verify.yaml` so it installs together with
`./cortex pathway install sv-verify`.

---

## 3. Artifact register — what to implement

Everything below lives under `src/.../hdl/`. **MVP** = build now (Verilator). **Future** =
deferred until a commercial simulator is available.

### 3.1 Tools (`src/tools/hdl/`)

| Tool | domain · action · type | Scope | Purpose |
|---|---|---|---|
| `sv-lint-run` | testing · parser · wrapper | MVP | Run Verilator `--lint-only`; return `[{file,line,rule,message}]` JSON |
| `sv-sim-run` | testing · automator · wrapper | MVP | Compile + simulate through a **backend adapter** (Verilator first); return `{exit_code, log_path, coverage_db_path, sim_backend}` |
| `sv-coverage-parse` | testing · parser · wrapper | MVP | Coverage DB → normalised gap-report JSON `{summary:{line_pct,branch_pct,toggle_pct,functional_pct}, gaps:[...]}` |
| `sv-threshold-check` | testing · validator · internal | MVP | Coverage % vs target → `DONE | ITERATE | ESCALATE` |
| `sv-diff-errors` | analysis · parser · internal | MVP | Compare two lint error lists → `{fixed, introduced, net_delta}` (cycle detection) |
| `sv-notify` | testing · reporter · internal | MVP | Emit structured failure notification (stdout JSON / file / webhook) |
| `sv-coverage-report` | testing · reporter · wrapper | MVP | Thin wrapper: `sv-sim-run` + `sv-coverage-parse` → human + machine report |
| `sv-lint-fix` | testing · automator · internal | MVP | **LangGraph workflow** driving the lint→repair→re-lint loop (see §4.1 and `sv_lint_fix_graph.py`) |

### 3.2 Agents (`src/agents/hdl/`)

| Agent | Dispatched by | Scope | Judgment task |
|---|---|---|---|
| `sv-lint-repair-agent` | `sv-lint-fix` (repair node) | MVP | Given a file + its lint errors, return the corrected file with the minimal, semantics-preserving change. Never alter functional intent. |
| `sv-gap-analysis-agent` | `sv-gap-analyze` | MVP | Given a gap report + RTL context, prioritise gaps and recommend an action per gap with a reasoning trace. |

### 3.3 Skills (`src/skills/hdl/`, plus reused loop)

| Skill | domain · intent | Scope | Purpose |
|---|---|---|---|
| `sv-gap-analyze` | hdl.coverage · analyze | MVP | Calls `sv-gap-analysis-agent`; validates every gap has an action `ADD_STIMULUS | ADD_COVER | ADD_ASSERTION | MANUAL_REVIEW`; returns prioritised list |
| `sv-test-gen` | hdl.testgen · generate | MVP | Generate directed stimulus (cocotb/C++/SV) + SVA `cover`/`assert property` (via bind file, no RTL edits) targeting gaps; compile-check and self-repair (max 3) |
| `auto-research` *(reused)* | optimization · improve | MVP | The autonomous outer loop. Driven by a `PROGRAM.md` whose metric is coverage % (see §4.2). Not rebuilt — configured. |

Optional: a thin user-invocable skill `sv-lint-fix` (hdl.lint · debug) that simply invokes
the `sv-lint-fix` tool, if you want a `/sv-lint-fix <path>` entry point.

### 3.4 Protocols (`src/protocols/hdl/`)

| Protocol | Scope | Purpose |
|---|---|---|
| `sv-fail-loudly` | MVP | Failure schema + severities (WARN/ERROR/FATAL) + notification channels. Failure types: `LINT_CYCLE`, `LINT_BUDGET_EXHAUSTED`, `LINT_REGRESSION`, `COMPILE_FAILURE`, `SIM_CRASH`, `COVERAGE_STALL`, `COVERAGE_BUDGET_EXHAUSTED`, `GENERATED_CODE_REGRESSION`, `BACKEND_UNAVAILABLE` |
| `sv-coverage-gate` | MVP | Target 90%; per-type weights (line 35% / branch 35% / toggle 15% / SVA-cover proxy 15%); per-type floor 70%; unreachable-bin exclusion policy |

### 3.5 Future artifacts (build only after a commercial simulator is available)

Skills `sv-constraint-gen`, `sv-uvm-seq-gen`, `sv-uvm-agent-gen`; agents
`sv-constraint-agent`, `sv-uvm-architect-agent`, `sv-assertion-agent`; a VCS/Questa/`dvsim`
adapter behind `sv-sim-run`/`sv-coverage-parse`; extend the gap-analyze vocabulary with
`ADD_CONSTRAINT | ADD_SEQUENCE | ADD_AGENT`; reweight `sv-coverage-gate` toward true
functional (covergroup) coverage.

---

## 4. Key architectural decisions

### 4.1 LangGraph for bounded inner loops (lint)

The lint-repair loop is a **LangGraph `StateGraph`** packaged as the internal tool
`sv-lint-fix`. Graph shape:

```
START → lint → assess ─┬─ clean ───────────► END
                       ├─ repair → lint  (loop)
                       └─ escalate → notify → END
```

- `lint` node calls `sv-lint-run`; `assess` node makes all decisions (clean? budget exhausted? cycle/stall?) and builds the escalation payload (LangGraph routers cannot mutate state, so bookkeeping must live in a node, not the router); `repair` node calls `sv-lint-repair-agent`; `escalate` node emits an `sv-fail-loudly` payload via `sv-notify`.
- All side effects are injected through a `Deps` object (`lint`/`repair`/`diff`/`notify`) so the graph is unit-testable with mocks — no Verilator and no API key needed for tests.
- Iteration budget is enforced in the `assess` node, not via LangGraph's `recursion_limit` (the recursion limit is only a backstop set well above the budget).
- Reference implementation: `sv_lint_fix_graph.py` (companion file). Requires `langgraph>=0.2`; real repair node uses `langchain-anthropic` + `ANTHROPIC_API_KEY`.

Use the framework's `langgraph-architect` skill to code-review the graph before the gatekeeper.

### 4.2 auto-research for the open-ended outer loop (coverage)

Do **not** build a bespoke coverage orchestrator. The reused `auto-research` skill is already
a robust modify → score → keep/revert → repeat loop (orchestrator + per-iteration subagent,
git as experiment tracker, stall detection, correctness guard). Express the coverage loop as
an `auto-research` `PROGRAM.md`:

| auto-research concept | SV-Verify binding |
|---|---|
| Mutable target | Generated stimulus / SVA bind files / cover statements (the DV files) |
| Immutable files | RTL under `rtl/` (never modified) + the scorer |
| Metric (numerical) | Aggregate coverage % from `sv-coverage-parse`; target 90% |
| Scorer | `sv-sim-run` → `sv-coverage-parse` → emit the number |
| Correctness guard | Existing tests still pass + no spurious assertion firings (fails the iteration if coverage rises but the design is broken) |
| Per-iteration change | One `sv-test-gen` call against the top-priority gap from `sv-gap-analyze` |
| Stop conditions | ≥ 90% reached · 10 iterations with no improvement · budget exhausted → escalate via `sv-fail-loudly` |

### 4.3 Backend-agnostic simulator seam

`sv-sim-run` and `sv-coverage-parse` hide the simulator behind an adapter and speak fixed
JSON contracts. Verilator is the first adapter; VCS/Questa adapters are stubbed. This is the
single decision that lets the Future UVM phase bolt on without redesigning the loop, the
gate, or fail-loudly. Build this seam carefully in Checkpoint 0.

---

## 5. Implementation checkpoints

Each checkpoint produces working, tested artifacts. **How to build any artifact (the same
loop every time):**

1. `/synapse-brainstorm` — pressure-test the artifact (also auto-creates a `feature/<type>/<name>` branch).
2. `./cortex scaffold <type> hdl <name>` — correct directory, frontmatter stub, registry row.
3. Write the body (`SKILL.md` recipe / `TOOL.md` + script / agent prompt).
4. `/write-skill-eval` — generate `EVAL.md` (≥ 5 prompts, binary pass/fail) for skills.
5. `/improve-skill` — score-fix-rescore until criteria pass.
6. `./cortex validate <path>` and `./cortex test <tool path>` — structural + tool tests.
7. `/synapse-gatekeeper` — APPROVE / REVISE / REJECT.
8. PR `feature/<type>/<name>` → `develop` → `main` with a `change_requests/` rationale file.

### Checkpoint 0 — Repo + backend-agnostic tool layer
**Build:** repo bootstrap (§2), `hdl` taxonomy, and the six core tools (`sv-lint-run`,
`sv-sim-run`, `sv-coverage-parse`, `sv-threshold-check`, `sv-diff-errors`, `sv-notify`) plus
the `sv-fail-loudly` skeleton. No LLM yet — prove each tool runs mechanically.
**How:** scaffold each as a `wrapper`/`internal` tool; give `sv-sim-run`/`sv-coverage-parse`
the adapter seam (`sim_backend` field; Verilator implemented, VCS/Questa stubbed).
**Done when:** each tool passes `./cortex test`; an unimplemented backend returns a clean
`BACKEND_UNAVAILABLE` escalation, not a crash; `sv-threshold-check` routes 75%→ITERATE,
95%→DONE.

### Checkpoint 1 — Lint → LLM fix loop (LangGraph)
**Build:** tool `sv-lint-fix` (the LangGraph workflow, §4.1) + agent `sv-lint-repair-agent`;
extend `sv-fail-loudly` with `LINT_CYCLE`, `LINT_BUDGET_EXHAUSTED`, `LINT_REGRESSION`.
**How:** start from `sv_lint_fix_graph.py`; wire the `Deps` seams to `sv-lint-run` /
`sv-diff-errors` / `sv-notify` and the repair agent prompt; write `test_sv_lint_fix.py` using
mock `Deps` (cover convergence, `LINT_CYCLE`, `LINT_BUDGET_EXHAUSTED`); review with
`langgraph-architect`.
**Done when:** single- and multi-error fixtures repair to clean; cycle and budget fixtures
escalate with the right FATAL type; tool tests pass.

### Checkpoint 2 — Simulation & coverage extraction
**Build:** harden `sv-coverage-parse` (Verilator LCOV; `unreachable_bin_filter`); add
`sv-sim-run` regression-merge mode; build `sv-coverage-report`.
**How:** point it at a small OpenTitan RTL block; normalise covergroup-free Verilator output
into the gap-report schema.
**Done when:** a real RTL block → gap report with line/branch/toggle populated and ≥ 1 gap;
threshold routing correct at 60/80/89/90/95%; merged regression coverage ≥ any single test.

### Checkpoint 3 — LLM gap analysis
**Build:** agent `sv-gap-analysis-agent` + skill `sv-gap-analyze`. Action vocabulary:
`ADD_STIMULUS | ADD_COVER | ADD_ASSERTION | MANUAL_REVIEW`.
**How:** feed the gap report + RTL context to the agent; the skill validates completeness
(every gap actioned) and non-empty reasoning per recommendation.
**Done when:** routing + priority-ordering fixtures pass; zero gaps left unactioned;
`EVAL.md` ≥ 5 prompts; gatekeeper APPROVE.

### Checkpoint 4 — Test generation
**Build:** skill `sv-test-gen` — one unified generator. Per action type, emit cocotb/C++/SV
directed stimulus, `cover property`, or `assert property` via bind file (no RTL edits);
compile-check via `sv-sim-run --elaboration-only`; self-repair loop (max 3). (The internal
compile-repair loop can itself be a small LangGraph workflow, mirroring §4.1.)
**Done when:** 100% of generated artifacts compile within ≤ 2 attempts; coverage delta ≥ 1
new bin on a fixture; no regressions to existing tests; assertions don't fire spuriously.

### Checkpoint 5 — Coverage loop (auto-research) + gate
**Build:** the `auto-research` `PROGRAM.md` (§4.2); finalise `sv-coverage-gate`; finalise
`sv-fail-loudly` (add `COVERAGE_STALL`, `COVERAGE_BUDGET_EXHAUSTED`,
`GENERATED_CODE_REGRESSION`, `COMPILE_FAILURE`, `SIM_CRASH`).
**How:** scorer = `sv-sim-run`→`sv-coverage-parse`; correctness guard = existing suite
passes; per-iteration change = one `sv-test-gen` call on the top `sv-gap-analyze` priority.
**Done when:** on a small RTL design the loop reaches ≥ 90% (Verilator-measurable) within
budget with zero human actions, or escalates loudly with a coverage snapshot. Treat 90% as a
target; the honest interim metric is "+X percentage points over baseline."

### Checkpoint 6 — OpenTitan RTL integration (Verilator)
**Build:** run the full loop on a real RTL-simulable OpenTitan block (`prim_fifo_sync` or
`gpio` RTL).
**Done when:** ≥ 10 pp over baseline or 90%, whichever first; RTL never modified (all changes
in DV/stimulus/bind files); ≥ 1 ESCALATE surfaced during the run; existing tests still pass.

### Future checkpoint — UVM + constrained-random (gated on commercial simulator)
Add the VCS/Questa/`dvsim` adapter behind the existing tool contracts, then build the Future
artifacts in §3.5. Because the outer loop is `auto-research` and the simulator is behind an
adapter, no MVP orchestration is redesigned — UVM is purely additive.

---

## 6. Dependency order

```
Checkpoint 0 (tools + adapter seam)
   ├─► Checkpoint 1 (lint-fix LangGraph)         [parallel after 0]
   └─► Checkpoint 2 (sim + coverage)
          └─► Checkpoint 3 (gap analysis)
                 └─► Checkpoint 4 (test generation)
                        └─► Checkpoint 5 (auto-research loop + gate)
                               └─► Checkpoint 6 (OpenTitan RTL)
                                      └┄► Future (UVM, gated on commercial simulator)
```

---

## 7. Definition of done (every artifact)

- [ ] Under `src/{tools,skills,agents,protocols}/hdl/` with the correct file (`TOOL.md` / `SKILL.md` / `.md`)
- [ ] Frontmatter taxonomy-valid: `domain`+`intent` (skills) or `domain`+`action`+`type` (tools)
- [ ] `description` is a routing contract (when it fires), not a workflow summary
- [ ] `EVAL.md` present for every skill (≥ 5 prompts, binary criteria)
- [ ] Registry row added in the matching `registry/*_REGISTRY.md`
- [ ] `./cortex validate` clean; tools pass `./cortex test`
- [ ] `/synapse-gatekeeper` verdict: APPROVE
- [ ] Branched `feature/<type>/<name>`; `change_requests/` rationale included; PR to `develop`

## 8. Open decisions

1. **Bootstrap source** — clone `ai-synapse` (clean) + port `auto-research` *(recommended)*, vs clone `juansync-synapse` wholesale (also gets the pipeline orchestrator).
2. **Commercial simulator** — the single gate for the entire UVM future.
3. **MVP target block** — `prim_fifo_sync` or `gpio` RTL (Verilator-simulable).
4. **Stimulus harness** — cocotb *(recommended; pairs with Verilator)* vs C++/SV testbench.
5. **LLM backend** — strong reasoning model for `sv-gap-analysis-agent` and `sv-test-gen`; faster model (default `sonnet`) for `sv-lint-repair-agent` and auto-research iteration subagents.

## 9. Companion files

- `sv_lint_fix_graph.py` — reference LangGraph implementation of the lint-fix tool (Checkpoint 1)
- `TOOL.md` — frontmatter + usage for the `sv-lint-fix` tool
