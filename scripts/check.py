"""Run checks locally and in CI using the active uv environment.

`check.py` runs everything. `check.py lint`, `check.py test` and
`check.py native` run one part, as the separate CI jobs do. `--shard INDEX/COUNT`
runs one share of the tests. The native part is scripts/check_native.py.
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
NATIVE = (("scripts/check_native.py",),)
PARTS = {"lint": LINT, "native": NATIVE, "test": TEST, "all": LINT + NATIVE + TEST}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("part", nargs="?", choices=PARTS, default="all")
    parser.add_argument("--shard", default="1/1", metavar="INDEX/COUNT")
    arguments = parser.parse_args()

    root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment.setdefault("QT_QPA_PLATFORM", "offscreen")

    for check in PARTS[arguments.part]:
        command = [*check]
        if check[0] == "pytest":
            command += ["--shard", arguments.shard]

        # Modules run with -m; the native checks are a script in this repository.
        runner = [] if command[0].endswith(".py") else ["-m"]
        print(f"Running {' '.join(command)}", flush=True)
        result = subprocess.run(
            [sys.executable, *runner, *command],
            cwd=root,
            env=environment,
            check=False,
        )
        if result.returncode:
            return result.returncode

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
