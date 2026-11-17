"""Early full comparisons preserve acquisition, publication, and resume rules."""

from dataclasses import replace
from pathlib import Path

import pytest
from core.test_secure_alignment_and_windows import TransformSession
from core.test_secure_reader import AVAILABLE, LOW, PCM, drive

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.saved_audio import SavedAudio
from openaudiocopy.core.extraction.secure.agreement import (
    AgreementAssessment,
    ReadAgreement,
)
from openaudiocopy.core.extraction.secure.alignment import Anchor, Candidate
from openaudiocopy.core.extraction.secure.confirmed import ConfirmedAudio
from openaudiocopy.core.extraction.secure.progress import ReadProgress
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.extraction.secure.reconstruction import Reconstruction
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import ReadObservation
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.devices.virtual import FaultKind, ReadFault
from openaudiocopy.outputs.saved_audio import SavedAudioStore
from openaudiocopy.persistence.records import RecordCodec


@pytest.mark.parametrize("diagnostics", (False, True))
@pytest.mark.parametrize("c2", (False, True))
def test_early_recovery_is_independent_of_progress_observers(
    diagnostics: bool, c2: bool
) -> None:
    source = drive((ReadFault(1, FaultKind.READ_ERROR),))
    observations: list[ReadObservation] = []
    with source.open(source.layout.media_id) as session:
        transport = TransformSession(session, lambda block, call: block)
        reader = SecureReader(
            transport,
            source.info,
            AVAILABLE,
            replace(LOW, use_c2=c2),
            observe=observations.append if diagnostics else None,
        )
        result = reader.read(SectorAddress(0), SectorCount(1), CancellationToken())
        assert len(transport.requests) == reader.report.attempts == 7

    assert result.pcm == PCM[:2352]
    assert reader.report.independent_reads == 6
    if diagnostics:
        assert observations[-1].accepted
        assert not any(item.accepted for item in observations[:-1])


@pytest.mark.parametrize("cancel_point", ("scheduling", "comparison", "accepted"))
def test_early_comparison_resume_uses_saved_originals_before_any_new_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel_point: str
) -> None:
    source = drive((ReadFault(1, FaultKind.READ_ERROR),))
    plan = make_plan(source.info, source.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    token = CancellationToken()
    assess = ReadProgress.assess
    compare = SecureReader._assess_block

    def scheduling(
        self: ReadProgress,
        block: ReadBlock | None,
        candidate: Candidate | None,
        observations: list[ReadBlock],
        candidates: list[Candidate],
        required: int,
        cancel: CancellationToken,
        *,
        recovering: bool,
        accepted_pcm: bytes | None,
    ) -> AgreementAssessment:
        if len(observations) == 6 and cancel_point == "scheduling":
            token.cancel()
            token.check()
        return assess(
            self,
            block,
            candidate,
            observations,
            candidates,
            required,
            cancel,
            recovering=recovering,
            accepted_pcm=accepted_pcm,
        )

    def comparison(
        self: SecureReader,
        confirmed: ConfirmedAudio,
        observations: list[ReadBlock],
        candidates: list[Candidate],
        anchor: Anchor | None,
        cancel: CancellationToken,
    ) -> tuple[Reconstruction, ReadAgreement]:
        if len(observations) == 6 and cancel_point == "comparison":
            token.cancel()
            token.check()
        return compare(self, confirmed, observations, candidates, anchor, cancel)

    def accepted(item: ReadObservation) -> None:
        if item.accepted and cancel_point == "accepted":
            token.cancel()
            token.check()

    with monkeypatch.context() as patch:
        patch.setattr(ReadProgress, "assess", scheduling)
        patch.setattr(SecureReader, "_assess_block", comparison)
        with source.open(source.layout.media_id) as session:
            transport = TransformSession(session, lambda block, call: block)
            reader = SecureReader(
                transport,
                source.info,
                AVAILABLE,
                LOW,
                saved=store.reading(ReadPass.COPY, 1),
                observe=accepted,
            )
            with pytest.raises(JobCancelled):
                reader.read(SectorAddress(0), SectorCount(1), token)
            assert len(transport.requests) == 7

    codec = RecordCodec(SavedAudio)
    snapshot = codec.decode(codec.encode(store.snapshot()), SavedAudio)
    if cancel_point != "accepted":
        assert snapshot.attempts[0].attempts == 7
        assert len(snapshot.attempts[0].observations) == 6
    if cancel_point == "comparison":
        assert snapshot.attempts[0].check_after_reads == 6
    token = CancellationToken()
    resumed = SavedAudioStore.reopen(snapshot, plan, token)
    clean = drive()
    with clean.open(clean.layout.media_id) as session:
        monkeypatch.setattr(
            session, "read", lambda *args, **kwargs: pytest.fail("Unexpected new read")
        )
        reader = SecureReader(
            session,
            clean.info,
            AVAILABLE,
            LOW,
            saved=resumed.reading(ReadPass.COPY, 1),
        )
        result = reader.read(SectorAddress(0), SectorCount(1), token)
        assert result.pcm == PCM[:2352]
        assert reader.report.attempts == 0
    assert not resumed.snapshot().attempts
