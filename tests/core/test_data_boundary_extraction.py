"""A track before an unmeasured data pregap is extracted to the assumed end."""

import struct
import wave
from dataclasses import replace
from pathlib import Path

import pytest
from support.extraction_jobs import run_extraction, saved_manifest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex, TrackKind
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.audio import track_audio_ranges
from openaudiocopy.core.planning.plan import (
    ExtractionPlan,
    ExtractionSettings,
    make_plan,
)
from openaudiocopy.core.planning.requirements import ExtractionLayoutRequirements
from openaudiocopy.core.verification.accuraterip.disc import (
    verification_unavailable_reason,
)
from openaudiocopy.core.verification.ctdb.disc import disc_geometry
from openaudiocopy.core.writing.copying import validate_copy_layout
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.outputs.report import result_text

DATA_START = 600
ASSUMED_END = 450

# A different stereo word at every frame makes a one-sample shift observable.
# The source also holds values past the assumed end, which must never be read.
FRAMES = DATA_START * 588
AUDIO = b"".join(struct.pack("<I", 0x12340000 + frame) for frame in range(FRAMES))

FACT = "Track 02: the pregap of data track 03, which follows it, could not be measured."
ASSUMPTION = (
    "Track 02: assumed to end at sector 449, 150 sectors before data track 03. "
    "A data track's pregap ends with at least 150 sectors recorded as data. "
    "The end of the track may hold pregap silence. If this disc's data pregap "
    "is longer, the end may hold noise or read errors; if it is shorter, up to "
    "two seconds of audio are missing."
)


def mixed_mode(*, assumed: bool = True) -> DiscLayout:
    return DiscLayout(
        "audio-then-data",
        (
            DiscTrack(
                number=1,
                start=SectorAddress(0),
                end=SectorAddress(200),
                indices=(TrackIndex(1, SectorAddress(0)),),
            ),
            DiscTrack(
                number=2,
                start=SectorAddress(200),
                end=SectorAddress(DATA_START),
                indices=(
                    TrackIndex(0, SectorAddress(180)),
                    TrackIndex(1, SectorAddress(200)),
                ),
            ),
            DiscTrack(
                number=3,
                start=SectorAddress(DATA_START),
                end=SectorAddress(700),
                kind=TrackKind.DATA,
                pregap_known=False,
                data_boundary_assumed=assumed,
            ),
        ),
        SectorAddress(700),
    )


def frame_range(start: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(start), SampleFramePosition(end))


@pytest.mark.parametrize(
    ("policy", "start"),
    [(GapPolicy.PREVIOUS, 200), (GapPolicy.LEAVE_OUT, 200), (GapPolicy.NEXT, 180)],
)
def test_every_gap_policy_ends_the_track_at_the_assumed_boundary(
    policy: GapPolicy, start: int
) -> None:
    layout = mixed_mode()

    spans = track_audio_ranges(layout, layout.tracks[1], policy)

    # The audio-coded part of the unmeasured data pregap stays with the track.
    assert spans.output == frame_range(start * 588, ASSUMED_END * 588)
    assert spans.available == frame_range(0, ASSUMED_END * 588)
    # The TOC window is unchanged; nothing verifies this layout against it.
    assert spans.verification == frame_range(200 * 588, DATA_START * 588)


@pytest.mark.parametrize("policy", list(GapPolicy))
def test_the_track_is_still_not_planned_before_the_boundary_is_settled(
    tmp_path: Path, policy: GapPolicy
) -> None:
    layout = mixed_mode(assumed=False)
    drive = VirtualDrive(layout, MemoryPcm(AUDIO))

    with pytest.raises(ValueError, match="Track 03 pregap has not been determined"):
        make_plan(
            drive.info, layout, [2], {}, tmp_path, ExtractionSettings(gap_policy=policy)
        )


def test_the_plan_warns_with_the_fact_and_the_assumption_apart(tmp_path: Path) -> None:
    layout = mixed_mode()
    drive = VirtualDrive(layout, MemoryPcm(AUDIO))

    plan = make_plan(drive.info, layout, [1, 2], {}, tmp_path)

    assert plan.processing_warnings == (FACT, ASSUMPTION)
    first_only = make_plan(drive.info, layout, [1], {}, tmp_path)
    assert first_only.processing_warnings == ()


def test_a_range_that_stops_short_of_the_boundary_carries_no_warning(
    tmp_path: Path,
) -> None:
    layout = mixed_mode()
    drive = VirtualDrive(layout, MemoryPcm(AUDIO))

    def planned_range(end_sector: int) -> ExtractionPlan:
        return make_plan(
            drive.info,
            layout,
            [],
            {},
            tmp_path,
            output_mode=OutputMode.RANGE,
            selection=frame_range(250 * 588, end_sector * 588),
        )

    assert planned_range(300).processing_warnings == ()
    assert planned_range(ASSUMED_END).processing_warnings == (FACT, ASSUMPTION)
    with pytest.raises(ValueError, match="crosses data, an unknown gap"):
        planned_range(ASSUMED_END + 1)


def test_no_verification_window_extends_the_read_past_the_boundary(
    tmp_path: Path,
) -> None:
    layout = mixed_mode()
    drive = VirtualDrive(layout, MemoryPcm(AUDIO))
    settings = ExtractionSettings(use_accuraterip=True, use_ctdb=True)

    plan = make_plan(drive.info, layout, [1, 2], {}, tmp_path, settings)

    assert verification_unavailable_reason(layout) is not None
    with pytest.raises(ValueError, match="contiguous audio program"):
        disc_geometry(layout)
    for track in plan.tracks:
        assert plan.read_range(track) == track.audio.output
    assert plan.read_range(plan.tracks[1]).end == ASSUMED_END * 588


@pytest.mark.parametrize("correction", [0, -47, 47])
def test_a_read_offset_needs_no_more_detection_at_an_assumed_boundary(
    correction: int,
) -> None:
    request = ExtractionLayoutRequirements(
        gap_policy=GapPolicy.PREVIOUS,
        selected_tracks=(2,),
        correction=SampleFrameOffset(correction),
    )

    assert request.unresolved(mixed_mode(assumed=False)) == (3,)
    assert request.unresolved(mixed_mode()) == ()


def test_cd_copying_still_refuses_a_disc_with_a_data_track() -> None:
    with pytest.raises(ValueError, match="single-session audio discs"):
        validate_copy_layout(mixed_mode())


def test_the_job_reads_to_the_assumed_end_and_reports_fact_and_assumption(
    tmp_path: Path,
) -> None:
    layout = mixed_mode()
    drive = VirtualDrive(layout, MemoryPcm(AUDIO))
    plan = make_plan(
        drive.info,
        layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(read_sectors=SectorCount(25)),
        create_cue=True,
    )

    result = run_extraction(plan, drive, CancellationToken())

    assert result.phase == JobPhase.COMPLETED, result.failure
    second = result.tracks[1]
    assert second.output is not None and not second.missing_ranges
    with wave.open(str(second.output), "rb") as audio:
        frames = audio.getnframes()
        delivered = audio.readframes(frames)
    assert frames == (ASSUMED_END - 200) * 588
    assert delivered == AUDIO[200 * 588 * 4 : ASSUMED_END * 588 * 4]

    assert FACT in result.warnings and ASSUMPTION in result.warnings
    manifest = saved_manifest(result)
    assert FACT in manifest["result"]["warnings"]
    assert ASSUMPTION in manifest["result"]["warnings"]
    data = manifest["plan"]["layout"]["tracks"][2]
    assert data["data_boundary_assumed"] is True and data["pregap_known"] is False
    assert not any(index["number"] == 0 for index in data["indices"])
    planned = manifest["plan"]["tracks"][1]["audio"]
    assert planned["output"]["end"] == planned["available"]["end"] == ASSUMED_END * 588

    report = result_text(result)
    body, native = report.split("\n---- OpenAudioCopy\n")
    track_two = body.split("\nTrack  2\n")[1]
    assert "not measured" not in body and "Sectors" not in body
    assert "     Pre-gap length  0:00:00.26\n" in track_two
    assert "     Copy OK" in track_two
    # The measured fact and the assumption are OpenAudioCopy's own lines.
    native_track_one = native.split("\nTrack  2\n")[0]
    assert "not measured" not in native_track_one
    assert (
        "Track  2\n"
        "     Sectors 200 - 449\n"
        "     Pre-gap of following data track 03 not measured\n"
    ) in native
    # The track's own line states the fact, so the warning says it no more;
    # the manifest keeps both warnings.
    assert FACT not in native and f"Warning: {ASSUMPTION}" in native

    # The sheet states both in the run's words, and the run says each once.
    (sheet,) = result.cue_sheets
    cue = sheet.read_text(encoding="utf-8")
    assert "TRACK 02 AUDIO" in cue and "TRACK 03" not in cue
    assert f'REM WARNING "{FACT}"' in cue and f'REM WARNING "{ASSUMPTION}"' in cue
    assert result.warnings.count(FACT) == result.warnings.count(ASSUMPTION) == 1


@pytest.mark.parametrize("policy", [MissingSamples.PAD_SILENCE, MissingSamples.OMIT])
def test_offset_correction_past_the_assumed_end_follows_the_missing_sample_policy(
    tmp_path: Path, policy: MissingSamples
) -> None:
    layout = mixed_mode()
    drive = VirtualDrive(layout, MemoryPcm(AUDIO))
    settings = ExtractionSettings(
        read_sectors=SectorCount(25),
        read_offset_frames=SampleFrameOffset(47),
        missing_samples=policy,
    )
    plan = make_plan(drive.info, layout, [2], {}, tmp_path, settings)

    result = run_extraction(plan, drive, CancellationToken())

    assert result.phase == JobPhase.COMPLETED, result.failure
    (track,) = result.tracks
    end = ASSUMED_END * 588
    # The samples the correction asks for past the assumed end are not read.
    unread = (frame_range(end - 47, end),)
    assert track.output is not None
    with wave.open(str(track.output), "rb") as audio:
        delivered = audio.readframes(audio.getnframes())
    start = 200 * 588
    read = AUDIO[(start + 47) * 4 : end * 4]
    if policy == MissingSamples.PAD_SILENCE:
        assert track.missing_ranges == unread
        assert delivered == read + bytes(47 * 4)
    else:
        # Left out, as in EAC: the file is shorter and still Copy OK.
        assert not track.missing_ranges
        assert track.passes[0].omitted_ranges == unread
        assert delivered == read
        assert "     Copy OK\n" in result_text(result)


def test_a_measured_data_pregap_still_ends_the_track_without_a_warning(
    tmp_path: Path,
) -> None:
    layout = mixed_mode(assumed=False)
    measured = replace(
        layout.tracks[2],
        indices=(
            TrackIndex(0, SectorAddress(375)),
            TrackIndex(1, SectorAddress(DATA_START)),
        ),
        pregap_known=True,
    )
    layout = replace(layout, tracks=(*layout.tracks[:2], measured))
    drive = VirtualDrive(layout, MemoryPcm(AUDIO))

    plan = make_plan(drive.info, layout, [2], {}, tmp_path)

    assert plan.tracks[0].audio.output.end == 375 * 588
    assert plan.processing_warnings == ()
