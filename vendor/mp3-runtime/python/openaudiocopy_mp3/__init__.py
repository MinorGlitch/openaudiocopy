"""Locate the bundled encoder and isolated streaming decoder."""

import os
from importlib.metadata import distribution
from pathlib import Path


def _tool(name: str) -> Path:
    path = Path(
        distribution("openaudiocopy-mp3").locate_file(
            "openaudiocopy_mp3/bin/" + name + (".exe" if os.name == "nt" else "")
        )
    )
    if not path.is_file():
        raise FileNotFoundError(f"Bundled MP3 tool is missing: {name}")
    return path


def encoder() -> Path:
    return _tool("lame")


def decoder() -> Path:
    return _tool("oac-mp3-decode")
