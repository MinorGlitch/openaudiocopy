"""Locate the bundled refalac executable."""

import os
from importlib.metadata import distribution
from pathlib import Path


def executable() -> Path:
    name = "refalac.exe" if os.name == "nt" else "refalac"
    path = Path(
        distribution("openaudiocopy-alac").locate_file(
            "openaudiocopy_alac/bin/" + name,
        ),
    )
    if not path.is_file():
        raise FileNotFoundError("Bundled ALAC tool is missing: refalac")

    return path
