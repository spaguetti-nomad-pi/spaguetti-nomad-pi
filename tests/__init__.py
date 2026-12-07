"""Tests for the whole repo. Standard library only: `python3 -m unittest` from the repo root."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Each app keeps its code in its own `src/`, inside a folder that is not a Python package.
for _src in sorted(ROOT.glob("apps/*/src")):
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))
