"""Bounded XML response decoding into native verification records."""

import base64
import binascii
import hashlib
import re
import struct
import xml.etree.ElementTree as ET

from .disc import STRIDE_FRAMES, CTDBDisc, response_geometry
from .field import parity_syndrome
from .model import CTDBDatabase, CTDBEntry

MAX_DATABASE_BYTES = 2 * 1024 * 1024
NAMESPACE = "http://db.cuetools.net/ns/mmd-1.0#"


def _integer(value: str | None, maximum: int) -> int:
    if value is None or not re.fullmatch(r"[0-9]{1,19}", value):
        raise ValueError("Invalid CTDB integer field")
    result = int(value)
    if result > maximum:
        raise ValueError("CTDB integer exceeds its limit")
    return result


def _signature(entry: ET.Element) -> tuple[int, ...]:
    text = entry.get("syndrome")
    legacy = text is None
    if legacy:
        text = entry.get("parity")
        count = 8
    else:
        count = min(16, _integer(entry.get("npar"), 256))
    if not text or len(text) > 1024 or count == 0:
        raise ValueError("CTDB entry lacks a supported verification signature")
    try:
        data = base64.b64decode(text, validate=True)
    except (ValueError, binascii.Error) as error:
        raise ValueError("Invalid CTDB signature encoding") from error
    if len(data) < count * 2 or len(data) % 2:
        raise ValueError("Truncated CTDB verification signature")
    words = struct.unpack(f"<{count}H", data[: count * 2])
    return parity_syndrome(words) if legacy else words


def _track_crcs(text: str | None, tracks: int) -> tuple[int, ...]:
    if text is None:
        return ()
    values = text.split()
    if len(values) != tracks or any(
        not re.fullmatch(r"[0-9a-fA-F]{8}", value) for value in values
    ):
        raise ValueError("Invalid CTDB track checksums")
    return tuple(int(value, 16) for value in values)


def parse_database(data: bytes, disc: CTDBDisc) -> CTDBDatabase:
    if not data or len(data) > MAX_DATABASE_BYTES:
        raise ValueError("CTDB response has an invalid size")
    try:
        text = data.decode("utf-8-sig")
        if "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
            raise ValueError("CTDB response cannot declare entities")
        root = ET.fromstring(text)
    except (UnicodeError, ET.ParseError) as error:
        raise ValueError("Invalid CTDB XML response") from error
    if root.tag != f"{{{NAMESPACE}}}ctdb":
        raise ValueError("Unexpected CTDB response root")
    if root.get("status", "") not in ("", "ok", "success"):
        raise ValueError("CTDB returned a service error")
    if sum(1 for _ in root.iter()) > 2048:
        raise ValueError("CTDB response has too many elements")

    entries: dict[int, CTDBEntry] = {}
    entry_count = 0
    for node in root:
        # The service can include metadata even when metadata=none was requested.
        # It is outside verification; global byte and element limits still apply.
        if node.tag == f"{{{NAMESPACE}}}metadata":
            continue
        if node.tag != f"{{{NAMESPACE}}}entry":
            raise ValueError("Unexpected content in verification-only CTDB response")
        entry_count += 1
        if entry_count > 512 or list(node):
            raise ValueError("Invalid CTDB entry structure")
        toc = node.get("toc", "")
        candidate = response_geometry(toc)
        if candidate.offsets != disc.offsets or candidate.sectors != disc.sectors:
            raise ValueError("CTDB returned a different audio TOC")
        if _integer(node.get("stride"), 65535) != STRIDE_FRAMES:
            raise ValueError("Unsupported CTDB stride")
        checksum = node.get("crc32", "")
        if not re.fullmatch(r"[0-9a-fA-F]{8}", checksum):
            raise ValueError("Invalid CTDB CRC-32")
        entry = CTDBEntry(
            identifier=_integer(node.get("id"), 2**63 - 1),
            confidence=_integer(node.get("confidence"), 2**31 - 1),
            crc32=int(checksum, 16),
            syndrome=_signature(node),
            recovery_url=node.get("hasparity") or None,
            recovery_symbols=(
                _integer(node.get("npar"), 256)
                if node.get("syndrome") is not None
                else 8
            ),
            track_crcs=_track_crcs(node.get("trackcrcs"), len(disc.offsets)),
            toc=toc,
        )
        if entry.identifier in entries and entries[entry.identifier] != entry:
            raise ValueError("Conflicting CTDB entry identity")
        entries[entry.identifier] = entry

    return CTDBDatabase(
        disc=disc,
        entries=tuple(entries[key] for key in sorted(entries)),
        source_sha256=hashlib.sha256(data).hexdigest(),
    )
