"""Locate the bundled Opus encoder and decoder."""

import os
from importlib.metadata import distribution
from pathlib import Path


def _tool(name: str) -> Path:
    path = Path(
        distribution("openaudiocopy-opus").locate_file(
            "openaudiocopy_opus/bin/" + name + (".exe" if os.name == "nt" else ""),
        ),
    )
    if not path.is_file():
        raise FileNotFoundError(f"Bundled Opus tool is missing: {name}")

    return path


def encoder() -> Path:
    return _tool("opusenc")


def decoder() -> Path:
    return _tool("opusdec")
