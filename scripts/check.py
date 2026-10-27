#!/usr/bin/env python3
"""Full project check in one command: `python3 scripts/check.py`.

Does three things (bpy is not available in a plain environment, so we test what we can):
  1. Compiles EVERY .py in mcmax/ - a syntax check that also covers the bpy modules.
  2. Lints with ruff (errors only), when ruff is installed.
  3. Runs the core tests (tests/) - they work without Blender.

`python3 scripts/check.py tests` runs the tests alone.

Returns a non-zero exit code on any failure (handy for CI and pre-commit).
Cross-platform, no external dependencies.
"""

import compileall
import glob
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def step_compile() -> bool:
    print("== Compiling mcmax/ (syntax, including bpy modules) ==")
    ok = compileall.compile_dir(
        os.path.join(REPO, "mcmax"), quiet=1, maxlevels=20, force=True
    )
    print("   OK" if ok else "   COMPILE ERROR")
    return bool(ok)


def step_tests() -> bool:
    print("== Core tests ==")
    # pytest if available, otherwise each test module's standalone runner (neither needs bpy).
    try:
        import pytest  # noqa: F401
        rc = subprocess.call([sys.executable, "-m", "pytest", "-q",
                              os.path.join(REPO, "tests")])
        return rc == 0
    except ImportError:
        ok = True
        for path in sorted(glob.glob(os.path.join(REPO, "tests", "test_*.py"))):
            ok = subprocess.call([sys.executable, path]) == 0 and ok
        return ok


def step_lint() -> bool:
    """ruff with the project's rules (pyproject.toml: errors only), when ruff is installed."""
    try:
        import ruff  # noqa: F401
    except ImportError:
        print("== Lint skipped (pip install ruff to enable) ==")
        return True
    print("== Lint (ruff) ==")
    rc = subprocess.call([sys.executable, "-m", "ruff", "check", "--quiet",
                          os.path.join(REPO, "mcmax"), os.path.join(REPO, "scripts"),
                          os.path.join(REPO, "tests")], cwd=REPO)
    print("   OK" if rc == 0 else "   LINT ERRORS")
    return rc == 0


def main() -> int:
    if sys.argv[1:] == ["tests"]:
        return 0 if step_tests() else 1
    results = [step_compile(), step_lint(), step_tests()]
    ok = all(results)
    print("\n" + ("ALL GREEN" if ok else "THERE ARE ERRORS"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
