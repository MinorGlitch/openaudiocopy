"""Read optional disc metadata through the ordinary exclusive drive session."""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from time import monotonic
from typing import Protocol, runtime_checkable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive, DeviceError, DeviceErrorCode
from openaudiocopy.core.disc_metadata.cdtext import DiscTextBlock, parse_cd_text
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.devices.hardware.drive import HardwareDrive

MAX_METADATA_SECONDS = 60.0
MAX_FIELD_SECONDS = 8.0


class MetadataStatus(StrEnum):
    READ = "Read"
    ABSENT = "Not present"
    UNSUPPORTED = "Not supported by this drive"
    INVALID = "Could not read valid information"
    FAILED = "Read failed"
    TIMED_OUT = "Read time limit reached"
    PARTIAL = "Some information could not be read"
    SKIPPED = "Not requested"
    # The drive's CD-Text Read capable box is cleared.
    OFF = "Not read: this drive is set as unable to read CD-Text"


@dataclass(frozen=True, slots=True)
class MetadataRead[T]:
    status: MetadataStatus
    value: T | None = None
    details: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DiscMetadata:
    media_id: str
    text: MetadataRead[tuple[DiscTextBlock, ...]]
    catalog: MetadataRead[str]
    isrcs: tuple[tuple[int, MetadataRead[str]], ...]

    @property
    def notices(self) -> tuple[str, ...]:
        parts = (
            ("CD-Text", self.text),
            ("Disc catalog number", self.catalog),
        )
        notices = tuple(
            f"{name}: {result.status.value}."
            for name, result in parts
            if result.status != MetadataStatus.SKIPPED
        )
        if self.isrcs:
            counts = Counter(result.status for _, result in self.isrcs)
            summary = "; ".join(
                f"{count} {status.value.lower()}" for status, count in counts.items()
            )
            notices += (f"Track ISRCs: {summary}.",)
        return notices


@runtime_checkable
class DiscMetadataSession(Protocol):
    def read_cd_text(self, cancel: CancellationToken) -> bytes: ...

    def read_catalog(self, cancel: CancellationToken) -> str | None: ...

    def read_isrc(self, track_number: int, cancel: CancellationToken) -> str | None: ...


def _read[T](
    operation: Callable[[], T | None],
    cancel: CancellationToken,
    deadline: float,
) -> MetadataRead[T]:
    retry_deadline = min(deadline, monotonic() + MAX_FIELD_SECONDS)
    for attempt in range(3):
        cancel.check()
        if monotonic() >= retry_deadline:
            return MetadataRead(
                MetadataStatus.TIMED_OUT,
                details=("The optional disc-information read time limit was reached.",),
            )

        try:
            value = operation()
        except DeviceError as error:
            cancel.check()
            if error.code == DeviceErrorCode.UNSUPPORTED:
                return MetadataRead(MetadataStatus.UNSUPPORTED, details=(str(error),))
            if error.code == DeviceErrorCode.INVALID_RESPONSE:
                return MetadataRead(MetadataStatus.INVALID, details=(str(error),))
            if error.code not in (DeviceErrorCode.READ_FAILED, DeviceErrorCode.TIMEOUT):
                raise
            if monotonic() >= retry_deadline:
                return MetadataRead(MetadataStatus.TIMED_OUT, details=(str(error),))
            if attempt == 2:
                return MetadataRead(MetadataStatus.FAILED, details=(str(error),))
        else:
            cancel.check()
            status = MetadataStatus.ABSENT if value is None else MetadataStatus.READ
            return MetadataRead(status, value)
    raise AssertionError("Read attempts must produce a result or raise")


def _read_text(
    session: DiscMetadataSession,
    tracks: tuple[int, ...],
    cancel: CancellationToken,
    deadline: float,
) -> MetadataRead[tuple[DiscTextBlock, ...]]:
    response = _read(lambda: session.read_cd_text(cancel), cancel, deadline)
    if response.value is None:
        return MetadataRead(response.status, details=response.details)

    try:
        parsed = parse_cd_text(response.value, tracks)
    except ValueError as error:
        return MetadataRead(MetadataStatus.INVALID, details=(str(error),))

    if parsed.blocks:
        status = MetadataStatus.PARTIAL if parsed.issues else MetadataStatus.READ
    else:
        status = MetadataStatus.INVALID if parsed.issues else MetadataStatus.ABSENT
    return MetadataRead(status, parsed.blocks, parsed.issues)


def read_disc_metadata(
    drive: AudioDrive,
    cancel: CancellationToken,
    *,
    text: bool = True,
    codes: bool = True,
    track_numbers: tuple[int, ...] | None = None,
) -> DiscMetadata:
    layout = drive.layout
    numbers = tuple(t.number for t in layout.tracks if t.kind == TrackKind.AUDIO)
    selected = numbers if track_numbers is None else track_numbers
    if len(set(selected)) != len(selected) or not set(selected) <= set(numbers):
        raise ValueError("Choose audio tracks from the loaded disc")
    # As EAC, CD-Text is read only from a drive marked CD-Text Read capable.
    text_off = text and isinstance(drive, HardwareDrive) and not drive.reads_cd_text
    text = text and not text_off

    text_result: MetadataRead[tuple[DiscTextBlock, ...]] = MetadataRead(
        MetadataStatus.SKIPPED
    )
    catalog: MetadataRead[str] = MetadataRead(MetadataStatus.SKIPPED)
    isrcs: list[tuple[int, MetadataRead[str]]] = []
    if text_off:
        text_result = MetadataRead(MetadataStatus.OFF)
    if not text and not codes:
        cancel.check()
        return DiscMetadata(layout.media_id, text_result, catalog, ())

    # Native calls must finish before releasing the session. Check elapsed time
    # between calls instead of abandoning a worker that still owns the drive.
    deadline = monotonic() + MAX_METADATA_SECONDS
    with drive.open(layout.media_id, cancel=cancel) as session:
        if not isinstance(session, DiscMetadataSession):
            if text:
                text_result = MetadataRead(MetadataStatus.UNSUPPORTED)
            if codes:
                catalog = MetadataRead(MetadataStatus.UNSUPPORTED)
                isrcs = [
                    (n, MetadataRead(MetadataStatus.UNSUPPORTED)) for n in selected
                ]
        else:
            if text:
                text_result = _read_text(
                    session, tuple(t.number for t in layout.tracks), cancel, deadline
                )

            if codes:
                catalog = _read(lambda: session.read_catalog(cancel), cancel, deadline)
                for number in selected:
                    result = _read(
                        lambda n=number: session.read_isrc(n, cancel), cancel, deadline
                    )
                    isrcs.append((number, result))
        cancel.check()
    return DiscMetadata(layout.media_id, text_result, catalog, tuple(isrcs))
