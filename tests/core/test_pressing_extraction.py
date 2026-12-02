"""Whole-pipeline pressing checks against independently weighted authored audio."""

import struct
import wave
from dataclasses import replace
from pathlib import Path

import pytest
from support.accuraterip import FRAMES, TOTAL, disc, pcm
from support.extraction_jobs import run_extraction, saved_manifest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.disc import DriveInfo
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorCount,
)
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.verification.accuraterip.disc import disc_id
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive
from openaudiocopy.outputs.report import result_text


def response(offsets: tuple[int, ...]) -> bytes:
    identity = disc_id(disc().layout)
    result = bytearray()
    for offset in offsets:
        result.extend(
            struct.pack(
                "<BIII", identity.tracks, identity.id1, identity.id2, identity.cddb
            )
        )
        for track in range(3):
            first = 2939 if track == 0 else 0
            end = FRAMES - (2940 if track == 2 else 0)
            words = struct.iter_unpack(
                "<I",
                pcm(track * FRAMES + first + offset, track * FRAMES + end + offset),
            )
            checksum = sum((first + i + 1) * word for i, (word,) in enumerate(words))
            result.extend(struct.pack("<BII", 9, checksum & 0xFFFFFFFF, 0))
    return bytes(result)


@pytest.mark.parametrize(
    "mode", (OutputMode.TRACKS, OutputMode.IMAGE, OutputMode.RANGE, OutputMode.INDICES)
)
@pytest.mark.parametrize("block", [1, 32])
def test_other_pressings_preserve_audio_and_both_passes(
    tmp_path: Path, mode: OutputMode, block: int
) -> None:
    drive = disc()
    database = tmp_path / "other-pressings.bin"
    offsets = (-2939, -47, 113, 2939)
    database.write_bytes(response(offsets))
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2, 3],
        {},
        tmp_path,
        ExtractionSettings(
            gap_policy=GapPolicy.NEXT,
            read_sectors=SectorCount(block),
            use_ctdb=False,
        ),
        accuraterip_file=database,
        output_mode=mode,
        operation=ExtractionOperation.TEST_COPY,
        selection=(
            SampleRange(SampleFramePosition(0), SampleFramePosition(TOTAL))
            if mode == OutputMode.RANGE
            else None
        ),
    )
    result = run_extraction(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED, result
    assert plan.settings.read_offset_frames == 0
    for track in result.tracks:
        assert len(track.passes) == 2
        for read in track.passes:
            verification = read.accuraterip
            assert verification.status == VerificationStatus.MISMATCH
            assert verification.display_status == "Verified at offset"
            assert verification.pressings is not None
            assert verification.pressings.complete
            assert (
                tuple(m.offset_frames for m in verification.pressings.matches)
                == offsets
            )
            assert all(m.confidence == 9 for m in verification.pressings.matches)

    rendered = bytearray()
    for output in result.outputs:
        with wave.open(str(output.path), "rb") as audio:
            rendered.extend(audio.readframes(audio.getnframes()))
    assert bytes(rendered) == pcm(0, TOTAL)
    log = result_text(result)
    assert "accurately ripped" not in log.lower()
    # EAC's body sees a mismatch at this drive's offset; the match at another
    # pressing's offset is OpenAudioCopy's own fact.
    body = log[: log.index("End of status report")]
    assert "Matches another pressing" not in body
    assert "No tracks could be verified as accurate\n" in body
    assert "You may have a different pressing from the one(s) in the database" in body
    assert "track(s) matching another pressing at a shifted offset" in log
    assert "(AR v1, offset -2939 samples)" in log
    assert "(AR v1, offset +2939 samples)" in log
    saved = saved_manifest(plan)
    stored = saved["result"]["tracks"][0]["passes"][0]["accuraterip"]
    assert stored["status"] == "Mismatched"
    assert [m["offset_frames"] for m in stored["pressings"]["matches"]] == list(offsets)


@pytest.mark.parametrize("offset", [-2940, 2940])
def test_search_does_not_accept_outside_bound(tmp_path: Path, offset: int) -> None:
    drive = disc()
    database = tmp_path / "outside.bin"
    database.write_bytes(response((offset,)))
    plan = make_plan(
        drive.info, drive.layout, [2], {}, tmp_path, accuraterip_file=database
    )
    result = run_extraction(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED
    verification = result.tracks[0].accuraterip
    assert verification.status == VerificationStatus.MISMATCH
    assert verification.pressings is not None and verification.pressings.complete
    assert not verification.pressing_verified


# Stereo frames from a command's address to where a drive without accurate
# stream begins its audio, for successive commands. Sixteen in a row add up to
# zero, so a position taken from their mean is the address itself.
START_SHIFTS = (0, 23, -17, 5, -31, 12, 40, -8, -26, 19, -3, 33, -38, 9, -14, -4)


@pytest.mark.parametrize("operation", list(ExtractionOperation))
def test_context_of_aligned_reads_is_aligned_to_the_delivered_audio(
    tmp_path: Path, operation: ExtractionOperation
) -> None:
    # Every command begins some frames from its address, the plain reads of
    # the context around the track included.
    shifts = tuple(
        ReadFault(call, FaultKind.SHIFT, shift_frames=START_SHIFTS[call % 16])
        for call in range(1, 2000)
    )
    drive = disc(faults=shifts)
    database = tmp_path / "other-pressings.bin"
    offsets = (-2939, -47, 113, 2939)
    database.write_bytes(response(offsets))
    plan = make_plan(
        drive.info,
        drive.layout,
        [2],
        {},
        tmp_path,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=SecureSettings(quality=RecoveryQuality.LOW, align_reads=True),
            use_ctdb=False,
        ),
        accuraterip_file=database,
        operation=operation,
    )

    result = run_extraction(plan, drive, CancellationToken())

    assert result.phase == JobPhase.COMPLETED, result.failure
    for read in result.tracks[0].passes:
        assert read.recovery.alignment is not None
        assert read.recovery.alignment.shifted_reads > 0
        pressings = read.accuraterip.pressings
        assert pressings is not None and pressings.complete
        assert tuple(match.offset_frames for match in pressings.matches) == offsets


class ShortCommandDrive(VirtualDrive):
    """A drive that reads at most twelve sectors in one command."""

    @property
    def info(self) -> DriveInfo:
        return replace(super().info, max_read_sectors=SectorCount(12))


def test_context_beyond_silence_is_not_checked_rather_than_misplaced(
    tmp_path: Path,
) -> None:
    # The second track begins with more silence than one command of twelve
    # sectors can read together with the context before it. Nothing in the
    # silence shows where a shifted read of that context lies.
    silent = range(FRAMES, FRAMES + 3000)
    source = bytearray(pcm(0, TOTAL))
    source[silent.start * 4 : silent.stop * 4] = bytes(len(silent) * 4)
    shifts = tuple(
        ReadFault(call, FaultKind.SHIFT, shift_frames=START_SHIFTS[call % 16])
        for call in range(1, 2000)
    )
    drive = ShortCommandDrive(disc().layout, MemoryPcm(bytes(source)), faults=shifts)
    database = tmp_path / "other-pressings.bin"
    database.write_bytes(response((47,)))
    plan = make_plan(
        drive.info,
        drive.layout,
        [2],
        {},
        tmp_path,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=SecureSettings(quality=RecoveryQuality.LOW, align_reads=True),
            use_ctdb=False,
        ),
        accuraterip_file=database,
    )

    result = run_extraction(plan, drive, CancellationToken())

    assert result.phase == JobPhase.COMPLETED, result.failure
    pressings = result.tracks[0].accuraterip.pressings
    assert pressings is not None and not pressings.complete
    # Only the later offsets, which need no audio before the track, are checked.
    assert pressings.checked_offsets == pressings.radius
