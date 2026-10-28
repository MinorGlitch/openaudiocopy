"""Literal boundary expectations for gap ownership and sample-offset delivery."""

import hashlib
import json
import struct
import wave
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError
from openaudiocopy.core.extraction.samples import PcmBlock, read_samples
from openaudiocopy.core.extraction.sequential import ShortReadError
from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex, TrackKind
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.audio import track_audio_ranges
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive

# A different unsigned stereo word at every frame makes channel/byte alignment
# and even one-sample shifts observable. Six audio sectors precede a data track.
AUDIO = b"".join(struct.pack("<I", 0x12340000 + i) for i in range(3528))


def frame_range(start: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(start), SampleFramePosition(end))


def layout_with_gap() -> DiscLayout:
    return DiscLayout(
        "indexed-fixture",
        (
            DiscTrack(1, SectorAddress(0), SectorAddress(3)),
            DiscTrack(
                2,
                SectorAddress(3),
                SectorAddress(6),
                indices=(
                    TrackIndex(0, SectorAddress(2)),
                    TrackIndex(2, SectorAddress(4)),
                ),
            ),
            DiscTrack(3, SectorAddress(6), SectorAddress(7), TrackKind.DATA),
        ),
        SectorAddress(7),
    )


@pytest.mark.parametrize(
    ("policy", "outputs"),
    [
        (GapPolicy.PREVIOUS, ((0, 1764), (1764, 3528))),
        (GapPolicy.LEAVE_OUT, ((0, 1176), (1764, 3528))),
        (GapPolicy.NEXT, ((0, 1176), (1176, 3528))),
    ],
)
def test_gap_policy_changes_output_but_not_canonical_audio(
    policy: GapPolicy, outputs: tuple[tuple[int, int], ...]
) -> None:
    layout = layout_with_gap()

    for track, output, canonical in zip(
        layout.tracks[:2],
        outputs,
        ((0, 1764), (1764, 3528)),
        strict=True,
    ):
        spans = track_audio_ranges(layout, track, policy)

        assert spans.output == frame_range(*output)
        assert spans.canonical == frame_range(*canonical)
        assert spans.available == frame_range(0, 3528)

    with pytest.raises(ValueError, match="audio"):
        track_audio_ranges(layout, layout.tracks[2], policy)


def test_initial_pregap_has_explicit_negative_disc_positions() -> None:
    track = DiscTrack(
        1,
        SectorAddress(0),
        SectorAddress(1),
        indices=(TrackIndex(0, SectorAddress(-1)),),
    )
    layout = DiscLayout("initial-pregap", (track,), SectorAddress(1))
    spans = track_audio_ranges(layout, track, GapPolicy.NEXT)

    assert spans.output == spans.available == frame_range(-588, 588)
    assert spans.canonical == frame_range(0, 588)

    audio = bytes.fromhex("11112222") * 588 + bytes.fromhex("33334444") * 588
    drive = VirtualDrive(layout, MemoryPcm(audio, SampleFramePosition(-588)))

    with drive.open(layout.media_id) as session:
        blocks = list(
            read_samples(
                session,
                spans.output,
                spans.available,
                layout.media_id,
                SectorCount(1),
                CancellationToken(),
            )
        )

    assert blocks[0].start == -588
    assert b"".join(block.pcm for block in blocks) == audio


def test_available_audio_stops_at_a_layout_hole() -> None:
    layout = layout_with_gap()
    first = replace(layout.tracks[0], end=SectorAddress(1))
    layout = replace(layout, tracks=(first, *layout.tracks[1:]))

    assert track_audio_ranges(layout, first).available == frame_range(0, 588)
    assert track_audio_ranges(layout, layout.tracks[1]).available == frame_range(
        1176, 3528
    )


def collect(
    requested: SampleRange,
    correction: int,
    block_sectors: int,
    *,
    missing: MissingSamples = MissingSamples.ERROR,
    faults: tuple[ReadFault, ...] = (),
) -> list[PcmBlock]:
    layout = layout_with_gap()
    drive = VirtualDrive(layout, MemoryPcm(AUDIO), faults=faults)

    with drive.open(layout.media_id) as session:
        return list(
            read_samples(
                session,
                requested,
                frame_range(0, 3528),
                layout.media_id,
                SectorCount(block_sectors),
                CancellationToken(),
                correction=SampleFrameOffset(correction),
                missing=missing,
            )
        )


@pytest.mark.parametrize("correction", [-589, -588, -1, 0, 1, 588, 589])
@pytest.mark.parametrize("block_sectors", [1, 2, 7])
def test_offset_reads_cross_sectors_and_tracks_without_losing_samples(
    correction: int, block_sectors: int
) -> None:
    blocks = collect(frame_range(1176, 2352), correction, block_sectors)

    assert (
        b"".join(block.pcm for block in blocks)
        == AUDIO[(1176 + correction) * 4 : (2352 + correction) * 4]
    )
    assert all(block.observed for block in blocks)
    assert blocks[0].start == 1176
    assert blocks[-1].start + blocks[-1].frames == 2352
    assert all(len(block.pcm) <= block_sectors * 2352 for block in blocks)

    for previous, current in zip(blocks, blocks[1:], strict=False):
        assert previous.start + previous.frames == current.start


@pytest.mark.parametrize(
    ("requested", "correction", "expected", "missing_frames"),
    [
        (frame_range(0, 588), -1, bytes(4) + AUDIO[:2348], 1),
        (frame_range(2940, 3528), 1, AUDIO[11764:] + bytes(4), 1),
        (frame_range(0, 588), -2000, bytes(2352), 588),
        (frame_range(2940, 3528), 2000, bytes(2352), 588),
        (frame_range(-1, 3529), 0, bytes(4) + AUDIO + bytes(4), 2),
    ],
)
def test_unavailable_samples_require_explicit_padding_and_remain_unobserved(
    requested: SampleRange,
    correction: int,
    expected: bytes,
    missing_frames: int,
) -> None:
    with pytest.raises(DeviceError, match="unavailable"):
        collect(requested, correction, 1)

    blocks = collect(requested, correction, 1, missing=MissingSamples.PAD_SILENCE)

    assert b"".join(block.pcm for block in blocks) == expected
    assert sum(block.frames for block in blocks if not block.observed) == missing_frames
    assert blocks[0].start == requested.start
    assert blocks[-1].start + blocks[-1].frames == requested.end


@pytest.mark.parametrize(
    "fault", [FaultKind.SHORT_READ, FaultKind.READ_ERROR, FaultKind.MEDIA_CHANGE]
)
def test_padding_policy_does_not_swallow_device_failures(fault: FaultKind) -> None:
    with pytest.raises((DeviceError, ShortReadError)):
        collect(
            frame_range(0, 588),
            0,
            1,
            missing=MissingSamples.PAD_SILENCE,
            faults=(ReadFault(1, fault),),
        )


def invalid_indices() -> Iterator[tuple[TrackIndex, ...]]:
    yield (TrackIndex(0, SectorAddress(4)),)
    yield (TrackIndex(1, SectorAddress(4)),)
    yield (TrackIndex(2, SectorAddress(3)),)
    yield (TrackIndex(2, SectorAddress(6)),)
    yield (TrackIndex(2, SectorAddress(5)), TrackIndex(3, SectorAddress(4)))
    yield (TrackIndex(2, SectorAddress(4)), TrackIndex(2, SectorAddress(5)))


@pytest.mark.parametrize("indices", list(invalid_indices()))
def test_invalid_indices_are_rejected(indices: tuple[TrackIndex, ...]) -> None:
    with pytest.raises(ValueError):
        DiscTrack(2, SectorAddress(3), SectorAddress(6), indices=indices)


@pytest.mark.parametrize(
    ("policy", "extents"),
    [
        (GapPolicy.PREVIOUS, ((0, 1764), (1764, 3528))),
        (GapPolicy.LEAVE_OUT, ((0, 1176), (1764, 3528))),
        (GapPolicy.NEXT, ((0, 1176), (1176, 3528))),
    ],
)
@pytest.mark.parametrize("offset", [-1, 1])
def test_job_writes_corrected_gap_ranges_and_reports_missing_samples(
    tmp_path: Path,
    policy: GapPolicy,
    extents: tuple[tuple[int, int], ...],
    offset: int,
) -> None:
    layout = layout_with_gap()
    drive = VirtualDrive(layout, MemoryPcm(AUDIO))
    settings = ExtractionSettings(
        SectorCount(1),
        SampleFrameOffset(offset),
        policy,
        MissingSamples.PAD_SILENCE,
    )
    plan = make_plan(drive.info, layout, [2, 1], {}, tmp_path, settings)
    events: list[JobProgress] = []
    result = ExtractionJob(plan, drive, CancellationToken(), events.append).run()

    assert result.phase == JobPhase.COMPLETED

    for track, (start, end) in zip(result.tracks, extents, strict=True):
        expected = b"".join(
            AUDIO[position * 4 : position * 4 + 4] if 0 <= position < 3528 else bytes(4)
            for position in range(start + offset, end + offset)
        )

        assert track.output is not None and track.digest is not None

        with wave.open(str(track.output), "rb") as audio:
            assert audio.getnframes() == end - start
            assert audio.readframes(end - start) == expected

        assert track.digest.sha256 == hashlib.sha256(expected).hexdigest()

        expected_missing = (frame_range(0, 1),) if offset == -1 and start == 0 else ()

        if offset == 1 and end == 3528:
            expected_missing = (frame_range(3527, 3528),)

        assert track.missing_ranges == expected_missing
        assert track.output_checked

        for checksum in track.checksums:
            assert checksum.coverage is not None
            assert checksum.coverage.start_frame == start
            assert checksum.coverage.frame_count == end - start
            assert checksum.coverage.read_offset_frames == offset

    assert [event.work_done for event in events] == sorted(
        event.work_done for event in events
    )

    # This same-session audio/data fixture has no verified AccurateRip boundary
    # convention, so extraction reads only the selected output spans.
    expected_reads = sum(end - start for start, end in extents)

    assert (
        events[-1].work_done
        == events[-1].work_total
        == expected_reads + 2 * sum(b - a for a, b in extents)
    )
    assert result.directory is not None

    manifest = json.loads((result.directory / "job.json").read_text())

    assert manifest["plan"]["settings"]["gap_policy"] == policy.value
    assert manifest["plan"]["settings"]["read_offset_frames"] == offset

    padded = manifest["result"]["tracks"][0 if offset == -1 else 1]["passes"][0][
        "missing_ranges"
    ]

    assert padded
