"""Put the tool's root directory (the parent of this test/ dir) on sys.path so the
tests can `import sv_lint_fix_graph` directly. No Verilator / no API key needed."""
import sys
from pathlib import Path

TOOL_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOL_ROOT))
