"""Resume identifies retained music beyond a silent start without guessing."""

import random
from pathlib import Path

import pytest

from openaudiocopy.application.extraction_tasks.model import ExtractionTask
from openaudiocopy.application.extraction_tasks.validation import check_disc
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.saved_audio import ReadWork
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.outputs.saved_audio import SavedAudioStore

LAYOUT = DiscLayout(
    "resume-silent-prefix",
    (DiscTrack(1, SectorAddress(0), SectorAddress(40)),),
    SectorAddress(40),
)


def retained_task(tmp_path: Path, pcm: bytes, sequential: bool) -> ExtractionTask:
    drive = VirtualDrive(LAYOUT, MemoryPcm(pcm))
    plan = make_plan(drive.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    reading = store.reading(ReadPass.COPY, 1)
    token = CancellationToken()
    if sequential:
        reading.save_observation(
            ReadBlock(LAYOUT.media_id, SectorAddress(0), pcm), token
        )
    else:
        # Real secure jobs save separate blocks, later coalesced for selection.
        for sector in range(0, 40, 4):
            reading.save(
                SectorAddress(sector), pcm[sector * 2352 : (sector + 4) * 2352], token
            )
    return ExtractionTask(plan, tmp_path, 0, 0, saved=store.snapshot())


@pytest.mark.parametrize("sequential", [False, True])
@pytest.mark.parametrize("location", [18, 36])
def test_retained_music_identifies_disc_after_silent_start(
    tmp_path: Path, sequential: bool, location: int
) -> None:
    pcm = bytearray(40 * 2352)
    pcm[location * 2352 : (location + 4) * 2352] = random.Random(182).randbytes(
        4 * 2352
    )
    audio = bytes(pcm)
    task = retained_task(tmp_path, audio, sequential)
    drive = VirtualDrive(LAYOUT, MemoryPcm(audio))

    check_disc(task, drive, CancellationToken())


@pytest.mark.parametrize("sequential", [False, True])
def test_same_silent_prefix_does_not_authorize_different_disc_audio(
    tmp_path: Path, sequential: bool
) -> None:
    pcm = bytearray(40 * 2352)
    pcm[18 * 2352 : 22 * 2352] = random.Random(182).randbytes(4 * 2352)
    task = retained_task(tmp_path, bytes(pcm), sequential)
    pcm[18 * 2352] ^= 0x80
    drive = VirtualDrive(LAYOUT, MemoryPcm(bytes(pcm)))

    with pytest.raises(ValueError, match="audio differs"):
        check_disc(task, drive, CancellationToken())


@pytest.mark.parametrize("sequential", [False, True])
def test_constant_saved_audio_remains_insufficient_for_identification(
    tmp_path: Path, sequential: bool
) -> None:
    audio = bytes(40 * 2352)
    task = retained_task(tmp_path, audio, sequential)
    drive = VirtualDrive(LAYOUT, MemoryPcm(audio))

    with pytest.raises(ValueError, match="cannot identify"):
        check_disc(task, drive, CancellationToken())


@pytest.mark.parametrize("changed", [False, True])
def test_pending_reassessment_cannot_supply_identity_audio(
    tmp_path: Path, changed: bool
) -> None:
    from dataclasses import replace

    from openaudiocopy.core.extraction.saved_audio import UnresolvedRead
    from openaudiocopy.core.models.units import SampleFramePosition, SampleRange

    audio = random.Random(617).randbytes(40 * 2352)
    task = retained_task(tmp_path, audio, sequential=False)
    assert task.saved is not None
    store = SavedAudioStore(task.saved)
    source = SampleRange(SampleFramePosition(0), SampleFramePosition(4 * 588))
    # Saved acceptance remains present, but a later contradictory observation
    # makes this beginning unavailable until ordinary recovery reassesses it.
    store.reading(ReadPass.COPY, 1).save_work(
        ReadWork(source=source, attempts=1), CancellationToken()
    )
    store.reading(ReadPass.COPY, 1).failed(
        UnresolvedRead(
            source=source,
            attempts=1,
            observations=(
                ReadBlock(LAYOUT.media_id, SectorAddress(0), bytes(4 * 2352), 1, True),
            ),
            unresolved=(source,),
            check_after_reads=1,
            recovering=True,
        ),
        CancellationToken(),
    )
    task = replace(task, saved=store.snapshot())
    current = bytearray(audio)
    if changed:
        current[20 * 2352] ^= 0x80
    drive = VirtualDrive(LAYOUT, MemoryPcm(bytes(current)))
    if changed:
        with pytest.raises(ValueError, match="audio differs"):
            check_disc(task, drive, CancellationToken())
    else:
        check_disc(task, drive, CancellationToken())


def test_all_pending_accepted_audio_cannot_authorize_resume(tmp_path: Path) -> None:
    from dataclasses import replace

    from openaudiocopy.core.extraction.saved_audio import UnresolvedRead
    from openaudiocopy.core.models.units import SampleFramePosition, SampleRange

    audio = random.Random(617).randbytes(40 * 2352)
    task = retained_task(tmp_path, audio, sequential=False)
    assert task.saved is not None
    store = SavedAudioStore(task.saved)
    source = SampleRange(SampleFramePosition(0), SampleFramePosition(40 * 588))
    store.reading(ReadPass.COPY, 1).save_work(
        ReadWork(source=source, attempts=1), CancellationToken()
    )
    store.reading(ReadPass.COPY, 1).failed(
        UnresolvedRead(
            source=source,
            attempts=1,
            observations=(
                ReadBlock(
                    LAYOUT.media_id,
                    SectorAddress(0),
                    random.Random(618).randbytes(40 * 2352),
                    1,
                    True,
                ),
            ),
            unresolved=(source,),
            check_after_reads=1,
            recovering=True,
        ),
        CancellationToken(),
    )
    task = replace(task, saved=store.snapshot())
    drive = VirtualDrive(LAYOUT, MemoryPcm(audio))
    with pytest.raises(ValueError, match="cannot identify"):
        check_disc(task, drive, CancellationToken())


@pytest.mark.parametrize("other_sample", ["matches", "unreadable", "different"])
def test_unreadable_identity_sample_does_not_prevent_checking_other_saved_audio(
    tmp_path: Path, other_sample: str
) -> None:

    from openaudiocopy.core.models.recovery import RecoveryQuality, SecureSettings
    from openaudiocopy.core.planning.plan import ExtractionSettings
    from openaudiocopy.devices.virtual import FaultKind, ReadFault

    expected = random.Random(619).randbytes(40 * 2352)
    marked = (0, 20 * 588) if other_sample == "unreadable" else (0,)
    faults = tuple(
        ReadFault(
            number,
            FaultKind.C2_ERROR,
            c2_masks=tuple((frame, 0xF) for frame in marked),
            disc_relative=True,
        )
        for number in range(1, 129)
    )
    actual = bytearray(expected)
    if other_sample == "different":
        actual[20 * 2352] ^= 0x80
    drive = VirtualDrive(LAYOUT, MemoryPcm(bytes(actual)), faults=faults)
    plan = make_plan(
        drive.info,
        LAYOUT,
        [1],
        {},
        tmp_path,
        ExtractionSettings(
            secure=SecureSettings(quality=RecoveryQuality.LOW, use_c2=True)
        ),
    )
    store = SavedAudioStore.create(plan, tmp_path)
    token = CancellationToken()
    for sector in (0, 20):
        store.reading(ReadPass.COPY, 1).save(
            SectorAddress(sector), expected[sector * 2352 : (sector + 4) * 2352], token
        )
    task = ExtractionTask(plan, tmp_path, 0, 0, saved=store.snapshot())

    if other_sample == "matches":
        check_disc(task, drive, token)
    else:
        message = "cannot identify" if other_sample == "unreadable" else "audio differs"
        with pytest.raises(ValueError, match=message):
            check_disc(task, drive, token)
