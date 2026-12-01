"""An AccurateRip provider over a scripted transport, and drive offset records."""

import struct
from pathlib import Path

from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.http import HttpTransport
from openaudiocopy.external.resources import ResourceClient


def provider(tmp_path: Path, transport: HttpTransport) -> AccurateRipProvider:
    return AccurateRipProvider(
        ResourceClient(transport, ResponseCache(tmp_path / "cache.sqlite3"))
    )


def offset_bytes(offset: int, name: str = "ACME - CDROM", confidence: int = 9) -> bytes:
    return (
        struct.pack("<h", offset)
        + name.encode().ljust(33, b"\0")
        + bytes((confidence,))
        + bytes(33)
    )
