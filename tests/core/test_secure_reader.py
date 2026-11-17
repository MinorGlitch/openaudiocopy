"""Independent audio expectations for secure acquisition, not fixture self-agreement."""

import json
import struct
import wave
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from recovery.jobs import start_job

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, ReadBlock
from openaudiocopy.core.extraction.secure.agreement import compare_reads
from openaudiocopy.core.extraction.secure.alignment import Anchor, Candidate, align_read
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.recovery import (
    ReadMode,
    RecoveryPhase,
    RecoveryProgress,
    RecoveryQuality,
    RecoveryStatus,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import (
    FaultKind,
    MemoryPcm,
    ReadFault,
    VirtualDrive,
    demonstration_drive,
)
from openaudiocopy.outputs.report import result_text

SECTORS = 12
PCM = b"".join(
    struct.pack("<I", ((i + 1) * 0x9E3779B9) & 0xFFFFFFFF) for i in range(SECTORS * 588)
)
AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(SECTORS * 588))
LOW = SecureSettings(RecoveryQuality.LOW)


def drive(
    faults: tuple[ReadFault, ...] = (),
    *,
    caches: bool = False,
    bypass: bool = True,
    c2: bool = True,
) -> VirtualDrive:
    layout = DiscLayout(
        "secure-fixture",
        (DiscTrack(1, SectorAddress(0), SectorAddress(SECTORS)),),
        SectorAddress(SECTORS),
    )
    return VirtualDrive(
        layout,
        MemoryPcm(PCM),
        faults=faults,
        caches_audio=caches,
        supports_cache_bypass=bypass,
        supports_c2=c2,
    )


@pytest.mark.parametrize("sectors", [1, 2, 7, 12])
def test_clean_independent_reads_deliver_exact_pcm(sectors: int) -> None:
    source = drive()
    events: list[RecoveryProgress] = []

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(session, source.info, AVAILABLE, LOW, events.append)
        result = reader.read(
            SectorAddress(0), SectorCount(sectors), CancellationToken()
        )

        assert result.pcm == PCM[: sectors * 2352]
        assert (
            not result.fresh
        )  # ReadAgreement cannot masquerade as another device observation.
        assert reader.report.status == RecoveryStatus.CONSISTENT
        assert events and all(e.phase == RecoveryPhase.CHECKING for e in events)
        assert events[-1].unresolved_frames == 0
        # Boundary sectors are separate so most audio can use varied starts.
        assert (
            reader.report.attempts
            == reader.report.independent_reads
            == {1: 2, 2: 4, 7: 6, 12: 10}[sectors]
        )


@pytest.mark.parametrize("quality", list(RecoveryQuality))
def test_conflicting_reads_exhaust_the_selected_budget_without_guessing(
    quality: RecoveryQuality,
) -> None:
    faults = tuple(
        ReadFault(i, FaultKind.CORRUPT, corrupt_frames=(7,))
        for i in range(1, quality.attempts + 1, 2)
    )
    source = drive(faults)
    events: list[RecoveryProgress] = []

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session, source.info, AVAILABLE, SecureSettings(quality), events.append
        )

        with pytest.raises(SecureReadError) as error:
            reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

    assert error.value.report.attempts == quality.attempts
    assert error.value.report.status == RecoveryStatus.UNRESOLVED
    assert events[-1].phase == RecoveryPhase.REREADING
    assert events[-1].attempt == quality.attempts
    assert all(e.phase != RecoveryPhase.RECOVERED for e in events)
    assert error.value.report.unresolved_ranges == (
        SampleRange(SampleFramePosition(7), SampleFramePosition(8)),
    )


def test_transient_corruption_is_recovered_with_observed_frames() -> None:
    source = drive((ReadFault(1, FaultKind.CORRUPT, corrupt_frames=(1, 37, 587)),))
    events: list[RecoveryProgress] = []

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(session, source.info, AVAILABLE, LOW, events.append)

        assert (
            reader.read(SectorAddress(0), SectorCount(1), CancellationToken()).pcm
            == PCM[:2352]
        )
        assert reader.report.status == RecoveryStatus.RECOVERED
        assert reader.report.attempts == 16
        assert events[0].phase == RecoveryPhase.CHECKING
        assert all(e.phase == RecoveryPhase.REREADING for e in events[1:-1])
        assert events[-1].phase == RecoveryPhase.RECOVERED
        assert events[-1].unresolved_frames == 0
        assert reader.report.recovered_ranges == (
            SampleRange(SampleFramePosition(0), SampleFramePosition(588)),
        )


def test_sparse_damage_in_the_first_read_does_not_block_clean_rereads() -> None:
    source = drive(
        tuple(
            ReadFault(
                attempt,
                FaultKind.CORRUPT,
                corrupt_frames=tuple(range(820, 954, 6)),
                disc_relative=True,
            )
            for attempt in range(1, 17, 3)
        )
    )

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session,
            source.info,
            AVAILABLE,
            replace(LOW, align_reads=False),
        )
        result = reader.read(SectorAddress(1), SectorCount(1), CancellationToken())

    assert result.pcm == PCM[2352:4704]
    assert reader.report.status == RecoveryStatus.RECOVERED
    assert reader.report.attempts == reader.report.independent_reads == 16


@pytest.mark.parametrize("kind", [FaultKind.READ_ERROR, FaultKind.C2_ERROR])
def test_first_read_fault_explicitly_enters_recovery(kind: FaultKind) -> None:
    source = drive((ReadFault(1, kind, c2_masks=((7, 0xF),)),))
    events: list[RecoveryProgress] = []

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session, source.info, AVAILABLE, replace(LOW, use_c2=True), events.append
        )
        result = reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

    assert result.pcm == PCM[:2352]
    assert events[0].attempt == 1
    assert events[0].phase == RecoveryPhase.REREADING
    assert events[-1].phase == RecoveryPhase.RECOVERED


def test_bytewise_mixing_cannot_manufacture_an_unobserved_stereo_frame() -> None:
    values = [bytes.fromhex(word) for word in ("01000000", "00010000", "00000100")]
    # Each byte's majority is zero, but no observation contains the zero frame.
    result = compare_reads(
        [Candidate(v) for v in values * 4], 1, 6, CancellationToken()
    )

    assert result.pcm is None
    assert result.unresolved[0].frames == 1


@pytest.mark.parametrize("bypass", [False, True])
def test_cached_responses_are_not_independent_votes(bypass: bool) -> None:
    source = drive(caches=True)

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session, source.info, AVAILABLE, replace(LOW, bypass_cache=bypass)
        )

        if bypass:
            assert (
                reader.read(SectorAddress(0), SectorCount(1), CancellationToken()).pcm
                == PCM[:2352]
            )
            assert reader.report.nonfresh_reads == 0
        else:
            with pytest.raises(SecureReadError):
                reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

            assert reader.report.independent_reads == 1
            assert reader.report.nonfresh_reads == 15


def test_unsupported_cache_bypass_does_not_create_false_independence() -> None:
    source = drive(caches=True, bypass=False)

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(session, source.info, AVAILABLE, LOW)

        with pytest.raises(SecureReadError):
            reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

        assert reader.report.nonfresh_reads == 15


def test_same_acquisition_is_rejected_even_if_a_backend_mislabels_it_fresh() -> None:
    source = drive()

    with source.open(source.layout.media_id) as session:
        original = session.read

        def repeated(
            start: SectorAddress,
            count: SectorCount,
            cancel: CancellationToken,
            *,
            bypass_cache: bool = False,
            c2: bool = False,
        ) -> ReadBlock:
            return replace(
                original(start, count, cancel, bypass_cache=bypass_cache, c2=c2),
                acquisition_id=1,
            )

        # Wrap the protocol with an intentionally defective adapter.
        class RepeatedSession:
            layout = source.layout
            read = staticmethod(repeated)

        reader = SecureReader(RepeatedSession(), source.info, AVAILABLE, LOW)

        with pytest.raises(SecureReadError):
            reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

        assert reader.report.independent_reads == 1


@pytest.mark.parametrize("permanent", [False, True])
def test_c2_marked_frames_do_not_vote_even_when_their_pcm_matches(
    permanent: bool,
) -> None:
    faults = tuple(
        ReadFault(i, FaultKind.C2_ERROR, c2_masks=((9, 0xF),))
        for i in range(1, 17 if permanent else 4)
    )
    source = drive(faults)

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session, source.info, AVAILABLE, replace(LOW, use_c2=True)
        )

        if permanent:
            with pytest.raises(SecureReadError):
                reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

            assert reader.report.unresolved_ranges == (
                SampleRange(SampleFramePosition(9), SampleFramePosition(10)),
            )
        else:
            assert (
                reader.read(SectorAddress(0), SectorCount(1), CancellationToken()).pcm
                == PCM[:2352]
            )
            assert reader.report.status == RecoveryStatus.RECOVERED

        assert reader.report.c2_marked_frames == len(faults)


def test_c2_requests_are_rejected_when_source_cannot_supply_them() -> None:
    source = drive(c2=False)

    with (
        source.open(source.layout.media_id) as session,
        pytest.raises(DeviceError, match="C2") as error,
    ):
        SecureReader(session, source.info, AVAILABLE, replace(LOW, use_c2=True))

    assert error.value.code == DeviceErrorCode.UNSUPPORTED


@pytest.mark.parametrize("shift", [-588, -31, -1, 1, 31, 588])
def test_overlap_alignment_recovers_shifted_reads_without_losing_frames(
    shift: int,
) -> None:
    # The fourth requested sector has a preceding accepted anchor and guards.
    faults = tuple(
        ReadFault(i, FaultKind.SHIFT, shift_frames=shift) for i in range(7, 23)
    )
    source = drive(faults)

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session, source.info, AVAILABLE, replace(LOW, align_reads=True)
        )
        audio = b"".join(
            reader.read(SectorAddress(i), SectorCount(1), CancellationToken()).pcm
            for i in range(6)
        )

        assert audio == PCM[: 6 * 2352]
        # Negative shifts on reads starting at zero have no source pre-roll.
        # Early completion moves later faulted commands into following sectors,
        # where ten of these shifted reads now have enough preceding audio.
        assert reader.report.shifted_reads == (10 if shift < 0 else 16)
        assert reader.report.status == RecoveryStatus.RECOVERED


def test_silent_overlap_cannot_choose_between_different_following_audio() -> None:
    raw = bytes(16 * 4) + bytes.fromhex("01000000 02000000 03000000 04000000")
    block = ReadBlock("ambiguous", SectorAddress(0), raw)
    anchor = Anchor(SampleFramePosition(8), bytes(4 * 4))
    wanted = SampleRange(SampleFramePosition(12), SampleFramePosition(16))

    assert align_read(block, wanted, anchor, 4, CancellationToken()) is None


def test_equivalent_silent_alignments_preserve_all_c2_warnings() -> None:
    block = ReadBlock(
        "silence",
        SectorAddress(0),
        bytes(20 * 4),
        c2_masks=bytes(16) + b"\x0f" + bytes(3),
    )
    wanted = SampleRange(SampleFramePosition(12), SampleFramePosition(16))
    anchor = Anchor(SampleFramePosition(8), bytes(4 * 4))
    candidate = align_read(block, wanted, anchor, 4, CancellationToken())

    assert candidate is not None
    assert candidate.pcm == bytes(4 * 4)
    # Every frame can intersect the warning at one otherwise equivalent offset.
    assert candidate.c2 == bytes([0xF, 0xF, 0xF, 0xF])


def test_silent_c2_alignment_has_cancellation_checkpoints() -> None:
    block = ReadBlock(
        "silence", SectorAddress(0), bytes(75 * 2352), c2_masks=bytes(75 * 588)
    )
    wanted = SampleRange(SampleFramePosition(2 * 588), SampleFramePosition(74 * 588))
    anchor = Anchor(SampleFramePosition(588), bytes(2352))

    class CancelDuringAlignment(CancellationToken):
        checks = 0

        def check(self) -> None:
            self.checks += 1

            if self.checks == 10:
                self.cancel()

            super().check()

    token = CancelDuringAlignment()

    with pytest.raises(JobCancelled):
        align_read(block, wanted, anchor, 588, token)

    assert token.checks == 10


def test_read_errors_and_short_reads_retry_but_media_changes_abort() -> None:
    source = drive(
        (ReadFault(1, FaultKind.READ_ERROR), ReadFault(2, FaultKind.SHORT_READ))
    )

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(session, source.info, AVAILABLE, LOW)

        assert (
            reader.read(SectorAddress(0), SectorCount(1), CancellationToken()).pcm
            == PCM[:2352]
        )
        assert reader.report.read_errors == 2

    source = drive((ReadFault(2, FaultKind.MEDIA_CHANGE),))

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(session, source.info, AVAILABLE, LOW)

        with pytest.raises(DeviceError) as error:
            reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

        assert error.value.code == DeviceErrorCode.MEDIA_CHANGED
        assert reader.report.status == RecoveryStatus.INCOMPLETE


def test_recovery_observes_cancellation_between_attempts() -> None:
    source = drive((ReadFault(1, FaultKind.CORRUPT),))
    token = CancellationToken()

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session,
            source.info,
            AVAILABLE,
            LOW,
            lambda event: token.cancel() if event.attempt == 3 else None,
        )

        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(0), SectorCount(1), token)

        assert reader.report.attempts == 3
        assert reader.report.status == RecoveryStatus.INCOMPLETE


@pytest.mark.parametrize("wrong_media", [False, True])
def test_malformed_addressed_response_aborts_without_retry(wrong_media: bool) -> None:
    source = drive()
    calls = 0

    with source.open(source.layout.media_id) as session:

        def malformed(
            start: SectorAddress,
            count: SectorCount,
            cancel: CancellationToken,
            *,
            bypass_cache: bool = False,
            c2: bool = False,
        ) -> ReadBlock:
            nonlocal calls
            calls += 1
            block = session.read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)

            if calls == 1:
                return (
                    replace(block, media_id="other")
                    if wrong_media
                    else replace(block, start=SectorAddress(start + 1))
                )

            return block

        class MalformedSession:
            layout = source.layout
            read = staticmethod(malformed)

        reader = SecureReader(MalformedSession(), source.info, AVAILABLE, LOW)

        with pytest.raises(DeviceError) as error:
            reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

        assert error.value.code == (
            DeviceErrorCode.MEDIA_CHANGED
            if wrong_media
            else DeviceErrorCode.READ_FAILED
        )
        assert calls == 1
        assert reader.report.status == RecoveryStatus.INCOMPLETE
        assert reader.report.independent_reads == 0


@pytest.mark.parametrize("quality", [RecoveryQuality.MEDIUM, RecoveryQuality.HIGH])
def test_additional_round_resolves_first_round_tie(quality: RecoveryQuality) -> None:
    source = drive(tuple(ReadFault(i, FaultKind.CORRUPT) for i in range(1, 17, 2)))

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(session, source.info, AVAILABLE, SecureSettings(quality))

        assert (
            reader.read(SectorAddress(0), SectorCount(1), CancellationToken()).pcm
            == PCM[:2352]
        )
        assert reader.report.attempts == 32
        assert reader.report.status == RecoveryStatus.RECOVERED


@pytest.mark.parametrize("read_sectors", [1, 7, 32])
def test_secure_extraction_still_produces_reference_accuraterip_results(
    tmp_path: Path, read_sectors: int
) -> None:
    source = demonstration_drive(read_latency=0)
    response = Path(__file__).parents[1] / "fixtures/accuraterip/virtual-disc.bin"
    settings = ExtractionSettings(
        SectorCount(read_sectors), read_mode=ReadMode.SECURE, secure=LOW
    )
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2, 3],
        {},
        tmp_path,
        settings,
        accuraterip_file=response,
    )
    events: list[JobProgress] = []
    result = start_job(plan, source, CancellationToken(), events.append)

    assert result.phase == JobPhase.COMPLETED
    assert all(t.recovery.status == RecoveryStatus.CONSISTENT for t in result.tracks)
    assert all(
        t.accuraterip.status == VerificationStatus.VERIFIED for t in result.tracks
    )
    assert [e.work_done for e in events] == sorted(e.work_done for e in events)
    assert events[-1].work_done == events[-1].work_total
    assert any(e.recovery is not None for e in events)


def test_unresolved_track_is_not_published_and_results_survives_in_manifest(
    tmp_path: Path,
) -> None:
    source = drive(
        tuple(
            ReadFault(i, FaultKind.C2_ERROR, c2_masks=((9, 0xF),), disc_relative=True)
            for i in range(1, 256)
        )
    )
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=replace(LOW, use_c2=True)),
    )
    result = start_job(plan, source, CancellationToken())

    assert result.phase == JobPhase.FAILED
    assert result.failure is not None and result.failure.code == "unresolved_audio"
    assert result.tracks[0].recovery.status == RecoveryStatus.UNRESOLVED
    assert result.tracks[0].accuraterip.status == VerificationStatus.NOT_RUN
    assert not list(tmp_path.rglob("*.wav"))
    assert result.saved_audio is not None
    assert list(tmp_path.rglob("*.pcm")) == [result.saved_audio.path]
    assert result.saved_audio.attempts[0].attempts == 16
    assert "Suspicious position 0:00:00" in result_text(result)
    assert result.directory is not None

    saved = json.loads((result.directory / "job.json").read_text())

    assert saved["result"]["tracks"][0]["passes"][0]["recovery"][
        "unresolved_ranges"
    ] == [{"start": 9, "end": 10}]


def test_secure_offset_delivery_preserves_correct_pcm_and_source_locations(
    tmp_path: Path,
) -> None:
    layout = DiscLayout(
        "offset-recovery",
        (
            DiscTrack(1, SectorAddress(2), SectorAddress(9)),
            DiscTrack(2, SectorAddress(9), SectorAddress(10)),
        ),
        SectorAddress(10),
    )
    source = VirtualDrive(
        layout,
        MemoryPcm(PCM),
        faults=(ReadFault(1, FaultKind.CORRUPT, corrupt_frames=(100,)),),
    )
    settings = ExtractionSettings(
        read_mode=ReadMode.SECURE,
        secure=LOW,
        read_offset_frames=SampleFrameOffset(1),
        use_accuraterip=False,
    )
    plan = make_plan(source.info, layout, [1], {}, tmp_path, settings)
    result = start_job(plan, source, CancellationToken())

    assert result.phase == JobPhase.COMPLETED

    track = result.tracks[0]

    assert track.recovery.status == RecoveryStatus.RECOVERED
    assert track.output is not None

    with wave.open(str(track.output), "rb") as audio:
        assert audio.readframes(audio.getnframes()) == PCM[2 * 2352 + 4 : 9 * 2352 + 4]


@pytest.mark.parametrize("c2", [False, True])
def test_agreeing_wrong_reads_still_fail_accuraterip(tmp_path: Path, c2: bool) -> None:
    source = demonstration_drive(
        read_latency=0,
        # Persistent disc-position damage survives varied command boundaries.
        faults=tuple(
            ReadFault(i, FaultKind.CORRUPT, corrupt_frames=(3000,), disc_relative=True)
            for i in range(1, 100)
        ),
    )
    response = Path(__file__).parents[1] / "fixtures/accuraterip/virtual-disc.bin"
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=replace(LOW, use_c2=c2)),
        accuraterip_file=response,
    )
    result = start_job(plan, source, CancellationToken())

    assert result.phase == JobPhase.COMPLETED
    expected = RecoveryStatus.C2_CLEAN if c2 else RecoveryStatus.CONSISTENT
    assert result.tracks[0].recovery.status == expected
    assert result.tracks[0].accuraterip.status == VerificationStatus.MISMATCH


def test_recovered_pcm_matches_offline_reference_after_real_corruption(
    tmp_path: Path,
) -> None:
    source = demonstration_drive(
        read_latency=0,
        faults=(
            ReadFault(5, FaultKind.CORRUPT, corrupt_frames=(3000,), disc_relative=True),
        ),
    )
    response = Path(__file__).parents[1] / "fixtures/accuraterip/virtual-disc.bin"
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=LOW),
        accuraterip_file=response,
    )
    result = start_job(plan, source, CancellationToken())

    assert result.phase == JobPhase.COMPLETED
    assert result.tracks[0].recovery.status == RecoveryStatus.RECOVERED
    assert result.tracks[0].accuraterip.status == VerificationStatus.VERIFIED


@pytest.mark.parametrize("cancelled", [False, True])
def test_later_secure_failure_or_cancel_keeps_earlier_track(
    tmp_path: Path,
    cancelled: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Advance the event clock deterministically so throttling cannot hide the
    # third retry on a zero-latency virtual drive.
    ticks = iter(range(1000))
    monkeypatch.setattr(
        "openaudiocopy.core.jobs.progress.time",
        SimpleNamespace(monotonic=lambda: next(ticks)),
    )
    layout = DiscLayout(
        "partial-secure",
        (
            DiscTrack(1, SectorAddress(0), SectorAddress(4)),
            DiscTrack(2, SectorAddress(4), SectorAddress(8)),
        ),
        SectorAddress(8),
    )
    source = VirtualDrive(
        layout,
        MemoryPcm(PCM),
        faults=tuple(
            ReadFault(
                i,
                FaultKind.C2_ERROR,
                c2_masks=((4 * 588 + 10, 0xF),),
                disc_relative=True,
            )
            # Keep the same track damaged regardless of whether initial reads
            # visit adjacent blocks in a sweep or finish each block immediately.
            for i in range(1, 128)
        ),
    )
    plan = make_plan(
        source.info,
        layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=replace(LOW, use_c2=True)),
    )
    token = CancellationToken()

    def progress(event: JobProgress) -> None:
        if (
            cancelled
            and event.track_number == 2
            and event.recovery
            and event.recovery.attempt == 3
        ):
            token.cancel()

    result = start_job(plan, source, token, progress)

    assert result.phase == (JobPhase.CANCELLED if cancelled else JobPhase.FAILED)
    assert result.tracks[0].output is not None and result.tracks[0].output.exists()
    assert result.tracks[1].output is None
    assert result.tracks[1].recovery.status == (
        RecoveryStatus.INCOMPLETE if cancelled else RecoveryStatus.UNRESOLVED
    )
    assert result.directory is not None
    assert list(result.directory.rglob("*.wav")) == [result.tracks[0].output]
    assert all(
        path.samefile(result.tracks[0].output) for path in tmp_path.rglob("*.wav")
    )
    if cancelled:
        assert result.saved_audio is not None
        assert result.saved_audio.blocks
        assert list(tmp_path.rglob("*.pcm")) == [result.saved_audio.path]
    else:
        assert result.saved_audio is not None
        assert list(tmp_path.rglob("*.pcm")) == [result.saved_audio.path]
