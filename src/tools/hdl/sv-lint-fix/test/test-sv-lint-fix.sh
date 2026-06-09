#!/bin/bash
# Hook/CI entrypoint for the sv-lint-fix tool tests (discovered by .githooks/pre-commit
# and `./cortex test`, which run test-*.sh files inside a tool's test/ dir).
#
# Runs the mock-based pytest suite. Skips cleanly (exit 0) when Python deps are not
# installed, so it never spuriously blocks a commit on a machine without langgraph
# (e.g. a Windows dev box). The real gate is the Linux workspace where deps exist.
set -uo pipefail
here="$(cd "$(dirname "$0")" && pwd)"

py="$(command -v python3 || command -v python || true)"
if [ -z "$py" ]; then
  echo "SKIP sv-lint-fix tests: no python interpreter on PATH"
  exit 0
fi
if ! "$py" -c "import langgraph, pytest" >/dev/null 2>&1; then
  echo "SKIP sv-lint-fix tests: langgraph/pytest not installed (pip install -r src/tools/hdl/sv-lint-fix/requirements.txt)"
  exit 0
fi

exec "$py" -m pytest "$here" -q
