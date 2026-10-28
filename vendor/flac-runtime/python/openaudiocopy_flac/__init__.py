"""Location of the bundled FLAC tools. Importing never launches a process."""

import os
from importlib.metadata import distribution
from pathlib import Path

VERSION = "1.5.0"
SOURCE_SHA256 = "f2c1c76592a82ffff8413ba3c4a1299b6c7ab06c734dee03fd88630485c2b920"


def executable(name: str = "flac") -> Path:
    if name not in ("flac", "metaflac"):
        raise ValueError("Unknown bundled FLAC tool")
    suffix = ".exe" if os.name == "nt" else ""
    return Path(
        distribution("openaudiocopy-flac").locate_file(
            "openaudiocopy_flac/bin/" + name + suffix
        )
    )
