"""A drive that conceals uncorrectable frames, read by Secure Test & Copy.

Expected audio is the clean album with the documented concealment applied to
it: each concealed sample is the floor of the mean of its clean neighbours.
Nothing is taken from what the job delivered.
"""

import zlib
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot
from support.virtual_rips import VirtualRip, virtual_rip

from openaudiocopy.core.extraction.block_digests import COMPARISON_SECTORS
from openaudiocopy.core.jobs.model import JobPhase, PassComparison, TrackResult
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import AudioFile, OutputMode
from openaudiocopy.core.models.recovery import RecoveryStatus
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
)
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.sector_damage import (
    CONCEALED_SECTOR_OFFSETS,
    conceal,
    concealed_frames,
)
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.outputs.manifest import manifest_document
from openaudiocopy.ui.engine_bridge import EngineBridge
from openaudiocopy.ui.extraction_context import ExtractionContext
from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog

ALBUM = album_by_key("quick")
CLEAN_AUDIO = AlbumPcm(ALBUM.layout)
FIRST_TRACK = ALBUM.layout.tracks[0]
FRAME_BYTES = 4

# The drive conceals two sectors 90 sectors into the first track, 1.2 seconds
# in. Test reaches them on the drive's first visit and Copy on its second.
CONCEALED = range(
    FIRST_TRACK.start + CONCEALED_SECTOR_OFFSETS.start,
    FIRST_TRACK.start + CONCEALED_SECTOR_OFFSETS.stop,
)
TEST_VISIT = 1
COPY_VISIT = 2
# Test and Copy are compared in blocks of 20 sectors counted from sector zero.
BLOCK_START = CONCEALED.start // COMPARISON_SECTORS * COMPARISON_SECTORS
DIFFERING_BLOCK = SampleRange(
    SampleFramePosition(BLOCK_START * FRAMES_PER_SECTOR),
    SampleFramePosition((BLOCK_START + COMPARISON_SECTORS) * FRAMES_PER_SECTOR),
)
DIFFERENCE_LINE = (
    f"Test and Copy differ at 0:00:01 "
    f"(sectors {BLOCK_START}–{BLOCK_START + COMPARISON_SECTORS - 1})"
)


def rip_first_track(
    tmp_path: Path, *, use_c2: bool, output_mode: OutputMode = OutputMode.TRACKS
) -> VirtualRip:
    rip = virtual_rip(
        tmp_path,
        ALBUM,
        Scenario.CONCEALED,
        operation=ExtractionOperation.TEST_COPY,
        output_mode=output_mode,
        # An image holds every track.
        tracks=(1,) if output_mode == OutputMode.TRACKS else None,
        use_c2=use_c2,
    )
    assert rip.result.phase == JobPhase.COMPLETED, rip.result.failure
    return rip


def first_file(rip: VirtualRip) -> AudioFile:
    return next(
        file for file in rip.plan.output.files if file.spans[0].track_number == 1
    )


def concealed_audio(file: AudioFile, visit: int) -> bytes:
    """The file's clean audio with one visit's concealment applied."""
    audio = bytearray(
        b"".join(
            CLEAN_AUDIO.read(span.source.start, span.source.frames)
            for span in file.spans
        )
    )
    for sector in CONCEALED:
        start = SampleFramePosition(sector * FRAMES_PER_SECTOR)
        span = next(
            item for item in file.spans if item.source.start <= start < item.source.end
        )
        offset = (span.file_start + start - span.source.start) * FRAME_BYTES
        clean = CLEAN_AUDIO.read(start, SampleFrameCount(FRAMES_PER_SECTOR))
        audio[offset : offset + len(clean)] = conceal(clean, visit)[0]
    return bytes(audio)


def crc(audio: bytes) -> str:
    return f"{zlib.crc32(audio):08X}"


def concealed_ranges(visit: int) -> tuple[SampleRange, ...]:
    return tuple(
        SampleRange(
            SampleFramePosition(sector * FRAMES_PER_SECTOR + frame),
            SampleFramePosition(sector * FRAMES_PER_SECTOR + frame + 1),
        )
        for sector in CONCEALED
        for frame in concealed_frames(visit)
    )


def first_track(rip: VirtualRip) -> TrackResult:
    return rip.result.tracks[0]


def pass_crc(track: TrackResult, kind: ReadPass) -> str:
    read = track.pass_result(kind)
    assert read is not None and read.digest is not None
    return read.digest.crc32


def test_without_c2_the_concealment_is_copied_as_clean_and_located(
    tmp_path: Path,
) -> None:
    rip = rip_first_track(tmp_path, use_c2=False)
    file = first_file(rip)
    track = first_track(rip)

    # The vote confirms what most reads returned, as it did on a real drive.
    for kind in ReadPass:
        read = track.pass_result(kind)
        assert read is not None
        assert read.recovery.status == RecoveryStatus.RECOVERED
        assert not read.recovery.suspicious_ranges
    assert pass_crc(track, ReadPass.TEST) == crc(concealed_audio(file, TEST_VISIT))
    assert pass_crc(track, ReadPass.COPY) == crc(concealed_audio(file, COPY_VISIT))
    assert track.accuraterip.status == VerificationStatus.MISMATCH

    # Only the comparison of the two passes shows it, in one block.
    assert track.comparison == PassComparison.MISMATCH
    assert track.test_copy_differences == (DIFFERING_BLOCK,)

    assert rip.result.log_path is not None
    body, native = read_report(rip.result.log_path).split("\nEnd of status report\n")
    assert "Suspicious position" not in body
    assert "     Copy OK" in body and "Copy finished" not in body
    assert "No errors occurred" in body
    assert (
        f"\nTrack  1\n     Test and copy results do not match\n     {DIFFERENCE_LINE}\n"
    ) in native
    # The track's own lines state the mismatch, so no warning repeats it.
    assert "Track 01 Test & Copy: Mismatch" in rip.result.warnings
    assert "Test & Copy: Mismatch" not in native

    document: Any = manifest_document(rip.plan, rip.result)
    assert document["result"]["tracks"][0]["test_copy_differences"] == [
        {
            "start": DIFFERING_BLOCK.start,
            "end": DIFFERING_BLOCK.end,
            "first_sector": BLOCK_START,
            "last_sector": BLOCK_START + COMPARISON_SECTORS - 1,
            "files": [{"filename": file.filename, "second": 1}],
        }
    ]


def test_an_image_locates_the_difference_in_the_image_file(tmp_path: Path) -> None:
    rip = rip_first_track(tmp_path, use_c2=False, output_mode=OutputMode.IMAGE)

    # The image begins with the four-second first pregap, so the concealed
    # sectors lie at 0:00:05 of it.
    assert first_track(rip).test_copy_differences == (DIFFERING_BLOCK,)
    assert rip.result.log_path is not None
    native = read_report(rip.result.log_path).split("\nEnd of status report\n")[1]
    assert (
        "     Track  1: Test and Copy differ at 0:00:05 "
        f"(sectors {BLOCK_START}–{BLOCK_START + COMPARISON_SECTORS - 1})"
    ) in native


def test_with_c2_the_concealed_frames_are_suspicious(tmp_path: Path) -> None:
    rip = rip_first_track(tmp_path, use_c2=True)
    file = first_file(rip)
    track = first_track(rip)

    # Every read that returned the concealed values flagged them, so the
    # frames stay unconfirmed through every round and keep the vote's value.
    for kind, visit in ((ReadPass.TEST, TEST_VISIT), (ReadPass.COPY, COPY_VISIT)):
        read = track.pass_result(kind)
        assert read is not None
        assert read.recovery.status == RecoveryStatus.SUSPICIOUS
        assert read.recovery.suspicious_ranges == concealed_ranges(visit)
    assert pass_crc(track, ReadPass.COPY) == crc(concealed_audio(file, COPY_VISIT))

    assert rip.result.log_path is not None
    report = read_report(rip.result.log_path)
    block = report.split("\nTrack  1\n")[1].split("\nEnd of status report\n")[0]
    assert "     Suspicious position 0:00:01\n" in block
    assert "     Copy finished" in block and "Copy OK" not in block
    assert "There were errors" in report
    assert f"     {DIFFERENCE_LINE}\n" in report


def test_the_extraction_summary_warns_where_test_and_copy_differ(
    qtbot: QtBot, tmp_path: Path
) -> None:
    rip = rip_first_track(tmp_path, use_c2=False)
    bridge = EngineBridge()
    dialog = EngineExtractionDialog(
        rip.plan, ExtractionContext(drive=rip.workspace.drive), bridge
    )
    bridge.setParent(dialog)
    qtbot.addWidget(dialog)

    dialog._completed(rip.result)

    items = [dialog.status.item(row) for row in range(dialog.status.count())]
    (warning,) = [
        item
        for item in items
        if item.text()
        == "Track 01: Test and Copy differ at 0:00:01; this copy is not confirmed"
    ]
    assert not warning.icon().isNull()
    assert warning.data(Qt.ItemDataRole.AccessibleDescriptionRole) == "Warning"
    plain = [item for item in items if item is not warning]
    assert all(item.icon().isNull() for item in plain)
