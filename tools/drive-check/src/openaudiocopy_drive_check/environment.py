"""The computer, the OS and the OpenAudioCopy build a report was made with."""

import platform
import subprocess
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import PySide6
from PySide6.QtCore import qVersion

import openaudiocopy


def package_version(name: str) -> str:
    try:
        return version(name)
    except PackageNotFoundError:
        return "not installed"


def git_commit() -> str:
    """The checkout's commit when running from the repository, else empty."""
    root = Path(openaudiocopy.__file__).resolve().parents[2]
    if not (root / ".git").exists():
        return ""
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        completed = subprocess.run(
            ["git", "-C", str(root), "describe", "--always", "--dirty"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            creationflags=flags,
        )
    except OSError, subprocess.SubprocessError:
        return ""
    return completed.stdout.strip() if completed.returncode == 0 else ""


def os_name() -> str:
    """The OS release as its users know it."""
    if sys.platform == "darwin":
        return f"macOS {platform.mac_ver()[0]}"
    if sys.platform == "win32":
        release, build, _service_pack, _type = platform.win32_ver()
        return f"Windows {release} (build {build})"
    try:
        return platform.freedesktop_os_release().get("PRETTY_NAME", "Linux")
    except OSError:
        return platform.system()


def system_facts() -> dict[str, object]:
    return {
        "platform": sys.platform,
        "os": os_name(),
        "kernel": f"{platform.system()} {platform.release()}",
        "machine": platform.machine(),
        "python": platform.python_version(),
        "pyside6": PySide6.__version__,
        "qt": qVersion(),
        "openaudiocopy": package_version("openaudiocopy"),
        "drive_check": package_version("openaudiocopy-drive-check"),
        "git_commit": git_commit(),
    }
