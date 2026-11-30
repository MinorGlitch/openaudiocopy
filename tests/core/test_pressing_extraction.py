"""Whole-pipeline pressing checks against independently weighted authored audio."""

import struct
import wave
from pathlib import Path

import pytest
from core.test_accuraterip_extraction import FRAMES, TOTAL, disc, pcm
from extraction_jobs import saved_manifest, start_job

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorCount,
)
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.verification.accuraterip.disc import disc_id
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
    result = start_job(plan, drive, CancellationToken())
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
    assert "All tracks match AccurateRip only at the offset of another pressing" in log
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
    result = start_job(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED
    verification = result.tracks[0].accuraterip
    assert verification.status == VerificationStatus.MISMATCH
    assert verification.pressings is not None and verification.pressings.complete
    assert not verification.pressing_verified
