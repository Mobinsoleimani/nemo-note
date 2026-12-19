#!/usr/bin/env python3
"""Zero-dependency test runner:  python tests/run_all.py

Discovers tests/test_*.py and runs every ``test_*`` function. The tests are
plain asserts so they run with any Python that has the project dependencies —
no pytest required (though `pytest tests/` also works if you have it).
"""
from __future__ import annotations

import importlib.util
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
TESTS_DIR = Path(__file__).resolve().parent


def load_module(path: Path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> int:
    passed = failed = 0
    failures: list[tuple[str, str, str]] = []

    for path in sorted(TESTS_DIR.glob("test_*.py")):
        print(f"\n{path.name}")
        module = load_module(path)
        for name in sorted(vars(module)):
            if not name.startswith("test_"):
                continue
            fn = getattr(module, name)
            if not callable(fn):
                continue
            try:
                fn()
                passed += 1
                print(f"  [PASS] {name}")
            except Exception:
                failed += 1
                failures.append((path.name, name, traceback.format_exc()))
                print(f"  [FAIL] {name}")

    print()
    for fname, tname, tb in failures:
        print(f"FAILED {fname}::{tname}\n{tb}")
    print(f"{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())