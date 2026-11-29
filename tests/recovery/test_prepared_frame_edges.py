"""Secure range output needs every selected frame under either offset sign."""

import hashlib
from pathlib import Path
from unittest.mock import patch

import pytest
from core.test_secure_reader import PCM, drive
from recovery.jobs import start_job

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.extraction.saved_audio import ReadWork, UnresolvedRead
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.jobs.model import JobPhase, PassComparison
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import FaultKind, ReadFault
from openaudiocopy.outputs.saved_audio import SavedAudioStore


@pytest.mark.parametrize("offset", [-9, 7])
@pytest.mark.parametrize("inside", [False, True])
def test_secure_output_checks_requested_edge_frames(
    tmp_path: Path, offset: int, inside: bool
) -> None:
    selected = SampleRange(SampleFramePosition(4 * 588), SampleFramePosition(6 * 588))
    required = selected.shifted(SampleFrameOffset(offset))
    if offset > 0:
        damaged = required.end - int(inside)
    else:
        damaged = required.start - int(not inside)
    source = drive(
        tuple(
            ReadFault(
                call=command,
                kind=FaultKind.C2_ERROR,
                c2_masks=((damaged, 15),),
                disc_relative=True,
            )
            for command in range(1, 250)
        )
    )
    plan = make_plan(
        source.info,
        source.layout,
        [],
        {},
        tmp_path,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            read_offset_frames=SampleFrameOffset(offset),
            read_sectors=SectorCount(1),
            secure=SecureSettings(quality=RecoveryQuality.LOW, use_c2=True),
            use_accuraterip=False,
            use_ctdb=False,
        ),
        output_mode=OutputMode.RANGE,
        selection=selected,
        range_name="selection",
        operation=ExtractionOperation.TEST_COPY,
    )
    result = start_job(plan, source, CancellationToken())
    if inside:
        assert result.phase == JobPhase.FAILED and not result.outputs
        return
    assert result.phase == JobPhase.COMPLETED, result.failure
    track = result.tracks[0]
    assert track.comparison == PassComparison.MATCH and track.output_checked
    digest = hashlib.sha256(PCM[required.start * 4 : required.end * 4]).hexdigest()
    assert len(track.passes) == 2
    assert all(
        p.independent and p.digest and p.digest.sha256 == digest for p in track.passes
    )


def test_contradiction_outside_output_withdraws_the_entire_edge(tmp_path: Path) -> None:
    source = drive()
    plan = make_plan(source.info, source.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    saved = store.reading(ReadPass.TEST, 1)
    token = CancellationToken()
    edge = SampleRange(SampleFramePosition(0), SampleFramePosition(588))
    requested = SampleRange(edge.start, SampleFramePosition(576))
    settings = SecureSettings(quality=RecoveryQuality.LOW, use_c2=True)
    count = settings.quality.attempts
    originals = tuple(
        ReadBlock(
            source.layout.media_id,
            SectorAddress(0),
            PCM[:2352],
            index + 1,
            True,
            bytes(587) + b"\x0f",
        )
        for index in range(count)
    )
    saved.save_work(ReadWork(edge, count), token)
    saved.failed(
        UnresolvedRead(
            edge,
            count,
            originals,
            (SampleRange(SampleFramePosition(587), edge.end),),
            recovering=True,
        ),
        token,
    )
    old = bytearray(PCM[: 587 * 4])
    old[580 * 4] ^= 1
    saved.save_confirmed((PcmBlock(edge.start, bytes(old), True),), token)

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(session, source.info, edge, settings, saved=saved)
        with pytest.raises(SecureReadError):
            reader.prepare(edge, token, lambda _: None, required_source=requested)
    assert saved.accepted_portions(requested, token) == ()
    history = saved.previous(edge, source.layout.media_id, token)
    assert history is not None and history.rejected_originals == count
    assert reader.report.attempts == 0


@pytest.mark.parametrize("already_assessed", [False, True])
def test_exhausted_comparison_survives_interruption(
    tmp_path: Path, already_assessed: bool
) -> None:
    source = drive()
    token = CancellationToken()
    plan = make_plan(source.info, source.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    saved = store.reading(ReadPass.TEST, 1)
    sector = SampleRange(SampleFramePosition(0), SampleFramePosition(588))
    settings = SecureSettings(quality=RecoveryQuality.HIGH, use_c2=True)
    attempts = settings.quality.attempts
    originals = tuple(
        ReadBlock(
            source.layout.media_id,
            SectorAddress(0),
            PCM[:2352],
            index + 1,
            True,
            bytes([15]) * 588,
        )
        for index in range(16)
    )
    saved.save_work(ReadWork(sector, attempts), token)
    prior_rejections = 2 if already_assessed else 0
    saved.failed(
        UnresolvedRead(
            sector,
            attempts,
            originals,
            (sector,),
            recovering=True,
            assessed=already_assessed,
            rejected_rounds=prior_rejections,
        ),
        token,
    )
    with source.open(source.layout.media_id) as session:
        reader = SecureReader(session, source.info, sector, settings, saved=saved)
        with (
            patch.object(reader, "_assess_block", side_effect=JobCancelled()),
            pytest.raises(JobCancelled),
        ):
            reader.prepare(sector, token, lambda _: None)
        store = SavedAudioStore.reopen(store.snapshot(), plan, token)
        saved = store.reading(ReadPass.TEST, 1)
        checkpoint = saved.previous(sector, source.layout.media_id, token)
        assert checkpoint is not None and checkpoint.assessed == already_assessed
        assert checkpoint.rejected_rounds == prior_rejections
        reader = SecureReader(session, source.info, sector, settings, saved=saved)
        with pytest.raises(SecureReadError):
            reader.prepare(sector, token, lambda _: None)
    history = saved.previous(sector, source.layout.media_id, token)
    assert history is not None and history.assessed
    assert history.rejected_rounds == (prior_rejections or 1)
    assert history.attempts == attempts and len(history.observations) == len(originals)
    assert reader.report.attempts == 0


def test_interrupted_new_displacement_requires_recheck_after_anchor_loss(
    tmp_path: Path,
) -> None:
    source = drive()
    token = CancellationToken()
    plan = make_plan(source.info, source.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    saved = store.reading(ReadPass.COPY, 1)
    anchor = SampleRange(SampleFramePosition(4 * 588), SampleFramePosition(5 * 588))
    edge = SampleRange(anchor.end, SampleFramePosition(6 * 588))
    raw = PCM[anchor.start * 4 : 7 * 2352]
    stale = raw[2 * 2352 : -4]
    blocks = tuple(
        ReadBlock(
            source.layout.media_id,
            SectorAddress(3),
            raw,
            index + 1,
            True,
            bytes(3 * 588 - 1) + b"\x0f",
        )
        for index in range(16)
    )
    settings = SecureSettings(quality=RecoveryQuality.HIGH, use_c2=True)
    cap = settings.quality.attempts
    saved.save_work(ReadWork(edge, cap), token)
    saved.failed(
        UnresolvedRead(
            edge,
            cap,
            blocks,
            (SampleRange(SampleFramePosition(edge.end - 1), edge.end),),
            recovering=True,
        ),
        token,
    )
    saved.save_confirmed(
        (PcmBlock(anchor.start, raw[:2352], True), PcmBlock(edge.start, stale, True)),
        token,
    )
    available = SampleRange(
        SampleFramePosition(0), SampleFramePosition(source.layout.lead_out * 588)
    )
    with source.open(source.layout.media_id) as session:
        reader = SecureReader(session, source.info, available, settings, saved=saved)
        with (
            patch(
                "openaudiocopy.core.extraction.secure.reader.align_read",
                side_effect=JobCancelled(),
            ),
            pytest.raises(JobCancelled),
        ):
            reader.check_saved_audio(edge, token, repeat=edge)
        history = saved.previous(edge, source.layout.media_id, token)
        assert (
            history
            and history.position_disputed
            and history.check_after_reads == len(blocks)
        )
        saved.invalidate_accepted(anchor, token)
        store = SavedAudioStore.reopen(store.snapshot(), plan, token)
        saved = store.reading(ReadPass.COPY, 1)
        reader = SecureReader(session, source.info, available, settings, saved=saved)
        reader.check_saved_audio(edge, token)
        assert not saved.pending_checks(edge) and not saved.accepted_portions(
            edge, token
        )
        assert reader.report.attempts == 0
