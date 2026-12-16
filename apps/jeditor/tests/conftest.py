from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
for candidate in (str(TESTS), str(ROOT)):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)
