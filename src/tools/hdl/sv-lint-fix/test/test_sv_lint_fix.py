"""Mock-based tests for the sv-lint-fix LangGraph workflow.

These exercise the deterministic orchestration with injected `Deps` — no Verilator,
no API key. They run anywhere `langgraph` installs (including Windows).

Covered: convergence, LINT_CYCLE escalation, LINT_BUDGET_EXHAUSTED escalation,
the diff_errors identity, and that escalation fires notify exactly once.
"""

from sv_lint_fix_graph import Deps, diff_errors, run_lint_fix


# --------------------------------------------------------------------------- #
# Mock seams
# --------------------------------------------------------------------------- #
def _count_lint(content, path):
    """One error per remaining 'BUG' token."""
    n = content.count("BUG")
    return [{"file": path, "line": i, "rule": "EXAMPLE", "message": "seeded"} for i in range(n)]


def _fix_one(content, errors, path):
    return content.replace("BUG", "", 1)


def _introduce_bug(content, errors, path):
    return content + " BUG"  # never improves → stalls


def _noop_repair(content, errors, path):
    return content  # never changes anything → stalls, but no regression


class _Recorder:
    def __init__(self):
        self.payloads = []

    def __call__(self, payload):
        self.payloads.append(payload)


# --------------------------------------------------------------------------- #
# Tests
# --------------------------------------------------------------------------- #
def test_single_error_converges():
    notify = _Recorder()
    deps = Deps(lint=_count_lint, repair=_fix_one, diff=diff_errors, notify=notify)
    res = run_lint_fix("demo.sv", "BUG", deps, max_iterations=8)
    assert res["status"] == "clean"
    assert res["iteration"] == 1
    assert notify.payloads == []


def test_multi_error_converges():
    notify = _Recorder()
    deps = Deps(lint=_count_lint, repair=_fix_one, diff=diff_errors, notify=notify)
    res = run_lint_fix("demo.sv", "BUG BUG BUG", deps, max_iterations=8)
    assert res["status"] == "clean"
    assert res["iteration"] == 3
    assert notify.payloads == []


def test_cycle_escalates():
    notify = _Recorder()
    deps = Deps(lint=_count_lint, repair=_introduce_bug, diff=diff_errors, notify=notify)
    res = run_lint_fix("demo.sv", "BUG", deps, max_iterations=8, max_stall=2)
    assert res["status"] == "escalated"
    assert res["escalation"]["type"] == "LINT_CYCLE"
    assert res["escalation"]["severity"] == "FATAL"
    assert len(notify.payloads) == 1  # fail loudly, exactly once


def test_stall_with_noop_repair_escalates_as_cycle():
    notify = _Recorder()
    deps = Deps(lint=_count_lint, repair=_noop_repair, diff=diff_errors, notify=notify)
    res = run_lint_fix("demo.sv", "BUG", deps, max_iterations=8, max_stall=2)
    assert res["status"] == "escalated"
    assert res["escalation"]["type"] == "LINT_CYCLE"


def test_budget_exhausted_escalates():
    """A repair that fixes one bug but the file has more bugs than the budget allows."""
    notify = _Recorder()
    deps = Deps(lint=_count_lint, repair=_fix_one, diff=diff_errors, notify=notify)
    # 5 bugs but only 3 iterations of budget — never reaches clean.
    res = run_lint_fix("demo.sv", "BUG BUG BUG BUG BUG", deps, max_iterations=3, max_stall=99)
    assert res["status"] == "escalated"
    assert res["escalation"]["type"] == "LINT_BUDGET_EXHAUSTED"
    assert res["escalation"]["errors_remaining"] > 0
    assert len(notify.payloads) == 1


# --------------------------------------------------------------------------- #
# diff_errors identity
# --------------------------------------------------------------------------- #
def test_diff_errors_counts_fixed_and_introduced():
    prev = [
        {"file": "a.sv", "line": 1, "rule": "X", "message": "m"},
        {"file": "a.sv", "line": 2, "rule": "Y", "message": "m"},
    ]
    curr = [
        {"file": "a.sv", "line": 2, "rule": "Y", "message": "m"},   # survived
        {"file": "a.sv", "line": 3, "rule": "Z", "message": "m"},   # new
    ]
    d = diff_errors(prev, curr)
    assert d == {"fixed": 1, "introduced": 1, "net_delta": 0}
