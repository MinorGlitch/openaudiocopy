"""Check the first-party native code: format, warnings, tests, analysis, sanitizers.

`check_native.py` runs every step this platform supports. Name steps to run only
those: `format` checks formatting (`--fix` rewrites the files), `build` builds each
package with warnings as errors and runs its tests, `tidy` runs clang-tidy on the
built sources, and `sanitize` runs each package's tests under the address and
undefined-behavior sanitizers (MSVC has only the address sanitizer). Vendored
code under */vendor is never checked.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "native"
BUILD = ROOT / "build" / "native"
SOURCE_SUFFIXES = {".c", ".cpp", ".h", ".hpp", ".mm"}
STEPS = ("format", "build", "tidy", "sanitize")
WINDOWS = sys.platform == "win32"


@dataclass(frozen=True, slots=True)
class Package:
    name: str
    # The CMake option that builds what the package ships. Sanitized builds
    # hold only the tests and turn it off; Python cannot load an instrumented
    # module without the sanitizer runtime preloaded.
    product_option: str
    # The platform the package builds on, or None for every platform.
    platform: str | None = None

    @property
    def source(self) -> Path:
        return NATIVE / self.name

    @property
    def build(self) -> Path:
        return BUILD / self.name

    @property
    def sanitized_build(self) -> Path:
        return BUILD / f"{self.name}-sanitize"

    @property
    def supported(self) -> bool:
        return self.platform is None or sys.platform == self.platform


PACKAGES = (
    Package("audio-kernels", product_option="OAC_PYTHON_MODULE"),
    Package("disc-writer", product_option="OAC_WRITER_PROGRAM"),
    Package("optical-access", product_option="OAC_PYTHON_MODULE", platform="darwin"),
)


class CheckFailed(Exception):
    pass


def tool(name: str) -> str:
    """A tool from this environment's dev dependencies, else from PATH."""
    scripts = Path(sys.executable).parent
    for candidate in (scripts / name, scripts / f"{name}.exe"):
        if candidate.exists():
            return str(candidate)
    found = shutil.which(name)
    if found is None:
        raise CheckFailed(f"{name} is not installed; run uv sync")
    return found


def run(command: list[str], *, cwd: Path = ROOT) -> None:
    print("Running", " ".join(command), flush=True)
    if subprocess.run(command, cwd=cwd, check=False).returncode:
        raise CheckFailed(f"{Path(command[0]).name} failed")


def first_party_sources() -> list[Path]:
    listed = subprocess.run(
        ["git", "ls-files", "--", "native"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    return [
        ROOT / path
        for path in listed
        if Path(path).suffix in SOURCE_SUFFIXES and "/vendor/" not in path
    ]


def check_format(*, fix: bool) -> None:
    sources = [str(path) for path in first_party_sources()]
    mode = ["-i"] if fix else ["--dry-run", "--Werror"]
    print(f"Running clang-format on {len(sources)} files", flush=True)
    if subprocess.run([tool("clang-format"), *mode, *sources], check=False).returncode:
        raise CheckFailed(
            "Native sources need formatting: run check_native.py format --fix"
        )


def configure(package: Package, build: Path, configuration: str, *options: str) -> None:
    import pybind11

    command = [
        tool("cmake"),
        "-S",
        str(package.source),
        "-B",
        str(build),
        "-DOAC_NATIVE_TESTS=ON",
        f"-Dpybind11_DIR={pybind11.get_cmake_dir()}",
        f"-DPython_EXECUTABLE={sys.executable}",
        f"-DPython3_EXECUTABLE={sys.executable}",
        *options,
    ]
    # Visual Studio generators write no compile commands, so clang-tidy runs
    # only where Ninja builds.
    if not WINDOWS:
        command += [
            "-G",
            "Ninja",
            f"-DCMAKE_MAKE_PROGRAM={tool('ninja')}",
            f"-DCMAKE_BUILD_TYPE={configuration}",
            "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
        ]
    run(command)


def build_and_test(build: Path, configuration: str) -> None:
    run([tool("cmake"), "--build", str(build), "--config", configuration])
    run(
        [
            tool("ctest"),
            "--test-dir",
            str(build),
            "--build-config",
            configuration,
            "--output-on-failure",
        ]
    )


def check_build(package: Package) -> None:
    configure(
        package,
        package.build,
        "Release",
        "-DCMAKE_COMPILE_WARNING_AS_ERROR=ON",
    )
    build_and_test(package.build, "Release")


def sdk_arguments() -> list[str]:
    """Point clang-tidy at the macOS SDK, where its C++ library headers are.

    The clang-tidy installed from PyPI does not know where Xcode keeps them, so
    without this it cannot even find <array>.
    """
    if sys.platform != "darwin":
        return []
    sdk = subprocess.run(
        ["xcrun", "--show-sdk-path"], capture_output=True, text=True, check=True
    ).stdout.strip()
    return [f"--extra-arg=-isysroot{sdk}"]


def tidy(package: Package) -> None:
    database = package.build / "compile_commands.json"
    if not database.exists():
        raise CheckFailed(f"Build {package.name} before running clang-tidy")
    first_party = {path.resolve() for path in first_party_sources()}
    sources = sorted(
        {
            str(path)
            for entry in json.loads(database.read_text())
            if (path := Path(entry["directory"], entry["file"]).resolve())
            in first_party
        }
    )

    extra = sdk_arguments()

    def analyze(source: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [tool("clang-tidy"), "--quiet", "-p", str(package.build), *extra, source],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

    print(f"Running clang-tidy on {len(sources)} {package.name} files", flush=True)
    with ThreadPoolExecutor(max_workers=os.cpu_count()) as pool:
        results = list(pool.map(analyze, sources))
    failed = [result for result in results if result.returncode]
    for result in failed:
        print(result.stdout, result.stderr, sep="", flush=True)
    if failed:
        raise CheckFailed(f"clang-tidy reported problems in {package.name}")


def tidy_all(packages: list[Package]) -> None:
    """Analyze every package, so one run reports all of their findings."""
    failures = []
    for package in packages:
        try:
            tidy(package)
        except CheckFailed as failure:
            failures.append(str(failure))
    if failures:
        raise CheckFailed("; ".join(failures))


def sanitizers_available() -> bool:
    """Whether this compiler links address and undefined-behavior sanitizers.

    MSVC has had its address sanitizer since Visual Studio 2019.
    """
    if WINDOWS:
        return True
    compiler = shutil.which(os.environ.get("CXX", "c++"))
    if compiler is None:
        return False
    with tempfile.TemporaryDirectory(prefix="oac-sanitizer-probe-") as directory:
        program = Path(directory) / "probe.cpp"
        program.write_text("int main() { return 0; }\n")
        probe = subprocess.run(
            [
                compiler,
                "-fsanitize=address,undefined",
                str(program),
                "-o",
                str(Path(directory) / "probe"),
            ],
            capture_output=True,
            check=False,
        )
    return probe.returncode == 0


def sanitize(packages: list[Package], *, required: bool) -> None:
    if not sanitizers_available():
        message = (
            "This compiler cannot link the address and undefined-behavior sanitizers."
        )
        if required:
            raise CheckFailed(message)
        print(f"{message} Skipping the sanitizer step.", flush=True)
        return

    # Warnings stay warnings here: the build step already fails on them, and
    # GCC's instrumentation adds false ones, even inside the standard library.
    for package in packages:
        configure(
            package,
            package.sanitized_build,
            "RelWithDebInfo",
            f"-D{package.product_option}=OFF",
            "-DOAC_SANITIZE=ON",
            "-DCMAKE_COMPILE_WARNING_AS_ERROR=OFF",
        )
        build_and_test(package.sanitized_build, "RelWithDebInfo")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("steps", nargs="*", choices=STEPS, metavar="STEP")
    parser.add_argument("--fix", action="store_true", help="rewrite misformatted files")
    parser.add_argument(
        "--require-sanitizers",
        action="store_true",
        help="fail instead of skipping when sanitizers cannot be linked",
    )
    arguments = parser.parse_args()
    steps = arguments.steps or list(STEPS)
    packages = [package for package in PACKAGES if package.supported]

    try:
        if "format" in steps:
            check_format(fix=arguments.fix)
        if "build" in steps or "tidy" in steps:
            for package in packages:
                check_build(package)
        if "tidy" in steps and not WINDOWS:
            tidy_all(packages)
        if "sanitize" in steps:
            sanitize(packages, required=arguments.require_sanitizers)
    except CheckFailed as failure:
        print(f"Native check failed: {failure}", file=sys.stderr)
        return 1

    print("Native checks passed:", ", ".join(steps), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
