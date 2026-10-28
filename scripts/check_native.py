"""Run C++ kernel arithmetic and bounds checks under address/undefined sanitizers."""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path


def main() -> None:
    root = Path(__file__).resolve().parents[1] / "native" / "audio-kernels"
    compiler = shutil.which(os.environ.get("CXX", "c++"))
    if compiler is None:
        raise RuntimeError("A C++20 compiler is required for native sanitizer checks")
    with tempfile.TemporaryDirectory(prefix="oac-native-check-") as directory:
        executable = Path(directory) / "kernel-check"
        subprocess.run(
            [
                compiler,
                "-std=c++20",
                "-O1",
                "-g",
                "-Wall",
                "-Wextra",
                "-Wconversion",
                "-fsanitize=address,undefined",
                "-fno-sanitize-recover=all",
                "-fno-omit-frame-pointer",
                "-pthread",
                "-I",
                str(root / "src"),
                str(root / "src" / "accuraterip.cpp"),
                str(root / "src" / "syndromes.cpp"),
                str(root / "src" / "repair.cpp"),
                str(root / "src" / "pcm.cpp"),
                str(root / "tests" / "safety.cpp"),
                "-o",
                str(executable),
            ],
            check=True,
        )
        subprocess.run([str(executable)], check=True)
    print("Native arithmetic and bounds checks passed with ASan and UBSan.")


if __name__ == "__main__":
    main()
