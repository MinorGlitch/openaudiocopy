"""Run checks locally and in CI using the active uv environment."""

import os
import subprocess
import sys
from pathlib import Path


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment.setdefault("QT_QPA_PLATFORM", "offscreen")
    checks = (
        ("ruff", "check", "."),
        ("ruff", "format", "--check", "."),
        ("pyrefly", "check"),
        # Work stealing balances the few long virtual-disc scenarios across workers.
        ("pytest", "-n", "auto", "--dist", "worksteal"),
    )

    for check in checks:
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
