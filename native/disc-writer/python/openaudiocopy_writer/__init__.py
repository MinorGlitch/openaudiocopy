"""Locate the packaged native recorder helper."""

import os
from importlib.metadata import distribution
from pathlib import Path


def executable() -> Path:
    suffix = ".exe" if os.name == "nt" else ""
    path = Path(
        distribution("openaudiocopy-writer").locate_file(
            f"openaudiocopy_writer/bin/oac-disc-writer{suffix}"
        )
    )
    if not path.is_file():
        raise FileNotFoundError("The native disc writer is not installed")
    return path
