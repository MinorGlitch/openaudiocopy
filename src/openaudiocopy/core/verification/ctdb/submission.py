"""What a CTDB submission sends, built from one read pass's checksums.

The fields, their order and their encodings follow the CUETools client, which
the database's public server accepts: the TOC, the disc CRC as a signed decimal,
lower-case hexadecimal track CRCs, the first word lane's syndromes, the same
syndromes as the older eight-word parity sample, and on request the syndromes
of every lane as a recovery file. Nothing here opens a connection.
"""

import base64
import math
import struct
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

import numpy as np

from openaudiocopy.core.control import CancellationToken

from .accumulator import CTDBAccumulator
from .disc import MAX_OFFSET, STRIDE_FRAMES
from .field import multiply, power
from .model import CTDBEntry
from .records import NAMESPACE
from .tracks import TrackCRCs

# CTDB's submission protocol version, and the syndromes it keeps at most.
PROTOCOL_VERSION = 2
MAX_SYNDROMES = 16
# The legacy parity sample always holds eight words.
PARITY_WORDS = 8
# The server refuses a new entry below this quality. Confirmations are exempt.
MINIMUM_NEW_QUALITY = 50
MAX_REPLY_BYTES = 64 * 1024
LANES = STRIDE_FRAMES * 2


class ReplyStatus(StrEnum):
    SUCCESS = "success"
    ERROR = "error"
    PARITY_NEEDED = "parity needed"


@dataclass(frozen=True, slots=True)
class CTDBReply:
    status: ReplyStatus
    message: str
    # How many syndromes the server wants in the recovery file.
    npar: int = 0


@dataclass(frozen=True, slots=True)
class CTDBSignature:
    """One read's checksums at one comparison offset."""

    toc: str
    crc32: int
    track_crcs: tuple[int, ...]
    syndrome: tuple[int, ...]

    def __post_init__(self) -> None:
        if not 0 <= self.crc32 <= 0xFFFFFFFF or not self.track_crcs:
            raise ValueError("Invalid CTDB submission checksums")
        if len(self.syndrome) != MAX_SYNDROMES:
            raise ValueError("A CTDB submission needs sixteen syndromes")


@dataclass(frozen=True, slots=True)
class SubmissionDetails:
    """Who sends the entry and how much it is trusted, apart from the audio."""

    confidence: int
    quality: int
    user_id: str
    drive_name: str = ""
    artist: str = ""
    title: str = ""
    barcode: str = ""


def signature(
    audio: CTDBAccumulator, tracks: TrackCRCs, toc: str, offset: int
) -> CTDBSignature | None:
    """The read's checksums at offset, or None when any window was not read."""
    if not audio.complete(offset):
        return None
    track_count = len(tracks.windows)
    if not all(tracks.complete(index, offset) for index in range(track_count)):
        return None
    syndrome = audio.syndrome(offset)
    if len(syndrome) != MAX_SYNDROMES:
        return None
    return CTDBSignature(
        toc=toc,
        crc32=audio.crc(offset),
        track_crcs=tuple(tracks.crc(index, offset) for index in range(track_count)),
        syndrome=syndrome,
    )


@dataclass(frozen=True, slots=True)
class PlannedSubmission:
    """One POST: a new entry, or a confirmation of an existing one."""

    read: CTDBSignature
    # The comparison offset whose checksums are sent.
    offset: int
    confirm_entry: int | None = None


@dataclass(frozen=True, slots=True)
class SubmissionRequest:
    """A finished whole-disc read, ready for whoever sends it to CTDB."""

    disc_id: str
    planned: tuple[PlannedSubmission, ...]
    newest_entry: int
    confidence: int
    quality: int
    artist: str = ""
    title: str = ""
    # The recovery file at an offset and syndrome count, built only on request.
    recovery: Callable[[int, int], bytes] = field(
        default=lambda _offset, _npar: b"", repr=False, compare=False
    )


class SubmissionState(StrEnum):
    SENT = "Sent"
    REFUSED = "Refused"
    FAILED = "Failed"
    DECLINED = "Declined"
    SKIPPED = "Skipped"


@dataclass(frozen=True, slots=True)
class SubmissionResult:
    state: SubmissionState
    # The server's messages for sent and refused results, as EAC's CTDB plugin
    # logs them; otherwise why nothing was sent.
    message: str


class CTDBSubmitter(Protocol):
    def __call__(
        self, request: SubmissionRequest, cancel: CancellationToken, /
    ) -> SubmissionResult: ...


def plan_submissions(
    audio: CTDBAccumulator,
    tracks: TrackCRCs,
    toc: str,
    entries: tuple[CTDBEntry, ...],
    cancel: CancellationToken,
) -> tuple[PlannedSubmission, ...]:
    """Confirm every entry this read matches exactly, as the CUETools client
    does; with none, offer the read as a new entry at offset zero.

    An entry matches when its TOC is the disc's and some comparison offset
    gives its CRC and its syndromes. The confirmation sends the checksums at
    that offset, which is what the server compares with the entry.
    """
    planned = []
    candidates: dict[int, list[int]] | None = None
    for entry in entries:
        if entry.toc != toc:
            continue
        if candidates is None:
            candidates = _offsets_by_crc(audio, cancel)
        for offset in candidates.get(entry.crc32, ()):
            cancel.check()
            if audio.syndrome(offset)[: len(entry.syndrome)] != entry.syndrome:
                continue
            read = signature(audio, tracks, toc, offset)
            if read is not None:
                planned.append(PlannedSubmission(read, offset, entry.identifier))
            break
    if planned:
        return tuple(planned)

    read = signature(audio, tracks, toc, 0)
    return () if read is None else (PlannedSubmission(read, 0),)


def _offsets_by_crc(
    audio: CTDBAccumulator, cancel: CancellationToken
) -> dict[int, list[int]]:
    candidates: dict[int, list[int]] = {}
    for offset in range(-MAX_OFFSET, MAX_OFFSET + 1):
        if offset % 256 == 0:
            cancel.check()
        if audio.complete(offset):
            candidates.setdefault(audio.crc(offset), []).append(offset)
    return candidates


def recovery_file(audio: CTDBAccumulator, offset: int, npar: int) -> bytes:
    """Every word lane's first npar syndromes, coefficient-major, little-endian.

    This is the layout CTDB serves back as an entry's recovery record.
    """
    if not 1 <= npar <= MAX_SYNDROMES:
        raise ValueError("Unsupported CTDB recovery size")
    window = audio.window()
    columns = np.array(
        [window.column(offset, lane)[:npar] for lane in range(LANES)],
        dtype="<u2",
    )
    return columns.T.tobytes()


def legacy_parity(syndrome: tuple[int, ...]) -> tuple[int, ...]:
    """The parity words whose syndromes these are, CTDB's older sample format.

    Each syndrome is a sum of the parity words weighted by powers of the field
    generator, so the words follow from solving that linear system.
    """
    size = len(syndrome)
    rows = [
        [power(-(position + 1) * index) for position in range(size)] + [value]
        for index, value in enumerate(syndrome)
    ]
    for column in range(size):
        pivot = next(row for row in range(column, size) if rows[row][column])
        rows[column], rows[pivot] = rows[pivot], rows[column]
        scale = _inverse(rows[column][column])
        rows[column] = [multiply(value, scale) for value in rows[column]]
        for row in range(size):
            factor = rows[row][column]
            if row != column and factor:
                rows[row] = [
                    value ^ multiply(factor, pivot_value)
                    for value, pivot_value in zip(rows[row], rows[column], strict=True)
                ]
    return tuple(row[size] for row in rows)


def _inverse(value: int) -> int:
    # Every nonzero element of GF(2^16) satisfies a^65535 = 1.
    result, base, exponent = 1, value, 65534
    while exponent:
        if exponent & 1:
            result = multiply(result, base)
        base = multiply(base, base)
        exponent >>= 1
    return result


def submission_fields(
    read: CTDBSignature,
    details: SubmissionDetails,
    *,
    npar: int,
    newest_entry: int,
    confirm_entry: int | None = None,
    recovery: bool = False,
) -> tuple[tuple[str, str], ...]:
    """The form fields, in the order the CUETools client sends them."""
    if not 1 <= npar <= MAX_SYNDROMES:
        raise ValueError("Unsupported CTDB syndrome count")

    parity = legacy_parity(read.syndrome[:PARITY_WORDS])
    fields: list[tuple[str, str]] = []
    if recovery:
        fields.append(("parityfile", "1"))
    fields += [
        ("parity", _words(parity)),
        ("syndrome", _words(read.syndrome[:npar])),
    ]
    if confirm_entry is not None:
        fields.append(("confirmid", str(confirm_entry)))
    fields += [
        ("ctdb", str(PROTOCOL_VERSION)),
        ("npar", str(npar)),
        ("maxid", str(newest_entry)),
        ("toc", read.toc),
        # The client sends the CRC as a signed 32-bit integer.
        ("crc32", str(struct.unpack("<i", struct.pack("<I", read.crc32))[0])),
        ("trackcrcs", " ".join(f"{value:08x}" for value in read.track_crcs)),
        ("confidence", str(details.confidence)),
        ("userid", details.user_id),
        ("quality", str(details.quality)),
    ]
    for name, value in (
        ("drivename", details.drive_name),
        ("barcode", details.barcode),
        ("artist", details.artist),
        ("title", details.title),
    ):
        if value:
            fields.append((name, value))
    return tuple(fields)


def _words(values: tuple[int, ...]) -> str:
    return base64.b64encode(struct.pack(f"<{len(values)}H", *values)).decode("ascii")


def submission_quality(
    *, test_matches: bool | None, secure: bool, suspicious: int, sectors: int
) -> int:
    """EAC's CTDB plugin's quality score for a whole-disc rip.

    A Test pass that matches the Copy scores 100. Otherwise suspicious
    positions lower the score on a logarithmic scale, capped below the
    server's minimum for a new entry unless the rip read securely.
    """
    if test_matches:
        return 100
    scale = 100 if test_matches is None and secure else 49
    return int(scale * (1.0 - math.log(suspicious + 1) / math.log(sectors + 1)))


def parse_reply(data: bytes) -> CTDBReply:
    """The server answers with a single element carrying its result."""
    if not data or len(data) > MAX_REPLY_BYTES:
        raise ValueError("CTDB submission reply has an invalid size")
    try:
        text = data.decode("utf-8-sig")
        if "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
            raise ValueError("CTDB reply cannot declare entities")
        root = ET.fromstring(text)
    except (UnicodeError, ET.ParseError) as error:
        raise ValueError("Invalid CTDB submission reply") from error

    if root.tag not in (f"{{{NAMESPACE}}}ctdb", "ctdb"):
        raise ValueError("Unexpected CTDB submission reply")
    try:
        status = ReplyStatus(root.get("status", ""))
    except ValueError as error:
        raise ValueError("Unknown CTDB submission status") from error

    npar = 0
    if status == ReplyStatus.PARITY_NEEDED:
        text = root.get("npar", "")
        if not text.isdigit() or not 1 <= int(text) <= 256:
            raise ValueError("CTDB asked for an invalid recovery size")
        npar = int(text)
    return CTDBReply(status, root.get("message", "")[:500], npar)
