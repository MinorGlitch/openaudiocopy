"""Build workspace packages supported by the current platform."""

import shutil
import subprocess
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


def workspace_projects(
    root: Path, environment: dict[str, str] | None = None
) -> list[Path]:
    configuration = tomllib.loads((root / "pyproject.toml").read_text())
    dependencies = [
        Requirement(text) for text in configuration["project"]["dependencies"]
    ]
    excluded = {
        canonicalize_name(dependency.name)
        for dependency in dependencies
        if dependency.marker is not None and not dependency.marker.evaluate(environment)
    }
    projects = [root]
    for pattern in configuration["tool"]["uv"]["workspace"]["members"]:
        for project in root.glob(pattern):
            metadata = tomllib.loads((project / "pyproject.toml").read_text())
            if canonicalize_name(metadata["project"]["name"]) not in excluded:
                projects.append(project)
    return projects


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    uv = shutil.which("uv")
    if uv is None:
        raise RuntimeError("uv is required to build workspace packages")

    for project in workspace_projects(root):
        metadata = tomllib.loads((project / "pyproject.toml").read_text())
        subprocess.run(
            [uv, "build", "--package", metadata["project"]["name"]],
            cwd=root,
            check=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
