"""Run checks locally and in CI using the active uv environment.

`check.py` runs everything. `check.py lint` and `check.py test` run one part,
as the separate CI jobs do.
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

LINT = (
    ("ruff", "check", "."),
    ("ruff", "format", "--check", "."),
    ("pyrefly", "check"),
)
TEST = (
    # One worker per logical CPU: "auto" counts physical cores, which hosted CI
    # runners report as one. Work stealing balances the few long virtual-disc
    # scenarios across workers.
    ("pytest", "-n", "logical", "--dist", "worksteal", "--durations=15"),
)
PARTS = {"lint": LINT, "test": TEST, "all": LINT + TEST}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("part", nargs="?", choices=PARTS, default="all")
    arguments = parser.parse_args()

    root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment.setdefault("QT_QPA_PLATFORM", "offscreen")

    for check in PARTS[arguments.part]:
        print(f"Running {' '.join(check)}", flush=True)
        result = subprocess.run(
            [sys.executable, "-m", *check],
            cwd=root,
            env=environment,
            check=False,
        )
        if result.returncode:
            return result.returncode

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
