"""Verifier regressions for early-check history and publication safeguards."""

from dataclasses import replace
from pathlib import Path

import pytest
from core.test_secure_alignment_and_windows import TransformSession
from core.test_secure_reader import AVAILABLE, LOW, PCM, drive

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.extraction.saved_audio import SavedAudio
from openaudiocopy.core.extraction.secure.agreement import ReadAgreement
from openaudiocopy.core.extraction.secure.alignment import Anchor, Candidate
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.extraction.secure.reconstruction import Reconstruction
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import ReadObservation
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.devices.virtual import FaultKind, ReadFault
from openaudiocopy.outputs.saved_audio import SavedAudioStore
from openaudiocopy.persistence.records import RecordCodec


@pytest.mark.parametrize("interrupt", (False, True))
def test_c2_marked_original_does_not_restart_clean_support_after_resume(
    tmp_path: Path, interrupt: bool
) -> None:
    source = drive(
        (
            ReadFault(
                call=1,
                kind=FaultKind.C2_ERROR,
                c2_masks=tuple((frame, 15) for frame in range(8 * 588, 10 * 588)),
                disc_relative=True,
            ),
        )
    )
    settings = replace(LOW, use_c2=True)
    plan = make_plan(source.info, source.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    token = CancellationToken()

    def observe(value: ReadObservation) -> None:
        if interrupt and value.attempt == 4:
            token.cancel()
            token.check()

    with source.open(source.layout.media_id) as native:
        session = TransformSession(native, lambda block, call: block)
        reader = SecureReader(
            session,
            source.info,
            AVAILABLE,
            settings,
            saved=store.reading(ReadPass.COPY, 1),
            observe=observe,
        )
        if interrupt:
            with pytest.raises(JobCancelled):
                reader.read(SectorAddress(8), SectorCount(2), token)
            codec = RecordCodec(SavedAudio)
            snapshot = codec.decode(codec.encode(store.snapshot()), SavedAudio)
            assert len(snapshot.attempts) == 1
            assert snapshot.attempts[0].attempts == 4
            assert len(snapshot.attempts[0].observations) == 4
            token = CancellationToken()
            store = SavedAudioStore.reopen(snapshot, plan, token)
            reader = SecureReader(
                session,
                source.info,
                AVAILABLE,
                settings,
                saved=store.reading(ReadPass.COPY, 1),
            )
        result = reader.read(SectorAddress(8), SectorCount(2), token)

        # Six clean originals become available at the same point in either run.
        # The C2-marked original remains in history but supplies no target vote.
        assert len(session.requests) == 7
        assert result.pcm == PCM[8 * 2352 : 10 * 2352]
    assert not store.snapshot().attempts


@pytest.mark.parametrize("conflict", ("value", "ordering"))
@pytest.mark.parametrize("cancel_point", ("after_check", "withdrawal"))
def test_reconstruction_only_dispute_withdraws_old_coverage_before_round_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    conflict: str,
    cancel_point: str,
) -> None:
    source = drive((ReadFault(1, FaultKind.READ_ERROR),))
    plan = make_plan(source.info, source.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    saved = store.reading(ReadPass.COPY, 1)
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(588))
    disputed = SampleRange(SampleFramePosition(0), SampleFramePosition(1))
    token = CancellationToken()
    comparisons: list[int] = []
    partial_saved = False

    def reconstructed(
        self: SecureReader,
        observations: list[ReadBlock],
        candidates: list[Candidate],
        span: SampleRange,
        anchor: Anchor | None,
        cancel: CancellationToken,
        *,
        inherited_reads: int = 0,
    ) -> Reconstruction:
        # This test owns publication, not sample-placement conformance. Model a
        # dispute found only by fragment mapping, beyond the unanimous ordinary
        # candidates. Every device read and saved-state transition remains real.
        assert span == wanted
        comparisons.append(len(observations))
        if len(observations) < 6:
            return Reconstruction(
                ordering_required=True,
                agreement=ReadAgreement(
                    pcm=None,
                    unresolved=(
                        SampleRange(SampleFramePosition(294), SampleFramePosition(588)),
                    ),
                    portions=(
                        PcmBlock(SampleFramePosition(0), PCM[: 294 * 4], observed=True),
                    ),
                ),
            )
        changed = bytearray(PCM[:2352])
        changed[0] ^= 0x55
        return Reconstruction(
            ordering_required=True,
            agreement=ReadAgreement(
                pcm=bytes(changed),
                unresolved=(),
                conflicting_ranges=(disputed,) if conflict == "value" else (),
                ordering_conflicts=(disputed,) if conflict == "ordering" else (),
            ),
        )

    def publication() -> None:
        nonlocal partial_saved
        coverage = saved.accepted_portions(wanted, CancellationToken())
        partial_saved |= bool(coverage)
        if cancel_point == "withdrawal" and partial_saved and not coverage:
            token.cancel()
            token.check()

    def observe(value: ReadObservation) -> None:
        assert not value.accepted
        if cancel_point == "after_check" and value.attempt == 7:
            token.cancel()
            token.check()

    monkeypatch.setattr(SecureReader, "_check_recovery", reconstructed)
    store.changed = publication
    with source.open(source.layout.media_id) as native:
        session = TransformSession(native, lambda block, call: block)
        reader = SecureReader(
            session,
            source.info,
            AVAILABLE,
            LOW,
            saved=saved,
            observe=observe,
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(0), SectorCount(1), token)
        assert len(session.requests) == 7

    assert partial_saved
    assert comparisons == [3, 6]
    assert not saved.accepted_portions(wanted, CancellationToken())
    assert not saved.accepted(SectorAddress(0), SectorCount(1), CancellationToken())
    ranges = reader.report.conflicting_read_ranges
    if conflict == "ordering":
        ranges = reader.report.conflicting_order_ranges
    assert ranges == (disputed,)
    snapshot = store.snapshot()
    assert snapshot.attempts[0].attempts == 7
    assert len(snapshot.attempts[0].observations) == 6
