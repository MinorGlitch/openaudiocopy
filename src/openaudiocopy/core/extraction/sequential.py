"""Fast addressed reads. A successful read is not a secure-extraction claim."""

from collections.abc import Iterator

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadSession,
)
from openaudiocopy.core.models.units import (
    SECTOR_BYTES,
    SampleRange,
    SectorAddress,
    SectorCount,
    sector_position,
)


class ShortReadError(Exception):
    """A source returned fewer or more PCM bytes than requested."""

    def __init__(
        self,
        message: str,
        *,
        expected_bytes: int | None = None,
        actual_bytes: int | None = None,
    ) -> None:
        super().__init__(message)
        self.expected_bytes = expected_bytes
        self.actual_bytes = actual_bytes

    @property
    def excess(self) -> bool:
        return (
            self.expected_bytes is not None
            and self.actual_bytes is not None
            and self.actual_bytes > self.expected_bytes
        )


class ReadPositionError(DeviceError):
    """An addressed command returned audio labelled with another position."""

    def __init__(self, start: SectorAddress, count: SectorCount) -> None:
        super().__init__(
            DeviceErrorCode.READ_FAILED, "Read address does not match request"
        )
        self.start = start
        self.count = count

    @property
    def source(self) -> SampleRange:
        """The addressed source frames, before any sample correction."""
        return SampleRange(
            sector_position(self.start),
            sector_position(SectorAddress(self.start + self.count)),
        )


def retryable_read_failure(error: BaseException) -> bool:
    """A settled command failed; its next attempt still needs a fresh acquisition.

    Adapters must keep active native commands alive until completion. A timeout
    here is their terminal result, never permission to reuse an active buffer.
    Wrong-position responses are an adapter failure, not damaged disc audio.
    """
    if isinstance(error, ReadPositionError):
        return False
    if isinstance(error, ShortReadError):
        return True
    return isinstance(error, DeviceError) and error.code in (
        DeviceErrorCode.READ_FAILED,
        DeviceErrorCode.TIMEOUT,
    )


def validate_read(
    block: ReadBlock,
    start: SectorAddress,
    count: SectorCount,
    media_id: str,
) -> None:
    if block.media_id != media_id:
        raise DeviceError(
            DeviceErrorCode.MEDIA_CHANGED, "Read belongs to different media"
        )

    if block.start != start:
        raise ReadPositionError(start, count)

    if len(block.pcm) != count * SECTOR_BYTES:
        raise ShortReadError(
            f"Sector {start}: expected {count * SECTOR_BYTES} bytes, "
            f"got {len(block.pcm)}",
            expected_bytes=count * SECTOR_BYTES,
            actual_bytes=len(block.pcm),
        )


def read_sectors(
    session: ReadSession,
    start: SectorAddress,
    end: SectorAddress,
    media_id: str,
    block_sectors: SectorCount,
    cancel: CancellationToken,
) -> Iterator[ReadBlock]:
    """Read a sector interval and validate every returned block before delivery."""
    if block_sectors <= 0:
        raise ValueError("Read block size must be positive")

    if end < start:
        raise ValueError("Read interval ends before it starts")

    position = start

    while position < end:
        cancel.check()
        count = SectorCount(min(block_sectors, end - position))
        block = session.read(position, count, cancel)
        cancel.check()
        validate_read(block, position, count, media_id)
        yield block
        position = SectorAddress(position + count)
