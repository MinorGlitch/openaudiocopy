"""Each damage scenario, read by an ordinary secure job in the virtual workspace.

Expected audio is built here from the clean album and the damage a scenario
is documented to cause. It is never taken from what the job delivered.
"""

import wave
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from support.extraction_jobs import run_extraction

from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.application.repair_prepare import assess_repair, prepare_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import (
    JobPhase,
    JobResult,
    PassComparison,
    TrackStatus,
)
from openaudiocopy.core.models.drive_speed import (
    CD_RATE_KBPS,
    SpeedReason,
    SpeedSettings,
)
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import AudioFile, OutputMode
from openaudiocopy.core.models.recovery import (
    DisplacedReads,
    ReadMode,
    RecoveryQuality,
    RecoveryStatus,
)
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
)
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import (
    ExtractionPlan,
    ExtractionSettings,
    make_plan,
)
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import DemoWorkspace, open_workspace
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.outputs.manifest import manifest_document

ALBUM = album_by_key("quick")
CLEAN_AUDIO = AlbumPcm(ALBUM.layout)
FIRST_TRACK = ALBUM.layout.tracks[0]
FRAMES = 588
FRAME_BYTES = 4

# Secure reading works in blocks of 20 sectors, counted from where a track's
# read begins. Damage is reread a whole block at a time. A block whose commands
# all fail is read sector by sector instead, so that only the sectors that
# cannot be read are reported.
BLOCK_SECTORS = 20
ROUND_COMMANDS = 16
# A sector whose reads keep failing leaves a round after this many of them.
UNREADABLE_READS = 3
MEDIUM_ROUNDS = 3

# Most damage scenarios affect the sector 90 sectors into the first track,
# or into its pregap in the gap scenarios.
DAMAGED_SECTOR_OFFSET = 90
DAMAGED_SECTOR = FIRST_TRACK.start + DAMAGED_SECTOR_OFFSET
DAMAGED_SECTOR_RANGE = SampleRange(
    SampleFramePosition(DAMAGED_SECTOR * FRAMES),
    SampleFramePosition((DAMAGED_SECTOR + 1) * FRAMES),
)
DAMAGED_BLOCK_START = (
    FIRST_TRACK.start + (DAMAGED_SECTOR_OFFSET // BLOCK_SECTORS) * BLOCK_SECTORS
)
DAMAGED_BLOCK = SampleRange(
    SampleFramePosition(DAMAGED_BLOCK_START * FRAMES),
    SampleFramePosition((DAMAGED_BLOCK_START + BLOCK_SECTORS) * FRAMES),
)
PRECEDING_BLOCK = SampleRange(
    SampleFramePosition(DAMAGED_BLOCK.start - BLOCK_SECTORS * FRAMES),
    DAMAGED_BLOCK.start,
)
# The persistent, repeated and outvoting errors change the first byte of
# stereo frame 100 in that sector.
WRONG_FRAME = SampleFramePosition(DAMAGED_SECTOR * FRAMES + 100)

BOTH_READ_METHODS = pytest.mark.parametrize(
    "use_c2", [True, False], ids=["one C2 read", "two reads"]
)


@dataclass(frozen=True)
class UnreadableSectorReads:
    """What one unreadable sector adds to its track's ordinary reads."""

    commands: int
    read_errors: int


@dataclass(frozen=True)
class Rip:
    workspace: DemoWorkspace
    plan: ExtractionPlan
    result: JobResult
    ctdb: CTDBProvider
    use_c2: bool

    @property
    def report(self) -> str:
        assert self.result.log_path is not None
        return read_report(self.result.log_path)

    def file(self, track_number: int) -> AudioFile:
        return next(
            file
            for file in self.plan.output.files
            if file.spans[0].track_number == track_number
        )

    def delivered(self, file: AudioFile) -> bytes:
        output = next(
            item for item in self.result.outputs if item.path.name == file.filename
        )
        return read_wave(output.path)


def read_album(
    tmp_path: Path,
    scenario: Scenario,
    *,
    use_c2: bool = True,
    quality: RecoveryQuality = RecoveryQuality.MEDIUM,
    operation: ExtractionOperation = ExtractionOperation.COPY,
    output_mode: OutputMode = OutputMode.TRACKS,
    reduce_speed: bool = False,
) -> Rip:
    """Extract every track with the workspace's own drive configuration."""
    workspace = open_workspace(tmp_path / "workspace", ALBUM, scenario)
    token = CancellationToken()
    layout = discover_drive_layout(workspace.drive, token).layout
    drive = workspace.drive.with_layout(layout)
    assert drive.secure_settings is not None

    output = tmp_path / "output"
    output.mkdir()
    plan = make_plan(
        drive.info,
        drive.layout,
        [track.number for track in ALBUM.layout.tracks],
        {},
        output,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=replace(drive.secure_settings, use_c2=use_c2, quality=quality),
            speed=SpeedSettings(reduce_speed=reduce_speed),
            use_accuraterip=True,
            use_ctdb=True,
            allow_ctdb_repair=True,
        ),
        output_mode=output_mode,
        operation=operation,
    )

    ctdb = CTDBProvider(workspace.resources)
    result = run_extraction(
        plan,
        drive,
        token,
        lambda _: None,
        provider=AccurateRipProvider(workspace.resources),
        mode=FetchMode.OFFLINE,
        ctdb_provider=ctdb,
    )

    assert result.phase == JobPhase.COMPLETED, result.failure
    return Rip(workspace, plan, result, ctdb, use_c2)


def read_wave(path: Path) -> bytes:
    with wave.open(str(path), "rb") as stream:
        return stream.readframes(stream.getnframes())


def clean_audio(file: AudioFile) -> bytes:
    return b"".join(
        CLEAN_AUDIO.read(span.source.start, span.source.frames) for span in file.spans
    )


def with_replacement(
    file: AudioFile, start: SampleFramePosition, replacement: bytes
) -> bytes:
    """Return the file's clean audio with other audio at one disc position."""
    span = next(
        item for item in file.spans if item.source.start <= start < item.source.end
    )
    offset = (span.file_start + start - span.source.start) * FRAME_BYTES

    audio = bytearray(clean_audio(file))
    audio[offset : offset + len(replacement)] = replacement
    return bytes(audio)


def with_wrong_frame(file: AudioFile) -> bytes:
    correct = CLEAN_AUDIO.read(WRONG_FRAME, SampleFrameCount(1))
    wrong = bytes((correct[0] ^ 0x55, *correct[1:]))
    return with_replacement(file, WRONG_FRAME, wrong)


def ordinary_reads(rip: Rip) -> int:
    """Reads of a block, or of a sector read on its own, before any rereading."""
    return 1 if rip.use_c2 else 2


def ordinary_commands(rip: Rip) -> int:
    """Commands the first track needs when no block is reread."""
    sectors = FIRST_TRACK.end - FIRST_TRACK.start
    blocks = -(-sectors // BLOCK_SECTORS)
    return blocks * ordinary_reads(rip)


def unreadable_sector_reads(rip: Rip, rounds: int) -> UnreadableSectorReads:
    """Count what a sector costs when every command that covers it fails.

    Its block fails the ordinary reads, which the track's ordinary commands
    include, and is read sector by sector without being reread. Every sector
    gets the ordinary reads, and the one that fails them leaves each of its
    rounds after UNREADABLE_READS failed rereads.
    """
    block_errors = ordinary_reads(rip)
    sector_commands = BLOCK_SECTORS * ordinary_reads(rip)
    sector_errors = ordinary_reads(rip)
    abandoned_rounds = rounds * UNREADABLE_READS

    return UnreadableSectorReads(
        commands=sector_commands + abandoned_rounds,
        read_errors=block_errors + sector_errors + abandoned_rounds,
    )


def clean_status(rip: Rip) -> RecoveryStatus:
    return RecoveryStatus.C2_CLEAN if rip.use_c2 else RecoveryStatus.CONSISTENT


def recovery_speeds(rip: Rip) -> list[int | None]:
    """Rates the drive reported after each reduction made while rereading."""
    assert rip.result.drive_control is not None
    return [
        change.reported_kbps
        for change in rip.result.drive_control.changes
        if change.reason == SpeedReason.RECOVERY
    ]


def assert_later_tracks_were_extracted(rip: Rip) -> None:
    later = rip.result.tracks[1:]
    assert [track.number for track in later] == [2, 3, 4, 5, 6]

    for track in later:
        assert track.status == TrackStatus.WRITTEN
        assert track.recovery.status == clean_status(rip)
        assert not track.recovery.reread_ranges
        assert not track.recovery.suspicious_ranges
        assert track.recovery.read_errors == 0
        assert track.accuraterip.status == VerificationStatus.VERIFIED

        file = rip.file(track.number)
        assert rip.delivered(file) == clean_audio(file)


def assert_databases_confirm_the_album(rip: Rip) -> None:
    assert all(
        track.accuraterip.status == VerificationStatus.VERIFIED
        for track in rip.result.tracks
    )
    assert [item.status for item in rip.result.ctdb] == [VerificationStatus.VERIFIED]
    assert rip.result.repair_audio is None


def assert_databases_reject_the_first_track(rip: Rip) -> None:
    assert rip.result.tracks[0].accuraterip.status == VerificationStatus.MISMATCH
    assert [item.status for item in rip.result.ctdb] == [VerificationStatus.MISMATCH]
    assert any(track.differences for track in rip.result.ctdb[0].tracks)


def assert_ctdb_repair_restores_the_album(rip: Rip) -> None:
    assert rip.result.log_path is not None
    original_log = rip.result.log_path.read_bytes()
    token = CancellationToken()

    context = prepare_repair(rip.plan, rip.result, rip.ctdb, FetchMode.OFFLINE, token)
    proposal = assess_repair(context, 1, rip.ctdb, FetchMode.OFFLINE, token)
    repaired = apply_repair(proposal, token)

    assert len(repaired.outputs) == len(rip.plan.output.files)
    for file in rip.plan.output.files:
        output = next(o for o in repaired.outputs if o.path.name == file.filename)
        assert read_wave(output.path) == clean_audio(file)
    # The repair outcome is added to the log; the original results stay.
    assert rip.result.log_path.read_bytes().startswith(original_log)


def first_copy_record(rip: Rip) -> dict[str, Any]:
    """The manifest's record of the first track's Copy pass."""
    document: Any = manifest_document(rip.plan, rip.result)
    return document["result"]["tracks"][0]["passes"][0]


def assert_log_reports_no_suspicious_position(rip: Rip) -> None:
    report = rip.report
    assert "Suspicious position" not in report
    assert report.count("Copy OK") == 6
    assert "Copy finished" not in report
    assert "No errors occurred" in report


def assert_log_reports_a_suspicious_first_track(rip: Rip) -> None:
    report = rip.report
    first, later = report.split("Track  2", maxsplit=1)
    assert "Suspicious position 0:00:0" in first
    assert "Copy finished" in first and "Copy OK" not in first
    assert "Suspicious position" not in later
    assert later.count("Copy OK") == 5
    assert "There were errors" in report


@BOTH_READ_METHODS
def test_clean_disc_needs_no_rereading(tmp_path: Path, use_c2: bool) -> None:
    rip = read_album(tmp_path, Scenario.CLEAN, use_c2=use_c2)

    first = rip.result.tracks[0].recovery
    assert first.status == clean_status(rip)
    assert first.read_commands == ordinary_commands(rip)
    assert not first.reread_ranges and not first.suspicious_ranges

    file = rip.file(1)
    assert rip.delivered(file) == clean_audio(file)
    assert_later_tracks_were_extracted(rip)
    assert_databases_confirm_the_album(rip)
    assert_log_reports_no_suspicious_position(rip)


@BOTH_READ_METHODS
def test_one_damaged_read_is_settled_by_one_round(tmp_path: Path, use_c2: bool) -> None:
    rip = read_album(tmp_path, Scenario.RECOVERABLE, use_c2=use_c2)

    first = rip.result.tracks[0].recovery
    assert first.status == RecoveryStatus.RECOVERED
    assert first.reread_ranges == (DAMAGED_BLOCK,)
    assert not first.suspicious_ranges
    assert first.read_commands == ordinary_commands(rip) + ROUND_COMMANDS
    assert first.read_errors == 0
    if use_c2:
        assert first.c2_marked_frames == 1

    file = rip.file(1)
    assert rip.delivered(file) == clean_audio(file)
    assert_later_tracks_were_extracted(rip)
    assert_databases_confirm_the_album(rip)
    assert_log_reports_no_suspicious_position(rip)


@BOTH_READ_METHODS
def test_scattered_damage_is_rebuilt_byte_by_byte_and_reported(
    tmp_path: Path, use_c2: bool
) -> None:
    rip = read_album(tmp_path, Scenario.DENSE_ERRORS, use_c2=use_c2)

    # Stereo frames 50, 51, 53 and 54 of 32 consecutive sectors never return
    # the same value twice in four reads.
    damaged = tuple(
        SampleRange(
            SampleFramePosition(sector * FRAMES + first),
            SampleFramePosition(sector * FRAMES + first + 2),
        )
        for sector in range(FIRST_TRACK.start + 16, FIRST_TRACK.start + 48)
        for first in (50, 53)
    )
    # Sectors 16 to 47 of the track lie in its first three blocks.
    reread = SampleRange(
        SampleFramePosition(FIRST_TRACK.start * FRAMES),
        SampleFramePosition((FIRST_TRACK.start + 3 * BLOCK_SECTORS) * FRAMES),
    )
    first = rip.result.tracks[0].recovery
    assert first.status == RecoveryStatus.SUSPICIOUS
    assert first.reread_ranges == (reread,)
    assert first.suspicious_ranges == damaged
    assert first.read_commands == (
        ordinary_commands(rip) + 3 * MEDIUM_ROUNDS * ROUND_COMMANDS
    )

    file = rip.file(1)
    assert rip.delivered(file) == clean_audio(file)
    assert_later_tracks_were_extracted(rip)
    assert_databases_confirm_the_album(rip)
    assert_log_reports_a_suspicious_first_track(rip)


@BOTH_READ_METHODS
def test_a_sample_that_differs_on_every_read_is_rebuilt_bit_by_bit(
    tmp_path: Path, use_c2: bool
) -> None:
    rip = read_album(tmp_path, Scenario.BIT_RECOVERY, use_c2=use_c2)

    damaged = SampleFramePosition((FIRST_TRACK.start + 20) * FRAMES + 100)
    first = rip.result.tracks[0].recovery
    assert first.status == RecoveryStatus.SUSPICIOUS
    assert first.suspicious_ranges == (
        SampleRange(damaged, SampleFramePosition(damaged + 1)),
    )

    file = rip.file(1)
    assert rip.delivered(file) == clean_audio(file)
    assert_later_tracks_were_extracted(rip)
    assert_databases_confirm_the_album(rip)
    assert_log_reports_a_suspicious_first_track(rip)


@pytest.mark.parametrize(
    "scenario", [Scenario.DAMAGED, Scenario.REPEATED_ERRORS], ids=lambda s: s.name
)
@BOTH_READ_METHODS
def test_matching_wrong_reads_are_delivered_as_clean(
    tmp_path: Path, use_c2: bool, scenario: Scenario
) -> None:
    rip = read_album(tmp_path, scenario, use_c2=use_c2)

    first = rip.result.tracks[0].recovery
    assert first.status == clean_status(rip)
    assert first.read_commands == ordinary_commands(rip)
    assert not first.reread_ranges and not first.suspicious_ranges

    file = rip.file(1)
    assert rip.delivered(file) == with_wrong_frame(file)
    assert_later_tracks_were_extracted(rip)
    assert_log_reports_no_suspicious_position(rip)
    assert_databases_reject_the_first_track(rip)
    assert_ctdb_repair_restores_the_album(rip)


def test_test_and_copy_disagree_when_only_the_first_two_reads_match(
    tmp_path: Path,
) -> None:
    rip = read_album(
        tmp_path,
        Scenario.REPEATED_ERRORS,
        use_c2=False,
        operation=ExtractionOperation.TEST_COPY,
    )

    # Test receives both wrong reads. Copy reads the sector afterwards.
    track = rip.result.tracks[0]
    tested, copied = track.pass_result(ReadPass.TEST), track.pass_result(ReadPass.COPY)
    assert tested is not None and copied is not None
    assert tested.recovery.status == copied.recovery.status == RecoveryStatus.CONSISTENT
    assert tested.accuraterip.status == VerificationStatus.MISMATCH
    assert copied.accuraterip.status == VerificationStatus.VERIFIED
    assert track.comparison == PassComparison.MISMATCH
    assert all(
        later.comparison == PassComparison.MATCH for later in rip.result.tracks[1:]
    )

    file = rip.file(1)
    assert rip.delivered(file) == clean_audio(file)
    # As in EAC, differing Test and Copy CRCs are not an error of the rip;
    # OpenAudioCopy's own section reports the disagreement.
    body, native = rip.report.split("\nEnd of status report\n")
    assert "No errors occurred" in body
    test_crc = body.split("     Test CRC ")[1][:8]
    copy_crc = body.split("     Copy CRC ")[1][:8]
    assert test_crc != copy_crc
    assert "Test and copy results do not match" in native


@BOTH_READ_METHODS
def test_a_wrong_value_with_the_majority_is_delivered_as_recovered(
    tmp_path: Path, use_c2: bool
) -> None:
    rip = read_album(tmp_path, Scenario.CORRELATED_ERRORS, use_c2=use_c2)

    first = rip.result.tracks[0].recovery
    assert first.status == RecoveryStatus.RECOVERED
    assert first.reread_ranges == (DAMAGED_BLOCK,)
    assert not first.suspicious_ranges
    assert first.read_commands == ordinary_commands(rip) + ROUND_COMMANDS

    file = rip.file(1)
    assert rip.delivered(file) == with_wrong_frame(file)
    assert_later_tracks_were_extracted(rip)
    assert_log_reports_no_suspicious_position(rip)
    assert_databases_reject_the_first_track(rip)
    assert_ctdb_repair_restores_the_album(rip)


@BOTH_READ_METHODS
def test_a_block_from_the_wrong_position_is_delivered_and_reported(
    tmp_path: Path, use_c2: bool
) -> None:
    rip = read_album(tmp_path, Scenario.LOST_POSITION, use_c2=use_c2)

    first = rip.result.tracks[0].recovery
    assert first.status == RecoveryStatus.SUSPICIOUS
    assert first.reread_ranges == (DAMAGED_BLOCK,)
    # Nothing shows which of two blocks that do not fit together is displaced.
    assert first.suspicious_ranges == (
        SampleRange(PRECEDING_BLOCK.start, DAMAGED_BLOCK.end),
    )
    # The two blocks are out of step, which the log reports as a timing problem.
    assert first.out_of_step_ranges == first.suspicious_ranges
    assert first.read_errors == 0
    assert first.read_commands == (
        ordinary_commands(rip) + MEDIUM_ROUNDS * ROUND_COMMANDS
    )

    # Every command for the block returns audio from 150 frames later.
    displaced = CLEAN_AUDIO.read(
        SampleFramePosition(DAMAGED_BLOCK.start + 150), DAMAGED_BLOCK.frames
    )
    file = rip.file(1)
    assert rip.delivered(file) == with_replacement(file, DAMAGED_BLOCK.start, displaced)
    assert_later_tracks_were_extracted(rip)
    first_block, later = rip.report.split("Track  2", maxsplit=1)
    assert "     Timing problem 0:00:0" in first_block
    assert "Suspicious position" not in rip.report
    assert "Copy finished" in first_block and "Copy OK" not in first_block
    assert later.count("Copy OK") == 5
    assert "There were errors" in rip.report
    assert_databases_reject_the_first_track(rip)
    if use_c2:
        assert_ctdb_repair_restores_the_album(rip)


@BOTH_READ_METHODS
def test_a_scratch_that_skips_a_turn_is_outvoted_and_explained(
    tmp_path: Path, use_c2: bool
) -> None:
    rip = read_album(tmp_path, Scenario.SKIPPED_TURN, use_c2=use_c2)

    # The first command over the scratch and five of the sixteen rereads
    # continue from one turn of the disc earlier, 5,330 frames at this radius.
    first = rip.result.tracks[0].recovery
    assert first.status == RecoveryStatus.RECOVERED
    assert first.reread_ranges == (DAMAGED_BLOCK,)
    assert not first.suspicious_ranges
    assert first.read_commands == ordinary_commands(rip) + ROUND_COMMANDS
    assert first.displaced_reads == (DisplacedReads(DAMAGED_BLOCK, (-5_330,) * 5),)

    file = rip.file(1)
    assert rip.delivered(file) == clean_audio(file)
    assert_later_tracks_were_extracted(rip)
    assert_databases_confirm_the_album(rip)

    # The block begins 80 sectors, just over a second, into the track.
    notice = (
        "Track 01: 5 reads at 0:00:01 returned audio from one turn of the disc away."
    )
    assert [text.startswith(notice) for text in rip.result.warnings] == [True]
    assert f"Warning: {notice}" in rip.report
    assert_log_reports_no_suspicious_position(rip)

    copy = first_copy_record(rip)
    assert copy["recovery"]["displaced_reads"] == [
        {
            "source": {"start": DAMAGED_BLOCK.start, "end": DAMAGED_BLOCK.end},
            "displacements": [-5_330] * 5,
        }
    ]
    assert copy["skipped_turns"] == [
        {
            "source": {"start": DAMAGED_BLOCK.start, "end": DAMAGED_BLOCK.end},
            "reads": 5,
            "turns": [-1],
        }
    ]


def test_scenarios_without_skipped_turns_report_none(tmp_path: Path) -> None:
    rip = read_album(tmp_path, Scenario.LOST_POSITION)

    assert not any("turn of the disc" in text for text in rip.result.warnings)
    copy = first_copy_record(rip)
    assert "skipped_turns" not in copy


@BOTH_READ_METHODS
def test_c2_pointers_on_sound_audio_only_matter_when_c2_is_used(
    tmp_path: Path, use_c2: bool
) -> None:
    rip = read_album(tmp_path, Scenario.STEADY_C2, use_c2=use_c2)

    # The audio is sound either way, and the databases confirm it.
    first = rip.result.tracks[0].recovery
    file = rip.file(1)
    assert rip.delivered(file) == clean_audio(file)
    assert_later_tracks_were_extracted(rip)
    assert_databases_confirm_the_album(rip)
    if not use_c2:
        assert first.status == RecoveryStatus.CONSISTENT
        assert not first.reread_ranges and not first.suspicious_ranges
        assert_log_reports_no_suspicious_position(rip)
        return

    # Reads confirmed only by flagged reads are suspicious, so the pointers
    # mark the whole track, which is reread and reported.
    assert first.status == RecoveryStatus.SUSPICIOUS
    assert len(first.reread_ranges) == 1
    assert first.suspicious_ranges
    report = rip.report
    assert "Suspicious position 0:00:00 - 0:00:11" in report
    assert "Track quality 2.0 %" in report
    assert "There were errors" in report


@BOTH_READ_METHODS
def test_only_the_unreadable_sector_of_a_block_is_delivered_as_silence(
    tmp_path: Path, use_c2: bool
) -> None:
    rip = read_album(tmp_path, Scenario.UNREADABLE, use_c2=use_c2)

    # The block's ordinary reads fail, so it is read sector by sector. Its
    # other nineteen sectors are read without a problem and are not reported.
    first = rip.result.tracks[0].recovery
    unreadable = unreadable_sector_reads(rip, MEDIUM_ROUNDS)
    assert first.status == RecoveryStatus.SUSPICIOUS
    assert first.reread_ranges == (DAMAGED_BLOCK,)
    assert first.suspicious_ranges == (DAMAGED_SECTOR_RANGE,)
    assert first.read_errors == unreadable.read_errors
    assert first.read_commands == ordinary_commands(rip) + unreadable.commands

    silence = bytes(DAMAGED_SECTOR_RANGE.frames * FRAME_BYTES)
    file = rip.file(1)
    assert rip.result.tracks[0].status == TrackStatus.WRITTEN
    assert rip.delivered(file) == with_replacement(
        file, DAMAGED_SECTOR_RANGE.start, silence
    )
    assert_later_tracks_were_extracted(rip)
    assert_log_reports_a_suspicious_first_track(rip)
    assert_databases_reject_the_first_track(rip)
    if use_c2:
        assert_ctdb_repair_restores_the_album(rip)


@BOTH_READ_METHODS
@pytest.mark.parametrize(
    "scenario",
    [Scenario.GAP_RECOVERABLE, Scenario.GAP_UNREADABLE],
    ids=lambda scenario: scenario.name,
)
def test_gap_damage_reaches_an_image_that_starts_with_the_first_pregap(
    tmp_path: Path, scenario: Scenario, use_c2: bool
) -> None:
    rip = read_album(tmp_path, scenario, use_c2=use_c2, output_mode=OutputMode.IMAGE)

    # The image is read from sector 0 and the damaged sector is 90, so the
    # fifth block holds it.
    block = SampleRange(
        SampleFramePosition(4 * BLOCK_SECTORS * FRAMES),
        SampleFramePosition(5 * BLOCK_SECTORS * FRAMES),
    )
    sector = SampleRange(
        SampleFramePosition(DAMAGED_SECTOR_OFFSET * FRAMES),
        SampleFramePosition((DAMAGED_SECTOR_OFFSET + 1) * FRAMES),
    )
    first = rip.result.tracks[0].recovery
    assert first.reread_ranges == (block,)
    if scenario == Scenario.GAP_RECOVERABLE:
        assert first.status == RecoveryStatus.RECOVERED
        assert not first.suspicious_ranges
        assert first.read_errors == 0
        assert "Suspicious position" not in rip.report
    else:
        assert first.status == RecoveryStatus.SUSPICIOUS
        # Read sector by sector, the rest of the block is not reported.
        unreadable = unreadable_sector_reads(rip, MEDIUM_ROUNDS)
        assert first.suspicious_ranges == (sector,)
        assert first.read_errors == unreadable.read_errors
        assert "Suspicious position 0:00:0" in rip.report
        assert "There were errors" in rip.report

    # The pregap is digital silence, so the silence delivered for an unreadable
    # sector is also what the disc holds there.
    image = rip.plan.output.files[0]
    assert len(rip.plan.output.files) == 1
    assert image.spans[0].source.start == 0
    assert rip.delivered(image) == clean_audio(image)

    for track in rip.result.tracks[1:]:
        assert track.status == TrackStatus.WRITTEN
        assert track.recovery.status == clean_status(rip)
        assert not track.recovery.suspicious_ranges
    assert_databases_confirm_the_album(rip)


@pytest.mark.parametrize(
    ("scenario", "slowed_tracks", "first_reductions"),
    [
        # Each reduction takes the highest rate the drive confirmed at or below
        # half the current one. Any rate is confirmed here, so 48x halves three
        # times: after the block's failed read, after the sector's, and after
        # the sector's round at 12x. Its first round at 8x or less recovers it.
        (Scenario.SPEED_RECOVERY, (1,), (24, 12, 6)),
        # This drive confirms 32x, 24x, 8x and lower; 12x is not among them.
        (Scenario.SPEED_ROUNDED, (1,), (24, 8)),
        # Every track has such a sector. A troubled block lengthens the clean
        # audio the next accelerations need once, its sectors included, so the
        # drive is above 8x again each time it reaches the next track's sector.
        (Scenario.SPEED_RECURRING, (1, 2, 3, 4, 5, 6), (24, 12, 6)),
    ],
    ids=lambda value: value.name if isinstance(value, Scenario) else None,
)
def test_errors_above_8x_are_recovered_after_the_speed_is_lowered(
    tmp_path: Path,
    scenario: Scenario,
    slowed_tracks: tuple[int, ...],
    first_reductions: tuple[int, ...],
) -> None:
    rip = read_album(tmp_path, scenario, reduce_speed=True)

    for track in rip.result.tracks:
        expected = clean_status(rip)
        if track.number in slowed_tracks:
            expected = RecoveryStatus.RECOVERED
        assert track.status == TrackStatus.WRITTEN
        assert track.recovery.status == expected
        assert (track.recovery.read_errors > 0) == (track.number in slowed_tracks)
        assert not track.recovery.suspicious_ranges

        file = rip.file(track.number)
        assert rip.delivered(file) == clean_audio(file)

    reductions = recovery_speeds(rip)
    expected_rates = [rate * CD_RATE_KBPS for rate in first_reductions]
    assert reductions[: len(expected_rates)] == expected_rates
    if len(slowed_tracks) == 1:
        assert reductions == expected_rates

    # In the first track the block's ordinary read fails, then the sector's,
    # read on its own at the first reduced rate. Every later reduction but the
    # last follows a round of the sector above 8x, which it leaves after three
    # failed rereads.
    failed_rounds = len(first_reductions) - 2
    first = rip.result.tracks[0].recovery
    assert first.reread_ranges == (DAMAGED_BLOCK,)
    assert first.read_errors == 1 + 1 + failed_rounds * UNREADABLE_READS
    assert_databases_confirm_the_album(rip)
    assert_log_reports_no_suspicious_position(rip)


def test_one_round_allows_one_speed_reduction_for_the_block_and_one_for_the_sector(
    tmp_path: Path,
) -> None:
    rip = read_album(
        tmp_path,
        Scenario.SPEED_RECOVERY,
        quality=RecoveryQuality.LOW,
        reduce_speed=True,
    )

    # The drive starts at 48x. The reduction after the block's failed read
    # halves that to 24x, where its sectors are read, and the one before the
    # damaged sector's only round to 12x. The sector reads at 8x and below, so
    # it stays unreadable.
    assert recovery_speeds(rip) == [24 * CD_RATE_KBPS, 12 * CD_RATE_KBPS]

    first = rip.result.tracks[0].recovery
    unreadable = unreadable_sector_reads(rip, RecoveryQuality.LOW.rounds)
    assert first.status == RecoveryStatus.SUSPICIOUS
    assert first.reread_ranges == (DAMAGED_BLOCK,)
    assert first.suspicious_ranges == (DAMAGED_SECTOR_RANGE,)
    assert first.read_errors == unreadable.read_errors
    assert first.read_commands == ordinary_commands(rip) + unreadable.commands

    silence = bytes(DAMAGED_SECTOR_RANGE.frames * FRAME_BYTES)
    file = rip.file(1)
    assert rip.delivered(file) == with_replacement(
        file, DAMAGED_SECTOR_RANGE.start, silence
    )
    assert_later_tracks_were_extracted(rip)
    assert_databases_reject_the_first_track(rip)


@pytest.mark.parametrize(
    "scenario",
    [
        Scenario.CACHED,
        Scenario.SLOW_REGION,
        Scenario.SPEED_IGNORED,
        Scenario.SPEED_UNSUPPORTED,
    ],
    ids=lambda scenario: scenario.name,
)
def test_drive_behaviour_scenarios_deliver_clean_audio(
    tmp_path: Path, scenario: Scenario
) -> None:
    rip = read_album(tmp_path, scenario, reduce_speed=True)

    first = rip.result.tracks[0].recovery
    assert first.status == RecoveryStatus.C2_CLEAN
    assert first.read_commands == ordinary_commands(rip)
    assert first.nonfresh_reads == 0
    assert not first.reread_ranges and not first.suspicious_ranges

    file = rip.file(1)
    assert rip.delivered(file) == clean_audio(file)
    assert_later_tracks_were_extracted(rip)
    assert_databases_confirm_the_album(rip)
    assert_log_reports_no_suspicious_position(rip)
