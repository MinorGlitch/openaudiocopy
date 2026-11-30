"""Speed decisions from what the secure reader reports while it reads in sweeps."""

import random
from dataclasses import replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadSession,
)
from openaudiocopy.core.extraction.drive_control import DriveControl
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.drive_speed import (
    DriveSpeed,
    ProgressEffect,
    SpeedReason,
    SpeedSettings,
)
from openaudiocopy.core.models.recovery import RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SECTOR_BYTES,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive

SECTORS = 200
LONG_DISC_SECTORS = 2400
LONG_AUDIO = random.Random(2026).randbytes(LONG_DISC_SECTORS * SECTOR_BYTES)
AUDIO = LONG_AUDIO[: SECTORS * SECTOR_BYTES]
# Five blocks of twenty sectors.
SWEEP = SectorCount(100)
AUTOMATIC_KBPS = 7056
# Halving from the automatic rate selects 2816.
RATES = (704, 1408, 2816, 4224)


class SpeedSensitiveSession:
    """A drive whose weak sectors read correctly only at or below a rate.

    Above it, a command that covers one either fails or returns that sector
    with a different wrong frame each time.
    """

    def __init__(
        self,
        session: ReadSession,
        weak_sectors: tuple[int, ...],
        readable_kbps: int,
        *,
        fails: bool,
    ) -> None:
        self._session = session
        self._weak_sectors = weak_sectors
        self._readable_kbps = readable_kbps
        self._fails = fails
        self.rate = AUTOMATIC_KBPS
        # The rate at which each read command was issued.
        self.command_rates: list[int] = []
        # Each rate set, with the number of read commands issued before it.
        self.rate_settings: list[tuple[int, int]] = []

    @property
    def layout(self) -> DiscLayout:
        return self._session.layout

    @property
    def selectable_read_speeds(self) -> tuple[int, ...]:
        return RATES

    def read_speed(self, cancel: CancellationToken) -> DriveSpeed:
        return DriveSpeed(current_kbps=self.rate, maximum_kbps=AUTOMATIC_KBPS)

    def set_read_speed(self, kbps: int | None, cancel: CancellationToken) -> None:
        self.rate = AUTOMATIC_KBPS if kbps is None else kbps
        self.rate_settings.append((self.rate, len(self.command_rates)))

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        self.command_rates.append(self.rate)
        weak = [
            sector for sector in self._weak_sectors if start <= sector < start + count
        ]
        too_fast = self.rate > self._readable_kbps
        if weak and too_fast and self._fails:
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Weak sector")

        block = self._session.read(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )
        if not weak or not too_fast:
            return block

        pcm = bytearray(block.pcm)
        wrong = len(self.command_rates).to_bytes(4, "little")
        for sector in weak:
            offset = (sector - start) * SECTOR_BYTES + 400
            pcm[offset : offset + 4] = wrong
        return replace(block, pcm=bytes(pcm))


def read_with_reduction(
    weak_sectors: tuple[int, ...],
    readable_kbps: int,
    *,
    fails: bool,
    sectors: int = SECTORS,
    sweep: SectorCount = SWEEP,
) -> tuple[DriveControl, SpeedSensitiveSession, bytes]:
    """Read a disc of `sectors` in blocks, as a track pass with reduction does."""
    layout = DiscLayout(
        "swept-recovery-fixture",
        (DiscTrack(1, SectorAddress(0), SectorAddress(sectors)),),
        SectorAddress(sectors),
    )
    audio = LONG_AUDIO[: sectors * SECTOR_BYTES]
    source = VirtualDrive(layout, MemoryPcm(audio), fresh_sweep_sectors=sweep)
    available = SampleRange(
        SampleFramePosition(0), SampleFramePosition(sectors * FRAMES_PER_SECTOR)
    )
    cancel = CancellationToken()

    with source.open(layout.media_id) as opened:
        session = SpeedSensitiveSession(
            opened, weak_sectors, readable_kbps, fails=fails
        )
        control = DriveControl(
            session,
            SpeedSettings(reduce_speed=True),
            notice=lambda message: None,
        )
        control.prepare(cancel)
        reader = SecureReader(
            session,
            source.info,
            available,
            SecureSettings(RecoveryQuality.LOW),
            observe=lambda observation: control.observe(observation, cancel),
            planned=available,
        )
        delivered = b"".join(
            reader.read(SectorAddress(start), SectorCount(20), cancel).pcm
            for start in range(0, sectors, 20)
        )

    return control, session, delivered


def recovery_requests(control: DriveControl) -> list[int | None]:
    return [
        change.requested_kbps
        for change in control.changes
        if change.reason == SpeedReason.RECOVERY
    ]


def test_blocks_reread_together_are_slowed_down_for_once() -> None:
    # The third and fourth blocks of the first sweep read wrongly above 2816.
    control, session, delivered = read_with_reduction(
        (45, 65), readable_kbps=2816, fails=False
    )

    # The third block's round at 2816 settles the fourth block as well, so
    # nothing calls for a lower rate.
    assert delivered == AUDIO
    assert recovery_requests(control) == [2816]
    assert [item.effect for item in control.report.evaluations] == [
        ProgressEffect.IMPROVED
    ]
    assert all(
        item.reported_kbps in session.command_rates
        for item in control.report.evaluations
    )


def test_a_block_failing_twice_in_a_sweep_slows_the_rest_of_it() -> None:
    # Every command covering sector 45 fails above 2816.
    control, session, delivered = read_with_reduction(
        (45,), readable_kbps=2816, fails=True
    )

    # Both readings of the third block fail at the automatic rate, the
    # second as the eighth of the sweep's ten commands. The last two are
    # read at 2816 and succeed, which is the progress recorded. The block's
    # reads were made before the change, so its delivery asks for nothing
    # more; its sectors are read twice each at 2816, and all of them agree.
    by_sector = 2 * 20
    assert delivered == AUDIO
    assert recovery_requests(control) == [2816]
    assert session.command_rates[:8] == [AUTOMATIC_KBPS] * 8
    assert session.command_rates[8:][: 2 + by_sector] == [2816] * (2 + by_sector)
    assert [item.effect for item in control.report.evaluations] == [
        ProgressEffect.IMPROVED
    ]
    assert control.report.evaluations[0].before.sweep


def test_blocks_failing_in_one_sweep_are_slowed_down_for_once() -> None:
    # The third, fourth and fifth blocks of the first sweep fail above 2816.
    control, session, delivered = read_with_reduction(
        (45, 65, 85), readable_kbps=2816, fails=True
    )

    # The first reading of the third and fourth blocks fails at the
    # automatic rate. The rest of the sweep is read at 2816, where every
    # command succeeds, and nothing calls for a lower rate.
    assert delivered == AUDIO
    assert recovery_requests(control) == [2816]
    assert session.command_rates[:4] == [AUTOMATIC_KBPS] * 4
    assert session.command_rates[4:10] == [2816] * 6
    assert [item.effect for item in control.report.evaluations] == [
        ProgressEffect.IMPROVED
    ]


def test_the_rate_rises_only_after_reads_at_the_rate_before() -> None:
    # One block of a 600-sector sweep reads wrongly above 2816.
    control, session, delivered = read_with_reduction(
        (45,),
        readable_kbps=2816,
        fails=False,
        sectors=LONG_DISC_SECTORS,
        sweep=SectorCount(600),
    )

    assert delivered == LONG_AUDIO
    assert recovery_requests(control) == [2816]
    # Every change made while reading follows commands read at the rate
    # before it. Preparation sets rates before any command.
    reading = [commands for _, commands in session.rate_settings if commands]
    assert reading == sorted(set(reading))
    assert len(reading) >= 3
