"""Exercise real secure extraction, virtual sample faults and saved read results."""

import json
import random
import struct
import wave
from dataclasses import replace
from pathlib import Path

import pytest
from recovery.jobs import start_job

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.recovery import (
    ReadMode,
    RecoveryQuality,
    RecoveryStatus,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.sample_slips import SampleSlip
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive
from openaudiocopy.outputs.report import result_text

RANDOM = random.Random(71632)
PCM = b"".join(struct.pack("<H", RANDOM.randrange(65536)) for _ in range(12 * 1176))
LAYOUT = DiscLayout(
    "slip-disc",
    (DiscTrack(1, SectorAddress(0), SectorAddress(12)),),
    SectorAddress(12),
)
AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(12 * 588))
LOW = SecureSettings(RecoveryQuality.LOW)


def faults(
    amount: int, *, first_call: int = 1, word_origin: int = 0
) -> tuple[ReadFault, ...]:
    return tuple(
        ReadFault(
            index + first_call,
            FaultKind.SAMPLE_SLIP,
            disc_relative=True,
            sample_slips=(
                SampleSlip(
                    word_origin + 100 + index % 8 * 100,
                    remove=max(0, amount),
                    repeat=max(0, -amount),
                ),
            ),
        )
        for index in range(16)
    )


@pytest.mark.parametrize("amount", [1, 2, 3, -1, -2, -3])
def test_virtual_faults_recover_without_an_intact_read(amount: int) -> None:
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM), faults=faults(amount))

    with drive.open(LAYOUT.media_id) as session:
        reader = SecureReader(session, drive.info, AVAILABLE, LOW)
        actual = reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

        assert actual.pcm == PCM[:2352]
        assert reader.report.attempts == reader.report.independent_reads == 16
        assert reader.report.status == RecoveryStatus.RECOVERED
        assert reader.report.reconstructed_frames == 588
        assert reader.report.reconstructed_spans


@pytest.mark.parametrize("amount", [1, -1, 4, -4])
def test_reconstruction_crosses_requested_sector_boundaries(amount: int) -> None:
    drive = VirtualDrive(
        LAYOUT,
        MemoryPcm(PCM),
        faults=faults(amount, first_call=3, word_origin=5 * 1176 + 700),
    )

    with drive.open(LAYOUT.media_id) as session:
        reader = SecureReader(
            session, drive.info, AVAILABLE, replace(LOW, align_reads=True)
        )

        assert (
            reader.read(SectorAddress(4), SectorCount(1), CancellationToken()).pcm
            == PCM[4 * 2352 : 5 * 2352]
        )
        assert (
            reader.read(SectorAddress(5), SectorCount(2), CancellationToken()).pcm
            == PCM[5 * 2352 : 7 * 2352]
        )
        assert reader.report.reconstructed_frames == 1176


def test_freshness_is_required_for_fragment_reconstruction() -> None:
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM), faults=faults(1), caches_audio=True)

    with drive.open(LAYOUT.media_id) as session:
        reader = SecureReader(
            session, drive.info, AVAILABLE, replace(LOW, bypass_cache=False)
        )

        with pytest.raises(SecureReadError):
            reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

        assert reader.report.independent_reads == 1
        assert reader.report.reconstructed_frames == 0


def test_odd_slip_propagates_c2_to_both_affected_channel_pairs() -> None:
    fault = ReadFault(
        1,
        FaultKind.SAMPLE_SLIP,
        c2_masks=((100, 0xF),),
        sample_slips=(SampleSlip(100, remove=1),),
    )
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM), faults=(fault,))

    with drive.open(LAYOUT.media_id) as session:
        actual = session.read(
            SectorAddress(0), SectorCount(1), CancellationToken(), c2=True
        )

    expected = PCM[:200] + PCM[202:2354]

    assert actual.pcm == expected
    assert actual.c2_masks is not None
    assert [index for index, value in enumerate(actual.c2_masks) if value] == [99, 100]


def test_job_records_reconstruction_and_exact_audio(tmp_path: Path) -> None:
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM), faults=faults(1))
    plan = make_plan(
        drive.info,
        LAYOUT,
        [1],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=LOW),
    )
    result = start_job(plan, drive, CancellationToken(), lambda _: None)

    assert result.phase == JobPhase.COMPLETED
    assert result.directory is not None

    output = result.tracks[0].output

    assert output is not None

    with wave.open(str(output), "rb") as audio:
        assert audio.readframes(audio.getnframes()) == PCM

    manifest = json.loads((result.directory / "job.json").read_text())
    saved = manifest["result"]["tracks"][0]["passes"][0]["recovery"]

    assert saved["reconstructed_frames"] == 588
    assert saved["reconstructed_spans"][0]["observations"]
    # Detailed recovery results belongs in the manifest, not EAC-style log fields.
    assert "Frames reconstructed from original fragments" not in result_text(result)
    assert "Copy OK" in result_text(result)


def test_cancellation_during_reconstruction_does_not_publish_audio() -> None:
    class CancelDuringMapping(CancellationToken):
        checks = 0

        def check(self) -> None:
            self.checks += 1

            if self.checks == 500:
                self.cancel()

            super().check()

    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM), faults=faults(1))
    token = CancelDuringMapping()

    with drive.open(LAYOUT.media_id) as session:
        reader = SecureReader(session, drive.info, AVAILABLE, LOW)

        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(0), SectorCount(1), token)

        assert reader.report.status == RecoveryStatus.INCOMPLETE
        assert reader.report.attempts == 16
        assert not reader.report.reconstructed_spans


def test_virtual_duplication_keeps_packet_length_and_truncates_the_tail() -> None:
    fault = ReadFault(
        1, FaultKind.SAMPLE_SLIP, sample_slips=(SampleSlip(100, repeat=1),)
    )
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM), faults=(fault,))

    with drive.open(LAYOUT.media_id) as session:
        actual = session.read(SectorAddress(11), SectorCount(1), CancellationToken())

    assert len(actual.pcm) == 2352
    assert actual.pcm[-2:] == PCM[-4:-2]


def test_virtual_omission_cannot_invent_audio_beyond_disc_end() -> None:
    fault = ReadFault(
        1, FaultKind.SAMPLE_SLIP, sample_slips=(SampleSlip(100, remove=1),)
    )
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM), faults=(fault,))

    with drive.open(LAYOUT.media_id) as session, pytest.raises(DeviceError) as error:
        session.read(SectorAddress(11), SectorCount(1), CancellationToken())

    assert error.value.code == DeviceErrorCode.READ_FAILED


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("defect", ["reference-corruption", "packet-extension"])
def test_reader_recovers_the_same_observations_in_either_order(
    reverse: bool, defect: str
) -> None:
    scripted = list(faults(1))

    if defect == "reference-corruption":
        scripted[0] = replace(scripted[0], corrupt_frames=(25,))
    else:
        scripted[:8] = [
            replace(
                fault, sample_slips=(SampleSlip(fault.sample_slips[0].word, repeat=1),)
            )
            for fault in scripted[:8]
        ]

    if reverse:
        scripted.reverse()

    scripted = [replace(fault, call=index + 1) for index, fault in enumerate(scripted)]
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM), faults=tuple(scripted))

    with drive.open(LAYOUT.media_id) as session:
        # Enforce one-sector packets so recovery really needs another original
        # observation's tail, rather than succeeding through a larger window.
        reader = SecureReader(
            session,
            replace(drive.info, max_read_sectors=SectorCount(1)),
            AVAILABLE,
            LOW,
        )
        actual = reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

        assert actual.pcm == PCM[:2352]
        assert reader.report.reconstructed_frames == 588


@pytest.mark.parametrize("fault_kind", [FaultKind.READ_ERROR, FaultKind.C2_ERROR])
@pytest.mark.parametrize("frame", [bytes(4), struct.pack("<hh", 100, 200)])
def test_identical_repetitive_audio_recovers_after_a_transient_failure(
    fault_kind: FaultKind, frame: bytes
) -> None:
    drive = VirtualDrive(
        LAYOUT,
        MemoryPcm(frame * (12 * 588)),
        faults=(ReadFault(1, fault_kind, c2_masks=((100, 0xF),)),),
    )

    with drive.open(LAYOUT.media_id) as session:
        reader = SecureReader(session, drive.info, AVAILABLE, replace(LOW, use_c2=True))

        assert (
            reader.read(SectorAddress(0), SectorCount(1), CancellationToken()).pcm
            == frame * 588
        )
        assert reader.report.status == RecoveryStatus.RECOVERED
        assert not reader.report.unresolved_ranges


def test_reader_accounts_for_a_reference_omission_next_to_a_c2_flag() -> None:
    scripted = (
        ReadFault(
            1,
            FaultKind.SAMPLE_SLIP,
            c2_masks=((95, 0xF),),
            sample_slips=(SampleSlip(200, remove=1),),
        ),
    ) + tuple(
        ReadFault(
            index + 1,
            FaultKind.SAMPLE_SLIP,
            sample_slips=(SampleSlip(400 + index % 8 * 60, repeat=1),),
        )
        for index in range(1, 16)
    )
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM), faults=scripted)

    with drive.open(LAYOUT.media_id) as session:
        reader = SecureReader(session, drive.info, AVAILABLE, replace(LOW, use_c2=True))
        actual = reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

        assert actual.pcm == PCM[:2352]
        assert reader.report.reconstructed_frames == 588


@pytest.mark.parametrize("slip", [False, True])
@pytest.mark.parametrize("extra_reads", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("usable_fragment", [False, True])
def test_surviving_fragments_resolve_the_correct_majority_without_guessing_placement(
    slip: bool,
    extra_reads: bool,
    reverse: bool,
    usable_fragment: bool,
) -> None:
    unplaced_flags = (
        tuple(range(4 * 588, 5 * 588))
        if usable_fragment
        else tuple(frame for frame in range(12 * 588) if frame != 5 * 588 + 250)
    )
    scripted = tuple(
        ReadFault(
            index + 2,
            FaultKind.SAMPLE_SLIP,
            corrupt_frames=(5 * 588 + 250,)
            if index < 6
            else tuple(range(4 * 588, 5 * 588))
            if index >= 9 and usable_fragment
            else (),
            c2_masks=((5 * 588 + 200, 0xF),)
            if index == 0
            else tuple((frame, 0xF) for frame in unplaced_flags)
            if index >= 9
            else (),
            sample_slips=(SampleSlip(5 * 1176 + 800, remove=1),)
            if index == 0 and slip
            else (SampleSlip(4 * 1176 + 400, remove=1),)
            if index >= 9 and usable_fragment
            else (),
            disc_relative=True,
        )
        for index in range(16)
    )

    if reverse:
        scripted = tuple(
            replace(fault, call=index + 2)
            for index, fault in enumerate(reversed(scripted))
        )

    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM), faults=scripted)
    settings = SecureSettings(
        RecoveryQuality.MEDIUM if extra_reads else RecoveryQuality.LOW,
        align_reads=True,
        use_c2=True,
    )

    with drive.open(LAYOUT.media_id) as session:
        reader = SecureReader(session, drive.info, AVAILABLE, settings)

        assert (
            reader.read(SectorAddress(4), SectorCount(1), CancellationToken()).pcm
            == PCM[4 * 2352 : 5 * 2352]
        )

        if extra_reads or usable_fragment:
            assert (
                reader.read(SectorAddress(5), SectorCount(1), CancellationToken()).pcm
                == PCM[5 * 2352 : 6 * 2352]
            )
            assert reader.report.attempts == (17 if usable_fragment else 33)

            if usable_fragment:
                source_span = next(
                    span
                    for span in reader.report.reconstructed_spans
                    if span.source.start <= 5 * 588 + 250 < span.source.end
                )

                assert len(source_span.observations) == 10
        else:
            with pytest.raises(SecureReadError):
                reader.read(SectorAddress(5), SectorCount(1), CancellationToken())

            assert any(
                span.start <= 5 * 588 + 250 < span.end
                for span in reader.report.unresolved_ranges
            )


@pytest.mark.parametrize("reverse", [False, True])
def test_six_clean_reads_replace_a_flagged_reference_value(reverse: bool) -> None:
    scripted = [
        replace(
            fault,
            c2_masks=((25, 0xF),) if index < 10 else (),
            corrupt_frames=(25,) if index == 0 else (),
        )
        for index, fault in enumerate(faults(1))
    ]

    if reverse:
        scripted.reverse()

    # A warning outside the disputed value starts recovery in either order.
    scripted[0] = replace(scripted[0], c2_masks=scripted[0].c2_masks + ((10, 0xF),))

    drive = VirtualDrive(
        LAYOUT,
        MemoryPcm(PCM),
        faults=tuple(
            replace(fault, call=index + 1) for index, fault in enumerate(scripted)
        ),
    )

    with drive.open(LAYOUT.media_id) as session:
        reader = SecureReader(session, drive.info, AVAILABLE, replace(LOW, use_c2=True))

        assert (
            reader.read(SectorAddress(0), SectorCount(1), CancellationToken()).pcm
            == PCM[:2352]
        )


@pytest.mark.parametrize("present_first", [False, True])
@pytest.mark.parametrize("clean_reads", [0, 5, 6])
@pytest.mark.parametrize(
    ("maximum", "slip", "affected_frame", "corrupt_flagged"),
    [
        (1, SampleSlip(500, remove=2), 250, True),
        (64, SampleSlip(500, remove=2), 250, True),
        (1, SampleSlip(500, repeat=2), 587, False),
    ],
)
def test_reconstruction_length_is_independent_of_c2_sample_values(
    present_first: bool,
    clean_reads: int,
    maximum: int,
    slip: SampleSlip,
    affected_frame: int,
    corrupt_flagged: bool,
) -> None:
    scripted = [
        ReadFault(1, FaultKind.SAMPLE_SLIP, sample_slips=(slip,)),
    ]

    for index in range(15):
        flagged = index >= clean_reads
        scripted.append(
            ReadFault(
                index + 2,
                FaultKind.SAMPLE_SLIP,
                c2_masks=((affected_frame, 0xF),) if flagged else (),
                corrupt_frames=(affected_frame,) if flagged and corrupt_flagged else (),
            )
        )

    if present_first:
        scripted[0], scripted[1] = scripted[1], scripted[0]

    # Exercise recovery even when the first packet has no warning at the slip.
    scripted[0] = replace(scripted[0], c2_masks=scripted[0].c2_masks + ((10, 0xF),))

    ordered_faults = tuple(
        replace(fault, call=index + 1) for index, fault in enumerate(scripted)
    )
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM), faults=ordered_faults)

    with drive.open(LAYOUT.media_id) as session:
        reader = SecureReader(
            session,
            replace(drive.info, max_read_sectors=SectorCount(maximum)),
            AVAILABLE,
            replace(LOW, use_c2=True),
        )

        if clean_reads >= 6:
            actual = reader.read(SectorAddress(0), SectorCount(1), CancellationToken())
            assert actual.pcm == PCM[:2352]

            source_span = next(
                span
                for span in reader.report.reconstructed_spans
                if span.source.start <= affected_frame < span.source.end
            )
            assert len(source_span.observations) == clean_reads
        else:
            with pytest.raises(SecureReadError):
                reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

            assert reader.report.unresolved_ranges == (
                SampleRange(
                    SampleFramePosition(affected_frame),
                    SampleFramePosition(affected_frame + 1),
                ),
            )

        assert reader.report.attempts == reader.report.independent_reads == 16


@pytest.mark.parametrize("maximum", [1, 64])
def test_leading_silence_can_recover_with_music_outside_the_requested_interval(
    maximum: int,
) -> None:
    source = bytes(2 * 2352) + PCM[2 * 2352 :]
    drive = VirtualDrive(
        LAYOUT, MemoryPcm(source), faults=(ReadFault(1, FaultKind.READ_ERROR),)
    )

    with drive.open(LAYOUT.media_id) as session:
        reader = SecureReader(
            session,
            replace(drive.info, max_read_sectors=SectorCount(maximum)),
            AVAILABLE,
            LOW,
        )

        assert reader.read(
            SectorAddress(0), SectorCount(1), CancellationToken()
        ).pcm == bytes(2352)
        assert reader.report.status == RecoveryStatus.RECOVERED


def test_distinct_following_audio_establishes_the_leading_silence() -> None:
    source = bytes(2352) + PCM[2352:]
    drive = VirtualDrive(
        LAYOUT, MemoryPcm(source), faults=(ReadFault(1, FaultKind.READ_ERROR),)
    )

    with drive.open(LAYOUT.media_id) as session:
        reader = SecureReader(session, drive.info, AVAILABLE, LOW)

        # The unique music onset establishes the length of the agreeing silent
        # prefix. The silence alone would not establish a position.
        assert reader.read(
            SectorAddress(0), SectorCount(1), CancellationToken()
        ).pcm == bytes(2352)
        assert reader.report.status == RecoveryStatus.RECOVERED
