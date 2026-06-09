"""
sv-lint-fix — LangGraph workflow for the autonomous SystemVerilog lint-repair loop.

Graph shape:

    START ──► lint ──► assess ──┬── clean ────────────► END
                                 ├── repair ──► lint  (loop)
                                 └── escalate ─► notify ─► END

Design notes
------------
* The loop logic is *deterministic orchestration* (a LangGraph StateGraph). The only
  "judgment" step is the repair node, which delegates to an LLM. That keeps the workflow
  itself mechanical and unit-testable — it maps to an ai-synapse internal TOOL.
* All side-effecting work is injected through `Deps` so the graph can be tested with
  mocks (no Verilator / no API key needed). The real wiring lives at the bottom.
* Routers in LangGraph cannot mutate state, so all bookkeeping (stall counting, budget
  checks, escalation payloads) happens in the `assess` node; the router only reads flags.

Requires: langgraph>=0.2 ; (optional) langchain-anthropic, anthropic for the real LLM node.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from typing import Callable, Literal, Optional, TypedDict

from langgraph.graph import START, END, StateGraph

# A single lint finding. Keyed by (file, line, rule) for delta computation.
LintError = dict  # {"file": str, "line": int, "rule": str, "message": str}


# --------------------------------------------------------------------------- #
# State
# --------------------------------------------------------------------------- #
class LintState(TypedDict, total=False):
    file_path: str
    content: str                 # current (possibly patched) source
    errors: list[LintError]      # findings from the most recent lint
    prev_errors: list[LintError] # findings from the lint before the last repair
    iteration: int
    max_iterations: int
    stall_count: int
    max_stall: int               # consecutive non-improving iterations tolerated
    status: Literal["running", "clean", "escalated"]
    escalation: Optional[dict]
    history: list[dict]


# --------------------------------------------------------------------------- #
# Injected dependencies (the seams that touch the outside world)
# --------------------------------------------------------------------------- #
@dataclass
class Deps:
    lint: Callable[[str, str], list[LintError]]                 # (content, path) -> errors   [sv-lint-run]
    repair: Callable[[str, list[LintError], str], str]          # (content, errors, path) -> patched content [sv-lint-repair-agent]
    diff: Callable[[list[LintError], list[LintError]], dict]    # (prev, curr) -> {fixed, introduced, net_delta} [sv-diff-errors]
    notify: Callable[[dict], None]                              # (payload) -> None   [sv-notify / sv-fail-loudly]


# --------------------------------------------------------------------------- #
# Nodes
# --------------------------------------------------------------------------- #
def _lint_node(state: LintState, deps: Deps) -> dict:
    errors = deps.lint(state["content"], state["file_path"])
    return {"errors": errors}


def _assess_node(state: LintState, deps: Deps) -> dict:
    """All decision bookkeeping happens here so the router stays pure."""
    errors = state["errors"]

    # 1. Done?
    if not errors:
        return {"status": "clean"}

    # 2. Budget exhausted?
    if state["iteration"] >= state["max_iterations"]:
        return {
            "status": "escalated",
            "escalation": _fail(
                "LINT_BUDGET_EXHAUSTED",
                f"Did not converge within {state['max_iterations']} iterations.",
                state,
            ),
        }

    # 3. Cycle / regression? Compare this lint to the previous one.
    stall = state.get("stall_count", 0)
    prev = state.get("prev_errors")
    if prev is not None:
        delta = deps.diff(prev, errors)
        stall = stall + 1 if delta["net_delta"] <= 0 else 0
        if delta["introduced"] > delta["fixed"]:
            # Net-new errors introduced — surface as its own failure type but keep counting.
            pass
    if stall >= state.get("max_stall", 2):
        return {
            "status": "escalated",
            "stall_count": stall,
            "escalation": _fail(
                "LINT_CYCLE",
                f"No net progress for {stall} consecutive iterations ({len(errors)} errors remain).",
                state,
            ),
        }

    return {"status": "running", "stall_count": stall}


def _repair_node(state: LintState, deps: Deps) -> dict:
    patched = deps.repair(state["content"], state["errors"], state["file_path"])
    return {
        "content": patched,
        "prev_errors": state["errors"],          # baseline for the next assess
        "iteration": state["iteration"] + 1,
        "history": state.get("history", [])
        + [{"iteration": state["iteration"], "errors": len(state["errors"])}],
    }


def _escalate_node(state: LintState, deps: Deps) -> dict:
    deps.notify(state["escalation"])             # fail LOUDLY
    return {}


def _route(state: LintState) -> Literal["clean", "repair", "escalate"]:
    status = state["status"]
    if status == "clean":
        return "clean"
    if status == "escalated":
        return "escalate"
    return "repair"


def _fail(failure_type: str, message: str, state: LintState) -> dict:
    """sv-fail-loudly payload schema."""
    return {
        "severity": "FATAL",
        "type": failure_type,
        "iteration": state["iteration"],
        "file": state["file_path"],
        "errors_remaining": len(state.get("errors", [])),
        "message": message,
        "suggested_action": "Human review required — the loop could not self-repair this file.",
    }


# --------------------------------------------------------------------------- #
# Graph factory
# --------------------------------------------------------------------------- #
def build_lint_fix_graph(deps: Deps):
    g = StateGraph(LintState)
    g.add_node("lint", lambda s: _lint_node(s, deps))
    g.add_node("assess", lambda s: _assess_node(s, deps))
    g.add_node("repair", lambda s: _repair_node(s, deps))
    g.add_node("escalate", lambda s: _escalate_node(s, deps))

    g.add_edge(START, "lint")
    g.add_edge("lint", "assess")
    g.add_conditional_edges(
        "assess", _route, {"clean": END, "repair": "repair", "escalate": "escalate"}
    )
    g.add_edge("repair", "lint")   # the loop
    g.add_edge("escalate", END)
    return g.compile()


def run_lint_fix(
    file_path: str,
    content: str,
    deps: Deps,
    max_iterations: int = 8,
    max_stall: int = 2,
) -> LintState:
    app = build_lint_fix_graph(deps)
    initial: LintState = {
        "file_path": file_path,
        "content": content,
        "iteration": 0,
        "max_iterations": max_iterations,
        "stall_count": 0,
        "max_stall": max_stall,
        "history": [],
    }
    # recursion_limit must exceed nodes-per-iteration * iterations; our own budget is the real guard.
    return app.invoke(initial, config={"recursion_limit": max_iterations * 4 + 10})


# --------------------------------------------------------------------------- #
# Real adapters (wire these in production)
# --------------------------------------------------------------------------- #
_VERILATOR_LINE = re.compile(r"%(Warning|Error)(?:-([A-Z0-9_]+))?:\s*([^:]+):(\d+):\d+:\s*(.*)")


def verilator_lint(content: str, file_path: str) -> list[LintError]:
    """sv-lint-run adapter. Writes content to file_path then runs Verilator --lint-only."""
    with open(file_path, "w") as fh:
        fh.write(content)
    proc = subprocess.run(
        ["verilator", "--lint-only", "-Wall", file_path],
        capture_output=True, text=True,
    )
    errors: list[LintError] = []
    for line in proc.stderr.splitlines():
        m = _VERILATOR_LINE.match(line.strip())
        if m:
            _sev, rule, fname, lineno, msg = m.groups()
            errors.append({"file": fname, "line": int(lineno), "rule": rule or "", "message": msg})
    return errors


def diff_errors(prev: list[LintError], curr: list[LintError]) -> dict:
    """sv-diff-errors adapter. Identity = (file, line, rule)."""
    def key(e): return (e["file"], e["line"], e["rule"])
    prev_set, curr_set = {key(e) for e in prev}, {key(e) for e in curr}
    fixed = len(prev_set - curr_set)
    introduced = len(curr_set - prev_set)
    return {"fixed": fixed, "introduced": introduced, "net_delta": fixed - introduced}


def stdout_notify(payload: dict) -> None:
    """sv-notify adapter — emits structured JSON so a failure is impossible to miss."""
    print("SV-LINT-FIX ESCALATION:\n" + json.dumps(payload, indent=2))


def make_anthropic_repair(model: str = "claude-sonnet-4-6", system_prompt: Optional[str] = None):
    """sv-lint-repair-agent adapter — the LLM-in-the-loop repair node.

    The system prompt is the *agent definition*: minimal, semantics-preserving repairs only.
    """
    from langchain_anthropic import ChatAnthropic   # imported lazily so mocks need no SDK
    from langchain_core.messages import SystemMessage, HumanMessage

    system_prompt = system_prompt or (
        "You are a SystemVerilog lint-repair agent. Given a file and its Verilator lint "
        "errors, return the FULL corrected file. Make the minimal change that clears each "
        "error. NEVER change functional intent. Output only the SystemVerilog inside a "
        "```systemverilog code block."
    )
    llm = ChatAnthropic(model=model, temperature=0, max_tokens=8192)

    def repair(content: str, errors: list[LintError], file_path: str) -> str:
        err_text = "\n".join(f"- {e['file']}:{e['line']} [{e['rule']}] {e['message']}" for e in errors)
        msg = llm.invoke([
            SystemMessage(content=system_prompt),
            HumanMessage(content=f"File: {file_path}\n\nLint errors:\n{err_text}\n\nSource:\n```systemverilog\n{content}\n```"),
        ])
        m = re.search(r"```(?:systemverilog|verilog|sv)?\n(.*?)```", msg.content, re.DOTALL)
        return m.group(1) if m else msg.content

    return repair


# --------------------------------------------------------------------------- #
# Demo with mocks — proves convergence and LINT_CYCLE escalation, no tools needed.
# Run:  python sv_lint_fix_graph.py
# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    # Scenario A: converges — each repair clears one error.
    def converging_lint(content, path):
        n = content.count("BUG")
        return [{"file": path, "line": i, "rule": "EXAMPLE", "message": "seeded"} for i in range(n)]

    def converging_repair(content, errors, path):
        return content.replace("BUG", "", 1)  # fix exactly one per iteration

    deps_ok = Deps(lint=converging_lint, repair=converging_repair, diff=diff_errors, notify=stdout_notify)
    res = run_lint_fix("demo.sv", "BUG BUG BUG", deps_ok, max_iterations=8)
    print("Scenario A:", res["status"], "after", res["iteration"], "iterations\n")

    # Scenario B: pathological — repair always introduces a fresh error → LINT_CYCLE.
    def cycling_repair(content, errors, path):
        return content + " BUG"  # never improves

    deps_bad = Deps(lint=converging_lint, repair=cycling_repair, diff=diff_errors, notify=stdout_notify)
    res = run_lint_fix("demo.sv", "BUG", deps_bad, max_iterations=8, max_stall=2)
    print("Scenario B:", res["status"], "-", res["escalation"]["type"])
