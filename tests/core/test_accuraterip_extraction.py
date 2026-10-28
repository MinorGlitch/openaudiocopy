"""Real extraction against fixed expectations and synthetic local responses."""

import hashlib
import json
import struct
import wave
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
from openaudiocopy.core.models.checksums import ChecksumAlgorithm, ChecksumPurpose
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex
from openaudiocopy.core.models.recovery import (
    ReadMode,
    RecoveryQuality,
    RecoveryStatus,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.verification.accuraterip.service import AccurateRipVerifier
from openaudiocopy.devices.sample_slips import SampleSlip
from openaudiocopy.devices.virtual import (
    FaultKind,
    MemoryPcm,
    ReadFault,
    VirtualDrive,
    demonstration_drive,
)
from openaudiocopy.outputs.report import result_text

FIXTURES = Path(__file__).parents[1] / "fixtures/accuraterip"
REFERENCE = json.loads((FIXTURES / "extraction.json").read_text())["discs"][0]
RESPONSE = bytes.fromhex(REFERENCE["response_hex"])
FRAMES = 24 * 588
TOTAL = 3 * FRAMES
ALGORITHMS = (ChecksumAlgorithm.ACCURATERIP_V1, ChecksumAlgorithm.ACCURATERIP_V2)


def pcm(start: int, end: int) -> bytes:
    return b"".join(
        struct.pack("<I", ((0x9E3779B9 * (i + 1)) ^ 0x5A5A5A5A) & 0xFFFFFFFF)
        for i in range(start, end)
    )


def disc(correction: int = 0, *, faults: tuple[ReadFault, ...] = ()) -> VirtualDrive:
    tracks = (
        DiscTrack(1, SectorAddress(0), SectorAddress(24)),
        DiscTrack(
            2,
            SectorAddress(24),
            SectorAddress(48),
            indices=(TrackIndex(0, SectorAddress(22)),),
        ),
        DiscTrack(
            3,
            SectorAddress(48),
            SectorAddress(72),
            indices=(TrackIndex(0, SectorAddress(46)),),
        ),
    )

    # A drive sample at address i contains canonical sample i - correction.
    return VirtualDrive(
        DiscLayout("gap-disc", tracks, SectorAddress(72)),
        MemoryPcm(pcm(-correction, TOTAL - correction)),
        faults=faults,
    )


@pytest.mark.parametrize("correction", [-1, 0, 1])
@pytest.mark.parametrize("gaps", list(GapPolicy))
def test_reconstructed_fragments_match_fixed_accuraterip_expectations(
    tmp_path: Path,
    correction: int,
    gaps: GapPolicy,
) -> None:
    faults = tuple(
        ReadFault(
            index + 1,
            FaultKind.SAMPLE_SLIP,
            sample_slips=(SampleSlip(100 + index % 8 * 100, remove=1),),
        )
        for index in range(16)
    )
    drive = disc(correction, faults=faults)
    response = tmp_path / "response.bin"
    response.write_bytes(RESPONSE)
    settings = ExtractionSettings(
        read_offset_frames=SampleFrameOffset(correction),
        gap_policy=gaps,
        missing_samples=MissingSamples.PAD_SILENCE,
        read_mode=ReadMode.SECURE,
        secure=SecureSettings(RecoveryQuality.LOW),
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2, 3],
        {},
        tmp_path,
        settings,
        accuraterip_file=response,
    )
    result = ExtractionJob(plan, drive, CancellationToken(), lambda _: None).run()

    assert result.phase == JobPhase.COMPLETED
    assert result.tracks[0].recovery.reconstructed_frames > 0

    for track, reference in zip(result.tracks, REFERENCE["checksums"], strict=True):
        assert track.accuraterip.status == VerificationStatus.VERIFIED
        assert [
            (match.version, match.checksum) for match in track.accuraterip.matches
        ] == [
            (1, reference["v1"]),
            (2, reference["v2"]),
        ]


@pytest.mark.parametrize("gaps", list(GapPolicy))
@pytest.mark.parametrize("correction", [-589, -588, -1, 0, 1, 588, 589])
@pytest.mark.parametrize("read_sectors", [1, 7, 32])
@pytest.mark.parametrize("mode", list(ReadMode))
def test_fixed_correction_and_gap_policy_preserve_canonical_verification(
    tmp_path: Path,
    gaps: GapPolicy,
    correction: int,
    read_sectors: int,
    mode: ReadMode,
) -> None:
    drive = disc(
        correction,
        faults=(ReadFault(1, FaultKind.CORRUPT),) if mode == ReadMode.SECURE else (),
    )
    response = tmp_path / "response.bin"
    response.write_bytes(RESPONSE)
    settings = ExtractionSettings(
        SectorCount(read_sectors),
        SampleFrameOffset(correction),
        gaps,
        MissingSamples.PAD_SILENCE,
        read_mode=mode,
        secure=SecureSettings(RecoveryQuality.LOW),
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [3, 1, 2],
        {},
        tmp_path,
        settings,
        accuraterip_file=response,
    )
    events: list[JobProgress] = []
    result = ExtractionJob(plan, drive, CancellationToken(), events.append).run()

    assert result.phase == JobPhase.COMPLETED

    if mode == ReadMode.SECURE:
        assert result.tracks[0].recovery.status == RecoveryStatus.RECOVERED

    assert hashlib.sha256(pcm(0, TOTAL)).hexdigest() == REFERENCE["pcm_sha256"]

    extents = {
        GapPolicy.PREVIOUS: ((0, 24), (24, 48), (48, 72)),
        GapPolicy.LEAVE_OUT: ((0, 22), (24, 46), (48, 72)),
        GapPolicy.NEXT: ((0, 22), (22, 46), (46, 72)),
    }[gaps]

    for track, vector, (start, end) in zip(
        result.tracks,
        REFERENCE["checksums"],
        extents,
        strict=True,
    ):
        start, end = start * 588, end * 588
        expected = b"".join(
            pcm(i, i + 1) if 0 <= i + correction < TOTAL else bytes(4)
            for i in range(start, end)
        )

        assert track.output is not None and track.digest is not None

        with wave.open(str(track.output), "rb") as audio:
            assert audio.readframes(audio.getnframes()) == expected

        assert track.digest.sha256 == hashlib.sha256(expected).hexdigest()
        assert track.accuraterip.status == VerificationStatus.VERIFIED
        assert track.accuraterip.source_sha256 == hashlib.sha256(RESPONSE).hexdigest()
        assert [
            (m.version, m.checksum, m.confidence) for m in track.accuraterip.matches
        ] == [
            (1, vector["v1"], 5),
            (2, vector["v2"], 7),
        ]

        ar = [c for c in track.checksums if c.definition.algorithm in ALGORITHMS]

        assert [c.value for c in ar] == [f"{vector['v1']:08X}", f"{vector['v2']:08X}"]

        window_start = (track.number - 1) * FRAMES + (2939 if track.number == 1 else 0)
        window_end = track.number * FRAMES - (2940 if track.number == 3 else 0)

        for checksum in ar:
            assert checksum.purpose == ChecksumPurpose.VERIFICATION
            assert checksum.run_id == result.job_id
            assert checksum.coverage is not None
            assert checksum.coverage.start_frame == window_start
            assert checksum.coverage.frame_count == window_end - window_start

        missing = sum(span.frames for span in track.missing_ranges)

        assert missing == max(0, -(start + correction)) + max(
            0, end + correction - TOTAL
        )

    assert [event.work_done for event in events] == sorted(
        event.work_done for event in events
    )
    assert events[-1].work_done == events[-1].work_total == plan.total_work
    assert result.directory is not None

    saved = json.loads((result.directory / "job.json").read_text())

    assert (
        saved["result"]["tracks"][0]["passes"][0]["accuraterip"]["status"] == "Verified"
    )

    if correction:
        assert "source coverage is incomplete" in result_text(result)


def test_selected_middle_track_keeps_full_disc_flags_and_database_ordinal(
    tmp_path: Path,
) -> None:
    drive = disc()
    path = tmp_path / "response.bin"
    path.write_bytes(RESPONSE)
    plan = make_plan(drive.info, drive.layout, [2], {}, tmp_path, accuraterip_file=path)
    result = ExtractionJob(plan, drive, CancellationToken()).run()

    assert result.phase == JobPhase.COMPLETED
    assert result.tracks[0].accuraterip.status == VerificationStatus.VERIFIED
    assert (
        result.tracks[0].accuraterip.matches[0].checksum
        == REFERENCE["checksums"][1]["v1"]
    )


@pytest.mark.parametrize(("correction", "selected"), [(-2940, 1), (2941, 3)])
def test_one_missing_hashed_sample_prevents_verification(
    tmp_path: Path,
    correction: int,
    selected: int,
) -> None:
    drive = disc(correction)
    path = tmp_path / "response.bin"
    path.write_bytes(RESPONSE)
    plan = make_plan(
        drive.info,
        drive.layout,
        [selected],
        {},
        tmp_path,
        ExtractionSettings(
            read_offset_frames=SampleFrameOffset(correction),
            missing_samples=MissingSamples.PAD_SILENCE,
        ),
        accuraterip_file=path,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()

    assert result.phase == JobPhase.COMPLETED
    assert result.tracks[0].accuraterip.status == VerificationStatus.INCOMPLETE
    assert result.tracks[0].accuraterip.matches == ()
    assert all(
        c.definition.algorithm not in ALGORITHMS for c in result.tracks[0].checksums
    )


@pytest.mark.parametrize(
    "scenario",
    ["mismatch", "absent", "truncated", "missing", "disabled", "not-selected"],
)
def test_response_statuses_do_not_conflate_local_output_integrity(
    tmp_path: Path, scenario: str
) -> None:
    drive = disc()
    path = tmp_path / "response.bin"

    if scenario != "missing":
        path.write_bytes(
            b""
            if scenario == "absent"
            else RESPONSE[:-1]
            if scenario == "truncated"
            else RESPONSE
        )

    settings = ExtractionSettings(
        read_offset_frames=SampleFrameOffset(1 if scenario == "mismatch" else 0),
        use_accuraterip=scenario != "disabled",
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [2],
        {},
        tmp_path,
        settings,
        accuraterip_file=None if scenario == "not-selected" else path,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()

    assert result.phase == JobPhase.COMPLETED and result.tracks[0].output_checked

    expected = {
        "mismatch": VerificationStatus.MISMATCH,
        "absent": VerificationStatus.ABSENT,
        "truncated": VerificationStatus.INCOMPLETE,
        "missing": VerificationStatus.INCOMPLETE,
        "disabled": VerificationStatus.NOT_RUN,
        "not-selected": VerificationStatus.NOT_RUN,
    }[scenario]

    assert result.tracks[0].accuraterip.status == expected
    expected_line = {
        VerificationStatus.MISMATCH: "Cannot be verified as accurate",
        VerificationStatus.ABSENT: "Track not present in AccurateRip database",
    }.get(expected, f"AccurateRip: {expected.value}")
    if expected == VerificationStatus.NOT_RUN:
        assert expected_line not in result_text(result)
    else:
        assert expected_line in result_text(result)

    ar = [c for c in result.tracks[0].checksums if c.definition.algorithm in ALGORITHMS]

    assert len(ar) == (0 if scenario == "disabled" else 2)


def test_database_is_loaded_once_and_not_read_when_disabled(tmp_path: Path) -> None:
    drive = disc()
    path = tmp_path / "response.bin"
    path.write_bytes(RESPONSE)
    verifier = AccurateRipVerifier(drive.layout, path, enabled=True)
    path.unlink()

    for number, track in enumerate(drive.layout.tracks):
        checksum = verifier.accumulator(track, track.frames)

        assert checksum is not None

        checksum.update(pcm(number * FRAMES, (number + 1) * FRAMES))

        assert (
            verifier.verify(track, checksum.digest()).status
            == VerificationStatus.VERIFIED
        )

    disabled = AccurateRipVerifier(drive.layout, path, enabled=False)

    assert (
        disabled.accumulator(drive.layout.tracks[0], drive.layout.tracks[0].frames)
        is None
    )
    assert (
        disabled.verify(drive.layout.tracks[0], None).status
        == VerificationStatus.NOT_RUN
    )


def test_nonsilent_zero_result_and_later_confirmation_work_through_extraction(
    tmp_path: Path,
) -> None:
    frames = 12 * 588
    words = [0] * frames
    words[2940] = 2**32 % 2940
    words[2939] = (2**32 - 2941 * words[2940]) // 2940

    assert words[2939] > 0 and words[2940] > 0

    audio = struct.pack(f"<{frames}I", *words)
    layout = DiscLayout(
        "zero-but-nonsilent",
        (DiscTrack(1, SectorAddress(0), SectorAddress(12)),),
        SectorAddress(12),
    )
    drive = VirtualDrive(layout, MemoryPcm(audio))
    # Literal descriptor for one track at LBA 0, lead-out 12; no app ID helper.
    header = struct.pack("<BIII", 1, 12, 25, 0x02000001)
    path = tmp_path / "response.bin"
    path.write_bytes(
        header + struct.pack("<BII", 0, 0, 0) + header + struct.pack("<BII", 9, 0, 0)
    )
    plan = make_plan(drive.info, layout, [1], {}, tmp_path, accuraterip_file=path)
    result = ExtractionJob(plan, drive, CancellationToken()).run()

    assert result.phase == JobPhase.COMPLETED
    assert result.tracks[0].accuraterip.status == VerificationStatus.VERIFIED
    assert [
        (m.checksum, m.confidence) for m in result.tracks[0].accuraterip.matches
    ] == [
        (0, 9),
        (0, 9),
    ]


def test_supplied_virtual_disc_response_verifies_the_demo(tmp_path: Path) -> None:
    drive = demonstration_drive(read_latency=0)
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2, 3],
        {},
        tmp_path,
        accuraterip_file=FIXTURES / "virtual-disc.bin",
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()

    assert result.phase == JobPhase.COMPLETED
    assert all(
        t.accuraterip.status == VerificationStatus.VERIFIED for t in result.tracks
    )


def test_disabled_verification_does_not_read_excluded_gaps(tmp_path: Path) -> None:
    drive = disc()
    settings = ExtractionSettings(gap_policy=GapPolicy.NEXT, use_accuraterip=False)
    plan = make_plan(drive.info, drive.layout, [2], {}, tmp_path, settings)

    assert plan.read_range(plan.tracks[0]) == plan.tracks[0].audio.output

    enabled = replace(plan, settings=replace(settings, use_accuraterip=True))

    assert enabled.read_range(enabled.tracks[0]).frames == 26 * 588


@pytest.mark.parametrize("selected", [2, 3])
def test_missing_canonical_context_does_not_shorten_the_checksum_window(
    tmp_path: Path, selected: int
) -> None:
    original = disc()
    tracks = list(original.layout.tracks)
    # Middle-track hole, or unavailable final six sectors before the real lead-out.
    tracks[selected - 1] = replace(
        tracks[selected - 1], end=SectorAddress(tracks[selected - 1].end - 6)
    )
    layout = replace(original.layout, tracks=tuple(tracks))
    drive = VirtualDrive(layout, MemoryPcm(pcm(0, TOTAL)))
    path = tmp_path / "response.bin"
    path.write_bytes(RESPONSE)
    plan = make_plan(
        drive.info, layout, [selected], {}, tmp_path, accuraterip_file=path
    )

    assert plan.tracks[0].audio.canonical.frames == FRAMES

    result = ExtractionJob(plan, drive, CancellationToken()).run()

    assert result.phase == JobPhase.COMPLETED

    track = result.tracks[0]

    assert track.output_checked and not track.missing_ranges
    assert track.digest is not None and track.digest.frames == FRAMES - 6 * 588
    assert track.accuraterip.status == VerificationStatus.INCOMPLETE
    assert not any(c.definition.algorithm in ALGORITHMS for c in track.checksums)


@pytest.mark.parametrize("mode", list(ReadMode))
@pytest.mark.parametrize("gaps", list(GapPolicy))
def test_both_passes_retain_original_accuraterip_expectations(
    tmp_path: Path, mode: ReadMode, gaps: GapPolicy
) -> None:
    from openaudiocopy.core.jobs.model import PassComparison
    from openaudiocopy.core.models.operation import ExtractionOperation

    drive = disc()
    response = tmp_path / "response.bin"
    response.write_bytes(RESPONSE)
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2, 3],
        {},
        tmp_path,
        ExtractionSettings(gap_policy=gaps, read_mode=mode),
        accuraterip_file=response,
        operation=ExtractionOperation.TEST_COPY,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED
    for track, reference in zip(result.tracks, REFERENCE["checksums"], strict=True):
        assert track.comparison == PassComparison.MATCH
        for read in track.passes:
            assert read.accuraterip.status == VerificationStatus.VERIFIED
            assert [(m.version, m.checksum) for m in read.accuraterip.matches] == [
                (1, reference["v1"]),
                (2, reference["v2"]),
            ]
