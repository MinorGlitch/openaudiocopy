"""MMC seek/play position commands, separate from layout interpretation."""

import time
from collections.abc import Callable
from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.layout.subchannel import QPosition
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.units import SectorAddress

POSITION_BYTES = 16
SEEK_POSITION_POLLS = 64
POSITION_POLLS = 160
POSITION_POLL_SECONDS = 0.005
POSITION_WINDOW_SECONDS = 2.0
CommandCall = Callable[[bytes, int, CancellationToken], bytes]


def _address(value: int) -> None:
    if type(value) is not int or not 0 <= value <= 0xFFFFFFFF:
        raise DeviceError(DeviceErrorCode.OUT_OF_RANGE, "Invalid MMC sector address")


def seek_command(start: SectorAddress) -> bytes:
    _address(start)
    command = bytearray(10)
    command[0] = 0x2B
    command[2:6] = start.to_bytes(4, "big")
    return bytes(command)


def play_command(start: SectorAddress, end: SectorAddress) -> bytes:
    _address(start)
    if type(end) is not int or not start < end <= 0x100000000:
        raise DeviceError(DeviceErrorCode.OUT_OF_RANGE, "Invalid MMC playback range")
    length = end - start
    if length > 0xFFFFFFFF:
        raise DeviceError(
            DeviceErrorCode.OUT_OF_RANGE, "MMC playback range is too long"
        )

    command = bytearray(12)
    command[0] = 0xA5
    command[2:6] = start.to_bytes(4, "big")
    command[6:10] = length.to_bytes(4, "big")
    return bytes(command)


def position_command() -> bytes:
    # READ SUB-CHANNEL: SubQ=1, current position, binary LBA (MSF=0).
    return bytes((0x42, 0, 0x40, 1, 0, 0, 0, 0, POSITION_BYTES, 0))


def stop_command() -> bytes:
    # STOP PLAY/SCAN does not eject the disc or stop its spindle.
    return bytes((0x4E, 0, 0, 0, 0, 0, 0, 0, 0, 0))


@dataclass(frozen=True, slots=True)
class CurrentPosition:
    position: QPosition
    audio_status: int


def reports_no_position(data: bytes) -> bool:
    """Whether the drive answered from a catalog-number or ISRC frame.

    About one frame in ten holds one of those in place of an address, and a
    drive may report it as the current position. That is no fault of the
    response: the poll has nothing to offer, and the search places the sector
    from its neighbours.
    """
    return len(data) == POSITION_BYTES and data[4] == 1 and data[5] >> 4 in (2, 3)


def decode_current_position(data: bytes) -> CurrentPosition:
    """Validate the packet while preserving playback status as separate data."""
    if (
        len(data) != POSITION_BYTES
        or data[0] != 0
        or int.from_bytes(data[2:4], "big") != 12
        or data[4] != 1
        or data[5] >> 4 != 1
        or data[1] not in (0, 0x11, 0x12, 0x13, 0x14, 0x15)
        or not (1 <= data[6] <= 99 or data[6] == 0xAA)
        or data[7] > 99
    ):
        raise DeviceError(
            DeviceErrorCode.INVALID_RESPONSE, "Invalid MMC current-position response"
        )
    relative = int.from_bytes(data[12:16], "big", signed=True)
    if (data[7] == 0 and relative > 0) or (data[7] > 0 and relative < 0):
        raise DeviceError(
            DeviceErrorCode.INVALID_RESPONSE, "Invalid MMC track-relative position"
        )
    if data[7] == 0:
        # MMC LBA is negative in the pregap; native QPosition uses the same
        # positive countdown as raw on-disc Q's relative MSF field.
        relative = -relative

    # Unlike raw on-disc Q, this response uses binary track/index numbers and
    # LBA fields. Preserve the reported address for the calibrated reader.
    position = QPosition(
        track=data[6],
        index=data[7],
        absolute=SectorAddress(int.from_bytes(data[8:12], "big", signed=True)),
        relative=relative,
        kind=TrackKind.DATA if data[5] & 4 else TrackKind.AUDIO,
        pre_emphasis=bool(data[5] & 1),
    )
    return CurrentPosition(position=position, audio_status=data[1])


def _poll_positions(
    command: CommandCall,
    cancel: CancellationToken,
    *,
    play: bool,
) -> tuple[QPosition, ...]:
    deadline = time.monotonic() + POSITION_WINDOW_SECONDS
    polls = POSITION_POLLS if play else SEEK_POSITION_POLLS
    samples: list[QPosition] = []
    for attempt in range(polls):
        cancel.check()
        data = command(position_command(), POSITION_BYTES, cancel)
        if not reports_no_position(data):
            response = decode_current_position(data)
            # Only C starts playback. For B this status can remain latched
            # from an earlier failed PLAY even when SEEK and READ SUB-CHANNEL
            # both succeed.
            if play and response.audio_status == 0x14:
                raise DeviceError(
                    DeviceErrorCode.READ_FAILED, "Drive reports an audio play error"
                )
            samples.append(response.position)

        # Completion may describe the previous PLAY, even after a new command.
        # Collect within the fixed budget instead of treating status as confirmation
        # that the current position window has finished.
        if time.monotonic() >= deadline:
            break
        # C needs time for playback to advance. B samples the seek position at
        # command cadence, as in EAC's repeated current-position reads.
        if play and attempt + 1 < polls:
            cancel.wait(POSITION_POLL_SECONDS)

    # Preserve repeated and conflicting coordinates for the layout validator.
    cancel.check()
    return tuple(samples)


def position_samples(
    command: CommandCall,
    start: SectorAddress,
    end: SectorAddress,
    cancel: CancellationToken,
    *,
    play: bool,
) -> tuple[QPosition, ...]:
    cancel.check()
    if not play:
        command(seek_command(start), 0, cancel)
        return _poll_positions(command, cancel, play=False)

    request = play_command(start, end)
    failure: BaseException | None = None
    try:
        # A cancelled or failed command may still have started drive playback.
        command(request, 0, cancel)
        return _poll_positions(command, cancel, play=True)
    except BaseException as error:
        failure = error
        raise
    finally:
        try:
            command(stop_command(), 0, CancellationToken())
        except Exception as error:
            if failure is None:
                raise
            failure.add_note(f"Stopping drive playback also failed: {error}")
