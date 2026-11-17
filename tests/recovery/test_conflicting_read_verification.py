"""Database confirmation must include audio previously selected by majority."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from core.test_accuraterip_extraction import RESPONSE, TOTAL, disc, pcm
from core.test_secure_alignment_and_windows import TransformSession
from core.test_secure_reader import LOW
from recovery.jobs import recover_job, start_job
from recovery.test_database import flagged

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock, ReadSession
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import FaultKind, ReadFault, VirtualDrive
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.persistence.records import RecordCodec


@pytest.mark.parametrize("conflict_frame", [100, 4000])
@pytest.mark.parametrize("wrong_majority", [False, True])
def test_database_coverage_includes_saved_majority_conflicts(
    tmp_path: Path, conflict_frame: int, wrong_majority: bool
) -> None:
    faults = tuple(
        ReadFault(
            attempt,
            FaultKind.C2_ERROR,
            c2_masks=((6500, 0xF),)
            + (((conflict_frame + 1, 0xF),) if attempt == 1 else ()),
            corrupt_frames=(conflict_frame,)
            if (attempt % 3 != 2) == wrong_majority
            else (),
            disc_relative=True,
        )
        for attempt in range(1, 500)
    )
    source = disc(faults=faults)
    database = tmp_path / "accuraterip.bin"
    database.write_bytes(RESPONSE)
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2, 3],
        {},
        tmp_path,
        ExtractionSettings(
            read_sectors=SectorCount(32),
            read_mode=ReadMode.SECURE,
            secure=replace(LOW, use_c2=True),
        ),
        accuraterip_file=database,
    )
    previous = start_job(plan, source, CancellationToken())
    assert previous.phase == JobPhase.FAILED
    assert previous.saved_audio is not None
    assert any(
        interval.start <= conflict_frame < interval.end
        for track in previous.tracks
        for read in track.passes
        for interval in read.recovery.conflicting_read_ranges
    )

    outcome = recover_job(
        plan,
        source,
        CancellationToken(),
        lambda _: None,
        accuraterip=None,
        ctdb=None,
        mode=FetchMode.OFFLINE,
    )
    recovery = outcome.result.database_recovery[-1]

    assert any(
        interval.start <= conflict_frame < interval.end
        for interval in recovery.uncertain
    )
    # AR omits the first five sectors. Even a correct majority there cannot be
    # promoted to independently checked audio by a match elsewhere in the track.
    assert recovery.completed == (conflict_frame == 4000 and not wrong_majority)
    if recovery.completed:
        assert recovery.method == "AccurateRip"
    else:
        assert outcome.result.outputs == previous.outputs
    assert outcome.result.before_database_recovery is not None
    assert outcome.result.before_database_recovery.tracks == previous.tracks


class LateConflictDrive:
    """Introduce damage only in audio first acquired by database collection."""

    def __init__(self, inner: VirtualDrive) -> None:
        self.inner = inner
        self.info = inner.info
        self.layout = inner.layout

    @contextmanager
    def open(
        self, media_id: str, *, cancel: CancellationToken | None = None
    ) -> Iterator[ReadSession]:
        hits = 0

        def damage(block: ReadBlock, call: int) -> ReadBlock:
            nonlocal hits
            frame = TOTAL - 100 - block.start * 588
            if 0 <= frame < len(block.pcm) // 4:
                hits += 1
                if hits <= 3:
                    assert block.c2_masks is not None
                    masks = bytearray(block.c2_masks)
                    masks[frame + 1] = 0xF
                    block = replace(block, c2_masks=bytes(masks))
                if hits % 3 != 2:
                    data = bytearray(block.pcm)
                    data[frame * 4] ^= 1
                    return replace(block, pcm=bytes(data))
            return block

        with self.inner.open(media_id, cancel=cancel) as session:
            yield TransformSession(session, damage)


@pytest.mark.parametrize("restart", [False, True])
def test_failed_database_attempt_retains_new_conflicts_on_every_retry(
    tmp_path: Path, restart: bool
) -> None:
    original = flagged(disc(), pcm(0, TOTAL), 6500)
    database = tmp_path / "accuraterip.bin"
    database.write_bytes(RESPONSE)
    plan = make_plan(
        original.info,
        original.layout,
        [1, 2, 3],
        {},
        tmp_path,
        ExtractionSettings(
            read_sectors=SectorCount(32),
            read_mode=ReadMode.SECURE,
            secure=replace(LOW, use_c2=True),
        ),
        accuraterip_file=database,
    )
    previous = start_job(plan, original, CancellationToken())
    assert previous.phase == JobPhase.FAILED
    assert not any(
        read.recovery.conflicting_read_ranges
        for track in previous.tracks
        for read in track.passes
    )
    source = LateConflictDrive(original)
    codec = RecordCodec(JobResult)

    for _ in range(3):
        if restart:
            previous = codec.decode(codec.encode(previous), JobResult)
        previous = recover_job(
            plan,
            source,
            CancellationToken(),
            lambda _: None,
            accuraterip=None,
            ctdb=None,
            mode=FetchMode.OFFLINE,
        ).result
        recovery = previous.database_recovery[-1]
        assert not recovery.completed
        assert not previous.outputs
        assert any(
            interval.start <= TOTAL - 100 < interval.end
            for interval in recovery.uncertain
        )
